"""Synthetic paper experiments and read-only history integration; no remote work."""

from contextlib import chdir, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_feature_db import evidence
from test_flow import Fixture
from xs_paper_flow import common, evaluation, history_kb, kb_bridge, orchestrator, paper_run, runner, visual_pack
from xs_paper_flow.__main__ import main
from xs_paper_flow.common import digest, load, save, sha256
from xs_paper_flow.schemas import validate


class GenericFlowTests(Fixture):
    def prepare(self, variants=None):
        self.initial, _ = self.pair()
        raw = self.root / 'baseline-raw'
        raw.mkdir()
        for key, filename in [('stats', 'stats.txt'), ('ini', 'config.ini')]:
            source = Path(self.initial['points'][0][key])
            (raw / filename).write_bytes(source.read_bytes())
            for point in self.initial['points']:
                point[key] = str(raw / filename)
        save(self.root / 'initial.json', self.initial)
        save(self.root / 'dataset.json', self.dataset)
        (self.root / 'source.patch').write_text('synthetic source patch\n')
        save(self.root / 'build.json', dict(complete=True, unit_build={'returncode': 0},
                                          unit_tests=[{'returncode': 0}]))
        save(self.root / 'build_info.json', dict(git_sha=self.initial['identity']['git_sha'],
            binary=self.initial['identity']['binary'], build_receipt=str(self.root / 'build.json'),
            source_patch=str(self.root / 'source.patch')))
        self.experiment = self.root / 'stride-prefetch-lite'
        settings = dict(paper_id='stride-prefetch-lite', title='Stride Prefetch Lite 合成论文',
            subsystem='l2_cache_prefetch', query='stride prefetch', experiment_dir=str(self.experiment),
            worktree=str(self.root), config_script='config_script', dataset=str(self.root / 'dataset.json'),
            baseline_policy='explicit_ledger', baseline_ledger=str(self.root / 'initial.json'),
            build_info=str(self.root / 'build_info.json'),
            variants=variants or dict(off={'args': []}, v1={'args': []}),
            history_db=str(self.root / 'missing.db'))
        save(self.root / 'settings.json', settings)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(['init-paper', '--config', str(self.root / 'settings.json')]), 0)
        self.config_path = self.experiment / 'experiment.json'
        return paper_run._config(self.config_path)

    def populate(self, config):
        paper_run.run_stage(self.config_path, 'freeze')
        for variant in config['variants']:
            path = self.experiment / variant / 'eval_ledger.json'
            ledger = load(path)
            selected = set(ledger['population'] if variant == config['baseline_variant'] else ledger['tiers']['1'])
            ledger['points'] = [deepcopy(p) for p in self.initial['points'] if p['id'] in selected]
            if variant != config['baseline_variant']:
                for i, point in enumerate(ledger['points']):
                    factor = (1.2, .9, .95, 1.1)[i % 4]
                    point['cycles'] = int(point['cycles'] * factor)
                    stats = self.experiment / variant / 'raw' / point['id'] / 'stats.txt'
                    stats.parent.mkdir(parents=True)
                    stats.write_text(''.join('---------- Begin Simulation Statistics ----------\n'
                        f'system.cpu.committedInsts 20000000\nsystem.cpu.numCycles {cycles}\n'
                        'system.cpu.stride.issued 3\n---------- End Simulation Statistics ----------\n'
                        for cycles in (30000000, point['cycles'])))
                    point.update(stats=str(stats), stats_sha256=sha256(stats))
            ledger['launches'] = [p['id'] for p in ledger['points']]
            save(path, validate('eval_ledger', ledger))

    def test_two_variant_flow_runs_six_evidence_stages_without_remote_work(self):
        for name in ('resolve_history_db', 'build_prior_context', 'build_diagnosis_context'):
            self.enterContext(patch.object(kb_bridge, name, side_effect=AssertionError('History disabled')))
        self.enterContext(patch.object(sqlite3, 'connect', side_effect=AssertionError('No database access')))
        config = self.prepare(dict(off={'args': []}))
        config['variants']['v1'] = dict(args=[])
        save(self.config_path, config)
        self.populate(config)
        flow = load(self.experiment / 'flow_config.json')
        self.assertEqual([s['name'] for s in flow['stages']],
                         [s for s in orchestrator.STAGES if s != 'adaptation'])
        self.assertEqual(len(flow['stages']), 6)

        def command(argv, **kwargs):
            self.assertEqual(argv[:5], ['python3', '-m', 'xs_paper_flow', 'paper-stage', '--experiment'])
            self.assertEqual((paper_run.ROOT / argv[5]).resolve(), self.config_path)
            paper_run.run_stage(argv[5], argv[6])
            return subprocess.CompletedProcess(argv, 0)

        def fast_plan(argv, receipt):
            if argv[0] == 'plan-tier0':
                save(argv[argv.index('--output') + 1], dict(first_wave=self.initial['tiers']['1']))
            return {}

        # Existing synthetic receipts are reused. Any attempted remote work fails.
        with (patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)) as evaluate,
              patch.object(runner, 'probe_all', side_effect=AssertionError('No remote probe')),
              patch.object(runner, 'submit', side_effect=AssertionError('No simulation')),
              patch.object(evaluation, 'fast_eval', side_effect=fast_plan),
              patch.object(orchestrator.subprocess, 'run', side_effect=command)):
            args = ['flow', '--config', str(self.experiment / 'flow_config.json'),
                    '--state', str(self.root / 'flow_state.json'), '--explore']
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 0)
            self.assertEqual(load(self.root / 'flow_state.json')['status'], 'exploration_complete')
            self.assertFalse((self.experiment / 'audit_verdict.json').exists())
            report = self.experiment / 'paper_report.md'
            self.assertIn('子集估计', report.read_text())
            report.write_text(report.read_text() + '补充分析')
            result = orchestrator.run(self.experiment / 'flow_config.json', self.root / 'flow_state.json')
            self.assertIn('测量账本已审计', report.read_text())
            self.assertIn('补充分析', report.read_text())
        self.assertEqual(result['status'], 'completed_subset_report')
        self.assertEqual(result['completed'], [s for s in orchestrator.STAGES if s != 'adaptation'])
        self.assertTrue(evaluate.called)
        for call in evaluate.call_args_list:
            self.assertEqual(call.args[3], list(runner.NODES))
        summary = load(self.experiment / 'experiment_summary.json')
        self.assertEqual(set(summary['variants']), {'off', 'v1'})
        self.assertFalse(summary['full_signoff'])
        self.assertFalse(summary['agent_auto_accept'])
        self.assertEqual(summary, load(self.experiment / 'mvp_summary.json'))
        self.assertNotIn('Hawkeye', json.dumps(summary))
        self.assertFalse((self.experiment / 'history_prior.json').exists())
        self.assertFalse((self.experiment / 'diagnosis_history_context.json').exists())
        self.assertFalse((self.experiment / 'v1/diagnostics/diagnosis_history_context.json').exists())
        validate('diagnosis', load(self.experiment / 'v1/diagnostics/diagnosis.json'))

    def test_archive_report_matches_scope_and_rejects_stale_diagnostics(self):
        config = self.prepare()
        self.populate(config)
        paper_run.run_stage(self.config_path, 'diagnose')
        out = self.root / 'archived.md'
        args = ['report-md', '--experiment-dir', str(self.experiment), '--out', str(out)]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
            self.assertEqual(out.read_text(), (self.experiment / 'paper_report.md').read_text())
            out.write_text('authored')
            self.assertEqual(main(args), 2)
            self.assertEqual(out.read_text(), 'authored')
            path = self.experiment / 'v1/eval_ledger.json'
            ledger = load(path)
            ledger['points'][0]['cycles'] += 1
            save(path, ledger)
            self.assertEqual(main(args[:-2]), 2)

    def test_equal_counts_with_different_points_have_no_global_winner(self):
        config = self.prepare(dict(off={}, v1={}, v2={}))
        self.populate(config)
        path = self.experiment / 'v2/eval_ledger.json'
        ledger = load(path)
        extra = next(p for p in self.initial['points'] if p['id'] not in ledger['launches'])
        ledger['points'][0] = extra
        ledger['launches'][0] = extra['id']
        save(path, ledger)
        result = paper_run.run_stage(self.config_path, 'finalize')
        self.assertIsNone(result['best_variant'])
        self.assertIn('不给出跨组排名', (self.experiment / 'paper_report.md').read_text())

    def test_history_diagnosis_is_explicitly_enabled(self):
        config = self.prepare()
        self.populate(config)
        config['use_history_db'] = True
        save(self.config_path, config)
        context = dict(available=False, reason='synthetic optional context', agent_auto_accept=False)
        with patch.object(kb_bridge, 'build_diagnosis_context', return_value=context) as lookup:
            paper_run.run_stage(self.config_path, 'diagnose')
        lookup.assert_called_once()
        self.assertEqual(load(self.experiment / 'diagnosis_history_context.json')['variants']['v1'], context)
        self.assertEqual(load(self.experiment / 'v1/diagnostics/diagnosis_history_context.json'), context)

    def test_freeze_arbitrary_arguments_variants_and_preserve_existing_measurements(self):
        variants = dict(off={'args': []}, lite={'args': ['--stride-depth=4'],
            'declared_config_changes': ['system.cpu.dcache.prefetcher.degree']},
            deep={'args': ['--stride-depth=8']})
        config = self.prepare(variants)
        config['common_args'] = ['--dramsim3-ini=fixture.ini']
        save(self.config_path, config)
        paper_run.run_stage(self.config_path, 'freeze')
        for v in variants:
            impl = validate('impl_manifest', load(self.experiment / v / 'impl_manifest.json'))
            self.assertEqual(impl['parameter_args'], config['common_args'] + variants[v]['args'])
        config['variants']['lite']['args'] = ['--stride-depth=16']
        save(self.config_path, config)
        before = (self.experiment / 'lite/eval_ledger.json').read_bytes()
        with self.assertRaisesRegex(ValueError, 'Frozen inputs changed'):
            paper_run.run_stage(self.config_path, 'freeze')
        self.assertEqual(before, (self.experiment / 'lite/eval_ledger.json').read_bytes())

    def test_ledger_path_does_not_opt_out_of_pinning_and_binding_is_required(self):
        config = self.prepare()
        implicit = dict(config)
        del implicit['baseline_policy']
        with self.assertRaisesRegex(ValueError, 'freeze latest mainline'):
            paper_run.run_stage(implicit, 'freeze')
        paper_run.run_stage(config, 'freeze')
        (self.experiment / 'frozen_inputs.json').unlink()
        with self.assertRaisesRegex(ValueError, 'Frozen inputs changed'):
            paper_run.run_stage(config, 'gate1')

    def test_forbidden_nodes_rejected_before_any_stage_or_initial_write(self):
        config = self.prepare()
        for node in runner.FORBIDDEN_NODES:
            invalid = dict(config, nodes=[node], experiment_dir=str(self.root / node))
            with self.assertRaisesRegex(ValueError, 'permitted'):
                paper_run.init_paper(invalid)
            self.assertFalse((self.root / node).exists())
            save(self.config_path, invalid)
            for stage in paper_run.STAGES:
                with self.assertRaisesRegex(ValueError, 'permitted'):
                    paper_run.run_stage(self.config_path, stage)

    def test_gate1_checks_only_declared_generic_observers(self):
        config = self.prepare()
        self.populate(config)
        with patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)):
            with patch.object(runner, 'parse_stats', side_effect=AssertionError('No undeclared observers')):
                paper_run.run_stage(self.config_path, 'gate1')
            config['variants']['v1']['observer_counters'] = ['system.cpu.stride.issued']
            save(self.config_path, config)
            with self.assertRaisesRegex(ValueError, 'Frozen inputs changed'):
                paper_run.run_stage(self.config_path, 'gate1')

    def test_predeclared_observer_triggers(self):
        config = self.prepare(dict(off={}, v1={'observer_counters': ['system.cpu.stride.issued']}))
        self.populate(config)
        with patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)):
            self.assertTrue(paper_run.run_stage(self.config_path, 'gate1')['v1']['passed'])
        observed = load(self.experiment / 'v1/gate1_observers.json')
        self.assertGreater(observed['counters']['system.cpu.stride.issued'], 0)

    def test_missing_predeclared_observer_fails(self):
        config = self.prepare(dict(off={}, v1={'observer_counters': ['missingMechanismCounter']}))
        self.populate(config)
        with patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)):
            with self.assertRaisesRegex(ValueError, 'observer'):
                paper_run.run_stage(self.config_path, 'gate1')
        self.assertFalse(load(self.experiment / 'v1/gate1_audit.json')['passed'])

    def test_generic_ini_allowlist_accepts_spec_bound_prefetch_changes(self):
        from xs_paper_flow import auditor
        config = self.prepare()
        self.populate(config)
        off = load(self.experiment / 'off/eval_ledger.json')
        candidate = load(self.experiment / 'v1/eval_ledger.json')
        allowed = ['system.cpu.dcache.prefetcher.degree']
        candidate['declared_config_changes'] = allowed
        verdict = auditor.audit(off, candidate, self.dataset, candidate['launches'], allowed)
        self.assertTrue(verdict['checks']['whitelist_bound_to_spec'])
        self.assertFalse(auditor.audit(off, candidate, self.dataset, candidate['launches'])['checks']['whitelist_bound_to_spec'])

    def test_generic_report_pack_two_variants_is_portable_and_has_no_legacy_copy(self):
        config = self.prepare()
        self.populate(config)
        paper_run.run_stage(self.config_path, 'diagnose')
        paper_run.run_stage(self.config_path, 'finalize')
        output = self.root / 'offline-pack'
        with patch.object(visual_pack, 'run_tool', side_effect=AssertionError('No external tool')):
            result = visual_pack.build_pack(self.experiment, output)
        self.assertTrue(result['offline_audit']['passed'])
        self.assertEqual(result['numeric_checks']['compared_transitions'], 1)
        manifest = load(output / 'manifest.json')
        self.assertEqual(manifest['variants'], ['off', 'v1'])
        self.assertFalse(manifest['external_charts'])
        self.assertFalse(manifest['full_signoff'])
        self.assertEqual(len(manifest['focus']), 4)
        html = (output / 'index.html').read_text()
        self.assertIn(config['title'], html)
        self.assertIn('off', html)
        self.assertIn('v1', html)
        self.assertIn('<svg', html)
        self.assertNotIn('id="prediction"', html)
        self.assertIn('v1: 29 / 145', html)  # True fixture coverage, derived from its ledger.
        for forbidden in ('Hawkeye', 'HAWKEYE', 'L3 LRU'):
            self.assertNotIn(forbidden, html)
        self.assertTrue(visual_pack.check_offline(output)['passed'])

    def test_finalize_scores_extra_gate_point_without_rewriting_tier_ledger(self):
        config = self.prepare()
        self.populate(config)
        baseline = load(self.experiment / 'off/eval_ledger.json')
        path = self.experiment / 'v1/eval_ledger.json'
        ledger = load(path)
        tier_summary = paper_run.diagnostics.score(self.dataset, baseline, ledger)[0]
        selected = set(ledger['launches'])
        extra = deepcopy(next(p for p in self.initial['points'] if p['id'] not in selected))
        ledger['points'].append(extra)
        ledger['launches'].append(extra['id'])
        ledger['summary'] = tier_summary
        save(path, ledger)
        frozen = path.read_bytes()

        result = paper_run.run_stage(self.config_path, 'finalize')

        self.assertTrue(load(self.experiment / 'audit_verdict.json')['passed'])
        self.assertEqual(result['variants']['v1']['measured_points'], 30)
        self.assertEqual(result['variants']['v1']['metrics'],
                         paper_run.diagnostics.score(self.dataset, baseline, ledger)[0])
        self.assertNotEqual(result['variants']['v1']['metrics'], tier_summary)
        self.assertEqual(path.read_bytes(), frozen)

    def test_multiple_candidates_dynamic_pairs_focus_and_cli(self):
        config = self.prepare(dict(off={'args': []}, v1={'args': []}, v2={'args': []}, v3={'args': []}))
        self.populate(config)
        paper_run.run_stage(self.config_path, 'diagnose')
        paper_run.run_stage(self.config_path, 'finalize')
        output = self.root / 'multi-pack'
        with redirect_stdout(io.StringIO()):
            code = main(['report-pack', '--experiment-dir', str(self.experiment), '--output-dir', str(output)])
        self.assertEqual(code, 0)
        self.assertEqual(load(output / 'manifest.json')['numeric_checks']['compared_transitions'], 6)
        chosen = self.initial['tiers']['1'][0]
        subset = self.root / 'subset-pack'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(['report-pack', '--experiment-dir', str(self.experiment),
                '--output-dir', str(subset), '--variants', 'off', 'v3', '--focus', chosen]), 0)
        manifest = load(subset / 'manifest.json')
        self.assertEqual(manifest['pairs'], [['off', 'v3']])
        self.assertEqual([r['id'] for r in manifest['focus']], [chosen])


class GenericReportSelectionTests(unittest.TestCase):
    def test_top_lists_keep_winners_regressions_and_only_shared_points(self):
        diagnosis = dict(top_regressions=[dict(id=n) for n in ('missing/0', 'loss/1', 'loss/2', 'loss/3')],
                         top_gains=[dict(id=n) for n in ('gain/1', 'gain/2', 'gain/3')])
        data = dict(scope_points=['loss/1', 'loss/2', 'loss/3', 'gain/1', 'gain/2', 'gain/3'])
        self.assertEqual(visual_pack.select_focus(Path('new-paper'), {'v1': diagnosis}, data),
                         ['loss/1', 'loss/2', 'gain/1', 'gain/2'])


class GenericEntrypointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.object(paper_run, 'ROOT', self.root))
        self.enterContext(patch.object(common, 'ROOT', self.root))

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            code = main(list(args))
        self.assertEqual(code, 0, output.getvalue())
        return json.loads(output.getvalue())

    def test_start_with_only_paper_and_title_is_portable_and_database_free(self):
        for name in ('resolve_history_db', 'build_prior_context', 'build_diagnosis_context'):
            self.enterContext(patch.object(kb_bridge, name, side_effect=AssertionError('History disabled')))
        self.enterContext(patch.object(sqlite3, 'connect', side_effect=AssertionError('No database access')))
        self.cli('start', '--paper', 'https://example.org/queue-policy.pdf', '--title', 'Queue Policy')
        experiment = self.root / 'experiments/queue-policy'
        self.assertEqual({p.name for p in experiment.iterdir()},
                         {'experiment.json', 'paper_spec.json', 'flow_config.json', 'ai_task.md'})
        config = load(experiment / 'experiment.json')
        self.assertFalse(config['use_history_db'])
        self.assertEqual(config['experiment_dir'], 'experiments/queue-policy')
        for key in ('history_db', 'dataset', 'baseline_ledger', 'build_info', 'worktree'):
            self.assertNotIn(key, config)
        for path in experiment.iterdir():
            text = path.read_text()
            self.assertNotIn('/nfs/home/', text)
            self.assertNotIn('hawkeye', text.lower())
        self.assertFalse(list(self.root.rglob('*.sqlite')))
        validate('paper_spec', load(experiment / 'paper_spec.json'))
        flow = load(experiment / 'flow_config.json')
        self.assertEqual(len(flow['stages']), 6)
        self.assertEqual(flow['stages'][0]['commands'][0][-1], 'spec')
        self.assertEqual(flow['stages'][0]['commands'][0][0], 'python3')
        self.assertTrue(paper_run.run_stage(experiment / 'experiment.json', 'spec')['passed'])
        broken = load(experiment / 'paper_spec.json')
        broken['agent_auto_accept'] = True
        save(experiment / 'paper_spec.json', broken)
        with self.assertRaises(ValueError):
            paper_run.run_stage(experiment / 'experiment.json', 'spec')
        with self.assertRaisesRegex(ValueError, 'Missing worktree'):
            paper_run.run_stage(experiment / 'experiment.json', 'freeze')

    def test_request_override_title_inference_and_history_flag(self):
        request = self.root / 'request.json'
        save(request, dict(paper='https://example.org/front-end.pdf', title='Initial',
                           id='front-end', goal='No extra hardware state'))
        context = dict(available=False, reason='synthetic optional context', agent_auto_accept=False)
        with patch.object(kb_bridge, 'build_prior_context', return_value=context) as lookup:
            self.cli('start', '--request', str(request), '--title', 'Final', '--with-history-db')
        lookup.assert_called_once()
        experiment = self.root / 'experiments/front-end'
        config = load(experiment / 'experiment.json')
        self.assertTrue(config['use_history_db'])
        self.assertEqual(config['title'], 'Final')
        self.assertEqual(load(experiment / 'history_prior.json'), context)
        result = self.cli('start', '--paper', 'https://example.org/branch-queue.pdf')
        self.assertEqual(load(result['experiment'])['title'], 'branch queue')

    def test_minimal_init_variants_and_environment_defaults(self):
        settings = self.root / 'settings.json'
        save(settings, dict(paper_id='queue', title='Queue', variants={'v1': ['--flag=4']}))
        dataset, baseline = self.root / 'dataset.json', self.root / 'baseline.json'
        with patch.dict(os.environ, XS_DATASET=str(dataset), XS_BASELINE_LEDGER=str(baseline)):
            result = self.cli('init-paper', '--config', str(settings))
            config = paper_run._config(result['experiment'])
        self.assertEqual(config['variants'], {
            'off': dict(args=[], declared_config_changes=[], observer_counters=[]),
            'v1': dict(args=['--flag=4'], declared_config_changes=[], observer_counters=[])})
        self.assertEqual(config['dataset'], str(dataset))
        self.assertEqual(config['baseline_ledger'], str(baseline))
        self.assertFalse(dataset.exists())  # Validation is deferred until a measured stage.
        stored = load(result['experiment'])
        self.assertNotIn('dataset', stored)
        save(self.root / 'env.json', {'XS_DATASET': str(dataset), 'XS_BASELINE_LEDGER': str(baseline)})
        with patch.dict(os.environ, XS_DATASET=str(self.root / 'override.json')):
            config = paper_run._config(result['experiment'])
        self.assertEqual(config['dataset'], str(self.root / 'override.json'))
        self.assertEqual(config['baseline_ledger'], str(baseline))

    def test_local_pdf_and_explicit_paths_are_saved_relative_to_repository(self):
        pdf = self.root / 'paper.pdf'
        pdf.write_bytes(b'synthetic PDF placeholder')
        settings = dict(paper=str(pdf), title='Queue', paper_id='queue',
                        experiment_dir=str(self.root / 'experiments/queue'),
                        worktree=str(self.root / 'implementation'), dataset=str(self.root / 'dataset.json'))
        result = paper_run.start(settings)
        config = load(result['experiment'])
        self.assertEqual(config['paper'], 'paper.pdf')
        self.assertEqual(config['dataset'], 'dataset.json')
        self.assertEqual(config['worktree'], 'implementation')
        for path in Path(result['experiment']).parent.iterdir():
            self.assertNotIn(str(self.root), path.read_text())

    def test_real_flow_subprocess_validates_spec_then_reports_missing_environment(self):
        # The child uses the actual repository root; no build or simulation is reached.
        with patch.object(paper_run, 'ROOT', orchestrator.ROOT):
            result = paper_run.start(dict(paper='A queue optimization idea',
                experiment_dir=str(self.root / 'real-flow')))
        state = self.root / 'state.json'
        with (chdir(self.root), patch.dict(os.environ, PYTHONPATH=str(orchestrator.ROOT / 'src')),
              self.assertRaises(subprocess.CalledProcessError)):
            orchestrator.run(result['flow_config'], state)
        self.assertEqual(load(state)['completed'], ['paper_spec'])
        self.assertEqual(load(state)['status'], 'blocked')
        self.assertIn('Missing worktree', (self.root / '1-0.log').read_text())
        self.assertTrue((self.root / 'real-flow/spec_receipt.json').exists())

    def test_cleanup_accepts_arbitrary_worktrees_and_preserves_binaries(self):
        script = orchestrator.ROOT / 'scripts/cleanup_build_objects.py'
        command = [sys.executable, str(script), '--runtime', str(self.root / 'runtime')]
        for name in ('implementation-a', 'unrelated-name-b'):
            worktree = self.root / name
            build = worktree / 'build/RISCV'
            build.mkdir(parents=True)
            (build / 'one.o').write_bytes(b'object')
            (build / 'gem5.fast').write_bytes(b'retained binary')
            command += ['--worktree', str(worktree)]
        receipt = json.loads(subprocess.check_output(command, text=True))
        self.assertEqual([r['object_files'] for r in receipt['records']], [1, 1])
        receipt = json.loads(subprocess.check_output([*command, '--apply'], text=True))
        self.assertTrue(receipt['applied'])
        for record in receipt['records']:
            self.assertFalse(list(Path(record['build_root']).rglob('*.o')))
            self.assertTrue((Path(record['build_root']) / 'RISCV/gem5.fast').is_file())
        text = script.read_text()
        for forbidden in ('/nfs/home/', 'GEM5-wt-paperflow-baseline', 'hawkeye'):
            self.assertNotIn(forbidden, text)


class KnowledgeBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # The disposable synthetic DB is separate from all actual history files.
        self.db = self.root / 'history.db'
        history_kb.materialize(self.db, evidence(), '2026-12-02')

    def test_start_and_init_opt_in_use_read_only_fixture_database(self):
        before = (self.db.stat().st_mtime_ns, sha256(self.db))
        for command, flag, enabled in [('start', 'request', False), ('init-paper', 'config', True)]:
            experiment = self.root / command
            request = self.root / (command + '.json')
            save(request, dict(paper='A stride prefetch idea', title='Stride prefetch', paper_id=command,
                               experiment_dir=str(experiment), history_db=str(self.db), use_history_db=enabled))
            args = [command, '--' + flag, str(request)]
            if not enabled:
                args.append('--with-history-db')
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 0)
            self.assertTrue(load(experiment / 'experiment.json')['use_history_db'])
            self.assertTrue(load(experiment / 'history_prior.json')['available'])
        self.assertEqual(before, (self.db.stat().st_mtime_ns, sha256(self.db)))

    def test_prior_read_only_resolution_and_v2_pruning_guard(self):
        before = (self.db.stat().st_mtime_ns, sha256(self.db))
        connect = sqlite3.connect
        with patch.object(kb_bridge.sqlite3, 'connect', wraps=connect) as opened:
            result = kb_bridge.build_prior_context('prefetch stream', 'l2_cache_prefetch', db_path=self.db)
        self.assertTrue(result['available'], result)
        self.assertEqual(result['schema_version'], 'xs-history-context/v2')
        self.assertTrue(result['similar_features'])
        for item in result['similar_features']:
            self.assertIn('allow_prune', item['context_assessment'])
            self.assertIn('mechanism_status', item['context_assessment'])
            self.assertIn('transfer_status', item['context_assessment'])
            self.assertIn('performance_status', item['context_assessment'])
        self.assertTrue(result['pruning_guard']['protected_features'])
        self.assertTrue(result['pruning_guard']['revisit_observations'])
        self.assertIn('旧基线近零', result['pruning_guard']['rules'][0])
        self.assertTrue(result['recommended_targets']['core_sensitive'])
        self.assertLess(len(json.dumps(result)), 60000)
        for call in opened.call_args_list:
            self.assertIn('mode=ro', call.args[0])
            self.assertTrue(call.kwargs['uri'])
        self.assertEqual(before, (self.db.stat().st_mtime_ns, sha256(self.db)))
        with patch.object(kb_bridge, 'ROOT', self.root):
            self.assertIsNone(kb_bridge.resolve_history_db())
            (self.root / 'data').mkdir()
            first = self.root / 'data/history_knowledge_contextual.sqlite'
            fallback = self.root / 'data/history_knowledge.sqlite'
            # Only create symlinks to the disposable fixture, never a real DB.
            fallback.symlink_to(self.db)
            self.assertEqual(kb_bridge.resolve_history_db(), self.db)
            first.symlink_to(self.db)
            self.assertEqual(kb_bridge.resolve_history_db(), self.db)
            self.assertIsNone(kb_bridge.resolve_history_db(self.root / 'missing.db'))

    def test_fingerprint_context_from_mapping_diagnosis_and_cli(self):
        vector = dict(mcf=-20., milc=8., gobmk=-12.)
        result = kb_bridge.build_diagnosis_context(benchmark_deltas=vector, subsystem='l2_cache_prefetch', db_path=self.db)
        self.assertTrue(result['available'], result)
        self.assertEqual(result['benchmark_deltas'], vector)
        self.assertTrue(result['similar_features'])
        self.assertTrue(any('performance' in r['match_reasons'] for r in result['similar_features']))
        diagnosis = dict(contributions=[dict(id=b+'/1', benchmark=b, full_profile_weight=1.,
            before_cpi=1., after_cpi=1/(1+delta/100)) for b, delta in vector.items()])
        save(self.root / 'diagnosis.json', diagnosis)
        extracted = kb_bridge.build_diagnosis_context(self.root / 'diagnosis.json', 'l2_cache_prefetch', db_path=self.db)
        for b, value in vector.items():
            self.assertAlmostEqual(extracted['benchmark_deltas'][b], value)
        for mode in ('prior', 'diagnosis'):
            target = self.root / (mode + '.json')
            with redirect_stdout(io.StringIO()):
                code = main(['kb-context', '--mode', mode, '--query', 'prefetch',
                    '--subsystem', 'l2_cache_prefetch', '--db', str(self.db),
                    '--diagnosis', str(self.root / 'diagnosis.json'), '--output', str(target)])
            self.assertEqual(code, 0)
            self.assertTrue(load(target)['available'])

    def test_missing_and_unusable_database_do_not_block_context(self):
        for path in (self.root / 'missing.db', self.root / 'invalid.db'):
            if path.name == 'invalid.db':
                path.write_text('not a database')
            result = kb_bridge.build_prior_context('prefetch', db_path=path)
            self.assertFalse(result['available'])
            self.assertTrue(result['reason'])
        result = kb_bridge.build_diagnosis_context(benchmark_deltas={'mcf': 1}, db_path=self.db)
        self.assertIn('Insufficient', result['fingerprint_status'])

    def test_agent_context_dict_and_file_are_injected_and_hashed(self):
        history = kb_bridge.build_prior_context('prefetch', 'l2_cache_prefetch', db_path=self.db)
        save(self.root / 'history.json', history)
        for name, supplied in [('dict', history), ('file', self.root / 'history.json'), ('absent', None)]:
            output = self.root / name
            def agent(command, **kwargs):
                save(output / 'response.json', dict(role='paper_analyst', status='completed',
                    result_path=None, evidence=[], limitations=[], agent_auto_accept=False))
                return subprocess.CompletedProcess(command, 0)
            with patch.object(orchestrator.subprocess, 'run', side_effect=agent):
                orchestrator.call_agent('paper_analyst', 'synthetic task', self.root, output, history_context=supplied)
            prompt, invocation = (output / 'prompt.md').read_text(), load(output / 'invocation.json')
            if supplied is not None:
                self.assertIn('Historical Feature Knowledge Context', prompt)
                self.assertIn('do not prune using stale evidence', prompt)
                self.assertEqual(invocation['history_context_sha256'], digest(history))
            else:
                self.assertNotIn('history_context_sha256', invocation)
                self.assertNotIn('Historical Feature Knowledge Context:', prompt)

    def test_contextual_database_is_strictly_read_only(self):
        path = self.db
        before = (path.stat().st_mtime_ns, sha256(path))
        connect = sqlite3.connect
        with patch.object(kb_bridge.sqlite3, 'connect', wraps=connect) as opened:
            result = kb_bridge.build_prior_context('stride prefetch', 'l2_cache_prefetch', db_path=path)
        self.assertTrue(result['available'], result)
        self.assertTrue(result['similar_features'])
        for call in opened.call_args_list:
            self.assertTrue(call.kwargs['uri'])
            self.assertIn('mode=ro', call.args[0])
        self.assertEqual(before, (path.stat().st_mtime_ns, sha256(path)))


if __name__ == '__main__':
    unittest.main()
