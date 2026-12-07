"""Parameter-driven paper stages using the existing measured-evidence contracts."""

from itertools import combinations
from pathlib import Path

from . import auditor, diagnostics, evaluation, kb_bridge, orchestrator, runner
from .common import ROOT, load, save, sha256
from .schemas import validate


def _config(experiment):
    config = load(experiment) if isinstance(experiment, (str, Path)) else dict(experiment)
    config.setdefault('baseline_variant', 'off')
    config.setdefault('nodes', list(runner.NODES))
    config.setdefault('max_jobs', 64)
    config.setdefault('common_args', [])
    config.setdefault('config_script', 'configs/example/kmhv3.py')
    config.setdefault('query', config['title'])
    if not config['nodes'] or any(n in runner.FORBIDDEN_NODES or n not in runner.NODES for n in config['nodes']):
        raise ValueError('Nodes must belong to the permitted runner pool')
    if config['baseline_variant'] not in config['variants'] or len(config['variants']) < 2:
        raise ValueError('Declare a baseline and at least one candidate variant')
    for name in config['variants']:
        if not name or Path(name).name != name or name in ('.', '..'):
            raise ValueError('Variant names must be directory names')
    if config.get('agent_auto_accept', False) is not False:
        raise ValueError('agent_auto_accept must remain false')
    config['agent_auto_accept'] = False
    return config


def _paths(config, variant):
    folder = Path(config['experiment_dir']) / variant
    return folder, folder / 'eval_ledger.json', folder / 'impl_manifest.json'


def init_paper(config):
    config = _config(config)
    for key in ('experiment_dir', 'worktree', 'dataset', 'baseline_ledger', 'build_info'):
        config[key] = str(Path(config[key]).resolve())
    history = kb_bridge.resolve_history_db(config.get('history_db'))
    config['history_db'] = str(history) if history else config.get('history_db')
    experiment = Path(config['experiment_dir'])
    experiment.mkdir(parents=True, exist_ok=False)
    save(experiment / 'experiment.json', config)
    spec = dict(schema_version=1, paper_id=config['paper_id'], title=config['title'],
        venue_year='', authors=[], sources=[], target_subsystem=config['subsystem'],
        observations=[], hypothesis='', expected_signals=[], stress_points=[], guard_points=[],
        hardware_bits={'complete_hardware_bits': None}, claims={},
        declared_config_changes=sorted({p for v in config['variants'].values()
                                       for p in v.get('declared_config_changes', [])}),
        agent_auto_accept=False)
    spec.update(config.get('paper_spec', {}))
    save(experiment / 'paper_spec.json', validate('paper_spec', spec))
    candidates = [v for v in config['variants'] if v != config['baseline_variant']]
    plan = [
        ('prior', [dict(path=str(experiment / 'paper_spec.json'), contract='paper_spec'),
                   dict(path=str(experiment / 'history_prior.json'))]),
        ('freeze', [dict(path=str(_paths(config, v)[2]), contract='impl_manifest') for v in config['variants']]),
        ('gate1', [dict(path=str(_paths(config, v)[0] / 'gate1_audit.json'), contract='audit_verdict') for v in candidates]),
        ('evaluate', [dict(path=str(_paths(config, v)[0] / 'funnel/funnel.json')) for v in candidates]),
        ('diagnose', [dict(path=str(_paths(config, v)[0] / 'diagnostics/diagnosis.json'), contract='diagnosis') for v in candidates]),
        ('adapt', [dict(path=str(experiment / 'adaptation.json'))]),
        ('finalize', [dict(path=str(experiment / 'audit_verdict.json'), contract='audit_verdict')]),
    ]
    stages = [dict(name=name, commands=[['python3', '-m', 'xs_paper_flow', 'paper-stage',
                '--experiment', str(experiment / 'experiment.json'), action]], evidence=evidence)
              for name, (action, evidence) in zip(orchestrator.STAGES, plan)]
    stages[-1]['allow_subset_report'] = True
    save(experiment / 'flow_config.json', dict(workspace=str(ROOT), require_spec_approval=False,
                                             stages=stages))
    prior(config)
    return dict(experiment=str(experiment / 'experiment.json'),
                flow_config=str(experiment / 'flow_config.json'), agent_auto_accept=False)


def prior(config):
    context = kb_bridge.build_prior_context(config['query'], config['subsystem'],
        config.get('files'), config.get('history_db'))
    save(Path(config['experiment_dir']) / 'history_prior.json', context)
    return context


def freeze(config):
    info = load(config['build_info'])
    receipt = load(info['build_receipt'])
    if not receipt['complete'] or receipt['unit_build']['returncode'] or any(t['returncode'] for t in receipt['unit_tests']):
        raise ValueError('A successful build and production unit tests are required')
    initial = validate('eval_ledger', load(config['baseline_ledger']))
    identity = dict(initial['identity'])
    script = Path(config['worktree']) / config['config_script']
    identity.update(git_sha=info['git_sha'], binary=info['binary'], binary_sha256=sha256(info['binary']),
                    config_script=str(script), config_script_sha256=sha256(script))
    dataset = load(config['dataset'])
    for variant, settings in config['variants'].items():
        folder, ledger_path, impl_path = _paths(config, variant)
        args = config['common_args'] + settings.get('args', [])
        allowed = settings.get('declared_config_changes', [])
        impl = dict(schema_version=1, paper_id=config['paper_id'], variant=variant,
            worktree=config['worktree'], identity=identity, build_receipt=info['build_receipt'],
            source_patch=info['source_patch'], source_patch_sha256=sha256(info['source_patch']),
            parameter_args=args, declared_config_changes=allowed,
            hardware_bits={'complete_hardware_bits': None},
            tests={'production_unit_tests': info['build_receipt']}, agent_auto_accept=False)
        validate('impl_manifest', impl)
        if ledger_path.exists():
            existing = validate('eval_ledger', load(ledger_path))
            if any(existing[k] != impl[k] for k in ('paper_id', 'variant', 'identity', 'parameter_args', 'declared_config_changes')):
                raise ValueError('Existing measurements belong to another configuration; use a distinct variant')
        else:
            save(ledger_path, runner.new_ledger(config['paper_id'], variant, identity, dataset, args, allowed))
        save(impl_path, impl)
    return dict(status='frozen', variants=list(config['variants']), agent_auto_accept=False)


def gate1(config):
    experiment = Path(config['experiment_dir'])
    spec = validate('paper_spec', load(experiment / 'paper_spec.json'))
    dataset = load(config['dataset'])
    base = config['baseline_variant']
    base_folder, base_path, base_impl = _paths(config, base)
    baseline = runner.evaluate(base_path, dataset, 3, config['nodes'], config['max_jobs'])
    verdict = auditor.audit(baseline, baseline, dataset, baseline['population'], [],
                            load(base_impl), load(base_impl))
    save(base_folder / 'audit_verdict.json', verdict)
    equivalence = auditor.off_equivalence(load(config['baseline_ledger']), baseline, baseline['population'])
    save(base_folder / 'functional_equivalence.json', equivalence)
    if not verdict['passed'] or not verdict['full_signoff'] or not equivalence['passed']:
        raise ValueError('Full same-binary baseline audit / frozen-baseline equivalence failed')
    results = {}
    for variant, settings in config['variants'].items():
        if variant == base:
            continue
        folder, path, impl_path = _paths(config, variant)
        points = list(dict.fromkeys(spec['stress_points'] + spec['guard_points'])) or load(path)['tiers']['1']
        candidate = runner.evaluate(path, dataset, 1, config['nodes'], config['max_jobs'], points)
        verdict = auditor.audit(baseline, candidate, dataset, points,
            settings.get('declared_config_changes', []), load(base_impl), load(impl_path))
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
            path, impl, folder / 'funnel', config['nodes'], config['max_jobs'])
    return results


def diagnose(config):
    experiment = Path(config['experiment_dir'])
    spec, dataset = load(experiment / 'paper_spec.json'), load(config['dataset'])
    baseline = load(_paths(config, config['baseline_variant'])[1])
    contexts = {}
    for variant in config['variants']:
        if variant == config['baseline_variant']:
            continue
        folder, path, _ = _paths(config, variant)
        result = diagnostics.diagnose(spec, dataset, baseline, load(path), folder / 'diagnostics',
                                      use_xs_perf=config.get('use_xs_perf'))
        context = kb_bridge.build_diagnosis_context(result, config['subsystem'], config['query'],
                                                   config.get('history_db'))
        save(folder / 'diagnostics/diagnosis_history_context.json', context)
        contexts[variant] = context
    save(experiment / 'diagnosis_history_context.json', dict(variants=contexts, agent_auto_accept=False))
    return contexts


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
    variants, audits = {}, {}
    for variant, ledger in ledgers.items():
        folder, _, _ = _paths(config, variant)
        names = [p['id'] for p in ledger['points'] if p['status'] == 'success']
        verdict = auditor.audit(ledgers[base], ledger, dataset, names,
            config['variants'][variant].get('declared_config_changes', []), impls[base], impls[variant])
        save(folder / 'audit_verdict.json', verdict)
        audits[variant] = verdict
        metrics, _, _ = diagnostics.score(dataset, ledgers[base], ledger)
        funnel = folder / 'funnel/funnel.json'
        variants[variant] = dict(run_id=ledger['run_id'], measured_points=len(names),
            population_points=len(ledger['population']), successful_points=len(names),
            failed_points=sum(p['status'] == 'failed' for p in ledger['points']),
            unique_gem5_jobs=len(set(ledger['launches'])),
            duplicate_gem5_jobs=len(ledger['launches']) - len(set(ledger['launches'])),
            full_signoff=verdict['full_signoff'], metrics=metrics,
            tiers=load(funnel)['tiers'] if funnel.exists() else [],
            allocated_single_core_hours=sum(p['wall_seconds'] for p in ledger['points']) / 3600
                if all(p['wall_seconds'] is not None for p in ledger['points']) else None)
    transitions = []
    ordered = [base, *[v for v in ledgers if v != base]]
    for a, b in combinations(ordered, 2):
        names = sorted({p['id'] for p in ledgers[a]['points'] if p['status'] == 'success'} &
                       {p['id'] for p in ledgers[b]['points'] if p['status'] == 'success'})
        metrics = evaluation.marginal(dataset, ledgers[base], ledgers[a], ledgers[b], names)
        transitions.append(dict(before=a, after=b, common_scope_points=names, points=len(names), metrics=metrics))
    full = all(a['passed'] and a['full_signoff'] for a in audits.values())
    measured = [v for v in ordered[1:] if variants[v]['metrics']['delta_spec06'] is not None]
    best = max(measured, key=lambda v: variants[v]['metrics']['delta_spec06']) if measured else None
    summary = dict(paper_id=config['paper_id'], title=config['title'], subsystem=config['subsystem'],
        baseline_variant=base, identity=ledgers[base]['identity'], variants=variants,
        best_variant=best, benchmark_count=len({p['benchmark'] for p in dataset['points']}),
        transitions=transitions, full_signoff=full,
        verdict='candidate_requires_human_review' if full else 'subset_only_no_full_signoff',
        agent_auto_accept=False)
    save(experiment / 'experiment_summary.json', summary)
    save(experiment / 'mvp_summary.json', summary)
    verdict = dict(schema_version=1, paper_id=config['paper_id'], baseline_run_id=ledgers[base]['run_id'],
        candidate_run_id=ledgers[ordered[-1]]['run_id'], passed=all(a['passed'] for a in audits.values()),
        full_signoff=full, checks={v: a['passed'] for v, a in audits.items()},
        evidence=[str(_paths(config, v)[0] / 'audit_verdict.json') for v in ledgers],
        errors=[v + ': ' + e for v, a in audits.items() for e in a['errors']], agent_auto_accept=False)
    save(experiment / 'audit_verdict.json', validate('audit_verdict', verdict))
    if not verdict['passed']:
        raise ValueError('Final audit failed: ' + str(verdict['errors']))
    return summary


STAGES = dict(prior=prior, freeze=freeze, gate1=gate1, evaluate=evaluate,
              diagnose=diagnose, adapt=adapt, finalize=finalize)


def run_stage(experiment, stage):
    return STAGES[stage](_config(experiment))
