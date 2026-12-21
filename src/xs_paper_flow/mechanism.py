"""Paired evidence for follow-up experiments, independent of suite scoring."""

import math

from .common import digest

# Descriptive screen in fractional IPC gain, not a significance test.
FLOOR = .002


def split(rows):
    gains = sorted((r for r in rows if r['speedup'] >= FLOOR), key=lambda r: -r['speedup'])
    losses = sorted((r for r in rows if r['speedup'] <= -FLOOR), key=lambda r: r['speedup'])
    return gains, losses


def binding(rows, signals, baseline, candidate):
    """Bind offline diagnostics to both measured windows without reopening raw files."""
    names = {r['id'] for r in rows}
    def identity(ledger):
        return ledger['run_id'], {p['id']: (p['stats_sha256'], p['instructions'], p['cycles'], p['counters'])
                                  for p in ledger['points'] if p['id'] in names}
    return digest([rows, signals, identity(baseline), identity(candidate)])


PRESSURE_COUNTERS = dict(
    l1d_mpki=['system.cpu.dcache.demandMisses::total'],
    l2_mpki=[f'system.l2_wrappers.slices{i}.inner_cache.demandMisses::total' for i in range(4)],
    l3_mpki=['system.l3.demandMisses::total'],
    l2_unused_ki=['system.l2_wrappers.prefetcher.pfUnused'],
    l2_late_ki=['system.l2_wrappers.prefetcher.pfLate'],
    l2_mshr_blocked_ki=[f'system.l2_wrappers.slices{i}.inner_cache.blockedCycles::no_mshrs' for i in range(4)],
    bytes_per_inst=['system.mem_ctrls.bytesRead::total', 'system.mem_ctrls.bytesWritten::total'],
)


def pressure(raw, instructions):
    rates = {}
    for metric, keys in PRESSURE_COUNTERS.items():
        scale = 1 if metric == 'bytes_per_inst' else 1000
        rates[metric] = (sum(raw[k] for k in keys) * scale / instructions
                         if all(raw.get(k) is not None for k in keys) else None)
    return rates


def workload_gain(rows):
    def weighted(key):
        return math.fsum(r['full_profile_weight'] * r[key] for r in rows)
    return weighted('before_cpi') / weighted('after_cpi') - 1 if rows else None


def summarize(points):
    """Require consistent winner predictions and paired pressure before proposing a gate."""
    gains, losses = split(points)
    groups = dict(gainers=gains, losers=losses)
    by_workload = {}
    for p in points:
        by_workload.setdefault(p['workload'], []).append(p)
    workloads = [dict(workload=w, speedup=workload_gain(rows), measured_points=len(rows))
                 for w, rows in by_workload.items()]
    up, down = split(workloads)

    consistency = []
    for i, signal in enumerate(points[0]['signals'] if points else []):
        check = dict(metric=signal['metric'], direction=signal['direction'])
        for key, group in groups.items():
            matches = [p['signals'][i]['matched'] for p in group]
            check[key] = dict(matched=matches.count(True), measured=len(group)-matches.count(None))
        consistency.append(check)
    contrasts, separable = [], []
    if gains and losses:
        expected = {s['metric'] for s in consistency}
        for metric, keys in PRESSURE_COUNTERS.items():
            # Do not count the predicted effect itself as independent interference.
            if not expected.isdisjoint(keys):
                continue
            # Missing observations cannot establish a consistent direction.
            if all(p['pressure'][metric]['delta'] is not None and
                   sign * p['pressure'][metric]['delta'] > 0
                   for sign, group in ((-1, gains), (1, losses)) for p in group):
                contrasts.append(metric)
                # A direction in an A/B comparison is not a runtime trigger.
                if max(p['pressure'][metric]['after'] for p in gains) < min(
                        p['pressure'][metric]['after'] for p in losses):
                    separable.append(metric)
        predicted = (any(s['direction'] != 'nonzero' for s in consistency)
                     and all(s['gainers']['matched'] == len(gains) for s in consistency))
        paired = all(s['losers']['measured'] == len(losses) for s in consistency)
        status = 'promising_needs_gating' if contrasts and predicted and paired else 'mixed_confounded'
        hypothesis = ('赢家均符合预登记方向。' if predicted else '赢家的预登记信号有缺失、不符或仅能说明触发。')
        if not paired:
            hypothesis += '输家的预登记信号有缺测。'
        if contrasts:
            hypothesis += '、'.join(contrasts) + ' 在赢家下降、输家上升。'
            if separable:
                change = '仅对 ' + '、'.join(separable) + ' 中一个指标做高压限流'
            else:
                hypothesis += '候选整窗均值无法用单一高压阈值分开两端。'
                change = '仅收窄触发范围'
            experiment = ('同点对照关闭、原候选和' + change + '的变体。'
                          '若输家压力和回退未同步减轻，或赢家收益消失，则不支持该门控。')
        else:
            hypothesis += '尚未找到方向一致的资源压力差异。'
            experiment = '先补齐两端触发与阻塞计数，再只收窄触发范围，对照赢家收益和输家回退。'
    elif gains:
        status = 'local_gain_observed'
        hypothesis = '已测范围存在局部收益，需核实触发条件和覆盖。'
        experiment = '复测赢家并补测退化哨兵，核实预登记信号。'
    else:
        status = 'insufficient_evidence'
        hypothesis = '当前未观察到超过筛查阈值的赢家，不能推断机制无效。'
        experiment = '在敏感点核实机制触发和局部效果，并用单变量消融检查干扰。'
    return dict(status=status, speedup_floor=FLOOR, hypothesis=hypothesis, next_experiment=experiment,
                signal_consistency=consistency, contrasting_pressure=contrasts,
                separable_high_pressure=separable, points=points,
                workloads=dict(gainers=up, losers=down),
                **{key: [p['id'] for p in group] for key, group in groups.items()},
                agent_auto_accept=False)
