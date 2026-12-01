"""Independent SQLite copy, additive paper metadata and compatible run ingestion."""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

from .common import DB_TOOLS, ROOT, SOURCE_DB, digest, readonly_python, save, sha256
from .schemas import validate

MIGRATION = '''
CREATE TABLE IF NOT EXISTS paper_experiments (
 paper_id TEXT PRIMARY KEY, title TEXT NOT NULL, venue_year TEXT NOT NULL,
 target_subsystem TEXT NOT NULL, baseline_run_id TEXT REFERENCES runs(run_id),
 best_run_id TEXT REFERENCES runs(run_id), best_variant_tag TEXT,
 verdict TEXT NOT NULL, delta_spec06 REAL, delta_specint REAL, delta_specfp REAL,
 hw_cost_summary_json TEXT NOT NULL, total_core_hours REAL,
 report_path TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_claim_audits (
 paper_id TEXT NOT NULL REFERENCES paper_experiments(paper_id),
 claim_metric TEXT NOT NULL, paper_claimed_value REAL, xs_gem5_measured_value REAL,
 gap_category TEXT NOT NULL, evidence_summary TEXT NOT NULL,
 PRIMARY KEY (paper_id, claim_metric)
);
'''


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect(path, readonly=False):
    path = Path(path).resolve()
    if not readonly and path == SOURCE_DB.resolve():
        raise ValueError('Protected source database is read-only')
    conn = sqlite3.connect(f'file:{path}?mode={"ro" if readonly else "rw"}', uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def initialize(destination=ROOT / 'data/performance.sqlite', source=SOURCE_DB):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or destination == SOURCE_DB.resolve():
        raise ValueError('Source and destination must be independent')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        source_hash = sha256(source)
        with connect(source, readonly=True) as origin:
            counts = {r[0]: origin.execute(f'SELECT count(*) FROM "{r[0]}"').fetchone()[0]
                      for r in origin.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            with closing(sqlite3.connect(destination)) as target:
                origin.backup(target)
        save(destination.parent / 'source_snapshot.json', dict(source=str(source),
             source_sha256=source_hash, copied_sha256=sha256(destination),
             table_counts=counts, created_at=now()))
    with connect(destination) as conn:
        conn.executescript(MIGRATION)
        if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('Database integrity check failed')
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    return dict(database=str(destination), tables=tables)


def prior(database, query, limit=10):
    result = {}
    for command in ('catalog', 'changes'):
        result[command] = readonly_python(DB_TOOLS / 'tools/query_perf_agent.py',
                                         [command, '--db', database, '--query', query, '--limit', limit])
    with connect(database, readonly=True) as conn:
        result['papers'] = [dict(row) for row in conn.execute(
            'SELECT * FROM paper_experiments WHERE title LIKE ? OR paper_id LIKE ? LIMIT ?',
            (f'%{query}%', f'%{query}%', limit))]
    return result


def insert(conn, table, row, update=False):
    columns = list(row)
    suffix = (' ON CONFLICT DO UPDATE SET ' + ','.join(f'{k}=excluded.{k}' for k in columns)) if update else ' ON CONFLICT DO NOTHING'
    conn.execute(f'INSERT INTO {table} ({",".join(columns)}) VALUES ({",".join("?" for _ in columns)})' + suffix,
                 [row[k] for k in columns])


def ingest(database, ledger, dataset, source_uri):
    """Use the original 18-table schema; only actual successful ROI data are stored.

    A run is immutable at a given measured point. Resuming only adds new points.
    Subset suite numbers are explicitly marked estimates.
    """
    validate('eval_ledger', ledger)
    lookup = {p['id']: p for p in dataset['points']}
    timestamp, run_id = now(), ledger['run_id']
    identity = ledger['identity']
    sid = 'paperflow-' + identity['profile_sha256'][:24]
    with connect(database) as conn:
        insert(conn, 'commits', dict(commit_sha=identity['git_sha'], short_sha=identity['git_sha'][:10],
             commit_time=timestamp, commit_epoch=int(datetime.now().timestamp()), subject=ledger['variant'],
             parents_json='[]', repo_key='xiangshan-gem5'))
        insert(conn, 'slice_sets', dict(slice_set_id=sid, name='SPEC06 cov0.3 native Full',
             version='paperflow-v1', source_uri=source_uri, created_at=timestamp))
        slice_ids = {}
        for ordinal, name in enumerate(ledger['population']):
            p = lookup[name]
            slice_id = 'paperflow-' + digest([sid, name])[:32]
            slice_ids[name] = slice_id
            insert(conn, 'slices', dict(slice_id=slice_id, benchmark=p['benchmark'],
                 workload=p['workload'], slice_name=name, checkpoint=int(name.rsplit('/', 1)[1]),
                 checkpoint_identity=identity['profile_sha256'], restore_mode='original-gcpt',
                 warmup_definition='native:20000000', roi_definition='native:20000000'))
            insert(conn, 'slice_set_members', dict(slice_set_id=sid, slice_id=slice_id,
                 weight=p['weight'], weight_kind='simpoint', ordinal=ordinal))
        successes = [p for p in ledger['points'] if p['status'] == 'success']
        complete = len(successes) == len(ledger['population'])
        previous = conn.execute('SELECT experiment_json FROM runs WHERE run_id=?', (run_id,)).fetchone()
        if previous and json.loads(previous[0])['identity'] != identity:
            raise ValueError('Refusing to change an ingested run identity')
        insert(conn, 'runs', dict(run_id=run_id, commit_sha=identity['git_sha'],
             branch_label=ledger['variant'], config='kmhv3-native-full', started_at=None,
             completed_at=timestamp if complete else None, score_generated_at=timestamp,
             snapshot_at=timestamp, imported_at=timestamp, source_uri=source_uri,
             status='success' if complete else 'partial', parser_version='paperflow-v1',
             score_formula_version='bm-runtime-geomean-v1',
             comparison_key=digest({k: identity[k] for k in identity if k != 'git_sha'}),
             slice_set_id=sid, snapshot_identity=digest(identity),
             experiment_json=json.dumps(ledger, ensure_ascii=False), platform='xiangshan-gem5'), update=True)
        for p in successes:
            n, cycles = p['instructions'], p['cycles']
            row = dict(run_id=run_id, slice_id=slice_ids[p['id']], status='success', seed=1,
                 window_id='native-roi-20M', instructions=n, cycles=cycles,
                 ipc_reported=n / cycles, ipc_computed=n / cycles, cpi=cycles / n,
                 source_out_uri=p['log'], source_err_uri=p['log'], error_code=None)
            old = conn.execute('SELECT cycles,instructions FROM slice_results WHERE run_id=? AND slice_id=?',
                               (run_id, row['slice_id'])).fetchone()
            if old and tuple(old) != (cycles, n):
                raise ValueError('Conflicting measured point in immutable run')
            insert(conn, 'slice_results', row)
            for raw_name, value in p['counters'].items():
                metric = 'gem5.' + raw_name
                version_row = conn.execute('SELECT semantic_version FROM metric_definitions WHERE metric_id=?', (metric,)).fetchone()
                version = version_row[0] if version_row else 'paperflow-v1'
                if not version_row:
                    path, _, stat = raw_name.rpartition('.')
                    insert(conn, 'metric_definitions', dict(metric_id=metric, semantic_version=version,
                         display_name=raw_name, category='hawkeye' if 'replacement_policy' in raw_name else 'gem5',
                         kind='counter', unit='count', direction='context-dependent',
                         source_match_json=json.dumps(dict(path=path, name=stat, expected_matches=1)),
                         aggregation_rule='raw'))
                insert(conn, 'counter_values', dict(run_id=run_id, slice_id=row['slice_id'],
                     metric_id=metric, semantic_version=version, raw_value=value, numerator=value,
                     denominator=n, value=value, availability='available' if value is not None else 'missing',
                     window_id='native-roi-20M', dump_time=None, source_uri=p['stats']))
            for kind, uri, hash_value in [('ini', p['ini'], p['ini_sha256']),
                                           ('stats', p['stats'], p['stats_sha256']),
                                           ('log', p['log'], p['log_sha256'])]:
                insert(conn, 'artifacts', dict(run_id=run_id, slice_id=row['slice_id'], kind=kind,
                     uri=uri, content_hash=hash_value))
        for metric, value in ledger['summary'].items():
            insert(conn, 'aggregate_results', dict(run_id=run_id, level='suite', object_id=metric,
                 metric_id='paperflow.' + metric, formula_version='bm-runtime-geomean-v1',
                 value=value, numerator=None, denominator=None, coverage_weight=None,
                 valid_member_count=len(successes), total_member_count=len(ledger['population']),
                 status='success' if complete else 'subset_estimate', source_uri=source_uri), update=True)
    return dict(run_id=run_id, measured_points=len(successes), full=complete)


def record_paper(database, experiment, claims):
    with connect(database) as conn:
        insert(conn, 'paper_experiments', experiment, update=True)
        for claim in claims:
            insert(conn, 'paper_claim_audits', dict(paper_id=experiment['paper_id'], **claim), update=True)


def analyze_code(database, git_repo, base, target):
    return readonly_python(DB_TOOLS / 'tools/analyze_code_changes.py',
                           ['range', '--db', database, '--git-repo', git_repo,
                            '--repo-key', 'xiangshan-gem5', '--base', base, '--target', target, '--no-ai'])
