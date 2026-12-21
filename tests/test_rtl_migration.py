"""Offline synthetic RTL logs exercise admission, scope, iteration and closure."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import common, orchestrator, paper_run, rtl_migration as rtl, schemas
from xs_paper_flow.__main__ import main
from xs_paper_flow.common import load, save, sha256


class RtlMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for module in (common, paper_run, rtl, orchestrator):
            self.enterContext(patch.object(module, 'ROOT', self.root))
        self.enterContext(patch('xs_paper_flow.runner.submit', side_effect=AssertionError('No simulation')))
        result = paper_run.start(dict(paper='Synthetic policy', paper_id='policy', title='Policy', target='rtl', baseline_policy='explicit_ledger'))
        self.experiment = Path(result['experiment'])
        self.folder = self.experiment.parent
        self.plan = load(self.folder / 'rtl_plan.json')
        self.round = load(self.folder / 'rtl_rounds.json')[0]
        self.proof = self.artifact('proof.txt', 'Synthetic review evidence')
        review = dict(conclusion='Synthetic protocol and cost review', evidence=[self.proof])
        self.plan.update(source_revision='a' * 40, rtl_revision='b' * 40,
            mappings=[dict(mechanism='mask', gem5_contract='LRU candidates', rtl_contract='Tree mask',
                           disposition='rewrite', evidence=[self.proof])],
            contracts={k: deepcopy(review) for k in rtl.CONTRACT_AREAS},
            measurement_identity={k: 'synthetic-' + k for k in rtl.IDENTITY_KEYS},
            micro_overrides=dict(warmup='0', roi='0', termination='GOOD TRAP', ram='256MB', checkpoint_profile='synthetic-micro'),
            fast_points=['gain/1', 'guard/2'], gain_points=['gain/1'], guard_points=['guard/2'],
            micro_gain_points=['cold-dirty'], micro_guard_points=['hot-dirty'],
            official_scope='synthetic-0.3c', official_points=['gain/1', 'guard/2', 'extra/3'],
            profile={p: dict(benchmark='synthetic', weight=w) for p, w in
                     zip(['gain/1', 'guard/2', 'extra/3'], [.8, .1, .1])})
        self.plan['measurement_identity']['termination'] = 'instruction_limit'
        self.plan['measurement_identity'].update(warmup='20000000', roi='20000000')
        self.round.update(hypothesis='WB touches disturb clean order', falsifier='Miss/stall unchanged',
            change='Skip one age update', source_patch=self.proof, binary=self.proof, config=self.proof,
            added_state_bits=0, cost_acceptable=True, cost_review=deepcopy(review), diagnosis=deepcopy(review),
            ablation=deepcopy(review), next_hypothesis='Protect a separately observed stash path',
            independent_review=dict(passed=True, evidence=[self.proof]))
        self.round['tier0'] = {k: dict(passed=True, evidence=[self.proof]) for k in rtl.TIER0_CHECKS}
        self.round['tier1'] = self.measure(['cold-dirty', 'hot-dirty'], [90, 105], micro=True)
        self.round['tier2'] = self.measure(self.plan['fast_points'], [95, 99])
        self.round['alignment'] = [dict(id=s['id'], official_log=s['baseline_log'], local_log=s['baseline_log'])
                                   for s in self.round['tier2']['samples']]
        self.write()

    def artifact(self, name, body):
        path = self.folder / name
        path.write_text(body)
        return dict(path=name, sha256=sha256(path))

    def native(self, name, cycles, micro=False, extra=''):
        text = 'Difftest enabled.\n'
        for stamp, count in ([(100, cycles)] if micro else [(10, 10), (100, cycles)]):
            text += f'[PERF ][time={stamp}] SimTop.core.rob: clock_cycle, {count}\n'
            text += f'[PERF ][time={stamp}] SimTop.core.rob: commitInstr, 20000000\n'
            text += f'[PERF ][time={stamp}] SimTop.core.cache: duplicate, 2\n'
            text += f'[PERF ][time={stamp}] SimTop.core.cache: duplicate, 3\n'
        return self.artifact(name, text + ('HIT GOOD TRAP\n' if micro else 'EXCEEDING CYCLE/INSTR LIMIT\n') + extra)

    def measure(self, ids, cycles, micro=False):
        samples = []
        for name, count in zip(ids, cycles):
            stem = name.replace('/', '-')
            samples.append(dict(id=name, baseline_cycles=100, baseline_instructions=20000000,
                cycles=count, instructions=20000000, returncode=0, difftest_failures=0,
                termination='GOOD TRAP' if micro else 'instruction_limit',
                baseline_log=self.native(stem + '-off.log', 100, micro),
                log=self.native(stem + '-on-' + str(count) + '.log', count, micro)))
        identity = deepcopy(self.plan['measurement_identity'])
        if micro:
            identity.update(self.plan['micro_overrides'])
        return dict(scope='synthetic', identity=identity,
                    binary_sha256=self.proof['sha256'], config_sha256=self.proof['sha256'], samples=samples)

    def write(self, rounds=None):
        save(self.folder / 'rtl_plan.json', self.plan)
        save(self.folder / 'rtl_rounds.json', rounds or [self.round])

    def stage(self, name):
        return paper_run.run_stage(self.experiment, name)

    def freeze(self):
        self.stage('spec')
        return self.stage('freeze')

    def test_cli_templates_are_strict_and_never_launch_gem5(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(['start', '--paper', 'A policy', '--target', 'rtl', '--id', 'new']), 0)
        folder = self.root / 'experiments/new'
        self.assertEqual(len(load(folder / 'flow_config.json')['stages']), 7)
        schemas.validate('rtl_plan', load(folder / 'rtl_plan.json'))
        schemas.validate('rtl_round', load(folder / 'rtl_rounds.json')[0])
        self.assertTrue(paper_run.run_stage(folder / 'experiment.json', 'spec')['passed'])
        with self.assertRaisesRegex(ValueError, 'Pin GEM5'):
            paper_run.run_stage(folder / 'experiment.json', 'freeze')

    def test_pre_audit_is_required_and_freezes_contract(self):
        with self.assertRaises(OSError):
            self.stage('gate1')
        self.freeze()
        self.plan['max_state_bits'] = 100
        self.write()
        for name in ('freeze', 'gate1', 'evaluate'):
            with self.subTest(stage=name), self.assertRaisesRegex(ValueError, 'frozen|changed after'):
                self.stage(name)

    def test_incomplete_contract_or_mutated_evidence_blocks_implementation(self):
        for key in rtl.CONTRACT_AREAS:
            old = self.plan['contracts'][key]
            self.plan['contracts'][key] = dict(conclusion='', evidence=[])
            self.write()
            with self.subTest(area=key), self.assertRaisesRegex(ValueError, 'review conclusion'):
                self.stage('freeze')
            self.plan['contracts'][key] = old
        (self.folder / 'proof.txt').write_text('changed')
        self.write()
        with self.assertRaisesRegex(ValueError, 'changed evidence'):
            self.stage('freeze')

    def test_tier0_and_adversarial_tier1_are_mandatory(self):
        self.freeze()
        self.round['tier0']['directory_sram']['passed'] = False
        self.write()
        with self.assertRaisesRegex(ValueError, 'Tier 0 failed'):
            self.stage('gate1')
        self.round['tier0']['directory_sram']['passed'] = True
        self.round['tier1']['samples'].pop()
        self.write()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            self.stage('gate1')

    def test_alignment_compares_raw_duplicate_counters_and_zero_cycles(self):
        self.freeze()
        self.assertTrue(self.stage('evaluate')['passed'])
        self.round['alignment'][0]['official_log'] = self.native('official.log', 101)
        self.write()
        with self.assertRaisesRegex(ValueError, '0-cycle bit-exact'):
            self.stage('evaluate')
        artifact = self.round['alignment'][0]['official_log']
        path = self.folder / artifact['path']
        path.write_text(path.read_text().replace('101\n', '100\n').replace('duplicate, 3', 'duplicate, 4'))
        artifact['sha256'] = sha256(path)
        self.write()
        with self.assertRaisesRegex(ValueError, '0-cycle bit-exact'):
            self.stage('evaluate')

    def test_native_denominator_and_scope_cannot_be_faked(self):
        self.freeze()
        self.round['tier2']['samples'][0]['instructions'] += 1
        self.write()
        with self.assertRaisesRegex(ValueError, 'native ROB'):
            self.stage('evaluate')
        self.round['tier2']['samples'][0]['instructions'] -= 1
        self.round['tier2']['samples'].pop()
        self.write()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            self.stage('evaluate')

    def test_ready_for_ci_is_not_final_gain(self):
        self.freeze()
        self.assertEqual(self.stage('adapt')['decision'], 'ready_for_ci')
        preview = (self.folder / 'rtl_report.md').read_text()
        self.assertIn('待正式 CI', preview)
        self.assertIn('尚未完成最终审查', preview)
        with self.assertRaisesRegex(ValueError, 'CI evidence pending'):
            self.stage('finalize')
        self.assertFalse((self.folder / 'audit_verdict.json').exists())

    def test_weak_expensive_and_regressing_candidates_iterate(self):
        self.freeze()
        for counts, bits in (([100, 100], 0), ([95, 99], 1), ([90, 110], 0)):
            self.round['tier2'] = self.measure(self.plan['fast_points'], counts)
            self.round['added_state_bits'] = bits
            result = rtl.decide([self.round], self.plan, self.folder)
            self.assertEqual(result['decision'], 'iterate')
            self.assertFalse(result['full_signoff'])
        self.round['next_hypothesis'] = ''
        with self.assertRaisesRegex(ValueError, 'next hypothesis'):
            rtl.decide([self.round], self.plan, self.folder)

    def test_round_history_is_preserved_and_budget_is_not_falsification(self):
        self.plan['max_rounds'] = 2
        self.round['tier2'] = self.measure(self.plan['fast_points'], [100, 100])
        self.write()
        self.freeze()
        self.assertEqual(self.stage('adapt')['decision'], 'iterate')
        second = deepcopy(self.round)
        second.update(round=2, variant='v2')
        self.write([self.round, second])
        self.assertEqual(self.stage('finalize')['decision'], 'stop_budget')
        self.assertFalse(load(self.folder / 'audit_verdict.json')['full_signoff'])
        self.round['change'] = 'silently change old experiment'
        self.write([self.round, second])
        with self.assertRaisesRegex(ValueError, 'immutable'):
            self.stage('adapt')

    def test_upper_bound_requires_evidence_and_insufficient_bound(self):
        self.round['tier2'] = self.measure(self.plan['fast_points'], [100, 100])
        self.round['mechanism_upper_bound_pct'] = .2
        self.write()
        self.freeze()
        with self.assertRaisesRegex(ValueError, 'Missing evidence'):
            self.stage('adapt')
        self.round['upper_bound_evidence'] = [self.proof]
        self.write()
        self.assertEqual(self.stage('finalize')['decision'], 'stop_upper_bound')
        self.assertTrue((self.folder / 'rtl_report.md').is_file())

    def test_official_scope_uses_frozen_weighted_score(self):
        self.freeze()
        self.round['tier3'] = self.measure(self.plan['official_points'], [95, 99, 95])
        self.round['tier3']['scope'] = self.plan['official_scope']
        self.write()
        result = self.stage('finalize')
        self.assertEqual(result['decision'], 'gain')
        self.assertAlmostEqual(result['official']['gain_pct'], 100 * (100 / 95.4 - 1))
        self.assertTrue(load(self.folder / 'audit_verdict.json')['full_signoff'])
        self.round['tier3']['samples'].pop()
        self.write()
        with self.assertRaisesRegex(ValueError, 'official results are immutable'):
            self.stage('adapt')

    def test_ci_failure_returns_to_diagnosis_and_iteration(self):
        self.freeze()
        self.round['next_hypothesis'] = ''
        self.write()
        self.assertEqual(self.stage('adapt')['decision'], 'ready_for_ci')
        self.round['tier3'] = self.measure(self.plan['official_points'], [120, 99, 95])
        self.round['tier3']['scope'] = self.plan['official_scope']
        self.round['next_hypothesis'] = 'Diagnose the newly observed official loser'
        self.write()
        self.assertEqual(self.stage('adapt')['decision'], 'iterate')
        with self.assertRaisesRegex(ValueError, 'not closed'):
            self.stage('finalize')

    def test_identity_binary_difftest_and_complete_official_coverage(self):
        self.freeze()
        self.round['tier2']['binary_sha256'] = 'wrong'
        self.write()
        with self.assertRaisesRegex(ValueError, 'binary/config'):
            self.stage('evaluate')
        self.round['tier2']['binary_sha256'] = self.proof['sha256']
        self.round['tier2']['samples'][0]['difftest_failures'] = 1
        self.write()
        with self.assertRaisesRegex(ValueError, 'DiffTest'):
            self.stage('evaluate')
        self.round['tier2']['samples'][0]['difftest_failures'] = 0
        self.round['tier3'] = self.measure(self.plan['fast_points'], [95, 99])
        self.round['tier3']['scope'] = self.plan['official_scope']
        self.write()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            self.stage('finalize')

    def test_partial_roi_and_missing_terminal_marker_cannot_pass(self):
        self.freeze()
        sample = self.round['tier2']['samples'][0]
        original = (self.folder / sample['log']['path']).read_text()
        for body in (original.replace('20000000', '1000000'),
                     original.replace('EXCEEDING CYCLE/INSTR LIMIT', 'unfinished')):
            sample['log'] = self.artifact('partial.log', body)
            self.write()
            with self.assertRaisesRegex(ValueError, 'native ROB|termination'):
                self.stage('evaluate')

    def test_real_flow_produces_a_scoped_rtl_report_without_simulation(self):
        self.round['tier3'] = self.measure(self.plan['official_points'], [95, 99, 95])
        self.round['tier3']['scope'] = self.plan['official_scope']
        self.write()
        config = load(self.experiment)
        config['experiment_dir'] = str(self.folder)
        save(self.experiment, config)
        with patch.dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src')):
            result = orchestrator.run(self.folder / 'flow_config.json', self.folder / 'state.json')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['completed'], list(orchestrator.STAGES))
        self.assertEqual(load(self.folder / 'experiment_summary.json')['decision'], 'gain')
        self.assertIn('synthetic-0.3c', (self.folder / 'rtl_report.md').read_text())


class WorkedExampleTests(unittest.TestCase):
    def test_archived_real_denominators_reproduce_every_reported_geomean(self):
        path = Path(__file__).resolve().parents[1] / 'docs/examples/clean_first_plru.evidence.json'
        evidence = load(path)
        baseline = evidence['runs']['plru']
        counts = dict(local_raw=0, historical_receipt=0)
        for policy, runs in evidence['runs'].items():
            self.assertEqual(set(runs), set(baseline))
            ratios = []
            for point, row in runs.items():
                before = baseline[point]
                ratios.append((before['cycles'] / before['instructions']) /
                              (row['cycles'] / row['instructions']))
                counts[row['verification']] += 1
            self.assertAlmostEqual(100 * math.expm1(sum(map(math.log, ratios)) / len(ratios)),
                                   evidence['geomeans_pct'][policy])
        self.assertEqual(counts, evidence['verification_counts'])
        # These historical snapshots do not contain verified official CI results.
        for candidate in ('hard', 'improved'):
            self.assertIsNone(evidence['ci'][candidate]['official_gain_pct'])
            self.assertFalse(evidence['ci'][candidate]['baseline_alignment_verified'])


if __name__ == '__main__':
    unittest.main()
