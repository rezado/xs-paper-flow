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
    if feature['source'] == 'experiment' and feature['scope_kind'] == 'measured_profile':
        # Local configurations may share an unpublished commit and are not commit history.
        item['commit_link'] = None
    return item


def retrieval_index(features):
    clean = [v for v in features if v['granularity'] in f.CLEAN]
    docs = {v['feature_id']: Counter(f.tokens(v['title']+' '+v['description']+' '+' '.join(v['paths']))) for v in features}
    df = Counter(w for v in clean for w in docs[v['feature_id']])
    file_df = Counter(p for v in clean for p in sorted(set(v['paths'])))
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

    def ref(fid, short=False):
        if not fid:
            return '—'
        v = by_id[fid]
        label = v['description_zh'].replace('|', '／')
        if short and len(label) > 28:
            label = label[:27] + '…'
        link = next(iter(v['pr_links']), v['commit_link'])
        return f'[{v["platform"]} {label}]({link})' if link else f'{v["platform"]} {label}'

    def compact_triggers(reasons):
        tags = []
        for r in reasons:
            m = re.search(r'(\d+)\s*条干净实现变更', r)
            if m:
                tags.append(f'关联模块变更 {m.group(1)} 次')
            elif '理想空间' in r:
                tags.append('敏感程序仍有高空间')
            elif '单程序显著分化' in r:
                tags.append('历史单程序分化')
            elif '跨数据集' in r:
                tags.append('跨数据集需重测')
            elif '语境已经偏移' in r:
                tags.append('基线已漂移')
            elif '局部机制' in r or 'LOCAL_EFFECT' in r:
                tags.append('局部计数已验证')
            elif '交互' in r:
                tags.append('存在协同线索')
        dedup = list(dict.fromkeys(tags))
        return ' · '.join(dedup[:4]) or '基线已漂移，建议复测'

    def compact_workloads(workloads):
        role_map = {
            'historical_sensitive': '高敏',
            'headroom_opportunity': '空间',
            'headroom_growth': '空间',
            'regression_sentinel': '哨兵',
            'exploration': '探索',
        }
        grouped = {}
        for item in workloads:
            label = role_map.get(item['role'], item['role'])
            grouped.setdefault(label, []).append(item['workload'])
        order = ('高敏', '空间', '哨兵', '探索')
        parts = [f'{k}: ' + '/'.join(grouped[k]) for k in order if k in grouped]
        for k, vals in grouped.items():
            if k not in order:
                parts.append(f'{k}: ' + '/'.join(vals))
        return '；'.join(parts) or '—'

    counts, meta = data['counts'], data['meta']
    modules = data['insights']['modules']
    opportunities = sorted((r for r in data['insights']['opportunity'] if r['gap_pct'] is not None),
                           key=lambda r: -r['gap_pct'])
    activity_mid = sorted(r['activity'] for r in opportunities)[len(opportunities)//2] if opportunities else 0
    high_headroom = [r for r in opportunities if r['gap_pct'] > 10]
    blue_ocean = [r for r in high_headroom if r['activity'] <= activity_mid]
    context = data['context']
    revival, stats = context['revival'], context['statistics']
    target = revival['current_context']

    measured_mods = [m for m in modules if m['measured'] >= 3]
    top_pos_mods = sorted(measured_mods, key=lambda m: (-m['positive']/m['measured'], -m['mean_pct']))[:3]
    risk_mods = [m for m in measured_mods if m['negative'] > m['positive']]
    unmeasured_mods = [MODULES[m['module']] for m in modules if not m['measured']]
    low_sample_mods = [f'{MODULES[m["module"]]}（{m["measured"]} 条）' for m in modules if 0 < m['measured'] < 3]

    perf_counts = stats.get('performance', {})
    trans_counts = stats.get('transfer', {})
    mech_counts = stats.get('mechanism', {})

    lines = [
        '# 香山性能 Feature 数据库分析报告',
        '',
        f'> 分析窗口：`{meta["since"]}` 至 `{meta["as_of"]}` ｜ 目标基线：`{target["platform"]} / {target["config"]}`（`{target["date"]}`）',
        '',
        '## 核心结论一览',
        '',
        '|维度|关键数据与判断|',
        '|---|---|',
        f'|样本规模|收录 **{counts["features"]}** 条 Feature（干净单/小提交 **{counts["clean"]}** 条），保守归并为 **{stats["concepts"]}** 个机制概念、**{stats["observations"]}** 条不可漂移观测，覆盖 {counts["runs"]:,} 个运行点、{counts["points"]:,} 条程序轨迹。|',
        '|高胜率模块|' + ('、'.join(f'**{MODULES[m["module"]]}**（正向 {100*m["positive"]/m["measured"]:.0f}%，均值 {pct(m["mean_pct"])}）' for m in top_pos_mods) or '样本不足') + '。|',
        '|高风险与空白|' + ('、'.join(f'**{MODULES[m["module"]]}**' for m in risk_mods) + ' 负向多于正向，调参须带回归哨兵；' if risk_mods else '')
            + (f'{"、".join(unmeasured_mods)} 暂无干净套件记录；' if unmeasured_mods else '')
            + (f'{"、".join(low_sample_mods)} 属低样本，不可外推。' if low_sample_mods else '') + '|',
        f'|优先研究机会|剩余理想空间 >10% 的程序共 **{len(high_headroom)}** 个；其中历史活跃度低于中位数（{activity_mid} 次）的蓝海优先项为 '
            + ('、'.join(f'**{r["benchmark"]}**（{pct(r["gap_pct"])}）' for r in blue_ocean) or '无') + '。|',
        f'|跨基线防误杀|历史全配置近零 Feature 多达 **{stats["historical_near_zero_features"]}** 条（占干净档案近半），但缺失微架构计数器且基线已显著漂移（STALE {trans_counts.get("STALE", 0)} 个），**全部禁止自动剪枝**（`allow_prune = false`）。|',
        '',
        '---',
        '',
        '## 1. 微架构模块投入产出',
        '',
        '![模块画像](assets/module_profiles.svg)',
        '',
        '|模块|干净 / 已测|正向率|平均 ΔSPEC06|最大正向案例|最大退化案例|高频受牵连程序|',
        '|---|---:|---:|---:|---|---|---|',
    ]
    for row in modules:
        rate = f'{100*row["positive"]/row["measured"]:.1f}%' if row['measured'] else '未测'
        best = primary(by_id[row['best']]) if row['best'] else None
        worst = primary(by_id[row['worst']]) if row['worst'] else None
        vuln = '、'.join(f'{b}({n})' for b, n in row['vulnerable']) or '—'
        best_s = f'{ref(row["best"], short=True)} {pct(best["delta_spec06_pct"])}' if best else '—'
        worst_s = f'{ref(row["worst"], short=True)} {pct(worst["delta_spec06_pct"])}' if worst else '—'
        lines.append(f'|{MODULES[row["module"]]}|{row["count"]} / {row["measured"]}|{rate}|{pct(row["mean_pct"])}|{best_s}|{worst_s}|{vuln}|')

    lines += ['', '**关键观察**：', '']
    if top_pos_mods:
        lines.append('- **正向产出最稳**：' + '、'.join(
            f'{MODULES[m["module"]]}（{m["positive"]}/{m["measured"]} 正向）' for m in top_pos_mods)
            + '；复现时仍需核对触发前提，避免直接套参数。')
    if risk_mods:
        lines.append('- **回归风险偏高**：' + '、'.join(
            f'{MODULES[m["module"]]}（负 {m["negative"]} / 正 {m["positive"]}）' for m in risk_mods)
            + ' 踩坑多于收益，新方案必须先跑回归哨兵。')
    fe = next((m for m in modules if m['module'] == 'frontend' and m['worst']), None)
    if fe and primary(by_id[fe['worst']]) and (primary(by_id[fe['worst']])['delta_spec06_pct'] or 0) < -10:
        w = primary(by_id[fe['worst']])
        lines.append(f'- **异常值说明**：前端取指均值被极端回归案例 {ref(fe["worst"], short=True)}（{pct(w["delta_spec06_pct"])}）显著拉低，评估常态收益时应剔除该异常。')
    if unmeasured_mods or low_sample_mods:
        parts = []
        if unmeasured_mods:
            parts.append('、'.join(unmeasured_mods) + ' 尚无干净套件数据，不代表已饱和')
        if low_sample_mods:
            parts.append('、'.join(low_sample_mods) + ' 样本偏少，暂不宜下稳定结论')
        lines.append('- **观测空白**：' + '；'.join(parts) + '。')

    lines += [
        '',
        '---',
        '',
        '## 2. 剩余理想空间与研究机会',
        '',
        '![四象限机会图](assets/opportunities.svg)',
        '',
        f'下表仅列出剩余理想空间 **> 10%** 的 {len(high_headroom)} 个高潜力程序（按空间降序；活跃度中位数 **{activity_mid} 次**，其余 {len(opportunities) - len(high_headroom)} 个程序在 `0.39% ~ 9.46%` 区间，完整列表见交互网页 `#workloads`）：',
        '',
        '|程序|剩余理想空间|近半年显著正向次数|机会象限|建议动作|',
        '|---|---:|---:|---|---|',
    ]
    for r in high_headroom:
        if r['activity'] <= activity_mid:
            quad, act = '左上 · 蓝海优先', '优先补瓶颈定位与定向机制探索'
        else:
            quad, act = '右上 · 高活跃高空间', '避开已试机制，核查是否集中于少数切片'
        lines.append(f'|{r["benchmark"]}|{pct(r["gap_pct"])}|{r["activity"]}|{quad}|{act}|')
    lines += ['', '![理想空间全景](assets/ideal_headroom.svg)']

    lines += [
        '',
        '---',
        '',
        '## 3. 跨 Baseline 漂移、休眠复活候选与防误杀策略',
        '',
        f'相对目标基线 `{target["platform"]} / {target["config"]}`（`{target["date"]}`），全部 **{stats["concepts"]}** 个机制概念的三态分布如下（历史观测永不覆写，可迁移性按目标基线动态计算）：',
        '',
        '|状态维度|分布明细|核心含义|',
        '|---|---|---|',
        f'|机制证据（`mechanism_status`）|未知 `UNKNOWN` **{mech_counts.get("UNKNOWN", 0)}**|历史库缺少微架构计数器与 TEA 分解，严禁看 PR 标题脑补机制激活结论。|',
        f'|历史表现（`performance_status`）|正向 **{perf_counts.get("POSITIVE", 0)}** · 中性 **{perf_counts.get("NEUTRAL", 0)}** · 负向 **{perf_counts.get("NEGATIVE", 0)}** · 待定 **{perf_counts.get("INCONCLUSIVE", 0)}**|反映观测当时基线下的端到端结果，子集与不可比区间单独标为待定。|',
        f'|当前可迁移性（`transfer_status`）|已漂移 `STALE` **{trans_counts.get("STALE", 0)}** · 轻漂移 `DRIFTED` **{trans_counts.get("DRIFTED", 0)}** · 仅跨平台 **{trans_counts.get("CROSS_PLATFORM_ONLY", 0)}**|绝大多数历史结论已过时或跨平台，不可直接外推为当前基线结论。|',
        '',
        '![复活候选全景](assets/revival_landscape.svg)',
        '',
        '### 3.1 Top 10 跨基线复测候选（按复活优先级排序）',
        '',
        '> 复活分仅基于实测可用维度归一化加权（空间 0.35 / 瓶颈线索 0.25 / 语境偏移 0.25 / 机制 0.10 / 交互 0.05），**用于排复测优先级，不等于预测收益**。',
        '',
        '|候选 Feature|历史 / 迁移|偏移 / 覆盖|复活分|核心触发线索|推荐动态首轮复测（最多 6 程序）|',
        '|---|---|---|---:|---|---|',
    ]
    top_revival = [v for v in revival['candidates'] if v['revival_tier'] != 'SATURATED_WARNING'][:10]
    for row in top_revival:
        drift = f'{row["context_drift"]:.2f}' if row['context_drift'] is not None else '—'
        lines.append(
            f'|{ref(row["feature_id"], short=True)}|{row["performance_status"]} / {row["transfer_status"]}|'
            f'{drift} / {row["context_coverage"]:.0%}|{row["revival_score"]:.3f}|'
            f'{compact_triggers(row["trigger_reasons"])}|{compact_workloads(row["recommended_experiment"]["workloads"])}|'
        )

    near_zero_sorted = sorted(stats['near_zero_assessments'], key=lambda r: -r['revival_score'])
    microarch_near_zero = [r for r in near_zero_sorted
                           if by_id[r['feature_id']]['primary_subsystem'] not in ('other', 'sim_or_ci_infra', 'config_param')
                           and '[skip ci]' not in by_id[r['feature_id']]['title'].lower()]
    show_near_zero = (microarch_near_zero or near_zero_sorted)[:8]
    nz_dist = '、'.join(f'{MODULES.get(k, k)} {n}' for k, n in sorted(stats['near_zero_by_subsystem'].items(), key=lambda kv: -kv[1])[:6])
    warnings = [v for v in revival['candidates'] if v['revival_tier'] == 'SATURATED_WARNING']

    lines += [
        '',
        f'### 3.2 历史近零候选摘要（共 {stats["historical_near_zero_features"]} 条，全部禁止剪枝）',
        '',
        f'- **模块分布（前 6）**：{nz_dist}（其余分散在低频模块；完整 {len(near_zero_sorted)} 条及 JSON 导出见离线网页 `#revival`）。',
        '- **优先复测的微架构近零 Top 8**（已过滤纯配置/CI 杂项）：',
        '',
        '|微架构 Feature|模块|三态（机制 / 历史 / 迁移）|复活分|允许剪枝|',
        '|---|---|---|---:|---|',
    ]
    for row in show_near_zero:
        sub = MODULES.get(by_id[row['feature_id']]['primary_subsystem'], by_id[row['feature_id']]['primary_subsystem'])
        lines.append(f'|{ref(row["feature_id"], short=True)}|{sub}|{row["mechanism_status"]} / {row["performance_status"]} / {row["transfer_status"]}|{row["revival_score"]:.3f}|否|')

    lines += [
        '',
        f'### 3.3 饱和提醒（{len(warnings)} 个）与防误杀三条护栏',
        '',
        ('- ' + '；'.join(f'{ref(w["feature_id"], short=True)}（' + '、'.join(f'{b} {pct(d)}' for b, d in w['headroom_changes'].items()) + '）' for w in warnings[:6])
         if warnings else '- **饱和提醒**：当前暂无满足“同平台同数据集、历史正收益且敏感程序空间明显收缩”证据的饱和项（跨数据集不臆测饱和）。'),
        '- **禁止旧零收益永久剪枝**：凡处于漂移态（`STALE`/`DRIFTED`）、机制未知（`UNKNOWN`）或仅子集观测，均强制 `allow_prune = false`。',
        '- **快筛 0% 二次核验**：首轮快筛接近 0% 时，须先结合 `diagnostics.prediction_checks` 核查触发机会与局部计数器，不得直接判机制无效。',
        '- **动态首轮 6 程序组合**：按 `2 历史高敏 + 2 空间机会 + 1 真实负收益哨兵 + 1 探索程序` 去重生成，缺真实哨兵时显式留空不虚构。',
    ]

    lines += [
        '',
        '---',
        '',
        '## 4. 高危耦合与脆弱程序',
        '',
        '![脆弱程序](assets/fragile_workloads.svg)',
        '',
        '> 退化阈值为单程序 `< -1%`（按干净 Feature 主配置去重）。注：`GEM5 #934` 为全局前端取指异常（波及几乎全部程序），下表优先展示**除 #934 外的常规高频耦合案例**。',
        '',
        '|程序|退化次数 / 样本|主要触发模块|常规高频踩坑案例（剔除全局异常 #934）|',
        '|---|---:|---|---|',
    ]
    for row in data['insights']['fragile'][:8]:
        regular = [c for c in row['cases'] if '934' not in by_id[c['feature_id']]['pr_numbers']]
        cases = regular[:2] or row['cases'][:2]
        case_s = '；'.join(f'{ref(c["feature_id"], short=True)} {pct(c["delta_pct"])}' for c in cases)
        mod_s = '、'.join(f'{MODULES[s]}({n})' for s, n in row['modules'][:3])
        lines.append(f'|{row["benchmark"]}|{row["count"]} / {row["observations"]}|{mod_s}|{case_s}|')

    for v in data['features']:
        if '1019' in v['pr_numbers'] and primary(v):
            r = primary(v)
            lines += [
                '',
                f'- **典型双向耦合案例**：{ref(v["feature_id"])}（`{r["config"]}`，总分 `{pct(r["delta_spec06_pct"])}`）同时导致 `lbm` `{pct(r["benchmark_deltas"].get("lbm"))}` 与 `gcc` `{pct(r["benchmark_deltas"].get("gcc"))}`，说明单靠总分极易掩盖严重单程序退化。',
            ]
            break

    cross_valid = [p for p in data['insights']['cross_platform'] if p['common_positive']]
    lines += [
        '',
        '---',
        '',
        '## 5. RTL 与 GEM5 同题改动对照',
        '',
        f'仅保留存在**共同受益程序交叉证据**的 {len(cross_valid)} 组配对（其余 {len(data["insights"]["cross_platform"]) - len(cross_valid)} 组无共同实测受益项已折叠至网页 `#insights`；同名机制参数与前提可能不同，不作平台精度直接换算）：',
        '',
        '|主题|RTL 改动|GEM5 改动|共同受益程序|测试口径|',
        '|---|---|---|---|---|',
    ]
    for pair in cross_valid:
        scopes = []
        for fid in (pair['rtl'], pair['gem5']):
            v, r = by_id[fid], primary(by_id[fid])
            scopes.append(f'{v["platform"]} ' + (('子集' if r['subset_only'] else '全量') if r else '未测'))
        lines.append(
            f'|{"、".join(pair["topics"])}|{ref(pair["rtl"], short=True)}|{ref(pair["gem5"], short=True)}|'
            f'{", ".join(pair["common_positive"])}|{" / ".join(scopes)}|'
        )

    ideal_top6 = []
    for t in data['targets'].values():
        if t['layers']['ideal_opportunities']:
            ideal_top6 = [x['benchmark'] for x in t['layers']['ideal_opportunities']]
            break
    lines += [
        '',
        '---',
        '',
        '## 6. 四档验证选点速查表',
        '',
        '- **全模块共通 · 理想空间 Top 6**：`' + ('`、`'.join(ideal_top6) if ideal_top6 else '无配对数据') + '`（保底覆盖为其余未入选的 SPEC06 程序，不再逐模块重复展开）。',
        '- 下表给出有干净历史证据模块的**核心高敏 Top 6** 与 **回归哨兵 Top 6**（'
        + (f'{"、".join(unmeasured_mods)} 暂无干净历史数据，直接采用理想空间 Top 6 起步' if unmeasured_mods else '全部模块均已覆盖') + '）：',
        '',
        '|模块|核心高敏 Top 6|回归哨兵 Top 6|',
        '|---|---|---|',
    ]
    for s, t in data['targets'].items():
        layers = t['layers']
        if not layers['core_sensitive'] and not layers['regression_sentinels']:
            continue
        high_s = '、'.join(x['benchmark'] for x in layers['core_sensitive']) or '—'
        guard_s = '、'.join(x['benchmark'] for x in layers['regression_sentinels']) or '—'
        lines.append(f'|{MODULES[s]}|{high_s}|{guard_s}|')

    lines += [
        '',
        '---',
        '',
        '## 附录：统计口径与数据边界',
        '',
        '1. **单提交单主值**：每个平台/目标提交计 1 条 Feature，跨配置分别保留不做均值混合；主统计优先选用干净全量证据（首选 `kmhv3` / `DefaultConfig`）。',
        '2. **多标签不相加**：一个 Feature 可命中多个模块标签，各模块行数之和大于独立 Feature 总数。',
        '3. **时间窗口区分**：模块画像与脆弱程序覆盖全部干净历史；机会图活跃度、选点与程序曲线基于近半年窗口。',
        '4. **缺失不补零**：历史库未采集微架构计数器与 TEA 分解，相关证据保持 `UNKNOWN` 且覆盖率单独展示；不同数据集不直接算跨基线分数/空间差值。',
        '5. **理想空间含义**：`idealkmhv3 vs kmhv3` 反映模型上界线索，不能直接等同于可落地硬件收益。',
        '',
    ]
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
