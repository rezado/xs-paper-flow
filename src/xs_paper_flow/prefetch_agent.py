"""Auditable residual-prefetch diagnosis, synthesis and evaluation CLI."""

import argparse
import json
from pathlib import Path

from .common import digest, load, save
from . import prefetch_contracts as contracts
from . import prefetch_evidence as evidence
from . import prefetch_search as synthesis


def evaluation_plan(selected, baselines, split, points, partition, cross_page=False):
    known = contracts.split_points(split)
    if not points or len(set(points)) != len(points):
        raise ValueError('Require unique evaluation points')
    allowed = {'holdout'} if partition == 'holdout' else {'train', 'screen'}
    if any(p not in known or known[p]['partition'] not in allowed for p in points):
        raise ValueError('Evaluation partition mismatch')
    if not selected or len(selected) > 4 or len(set(selected)) != len(selected):
        raise ValueError('Select one to four frozen engines')
    if set(baselines) != {'off', 'lite', 's25'}:
        raise ValueError('Require OFF, Lite and s25 controls')
    if any(not isinstance(args,list) or any(not isinstance(arg,str) for arg in args)
           for args in baselines.values()):
        raise ValueError('Baseline arguments must be arrays of strings')
    variants = dict(baselines)
    mask = (1 << len(selected)) - 1
    for baseline in ('lite', 's25'):
        base = baselines[baseline]
        if cross_page:
            base = base + ['--param=system.cpu[0].dcache.prefetcher.residual_cross_page=True']
        variants[baseline + '+all'] = base + [f'--param=system.cpu[0].dcache.prefetcher.residual_mask={mask}']
        for i, name in enumerate(selected):
            value = mask & ~(1 << i)
            if value == 0 and not cross_page:
                continue  # The existing baseline is the single-engine ablation.
            variants[baseline + '-without-' + name] = base + [f'--param=system.cpu[0].dcache.prefetcher.residual_mask={value}']
    return dict(schema_version=1, split_sha256=digest(split), partition=partition,
                selected=selected, points=points, variants=variants,
                warmup_instructions=20000000, roi_instructions=20000000,
                difftest=True, seed=1)


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('diagnose', 'slice', 'classify', 'search', 'analyze', 'check-families'):
        p = sub.add_parser(name)
        p.add_argument('--split', type=Path, required=True)
        p.add_argument('--inputs', type=Path, required=True)
        p.add_argument('--output', type=Path, required=True)
        if name == 'slice':
            p.add_argument('--anomalies', type=Path, required=True)
            p.add_argument('--top-k', type=int, default=16)
            p.add_argument('--window', type=int, default=50000)
            p.add_argument('--tick-ps', type=float, default=1)
            p.add_argument('--clock-ps', type=float, default=333)
        if name in ('classify', 'search', 'analyze', 'check-families'):
            p.add_argument('--cases', type=Path, required=True)
        if name in ('search', 'check-families'):
            p.add_argument('--families', type=Path, required=True)
        if name in ('search', 'analyze'):
            p.add_argument('--cross-page', action='store_true')
            if name == 'search':
                p.add_argument('--feedback', type=Path)
            p.add_argument('--count', type=int, default=3)
            p.add_argument('--rounds', type=int, default=2)
    p = sub.add_parser('replay')
    p.add_argument('--header', type=Path, required=True)
    p.add_argument('--cases', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--budget', type=int, default=4096)
    p.add_argument('--latency', type=int, default=80)
    p.add_argument('--entries', type=int, default=512)
    p.add_argument('--cross-page', action='store_true')
    p = sub.add_parser('screen')
    p.add_argument('--cross-page', action='store_true')
    for flag in ('ledger', 'families', 'cases', 'split', 'inputs', 'output'):
        p.add_argument('--'+flag, type=Path, required=True)
    p = sub.add_parser('export')
    p.add_argument('--ledger', type=Path, required=True)
    p.add_argument('--selected', nargs='+', required=True)
    p.add_argument('--gem5', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = sub.add_parser('eval-plan')
    p.add_argument('--ledger', type=Path, required=True)
    p.add_argument('--selected', nargs='+', required=True)
    p.add_argument('--baselines', type=Path, required=True)
    p.add_argument('--split', type=Path, required=True)
    p.add_argument('--points', nargs='+', required=True)
    p.add_argument('--partition', choices=('explore','holdout'), required=True)
    p.add_argument('--cross-page', action='store_true')
    p.add_argument('--output', type=Path, required=True)
    p = sub.add_parser('evaluate')
    for flag in ('plan', 'split', 'checkpoints', 'identity', 'output'):
        p.add_argument('--'+flag, type=Path, required=True)
    p.add_argument('--nodes', nargs='+', required=True)
    p.add_argument('--jobs', type=int, default=24)
    p.add_argument('--adopt-running', action='store_true')
    p.add_argument('--node-jobs', type=int, default=24)
    p = sub.add_parser('review')
    for flag in ('plan', 'split', 'profile', 'evaluation', 'output'):
        p.add_argument('--'+flag, type=Path, required=True)
    p = sub.add_parser('check-leakage')
    p.add_argument('--split', type=Path, required=True)
    p.add_argument('--protected', type=Path, required=True)
    p.add_argument('--workspace', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command in ('diagnose', 'slice', 'classify', 'search', 'analyze', 'check-families'):
            split, inputs = load(args.split), load(args.inputs)
            if args.command == 'diagnose':
                result = evidence.diagnose(split, inputs)
            elif args.command == 'slice':
                result = evidence.slice_traces(split, inputs, load(args.anomalies), args.output,
                    args.top_k, args.window, args.tick_ps / args.clock_ps)
            elif args.command == 'classify':
                result = evidence.classify(split, inputs, load(args.cases))
                contracts.check_families(result, split, inputs, load(args.cases))
            elif args.command == 'check-families':
                contracts.check_families(load(args.families), split, inputs, load(args.cases))
                result = dict(passed=True)
            elif args.command == 'analyze':
                result = synthesis.analyze_unexplained(split, inputs, load(args.cases),
                    args.output, args.count, args.rounds, cross_page=args.cross_page)
            else:
                result = synthesis.search(split, inputs, load(args.families), load(args.cases),
                                          args.output, args.count, args.rounds, cross_page=args.cross_page,
                                          simulator_feedback=load(args.feedback) if args.feedback else None)
        elif args.command == 'replay':
            result = synthesis.replay(args.header, load(args.cases)['cases'], args.output,
                                      args.budget, args.latency, args.entries, cross_page=args.cross_page)
        elif args.command == 'screen':
            contracts.check_families(load(args.families), load(args.split), load(args.inputs), load(args.cases))
            result = synthesis.screen(load(args.ledger), load(args.families), load(args.cases), args.output, cross_page=args.cross_page)
        elif args.command == 'export':
            result = synthesis.export(load(args.ledger), args.selected, args.gem5)
        elif args.command == 'evaluate':
            from .prefetch_eval import evaluate
            result = evaluate(load(args.plan), load(args.split), load(args.checkpoints),
                load(args.identity), args.output, args.nodes, args.jobs, args.adopt_running, args.node_jobs)
        elif args.command == 'review':
            from .prefetch_eval import review
            result = review(load(args.plan), load(args.split), load(args.profile), args.evaluation)
        elif args.command == 'check-leakage':
            result = contracts.audit_workspace(load(args.split), load(args.protected), args.workspace)
        else:
            ledger = load(args.ledger)
            approved = {r['id'] for r in ledger['candidates'] if r['status'] == 'offline_pass'}
            if not set(args.selected) <= approved:
                raise ValueError('Evaluation contains an unscreened engine')
            if ledger['split_sha256'] != digest(load(args.split)):
                raise ValueError('Evaluation uses a different split')
            cross_page = any(r['score']['model']['cross_page'] for r in ledger['candidates']
                             if r['id'] in args.selected)
            result = evaluation_plan(args.selected, load(args.baselines), load(args.split), args.points,
                                     args.partition, cross_page)
            result['candidate_ledger_sha256'] = digest(ledger)
        if args.command not in ('slice', 'search', 'analyze', 'screen', 'replay', 'evaluate'):
            save(args.output, result)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps(dict(status='error', error=str(exc)), ensure_ascii=False))
        return 2
