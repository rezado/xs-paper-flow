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
        with patch('xs_paper_flow.reporting.db.connect'), patch('xs_paper_flow.reporting.db.insert') as insert, patch('xs_paper_flow.reporting.db.counter_deltas', return_value=[]):
            value = reporting.transition(dict(off=off, v1=control, v2=candidate), 'code', self.dataset, 'v1', 'v2')
        self.assertEqual(value['points'], 29)
        self.assertAlmostEqual(value['metrics']['delta_spec06'], 1.1 / .9 - 1)
        row = insert.call_args.args[2]
        positive = json.loads(row['top_pos_workloads_json'])
        self.assertTrue(all(p['scoped_spec_log_contribution'] > 0 for p in positive))
        self.assertTrue(all(math.isclose(p['rel_gain'], 1.1 / .9 - 1) for p in positive))
        self.assertEqual(row['comparability_status'], 'partial_coverage')

    def test_final_review_cannot_accept_changed_database_inputs(self):
        summary = dict(paper_id='fixture', variants={'off': {'run_id': 'a'}, 'v2': {'run_id': 'b'}},
            full_signoff=False, database_audit={'source_db_unchanged': True}, resource_audit={'passed': True})
        database = self.root / 'database'
        for mutate in (False, True):
            state = {'changed': False}
            def review(*args, **kwargs):
                state['changed'] = mutate
                return dict(role='independent_auditor', status='completed', passed=True,
                            errors=[], evidence=[], limitations=[], agent_auto_accept=False)
            def fingerprint(path):
                return ('b' if state['changed'] and str(path) == str(database) else 'a') * 64
            with (patch.object(reporting, 'EXPERIMENT', self.root / 'experiment'),
                  patch.object(reporting, 'ROOT', self.root), patch.object(reporting, 'DATABASE', database),
                  patch.object(reporting, 'REPORT', self.root / 'report.md'),
                  patch.object(reporting, 'collect', return_value=summary),
                  patch.object(reporting, 'ensure_cleanup'), patch.object(reporting, 'xs_perf_report'),
                  patch.object(reporting, 'render'), patch.object(reporting, 'sha256', side_effect=fingerprint),
                  patch.object(reporting.orchestrator, 'call_agent', side_effect=review)):
                if mutate:
                    with self.assertRaisesRegex(ValueError, 'Audit input changed'):
                        reporting.finalize()
                else:
                    reporting.finalize()
                verdict = json.loads((self.root / 'experiment/audit_verdict.json').read_text())
                self.assertEqual(verdict['passed'], not mutate)
                self.assertFalse(verdict['full_signoff'])


if __name__ == '__main__':
    unittest.main()
