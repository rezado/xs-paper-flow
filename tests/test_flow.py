"""Offline tests verify gates and arithmetic; they are not GEM5 measurements."""

from copy import deepcopy
from dataclasses import MISSING, fields
import json
import math
import os
from pathlib import Path
import sqlite3
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import auditor, db, diagnostics, orchestrator, runner, schemas
from xs_paper_flow.common import digest, load, save, sha256


def dataset():
    points = []
    benchmarks = ['perlbench', 'bzip2', 'gcc', 'mcf', 'gobmk', 'hmmer', 'sjeng',
                  'libquantum', 'h264ref', 'omnetpp', 'astar', 'xalancbmk',
                  'bwaves', 'gamess', 'milc', 'zeusmp', 'gromacs', 'cactusADM',
                  'leslie3d', 'namd', 'dealII', 'soplex', 'povray', 'calculix',
                  'GemsFDTD', 'tonto', 'lbm', 'wrf', 'sphinx3']
    for bm in range(29):
        for i in range(5):
            workload = f'{benchmarks[bm]}_input{int(i > 0 and bm < 26)}'
            points.append(dict(id=f'{workload}/{i}', workload=workload, benchmark=benchmarks[bm],
                 suite='int' if bm < 12 else 'fp', weight=.1, instructions=1000000000.,
                 baseline_cpi=1., seconds=100., tea={}, profile_scope='test_fixture'))
    return dict(points=points, changes=[], sources={}, inventory=[], limitations=[])


class Fixture(unittest.TestCase):
    def setUp(self):
        temp_root = Path(os.environ.get('TMPDIR', Path.home() / '.tmp/xs-paper-flow-tests'))
        temp_root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=temp_root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dataset = dataset()
        archive = self.root / 'archive'
        (archive / 'json').mkdir(parents=True)
        (archive / 'gcpt').mkdir()
        (archive / 'gcpt/gcpt.bin').write_text('fixture restorer')
        profile = {}
        for p in self.dataset['points']:
            profile.setdefault(p['workload'], dict(insts=p['instructions'], points={}))['points'][p['id'].rsplit('/', 1)[1]] = p['weight']
        save(archive / 'json/checkpoints_cov0.3.json', profile)
        self.archive = archive
        patcher = patch('xs_paper_flow.common.ARCHIVE', archive)
        patcher.start()
        self.addCleanup(patcher.stop)
        proof = patch('xs_paper_flow.auditor.verify_impl', return_value=True)
        proof.start()
        self.addCleanup(proof.stop)

    def identity(self):
        result = dict(git_sha='a' * 40, source_base_git_sha='b' * 40,
                      profile_sha256=sha256(self.archive / 'json/checkpoints_cov0.3.json'),
                      restorer_sha256=sha256(self.archive / 'gcpt/gcpt.bin'))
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
                            'warmupInstCount=20000000\nmax_insts_any_thread=40000000\n'
                            + 'difftest_ref_so=' + baseline['identity']['ref'] + '\n')
        stats = self.root / 'stats.txt'
        stats.write_text('---------- Begin Simulation Statistics ----------\n'
                         'system.cpu.committedInsts 20000000 # warmup\n'
                         'system.cpu.numCycles 30000000 # warmup\n'
                         '---------- End Simulation Statistics ----------\n'
                         '---------- Begin Simulation Statistics ----------\n'
                         'system.cpu.committedInsts 20000000 # count\n'
                         'system.cpu.numCycles 30000000 # count\n'
                         '---------- End Simulation Statistics ----------\n')
        for point in self.dataset['points']:
            folder = self.root / point['id']
            folder.mkdir(parents=True, exist_ok=True)
            driver = folder / 'driver.py'
            identity = baseline['identity']
            driver.write_text('import runpy,sys\nfrom _m5 import core\ncore.seedRandom(1)\n'
                + f'sys.path.insert(0, {str(Path(identity["config_script"]).parent.parent)!r})\n'
                + f'runpy.run_path({identity["config_script"]!r}, run_name="__m5_main__")\n')
            checkpoint = self.archive / 'checkpoint' / point['id'] / 'fixture_memory_.zstd'
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            checkpoint.write_text(json.dumps(point['id']))
            command = [identity['binary'], '--outdir=' + str(folder), str(driver), '--difftest-ref-so=' + identity['ref'],
                       '--generic-rv-cpt=' + str(checkpoint), '--gcpt-restorer=' + str(self.archive / 'gcpt/gcpt.bin')]
            save(folder / 'launch.json', dict(command=command, job=dict(id=point['id'],
                 identity=identity, parameter_args=[], checkpoint=str(checkpoint)), checkpoint_sha256=digest(point['id'])))
            log = folder / 'run.log'
            log.write_text('command line: ' + shlex.join(command) + '\nExiting @ tick 999 because a thread reached the max instruction count\n')
            row = dict(id=point['id'], status='success', node='fixture-worker', returncode=0,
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
            required = {f.name for f in fields(kind) if f.default is MISSING and f.default_factory is MISSING}
            self.assertEqual(set(value['required']), required)
            self.assertLessEqual(required, set(value['properties']))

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

    def test_nonpositive_roi_cannot_be_formal(self):
        a, _ = self.pair()
        a['points'][0]['instructions'] = 0
        with self.assertRaises(ValueError):
            schemas.validate('eval_ledger', a)

    def test_native_retirement_group_uses_actual_denominator(self):
        a, _ = self.pair()
        a['points'][0]['instructions'] = 20000013
        schemas.validate('eval_ledger', a)
        a['points'][0]['instructions'] = 19999980
        schemas.validate('eval_ledger', a)


class RunnerTests(Fixture):
    def test_health_probe_does_not_count_itself_as_a_worker(self):
        process = subprocess.Popen([sys.executable, '-c', runner.PROBE], text=True, stdout=subprocess.PIPE)
        output, _ = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0)
        self.assertNotIn(process.pid, json.loads(output)['task_worker_pids'])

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

    def test_results_without_launch_ids_are_rejected(self):
        a, _ = self.pair()
        a['launches'] = []
        with self.assertRaises(ValueError):
            runner.pending(a, 1)

    def test_unconfigured_node_prohibited_before_ssh(self):
        with patch('subprocess.run') as run:
            with self.assertRaises(ValueError):
                runner.probe('unconfigured-worker')
            run.assert_not_called()

    def test_node_admission_limits(self):
        import subprocess
        for cpu, mem, count, expected in [(.7, 100, 23, True), (.71, 200, 0, False),
                                         (.1, 99, 0, False), (.1, 500, 24, False)]:
            output = json.dumps(dict(cpu_busy=cpu, available_gib=mem, gem5_pids=list(range(count)), task_pids=[]))
            with (patch.object(runner, 'NODES', ('fixture-worker',)),
                  patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, output, ''))):
                self.assertEqual(runner.probe('fixture-worker')['admitted'], expected)

    def test_concurrency_cap_rejected(self):
        with self.assertRaises(ValueError):
            runner.evaluate(self.root / 'none', self.dataset, 1, max_jobs=241)

    def test_native_ini_flags(self):
        self.pair()
        self.assertEqual(runner.validate_native_ini(self.ini), 'system.cpu')
        self.ini.write_text(self.ini.read_text().replace('enableDip=true', 'enableDip=false'))
        with self.assertRaises(ValueError):
            runner.validate_native_ini(self.ini)

    def test_classification_reads_native_raw_evidence(self):
        a, _ = self.pair()
        record = a['points'][0]
        out = Path(record['log']).parent
        (out / 'm5out').mkdir()
        (out / 'm5out/config.ini').symlink_to(record['ini'])
        (out / 'm5out/stats.txt').symlink_to(record['stats'])
        measured, closure = runner.classify(record, out)
        self.assertEqual(measured['status'], 'success', closure)
        self.assertEqual(measured['instructions'], 20000000)
        self.assertTrue(closure['passed'])
        self.assertFalse((out / 'result.json').exists())

    def test_resume_reserved_but_unsubmitted_launch_without_duplicate(self):
        a, _ = self.pair()
        success = a['points'][0]
        name = success['id']
        a['points'] = [dict(success, status='running')]
        a['launches'] = [name]
        path = self.root / 'ledger.json'
        save(path, a)
        samples = [dict(node=n, cpu_busy=.1, available_gib=200, admitted=True,
                        gem5_pids=[], task_pids=[]) for n in ['fixture-worker']]
        states = [{name: dict(ready=False, launched=False, busy=False)},
                  {name: dict(ready=True, launched=True, busy=False)}]
        with (patch.object(runner, 'NODES', ('fixture-worker',)),
              patch.object(runner, 'RUNTIME', self.root / 'runtime'),
              patch.object(runner, 'probe_all', return_value=samples),
              patch.object(runner, 'remote_state', side_effect=states),
              patch.object(runner, 'point_job', return_value={}),
              patch.object(runner, 'submit', return_value=True) as submitted,
              patch.object(runner, 'collect'),
              patch.object(runner, 'revalidate', return_value=success),
              patch('time.sleep')):
            result = runner.evaluate(path, self.dataset, 1, nodes=['fixture-worker'], max_jobs=1, selected=[name])
        submitted.assert_called_once()
        self.assertEqual(result['launches'], [name])
        self.assertEqual(result['points'][0]['status'], 'success')

    def test_existing_worker_launch_is_not_reexecuted(self):
        out = self.root / 'existing'
        out.mkdir()
        save(out / 'launch.json', {})
        with patch('subprocess.run') as execute:
            with self.assertRaisesRegex(ValueError, 'Existing launch'):
                runner.worker(dict(output=str(out)))
            execute.assert_not_called()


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

    def test_candidate_cannot_self_authorize_wildcard_whitelist(self):
        a, b = self.pair()
        b['declared_config_changes'] = ['*']
        result = auditor.audit(a, b, self.dataset)
        self.assertFalse(result['checks']['whitelist_bound_to_spec'])

    def test_actual_seed_driver_is_checked(self):
        a, b = self.pair()
        driver = self.root / a['points'][0]['id'] / 'driver.py'
        driver.write_text(driver.read_text().replace('seedRandom(1)', 'seedRandom(2)'))
        result = auditor.audit(a, b, self.dataset)
        self.assertFalse(result['checks']['launch_identity_and_seed'])

    def test_profile_weights_cannot_be_relabelled(self):
        a, b = self.pair()
        altered = deepcopy(self.dataset)
        altered['points'][0]['weight'] *= 2
        result = auditor.audit(a, b, altered)
        self.assertFalse(result['checks']['weight_conservation'])

    def test_incomplete_last_dump_and_missing_denominator_fail(self):
        a, b = self.pair()
        path = Path(b['points'][0]['stats'])
        path.write_text(path.read_text() + 'Begin Simulation Statistics\n')
        self.assertFalse(auditor.audit(a, b, self.dataset)['passed'])
        with self.assertRaises(ValueError):
            runner.parse_stats(path)

    def test_late_error_terminal_and_assertion_fail(self):
        a, b = self.pair()
        p = b['points'][0]
        path = Path(p['log'])
        path.write_text(path.read_text() + 'Assertion x failed\nExiting @ tick 1000 because failure\n')
        p['log_sha256'] = sha256(path)
        result = auditor.audit(a, b, self.dataset)
        self.assertFalse(result['checks']['normal_terminal_and_difftest'])

    def test_reported_weighted_gain_is_independently_recomputed(self):
        a, b = self.pair()
        b['summary']['delta_spec06'] = .1
        result = auditor.audit(a, b, self.dataset)
        self.assertFalse(result['checks']['weighted_formula_conservation'])

    def test_counter_ledger_cannot_disagree_with_raw_stats(self):
        a, b = self.pair()
        b['points'][0]['counters']['system.cpu.numCycles'] = 123
        result = auditor.audit(a, b, self.dataset)
        self.assertFalse(result['checks']['raw_counters_match'])

    def test_zero_raw_denominator_fails_without_exception(self):
        a, b = self.pair()
        p = b['points'][0]
        stats = Path(p['stats'])
        stats.write_text(stats.read_text().replace('system.cpu.committedInsts 20000000', 'system.cpu.committedInsts 0'))
        for ledger in (a, b):
            for row in ledger['points']:
                row['stats_sha256'] = sha256(stats)
        self.assertFalse(auditor.audit(a, b, self.dataset)['passed'])


class DiagnosisTests(Fixture):
    def test_native_hotspots_work_without_renderers_or_ledger_signal_projection(self):
        baseline, candidate = self.pair()
        output = self.root / 'diagnostics'
        raw_path = Path(candidate['points'][0]['stats'])
        raw = raw_path.read_text()
        raw_path.write_text(raw.replace('---------- End Simulation Statistics ----------',
            'system.cpu.MemDepUnit__0.mdpFalseDepAtCommit 7\n'
            'system.cpu.tea.samples 100\nsystem.cpu.tea.samplesByState::Stalled 30\n'
            'system.cpu.dip.sampledSlots 800\nsystem.cpu.dip.slotsByCause::S_REN 40\n'
            '---------- End Simulation Statistics ----------'))
        signals = [dict(metric=name, direction='decrease', rationale='synthetic') for name in
                   ('system.cpu.MemDepUnit__0.mdpFalseDepAtCommit', 'missing')]
        with patch.object(diagnostics, 'tool', side_effect=AssertionError('No renderer')):
            diagnostics.diagnose(dict(paper_id='synthetic', expected_signals=signals),
                                 self.dataset, baseline, candidate, output, use_xs_perf=False)
        points = load(output / 'hotspot_evidence.json')['points']
        self.assertTrue(points)
        for point in points:
            self.assertEqual(set(point['sides']), {'baseline', 'candidate'})
            for side in point['sides'].values():
                self.assertEqual(side['expected_signals'][signals[0]['metric']], 7)
                self.assertIsNone(side['expected_signals']['missing'])
                self.assertEqual(side['retired_instructions'], 20000000)
                self.assertAlmostEqual(side['tea_shares']['samplesByState::Stalled'], .3)
                self.assertAlmostEqual(side['dip_shares']['slotsByCause::S_REN'], .05)
        # Raw evidence must not rewrite or zero-fill the frozen ledger.
        self.assertTrue(all(not p['counters'] for p in candidate['points']))

    def test_native_hotspots_keep_unavailable_side_unknown(self):
        baseline, candidate = self.pair()
        for point in baseline['points']:
            point['stats'] = None
        output = self.root / 'diagnostics'
        diagnostics.diagnose(dict(paper_id='synthetic', expected_signals=[
            dict(metric='system.cpu.numCycles', direction='decrease', rationale='synthetic')]),
            self.dataset, baseline, candidate, output, use_xs_perf=False)
        for point in load(output / 'hotspot_evidence.json')['points']:
            before, after = point['sides']['baseline'], point['sides']['candidate']
            self.assertIsNone(before['expected_signals']['system.cpu.numCycles'])
            self.assertIsNone(before['memory_dram'])
            self.assertEqual(after['expected_signals']['system.cpu.numCycles'], 30000000)

    def test_score_uses_runtime_geomean(self):
        a, b = self.pair()
        for p in b['points']:
            p['cycles'] = 24000000
        metrics, contributions, ratios = diagnostics.score(self.dataset, a, b)
        self.assertAlmostEqual(metrics['delta_spec06'], .25)
        self.assertAlmostEqual(metrics['delta_specint'], .25)
        self.assertTrue(all(r['weighted_delta_cpi'] < 0 for r in contributions))
        self.assertAlmostEqual(sum(r['spec_log_contribution'] for r in contributions), math.log1p(.25))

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

    def test_original_rows_must_survive_additive_writes(self):
        source, destination = self.initialize()
        with db.connect(source) as conn:
            conn.execute("INSERT INTO features VALUES ('original','title','l2','source evidence','now')")
        with db.connect(destination) as conn:
            conn.execute("INSERT INTO features VALUES ('original','title','l2','source evidence','now')")
            conn.execute("INSERT INTO features VALUES ('new','title','l3','new evidence','now')")
        self.assertTrue(db.audit_copy(destination, source)['passed'])
        with db.connect(destination) as conn:
            conn.execute("UPDATE features SET display_name='changed' WHERE feature_key='original'")
        self.assertFalse(db.audit_copy(destination, source)['passed'])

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
            values = conn.execute("SELECT value FROM aggregate_results WHERE level='workload' AND metric_id='weighted_cpi'").fetchall()
            self.assertEqual(len(values), 55)
            self.assertTrue(all(math.isclose(row[0], 1.5) for row in values))
        a['points'][0]['cycles'] += 1
        with self.assertRaises(ValueError):
            db.ingest(destination, a, self.dataset, 'bad')

    def test_legacy_ingest_rejects_nonstandard_measurements(self):
        _, destination = self.initialize()
        a, _ = self.pair()
        with self.assertRaisesRegex(ValueError, 'Legacy ingestion'):
            db.ingest(destination, dict(a, seed=9, roi_instructions=500), self.dataset, 'custom')
        with db.connect(destination, True) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM runs').fetchone()[0], 0)

    def test_ingest_cannot_drop_points_or_change_counters(self):
        _, destination = self.initialize()
        a, _ = self.pair()
        a['points'][0]['counters']['observed'] = 1.
        db.ingest(destination, a, self.dataset, 'first')
        for alteration in ('drop', 'counter'):
            b = deepcopy(a)
            if alteration == 'drop':
                b['points'].pop()
            else:
                b['points'][0]['counters']['observed'] = 2.
            with self.assertRaises(ValueError):
                db.ingest(destination, b, self.dataset, 'conflict')

    def test_replacement_metric_category_uses_instantiated_policy_type(self):
        _, destination = self.initialize()
        a, _ = self.pair()
        self.ini.write_text(self.ini.read_text() + '\n[system.l2.replacement_policy]\ntype=XSDRRIPRP\n'
                            '\n[system.l3.replacement_policy]\ntype=HawkeyeRP\n')
        a['points'][0]['counters'] = {'system.l2.replacement_policy.pselValue': 512.,
                                    'system.l3.replacement_policy.optgenHits': 10.}
        db.ingest(destination, a, self.dataset, 'fixture')
        with db.connect(destination, True) as conn:
            categories = dict(conn.execute('SELECT metric_id,category FROM metric_definitions'))
            self.assertEqual(conn.execute("SELECT kind FROM metric_definitions WHERE metric_id=?",
                ('gem5.system.l2.replacement_policy.pselValue',)).fetchone()[0], 'gauge')
        self.assertEqual(categories['gem5.system.l2.replacement_policy.pselValue'], 'gem5')
        self.assertEqual(categories['gem5.system.l3.replacement_policy.optgenHits'], 'hawkeye')

    def test_only_independently_audited_full_run_is_published(self):
        _, destination = self.initialize()
        a, _ = self.pair()
        initial = db.ingest(destination, a, self.dataset, 'evidence')
        self.assertFalse(initial['full'])
        with db.connect(destination, True) as conn:
            self.assertEqual(conn.execute('SELECT status FROM runs').fetchone()[0], 'complete_unverified')
        verdict = auditor.audit(a, a, self.dataset)
        self.assertTrue(verdict['passed'], verdict['errors'])
        final = db.ingest(destination, a, self.dataset, 'evidence', verdict)
        self.assertTrue(final['full'])
        with db.connect(destination, True) as conn:
            self.assertEqual(conn.execute('SELECT status FROM runs').fetchone()[0], 'published')
            self.assertEqual(conn.execute('SELECT DISTINCT status FROM slice_results').fetchone()[0], 'valid')


class OrchestratorTests(Fixture):
    def test_shared_agent_prompt_preserves_role_and_sandbox(self):
        for role in orchestrator.ROLES:
            output = self.root / role
            def invoke(command, **kwargs):
                self.assertIn('Role: ' + role, kwargs['input'])
                self.assertIn(orchestrator.ROLE_TASKS[role], kwargs['input'])
                self.assertIn('Flow repository:', kwargs['input'])
                expected = 'workspace-write' if role in ('gem5_implementer', 'rtl_implementer') else 'read-only'
                self.assertEqual(command[command.index('--sandbox') + 1], expected)
                save(output / 'response.json', dict(role=role, status='completed',
                    result_path=None, evidence=[], limitations=[], agent_auto_accept=False))
                return subprocess.CompletedProcess(command, 0)
            with self.subTest(role=role), patch.object(orchestrator.subprocess, 'run', side_effect=invoke) as run:
                result = orchestrator.call_agent(role, 'Synthetic scoped task', self.root, output)
                self.assertEqual(result['role'], role)
                run.assert_called_once()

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

    def test_six_stage_flow_keeps_final_audit_and_scope_gates(self):
        for full, allow_subset in ((True, False), (False, True), (False, False)):
            path = self.config()
            config = load(path)
            config['stages'] = [s for s in config['stages'] if s['name'] != 'adaptation']
            verdict = self.root / 'verdict.json'
            save(verdict, dict(schema_version=1, paper_id='fixture', baseline_run_id='a',
                candidate_run_id='b', passed=True, full_signoff=full, checks={}, evidence=[],
                errors=[], agent_auto_accept=False))
            for stage in (config['stages'][2], config['stages'][-1]):
                stage['evidence'] = [dict(path=str(verdict), contract='audit_verdict')]
            config['stages'][-1]['allow_subset_report'] = allow_subset
            save(path, config)
            state_path = self.root / f'state-{full}-{allow_subset}.json'
            with self.subTest(full=full, allow_subset=allow_subset):
                if not full and not allow_subset:
                    with self.assertRaisesRegex(ValueError, 'Subset audit'):
                        orchestrator.run(path, state_path)
                    self.assertNotIn('audit_report', load(state_path)['completed'])
                else:
                    state = orchestrator.run(path, state_path)
                    self.assertEqual(state['status'], 'completed' if full else 'completed_subset_report')
                    self.assertEqual(len(state['completed']), 6)

        # A receipt file alone cannot replace the final audit, even at index 5.
        config['stages'][-1]['evidence'] = [dict(path=str(verdict))]
        save(path, config)
        with self.assertRaisesRegex(ValueError, 'independent audit'):
            orchestrator.run(path, self.root / 'no-final-audit.json')

    def test_resume_rejects_mutated_flow(self):
        path = self.config(True)
        orchestrator.run(path, self.root / 'state.json')
        config = load(path)
        config['require_spec_approval'] = False
        save(path, config)
        with self.assertRaisesRegex(ValueError, 'different flow'):
            orchestrator.run(path, self.root / 'state.json')

    def test_completed_scope_comes_from_actual_audit(self):
        for full in (False, True):
            path = self.config()
            config = load(path)
            verdict_path = self.root / 'verdict.json'
            save(verdict_path, dict(schema_version=1, paper_id='fixture', baseline_run_id='a',
                candidate_run_id='b', passed=True, full_signoff=full, checks={}, evidence=[],
                errors=[], agent_auto_accept=False))
            for i in (2, 6):
                config['stages'][i]['evidence'] = [dict(path=str(verdict_path), contract='audit_verdict')]
            config['stages'][6]['allow_subset_report'] = True
            save(path, config)
            state = orchestrator.run(path, self.root / ('state-' + str(full) + '.json'))
            self.assertEqual(state['status'], 'completed' if full else 'completed_subset_report')


if __name__ == '__main__':
    unittest.main()
