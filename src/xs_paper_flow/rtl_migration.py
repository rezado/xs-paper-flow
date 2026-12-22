"""Offline GEM5-to-RTL evidence gates; never builds, schedules or submits CI."""

import math
import os
from pathlib import Path
import re

from .common import ROOT, digest, load, save, sha256
from .schemas import validate
from .paper_report import write_report
from . import inputs, comparison, library


CONTRACT_AREAS = ('coherence', 'allocation', 'timing_ports', 'metadata', 'cost')
IDENTITY_KEYS = ('baseline_binary', 'rtl_config', 'simulator', 'difftest_ref',
                 'dramsim3_library', 'dramsim3_ini', 'checkpoint_profile',
                 'seed', 'warmup', 'roi', 'ram', 'termination')
TIER0_CHECKS = ('chisel_exhaustive', 'chisel_random', 'directory_sram',
                'verilator_build', 'gsim_build', 'difftest', 'default_off_equivalence')


def init(config):
    """Create editable inputs and the same seven-stage flow used by GEM5."""
    from .orchestrator import STAGES
    if config.get('input') or config.get('paper'):
        config = inputs.normalize(config, ROOT)
    library.validate_options(config)
    folder = (ROOT / config.get('experiment_dir', 'experiments/' + config['paper_id'])).resolve()
    folder.mkdir(parents=True, exist_ok=False)
    config = dict(config, target='rtl', experiment_dir=os.path.relpath(folder, ROOT),
                  comparison_mode=comparison.mode(config), agent_auto_accept=False)
    library.attach(config, folder, ROOT)
    save(folder / 'experiment.json', config)
    review = dict(conclusion='', evidence=[])
    artifact = dict(path='', sha256='')
    plan = dict(schema_version=1, paper_id=config['paper_id'], source_revision='', rtl_revision='',
        input_kind=config.get('input_kind', 'paper'), source_ref=config.get('source_ref', {}),
        comparison_mode=comparison.mode(config),
        mappings=[], contracts={k: dict(review) for k in CONTRACT_AREAS},
        measurement_identity={k: '' for k in IDENTITY_KEYS},
        micro_overrides=dict(warmup='0', roi='0', termination='GOOD TRAP'),
        fast_points=[], gain_points=[],
        guard_points=[], micro_gain_points=[], micro_guard_points=[],
        official_scope='', official_points=[], profile={}, min_gain_pct=0.5,
        max_regression_pct=2.0, max_state_bits=0, max_rounds=4, agent_auto_accept=False)
    sample = dict(scope='', identity={}, binary_sha256='', config_sha256='', samples=[])
    round_ = dict(schema_version=1, round=1, variant='v1', control='off', hypothesis='',
        falsifier='', change='', source_patch=artifact, binary=artifact, config=artifact,
        added_state_bits=None, cost_acceptable=False, cost_review=review,
        tier0={k: dict(passed=False, evidence=[]) for k in TIER0_CHECKS},
        tier1=sample, alignment=[], tier2=sample, diagnosis=review, ablation=review,
        next_hypothesis='', mechanism_upper_bound_pct=None, upper_bound_evidence=[], tier3=None,
        independent_review=dict(passed=False, evidence=[]), agent_auto_accept=False)
    save(folder / 'rtl_plan.json', validate('rtl_plan', plan))
    save(folder / 'rtl_rounds.json', [validate('rtl_round', round_)])
    receipts = ('spec_receipt.json', 'freeze_receipt.json', 'gate1_audit.json',
                'evaluate_receipt.json', 'diagnose_receipt.json', 'adaptation.json', 'audit_verdict.json')
    stages = []
    for name, action, receipt in zip(STAGES,
            ('spec', 'freeze', 'gate1', 'evaluate', 'diagnose', 'adapt', 'finalize'), receipts):
        evidence = dict(path=os.path.relpath(folder / receipt, ROOT))
        if action in ('gate1', 'finalize'):
            evidence['contract'] = 'audit_verdict'
        stages.append(dict(name=name, commands=[['python3', '-m', 'xs_paper_flow', 'paper-stage',
            '--experiment', os.path.relpath(folder / 'experiment.json', ROOT), action]], evidence=[evidence]))
    stages[-1]['allow_subset_report'] = True
    save(folder / 'flow_config.json', dict(workspace='.', require_spec_approval=False, stages=stages))
    (folder / 'ai_task.md').write_text(f'''# RTL 实验任务：{config['title']}

来源：{config.get('paper', '')}
{inputs.task_context(config)}
对比模式：{comparison.mode(config)}
目标与约束：{config.get('goal') or '根据来源制定收益、回退与成本预算'}
实验配置：{config['experiment_dir']}/experiment.json

{library.handoff(config, ROOT)}

按 prompts/ai_entrypoint.md 和 docs/rtl_migration.md 执行。
填 rtl_plan.json，通过 spec/freeze 后实施；逐轮证据写入 rtl_rounds.json。

```bash
xs-paper-flow paper-stage --experiment {config['experiment_dir']}/experiment.json <stage>
```

阶段命令只消费证据；实际执行遵循当前授权。新增轮次使用新的 flow state。adapt 自动生成 rtl_report.md，优先交付 Markdown。
`adapt` 返回 `ready_for_ci` 后启动目标仓库的正式 CI；收齐 CI run 身份和原始产物、填入 Tier 3 并完成独立审查后，才执行 `finalize`。CI 未完成时保留“待 CI”状态，不用本地结果替代。
''')
    return dict(experiment=str(folder / 'experiment.json'), flow_config=str(folder / 'flow_config.json'),
                ai_task=str(folder / 'ai_task.md'), agent_auto_accept=False)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _artifacts(items, folder):
    _require(items, 'Missing evidence artifacts')
    for item in items:
        path = folder / item['path']
        _require(path.is_file() and sha256(path) == item['sha256'], 'Missing/changed evidence: ' + str(path))


def _review(review, folder):
    _require(review['conclusion'].strip(), 'Missing substantive review conclusion')
    _artifacts(review['evidence'], folder)


def _preaudit(plan, folder):
    _require(plan['source_revision'] and plan['rtl_revision'], 'Pin GEM5 and RTL revisions')
    _require(plan['mappings'], 'Classify mechanisms as direct/drop/rewrite')
    for mapping in plan['mappings']:
        _require(all(mapping[k].strip() for k in ('mechanism', 'gem5_contract', 'rtl_contract')),
                 'Incomplete mechanism contract mapping')
        _artifacts(mapping['evidence'], folder)
    _require(any(m['disposition'] != 'drop' for m in plan['mappings']), 'No implementable RTL mechanism')
    _require(set(plan['contracts']) == set(CONTRACT_AREAS), 'Review coherence/allocation/timing_ports/metadata/cost')
    for review in plan['contracts'].values():
        _review(review, folder)
    _require(all(plan['measurement_identity'].get(k) for k in IDENTITY_KEYS), 'Incomplete RTL measurement identity')
    _require(all(plan['measurement_identity'][k].isdigit() and int(plan['measurement_identity'][k]) > 0
                 for k in ('warmup', 'roi')), 'Declare positive native warmup/ROI instruction counts')
    _require(plan['measurement_identity']['termination'] == 'instruction_limit', 'Formal RTL samples require instruction_limit termination')
    _require(set(plan['micro_overrides']) <= set(IDENTITY_KEYS) and
             all(plan['micro_overrides'].values()) and
             plan['micro_overrides'].get('termination') == 'GOOD TRAP', 'Freeze actual microbenchmark identity overrides')
    _require(plan['min_gain_pct'] > 0 and plan['max_regression_pct'] >= 0
             and plan['max_state_bits'] >= 0 and plan['max_rounds'] > 0, 'Invalid gain/cost/round budget')
    for key in ('fast_points', 'gain_points', 'guard_points', 'micro_gain_points', 'micro_guard_points', 'official_points'):
        _require(plan[key] and len(plan[key]) == len(set(plan[key])), 'Missing/duplicate ' + key)
    _require(set(plan['gain_points'] + plan['guard_points']) <= set(plan['fast_points']), 'Fast set must include gain and guard points')
    _require(set(plan['fast_points']) <= set(plan['official_points']) and plan['official_scope'], 'Fast points must belong to declared official scope')
    _require(set(plan['profile']) == set(plan['official_points']) and
             all(p['weight'] > 0 and p['benchmark'] for p in plan['profile'].values()),
             'Official profile requires original positive weights and benchmark names for every point')


def _native(artifact, folder):
    """Keep duplicate printed names as multisets, including frame timestamps."""
    _artifacts([artifact], folder)
    raw = (folder / artifact['path']).read_text()
    _require('Difftest enabled.' in raw, 'DiffTest must actually be enabled')
    _require(not re.search(r'HIT BAD TRAP|Assertion failed|DIFFTEST FAILED|REG MISMATCH|ABORT at|core \d+ is stuck', raw, re.I),
             'Error in RTL log')
    frames = {}
    for stamp, module, name, value in re.findall(r'\[PERF\s*\]\[time=\s*(\d+)\] (.*): ([^,]+),\s*(-?\d+)', raw):
        frames.setdefault(int(stamp), {}).setdefault(module + '.' + name, []).append(int(value))
    _require(frames, 'Missing native PERF frames')
    canonical = {str(t): {k: sorted(v) for k, v in values.items()} for t, values in frames.items()}
    denominators = []
    for stamp in sorted(frames):
        counts = []
        for suffix in ('.rob.clock_cycle', '.rob.commitInstr'):
            found = [v for k, v in frames[stamp].items() if k.endswith(suffix)]
            _require(len(found) == 1 and len(found[0]) == 1, 'Missing/ambiguous single-core ROB denominator')
            counts.append(found[0][0])
        denominators.append(counts)
    counts = denominators[-1]
    return dict(cycles=counts[0], instructions=counts[1], counters_sha256=digest(canonical),
                frames=len(frames), good_trap='HIT GOOD TRAP' in raw,
                instruction_limit='EXCEEDING CYCLE/INSTR LIMIT' in raw,
                frame_instructions=[n[1] for n in denominators])


def _measurement(value, round_, plan, folder, points=None, micro=False, official=False):
    identity = dict(plan['measurement_identity'], **plan['micro_overrides']) if micro else plan['measurement_identity']
    _require(value['identity'] == identity, 'RTL comparison identity mismatch')
    _require(value['binary_sha256'] == round_['binary']['sha256'] and
             value['config_sha256'] == round_['config']['sha256'], 'Candidate binary/config identity mismatch')
    samples = value['samples']
    ids = [s['id'] for s in samples]
    _require(ids and len(ids) == len(set(ids)), 'Missing/duplicate measured points')
    if points is not None:
        _require(set(ids) == set(points), 'Incomplete or changed measurement scope')
    for s in samples:
        _require(min(s[k] for k in ('cycles', 'instructions', 'baseline_cycles', 'baseline_instructions')) > 0,
                 'Native cycles and actual instruction denominators must be positive')
        _require(s['returncode'] == s['difftest_failures'] == 0, 'Failed termination or DiffTest')
        _require(s['termination'] == ('GOOD TRAP' if micro else plan['measurement_identity']['termination']),
                 'Wrong termination contract')
        for prefix, artifact in (('baseline_', s['baseline_log']), ('', s['log'])):
            native = _native(artifact, folder)
            _require(native['cycles'] == s[prefix + 'cycles'] and native['instructions'] == s[prefix + 'instructions'],
                     'Measurement disagrees with native ROB counters')
            _require(native['good_trap'] if micro else native['frames'] == 2 and native['instruction_limit'],
                     'Missing GOOD TRAP or complete warmup/ROI termination')
            if not micro:
                # Native retirement groups can cross a requested boundary.
                expected = [int(plan['measurement_identity'][k]) for k in ('warmup', 'roi')]
                _require(all(abs(actual - requested) < 128 for actual, requested in
                             zip(native['frame_instructions'], expected)), 'Partial warmup/ROI window')
    gains = {s['id']: 100 * ((s['baseline_cycles'] / s['baseline_instructions']) /
                            (s['cycles'] / s['instructions']) - 1) for s in samples}
    geo = 100 * math.expm1(sum(math.log1p(g / 100) for g in gains.values()) / len(gains))
    score = geo
    if official:
        totals = {}
        for s in samples:
            p = plan['profile'][s['id']]
            before, after = totals.get(p['benchmark'], (0., 0.))
            totals[p['benchmark']] = (before + p['weight'] * s['baseline_cycles'] / s['baseline_instructions'],
                                      after + p['weight'] * s['cycles'] / s['instructions'])
        score = 100 * math.expm1(sum(math.log(a / b) for a, b in totals.values()) / len(totals))
    return dict(scope=value['scope'], gain_pct=score, equal_point_geomean_pct=geo, point_gains_pct=gains,
                worst_gain_pct=min(gains.values()))


def _gate1(round_, plan, folder):
    _require(round_['variant'] != round_['control'] and round_['control'] == 'off', 'Compare each candidate to fixed off baseline')
    _require(all(round_[k].strip() for k in ('hypothesis', 'falsifier', 'change')), 'Pre-register hypothesis, falsifier and minimal change')
    _artifacts([round_[k] for k in ('source_patch', 'binary', 'config')], folder)
    _require(set(round_['tier0']) == set(TIER0_CHECKS), 'Missing Tier 0 configuration/test coverage')
    for name, check in round_['tier0'].items():
        _require(check['passed'], 'Tier 0 failed: ' + name)
        _artifacts(check['evidence'], folder)
    _require(round_['added_state_bits'] is not None and round_['added_state_bits'] >= 0, 'Unknown hardware state cost')
    _review(round_['cost_review'], folder)
    _require(set(plan['micro_gain_points']).isdisjoint(plan['micro_guard_points']), 'Use distinct benefit and adversarial microbenchmarks')
    return _measurement(round_['tier1'], round_, plan, folder,
                        plan['micro_gain_points'] + plan['micro_guard_points'], micro=True)


def _evaluate(round_, plan, folder):
    _gate1(round_, plan, folder)
    aligned = round_['alignment']
    ids = [p['id'] for p in aligned]
    _require(len(ids) == len(set(ids)) and set(ids) == set(plan['fast_points']), 'Align every fast point against official CI baseline')
    for p in aligned:
        _require(_native(p['official_log'], folder) == _native(p['local_log'], folder),
                 'Baseline must be 0-cycle bit-exact: ' + p['id'])
    result = _measurement(round_['tier2'], round_, plan, folder, plan['fast_points'])
    for s in round_['tier2']['samples']:
        p = next(p for p in aligned if p['id'] == s['id'])
        _require(s['baseline_log'] == p['local_log'], 'Measured baseline differs from aligned baseline')
    return result


def _meets_goal(result, round_, plan):
    return (round_['cost_acceptable'] and result['gain_pct'] >= plan['min_gain_pct'] and
            result['worst_gain_pct'] >= -plan['max_regression_pct'] and
            round_['added_state_bits'] <= plan['max_state_bits'])


def decide(rounds, plan, folder):
    """Recompute the fixed screen for every round, including losing ablations."""
    _require([r['round'] for r in rounds] == list(range(1, len(rounds) + 1)), 'Rounds must be contiguous and append-only')
    _require(len(rounds) <= plan['max_rounds'], 'Frozen round budget exceeded')
    results = []
    for r in rounds:
        results.append(_evaluate(r, plan, folder))
        _review(r['diagnosis'], folder)
        _review(r['ablation'], folder)
    current, result = rounds[-1], results[-1]
    official = None
    if current['tier3'] is not None:
        _require(_meets_goal(result, current, plan), 'Tier 3 requires a profitable low-cost Tier 2 candidate')
        _require(current['tier3']['scope'] == plan['official_scope'], 'Wrong official CI scope')
        official = _measurement(current['tier3'], current, plan, folder, plan['official_points'], official=True)
    if official is not None and _meets_goal(official, current, plan):
        decision = 'gain'
    elif official is None and _meets_goal(result, current, plan):
        decision = 'ready_for_ci'
    elif current['mechanism_upper_bound_pct'] is not None:
        observed = official if official is not None else result
        _require(max(0., observed['gain_pct']) <= current['mechanism_upper_bound_pct'] < plan['min_gain_pct'],
                 'A stopping upper bound must be below the registered gain target')
        _artifacts(current['upper_bound_evidence'], folder)
        decision = 'stop_upper_bound'
    elif len(rounds) >= plan['max_rounds']:
        decision = 'stop_budget'
    else:
        _require(current['next_hypothesis'].strip(), 'Negative/weak/expensive candidate requires a falsifiable next hypothesis')
        decision = 'iterate'
    return dict(decision=decision, round=current['round'], variant=current['variant'],
                fast_screen=result, official=official, history=results,
                full_signoff=decision == 'gain', agent_auto_accept=False)


def run_stage(config, stage):
    """Validate evidence only; stage names keep the existing CLI/flow contract."""
    folder = ROOT / config['experiment_dir']
    plan = validate('rtl_plan', load(folder / 'rtl_plan.json'))
    _require(plan['paper_id'] == config['paper_id'], 'RTL plan experiment identity mismatch')
    rounds = [validate('rtl_round', r) for r in load(folder / 'rtl_rounds.json')]
    _require(rounds, 'At least one RTL round is required')
    current = rounds[-1]
    files = dict(spec='spec_receipt.json', freeze='freeze_receipt.json', gate1='gate1_receipt.json',
                 evaluate='evaluate_receipt.json', diagnose='diagnose_receipt.json',
                 adapt='adaptation.json', finalize='experiment_summary.json')
    _require(stage in files, 'RTL supports spec/freeze/gate1/evaluate/diagnose/adapt/finalize')
    result = dict(passed=True, target='rtl', plan_sha256=digest(plan), rounds_sha256=digest(rounds),
                  comparison_mode=comparison.mode(config),
                  agent_auto_accept=False)
    if stage != 'spec':
        _preaudit(plan, folder)
        if config.get('baseline_policy') == 'latest_mainline':
            pin = folder / 'baseline_receipt.json'
            _require(pin.is_file() and load(pin)['revision'] == plan['rtl_revision'],
                     'RTL plan must use the frozen upstream mainline revision')
        if stage != 'freeze':
            frozen = load(folder / 'freeze_receipt.json')
            _require(frozen['plan_sha256'] == digest(plan), 'Plan changed after pre-audit; use a new experiment')
    if stage == 'freeze' and (folder / files[stage]).exists():
        _require(load(folder / files[stage])['plan_sha256'] == digest(plan), 'Cannot change frozen gain/cost/scope/budget contract')
    if stage == 'gate1':
        result['microbenchmarks'] = _gate1(current, plan, folder)
    elif stage == 'evaluate':
        result['fast_screen'] = _evaluate(current, plan, folder)
    elif stage == 'diagnose':
        result['fast_screen'] = _evaluate(current, plan, folder)
        _review(current['diagnosis'], folder)
    elif stage in ('adapt', 'finalize'):
        history_path = folder / 'rtl_history.json'
        history = load(history_path) if history_path.exists() else []
        _require(len(rounds) >= len(history), 'Previously decided RTL rounds are immutable; append a new round')
        for i, old in enumerate(history):
            editable = ('tier3', 'independent_review', 'diagnosis', 'ablation', 'next_hypothesis') if i == len(rounds) - 1 else ()
            _require({k: v for k, v in old.items() if k not in editable} ==
                     {k: v for k, v in rounds[i].items() if k not in editable},
                     'Previously decided RTL rounds are immutable; append a new round')
            if old['tier3'] is not None:
                _require(old['tier3'] == rounds[i]['tier3'], 'Existing official results are immutable; append a new round')
        result.update(decide(rounds, plan, folder))
        if stage == 'finalize':
            _require(result['decision'] != 'iterate', 'Continue diagnosis/ablation; route is not closed')
            _require(result['decision'] != 'ready_for_ci', 'Tier 3 official CI evidence pending; no RTL signoff')
            _require(current['independent_review']['passed'], 'Independent RTL evidence review required')
            _artifacts(current['independent_review']['evidence'], folder)
            result['limitations'] = ['Fast screen uses equal-point geomean; official score uses frozen profile weights. Physical PPA is separate.',
                'Budget stop does not falsify the mechanism; no automatic acceptance.']
        save(history_path, rounds)
    save(folder / files[stage], result)
    if stage in ('gate1', 'finalize'):
        verdict = dict(schema_version=1, paper_id=config['paper_id'], baseline_run_id='off',
            comparison_mode=comparison.mode(config),
            candidate_run_id=current['variant'], passed=True, full_signoff=result.get('full_signoff', False),
            checks={'rtl_evidence_gates': True}, evidence=[str(folder / files[stage])], errors=[], agent_auto_accept=False)
        save(folder / ('audit_verdict.json' if stage == 'finalize' else 'gate1_audit.json'), validate('audit_verdict', verdict))
    if stage in ('adapt', 'finalize'):
        action = {
            'gain': '达到收益与回退目标',
            'ready_for_ci': '快筛达标，待正式 CI',
            'stop_budget': '预算用尽，尚未证明机制无效',
            'stop_upper_bound': '当前证据支持的收益上界低于目标',
            'iterate': '当前方案未达标，继续验证新假设',
        }[result['decision']]
        review = '已完成独立审查' if stage == 'finalize' else '探索阶段，尚未完成最终审查'
        rows = [f"# {config['title']}", '', f"**{action}** · {review}", '',
                f"目标收益 ≥ {plan['min_gain_pct']}%，单点回退 ≤ {plan['max_regression_pct']}%，"
                f"新增状态 ≤ {plan['max_state_bits']} bit。物理 PPA 需单独验证。", '',
                f"正式范围 `{plan['official_scope']}` · 冻结权重收益 " +
                (f"{result['official']['gain_pct']:+.4f}%" if result['official'] else '暂无'), '',
                '## 各轮快筛', '',
                '| 轮次 / 候选 | 等权几何收益 | 最差点 | 新增状态 bit |', '|---|---:|---:|---:|']
        rows += [f"| {r['round']} / {r['variant']} | {m['gain_pct']:+.4f}% | {m['worst_gain_pct']:+.4f}% | {r['added_state_bits']} |"
                 for r, m in zip(rounds, result['history'])]
        rows += ['', '## 当前改动与诊断', '', current['change'], '', current['diagnosis']['conclusion'],
                 '', current['ablation']['conclusion']]
        if result['decision'] == 'iterate':
            rows += ['', '## 下一步', '', current['next_hypothesis']]
        rows += ['', '## 证据', '', '[计划](rtl_plan.json) · [逐轮记录](rtl_rounds.json) · '
                 + ('[审查](audit_verdict.json)' if stage == 'finalize' else '[本轮决策](adaptation.json)')]
        write_report(folder / 'rtl_report.md', '\n'.join(rows) + '\n')
    return result
