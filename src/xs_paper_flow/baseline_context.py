"""Baseline-conditioned assessments over immutable historical observations.

All percentages use percentage points. Distances are transparent heuristics for
choosing experiments, never predictions of a mechanism's causal speedup.
"""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
import json
import math
from pathlib import Path
import re
import sqlite3

from . import feature_db as f, history_kb as h

CONTEXT_VERSION = 'xs-history-context/v2'
CONTEXT_SCHEMA = """
CREATE TABLE IF NOT EXISTS feature_concepts (
 concept_id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL, display_name_zh TEXT NOT NULL,
 primary_subsystem TEXT NOT NULL, subsystems_json TEXT NOT NULL, mechanism_family TEXT NOT NULL,
 target_bottlenecks_json TEXT NOT NULL, source TEXT NOT NULL, confidence REAL NOT NULL,
 notes TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS feature_concept_map (
 feature_id TEXT PRIMARY KEY REFERENCES feature_catalog(feature_id),
 concept_id TEXT NOT NULL REFERENCES feature_concepts(concept_id), match_source TEXT NOT NULL,
 match_confidence REAL NOT NULL, match_reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS observation_diagnostics (
 transition_id TEXT PRIMARY KEY REFERENCES feature_transitions(transition_id),
 feature_id TEXT NOT NULL REFERENCES feature_catalog(feature_id),
 concept_id TEXT NOT NULL REFERENCES feature_concepts(concept_id), activation_status TEXT NOT NULL,
 local_effect_status TEXT NOT NULL, global_effect_status TEXT NOT NULL, diagnostic_label TEXT NOT NULL,
 evidence_quality REAL NOT NULL, counter_evidence_json TEXT NOT NULL, baseline_context_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS feature_interactions (
 interaction_id TEXT PRIMARY KEY, concept_a TEXT NOT NULL REFERENCES feature_concepts(concept_id),
 concept_b TEXT NOT NULL REFERENCES feature_concepts(concept_id), relation TEXT NOT NULL,
 baseline_run_id TEXT, workload TEXT, evidence_status TEXT NOT NULL, log_interaction REAL,
 evidence_json TEXT NOT NULL DEFAULT '{}');
"""

# Audited literal mechanisms, not shared module names or bag-of-words matches.
# S3 update != meta refresh; compressed lookup != demap; stream depth !=
# qualification; LSQ capacity != a combined LSQ/ROB parameter change.
MECHANISM_RULES = {
    'mbtb_victim_cache': ('MBTB 牺牲缓存', (
        ('RTL', 'feat(mbtb): implement a fully associative vbtb (#6587)'),
        ('GEM5', 'cpu: Enable private MBTB victim caches by default (#1235)'),
        ('GEM5', 'cpu: Enable MBTB victim caches'))),
    'l2_pfq_capacity': ('L2 预取队列容量', (
        ('GEM5', 'mem: set L2 pfq num as 128 (#1028)'),
        ('GEM5', 'mem: set L2 pfq num as 128'))),
    'microtage_update': ('MicroTAGE S3 更新', (('GEM5', 'cpu: Add MicroTAGE S3 update (#946)'),)),
    'compressed_tlb_lookup': ('压缩 TLB 隐藏查找修正', (('GEM5', 'arch-riscv: Fix hidden lookup for compressed TLB (#930)'),)),
    'lsq_capacity': ('LSQ 默认容量扩容', (('RTL', 'perf(LSQ): enlarge default LSQ capacity (#6089)'),)),
    'btb_train_alignment': ('BTB 实际分支结果训练', (('GEM5', 'bpu: Train BTB predictors from actual branch outcomes (#1122)'),)),
    'l2_stream_prefetch': ('L2 stream 深度对齐', (('GEM5', 'mem: align xs-stream depth (#1026)'),
                                                        ('GEM5', 'mem: align xs-stream depth'))),
    'prefetch_context_namespace': ('预取状态按 ContextID 隔离', (
        ('GEM5', 'mem-cache: Namespace prefetch state by ContextID (#982)'),)),
    'hawkeye_llc_replacement': ('Hawkeye PC 分类替换及驱逐反馈', (
        ('GEM5', '新增默认关闭的 L2/L3 Hawkeye：lookup 顺序学习、PC 分类替换及实际驱逐反馈'),)),
}

# Per-module weights: score drift / headroom change / related module churn.
MODULE_CONTEXT_WEIGHTS = {
    'bpu': dict(benchmark_scores=.50, ideal_headroom=.20, module_churn=.30),
    'frontend': dict(benchmark_scores=.45, ideal_headroom=.20, module_churn=.35),
    'decode_rename_dispatch': dict(benchmark_scores=.45, ideal_headroom=.15, module_churn=.40),
    'issue_scheduler': dict(benchmark_scores=.40, ideal_headroom=.25, module_churn=.35),
    'exec_units': dict(benchmark_scores=.50, ideal_headroom=.25, module_churn=.25),
    'lsu': dict(benchmark_scores=.40, ideal_headroom=.30, module_churn=.30),
    'l1_cache_prefetch': dict(benchmark_scores=.30, ideal_headroom=.45, module_churn=.25),
    'l2_cache_prefetch': dict(benchmark_scores=.30, ideal_headroom=.45, module_churn=.25),
    'cache_core': dict(benchmark_scores=.30, ideal_headroom=.45, module_churn=.25),
    'l3_cache': dict(benchmark_scores=.25, ideal_headroom=.50, module_churn=.25),
    'memory_system': dict(benchmark_scores=.25, ideal_headroom=.50, module_churn=.25),
    'tlb_ptw': dict(benchmark_scores=.45, ideal_headroom=.25, module_churn=.30),
    'config_param': dict(benchmark_scores=.40, ideal_headroom=.30, module_churn=.30),
    'other': dict(benchmark_scores=.40, ideal_headroom=.30, module_churn=.30),
    'sim_or_ci_infra': dict(benchmark_scores=.40, ideal_headroom=.30, module_churn=.30),
}
COUPLED_MODULES = {
    'bpu': ('frontend',), 'frontend': ('bpu', 'decode_rename_dispatch'),
    'decode_rename_dispatch': ('issue_scheduler', 'frontend'),
    'issue_scheduler': ('lsu', 'decode_rename_dispatch', 'exec_units'),
    'exec_units': ('issue_scheduler',), 'lsu': ('tlb_ptw', 'l2_cache_prefetch', 'issue_scheduler'),
    'tlb_ptw': ('lsu', 'l2_cache_prefetch'), 'l1_cache_prefetch': ('lsu', 'l2_cache_prefetch'),
    'l2_cache_prefetch': ('lsu', 'l3_cache', 'cache_core'),
    'cache_core': ('l2_cache_prefetch', 'lsu'), 'l3_cache': ('l2_cache_prefetch', 'memory_system'),
    'memory_system': ('l3_cache', 'l2_cache_prefetch'),
}
DIMENSIONS = ('benchmark_scores', 'ideal_headroom', 'module_churn',
              'tea_bottleneck_breakdown', 'microarch_counters')
ZERO_GUARD = '快筛结果接近 0% 时，先检查触发机会与局部计数器；禁止直接判定机制无效。'


def mean(values):
    values = list(values)
    return sum(values)/len(values) if values else None


def clamp(value):
    return max(0., min(1., value))


def concepts_for(features, overrides=None):
    """Overrides: feature_id -> concept_id string or concept metadata dictionary."""
    if isinstance(overrides, (str, Path)):
        overrides = json.loads(Path(overrides).read_text())
    overrides = overrides or {}
    concepts, mapping = {}, {}
    for feature in features:
        fid = feature['feature_id']
        title = re.sub(r'（小区间终点 .*?）$', '', feature['title'])
        family = next((key for key, (_, titles) in MECHANISM_RULES.items()
                       if (feature['platform'], title) in titles), None)
        manual = overrides.get(fid)
        manual = dict(concept_id=manual) if isinstance(manual, str) else manual
        cid = manual['concept_id'] if manual else family or 'single:'+fid
        source = 'manual_override' if manual else 'exact_mechanism_rule' if family else 'singleton'
        name = MECHANISM_RULES[family][0] if family else f.human_title(title, feature['primary_subsystem'])
        concept = dict(concept_id=cid, canonical_name=family or title, display_name_zh=name,
            primary_subsystem=feature['primary_subsystem'], subsystems=feature['subsystems'],
            mechanism_family=family or 'unclassified', target_bottlenecks=[],
            source='manual_override' if manual else 'rule_auto', confidence=1.,
            notes='显式同机制标题；不代表参数、实现或跨平台收益等价。' if family else '安全单元素概念。')
        if manual:
            concept.update({k: v for k, v in manual.items() if k in concept})
        concepts.setdefault(cid, concept)
        concepts[cid]['subsystems'] = sorted(set(concepts[cid]['subsystems']) | set(feature['subsystems']))
        if manual:
            concepts[cid].update({k: v for k, v in manual.items() if k in concept})
        mapping[fid] = dict(feature_id=fid, concept_id=cid, match_source=source,
            match_confidence=1., match_reason='人工指定合并或拆分' if manual else
            '命中已核对的显式机制标题：'+title if family else '无高精度同机制证据，保留单元素')
    return concepts, mapping


def counter_status(checks):
    """Consume actual diagnostics.prediction_checks measurements, not titles/matched claims."""
    activation, local, measured = [], [], []
    for check in checks:
        direction, after, before = (check.get(k) for k in ('direction', 'after', 'before'))
        if not h.positive(after) and after != 0:
            continue
        if direction == 'nonzero':
            activation.append(after > 0)
        elif direction in ('increase', 'decrease') and (h.positive(before) or before == 0):
            delta = after-before
            local.append('unchanged' if delta == 0 else 'expected' if
                         (delta > 0) == (direction == 'increase') else 'opposite')
        else:
            continue
        measured.append(check)
    act = 'VERIFIED' if any(activation) else 'NOT_ACTIVATED' if activation else 'UNKNOWN'
    effect = ('VERIFIED' if local and all(v == 'expected' for v in local) else
              'NO_LOCAL_EFFECT' if local and all(v == 'unchanged' for v in local) else
              'MIXED' if local else 'UNKNOWN')
    return act, effect, measured


def diagnose_observation(transition, feature_id, concept_id, vector, context, prediction_checks=None):
    evidence = json.loads(transition['evidence_json'])
    checks = prediction_checks if prediction_checks is not None else evidence.get('prediction_checks',
        evidence.get('diagnostics', {}).get('prediction_checks', []))
    activation, local, counters = counter_status(checks)
    delta = transition['delta_spec06_pct']
    divergent = {b: v for b, v in vector.items() if abs(v) >= 1.}
    context = dict(context, divergent_workloads=divergent,
                   bidirectional_workloads=any(v >= 1 for v in divergent.values()) and any(v <= -1 for v in divergent.values()))
    full = (not transition['subset_only'] and transition['comparability_status'] not in
            ('subset_only', 'no_comparable_metrics', 'dataset_change') and delta is not None and
            set(h.BENCHMARKS) <= vector.keys() and evidence.get('paired_benchmark_count', len(vector)) >= len(h.BENCHMARKS))
    global_status = ('INCONCLUSIVE' if not full else 'POSITIVE' if delta >= .05 else
                     'NEGATIVE' if delta <= -.05 else 'INCONCLUSIVE' if divergent else 'NEUTRAL')
    label = ('NOT_ACTIVATED' if activation == 'NOT_ACTIVATED' else
             'REGRESSED' if global_status == 'NEGATIVE' else
             'EFFECTIVE' if global_status == 'POSITIVE' else
             'LOCAL_EFFECT_ONLY' if local == 'VERIFIED' and global_status == 'NEUTRAL' else
             'NO_LOCAL_EFFECT' if local == 'NO_LOCAL_EFFECT' and global_status == 'NEUTRAL' else
             'NEUTRAL_UNKNOWN_MECHANISM' if global_status == 'NEUTRAL' else 'INCONCLUSIVE')
    quality = (.8 if full else .35)*(.8 if 'unknown' in transition['comparability_status'] or
               transition['comparability_status'] == 'historical_provisional' else 1.)
    return dict(transition_id=transition['transition_id'], feature_id=feature_id, concept_id=concept_id,
        activation_status=activation, local_effect_status=local, global_effect_status=global_status,
        diagnostic_label=label, evidence_quality=min(1., quality+(.2 if counters else 0)),
        counter_evidence=counters, baseline_context=context)


class ContextEngine:
    """One read-only snapshot, reused for a whole ranking or site export; v1 needs no writes."""

    def __init__(self, c, overrides=None):
        self.features = {v['feature_id']: v for v in f.load(c)}
        self.runs = {v['run_id']: v for v in h.rows(c, 'SELECT * FROM history_runs')}
        self.scores = defaultdict(dict)
        for v in h.rows(c, "SELECT * FROM workload_history WHERE level='benchmark' AND metric='score' AND status='valid'"):
            if v['name'] in h.BENCHMARKS and h.positive(v['value']):
                self.scores[v['run_id']][v['name']] = {k: v[k] for k in
                    ('value', 'formula', 'coverage_weight', 'valid_members', 'total_members')}
        self.headrooms = defaultdict(dict)
        for v in h.rows(c, 'SELECT * FROM ideal_headroom'):
            self.headrooms[v['base_run_id']][v['benchmark']] = v
        self.sensitivity = h.rows(c, "SELECT * FROM workload_sensitivity WHERE level='benchmark' AND metric='score'")
        self.transitions = {v['transition_id']: v for v in h.rows(c, 'SELECT * FROM feature_transitions')}
        self.vectors = defaultdict(dict)
        for v in h.rows(c, "SELECT * FROM transition_workloads WHERE level!='suite' "
                         "ORDER BY CASE WHEN level='benchmark' AND metric='score' THEN 0 ELSE 1 END"):
            if v['delta_pct'] is not None and v['benchmark'] in h.BENCHMARKS:
                self.vectors[v['transition_id']].setdefault(v['benchmark'], v['delta_pct'])
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'feature_concepts' in tables and overrides is None:
            self.concepts = {v['concept_id']: h._decoded(v) for v in h.rows(c, 'SELECT * FROM feature_concepts')}
            self.mapping = {v['feature_id']: v for v in h.rows(c, 'SELECT * FROM feature_concept_map')}
        else:
            self.concepts, self.mapping = concepts_for(self.features.values(), overrides)
        active = {v['concept_id'] for v in self.mapping.values()}
        self.concepts = {cid: v for cid, v in self.concepts.items() if cid in active}
        self.observations = {}
        if 'observation_diagnostics' in tables:
            self.observations = {v['transition_id']: h._decoded(v) for v in h.rows(c, 'SELECT * FROM observation_diagnostics')}
        for v in h.rows(c, 'SELECT * FROM feature_evidence'):
            tid, fid = v['transition_id'], v['feature_id']
            if tid not in self.observations:
                t = self.transitions[tid]
                self.observations[tid] = diagnose_observation(t, fid, self.mapping[fid]['concept_id'],
                    self.vectors[tid], self.run_context(t['base_run_id']))
        self.interactions = h.rows(c, 'SELECT * FROM feature_interactions') if 'feature_interactions' in tables else []

    def run_context(self, run_id):
        run = self.runs.get(run_id)
        if not run:
            return dict(run_id=run_id, benchmark_scores={}, ideal_headroom={}, headroom_coverage=0., headroom_snapshot=None)
        snapshot = None
        # Select one coherent snapshot at or before the baseline, never future data,
        # and never borrow GEM5 headroom for RTL or another configuration/dataset.
        candidates = [rid for rid in self.headrooms if rid in self.runs and
            all(self.runs[rid][k] == run[k] for k in ('platform', 'config', 'dataset')) and
            self.runs[rid]['date'] <= run['date'] and
            any(v['dataset'] == run['dataset'] for v in self.headrooms[rid].values())]
        rid = max(candidates, key=lambda key: (self.runs[key]['date'], key == run_id, key)) if candidates else None
        gaps = {b: v for b, v in self.headrooms[rid].items() if v['dataset'] == run['dataset'] and
                v['gap_pct'] is not None} if rid else {}
        if rid:
            snapshot = dict(base_run_id=rid, date=self.runs[rid]['date'],
                date_difference_days=(date.fromisoformat(run['date'])-date.fromisoformat(self.runs[rid]['date'])).days,
                dataset=run['dataset'])
        return dict(run_id=run_id, platform=run['platform'], config=run['config'], date=run['date'],
            dataset=run['dataset'], commit_sha=run['commit_sha'], benchmark_scores=self.scores[run_id],
            ideal_headroom={b: v['gap_pct'] for b, v in gaps.items()},
            headroom_snapshot=snapshot, headroom_coverage=len(gaps)/len(h.BENCHMARKS))

    def target(self, baseline_run=None, platform='GEM5', config=None):
        if baseline_run:
            if baseline_run not in self.runs:
                raise ValueError('未知 baseline run: '+baseline_run)
            return self.run_context(baseline_run)
        config = config or ('kmhv3' if platform == 'GEM5' else 'DefaultConfig')
        candidates = [r for r in self.runs.values() if r['platform'] == platform and r['config'] == config and
            not r['subset_only'] and len(self.scores[r['run_id']]) == len(h.BENCHMARKS) and
            r['scope_kind'] != 'paper_experiment' and r['conditions_status'] not in ('invalid', 'failed')]
        if not candidates:
            raise ValueError('无干净全量目标基线；请用 --baseline-run 指定已有运行')
        return self.run_context(max(candidates, key=lambda r: (r['date'], r['observed_at'] or '', r['run_id']))['run_id'])

    def module_evidence(self, subsystem, platform, config):
        return [v for v in self.sensitivity if v['subsystem'] == subsystem and v['platform'] == platform and
                v['config'] == config and not v['subset_only']]

    def sensitive(self, feature, observation):
        t = self.transitions.get(observation.get('transition_id'), {})
        evidence = self.module_evidence(feature['primary_subsystem'], feature['platform'], t.get('config', ''))
        strength = defaultdict(list)
        for row in evidence:
            strength[row['benchmark']].append(row['mean_abs_pct'])
        vector = self.vectors.get(observation.get('transition_id'), {})
        names = set(sorted((b for b in vector if abs(vector[b]) > 0), key=lambda b: (-abs(vector[b]), b))[:4])
        names.update(sorted(strength, key=lambda b: (-max(strength[b]), b))[:4])
        return {b: 1+min(4., max(abs(vector.get(b, 0)), max(strength[b], default=0))) for b in sorted(names)}

    def experiment(self, feature, observation, target, sensitive):
        tid = observation.get('transition_id')
        vector = self.vectors.get(tid, {})
        historical = observation.get('baseline_context', {})
        comparable = all(historical.get(k) == target.get(k) for k in ('dataset', 'platform'))
        base = historical.get('ideal_headroom', {}) if comparable else {}
        gaps = target['ideal_headroom']
        evidence = self.module_evidence(feature['primary_subsystem'], target['platform'], target['config'])
        tests = Counter()
        losses = defaultdict(list)
        for row in evidence:
            tests[row['benchmark']] += row['transitions']
            losses[row['benchmark']].append(row['worst_pct'])
        high = sorted(sensitive, key=lambda b: (-abs(vector.get(b, 0)), -sensitive[b], b))
        growing = sorted(gaps, key=lambda b: (b not in base, -(gaps[b]-base[b]) if b in base else -gaps[b], -gaps[b], b))
        negative = sorted((b for b in vector if vector[b] < 0), key=lambda b: (vector[b], b))
        negative += sorted((b for b in losses if min(losses[b]) < 0), key=lambda b: (min(losses[b]), b))
        exploration = sorted((b for b in gaps if gaps[b] > 0), key=lambda b: (tests[b], -gaps[b], b))
        chosen, used = [], set()
        def add(names, role, count):
            for b in names:
                if b in used:
                    continue
                chosen.append(dict(workload=b, role=role, historical_delta_pct=vector.get(b),
                    current_headroom_pct=gaps.get(b), headroom_change_pct=gaps[b]-base[b] if b in gaps and b in base else None))
                used.add(b)
                count -= 1
                if count == 0:
                    break
        # Reserve a real negative sentinel before duplicate-sensitive opportunity picks.
        sentinel = next(iter(negative), None)
        high_pool = [b for b in high if b != sentinel]
        add(high_pool, 'historical_sensitive', 2)
        add([b for b in growing if b != sentinel], 'headroom_opportunity', 2)
        if sentinel:
            add([sentinel], 'regression_sentinel', 1)
        add(exploration, 'exploration', 1)
        # Missing role evidence remains explicit; no invented negative sentinel.
        return dict(baseline_run_id=target['run_id'], workloads=chosen[:6],
            missing_roles=[role for role in ('historical_sensitive', 'headroom_opportunity', 'regression_sentinel', 'exploration')
                           if not any(v['role'] == role for v in chosen)],
            expected_counter_checks=[dict(metric='<mechanism_activation_counter>', direction='nonzero',
                purpose='替换为已接入的机制触发计数器'),
                dict(metric='<target_bottleneck_counter_per_instruction>', direction='decrease',
                purpose='替换为真实局部瓶颈计数器；与 diagnostics.prediction_checks 的 expected_signals 兼容')],
            promotion_criteria=['先确认触发机会与预期局部计数变化，再扩展到全量 29 程序',
                '同点集、公式、覆盖与运行条件下比较，回归哨兵单独复核', '有正向证据后做重复运行与成本评估；快筛不构成全量签核'],
            zero_result_guard=ZERO_GUARD)

    def evaluate(self, feature, observation, target):
        base = observation['baseline_context']
        sensitive = self.sensitive(feature, observation)
        weights = MODULE_CONTEXT_WEIGHTS[feature['primary_subsystem']]
        platform_match = base.get('platform', feature['platform']) == target['platform']
        compatibility = 1. if platform_match and base.get('config') == target['config'] else .7 if platform_match else .35
        dataset_changed = base.get('dataset') != target['dataset']
        score_changes, gap_changes = {}, {}
        for b in sensitive:
            a, z = base['benchmark_scores'].get(b), target['benchmark_scores'].get(b)
            if a and z and not dataset_changed and all(a[k] == z[k] for k in
                    ('formula', 'coverage_weight', 'valid_members', 'total_members')):
                score_changes[b] = 100*(z['value']/a['value']-1)
            if b in base['ideal_headroom'] and b in target['ideal_headroom'] and not dataset_changed and platform_match:
                gap_changes[b] = target['ideal_headroom'][b]-base['ideal_headroom'][b]
        def weighted(values):
            return sum(sensitive[b]*v for b, v in values.items())/sum(sensitive[b] for b in values) if values else None
        dimensions, coverage = {}, {}
        score_drift = weighted({b: clamp(abs(math.log1p(v/100))/.20) for b, v in score_changes.items()})
        headroom_drift = weighted({b: clamp(abs(v)/20) for b, v in gap_changes.items()})
        for key, value, source in [('benchmark_scores', score_drift, score_changes), ('ideal_headroom', headroom_drift, gap_changes)]:
            if value is not None:
                dimensions[key] = value
                coverage[key] = len(source)/max(1, len(sensitive))
        coupled = set(COUPLED_MODULES.get(feature['primary_subsystem'], ())) | {feature['primary_subsystem']}
        related = []
        base_run = self.runs.get(base['run_id'])
        if base_run and platform_match and base_run['date'] <= target['date']:
            related = [v for v in self.features.values() if v['platform'] == target['platform'] and
                v['granularity'] in f.CLEAN and base_run['date'] < v['date'] <= target['date'] and
                coupled.intersection(v['subsystems'])]
            dimensions['module_churn'] = 1-math.exp(-len(related)/8)
            coverage['module_churn'] = 1.
        drift = sum(weights[k]*v for k, v in dimensions.items())/sum(weights[k] for k in dimensions) if dimensions else None
        context_coverage = sum(coverage.values())/len(DIMENSIONS)
        same_baseline = base['run_id'] == target['run_id']
        status = ('CROSS_PLATFORM_ONLY' if not platform_match else 'STALE' if dataset_changed or drift is None or drift >= .55
                  else 'FRESH' if same_baseline or drift < .12 else 'DRIFTED')
        # A changed config can never silently pass as the same fresh baseline.
        if status == 'FRESH' and compatibility != 1:
            status = 'DRIFTED'
        missing = [k for k in DIMENSIONS if k not in dimensions]
        growth = weighted({b: clamp(max(0., v)/20) for b, v in gap_changes.items()})
        residual = weighted({b: clamp(target['ideal_headroom'][b]/30) for b in sensitive if b in target['ideal_headroom']})
        headroom_signal = max(v for v in (growth, residual) if v is not None) if growth is not None or residual is not None else None
        leap = weighted({b: clamp(max(0., v)/15) for b, v in score_changes.items()})
        shift = mean(v for v in (leap, dimensions.get('module_churn')) if v is not None)
        cid = self.mapping[feature['feature_id']]['concept_id']
        interactions = [v for v in self.interactions if cid in (v['concept_a'], v['concept_b']) and
            v['relation'] in ('UNMASKS', 'SYNERGY') and v['baseline_run_id'] in (None, target['run_id']) and
            v['workload'] in (None, *sensitive)]
        interaction = max((1. if v['evidence_status'] == 'experimentally_verified' else .5 for v in interactions), default=None)
        label = observation['diagnostic_label']
        signals = dict(headroom_growth=headroom_signal, bottleneck_shift=shift, context_drift=drift,
            mechanism_bonus=1. if label == 'LOCAL_EFFECT_ONLY' else .5, interaction_bonus=interaction)
        signal_weights = dict(headroom_growth=.35, bottleneck_shift=.25, context_drift=.25, mechanism_bonus=.10, interaction_bonus=.05)
        definitions = dict(headroom_growth='max(敏感程序加权正空间增长/20百分点, 加权当前残留空间/30%)，截断到0..1',
            bottleneck_shift='可用项均值：敏感程序加权正分数跃迁/15%、1-exp(-相关干净实现数/8)',
            context_drift='模块权重加权可用距离：abs(log(分数比))/0.20、abs(空间差)/20、1-exp(-变更数/8)',
            mechanism_bonus='LOCAL_EFFECT_ONLY=1，其他状态=0.5。同基线 FRESH、无显著赢家且 NO_LOCAL_EFFECT 时总分减半',
            interaction_bonus='相关基线与程序上的已验证UNMASKS/SYNERGY=1，候选=0.5；未观测则不进入分母')
        score = sum(signal_weights[k]*v for k, v in signals.items() if v is not None)/sum(signal_weights[k] for k, v in signals.items() if v is not None)
        divergent = base.get('divergent_workloads', {})
        has_winner = any(v > 0 for v in divergent.values())
        if same_baseline and status == 'FRESH' and not has_winner and observation['local_effect_status'] == 'NO_LOCAL_EFFECT':
            score *= .5
        history_delta = self.transitions.get(observation['transition_id'], {}).get('delta_spec06_pct')
        historical_zero = history_delta is not None and abs(history_delta) < .05
        subset = self.transitions.get(observation['transition_id'], {}).get('subset_only', True)
        mechanism = ('UNKNOWN' if observation['activation_status'] == 'UNKNOWN' and observation['local_effect_status'] == 'UNKNOWN'
                     else label if label in ('LOCAL_EFFECT_ONLY', 'NO_LOCAL_EFFECT', 'NOT_ACTIVATED') else
                     observation['local_effect_status'] if observation['local_effect_status'] != 'UNKNOWN' else observation['activation_status'])
        prune = (same_baseline and status == 'FRESH' and not has_winner and mechanism == 'NO_LOCAL_EFFECT'
                 and observation['activation_status'] == 'VERIFIED' and not historical_zero and not subset
                 and observation['global_effect_status'] == 'NEGATIVE')
        revisit = []
        if history_delta is not None and history_delta < .05:
            if has_winner:
                revisit.append('local_winner')
            if not same_baseline:
                revisit.append('different_baseline')
            if observation['local_effect_status'] in ('VERIFIED', 'MIXED'):
                revisit.append('local_effect_or_interference')
        reasons = []
        if headroom_signal is not None and headroom_signal > .2:
            reasons.append('敏感程序仍有理想空间或空间扩大，值得定向复测')
        if leap is not None and leap > .15:
            reasons.append('同口径敏感程序分数跃迁，可能改变原有遮蔽条件')
        if related:
            reasons.append(f'相关及耦合模块有 {len(related)} 条干净实现变更，需重新检查触发条件')
        if drift is not None and drift >= .12:
            reasons.append('相关程序的微架构语境已经偏移')
        if dataset_changed:
            reasons.append('跨数据集缺少直接可比向量，须在目标基线重新测量')
        if not platform_match:
            reasons.append('仅有跨平台历史线索，需验证实现与计数口径')
        if label == 'LOCAL_EFFECT_ONLY':
            reasons.append('历史已验证局部效果，综合收益可能受其他瓶颈遮蔽')
        if has_winner:
            reasons.append('历史存在单程序赢家，需对照退化哨兵检查次生干扰')
        if mechanism == 'UNKNOWN':
            reasons.append('机制计数证据未知，不能以历史近零收益剪枝')
        shrink = mean(gap_changes.values())
        saturated = history_delta is not None and history_delta >= .05 and shrink is not None and shrink <= -5 and any(
            base['ideal_headroom'][b] > 0 and target['ideal_headroom'][b] <= .5*base['ideal_headroom'][b] for b in gap_changes)
        tier = 'SATURATED_WARNING' if saturated else 'HIGH' if score >= .6 else 'MEDIUM' if score >= .35 else 'LOW'
        if saturated:
            reasons.append('历史正收益对应的敏感程序空间明显萎缩，注意机制饱和')
        return dict(concept_id=cid, feature_id=feature['feature_id'], transition_id=observation['transition_id'],
            mechanism_status=mechanism, performance_status=observation['global_effect_status'], transfer_status=status,
            context_similarity=1-drift if drift is not None else None, context_drift=drift,
            platform_compatibility=compatibility, evidence_quality=observation['evidence_quality'],
            context_coverage=context_coverage, available_dimensions=list(dimensions),
            missing_dimensions=missing, dimension_drift=dimensions, dimension_weights=weights,
            sensitive_workloads=list(sensitive), benchmark_score_changes=score_changes, headroom_changes=gap_changes,
            target_sensitive_headroom={b: target['ideal_headroom'][b] for b in sensitive if b in target['ideal_headroom']},
            related_feature_ids=[v['feature_id'] for v in related], dataset_changed=dataset_changed,
            revival_score=score, revival_tier=tier, historical_near_zero=historical_zero,
            revisit_reasons=revisit, divergent_workloads_pct=divergent,
            signal_breakdown={k: dict(value=v, weight=signal_weights[k], normalization=definitions[k]) for k, v in signals.items()},
            missing_signals=[k for k, v in signals.items() if v is None], trigger_reasons=reasons,
            allow_prune=prune, pruning_guard_reason='同基线已激活且无局部效果，可人工复核剪枝' if prune else
                '保留候选，复核历史赢家、基线、激活与局部效果。',
            recommended_experiment=self.experiment(feature, observation, target, sensitive))

    def assess(self, concept=None, feature=None, baseline_run=None, platform='GEM5', config=None):
        if not concept and not feature:
            target = self.target(baseline_run, platform, config)
            return dict(schema_version=CONTEXT_VERSION, current_context=target,
                        assessments=[self.assess(concept=cid, baseline_run=target['run_id']) for cid in sorted(self.concepts)])
        if feature:
            if feature not in self.features:
                raise ValueError('未知 feature: '+feature)
            concept = self.mapping[feature]['concept_id']
        if concept not in self.concepts:
            raise ValueError('请指定已有 --concept 或 --feature')
        implementations = [v for fid, v in self.features.items() if self.mapping[fid]['concept_id'] == concept]
        observations = [v for v in self.observations.values() if v['feature_id'] in {i['feature_id'] for i in implementations}]
        target = self.target(baseline_run, platform, config)
        # Prefer a clean same-platform/config observation; never aggregate histories
        # into a synthetic mechanism state. Every observation retains its assessment.
        evaluations = [self.evaluate(self.features[o['feature_id']], o, target) for o in observations]
        order = lambda a: (a['feature_id'] != feature if feature else False,
            self.features[a['feature_id']]['granularity'] not in f.CLEAN,
            -a['platform_compatibility'], self.transitions[a['transition_id']]['subset_only'],
            a['performance_status'] == 'INCONCLUSIVE', -a['evidence_quality'],
            a['context_drift'] if a['context_drift'] is not None else 2., a['transition_id'])
        evaluations.sort(key=order)
        if not evaluations:
            # Unmeasured concepts still receive an explicit unknown assessment.
            item = implementations[0]
            observation = dict(transition_id=None, feature_id=item['feature_id'], concept_id=concept,
                activation_status='UNKNOWN', local_effect_status='UNKNOWN', global_effect_status='INCONCLUSIVE',
                diagnostic_label='INCONCLUSIVE', evidence_quality=0., counter_evidence=[],
                baseline_context=self.run_context(None))
            evaluations = [self.evaluate(item, observation, target)]
        selected = evaluations[0]
        return dict(schema_version=CONTEXT_VERSION, feature_concept=self.concepts[concept],
            implementations=[dict(feature_id=v['feature_id'], platform=v['platform'], title=v['title'],
                date=v['date'], target_commit=v['target_commit'], mapping=self.mapping[v['feature_id']]) for v in implementations],
            historical_observations=observations, current_context=target,
            mechanism_evidence=[dict(transition_id=o['transition_id'], activation_status=o['activation_status'],
                local_effect_status=o['local_effect_status'], counter_evidence=o['counter_evidence']) for o in observations],
            assessment={k: v for k, v in selected.items() if k != 'recommended_experiment'},
            observation_assessments=[{k: v for k, v in a.items() if k != 'recommended_experiment'} for a in evaluations],
            recommended_experiment=selected['recommended_experiment'])

    def revival(self, subsystem=None, baseline_run=None, limit=20, include_saturated=False, platform='GEM5', config=None):
        target = self.target(baseline_run, platform, config)
        ids = {self.mapping[fid]['concept_id'] for fid, v in self.features.items() if v['granularity'] in f.CLEAN and
               (not subsystem or subsystem in v['subsystems'])}
        candidates, revisit = [], []
        for cid in sorted(ids):
            result = self.assess(concept=cid, baseline_run=target['run_id'])
            a = result['assessment']
            # A different configuration can hide a regressed observation in the
            # representative ranking. Keep its actual transition and witnesses.
            for item in result['observation_assessments']:
                if item['revisit_reasons']:
                    transition = self.transitions[item['transition_id']]
                    revisit.append(dict(title=self.features[item['feature_id']]['title'],
                        base_run_id=transition['base_run_id'], delta_spec06_pct=transition['delta_spec06_pct'],
                        **{k: item[k] for k in ('concept_id', 'feature_id', 'transition_id',
                           'performance_status', 'revisit_reasons', 'divergent_workloads_pct')}))
            if a['revival_tier'] == 'SATURATED_WARNING' and not include_saturated:
                continue
            candidates.append(dict(feature_concept=result['feature_concept'], **a,
                recommended_experiment=result['recommended_experiment']))
        candidates.sort(key=lambda v: (-v['revival_score'], v['concept_id']))
        revisit.sort(key=lambda v: ('local_winner' not in v['revisit_reasons'],
                                    v['performance_status'] != 'NEGATIVE', v['transition_id']))
        return dict(schema_version=CONTEXT_VERSION, current_context=target,
            revisit_observations=revisit[:limit],
            total_candidates=len(candidates), candidates=candidates[:limit] if limit is not None else candidates,
            scoring_notes='实测可用信号归一化加权；未知机制中性，未观测交互不扣分。优先级不是预测收益。')


def enrich_in_place(c, overrides=None, prediction_checks=None):
    """Write a derived database; only explicit historical counter ingestion refines facts."""
    engine = ContextEngine(c, overrides)
    c.executescript(CONTEXT_SCHEMA)
    for concept in engine.concepts.values():
        row = {k: v for k, v in concept.items() if k not in ('subsystems', 'target_bottlenecks')}
        row.update(subsystems_json=h.dumps(concept['subsystems']), target_bottlenecks_json=h.dumps(concept['target_bottlenecks']))
        c.execute('INSERT OR REPLACE INTO feature_concepts ('+','.join(row)+') VALUES ('+','.join('?' for _ in row)+')', tuple(row.values()))
    for row in engine.mapping.values():
        c.execute('INSERT OR REPLACE INTO feature_concept_map VALUES (?,?,?,?,?)', tuple(row.values()))
    for observation in engine.observations.values():
        tid = observation['transition_id']
        # Explicit overrides reclassify concept identity, never measured mechanism states.
        observation = dict(observation, concept_id=engine.mapping[observation['feature_id']]['concept_id'])
        if prediction_checks and tid in prediction_checks:
            observation = diagnose_observation(engine.transitions[tid], observation['feature_id'], observation['concept_id'],
                engine.vectors[tid], observation['baseline_context'], prediction_checks[tid])
        row = {k: v for k, v in observation.items() if k not in ('counter_evidence', 'baseline_context')}
        row.update(counter_evidence_json=h.dumps(observation['counter_evidence']), baseline_context_json=h.dumps(observation['baseline_context']))
        c.execute('INSERT OR IGNORE INTO observation_diagnostics ('+','.join(row)+') VALUES ('+','.join('?' for _ in row)+')', tuple(row.values()))
        c.execute('UPDATE observation_diagnostics SET concept_id=? WHERE transition_id=?', (observation['concept_id'], tid))
        if prediction_checks and tid in prediction_checks:
            # Explicit new historical counter measurements can refine the fact;
            # changing the assessment target never enters this write path.
            fields = ('activation_status', 'local_effect_status', 'global_effect_status', 'diagnostic_label',
                      'evidence_quality', 'counter_evidence_json', 'baseline_context_json')
            c.execute('UPDATE observation_diagnostics SET '+','.join(k+'=?' for k in fields)+' WHERE transition_id=?',
                      (*[row[k] for k in fields], tid))
    c.execute('INSERT OR REPLACE INTO kb_meta VALUES (?,?)', ('context_schema_version', CONTEXT_VERSION))
    return dict(context_schema_version=CONTEXT_VERSION, counts={table: c.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
        for table in ('feature_concepts', 'feature_concept_map', 'observation_diagnostics', 'feature_interactions')})


def enrich_database(src_db, out_db, overrides=None, prediction_checks=None):
    src, out = Path(src_db).resolve(), Path(out_db).resolve()
    if src == out or (out.exists() and src.samefile(out)):
        raise ValueError('源库与输出库必须不同')
    if out.exists():
        raise ValueError('输出库已存在；请指定新的派生库路径')
    out.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(src.as_uri()+'?mode=ro', uri=True)) as source:
        with closing(sqlite3.connect(out)) as destination:
            source.backup(destination)
            destination.row_factory = sqlite3.Row
            destination.execute('PRAGMA foreign_keys=ON')
            summary = enrich_in_place(destination, overrides, prediction_checks)
            destination.commit()
            if destination.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('语境库外键校验失败')
    return summary


def compute_log_interaction(p00, p10, p01, p11):
    if not all(h.positive(v) for v in (p00, p10, p01, p11)):
        raise ValueError('交互公式需要有限正性能值')
    return math.log(p11/p10)-math.log(p01/p00)


def record_interaction(c, concept_a, concept_b, relation, baseline_run_id=None, workload=None,
                       evidence_status='hypothesized', log_interaction=None, evidence=None):
    if relation not in ('UNMASKS', 'MASKS', 'SYNERGY', 'SUBSTITUTE', 'CONFLICT', 'REQUIRES', 'SUPERSEDES'):
        raise ValueError('未知交互关系')
    if evidence_status not in ('hypothesized', 'experimentally_verified'):
        raise ValueError('未知交互证据状态')
    iid = h.ident([concept_a, concept_b, relation, baseline_run_id, workload])
    c.execute('INSERT OR REPLACE INTO feature_interactions VALUES (?,?,?,?,?,?,?,?,?)',
        (iid, concept_a, concept_b, relation, baseline_run_id, workload, evidence_status, log_interaction, h.dumps(evidence or {})))
    return iid


def compact(result):
    a = result['assessment']
    keys = ('concept_id', 'mechanism_status', 'performance_status', 'transfer_status', 'context_drift',
            'context_coverage', 'revival_score', 'revival_tier', 'allow_prune')
    return dict(**{k: a[k] for k in keys}, recommended_workloads=result['recommended_experiment']['workloads'])
