"""Practical Feature catalog and explainable, offline historical retrieval."""

from collections import Counter, defaultdict
import json
import math
from pathlib import Path, PurePosixPath
import re
import subprocess

from . import history_kb as h

CLEAN = ('clean_single', 'clean_small')
ORDER = {'clean_single': 0, 'clean_small': 1, 'mixed_interval': 2, 'revert_or_infra': 3}
GRAN_LABELS = {'clean_single':'干净单提交','clean_small':'干净小范围',
               'mixed_interval':'多提交背景','revert_or_infra':'回滚或基础设施'}
STATUS_LABELS = {'archive_conditions_unknown':'历史条件未完整核实','historical_provisional':'历史条件待核实',
                 'same_profile_history':'同点集历史','subset_only':'仅共同实测子集',
                 'no_comparable_metrics':'缺少可比指标','dataset_change':'点集发生变化'}
SCHEMA = """
CREATE TABLE feature_catalog (
 feature_id TEXT PRIMARY KEY, platform TEXT NOT NULL, target_commit TEXT,
 date TEXT, title TEXT, description TEXT, granularity TEXT, primary_subsystem TEXT,
 subsystems_json TEXT, paths_json TEXT, source TEXT, scope_kind TEXT, subset_only INTEGER,
 feature_keys_json TEXT, results_json TEXT, analysis_json TEXT);
CREATE UNIQUE INDEX catalog_commit ON feature_catalog(platform,target_commit) WHERE source='history';
CREATE INDEX catalog_filter ON feature_catalog(granularity,platform,primary_subsystem,date);
CREATE TABLE feature_evidence (
 feature_id TEXT REFERENCES feature_catalog, transition_id TEXT REFERENCES feature_transitions,
 granularity TEXT, PRIMARY KEY(feature_id,transition_id));
CREATE INDEX evidence_transition ON feature_evidence(transition_id);
"""

# Tokens use word boundaries: "prefetch" never matches "fetch". Related
# concepts expand at low weight; explicit query words always carry more weight.
CONCEPTS = (
    ('bpu', 'vbtb mbtb btb ftb tage bpu branchpredictor branch prediction 分支预测 分支 预测器'),
    ('l2_cache_prefetch', 'pf pfq prefetch prefetcher bop sms stream stride cdp 预取 预取队列'),
    ('cache_core', 'cache dcache l1d l2 l3 llc rrip drrip lru hawkeye replacement 替换 缓存'),
    ('lsu', 'lsq sbuffer vsq load store lsu 访存 存储队列 加载 存储'),
    ('tlb_ptw', 'tlb ptw mmu l2tlb pagetable 页表 遍历 地址转换'),
    ('issue_scheduler', 'iq rob crob issue scheduler wakeup 发射 调度 唤醒'),
    ('decode_rename_dispatch', 'dispatch rename decode 译码 重命名 派遣 后端'),
    ('frontend', 'fetch redirect ibuffer ftq frontend 前端 取指 重定向'),
    ('exec_units', 'fdiv fp fpu vector vl frm rvv 浮点 向量'),
)
SUBSYSTEM_NAMES = {
    'bpu': 'BPU 与分支预测', 'frontend': '前端取指与译码',
    'decode_rename_dispatch': '前端取指与译码', 'issue_scheduler': '发射调度与执行单元',
    'exec_units': '发射调度与执行单元', 'lsu': 'LSU 与访存队列',
    'l1_cache_prefetch': 'L1-L2 缓存与预取', 'l2_cache_prefetch': 'L1-L2 缓存与预取',
    'cache_core': 'L1-L2 缓存与预取', 'l3_cache': 'L3 缓存与内存',
    'memory_system': 'L3 缓存与内存', 'tlb_ptw': 'TLB 与页表遍历',
    'config_param': '综合参数对齐', 'sim_or_ci_infra': '基础设施', 'other': '其他改动',
}


def tokens(text):
    # Split CamelCase (VictimBtb, BaseO3CPU) as well as C++/Scala paths.
    text = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', text)
    words = re.findall(r'[a-z]+[a-z0-9]*|[0-9]+|[\u4e00-\u9fff]+', text.lower())
    singular = {'caches':'cache','queues':'queue','entries':'entry','loads':'load','stores':'store',
                'banks':'bank','counters':'counter','policies':'policy'}
    return [singular.get(w,w) for w in words]


def normalize_path(path):
    return str(path).replace('\\', '/').removeprefix('./')


def is_core_path(path):
    p = path.lower()
    return ((p.startswith(('src/', 'configs/', 'coupledl2/', 'huancun/')) or p in ('coupledl2', 'huancun'))
            and not any(part in p for part in ('/test/', '/tests/', '/docs/', '/difftest', '/sim/', '/dev/'))
            and p not in ('configs/common/options.py','configs/common/simulation.py')
            and PurePosixPath(p).name != 'sconscript')


def classify(paths, title):
    """Namespace-first labels, with title semantics for configuration-only edits."""
    title_tokens = set(tokens(title))
    labels, counts = set(), Counter()
    title_rules = {
        'bpu': {'bpu','btb','vbtb','mbtb','tage','ftb','branchpredictor','ittage','microtage','pairtage','commonhr'},
        'frontend': {'frontend','fetch','redirect','icache','ifu','ibuffer','ftq','predecode','predeocde'},
        'decode_rename_dispatch': {'decode','rename','dispatch','busytable','frm'},
        'issue_scheduler': {'issue','iq','rob','crob','scheduler','wakeup'},
        'lsu': {'lsu','lsq','sbuffer','vsq','load','store','loadqueue','storequeue','replay'},
        'l2_cache_prefetch': {'l2','prefetch','prefetcher','pf','pfq','stream','stride','bop','sms','cdp','hawkeye','rrip','drrip'},
        'l3_cache': {'l3','llc','openllc','huancun'},
        'tlb_ptw': {'tlb','ptw','mmu','l2tlb','pagetable','walker'},
        'exec_units': {'exu','fpu','fp','fdiv','vector','vl','rvv','vfmac','vcvt','alu','divide'},
        'cache_core': {'cache','mshr','replacement','replacer','lru','dcache'},
        'memory_system': {'dram','noc'},
    }
    for subsystem, words in title_rules.items():
        if title_tokens & words:
            labels.add(subsystem)
            counts[subsystem] += 4
    for path in paths:
        p = normalize_path(path).lower()
        if not is_core_path(p):
            continue
        if '/cache/prefetch/' in p:
            hits = {'l2_cache_prefetch'}
        elif p.startswith('src/mem/cache/'):
            hits = {'cache_core'}
        elif '/bpu/' in p or p.startswith('src/cpu/pred/'):
            hits = {'bpu'}
        elif p.startswith('configs/') or PurePosixPath(p).name in ('baseo3cpu.py', 'parameters.scala'):
            hits = {'config_param'}
        else:
            pt = set(tokens(path))
            hits = {s for s, words in title_rules.items() if pt & words}
            if 'coupledl2' in p:
                hits.add('l2_cache_prefetch')
            if 'huancun' in p or 'openllc' in p:
                hits.add('l3_cache')
        labels.update(hits)
        counts.update(hits)
    if not any(is_core_path(p) for p in paths):
        # Documentation discussing BPU is still documentation, not a BPU feature.
        labels = {'sim_or_ci_infra'} if paths else labels
    if not labels:
        labels = {'other'}
    # Generic cache/config labels are useful navigation but not extra core
    # subsystems when a more specific cache level or policy is established.
    if labels & {'l2_cache_prefetch','l3_cache'}:
        labels.discard('cache_core')
    source_paths = [p.lower() for p in paths if is_core_path(p) and not p.lower().startswith('configs/')]
    if source_paths and all('/cache/prefetch/' in p for p in source_paths):
        labels.discard('frontend')
        counts['l2_cache_prefetch'] += max(counts.values(),default=0)+1
    core = labels - {'config_param','sim_or_ci_infra','other'}
    primary = max(core or labels, key=lambda s: (counts[s], s))
    kind = ('revert' if re.search(r'\brevert', title, re.I) else
            'bugfix' if 'fix' in title.lower() else
            'policy_tuning' if title.lower().startswith('perf') else
            'timing' if 'timing' in title.lower() else
            'mechanism_impl' if title.lower().startswith('feat') else
            'config_tuning' if labels == {'config_param'} else 'mixed')
    return primary, sorted(labels), kind


def granularity(transition, paths=None, subsystems=None):
    paths = paths if paths is not None else json.loads(transition['paths_json'])
    subsystems = subsystems if subsystems is not None else classify(paths, transition['title'])[1]
    titles = ' '.join(m.get('title',m.get('subject','')) for m in json.loads(transition.get('commits_json', '[]')))
    text = transition['title'] + ' ' + titles
    if (re.search(r'\brevert\b|checkpoint|dataset|换切片', text, re.I) or
            transition['comparability_status'] == 'dataset_change' or
            (paths and not any(is_core_path(p) for p in paths))):
        return 'revert_or_infra'
    count = transition['commit_count']
    if count == 1:
        return 'clean_single'
    core = set(subsystems) - {'config_param','sim_or_ci_infra','other'}
    if count in (2, 3) and len(core) <= 2:
        return 'clean_small'
    return 'mixed_interval'


def human_title(title, subsystem):
    """A conservative Chinese description, retaining PR identity and mechanism words."""
    if re.search('[\u4e00-\u9fff]',title):
        return title
    words = set(tokens(title))
    module = SUBSYSTEM_NAMES.get(subsystem,'微架构')
    action = next((cn for key,cn in [('fix','修正'),('enable','启用'),('disable','关闭'),
        ('enlarge','扩容'),('increase','增大'),('reduce','缩短'),('add','增加'),('implement','实现'),
        ('align','对齐'),('optimize','调整'),('tune','调整'),('remove','移除'),('support','支持')]
        if key in words),'调整')
    subject = next((cn for keys,cn in [({'victim','vbtb'},'BTB 牺牲缓存'),
        ({'pfq'},'L2 预取队列容量'),({'stream'},'流式预取器'),({'sbuffer'},'存储缓冲与加载顺序'),
        ({'vsq'},'访存队列'),({'rrip','drrip','hawkeye','lru'},'缓存替换策略'),
        ({'fdiv'},'浮点除法时序'),({'rob','crob'},'重排序队列'),({'iq'},'发射队列'),
        ({'ptw','pagetable'},'页表遍历'),({'tlb'},'地址转换缓存'),({'tage'},'TAGE 分支预测'),
        ({'mbtb'},'主分支目标预测'),({'l3','llc'},'L3 缓存'),({'l2'},'L2 缓存'),
        ({'prefetch','prefetcher'},'预取策略'),({'decode','rename'},'译码与重命名'),
        ({'fetch','redirect'},'取指与重定向')] if keys & words), module)
    values = re.findall(r'\b\d+(?:MB|KB)?\b',re.sub(r'\(#\d+\)','',title),flags=re.I)
    pr = re.search(r'#\d+',title)
    return action+subject+('（参数 '+', '.join(values)+'）' if values else '')+(' '+pr.group() if pr else '')


def _quality(result):
    return (ORDER[result['granularity']], result['delta_spec06_pct'] is None,
            result['subset_only'], -len(result['benchmark_deltas']),
            result['comparability_status'] == 'archive_conditions_unknown',
            result['commit_count'] or 100000, result['transition_id'])


def preferred(feature):
    """One representative per configuration, never average different baselines."""
    groups = defaultdict(list)
    for result in feature['results']:
        key = result['config'] + (':' + result['variant'] if result.get('variant') else '')
        groups[key].append(result)
    return [min(rs, key=_quality) for _, rs in sorted(groups.items(), key=lambda item:
            (item[0] not in ('kmhv3','DefaultConfig'), item[0]))]


def primary_result(feature):
    results = preferred(feature)
    clean = [r for r in results if r['granularity'] in CLEAN]
    return next((r for r in clean if r['config'] in ('kmhv3','DefaultConfig')), None) or next(iter(clean or results), None)


def _result(t, workloads, dataset):
    vector = {r['name']: r['delta_pct'] for r in workloads
              if r['level']=='benchmark' and r['metric']=='score' and r['name'] in h.BENCHMARKS}
    # A paper experiment has explicit common-point workload comparisons, not a
    # full benchmark score. Preserve that distinction when making its vector.
    if t['comparability_status'] == 'subset_only':
        for r in workloads:
            if r['benchmark'] in h.BENCHMARKS:
                vector[r['benchmark']] = r['delta_pct']
    return dict(transition_id=t['transition_id'], config=t['config'], base_commit=t['base_commit'],
        base_run_id=t['base_run_id'], target_run_id=t['target_run_id'], commit_count=t['commit_count'],
        granularity=t['granularity'], dataset=dataset, date=t['date'], scope_kind=t['scope_kind'],
        subset_only=bool(t['subset_only']), comparability_status=t['comparability_status'],
        delta_spec06_pct=t['delta_spec06_pct'], delta_specint_pct=t['delta_specint_pct'],
        delta_specfp_pct=t['delta_specfp_pct'], benchmark_deltas=vector, workloads=workloads,
        variant=t['title'].split('→',1)[1].split('(',1)[0].strip() if t['title'].startswith('Hawkeye ') else None)


def build(c, snapshot):
    c.executescript(SCHEMA)
    c.execute('ALTER TABLE feature_transitions ADD COLUMN granularity TEXT')
    workloads = defaultdict(list)
    for row in h.rows(c, "SELECT * FROM transition_workloads WHERE level!='suite'"):
        workloads[row.pop('transition_id')].append(row)
    datasets = {r['run_id']: r['dataset'] for r in h.rows(c, 'SELECT run_id,dataset FROM history_runs')}
    grouped = defaultdict(list)
    for t in h.rows(c, 'SELECT * FROM feature_transitions'):
        paths = json.loads(t['paths_json'])
        primary, labels, _ = classify(paths, t['title'])
        if t['label_source'] == 'curated_code_analysis':
            # Preserve deliberate code-analysis labels and normalize their names.
            primary = h.ALIASES.get(t['primary_subsystem'], t['primary_subsystem'])
            labels = sorted(set(labels) | {h.ALIASES.get(s,s) for s in json.loads(t['subsystems_json'])})
        t['granularity'] = granularity(t, paths, labels)
        c.execute('UPDATE feature_transitions SET primary_subsystem=?,subsystems_json=?,granularity=? WHERE transition_id=?',
                  (primary, h.dumps(labels), t['granularity'], t['transition_id']))
        t['primary_subsystem'], t['subsystems_json'] = primary, h.dumps(labels)
        grouped[(t['platform'], t['target_commit'])].append(t)
    catalog = []
    for (platform, sha), transitions in grouped.items():
        best = min(transitions, key=lambda t:(ORDER[t['granularity']],
            t['config'] not in ('kmhv3','DefaultConfig'), t['delta_spec06_pct'] is None,
            t['subset_only'], t['transition_id']))
        paths = json.loads(best['paths_json'])
        results, seen = [], set()
        for t in transitions:
            result = _result(t, workloads[t['transition_id']], datasets.get(t['target_run_id']))
            signature = h.ident([result['config'], result['base_commit'], result['dataset'],
                                result['benchmark_deltas'], result['workloads']])
            if signature not in seen:
                results.append(result)
                seen.add(signature)
        feature = dict(feature_id=h.ident([platform,sha]), platform=platform, target_commit=sha,
            date=best['date'], title=re.sub(r'^区间 .*? commits → ', '', best['title']),
            description='', granularity=best['granularity'], primary_subsystem=best['primary_subsystem'],
            subsystems=json.loads(best['subsystems_json']), paths=paths, source='history',
            scope_kind=best['scope_kind'], subset_only=bool(best['subset_only']), feature_keys=[],
            results=results, analysis=[])
        if feature['granularity']=='clean_small':
            constituent = [m['title'] for m in json.loads(best['commits_json'])]
            if constituent:
                feature['description'] = '；'.join(constituent)
                if re.match(r'^(ci|docs|util|misc)[:(]',feature['title'],re.I):
                    meaningful = next((s for s in constituent if not re.match(r'^(ci|docs|util|misc)[:(]',s,re.I)),None)
                    if meaningful:
                        feature['title'] = meaningful+'（小区间终点 '+sha[:9]+'）'
        catalog.append(feature)
    # Four fine-grained experimental features, including two with no measured
    # performance. Unknown performance remains null rather than a synthetic zero.
    paper = snapshot.get('paper', {})
    changes = paper.get('code_changes', [])
    for entry in paper.get('features', []):
        analyses = [r for r in changes if r.get('feature_key') == entry['feature_key']]
        if not analyses:
            continue
        change = analyses[0]
        feature = next((f for f in catalog if f['target_commit'] == change['target_commit_sha']
                        and f['platform'] == ('RTL' if change['repo_key']=='xiangshan-rtl' else 'GEM5')), None)
        if feature is None:
            feature = dict(feature_id=h.ident(['experiment',entry['feature_key']]),
                platform='RTL' if change['repo_key']=='xiangshan-rtl' else 'GEM5',
                target_commit=change['target_commit_sha'], date=change['created_at'][:10],
                title=change['title'], description='', granularity='mixed_interval',
                primary_subsystem=change['primary_subsystem'], subsystems=[], paths=[],
                source='experiment', scope_kind=change['scope_kind'], subset_only=False,
                feature_keys=[], results=[], analysis=[])
            catalog.append(feature)
        feature.update(source='experiment', title=change['title'], scope_kind=change['scope_kind'])
        feature['description'] = change['before_behavior'] + '\n' + change['after_behavior']
        feature['paths'] = json.loads(change['files_changed_json'])
        feature['primary_subsystem'] = h.ALIASES.get(change['primary_subsystem'],change['primary_subsystem'])
        feature['subsystems'] = sorted({h.ALIASES.get(s,s) for s in json.loads(change['subsystems_json'])})
        feature['feature_keys'].append(entry['feature_key'])
        feature['analysis'] = [{k: ch.get(k) for k in ('change_id','scope_kind','base_commit_sha',
            'target_commit_sha','dirty_patch_sha256','commit_count','title','trigger_condition',
            'risk_notes','diff_truncated','analyzer_kind')} for ch in analyses]
        if not feature['results']:
            feature['granularity'] = granularity(dict(title=change['title'],commits_json=change['commits_json'],
                comparability_status='unmeasured',commit_count=change['commit_count']),
                feature['paths'],feature['subsystems'])
        feature['subset_only'] = any(r['subset_only'] for r in feature['results'])
        if entry['feature_key'] == 'hawkeye-cache-replacement':
            feature['subset_only'] = True
            feature['scope_kind'] = 'common_measured_subset'
    for feature in catalog:
        row = {k: feature[k] for k in ('feature_id','platform','target_commit','date','title','description',
               'granularity','primary_subsystem','source','scope_kind','subset_only')}
        row.update({key+'_json':h.dumps(feature[key]) for key in ('subsystems','paths','feature_keys','results','analysis')})
        h._insert(c,'feature_catalog',row)
        for t in grouped.get((feature['platform'],feature['target_commit']), []):
            h._insert(c,'feature_evidence',dict(feature_id=feature['feature_id'],
                       transition_id=t['transition_id'],granularity=t['granularity']))


def load(c):
    return [h._decoded(r) for r in h.rows(c,'SELECT * FROM feature_catalog ORDER BY date DESC,feature_id')]


def _cases(vector, positive):
    return [dict(benchmark=b, delta_pct=v) for b,v in sorted(vector.items(), key=lambda item:
            -item[1] if positive else item[1]) if (v>0 if positive else v<0)][:3]


def public(feature):
    result = {k:v for k,v in feature.items() if k!='results'}
    configs = []
    for r in preferred(feature):
        configs.append({**{k:v for k,v in r.items() if k not in ('workloads','benchmark_deltas')},
                        'top_positive':_cases(r['benchmark_deltas'], True),
                        'top_negative':_cases(r['benchmark_deltas'], False)})
    result['configurations'] = configs
    result['measurement_count'] = len(feature['results'])
    result['description_zh'] = human_title(feature['title'],feature['primary_subsystem'])
    words = set(tokens(feature['title']))
    if 'vbtb' in words:
        words.add('victim')
    result['core_files'] = sorted(feature['paths'], key=lambda p:(not is_core_path(p),
        p.startswith('configs/'), -len(set(tokens(PurePosixPath(p).stem)) & words),
        PurePosixPath(p).name in ('Parameters.scala','Bundles.scala','Helpers.scala','WriteBuffer.scala'),p))[:4]
    primary = primary_result(feature)
    result['primary_result'] = next((r for r in configs if primary and r['transition_id']==primary['transition_id']),None)
    return result


def catalog(c, subsystem=None, platform=None, clean_only=False, min_abs_delta=0., limit=50):
    if limit<1 or min_abs_delta<0:
        raise ValueError('--limit 必须大于0，--min-abs-delta 不能为负数')
    fs = load(c)
    if subsystem:
        fs = [f for f in fs if subsystem in f['subsystems']]
    if platform:
        fs = [f for f in fs if f['platform']==platform]
    if clean_only:
        fs = [f for f in fs if f['granularity'] in CLEAN]
    if min_abs_delta:
        fs = [f for f in fs if any(r['delta_spec06_pct'] is not None and abs(r['delta_spec06_pct']) >= min_abs_delta
                                  for r in preferred(f))]
    fs.sort(key=lambda f:(ORDER[f['granularity']], -int(f['date'].replace('-','') or 0),f['feature_id']))
    return dict(total=len(fs), features=[public(f) for f in fs[:limit]],
                note='每个平台/目标提交只展示一条；各配置和各基线分别保留，未测收益为未知。')


def prior_context(c, subsystem):
    meta = dict(c.execute('SELECT key,value FROM kb_meta'))
    features = [f for f in load(c) if subsystem in f['subsystems'] and meta['since']<=f['date']<=meta['as_of']]
    clean, mixed = [], []
    for feature in features:
        r = primary_result(feature)
        if not r or r['delta_spec06_pct'] is None:
            continue
        item = public(feature)
        if feature['granularity'] in CLEAN:
            clean.append(item)
        elif feature['granularity']=='mixed_interval':
            mixed.append(item)
    wins = sorted((f for f in clean if f['primary_result']['delta_spec06_pct']>0),
                  key=lambda f:-f['primary_result']['delta_spec06_pct'])[:5]
    losses = sorted((f for f in clean if f['primary_result']['delta_spec06_pct']<0),
                    key=lambda f:f['primary_result']['delta_spec06_pct'])[:5]
    mixed.sort(key=lambda f:-abs(f['primary_result']['delta_spec06_pct']))
    return dict(wins=wins,regressions=losses,
                clean_features=dict(count=len(clean),wins=wins,regressions=losses),
                mixed_background=dict(count=len(mixed),features=mixed[:5]))


def target_layers(c, subsystem):
    """Guardrails from distinct clean Features, stratified by platform/config."""
    meta = dict(c.execute('SELECT key,value FROM kb_meta'))
    threshold = float(meta['threshold_pct'])
    grouped = defaultdict(list)
    for f in load(c):
        if f['granularity'] not in CLEAN or subsystem not in f['subsystems'] or not meta['since']<=f['date']<=meta['as_of']:
            continue
        r = primary_result(f)
        if not r or r['granularity'] not in CLEAN:
            continue
        for bm,delta in r['benchmark_deltas'].items():
            grouped[(f['platform'],r['config'],bm)].append((delta,f['feature_id'],r['subset_only']))
    statistics = defaultdict(list)
    for (platform,config,bm), samples in grouped.items():
        ds = [s[0] for s in samples]
        count = len(ds)
        statistics[bm].append(dict(platform=platform,config=config,transitions=count,
            significant_count=sum(abs(v)>threshold for v in ds), negative_count=sum(v < -threshold for v in ds),
            sensitivity_rate=sum(abs(v)>threshold for v in ds)/count,
            regression_rate=sum(v < -threshold for v in ds)/count,
            mean_abs_pct=sum(abs(v) for v in ds)/count,worst_pct=min(ds),
            subset_observations=sum(s[2] for s in samples),threshold_pct=threshold,
            reliability='low_sample' if count<3 else 'historical_association',
            feature_ids=[s[1] for s in samples]))
    gap_map = {r['benchmark']:r for r in h.latest_gaps(c)}
    targets = []
    for bm in h.BENCHMARKS:
        samples = statistics[bm]
        # Larger cohorts first prevent a lone extreme PR outranking a robust
        # estimate; all cohorts remain visible instead of pooling RTL and GEM5.
        supported = [r for r in samples if r['transitions']>=3] or samples
        high = max(supported,key=lambda r:(r['mean_abs_pct']*r['sensitivity_rate'],r['transitions']),default=None)
        guard = max(supported,key=lambda r:(r['regression_rate'],-r['worst_pct'],r['transitions']),default=None)
        targets.append(dict(benchmark=bm,selection_unit='benchmark',cohorts=samples,
            sensitivity_evidence=high,guardrail_evidence=guard,ideal_headroom=gap_map.get(bm),
            historical_high_sensitivity=False,historical_regression_sentinel=False,
            coverage='mandatory_29_benchmark_floor'))
    high = sorted((r for r in targets if r['sensitivity_evidence'] and r['sensitivity_evidence']['significant_count']),
        key=lambda r:(-r['sensitivity_evidence']['mean_abs_pct']*r['sensitivity_evidence']['sensitivity_rate'],
                      -r['sensitivity_evidence']['sensitivity_rate'],r['benchmark']))[:6]
    guard = sorted((r for r in targets if r['guardrail_evidence'] and r['guardrail_evidence']['negative_count']),
        key=lambda r:(-r['guardrail_evidence']['regression_rate'],r['guardrail_evidence']['worst_pct'],r['benchmark']))[:6]
    ideal = sorted((r for r in targets if r['ideal_headroom']),key=lambda r:-r['ideal_headroom']['gap_pct'])[:6]
    for row in high:
        row['historical_high_sensitivity']=True
    for row in guard:
        row['historical_regression_sentinel']=True
    selected = {r['benchmark'] for r in [*high,*guard,*ideal]}
    remaining = [r for r in targets if r['benchmark'] not in selected]
    return dict(targets=targets,layers=dict(core_sensitive=high,regression_sentinels=guard,
        ideal_opportunities=ideal,remaining_coverage=remaining),
        evidence_scope='distinct clean Feature; one primary config per platform; platform/config cohorts kept separate',
        ranking='高敏按平均绝对波动×高敏率排序；回归先看回归率，再看最差跌幅；各取6项，角色可重叠。')


def workload_context(c, name):
    meta = dict(c.execute('SELECT key,value FROM kb_meta'))
    relevant = [f for f in load(c) if meta['since']<=f['date']<=meta['as_of']]
    turns = []
    for f in relevant:
        result = primary_result(f)
        if not result:
            continue
        delta = result['benchmark_deltas'].get(name)
        if delta is None:
            match = next((r for r in result['workloads'] if r['name']==name and r['level']=='workload'),None)
            delta = match['delta_pct'] if match else None
        if delta is not None:
            turns.append(dict(**public(f),name=name,delta_pct=delta,config=result['config'],
                         comparability_status=result['comparability_status']))
    turns.sort(key=lambda r:(r['granularity'] not in CLEAN,-abs(r['delta_pct']),r['feature_id']))
    gaps = [r for r in h.latest_gaps(c) if r['benchmark']==h.benchmark(name)]
    current = dict(benchmark=h.benchmark(name),kmhv3_score=None,idealkmhv3_score=None,ideal_gap_pct=None,
                   date=None,same_group_change_pct=None,same_group_first_date=None,same_group_last_date=None)
    if gaps:
        r = gaps[0]
        current.update(kmhv3_score=r['base_score'],idealkmhv3_score=r['ideal_score'],ideal_gap_pct=r['gap_pct'],
            date=r['date'],dataset=r['dataset'],base_run_id=r['base_run_id'],ideal_run_id=r['ideal_run_id'],
            comparability_status=r['comparability_status'])
        base = c.execute('SELECT group_key FROM history_runs WHERE run_id=?',(r['base_run_id'],)).fetchone()
        if base:
            curve = h.rows(c,"SELECT r.date,h.value,h.status,h.coverage_weight FROM workload_history h JOIN history_runs r USING(run_id) "
                "WHERE r.group_key=? AND h.name=? AND h.level='benchmark' AND h.metric='score' AND h.status='valid' "
                'AND r.date BETWEEN ? AND ? ORDER BY r.date,r.run_id',(base[0],h.benchmark(name),meta['since'],meta['as_of']))
            if curve:
                first,last = curve[0],curve[-1]
                comparable = first['coverage_weight']==last['coverage_weight']
                current.update(group_key=base[0],same_group_first_date=first['date'],same_group_last_date=last['date'],
                               same_group_change_pct=h.gain(first['value'],last['value']) if comparable else None)
    clean = [r for r in turns if r['granularity'] in CLEAN]
    background = [r for r in turns if r['granularity'] not in CLEAN]
    return dict(current_card=current,turning_points=clean[:20]+background[:10],
                clean_turning_points=[r for r in clean if abs(r['delta_pct'])>=.1][:20])


def changed_files(repo=None, diff_range=None):
    def git(directory, *args):
        result = subprocess.run(['git','--no-optional-locks','-C',str(directory),*args],
                                check=False,capture_output=True)
        if result.returncode:
            raise ValueError(result.stderr.decode().strip())
        return result.stdout
    paths, evidence = set(), []
    if repo:
        # NUL separators preserve spaces and both paths of renames. Include
        # staged, unstaged and untracked changes, without touching the index.
        raw = git(repo,'diff','--name-only','-z','HEAD')
        paths.update(p.decode() for p in raw.split(b'\0') if p)
        status = git(repo,'status','--short','-z').split(b'\0')
        index = 0
        while index < len(status):
            item = status[index]
            if item:
                paths.add(item[3:].decode())
                if 'R' in item[:2].decode() or 'C' in item[:2].decode():
                    index += 1
                    paths.add(status[index].decode())
            index += 1
        evidence.append(dict(kind='working_tree', repository=str(repo)))
    if diff_range:
        directory, separator, revision = diff_range.rpartition(':')
        if not separator or '..' not in revision:
            raise ValueError('--diff-range 格式为 <repo_dir>:<rev1>..<rev2>')
        raw = git(directory,'diff','--name-only','-z',revision,'--')
        paths.update(p.decode() for p in raw.split(b'\0') if p)
        evidence.append(dict(kind='revision_range',repository=directory,revision=revision))
    return sorted(normalize_path(p) for p in paths), evidence


def performance_input(perf_delta=None, summary=None, variant=None):
    vector, scope = {}, None
    if variant and not summary:
        raise ValueError('--variant 需要 --summary')
    if summary:
        data = json.loads(Path(summary).read_text())
        name = variant or data.get('best_variant','v1')
        value = data['variants'].get(name)
        if not value or not value.get('tiers'):
            raise ValueError(f'变体 {name} 没有实测性能变化')
        vector = {h.canonical(b):100*(1/r-1) for b,r in value['tiers'][-1]['benchmark_ratios'].items()
                  if h.positive(r) and h.canonical(b) in h.BENCHMARKS}
        scope = dict(variant=name,measured_points=value['measured_points'],subset_only=not value['full_signoff'],
                     scope_kind='common_measured_subset' if not value['full_signoff'] else 'measured_profile')
    if perf_delta:
        for item in perf_delta.split(','):
            name, sep, number = item.strip().partition(':')
            name = h.canonical(name)
            if not sep or name not in h.BENCHMARKS:
                raise ValueError('性能指纹必须是 SPEC06 BM:百分比，例如 mcf:-13.9,milc:+23.2,gobmk:-9.2')
            value = float(number.removesuffix('%'))
            if not math.isfinite(value):
                raise ValueError('性能指纹不接受 NaN 或 Infinity')
            vector[name] = value
    if (summary or perf_delta) and len(vector)<3:
        raise ValueError('性能指纹至少需要 3 个有效程序')
    if vector and not any(vector.values()):
        raise ValueError('性能指纹为零向量，无法计算方向相似度')
    return vector, scope


def cosine(left, right, weights):
    overlap = sorted(left.keys() & right.keys())
    if len(overlap)<3:
        return None
    dot = sum(weights[b]*left[b]*right[b] for b in overlap)
    norm = math.sqrt(sum(weights[b]*left[b]**2 for b in overlap)*sum(weights[b]*right[b]**2 for b in overlap))
    if norm == 0:
        return None
    return dict(cosine=max(-1.,min(1.,dot/norm)),overlap=len(overlap),
        common_positive=[b for b in overlap if left[b]>0 and right[b]>0],
        common_negative=[b for b in overlap if left[b]<0 and right[b]<0],
        opposite=[b for b in overlap if left[b]*right[b]<0],
        program_deltas=[dict(benchmark=b,query_pct=left[b],history_pct=right[b]) for b in overlap])


def similar(c, query=None, files=(), diff=None, diff_range=None, perf_delta=None,
            summary=None, variant=None, top=8, include_mixed=False, baseline_run=None):
    if top<1:
        raise ValueError('--top 必须大于 0')
    git_files, git_evidence = changed_files(diff, diff_range)
    files = sorted(set(normalize_path(p) for p in [*files,*git_files]))
    vector, scope = performance_input(perf_delta, summary, variant)
    if not query and not files and not vector:
        raise ValueError('请提供 --query、--files、有改动的 --diff/--diff-range 或性能指纹')
    features = load(c)
    indexed = [f for f in features if f['granularity'] in CLEAN]
    docs = {f['feature_id']:Counter(tokens(f['title']+' '+f['description']+' '+' '.join(f['paths']))) for f in features}
    df = Counter(word for f in indexed for word in docs[f['feature_id']])
    file_df = Counter(p for f in indexed for p in set(f['paths']))
    idf = lambda word:1+math.log((1+len(indexed))/(1+df[word]))
    pidf = lambda p:1+math.log((1+len(indexed))/(1+file_df[p]))
    terms = set(tokens(query or ''))
    expanded = {}
    modules = set()
    for subsystem, words in CONCEPTS:
        words = set(words.split())
        if terms & words or any(w in (query or '') for w in words if re.search('[\u4e00-\u9fff]',w)):
            expanded.update({w:.12 for w in words-terms})
            modules.add(subsystem)
    for family in ('pfq queue 队列','prefetch prefetcher pf 预取','depth capacity size num entry 深度 容量'):
        words = set(family.split())
        if terms & words:
            for word in words-terms:
                expanded[word] = max(expanded.get(word,0),.65)
    expanded.update({w:1. for w in terms})
    # Inverse historical volatility gives stable BMs useful weight without
    # letting the rare -80% anomaly dominate a whole fingerprint comparison.
    squares = defaultdict(list)
    for f in indexed:
        r = primary_result(f)
        if r:
            for bm,v in r['benchmark_deltas'].items():
                squares[bm].append(v*v)
    weights = {b:1/max(1., math.sqrt(sum(squares[b])/len(squares[b]))) if squares[b] else 1. for b in h.BENCHMARKS}
    scored = []
    for feature in features:
        if feature['granularity']=='revert_or_infra':
            continue
        document = docs[feature['feature_id']].copy()
        title_doc = Counter(tokens(feature['title']))
        description_doc = Counter(tokens(feature['description']))
        for word in terms:
            if re.search('[\u4e00-\u9fff]',word):
                title_doc[word] = feature['title'].count(word)
                description_doc[word] = feature['description'].count(word)
                document[word] = title_doc[word]+description_doc[word]
        reasons, scores = {}, []
        if query:
            hits = sorted(w for w in expanded if w in document)
            direct = sorted(terms & document.keys())
            title_score = sum(expanded[w]*idf(w)*min(title_doc[w],2)*3 for w in hits)
            text_score = sum(expanded[w]*idf(w)*(.2*min(document[w],3)+.3*min(description_doc[w],2)) for w in hits)
            # Literal coverage and multiword title evidence matter more than
            # the number of generic paths or synonym matches in a large range.
            score = title_score+text_score+4*sum(w in title_doc for w in terms)**2/max(1,len(terms))
            reasons.update(words=direct, expanded_words=sorted(set(hits)-terms),
                           subsystems=sorted(modules & set(feature['subsystems'])))
            scores.append(score/20.)
        if files:
            exact = sorted(set(files)&set(feature['paths']))
            directories = []
            ancestor_files = []
            score = sum(pidf(p)**2 for p in exact)
            for path in files:
                if path in exact:
                    continue
                parent = str(PurePosixPath(path).parent)
                nearby = [p for p in feature['paths'] if str(PurePosixPath(p).parent)==parent]
                if nearby:
                    directories.extend(nearby[:3])
                    score += .15*pidf(path)
                elif len(PurePosixPath(parent).parts)>3:
                    ancestors = [p for p in feature['paths'] if p.startswith(str(PurePosixPath(parent).parent)+'/')]
                    if ancestors:
                        ancestor_files.extend(ancestors[:3])
                        score += .03*pidf(path)
            score /= 1+.08*max(0,len(feature['paths'])-len(exact))
            representative = primary_result(feature)
            effect = abs(representative['delta_spec06_pct'] or 0) if representative else 0
            score *= 1+min(effect,2.)
            reasons.update(exact_files=exact,same_directory_files=sorted(set(directories)),
                           ancestor_directory_files=sorted(set(ancestor_files)),
                           file_idf={p:round(pidf(p),3) for p in exact},
                           measured_effect_priority_pct=effect)
            scores.append(score)
        if vector:
            comparisons = []
            for r in preferred(feature):
                if r['granularity'] not in CLEAN and not include_mixed:
                    continue
                match = cosine(vector,r['benchmark_deltas'],weights)
                if match:
                    comparisons.append((r,match))
            # Match primary config if available, otherwise label the config
            # explicitly. Never choose a flattering alternate config silently.
            if comparisons:
                r,match = next(((r,m) for r,m in comparisons if r['config'] in ('kmhv3','DefaultConfig')), comparisons[0])
                reasons['performance'] = dict(**match,config=r['config'],transition_id=r['transition_id'])
                scores.append(max(0.,match['cosine'])*3)
            else:
                continue
        # For combined modalities all supplied forms must have evidence. Weak
        # synonym-only retrieval is allowed, but cannot replace a file match.
        if not scores or any(score<=0 for score in scores):
            continue
        factor = {'clean_single':1.,'clean_small':.8,'mixed_interval':.12}[feature['granularity']]
        item = public(feature)
        item.update(score=round(sum(scores)*factor,6),match_reasons=reasons,
                    supplemental=feature['granularity'] not in CLEAN)
        scored.append(item)
    clean = sorted((f for f in scored if f['granularity'] in CLEAN),key=lambda f:(-f['score'],f['feature_id']))
    mixed = sorted((f for f in scored if f['granularity']=='mixed_interval'),key=lambda f:(-f['score'],f['feature_id']))
    selected = sorted(scored,key=lambda f:(-f['score'],f['feature_id']))[:top] if include_mixed else clean[:top]
    supplement = mixed[:max(0,top-len(selected))] if not include_mixed else []
    selected += supplement
    from .baseline_context import ContextEngine, compact
    engine = ContextEngine(c)
    for item in selected:
        item['context_assessment'] = compact(engine.assess(feature=item['feature_id'], baseline_run=baseline_run))
    return dict(query=query,files=files,git_evidence=git_evidence,performance_scope=scope,
        performance_vector=vector,performance_weights=weights if vector else {},top=top,include_mixed=include_mixed,
        clean_matches=len(clean),supplemented=len(supplement),features=selected,
        note=('干净结果不足，末尾明确补充多提交背景；不可归因给单个 PR。' if supplement else
              '优先干净单/小提交；同一平台/目标提交只出现一次。') +
             (' 性能指纹按共同程序计算，至少重叠3项；权重=1/max(1,历史RMS波动%)；'
              '子集与全量只比较形状，收益幅度须单独看。' if vector else ''))


def pct(value):
    return '未测' if value is None else f'{value:+.2f}%'


def feature_lines(feature, number=None):
    title = f'{number}. ' if number is not None else ''
    title += f'{feature["platform"]} {feature["date"]} {feature["title"]}'
    result = [title, f'   {feature["target_commit"] or "本地补丁"} · {feature["granularity"]}' +
              (' · 子集证据' if feature['subset_only'] else '')]
    for r in feature['configurations']:
        result.append(f'   {r["config"]}{":"+r["variant"] if r.get("variant") else ""}: '
            f'SPEC06 {pct(r["delta_spec06_pct"])} / INT {pct(r["delta_specint_pct"])} / FP {pct(r["delta_specfp_pct"])}'
            f' [{GRAN_LABELS[r["granularity"]]}; {STATUS_LABELS[r["comparability_status"]]}'
            f'{"; 子集" if r["subset_only"] else ""}]')
    if not feature['configurations']:
        result.append('   未关联实测性能；禁止将未知填零。')
    result.append('   文件：'+'、'.join(feature['core_files']))
    primary = feature['primary_result']
    if primary:
        for key,label in [('top_positive','受益'),('top_negative','退化')]:
            result.append(f'   {label}：'+('、'.join(f'{r["benchmark"]} {pct(r["delta_pct"])}' for r in primary[key]) or '无'))
    reasons = feature.get('match_reasons',{})
    if reasons:
        parts = []
        for key,label in [('words','关键词'),('expanded_words','扩展词'),('subsystems','模块'),
                          ('exact_files','同文件'),('same_directory_files','同目录'),
                          ('ancestor_directory_files','上层目录关联')]:
            if reasons.get(key):
                parts.append(label+'='+','.join(reasons[key][:6]))
        if reasons.get('performance'):
            m = reasons['performance']
            parts.append(f'指纹余弦={m["cosine"]:.3f}, 重叠={m["overlap"]}, 配置={m["config"]}')
            for key,label in [('common_positive','共同受益'),('common_negative','共同退化'),('opposite','反向')]:
                result.append('   '+label+'：'+(', '.join(m[key]) or '无'))
        result.append('   匹配：'+'；'.join(parts))
    return result


def render(result, command):
    lines = ['香山性能 Feature · '+command,'─'*72]
    if command=='catalog':
        lines.append(f'共 {result["total"]} 条匹配档案，本次展示 {len(result["features"])} 条。')
    else:
        lines.append(f'匹配干净档案 {result["clean_matches"]} 条；补充区间背景 {result["supplemented"]} 条。')
        if result['performance_scope']:
            scope = result['performance_scope']
            lines.append(f'输入：{scope["variant"]}，实测{scope["measured_points"]}点，subset_only={scope["subset_only"]}')
    for i,f in enumerate(result['features'],1):
        lines += feature_lines(f,i)+['']
    lines.append(result['note'])
    return '\n'.join(lines)


def export_manual(c, directory):
    features = [f for f in load(c) if f['granularity'] in CLEAN]
    groups = defaultdict(list)
    for f in features:
        groups[SUBSYSTEM_NAMES.get(f['primary_subsystem'],'综合参数对齐')].append(public(f))
    counts = Counter(f['granularity'] for f in load(c))
    lines = ['# 香山干净历史 Feature 性能变化全录','',
        f'本录包含 **{len(features)} 条去重的单/小提交 Feature**；目录全库分级：'+
        '、'.join(f'{k}={v}' for k,v in sorted(counts.items()))+'。','',
        '同一平台、同一目标提交只列一次；配置成绩各自保留，不求平均。优先显示 kmhv3 / DefaultConfig。'
        '每个成绩可回查 feature_catalog.results_json 的基线、profile、29-BM 明细与 transition_id。', '',
        '“单提交”表示改动范围干净，不代表运行条件已经完全核实。子集证据会标明；'
        '未测性能保持未知。没有把回滚、换切片、纯 CI 或多提交周测纳入本录。', '']
    sections = ['BPU 与分支预测','前端取指与译码','发射调度与执行单元','LSU 与访存队列',
                'L1-L2 缓存与预取','L3 缓存与内存','TLB 与页表遍历','综合参数对齐','其他改动']
    for section in sections:
        lines += ['## '+section,'']
        entries = groups.get(section,[])
        if not entries:
            lines += ['本次快照没有干净单/小提交的可用记录。','']
        for feature in sorted(entries,key=lambda f:(f['date'],f['title']),reverse=True):
            lines += ['### '+feature['description_zh'],'', '原始 PR 标题：'+feature['title'],'']
            lines += [f'{feature["date"]} · {feature["platform"]} · `'+str(feature['target_commit'])+'` · '+
                      ('单提交' if feature['granularity']=='clean_single' else '2–3 个提交的小改动')+
                      (' · **子集证据**' if feature['subset_only'] else ''),'',
                      '核心文件：'+'；'.join('`'+p+'`' for p in feature['core_files'])+'。','',
                      '| 配置 | SPEC06 | INT | FP | 最大受益 | 最大退化 | 范围 |',
                      '|---|---:|---:|---:|---|---|---|']
            for r in feature['configurations']:
                if r['granularity'] not in CLEAN:
                    continue
                pos = r['top_positive'][:1]; neg = r['top_negative'][:1]
                lines.append(f'| {r["config"]} | {pct(r["delta_spec06_pct"])} | {pct(r["delta_specint_pct"])} | '
                    f'{pct(r["delta_specfp_pct"])} | '+('、'.join(m['benchmark']+' '+pct(m['delta_pct']) for m in pos) or '无')+
                    ' | '+('、'.join(m['benchmark']+' '+pct(m['delta_pct']) for m in neg) or '无')+
                    f' | '+GRAN_LABELS[r['granularity']]+
                    ('；子集' if r['subset_only'] else '')+'；'+
                    STATUS_LABELS[r['comparability_status']]+' |')
            if any(r['granularity'] not in CLEAN for r in feature['configurations']):
                lines += ['', '其他配置只有混合区间测量，本节不据此归因；明细可由相似查询或档案 JSON 查看。']
            if not feature['configurations']:
                lines.append('| 尚无实测 | 未测 | 未测 | 未测 | 未知 | 未知 | '+feature['scope_kind']+' |')
            lines.append('')
    lines += ['## 精细实验档案','', '这些档案保留代码分析和测量范围，不与全量 CI 混为一谈。','']
    for f in load(c):
        if f['source']=='experiment':
            lines += ['- '+f['title']+'；`'+', '.join(f['feature_keys'])+'`；范围 '+f['scope_kind']+
                      f'；subset_only={f["subset_only"]}；关联测量{len(f["results"])}条。']
    lines += ['', '查询：`python3 -m xs_paper_flow history similar --query "MBTB victim cache"`；'
              '`history similar --files src/cpu/o3/lsq.cc`；`history catalog --clean-only --json`。','']
    path = Path(directory)/'feature_catalog_zh.md'
    path.write_text('\n'.join(lines),encoding='utf-8')
