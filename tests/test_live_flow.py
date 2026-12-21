"""Offline checks for in-flight observations and scope-sensitive evidence."""

from contextlib import redirect_stdout
from io import StringIO
import json
import math
import shlex
import subprocess
from unittest.mock import patch

from test_flow import Fixture
import test_generic_flow
from xs_paper_flow import auditor, diagnostics, paper_report, paper_run, progress, runner
from xs_paper_flow.__main__ import main
from xs_paper_flow.common import load, save, sha256


class LiveFlowTests(Fixture):
    def test_progress_keeps_closed_workers_separate_from_ledger_success(self):
        self.dataset['points'] = self.dataset['points'][:8]
        ledger, _ = self.pair()
        names = ledger['launches']
        root = self.root / 'runs' / ledger['run_id']
        for p in ledger['points'][:6]:
            p.update(status='running', node='worker')
        ledger['points'][6]['status'] = 'failed'
        for i, name in enumerate(names[:5]):
            out = root / name
            save(out / 'launch.json', dict(started_at=100 + i))
            (out / 'm5out').mkdir()
            (out / 'm5out/stats.txt').write_text('End Simulation Statistics\n' * min(i, 2)
                                                + 'Begin Simulation Statistics\n')
        for name, status in zip(names[3:5], ('success', 'failed')):
            save(root / name / 'result.json', dict(status=status))
            save(root / name / 'closure.json', dict(passed=status == 'success'))
        path = self.root / 'ledger.json'
        save(path, ledger)
        with (patch.object(runner, 'RUNTIME', self.root), patch('time.time', return_value=200),
              patch('subprocess.run', side_effect=AssertionError('offline')), redirect_stdout(StringIO()) as output):
            self.assertEqual(main(['progress', '--ledger', str(path)]), 0)
        snapshot, = json.loads(output.getvalue())
        self.assertEqual(snapshot['ledger'], dict(success=1, running=6, failed=1))
        self.assertEqual(snapshot['phases'], dict(warmup=1, roi=1, closing=1, closed_success=1,
                                                  closed_failed=1, not_visible=1))
        self.assertEqual(snapshot['failed'], [names[6]])
        self.assertEqual(snapshot['running'][0]['elapsed_seconds'], 100)
        self.assertFalse((root / names[5]).exists())
        self.assertEqual(load(path), ledger)

    def test_remote_reader_uses_assigned_allowed_node_and_handles_timeout(self):
        self.dataset['points'] = self.dataset['points'][:1]
        ledger, _ = self.pair()
        ledger['points'][0].update(status='running', node='worker')
        self.enterContext(patch.object(runner, 'RUNTIME', self.root))
        with patch.object(runner, 'NODES', ()), patch('subprocess.run') as execute:
            with self.assertRaisesRegex(ValueError, 'allowed pool'):
                progress.summarize(ledger, remote=True)
            execute.assert_not_called()
        self.enterContext(patch.object(runner, 'NODES', ('worker',)))
        local_run = subprocess.run

        def offline(command, **kwargs):
            self.assertEqual(command[:-1], [*runner.SSH, 'worker'])
            return local_run(shlex.split(command[-1]), **kwargs)

        with patch('subprocess.run', side_effect=offline):
            self.assertEqual(progress.summarize(ledger, remote=True)['phases'], {'not_visible': 1})
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('probe', 30)):
            self.assertEqual(progress.summarize(ledger, remote=True)['phases'], {'unavailable': 1})

    def test_off_equivalence_rejects_ledger_drift_even_with_identical_raw_stats(self):
        self.dataset['points'] = self.dataset['points'][:1]
        a, b = self.pair()
        names = a['launches']
        self.assertTrue(auditor.off_equivalence(a, b, names)['passed'])
        for field in ('cycles', 'instructions'):
            b['points'][0][field] += 1
            verdict = auditor.off_equivalence(a, b, names)
            self.assertTrue(verdict['points'][0]['nonhost_stats_byte_equal'])
            self.assertFalse(verdict['points'][0]['roi_counts_equal'])
            self.assertFalse(verdict['passed'])
            b['points'][0][field] -= 1

    def test_exact_ini_changes_require_direction_and_every_pair(self):
        a, b = self.pair()
        key = 'system.cpu.feature'
        b['declared_config_changes'] = [key]
        expected = {key: ['false', 'true']}
        before, after = self.root / 'off.ini', self.root / 'on.ini'
        before.write_text(self.ini.read_text() + 'feature=false\n')
        after.write_text(self.ini.read_text() + 'feature=true\n')
        for ledger, ini in ((a, before), (b, after)):
            ledger['points'][0].update(ini=str(ini), ini_sha256=sha256(ini))
        names = b['launches'][:2]
        self.assertTrue(auditor.audit(a, b, self.dataset, names[:1], [key], expected_ini_diff=expected)['passed'])
        for wanted, change in [(names, expected), (names[:1], {key: ['true', 'false']}), (names[:1], {})]:
            verdict = auditor.audit(a, b, self.dataset, wanted, [key], expected_ini_diff=change)
            self.assertTrue(verdict['checks']['ini_whitelist_only'])
            self.assertFalse(verdict['checks']['expected_ini_diff'])
            self.assertFalse(verdict['passed'])
        self.assertFalse(auditor.audit(a, b, self.dataset, names[:1], [], expected_ini_diff=expected)['passed'])

    def test_variant_expectation_is_enforced_at_each_gate(self):
        key = 'system.cpu.feature'
        config = test_generic_flow.GenericFlowTests.prepare(self, dict(off={}, v1=dict(
            declared_config_changes=[key], expected_ini_diff={key: ['false', 'true']})))
        test_generic_flow.GenericFlowTests.populate(self, config)
        with patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)):
            for stage in ('gate1', 'evaluate', 'finalize'):
                with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, 'expected_ini_diff'):
                    paper_run.run_stage(config, stage)

    def test_cli_audits_explicit_pairs_without_overwriting_tier_summary(self):
        config = test_generic_flow.GenericFlowTests.prepare(self)
        test_generic_flow.GenericFlowTests.populate(self, config)
        path = self.experiment / 'v1/eval_ledger.json'
        ledger = load(path)
        ledger['summary'] = diagnostics.score(self.dataset, self.initial, ledger)[0]
        save(path, ledger)
        args = ['audit', '--ledger', str(path), '--baseline', str(self.experiment / 'off/eval_ledger.json'),
                '--dataset', str(self.root / 'dataset.json'), '--impl', str(path.parent / 'impl_manifest.json'),
                '--baseline-impl', str(self.experiment / 'off/impl_manifest.json'),
                '--expected-ini-diff', '{}', '--points', ledger['launches'][0]]
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(args), 0)
        verdict = json.loads(output.getvalue())
        self.assertFalse(verdict['full_signoff'])
        self.assertTrue(verdict['checks']['expected_ini_diff'])
        missing = next(name for name in ledger['population'] if name not in ledger['launches'])
        with redirect_stdout(StringIO()):
            self.assertEqual(main(args + [missing]), 1)
        self.assertEqual(load(path), ledger)

    def test_leave_one_out_reweights_and_reports_both_extremes(self):
        rows = [dict(id=name, benchmark=name[0], full_profile_weight=w, before_cpi=a, after_cpi=b)
                for name, w, a, b in [('a/1', .1, 2, 1), ('a/2', .3, 3, 3.1), ('a/3', .6, 1, 1),
                                       ('b/1', 1, 1, 1)]]
        gains = paper_report.leave_one_out(rows)
        self.assertNotIn('b/1', gains)
        self.assertAlmostEqual(gains['a/1'], math.sqrt(1.5 / 1.53) - 1)
        self.assertAlmostEqual(gains['a/2'], math.sqrt(.8 / .7) - 1)
        score = math.sqrt(1.7 / 1.63) - 1
        tiers = {'1': ['a/2', 'b/1'], '3': [r['id'] for r in rows]}
        text = paper_report._sensitivity(rows, score, tiers)
        self.assertIn('a/1（Tier 3）', text)
        self.assertIn('收益变号', text)
        self.assertIn('a/2（Tier 1、Tier 3）', text)
        self.assertEqual(paper_report._sensitivity(rows, None, tiers), '程序覆盖不全')
