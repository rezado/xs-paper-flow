"""Read-only GEM5 archive triage. Promotion is local prioritization, never CI acceptance."""

from collections import Counter, defaultdict
import csv
import math
import os
from pathlib import Path

from . import diagnostics, evaluation, paper_report
from .common import ROOT, load, save
from .schemas import validate

DEFAULTS = dict(
    promote_gain=0.001,
    max_loss=0.05,
    guard_loss=0.02,
    weighted=0.8,
    geometric=0.2,
    uncertainty=0.002,
    regression=0.05,
    guard=0.1,
    cost_per_kib=0.00001,
    screen=0.25,
    tier1=0.5,
    tier2=0.75,
    full=1.0,
)
ORDER = ('promoted', 'candidate', 'needs_tuning', 'rejected', 'failed', 'in_progress')
ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, ArithmeticError, IndexError)


def rules(overrides):
    if (
        set(overrides) - DEFAULTS.keys()
        or not all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in overrides.values())
        or any(overrides.get(k, 0) > 1 for k in ('screen', 'tier1', 'tier2', 'full'))
    ):
        raise ValueError('Expected nonnegative ranking parameters and stage confidence in [0, 1]')
    return DEFAULTS | overrides


def _optional(path):
    return load(path) if path.is_file() else {}


def _ledger(path, paper_id):
    data = validate('eval_ledger', load(path))
    if data['paper_id'] != paper_id:
        raise ValueError('账本论文身份不匹配')
    if data['variant'] != path.parent.name:
        summary = _optional(path.parent.parent / 'mvp_summary.json')
        if summary.get('variants', {}).get(path.parent.name, {}).get('run_id') != data['run_id']:
            raise ValueError('账本变体身份不匹配')
    if any(p['status'] == 'failed' for p in data['points']):
        raise ValueError('存在失败点')
    if (
        not data['points']
        or any(p['status'] != 'success' for p in data['points'])
        or len(data['points']) != len(data['launches'])
    ):
        raise InterruptedError('测量终态不完整')
    return data


def _audit(path, off, ledger):
    verdict = validate('audit_verdict', load(path))
    if (
        verdict['baseline_run_id'] != off['run_id']
        or verdict['candidate_run_id'] != ledger['run_id']
        or verdict['paper_id'] != ledger['paper_id']
        or verdict['agent_auto_accept']
        or not verdict['passed']
        or verdict['errors']
        or not all(verdict['checks'].values())
        or not verdict['checks'].get('normal_terminal_and_difftest')
        or not verdict['checks'].get('scope_complete')
    ):
        raise ValueError(f'审计失败或身份不匹配 {path} {verdict["errors"][:1]}')
    return verdict


def _baseline(folder, cfg):
    base = folder / cfg.get('baseline_variant', 'off')
    off = _ledger(base / 'eval_ledger.json', cfg['paper_id'])
    eq_path = base / 'functional_equivalence.json'
    if not eq_path.exists() and (folder.parent / base.name / eq_path.name).exists():
        eq_path = folder.parent / base.name / eq_path.name
    if not eq_path.exists():
        raise InterruptedError('缺少 OFF 严格等价回执')
    eq = load(eq_path)
    ids = {p['id'] for p in off['points']}
    frozen = ROOT / cfg.get('baseline_ledger', '')
    if frozen.is_file() and load(frozen)['run_id'] != eq['baseline_run_id']:
        raise ValueError('OFF 回执与冻结基线身份不匹配')
    if (
        eq.get('comparison_kind') != 'OFF_functional_equivalence_only'
        or not eq.get('baseline_run_id')
        or eq['passed'] is not True
        or eq['candidate_run_id'] != off['run_id']
        or len(eq['points']) != len(ids)
        or {p['id'] for p in eq['points']} != ids
        or not all(
            p['passed']
            and p['ini_zero_diff']
            and p['nonhost_stats_byte_equal']
            and p['deterministic_file_sets_equal']
            and not p['changed_files']
            for p in eq['points']
        )
    ):
        raise ValueError('OFF 不等价或覆盖范围不匹配')
    audit = base / 'audit_verdict.json'
    if len(ids) == 145 and not audit.exists():
        raise InterruptedError('缺少完整 OFF 审计')
    if audit.exists() and not _audit(audit, off, off)['full_signoff'] and len(ids) == 145:
        raise ValueError('OFF 全量审计未通过')
    return off, eq_path


def _measure(folder, cfg, spec, off, row, policy):
    path = folder / row['variant']
    ledger = _ledger(path / 'eval_ledger.json', cfg['paper_id'])
    row.update(
        points=len(ledger['points']),
        run_id=ledger['run_id'],
        baseline_run_id=off['run_id'],
        profile=off['identity']['profile_sha256'],
        source_base=off['identity']['source_base_git_sha'],
    )
    if off['identity'] != ledger['identity'] or set(off['population']) != set(ledger['population']):
        raise ValueError('非同二进制 OFF 或点集不一致')
    control = off
    pair = _optional(path / 'pair_audit.json')
    if pair and pair['baseline_run_id'] != off['run_id']:
        for proof in folder.glob('*/pair_audit.json'):
            if load(proof)['candidate_run_id'] == pair['baseline_run_id']:
                control = _ledger(proof.parent / 'eval_ledger.json', cfg['paper_id'])
                _audit(proof, off, control)
                if control['identity'] != off['identity']:
                    raise ValueError('配对对照身份不匹配')
                row['baseline_run_id'] = control['run_id']
                break
    before = {p['id']: p for p in control['points']}
    gains = {}
    for p in ledger['points']:
        b = before[p['id']]
        if not b['checkpoint_sha256'] or p['checkpoint_sha256'] != b['checkpoint_sha256']:
            raise ValueError('checkpoint 不匹配')
        gains[p['id']] = (b['cycles'] / b['instructions']) / (p['cycles'] / p['instructions']) - 1
    funnel = _optional(path / 'funnel/funnel.json')
    if funnel and funnel['run_id'] != ledger['run_id']:
        raise ValueError('分级评估与账本身份不匹配')
    tier = funnel.get('final_tier')
    if tier and not set(ledger['tiers'][str(tier)]) <= gains.keys():
        raise ValueError('分级评估缺点')
    decision = funnel['tiers'][-1]['decision'] if funnel else {}
    audits = [path / 'audit_verdict.json', path / 'tier3_audit.json']
    if tier:
        audits.append(path / f'funnel/tier{tier}_audit.json')
    else:
        audits += [path / 'gate1_audit.json', path / 'pair_audit.json', path / 'guard_audit.json']
    audit = next((a for a in audits if a.exists()), None)
    if not audit:
        raise InterruptedError('缺少候选审计')
    row['audit'] = str(audit)
    verdict = _audit(audit, control, ledger)
    gate = path / 'gate1_audit.json'
    if gate != audit and gate.exists():
        _audit(gate, off, ledger)
    full = (
        verdict['full_signoff']
        and len(gains) == 145
        and set(gains) == set(ledger['population'])
        and audit.name not in ('pair_audit.json', 'guard_audit.json')
    )
    if full:
        decision = {}
    elif decision.get('action') == 'diagnose' and not decision.get('route_status'):
        decision['route_status'] = 'reject_candidate'
    stage = 'full' if full else 'tier2' if tier == 2 else 'tier1' if tier == 1 else 'screen'
    weighted = ledger['summary'].get('delta_spec06')
    row['weight_source'] = str(path / 'eval_ledger.json') if weighted is not None else None
    dataset = path / 'funnel/dataset.json'
    if not dataset.exists() and cfg.get('dataset'):
        dataset = ROOT / cfg['dataset']
    if dataset.is_file() and len(before) == len(off['population']):
        scope = ledger['tiers'][str(tier)] if tier and not full else list(gains)
        weighted = diagnostics.score(load(dataset), control, evaluation.subset(ledger, scope))[0][
            'delta_spec06'
        ]
        row['weight_source'] = str(dataset)
    geometric = math.expm1(math.fsum(math.log1p(x) for x in gains.values()) / len(gains))
    guards = set(spec.get('guard_points', []))
    guard = min((gains[k] for k in guards & gains.keys()), default=None)
    worst = min(gains.values())
    bits = _optional(path / 'impl_manifest.json').get('hardware_bits', {})
    cost = next(
        (
            bits[k]
            for k in (
                'incremental_bits_vs_baseline',
                'complete_hardware_bits',
                'logical_predictor_table_bits',
                'logical_state_budget_bits',
            )
            if bits.get(k) is not None
        ),
        spec.get('hardware_bits', {}).get('complete_hardware_bits'),
    )
    confidence = policy[stage] * min(1, len(gains) / 145)
    benefit = policy['weighted'] * (weighted or 0) + policy['geometric'] * geometric
    penalty = (
        policy['uncertainty'] * (1 - confidence)
        + policy['regression'] * max(0, -worst)
        + policy['guard'] * max(0, -(guard or 0))
        + policy['cost_per_kib'] * max(0, cost or 0) / 8192
    )
    row.update(
        stage=stage,
        weighted_gain=weighted,
        geometric_gain=geometric,
        worst_gain=worst,
        worst_point=min(gains, key=gains.get),
        guard_gain=guard,
        hardware_bits=cost,
        confidence=confidence,
        benefit=benefit,
        penalty=penalty,
        score=confidence * benefit - penalty,
        route=decision.get('route_status'),
        correct=True,
    )
    if decision.get('route_status') == 'reject_candidate':
        status, reason = 'rejected', '分级评估已止损 ' + decision['reason']
    elif decision.get('route_status') == 'continue_route_distill':
        status, reason = 'needs_tuning', '早停，有局部收益待消融'
    elif max(gains.values()) <= 0 and (weighted is None or weighted <= 0):
        status, reason = 'rejected', '已测点均无正收益'
    elif worst < -policy['max_loss'] or (guard is not None and guard < -policy['guard_loss']):
        status, reason = 'needs_tuning', '局部正收益，最差点或护栏回退超限'
    elif weighted is not None and weighted <= 0:
        status, reason = 'needs_tuning', '局部正收益，加权收益未转正'
    elif full and weighted is not None and weighted >= policy['promote_gain'] and guards <= gains.keys():
        status, reason = 'promoted', '全量加权收益达标，回退与护栏通过'
    else:
        status, reason = 'candidate', '尚缺完整验证或收益未达晋级门槛'
    row.update(status=status, reason=reason)


def experiment(folder, policy):
    """One row per declared variant, including failed or unfinished evidence."""
    rows = []
    base = dict(experiment=str(folder), paper_id=folder.name, stage='pending', correct=False, points=0)
    try:
        cfg = _optional(folder / 'experiment.json') or _optional(folder / 'mvp_summary.json')
        spec = _optional(folder / 'paper_spec.json')
        if cfg.get('target') == 'rtl':
            return []
        if not cfg:
            cfg = dict(paper_id=load(next(folder.glob('*/eval_ledger.json')))['paper_id'])
        base.update(paper_id=cfg['paper_id'], title=cfg.get('title') or spec.get('title', cfg['paper_id']))
        names = set(cfg.get('variants') or [p.parent.name for p in folder.glob('*/eval_ledger.json')])
        names.discard(cfg.get('baseline_variant', 'off'))
        state = _optional(folder / 'flow_state.json')
        base['stage'] = state.get('current_stage') or state.get('status', 'pending')
        if not names or not (folder / cfg.get('baseline_variant', 'off') / 'eval_ledger.json').exists():
            raise InterruptedError('等待实现或 OFF 账本')
        off, eq = _baseline(folder, cfg)
        for name in sorted(names):
            row = dict(
                base, variant=name, ledger=str(folder / name / 'eval_ledger.json'), equivalence=str(eq)
            )
            try:
                _measure(folder, cfg, spec, off, row, policy)
            except (InterruptedError, FileNotFoundError) as exc:
                row.update(status='in_progress', reason=str(exc))
            except ERRORS as exc:
                row.update(status='failed', reason=str(exc)[:400])
            rows.append(row)
        final = _optional(folder / 'audit_verdict.json')
        if final and not final.get('passed'):
            raise ValueError('最终审计未通过 ' + str(final.get('errors', [])[:1]))
        if state.get('status') == 'blocked' and not final:
            raise ValueError(state.get('error', '单篇流程受阻'))
    except InterruptedError as exc:
        rows = [dict(base, status='in_progress', reason=str(exc))]
    except (*ERRORS, StopIteration) as exc:
        rows = [dict(base, status='failed', reason=str(exc)[:400])]
    return rows


def priority(row):
    return (
        ORDER.index(row['status']),
        -row.get('score', 0),
        -row['points'],
        row['paper_id'],
        row.get('variant', ''),
    )


def task_rows(folder, task, policy):
    if task.get('status') in ('failed', 'timeout'):
        return [
            dict(
                paper_id=task['id'],
                title=task.get('title', task['id']),
                experiment=str(folder),
                stage=task['stage'],
                status='failed',
                reason=task['reason'],
                correct=False,
                points=0,
            )
        ]
    return experiment(folder, policy)


def scan(roots, policy):
    folders, tasks = set(), {}
    for root in roots:
        if not root.is_dir():
            raise ValueError(f'Expected an experiment or batch directory: {root}')
        for directory, dirs, files in os.walk(root.resolve()):
            path = Path(directory)
            if '.git' in dirs and path != root.resolve():
                dirs.clear()
                continue
            if 'queue.json' in files:
                for task in load(path / 'queue.json').get('tasks', []):
                    if 'experiment' in task:
                        tasks[Path(task['experiment']).parent.resolve()] = task
            if 'experiment.json' in files or 'mvp_summary.json' in files:
                folders.add(path)
            if 'eval_ledger.json' in files:
                dirs.clear()
                folders.add(path.parent)
    return [
        row
        for folder in sorted(folders | tasks.keys())
        for row in task_rows(folder, tasks.get(folder, {}), policy)
    ]


def write(rows, out, policy):
    groups = defaultdict(list)
    for row in sorted(rows, key=priority):
        groups[row['paper_id']].append(row)
    leaders = [dict(items[0], rank=i, variants=items) for i, items in enumerate(groups.values(), 1)]
    totals = dict(Counter(p['status'] for p in leaders))
    save(out / 'leaderboard.json', dict(rules=policy, counts=totals, papers=leaders, agent_auto_accept=False))
    columns = (
        'rank paper_id title status reason variant stage correct points weighted_gain geometric_gain '
        'worst_gain worst_point guard_gain hardware_bits confidence benefit penalty score experiment '
        'ledger equivalence audit profile source_base'
    ).split()
    with (out / 'leaderboard.csv').open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(leaders)
    lines = [
        '# GEM5 论文探索排行榜',
        '',
        '按决策分组，组内按分数排序。仅作本地优先级，正式验收待 CI。'
        '加权列为各自 OFF 和已测范围的 SPEC06 估计。不同基线与点集不能直接比较。',
        '',
        '| 排名 | 论文 | 决策 | 最佳变体 | 阶段 / 点数 | 加权 | 点几何 | 最差 | 护栏 | 分数 | 理由 |',
        '|---:|---|---|---|---|---:|---:|---:|---:|---:|---|',
    ]
    for p in leaders:
        metrics = [
            paper_report._pct(p.get(k))
            for k in ('weighted_gain', 'geometric_gain', 'worst_gain', 'guard_gain')
        ]
        cells = [
            p['rank'],
            p.get('title', p['paper_id']),
            p['status'],
            p.get('variant', '—'),
            f"{p['stage']} / {p['points']}",
            *metrics,
            f"{p['score']:.6f}" if 'score' in p else '—',
            p['reason'],
        ]
        lines.append('| ' + ' | '.join(paper_report._text(str(x)) for x in cells) + ' |')
    for status in ORDER:
        if status in totals:
            lines.extend(['', '## ' + status, ''])
            for p in leaders:
                if p['status'] == status:
                    evidence = [p[k] for k in ('experiment', 'ledger', 'equivalence', 'audit') if k in p]
                    lines.append(
                        f"- {p['paper_id']} / {p.get('variant', '—')} "
                        + ' · '.join(f'`{e}`' for e in evidence)
                    )
    (out / 'leaderboard.md').write_text('\n'.join(lines) + '\n')
    return dict(papers=len(leaders), counts=totals, output=str(out / 'leaderboard.json'))
