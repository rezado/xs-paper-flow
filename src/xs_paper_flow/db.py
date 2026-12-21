"""Independent SQLite copy, additive paper metadata and compatible run ingestion."""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import closing, contextmanager
from collections import defaultdict
import math
import json
from pathlib import Path
import sqlite3
import sys

from .common import DB_TOOLS, ROOT, SOURCE_DB, check_population, digest, readonly_python, save, sha256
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
        result['transitions'] = [dict(row) for row in conn.execute(
            'SELECT t.*,c.title FROM run_transitions t JOIN code_changes c USING(change_id) '
            'WHERE c.title LIKE ? OR c.feature_key LIKE ? ORDER BY t.created_at DESC LIMIT ?',
            (f'%{query}%', f'%{query}%', limit))]
        for transition in result['transitions']:
            for key in ('top_pos_workloads_json', 'top_neg_workloads_json', 'key_counter_deltas_json'):
                transition[key.removesuffix('_json')] = json.loads(transition.pop(key))
    return result


def audit_copy(database, source=SOURCE_DB):
    """Prove every original table definition and row survives in the copy."""
    tables = {}
    with connect(database, readonly=True) as conn:
        conn.execute('ATTACH DATABASE ? AS original', (f'file:{Path(source).resolve()}?mode=ro',))
        for row in conn.execute("SELECT name,sql FROM original.sqlite_master WHERE type='table'"):
            name = row['name']
            definition = conn.execute('SELECT sql FROM main.sqlite_master WHERE type=\'table\' AND name=?', (name,)).fetchone()
            missing = conn.execute(f'SELECT count(*) FROM (SELECT * FROM original."{name}" EXCEPT SELECT * FROM main."{name}")').fetchone()[0]
            tables[name] = dict(schema_unchanged=bool(definition and definition[0] == row['sql']),
                original_rows=conn.execute(f'SELECT count(*) FROM original."{name}"').fetchone()[0],
                missing_or_changed_original_rows=missing)
    return dict(passed=all(t['schema_unchanged'] and t['missing_or_changed_original_rows'] == 0 for t in tables.values()), tables=tables)


def insert(conn, table, row, update=False):
    columns = list(row)
    suffix = (' ON CONFLICT DO UPDATE SET ' + ','.join(f'{k}=excluded.{k}' for k in columns)) if update else ' ON CONFLICT DO NOTHING'
    conn.execute(f'INSERT INTO {table} ({",".join(columns)}) VALUES ({",".join("?" for _ in columns)})' + suffix,
                 [row[k] for k in columns])


def ingest(database, ledger, dataset, source_uri, audit_verdict=None):
    """Use the original 18-table schema; only actual successful ROI data are stored.

    A run is immutable at a given measured point. Resuming only adds new points.
    Subset suite numbers are explicitly marked estimates.
    """
    from .auditor import flatten_ini
    validate('eval_ledger', ledger)
    check_population(dataset, ledger['identity']['profile_sha256'])
    from . import common, profile
    canonical = common.ARCHIVE / 'json/checkpoints_cov0.3.json'
    if (not canonical.is_file() or sha256(canonical) != ledger['identity']['profile_sha256']
            or set(ledger['population']) != {p['id'] for p in dataset['points']}
            or any(ledger[k] != v for k, v in profile.DEFAULT_MEASUREMENT.items())):
        raise ValueError('Legacy ingestion requires SPEC06 cov0.3, seed 1 and native 20M + 20M')
    lookup = {p['id']: p for p in dataset['points']}
    timestamp, run_id = now(), ledger['run_id']
    identity = ledger['identity']
    measured = {p['id']: p for p in ledger['points'] if p['status'] == 'success'}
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
                 checkpoint_identity=measured.get(name, {}).get('checkpoint_sha256'), restore_mode='original-gcpt',
                 warmup_definition='native:20000000', roi_definition='native:20000000'))
            if name in measured:
                conn.execute('UPDATE slices SET checkpoint_identity=? WHERE slice_id=? AND checkpoint_identity IS NULL',
                             (measured[name]['checkpoint_sha256'], slice_id))
            insert(conn, 'slice_set_members', dict(slice_set_id=sid, slice_id=slice_id,
                 weight=p['weight'], weight_kind='simpoint', ordinal=ordinal))
        successes = [p for p in ledger['points'] if p['status'] == 'success']
        complete = len(successes) == len(ledger['population'])
        verified = False
        if audit_verdict is not None:
            validate('audit_verdict', audit_verdict)
            verified = (audit_verdict['candidate_run_id'] == run_id
                and audit_verdict['paper_id'] == ledger['paper_id']
                and audit_verdict['passed'] and audit_verdict['full_signoff']
                and all(audit_verdict['checks'].values()) and not audit_verdict['errors'])
        previous = conn.execute('SELECT experiment_json FROM runs WHERE run_id=?', (run_id,)).fetchone()
        if previous:
            prior_ledger = json.loads(previous[0])
            if prior_ledger['identity'] != identity:
                raise ValueError('Refusing to change an ingested run identity')
            current = {p['id']: p for p in ledger['points']}
            for p in prior_ledger['points']:
                if p['status'] == 'success' and current.get(p['id']) != p:
                    raise ValueError('Cannot remove or alter an ingested measured point or its counters')
        insert(conn, 'runs', dict(run_id=run_id, commit_sha=identity['git_sha'],
             branch_label=ledger['variant'], config='kmhv3-native-full', started_at=None,
             completed_at=timestamp if complete else None, score_generated_at=timestamp,
             snapshot_at=timestamp, imported_at=timestamp, source_uri=source_uri,
             status='published' if complete and verified else 'complete_unverified' if complete else 'partial', parser_version='paperflow-v1',
             score_formula_version='bm-runtime-geomean-v1',
             comparison_key=digest({k: identity[k] for k in identity if k != 'git_sha'}),
             slice_set_id=sid, snapshot_identity=digest(identity),
             experiment_json=json.dumps(ledger, ensure_ascii=False), platform='xiangshan-gem5'), update=True)
        for p in successes:
            ini = flatten_ini(p['ini'])
            n, cycles = p['instructions'], p['cycles']
            row = dict(run_id=run_id, slice_id=slice_ids[p['id']], status='valid', seed=1,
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
                         display_name=raw_name, category='hawkeye' if ini.get(path + '.type') == 'HawkeyeRP' else 'gem5',
                         kind='gauge' if stat == 'pselValue' else 'counter',
                         unit='selector_value' if stat == 'pselValue' else 'count', direction='context-dependent',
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
                 status='valid' if complete and verified else 'unverified' if complete else 'subset_estimate', source_uri=source_uri), update=True)
        workloads = defaultdict(list)
        for p in dataset['points']:
            workloads[p['workload']].append(p)
        workload_values, bm_lengths = {}, defaultdict(float)
        for wl, points in workloads.items():
            total = math.fsum(p['weight'] for p in points)
            covered = [p for p in points if p['id'] in measured]
            numerator = math.fsum(p['weight'] * measured[p['id']]['cycles'] / measured[p['id']]['instructions'] for p in covered)
            value = numerator / total if len(covered) == len(points) else None
            workload_values[wl] = value
            bm_lengths[points[0]['benchmark']] += points[0]['instructions']
            for metric in ('weighted_cpi', 'equivalent_ipc'):
                insert(conn, 'aggregate_results', dict(run_id=run_id, level='workload', object_id=wl,
                    metric_id=metric, formula_version='paperflow-weighted-cpi/v1',
                    value=(value if metric == 'weighted_cpi' else 1 / value) if value else None,
                    numerator=numerator, denominator=total,
                    coverage_weight=math.fsum(p['weight'] for p in covered) / total,
                    valid_member_count=len(covered), total_member_count=len(points),
                    status='valid' if value is not None else 'partial', source_uri=source_uri), update=True)
        for bm, length in bm_lengths.items():
            members = [wl for wl, points in workloads.items() if points[0]['benchmark'] == bm]
            ready = all(workload_values[wl] is not None for wl in members)
            value = math.fsum(workloads[wl][0]['instructions'] / length * workload_values[wl] for wl in members) if ready else None
            insert(conn, 'aggregate_results', dict(run_id=run_id, level='benchmark', object_id=bm,
                metric_id='weighted_cpi', formula_version='paperflow-benchmark-runtime/v1', value=value,
                numerator=value, denominator=1., coverage_weight=None,
                valid_member_count=sum(workload_values[wl] is not None for wl in members),
                total_member_count=len(members), status='valid' if ready else 'partial', source_uri=source_uri), update=True)
    return dict(run_id=run_id, measured_points=len(successes), full=complete and verified,
                measured_complete=complete)


def record_paper(database, experiment, claims):
    with connect(database) as conn:
        insert(conn, 'paper_experiments', experiment, update=True)
        for claim in claims:
            insert(conn, 'paper_claim_audits', dict(paper_id=experiment['paper_id'], **claim), update=True)


def counter_deltas(database, base_run, target_run):
    """Reuse the unified database's paired-counter units and JSON shape."""
    sys.dont_write_bytecode = True
    if str(DB_TOOLS) not in sys.path:
        sys.path.insert(0, str(DB_TOOLS))
    from commit_ipc_trend.store import Store
    from commit_ipc_trend.transitions import _counter_deltas
    with Store(database, read_only=True) as store:
        return _counter_deltas(store, base_run, target_run)


def analyze_code(database, git_repo, base, target, use_ai=True, force=False):
    if Path(database).resolve() == SOURCE_DB.resolve():
        raise ValueError('Protected source database is read-only')
    # The CLI's 55k default truncates this implementation before the tag hooks.
    # Reuse its producer API with the complete function-context diff.
    sys.dont_write_bytecode = True
    if str(DB_TOOLS) not in sys.path:
        sys.path.insert(0, str(DB_TOOLS))
    from commit_ipc_trend.code_changes import analyze_change, collect_range_diff
    from commit_ipc_trend.store import Store
    bundle = collect_range_diff(Path(git_repo), base, target, 'xiangshan-gem5', max_diff_chars=sys.maxsize)
    with Store(database) as store:
        store.initialize()
        return analyze_change(store, bundle, use_ai=use_ai, force=force, timeout=600)
