"""Offline tests verify gates and arithmetic; they are not GEM5 measurements."""

from copy import deepcopy
import json
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import auditor, db, diagnostics, orchestrator, runner, schemas
from xs_paper_flow.common import digest, load, save, sha256


def dataset():
    points = []
    for bm in range(29):
        for i in range(5):
            workload = f'bm{bm}_input{int(i > 0 and bm < 26)}'
            points.append(dict(id=f'{workload}/{i}', workload=workload, benchmark=f'bm{bm}',
                 suite='int' if bm < 12 else 'fp', weight=.1, instructions=1000000000.,
                 baseline_cpi=1., seconds=100., tea={}, profile_scope='test_fixture'))
    return dict(points=points, changes=[], sources={}, inventory=[], limitations=[])


class Fixture(unittest.TestCase):
    def setUp(self):
        temp_root = Path.home() / '.tmp/xs-paper-flow-tests'
        temp_root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=temp_root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dataset = dataset()

    def identity(self):
        result = dict(git_sha='a' * 40, source_base_git_sha='b' * 40,
                      profile_sha256='c' * 64, restorer_sha256='d' * 64)
        for key in ('binary', 'ref', 'config_script'):
            p = self.root / key
            p.write_text('test fixture ' + key)
            result[key] = str(p)
            result[key + '_sha256'] = sha256(p)
        return result

    def pair(self):
        baseline = runner.new_ledger('test-paper', 'off', self.identity(), self.dataset, [], [])
        self.ini = self.root / 'config.ini'
        self.ini.write_text('[system.cpu]\ntype=DerivO3CPU\nenable_difftest=true\n'
                            'enable_mem_dedup=true\nenableTea=true\nenableDip=true\n'
                            'warmupInstCount=20000000\nmax_insts_any_thread=40000000\n')
        stats = self.root / 'stats.txt'
        stats.write_text('---------- Begin Simulation Statistics ----------\n'
                         'system.cpu.committedInsts 20000000 # count\n'
                         'system.cpu.numCycles 30000000 # count\n'
                         '---------- End Simulation Statistics ----------\n')
        log = self.root / 'run.log'
        log.write_text('Exiting because a thread reached the max instruction count\n')
        for point in self.dataset['points']:
            row = dict(id=point['id'], status='success', node='node033', returncode=0,
                 instructions=20000000, cycles=30000000, difftest_failures=0,
                 wall_seconds=100., ini=str(self.ini), ini_sha256=sha256(self.ini),
                 stats=str(stats), stats_sha256=sha256(stats), log=str(log),
                 log_sha256=sha256(log), checkpoint_sha256=digest(point['id']), counters={})
            baseline['points'].append(row)
            baseline['launches'].append(point['id'])
        candidate = deepcopy(baseline)
        candidate.update(variant='on', run_id='candidate')
        return baseline, candidate


class ContractTests(Fixture):
    def test_export_all_contracts(self):
        for name, kind in schemas.CONTRACTS.items():
            value = schemas.json_schema(kind)
            self.assertFalse(value['additionalProperties'])
            self.assertEqual(set(value['required']), set(value['properties']))

    def test_ledger_roundtrip(self):
        a, _ = self.pair()
        schemas.validate('eval_ledger', a)
        save(self.root / 'ledger.json', a)
        self.assertEqual(load(self.root / 'ledger.json'), a)

    def test_reject_extra_and_missing_fields(self):
        a, _ = self.pair()
        for mutation in ('extra', 'missing'):
            b = deepcopy(a)
            if mutation == 'extra':
                b['hidden'] = 1
            else:
                del b['seed']
            with self.assertRaises(ValueError):
                schemas.validate('eval_ledger', b)

    def test_boolean_is_not_integer(self):
        a, _ = self.pair()
        a['seed'] = True
        with self.assertRaises(ValueError):
            schemas.validate('eval_ledger', a)

    def test_auto_accept_cannot_be_enabled(self):
        a, _ = self.pair()
        a['agent_auto_accept'] = True
        with self.assertRaises(ValueError):
            schemas.validate('eval_ledger', a)

    def test_nonfinite_counter_is_rejected(self):
        a, _ = self.pair()
        a['points'][0]['counters']['x'] = math.nan
        with self.assertRaises(ValueError):
            schemas.validate('eval_ledger', a)

    def test_failed_difftest_cannot_be_success(self):
        a, _ = self.pair()
        a['points'][0]['difftest_failures'] = 1
        with self.assertRaises(ValueError):
            schemas.validate('eval_ledger', a)

    def test_short_roi_cannot_be_formal(self):
        a, _ = self.pair()
        a['points'][0]['instructions'] = 100000
        with self.assertRaises(ValueError):
            schemas.validate('eval_ledger', a)


class RunnerTests(Fixture):
    def test_nested_unique_tiers_and_input_coverage(self):
        tiers = runner.tier_plan(self.dataset)
        self.assertEqual([len(tiers[str(i)]) for i in (1, 2, 3)], [29, 55, 145])
        lookup = {p['id']: p for p in self.dataset['points']}
        self.assertEqual(len({lookup[n]['benchmark'] for n in tiers['1']}), 29)
        self.assertEqual(len({lookup[n]['workload'] for n in tiers['2']}), 55)
        self.assertEqual(len(set(tiers['3'])), 145)
        self.assertEqual(tiers['2'][:29], tiers['1'])
        self.assertEqual(tiers['3'][:55], tiers['2'])

    def test_resume_never_relaunches_failed_or_success_points(self):
        ledger = runner.new_ledger('p', 'v', self.identity(), self.dataset, [], [])
        first = ledger['tiers']['1'][:2]
        ledger['launches'] = first
        self.assertEqual(len(runner.pending(ledger, 1)), 27)
        self.assertFalse(set(first) & set(runner.pending(ledger, 3)))

    def test_duplicate_launch_is_rejected(self):
        a, _ = self.pair()
        a['launches'].append(a['launches'][0])
        with self.assertRaises(ValueError):
            runner.pending(a, 2)

    def test_node035_prohibited_before_ssh(self):
        with patch('subprocess.run') as run:
            with self.assertRaises(ValueError):
                runner.probe('node035')
            run.assert_not_called()

    def test_node_admission_limits(self):
        import subprocess
        for cpu, mem, count, expected in [(.7, 100, 23, True), (.71, 200, 0, False),
                                         (.1, 99, 0, False), (.1, 500, 24, False)]:
            output = json.dumps(dict(cpu_busy=cpu, available_gib=mem, gem5_pids=list(range(count)), task_pids=[]))
            with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, output, '')):
                self.assertEqual(runner.probe('node033')['admitted'], expected)

    def test_concurrency_cap_rejected(self):
        with self.assertRaises(ValueError):
            runner.evaluate(self.root / 'none', self.dataset, 1, max_jobs=65)

    def test_native_ini_flags(self):
        self.pair()
        self.assertEqual(runner.validate_native_ini(self.ini), 'system.cpu')
        self.ini.write_text(self.ini.read_text().replace('enableDip=true', 'enableDip=false'))
        with self.assertRaises(ValueError):
            runner.validate_native_ini(self.ini)


class AuditTests(Fixture):
    def test_complete_pair_passes_but_never_auto_accepts(self):
        a, b = self.pair()
        result = auditor.audit(a, b, self.dataset)
        self.assertTrue(result['passed'], result['errors'])
        self.assertTrue(result['full_signoff'])
        self.assertFalse(result['agent_auto_accept'])

    def test_subset_never_full_signoff(self):
        a, b = self.pair()
        wanted = b['tiers']['1']
        b['points'] = [p for p in b['points'] if p['id'] in wanted]
        result = auditor.audit(a, b, self.dataset, wanted)
        self.assertTrue(result['passed'], result['errors'])
        self.assertFalse(result['full_signoff'])

    def test_mixed_binary_and_missing_coverage_fail(self):
        a, b = self.pair()
        b['identity']['binary_sha256'] = 'f' * 64
        b['points'].pop()
        result = auditor.audit(a, b, self.dataset)
        self.assertFalse(result['checks']['same_binary'])
        self.assertFalse(result['checks']['scope_complete'])

    def test_ini_whitelist_is_exact(self):
        self.pair()
        after = self.root / 'after.ini'
        after.write_text(self.ini.read_text().replace('enableTea=true', 'enableTea=false'))
        self.assertIn('system.cpu.enableTea', auditor.ini_diff(self.ini, after, []))
        self.assertEqual(auditor.ini_diff(self.ini, after, ['system.cpu.enableTea']), {})

    def test_raw_denominator_and_hash_tampering_fail(self):
        a, b = self.pair()
        Path(b['points'][0]['stats']).write_text('corrupted')
        self.assertFalse(auditor.audit(a, b, self.dataset)['passed'])


class DiagnosisTests(Fixture):
    def test_score_uses_runtime_geomean(self):
        a, b = self.pair()
        for p in b['points']:
            p['cycles'] = 24000000
        metrics, contributions, ratios = diagnostics.score(self.dataset, a, b)
        self.assertAlmostEqual(metrics['delta_spec06'], .25)
        self.assertAlmostEqual(metrics['delta_specint'], .25)
        self.assertTrue(all(r['weighted_delta_cpi'] < 0 for r in contributions))

    def test_score_subset_is_estimate_and_missing_bm_null(self):
        a, b = self.pair()
        b['points'] = b['points'][:5]
        metrics, _, _ = diagnostics.score(self.dataset, a, b)
        self.assertIsNone(metrics['delta_spec06'])

    def test_no_old_binary_scoring(self):
        a, b = self.pair()
        b['identity']['binary_sha256'] = 'e' * 64
        with self.assertRaises(ValueError):
            diagnostics.score(self.dataset, a, b)

    def test_prediction_missing_is_not_zero(self):
        a, b = self.pair()
        result = diagnostics.prediction_checks([dict(metric='missing', direction='decrease')], a, b)
        self.assertIsNone(result[0]['matched'])
        result = diagnostics.prediction_checks([dict(metric='observer', direction='nonzero')], a, b)
        self.assertIsNone(result[0]['after'])


class DatabaseTests(Fixture):
    def initialize(self):
        source = self.root / 'source.sqlite'
        with sqlite3.connect(source) as conn:
            conn.executescript((Path(__file__).parent / 'fixtures/performance_schema.sql').read_text())
        conn.close()
        destination = self.root / 'independent.sqlite'
        before = sha256(source)
        db.initialize(destination, source)
        self.assertEqual(before, sha256(source))
        return source, destination

    def test_copy_preserves_18_tables_and_adds_exactly_two(self):
        source, destination = self.initialize()
        db.initialize(destination, source)
        with db.connect(destination, True) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 20)
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_cannot_copy_onto_source(self):
        with self.assertRaises(ValueError):
            db.initialize(self.root / 'same', self.root / 'same')

    def test_compatible_ingest_is_idempotent_and_conflicts_rollback(self):
        _, destination = self.initialize()
        a, _ = self.pair()
        a['points'][0]['counters']['system.l3.demandMisses::total'] = 20.
        db.ingest(destination, a, self.dataset, str(self.root / 'ledger.json'))
        db.ingest(destination, a, self.dataset, str(self.root / 'ledger.json'))
        with db.connect(destination, True) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM slice_results').fetchone()[0], 145)
            self.assertEqual(conn.execute('SELECT count(*) FROM counter_values').fetchone()[0], 1)
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
        a['points'][0]['cycles'] += 1
        with self.assertRaises(ValueError):
            db.ingest(destination, a, self.dataset, 'bad')


class OrchestratorTests(Fixture):
    def config(self, approval=False):
        evidence = self.root / 'evidence.txt'
        evidence.write_text('fixture only')
        config = dict(require_spec_approval=approval, stages=[dict(name=name, commands=[],
             evidence=[dict(path=str(evidence))]) for name in orchestrator.STAGES])
        path = self.root / 'flow.json'
        save(path, config)
        return path

    def test_spec_approval_stops_before_implementation(self):
        path = self.config(True)
        state = orchestrator.run(path, self.root / 'state.json')
        self.assertEqual(state['completed'], ['paper_spec'])
        self.assertEqual(state['status'], 'awaiting_spec_approval')

    def test_gate1_requires_real_audit_contract(self):
        path = self.config()
        with self.assertRaisesRegex(ValueError, 'independent audit'):
            orchestrator.run(path, self.root / 'state.json')
        self.assertEqual(load(self.root / 'state.json')['completed'], ['paper_spec', 'implementation'])

    def test_resume_rejects_mutated_flow(self):
        path = self.config(True)
        orchestrator.run(path, self.root / 'state.json')
        config = load(path)
        config['require_spec_approval'] = False
        save(path, config)
        with self.assertRaisesRegex(ValueError, 'different flow'):
            orchestrator.run(path, self.root / 'state.json')


if __name__ == '__main__':
    unittest.main()
