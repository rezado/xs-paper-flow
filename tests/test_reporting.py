"""Verify state replication and common-scope marginal evidence."""

import json
import math
import unittest
from unittest.mock import patch

from test_flow import Fixture
from xs_paper_flow import reporting


class ReportingTests(Fixture):
    def test_hardware_charges_every_instance_and_boundary_bucket(self):
        ini = self.root / 'hardware.ini'
        ini.write_text('[system.l2.replacement_policy]\ntype=HawkeyeRP\n'
                       'num_sets=1024\nassoc=8\npc_index_bits=12\n'
                       '[system.l3.replacement_policy]\ntype=HawkeyeRP\n'
                       'num_sets=32768\nassoc=16\npc_index_bits=12\n')
        value = reporting.hardware(dict(points=[dict(status='success', ini=str(ini))]))
        self.assertEqual(len(value['instances']), 2)
        self.assertEqual([p['occupancy_buckets_per_set'] for p in value['instances']], [17, 33])
        self.assertEqual(value['logical_state_budget_bits'], sum(p['logical_state_budget_bits'] for p in value['instances']))
        self.assertIsNone(value['complete_hardware_bits'])
        self.assertIsNone(value['area'])

    def test_transition_contributions_use_only_common_measured_scope(self):
        off, control = self.pair()
        candidate = json.loads(json.dumps(control))
        for p in control['points']:
            p['cycles'] *= 1.1
        candidate['points'] = candidate['points'][::5]
        for p in candidate['points']:
            p['cycles'] *= .9
        candidate['run_id'] = 'candidate'
        with patch('xs_paper_flow.reporting.db.connect') as connection, patch('xs_paper_flow.reporting.db.insert') as insert:
            value = reporting.transition(dict(off=off, v1=control, v2=candidate), 'code', self.dataset, 'v1', 'v2')
        self.assertEqual(value['points'], 29)
        self.assertAlmostEqual(value['metrics']['delta_spec06'], 1.1 / .9 - 1)
        row = insert.call_args.args[2]
        positive = json.loads(row['top_pos_workloads_json'])
        self.assertTrue(all(p['spec_log_contribution'] > 0 for p in positive))
        self.assertTrue(all(math.isclose(p['speedup'], 1.1 / .9 - 1) for p in positive))
        self.assertEqual(row['comparability_status'], 'same_binary_subset_estimate')


if __name__ == '__main__':
    unittest.main()
