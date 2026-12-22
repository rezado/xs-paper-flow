"""Compact, read-only historical Feature context for paper experiments."""

from collections import defaultdict
from contextlib import closing
import math
from pathlib import Path
import sqlite3

from . import baseline_context, feature_db, history_kb
from .common import ROOT, load


def resolve_history_db(db_path=None):
    candidates = ([Path(db_path)] if db_path is not None else
                  [ROOT / 'data/history_knowledge_contextual.sqlite',
                   ROOT / 'data/history_knowledge.sqlite'])
    return next((p.resolve() for p in candidates if p.is_file()), None)


def _feature(item):
    return {k: item[k] for k in ('feature_id', 'title', 'primary_subsystem', 'granularity',
            'context_assessment') if k in item} | dict(
        configurations=[{k: r.get(k) for k in ('config', 'variant', 'base_commit',
            'delta_spec06_pct', 'delta_specint_pct', 'delta_specfp_pct',
            'subset_only', 'comparability_status')} for r in item['configurations']],
        match_reasons=item.get('match_reasons', {}))


def _target(item):
    fields = ('platform', 'config', 'transitions', 'mean_abs_pct', 'worst_pct',
              'sensitivity_rate', 'regression_rate', 'reliability', 'threshold_pct')
    return dict(benchmark=item['benchmark'],
        **{key: {k: item[key].get(k) for k in fields} if item[key] else None
           for key in ('sensitivity_evidence', 'guardrail_evidence')},
        ideal_headroom={k: item['ideal_headroom'].get(k) for k in ('gap_pct', 'date', 'dataset')}
                       if item['ideal_headroom'] else None)


def _context(query, subsystem, files, db_path, limit, vector=None):
    path = resolve_history_db(db_path)
    if path is None:
        return dict(available=False, db_path=str(db_path) if db_path else None,
                    schema_version=None, reason='History knowledge database not found', agent_auto_accept=False)
    try:
        # No enrichment, migration, writable fallback or persistent connection.
        with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)) as c:
            c.row_factory = sqlite3.Row
            meta = dict(c.execute('SELECT key,value FROM kb_meta'))
            fingerprint = ','.join(f'{b}:{v}' for b, v in vector.items()) if vector else None
            matches = feature_db.similar(c, query=query or subsystem or 'microarchitecture',
                files=files or (), perf_delta=fingerprint, top=limit)
            subsystem = history_kb.ALIASES.get(subsystem, subsystem)
            if not subsystem:
                subsystem = (matches['features'][0]['primary_subsystem'] if matches['features']
                             else feature_db.classify(files or (), query or '')[0])
            prior = history_kb.prior(c, subsystem)
            targets = history_kb.targets(c, subsystem)
            revival = baseline_context.ContextEngine(c).revival(subsystem=subsystem, limit=limit,
                                                              include_saturated=True)
            guards = [{k: r[k] for k in ('feature_id', 'concept_id', 'mechanism_status',
                'performance_status', 'transfer_status', 'historical_near_zero',
                'revival_tier', 'allow_prune', 'pruning_guard_reason')}
                for r in revival['candidates']]
            return dict(available=True, db_path=str(path),
                schema_version=meta.get('context_schema_version', meta.get('schema_version')),
                subsystem=subsystem, similar_features=[_feature(f) for f in matches['features']],
                subsystem_prior=dict(since=prior['since'], as_of=prior['as_of'],
                    clean_feature_count=prior['clean_features']['count'],
                    wins=[_feature(f) for f in prior['wins'][:limit]],
                    regressions=[_feature(f) for f in prior['regressions'][:limit]],
                    sentinels=[{k: r.get(k) for k in ('name', 'platform', 'config',
                        'transitions', 'negative_count', 'mean_abs_pct', 'worst_pct')}
                        for r in prior['sentinels'][:limit]]),
                recommended_targets={name: [_target(r) for r in targets['layers'][name][:limit]]
                    for name in ('core_sensitive', 'regression_sentinels', 'ideal_opportunities')},
                pruning_guard=dict(rules=[
                    '旧基线近零或过期历史证据不得直接用于剪枝；先验证目标基线上的激活和局部效果。',
                    '未知机制、跨平台和子集证据不能证明机制无效；保留赢家与退化哨兵。',
                    'allow_prune 仅供人工复核，不授权 Agent 自动采纳或剪枝。'],
                    baseline_run_id=revival['current_context']['run_id'],
                    baseline_scope='Latest eligible KB baseline; verify against the experiment baseline',
                    revisit_observations=revival['revisit_observations'],
                    protected_features=[r for r in guards if not r['allow_prune']],
                    revival_assessments=guards), agent_auto_accept=False)
    except (OSError, sqlite3.Error, ValueError) as exc:
        return dict(available=False, db_path=str(path), schema_version=None,
                    reason=f'History context unavailable: {exc}', agent_auto_accept=False)


def build_prior_context(query=None, subsystem=None, files=None, db_path=None, limit=8):
    return _context(query, subsystem, files, db_path, limit)


def build_diagnosis_context(diagnosis=None, subsystem=None, query=None, db_path=None,
                            benchmark_deltas=None, limit=8):
    data = load(diagnosis) if isinstance(diagnosis, (str, Path)) else diagnosis or {}
    vector = benchmark_deltas if benchmark_deltas is not None else data.get('benchmark_deltas')
    if vector is None and data and all(isinstance(v, (float, int)) for v in data.values()):
        vector = data
    if vector is None:
        # Weighted CPI ratios reproduce the diagnosis's conditional BM estimate.
        grouped = defaultdict(lambda: [0., 0.])
        for row in data.get('contributions', []):
            weight = row['full_profile_weight']
            grouped[row['benchmark']][0] += weight * row['before_cpi']
            grouped[row['benchmark']][1] += weight * row['after_cpi']
        vector = {b: 100 * (a / z - 1) for b, (a, z) in grouped.items() if z > 0}
    vector = {history_kb.canonical(b): v for b, v in vector.items()
              if history_kb.canonical(b) in history_kb.BENCHMARKS and v is not None and math.isfinite(v)}
    usable = len(vector) >= 3 and any(vector.values())
    result = _context(query, subsystem, (), db_path, limit, vector if usable else None)
    result['benchmark_deltas'] = vector
    result['fingerprint_status'] = ('matched_shape_only' if usable else
        'Insufficient fingerprint: need at least three programs and a nonzero vector; using semantic prior')
    return result
