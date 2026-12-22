"""Parameter-driven paper stages using the existing measured-evidence contracts."""

from itertools import combinations
import os
from pathlib import Path
import re
import subprocess

from . import auditor, diagnostics, evaluation, orchestrator, paper_report, runner, baseline as mainline, profile
from .common import ROOT, digest, environment, load, save, sha256
from .schemas import validate
from . import comparison, inputs, library


def _config(experiment):
    config = load(experiment) if isinstance(experiment, (str, Path)) else dict(experiment)
    library.validate_options(config)
    for key in ('paper_id', 'title'):
        if not config.get(key):
            raise ValueError('Missing required field / 缺少必填项: ' + key)
    if Path(config['paper_id']).name != config['paper_id'] or config['paper_id'] in ('.', '..'):
        raise ValueError('paper_id must be a directory name')
    config.setdefault('subsystem', 'auto')
    config.setdefault('experiment_dir', 'experiments/' + config['paper_id'])
    config.setdefault('target', 'gem5')
    config['comparison_mode'] = comparison.mode(config)
    if config['target'] not in ('gem5', 'rtl'):
        raise ValueError('target must be gem5 or rtl')
    config.setdefault('use_history_db', False)
    if not isinstance(config['use_history_db'], bool):
        raise ValueError('use_history_db must be true or false')
    config.setdefault('baseline_variant', 'off')
    variants = {config['baseline_variant']: dict(args=[], declared_config_changes=[], observer_counters=[])}
    for name, settings in config.get('variants', {}).items():
        variants[name] = dict(args=settings) if isinstance(settings, list) else dict(settings)
        for key in ('args', 'declared_config_changes', 'observer_counters'):
            variants[name].setdefault(key, [])
    config['variants'] = variants
    config.setdefault('nodes', list(runner.NODES))
    config.setdefault('max_jobs', runner.MAX_POOL_JOBS)
    config.setdefault('baseline_policy', 'latest_mainline')
    if config['baseline_policy'] not in ('latest_mainline', 'explicit_ledger'):
        raise ValueError('Unknown baseline policy')
    config.setdefault('common_args', [])
    config.setdefault('config_script', environment().get('XS_CONFIG_SCRIPT'))
    config.setdefault('query', config['title'])
    if any(n in runner.FORBIDDEN_NODES or n not in runner.NODES for n in config['nodes']):
        raise ValueError('Nodes must belong to the permitted runner pool')
    for name in config['variants']:
        if not name or Path(name).name != name or name in ('.', '..'):
            raise ValueError('Variant names must be directory names')
    if config.get('agent_auto_accept', False) is not False:
        raise ValueError('agent_auto_accept must remain false')
    config['agent_auto_accept'] = False
    env = environment()
    for key in ('dataset', 'baseline_ledger', 'baseline_impl', 'worktree', 'build_info'):
        if not config.get(key) and env.get('XS_' + key.upper()):
            config[key] = env['XS_' + key.upper()]
    for key in ('experiment_dir', 'dataset', 'baseline_ledger', 'baseline_impl', 'worktree', 'build_info', 'history_db'):
        if config.get(key):
            config[key] = str((ROOT / Path(config[key]).expanduser()).resolve())
    return config


def _portable(path):
    """Store filesystem paths relative to the repository, including local inputs."""
    return os.path.relpath((ROOT / Path(path).expanduser()).resolve(), ROOT)


def _paths(config, variant):
    folder = Path(config['experiment_dir']) / variant
    return folder, folder / 'eval_ledger.json', folder / 'impl_manifest.json'


def init_paper(config):
    supplied = load(config) if isinstance(config, (str, Path)) else dict(config)
    if supplied.get('input') or supplied.get('paper'):
        supplied = inputs.normalize(supplied, ROOT)
    else:
        supplied.pop('_input_base', None)
        supplied.pop('_input_bases', None)
    config = _config(supplied)
    if config['target'] == 'rtl':
        from .rtl_migration import init
        return init(dict(supplied, paper_id=config['paper_id'], title=config['title']))
    experiment = Path(config['experiment_dir'])
    stored = dict(supplied, paper_id=config['paper_id'], title=config['title'],
                  subsystem=config['subsystem'], experiment_dir=_portable(experiment),
                  use_history_db=config['use_history_db'], baseline_policy=config['baseline_policy'],
                  comparison_mode=config['comparison_mode'], agent_auto_accept=False)
    if 'variants' in supplied:
        stored['variants'] = config['variants']
    if not config['use_history_db']:
        stored.pop('history_db', None)
    for key in ('worktree', 'dataset', 'baseline_ledger', 'baseline_impl', 'build_info', 'history_db'):
        if stored.get(key):
            stored[key] = _portable(config[key])
    experiment.mkdir(parents=True, exist_ok=False)
    library.attach(stored, experiment, ROOT)
    save(experiment / 'experiment.json', stored)
    spec = dict(schema_version=1, paper_id=config['paper_id'], title=config['title'],
        venue_year='', authors=[], sources=[stored['paper']] if stored.get('paper') else [],
        target_subsystem=config['subsystem'],
        observations=[], hypothesis='', expected_signals=[], stress_points=[], guard_points=[],
        hardware_bits={'complete_hardware_bits': None}, claims={},
        declared_config_changes=sorted({p for v in config['variants'].values()
                                       for p in v.get('declared_config_changes', [])}),
        agent_auto_accept=False)
    spec.update(input_kind=config.get('input_kind', 'paper'), source_ref=stored.get('source_ref', {}),
                problem_statement=config.get('problem_statement', config.get('goal', '')),
                acceptance_criteria=config.get('acceptance_criteria', []), code_changes=config.get('code_changes', []))
    spec.update(config.get('paper_spec', {}))
    save(experiment / 'paper_spec.json', validate('paper_spec', spec))
    # Stable receipts let AI add candidate variants after reading the paper.
    plan = [
        ('spec', [dict(path='paper_spec.json', contract='paper_spec'), dict(path='spec_receipt.json')]),
        ('freeze', [dict(path='freeze_receipt.json')]),
        ('gate1', [dict(path='gate1_audit.json', contract='audit_verdict')]),
        ('evaluate', [dict(path='evaluate_receipt.json')]),
        ('diagnose', [dict(path='diagnose_receipt.json')]),
        ('finalize', [dict(path='audit_verdict.json', contract='audit_verdict')]),
    ]
    for _, evidence in plan:
        for item in evidence:
            item['path'] = _portable(experiment / item['path'])
    stages = [dict(name=name, commands=[['python3', '-m', 'xs_paper_flow', 'paper-stage',
                '--experiment', _portable(experiment / 'experiment.json'), action]], evidence=evidence)
              for name, (action, evidence) in zip(
                  (s for s in orchestrator.STAGES if s != 'adaptation'), plan)]
    stages[-1]['allow_subset_report'] = True
    save(experiment / 'flow_config.json', dict(workspace='.', require_spec_approval=False,
                                             stages=stages))
    if config['use_history_db']:
        prior(config)
    return dict(experiment=str(experiment / 'experiment.json'),
                flow_config=str(experiment / 'flow_config.json'), agent_auto_accept=False)


def start(request):
    request = inputs.normalize(request, ROOT)
    if not request.get('paper_id'):
        request['paper_id'] = re.sub(r'[^\w-]+', '-', request['title'].lower()).strip('-_') or 'paper-' + digest(request['input'])[:8]
    result = init_paper(request)
    if request.get('target') == 'rtl':
        return result
    config = load(result['experiment'])
    experiment = Path(result['experiment']).parent
    task = f'''# 实验任务：{config['title']}

来源：{config['paper']}
{inputs.task_context(config)}
对比模式：{comparison.mode(config)}
目标与约束：{config.get('goal') or '根据来源制定可证伪目标和实验预算'}
实验配置：{_portable(experiment / 'experiment.json')}

{library.handoff(config, ROOT)}

按 prompts/ai_entrypoint.md 执行对应输入类型的任务，保留正确性、收益与代价证据。
实施前执行 `xs-paper-flow baseline --experiment {_portable(experiment / 'experiment.json')} --repository <upstream-checkout>`；
默认选择远端默认主线并冻结实际 SHA。后续构建使用该回执的 revision，不在每轮刷新。
补齐环境与候选后可执行：

```bash
xs-paper-flow flow --config {_portable(experiment / 'flow_config.json')} --state {_portable(experiment / 'flow_state.json')} --explore
```

诊断自动生成 paper_report.md。将设计取舍、原因和下一步写在自动区之后，HTML 按需补充。
未达预期时根据正负贡献和触发证据决定如何改进。正式 CI 原件到齐后再完成验收。
模板未完成；只有 off 时先补候选。命令所需字段与测量契约见 docs/usage.md。
'''
    (experiment / 'ai_task.md').write_text(task)
    return dict(result, ai_task=str(experiment / 'ai_task.md'))


def spec(config):
    experiment = Path(config['experiment_dir'])
    validate('paper_spec', load(experiment / 'paper_spec.json'))
    result = dict(passed=True, contract='paper_spec', agent_auto_accept=False)
    save(experiment / 'spec_receipt.json', result)
    return result


def prior(config):
    from . import kb_bridge
    subsystem = None if config['subsystem'] == 'auto' else config['subsystem']
    context = kb_bridge.build_prior_context(config['query'], subsystem,
        config.get('files'), config.get('history_db'))
    save(Path(config['experiment_dir']) / 'history_prior.json', context)
    return context


def prepare_baseline(experiment, repository=None, remote=None, ref=None):
    config = _config(experiment)
    repository = repository or config.get('worktree')
    if not repository:
        raise ValueError('Specify the upstream repository checkout via --repository')
    return mainline.prepare(repository, Path(config['experiment_dir']) / 'baseline_receipt.json',
                            remote or config.get('baseline_remote'), ref or config.get('baseline_ref'))


def frozen_inputs(config):
    """Bind immutable inputs, not progress receipts or changing output paths."""
    experiment = Path(config['experiment_dir'])
    data = load(config['dataset'])
    relevant = {k: config.get(k) for k in (
        'paper_id', 'target', 'baseline_variant', 'variants', 'common_args',
        'config_script', 'baseline_policy', 'worktree')}
    # Preserve historical same-binary fingerprints and resumable flow state.
    if comparison.mode(config) == 'cross_binary':
        relevant['comparison_mode'] = 'cross_binary'
    result = dict(config_sha256=digest(relevant), dataset_sha256=sha256(config['dataset']),
                profile_policy_sha256=profile.identity(data),
                baseline_ledger_sha256=sha256(config['baseline_ledger']),
                spec_sha256=sha256(experiment / 'paper_spec.json'),
                build_info_sha256=sha256(config['build_info']),
                baseline_receipt_sha256=sha256(experiment / 'baseline_receipt.json')
                    if (experiment / 'baseline_receipt.json').is_file() else None)
    if comparison.mode(config) == 'cross_binary':
        result['baseline_impl_sha256'] = sha256(config['baseline_impl'])
    return result


def freeze(config):
    info = load(config['build_info'])
    receipt = load(info['build_receipt'])
    if not receipt['complete'] or receipt['unit_build']['returncode'] or any(t['returncode'] for t in receipt['unit_tests']):
        raise ValueError('A successful build and production unit tests are required')
    initial = validate('eval_ledger', load(config['baseline_ledger']))
    mode = comparison.mode(config)
    baseline_impl = None
    if mode == 'cross_binary':
        if not config.get('baseline_impl'):
            raise ValueError('cross_binary requires an independent baseline_impl')
        baseline_impl = validate('impl_manifest', load(config['baseline_impl']))
        if (baseline_impl['identity'] != initial['identity'] or baseline_impl['parameter_args'] != initial['parameter_args']
                or baseline_impl['declared_config_changes'] != initial['declared_config_changes']
                or Path(baseline_impl['worktree']).resolve() == Path(config['worktree']).resolve()):
            raise ValueError('cross_binary baseline_impl must bind the frozen ledger and use a separate worktree')
        if info.get('base_git_sha') != initial['identity']['source_base_git_sha']:
            raise ValueError('cross_binary build must use the same source_base_git_sha')
        settings = config['variants'][config['baseline_variant']]
        if (config['common_args'] + settings['args'] != initial['parameter_args']
                or settings['declared_config_changes'] != initial['declared_config_changes']):
            raise ValueError('cross_binary baseline settings must match the frozen ledger')
    identity = dict(initial['identity'])
    if config['baseline_policy'] == 'latest_mainline':
        pin_file = Path(config['experiment_dir']) / 'baseline_receipt.json'
        if not pin_file.is_file():
            raise ValueError('Resolve and freeze latest mainline before implementation: xs-paper-flow baseline')
        pin = load(pin_file)
        revision = pin['revision']
        if initial['identity']['git_sha'] != revision or info.get('base_git_sha') != revision:
            raise ValueError('Build and original OFF ledger must use the frozen mainline revision')
        subprocess.run(['git', '-C', config['worktree'], 'merge-base', '--is-ancestor',
                        revision, info['git_sha']], check=True)
        identity['source_base_git_sha'] = revision
    inputs = frozen_inputs(config)
    binding = Path(config['experiment_dir']) / 'frozen_inputs.json'
    if binding.exists() and load(binding) != inputs:
        raise ValueError('Frozen inputs changed; create a new experiment/round instead of overwriting evidence')
    if config['baseline_policy'] == 'latest_mainline':
        from .common import check_population
        check_population(load(config['dataset']), initial['identity']['profile_sha256'])
    script_name = config['config_script'] or info.get('config_script')
    if not script_name:
        original = Path(initial['identity']['config_script']).resolve()
        upstream_root = Path(mainline.git(original.parent, 'rev-parse', '--show-toplevel'))
        script_name = str(original.relative_to(upstream_root))
    script = (Path(config['worktree']) / script_name).resolve()
    if not script.is_relative_to(Path(config['worktree']).resolve()):
        raise ValueError('Select a config script within the isolated implementation worktree')
    identity.update(git_sha=info['git_sha'], binary=info['binary'], binary_sha256=sha256(info['binary']),
                    config_script=str(script), config_script_sha256=sha256(script))
    if mode == 'cross_binary' and not comparison.compatible(initial['identity'], identity, mode):
        raise ValueError('cross_binary requires identical source base, REF, config script, profile and restorer')
    dataset = load(config['dataset'])
    for variant, settings in config['variants'].items():
        folder, ledger_path, impl_path = _paths(config, variant)
        if mode == 'cross_binary' and variant == config['baseline_variant']:
            impl = dict(baseline_impl, paper_id=config['paper_id'], variant=variant, comparison_mode=mode)
            ledger = dict(initial, paper_id=config['paper_id'], variant=variant, comparison_mode=mode)
            if ledger_path.exists() and load(ledger_path) != ledger:
                raise ValueError('Frozen cross_binary baseline ledger changed')
            save(ledger_path, validate('eval_ledger', ledger))
            save(impl_path, validate('impl_manifest', impl))
            continue
        args = config['common_args'] + settings.get('args', [])
        allowed = settings.get('declared_config_changes', [])
        impl = dict(schema_version=1, paper_id=config['paper_id'], variant=variant,
            worktree=config['worktree'], identity=identity, build_receipt=info['build_receipt'],
            source_patch=info['source_patch'], source_patch_sha256=sha256(info['source_patch']),
            parameter_args=args, declared_config_changes=allowed,
            hardware_bits={'complete_hardware_bits': None},
            tests={'production_unit_tests': info['build_receipt']}, agent_auto_accept=False)
        if mode == 'cross_binary':
            impl['comparison_mode'] = mode
        validate('impl_manifest', impl)
        if ledger_path.exists():
            existing = validate('eval_ledger', load(ledger_path))
            if any(existing[k] != profile.measurement(dataset)[k] for k in profile.DEFAULT_MEASUREMENT) or existing['tiers'] != runner.tier_plan(dataset):
                raise ValueError('Existing measurements use a different evaluation policy')
            if any(existing[k] != impl[k] for k in ('paper_id', 'variant', 'identity', 'parameter_args', 'declared_config_changes')):
                raise ValueError('Existing measurements belong to another configuration; use a distinct variant')
            if existing.get('comparison_mode', 'same_binary') != mode:
                raise ValueError('Existing measurements use a different comparison_mode')
        else:
            save(ledger_path, runner.new_ledger(config['paper_id'], variant, identity, dataset, args, allowed, comparison_mode=mode))
        save(impl_path, impl)
    save(binding, inputs)
    return dict(status='frozen', variants=list(config['variants']), comparison_mode=mode, agent_auto_accept=False)


def _cross_baseline_consistency(config):
    frozen = dict(load(config['baseline_ledger']), paper_id=config['paper_id'],
                  variant=config['baseline_variant'], comparison_mode='cross_binary')
    if load(_paths(config, config['baseline_variant'])[1]) != frozen:
        raise ValueError('Frozen cross_binary baseline ledger changed')


def gate1(config):
    experiment = Path(config['experiment_dir'])
    spec = validate('paper_spec', load(experiment / 'paper_spec.json'))
    dataset = load(config['dataset'])
    base = config['baseline_variant']
    base_folder, base_path, base_impl = _paths(config, base)
    mode = comparison.mode(config)
    baseline = (load(base_path) if mode == 'cross_binary' else
                runner.evaluate(base_path, dataset, 3, config['nodes'], config['max_jobs']))
    verdict = auditor.audit(baseline, baseline, dataset, baseline['population'], [],
                            load(base_impl), load(base_impl), comparison_mode=mode)
    save(base_folder / 'audit_verdict.json', verdict)
    if mode == 'cross_binary':
        frozen = dict(load(config['baseline_ledger']), paper_id=config['paper_id'], variant=base, comparison_mode=mode)
        equivalence = dict(comparison_mode=mode, comparison_kind='frozen_baseline_ledger_consistency',
            baseline_run_id=frozen['run_id'], candidate_run_id=baseline['run_id'],
            frozen_ledger_sha256=sha256(config['baseline_ledger']),
            copied_ledger_sha256=sha256(base_path), passed=baseline == frozen, agent_auto_accept=False)
    else:
        equivalence = auditor.off_equivalence(load(config['baseline_ledger']), baseline, baseline['population'])
        equivalence['comparison_mode'] = mode
    save(base_folder / 'functional_equivalence.json', equivalence)
    if not verdict['passed'] or not verdict['full_signoff'] or not equivalence['passed']:
        raise ValueError('Full baseline audit / frozen-baseline equivalence failed (' + mode + ')')
    results = {}
    for variant, settings in config['variants'].items():
        if variant == base:
            continue
        folder, path, impl_path = _paths(config, variant)
        points = list(dict.fromkeys(spec['stress_points'] + spec['guard_points'])) or load(path)['tiers']['1']
        candidate = runner.evaluate(path, dataset, 1, config['nodes'], config['max_jobs'], points)
        scoped_candidate = evaluation.subset(candidate, points)
        scoped_candidate['summary'] = diagnostics.score(dataset, baseline, scoped_candidate, comparison_mode=mode)[0]
        verdict = auditor.audit(baseline, scoped_candidate, dataset, points,
            settings.get('declared_config_changes', []), load(base_impl), load(impl_path), comparison_mode=mode)
        activity = {}
        for name in settings.get('observer_counters', []):
            values = []
            for point in candidate['points']:
                if point['id'] in points and point['status'] == 'success':
                    counters = runner.parse_stats(point['stats'])
                    values.extend(v for k, v in counters.items() if v is not None and (k == name or k.endswith('.' + name)))
            activity[name] = sum(values) if values else None
        verdict['checks']['declared_observers_active'] = all(v is not None and v > 0 for v in activity.values())
        if not verdict['checks']['declared_observers_active']:
            verdict.update(passed=False, full_signoff=False)
            verdict['errors'].append('Declared observer counters did not trigger')
        save(folder / 'gate1_observers.json', dict(counters=activity,
             passed=verdict['checks']['declared_observers_active'], agent_auto_accept=False))
        save(folder / 'gate1_audit.json', validate('audit_verdict', verdict))
        if not verdict['passed']:
            raise ValueError('Gate1 failed: ' + str(verdict['errors']))
        results[variant] = verdict
    return results


def evaluate(config):
    _, base_path, base_impl = _paths(config, config['baseline_variant'])
    results = {}
    for variant, settings in config['variants'].items():
        if variant == config['baseline_variant']:
            continue
        folder, path, impl = _paths(config, variant)
        spec = load(Path(config['experiment_dir']) / 'paper_spec.json')
        spec['declared_config_changes'] = settings.get('declared_config_changes', [])
        results[variant] = evaluation.funnel(spec, config['dataset'], base_path, base_impl,
            path, impl, folder / 'funnel', config['nodes'], config['max_jobs'], comparison_mode=comparison.mode(config))
    return results


def diagnose(config):
    experiment = Path(config['experiment_dir'])
    spec, dataset = load(experiment / 'paper_spec.json'), load(config['dataset'])
    baseline = load(_paths(config, config['baseline_variant'])[1])
    results, contexts = {}, {}
    for variant in config['variants']:
        if variant == config['baseline_variant']:
            continue
        folder, path, _ = _paths(config, variant)
        result = diagnostics.diagnose(spec, dataset, baseline, load(path), folder / 'diagnostics',
                                      use_xs_perf=config.get('use_xs_perf'), comparison_mode=comparison.mode(config))
        results[variant] = result
        if config.get('use_history_db') is True:
            from . import kb_bridge
            subsystem = None if config['subsystem'] == 'auto' else config['subsystem']
            context = kb_bridge.build_diagnosis_context(result, subsystem, config['query'],
                                                       config.get('history_db'))
            save(folder / 'diagnostics/diagnosis_history_context.json', context)
            contexts[variant] = context
    if config.get('use_history_db') is True:
        save(experiment / 'diagnosis_history_context.json', dict(variants=contexts, agent_auto_accept=False))
    save(experiment / 'report_context.json', dict(suite_name=dataset.get('suite_name', 'Benchmark suite')))
    paper_report.write_report(experiment / 'paper_report.md',
        paper_report.markdown(dict(config, suite_name=dataset.get('suite_name', 'Benchmark suite')), spec, results, len(baseline['population'])))
    return results


def adapt(config):
    # All adaptations are declared variants; their measured evidence is reviewable.
    result = dict(variants={v: load(_paths(config, v)[0] / 'diagnostics/diagnosis.json')
                           for v in config['variants'] if v != config['baseline_variant']},
                  agent_auto_accept=False)
    save(Path(config['experiment_dir']) / 'adaptation.json', result)
    return result


def finalize(config):
    experiment = Path(config['experiment_dir'])
    dataset = load(config['dataset'])
    ledgers = {v: validate('eval_ledger', load(_paths(config, v)[1])) for v in config['variants']}
    impls = {v: validate('impl_manifest', load(_paths(config, v)[2])) for v in config['variants']}
    base = config['baseline_variant']
    variants, audits, results = {}, {}, {}
    for variant, ledger in ledgers.items():
        folder, _, _ = _paths(config, variant)
        names = [p['id'] for p in ledger['points'] if p['status'] == 'success']
        metrics, rows, _ = diagnostics.score(dataset, ledgers[base], ledger, comparison_mode=comparison.mode(config))
        if variant != base:
            results[variant] = dict(metrics=metrics, contributions=rows,
                baseline_run_id=ledgers[base]['run_id'], candidate_run_id=ledger['run_id'])
        # Final scope also includes Gate1 points outside the last funnel tier.
        scoped_ledger = dict(ledger, summary=metrics)
        verdict = auditor.audit(ledgers[base], scoped_ledger, dataset, names,
            config['variants'][variant].get('declared_config_changes', []), impls[base], impls[variant],
            comparison_mode=comparison.mode(config))
        save(folder / 'audit_verdict.json', verdict)
        audits[variant] = verdict
        funnel = folder / 'funnel/funnel.json'
        variants[variant] = dict(run_id=ledger['run_id'], measured_points=len(names),
            population_points=len(ledger['population']), successful_points=len(names),
            failed_points=sum(p['status'] == 'failed' for p in ledger['points']),
            unique_gem5_jobs=len(set(ledger['launches'])),
            duplicate_gem5_jobs=len(ledger['launches']) - len(set(ledger['launches'])),
            local_full_coverage=verdict['full_signoff'], ci_verified=False, full_signoff=False, metrics=metrics,
            tiers=load(funnel)['tiers'] if funnel.exists() else [],
            allocated_single_core_hours=sum(p['wall_seconds'] for p in ledger['points']) / 3600
                if all(p['wall_seconds'] is not None for p in ledger['points']) else None)
    transitions = []
    ordered = [base, *[v for v in ledgers if v != base]]
    for a, b in combinations(ordered, 2):
        names = sorted({p['id'] for p in ledgers[a]['points'] if p['status'] == 'success'} &
                       {p['id'] for p in ledgers[b]['points'] if p['status'] == 'success'})
        metrics = evaluation.marginal(dataset, ledgers[base], ledgers[a], ledgers[b], names,
                                      comparison_mode=comparison.mode(config))
        transitions.append(dict(before=a, after=b, common_scope_points=names, points=len(names), metrics=metrics))
    full = all(a['passed'] and a['full_signoff'] for a in audits.values())
    # A completed local measurement is not a verified CI run. No implicit acceptance.
    ci_verified = False
    best = paper_report.best_variant(results) if all(a['passed'] for a in audits.values()) else None
    summary = dict(paper_id=config['paper_id'], title=config['title'], subsystem=config['subsystem'],
        input_kind=config.get('input_kind', 'paper'), source_ref=config.get('source_ref', {}),
        comparison_mode=comparison.mode(config),
        baseline_variant=base, identity=ledgers[base]['identity'], variants=variants,
        best_variant=best, benchmark_count=len({p['benchmark'] for p in dataset['points']}),
        transitions=transitions, local_full_coverage=full, ci_verified=ci_verified, full_signoff=False,
        verdict='pending_official_ci' if full else 'subset_only_no_full_signoff',
        agent_auto_accept=False)
    save(experiment / 'experiment_summary.json', summary)
    save(experiment / 'mvp_summary.json', summary)
    verdict = dict(schema_version=1, paper_id=config['paper_id'], baseline_run_id=ledgers[base]['run_id'],
        comparison_mode=comparison.mode(config),
        candidate_run_id=ledgers[ordered[-1]]['run_id'], passed=all(a['passed'] for a in audits.values()),
        full_signoff=False, checks={v: a['passed'] for v, a in audits.items()},
        evidence=[str(_paths(config, v)[0] / 'audit_verdict.json') for v in ledgers],
        errors=[v + ': ' + e for v, a in audits.items() for e in a['errors']], agent_auto_accept=False)
    save(experiment / 'audit_verdict.json', validate('audit_verdict', verdict))
    if not verdict['passed']:
        raise ValueError('Final audit failed: ' + str(verdict['errors']))
    paper_report.write_report(experiment / 'paper_report.md', paper_report.markdown(
        dict(config, suite_name=dataset.get('suite_name', 'Benchmark suite')), load(experiment / 'paper_spec.json'), results, len(ledgers[base]['population']), audited=True))
    return summary


STAGES = dict(spec=spec, prior=prior, freeze=freeze, gate1=gate1, evaluate=evaluate,
              diagnose=diagnose, adapt=adapt, finalize=finalize)


def run_stage(experiment, stage):
    config = _config(experiment)
    if config['target'] == 'rtl':
        from .rtl_migration import run_stage as rtl_stage
        return rtl_stage(config, stage)
    required = dict(freeze=('worktree', 'dataset', 'baseline_ledger', 'build_info'),
                    gate1=('dataset', 'baseline_ledger'), evaluate=('dataset',),
                    diagnose=('dataset',), finalize=('dataset',)).get(stage, ())
    if stage == 'freeze' and comparison.mode(config) == 'cross_binary':
        required = (*required, 'baseline_impl')
    for key in required:
        if not config.get(key) or not Path(config[key]).exists():
            raise ValueError(f'{stage}: Missing {key} / 缺少 {key}，请补齐 experiment.json 或 XS_{key.upper()} / env.json')
    if stage not in ('spec', 'prior') and len(config['variants']) < 2:
        raise ValueError('Declare at least one candidate variant / 请在 variants 中补充 v1 等候选')
    binding = Path(config['experiment_dir']) / 'frozen_inputs.json'
    if stage in ('gate1', 'evaluate', 'diagnose', 'adapt', 'finalize'):
        if not binding.is_file() or load(binding) != frozen_inputs(config):
            raise ValueError('Frozen inputs changed; do not reuse the previous stage state')
        if comparison.mode(config) == 'cross_binary':
            _cross_baseline_consistency(config)
    result = STAGES[stage](config)
    if stage in ('freeze', 'evaluate', 'diagnose'):
        save(Path(config['experiment_dir']) / (stage + '_receipt.json'), result)
    if stage == 'gate1':
        verdict = dict(next(iter(result.values())))
        verdict.update(passed=all(v['passed'] for v in result.values()),
                       full_signoff=all(v['full_signoff'] for v in result.values()),
                       checks={v: audit['passed'] for v, audit in result.items()},
                       evidence=[str(_paths(config, v)[0] / 'gate1_audit.json') for v in result],
                       errors=[e for audit in result.values() for e in audit['errors']])
        save(Path(config['experiment_dir']) / 'gate1_audit.json', validate('audit_verdict', verdict))
    return result
