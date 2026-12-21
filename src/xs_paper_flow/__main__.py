"""Command line entry point: python3 -m xs_paper_flow."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import auditor, db, diagnostics, evaluation, orchestrator, runner, schemas
from .common import ROOT, load, save


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'history':
        from .history_kb import main as history_main
        return history_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('history', help='零仿真历史知识库；history --help 查看查询命令')
    p = sub.add_parser('init-db')
    p.add_argument('--db', type=Path, default=ROOT / 'data/performance.sqlite')
    p = sub.add_parser('query')
    p.add_argument('query')
    p.add_argument('--db', type=Path, default=ROOT / 'data/performance.sqlite')
    p.add_argument('--limit', type=int, default=10)
    p = sub.add_parser('schema')
    p.add_argument('name', choices=schemas.CONTRACTS)
    p.add_argument('--output', type=Path)
    p = sub.add_parser('validate')
    p.add_argument('name', choices=schemas.CONTRACTS)
    p.add_argument('path', type=Path)
    p = sub.add_parser('probe')
    p.add_argument('--nodes', nargs='+', default=runner.NODES, choices=runner.NODES)
    p = sub.add_parser('progress', help='只读查看账本与预热、测量、待收集状态')
    p.add_argument('--ledger', type=Path, nargs='+', required=True)
    p.add_argument('--remote', action='store_true', help='通过 SSH 在账本记录的允许节点上读取回执')
    p = sub.add_parser('init-run')
    p.add_argument('--impl', type=Path, required=True)
    p.add_argument('--dataset', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p = sub.add_parser('off-equivalence')
    p.add_argument('--baseline', type=Path, required=True)
    p.add_argument('--ledger', type=Path, required=True)
    p.add_argument('--points', nargs='+', required=True)
    p.add_argument('--output', type=Path)
    p = sub.add_parser('funnel')
    for flag in ('spec', 'dataset', 'baseline', 'baseline-impl', 'ledger', 'impl', 'output'):
        p.add_argument('--' + flag, type=Path, required=True)
    p.add_argument('--nodes', nargs='+', default=runner.NODES, choices=runner.NODES)
    p.add_argument('--jobs', type=int, default=runner.MAX_POOL_JOBS)
    for command in ('plan', 'evaluate', 'ingest', 'diagnose', 'audit'):
        p = sub.add_parser(command)
        p.add_argument('--dataset', type=Path, required=True)
        p.add_argument('--output', type=Path)
        if command in ('evaluate', 'ingest', 'diagnose', 'audit'):
            p.add_argument('--ledger', type=Path, required=True)
        if command in ('diagnose', 'audit'):
            p.add_argument('--baseline', type=Path, required=True)
        if command == 'evaluate':
            p.add_argument('--tier', type=int, choices=(1, 2, 3), required=True)
            p.add_argument('--nodes', nargs='+', default=runner.NODES, choices=runner.NODES)
            p.add_argument('--jobs', type=int, default=runner.MAX_POOL_JOBS)
            p.add_argument('--points', nargs='+', help='Explicit Gate1 points; formal runs are reused by later tiers')
        if command == 'ingest':
            p.add_argument('--db', type=Path, default=ROOT / 'data/performance.sqlite')
            p.add_argument('--audit', type=Path, help='Independent full verdict required for published DB status')
        if command == 'diagnose':
            p.add_argument('--spec', type=Path, required=True)
        if command == 'audit':
            scope = p.add_mutually_exclusive_group()
            scope.add_argument('--tier', type=int, choices=(1, 2, 3), default=3)
            scope.add_argument('--points', nargs='+', help='Audit only these paired point IDs')
            p.add_argument('--expected-ini-diff', type=json.loads, help='Exact JSON map of keys to [before, after]')
            p.add_argument('--spec', type=Path, help='Trusted paper spec binding the replacement-policy INI allowlist')
            p.add_argument('--baseline-impl', type=Path, required=True)
            p.add_argument('--impl', type=Path, required=True)
    p = sub.add_parser('flow')
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--approve-spec', action='store_true')
    p.add_argument('--explore', action='store_true', help='完成探索后暂停，不执行最终验收')
    p = sub.add_parser('report-md', help='用已有 GEM5 诊断离线生成 Markdown')
    p.add_argument('--experiment-dir', type=Path, required=True)
    p.add_argument('--out', type=Path)
    p = sub.add_parser('report-pack', help='可选的 HTML 图表包')
    p.add_argument('--experiment-dir', type=Path, required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--history-context', type=Path)
    p.add_argument('--variants', nargs='+', help='Baseline and candidate directory names')
    p.add_argument('--focus', nargs='+', help='Measured point IDs')
    p = sub.add_parser('kb-context')
    p.add_argument('--mode', choices=('prior', 'diagnosis'), default='prior')
    p.add_argument('--query')
    p.add_argument('--subsystem')
    p.add_argument('--files', nargs='+')
    p.add_argument('--diagnosis', type=Path)
    p.add_argument('--db', type=Path)
    p.add_argument('--output', type=Path)
    p = sub.add_parser('init-paper')
    p.add_argument('--target', choices=('gem5', 'rtl'))
    p.add_argument('--config', type=Path, help='Experiment settings JSON; flags override fields')
    for field in ('paper-id', 'title', 'subsystem', 'query', 'experiment-dir', 'worktree',
                  'config-script', 'dataset', 'baseline-ledger', 'build-info', 'baseline-variant', 'history-db'):
        p.add_argument('--' + field)
    p.add_argument('--variants', type=Path, help='Variant definitions JSON')
    p.add_argument('--nodes', nargs='+', choices=runner.NODES)
    p.add_argument('--max-jobs', type=int)
    p.add_argument('--common-arg', action='append', dest='common_args')
    p.add_argument('--with-history-db', dest='use_history_db', action='store_true', default=None)
    p = sub.add_parser('start', help='论文 / 标题 / 可选目标，生成给 AI 的接手任务书')
    p.add_argument('--target', choices=('gem5', 'rtl'))
    p.add_argument('--request', type=Path, help='Minimal request JSON; flags override fields')
    for field in ('paper', 'title', 'goal', 'subsystem', 'experiment-dir'):
        p.add_argument('--' + field)
    p.add_argument('--id', dest='paper_id')
    p.add_argument('--with-history-db', dest='use_history_db', action='store_true', default=None)
    p = sub.add_parser('baseline', help='Fetch and pin the upstream mainline for a new experiment')
    p.add_argument('--experiment', type=Path, required=True)
    p.add_argument('--repository', type=Path)
    p.add_argument('--remote')
    p.add_argument('--ref')
    p = sub.add_parser('research', help='Register a hypothesis or record a measured research round')
    p.add_argument('--experiment-dir', type=Path, required=True)
    p.add_argument('--proposal', type=Path)
    p.add_argument('--result', type=Path)
    p.add_argument('--budget', type=int)
    p = sub.add_parser('paper-stage')
    p.add_argument('--experiment', type=Path, required=True)
    p.add_argument('stage', choices=('spec', 'prior', 'freeze', 'gate1', 'evaluate', 'diagnose', 'adapt', 'finalize'))
    p = sub.add_parser('agent')
    p.add_argument('role', choices=orchestrator.ROLES)
    p.add_argument('--context', type=Path, required=True)
    p.add_argument('--workspace', type=Path, default=ROOT)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--history-context', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command in ('init-paper', 'start'):
            from .paper_run import init_paper, start
            source = args.config if args.command == 'init-paper' else args.request
            config = load(source) if source else {}
            if 'id' in config:
                config['paper_id'] = config.pop('id')
            config.update({k: v for k, v in vars(args).items()
                           if k not in ('command', 'config', 'request', 'variants') and v is not None})
            if args.command == 'init-paper' and args.variants:
                config['variants'] = load(args.variants)
            result = start(config) if args.command == 'start' else init_paper(config)
        elif args.command == 'baseline':
            from .paper_run import prepare_baseline
            result = prepare_baseline(args.experiment, args.repository, args.remote, args.ref)
        elif args.command == 'research':
            from .research import update
            result = update(args.experiment_dir, load(args.proposal) if args.proposal else None,
                            load(args.result) if args.result else None, args.budget)
        elif args.command == 'paper-stage':
            from .paper_run import run_stage
            result = run_stage(args.experiment, args.stage)
        elif args.command == 'kb-context':
            from . import kb_bridge
            if args.mode == 'diagnosis':
                if not args.diagnosis:
                    raise ValueError('diagnosis context requires --diagnosis')
                result = kb_bridge.build_diagnosis_context(args.diagnosis, args.subsystem, args.query, args.db)
            else:
                result = kb_bridge.build_prior_context(args.query, args.subsystem, args.files, args.db)
        elif args.command == 'init-db':
            result = db.initialize(args.db)
        elif args.command == 'query':
            result = db.prior(args.db, args.query, args.limit)
        elif args.command == 'schema':
            result = schemas.json_schema(schemas.CONTRACTS[args.name])
        elif args.command == 'validate':
            schemas.validate(args.name, load(args.path))
            result = dict(passed=True, contract=args.name, path=str(args.path))
        elif args.command == 'probe':
            result = runner.probe_all(args.nodes)
        elif args.command == 'progress':
            from .progress import summarize
            result = [summarize(load(path), args.remote) for path in args.ledger]
        elif args.command == 'init-run':
            impl = schemas.validate('impl_manifest', load(args.impl))
            result = runner.new_ledger(impl['paper_id'], impl['variant'], impl['identity'],
                                      load(args.dataset), impl['parameter_args'], impl['declared_config_changes'])
            if args.output.exists():
                existing = schemas.validate('eval_ledger', load(args.output))
                if existing['run_id'] != result['run_id']:
                    raise ValueError('Cannot replace an existing run with a different identity')
                result = existing
        elif args.command == 'off-equivalence':
            result = auditor.off_equivalence(load(args.baseline), load(args.ledger), args.points)
        elif args.command == 'funnel':
            full = evaluation.funnel(load(args.spec), args.dataset, args.baseline, args.baseline_impl,
                args.ledger, args.impl, args.output, args.nodes, args.jobs)
            result = dict(run_id=full['run_id'], final_tier=full['final_tier'],
                          full_signoff=full['full_signoff'], output=str(args.output), agent_auto_accept=False)
        elif args.command == 'plan':
            result = runner.tier_plan(load(args.dataset))
        elif args.command == 'evaluate':
            result = runner.evaluate(args.ledger, load(args.dataset), args.tier, args.nodes, args.jobs, args.points)
        elif args.command == 'ingest':
            result = db.ingest(args.db, load(args.ledger), load(args.dataset), str(args.ledger),
                               load(args.audit) if args.audit else None)
        elif args.command == 'audit':
            baseline, ledger, dataset = load(args.baseline), load(args.ledger), load(args.dataset)
            allowed = schemas.validate('paper_spec', load(args.spec))['declared_config_changes'] if args.spec else []
            names = args.points or ledger['tiers'][str(args.tier)]
            if (args.points and set(names) != set(ledger['population'])
                    and any(v is not None for v in ledger['summary'].values())):
                # A published funnel summary belongs to its own tier, not to this sample.
                ledger['summary'] = diagnostics.score(dataset, baseline, evaluation.subset(ledger, names))[0]
            result = auditor.audit(baseline, ledger, dataset, names, allowed,
                                   load(args.baseline_impl), load(args.impl), args.expected_ini_diff)
        elif args.command == 'diagnose':
            if not args.output:
                parser.error('diagnose requires --output')
            result = diagnostics.diagnose(load(args.spec), load(args.dataset), load(args.baseline), load(args.ledger), args.output)
        elif args.command == 'report-md':
            from .paper_report import from_archive
            result = from_archive(args.experiment_dir, args.out)
        elif args.command == 'report-pack':
            from .visual_pack import build_pack
            options = {}
            if args.variants is not None:
                options['variants'] = args.variants
            if args.focus is not None:
                options['focus_points'] = args.focus
            result = build_pack(args.experiment_dir, args.output_dir, args.history_context, **options)
        elif args.command == 'flow':
            result = orchestrator.run(args.config, args.state, args.approve_spec, explore=args.explore)
        else:
            options = dict(history_context=args.history_context) if args.history_context else {}
            result = orchestrator.call_agent(args.role, args.context.read_text(), args.workspace, args.output, **options)
        if getattr(args, 'output', None) and args.command not in ('diagnose', 'agent', 'funnel'):
            save(args.output, result)
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return 1 if args.command in ('audit', 'off-equivalence') and not result['passed'] else 0
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps(dict(status='error', error=str(exc)), ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
