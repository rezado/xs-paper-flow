"""Weighted attribution, measured predictions and read-only xs-perf bridges."""

from __future__ import annotations

from collections import defaultdict
import csv
import math
from pathlib import Path
import subprocess
import sys

from . import mechanism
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
                            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
                                     TMPDIR=os.environ.get('TMPDIR', str(RUNTIME))))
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
        result[name] = math.expm1(-math.fsum(math.log(ratios[bm]) for bm in group) / len(group)) if group and set(group) <= ratios.keys() else None
    return result, contributions, ratios


def signal_counter(point, metric):
    from .auditor import independent_counts
    if metric in point['counters']:
        return point['counters'][metric]
    if point.get('stats') and Path(point['stats']).is_file():
        return independent_counts(point['stats']).get(metric)
    return None


def prediction_checks(signals, baseline, candidate):
    a = {p['id']: p for p in baseline['points'] if p['status'] == 'success'}
    checks = []
    for signal in signals:
        before, after = [], []
        for point in candidate['points']:
            if point['status'] != 'success' or point['id'] not in a:
                continue
            av = signal_counter(a[point['id']], signal['metric'])
            bv = signal_counter(point, signal['metric'])
            if av is not None and bv is not None:
                before.append(av / a[point['id']]['instructions'])
                after.append(bv / point['instructions'])
        # New observer counters have no OFF counterpart. Only the ON nonzero
        # assertion is meaningful; missing OFF counters are never zero-filled.
        if signal['direction'] == 'nonzero':
            measured = [signal_counter(p, signal['metric']) for p in candidate['points'] if p['status'] == 'success']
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



def mechanism_review(rows, signals, baseline, candidate, output):
    """Project the last ROI once per side for both point and aggregate checks."""
    from .auditor import independent_counts
    ledgers = [{p['id']: p for p in ledger['points'] if p['status'] == 'success'}
               for ledger in (baseline, candidate)]
    projected = [dict(points=[]), dict(points=[])]
    points = []
    for row in rows:
        sides, rates = [], []
        for ledger, dest in zip(ledgers, projected):
            p = ledger[row['id']]
            raw = (independent_counts(p['stats']) if p.get('stats') and Path(p['stats']).is_file()
                   else p['counters'])
            counters = {s['metric']: raw.get(s['metric']) for s in signals}
            point = dict(p, counters=counters, stats=None)
            dest['points'].append(point)
            sides.append(dict(points=[point]))
            rates.append(mechanism.pressure(raw, p['instructions']))
        pressure = {}
        for key, a in rates[0].items():
            b = rates[1][key]
            pressure[key] = dict(before=a, after=b, delta=b-a if None not in (a, b) else None)
        points.append(dict(row, signals=prediction_checks(signals, *sides), pressure=pressure))
    review = mechanism.summarize(points)
    review.update(baseline_run_id=baseline['run_id'], candidate_run_id=candidate['run_id'],
                  population_points=len(baseline['population']),
                  inputs_sha256=mechanism.binding(rows, signals, baseline, candidate))
    save(output / 'mechanism_review.json', review)
    return review, prediction_checks(signals, *projected)


def select_causal_points(contributions, losers=3, winners=3):
    """Select both worst regressions and strongest winners without duplicates."""
    ordered = sorted(contributions, key=lambda p: p['spec_log_contribution'])
    picked = []
    seen = set()
    for row in [*ordered[:losers], *ordered[-winners:][::-1]]:
        if row['id'] not in seen:
            seen.add(row['id'])
            picked.append(row)
    return picked


def _ratio(a, b):
    return a / b if a is not None and b else None


def _total(values):
    return sum(values) if values and all(v is not None for v in values) else None


def memory_dram_profile(point):
    """Extract L1D/L2/L3, requestor-partitioned misses, active parent prefetchers,
    sample-weighted multi-channel DRAMSim3 stats and TEA/DIP CPI from a closed run.
    Missing counters remain None rather than being imputed as zero.
    """
    import configparser
    import json
    from .runner import parse_stats

    stats_path = Path(point['stats'])
    s = parse_stats(stats_path)
    m5 = stats_path.parent
    ini = configparser.ConfigParser(interpolation=None)
    ini_path = Path(point['ini']) if point.get('ini') else (m5 / 'config.ini')
    if ini_path.is_file():
        ini.read(ini_path)
    insts = s.get('system.cpu.committedInsts') or point.get('instructions')
    cycles = s.get('system.cpu.numCycles') or point.get('cycles')
    cpi = _ratio(cycles, insts)
    result = dict(
        stats=str(stats_path), instructions=insts, cycles=cycles, cpi=cpi,
        caches={}, active_prefetchers={}, dram=None, tea={}, dip={},
    )
    levels = dict(
        l1d=['system.cpu.dcache'],
        l2=[f'system.l2_wrappers.slices{i}.inner_cache' for i in range(4)],
        l3=['system.l3'],
    )
    for level, prefixes in levels.items():
        def summed(key):
            return _total([s.get(f'{p}.{key}') for p in prefixes])
        m = {
            k: summed(k) for k in (
                'demandMisses::total', 'overallMisses::total',
                'demandAccesses::total', 'overallAccesses::total',
                'demandMissLatency::total', 'overallMissLatency::total',
                'writebacks::total', 'replacements', 'mshrAvgEntryNum',
                'noMshrBlockedCycles', 'blockedCauses::no_WriteBuffer',
                'WritebackDirty.accesses::total', 'WritebackClean.accesses::total',
            )
        }
        for kind in ('demand', 'overall'):
            misses = m[f'{kind}Misses::total']
            m[f'{kind}_mpki'] = _ratio(misses * 1000. if misses is not None else None, insts)
            m[f'{kind}_mean_miss_latency_ticks'] = _ratio(m[f'{kind}MissLatency::total'], misses)
        by_req = {}
        for p in prefixes:
            pre = p + '.demandMisses::'
            for k, v in s.items():
                if k.startswith(pre) and not k.endswith('::total') and v is not None:
                    req = k.split('::', 1)[1]
                    by_req[req] = by_req.get(req, 0.) + v
        m['demand_misses_by_requestor'] = by_req
        m['requestor_partition_conserved'] = (
            sum(by_req.values()) == m['demandMisses::total']
            if m['demandMisses::total'] is not None else None
        )
        result['caches'][level] = m

    for section in ini.sections():
        if ini[section].get('is_sub_prefetcher') == 'false' and f'{section}.pfIssued' in s:
            pf = {k: s.get(f'{section}.{k}') for k in (
                'pfIssued', 'pfUseful', 'pfUnused', 'pfLate', 'pfUsefulButMiss', 'demandMshrMisses'
            )}
            pf['accuracy_useful_per_issued'] = _ratio(pf['pfUseful'], pf['pfIssued'])
            pf['coverage'] = _ratio(pf['pfUseful'], _total([pf['pfUseful'], pf['demandMshrMisses']]))
            result['active_prefetchers'][section] = pf

    dram_path = m5 / 'dramsim3' / 'dramsim3.json'
    if dram_path.is_file():
        channels = json.loads(dram_path.read_text())
        ch = list(channels.values())
        tck = None
        for section in ini.sections():
            if ini[section].get('type') == 'DRAMsim3' and 'configFile' in ini[section]:
                cfg = Path(ini[section]['configFile'])
                if cfg.is_file():
                    dc = configparser.ConfigParser()
                    dc.read(cfg)
                    if dc.has_option('timing', 'tCK'):
                        tck = dc.getfloat('timing', 'tCK')
                break
        hist_num = _total([sum(int(k) * v for k, v in c.get('read_latency', {}).items()) for c in ch])
        hist_den = _total([sum(c.get('read_latency', {}).values()) for c in ch])
        mean_cycles = _ratio(hist_num, hist_den)
        counts = {k: _total([c.get(k) for c in ch]) for k in (
            'num_reads_done', 'num_writes_done', 'num_read_cmds', 'num_write_cmds',
            'num_read_row_hits', 'num_write_row_hits', 'num_act_cmds', 'num_pre_cmds', 'num_ondemand_pres'
        )}
        cmds = _total([counts['num_read_cmds'], counts['num_write_cmds']])
        counts.update(
            read_row_hit_rate=_ratio(counts['num_read_row_hits'], counts['num_read_cmds']),
            write_row_hit_rate=_ratio(counts['num_write_row_hits'], counts['num_write_cmds']),
            row_hit_rate=_ratio(_total([counts['num_read_row_hits'], counts['num_write_row_hits']]), cmds),
            average_read_latency_dram_cycles=mean_cycles,
            dram_tck_ns=tck,
            average_read_latency_ns=mean_cycles * tck if mean_cycles is not None and tck is not None else None,
            ondemand_precharge_per_command=_ratio(counts['num_ondemand_pres'], cmds),
            write_queue_drain_cycles=None,
            turnaround_cycles=None,
            bank_conflicts=None,
            source=str(dram_path),
            window='ROI final JSON after native warmup ResetStats; epoch JSON excluded',
        )
        counts['read_latency_histogram'] = {
            str(k): sum(c.get('read_latency', {}).get(str(k), 0) for c in ch)
            for k in sorted({int(k) for c in ch for k in c.get('read_latency', {})})
        }
        result['dram'] = counts

    for family, denom_key, prefixes in (
        ('tea', 'samples', ('samplesByState::', 'samplesByEvent::')),
        ('dip', 'sampledSlots', ('slotsByState::', 'slotsByCause::')),
    ):
        root = f'system.cpu.{family}.'
        denom = s.get(root + denom_key)
        result[family] = {
            k[len(root):]: dict(count=v, share=_ratio(v, denom),
                                cpi=_ratio(v, denom) * cpi if _ratio(v, denom) is not None and cpi is not None else None)
            for k, v in s.items() if any(k.startswith(root + p) for p in prefixes)
        }
    return result


def diagnose(spec, dataset, baseline, candidate, output, use_xs_perf=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    metrics, contributions, ratios = score(dataset, baseline, candidate)
    paired = [p for p in candidate['points'] if p['status'] == 'success']
    full = {p['id'] for p in paired} == {p['id'] for p in dataset['points']}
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
    config = dict(title=spec.get('title', spec['paper_id']) + ' weighted measured comparison',
        context='full_population' if full else 'Subset estimate; conditional observed weights, never full signoff',
        baseline=dict(path='baseline.csv', label=baseline['variant'], columns=columns),
        candidate=dict(path='candidate.csv', label=candidate['variant'], columns=columns))
    save(output / 'compare_config.json', config)
    selected = select_causal_points(contributions, losers=2, winners=2)
    hotspots = []
    if use_xs_perf is None:
        use_xs_perf = all((PERF / TOOLS[t]).is_file() for t in ('compare', 'profile', 'dip')) and all(
            p.get('stats') and p.get('ini') and Path(p['stats']).is_file() and Path(p['ini']).is_file()
            and (Path(p['stats']).parent / 'system.cpu.tea.csv').is_file()
            and (Path(p['stats']).parent / 'system.cpu.dip.csv').is_file()
            for points in (controls, by_id) for name, p in points.items() if name in {r['id'] for r in selected})
    if use_xs_perf:
        receipt_path = output / 'compare_receipt.json'
        tool('compare', ['full', output / 'compare_config.json', '--output', output / 'weighted'], receipt_path)
        receipts.append(str(receipt_path))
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
    # Native evidence is useful even without the optional xs-perf renderers.
    # Read the requested signals from raw stats: generic ledgers omit many
    # subsystem counters, including MDP activity and recovery events.
    from .auditor import independent_counts
    for row in selected:
        measured = dict(id=row['id'], spec_log_contribution=row['spec_log_contribution'], sides={})
        for label, points in [('baseline', controls), ('candidate', by_id)]:
            point = points[row['id']]
            available = bool(point.get('stats') and Path(point['stats']).is_file())
            raw = independent_counts(point['stats']) if available else {}
            tea_samples = raw.get('system.cpu.tea.samples')
            dip_slots = raw.get('system.cpu.dip.sampledSlots')
            measured['sides'][label] = dict(stats=point.get('stats'), stats_sha256=point.get('stats_sha256'),
                tea_samples=tea_samples, dip_sampled_slots=dip_slots,
                retired_instructions=point['instructions'],
                expected_signals={s['metric']: raw.get(s['metric']) for s in spec['expected_signals']},
                demand_mpki=dict(l2=_ratio(_total([raw.get(f'system.l2_wrappers.slices{i}.inner_cache.demandMisses::total')
                    for i in range(4)]), point['instructions'] / 1000),
                    l3=_ratio(raw.get('system.l3.demandMisses::total'), point['instructions'] / 1000)),
                tea_shares={k.removeprefix('system.cpu.tea.'): _ratio(v, tea_samples)
                    for k, v in raw.items() if k.startswith(('system.cpu.tea.samplesByState::', 'system.cpu.tea.samplesByEvent::'))},
                dip_shares={k.removeprefix('system.cpu.dip.'): _ratio(v, dip_slots)
                    for k, v in raw.items() if k.startswith(('system.cpu.dip.slotsByState::', 'system.cpu.dip.slotsByCause::'))},
                memory_dram=memory_dram_profile(point) if available else None)
        hotspots.append(measured)
    save(output / 'hotspot_evidence.json', dict(points=hotspots,
        scope='Latest raw ROI statistics. TEA retirement sample shares and DIP dispatch-slot shares are separate; event/cause bits overlap.',
        agent_auto_accept=False))
    workloads = []
    for workload in sorted({p['workload'] for p in dataset['points']}):
        population = [p for p in dataset['points'] if p['workload'] == workload]
        rows = [p for p in contributions if p['workload'] == workload]
        workloads.append(dict(workload=workload, benchmark=population[0]['benchmark'],
            measured_points=len(rows), population_points=len(population), speedup=mechanism.workload_gain(rows),
            scoped_spec_log_contribution=math.fsum(p['spec_log_contribution'] for p in rows) if rows else None,
            measured_weighted_delta_cpi=math.fsum(p['weighted_delta_cpi'] for p in rows) if rows else None))
    save(output / 'workload_contributions.json', dict(scope='full_population' if full else 'subset_estimate',
        workloads=workloads, log_sum=math.fsum(p['spec_log_contribution'] for p in contributions),
        formula='When all benchmarks are observed, sum(point log allocations)=log1p(suite gain); otherwise the suite estimate is null. Unmeasured workload allocations stay null.',
        agent_auto_accept=False))
    review, checks = mechanism_review(contributions, spec['expected_signals'], baseline, candidate, output)
    result = dict(schema_version=1, paper_id=spec['paper_id'], baseline_run_id=baseline['run_id'],
         candidate_run_id=candidate['run_id'], scope='full_population' if full else 'subset_estimate',
         metrics=metrics, contributions=contributions,
         prediction_checks=checks, tool_receipts=receipts,
         observations=[review['status'], *review['contrasting_pressure']],
         hypothesis=review['hypothesis'], next_variant=review['next_experiment'], agent_auto_accept=False)
    validate('diagnosis', result)
    save(output / 'diagnosis.json', result)
    return result
