"""Offline campaigns with real ledger contracts. No agent, build, SSH or simulator."""

from contextlib import redirect_stdout
from dataclasses import fields
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_flow import dataset
from xs_paper_flow import batch, batch_worker, leaderboard, library, orchestrator, runner, schemas, scout
from xs_paper_flow.common import ROOT, load, save


def simulate(exp, stage):
    """Standalone trusted test adapter, also used to construct historical fixtures."""
    cfg = load(exp)
    folder, key = exp.parent, cfg['paper_id']
    with (folder / 'calls').open('a') as log:
        log.write(stage + '\n')
    if key == 'broken':
        raise RuntimeError('build failed')
    if key == 'timeout':
        time.sleep(60)
    if key == 'empty':
        return
    cfg.update(variants=dict(on=[]), dataset=str(folder / 'dataset.json'))
    save(exp, cfg)
    data = dataset()
    save(folder / 'dataset.json', data)
    ids = [p['id'] for p in data['points']]
    identity = {f.name: 'test' for f in fields(schemas.Identity)}
    tiers = {'1': ids[::5], '2': ids[:55], '3': ids}
    for name in ('off', 'on'):
        full = name == 'off' or stage == 'deep'
        with patch.object(runner, 'tier_plan', return_value=tiers):
            ledger = runner.new_ledger(key, name, identity, data, [], [])
        points = ids if full else ids[:2]
        cycles = 10000 if name == 'off' else 8000 if not full else 9900
        if key == 'tune' and folder.name == 'tune' and full and name == 'on':
            cycles = 9999
        if key == 'loss' and name == 'on':
            cycles = 11000
        ledger['launches'] = points
        for pt in points:
            point = dict.fromkeys(f.name for f in fields(schemas.PointResult))
            point.update(
                id=pt,
                status='success',
                returncode=0,
                difftest_failures=0,
                cycles=cycles,
                instructions=10000,
                checkpoint_sha256=pt,
                counters={},
            )
            ledger['points'].append(point)
        if name == 'off':
            baseline = ledger['run_id']
            save(
                folder / name / 'functional_equivalence.json',
                dict(
                    comparison_kind='OFF_functional_equivalence_only',
                    baseline_run_id='frozen',
                    candidate_run_id=baseline,
                    passed=key != 'wrong',
                    points=[
                        dict(
                            id=pt,
                            passed=True,
                            ini_zero_diff=True,
                            nonhost_stats_byte_equal=True,
                            deterministic_file_sets_equal=True,
                            changed_files=[],
                        )
                        for pt in ids
                    ],
                ),
            )
        if name == 'on' and key == 'diff':
            ledger['points'][0]['difftest_failures'] = 1
        save(folder / name / 'eval_ledger.json', ledger)
        verdict = dict(
            schema_version=1,
            paper_id=key,
            baseline_run_id=baseline,
            candidate_run_id=ledger['run_id'],
            passed=True,
            full_signoff=full,
            checks=dict(normal_terminal_and_difftest=True, scope_complete=True),
            errors=[],
            evidence=[],
            agent_auto_accept=False,
        )
        save(folder / name / ('audit_verdict.json' if full else 'gate1_audit.json'), verdict)


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR', Path.home() / '.tmp'))
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'batch'
        self.adapter = self.root / 'adapter'
        self.adapter.write_text(f'''#!{sys.executable}
import sys
from pathlib import Path
sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})
from test_batch import simulate
simulate(Path(sys.argv[1]), sys.argv[2])
''')
        self.adapter.chmod(0o700)

    def cli(self, *args, code=0, out=None):
        result = subprocess.run(
            [sys.executable, '-m', 'xs_paper_flow.batch', *map(str, args), '--out', str(out or self.out)],
            capture_output=True,
            text=True,
            timeout=50,
        )
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def papers(self, *ids):
        path = self.root / 'papers.json'
        save(path, [dict(id=key, title=key + ' branch predictor') for key in ids])
        return path

    def test_library_formats_filters_duplicates_history_and_rerun(self):
        folder = self.root / 'papers'
        folder.mkdir()
        (folder / 'a.csv').write_text('id,title,venue,doi\na,Cache replacement,HPCA 2025,10.1000/abc\n')
        (folder / 'b.bib').write_text(
            '@inproceedings{b, title={A {Cache} Alternative},year=2025, doi={10.1000/ABC}}'
        )
        save(folder / 'c.json', dict(papers=[dict(title='Cache IPC in GEM5', year=2026)]))
        (folder / 'd.jsonl').write_text(
            'bad line\n{"title":"Old cache", "year":1998}\n{"title":"Banned cache", "year":2026}\n'
        )
        (folder / 'e.txt').write_text('Cache Signals 2026\nA CPU cache')
        (folder / 'f.md').write_text('# Branch Target 2025\nbranch')
        (folder / 'g.pdf').write_bytes(b'pdf mock')
        save(folder / 'h.json', dict(papers=[dict(id='queued', title='Cache in queue', year=2025)]))
        save(self.root / 'history/queue.json', dict(tasks=[dict(id='queued')]))
        save(self.root / 'history/old/experiment.json', dict(title='Cache Signals 2026', paper_id='other'))
        args = [
            'discover',
            '--library',
            str(folder),
            '--history',
            str(self.root / 'history'),
            '--domain',
            'cache',
            '--blacklist',
            'banned',
            '--since',
            '2024',
            '--until-year',
            '2026',
        ]
        with (
            patch.object(library, 'ROOT', self.root),
            redirect_stdout(io.StringIO()),
            patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'Cache PDF 2025', '')),
        ):
            for extra, out, count in [([], self.out, 3), (['--rerun'], self.root / 'retry', 5)]:
                self.assertEqual(batch.main([*args, *extra, '--out', str(out)]), 1)
                catalog = load(out / 'catalog.json')
                self.assertEqual(len(catalog['errors']), 1)
                self.assertEqual(sum(p['selected'] for p in catalog['papers']), count)
                self.assertEqual(catalog['papers'][0]['year'], 2026)
                self.assertIn('论文库内重复', [p['reason'] for p in catalog['papers']])

    @unittest.skipUnless(find_spec('yaml'), 'YAML support requires PyYAML')
    def test_yaml_library(self):
        source = self.root / 'papers.yaml'
        source.write_text('papers:\n  - title: Cache IPC in GEM5\n    year: 2026')
        self.assertEqual(self.cli('discover', '--library', source, '--rerun')['tasks'], {'queued': 1})

    def test_scout_survey_and_catalog_merge(self):
        path = self.root / 'survey.md'
        path.write_text(
            '| **A** | HPCA 2025 | cache | IPC | light | high | **P0** | [DOI](https://doi.org/10.1109/demo) |'
        )
        data = self.root / 'catalog.json'
        save(data, dict(papers=[dict(id='c', title='Alias', urls=['https://doi.org/10.1109/demo'])]))
        result = self.cli('discover', '--library', data, '--library', path, '--rerun')
        self.assertEqual(result['tasks'], {'queued': 1})
        papers = load(self.out / 'catalog.json')['papers']
        self.assertEqual(len(papers), 2)
        self.assertEqual(papers[1]['id'], scout.merge(scout.survey(path))[0]['id'])

    def test_agent_ranking_and_fallback(self):
        result = dict.fromkeys(library.DIMENSIONS, 25)
        result.update(reason='counter available')
        with patch.object(orchestrator, 'call_agent', side_effect=[result, RuntimeError('offline')]):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    batch.main(
                        [
                            'discover',
                            '--library',
                            str(self.papers('a', 'b')),
                            '--agent',
                            '--rerun',
                            '--top-k',
                            '1',
                            '--out',
                            str(self.out),
                        ]
                    ),
                    0,
                )
        a, b = load(self.out / 'catalog.json')['papers']
        self.assertEqual(
            (a['score'], a['scorer'], b['scorer'], b['selected']), (100, 'agent', 'offline', False)
        )
        self.cli('discover', '--catalog', self.out / 'catalog.json', '--rerun', out=self.root / 'import')
        first = load(self.root / 'import/catalog.json')['papers'][0]
        self.assertEqual((first['id'], first['score'], first['scorer']), ('a', 100, 'agent'))

    def test_cli_screen_resume_isolation_rerank_and_stale_lock(self):
        path = self.papers('broken', 'wrong', 'diff', 'empty', 'success', 'tune', 'loss')
        self.out.mkdir()
        (self.out / 'batch.lock').write_text('dead process')
        result = self.cli(
            'run',
            '--library',
            path,
            '--rerun',
            '--jobs',
            '3',
            '--max-rounds',
            '2',
            '--until',
            'screen',
            '--executor',
            self.adapter,
            code=1,
        )
        self.assertEqual(result['tasks'], {'failed': 4, 'screened': 3})
        queue = self.out / 'tasks/queue.json'
        state = load(queue)
        good = next(t for t in state['tasks'] if t['id'] == 'success')
        # Controller lost after the worker committed its receipt but before queue update.
        good.update(stage='screen', status='running', started=time.time())
        save(queue, state)
        result = self.cli('resume', '--until', 'deep', code=1)
        self.assertEqual(result['tasks'], {'failed': 4, 'completed': 3})
        self.assertEqual(result['counts'], {'failed': 4, 'promoted': 2, 'rejected': 1})
        self.cli('resume', code=1)
        self.assertEqual((self.out / 'tasks/success/calls').read_text(), 'screen\ndeep\n')
        self.assertEqual((self.out / 'tasks/broken/calls').read_text(), 'screen\n')
        self.assertTrue((self.out / 'tasks/tune/round-2/batch_deep.json').exists())
        self.assertFalse((self.out / 'tasks/loss/round-2').exists())
        rules = self.root / 'rules.json'
        save(rules, dict(promote_gain=0.02))
        ranked = self.root / 'rank'
        before = queue.read_bytes()
        result = self.cli('rank', self.out, self.out / 'tasks/tune', '--rules', rules, out=ranked)
        self.assertEqual(result['counts'], {'candidate': 2, 'failed': 4, 'rejected': 1})
        self.assertEqual(queue.read_bytes(), before)
        for ext in ('json', 'csv', 'md'):
            self.assertIn('success', (ranked / ('leaderboard.' + ext)).read_text())

    def test_timeout_continues(self):
        result = self.cli(
            'run',
            '--library',
            self.papers('timeout', 'z'),
            '--rerun',
            '--timeout',
            2,
            '--executor',
            self.adapter,
            '--until',
            'screen',
            code=1,
        )
        self.assertEqual(result['tasks'], {'timeout': 1, 'screened': 1})

    def test_catalog_and_queue_import_never_mutate_source(self):
        self.cli('discover', '--library', self.papers('a', 'b'), '--rerun', '--top-k', 1)
        for source in ('catalog.json', 'tasks/queue.json'):
            path = self.out / source
            before = path.read_bytes()
            result = self.cli(
                'run',
                '--' + path.stem,
                path,
                '--rerun',
                '--executor',
                self.adapter,
                out=self.root / path.stem,
            )
            self.assertEqual(result['counts'], {'promoted': 1})
            self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.out / 'tasks/a/calls').exists())

    def test_gate1_pause_and_continue_with_real_orchestrator(self):
        self.cli('discover', '--library', self.papers('a'), '--rerun')
        folder = self.out / 'tasks/a'
        flow, state = folder / 'flow_config.json', folder / 'flow_state.json'
        simulate(folder / 'experiment.json', 'screen')

        def stage(command, **kwargs):
            name = command[-1]
            if name == 'gate1':
                save(folder / 'gate1_audit.json', load(folder / 'on/gate1_audit.json'))
            else:
                save(folder / f'{name}_receipt.json', dict(passed=True))

        with patch('subprocess.run', side_effect=stage) as run:
            self.assertEqual(
                orchestrator.run(flow, state, explore=True, screen=True)['status'], 'screen_complete'
            )
            self.assertEqual(run.call_count, 3)
            self.assertEqual(orchestrator.run(flow, state, explore=True)['status'], 'exploration_complete')
            self.assertEqual(
                [c.args[0][-1] for c in run.call_args_list],
                ['spec', 'freeze', 'gate1', 'evaluate', 'diagnose'],
            )

    def test_native_uses_gated_flow_and_only_implements_once(self):
        self.cli('discover', '--library', self.papers('a'), '--rerun')
        path = self.out / 'tasks/a/experiment.json'

        def implement(role, prompt, folder, run):
            save(run / 'invocation.json', dict(returncode=0))
            save(run / 'response.json', dict(status='completed'))
            return dict(status='completed')

        with (
            patch.object(orchestrator, 'call_agent', side_effect=implement) as agent,
            patch.object(orchestrator, 'run') as flow,
        ):
            batch_worker.native(path, 'screen')
            batch_worker.native(path, 'deep')
            agent.assert_called_once()
            self.assertEqual(
                [c.kwargs for c in flow.call_args_list],
                [dict(explore=True, screen=True), dict(explore=True, screen=False)],
            )

    def test_ranking_confidence_guard_and_failed_evidence(self):
        self.cli('discover', '--library', self.papers('small', 'large'), '--rerun')
        a, b = [self.out / 'tasks' / key for key in ('small', 'large')]
        simulate(a / 'experiment.json', 'screen')
        simulate(b / 'experiment.json', 'deep')
        policy = leaderboard.rules(dict(promote_gain=0.03))
        rows = sorted(leaderboard.scan([self.out], policy), key=leaderboard.priority)
        self.assertEqual([r['points'] for r in rows], [145, 2])
        self.assertIsNone(rows[1]['weighted_gain'])
        eq_path = b / 'off/functional_equivalence.json'
        eq = load(eq_path)
        eq['points'][0]['ini_zero_diff'] = False
        save(eq_path, eq)
        self.assertEqual(leaderboard.experiment(b, policy)[0]['status'], 'failed')
        eq['points'][0]['ini_zero_diff'] = True
        save(eq_path, eq)
        ledger = load(b / 'on/eval_ledger.json')
        ledger['points'][0]['cycles'] = 10400
        save(b / 'on/eval_ledger.json', ledger)
        save(b / 'paper_spec.json', dict(guard_points=[ledger['points'][0]['id']]))
        self.assertEqual(leaderboard.experiment(b, policy)[0]['status'], 'needs_tuning')
        audit = b / 'on/audit_verdict.json'
        save(audit, dict(load(audit), candidate_run_id='stale'))
        self.assertEqual(leaderboard.experiment(b, policy)[0]['status'], 'failed')
        (b / 'on/eval_ledger.json').write_text('bad')
        self.assertEqual(len(leaderboard.scan([self.out], policy)), 2)

    def test_lock_recovers_after_kill_but_preserves_live_owner(self):
        with patch.object(runner, 'RUNTIME', self.root), patch.dict(os.environ, XS_BATCH_WORKER=''):
            path = self.root / 'scheduler.lock'
            child = subprocess.Popen(
                [
                    sys.executable,
                    '-c',
                    '''
from xs_paper_flow.runner import scheduler_lock
import time
with scheduler_lock():
    print('held', flush=True)
    time.sleep(60)
''',
                ],
                env=dict(os.environ, XS_RUNTIME_DIR=str(self.root), PYTHONPATH=str(ROOT / 'src')),
                stdout=subprocess.PIPE,
            )
            try:
                self.assertEqual(child.stdout.readline(), b'held\n')
                with self.assertRaisesRegex(BlockingIOError, 'busy'):
                    with runner.scheduler_lock():
                        self.fail()
                self.assertEqual(load(path)['pid'], child.pid)
            finally:
                child.kill()
                child.wait()
                child.stdout.close()
            with runner.scheduler_lock():
                self.assertEqual(load(path)['pid'], os.getpid())
            self.assertEqual(path.read_text(), '')

    def test_no_forbidden_nodes_in_batch_or_recovery(self):
        for host in ('node033', 'node035'):
            error = self.cli('run', '--library', self.papers('a'), '--nodes', host, code=2)
            self.assertIn('invalid choice', error)
            with patch('subprocess.run') as command:
                for fn, args in [
                    (runner.submit, (host, {})),
                    (runner.remote_state, (host, None, [])),
                    (runner.start_detached_points, (None, [], [host])),
                ]:
                    with self.assertRaises(ValueError):
                        fn(*args)
                command.assert_not_called()
