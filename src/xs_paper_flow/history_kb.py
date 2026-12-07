"""Offline historical performance priors; percentage values are percentage points.

No simulation, counter scans, or automatic acceptance. Historical association
does not establish a PR's causal effect, especially for a multi-commit range.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import sys

from .common import ROOT
from . import history_sources

BENCHMARKS = ('perlbench bzip2 gcc mcf gobmk hmmer sjeng libquantum h264ref '
              'omnetpp astar xalancbmk bwaves gamess milc zeusmp gromacs '
              'cactusADM leslie3d namd dealII soplex povray calculix GemsFDTD '
              'tonto lbm wrf sphinx3').split()
INT = set(BENCHMARKS[:12])
SUBSYSTEMS = ('bpu', 'frontend', 'decode_rename_dispatch', 'issue_scheduler',
              'lsu', 'l2_cache_prefetch', 'l3_cache', 'tlb_ptw', 'config_param',
              'exec_units', 'sim_or_ci_infra', 'other', 'l1_cache_prefetch', 'memory_system', 'cache_core')
ALIASES = {'l1d_dtlb_ptw': 'tlb_ptw', 'branch_predictor': 'bpu', 'frontend_fetch': 'frontend',
           'ooo_rob_recovery': 'issue_scheduler', 'l1_prefetch': 'l1_cache_prefetch',
           'l3_noc_dram': 'memory_system'}
SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE kb_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE data_sources (
 source_id TEXT PRIMARY KEY, source_path TEXT NOT NULL, snapshot_at TEXT NOT NULL,
 record_count INTEGER NOT NULL, coverage_json TEXT NOT NULL, notes TEXT NOT NULL);
CREATE TABLE history_runs (
 run_id TEXT PRIMARY KEY, source_id TEXT REFERENCES data_sources, platform TEXT,
 config TEXT, group_key TEXT, dataset TEXT, commit_sha TEXT, date TEXT,
 observed_at TEXT, title TEXT, scope_kind TEXT, subset_only INTEGER,
 conditions_status TEXT, source_uri TEXT, metadata_json TEXT);
CREATE TABLE workload_history (
 run_id TEXT REFERENCES history_runs, name TEXT, benchmark TEXT, level TEXT,
 metric TEXT, formula TEXT, value REAL, status TEXT, coverage_weight REAL,
 valid_members INTEGER, total_members INTEGER, source_uri TEXT,
 PRIMARY KEY(run_id,name,level,metric,formula));
CREATE INDEX history_name ON workload_history(name,level,metric,run_id);
CREATE TABLE feature_transitions (
 transition_id TEXT PRIMARY KEY, platform TEXT, config TEXT, group_key TEXT,
 base_run_id TEXT REFERENCES history_runs, target_run_id TEXT REFERENCES history_runs,
 base_commit TEXT, target_commit TEXT, date TEXT, title TEXT, primary_subsystem TEXT,
 subsystems_json TEXT, change_kind TEXT, scope_kind TEXT, subset_only INTEGER,
 comparability_status TEXT, relation TEXT, commit_count INTEGER, commits_json TEXT,
 paths_json TEXT, label_source TEXT, delta_spec06_pct REAL, delta_specint_pct REAL,
 delta_specfp_pct REAL, top_positive_json TEXT, top_negative_json TEXT, evidence_json TEXT);
CREATE INDEX transition_date ON feature_transitions(date,platform,primary_subsystem);
CREATE TABLE transition_workloads (
 transition_id TEXT REFERENCES feature_transitions, name TEXT, benchmark TEXT,
 level TEXT, metric TEXT, delta_pct REAL, base_value REAL, target_value REAL,
 PRIMARY KEY(transition_id,name,level,metric));
CREATE INDEX transition_name ON transition_workloads(name,transition_id);
CREATE TABLE ideal_headroom (
 pair_id TEXT, benchmark TEXT, date TEXT, dataset TEXT, base_run_id TEXT,
 ideal_run_id TEXT, base_score REAL, ideal_score REAL, gap_pct REAL,
 comparability_status TEXT, PRIMARY KEY(pair_id,benchmark));
CREATE TABLE workload_sensitivity (
 platform TEXT, config TEXT, group_key TEXT, subsystem TEXT, name TEXT,
 benchmark TEXT, level TEXT, metric TEXT, threshold_pct REAL, transitions INTEGER,
 significant_count INTEGER, positive_count INTEGER, negative_count INTEGER,
 mean_abs_pct REAL, mean_signed_pct REAL, worst_pct REAL, best_pct REAL,
 ideal_gap_pct REAL, reliability TEXT, scope_kind TEXT, subset_only INTEGER,
 PRIMARY KEY(platform,config,group_key,subsystem,name,level,metric,subset_only));
CREATE TABLE subsystem_pitfalls (
 subsystem TEXT PRIMARY KEY, since TEXT, as_of TEXT, wins_json TEXT,
 regressions_json TEXT, sentinels_json TEXT, notes TEXT);
"""


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def ident(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()[:24]


def canonical(name):
    name = str(name).split('.', 1)[-1] if str(name).split('.', 1)[0].isdigit() else str(name)
    known = {n.lower(): n for n in BENCHMARKS}
    return known.get(name.lower(), name)


def benchmark(name):
    return canonical(canonical(name).split('_', 1)[0])


def positive(value):
    return isinstance(value, (float, int)) and math.isfinite(value) and value > 0


def gain(base, target, metric='score'):
    if not positive(base) or not positive(target):
        return None
    return 100 * ((base / target if metric == 'weighted_cpi' else target / base) - 1)


def window(as_of=None):
    end = date.fromisoformat(as_of) if as_of else date.today()
    month = end.month - 6
    year = end.year
    if month < 1:
        month += 12
        year -= 1
    import calendar
    start = date(year, month, min(end.day, calendar.monthrange(year, month)[1]))
    return start.isoformat(), end.isoformat()


def classify(paths, title):
    from .feature_db import classify as classify_feature
    return classify_feature(paths, title)


def revision_range(base, target, commits):
    """Full DAG range, retaining missing ancestry as unknown instead of guessing."""
    def ancestors(sha):
        seen, todo = set(), [sha]
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            row = commits.get(node)
            if row:
                todo.extend(json.loads(row.get('parents_json', '[]')))
        return seen
    if base == target:
        return 'same_commit', []
    excluded = ancestors(base)
    todo, seen, changes = [target], set(), []
    reached_base = False
    missing = False
    while todo:
        node = todo.pop()
        if node == base:
            reached_base = True
        if node in seen or node in excluded:
            continue
        seen.add(node)
        row = commits.get(node)
        if row:
            changes.append(row)
            todo.extend(json.loads(row.get('parents_json', '[]')))
        else:
            missing = True
    if not reached_base or missing:
        return 'adjacent_diagnostic', [commits[target]] if target in commits else []
    return ('first_parent' if json.loads(commits[target].get('parents_json', '[]'))[:1] == [base]
            else 'ancestor_range'), changes


def _insert(c, table, row):
    columns = ','.join(row)
    c.execute(f'INSERT INTO {table} ({columns}) VALUES ({",".join("?" for _ in row)})', tuple(row.values()))


def _source(c, path, snapshot, count, coverage, notes):
    source_id = ident(path)
    _insert(c, 'data_sources', dict(source_id=source_id, source_path=path, snapshot_at=snapshot,
                                  record_count=count, coverage_json=dumps(coverage), notes=notes))
    return source_id


def _metric(a):
    return dict(name=canonical(a['object_id']),
                benchmark=canonical(a['object_id']) if a['level'] == 'benchmark' else benchmark(a['object_id']),
                level=a['level'], metric=a['metric_id'], formula=a['formula_version'],
                value=a['value'] if positive(a['value']) else None, status=a['status'],
                coverage_weight=a.get('coverage_weight'), valid_members=a.get('valid_member_count'),
                total_members=a.get('total_member_count'), source_uri=a.get('source_uri', ''))


def _summaries(metrics, formula):
    scores = {m['name']: m['value'] for m in metrics if m['level'] == 'benchmark'
              and m['metric'] == 'score' and m['status'] == 'valid' and positive(m['value'])}
    # Exact 29-BM coverage is required; never fill missing workloads or suites.
    if not set(BENCHMARKS) <= scores.keys():
        return
    for name, names in [('SPEC2006', BENCHMARKS), ('SPECint2006', sorted(INT)),
                        ('SPECfp2006', [b for b in BENCHMARKS if b not in INT])]:
        if any(m['name'] == name and m['level'] == 'suite' for m in metrics):
            continue
        metrics.append(dict(name=name, benchmark=name, level='suite', metric='score_per_ghz',
                            formula=formula, value=math.exp(sum(math.log(scores[n]) for n in names) / len(names)),
                            status='valid', coverage_weight=None, valid_members=len(names), total_members=len(names), source_uri=''))


def normalize(c, snapshot):
    runs, commit_maps, curated = {}, {'RTL': dict(snapshot['production']['git']),
                                    'GEM5': dict(snapshot['gem5_git'])}, []

    def put(run, metrics):
        if run['run_id'] in runs:
            return
        runs[run['run_id']] = (run, metrics)
        _insert(c, 'history_runs', run)
        for metric in metrics:
            _insert(c, 'workload_history', dict(run_id=run['run_id'], **metric))

    for database in snapshot['production']['databases'] + [snapshot['paper']]:
        is_paper = database is snapshot['paper']
        platform = 'RTL' if database['path'].endswith('/performance.sqlite') and not is_paper else 'GEM5'
        source_path = database['path'] if is_paper else 'node030:' + database['path']
        source_id = _source(c, source_path, database['snapshot_at'], len(database['runs']),
            dict(commits=len(database['commits']), runs=len(database['runs']),
                 first_commit=min((r['commit_time'] for r in database['commits']), default=None),
                 last_commit=max((r['commit_time'] for r in database['commits']), default=None),
                 bytes=database.get('fingerprint', [[None, None]])[0][1],
                 aggregates=sum(len(r['aggregates']) for r in database['runs']),
                 slice_sets=len(database['slice_sets']), schema=database['schema'],
                 features=database['features'], code_changes=len(database['code_changes'])),
            '只读索引聚合；不读取 counter_values/raw_counter_dumps。复制库与生产 run_id 去重。')
        for row in database['commits']:
            p = 'RTL' if row.get('repo_key', 'xiangshan-rtl') == 'xiangshan-rtl' else 'GEM5'
            if not is_paper:
                p = platform
            commit_maps[p][row['commit_sha']] = {**commit_maps[p].get(row['commit_sha'], {}), **row}
        changes = {r['change_id']: r for r in database['code_changes']}
        curated.extend((r, changes.get(r['change_id'], {})) for r in database['run_transitions'])
        for r in database['runs']:
            p = ('RTL' if r.get('platform') == 'xiangshan-rtl' else 'GEM5') if is_paper else platform
            exp = json.loads(r['experiment_json'])
            meta = commit_maps[p].get(r['commit_sha'], {})
            metrics = [_metric(a) for a in r['aggregates']]
            subset = (exp.get('score_coverage') in ('0.3c', '0.1c') or
                      exp.get('scope') in ('subset_only', 'subset_estimate') or
                      (r['run_id'].startswith('paperflow') and 'off-' not in r['run_id']))
            if is_paper and r['run_id'].startswith('paperflow'):
                # Candidate benchmark CPIs use a smaller point set than OFF;
                # only the explicit recorded common-point transitions may compare them.
                subset = 'v1-' in r['run_id'] or 'v2-' in r['run_id']
            observed_subset = (not any(m['level'] == 'suite' for m in metrics) and
                               not r['run_id'].startswith('paperflow'))
            incomplete = any((m['coverage_weight'] is not None and m['coverage_weight'] < .999999)
                             or m['status'] != 'valid' for m in metrics if m['level'] == 'benchmark')
            subset = subset or observed_subset or incomplete or bool(exp.get('ci_failed_points'))
            # Keep only metadata consumed by comparisons/provenance. Some source
            # experiments embed tens of thousands of checkpoint filenames.
            metadata_keys = ('actions_run_id', 'benchmark_type', 'build_options', 'checkpoint_identity',
                'checkpoint_profile', 'checkpoint_list_sha256', 'comparison_label', 'comparison_status',
                'comparison_conditions', 'comparison_condition_note', 'score_coverage', 'score_publication_status',
                'emulator', 'warmup', 'max_instr', 'max_cycles', 'dram_config', 'dram_frequency_mhz',
                'cpu_frequency_mhz', 'workflow', 'scope', 'ci_failed_points', 'observed_emulators', 'ci_conclusion')
            small_exp = {k: exp[k] for k in metadata_keys if k in exp}
            group = ident([p, r['config'], r['comparison_key'], r['slice_set_id'], r['score_formula_version']])
            put(dict(run_id=r['run_id'], source_id=source_id, platform=p, config=r['config'],
                     group_key=group, dataset=exp.get('comparison_label', r['slice_set_id']),
                     commit_sha=r['commit_sha'], date=meta.get('commit_time', r['snapshot_at'])[:10],
                     observed_at=r['snapshot_at'], title=meta.get('subject', ''),
                     scope_kind='paper_experiment' if r['run_id'].startswith('paperflow') else
                         'observed_subset' if observed_subset else 'ci_profile',
                     subset_only=int(bool(subset)), conditions_status=exp.get('comparison_status') or
                     ('verified' if exp.get('warmup') is not None and exp.get('max_instr') is not None else 'unknown'),
                     source_uri=r['source_uri'], metadata_json=dumps(dict(status=r['status'], experiment=small_exp,
                       experiment_sha256=hashlib.sha256(r['experiment_json'].encode()).hexdigest(),
                       comparison_key=r['comparison_key'], slice_set_id=r['slice_set_id'],
                       score_formula=r['score_formula_version']))), metrics)
    for inv in snapshot['production']['inventory']:
        manifest = inv['manifest']
        _source(c, 'node030:' + inv['path'], snapshot['production']['snapshot_at'], manifest.get('run_count', 0),
                dict(files=inv['files'], manifest=manifest, update_summary=inv.get('update_summary'),
                     first_commit=min((r['commit_time'] for r in manifest.get('commits', [])), default=None),
                     last_commit=max((r['commit_time'] for r in manifest.get('commits', [])), default=None)),
                '导出覆盖与数据库覆盖不同；重叠 run 不重复计数。gem5-weekly 是导入回执，不是新增测量。')
    for export in snapshot['production']['exports']:
        source_id = _source(c, 'node030:' + export['path'], snapshot['production']['snapshot_at'], len(export['runs']),
                            dict(dataset=export['dataset'],
                                 first_commit=min((r['commit_time'] for r in export['commits']), default=None),
                                 last_commit=max((r['commit_time'] for r in export['commits']), default=None)),
                            '数据库外的历史 score JSON；missing_archive 不等于缺失分数，也不等于已核实 CI。')
        meta = {m['commit_sha']: m for m in export['commits']}
        for r in export['runs']:
            epoch = datetime.fromisoformat(meta.get(r['commit_sha'], {}).get('commit_time', r['snapshot_at']).replace('Z', '+00:00')).timestamp()
            era, note = 0, ''
            for archive in snapshot['archives']:
                if archive['platform'] != 'GEM5' or '/weekly/' not in archive['path']:
                    continue
                label = 'ideal' if r['config'] == 'idealkmhv3' else 'default'
                stream_info = archive.get('streams', {}).get(label + '/spec06/gcc', {})
                era = sum(epoch >= boundary for boundary in stream_info.get('boundaries', []))
                source_record = next((record for record in archive['records']
                    if record['commit'] == r['commit_sha'] and record['group'] == label + '/spec06/gcc'), None)
                if source_record:
                    note = source_record.get('stream', {}).get('note', '')
            metrics = []
            for a in r.get('scores', []):
                metrics.append(_metric(dict(object_id=a['object_id'], level='suite' if a['object_id'].startswith('SPEC') else 'benchmark',
                    metric_id='score_per_ghz' if a['object_id'].startswith('SPEC') else 'score',
                    formula_version='published-export-score', **{k: a.get(k) for k in ('value', 'status')},
                    coverage_weight=a.get('minimum_coverage'))))
            _summaries(metrics, 'geomean29-export/v1')
            group = ident(['GEM5', 'weekly-export', r['config'], 'spec06/gcc', era])
            put(dict(run_id=r['run_id'], source_id=source_id, platform='GEM5', config=r['config'],
                     group_key=group, dataset=export['dataset']['label'], commit_sha=r['commit_sha'],
                     date=meta.get(r['commit_sha'], {}).get('commit_time', r['snapshot_at'])[:10],
                     observed_at=r['snapshot_at'], title=meta.get(r['commit_sha'], {}).get('subject', ''),
                     scope_kind='archive_score', subset_only=int(any(word in note.lower() for word in ('failed','partial','inaccurate'))),
                     conditions_status='unknown', source_uri=r['source_uri'],
                     metadata_json=dumps(dict(status=r['status'], stream_note=note,
                                              archive_group='weekly/spec06/gcc/era' + str(era)))), metrics)
    for archive in snapshot['archives']:
        source_id = _source(c, archive['path'], archive['snapshot_at'], len(archive['records']),
            dict(files=len(archive['fingerprint']), metadata_entries=archive['metadata_entries'],
                 metadata_commits=archive['metadata_commits'],
                 first_commit=min((datetime.fromtimestamp(r['metadata']['date'], timezone.utc).isoformat()
                     for r in archive['records'] if r['metadata']), default=None),
                 last_commit=max((datetime.fromtimestamp(r['metadata']['date'], timezone.utc).isoformat()
                     for r in archive['records'] if r['metadata']), default=None),
                 streams=archive.get('streams', {}),
                 groups=dict((g, sum(r['group'] == g for r in archive['records'])) for g in
                             sorted({r['group'] for r in archive['records']}))),
            '元数据事件数、唯一 commit 数和配置得分文件数分别统计；未知条件仅用于诊断关联。')
        for r in archive['records']:
            meta = r['metadata'] or {}
            config, suite, compiler = r['group'].split('/')
            config = {'default': 'kmhv3' if archive['platform'] == 'GEM5' else 'DefaultConfig',
                      'ideal': 'idealkmhv3'}.get(config, config)
            stream = r.get('stream', {})
            group = ident([source_id, r['group'], stream.get('era', 0)])
            metrics = [_metric(dict(object_id=n, level='benchmark', metric_id='score',
                                    formula_version='json-published-score/v1', value=a.get('score'),
                                    status='valid' if positive(a.get('score')) else 'missing'))
                       for n, a in r['scores'].items() if isinstance(a, dict)]
            if suite == 'spec06':
                _summaries(metrics, 'geomean29-json/v1')
            epoch = meta.get('date')
            fallback = commit_maps[archive['platform']].get(r['commit'][:40], {})
            partial = any(word in stream.get('note', '').lower() for word in ('failed', 'partial', 'inaccurate'))
            put(dict(run_id='json:' + ident(r['path']), source_id=source_id, platform=archive['platform'], config=config,
                     group_key=group, dataset=r['group'], commit_sha=r['commit'][:40],
                     date=datetime.fromtimestamp(epoch, timezone.utc).date().isoformat() if epoch else fallback.get('commit_time', '')[:10],
                     observed_at='', title=(commit_maps[archive['platform']].get(r['commit'][:40], {}).get('subject')
                         if 'performance test' in meta.get('title', '').lower() else None) or meta.get('title', ''),
                     scope_kind='archive_score', subset_only=int(partial),
                     conditions_status='unknown', source_uri=r['path'],
                     metadata_json=dumps(dict(status='score_only', stream=stream,
                                              archive_group=str(Path(archive['path']).parts[-4]) + '/' + suite + '/' + compiler + '/era' + str(stream.get('era', 0)),
                                              commit_label=r['commit'], metadata_missing=not bool(meta)))), metrics)
    return runs, commit_maps, curated


def paired_metrics(base, target):
    left = {(m['name'], m['level'], m['metric'], m['formula']): m for m in base}
    result = []
    for b in target:
        a = left.get((b['name'], b['level'], b['metric'], b['formula']))
        if not a or a['status'] != 'valid' or b['status'] != 'valid':
            continue
        # Missing/changed coverage cannot silently become a measured speedup.
        if a['coverage_weight'] is not None and b['coverage_weight'] is not None and not math.isclose(
                a['coverage_weight'], b['coverage_weight'], rel_tol=1e-6, abs_tol=1e-8):
            continue
        if a['total_members'] != b['total_members'] or a['valid_members'] != b['valid_members']:
            continue
        delta = gain(a['value'], b['value'], b['metric'])
        if delta is not None:
            result.append(dict(name=b['name'], benchmark=b['benchmark'], level=b['level'],
                               metric=b['metric'], delta_pct=delta, base_value=a['value'], target_value=b['value']))
    return result


def transitions(c, runs, commits, curated):
    groups = defaultdict(dict)
    for run, metrics in runs.values():
        if run['scope_kind'] == 'paper_experiment' or not run['date']:
            continue
        representatives = groups[run['group_key']]
        old = representatives.get(run['commit_sha'])
        quality = lambda pair: (sum(m['status'] == 'valid' for m in pair[1]), pair[0]['observed_at'], pair[0]['run_id'])
        if old is None or quality((run, metrics)) > quality(old):
            representatives[run['commit_sha']] = (run, metrics)
    overrides = {(t['base_run_id'], t['target_run_id']): (t, change) for t, change in curated}
    seen = set()
    for group in groups.values():
        ordered = sorted(group.values(), key=lambda pair: (pair[0]['date'],
                         commits[pair[0]['platform']].get(pair[0]['commit_sha'], {}).get('commit_time', ''), pair[0]['run_id']))
        for a, b in zip(ordered, ordered[1:]):
            _transition(c, a, b, commits, overrides.get((a[0]['run_id'], b[0]['run_id'])))
            seen.add((a[0]['run_id'], b[0]['run_id']))
    for key, override in overrides.items():
        if key not in seen and key[0] in runs and key[1] in runs:
            _transition(c, runs[key[0]], runs[key[1]], commits, override)


def _transition(c, a, b, commits, override=None):
    left, lm = a
    right, rm = b
    relation, changes = revision_range(left['commit_sha'], right['commit_sha'], commits[right['platform']])
    paths = sorted({p for change in changes for p in change.get('paths', [])})
    titles = [change['subject'] for change in changes]
    primary, subsystems, kind = classify(paths, ' '.join(titles) or right['title'])
    count = len(changes) if relation != 'adjacent_diagnostic' else None
    title = right['title'] if count == 1 else f'区间 {count if count is not None else "未知"} commits → {right["title"]}'
    scope = 'single_commit' if count == 1 else 'range'
    status = ('archive_conditions_unknown' if right['scope_kind'] == 'archive_score' else
              'historical_provisional' if right['conditions_status'] != 'verified' or left['conditions_status'] != 'verified'
              else 'same_profile_history')
    paired = paired_metrics(lm, rm)
    subset = left['subset_only'] or right['subset_only']
    evidence = dict(base_source=left['source_uri'], target_source=right['source_uri'],
                    conditions_status=[left['conditions_status'], right['conditions_status']],
                    causal_attribution=False, comparison='same group + formula + valid aggregate + unchanged coverage')
    tid = ident([left['run_id'], right['run_id']])
    delta = {m['name']: m['delta_pct'] for m in paired if m['level'] == 'suite'}
    matched_benchmarks = {m['name'] for m in paired if m['level'] == 'benchmark' and m['metric'] == 'score'}
    if not set(BENCHMARKS) <= matched_benchmarks:
        delta = {}
    evidence['paired_benchmark_count'] = len(matched_benchmarks & set(BENCHMARKS))
    if override:
        t, change = override
        evidence['curated_transition_id'] = t['transition_id']
        evidence['curated_comparability_status'] = t['comparability_status']
        primary = change.get('primary_subsystem', primary)
        primary = ALIASES.get(primary, primary)
        subsystems = json.loads(change.get('subsystems_json', dumps(subsystems)))
        subsystems = sorted(set(ALIASES.get(s, s) for s in subsystems))
        kind = change.get('change_kind', kind)
        title = change.get('title', title)
        scope = change.get('scope_kind', scope)
        if t['comparability_status'] == 'partial_coverage':
            subset, scope, status = 1, 'common_measured_subset', 'subset_only'
            # Full OFF and subset ON aggregates must never be compared directly.
            paired = []
            for label in ('top_pos_workloads_json', 'top_neg_workloads_json'):
                for m in json.loads(t[label]):
                    paired.append(dict(name=m['workload'], benchmark=benchmark(m['workload']),
                         level='workload', metric='weighted_cpi', delta_pct=100 * m['rel_gain'],
                         base_value=m['base_cpi'], target_value=m['target_cpi']))
            delta = {'SPEC2006': 100 * t['suite_rel_gain']} if t['suite_rel_gain'] is not None else {}
            evidence['scope'] = '29 common measured points; no full CI signoff'
        evidence['feature_key'] = change.get('feature_key')
    if not paired and not delta:
        status = 'no_comparable_metrics'
    if right['scope_kind'] == 'archive_score' and any(s in right['title'].lower() for s in
            ('use gcc', 'update checkpoint', 'fix checkpoint', 'new checkpoint', 'redirect h checkpoint')):
        status = 'dataset_change'
    cases = [m for m in paired if m['level'] != 'suite' and m['metric'] != 'weighted_cpi']
    if not cases:
        cases = [m for m in paired if m['level'] != 'suite']
    _insert(c, 'feature_transitions', dict(transition_id=tid, platform=right['platform'], config=right['config'],
        group_key=right['group_key'], base_run_id=left['run_id'], target_run_id=right['run_id'],
        base_commit=left['commit_sha'], target_commit=right['commit_sha'], date=right['date'], title=title,
        primary_subsystem=primary, subsystems_json=dumps(subsystems), change_kind=kind, scope_kind=scope,
        subset_only=int(subset), comparability_status=status, relation=relation, commit_count=count,
        commits_json=dumps([dict(sha=m['commit_sha'], title=m['subject']) for m in changes]), paths_json=dumps(paths),
        label_source='curated_code_analysis' if override else 'dashboard_path_rules_refined+PR_title',
        delta_spec06_pct=delta.get('SPEC2006'), delta_specint_pct=delta.get('SPECint2006'),
        delta_specfp_pct=delta.get('SPECfp2006'),
        top_positive_json=dumps(sorted((m for m in cases if m['delta_pct'] > 0), key=lambda m: -m['delta_pct'])[:5]),
        top_negative_json=dumps(sorted((m for m in cases if m['delta_pct'] < 0), key=lambda m: m['delta_pct'])[:5]),
        evidence_json=dumps(evidence)))
    for item in paired:
        _insert(c, 'transition_workloads', dict(transition_id=tid, **item))


def headroom(c, runs):
    groups = defaultdict(dict)
    for run, metrics in runs.values():
        if run['platform'] != 'GEM5' or run['config'] not in ('kmhv3', 'idealkmhv3'):
            continue
        meta = json.loads(run['metadata_json'])
        if run['scope_kind'] == 'archive_score':
            key = ['archive', meta['archive_group'], run['commit_sha']]
        else:
            exp = meta['experiment']
            key = ['profile', meta['slice_set_id'], meta['score_formula'], run['commit_sha'],
                   {k: exp.get(k) for k in ('warmup', 'max_instr', 'cpu_frequency_mhz', 'dram_config')}]
        groups[ident(key)][run['config']] = (run, metrics)
    for pair_id, group in groups.items():
        if set(group) != {'kmhv3', 'idealkmhv3'}:
            continue
        (base, bm), (ideal, im) = group['kmhv3'], group['idealkmhv3']
        for m in paired_metrics(bm, im):
            if m['level'] == 'benchmark' and m['metric'] == 'score' and m['name'] in BENCHMARKS:
                _insert(c, 'ideal_headroom', dict(pair_id=pair_id, benchmark=m['name'], date=base['date'],
                    dataset=base['dataset'], base_run_id=base['run_id'], ideal_run_id=ideal['run_id'],
                    base_score=m['base_value'], ideal_score=m['target_value'], gap_pct=m['delta_pct'],
                    comparability_status='archive_conditions_unknown' if base['scope_kind'] == 'archive_score'
                    else 'matched_commit_profile_runtime'))


def experiment_transitions(c, summary):
    """Supplement curated top-five cases with all common-point summary results."""
    for transition in summary['transitions']:
        before, after = transition['before'], transition['after']
        base = summary['variants'][before]
        target = summary['variants'][after]
        row = c.execute('SELECT * FROM feature_transitions WHERE base_run_id=? AND target_run_id=?',
                        (base['run_id'], target['run_id'])).fetchone()
        if row is None:
            continue
        evidence = json.loads(row['evidence_json'])
        evidence.update(common_scope_points=transition['common_scope_points'], measured_points=transition['points'],
                        total_profile_points=summary['variants']['off']['measured_points'])
        target_points = {p['id']: p for p in target['tiers'][-1]['contributions']}
        base_points = ({p['id']: p for p in base['tiers'][-1]['contributions']} if before != 'off' else {})
        cases = []
        for point_id in transition['common_scope_points']:
            p = target_points[point_id]
            bv = base_points[point_id]['after_cpi'] if before != 'off' else p['before_cpi']
            tv = p['after_cpi']
            cases.append(dict(name=p['workload'], benchmark=p['benchmark'], level='workload',
                              metric='weighted_cpi', delta_pct=gain(bv, tv, 'weighted_cpi'), base_value=bv, target_value=tv))
        c.execute('DELETE FROM transition_workloads WHERE transition_id=?', (row['transition_id'],))
        for item in cases:
            _insert(c, 'transition_workloads', dict(transition_id=row['transition_id'], **item))
        metrics = transition['metrics']
        c.execute('UPDATE feature_transitions SET date=?,title=?,delta_spec06_pct=?,delta_specint_pct=?,'
                  'delta_specfp_pct=?,evidence_json=?,top_positive_json=?,top_negative_json=? WHERE transition_id=?',
            (summary['generated_at'][:10], f'Hawkeye {before} → {after} (29/145 common measured points)',
             100 * metrics['delta_spec06'], 100 * metrics['delta_specint'], 100 * metrics['delta_specfp'],
             dumps(evidence), dumps(sorted((m for m in cases if m['delta_pct'] > 0), key=lambda m:-m['delta_pct'])[:5]),
             dumps(sorted((m for m in cases if m['delta_pct'] < 0), key=lambda m:m['delta_pct'])[:5]), row['transition_id']))


def rows(c, query, parameters=()):
    return [dict(r) for r in c.execute(query, parameters)]


def latest_gaps(c):
    # Prefer the latest directly matched production profile to old score-only exports.
    candidates = rows(c, "SELECT * FROM ideal_headroom ORDER BY "
                     "(comparability_status='matched_commit_profile_runtime') DESC,date DESC,pair_id")
    chosen = {}
    for row in candidates:
        chosen.setdefault(row['benchmark'], row)
    return sorted(chosen.values(), key=lambda r: -r['gap_pct'])


def eligible(c, since, as_of, subsystem=None):
    values = rows(c, 'SELECT * FROM feature_transitions WHERE date BETWEEN ? AND ? '
                  'AND delta_spec06_pct IS NOT NULL AND subset_only=0 '
                  "AND comparability_status NOT IN ('dataset_change','no_comparable_metrics') "
                  "AND config IN ('kmhv3','DefaultConfig') ORDER BY date,transition_id", (since, as_of))
    if subsystem:
        values = [r for r in values if subsystem in json.loads(r['subsystems_json'])]
    # Score-only copies of exactly the same before/after vectors are aliases,
    # including duplicate nightly/weekly PR records. Keep the richer source first.
    values.sort(key=lambda r: (r['comparability_status'] == 'archive_conditions_unknown', r['transition_id']))
    unique, seen = [], set()
    for r in values:
        vector = rows(c, "SELECT name,base_value,target_value FROM transition_workloads WHERE transition_id=? "
                      "AND level='benchmark' AND metric='score' ORDER BY name", (r['transition_id'],))
        key = ident([r['platform'], r['config'], r['base_commit'], r['target_commit'], vector])
        if key not in seen:
            unique.append(r)
            seen.add(key)
    return unique


def sensitivity(c, since, as_of, threshold):
    groups = defaultdict(list)
    # Include workload-only runs as well as published benchmark scores. Exclude
    # partial experiments and ideal/SMT configurations from the guardrail prior.
    ts = rows(c, 'SELECT * FROM feature_transitions WHERE date BETWEEN ? AND ? '
              "AND config IN ('kmhv3','DefaultConfig') AND comparability_status NOT IN "
              "('no_comparable_metrics','subset_only','dataset_change')",
              (since, as_of))
    seen = set()
    for t in sorted(ts, key=lambda r: (r['comparability_status'] == 'archive_conditions_unknown', r['transition_id'])):
        for m in rows(c, "SELECT * FROM transition_workloads WHERE transition_id=? "
                      "AND (metric='score' OR metric='equivalent_ipc')", (t['transition_id'],)):
            if m['level'] == 'suite' or m['benchmark'] not in BENCHMARKS:
                continue
            sample = [t['platform'], t['config'], t['base_commit'], t['target_commit'],
                      m['name'], m['level'], m['metric'], m['base_value'], m['target_value']]
            key = ident(sample)
            if key in seen:
                continue
            seen.add(key)
            for subsystem in json.loads(t['subsystems_json']):
                groups[(t['platform'], t['config'], t['group_key'], subsystem,
                        m['name'], m['benchmark'], m['level'], m['metric'], t['subset_only'])].append(m['delta_pct'])
    gaps = {r['benchmark']: r['gap_pct'] for r in latest_gaps(c)}
    for key, deltas in groups.items():
        platform, config, group, subsystem, name, bm, level, metric, subset = key
        _insert(c, 'workload_sensitivity', dict(platform=platform, config=config, group_key=group,
            subsystem=subsystem, name=name, benchmark=bm, level=level, metric=metric,
            threshold_pct=threshold, transitions=len(deltas), significant_count=sum(abs(d) > threshold for d in deltas),
            positive_count=sum(d > threshold for d in deltas), negative_count=sum(d < -threshold for d in deltas),
            mean_abs_pct=sum(abs(d) for d in deltas)/len(deltas), mean_signed_pct=sum(deltas)/len(deltas),
            worst_pct=min(deltas), best_pct=max(deltas), ideal_gap_pct=gaps.get(bm) if platform == 'GEM5' else None,
            reliability='diagnostic_association' if len(deltas) >= 3 else 'low_sample',
            scope_kind='observed_subset' if subset else 'profile_or_archive', subset_only=subset))


def _decoded(t):
    return {k[:-5] if k.endswith('_json') else k: json.loads(v) if k.endswith('_json') else v
            for k, v in t.items()}


def sentinel_rows(c, subsystem):
    return rows(c, 'SELECT * FROM workload_sensitivity WHERE subsystem=? '
                'ORDER BY negative_count DESC,significant_count DESC,mean_abs_pct DESC,transitions DESC', (subsystem,))


def materialize(path, snapshot, as_of=None, threshold=1.0):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Build beside the destination, then atomically replace only this derived KB.
    staging = path.with_name(path.name + '.building')
    if staging.exists():
        staging.unlink()
    since, as_of = window(as_of)
    with closing(sqlite3.connect(staging)) as c:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
        c.executemany('INSERT INTO kb_meta VALUES (?,?)', [('schema_version', 'xs-history/v1'),
            ('built_at', history_sources.stamp()), ('since', since), ('as_of', as_of),
            ('threshold_pct', str(threshold)), ('simulation_count', '0')])
        runs, commits, curated = normalize(c, snapshot)
        transitions(c, runs, commits, curated)
        if snapshot.get('experiment_summary'):
            experiment_transitions(c, snapshot['experiment_summary'])
        from . import feature_db
        feature_db.build(c, snapshot)
        headroom(c, runs)
        sensitivity(c, since, as_of, threshold)
        for subsystem in SUBSYSTEMS:
            cases = eligible(c, since, as_of, subsystem)
            _insert(c, 'subsystem_pitfalls', dict(subsystem=subsystem, since=since, as_of=as_of,
                wins_json=dumps([_decoded(t) for t in sorted((t for t in cases if t['delta_spec06_pct'] > 0),
                                 key=lambda r: -r['delta_spec06_pct'])[:5]]),
                regressions_json=dumps([_decoded(t) for t in sorted((t for t in cases if t['delta_spec06_pct'] < 0),
                                        key=lambda r: r['delta_spec06_pct'])[:5]]),
                sentinels_json=dumps(sentinel_rows(c, subsystem)[:20]),
                notes='混合区间标签表示共现；各 profile/平台分开计数。阈值是实用幅度，重复运行噪声未估计。'))
        from .baseline_context import enrich_in_place
        enrich_in_place(c)
        c.commit()
        if c.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('Derived KB foreign key check failed')
        summary = dict(database=str(path), since=since, as_of=as_of, simulation_count=0,
            counts={table: c.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] for table in
                ('data_sources', 'history_runs', 'feature_transitions', 'workload_history',
                 'transition_workloads', 'workload_sensitivity', 'ideal_headroom', 'subsystem_pitfalls',
                 'feature_catalog', 'feature_evidence')})
    staging.replace(path)
    summary['bytes'] = path.stat().st_size
    return summary


def prior(c, subsystem):
    row = c.execute('SELECT * FROM subsystem_pitfalls WHERE subsystem=?', (subsystem,)).fetchone()
    if row is None:
        raise ValueError(f'未知子系统：{subsystem}; 可用：{", ".join(SUBSYSTEMS)}')
    result = _decoded(dict(row))
    result['subset_cases'] = [_decoded(r) for r in rows(c,
        'SELECT * FROM feature_transitions WHERE date BETWEEN ? AND ? AND subset_only=1 '
        'AND delta_spec06_pct IS NOT NULL ORDER BY ABS(delta_spec06_pct) DESC',
        (result['since'], result['as_of'])) if subsystem in json.loads(r['subsystems_json'])][:10]
    result['ideal_headroom'] = latest_gaps(c)[:10]
    result['ideal_scope'] = 'whole_ideal_config; not a subsystem-specific or guaranteed attainable bound'
    result['features_without_measured_transition'] = []
    measured_features = {json.loads(r['evidence_json']).get('feature_key') for r in
                         rows(c, 'SELECT evidence_json FROM feature_transitions')}
    for source in rows(c, 'SELECT coverage_json FROM data_sources'):
        for f in json.loads(source['coverage_json']).get('features', []):
            if f['primary_subsystem'] == subsystem and f['feature_key'] not in measured_features:
                result['features_without_measured_transition'].append(f)
    from .feature_db import prior_context
    result.update(prior_context(c, subsystem))
    return result


def workload(c, name):
    name = canonical(name)
    meta = dict(c.execute('SELECT key,value FROM kb_meta'))
    points = rows(c, 'SELECT r.platform,r.config,r.group_key,r.dataset,r.commit_sha,r.date,r.title,'
                 'r.scope_kind,r.subset_only,r.conditions_status,h.* FROM workload_history h '
                 'JOIN history_runs r USING(run_id) WHERE (h.name=? OR h.benchmark=?) '
                 'AND r.date BETWEEN ? AND ? ORDER BY r.group_key,r.date,r.run_id',
                 (name, name, meta['since'], meta['as_of']))
    sensitive = rows(c, 'SELECT * FROM workload_sensitivity WHERE name=? OR benchmark=? '
                      'ORDER BY significant_count DESC,mean_abs_pct DESC', (name, name))
    from .feature_db import workload_context
    context = workload_context(c, name)
    return dict(name=name, since=meta['since'], as_of=meta['as_of'], points=points,
                **context,
                sensitivity=sensitive,
                ideal_headroom=[r for r in latest_gaps(c) if r['benchmark'] == benchmark(name)],
                note='趋势按 group_key/metric 分开；转折关联整个提交区间，不证明标题 PR 的因果效果。')


def targets(c, subsystem, budget=29):
    if budget < len(BENCHMARKS):
        raise ValueError('29-BM 全覆盖要求 budget >= 29')
    from .feature_db import target_layers
    result = target_layers(c, subsystem)
    stats = sentinel_rows(c, subsystem)
    extras = []
    for r in stats:
        if r['level'] == 'workload' and r['name'] not in BENCHMARKS and r['name'] not in [e['name'] for e in extras]:
            extras.append(r)
    return dict(subsystem=subsystem, budget=budget, benchmark_count=len(result['targets']), **result,
                extra_workloads=extras[:max(0, budget-29)],
                note='预算单位为 benchmark / 追加 workload；不是切片数。高敏、回归标签可重叠；仍须执行正式点集审核。')


def rank_experiment(c, summary, subsystem):
    meta = dict(c.execute('SELECT key,value FROM kb_meta'))
    population = eligible(c, meta['since'], meta['as_of'], subsystem)
    cohorts = defaultdict(list)
    for t in population:
        cohorts[(t['platform'], t['config'], t['comparability_status'])].append(t)
    variants = []
    for name, variant in summary['variants'].items():
        if variant['metrics'].get('delta_spec06') is None:
            continue
        delta = 100 * variant['metrics']['delta_spec06']
        cohort_rows = []
        for (platform, config, status), ts in sorted(cohorts.items()):
            ordered = sorted(ts, key=lambda t: abs(t['delta_spec06_pct'] - delta))
            cohort_rows.append(dict(platform=platform, config=config, comparability_status=status,
                count=len(ts), descriptive_percentile=100 * sum(t['delta_spec06_pct'] <= delta for t in ts)/len(ts),
                directly_comparable=False, closest=[_decoded(t) for t in ordered[:3]]))
        ratios = variant['tiers'][-1].get('benchmark_ratios', {}) if variant.get('tiers') else {}
        variants.append(dict(variant=name, measured_points=variant['measured_points'],
            scope_kind='common_measured_subset', subset_only=True, full_signoff=variant['full_signoff'],
            delta_spec06_pct=delta, delta_specint_pct=100 * variant['metrics']['delta_specint'],
            delta_specfp_pct=100 * variant['metrics']['delta_specfp'], historical_cohorts=cohort_rows,
            benchmark_deltas_pct={b: 100 * (1/r - 1) for b, r in ratios.items()},
            stop_decision=variant['tiers'][-1].get('decision') if variant.get('tiers') else None))
    return dict(schema_version='xs-history-context/v1', generated_at=history_sources.stamp(),
        knowledge_database=c.execute('PRAGMA database_list').fetchone()[2],
        summary_sha256=hashlib.sha256(dumps(summary).encode()).hexdigest(),
        paper_id=summary['paper_id'], subsystem=subsystem, since=meta['since'], as_of=meta['as_of'],
        scope_kind='common_measured_subset', subset_only=True, simulation_count=0,
        full_signoff=summary['full_signoff'], variants=variants,
        transitions=[dict(before=t['before'], after=t['after'], points=t['points'],
                          metrics_pct={k + '_pct': 100*v for k, v in t['metrics'].items()}) for t in summary['transitions']],
        historical_prior=prior(c, subsystem), targets=targets(c, subsystem),
        interpretation='29-point Hawkeye subset vs historical profile changes: descriptive context only; '
                       'no pooled RTL/GEM5 rank, causal proof, full-profile gain, or acceptance.',
        adaptation_checks=summary.get('adaptation_checks'))


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(value) + '\n', encoding='utf-8')


def export_report(c, directory, config, build):
    """Compact data contract plus a factual Chinese Markdown report; no visuals."""
    directory.mkdir(parents=True, exist_ok=True)
    from .feature_db import export_manual
    export_manual(c, directory)
    since, as_of = build['since'], build['as_of']
    cases = eligible(c, since, as_of)
    sources = [_decoded(r) for r in rows(c, 'SELECT * FROM data_sources ORDER BY source_path')]
    gaps = latest_gaps(c)
    matrix = rows(c, 'SELECT * FROM workload_sensitivity ORDER BY significant_count DESC,mean_abs_pct DESC')
    overview = rows(c, 'SELECT platform,config,scope_kind,conditions_status,COUNT(*) runs,'
                    "MIN(NULLIF(date,'')) first_date,MAX(date) last_date FROM history_runs "
                    'GROUP BY platform,config,scope_kind,conditions_status')
    leaders = {}
    for platform in ('RTL', 'GEM5'):
        ts = [r for r in cases if r['platform'] == platform]
        leaders[platform] = dict(wins=[_decoded(r) for r in sorted((r for r in ts if r['delta_spec06_pct'] > 0),
                                        key=lambda r: -r['delta_spec06_pct'])[:10]],
                                regressions=[_decoded(r) for r in sorted((r for r in ts if r['delta_spec06_pct'] < 0),
                                               key=lambda r: r['delta_spec06_pct'])[:10]])
    # One row per benchmark AND profile: endpoints from different conditions are
    # never connected into an apparent long-term improvement.
    curves = []
    points = rows(c, 'SELECT r.platform,r.config,r.dataset,r.group_key,r.date,r.commit_sha,h.name,h.value '
                    'FROM workload_history h JOIN history_runs r USING(run_id) '
                    "WHERE h.level='benchmark' AND h.metric='score' AND h.status='valid' "
                    'AND h.value>0 AND r.date BETWEEN ? AND ? ORDER BY r.group_key,h.name,r.date,r.run_id', (since, as_of))
    grouped = defaultdict(list)
    for p in points:
        if p['name'] in BENCHMARKS:
            grouped[(p['platform'], p['config'], p['group_key'], p['name'])].append(p)
    for (platform, conf, group, bm), ps in grouped.items():
        curves.append(dict(platform=platform, config=conf, group_key=group, benchmark=bm,
            dataset=ps[0]['dataset'], observations=len(ps), first_date=ps[0]['date'], last_date=ps[-1]['date'],
            first_score=ps[0]['value'], last_score=ps[-1]['value'], delta_pct=gain(ps[0]['value'], ps[-1]['value'])))
    context = rank_experiment(c, json.loads(Path(config['experiment_summary']).read_text()), 'l2_cache_prefetch')
    _save(directory / 'history_context_hawkeye.json', context)
    _save(directory / 'history_kb_summary.json', dict(schema_version='xs-history-summary/v1', build=build,
          sources=sources, run_coverage=overview, leaderboards=leaders, ideal_headroom=gaps,
          benchmark_evolution=curves, sensitivity=matrix,
          subsystem_pitfalls=[_decoded(r) for r in rows(c, 'SELECT * FROM subsystem_pitfalls')]))
    fmt = lambda v: '未知' if v is None else f'{v:+.3f}%'
    lines = ['# 香山历史性能知识库：零新增仿真', '',
        f'构建时间：{history_sources.stamp()}；近半年窗口：**{since} 至 {as_of}**（按提交日期）。', '',
        f'独立知识库：`{build["database"]}`，{build["bytes"]/1048576:.2f} MiB。新增仿真 **0**。', '',
        f'生产投影快照：**{build.get("production_snapshot_at", "见 data_sources.snapshot_at")}**；'
        f'本次构建模式：`{build.get("source_mode", "materialize")}`。'
        '上游持续写入时使用已通过一致性校验的快照，不声明覆盖快照之后的更新。', '',
        '## 数据口径与可用结论', '',
        'RTL、GEM5、理想配置、SMT、编译器、profile、覆盖率均分组保存。SQL 使用每 run_id 的索引聚合；'
        '生产库仅以 `mode=ro&immutable=1`、`busy_timeout=5000` 无锁读取，抽取前后 stat 不一致即拒绝快照。'
        '未读 `counter_values` / `raw_counter_dumps`，未扫描 44GB 文件，未运行仿真。生产导出和复制库中重复 run_id 只保留一次。', '',
        '分数变化为 `100×(target/base−1)`；CPI 变化统一转成速度收益 `100×(base/target−1)`。'
        'SPEC06/INT/FP 优先取同公式发布聚合；只有完整 29/12/17 BM 时，JSON 才补几何平均。'
        '缺失、非正值、无效聚合以及成员数/覆盖率改变的比较不会补零。', '',
        '榜单是同组历史相关变化。`archive_conditions_unknown` 缺少正式运行条件，`historical_provisional` '
        '表示历史条件仍待核实；两者不能视为严格因果实验。标题只代表区间终点；多提交区间的完整提交和路径见数据库。'
        '同一前后提交及相同分数向量的镜像记录在榜单/敏感度中去重。', '',
        '## 数据源覆盖', '',
        '| 来源 | 记录数 | 快照时间 | 提交时间范围 | 口径 |', '|---|---:|---|---|---|']
    for s in sources:
        coverage = s['coverage']
        detail = ', '.join(f'{k}={coverage[k]}' for k in ('commits', 'runs', 'aggregates', 'files', 'metadata_entries', 'metadata_commits') if k in coverage)
        if isinstance(coverage.get('files'), list):
            detail = f'files={len(coverage["files"])}, exported_runs={coverage.get("manifest",{}).get("run_count",0)}'
        times = str(coverage.get('first_commit', '—')) + ' → ' + str(coverage.get('last_commit', '—'))
        lines.append(f'| `{s["source_path"]}` | {s["record_count"]} | {s["snapshot_at"]} | {times} | {detail} |')
    lines += ['', '生产 RTL commits 最早到 2026 年 3 月，而主线导出只保留其中一部分；'
              'GEM5 的 score-only 导出补齐数据库中缺少的老周测。内部文件数和用户预估不一致时按本次快照实数报告；'
              'metadata 事件、唯一提交、多个配置/套件文件不可相加为“独立 Feature 数”。', '',
              '| 平台/配置 | 证据范围 | 条件 | runs | 首日 | 末日 |', '|---|---|---|---:|---|---|']
    for r in overview:
        lines.append(f'| {r["platform"]}/{r["config"]} | {r["scope_kind"]} | {r["conditions_status"]} | '
                     f'{r["runs"]} | {r["first_date"]} | {r["last_date"]} |')
    lines += ['', '内部 JSON 的精确口径（元数据事件 / 唯一提交 / 实际得分文件）：', '']
    for s in sources:
        coverage = s['coverage']
        if 'metadata_entries' in coverage:
            lines.append(f'- `{s["source_path"]}`：**{coverage["metadata_entries"]} / '
                         f'{coverage["metadata_commits"]} / {s["record_count"]}**。')
    lines += ['', '`list.json`、`metadata.json`、`subset.json` 不计作性能记录。', '',
              '切分依据来自 `list.json.notes`：nightly GEM5 的 run 32806811619/32806811648，'
              'weekly GEM5 的 33130566198，以及 RTL 的 32559003217、28640316592、imported-15 等明确标记了 '
              'checkpoint 切换。边界两侧不生成 transition；失败点注释标为 subset_only。'
              '所有套件/编译器和分组计数、阶段注释完整保存在摘要 sources.coverage.streams 中。', '',
              '## 从历史中得到的决策线索', '']
    reversal = [r for r in cases if '#934' in r['title']]
    for r in sorted(reversal, key=lambda r:r['delta_spec06_pct']):
        lines.append(f'- `{r["base_commit"][:9]}→{r["target_commit"][:9]}`，{r["title"]}：'
                     f'ΔSPEC06 **{fmt(r["delta_spec06_pct"])}**（{r["comparability_status"]}）。')
    lines += ['','`#937` 是回滚恢复，不能作为可叠加的新收益。`#934` 的 score-only 异常中 hmmer、calculix、'
              'leslie3d 均大幅下降，说明前端/重定向变更必须保留计算型 BM 护栏，不能只看内存型压力点。'
              '异常幅度仍需在原档案内核实条件，当前知识库保留事实，不宣称机制已证明。', '']
    for r in sorted((r for r in cases if r['platform']=='GEM5' and r['comparability_status']=='same_profile_history'
                     and r['date'] >= '2026-11-01'), key=lambda r:r['date']):
        lines.append(f'- GEM5 {r["date"]} 同 profile 区间 ΔSPEC06 **{fmt(r["delta_spec06_pct"])}**：'
                     f'{r["title"]}。范围含 {r["commit_count"]} commits，不能将总收益归给终点 PR。')
    lines += ['', '部分 RTL 看似 +5% 的发布分数同时带有失败点或覆盖变化；完整覆盖榜已排除这些比较。'
              '它们仍可通过 workload 查询和 prior.subset_cases 检索，因此不会被误报成“没有历史数据”。', '',
              '理想配置最大的剩余空间集中在 ' + '、'.join(f'{r["benchmark"]}({fmt(r["gap_pct"])})' for r in gaps[:5]) +
              '。这与某次缓存改动的收益大小是不同问题；优先看自身机制与这些工作负载的关联，再选诊断点。', '']
    for platform, board in leaders.items():
        lines += ['', f'## {platform} 近半年收益与退化榜', '']
        for key, label in [('wins', '收益'), ('regressions', '退化')]:
            lines += [f'### {label}', '', '| 日期 | ΔSPEC06 | ΔINT | ΔFP | Feature/提交区间 | 标签 | profile | 证据 |',
                      '|---|---:|---:|---:|---|---|---|---|']
            for t in board[key]:
                title = t['title'].replace('|', '/')
                dataset = c.execute('SELECT dataset FROM history_runs WHERE run_id=?', (t['target_run_id'],)).fetchone()[0]
                lines.append(f'| {t["date"]} | {fmt(t["delta_spec06_pct"])} | {fmt(t["delta_specint_pct"])} | '
                    f'{fmt(t["delta_specfp_pct"])} | `{t["base_commit"][:9]}→{t["target_commit"][:9]}` {title} | '
                    f'{", ".join(t["subsystems"])} | {dataset} `{t["group_key"][:8]}` | '
                    f'{t["comparability_status"]}; {t["commit_count"]} commits |')
            if not board[key]:
                lines.append('| — | — | — | — | 无足够同组数据 | — | — | — |')
    lines += ['', '## 29-BM 演进与理想配置空间', '',
        '以下逐 BM 使用最近一组真实匹配 commit/profile/runtime 的 `idealkmhv3 / kmhv3`。'
        '这是整个理想配置的差距，不能宣称全部可由缓存或某单一模块实现。负差距原样保留。'
        'CLI 的 workload 查询与 JSON 摘要提供所有分组的历史点；此处演进端点优先选相同 profile 的最长 default 历史。', '',
        '| BM | 历史平台/数据集 | 端点日期 | 同组首分→末分 | 同组演进 | 理想差距 | 理想对照日期 |',
        '|---|---|---|---:|---:|---:|---|']
    gap_map = {r['benchmark']: r for r in gaps}
    for bm in BENCHMARKS:
        options = [r for r in curves if r['benchmark'] == bm and r['config'] == 'kmhv3']
        candidate = max(options, key=lambda r: (r['observations'], r['last_date'])) if options else None
        gap = gap_map.get(bm, {})
        lines.append(f'| {bm} | {candidate["platform"]+"/"+str(candidate["dataset"]) if candidate else "未知"} | '
            f'{candidate["first_date"]+"→"+candidate["last_date"] if candidate else "未知"} | '
            f'{str(candidate["first_score"])+"→"+str(candidate["last_score"]) if candidate else "未知"} | '
            f'{fmt(candidate["delta_pct"] if candidate else None)} | {fmt(gap.get("gap_pct"))} | {gap.get("date","未知")} |')
    lines += ['', '理想差距 Top：' + '；'.join(f'{r["benchmark"]} {fmt(r["gap_pct"])}' for r in gaps[:10]) + '。', '',
              '## Subsystem × Workload 敏感度', '',
              f'显著幅度采用 **|速度变化| > {dict(c.execute("SELECT key,value FROM kb_meta"))["threshold_pct"]}%**。'
              '分母为该 workload 有有效成对观测且区间触及该模块的次数，均值包括零变化。'
              '小于 3 次记 low_sample；未测重复噪声，因此“显著”只表示幅度阈值，不是统计置信度。'
              '多模块区间表示共现关联，不构成该模块的独立贡献；按 group_key 分层，RTL/GEM5 不合并。', '',
              '| 子系统 | 平台 | Workload/层级 | 阈值命中/观测 | 正/负 | 平均绝对变化 | 最差收益 | profile |',
              '|---|---|---|---:|---:|---:|---:|---|']
    for subsystem in SUBSYSTEMS:
        selected = [r for r in matrix if r['subsystem'] == subsystem][:4]
        for r in selected:
            lines.append(f'| {subsystem} | {r["platform"]} | {r["name"]}/{r["level"]} | '
                         f'{r["significant_count"]}/{r["transitions"]} | {r["positive_count"]}/{r["negative_count"]} | '
                         f'{r["mean_abs_pct"]:.3f}% | {fmt(r["worst_pct"])} | `{r["group_key"][:10]}` |')
    lines += ['', '## Hawkeye 在历史坐标系中的位置', '',
              'Hawkeye v1/v2 各只有 **29 common measured points / 145 全点**；29 个 BM 覆盖不等于全 profile 测量。'
              'OFF145 为完整对照；候选 Full signoff 均为 false。以下历史百分位只是各分层的描述位置，'
              '不能当作与全量历史 Feature 可直接比较的排名。', '',
              '| 变体 | ΔSPEC06 | ΔINT | ΔFP | 实测点数 |', '|---|---:|---:|---:|---:|']
    for v in context['variants']:
        lines.append(f'| {v["variant"]} | {fmt(v["delta_spec06_pct"])} | {fmt(v["delta_specint_pct"])} | '
                     f'{fmt(v["delta_specfp_pct"])} | {v["measured_points"]} |')
        for cohort in v['historical_cohorts']:
            lines.append(f'\n{v["variant"]} 在 {cohort["platform"]}/{cohort["config"]}/'
                         f'{cohort["comparability_status"]} 的 {cohort["count"]} 次相关历史变动中处于 '
                         f'{cohort["descriptive_percentile"]:.1f} 描述百分位（低→高，非等价比较）。\n')
    lines += ['', 'v2 只保留 L2 Hawkeye、L3 恢复 LRU。mcf 相对 v1 的 CPI、L3 demand MPKI 和 LLC 等待方向均改善；'
              'gobmk_nngs 的退化在 v1/v2 中保留，不能用 mcf 改善掩盖。milc 的局部正收益也不能外推到所有点。'
              '完整数值、停止决定、护栏与历史近邻见 `history_context_hawkeye.json`。', '',
              '## CLI 与复用', '', '```bash',
              'PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m xs_paper_flow history build',
              'python3 -m xs_paper_flow history prior --subsystem l2_cache_prefetch --json',
              'python3 -m xs_paper_flow history workload --name mcf --json',
              'python3 -m xs_paper_flow history targets --subsystem bpu --budget 29',
              'python3 -m xs_paper_flow history rank-experiment --summary /nfs/home/wujiabin/work/xs-paper-flow/experiments/hawkeye/mvp_summary.json --subsystem l2_cache_prefetch --json',
              '# 安装本包后同样支持：xs-hist prior --subsystem lsu', '```', '',
              '`build` 默认检查生产文件 stat 指纹，复用未变化投影；`--refresh` 强制重新只读抽取。'
              '生产源持续写入时，`build --offline` 使用之前通过一致性校验的稳定投影；其来源时间始终保留。'
              '物化结果始终全量重建，避免过期敏感度残留；离线查询只读本地 KB，不连接生产机。', '',
              '摘要契约：`history_kb_summary.json`；实验上下文：`history_context_hawkeye.json`。'
              '二进制数据库不纳入 Git。所有模块标签都是可审查的启发式或已有人工/代码分析标签。', '']
    (directory / 'history_kb_report.md').write_text('\n'.join(lines), encoding='utf-8')


def render(result, command):
    from . import feature_db
    if command in ('similar', 'catalog'):
        return feature_db.render(result, command)
    def pct(v):
        return '未知' if v is None else f'{v:+.3f}%'
    lines = [f'香山历史知识库 · {command}', '─' * 68]
    if command == 'build':
        lines += [f'知识库：{result["database"]}', f'窗口：{result["since"]} 至 {result["as_of"]}',
                  f'新增仿真：0；大小：{result["bytes"]/1048576:.1f} MiB']
        lines += [f'  {k}: {v:,}' for k, v in result['counts'].items()]
    elif command == 'prior':
        lines.append(f'子系统：{result["subsystem"]}；窗口 {result["since"]} 至 {result["as_of"]}')
        lines.append('第一梯队 · 干净单/小提交 Feature（核心参考）')
        for key, label in [('wins', '历史收益'), ('regressions', '历史踩坑')]:
            lines.append(label + '：')
            for f in result['clean_features'][key]:
                lines += feature_db.feature_lines(f)
            if not result['clean_features'][key]:
                lines.append('  无可用证据')
        lines.append('第二梯队 · 多提交大区间背景（仅作趋势参考）')
        for f in result['mixed_background']['features']:
            r = f['primary_result']
            lines.append(f'  {f["platform"]} {pct(r["delta_spec06_pct"])} {f["title"]}；'
                         f'{r["commit_count"]} commits；不可归因给单一 PR')
        lines.append('护栏哨兵：')
        lines += [f'  {r["platform"]} {r["name"]:20} 回退 {r["negative_count"]}/{r["transitions"]}；'
                  f'平均绝对变化 {r["mean_abs_pct"]:.2f}% [{r["group_key"][:8]}]' for r in result['sentinels'][:8]]
        if result['subset_cases']:
            lines.append('局部实验与不完整覆盖（单列）：')
            lines += [f'  {pct(t["delta_spec06_pct"])} {t["title"]} [{t["comparability_status"]}]'
                      for t in result['subset_cases'][:5]]
        lines.append('理想配置差距（整体配置空间）：')
        lines += [f'  {r["benchmark"]:20} {pct(r["gap_pct"])} {r["date"]}' for r in result['ideal_headroom']]
        lines.append(result['notes'])
    elif command == 'targets':
        lines.append(f'子系统 {result["subsystem"]}；29-BM 全覆盖；预算 {result["budget"]}')
        for key,label in [('core_sensitive','① 核心高敏靶点 Top 6'),('regression_sentinels','② 高危回归哨兵 Top 6'),
                          ('ideal_opportunities','③ 理想空间重点 Top 6'),('remaining_coverage','④ 其余保底覆盖点')]:
            lines.append(label+'：')
            for r in result['layers'][key]:
                if key=='ideal_opportunities':
                    text = f'理想差距 {pct(r["ideal_headroom"]["gap_pct"])}；{r["ideal_headroom"]["date"]}'
                elif key=='remaining_coverage':
                    text = '保底覆盖'
                else:
                    s = r['sensitivity_evidence'] if key=='core_sensitive' else r['guardrail_evidence']
                    text = (f'{s["platform"]}/{s["config"]}，均绝对波动 {s["mean_abs_pct"]:.2f}%，'
                            f'高敏率 {s["sensitivity_rate"]:.0%}，回归率 {s["regression_rate"]:.0%}，'
                            f'最差 {pct(s["worst_pct"])}，n={s["transitions"]}' +
                            ('（小样本）' if s['reliability']=='low_sample' else ''))
                lines.append(f'  {r["benchmark"]:16} {text}')
        lines.append('Top6角色可重叠；全部29个BM仍保底覆盖。'+result['ranking'])
        lines.append(result['note'])
    elif command == 'workload':
        lines.append(f'{result["name"]}；窗口 {result["since"]} 至 {result["as_of"]}；历史点 {len(result["points"]):,}')
        card = result['current_card']
        lines.append(f'现状名片（{card["date"] or "未知日期"}）：kmhv3={card["kmhv3_score"]}，'
                     f'idealkmhv3={card["idealkmhv3_score"]}，理想空间={pct(card["ideal_gap_pct"])}')
        lines.append(f'近半年同组总涨跌 {pct(card["same_group_change_pct"])}；'
                     f'{card["same_group_first_date"]} → {card["same_group_last_date"]}')
        lines.append('干净单/小提交引发的显著涨跌 PR：')
        lines += [f'  {t["date"]} {t["platform"]} {pct(t["delta_pct"])} {t["title"]} '
                  f'[{t["granularity"]}; {t["comparability_status"]}{"; 子集" if t["subset_only"] else ""}]'
                  for t in result['clean_turning_points'][:12]]
        lines.append('其他去重历史拐点：')
        lines += [f'  {t["date"]} {t["platform"]} {pct(t["delta_pct"])} {t["title"]} '
                  f'[{t["granularity"]}{"; 子集" if t["subset_only"] else ""}]'
                  for t in result['turning_points'] if t['granularity'] not in ('clean_single','clean_small')][:5]
        lines.append('敏感模块：')
        lines += [f'  {r["subsystem"]:24} {r["platform"]} {r["name"]} '
                  f'{r["significant_count"]}/{r["transitions"]} 次超过 {r["threshold_pct"]}% '
                  f'[{r["reliability"]}]' for r in result['sensitivity'][:10]]
        lines.append(result['note'])
    else:
        lines.append(f'{result["paper_id"]}：29 点子集，full_signoff={result["full_signoff"]}')
        lines += [f'  {v["variant"]}: SPEC06 {pct(v["delta_spec06_pct"])}；'
                  f'INT {pct(v["delta_specint_pct"])}；FP {pct(v["delta_specfp_pct"])}' for v in result['variants']]
        lines.append(result['interpretation'])
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description='零仿真香山历史知识库')
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('build', 'prior', 'workload', 'targets', 'rank-experiment', 'similar', 'catalog', 'web', 'enrich-context', 'assess', 'revival'):
        p = sub.add_parser(command)
        p.add_argument('--db', type=Path, default=ROOT / 'data/history_knowledge.sqlite')
        p.add_argument('--json', action='store_true')
        p.add_argument('--output', type=Path)
        if command == 'enrich-context':
            p.add_argument('--src', type=Path, required=True)
            p.add_argument('--out', type=Path, required=True)
            p.add_argument('--overrides', type=Path)
        if command in ('assess', 'revival', 'similar'):
            p.add_argument('--baseline-run')
        if command in ('assess', 'revival'):
            p.add_argument('--platform', choices=('RTL', 'GEM5'), default='GEM5')
            p.add_argument('--config')
        if command == 'assess':
            identity = p.add_mutually_exclusive_group()
            identity.add_argument('--concept')
            identity.add_argument('--feature')
        if command == 'revival':
            p.add_argument('--subsystem', choices=SUBSYSTEMS)
            p.add_argument('--limit', type=int, default=20)
            p.add_argument('--include-saturated', action='store_true')
        if command == 'web':
            p.add_argument('--out', type=Path, required=True)
            p.add_argument('--serve', action='store_true')
            p.add_argument('--host', default='127.0.0.1')
            p.add_argument('--port', type=int, default=0)
            p.add_argument('--no-report', action='store_true')
        if command == 'build':
            p.add_argument('--config', type=Path, default=ROOT / 'data/history_sources.json')
            mode = p.add_mutually_exclusive_group()
            mode.add_argument('--refresh', action='store_true', help='全量重新抽取；默认复用未变化的生产快照')
            mode.add_argument('--offline', action='store_true', help='只用此前已校验的稳定生产投影，完全不连接生产机')
            p.add_argument('--as-of', help='六个月窗口截止日 YYYY-MM-DD')
            p.add_argument('--threshold-pct', type=float, default=1.0)
        if command in ('prior', 'targets', 'rank-experiment'):
            p.add_argument('--subsystem', choices=SUBSYSTEMS, required=True)
        if command == 'workload':
            p.add_argument('--name', required=True)
        if command == 'targets':
            p.add_argument('--budget', type=int, default=29)
        if command == 'rank-experiment':
            p.add_argument('--summary', type=Path, required=True)
        if command == 'similar':
            p.add_argument('--query')
            p.add_argument('--files', nargs='+', default=[])
            p.add_argument('--diff', type=Path)
            p.add_argument('--diff-range')
            p.add_argument('--perf-delta')
            p.add_argument('--summary', type=Path)
            p.add_argument('--variant', choices=('v1','v2'))
            p.add_argument('--top', type=int, default=8)
            p.add_argument('--include-mixed', action='store_true')
        if command == 'catalog':
            p.add_argument('--subsystem', choices=SUBSYSTEMS)
            p.add_argument('--platform', choices=('RTL','GEM5'))
            p.add_argument('--clean-only', action='store_true')
            p.add_argument('--min-abs-delta', type=float, default=.1)
            p.add_argument('--limit', type=int, default=50)
    args = parser.parse_args(argv)
    try:
        if args.command == 'enrich-context':
            from .baseline_context import enrich_database
            result = enrich_database(args.src, args.out, args.overrides)
            if args.output:
                _save(args.output, result)
            print(dumps(result))
            return 0
        if args.command == 'web':
            from .feature_web import export_site, serve
            result = export_site(args.db, args.out, report=not args.no_report)
            print(dumps(result), flush=True)
            if args.serve:
                serve(args.out, args.host, args.port)
            return 0
        if args.command == 'build':
            config = json.loads(args.config.read_text())
            snapshot = history_sources.collect(config, Path(config['cache_dir']), args.refresh, args.offline)
            result = materialize(args.db, snapshot, args.as_of, args.threshold_pct)
            result['source_mode'] = 'cached_stable_snapshot' if args.offline else 'live_readonly'
            result['production_snapshot_at'] = snapshot['production']['snapshot_at']
            with closing(sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True)) as c:
                c.execute('PRAGMA busy_timeout=5000')
                c.row_factory = sqlite3.Row
                export_report(c, Path(config['report_dir']), config, result)
        else:
            with closing(sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True)) as c:
                c.execute('PRAGMA busy_timeout=5000')
                c.row_factory = sqlite3.Row
                if args.command in ('assess', 'revival'):
                    from .baseline_context import ContextEngine
                    engine = ContextEngine(c)
                    if args.command == 'assess':
                        result = engine.assess(args.concept, args.feature, args.baseline_run, args.platform, args.config)
                    else:
                        if args.limit < 1:
                            raise ValueError('--limit 必须大于 0')
                        result = engine.revival(args.subsystem, args.baseline_run, args.limit,
                                                args.include_saturated, args.platform, args.config)
                elif args.command == 'prior':
                    result = prior(c, args.subsystem)
                elif args.command == 'workload':
                    result = workload(c, args.name)
                elif args.command == 'targets':
                    result = targets(c, args.subsystem, args.budget)
                elif args.command == 'similar':
                    from .feature_db import similar
                    result = similar(c, query=args.query, files=args.files, diff=args.diff, diff_range=args.diff_range,
                        perf_delta=args.perf_delta, summary=args.summary, variant=args.variant,
                        top=args.top, include_mixed=args.include_mixed, baseline_run=args.baseline_run)
                elif args.command == 'catalog':
                    from .feature_db import catalog
                    result = catalog(c,args.subsystem,args.platform,args.clean_only,args.min_abs_delta,args.limit)
                else:
                    result = rank_experiment(c, json.loads(args.summary.read_text()), args.subsystem)
                    if args.output is None:
                        args.output = Path('/nfs/home/wujiabin/work/reports/paper-flow-mvp-20261201/history_context_hawkeye.json')
        if args.output:
            _save(args.output, result)
        print(dumps(result) if args.json or args.command in ('assess', 'revival') else render(result, args.command))
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(dumps(dict(status='error', error=str(exc))), file=sys.stderr)
        return 2
