"""Policy boundaries and exact contribution scope; no synthetic performance claims."""

import unittest
from unittest.mock import patch

from xs_paper_flow.evaluation import decision
from xs_paper_flow.runner import reserved_slots, task_slots
from xs_paper_flow import mvp


class FunnelPolicyTests(unittest.TestCase):
    def test_tier1_stops_only_with_both_conditions(self):
        self.assertEqual(decision(1, -.0021, [-.01, 0.], [])['action'], 'diagnose')
        self.assertEqual(decision(1, -.002, [-.01], [])['action'], 'tier2')
        self.assertEqual(decision(1, -.003, [.001], [])['action'], 'tier2')

    def test_tier2_exposes_positive_negative_cancellation(self):
        rows = [dict(spec_log_contribution=.01), dict(spec_log_contribution=-.009)]
        self.assertEqual(decision(2, .001, [], rows)['action'], 'diagnose')
        self.assertTrue(decision(2, .001, [], rows)['cancellation_trigger'])
        self.assertEqual(decision(2, -.0001, [], [])['action'], 'diagnose')
        self.assertEqual(decision(2, 0., [], [])['action'], 'tier3')

    def test_complete_still_does_not_enable_acceptance(self):
        self.assertEqual(decision(3, .01, [], [])['action'], 'full_complete')
        self.assertNotIn('agent_auto_accept', decision(3, .01, [], []))

    def test_pending_workers_reserve_slots_before_gem5_starts(self):
        sample = dict(gem5_pids=list(range(22)), task_pids=list(range(20)), task_worker_pids=list(range(22)))
        self.assertEqual(reserved_slots(sample), 24)
        self.assertEqual(task_slots([sample]), 22)

    def test_adaptation_requires_a_falsifiable_evidence_based_proposal(self):
        proposal = dict(status='completed', agent_auto_accept=False, next_target='l2',
                        hypothesis=None, refutation='counterevidence', evidence=['measured source'])
        with patch('xs_paper_flow.mvp.load', return_value=proposal), patch('xs_paper_flow.mvp.gate1') as gate:
            with self.assertRaisesRegex(ValueError, 'evidence-based adaptation'):
                mvp.adapt()
            gate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
