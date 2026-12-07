"""A repeated functional gate must not compare an earlier funnel score."""

from unittest.mock import patch

import test_flow
import test_generic_flow
from xs_paper_flow import paper_run, runner
from xs_paper_flow.common import load, save


class Gate1ScopeTests(test_flow.Fixture):
    def test_repeated_gate_scores_its_scope_and_preserves_the_funnel_ledger(self):
        config = test_generic_flow.GenericFlowTests.prepare(self)
        test_generic_flow.GenericFlowTests.populate(self, config)
        baseline = load(self.experiment / 'off/eval_ledger.json')
        path = self.experiment / 'v1/eval_ledger.json'
        ledger = load(path)
        ledger['summary'] = paper_run.diagnostics.score(self.dataset, baseline, ledger)[0]
        save(path, ledger)
        frozen = path.read_bytes()
        spec_path = self.experiment / 'paper_spec.json'
        spec = load(spec_path)
        spec['stress_points'] = [ledger['points'][0]['id']]
        spec['guard_points'] = [ledger['points'][1]['id']]
        save(spec_path, spec)
        with (patch.object(runner, 'evaluate', side_effect=lambda p, *a: load(p)),
              patch.object(runner, 'probe_all', side_effect=AssertionError('No remote probe')),
              patch.object(runner, 'submit', side_effect=AssertionError('No simulation'))):
            result = paper_run.run_stage(self.config_path, 'gate1')
            self.assertTrue(result['v1']['checks']['weighted_formula_conservation'])
            self.assertEqual(path.read_bytes(), frozen)
            ledger['points'][0]['cycles'] += 1
            save(path, ledger)
            with self.assertRaisesRegex(ValueError, 'Gate1 failed'):
                paper_run.run_stage(self.config_path, 'gate1')
