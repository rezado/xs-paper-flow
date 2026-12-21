"""Markdown first. Display measured performance, never grant CI acceptance."""

from collections import defaultdict
import math

from . import mechanism
from .common import load
from .schemas import validate


def _text(value):
    return ' '.join(str(value).split()).replace('|', r'\|').replace('<', '&lt;').replace('>', '&gt;')


def _pct(value):
    if value is None:
        return '未测全'
    if abs(value) < 1e-12:
        return '0%'
    if abs(value) < .0000005:
        return ('+' if value > 0 else '−') + '不足 0.0001%'
    return f'{value:+.4%}'


def group_scores(results):
    """One baseline per experiment. Compare only exactly matching points and weights."""
    groups = defaultdict(list)
    for name, result in results.items():
        key = tuple(sorted((p['id'], p['full_profile_weight'], p['a_runtime_coefficient'])
                           for p in result['contributions']))
        groups[key].append(name)
    def score(v):
        return results[v]['metrics']['delta_spec06']

    for names in groups.values():
        names.sort(key=lambda v: (score(v) is None, -(score(v) or 0), v))
    return sorted(groups.values(), key=lambda g: -len(results[g[0]]['contributions']))


def best_variant(results):
    groups = group_scores(results)
    if len(groups) == 1:
        first = groups[0][0]
        if results[first]['metrics']['delta_spec06'] is not None:
            return first
    return None


def _endpoint(rows, sign):
    point = max(rows, key=lambda p: sign * p['spec_log_contribution'], default=None)
    if not point or sign * point['spec_log_contribution'] <= 0:
        return '无'
    return f"{_text(point['id'])} ({_pct(point['speedup'])})"


def _advice(rows, score, full):
    if score is None:
        return '程序覆盖不全，当前只能分析已测切片。'
    if score > 1e-12:
        return ('复核主要回退和实现代价，确认是否满足正式验收条件。' if full else
                '扩大验证范围，检查收益能否保留。')
    if any(p['spec_log_contribution'] > 0 for p in rows):
        return '对照正负贡献最大的切片，检查能否只在获益条件下启用机制。'
    return '先确认预测动作是否触发并影响关键路径，再决定是否继续。'


def leave_one_out(rows):
    """Drop each slice in turn, keeping the set of measured benchmarks fixed."""
    groups = defaultdict(list)
    for row in rows:
        groups[row['benchmark']].append(row)

    def log_gain(points):
        before = math.fsum(p['full_profile_weight'] * p['before_cpi'] for p in points)
        after = math.fsum(p['full_profile_weight'] * p['after_cpi'] for p in points)
        return math.log(before / after)

    logs = {bm: log_gain(points) for bm, points in groups.items()}
    gains = {}
    for bm, points in groups.items():
        if len(points) == 1:
            continue
        others = math.fsum(value for key, value in logs.items() if key != bm)
        for row in points:
            remaining = [p for p in points if p['id'] != row['id']]
            gains[row['id']] = math.expm1((others + log_gain(remaining)) / len(groups))
    return gains


def _sensitivity(rows, score, tiers):
    if score is None:
        return '程序覆盖不全'
    gains = leave_one_out(rows)
    if not gains:
        return '每个程序仅一个切片'
    extremes = [min(gains, key=gains.get), max(gains, key=gains.get)]
    cases = []
    for name in dict.fromkeys(extremes):
        if math.isclose(gains[name], score, abs_tol=1e-12):
            continue
        included = [f'Tier {tier}' for tier, names in tiers.items() if name in names]
        flip = '，收益变号' if score * gains[name] < 0 and min(abs(score), abs(gains[name])) > 1e-12 else ''
        cases.append(f"{_text(name)}（{'、'.join(included)}）→ {_pct(gains[name])}{flip}")
    return '<br>'.join(cases) or '无变化'


def _mechanism_table(name, review):
    def pair(values):
        def fmt(v):
            return '缺测' if v is None else f'{v:.5g}'
        return fmt(values['before']) + ' → ' + fmt(values['after'])

    points = {p['id']: p for p in review['points']}
    out = [f"### `{_text(name)}` · `{review['status']}`", '',
           _text(review['hypothesis']), '',
           f"按已测 IPC 变化绝对值 ≥ {review['speedup_floor']:.2%} 分组，各列前三。"
           '这是复查阈值，未做统计显著性检验。工作负载按冻结权重汇总 CPI。', '']
    selected = []
    for key, label in [('gainers', '赢家'), ('losers', '输家')]:
        workloads = review['workloads'][key]
        names = '、'.join(f"{_text(w['workload'])} ({_pct(w['speedup'])})" for w in workloads[:3])
        out.append(f"- {label} · {len(workloads)} 个工作负载，{len(review[key])} 个切片。{names}")
        selected.extend(points[n] for n in review[key][:3])
    if selected and review['signal_consistency']:
        out += ['', '预登记信号符合数 / 有测量值的切片数，缺测不计入分母。', '']
        for s in review['signal_consistency']:
            out.append(f"- {_text(s['metric'])} · 赢家 {s['gainers']['matched']}/{s['gainers']['measured']}，"
                       f"输家 {s['losers']['matched']}/{s['losers']['measured']}")
    if selected:
        out += ['', '下表为基线 → 候选。缓存未命中、未用与迟到预取、阻塞周期均按千条退休指令折算。'
                '内存流量按字节/指令计。预登记方向按每条退休指令核对，非零检查仅看候选原始计数。', '',
                '| 切片 | IPC 变化 | 预登记信号 | L1D / L2 / L3 需求未命中 | L2 未用 / 迟到预取 | L2 无空闲 MSHR 阻塞 | 内存流量 |',
                '|---|---:|---|---|---|---|---|']
        for p in selected:
            def column(*keys):
                return '<br>'.join(pair(p['pressure'][k]) for k in keys)
            signals = []
            for s in p['signals']:
                match = {True: '符合', False: '不符', None: '缺测'}[s['matched']]
                values = (str(s['after']) if s['after'] is not None else '缺测') if s['direction'] == 'nonzero' else pair(s)
                signals.append(f"{_text(s['metric'])} {s['direction']} {values}（{match}）")
            out.append(f"| {_text(p['id'])} | {_pct(p['speedup'])} | {'<br>'.join(signals) or '未登记'} | "
                       f"{column('l1d_mpki','l2_mpki','l3_mpki')} | {column('l2_unused_ki','l2_late_ki')} | "
                       f"{column('l2_mshr_blocked_ki')} | {column('bytes_per_inst')} |")
    out += ['', '待验证 · ' + _text(review['next_experiment']), '',
            '方向一致仅提示相关性。完整配对见该候选的 `diagnostics/mechanism_review.json`。', '']
    return out


def markdown(config, spec, results, population, plans, audited=False, missing=(), reviews=None):
    suite_name = _text(config.get('suite_name', 'Benchmark suite'))
    groups = group_scores(results)
    if not groups:
        raise ValueError('No measured candidates')
    status = '测量账本已审计' if audited else '探索结果'
    out = [f"# {_text(config['title'])}", '',
           f"> GEM5 · {status} · 正式 CI 需另核验 · 对照 `{_text(config['baseline_variant'])}`", '',
           '## 结论', '']
    if missing:
        out += ['缺少诊断，未参与比较　' + '、'.join(missing), '']
    if len(groups) > 1:
        out += ['候选覆盖范围或权重不同，分组比较，不给出跨组排名。', '']
    tables = []
    for i, names in enumerate(groups, 1):
        top = names[0]
        points = results[top]['contributions']
        scope = f"{len(points)}/{population} 点" + ('全量' if len(points) == population else '子集估计')
        value = results[top]['metrics']['delta_spec06']
        label = f'第 {i} 组 · {scope}'
        if value is None:
            headline = '无法计算套件收益。'
        else:
            headline = f'组内最高为 `{_text(top)}`，{suite_name} {_pct(value)}。'
            gains = math.fsum(max(0, p['spec_log_contribution']) for p in points)
            losses = math.fsum(max(0, -p['spec_log_contribution']) for p in points)
            if gains > 1e-12 and losses > 1e-12:
                headline += f'负贡献为正贡献的 {losses/gains:.1%}（对数口径）。'
        out += [f"- **{label}**　{headline}{_advice(points, value, len(points) == population)}"]
        tables += [f'### {label}', '', f'| 候选 | {suite_name} | INT | FP | 主要正贡献点 | 主要负贡献点 | 去掉单点后的套件收益 |',
                   '|---|---:|---:|---:|---|---|---|']
        for v in names:
            metrics, rows = results[v]['metrics'], results[v]['contributions']
            scores = ' | '.join(_pct(metrics[k]) for k in ('delta_spec06', 'delta_specint', 'delta_specfp'))
            sensitivity = _sensitivity(rows, metrics['delta_spec06'], plans[v])
            tables.append(f"| `{_text(v)}` | {scores} | {_endpoint(rows, 1)} | {_endpoint(rows, -1)} | {sensitivity} |")
        tables.append('')
    if spec.get('hypothesis'):
        out += ['', '## 论文机制与本地假设', '', _text(spec['hypothesis'])]
    out += ['', '## 性能对比', '',
            '正值表示加速。切片按加权贡献选取，括号内是该点 IPC 变化，不能相加得到套件收益。', '',
            '敏感性分析逐一去掉切片，在程序集合不变的前提下重新加权，列出改变收益的最低值和最高值。'
            'Tier 表示该切片所在的预定层级。复算不参与晋级或排名。', '',
            *tables]
    if reviews:
        out += ['## 机制分化与次生干扰', '']
        for name, review in reviews.items():
            out += _mechanism_table(name, review)
    out += ['## 口径与证据', '',
            '同二进制对照，按冻结权重聚合程序 CPI 后对加速比取几何平均。子集仅代表已测范围。'
            '局部收益不证明因果关系，微小差异需要复核。', '',
            f"实验 `{_text(config['paper_id'])}`，基线运行 `{_text(results[groups[0][0]]['baseline_run_id'])}`。", '']
    for v, result in results.items():
        out.append(f"- `{_text(v)}` · `{_text(result['candidate_run_id'])}`")
    if spec.get('sources'):
        out += ['', '### 论文与参考资料', '', *[f'- {_text(x)}' for x in spec['sources']]]
    return '\n'.join(out) + '\n'


def write_report(path, body):
    # Keep the analyst's discussion outside the generated section on refresh.
    marker = '<!-- end xs-paper-flow -->'
    header = '<!-- xs-paper-flow -->\n'
    tail = ''
    if path.exists():
        old = path.read_text()
        if not old.startswith(header) or marker not in old:
            raise ValueError(f'Refusing to overwrite an existing authored report: {path}')
        tail = old.split(marker, 1)[1]
    path.write_text(header + body + marker + (tail or '\n'))
    return dict(report=str(path.resolve()), agent_auto_accept=False)


def from_archive(folder, output):
    """Regenerate from saved diagnostics without the original build or checkpoint paths."""
    config = load(folder / 'experiment.json')
    if config.get('target', 'gem5') != 'gem5':
        raise ValueError('RTL Markdown is generated by adapt / finalize')
    spec = load(folder / 'paper_spec.json')
    base = config.setdefault('baseline_variant', 'off')
    baseline = validate('eval_ledger', load(folder / base / 'eval_ledger.json'))


    def points(ledger):
        return {p['id']: p['cycles'] / p['instructions'] for p in ledger['points'] if p['status'] == 'success'}

    before = points(baseline)
    results, plans, missing, reviews = {}, {}, [], {}
    for name in config.get('variants', {}):
        if name == base:
            continue
        if not (folder / name / 'diagnostics/diagnosis.json').is_file():
            missing.append(_text(name))
            continue
        ledger = validate('eval_ledger', load(folder / name / 'eval_ledger.json'))
        result = validate('diagnosis', load(folder / name / 'diagnostics/diagnosis.json'))
        rows = result['contributions']
        after = points(ledger)
        if (result['baseline_run_id'] != baseline['run_id'] or result['candidate_run_id'] != ledger['run_id']
                or result['paper_id'] != config['paper_id'] or ledger['identity'] != baseline['identity']
                or set(ledger['population']) != set(baseline['population'])
                or not rows or len(rows) != len(after) or set(after) != {r['id'] for r in rows}
                or any(before.get(p['id']) != p['before_cpi'] or after[p['id']] != p['after_cpi']
                       or not math.isclose(p['speedup'], before[p['id']] / after[p['id']] - 1, abs_tol=1e-12)
                       for p in rows)):
            raise ValueError(f'Stale or mismatched diagnostics for {name}')
        score = result['metrics']['delta_spec06']
        if score is not None and not math.isclose(score, math.expm1(math.fsum(
                p['spec_log_contribution'] for p in rows)), abs_tol=1e-10):
            raise ValueError(f'Inconsistent performance contributions for {name}')
        results[name] = result
        plans[name] = ledger['tiers']
        path = folder / name / 'diagnostics/mechanism_review.json'
        if path.is_file():
            review = load(path)
            if review['inputs_sha256'] != mechanism.binding(rows, spec['expected_signals'], baseline, ledger):
                raise ValueError(f'Stale mechanism review for {name}')
            reviews[name] = review
    # The input dataset is optional when reading historical offline archives.
    # Prefer the label saved together with the original diagnosis.
    label_path = folder / 'report_context.json'
    if label_path.is_file():
        config['suite_name'] = load(label_path)['suite_name']
    body = markdown(config, spec, results, len(baseline['population']), plans, missing=missing, reviews=reviews)
    return write_report(output or folder / 'paper_report.md', body)
