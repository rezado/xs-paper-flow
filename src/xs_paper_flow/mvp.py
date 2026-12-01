"""Concrete Hawkeye batch stages used by the seven-stage controller."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

from . import auditor, diagnostics, evaluation, orchestrator, runner
from .common import ROOT, RUNTIME, WORK, load, save, sha256
from .schemas import validate

EXPERIMENT = ROOT / 'experiments/hawkeye'
HAWKEYE = WORK / 'GEM5-wt-paperflow-hawkeye'
NODES = ['node033', 'node030']

PROPOSAL_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'role': {'type': 'string', 'enum': ['perf_diagnostician']},
        'status': {'type': 'string', 'enum': ['completed', 'blocked']},
        'next_target': {'type': ['string', 'null'], 'enum': ['l2', 'l3', None]},
        'hypothesis': {'type': ['string', 'null']},
        'refutation': {'type': ['string', 'null']},
        'evidence': {'type': 'array', 'items': {'type': 'string'}},
        'limitations': {'type': 'array', 'items': {'type': 'string'}},
        'agent_auto_accept': {'type': 'boolean', 'enum': [False]},
    },
    'required': ['role', 'status', 'next_target', 'hypothesis', 'refutation',
                 'evidence', 'limitations', 'agent_auto_accept'],
}


def paths(variant):
    folder = EXPERIMENT / variant
    return folder, folder / 'eval_ledger.json', folder / 'impl_manifest.json'


def freeze():
    info = load(RUNTIME / 'hawkeye_build_info.json')
    receipt = load(info['build_receipt'])
    if not receipt['complete'] or receipt['unit_build']['returncode'] or any(t['returncode'] for t in receipt['unit_tests']):
        raise ValueError('A successful build and real production GTests are required')
    initial = load(EXPERIMENT / 'initial_baseline/eval_ledger.json')
    spec = load(EXPERIMENT / 'paper_spec.json')
    identity = dict(initial['identity'])
    identity.update(git_sha=info['git_sha'], binary=info['binary'], binary_sha256=sha256(info['binary']),
                    config_script=str(HAWKEYE / 'configs/example/kmhv3.py'),
                    config_script_sha256=sha256(HAWKEYE / 'configs/example/kmhv3.py'))
    ini = auditor.flatten_ini(initial['points'][0]['ini'])
    common = ['--dramsim3-ini=' + ini['system.mem_ctrls.configFile']]
    for variant, args, allowed in [('off', common, []), ('v1', common + [
            '--enable-hawkeye', '--hawkeye-target=both', '--hawkeye-pc-index-bits=12'], spec['declared_config_changes'])]:
        folder, ledger_path, impl_path = paths(variant)
        folder.mkdir(parents=True, exist_ok=True)
        impl = dict(schema_version=1, paper_id=spec['paper_id'], variant='hawkeye-' + variant,
            worktree=str(HAWKEYE), identity=identity, build_receipt=info['build_receipt'],
            source_patch=info['source_patch'], source_patch_sha256=sha256(info['source_patch']),
            parameter_args=args, declared_config_changes=allowed,
            hardware_bits={'complete_hardware_bits': None},
            tests={'production_gtests': info['build_receipt']}, agent_auto_accept=False)
        validate('impl_manifest', impl)
        if ledger_path.exists() and (load(ledger_path)['identity'] != identity
                or load(ledger_path)['parameter_args'] != args):
            raise ValueError('Existing measurements belong to another binary or configuration; preserve them and use a distinct variant')
        save(impl_path, impl)
        if not ledger_path.exists():
            save(ledger_path, runner.new_ledger(spec['paper_id'], impl['variant'], identity,
                load(RUNTIME / 'baseline-selection-dataset.json'), args, allowed))
    return dict(status='frozen', git_sha=identity['git_sha'], binary_sha256=identity['binary_sha256'])


def gate1(variant='v1'):
    spec = validate('paper_spec', load(EXPERIMENT / 'paper_spec.json'))
    dataset = load(RUNTIME / 'baseline-selection-dataset.json')
    off_folder, off_path, off_impl = paths('off')
    folder, candidate_path, impl_path = paths(variant)
    points = spec['stress_points'] + spec['guard_points']
    # ON5 and required OFF145 share the node pool. Pending hashing workers own
    # slots too; later evaluate() only collects these ON points.
    runner.start_detached_points(candidate_path, points, NODES)
    off = runner.evaluate(off_path, dataset, 3, NODES, 64)
    candidate = runner.evaluate(candidate_path, dataset, 1, NODES, 64, points)
    freeze_path = off_folder / 'frozen_evidence.json'
    if freeze_path.exists():
        binding = load(freeze_path)
        if (sha256(off_path) != binding['ledger_sha256']
                or sha256(off['identity']['binary']) != off['identity']['binary_sha256']
                or sha256(off_folder / 'audit_verdict.json') != binding['audit_sha256']
                or sha256(off_folder / 'functional_equivalence.json') != binding['equivalence_sha256']):
            raise ValueError('Frozen same-binary OFF evidence changed')
    else:
        full_off = auditor.audit(off, off, dataset, off['population'], [], load(off_impl), load(off_impl))
        save(off_folder / 'audit_verdict.json', full_off)
        if not full_off['passed'] or not full_off['full_signoff']:
            raise ValueError('Same-binary OFF145 is incomplete or invalid')
        old = load(EXPERIMENT / 'initial_baseline/eval_ledger.json')
        equivalence = auditor.off_equivalence(old, off, off['population'])
        save(off_folder / 'functional_equivalence.json', equivalence)
        if not equivalence['passed']:
            raise ValueError('Default OFF contaminated the frozen baseline; inspect functional_equivalence.json')
        save(freeze_path, dict(ledger_sha256=sha256(off_path),
             audit_sha256=sha256(off_folder / 'audit_verdict.json'),
             equivalence_sha256=sha256(off_folder / 'functional_equivalence.json')))
    verdict = auditor.audit(off, candidate, dataset, points, spec['declared_config_changes'],
                            load(off_impl), load(impl_path))
    save(folder / 'gate1_audit.json', verdict)
    if not verdict['passed']:
        raise ValueError('ON Gate1 audit failed: ' + str(verdict['errors']))
    samples = {}
    for p in candidate['points']:
        if p['id'] in points and p['status'] == 'success':
            for key, value in p['counters'].items():
                if '.replacement_policy.' in key and value is not None:
                    samples[key] = samples.get(key, 0.) + value
    required = ['sampledAccesses', 'optgenHits', 'optgenMisses', 'predFriendly',
                'predAverse', 'friendlyInsertions', 'averseInsertions']
    activity = {name: sum(v for k, v in samples.items() if k.endswith('.' + name)) for name in required}
    result = dict(passed=all(v > 0 for v in activity.values()), counters=activity,
                  full_points=points, same_binary=True, agent_auto_accept=False)
    save(folder / 'gate1_observers.json', result)
    if not result['passed']:
        raise ValueError('Required Hawkeye observers did not trigger; inspect Gate1 counts')
    return result


def evaluate(variant):
    _, off_path, off_impl = paths('off')
    folder, candidate, impl = paths(variant)
    return evaluation.funnel(load(EXPERIMENT / 'paper_spec.json'), RUNTIME / 'baseline-selection-dataset.json',
                              off_path, off_impl, candidate, impl, folder / 'funnel', NODES, 64)


def diagnose():
    spec = load(EXPERIMENT / 'paper_spec.json')
    _, off_path, _ = paths('off')
    folder, candidate, _ = paths('v1')
    result = diagnostics.diagnose(spec, load(RUNTIME / 'baseline-selection-dataset.json'),
                                  load(off_path), load(candidate), folder / 'diagnostics')
    context = ('Read-only actual Hawkeye v1 diagnosis. Do not SSH, simulate or modify files.\n'
        + f'Read {folder / "diagnostics/diagnosis.json"}, {folder / "diagnostics/hotspot_evidence.json"}, all referenced xs-perf tool outputs, '
        + f'{candidate}, {off_path}, and source {HAWKEYE}.\n'
        + 'Choose one smallest parameter-only XS adaptation: enable Hawkeye only at l2 or only at l3, '
          'where v1 enables both. The existing binary supports this; OFF and v1 control remain unchanged. '
          'Base the choice on measured weighted regressions, per-level demand misses, missing-PC and '
          'Request-prefetch counters, and real source interactions. State a falsifiable mechanism and '
          'what v2 counter/performance direction would refute it. Do not claim a causal root cause '
          'solely from correlation. Return blocked/null if evidence cannot support any such experiment. '
          'Agent auto acceptance remains false; this proposal authorizes an experiment only.')
    proposal = orchestrator.call_agent('perf_diagnostician', context, ROOT,
        RUNTIME / 'agents/perf-diagnostician', PROPOSAL_SCHEMA)
    save(EXPERIMENT / 'adaptation_proposal.json', proposal)
    if proposal['status'] != 'completed' or proposal['next_target'] not in ('l2', 'l3'):
        raise ValueError('Diagnosis needs further evidence before a v2 can be tested')
    result.update(hypothesis=proposal['hypothesis'], next_variant='v2-' + proposal['next_target'],
                  observations=proposal['evidence'])
    validate('diagnosis', result)
    save(folder / 'diagnostics/diagnosis.json', result)
    return proposal


def adapt():
    proposal = load(EXPERIMENT / 'adaptation_proposal.json')
    if (proposal['agent_auto_accept'] is not False or proposal['status'] != 'completed'
            or proposal['next_target'] not in ('l2', 'l3') or not proposal['hypothesis']
            or not proposal['refutation'] or not proposal['evidence']):
        raise ValueError('Invalid evidence-based adaptation proposal')
    _, _, control_impl_path = paths('v1')
    impl = deepcopy(load(control_impl_path))
    impl['variant'] = 'hawkeye-v2-' + proposal['next_target']
    impl['parameter_args'] = [('--hawkeye-target=' + proposal['next_target']) if arg.startswith('--hawkeye-target=') else arg
                               for arg in impl['parameter_args']]
    folder, ledger_path, impl_path = paths('v2')
    folder.mkdir(parents=True, exist_ok=True)
    save(impl_path, impl)
    if not ledger_path.exists():
        save(ledger_path, runner.new_ledger(impl['paper_id'], impl['variant'], impl['identity'],
             load(RUNTIME / 'baseline-selection-dataset.json'), impl['parameter_args'], impl['declared_config_changes']))
    gate1('v2')
    result = evaluate('v2')
    _, off_path, _ = paths('off')
    diagnostics.diagnose(load(EXPERIMENT / 'paper_spec.json'), load(RUNTIME / 'baseline-selection-dataset.json'),
                          load(off_path), load(ledger_path), folder / 'diagnostics')
    return result


def flow_config():
    python = sys.executable
    stages = [
        dict(name='paper_spec', commands=[[python, '-m', 'xs_paper_flow', 'validate', 'paper_spec', str(EXPERIMENT / 'paper_spec.json')]],
             evidence=[dict(path=str(EXPERIMENT / 'paper_spec.json'), contract='paper_spec')]),
        dict(name='implementation', commands=[[python, '-m', 'xs_paper_flow.mvp', 'freeze']],
             evidence=[dict(path=str(paths('v1')[2]), contract='impl_manifest')]),
        dict(name='gate1', commands=[[python, '-m', 'xs_paper_flow.mvp', 'gate1']],
             evidence=[dict(path=str(paths('v1')[0] / 'gate1_audit.json'), contract='audit_verdict')]),
        dict(name='evaluation', commands=[[python, '-m', 'xs_paper_flow.mvp', 'evaluate-v1']],
             evidence=[dict(path=str(paths('v1')[0] / 'funnel/funnel.json'))]),
        dict(name='diagnosis', commands=[[python, '-m', 'xs_paper_flow.mvp', 'diagnose-v1']],
             evidence=[dict(path=str(paths('v1')[0] / 'diagnostics/diagnosis.json'), contract='diagnosis')]),
        dict(name='adaptation', commands=[[python, '-m', 'xs_paper_flow.mvp', 'adapt-v2']],
             evidence=[dict(path=str(paths('v2')[0] / 'funnel/funnel.json'))]),
        dict(name='audit_report', commands=[[python, '-m', 'xs_paper_flow.mvp', 'finalize']],
             allow_subset_report=True, evidence=[dict(path=str(EXPERIMENT / 'audit_verdict.json'), contract='audit_verdict')]),
    ]
    config = dict(workspace=str(ROOT), require_spec_approval=False, stages=stages)
    save(EXPERIMENT / 'flow_config.json', config)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['freeze', 'gate1', 'evaluate-v1', 'diagnose-v1', 'adapt-v2', 'flow-config', 'finalize'])
    args = parser.parse_args()
    if args.stage == 'finalize':
        from .reporting import finalize
        result = finalize()
    else:
        action = {'freeze': freeze, 'gate1': gate1, 'evaluate-v1': lambda: evaluate('v1'),
                  'diagnose-v1': diagnose, 'adapt-v2': adapt, 'flow-config': flow_config}[args.stage]
        result = action()
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
