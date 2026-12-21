"""Persist measured knowledge and render the Hawkeye report from JSON evidence."""

from __future__ import annotations

import json
import math
import shlex
from pathlib import Path
import subprocess
import time

from . import auditor, db, diagnostics, evaluation, orchestrator, runner
from .common import ROOT, RUNTIME, SOURCE_DB, digest, load, save, sha256
from .mvp import EXPERIMENT, HAWKEYE, paths

REPORT = ROOT.parent / 'reports/paper-flow-mvp-20261201/report.md'
DATABASE = ROOT / 'data/performance.sqlite'
REVIEW_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'role': {'type': 'string', 'enum': ['independent_auditor']},
        'status': {'type': 'string', 'enum': ['completed', 'blocked']},
        'passed': {'type': 'boolean'},
        'errors': {'type': 'array', 'items': {'type': 'string'}},
        'evidence': {'type': 'array', 'items': {'type': 'string'}},
        'limitations': {'type': 'array', 'items': {'type': 'string'}},
        'agent_auto_accept': {'type': 'boolean', 'enum': [False]},
    },
    'required': ['role', 'status', 'passed', 'errors', 'evidence', 'limitations', 'agent_auto_accept'],
}


def hardware(ledger):
    """Logical state accounting, not C++ host allocation or physical area."""
    point = next(p for p in ledger['points'] if p['status'] == 'success')
    ini = auditor.flatten_ini(point['ini'])
    instances = []
    for key, value in ini.items():
        if not key.endswith('.replacement_policy.type') or value != 'HawkeyeRP':
            continue
        policy = key.removesuffix('.type')
        cache = policy.removesuffix('.replacement_policy')
        sets, assoc = int(ini[policy + '.num_sets']), int(ini[policy + '.assoc'])
        index_bits = int(ini[policy + '.pc_index_bits'])
        buckets = math.ceil(8 * assoc / 4) + 1
        set_bits = math.ceil(math.log2(sets))
        fields = dict(predictor=(1 << index_bits) * 3,
            sampler_payload=2400 * (32 + 64 + 1 + 64 + 64),
            sampler_valid_and_lru=2400 * (1 + math.ceil(math.log2(2400))),
            occupancy=64 * buckets * math.ceil(math.log2(assoc + 1)),
            bucket_epoch_and_valid=64 * buckets * 65,
            per_sampled_set_clock=64 * 64,
            sampled_set_map=sets * 7, selected_set_ids=64 * set_bits,
            replacement_rrpv_and_valid=sets * assoc * 4)
        instances.append(dict(cache=cache, sets=sets, associativity=assoc,
            predictor_index_bits=index_bits, occupancy_buckets_per_set=buckets,
            logical_fields_bits=fields, logical_state_budget_bits=sum(fields.values())))
    return dict(instances=instances,
        logical_state_budget_bits=sum(p['logical_state_budget_bits'] for p in instances),
        accounting='Explicit logical encoding: 32-bit sampler set ID; full 64-bit tags/PC/time; '
            'compact 3-bit predictor, 3-bit RRPV+valid, 7-bit sampled-index lookup, '
            '12-bit LRU rank+valid. Does not model associative lookup wiring or host hash/list objects.',
        paper_auxiliary_payload_bits=128768, paper_total_payload_at_2mib_bits=227072,
        complete_hardware_bits=None, incremental_bits_vs_baseline=None,
        area=None, power=None, timing=None)


def transition(ledgers, source_change, dataset, before, after):
    left, right = ledgers[before], ledgers[after]
    common = sorted({p['id'] for p in left['points'] if p['status'] == 'success'} &
                    {p['id'] for p in right['points'] if p['status'] == 'success'})
    gains = evaluation.marginal(dataset, ledgers['off'], left, right, common)
    _, after_rows, _ = diagnostics.score(dataset, ledgers['off'], evaluation.subset(right, common))
    _, before_rows, _ = diagnostics.score(dataset, ledgers['off'], evaluation.subset(left, common))
    before_rows = {p['id']: p for p in before_rows}
    by_name = {}
    for row in after_rows:
        previous = before_rows[row['id']]
        by_name[row['id']] = dict(id=row['id'], workload=row['workload'], benchmark=row['benchmark'],
            before_cpi=previous['after_cpi'], after_cpi=row['after_cpi'],
            full_profile_weight=row['full_profile_weight'],
            weighted_delta_cpi=row['full_profile_weight'] * (row['after_cpi'] - previous['after_cpi']),
            spec_log_contribution=row['spec_log_contribution'] - previous['spec_log_contribution'],
            speedup=previous['after_cpi'] / row['after_cpi'] - 1)
    workloads = []
    for workload in sorted({p['workload'] for p in by_name.values()}):
        rows = [p for p in by_name.values() if p['workload'] == workload]
        weight = math.fsum(p['full_profile_weight'] for p in rows)
        a, b = [math.fsum(p['full_profile_weight'] * p[key] for p in rows) / weight
                for key in ('before_cpi', 'after_cpi')]
        workloads.append(dict(workload=workload, base_cpi=a, target_cpi=b, rel_gain=a / b - 1,
            scoped_spec_log_contribution=math.fsum(p['spec_log_contribution'] for p in rows),
            common_slice_count=len(rows), scope='common_measured_points'))
    positive = sorted((p for p in workloads if p['rel_gain'] > 0), key=lambda p: -p['rel_gain'])[:5]
    negative = sorted((p for p in workloads if p['rel_gain'] < 0), key=lambda p: p['rel_gain'])[:5]
    gain = gains['delta_spec06']
    significant = abs(gain) > .005 and not math.isclose(abs(gain), .005, rel_tol=1e-12)
    record = dict(transition_id='paperflow-' + digest([left['run_id'], right['run_id']])[:32],
        platform='xiangshan-gem5', comparison_key=digest({k: v for k, v in right['identity'].items() if k != 'git_sha'}),
        base_run_id=left['run_id'], target_run_id=right['run_id'], change_id=source_change,
        is_single_commit=0, comparability_status='strict_comparable' if len(common) == 145 else 'partial_coverage',
        suite_metric_id='paperflow.delta_spec06', suite_rel_gain=gains['delta_spec06'],
        outcome_class=('helpful' if gain > 0 else 'regressive') if significant else 'neutral',
        s3_consistent=None, top_pos_workloads_json=json.dumps(positive), top_neg_workloads_json=json.dumps(negative),
        key_counter_deltas_json=json.dumps(db.counter_deltas(DATABASE, left['run_id'], right['run_id'])),
        created_at=db.now())
    with db.connect(DATABASE) as conn:
        db.insert(conn, 'run_transitions', record, update=True)
    return dict(before=before, after=after, points=len(common), metrics=gains,
                transition_id=record['transition_id'], common_scope_points=common,
                parameter_args_before=left['parameter_args'], parameter_args_after=right['parameter_args'],
                code_relation='Shared implementation; enabling and target selection are configuration transitions.')


def adaptation_checks(ledgers):
    """Test the recorded mcf prediction and retain gobmk's alternative evidence."""
    rows = []
    metrics = [('cpi', 'system.cpu.numCycles', 1.),
        ('l3_command_demand_mpki', 'system.l3.demandMisses::total', 1000.),
        ('tea_ST_LLC_weight_per_retired', 'system.cpu.tea.samplesByEvent::ST_LLC', 1.),
        ('dip_LDQ_slots_per_retired', 'system.cpu.dip.slotsByCause::S_LDQ', 1.),
        ('dip_FrontEnd_slots_per_retired', 'system.cpu.dip.slotsByState::FrontEnd', 1.),
        ('tea_Drained_samples_per_retired', 'system.cpu.tea.samplesByState::Drained', 1.)]
    for name in ('mcf/6753', 'gobmk_nngs/28380'):
        sides = {}
        for variant in ('off', 'v1', 'v2'):
            point = next(p for p in ledgers[variant]['points'] if p['id'] == name and p['status'] == 'success')
            raw = auditor.independent_counts(point['stats'])
            sides[variant] = {metric: raw[key] * scale / point['instructions'] for metric, key, scale in metrics}
        for metric, _, _ in metrics:
            predicted = name == 'mcf/6753' and metric in {m[0] for m in metrics[:4]}
            delta = sides['v2'][metric] - sides['v1'][metric]
            rows.append(dict(id=name, metric=metric, baseline=sides['off'][metric],
                control=sides['v1'][metric], candidate=sides['v2'][metric],
                expected_direction='decrease' if predicted else None,
                delta_vs_control=delta, matched=delta < 0 if predicted else None))
    return dict(rows=rows, scope='Two measured Tier1 points; test directions against v1 control.',
                joint_mcf_prediction_matched=all(r['matched'] for r in rows if r['expected_direction']),
                causal_missing_pc_or_prefetch_root_cause_proven=False, agent_auto_accept=False)


def collect():
    dataset = load(RUNTIME / 'baseline-selection-dataset.json')
    spec = load(EXPERIMENT / 'paper_spec.json')
    ledgers = {v: load(paths(v)[1]) for v in ('off', 'v1', 'v2')}
    used_nodes = sorted({p['node'].split('.')[0] for ledger in ledgers.values() for p in ledger['points']})
    resources = runner.probe_all(used_nodes)
    resource_audit = dict(nodes=resources, passed=all('error' not in p and not p['task_pids']
        and not p['task_worker_pids'] for p in resources), agent_auto_accept=False)
    save(EXPERIMENT / 'resource_audit.json', resource_audit)
    if not resource_audit['passed']:
        raise ValueError('Task processes remain on compute nodes; inspect resource_audit.json')
    impls = {v: load(paths(v)[2]) for v in ledgers}
    audits, ingested = {}, {}
    for variant, ledger in ledgers.items():
        folder, ledger_path, _ = paths(variant)
        budget = hardware(ledger)
        impls[variant]['hardware_bits'] = dict(logical_state_budget_bits=budget['logical_state_budget_bits'],
            complete_hardware_bits=None, incremental_bits_vs_baseline=None)
        save(paths(variant)[2], impls[variant])
        names = [p['id'] for p in ledger['points'] if p['status'] == 'success']
        allowed = [] if variant == 'off' else spec['declared_config_changes']
        verdict = auditor.audit(ledgers['off'], ledger, dataset, names, allowed, impls['off'], impls[variant])
        save(folder / ('final_audit_verdict.json' if variant == 'off' else 'audit_verdict.json'), verdict)
        audits[variant] = verdict
        if not verdict['passed']:
            raise ValueError('Final raw audit failed for ' + variant + ': ' + str(verdict['errors']))
        ingested[variant] = db.ingest(DATABASE, ledger, dataset, str(ledger_path), verdict)
    source_commits = {}
    for impl in [load(EXPERIMENT / 'initial_baseline/impl_manifest.json'), *impls.values()]:
        git_sha = impl['identity']['git_sha']
        fields = subprocess.check_output(['git', '-C', impl['worktree'], 'show', '-s',
            '--format=%cI%x00%ct%x00%s%x00%P', git_sha], text=True).rstrip('\n').split('\0')
        source_commits[git_sha] = dict(commit_sha=git_sha, short_sha=git_sha[:10],
            commit_time=fields[0], commit_epoch=int(fields[1]), subject=fields[2],
            parents_json=json.dumps(fields[3].split()), repo_key='xiangshan-gem5')
    with db.connect(DATABASE) as conn:
        for commit in source_commits.values():
            db.insert(conn, 'commits', commit, update=True)
    save(EXPERIMENT / 'source_commits.json', source_commits)
    registry = load(ROOT / 'baselines/registry.json')
    off = ledgers['off']
    if not any(entry['run_id'] == off['run_id'] for entry in registry['entries']):
        registry['entries'].append(dict(name='hawkeye-same-binary-off', status='frozen',
            run_id=off['run_id'], **off['identity'],
            ini_sha256=off['points'][0]['ini_sha256'], ini_reference_point=off['points'][0]['id'],
            point_ini_sha256={p['id']: p['ini_sha256'] for p in off['points']},
            measured_points=len(off['points']), successful_points=len(off['points']),
            difftest_failures=sum(p['difftest_failures'] for p in off['points']),
            unique_gem5_launches=len(off['launches']), duplicate_gem5_jobs=0,
            allocated_simulation_core_hours=math.fsum(p['wall_seconds'] for p in off['points']) / 3600,
            audit_verdict=str(paths('off')[0] / 'final_audit_verdict.json'),
            eval_ledger=str(paths('off')[1]), frozen_at=db.now(), agent_auto_accept=False))
        save(ROOT / 'baselines/registry.json', registry)
    code_path = EXPERIMENT / 'code_analysis.json'
    if not code_path.exists():
        save(code_path, db.analyze_code(DATABASE, HAWKEYE,
            load(EXPERIMENT / 'initial_baseline/impl_manifest.json')['identity']['git_sha'],
            ledgers['v1']['identity']['git_sha']))
    code = load(code_path)
    with db.connect(DATABASE, readonly=True) as conn:
        effects = [dict(row) for row in conn.execute('SELECT * FROM code_effects WHERE change_id=? ORDER BY ordinal', (code['change_id'],))]
    if not effects:
        raise ValueError('Source-quote-validated code effects are required')
    transitions = [transition(ledgers, code['change_id'], dataset, a, b)
                   for a, b in [('off', 'v1'), ('off', 'v2'), ('v1', 'v2')]]
    checks = adaptation_checks(ledgers)
    save(EXPERIMENT / 'adaptation_checks.json', checks)
    variants = {}
    for variant, ledger in ledgers.items():
        rows = [p for p in ledger['points'] if p['status'] == 'success']
        variants[variant] = dict(run_id=ledger['run_id'], measured_points=len(rows),
            successful_points=len(rows), failed_points=sum(p['status'] == 'failed' for p in ledger['points']),
            unique_gem5_jobs=len(ledger['launches']), duplicate_gem5_jobs=len(ledger['launches']) - len(set(ledger['launches'])),
            full_signoff=audits[variant]['full_signoff'], metrics=ledger['summary'],
            parameter_args=ledger['parameter_args'],
            allocated_single_core_hours=math.fsum(p['wall_seconds'] for p in ledger['points'] if p['wall_seconds'] is not None) / 3600,
            hardware=hardware(ledger),
            tiers=load(paths(variant)[0] / 'funnel/funnel.json')['tiers'] if variant != 'off' else [])
    initial = load(EXPERIMENT / 'initial_baseline/eval_ledger.json')
    hours = math.fsum(v['allocated_single_core_hours'] for v in variants.values()) + math.fsum(p['wall_seconds'] for p in initial['points']) / 3600
    # Rank controls on their common scope, never compare differently covered estimates.
    marginal_gain = transitions[-1]['metrics']['delta_spec06']
    best = 'v2' if marginal_gain >= 0 else 'v1'
    full = variants[best]['full_signoff']
    measured = variants[best]['metrics']
    experiment = dict(paper_id=spec['paper_id'], title=spec['title'], venue_year=spec['venue_year'],
        target_subsystem=spec['target_subsystem'], baseline_run_id=ledgers['off']['run_id'],
        best_run_id=ledgers[best]['run_id'], best_variant_tag=ledgers[best]['variant'],
        verdict=('candidate_requires_human_review' if measured['delta_spec06'] >= 0 else 'not_adopted_regression') if full else 'subset_only_no_full_signoff',
        delta_spec06=measured['delta_spec06'] if full else None,
        delta_specint=measured['delta_specint'] if full else None,
        delta_specfp=measured['delta_specfp'] if full else None,
        hw_cost_summary_json=json.dumps(variants[best]['hardware']), total_core_hours=None,
        report_path=str(REPORT), created_at=db.now())
    claims = [dict(claim_metric=key, paper_claimed_value=value,
        xs_gem5_measured_value=None, gap_category='different_conditions_not_directly_measured',
        evidence_summary='Paper reference conditions differ from XS CPU/compiler/cache/workloads/windows. '
            'Local measured estimates and coverage: ' + json.dumps({v: dict(points=variants[v]['measured_points'], metrics=variants[v]['metrics']) for v in ('v1', 'v2')}))
        for key, value in spec['claims'].items()]
    db.record_paper(DATABASE, experiment, claims)
    save(EXPERIMENT / 'db_ingest.json', ingested)
    retrieved = db.prior(DATABASE, 'Hawkeye', 20)
    save(EXPERIMENT / 'db_query_after.json', retrieved)
    with db.connect(DATABASE, readonly=True) as conn:
        database_audit = dict(integrity=conn.execute('PRAGMA integrity_check').fetchone()[0],
            foreign_key_errors=[list(r) for r in conn.execute('PRAGMA foreign_key_check')],
            total_tables=conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0],
            code_effects=len(effects), retrieved_papers=len(retrieved['papers']),
            retrieved_transitions=len(retrieved['transitions']),
            new_run_counts={v: dict(slices=conn.execute('SELECT count(*) FROM slice_results WHERE run_id=?', (x['run_id'],)).fetchone()[0],
                counters=conn.execute('SELECT count(*) FROM counter_values WHERE run_id=?', (x['run_id'],)).fetchone()[0]) for v, x in variants.items()},
            source_db_sha256=sha256(SOURCE_DB), source_db_unchanged=sha256(SOURCE_DB) == load(ROOT / 'data/source_snapshot.json')['source_sha256'])
    database_audit['original_data_preservation'] = db.audit_copy(DATABASE)
    save(EXPERIMENT / 'database_audit.json', database_audit)
    if (database_audit['integrity'] != 'ok' or database_audit['foreign_key_errors']
            or not database_audit['source_db_unchanged'] or not database_audit['original_data_preservation']['passed']
            or not retrieved['papers'] or len(retrieved['transitions']) < 3):
        raise ValueError('Independent DB/source preservation check failed')
    summary = dict(paper_id=spec['paper_id'], generated_at=db.now(), identity=ledgers['off']['identity'],
        initial_baseline_run_id=initial['run_id'], variants=variants, transitions=transitions,
        best_variant=best, verdict=experiment['verdict'], formal_allocated_single_core_hours=hours,
        adaptation_checks=checks,
        all_attempts_allocated_single_core_hours=None,
        failed_attempts=load(EXPERIMENT / 'failed_startup/attempt_summary.json'),
        database_audit=database_audit, source_change_id=code['change_id'],
        resource_audit=resource_audit,
        full_signoff=variants['v2']['full_signoff'],
        all_variants_full_signoff=all(v['full_signoff'] for v in variants.values()), agent_auto_accept=False)
    save(EXPERIMENT / 'mvp_summary.json', summary)
    return summary


def percent(value):
    return 'null' if value is None else f'{value * 100:+.6f}%'


def table(headers, rows):
    def cell(value):
        return str(value).replace('|', '\\|').replace('\n', '<br>')
    return '\n'.join(['| ' + ' | '.join(headers) + ' |', '| ' + ' | '.join('---' for _ in headers) + ' |'] +
                     ['| ' + ' | '.join(map(cell, row)) + ' |' for row in rows]) + '\n\n'


def render(summary, review_passed=None):
    spec = load(EXPERIMENT / 'paper_spec.json')
    proposal = load(EXPERIMENT / 'adaptation_proposal.json')
    narrative = load(EXPERIMENT / 'adaptation_narrative_zh.json')
    if narrative['source_sha256'] != sha256(EXPERIMENT / 'adaptation_proposal.json'):
        raise ValueError('Chinese narrative does not match the recorded adaptation proposal')
    identity = summary['identity']
    out = '# Hawkeye → XS-GEM5 自动实现与验证 MVP\n\n'
    out += f"实验结论：`{summary['verdict']}`；最佳已测变体 `{summary['best_variant']}`。"
    out += '所有子集均为估计，未测范围不外推；独立审计通过不代表自动采纳，`agent_auto_accept=false`。\n\n'
    out += f"机器账本：`{EXPERIMENT / 'mvp_summary.json'}`；生成时间 `{summary['generated_at']}`。\n\n"
    out += '## 工程结构与复用边界\n\n'
    out += ('Python 3.11+ 标准库工程。schemas 提供五个严格 JSON 契约；db 管理独立数据库；runner 负责健康探测、SSH 槽位、唯一启动、原生 Full 与恢复；builder 固定构建身份；evaluation 执行零重复漏斗；diagnostics 桥接 xs-perf；auditor 独立核验原始证据；orchestrator/mvp 连接七阶段及四角色结构化 Agent。\n\n'
        'xs-perf、统一数据库工具源码、warmup_fingerprint 和原 GEM5/Phase3 工作区均只读复用。原库通过 SQLite backup 复制后持久化到 data/performance.sqlite，保留原 18 表，幂等新增两张论文表。数据库不进入 Git。\n\n'
        '本次论文研究、规格、隔离源码和构建先通过角色接口及 builder 准备；当前 MVP flow 配置的前两阶段验证规格并冻结构建身份，随后自动执行 Gate1、评估、诊断、适配和终审。\n\n'
        '```bash\nexport PYTHONPATH="$PWD/src"\nexport PYTHONDONTWRITEBYTECODE=1\npython3 -m unittest discover -s tests -v\npython3 -m xs_paper_flow query Hawkeye\npython3 -m xs_paper_flow flow --config experiments/hawkeye/flow_config.json --state ~/.tmp/xs-paper-flow-mvp-20261201/flow/state.json\n```\n\n'
        '流程可断点恢复。每个正式点使用原生 20M warmup+20M ROI、seed=1、单核 DiffTest/mem-dedup/TEA/DIP ON。CPU busy≤70%、可用内存≥100GiB、每节点 GEM5≤24、任务总数≤64，编译≤32；禁止节点由实际环境策略拒绝。哈希准备中的 worker 同样预留槽位。每点独立 m5out/dramsim3。\n\n')
    out += '## 冻结身份与默认 OFF\n\n'
    out += '初始冻结记录见 baselines/registry.json；最新 xs-dev 加已验证模拟器优化的 port_manifest 记录空 cherry 和来源。全部性能分数直接配对新二进制 OFF；旧二进制只用于功能等价验证。\n\n'
    out += table(['字段', '实值'], [[k, identity[k]] for k in ('git_sha', 'binary_sha256', 'ref_sha256', 'config_script_sha256', 'profile_sha256', 'restorer_sha256')])
    initial = load(EXPERIMENT / 'initial_baseline/eval_ledger.json')
    off = load(paths('off')[1])
    ref_point = load(ROOT / 'baselines/registry.json')['entries'][0]['ini_reference_point']
    out += table(['冻结对象', 'git SHA', 'binary SHA256', '同点INI SHA256（' + ref_point + '）'],
        [[label, ledger['identity']['git_sha'], ledger['identity']['binary_sha256'],
          next(p['ini_sha256'] for p in ledger['points'] if p['id'] == ref_point)]
         for label, ledger in [('初始Baseline', initial), ('本轮同二进制OFF', off)]])
    build = load(load(paths('off')[2])['build_receipt'])
    out += table(['构建证据', '实值'], [['compiler', build['compiler'].splitlines()[0]],
        ['command', ' '.join(build['command'])], ['build receipt', load(paths('off')[2])['build_receipt']]])
    out += '初次默认 CI REF 不支持 mem-dedup，烟测失败日志保留；正式运行统一使用已验证 Phase3 normal-dedup REF。该失败烟测没有性能评分。\n\n'
    out += ('实际配置：四个 L2 slice 原为 XSDRRIPRP，32MiB mostly-exclusive L3 原为 LRURP。不是两层均 DRRIP。'
        '原始 all profile 有 1094 点；正式采用 checkpoints_cov0.3.json 的 145 点/55 workloads/29 benchmarks。'
        '新 OFF 与初始 Baseline 的全部 145 点非 host stats 及确定性输出逐字节比较，结果见 off/functional_equivalence.json。'
        'ON 仅允许规格内 replacement_policy 对象变化。身份验证含 xs-perf audit_identity、实际 checkpoint/REF/restorer 哈希、构建补丁和启动命令。\n\n')
    out += '## v1 实现、忠实范围与开销\n\n'
    out += ('实现 64 sampled sets、全局 2400 项 LRU sampler、8×相联度历史、quantum=4 OPTgen、三位饱和 PC Predictor，以及论文 friendly=0/averse=7、friendly insertion-only 老化和 sampler 内实际 friendly eviction 负训练。getVictim 不改变训练状态；tempBlock 不发送替换通知。\n\n'
        '公开偏差：任务要求默认 12 位索引，原论文是 13 位；提供 13 位参数但本轮未测。使用确定性哈希和弱 averse 初值，完整 64 位 tag/PC/逻辑时间与 epoch；量化历史保留额外端点桶，过期复用不训练。缺 PC 映射 PC0；到达 accessBlock 的 Request-prefetch 共享学习。局部生成预取绕过此 hook，其 fill 仍更新替换状态；prefetchRequests 不代表全部预取流量。retry lookup 是新的观察。上述接线选择并非论文已说明的硬件细节，不能声称逐参数完全重现。\n\n'
        'GTest 覆盖 Figure6、容量约束、饱和、previous-PC、sampler LRU、victim/老化、真实驱逐及非对齐历史边界。原先审计发现的 tentative-eviction、tempBlock 和端点覆盖问题已在正式数据前修复；构建与审计失败记录保留。\n\n')
    out += table(['变体/实例', 'sets', 'ways', 'occupancy buckets', '逻辑状态预算 bits'],
        [[v + '/' + p['cache'], p['sets'], p['associativity'], p['occupancy_buckets_per_set'], p['logical_state_budget_bits']]
         for v, x in summary['variants'].items() for p in x['hardware']['instances']])
    out += ('逐字段核算见 mvp_summary.json 的 hardware.instances.logical_fields_bits。此预算显式计入 sampler set/tag/PC/time/valid/LRU、occupancy、epoch/valid、clock、采样映射、RRPV/valid；采用注明的紧凑逻辑编码，不等于 C++ 容器占用或实际芯片。原论文 16,096B auxiliary 与 28,384B total payload 是其 2MiB 条件下的字段小计。完整物理开销、对 Baseline 的增量面积、功耗、时序均为 null。\n\n')
    out += '## Full 漏斗实测与零重复审计\n\n'
    out += ('正式账本以当前 identity 为键；失败启动记录在 failed_startup：早期5个ON点因 MemorySize 字符串转换在模拟前退出，配套 OFF 队列被主动取消。'
        '保留其原始 ledger、日志、取消进程回执和旧二进制，修正后使用新源码/构建身份。取消批次不是正式结果，也不计为同一运行身份下的重复作业；其完整 CPU 成本未测，为 null。下表小时数仅统计保留的正常正式进程 elapsed。\n\n')
    out += table(['启动/取消尝试', '启动数', '正常闭合Full点', '状态', '分配小时'],
        [[p['run_id'], p['archived_launch_files'], len(p['successful_full_points']), p['status'], 'null']
         for p in summary['failed_attempts']['attempts']])
    rows = []
    for v in ('v1', 'v2'):
        for stage in summary['variants'][v]['tiers']:
            m = stage['metrics']
            rows.append([v, stage['tier'], stage['covered_points'], stage['scope'], percent(m['delta_spec06']), percent(m['delta_specint']), percent(m['delta_specfp']), stage['unique_gem5_jobs'], stage['duplicate_gem5_jobs'], stage['decision']['action']])
        measured_tiers = {stage['tier'] for stage in summary['variants'][v]['tiers']}
        for tier, target in ((1, 29), (2, 55), (3, 145)):
            if tier not in measured_tiers:
                rows.append([v, tier, 'null', f'未运行（目标{target}点）', 'null', 'null', 'null',
                             '0新增', '0新增', '前层止损'])
    out += table(['变体', 'Tier', '点数', '范围', 'ΔSPEC06', 'ΔSPECint', 'ΔSPECfp', '累计作业', '重复', '决定'], rows)
    out += table(['变体', '成功点', '失败点', '启动数', '重复数', 'full_signoff', '单核分配小时'],
        [[v, x['successful_points'], x['failed_points'], x['unique_gem5_jobs'], x['duplicate_gem5_jobs'], x['full_signoff'], f"{x['allocated_single_core_hours']:.6f}"] for v, x in summary['variants'].items()])
    out += f"成功正式 Full（含初始冻结 Baseline）的单核分配时间为 {summary['formal_allocated_single_core_hours']:.6f} 小时；这是单核进程 elapsed 求和，不是硬件 CPU utilization 或集群计费。包含取消批次的总成本未测，paper_experiments.total_core_hours=null。\n\n"
    out += ('计分：每点 CPI=原始 ROI cycles/实际 committedInsts；workload 内归一化 SimPoint 权重，再按完整 workload 指令量组合 benchmark，最后对 benchmark 取等权几何比值。子集采用同二进制完整 OFF 的 A-runtime 系数并在已测 benchmark 内条件归一化。逐点 signed log contribution 守恒为 log(1+ΔSPEC06)；普通 speedup 百分比不可直接相加。\n\n'
        'Tier1 为29个 BM各一点；Tier2 仅新增26个缺失workload；Tier3 仅新增90点。Gate1点计入对应变体已完成队列。缺失层级不补造数据。Tier1严格按−0.20%且压力点无正收益止损；Tier2按预声明退化/抵消条件进入诊断。\n\n')
    out += '## TEA/DIP 与预测核对\n\n'
    for v in ('v1', 'v2'):
        d = load(paths(v)[0] / 'diagnostics/diagnosis.json')
        out += f'### {v}（{d["scope"]}）\n\n'
        out += table(['指标', '预期', 'before', 'after', 'matched', '统计口径'],
            [[p['metric'], p['direction'], p['before'], p['after'], p['matched'], p['scope']] for p in d['prediction_checks']])
        workloads = load(paths(v)[0] / 'diagnostics/workload_contributions.json')
        out += '逐 workload 分配（沿用本层已测点条件归一化；缺测不填零）：\n\n'
        out += table(['workload', '已测/全部点', 'scoped suite log贡献'],
            [[p['workload'], f"{p['measured_points']}/{p['population_points']}",
              'null' if p['scoped_spec_log_contribution'] is None else f"{p['scoped_spec_log_contribution']:+.12f}"]
             for p in workloads['workloads']])
        out += '全部逐点贡献如下；正数是收益，负数是退化，贡献单位为 suite log-speedup。\n\n'
        out += table(['切片', 'before CPI', 'after CPI', '切片 speedup', 'signed log贡献'],
            [[p['id'], f"{p['before_cpi']:.9f}", f"{p['after_cpi']:.9f}", percent(p['speedup']), f"{p['spec_log_contribution']:+.12f}"]
             for p in sorted(d['contributions'], key=lambda p: p['spec_log_contribution'])])
        out += table(['xs-perf 调用回执', '退出码'], [[str(Path(p).relative_to(ROOT)), load(p)['returncode']] for p in d['tool_receipts']])
        hot = load(paths(v)[0] / 'diagnostics/hotspot_evidence.json')
        out += table(['Top-2切片', '缓存层级', 'OFF demand MPKI', 'ON demand MPKI'],
            [[p['id'], level, f"{p['sides']['baseline']['demand_mpki'][level]:.9f}",
              f"{p['sides']['candidate']['demand_mpki'][level]:.9f}"] for p in hot['points'] for level in ('l2', 'l3')])
        out += '贡献最低的两个关键点的实际 ROI 样本归因（份额为各自分母的百分比，事件/原因可能重叠）：\n\n'
        sample_rows = []
        for point in hot['points']:
            for category in ('tea_shares', 'dip_shares'):
                a, b = [point['sides'][label][category] for label in ('baseline', 'candidate')]
                for metric in a:
                    sample_rows.append([point['id'], category, metric, f"{a[metric]*100:.6f}%", f"{b[metric]*100:.6f}%"])
        out += table(['切片', '采样器', 'state/event/cause', 'OFF份额', 'ON份额'], sample_rows)
    out += ('profile_report 和 analyze_dip 对贡献最低的两个关键点读取实际原件；具体 state/PC/分母见各 diagnostics 子目录。TEA/DIP 是采样归因，不直接等同可省周期。demand MPKI 沿用 GEM5 命令分类；下层转发预取可能成为普通 read，不能把该字段等同纯 CPU demand 请求。未采集逐请求 PrefetchTrace 时，生命周期/污染因果结论保持未知，不能由 pfUseful 或 Request 标志单独证明。\n\n')
    out += '## 证据驱动适配与三态对照\n\n'
    out += f"v2 选择 `{proposal['next_target']}`，复用相同 binary、OFF 与 v1 Control，仅切换应用层级。无新的 C++ diff，code_effects 共享真实实现证据。\n\n假设：{narrative['hypothesis']}\n\n反证：{narrative['refutation']}\n\n"
    out += '\n'.join('- ' + e for e in narrative['observations']) + '\n\n'
    out += table(['Baseline/Control → Candidate', '共同点数', '边际 ΔSPEC06', '边际 ΔSPECint', '边际 ΔSPECfp'],
        [[t['before'] + ' → ' + t['after'], t['points'], percent(t['metrics']['delta_spec06']), percent(t['metrics']['delta_specint']), percent(t['metrics']['delta_specfp'])] for t in summary['transitions']])
    out += 'mcf 前四项是预先声明的相对 v1 减少预测；其余行保留替代解释，未承诺变化方向。\n\n'
    out += table(['点', '原生指标/分母', 'Baseline', 'v1 Control', 'v2 Candidate', '预测吻合'],
        [[r['id'], r['metric'], r['baseline'], r['control'], r['candidate'], r['matched']]
         for r in summary['adaptation_checks']['rows']])
    out += '## 数据库回写与论文 claim 审核\n\n'
    out += table(['检查', '实值'], [[k, json.dumps(v, ensure_ascii=False)] for k, v in summary['database_audit'].items()])
    out += f"代码 change_id=`{summary['source_change_id']}`。code_effects 每条引文由复用工具在真实文件 diff 中逐字校验；它证明来源，机制解释仍须结合计数器。run_transitions 将正负案例、覆盖与配置变化关联到真实代码。query Hawkeye 已检索回本次论文条目和效果。\n\n"
    out += ('论文声称敏感子集单核较 LRU +8.4%、LLC misses −17%，不是本机29BM全套结果；CPU、容量、编译器、输入、warmup/ROI 均不同。四核及 CACTI 能耗未测。paper_claim_audits 的对应实测值保留 null，以 different_conditions_not_directly_measured 标注；本机实测在独立口径表中报告。\n\n')
    out += '## 独立审计、复现与后续\n\n'
    out += table(['使用节点', '本任务 GEM5 残留', '本任务 worker 残留'],
        [[p['node'], len(p['task_pids']), len(p['task_worker_pids'])] for p in summary['resource_audit']['nodes']])
    cleanup = load(EXPERIMENT / 'cleanup.json')
    out += table(['构建目录', '已清理对象文件', '对象逻辑字节', '目录分配字节 before→after'],
        [[p['build_root'], p['object_files'], p['logical_object_bytes'],
          f"{p['allocated_tree_bytes_before']}→{p['allocated_tree_bytes_after']}"] for p in cleanup['records']])
    out += '保留 gem5.fast、GTest、依赖库、源码补丁、构建回执和原始测量。对象字节数与文件系统分配字节分别记账。\n\n'
    out += ('独立程序审计见 audit_verdict.json，各变体原始审计与 funnel 每层审计均保留。'
        '四角色独立审阅见 independent_review.json。' +
        (f"审阅通过={review_passed}。" if review_passed is not None else '最终只读角色审阅待执行。') + '\n\n')
    out += ('raw stats/log/INI、launch、seed驱动、closure 和 TEA/DIP 保存在运行目录；所有性能数字可从 eval_ledger.json 与规范 profile 复算。每点及数据来源 SHA 在审计内；原 DB 哈希不变。源码、测试、规格和报告进入独立仓库；独立 GEM5 分支及其 base 在 impl_manifest、port_manifest 中保留。\n\n'
        '后续先依据已测层级差异设计单机制实验，再考虑 prefetch/no-PC 学习分离、13位对照或采样覆盖调整；每次改变二进制都重新运行同源 OFF/Control。单点或子集收益只支持继续验证，不能默认采纳。需要硬件结论时增加综合/存储端口/关键路径与能耗实验，未测值继续为 null。\n')
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    (ROOT / 'docs').mkdir(exist_ok=True)
    REPORT.write_text(out)
    (ROOT / 'docs/mvp_hawkeye_report.md').write_text(out)


def xs_perf_report():
    proposal = load(EXPERIMENT / 'adaptation_proposal.json')
    spec = dict(title='Hawkeye Full 实测归因与适配',
        context='Same-binary OFF / v1 control / v2 candidate; subset scopes remain estimates.',
        evidence=[dict(id=v, summary=str(paths(v)[0] / 'diagnostics/diagnosis.json'),
                       audit=str(paths(v)[0] / 'audit_verdict.json')) for v in ('v1', 'v2')],
        sections=dict(performance='各诊断 summary 的 metrics、scope 和 contributions 为实测口径。',
            bottleneck='见实际 profile_report/analyze_dip 输出；采样归因与原生计数分别记账。',
            problem=proposal['hypothesis'], solution='v2仅改变Hawkeye应用层级：'+proposal['next_target'],
            validation=proposal['refutation']),
        iterations=[dict(title='v1→v2', phenomenon=proposal['hypothesis'],
            evidence=proposal['evidence'], change=proposal['next_target'],
            question=proposal['refutation'])], limitations='未测物理PPA与缺少逐请求trace的预取污染因果均为null；不自动采纳。')
    path = EXPERIMENT / 'xs_perf_report_spec.json'
    save(path, spec)
    receipt = diagnostics.tool('report', ['--spec', path, '--output', RUNTIME / ('xs-perf-insight-report-' + str(time.time_ns()))],
                               EXPERIMENT / 'xs_perf_report_receipt.json')
    if receipt['returncode']:
        raise ValueError('xs-perf reporting bridge failed: ' + receipt['stderr'])


def ensure_cleanup(node=None):
    if node is None:
        if not runner.NODES:
            raise ValueError('Configure an allowed node before cleanup')
        node = runner.NODES[0]
    if node in runner.FORBIDDEN_NODES or node not in runner.NODES:
        raise ValueError(f'Node {node!r} is forbidden or not in permitted compute pool')
    path = EXPERIMENT / 'cleanup.json'
    if not path.exists():
        script = ROOT / 'scripts/cleanup_build_objects.py'
        remote = RUNTIME / script.name
        subprocess.run(['rsync', '-a', '-e', shlex.join(runner.SSH), str(script),
                        node + ':' + str(remote)], check=True)
        command = ['env', 'PYTHONDONTWRITEBYTECODE=1', 'TMPDIR=' + str(RUNTIME),
                   'python3', str(remote), '--apply']
        result = subprocess.run([*runner.SSH, node, shlex.join(command)],
                                check=True, capture_output=True, text=True)
        save(path, json.loads(result.stdout))
    if load(path)['applied'] is not True:
        raise ValueError('Build cleanup has not completed')


def finalize():
    summary = collect()
    ensure_cleanup()
    xs_perf_report()
    render(summary)
    review_path = EXPERIMENT / 'independent_review.json'
    inputs = [DATABASE, REPORT, ROOT / 'docs/mvp_hawkeye_report.md',
        Path(__file__), ROOT / 'scripts/cleanup_build_objects.py', ROOT / 'baselines/registry.json',
        *[paths(v)[i] for v in ('off', 'v1', 'v2') for i in (1, 2)],
        *[paths(v)[0] / 'diagnostics' / name for v in ('v1', 'v2')
          for name in ('diagnosis.json', 'hotspot_evidence.json', 'workload_contributions.json')],
        *[EXPERIMENT / name for name in ('mvp_summary.json', 'source_commits.json',
            'paper_spec.json', 'adaptation_proposal.json', 'adaptation_narrative_zh.json',
            'adaptation_checks.json', 'resource_audit.json', 'database_audit.json', 'code_analysis.json', 'cleanup.json')]]
    snapshot = {str(path): sha256(path) for path in inputs}
    save(EXPERIMENT / 'audit_input_snapshot.json', snapshot)
    context = (f'Perform final independent read-only audit of {EXPERIMENT}, {REPORT}, '
            f'{DATABASE}, and actual linked stats/log/INI/build/launch evidence. Do not modify files, '
            'SSH, compile or simulate. Recompute all suite/tier scores and log contribution conservation '
            'from raw denominators and canonical weights; check same binary/REF/INI allowlist, OFF '
            'functional equivalence, DiffTest, exact coverage and zero repeated launches, immutable source DB '
            'and original 18 table rows, real code-effect quotes, scopes and null claims. Check report numbers '
            'against JSON. Report concrete unresolved errors only; acknowledged unmeasured quantities are '
            'limitations. Subsets never receive full signoff, and agent_auto_accept stays false. '
            'Return passed=false for material evidence/implementation errors. Earlier static defects and '
            'their fixed regression tests are in agents/hawkeye-code-auditor under the runtime root.')
    context += (' Inputs are frozen by audit_input_snapshot.json; verify its hashes. '
                'Only the final review-status text is rendered after your result; measured values stay frozen.')
    review = orchestrator.call_agent('independent_auditor', context, ROOT,
        RUNTIME / 'agents' / ('final-independent-auditor-' + str(time.time_ns())), REVIEW_SCHEMA)
    save(review_path, review)
    changed = [path for path, expected in snapshot.items() if sha256(path) != expected]
    review = load(review_path)
    passed = review['status'] == 'completed' and review['passed'] and not review['errors'] and not changed
    errors = review['errors'] + ([] if review['status'] == 'completed' else ['Independent role did not complete'])
    errors += ['Audit input changed during review: ' + path for path in changed]
    verdict = dict(schema_version=1, paper_id=summary['paper_id'],
        baseline_run_id=summary['variants']['off']['run_id'], candidate_run_id=summary['variants']['v2']['run_id'],
        passed=passed, full_signoff=summary['full_signoff'] and passed,
        checks=dict(all_variant_raw_audits=True, database_integrity=True,
                    source_db_unchanged=summary['database_audit']['source_db_unchanged'],
                    compute_task_processes_closed=summary['resource_audit']['passed'],
                    review_inputs_unchanged=not changed,
                    independent_role=passed, auto_accept_disabled=True),
        evidence=[str(EXPERIMENT / 'mvp_summary.json'), str(review_path),
                  str(EXPERIMENT / 'audit_input_snapshot.json')], errors=errors, agent_auto_accept=False)
    save(EXPERIMENT / 'audit_verdict.json', verdict)
    render(summary, verdict['passed'])
    save(EXPERIMENT / 'audit_report_binding.json', dict(reviewed_inputs=snapshot,
        final_reports={str(path): sha256(path) for path in (REPORT, ROOT / 'docs/mvp_hawkeye_report.md')},
        performance_inputs_unchanged=not changed, agent_auto_accept=False))
    if not verdict['passed']:
        raise ValueError('Independent final audit requires correction: ' + str(verdict['errors']))
    return summary
