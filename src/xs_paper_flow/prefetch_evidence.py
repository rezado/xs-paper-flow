"""Per-PC residual adapter, interleaved trace slicing and causal pattern tests."""

from collections import Counter, defaultdict
import csv
from pathlib import Path

from .common import digest, save, sha256
from .prefetch_contracts import check_inputs


def events(path):
    previous = -1
    with Path(path).open() as stream:
        reader = csv.DictReader(stream)
        required = {'tick', 'event', 'pc', 'vaddr', 'paddr', 'miss', 'late', 'source'}
        if not required <= set(reader.fieldnames or []):
            raise ValueError('Not a residual demand/unused CSV: ' + str(path))
        for row in reader:
            if any(row.get(k) in (None, '') for k in required) or None in row:
                raise ValueError('Incomplete residual event row: ' + str(path))
            value = {k: (int(v, 0) if v.startswith('0x') else int(v))
                     for k, v in row.items() if k != 'event' and v != ''}
            value['event'] = row['event']
            if value['tick'] < previous:
                raise ValueError('Non-monotonic residual trace')
            previous = value['tick']
            if value['event'] not in ('demand', 'unused'):
                raise ValueError('Unknown residual event')
            yield value


def pc_impact(path, kind):
    result = Counter()
    if path:
        with Path(path).open() as stream:
            for row in csv.DictReader(stream):
                if kind == 'tea':
                    # ST_L1 and ST_LLC union. TLB is separate from data misses.
                    if int(row['psv']) >= 0 and int(row['psv']) & (64 | 256):
                        result[int(row['pc'], 0)] += float(row['sample_weight'])
                elif row['state'] == 'Stall':
                    result[int(row['pc'], 0)] += float(row['cycle_weight'])
    return result


def native_stats(path):
    if not path:
        return None
    blocks = Path(path).read_text().split('Begin Simulation Statistics')[1:]
    if not blocks or 'End Simulation Statistics' not in blocks[-1]:
        raise ValueError('Incomplete native stats')
    result = {}
    for line in blocks[-1].splitlines():
        cells = line.split()
        if len(cells) >= 2:
            try:
                result[cells[0]] = float(cells[1])
            except ValueError:
                pass
    return {k: v for k, v in result.items() if any(s in k for s in
            ('numCycles', 'committedInsts', 'demandMisses::total', 'pfLate', 'pfUnused'))}


def diagnose(split, inputs):
    check_inputs(split, inputs)
    rows, summaries = [], []
    for run in inputs['runs']:
        counts = defaultdict(Counter)
        evicted = set()
        unused_sources = Counter()
        for e in events(run['trace']):
            physical = e['paddr'] >> 6
            if e['event'] == 'unused':
                evicted.add(physical)
                unused_sources[str(e['source'])] += 1
                continue
            c = counts[e['pc']]
            c['accesses'] += 1
            if e['miss']:
                c['misses'] += 1
                # The first demand merging into a prefetch-only MSHR is late.
                # Other demand merges are not new uncovered MSHR misses.
                failure = ('late' if e['late'] else 'demand_merged' if e.get('merged', 0)
                           else 'evicted_unused' if physical in evicted else 'uncovered')
                c[failure] += 1
            evicted.discard(physical)
        tea, dip = pc_impact(run['tea'], 'tea'), pc_impact(run['dip'], 'dip')
        for pc, c in counts.items():
            if not c['misses']:
                continue
            rows.append(dict(point=run['point'], baseline=run['baseline'], pc=hex(pc),
                pc_key=run['baseline'] + ':' + run['point'] + ':' + hex(pc),
                **{k: c[k] for k in ('accesses', 'misses', 'uncovered', 'late',
                                     'evicted_unused', 'demand_merged')},
                weighted_misses_per_instruction=c['misses'] * run['weight'] / run['instructions'],
                tea_memory_cpi=tea[pc] * run['weight'] / run['instructions'] if run['tea'] else None,
                dip_stall_cpi=dip[pc] * run['weight'] / run['instructions'] if run['dip'] else None))
        summaries.append(dict(point=run['point'], baseline=run['baseline'],
            unused_by_source=dict(unused_sources), native_stats=native_stats(run['stats'])))
    rows.sort(key=lambda r: (r['tea_memory_cpi'] or 0,
                            r['weighted_misses_per_instruction']), reverse=True)
    return dict(schema_version=1, split_sha256=digest(split), inputs_sha256=digest(inputs),
        anomalies=rows, runs=summaries,
        limitations=['Trace counts cover the captured window, not the full ROI.',
            'TEA and DIP attribution are independent, not additive or achievable savings.',
            'Evicted-unused classification requires a captured eviction and later demand.',
            'Uncovered means no captured prefetch evidence; late attribution depends on emitter coverage of MSHRs/PFQs.'])


def _pattern(values, mode):
    """Predict before updating. First half trains; only suffix is scored."""
    last = None
    deltas = []
    table = {}
    correct = issued = 0
    for i, line in enumerate(values):
        delta = None if last is None else line - last
        predicted = None
        if mode == 'constant_delta' and len(deltas) >= 2 and deltas[-1] == deltas[-2]:
            predicted = last + deltas[-1]
        if mode == 'delta_transition' and deltas and deltas[-1] in table:
            predicted = last + table[deltas[-1]]
        if mode == 'alternating_delta' and len(deltas) >= 4 and deltas[-4:-2] == deltas[-2:]:
            predicted = last + deltas[-2]
        if i >= len(values) // 2 and predicted is not None:
            issued += 1
            correct += predicted == line
        if delta is not None:
            if deltas:
                table[deltas[-1]] = delta
            deltas.append(delta)
        last = line
    return dict(predictions=issued, correct=correct,
                accuracy=correct / issued if issued else 0,
                coverage=correct / max(1, len(values) - len(values) // 2))


def slice_traces(split, inputs, anomalies, output, top_k=16, window=50000, cycles_per_tick=1/333):
    check_inputs(split, inputs)
    if anomalies['inputs_sha256'] != digest(inputs) or anomalies['split_sha256'] != digest(split):
        raise ValueError('Stale anomaly evidence')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    selected = anomalies['anomalies'][:top_k]
    cases = []
    for run in inputs['runs']:
        demands = [e for e in events(run['trace']) if e['event'] == 'demand']
        for a in selected:
            if (a['point'], a['baseline']) != (run['point'], run['baseline']):
                continue
            pc = int(a['pc'], 0)
            # Keep neighboring PCs and original timing for causal correlation.
            indices = [i for i, e in enumerate(demands) if e['pc'] == pc and e['miss']]
            if not indices:
                continue
            start = max(0, indices[len(indices) // 3] - window // 4)
            part = demands[start:start + window]
            values = []
            for e in part:
                if e['pc'] == pc and (not values or values[-1] != e['vaddr'] >> 6):
                    values.append(e['vaddr'] >> 6)
            ident = digest(dict(key=a['pc_key'], trace=run['trace_sha256'], start=start))[:16]
            path, replay = output / (ident + '.csv'), output / (ident + '.txt')
            columns = ['tick', 'pc', 'vaddr', 'paddr', 'line', 'delta', 'page', 'miss', 'late', 'source', 'merged']
            with path.open('w') as stream, replay.open('w') as playback:
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                last = {}
                tick0 = part[0]['tick']
                for e in part:
                    line = e['vaddr'] >> 6
                    writer.writerow({**{k: e[k] for k in columns if k in e},
                        'line': line, 'delta': line - last.get(e['pc'], line), 'page': line >> 6})
                    playback.write(f"{int((e['tick'] - tick0) * cycles_per_tick)} {e['pc']} {line} {e['miss']} {e['late']} {e.get('merged', 0)}\n")
                    last[e['pc']] = line
            proofs = {mode: _pattern(values, mode) for mode in
                      ('constant_delta', 'delta_transition', 'alternating_delta')}
            best = max(proofs, key=lambda mode: proofs[mode]['coverage'])
            verified = len(values) >= 64 and proofs[best]['predictions'] >= 32 and proofs[best]['accuracy'] >= .6
            deltas = Counter(b - a for a, b in zip(values, values[1:]))
            cases.append(dict(id=ident, pc_key=a['pc_key'], baseline=a['baseline'], point=a['point'],
                pc=a['pc'], slice=str(path), slice_sha256=sha256(path), replay=str(replay),
                replay_sha256=sha256(replay), target_accesses=len(values), accesses=len(part),
                dominant_deltas=deltas.most_common(8),
                cross_page_fraction=sum(a >> 6 != b >> 6 for a, b in zip(values, values[1:])) / max(1, len(values)-1),
                proofs=proofs, mechanism=best, passed=verified))
    rank = {a['pc_key']: i for i, a in enumerate(selected)}
    cases.sort(key=lambda c: rank[c['pc_key']])
    result = dict(schema_version=1, inputs_sha256=digest(inputs), split_sha256=digest(split), cases=cases,
        model='Causal per-PC next-distinct-line hypotheses; suffix scoring after prefix training. Not a speedup estimate.')
    save(output / 'minimal_cases.json', result)
    return result


def classify(split, inputs, cases):
    check_inputs(split, inputs)
    if cases['split_sha256'] != digest(split) or cases['inputs_sha256'] != digest(inputs):
        raise ValueError('Minimal cases from different exploration inputs')
    families = []
    groups = defaultdict(list)
    for c in cases['cases']:
        if sha256(c['slice']) != c['slice_sha256'] or sha256(c['replay']) != c['replay_sha256']:
            raise ValueError('Changed minimal case')
        if c['passed']:
            groups[c['mechanism']].append(c)
    for mode, group in sorted(groups.items()):
        families.append(dict(id=mode, mechanism=mode, targets=[c['pc_key'] for c in group],
            description='Causal suffix-validated ' + mode + '; inspect deltas and cross-page fraction in evidence.',
            coverage_upper_bound=max(c['proofs'][mode]['coverage'] for c in group),
            hardware_budget_bytes=4096,
            guard_points=sorted({r['point'] for r in inputs['runs']}), evidence=[c['id'] for c in group]))
    return dict(schema_version=1, split_sha256=digest(split), inputs_sha256=digest(inputs),
                minimal_cases_sha256=digest(cases), families=families)
