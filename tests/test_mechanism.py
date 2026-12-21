"""Local, paired microarchitecture diagnostics and route protection."""

from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from test_flow import Fixture
import test_generic_flow
from xs_paper_flow import diagnostics, evaluation, mechanism, paper_report, paper_run, runner
from xs_paper_flow.common import load, save, sha256


class MechanismTests(Fixture):
    def paired(self, cycles=(27000000, 36000000, 30000001), instructions=(20000000,)*3):
        self.dataset['points'] = self.dataset['points'][1:4]
        baseline, candidate = self.pair()
        signals = [dict(metric='target_misses', direction='decrease'),
                   dict(metric='active', direction='nonzero')]
        for i, (a, b) in enumerate(zip(baseline['points'], candidate['points'])):
            b.update(cycles=cycles[i], instructions=instructions[i])
            for point, misses, blocked in [(a, 500, 100), (b, [200, 450, 500][i], [40, 130, 100][i])]:
                path = self.root / (point['id'].replace('/', '-') + ('-a' if point is a else '-b'))
                raw = Path(point['stats']).read_text()
                head, tail = raw.rsplit('---------- End Simulation Statistics', 1)
                head = head.replace('30000000 # count', f"{point['cycles']} # count")
                head = head.replace('20000000 # count', f"{point['instructions']} # count")
                path.write_text(head + f'target_misses {misses}\n' + ('active 1\n' if point is b else '') +
                    ''.join(f'system.l2_wrappers.slices{j}.inner_cache.blockedCycles::no_mshrs {blocked}\n'
                            for j in range(4)) + '---------- End Simulation Statistics' + tail)
                point.update(stats=str(path), stats_sha256=sha256(path))
        return baseline, candidate, signals

    def test_negative_mean_with_opposing_slices_keeps_gating_hypothesis(self):
        a, b, signals = self.paired()
        result = diagnostics.diagnose(dict(paper_id='mixed', expected_signals=signals),
                                      self.dataset, a, b, self.root, use_xs_perf=False)
        review = load(self.root / 'mechanism_review.json')
        self.assertLess(result['metrics']['delta_spec06'], 0)
        self.assertEqual(review['status'], 'promising_needs_gating')
        self.assertEqual(review['gainers'], [a['launches'][0]])
        self.assertEqual(review['losers'], [a['launches'][1]])
        self.assertEqual(review['workloads']['gainers'], [])
        self.assertAlmostEqual(review['workloads']['losers'][0]['speedup'], 90000000 / 93000001 - 1)
        self.assertEqual(review['contrasting_pressure'], ['l2_mshr_blocked_ki'])
        self.assertEqual(review['signal_consistency'][0]['losers'], dict(matched=1, measured=1))
        self.assertAlmostEqual(review['points'][0]['pressure']['l2_mshr_blocked_ki']['delta'], -.012)
        self.assertIsNone(review['points'][0]['signals'][1]['before'])
        self.assertTrue(review['points'][0]['signals'][1]['matched'])
        self.assertEqual(result['prediction_checks'], diagnostics.prediction_checks(signals, a, b))
        self.assertIn('限流', result['next_variant'])
        self.assertFalse(review['agent_auto_accept'])

    def test_unmatched_signal_missing_slice_or_observer_only_cannot_establish_gate(self):
        a, b, signals = self.paired()
        rows = diagnostics.score(self.dataset, a, b)[1]
        review, _ = diagnostics.mechanism_review(rows, signals, a, b, self.root)
        for matched in (False, None):
            changed = deepcopy(review['points'])
            changed[0]['signals'][0]['matched'] = matched
            result = mechanism.summarize(changed)
            self.assertEqual(result['status'], 'mixed_confounded')
            self.assertEqual(result['signal_consistency'][0]['gainers']['measured'], int(matched is not None))
        observer, _ = diagnostics.mechanism_review(rows, signals[1:], a, b, self.root)
        self.assertEqual(observer['status'], 'mixed_confounded')
        path = Path(b['points'][1]['stats'])
        path.write_text(path.read_text().replace('slices3.', 'missing.'))
        missing, _ = diagnostics.mechanism_review(rows, signals, a, b, self.root)
        self.assertEqual(missing['status'], 'mixed_confounded')
        self.assertIsNone(missing['points'][1]['pressure']['l2_mshr_blocked_ki']['delta'])
        self.assertFalse(missing['contrasting_pressure'])

    def test_primary_signal_is_not_independent_interference(self):
        a, b, _ = self.paired()
        rows = diagnostics.score(self.dataset, a, b)[1]
        signals = [dict(metric=mechanism.PRESSURE_COUNTERS['l2_mshr_blocked_ki'][0], direction='decrease')]
        review, _ = diagnostics.mechanism_review(rows, signals, a, b, self.root)
        self.assertTrue(review['points'][0]['signals'][0]['matched'])
        self.assertFalse(review['contrasting_pressure'])
        self.assertEqual(review['status'], 'mixed_confounded')

    def test_pressure_delta_does_not_imply_a_separating_high_watermark(self):
        a, b, signals = self.paired()
        rows = diagnostics.score(self.dataset, a, b)[1]
        review, _ = diagnostics.mechanism_review(rows, signals, a, b, self.root)
        self.assertEqual(review['separable_high_pressure'], ['l2_mshr_blocked_ki'])
        points = review['points']
        points[0]['pressure']['l2_mshr_blocked_ki'] = dict(before=22., after=10., delta=-12.)
        changed = mechanism.summarize(points)
        self.assertEqual(changed['contrasting_pressure'], ['l2_mshr_blocked_ki'])
        self.assertFalse(changed['separable_high_pressure'])
        self.assertIn('收窄触发范围', changed['next_experiment'])
        self.assertNotIn('高压限流', changed['next_experiment'])

    def test_consistency_requires_every_material_slice_and_uses_actual_denominators(self):
        a, b, signals = self.paired(cycles=(27000000, 18000000, 36000000),
                                    instructions=(20000000, 10000000, 20000000))
        rows = diagnostics.score(self.dataset, a, b)[1]
        review, _ = diagnostics.mechanism_review(rows, signals, a, b, self.root)
        self.assertEqual(len(review['losers']), 2)
        self.assertAlmostEqual(review['points'][1]['pressure']['l2_mshr_blocked_ki']['after'], .052)
        self.assertEqual(review['status'], 'mixed_confounded')
        self.assertFalse(review['contrasting_pressure'])
        self.assertEqual(mechanism.summarize(review['points'][1:])['status'], 'insufficient_evidence')
        self.assertEqual(mechanism.summarize(review['points'][:1])['status'], 'local_gain_observed')

    def test_extra_gate_winner_protects_route_without_changing_tier_estimate(self):
        loss = dict(id='loss', speedup=-.01, spec_log_contribution=-.003)
        gain = dict(id='gain', speedup=.012, spec_log_contribution=.0001)
        for tier in (1, 2):
            choice = evaluation.decision(tier, -.003, [], [loss], route_rows=[loss, gain])
            self.assertEqual(choice['action'], 'diagnose')
            self.assertEqual(choice['route_status'], 'continue_route_distill')
            if tier == 2:
                self.assertEqual(choice['positive_log_contribution'], 0)
                self.assertFalse(choice['cancellation_trigger'])
        self.assertEqual(evaluation.decision(1, -.003, [], [loss, gain])['route_status'], 'continue_route_distill')

    def test_tier_decision_uses_successful_extra_pairs_only_for_route(self):
        config = test_generic_flow.GenericFlowTests.prepare(self)
        test_generic_flow.GenericFlowTests.populate(self, config)
        path = self.experiment / 'v1/eval_ledger.json'
        ledger = load(path)
        extra = deepcopy(next(p for p in self.initial['points'] if p['id'] not in ledger['launches']))
        ledger['points'].append(extra)
        ledger['launches'].append(extra['id'])
        initial_stats = Path(extra['stats']).read_text()
        for p in ledger['points']:
            p['cycles'] = 29700000 if p is extra else 30300000
            stats = self.root / p['id'] / 'candidate-stats.txt'
            stats.write_text(initial_stats.replace('30000000 # count', f"{p['cycles']} # count"))
            p.update(stats=str(stats), stats_sha256=sha256(stats))
        save(path, ledger)
        with patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)):
            tier, = paper_run.run_stage(config, 'evaluate')['v1']['tiers']
        self.assertEqual(tier['decision']['extra_winners'], [extra['id']])
        self.assertEqual(tier['decision']['route_status'], 'continue_route_distill')
        self.assertAlmostEqual(tier['metrics']['delta_spec06'], 300 / 303 - 1)
        self.assertEqual(tier['covered_points'], len(ledger['tiers']['1']))

    def test_final_audit_and_archive_retain_scope_and_reject_stale_counter_evidence(self):
        config = test_generic_flow.GenericFlowTests.prepare(self)
        test_generic_flow.GenericFlowTests.populate(self, config)
        with patch.object(runner, 'evaluate', side_effect=AssertionError('offline')):
            paper_run.run_stage(config, 'diagnose')
            summary = paper_run.run_stage(config, 'finalize')
        variant = self.experiment / 'v1'
        evidence = variant / 'diagnostics/mechanism_review.json'
        self.assertIn(str(evidence), load(variant / 'audit_verdict.json')['evidence'])
        self.assertIn(str(evidence), load(self.experiment / 'audit_verdict.json')['evidence'])
        self.assertEqual(summary['variants']['v1']['mechanism_status'], 'mixed_confounded')
        self.assertIn('mixed_confounded', (self.experiment / 'paper_report.md').read_text())
        self.assertIn('缺测', (self.experiment / 'paper_report.md').read_text())
        self.assertFalse(summary['full_signoff'])
        path = variant / 'eval_ledger.json'
        ledger = load(path)
        ledger['points'][0]['stats_sha256'] = 'b' * 64
        save(path, ledger)
        with self.assertRaisesRegex(ValueError, 'Stale mechanism'):
            paper_report.from_archive(self.experiment, self.root / 'offline.md')
