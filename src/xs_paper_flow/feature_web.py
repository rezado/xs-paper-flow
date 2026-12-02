"""Read-only Feature export, offline analytics, SVG report and HTTP preview."""

from collections import Counter, defaultdict
from contextlib import closing
from functools import partial
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3

from . import feature_db as f, history_kb as h
from .baseline_context import ContextEngine, compact

MODULES = {
    'bpu': '分支预测', 'frontend': '前端取指', 'decode_rename_dispatch': '译码与重命名',
    'issue_scheduler': '发射与调度', 'exec_units': '执行单元', 'lsu': '访存队列',
    'l1_cache_prefetch': 'L1 预取', 'l2_cache_prefetch': 'L2 缓存与预取',
    'cache_core': '缓存与替换', 'l3_cache': 'L3 缓存', 'tlb_ptw': '地址转换',
    'memory_system': '内存系统', 'config_param': '综合参数',
    'sim_or_ci_infra': '基础设施', 'other': '其他改动',
}
MICRO_MODULES = list(MODULES)[:12]
STATUS_LABELS = {**f.STATUS_LABELS, 'matched_commit_profile_runtime': '同提交、同点集与运行条件配对'}
RESULT_FIELDS = ('transition_id', 'config', 'base_commit', 'base_run_id', 'target_run_id',
                 'commit_count', 'granularity', 'dataset', 'date', 'scope_kind', 'subset_only',
                 'comparability_status', 'delta_spec06_pct', 'delta_specint_pct',
                 'delta_specfp_pct', 'benchmark_deltas', 'variant')


def safe_text(value):
    """Remove machine identities and local paths at the public export boundary."""
    if isinstance(value, str):
        value = re.sub(r'/nfs/home/[^\s\u4e00-\u9fff\]"\'<>;,，；）)]+', '［本地路径］', value)
        return re.sub(r'node030|open27', '历史归档', value, flags=re.I)
    if isinstance(value, dict):
        return {safe_text(k): safe_text(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_text(v) for v in value]
    return value


def github(platform, kind, identity):
    repo = 'XiangShan' if platform == 'RTL' else 'GEM5'
    return f'https://github.com/OpenXiangShan/{repo}/{kind}/{identity}'


def feature_data(feature):
    item = {k: feature[k] for k in ('feature_id', 'platform', 'target_commit', 'date', 'title',
            'description', 'granularity', 'primary_subsystem', 'subsystems', 'paths', 'source')}
    item['description_zh'] = f.human_title(feature['title'], feature['primary_subsystem'])
    item['results'] = [{k: r.get(k) for k in RESULT_FIELDS} for r in f.preferred(feature)]
    primary = f.primary_result(feature)
    item['primary_id'] = primary['transition_id'] if primary else None
    item['core_paths'] = [p for p in feature['paths'] if f.is_core_path(p) and not p.startswith('configs/')]
    item['pr_numbers'] = list(dict.fromkeys(re.findall(r'#(\d+)', feature['title'])))
    item['pr_links'] = [github(feature['platform'], 'pull', n) for n in item['pr_numbers']]
    item['commit_link'] = github(feature['platform'], 'commit', feature['target_commit']) if feature['target_commit'] else None
    return item


def retrieval_index(features):
    clean = [v for v in features if v['granularity'] in f.CLEAN]
    docs = {v['feature_id']: Counter(f.tokens(v['title']+' '+v['description']+' '+' '.join(v['paths']))) for v in features}
    df = Counter(w for v in clean for w in docs[v['feature_id']])
    file_df = Counter(p for v in clean for p in set(v['paths']))
    squares = defaultdict(list)
    for v in clean:
        r = f.primary_result(v)
        for b, delta in (r['benchmark_deltas'] if r else {}).items():
            squares[b].append(delta*delta)
    return dict(concepts=f.CONCEPTS,
        idf={w: 1+math.log((1+len(clean))/(1+n)) for w, n in df.items()},
        file_idf={p: 1+math.log((1+len(clean))/(1+n)) for p, n in file_df.items()},
        default_idf=1+math.log(1+len(clean)), core_path_weights={p: int(f.is_core_path(p)) for p in file_df},
        performance_weights={b: 1/max(1., math.sqrt(sum(squares[b])/len(squares[b]))) if squares[b] else 1. for b in h.BENCHMARKS},
        documents={v['feature_id']: dict(document=docs[v['feature_id']], title=Counter(f.tokens(v['title'])),
                   description=Counter(f.tokens(v['description']))) for v in features})


def primary(feature):
    return next((r for r in feature['results'] if r['transition_id'] == feature['primary_id']), None)


def module_statistics(features):
    answer = []
    for module in MICRO_MODULES:
        members = [v for v in features if v['granularity'] in f.CLEAN and module in v['subsystems']]
        measured = [(v, primary(v)) for v in members if primary(v) and primary(v)['delta_spec06_pct'] is not None]
        ordered = sorted(measured, key=lambda pair: pair[1]['delta_spec06_pct'])
        vulnerable = Counter(b for v in members if primary(v) for b, d in primary(v)['benchmark_deltas'].items() if d < -1)
        cohorts = defaultdict(list)
        for v, r in measured:
            cohorts[(v['platform'], r['config'], r['subset_only'])].append(r['delta_spec06_pct'])
        answer.append(dict(module=module, count=len(members), measured=len(measured),
            positive=sum(r['delta_spec06_pct'] > 0 for _, r in measured),
            negative=sum(r['delta_spec06_pct'] < 0 for _, r in measured),
            mean_pct=sum(r['delta_spec06_pct'] for _, r in measured)/len(measured) if measured else None,
            best=ordered[-1][0]['feature_id'] if ordered and ordered[-1][1]['delta_spec06_pct'] > 0 else None,
            worst=ordered[0][0]['feature_id'] if ordered and ordered[0][1]['delta_spec06_pct'] < 0 else None,
            vulnerable=vulnerable.most_common(3),
            cohorts=[dict(platform=p, config=c, subset_only=s, count=len(ds), mean_pct=sum(ds)/len(ds))
                     for (p, c, s), ds in sorted(cohorts.items())]))
    return answer


def analyses(features, gaps, since, as_of):
    clean = [v for v in features if v['granularity'] in f.CLEAN]
    opportunity, fragile = [], []
    for b in h.BENCHMARKS:
        observations = [(v, primary(v)['benchmark_deltas'][b]) for v in clean if primary(v) and b in primary(v)['benchmark_deltas']]
        losses = [(v, d) for v, d in observations if d < -1]
        loss_modules = Counter(s for v, _ in losses for s in v['subsystems'] if s in MICRO_MODULES)
        fragile.append(dict(benchmark=b, count=len(losses), observations=len(observations),
                            modules=loss_modules.most_common(3),
                            cases=[dict(feature_id=v['feature_id'], delta_pct=d) for v, d in sorted(losses, key=lambda x:x[1])[:3]]))
        gap = next((g for g in gaps if g['benchmark'] == b), None)
        opportunity.append(dict(benchmark=b, activity=sum(d >= .3 and since <= v['date'] <= as_of for v, d in observations),
                                gap_pct=gap['gap_pct'] if gap else None))
    # Explicit topic families improve precision across Scala and C++ naming.
    families = [
        ('MBTB 牺牲缓存', {'bpu'}, [{'mbtb', 'vbtb'}, {'victim', 'vbtb'}]),
        ('预取队列', {'l1_cache_prefetch', 'l2_cache_prefetch'}, [{'pfq', 'stream', 'prefetch', 'prefetcher'}, {'pfq', 'queue', 'depth', 'stream'}]),
        ('缓存替换', {'cache_core', 'l2_cache_prefetch'}, [{'hawkeye', 'rrip', 'drrip', 'replacement', 'replacer'}]),
        ('地址转换', {'tlb_ptw'}, [{'tlb', 'ptw', 'walker'}]),
        ('访存队列', {'lsu'}, [{'lsq', 'vsq', 'sbuffer'}]),
    ]
    pairs = []
    for rtl in (v for v in features if v['platform'] == 'RTL'):
        rt = set(f.tokens(rtl['title']))
        for gem in (v for v in features if v['platform'] == 'GEM5'):
            gt = set(f.tokens(gem['title']))
            topics = [name for name, modules, groups in families
                      if modules & set(rtl['subsystems']) & set(gem['subsystems'])
                      and all(rt & words and gt & words for words in groups)]
            if not topics:
                continue
            vocabulary = set().union(*(words for name, _, groups in families if name in topics for words in groups))
            shared = sorted(rt & gt & vocabulary)
            rv = primary(rtl)['benchmark_deltas'] if primary(rtl) else {}
            gv = primary(gem)['benchmark_deltas'] if primary(gem) else {}
            top = lambda vec: {b for b in sorted(vec, key=lambda b:-vec[b])[:6] if vec[b] > 0}
            common = sorted(top(rv) & top(gv))
            score = len(shared)+len(common)*.5+(3 if 'MBTB 牺牲缓存' in topics else 0)
            if not shared and not common:
                continue
            pairs.append(dict(rtl=rtl['feature_id'], gem5=gem['feature_id'], topics=topics,
                              shared_words=shared, common_positive=common, score=score,
                              scope='主题与受益程序的历史关联；基线、配置和点集不同，不代表等价实现或收益复现。'))
    pairs.sort(key=lambda p:(-p['score'], p['rtl'], p['gem5']))
    selected, used = [], Counter()
    for pair in pairs:
        if used[pair['rtl']] >= 2 or used[pair['gem5']] >= 2:
            continue
        selected.append(pair)
        used.update([pair['rtl'], pair['gem5']])
        if len(selected) == 12:
            break
    return dict(modules=module_statistics(features), opportunity=opportunity,
                fragile=sorted(fragile, key=lambda r:(-r['count'], r['benchmark'])), cross_platform=selected)


def collect(c):
    meta = dict(c.execute('SELECT key,value FROM kb_meta'))
    raw = f.load(c)
    features = [feature_data(v) for v in raw]
    gap_fields = ('benchmark', 'date', 'dataset', 'base_score', 'ideal_score', 'gap_pct', 'comparability_status')
    gaps = [{k: r[k] for k in gap_fields} for r in h.latest_gaps(c)]
    by_run = defaultdict(list)
    for v in raw:
        for r in v['results']:
            by_run[r['target_run_id']].append(dict(feature_id=v['feature_id'], transition_id=r['transition_id'],
                status=r['comparability_status'], benchmark_deltas=r['benchmark_deltas'], granularity=r['granularity']))
    points = h.rows(c, "SELECT r.run_id,r.platform,r.config,r.group_key,r.dataset,r.commit_sha,r.date,r.title,"
        "r.subset_only,h.name,h.value,h.formula,h.coverage_weight FROM workload_history h JOIN history_runs r USING(run_id) "
        "WHERE h.level='benchmark' AND h.metric='score' AND h.status='valid' AND r.date BETWEEN ? AND ? "
        "ORDER BY r.date,r.run_id,h.name", (meta['since'], meta['as_of']))
    runs, curves = {}, defaultdict(list)
    for point in points:
        rid = point['run_id']
        runs.setdefault(rid, {k: point[k] for k in ('platform', 'config', 'group_key', 'dataset', 'commit_sha', 'date', 'title', 'subset_only')})
        runs[rid]['changes'] = by_run.get(rid, [])
        curves[point['name']].append([rid, point['value'], point['formula'], point['coverage_weight']])
    targets = {s: f.target_layers(c, s) for s in MICRO_MODULES}
    engine = ContextEngine(c)
    revival = engine.revival(limit=None, include_saturated=True)
    target_id = revival['current_context']['run_id']
    assessments = {cid: engine.assess(concept=cid, baseline_run=target_id) for cid in engine.concepts}
    for item in features:
        result = engine.assess(feature=item['feature_id'], baseline_run=target_id)
        item['context_assessment'] = result['assessment']
        item['recommended_experiment'] = result['recommended_experiment']
    near_zero = [v for v in raw if v['granularity'] in f.CLEAN and
        any(r['delta_spec06_pct'] is not None for r in v['results']) and
        all(abs(r['delta_spec06_pct']) < .05 for r in v['results'] if r['delta_spec06_pct'] is not None)]
    context_stats = dict(concepts=len(engine.concepts), observations=len(engine.observations),
        historical_near_zero_features=len(near_zero),
        near_zero_by_subsystem=dict(Counter(v['primary_subsystem'] for v in near_zero)),
        near_zero_assessments=[dict(feature_id=v['feature_id'], **compact(engine.assess(feature=v['feature_id'], baseline_run=target_id))) for v in near_zero],
        mechanism=dict(Counter(v['mechanism_status'] for v in (a['assessment'] for a in assessments.values()))),
        performance=dict(Counter(v['performance_status'] for v in (a['assessment'] for a in assessments.values()))),
        transfer=dict(Counter(v['transfer_status'] for v in (a['assessment'] for a in assessments.values()))))
    return safe_text(dict(schema_version='xs-feature-web/v1', meta={k: meta[k] for k in ('since', 'as_of', 'threshold_pct')},
        counts=dict(features=len(raw), clean=sum(v['granularity'] in f.CLEAN for v in raw),
                    runs=c.execute('SELECT COUNT(*) FROM history_runs').fetchone()[0],
                    points=c.execute('SELECT COUNT(*) FROM workload_history').fetchone()[0]),
        modules=MODULES, micro_modules=MICRO_MODULES, benchmarks=h.BENCHMARKS, specint=sorted(h.INT),
        granularity_labels=f.GRAN_LABELS, status_labels=STATUS_LABELS,
        features=features, retrieval=retrieval_index(safe_text(raw)), gaps=gaps, runs=runs, curves=dict(curves),
        context=dict(assessments=assessments, revival=revival, statistics=context_stats),
        targets=targets, insights=analyses(features, gaps, meta['since'], meta['as_of'])))


def pct(value):
    if value is None:
        return '未测'
    return '0.00%' if round(value, 2) == 0 else f'{value:+.2f}%'


def svg_document(title, body, width=1200, height=600):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img">'
            f'<title>{escape(title)}</title><rect width="100%" height="100%" fill="#fff"/>'
            '<style>text{font-family:system-ui,"Microsoft YaHei",sans-serif;fill:#1c1f2a;font-size:14px}'
            '.grid{stroke:#e1e6ef;stroke-width:1}.axis{stroke:#5b6070}</style>'
            f'<text x="30" y="30" font-size="20">{escape(title)}</text>{body}</svg>')


def report_charts(data):
    profiles = data['insights']['modules']
    maximum = max([r['count'] for r in profiles]+[1])
    body = '<text x="220" y="62">干净 Feature 数：绿色正向 / 红色负向 / 灰色持平或未测</text>'
    for i, row in enumerate(profiles):
        y = 95+i*36
        body += f'<text x="30" y="{y+8}">{escape(MODULES[row["module"]])}</text>'
        offset = 220
        for n, color in [(row['positive'], '#087c6d'), (row['negative'], '#c64f46'),
                          (row['count']-row['positive']-row['negative'], '#cbd3e0')]:
            w = n/maximum*780
            body += f'<rect x="{offset:.2f}" y="{y-8}" width="{w:.2f}" height="20" fill="{color}"/>'
            offset += w
        body += f'<text x="{offset+8:.2f}" y="{y+8}">{row["count"]}</text>'
    charts = {'module_profiles.svg': svg_document('12 大模块投入与收益分布', body, height=570)}
    opportunities = [r for r in data['insights']['opportunity'] if r['gap_pct'] is not None]
    xmax = max([r['activity'] for r in opportunities]+[1])*1.15
    ymax = max([r['gap_pct'] for r in opportunities]+[1])*1.15
    xmid = sorted([r['activity'] for r in opportunities] or [0])[len(opportunities)//2]
    ymid = 10
    xp = lambda x: 85+900*x/xmax
    yp = lambda y: 510-420*y/ymax
    body = ('<text x="85" y="64">空间大、历史活跃度低 → 优先研究；阈值：活跃度中位数 / 理想空间 10%</text>'
            f'<path d="M85 85V510H1030 M{xp(xmid):.2f} 85V510 M85 {yp(ymid):.2f}H1030" fill="none" class="grid"/>')
    for n in range(6):
        value = ymax*n/5
        body += f'<text x="30" y="{yp(value)+4:.2f}">{value:.1f}%</text>'
        tick = xmax*n/5
        body += f'<text x="{xp(tick):.2f}" y="535">{tick:.0f}</text>'
    body += '<text x="420" y="572">近半年显著正向次数（≥0.3%）</text><text x="85" y="82">剩余理想空间（%）</text>'
    labels = []
    for row in sorted(opportunities, key=lambda r:-r['gap_pct']):
        x, y = xp(row['activity']), yp(row['gap_pct'])
        width = len(row['benchmark'])*7.2+4
        label = None
        for radius in range(0, 141, 14):
            for dx, dy in ((10, -8-radius), (10, 14+radius), (-width-10, -8-radius),
                           (-width-10, 14+radius), (10+radius, -8), (-width-10-radius, -8),
                           (10+radius, 14+radius), (-width-10-radius, 14+radius)):
                lx, ly = x+dx, y+dy
                if not (87 <= lx and lx+width <= 1160 and 98 <= ly <= 507):
                    continue
                if any(lx < a+w+5 and lx+width+5 > a and abs(ly-b) < 18 for a, b, w in labels):
                    continue
                label = lx, ly, width
                break
            if label:
                break
        lx, ly, width = label or (x+10, y-8, width)
        labels.append((lx, ly, width))
        color = '#3a7ff6' if row['activity'] <= xmid and row['gap_pct'] > 10 else '#087c6d'
        body += (f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5" fill="{color}"><title>{row["benchmark"]}: '
                 f'{row["activity"]} 次 / {pct(row["gap_pct"])}</title></circle>'
                 f'<path d="M{x:.2f} {y:.2f}L{max(lx,min(x,lx+width)):.2f} {ly-4:.2f}" class="grid"/>'
                 f'<text x="{lx:.2f}" y="{ly:.2f}">{escape(row["benchmark"])}</text>')
    charts['opportunities.svg'] = svg_document('剩余理想空间 × 历史优化活跃度', body)
    body = '<text x="220" y="65">退化超过 1% 的干净 Feature 次数；一条 Feature 每个程序只计一次</text>'
    rows = data['insights']['fragile'][:12]
    maximum = max([r['count'] for r in rows]+[1])
    for i, row in enumerate(rows):
        y = 95+i*35
        body += (f'<text x="30" y="{y+7}">{row["benchmark"]}</text>'
                 f'<rect x="220" y="{y-8}" width="{750*row["count"]/maximum:.2f}" height="20" fill="#c64f46"/>'
                 f'<text x="{230+750*row["count"]/maximum:.2f}" y="{y+7}">{row["count"]}/{row["observations"]}</text>')
    charts['fragile_workloads.svg'] = svg_document('容易受牵连的程序', body, height=560)
    body = '<text x="220" y="60">最新同提交、同点集配对；分数口径下的相对空间（%）</text>'
    maximum = max([g['gap_pct'] for g in data['gaps']]+[1])
    for i, gap in enumerate(data['gaps']):
        y = 85+i*26
        v = gap['gap_pct']
        body += (f'<text x="30" y="{y+6}">{gap["benchmark"]}</text>'
                 f'<rect x="220" y="{y-7}" width="{max(0,v)/maximum*760:.2f}" height="16" fill="'
                 f'{"#3a7ff6" if v>10 else "#087c6d" if v>=3 else "#b7c2d4"}"/>'
                 f'<text x="{230+max(0,v)/maximum*760:.2f}" y="{y+6}">{pct(v)}</text>')
    charts['ideal_headroom.svg'] = svg_document('29 程序理想优化空间', body, height=890)
    candidates = data['context']['revival']['candidates']
    body = '<path d="M90 85V490H940" fill="none" class="axis"/>'
    for i in range(6):
        x, y = 90+850*i/5, 490-380*i/5
        body += f'<text x="{x}" y="515">{i/5:.1f}</text><text x="45" y="{y+5}">{i/5:.1f}</text>'
    for row in candidates:
        if row['context_drift'] is None:
            continue
        x, y = 90+850*row['context_drift'], 490-380*row['revival_score']
        color = '#c64f46' if row['revival_tier'] == 'SATURATED_WARNING' else '#3a7ff6'
        label = escape(row['feature_concept']['display_name_zh'])
        body += f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4" fill="{color}" opacity=".65"><title>{label}: {row["revival_score"]:.3f}</title></circle>'
    body += ('<text x="90" y="67">复活潜力（可用实测信号评分） · 蓝色候选 / 红色饱和提醒</text>'
             '<text x="420" y="558">敏感程序语境偏移度</text>'
             '<text x="90" y="585">点的标题含机制名；未知距离不绘制，不用零代替。候选排名详见报告。</text>')
    charts['revival_landscape.svg'] = svg_document('跨 Baseline 漂移与复活候选', body)
    return charts


def write_report(data, directory):
    assets = directory/'assets'
    assets.mkdir(parents=True, exist_ok=True)
    for name, content in report_charts(data).items():
        (assets/name).write_text(content, encoding='utf-8')
    by_id = {v['feature_id']: v for v in data['features']}
    def ref(fid):
        if not fid:
            return '无实测'
        v = by_id[fid]
        label = v['description_zh'].replace('|', '／')
        link = next(iter(v['pr_links']), v['commit_link'])
        return f'[{v["platform"]} {label}]({link})' if link else label
    counts, meta = data['counts'], data['meta']
    lines = ['# 香山性能 Feature 数据库深度分析', '',
        f'近半年分析窗口：{meta["since"]} 至 {meta["as_of"]}。收录 {counts["features"]} 条 Feature，其中干净单/小提交 {counts["clean"]} 条；'
        f'覆盖 {counts["runs"]:,} 个运行点、{counts["points"]:,} 条程序轨迹。', '',
        '## 证据口径与阅读边界', '',
        '每个平台/目标提交只计一条 Feature；跨配置分别保留，不把多个基线平均成一个 PR 收益。'
        '统计使用原数据库 primary_result 优选：干净证据优先，首选 kmhv3 / DefaultConfig。模块可多标签计数，不能相加当作独立 PR 数。', '',
        '模块画像与回归统计覆盖全部已收录干净档案；机会图的活跃次数、分层选点与程序曲线采用上述近半年窗口。'
        '总览时间轴保留更早档案，可在网页中查看实际起止日期。', '',
        '全量 SPEC、共同实测子集、历史条件待核实、换切片区间分开标注。未测指标保持未知。'
        '以下“成功率”是已测 Feature 中 ΔSPEC06>0 的占比；跨平台汇总仅作历史分布描述，不作硬件收益预测。'
        '理想空间取最新同提交、同 profile 配对；它是模型上界线索，不能直接等同可落地收益。', '',
        '## 1. 十二大微架构模块投入产出', '', '![模块画像](assets/module_profiles.svg)', '',
        '|模块|干净数 / 已测数|正向占比|平均 ΔSPEC06|最大单次收益|最大踩坑|易受牵连程序|',
        '|---|---:|---:|---:|---|---|---|']
    for row in data['insights']['modules']:
        rate = f'{100*row["positive"]/row["measured"]:.1f}%' if row['measured'] else '未测'
        best = primary(by_id[row['best']]) if row['best'] else None
        worst = primary(by_id[row['worst']]) if row['worst'] else None
        lines.append(f'|{MODULES[row["module"]]}|{row["count"]} / {row["measured"]}|{rate}|{pct(row["mean_pct"])}|'
                     f'{ref(row["best"])} {pct(best["delta_spec06_pct"]) if best else ""}|'
                     f'{ref(row["worst"])} {pct(worst["delta_spec06_pct"]) if worst else ""}|'
                     + '、'.join(f'{b}（{n}次）' for b, n in row['vulnerable'])+'|')
    lines += ['', '### 设计含义与样本限制', '']
    for row in data['insights']['modules']:
        name = MODULES[row['module']]
        if not row['measured']:
            lines += [f'- **{name}**：没有可比较的干净套件指标，不能据此判断机制已经饱和；先补配置一致的前后基线。']
            continue
        sentence = (f'- **{name}**：{row["measured"]} 条已测记录中正向 {row["positive"]} 条、负向 {row["negative"]} 条，'
                    f'平均 {pct(row["mean_pct"])}。')
        if row['measured'] < 3:
            sentence += '少于 3 条，属于低样本；单个收益案例不能推成稳定成功率。'
        elif row['negative'] > row['positive']:
            sentence += '负向记录多于正向记录，优先用回归哨兵约束新参数，再看总体均值。'
        else:
            sentence += '先对照最大收益机制的触发条件，再检查独立程序回归，避免只复制容量或开关。'
        if row['worst']:
            v = by_id[row['worst']]
            d = primary(v)['delta_spec06_pct']
            sentence += f' 最差案例 {ref(v["feature_id"])} 为 {pct(d)}，应回查该基线与证据条件。'
        lines += [sentence]
    lines += ['', '按平台、配置与子集口径拆分的均值（避免把平台差异误读成实现差异）：', '',
              '|模块|平台 / 配置|口径|Feature 数|平均 ΔSPEC06|', '|---|---|---|---:|---:|']
    for row in data['insights']['modules']:
        for cohort in row['cohorts']:
            lines.append(f'|{MODULES[row["module"]]}|{cohort["platform"]} / {cohort["config"]}|'
                         f'{"子集" if cohort["subset_only"] else "全量"}|{cohort["count"]}|{pct(cohort["mean_pct"])}|')
    lines += ['', '## 2. 剩余空间与研究机会', '', '![四象限](assets/opportunities.svg)', '',
              '横轴仅统计窗口内干净 Feature 的显著正向变化（≥0.3%），纵轴为剩余理想空间。'
              '纵向以 10% 分界，横向以程序活跃次数中位数分界。左上区域适合补机制分析和小规模定向验证；'
              '右上区域说明仍有空间，但需要避开已有机制的重复投入。历史次数并不代表团队实际投入工时。', '',
              '|程序|显著正向次数|剩余空间|', '|---|---:|---:|']
    for row in sorted(data['insights']['opportunity'], key=lambda r:-(r['gap_pct'] or 0)):
        lines.append(f'|{row["benchmark"]}|{row["activity"]}|{pct(row["gap_pct"])}|')
    opportunities = [r for r in data['insights']['opportunity'] if r['gap_pct'] is not None]
    activity_mid = sorted(r['activity'] for r in opportunities)[len(opportunities)//2] if opportunities else 0
    blue_ocean = sorted((r for r in opportunities if r['gap_pct'] > 10 and r['activity'] <= activity_mid), key=lambda r:-r['gap_pct'])
    lines += ['', f'本快照活跃度中位数为 **{activity_mid} 次**。优先补机制研究的候选是：'
              + ('；'.join(f'**{r["benchmark"]}**（空间 {pct(r["gap_pct"])}，显著正向 {r["activity"]} 次）' for r in blue_ocean) or '当前没有落在左上象限的程序')+'。', '',
              '建议先在候选程序中区分分支失误、缓存缺失、地址转换和访存依赖等限制，再用热力图选最敏感模块。'
              '对历史活跃但仍有空间的程序，应检查收益是否集中于少数切片，避免把局部成功当作全程序稳定提升。']
    lines += ['', '![理想空间全景](assets/ideal_headroom.svg)', '', '## 3. RTL 与 GEM5 同题改动', '',
              '自动匹配使用机制主题词、共同模块与 Top 6 受益程序交叉证据。以下是候选关联，'
              '同名机制也可能有不同参数、前提和实现；不能用两侧百分比直接做平台精度结论。', '',
              '|主题|RTL|GEM5|共同主题词|共同受益程序|覆盖边界|', '|---|---|---|---|---|---|']
    for pair in data['insights']['cross_platform']:
        scopes = []
        for fid in (pair['rtl'], pair['gem5']):
            v, r = by_id[fid], primary(by_id[fid])
            scopes.append(v['platform']+'：'+f.GRAN_LABELS[v['granularity']]+' / '+
                (r['config']+' / '+('子集' if r['subset_only'] else '全量')+' / '+f.STATUS_LABELS.get(r['comparability_status'], r['comparability_status']) if r else '未测'))
        lines.append(f'|{"、".join(pair["topics"])}|{ref(pair["rtl"])}|{ref(pair["gem5"])}|'
                     f'{", ".join(pair["shared_words"])}|{", ".join(pair["common_positive"]) or "无共同实测受益项"}|{"；".join(scopes)}|')
    lines += ['', '## 4. 高危耦合与脆弱程序', '', '![脆弱程序](assets/fragile_workloads.svg)', '',
              '退化阈值为严格小于 −1%。按干净 Feature 去重，一条 Feature 一个主配置；'
              '多模块变更仍可能耦合，相关性不能单独证明某个文件是根因。', '',
              '|程序|被误伤次数 / 有记录次数|主要触发模块|典型踩坑 Feature|', '|---|---:|---|---|']
    for row in data['insights']['fragile'][:12]:
        lines.append(f'|{row["benchmark"]}|{row["count"]} / {row["observations"]}|'
                     + '、'.join(f'{MODULES[s]}（{n}）' for s, n in row['modules'])+'|'
                     + '；'.join(ref(r['feature_id'])+' '+pct(r['delta_pct']) for r in row['cases'])+'|')
    lines += ['', '前三个高频回归程序为：'+ '；'.join(
        f'**{r["benchmark"]}**（{r["count"]}/{r["observations"]} 条干净记录退化超过 1%，占 '
        f'{100*r["count"]/r["observations"]:.1f}%）' for r in data['insights']['fragile'][:3] if r['observations'])+'。'
        '次数容易受历史改动覆盖面影响，应同时看分母和最差跌幅，不把低频程序自动当作安全程序。']
    lines += ['', '典型收益与回归耦合（以数据库实测值为准）：', '']
    for v in data['features']:
        if '1019' not in v['pr_numbers'] or not primary(v):
            continue
        r = primary(v)
        lines += [f'- {ref(v["feature_id"])}：{r["config"]}，ΔSPEC06 {pct(r["delta_spec06_pct"])}；'
                  + '、'.join(f'{b} {pct(r["benchmark_deltas"].get(b))}' for b in ('lbm', 'gcc'))
                  + '。这是收益与回归同时出现的实测关联；后续可检查回放与依赖链等机制，当前记录不证明具体瓶颈。']
    lines += ['', '## 5. 四档验证选点建议', '',
              '站点按原 target_layers 逻辑导出每个模块的核心高敏 Top 6、回归哨兵 Top 6、理想空间 Top 6，'
              '并提供该模块正负经典案例。高敏排序为平均绝对波动×高敏率；哨兵先看回归率，再看最差跌幅。'
              '样本不足 3 条时标记低样本；各平台/配置分组保留。前三档可重叠，不能替代 29 程序全覆盖。', '']
    for s, target in data['targets'].items():
        layers = target['layers']
        lines += [f'### {MODULES[s]}', '',
                  '核心高敏：'+('、'.join(t['benchmark'] for t in layers['core_sensitive']) or '无足够证据')+'。', '',
                  '回归哨兵：'+('、'.join(t['benchmark'] for t in layers['regression_sentinels']) or '无足够证据')+'。', '',
                  '理想空间：'+('、'.join(t['benchmark'] for t in layers['ideal_opportunities']) or '无配对数据')+'。', '',
                  '保底覆盖：'+('、'.join(t['benchmark'] for t in layers['remaining_coverage']) or '前三档已覆盖全部程序')+'。', '']
    context = data['context']
    revival, stats = context['revival'], context['statistics']
    target = revival['current_context']
    lines += ['', '## 6. 跨 Baseline 漂移、休眠复活候选与防误杀策略', '',
        f'目标基线：{target["platform"]} / {target["config"]}，日期 {target["date"]}，运行 `{target["run_id"]}`。', '',
        f'保守归并得到 {stats["concepts"]} 个机制概念、{stats["observations"]} 条不可漂移历史诊断。'
        f'全配置所有已测综合指标均满足 |ΔSPEC06| < 0.05% 的干净 Feature 有 {stats["historical_near_zero_features"]} 条；'
        '这里包含子集综合指标，缺失全量指标仍为未知，不能据此认定真正 NEUTRAL。', '',
        '历史近零收益模块分布：'+ '；'.join(f'{MODULES.get(k,k)} {n} 条' for k,n in sorted(stats['near_zero_by_subsystem'].items()))+'。', '',
        '机制状态（按 Concept 代表观测）：'+h.dumps(stats['mechanism'])+'。', '',
        '历史表现（按 Concept 代表观测）：'+h.dumps(stats['performance'])+'。', '',
        '当前可迁移性（按 Concept）：'+h.dumps(stats['transfer'])+'。', '',
        '语境距离仅对可用维度按模块权重归一化；覆盖率单独报告。不同数据集不计算分数或空间差值；'
        '缺失 TEA 与微架构计数器时，不能从标题推断机制激活。模块提交共现只提供复测线索。', '',
        '评分权重：理想空间 0.35、瓶颈迁移线索 0.25、语境偏移 0.25、机制证据 0.10、交互 0.05；'
        '未观测交互不扣分，UNKNOWN 机制保持中性。同基线、FRESH 且无局部效果才降权。'
        '漂移、未知机制、历史近零和子集证据一律禁止自动剪枝。', '',
        '![复活候选全景](assets/revival_landscape.svg)', '',
        '|Top 复活候选|历史表现 / 可迁移性|偏移 / 覆盖|评分|触发原因|动态首轮复测（角色）|',
        '|---|---|---|---:|---|---|']
    for row in [v for v in revival['candidates'] if v['revival_tier'] != 'SATURATED_WARNING'][:12]:
        drift = f'{row["context_drift"]:.2f}' if row['context_drift'] is not None else '未知'
        workloads = '、'.join(v['workload']+' ('+v['role']+')' for v in row['recommended_experiment']['workloads'])
        lines += [f'|{ref(row["feature_id"])}|{row["performance_status"]} / {row["transfer_status"]}|'
                  f'{drift} / {row["context_coverage"]:.0%}|{row["revival_score"]:.3f}|'
                  + '；'.join(row['trigger_reasons'])+'|'+workloads+'|']
    lines += ['', '### 历史近零候选的复活排序', '',
              '|Feature|三态（机制 / 历史表现 / 迁移）|复活分|允许剪枝|', '|---|---|---:|---|']
    for row in sorted(stats['near_zero_assessments'], key=lambda r: -r['revival_score']):
        lines += [f'|{ref(row["feature_id"])}|{row["mechanism_status"]} / {row["performance_status"]} / '
                  f'{row["transfer_status"]}|{row["revival_score"]:.3f}|{row["allow_prune"]}|']
    warnings = [v for v in revival['candidates'] if v['revival_tier'] == 'SATURATED_WARNING']
    lines += ['', f'### 饱和提醒（{len(warnings)} 个）', '',
              '仅在同平台、同数据集的敏感程序空间明显收缩且历史为正收益时提示；跨数据集不猜测饱和。', '']
    for row in warnings[:10]:
        lines += [f'- {ref(row["feature_id"])}：'+ '、'.join(f'{b} {pct(d)}' for b,d in row['headroom_changes'].items())]
    if not warnings:
        lines += ['当前没有满足可比空间收缩证据的饱和候选。']
    lines += ['', '首轮角色：2 个历史高敏、2 个空间机会、1 个真实负收益哨兵、1 个低覆盖探索程序；'
              '去重后最多 6 个。缺少角色证据明确标注，不能虚构负收益哨兵。', '',
              '若快筛接近 0%，必须先检查触发机会与局部计数器，禁止直接判机制无效。'
              '预期计数器模板需要接入真实 metric，再交给 diagnostics.prediction_checks；'
              '扩展全量 29 程序、重复运行并确认成本后才可晋级。', '']
    (directory/'feature_db_deep_report.md').write_text('\n'.join(lines), encoding='utf-8')


def export_site(db, out, report=True):
    out = Path(out)
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        data = collect(c)
    (out/'data').mkdir(parents=True, exist_ok=True)
    for name in ('index.html', 'style.css', 'app.js'):
        shutil.copyfile(Path(__file__).with_name('web_assets')/name, out/name)
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    (out/'data/feature_db_data.json').write_text(payload, encoding='utf-8')
    (out/'data/feature_db_data.js').write_text('window.__XS_FEATURE_DB__ = '+payload+';\n', encoding='utf-8')
    if report:
        write_report(data, out/'report')
    else:
        index = out/'index.html'
        index.write_text(index.read_text(encoding='utf-8').replace('<a class="report-link" href="report/feature_db_deep_report.md" download>下载深度报告</a>', ''), encoding='utf-8')
    return dict(status='ok', **data['counts'], report=report)


class ReadOnlyHandler(SimpleHTTPRequestHandler):
    def do_POST(self):
        self.send_error(405, 'Read only')

    do_PUT = do_DELETE = do_PATCH = do_POST


def preview_server(directory, host='127.0.0.1', port=0):
    return ThreadingHTTPServer((host, port), partial(ReadOnlyHandler, directory=str(Path(directory).resolve())))


def serve(directory, host='127.0.0.1', port=0):
    with preview_server(directory, host, port) as server:
        print(f'预览服务：http://{host}:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
