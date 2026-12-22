"""Assemble a portable offline visual report from measured paper evidence."""

from __future__ import annotations

from collections import defaultdict
import csv
from html import escape
from html.parser import HTMLParser
import importlib.util
from itertools import combinations
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

from .common import ARCHIVE, PERF, load, save, sha256
from .visual_dashboard import DASHBOARD, TEMP_ROOT


SCOPE = '29-BM 子集估计 / 无全量签核'
CSS = '''
:root{color-scheme:light;--ink:#122d43;--muted:#526879;--green:#087e67;--red:#c0394b}
*{box-sizing:border-box}body{margin:0;background:#eef3f7;color:var(--ink);font:16px/1.7 "Segoe UI","Microsoft YaHei",sans-serif}
header{background:linear-gradient(120deg,#102e46,#145974);color:white;padding:48px max(5vw,20px) 34px}header p{color:#d3e9f4;max-width:900px}
main{max-width:1440px;margin:auto;padding:24px 4vw 70px}h1{font-size:clamp(30px,4vw,52px);line-height:1.2;margin:12px 0}h2{font-size:26px;margin:0 0 12px}h3{margin:10px 0}
.eyebrow{letter-spacing:.16em;font-size:12px;font-weight:700;color:#9cdae9}.ribbon{background:#9f263d;color:white;padding:12px 5vw;font-weight:700}
nav{display:flex;flex-wrap:wrap;gap:12px;margin-top:20px}a{color:#12688b;text-underline-offset:4px}header a{color:#d4f5ff}
section,.card{background:white;border:1px solid #dce6ee;border-radius:16px;padding:24px;box-shadow:0 8px 28px #12354c06}section{margin-top:24px;scroll-margin-top:18px}
.cards,.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px}.metric{font-size:42px;line-height:1.4;font-weight:750;font-variant-numeric:tabular-nums}
.gain{color:var(--green)}.loss{color:var(--red)}.muted,figcaption{color:var(--muted);font-size:14px}.pill{border-radius:30px;padding:4px 12px;background:#e5f4f2;color:#166756;display:inline-block;font-size:13px}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}th,td{padding:11px 12px;border-bottom:1px solid #e1e9ef;text-align:right}th:first-child,td:first-child{text-align:left}th{background:#f1f6f9;white-space:nowrap}
figure{margin:18px 0}img,svg{max-width:100%;height:auto}figure img{display:block;width:100%;background:white;border-radius:8px}.pc-grid{display:grid;grid-template-columns:repeat(3,minmax(240px,1fr));gap:14px}
button,select,input{font:inherit;padding:7px 12px;border:1px solid #a8bdcc;border-radius:8px;background:white;color:var(--ink)}button{cursor:pointer}button[aria-pressed=true]{background:#153e58;color:white}.controls{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:16px 0}
code{overflow-wrap:anywhere}.note{background:#f0f6fa;border-left:4px solid #5498b6;padding:12px 18px}.waterfall{min-width:860px}.waterfall svg{width:100%}.waterfall .step:hover rect,.waterfall .step:focus rect{stroke:#122d43;stroke-width:2}.waterfall .step{cursor:help}
details{margin:16px 0}summary{cursor:pointer;font-weight:600}.links{display:flex;flex-wrap:wrap;gap:12px}.caption{font-size:13px;color:var(--muted)}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f7fa;padding:16px;border-radius:8px}
@media(max-width:800px){main{padding:18px}.pc-grid{display:block}.metric{font-size:34px}section{padding:18px}}@media print{body{background:white}section,.card{box-shadow:none}header{background:#143c56}.controls{display:none}}
'''


def document(title, body, *, script=''):
    return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + escape(title) + '</title><style>' + CSS + '</style></head><body>' + body + ('<script>' + script + '</script>' if script else '') + '</body></html>\n'


def table(headers, rows):
    return '<div class="scroll"><table><thead><tr>' + ''.join('<th>' + escape(str(h)) + '</th>' for h in headers) + '</tr></thead><tbody>' + ''.join('<tr>' + ''.join('<td>' + escape('N/A' if x is None else str(x)) + '</td>' for x in row) + '</tr>' for row in rows) + '</tbody></table></div>'


def percent(value, digits=3):
    return 'N/A' if value is None else f'{100 * value:+.{digits}f}%'.replace('-', '−')


def close(actual, expected, label):
    if not math.isclose(actual, expected, rel_tol=1e-8, abs_tol=1e-10):
        raise ValueError(f'{label}: {actual} != {expected}')


def model(summary, diagnoses, ledgers):
    """Bind comparisons to recorded scope and independently check raw CPI ratios."""
    variants = list(ledgers)
    base = summary.get('baseline_variant', 'off' if 'off' in ledgers else variants[0])
    variants = [base, *[v for v in variants if v != base]]
    pairs = list(combinations(variants, 2))
    transitions = {f"{t['before']}-{t['after']}": t for t in summary['transitions']
                   if t['before'] in variants and t['after'] in variants}
    common = set(transitions[f'{base}-{variants[1]}']['common_scope_points'])
    if not common:
        raise ValueError('No common measured scope')
    points = {v: {p['id']: p for p in ledger['points'] if p['status'] == 'success'} for v, ledger in ledgers.items()}
    for a, b in pairs:
        transition = transitions[f'{a}-{b}']
        if set(transition['common_scope_points']) != common or not common <= points[a].keys() & points[b].keys():
            raise ValueError('Report comparisons require the same recorded measured scope')
    for variant in variants[1:]:
        diagnosis = diagnoses[variant]
        if {r['id'] for r in diagnosis['contributions']} != common:
            raise ValueError('Diagnostic contributions differ from summary scope')
        for r in diagnosis['contributions']:
            for side, label in ((base, 'before_cpi'), (variant, 'after_cpi')):
                p = points[side][r['id']]
                close(p['cycles'] / p['instructions'], r[label], f'{side}/{r["id"]} CPI')
        expected = transitions[f'{base}-{variant}']['metrics']['delta_spec06']
        if expected is not None:
            close(math.expm1(math.fsum(r['spec_log_contribution'] for r in diagnosis['contributions'])),
                  expected, variant + ' log contributions')
    grouped = {v: defaultdict(list) for v in diagnoses}
    for v, diagnosis in diagnoses.items():
        for row in diagnosis['contributions']:
            grouped[v][row['benchmark']].append(row)
    rows = []
    for bm in sorted(grouped[variants[1]]):
        logs = {v: math.fsum(r['spec_log_contribution'] for r in grouped[v][bm]) for v in diagnoses}
        logs[base] = 0.
        n = summary.get('benchmark_count', len(grouped[variants[1]]))
        row = dict(benchmark=bm, points=[r['id'] for r in grouped[variants[1]][bm]])
        for a, b in pairs:
            value = logs[b] - logs[a]
            row[f'{a}-{b}'] = dict(log=value, speedup=math.expm1(value * n))
        rows.append(row)
    for a, b in pairs:
        label = f'{a}-{b}'
        expected = transitions[label]['metrics']['delta_spec06']
        if expected is not None:
            close(math.expm1(math.fsum(r[label]['log'] for r in rows)), expected, label)
    return dict(transitions=transitions, benchmarks=rows, scope_points=sorted(common),
                comparison_mode=summary.get('comparison_mode', 'same_binary'),
                input_kind=summary.get('input_kind', 'paper'), source_ref=summary.get('source_ref', {}),
                variants=variants, pairs=pairs, baseline_variant=base,
                adaptation_checks=summary.get('adaptation_checks', {}), points=points)


def run_tool(script, args, output, receipts):
    script = PERF / script
    command = [sys.executable, str(script), *map(str, args)]
    temp_root = Path(os.environ.get('TMPDIR', TEMP_ROOT))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(temp_root), MPLCONFIGDIR=str(temp_root / 'matplotlib'))
    reply = subprocess.run(command, capture_output=True, text=True, env=env)
    receipt = dict(command=command, script_sha256=sha256(script), returncode=reply.returncode,
                   stdout=reply.stdout, stderr=reply.stderr)
    receipts.append(receipt)
    save(output / 'tool_receipts.json', receipts)
    if reply.returncode:
        raise RuntimeError(f'{script} failed: {reply.stdout}\n{reply.stderr}')


def ci_archive(ledger, names, diagnosis, profile, output):
    """Translate successful ledger receipts, retaining raw counters and original logs."""
    records = {p['id']: p for p in ledger['points']}
    weights = {r['id']: r['full_profile_weight'] for r in diagnosis['contributions']}
    benchmark_lengths = defaultdict(float)
    for wl, data in profile.items():
        benchmark_lengths[wl.split('_')[0]] += float(data['insts'])
    covered_lengths = defaultdict(float)
    for name in names:
        wl = name.rsplit('/', 1)[0]
        covered_lengths[wl] += weights[name] * benchmark_lengths[wl.split('_')[0]]
    cluster, sources = {}, []
    for name in names:
        p = records[name]
        if p['status'] != 'success' or p['returncode'] != 0:
            raise ValueError('Cannot adapt an unsuccessful point: ' + name)
        wl, pt = name.rsplit('/', 1)
        # The CI consumer renormalizes each input's points. Preserve its
        # observed mass when it subsequently combines inputs by length.
        cluster.setdefault(wl, dict(insts=round(covered_lengths[wl]), points={}))['points'][pt] = weights[name]
        dest = output / 'spec_all' / f'{wl}_{pt}'
        dest.mkdir(parents=True)
        raw = Path(p['stats']).parent
        (dest / 'm5out').symlink_to(raw, target_is_directory=True)
        # These are translated completion metadata, never synthetic measurements.
        (dest / 'completed').write_text('Derived from successful eval_ledger.json receipt\n', encoding='utf-8')
        (dest / 'log.txt').write_text(Path(p['log']).read_text(encoding='utf-8') + f'\nexit_status: {p["returncode"]}\n', encoding='utf-8')
        files = [raw / 'stats.txt', raw / 'config.ini', raw / 'system.cpu.tea.csv', raw / 'system.cpu.dip.csv', Path(p['log'])]
        for key in ('stats', 'ini', 'log'):
            if sha256(p[key]) != p[key + '_sha256']:
                raise ValueError(f'Changed raw {key}: {name}')
        sources.append(dict(id=name, variant=ledger['variant'], status=p['status'], returncode=p['returncode'],
                            profile_weighting=dict(canonical_input_instructions=profile[wl]['insts'],
                                covered_input_instruction_mass=covered_lengths[wl]),
                            files=[dict(path=str(f), sha256=sha256(f)) for f in files]))
    save(output / 'cluster.json', cluster)
    (output / 'checkpoints.lst').write_text(''.join(f'{name.replace("/", "_")}\n' for name in names), encoding='utf-8')
    metadata = dict(workflow_run_id=ledger['run_id'], run_number=ledger['variant'], commit=ledger['identity']['git_sha'],
                    ref_so=ledger['identity']['ref'], checkpoint_root=str(ARCHIVE),
                    resolved_extra_args=' '.join(ledger['parameter_args']),
                    benchmark_type='subset_estimate; cluster input lengths are covered canonical profile mass, not ROI counts; no full signoff')
    (output / 'metadata.txt').write_text(''.join(f'{k}: {v}\n' for k, v in metadata.items()), encoding='utf-8')
    return sources


def waterfall(rows, label):
    """Zero-baseline diverging contribution chart (additive suite-log height, speedup labels)."""
    ordered = sorted(rows, key=lambda r: (-r[label]['log'], r['benchmark']))
    vals = [100 * row[label]['log'] for row in ordered]
    net_log = math.fsum(vals)
    net_speedup = math.expm1(net_log / 100.0)
    low = min(vals + [net_log, 0.0])
    high = max(vals + [net_log, 0.0])
    span = max(high - low, 0.2)
    low, high = low - span * 0.22, high + span * 0.22
    top, bottom = 78.0, 412.0
    left, right = 74.0, 1255.0
    y = lambda v: bottom - (v - low) / (high - low) * (bottom - top)
    width = 1300
    n = len(ordered)
    gap = 28.0
    step = (right - left - gap - 44.0) / n
    bar_w = step * 0.70
    body = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 555" role="img" aria-label="逐程序有符号贡献柱状图（0线基准，绿上红下）">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<text x="24" y="28" fill="#122d43" font-family="sans-serif" font-size="18" font-weight="600">各程序对总分贡献（0 线基准：绿柱向上为加速，红柱向下为变慢）</text>',
        '<text x="24" y="50" fill="#526879" font-family="sans-serif" font-size="13">纵轴：对整套 SPEC06 的可加贡献（log×100，约合百分点） · 柱端数字：该程序自身加速比 · 悬停查看精确值</text>',
        '<g font-family="sans-serif" font-size="12" fill="#3a5468">'
        '<rect x="940" y="16" width="12" height="12" rx="2" fill="#087e67"/><text x="957" y="27">加速</text>'
        '<rect x="1005" y="16" width="12" height="12" rx="2" fill="#c0394b"/><text x="1022" y="27">变慢</text>'
        '<rect x="1070" y="16" width="12" height="12" rx="2" fill="#9fb2c1"/><text x="1087" y="27">无变化</text>'
        '<rect x="1148" y="16" width="12" height="12" rx="2" fill="#153e58"/><text x="1165" y="27">总计（净变化）</text></g>',
    ]
    # Clean Y-axis ticks & grid lines
    raw_tick = span / 5.0
    mag = 10 ** math.floor(math.log10(raw_tick))
    tick_step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw_tick)
    k_min = math.ceil(low / tick_step)
    k_max = math.floor(high / tick_step)
    for k in range(k_min, k_max + 1):
        tv = k * tick_step
        yy = y(tv)
        if yy < top - 4 or yy > bottom + 4:
            continue
        is_zero = abs(tv) < 1e-9
        stroke = '#47657a' if is_zero else '#e4edf3'
        sw = '1.6' if is_zero else '1'
        body.append(f'<line x1="{left:.1f}" x2="{right:.1f}" y1="{yy:.2f}" y2="{yy:.2f}" stroke="{stroke}" stroke-width="{sw}"/>')
        tlabel = '0' if is_zero else f'{tv:+.2f}'.replace('-', '−')
        body.append(f'<text x="{left-8:.1f}" y="{yy+4:.2f}" text-anchor="end" fill="#526879" font-family="sans-serif" font-size="11">{tlabel}</text>')
    y0 = y(0.0)
    for i, row in enumerate(ordered):
        val = vals[i]
        sp = row[label]['speedup']
        x = left + 8.0 + i * step
        cx = x + bar_w / 2.0
        is_zero = abs(val) < 1e-9
        color = '#9fb2c1' if is_zero else ('#087e67' if val > 0 else '#c0394b')
        name = escape(row['benchmark'])
        tip = escape(f"{row['benchmark']} | 程序加速 {percent(sp, 3)} | 对总分贡献(log×100) {val:+.4f}")
        if is_zero:
            rect_y, rect_h = y0 - 1.0, 2.0
        else:
            rect_y = min(y0, y(val))
            rect_h = max(2.0, abs(y(val) - y0))
        lbl = ''
        if abs(sp) >= 0.0025:
            ly = (rect_y - 6.0) if val >= 0 else (rect_y + rect_h + 13.0)
            lbl = f'<text x="{cx:.2f}" y="{ly:.2f}" text-anchor="middle" fill="{color}" font-family="sans-serif" font-size="10" font-weight="600">{percent(sp,1)}</text>'
        body.append(
            f'<g class="step" tabindex="0"><title>{tip}</title>'
            f'<rect x="{x:.2f}" y="{rect_y:.2f}" width="{bar_w:.2f}" height="{rect_h:.2f}" rx="2" fill="{color}"/>'
            f'{lbl}'
            f'<text transform="translate({cx+2:.2f},436) rotate(52)" fill="#25485f" font-family="sans-serif" font-size="12">{name}</text></g>'
        )
    sep_x = left + 8.0 + n * step + gap * 0.35
    body.append(f'<line x1="{sep_x:.2f}" x2="{sep_x:.2f}" y1="{top:.1f}" y2="{bottom+14:.1f}" stroke="#b8cad6" stroke-dasharray="4 4"/>')
    nx = sep_x + gap * 0.55
    nw = max(bar_w * 1.15, 30.0)
    ncx = nx + nw / 2.0
    nry = min(y0, y(net_log))
    nrh = max(2.0, abs(y(net_log) - y0))
    nly = (nry - 8.0) if net_log >= 0 else (nry + nrh + 15.0)
    ntip = escape(f"整套净变化 | SPEC06 {percent(net_speedup, 3)} | 净贡献(log×100) {net_log:+.4f}")
    body.append(
        f'<g class="step" tabindex="0"><title>{ntip}</title>'
        f'<rect x="{nx:.2f}" y="{nry:.2f}" width="{nw:.2f}" height="{nrh:.2f}" rx="3" fill="#153e58"/>'
        f'<text x="{ncx:.2f}" y="{nly:.2f}" text-anchor="middle" fill="#153e58" font-family="sans-serif" font-size="12" font-weight="700">{percent(net_speedup, 2)}</text>'
        f'<text x="{ncx:.2f}" y="446" text-anchor="middle" fill="#122d43" font-family="sans-serif" font-size="13" font-weight="700">总计</text></g></svg>'
    )
    return ''.join(body)


def focus_page(name, data, output, receipts):
    variants = data['variants']
    if not data.get('external_charts', True):
        return measured_focus_page(name, data, output)
    slug = name.replace('/', '-')
    folder = output / 'focus' / slug
    folder.mkdir(parents=True)
    raw = {v: Path(data['points'][v][name]['stats']).parent for v in variants}
    run_tool('03_hotspots/plot_tea.py', [*[raw[v] / 'stats.txt' for v in variants], '--labels', *variants, '--title', name + ' TEA', '-o', folder / 'tea.svg'], output, receipts)
    run_tool('03_hotspots/analyze_dip.py', [*raw.values(), '--labels', *variants, '-o', folder / 'dip'], output, receipts)
    run_tool('03_hotspots/plot_dip.py', [folder / 'dip', '--unit', 'cpi', '--title', name + ' DIP', '-o', folder / 'dip.svg'], output, receipts)
    pc_images = ''
    state_available = True
    for v in variants:
        with (raw[v] / 'system.cpu.tea.csv').open() as stream:
            state_available &= 'state' in next(csv.reader(stream))
        run_tool('03_hotspots/plot_tea.py', [raw[v] / 'system.cpu.tea.csv', '--view', 'pcs', '--top', '10', '--title', name + ' ' + v + ' TEA PCs', '-o', folder / f'tea-pcs-{v}.svg'], output, receipts)
        run_tool('03_hotspots/plot_dip.py', [folder / 'dip', '--view', 'pcs', '--run', v, '--unit', 'cpi', '--top', '10', '--title', name + ' ' + v + ' DIP PCs', '-o', folder / f'dip-pcs-{v}.svg'], output, receipts)
        pc_images += f'<div><h3>{v.upper()}</h3><img src="tea-pcs-{v}.svg" alt="{v} TEA Top PC"><img src="dip-pcs-{v}.svg" alt="{v} DIP Top PC"></div>'
    metrics = []
    for v in variants:
        p = data['points'][v][name]
        metrics.append([v, p['cycles'], p['instructions'], f"{p['cycles']/p['instructions']:.9f}"])
    pcs = {v: {} for v in variants}
    for v in variants:
        with (output / 'analysis' / v / 'pcs.csv').open() as stream:
            pcs[v] = {r['pc']: r for r in csv.DictReader(stream) if r['workload'] == name.rsplit('/', 1)[0] and r['pc']}
    selected = sorted(set().union(*(set(pcs[v]) for v in variants)), key=lambda pc: -max(float(pcs[v].get(pc, {}).get('DIP_overhead', 0)) for v in variants))[:12]
    pc_rows = [[pc, *[f"{float(pcs[v].get(pc, {}).get('DIP_overhead', 0)):.7f}" for v in variants]] for pc in selected]
    state_note = '已记录 state 列，可进一步使用 state-pcs。' if state_available else 'N/A：原始 TEA CSV 未记录 state 列，无法恢复 PC×状态图；下方 TEA Top PC 使用全部样本权重。'
    body = f'<header><div class="eyebrow">TEA / DIP · REAL EVIDENCE</div><h1>{escape(name)}</h1><p>{escape(" / ".join(variants))}，相同二进制与已完成 ROI。</p><a href="../../index.html#focus">返回总览</a></header><main><p class="note">{state_note} DIP 原因位与 TEA 事件位可重叠，二者不可相加。采样归因不等于可省周期；未提供 ELF 映射，PC 符号名为 N/A。</p><section><h2>实际分母</h2>{table(["版本", "周期", "退休指令", "CPI"], metrics)}</section><section><h2>退休状态与事件分布</h2><figure><img src="tea.svg" alt="TEA 状态和事件对比"><figcaption>左侧状态互斥；右侧事件权重允许重叠，分母为全部 TEA 样本。</figcaption></figure></section><section><h2>分派槽位瓶颈</h2><figure><img src="dip.svg" alt="DIP 瓶颈分解"><figcaption>period / renameWidth / 实际退休指令归一为估计 CPI；Pending 单列，采样残差保留。</figcaption></figure></section><section><h2>同地址 Top PC 对照</h2>{table(["PC", *[v + " DIP overhead CPI" for v in variants]], pc_rows)}<p class="muted">从各变体完整表按最大 DIP overhead 选前 12；缺席地址的已测归因为 0。地址配对不证明动态因果；各版图按本版独立排序，纵轴尺度见各图。</p><div class="scroll"><div class="pc-grid">{pc_images}</div></div></section></main>'
    (folder / 'index.html').write_text(document(name, body), encoding='utf-8')
    return dict(id=name, page=f'focus/{slug}/index.html', tea_pc_state_available=state_available)


def dashboard_bundle(output, ledgers, pairs=None, title='', scope=SCOPE):
    # Import only the read-only consumer; never instantiate production services here.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('visual_tea_analysis', DASHBOARD / 'internal/tea_analysis.py')
    tea = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tea)
    bundle = output / 'dashboard_bundle'
    jobs = {}
    for a, b in pairs if pairs is not None else combinations(ledgers, 2):
        label = f'{a}-{b}'
        source = output / 'xs_perf' / label
        tea.write_hotspots(output / 'analysis' / a, output / 'analysis' / b, source / 'pc-hotspots.json')
        summary, audit = load(source / 'summary.json'), load(source / 'audit.json')
        dest = bundle / 'comparisons' / label
        dest.mkdir(parents=True)
        for name in tea.FILES:
            shutil.copyfile(source / name, dest / name)
        identity = sha256(source / 'summary.json')[:32]
        query = dict(a=ledgers[a]['run_id'], b=ledgers[b]['run_id'], analysis='tea_dip')
        runs = [dict(id=ledgers[v]['run_id'], run_id=ledgers[v]['run_id'], backend='gem5',
                     label=v, commit=ledgers[v]['identity']['git_sha'], config=title + ' ' + v + ' · ' + scope,
                     benchmark_type='subset_estimate', path='', available=False, metadata={}) for v in (a, b)]
        finished = (source / 'summary.json').stat().st_mtime
        jobs[label] = dict(id=identity, status='complete', stage='已载入离线子集结果', created_at=finished-audit['elapsed_seconds'], finished_at=finished,
            query=query, result=dict(analysis='tea_dip', query=query, runs=runs, paired_points=summary['paired_points'],
            workloads=summary['workloads'], benchmark_count=len(summary['benchmarks']),
            overall_geomean_IPC_gain_pct=summary['overall_geomean_IPC_gain_pct'], audit=audit,
            files=list(tea.FILES), changed_pc_rows=summary['changed_pc_rows'], changed_context_rows=summary['changed_context_rows']))
    save(bundle / 'jobs.json', jobs)
    shutil.copyfile(Path(__file__).with_name('visual_dashboard.py'), bundle / 'serve_bundle.py')
    (bundle / 'README.md').write_text('''# 独立看板预览\n\n在有现成 Dashboard dist-internal 的机器上执行（仅载入完成任务，不运行分析 worker）：\n\n```sh\npython3 serve_bundle.py --dashboard-root /path/to/XiangShan-Dashboard-internal --port 18062\n```\n\n终端逐项打印 jobs.json 中的实际比较地址；comparison 参数使用对应比较名称。默认只监听 127.0.0.1，可用 SSH 隧道访问。Ctrl-C 退出并清理临时缓存。无需编译前端。\n\njobs.json 使用内部 tea_dip job/result 协议；comparisons/ 保留 FILES 白名单所有产物。脚本只读导入 internal/serve_gem5.py 的 Handler 与 tea_analysis.artifact，通过独立临时 cache/jobs/<id>/tea-artifact.json 和 cache/tea/comparisons/<id> 注册到当前预览进程的 service.jobs，首页注入 sessionStorage 的 gem5-analysis-job。POST 返回 405。\n\n现有生产进程没有公开的完成任务注册 API，复制缓存文件不能向其内存 jobs 注册任务。因此本包使用独立端口；不修改生产源码、缓存，不重启或注册到现有生产服务。PC 图表可用；源码/ELF 反查未随包提供。\n\n离线阅读直接打开 ../index.html；该看板预览需要本机现有 Dashboard 代码和已构建前端。\n''', encoding='utf-8')
    return jobs


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend(value for key, value in attrs if key in ('src', 'href', 'data', 'poster') and value)


def check_offline(root):
    """Check every packaged HTML/SVG resource, including CSS URLs and SVG uses."""
    root = Path(root).resolve()
    checked = resources = 0
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('Nonportable symlink: ' + str(path))
        if path.suffix not in ('.html', '.svg', '.css'):
            continue
        text = path.read_text(encoding='utf-8')
        links = []
        if path.suffix == '.html':
            parser = Links()
            parser.feed(text)
            links.extend(parser.links)
        elif path.suffix == '.svg':
            for node in ET.fromstring(text).iter():
                links.extend(value for key, value in node.attrib.items() if key.rsplit('}', 1)[-1] in ('href', 'src'))
        links.extend(x.strip(' \"\'') for x in re.findall(r'url\(([^)]+)\)', text))
        if re.search(r'@import\s', text):
            raise ValueError('External CSS import: ' + str(path))
        for link in links:
            resources += 1
            parsed = urlsplit(link)
            if link.startswith('#') or link.startswith('data:image/'):
                continue
            if parsed.scheme or parsed.netloc or link.startswith(('/', '\\')) or '\\' in link:
                raise ValueError(f'External resource: {path}: {link}')
            target = (path.parent / unquote(parsed.path)).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                raise ValueError(f'Missing packaged resource: {path}: {link}')
        checked += 1
    return dict(passed=True, checked_documents=checked, checked_resources=resources, external_resources=0)


def history_section(history, paper_title=None):
    """Show selected history facts; keep full evidence outside the reading page."""
    if history is None:
        return ''
    body = '<section id="history"><h2>历史对比上下文</h2>'
    original = '<p><a href="evidence/history_context.json">查看完整原始 JSON</a></p></section>'
    if not isinstance(history, dict) or history.get('schema_version') != 'xs-history-context/v1':
        def summary(value):
            if isinstance(value, dict):
                return f'对象（{len(value)} 个键）'
            if isinstance(value, list):
                return f'列表（{len(value)} 项）'
            if isinstance(value, bool):
                return '是' if value else '否'
            if value is None:
                return None
            text = str(value)
            return text[:160] + ('…' if len(text) > 160 else '')

        items = list(history.items())[:12] if isinstance(history, dict) else [('内容', history)]
        body += '<p class="muted">通用上下文摘要：最多展示 12 个顶层字段，长文本截短；完整内容保留在原始文件。</p>'
        return body + table(['字段', '摘要'], [[str(k)[:48], summary(v)] for k, v in items]) + original

    def pct(value, *, signed=True):
        # History fields ending in _pct already use percentage units.
        return None if value is None else format(value, '+.2f' if signed else '.1f') + '%'

    paper_title = paper_title or '当前论文'
    variants = history.get('variants', [])
    prior = history.get('historical_prior', {})
    coverage = ' / '.join(str(n) for n in sorted({v.get('measured_points', 0) for v in variants}))
    labels = ' / '.join(paper_title + ' ' + str(v.get('variant', 'N/A')) for v in variants)
    body += f'<p class="note"><strong>{escape(coverage)} 点子集描述位置，非等价全量排名。</strong>{escape(labels)} 仅完成共同已测子集；GEM5 与 RTL 按平台、配置和历史证据分层展示，不合并排名，也不代表全量收益或签核。百分位从低到高，表示该层历史变化不高于本次子集变化的比例。</p>'
    body += '<div class="cards">'
    for variant in variants:
        delta = variant.get('delta_spec06_pct')
        label = paper_title + ' ' + str(variant.get('variant', 'N/A'))
        body += '<div class="card"><h3>' + escape(label) + '</h3><div class="metric ' + ('gain' if delta is not None and delta >= 0 else 'loss') + '">' + escape('N/A' if delta is None else f'{delta:+.3f}%'.replace('-', '−')) + '</div><p class="muted">' + escape(str(variant.get('measured_points', 'N/A'))) + ' 个已测点 · SPEC06 相对 OFF</p></div>'
    body += '</div><h3>' + escape(labels) + ' 在历史坐标系中的位置</h3>'
    cohort_labels = {'archive_conditions_unknown': '档案条件未核实', 'same_profile_history': '同 profile 历史',
                     'historical_provisional': '暂定历史证据'}
    rows = []
    for variant in variants:
        for cohort in variant.get('historical_cohorts', []):
            nearest = cohort.get('closest', [])[:1]
            neighbor = None
            if nearest:
                item = nearest[0]
                neighbor = f"{item.get('title', 'N/A')} · {item.get('date', 'N/A')} · SPEC06 {pct(item.get('delta_spec06_pct')) or 'N/A'}"
            status = cohort.get('comparability_status')
            rows.append([paper_title + ' ' + str(variant.get('variant', 'N/A')),
                         cohort.get('platform'), cohort.get('config'), cohort_labels.get(status, status),
                         cohort.get('count'), pct(cohort.get('descriptive_percentile'), signed=False), neighbor])
    body += table(['候选', '平台', '配置', '历史分层', '历史样本数', '描述百分位（低→高）', '最近的历史 Feature / 变更'], rows)
    body += '<p class="caption">样本数为历史变更条目数，各分层单独计数。同 profile 历史也不等于与本次子集直接可比。近邻按收益幅度接近选取；多提交区间表示共现，不能归因于单一 Feature。</p>'
    subsystem = history.get('subsystem', 'l2_cache_prefetch')
    body += '<h3>同模块历史护栏哨兵 · ' + escape(str(subsystem)) + '</h3>'
    sentinels = [r for r in prior.get('sentinels', []) if r.get('subsystem') == subsystem]
    rows = [[r.get('name'), ' / '.join(str(r.get(k, 'N/A')) for k in ('platform', 'config')),
             r.get('group_key', '')[:8], r.get('transitions'), r.get('significant_count'), r.get('negative_count'),
             pct(r.get('mean_abs_pct'), signed=False), pct(r.get('worst_pct'))] for r in sentinels]
    body += table(['高敏 / 易回归 workload', '平台 / 配置', '历史组', '变更样本数', '高敏次数', '回归次数', '平均绝对变化', '最差变化'], rows)
    body += '<p class="caption">同名 workload 的不同历史组保持分开。高敏与回归标签可重叠，次数采用原始历史阈值；这些是诊断关联，重复运行噪声尚未估计。</p>'
    body += '<h3>Top 理想空间对照 · idealkmhv3 vs kmhv3</h3>'
    ideals = sorted(prior.get('ideal_headroom', []), key=lambda r: r.get('gap_pct') or 0, reverse=True)[:10]
    rows = [[r.get('benchmark'), r.get('base_score'), r.get('ideal_score'), pct(r.get('gap_pct')),
             r.get('date'), r.get('dataset')] for r in ideals]
    body += table(['workload', 'kmhv3 评分', 'idealkmhv3 评分', '理想差距', '历史日期', '历史数据集'], rows)
    body += '<p class="note">理想差距 = idealkmhv3 / kmhv3 − 1，来自整套理想配置；它不是目标模块独占、保证可达的优化空间，也不能当作论文机制的预期收益。</p>'
    return body + original


def measured_focus_page(name, data, output):
    folder = output / 'focus' / name.replace('/', '-')
    folder.mkdir(parents=True)
    rows = [[v, data['points'][v][name]['cycles'], data['points'][v][name]['instructions'],
             data['points'][v][name]['cycles'] / data['points'][v][name]['instructions']]
            for v in data['variants']]
    high = max(r[3] for r in rows)
    bars = ''.join(f'<text x="12" y="{i*45+30}" font-size="14">{escape(r[0])}</text>'
        f'<rect x="120" y="{i*45+12}" width="{400*r[3]/high:.3f}" height="24" fill="#145974"/>'
        f'<text x="530" y="{i*45+30}" font-size="14">{r[3]:.6f}</text>' for i, r in enumerate(rows))
    (folder / 'cpi.svg').write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 650 {len(rows)*45+12}">{bars}</svg>', encoding='utf-8')
    body = f'<header><h1>{escape(name)}</h1><a href="../../index.html#focus">返回总览</a></header><main><section><h2>实测 CPI</h2><img src="cpi.svg" alt="各变体 CPI">{table(["变体", "周期", "退休指令", "CPI"], rows)}<p>原始 TEA/DIP 图表未启用或原件不可用；缺测归因保持未知。</p></section></main>'
    (folder / 'index.html').write_text(document(name, body), encoding='utf-8')
    return dict(id=name, page=f'focus/{name.replace("/", "-")}/index.html', preview='cpi.svg')


def select_focus(experiment, diagnoses, data):
    common = set(data['scope_points'])
    from .diagnostics import select_causal_points
    def measured(rows):
        names = [r if isinstance(r, str) else r['id'] for r in rows]
        return [n for n in names if n in common]

    ranked = []
    for diagnosis in diagnoses.values():
        explicit = measured(diagnosis.get('causal_points', []))
        extremes = (measured(diagnosis.get('top_regressions', []))[:2] +
                    measured(diagnosis.get('top_gains', []))[:2])
        ranked.extend(explicit or extremes or measured(select_causal_points(
            diagnosis.get('contributions', []), losers=2, winners=2)))
    return list(dict.fromkeys(ranked))[:4]


def overview(data, focus, history):
    rows, pairs = data['benchmarks'], data['pairs']
    title = data.get('title', '实测战报')
    scope = data.get('scope', f'{len(data["scope_points"])} 个共同实测点 / 无全量签核')
    scope += ' · ' + data.get('input_kind', 'paper') + ' · ' + data.get('comparison_mode', 'same_binary')
    background = '<section><h2>来源与问题背景</h2><p>' + escape(data.get('problem_statement', '')) + '</p>'
    background += table(['来源字段', '内容'], [[k, v] for k, v in data.get('source_ref', {}).items()]) + '</section>'
    cards, links = '', ''
    for a, b in pairs:
        label = f'{a}-{b}'
        t = data['transitions'][label]
        value = t['metrics']['delta_spec06']
        cards += f'<div class="card"><div>{escape(a)} → {escape(b)}</div><div class="metric {"gain" if value is not None and value >= 0 else "loss"}">{percent(value)}</div><p class="muted">SPEC06 同点几何均值<br>INT {percent(t["metrics"].get("delta_specint"))} · FP {percent(t["metrics"].get("delta_specfp"))}</p></div>'
        if data.get('external_charts'):
            links += f'<a href="xs_perf/{escape(label)}/report.html">{escape(a)} → {escape(b)} 差异报告</a>'
    checks = [r for r in data['adaptation_checks'].get('rows', []) if r.get('expected_direction')]
    prediction = ''
    if checks:
        check_rows = [[r['id'], r['metric'], r.get('baseline'), r.get('control'), r.get('candidate'),
                       r['expected_direction'], r.get('matched')] for r in checks]
        prediction = '<section id="prediction"><h2>预测核对</h2>' + table(
            ['切片', '指标', '基线', '控制', '候选', '预期方向', '命中'], check_rows) + '</section>'
    focus_cards = ''
    for r in focus:
        preview = r.get('preview', 'tea.svg')
        page = escape(r['page'])
        image = escape(str(Path(r['page']).parent / preview))
        focus_cards += f'<div class="card"><h3><a href="{page}">{escape(r["id"])}</a></h3><p>{escape(" / ".join(data["variants"]))} 实测对照</p><a href="{page}"><img src="{image}" alt="{escape(r["id"])} 实测预览"></a></div>'
    history_html = history_section(history, title)
    labels = [f'{a}-{b}' for a, b in pairs]
    details = [[r['benchmark'], *[percent(r[k]['speedup']) for k in labels]] for r in rows]
    plots = ''.join(f'<div class="plot" data-pair="{escape(label)}" {"hidden" if i else ""}>{waterfall(rows, label)}</div>' for i, label in enumerate(labels))
    options = ''.join(f'<option value="{escape(a+"-"+b)}">{escape(a)} → {escape(b)}</option>' for a, b in pairs)
    first = labels[0]
    winners = sorted(rows, key=lambda r: -r[first]['speedup'])[:2]
    losers = sorted(rows, key=lambda r: r[first]['speedup'])[:2]
    narrative = '；'.join(escape(r['benchmark']) + ' ' + percent(r[first]['speedup'], 1)
                         for r in list({r['benchmark']: r for r in [*winners, *losers]}.values()))
    body = f'''<header><div class="eyebrow">XS PAPER FLOW / MEASURED EVIDENCE</div><h1>{escape(title)}</h1><p>{escape(" / ".join(data["variants"]))} · {len(data["scope_points"])} 个共同实测点。正负贡献与诊断证据可追溯。</p><nav><a href="#contribution">逐程序贡献</a>{('<a href="#prediction">预测核对</a>' if prediction else '')}<a href="#focus">代表切片</a>{('<a href="#history">历史上下文</a>' if history_html else '')}<a href="#artifacts">原始产物</a></nav></header><div class="ribbon">{escape(scope)} · 不自动采纳</div><main><div class="cards">{cards}</div>
{background}<section id="contribution"><span class="pill">{len(rows)} 个已测程序 · 正负项完整保留</span><h2>实测收益与回退贡献</h2><p>{escape(first)}：{narrative}。</p><div class="controls"><label for="pair">比较</label><select id="pair">{options}</select></div><div class="scroll"><div class="waterfall">{plots}</div></div><p id="budget" class="note"></p><p class="caption">柱高为可加的 suite log 贡献；程序自身 speedup 不可相加。缺少全程序覆盖时，贡献和不代表套件总分。</p><details><summary>查看全部程序数值</summary>{table(['程序', *labels], details)}</details></section>{prediction}
<section id="focus"><h2>代表赢家与退化切片</h2><p class="muted">TEA 与 DIP 分开记账，事件/原因允许重叠；采样归因不等于可省周期。原件不可用时展示 ledger 的 CPI。</p><div class="grid">{focus_cards}</div></section>
<section id="artifacts"><h2>原始产物与离线审计</h2><div class="links">{links}<a href="evidence/mvp_summary.json">实验摘要</a><a href="manifest.json">来源与哈希清单</a><a href="offline_audit.json">离线链接检查</a>{('<a href="narrative/index.html">连续叙事报告</a><a href="dashboard.html">内部看板预览</a>' if data.get('external_charts') else '')}</div><p class="muted">复制整个目录后直接打开 index.html；资源不依赖网络或运行服务。</p></section>{history_html}<section><h2>证据范围</h2><p>{escape(scope)}。未测物理面积、功耗、时序保持 N/A。仅离线解析与绘图，新增仿真 0、编译 0。</p></section></main>'''
    budgets = {}
    for a, b in pairs:
        label = f'{a}-{b}'
        pos = 100 * math.fsum(r[label]['log'] for r in rows if r[label]['log'] > 0)
        neg = 100 * math.fsum(r[label]['log'] for r in rows if r[label]['log'] < 0)
        budgets[label] = f'正贡献 {pos:+.6f}，负贡献 {neg:+.6f}，净 log×100 {pos+neg:+.6f} → 套件收益 {percent(data["transitions"][label]["metrics"]["delta_spec06"],6)}'
    script = 'const budgets=' + json.dumps(budgets, ensure_ascii=False).replace('<', '\\u003c') + ';const pair=document.getElementById("pair");function update(){document.querySelectorAll(".plot").forEach(p=>p.hidden=p.dataset.pair!==pair.value);document.getElementById("budget").textContent=budgets[pair.value]}pair.addEventListener("change",update);update();'
    return document(title + ' · 实测可视化战报', body, script=script)


def _scope_group_pack(experiment, output, summary_path, summary, ledgers, base, groups,
                     history_context, focus_points):
    """Keep mixed funnel scopes in separate, strictly checked chart packs."""
    output.mkdir(parents=True, exist_ok=False)
    (output / 'evidence').mkdir()
    shutil.copyfile(summary_path, output / 'evidence/mvp_summary.json')
    packed = []
    for index, (points, candidates) in enumerate(groups.items(), 1):
        directory = f'scope-{len(points)}-{index}'
        variants = [base, *candidates]
        result = build_pack(experiment, output / directory, history_context,
                            variants=variants, focus_points=focus_points)
        packed.append(dict(directory=directory, variants=variants, points=len(points),
                           numeric_checks=result['numeric_checks']))
    rows = [[v, sum(p['status'] == 'success' for p in l['points']),
             len(l.get('population', [])) or None] for v, l in ledgers.items()]
    links = ''.join('<li><a href="' + g['directory'] + '/index.html">' +
                    escape(' / '.join(g['variants'])) + '</a>：' +
                    str(g['points']) + ' 个共同已测点</li>' for g in packed)
    title = summary.get('title') or summary.get('paper_id', experiment.name)
    body = ('<header><h1>' + escape(title) + '</h1><p>不同漏斗覆盖分别作图 · ' +
            escape(summary.get('input_kind', 'paper')) + ' · ' + escape(summary.get('comparison_mode', 'same_binary')) +
            '</p></header><main>'
            '<section><h2>按记录点集分组的比较</h2><p>每组保留原始点集、分数及校验。'
            '跨组分数与贡献不能直接合并；重用同一基线结果不新增仿真。</p><ul>' + links +
            '</ul></section><section><h2>各变体实际覆盖</h2>' +
            table(['变体', '成功点数（含额外 Gate1 点）', '冻结总体点数'], rows) +
            '</section><section><h2>原始证据</h2><a href="evidence/mvp_summary.json">'
            '完整实验摘要与逐对照范围</a> · <a href="manifest.json">分组清单</a> · '
            '<a href="offline_audit.json">离线检查</a><p>整体无全量签核；不自动采纳。'
            '物理面积、功耗、时序未测。打包新增仿真0、编译0。</p></section></main>')
    (output / 'index.html').write_text(document(title, body), encoding='utf-8')
    checks = dict(passed=all(g['numeric_checks']['passed'] for g in packed),
                  compared_scope_groups=len(packed),
                  compared_transitions=sum(g['numeric_checks']['compared_transitions'] for g in packed))
    manifest = dict(scope='Mixed recorded scopes; each chart group retains its own scope',
        full_signoff=False, agent_auto_accept=False, variants=list(ledgers), scope_groups=packed,
        numeric_checks=checks, simulations_started=0, compilations_started=0,
        inputs=[dict(path=str(summary_path), sha256=sha256(summary_path)),
                *[dict(path=str(output / g['directory'] / 'manifest.json'),
                       sha256=sha256(output / g['directory'] / 'manifest.json')) for g in packed]],
        report_builder_sha256=sha256(__file__))
    save(output / 'manifest.json', manifest)
    save(output / 'offline_audit.json', {})
    audit = check_offline(output)
    save(output / 'offline_audit.json', audit)
    return dict(status='complete', output_dir=str(output), index=str(output / 'index.html'),
                numeric_checks=checks, scope_groups=packed, offline_audit=audit,
                simulations_started=0, compilations_started=0)


def build_pack(experiment_dir, output_dir, history_context=None, variants=None, focus_points=None):
    experiment, output = Path(experiment_dir).resolve(), Path(output_dir).resolve()
    summary_path = experiment / 'experiment_summary.json'
    if not summary_path.exists():
        summary_path = experiment / 'mvp_summary.json'
    summary = load(summary_path)
    config = load(experiment / 'experiment.json') if (experiment / 'experiment.json').exists() else {}
    spec = load(experiment / 'paper_spec.json') if (experiment / 'paper_spec.json').exists() else {}
    from .comparison import mode, compatible
    comparison_mode = mode(config)
    if summary.get('comparison_mode', 'same_binary') != comparison_mode:
        raise ValueError('Report comparison_mode differs from experiment configuration')
    summary = dict(summary, input_kind=spec.get('input_kind', config.get('input_kind', 'paper')),
                   source_ref=spec.get('source_ref', config.get('source_ref', {})), comparison_mode=comparison_mode)
    variants = list(variants or summary.get('variants') or config.get('variants') or
                    sorted(p.name for p in experiment.iterdir() if (p / 'eval_ledger.json').exists()))
    base = summary.get('baseline_variant', config.get('baseline_variant', 'off' if 'off' in variants else variants[0]))
    if len(variants) < 2 or base not in variants or len(variants) != len(set(variants)):
        raise ValueError('Report requires a baseline and at least one distinct candidate')
    variants = [base, *[v for v in variants if v != base]]
    ledgers = {v: load(experiment / v / 'eval_ledger.json') for v in variants}
    diagnoses = {v: load(experiment / v / 'diagnostics/diagnosis.json') for v in variants[1:]}
    audit_paths = [experiment / v / 'audit_verdict.json' for v in variants]
    if any(load(p)['passed'] is not True for p in audit_paths):
        raise ValueError('Input experiment audit failed')
    if comparison_mode == 'cross_binary':
        if any(load(p).get('comparison_mode', 'same_binary') != comparison_mode for p in audit_paths):
            raise ValueError('Cross-binary report requires explicitly labeled audits')
        if any(l.get('comparison_mode', 'same_binary') != comparison_mode or
               not compatible(ledgers[base]['identity'], l['identity'], comparison_mode) for l in ledgers.values()):
            raise ValueError('Cross-binary report has incompatible frozen identities')
    summary = dict(summary, baseline_variant=base)
    groups = defaultdict(list)
    for v in variants[1:]:
        groups[tuple(sorted(r['id'] for r in diagnoses[v]['contributions']))].append(v)
    if len(groups) > 1:
        return _scope_group_pack(experiment, output, summary_path, summary, ledgers, base, groups,
                                history_context, focus_points)
    data = model(summary, diagnoses, ledgers)
    data['title'] = spec.get('title') or summary.get('title') or summary.get('paper_id', experiment.name)
    data['problem_statement'] = spec.get('problem_statement', '')
    counts = []
    for v in variants:
        population = len(ledgers[v].get('population', [])) or summary.get('variants', {}).get(v, {}).get('population_points')
        counts.append(f'{v}: {len(data["points"][v])} / {population if population is not None else "未知"} 点')
    full = summary.get('full_signoff', False) and all(load(p).get('full_signoff', False) for p in audit_paths)
    data['scope'] = '；'.join(counts) + (' / 全量审计通过' if full else ' / 子集或不完整证据，无全量签核')
    checks_path = experiment / 'adaptation_checks.json'
    if checks_path.exists():
        data['adaptation_checks'] = load(checks_path)
    history = load(history_context) if isinstance(history_context, (str, Path)) else history_context
    tools = ['02_triage/analyze_ci.py', '02_triage/compare_ci.py', '03_hotspots/plot_tea.py',
             '03_hotspots/analyze_dip.py', '03_hotspots/plot_dip.py', '05_reporting/build_insight_report.py']
    external = (config.get('use_xs_perf', True) and all((PERF / t).is_file() for t in tools)
                and (DASHBOARD / 'internal/tea_analysis.py').is_file()
                and all(p.get('stats') and p.get('ini') and p.get('log') and all(
                    (Path(p['stats']).parent / name).is_file() for name in
                    ('stats.txt', 'config.ini', 'system.cpu.tea.csv', 'system.cpu.dip.csv'))
                    for v in variants for name, p in data['points'][v].items() if name in data['scope_points']))
    data['external_charts'] = bool(external)
    profile_path = ARCHIVE / 'json/checkpoints_cov0.3.json'
    if external and sha256(profile_path) != summary['identity']['profile_sha256']:
        raise ValueError('Canonical profile differs from recorded experiment identity')
    output.mkdir(parents=True, exist_ok=False)
    (output / 'evidence').mkdir()
    input_files = [summary_path, *audit_paths, *[experiment / v / 'eval_ledger.json' for v in variants],
                   *[experiment / v / 'diagnostics/diagnosis.json' for v in variants[1:]]]
    for p in (experiment / 'experiment.json', experiment / 'paper_spec.json', checks_path,
              experiment / 'adaptation_narrative_zh.json'):
        if p.exists():
            input_files.append(p)
    for v, source in zip(variants, audit_paths):
        shutil.copyfile(source, output / 'evidence' / f'{v}-audit_verdict.json')
    for v in variants[1:]:
        shutil.copyfile(experiment / v / 'diagnostics/diagnosis.json', output / 'evidence' / f'{v}-diagnosis.json')
    shutil.copyfile(summary_path, output / 'evidence/mvp_summary.json')
    if history is not None:
        if isinstance(history_context, (str, Path)):
            input_files.append(Path(history_context))
        save(output / 'evidence/history_context.json', history)
    manifest = dict(scope=data['scope'], full_signoff=bool(full), agent_auto_accept=False,
        variants=variants, pairs=data['pairs'], external_charts=bool(external), simulations_started=0,
        compilations_started=0, inputs=[dict(path=str(p), sha256=sha256(p)) for p in input_files], raw_sources=[])
    receipts, jobs = [], {}
    if external:
        profile = load(profile_path)
        manifest['inputs'].append(dict(path=str(profile_path), sha256=sha256(profile_path)))
        temp_root = Path(os.environ.get('TMPDIR', TEMP_ROOT))
        temp_root.mkdir(parents=True, exist_ok=True)
        (output / 'analysis').mkdir()
        (output / 'xs_perf').mkdir()
        with tempfile.TemporaryDirectory(prefix='ci-adapter-', dir=temp_root) as temp:
            for v in variants:
                archive = Path(temp) / v
                manifest['raw_sources'].extend(ci_archive(ledgers[v], data['scope_points'], diagnoses[variants[1]], profile, archive))
                run_tool(Path(__file__).with_name('visual_ci.py'), [archive, '--engine', PERF / '02_triage/analyze_ci.py', '--output', output / 'analysis' / v], output, receipts)
            for a, b in data['pairs']:
                label = f'{a}-{b}'
                run_tool('02_triage/compare_ci.py', [output / 'analysis' / a, output / 'analysis' / b, '--output', output / 'xs_perf' / label], output, receipts)
                comparison = load(output / 'xs_perf' / label / 'summary.json')
                close(comparison['overall_geomean_IPC_gain_pct'] / 100, data['transitions'][label]['metrics']['delta_spec06'], label + ' compare_ci')
        jobs = dashboard_bundle(output, ledgers, data['pairs'], data['title'], data['scope'])
        narrative = dict(title=data['title'] + '：实测贡献与诊断', context=data['scope'],
            evidence=[dict(id=v, summary=f'evidence/{v}-diagnosis.json', audit=f'evidence/{v}-audit_verdict.json') for v in variants[1:]],
            sections=dict(performance='各变体在共同点集上的实测比较；正负贡献完整保留。',
                bottleneck='参见原始诊断、TEA/DIP 与代表切片；采样关联不证明因果。',
                problem='检验论文机制在目标基线上的实测表现。',
                solution='变体配置变化见实验配置和实现 manifest。', validation=data['scope']),
            charts=[dict(path=f'xs_perf/{a}-{b}/performance-diff.svg', section='performance', caption=f'{a} → {b}') for a, b in data['pairs']],
            contributions=[dict(label=r['benchmark'], value=r[f'{base}-{variants[1]}']['log'], unit='suite-log') for r in data['benchmarks']],
            contribution_unit='suite-log（可加）', limitations='未测成本与因果保持未知；不自动采纳。')
        save(output / 'narrative_spec.json', narrative)
        run_tool('05_reporting/build_insight_report.py', ['--spec', output / 'narrative_spec.json', '--output', output / 'narrative'], output, receipts)
        launch = f'python3 dashboard_bundle/serve_bundle.py --dashboard-root {DASHBOARD} --port 18062'
        (output / 'dashboard.html').write_text(document('内部看板独立预览', '<header><h1>内部看板预览</h1><a href="index.html">返回总览</a></header><main><section><pre>' + escape(launch) + '</pre><a href="dashboard_bundle/README.md">协议与启动说明</a></section></main>'), encoding='utf-8')
    names = focus_points if focus_points is not None else select_focus(experiment, diagnoses, data)
    if not set(names) <= set(data['scope_points']):
        raise ValueError('Focus points must be measured by every compared variant')
    focus = [focus_page(name, data, output, receipts) for name in names]
    (output / 'index.html').write_text(overview(data, focus, history), encoding='utf-8')
    manifest.update(focus=focus, dashboard_jobs={k: v['id'] for k, v in jobs.items()},
        numeric_checks=dict(passed=True, compared_transitions=len(data['pairs']), measured_points=len(data['scope_points']), benchmark_count=len(data['benchmarks'])),
        tools=[dict(path=r['command'][1], sha256=r['script_sha256']) for r in receipts])
    save(output / 'manifest.json', manifest)
    save(output / 'offline_audit.json', {})
    audit = check_offline(output)
    save(output / 'offline_audit.json', audit)
    return dict(status='complete', output_dir=str(output), index=str(output / 'index.html'),
                numeric_checks=manifest['numeric_checks'], offline_audit=audit, simulations_started=0, compilations_started=0)
