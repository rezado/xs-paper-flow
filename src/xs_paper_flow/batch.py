"""Discover, screen and tune GEM5 papers, or re-rank existing archives offline."""

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from . import leaderboard, library, paper_run, runner
from .common import ROOT, load, save, sha256


def _positive(value):
    if int(value) <= 0:
        raise argparse.ArgumentTypeError('Expected a positive integer')
    return int(value)


def _prepare(out, paper, options, previous=None):
    folder = out / 'tasks' / paper['id']
    number = 1
    if previous:
        number = previous['round'] + 1
        folder = folder / f'round-{number}'
    request = dict(
        paper_id=paper['id'],
        title=paper['title'],
        paper=paper['source'],
        subsystem=paper['target'],
        experiment_dir=str(folder),
        target='gem5',
        nodes=options['nodes'],
        max_jobs=options['max_jobs'],
        goal='按 source.json 核实原文，测默认关闭、直接对照与单因素消融。仅探索，禁止正式验收。',
    )
    if not (folder / 'source.json').is_file():
        result = paper_run.start(request)
        save(
            folder / 'source.json',
            dict(
                paper,
                nodes=request['nodes'],
                max_jobs=request['max_jobs'],
                previous=str(Path(previous['experiment']).parent) if previous else None,
                flow_sha256=sha256(result['flow_config']),
            ),
        )
    return dict(
        id=paper['id'],
        title=paper['title'],
        experiment=str(folder / 'experiment.json'),
        task=str(folder / 'ai_task.md'),
        stage='screen',
        status='queued',
        round=number,
        elapsed=previous['elapsed'] if previous else 0.0,
    )


def _refresh(out, queue, cache, changed=None):
    save(out / 'tasks/queue.json', queue)
    for task in queue['tasks']:
        if changed is not None and task is not changed:
            continue
        key = task['id']
        root = out / 'tasks' / key
        folders = [root] + [root / f'round-{i}' for i in range(2, task['round'] + 1)]
        cache[key] = [
            row
            for folder in folders
            for row in leaderboard.task_rows(folder, task if folder == folders[-1] else {}, queue['rules'])
        ]
    return leaderboard.write([row for group in cache.values() for row in group], out, queue['rules'])


def _finish(out, queue, task, code, papers):
    exp = Path(task['experiment'])
    stage = task['stage']
    if code:
        log = exp.parent / f'batch_{stage}.log'
        raise ValueError(f'{stage} exit {code} ({log}) ' + log.read_text(errors='replace')[-400:])
    rows = leaderboard.experiment(exp.parent, queue['rules'])
    if not rows or any(not r['correct'] for r in rows):
        raise ValueError(next((r['reason'] for r in rows if not r['correct']), '无 GEM5 证据'))
    best = min(rows, key=leaderboard.priority)
    task.update(reason=best['reason'], decision=best['status'])
    if stage == 'deep' and any(r['stage'] == 'screen' for r in rows):
        raise ValueError('深探缺少分级评估或全量审计')
    if stage == 'screen':
        task.update(status='screened', stage='deep')
    elif best['status'] in ('candidate', 'needs_tuning') and task['round'] < queue['max_rounds']:
        task.update(_prepare(out, papers[task['id']], queue, task))
    else:
        task.update(status='completed')


def _stop(proc):
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def dispatch(out, queue, lock):
    papers = {p['id']: p for p in load(out / 'catalog.json')['papers'] if p['selected']}
    active, cache = {}, {}
    for task in queue['tasks']:
        if task['status'] == 'preparing':
            try:
                task.update(_prepare(out, papers[task['id']], queue))
            except (*leaderboard.ERRORS, RuntimeError) as exc:
                task.update(status='failed', reason=str(exc))
    result = _refresh(out, queue, cache)
    try:
        while queue['until'] != 'discover':
            pending = False
            for task in queue['tasks']:
                key = task['id']
                if task['status'] in ('completed', 'failed', 'timeout'):
                    continue
                if task['stage'] == 'deep' and queue['until'] == 'screen':
                    continue
                pending = True
                if key not in active and len(active) >= queue['jobs']:
                    continue
                try:
                    exp = Path(task['experiment'])
                    if key not in active:
                        if task['elapsed'] >= queue['timeout']:
                            task.update(status='timeout', reason='单篇时间预算耗尽')
                            result = _refresh(out, queue, cache, task)
                            continue
                        task.update(status='running', started=time.time())
                        save(out / 'tasks/queue.json', queue)
                        command = [
                            sys.executable,
                            '-m',
                            'xs_paper_flow.batch_worker',
                            str(exp),
                            task['stage'],
                        ]
                        if queue['executor']:
                            command.append(queue['executor'])
                        with (exp.parent / f"batch_{task['stage']}.log").open('a') as log:
                            active[key] = subprocess.Popen(
                                command,
                                cwd=ROOT,
                                stdout=log,
                                stderr=subprocess.STDOUT,
                                start_new_session=True,
                                pass_fds=(lock.fileno(),),
                                env=dict(
                                    os.environ, PYTHONPATH=str(ROOT / 'src'), PYTHONDONTWRITEBYTECODE='1'
                                ),
                            )
                    proc = active[key]
                    elapsed = task['elapsed'] + time.time() - task['started']
                    if proc.poll() is None and elapsed < queue['timeout']:
                        continue
                    task['elapsed'] = elapsed
                    del active[key]
                    if proc.returncode is None:
                        _stop(proc)
                        task.update(status='timeout', reason=f"单篇预算 {queue['timeout']} 秒耗尽")
                    else:
                        _finish(out, queue, task, proc.returncode, papers)
                except (*leaderboard.ERRORS, RuntimeError) as exc:
                    task.update(status='failed', reason=str(exc))
                task.pop('started', None)
                result = _refresh(out, queue, cache, task)
            if not pending:
                break
            if active:
                time.sleep(0.1)
    finally:
        for proc in active.values():
            _stop(proc)
    return dict(
        result,
        tasks=dict(Counter(t['status'] for t in queue['tasks'])),
        errors=len(load(out / 'catalog.json')['errors']),
        queue=str(out / 'tasks/queue.json'),
    )


def campaign(args):
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    path = out / 'tasks/queue.json'
    with (out / 'batch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == 'resume':
            queue = load(path)
            for task in queue['tasks']:
                if task['status'] == 'running':
                    task['elapsed'] += max(0, time.time() - task.pop('started'))
                    task['status'] = 'queued'
            for key in ('jobs', 'max_rounds', 'timeout', 'until'):
                if getattr(args, key) is not None:
                    queue[key] = getattr(args, key)
            if args.rules:
                queue['rules'] = leaderboard.rules(load(args.rules))
        else:
            if path.exists() or (out / 'tasks').exists() or (out / 'catalog.json').exists():
                raise ValueError('Batch exists. Use resume or choose a fresh --out')
            if args.max_jobs > runner.MAX_POOL_JOBS:
                raise ValueError(f'--max-jobs must be at most {runner.MAX_POOL_JOBS}')
            policy = leaderboard.rules(load(args.rules) if args.rules else {})
            catalog = library.discover(args)
            queue = dict(
                tasks=[],
                rules=policy,
                jobs=args.jobs or 1,
                max_rounds=args.max_rounds or 1,
                timeout=args.timeout or 86400,
                until='discover' if args.command == 'discover' else args.until or 'deep',
                executor=str(args.executor.resolve()) if args.executor else None,
                nodes=args.nodes,
                max_jobs=args.max_jobs,
                agent_auto_accept=False,
            )
            for paper in catalog['papers']:
                if paper['selected']:
                    folder = out / 'tasks' / paper['id']
                    queue['tasks'].append(
                        dict(
                            id=paper['id'],
                            title=paper['title'],
                            round=1,
                            status='preparing',
                            stage='discover',
                            experiment=str(folder / 'experiment.json'),
                        )
                    )
            save(path, queue)
        return dispatch(out, queue, lock)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='xs-batch', description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for verb, help_text in (
        ('discover', 'Screen a local library and prepare tasks without running GEM5'),
        ('run', 'Create a batch and execute it through deep evaluation by default'),
        ('resume', 'Continue an existing batch from its saved queue'),
        ('rank', 'Recompute rankings from stored measurements without running GEM5'),
    ):
        p = sub.add_parser(verb, help=help_text)
        p.add_argument('--out', type=Path, required=True)
        p.add_argument('--rules', type=Path, help='JSON ranking overrides')
        if verb == 'rank':
            p.add_argument('roots', type=Path, nargs='+')
            continue
        p.add_argument('--jobs', type=_positive, help='Concurrent papers')
        p.add_argument('--max-rounds', type=_positive)
        p.add_argument('--timeout', type=_positive, help='Wall seconds per paper across stages')
        if verb != 'discover':
            p.add_argument('--until', choices=('discover', 'screen', 'deep'))
        if verb != 'resume':
            p.add_argument('--library', '--catalog', '--queue', type=Path, action='append', required=True)
            p.add_argument('--history', type=Path, action='append', default=[])
            p.add_argument('--rerun', action='store_true')
            p.add_argument('--agent', action='store_true', help='Use read-only paper analyst for screening')
            for flag in ('keyword', 'domain', 'blacklist'):
                p.add_argument('--' + flag, action='append', default=[])
            p.add_argument('--since', type=int)
            p.add_argument('--until-year', type=int)
            p.add_argument('--top-k', type=_positive)
            p.add_argument(
                '--executor', type=Path, help='Trusted local stage adapter (EXPERIMENT screen|deep)'
            )
            p.add_argument('--nodes', nargs='+', choices=runner.NODES, default=list(runner.NODES))
            p.add_argument('--max-jobs', type=_positive, default=6, help='Maximum simulation slots')
    args = parser.parse_args(argv)
    args.out = args.out.expanduser().resolve()
    try:
        if args.command == 'rank':
            policy = leaderboard.rules(load(args.rules) if args.rules else {})
            result = leaderboard.write(leaderboard.scan(args.roots, policy), args.out, policy)
        else:
            result = campaign(args)
        print(json.dumps(result, ensure_ascii=False))
        return int(bool(result.get('errors') or {'failed', 'timeout'} & result.get('tasks', {}).keys()))
    except (*leaderboard.ERRORS, RuntimeError) as exc:
        print(json.dumps(dict(error=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
