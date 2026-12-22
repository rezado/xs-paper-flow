"""Markdown first. Display measured performance, never grant CI acceptance."""

from collections import defaultdict
import math

from .common import load
from .schemas import validate
from .comparison import mode, compatible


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


def markdown(config, spec, results, population, audited=False, missing=()):
    comparison_mode = mode(config)
    kind = spec.get('input_kind', config.get('input_kind', 'paper'))
    suite_name = _text(config.get('suite_name', 'Benchmark suite'))
    groups = group_scores(results)
    if not groups:
        raise ValueError('No measured candidates')
    status = '测量账本已审计' if audited else '探索结果'
    out = [f"# {_text(config['title'])}", '',
           f"> GEM5 · {status} · 正式 CI 需另核验 · 对照 `{_text(config['baseline_variant'])}` · {kind} · `{comparison_mode}`", '',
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
        tables += [f'### {label}', '', f'| 候选 | {suite_name} | INT | FP | 主要正贡献点 | 主要负贡献点 |',
                   '|---|---:|---:|---:|---|---|']
        for v in names:
            metrics, rows = results[v]['metrics'], results[v]['contributions']
            scores = ' | '.join(_pct(metrics[k]) for k in ('delta_spec06', 'delta_specint', 'delta_specfp'))
            tables.append(f"| `{_text(v)}` | {scores} | {_endpoint(rows, 1)} | {_endpoint(rows, -1)} |")
        tables.append('')
    if spec.get('problem_statement'):
        out += ['', '## 问题与变更背景', '', _text(spec['problem_statement'])]
    for key, label in [('acceptance_criteria', '验收条件'), ('code_changes', '代码改动')]:
        if spec.get(key):
            out += ['', '## ' + label, '', *['- ' + _text(x) for x in spec[key]]]
    if spec.get('hypothesis'):
        out += ['', '## ' + ('论文机制与本地假设' if kind == 'paper' else '机制与可证伪假设'), '', _text(spec['hypothesis'])]
    out += ['', '## 性能对比', '',
            '正值表示加速。切片按加权贡献选取，括号内是该点 IPC 变化，不能相加得到套件收益。', '',
            *tables, '## 口径与证据', '',
            ('同二进制对照（same_binary）' if comparison_mode == 'same_binary' else '跨二进制对照（cross_binary），各自独立实现清单与冻结基线') +
            '，按冻结权重聚合程序 CPI 后对加速比取几何平均。子集仅代表已测范围。'
            '局部收益不证明因果关系，微小差异需要复核。', '',
            f"实验 `{_text(config['paper_id'])}`，基线运行 `{_text(results[groups[0][0]]['baseline_run_id'])}`。", '']
    for v, result in results.items():
        out.append(f"- `{_text(v)}` · `{_text(result['candidate_run_id'])}`")
    if spec.get('sources'):
        out += ['', '### ' + ('论文与参考资料' if kind == 'paper' else '来源与参考资料'), '', *[f'- {_text(x)}' for x in spec['sources']]]
    if spec.get('source_ref'):
        out += ['', '### 来源上下文', '', *[f'- {_text(k)}: {_text(v)}' for k, v in spec['source_ref'].items()]]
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
    if baseline.get('comparison_mode', 'same_binary') != mode(config):
        raise ValueError('Baseline comparison_mode differs from experiment configuration')


    def points(ledger):
        return {p['id']: p['cycles'] / p['instructions'] for p in ledger['points'] if p['status'] == 'success'}

    before = points(baseline)
    results, missing = {}, []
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
                or result['paper_id'] != config['paper_id'] or not compatible(baseline['identity'], ledger['identity'], mode(config))
                or ledger.get('comparison_mode', 'same_binary') != mode(config)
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
    # The input dataset is optional when reading historical offline archives.
    # Prefer the label saved together with the original diagnosis.
    label_path = folder / 'report_context.json'
    if label_path.is_file():
        config['suite_name'] = load(label_path)['suite_name']
    body = markdown(config, spec, results, len(baseline['population']), missing=missing)
    return write_report(output or folder / 'paper_report.md', body)
