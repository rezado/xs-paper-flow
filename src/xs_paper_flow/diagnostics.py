"""Weighted attribution, measured predictions and read-only xs-perf bridges."""

from __future__ import annotations

from collections import defaultdict
import csv
import math
from pathlib import Path
import subprocess
import sys

from .common import PERF, RUNTIME, fast_eval_imports, load, save, sha256
from .schemas import validate

TOOLS = {
    'identity': '01_audit/audit_identity.py',
    'compare': '02_triage/compare_weighted_csv.py',
    'profile': '03_hotspots/profile_report.py',
    'dip': '03_hotspots/analyze_dip.py',
    'pc': '03_hotspots/pc_software_context.py',
    'prefetch': '04_diagnostics/gem5_prefetch/analyze.py',
    'report': '05_reporting/build_insight_report.py',
}


def tool(name, args, output):
    import os
    script = PERF / TOOLS[name]
    command = [sys.executable, str(script), *map(str, args)]
    result = subprocess.run(command, capture_output=True, text=True,
                            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(RUNTIME)))
    receipt = dict(command=command, script_sha256=sha256(script), returncode=result.returncode,
                   stdout=result.stdout, stderr=result.stderr)
    save(output, receipt)
    return receipt


def score(dataset, baseline, candidate):
    """Runtime-weight ratio estimate; unmeasured benchmarks stay explicitly null."""
    lookup = {p['id']: p for p in dataset['points']}
    a = {p['id']: p for p in baseline['points'] if p['status'] == 'success'}
    b = {p['id']: p for p in candidate['points'] if p['status'] == 'success'}
    if baseline['identity']['binary_sha256'] != candidate['identity']['binary_sha256']:
        raise ValueError('Same-binary OFF baseline required; frozen old binary is not comparable')
    if not lookup.keys() <= a.keys():
        raise ValueError('Full same-binary baseline is required for A-runtime coefficients')
    coverage, lengths, totals = defaultdict(float), {}, defaultdict(float)
    for p in lookup.values():
        coverage[p['workload']] += p['weight']
        lengths[p['workload']] = p['instructions']
    for workload, length in lengths.items():
        bm = next(p['benchmark'] for p in lookup.values() if p['workload'] == workload)
        totals[bm] += length
    full_q = {name: p['weight'] / coverage[p['workload']] * p['instructions'] / totals[p['benchmark']]
              for name, p in lookup.items()}
    runtime = {name: full_q[name] * a[name]['cycles'] / a[name]['instructions'] for name in lookup}
    full_runtime = defaultdict(float)
    for name, value in runtime.items():
        full_runtime[lookup[name]['benchmark']] += value
    mass, after, contributions = defaultdict(float), defaultdict(float), []
    for name in sorted(b):
        p, before, target = lookup[name], a[name], b[name]
        bm = p['benchmark']
        coef = runtime[name] / full_runtime[bm]
        ratio = (target['cycles'] / target['instructions']) / (before['cycles'] / before['instructions'])
        mass[bm] += coef
        after[bm] += coef * ratio
        contributions.append(dict(id=name, benchmark=bm, workload=p['workload'],
             full_profile_weight=full_q[name], a_runtime_coefficient=coef,
             before_cpi=before['cycles'] / before['instructions'],
             after_cpi=target['cycles'] / target['instructions'],
             speedup=1 / ratio - 1,
             weighted_delta_cpi=full_q[name] * (target['cycles'] / target['instructions'] - before['cycles'] / before['instructions'])))
    ratios = {bm: after[bm] / mass[bm] for bm in mass}
    for row in contributions:
        bm = row['benchmark']
        ratio = ratios[bm]
        factor = math.log(ratio) / (ratio - 1) if abs(ratio - 1) > 1e-12 else 1.
        row['spec_log_contribution'] = (-row['weighted_delta_cpi'] /
            (full_runtime[bm] * mass[bm]) * factor / len(totals))
    suites = {p['benchmark']: p['suite'] for p in lookup.values()}
    result = {}
    for name, group in [('delta_spec06', list(suites)),
                        ('delta_specint', [bm for bm in suites if suites[bm] == 'int']),
                        ('delta_specfp', [bm for bm in suites if suites[bm] == 'fp'])]:
        result[name] = math.expm1(-math.fsum(math.log(ratios[bm]) for bm in group) / len(group)) if set(group) <= ratios.keys() else None
    return result, contributions, ratios


def prediction_checks(signals, baseline, candidate):
    a = {p['id']: p for p in baseline['points'] if p['status'] == 'success'}
    checks = []
    for signal in signals:
        before, after = [], []
        for point in candidate['points']:
            if point['status'] != 'success' or point['id'] not in a:
                continue
            av = a[point['id']]['counters'].get(signal['metric'])
            bv = point['counters'].get(signal['metric'])
            if av is not None and bv is not None:
                before.append(av / a[point['id']]['instructions'])
                after.append(bv / point['instructions'])
        # New observer counters have no OFF counterpart. Only the ON nonzero
        # assertion is meaningful; missing OFF counters are never zero-filled.
        if signal['direction'] == 'nonzero':
            measured = [p['counters'].get(signal['metric']) for p in candidate['points'] if p['status'] == 'success']
            measured = [v for v in measured if v is not None]
            value = sum(measured) if measured else None
            checks.append(dict(metric=signal['metric'], direction='nonzero', before=None,
                 after=value, delta=None, matched=value > 0 if value is not None else None,
                 scope='sum_of_available_ON_raw_counts'))
        else:
            av = sum(before) / len(before) if before else None
            bv = sum(after) / len(after) if after else None
            delta = bv - av if av is not None and bv is not None else None
            checks.append(dict(metric=signal['metric'], direction=signal['direction'],
                 before=av, after=bv, delta=delta,
                 matched=(delta < 0 if signal['direction'] == 'decrease' else delta > 0) if delta is not None else None,
                 scope='paired_unweighted_mean_per_retired_instruction'))
    return checks


def diagnose(spec, dataset, baseline, candidate, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    metrics, contributions, ratios = score(dataset, baseline, candidate)
    paired = [p for p in candidate['points'] if p['status'] == 'success']
    full = len(paired) == 145
    receipts = []
    by_id = {p['id']: p for p in paired}
    controls = {p['id']: p for p in baseline['points']}
    for label, rows in [('baseline', controls), ('candidate', by_id)]:
        with (output / (label + '.csv')).open('w') as stream:
            writer = csv.DictWriter(stream, fieldnames=['benchmark', 'workload', 'point', 'weight', 'cycles', 'instructions'])
            writer.writeheader()
            # Conditional subset weights are explicitly estimates; full-profile
            # contributions above are always retained separately.
            selected_mass = defaultdict(float)
            for c in contributions:
                selected_mass[c['benchmark']] += c['full_profile_weight']
            for c in contributions:
                p = rows[c['id']]
                writer.writerow(dict(benchmark=c['benchmark'], workload=c['workload'],
                    point=c['id'].rsplit('/', 1)[1], weight=c['full_profile_weight'] / selected_mass[c['benchmark']],
                    cycles=p['cycles'], instructions=p['instructions']))
    columns = {key: key for key in ['benchmark', 'workload', 'point', 'weight', 'cycles', 'instructions']}
    config = dict(title='Hawkeye weighted measured comparison',
        context='full145' if full else 'Subset estimate; conditional observed weights, never full signoff',
        baseline=dict(path='baseline.csv', label=baseline['variant'], columns=columns),
        candidate=dict(path='candidate.csv', label=candidate['variant'], columns=columns))
    save(output / 'compare_config.json', config)
    receipt_path = output / 'compare_receipt.json'
    tool('compare', ['full', output / 'compare_config.json', '--output', output / 'weighted'], receipt_path)
    receipts.append(str(receipt_path))
    selected = sorted(contributions, key=lambda p: p['spec_log_contribution'])[:2]
    hotspots = []
    for row in selected:
        folder = output / row['id'].replace('/', '-')
        folder.mkdir(parents=True, exist_ok=True)
        for label, points in [('baseline', controls), ('candidate', by_id)]:
            receipt_path = folder / (label + '_profile_receipt.json')
            tool('profile', [Path(points[row['id']]['ini']).parent, '--output', folder / label], receipt_path)
            receipts.append(str(receipt_path))
        receipt_path = folder / 'dip_receipt.json'
        tool('dip', [Path(controls[row['id']]['ini']).parent, Path(by_id[row['id']]['ini']).parent,
                     '--labels', 'baseline', 'candidate', '-o', folder / 'dip'], receipt_path)
        receipts.append(str(receipt_path))
        from .auditor import independent_counts
        measured = dict(id=row['id'], spec_log_contribution=row['spec_log_contribution'], sides={})
        for label, points in [('baseline', controls), ('candidate', by_id)]:
            point = points[row['id']]
            raw = independent_counts(point['stats'])
            tea_samples = raw['system.cpu.tea.samples']
            dip_slots = raw['system.cpu.dip.sampledSlots']
            measured['sides'][label] = dict(stats=point['stats'], stats_sha256=point['stats_sha256'],
                tea_samples=tea_samples, dip_sampled_slots=dip_slots,
                retired_instructions=point['instructions'],
                demand_mpki=dict(l2=1000 * sum(raw[f'system.l2_wrappers.slices{i}.inner_cache.demandMisses::total']
                    for i in range(4)) / point['instructions'],
                    l3=1000 * raw['system.l3.demandMisses::total'] / point['instructions']),
                tea_shares={k.removeprefix('system.cpu.tea.'): v / tea_samples
                    for k, v in raw.items() if k.startswith(('system.cpu.tea.samplesByState::', 'system.cpu.tea.samplesByEvent::'))},
                dip_shares={k.removeprefix('system.cpu.dip.'): v / dip_slots
                    for k, v in raw.items() if k.startswith(('system.cpu.dip.slotsByState::', 'system.cpu.dip.slotsByCause::'))})
        hotspots.append(measured)
    save(output / 'hotspot_evidence.json', dict(points=hotspots,
        scope='Latest raw ROI statistics. TEA retirement sample shares and DIP dispatch-slot shares are separate; event/cause bits overlap.',
        agent_auto_accept=False))
    workloads = []
    for workload in sorted({p['workload'] for p in dataset['points']}):
        population = [p for p in dataset['points'] if p['workload'] == workload]
        rows = [p for p in contributions if p['workload'] == workload]
        workloads.append(dict(workload=workload, benchmark=population[0]['benchmark'],
            measured_points=len(rows), population_points=len(population),
            scoped_spec_log_contribution=math.fsum(p['spec_log_contribution'] for p in rows) if rows else None,
            measured_weighted_delta_cpi=math.fsum(p['weighted_delta_cpi'] for p in rows) if rows else None))
    save(output / 'workload_contributions.json', dict(scope='full145' if full else 'subset_estimate',
        workloads=workloads, log_sum=math.fsum(p['spec_log_contribution'] for p in contributions),
        formula='When all29 benchmarks are observed, sum(point log allocations)=log1p(delta_spec06); otherwise the suite estimate is null. Unmeasured workload allocations stay null.',
        agent_auto_accept=False))
    result = dict(schema_version=1, paper_id=spec['paper_id'], baseline_run_id=baseline['run_id'],
         candidate_run_id=candidate['run_id'], scope='full145' if full else 'subset_estimate',
         metrics=metrics, contributions=contributions,
         prediction_checks=prediction_checks(spec['expected_signals'], baseline, candidate),
         tool_receipts=receipts, observations=[], hypothesis=None, next_variant=None, agent_auto_accept=False)
    validate('diagnosis', result)
    save(output / 'diagnosis.json', result)
    return result
