"""Synthetic raw evidence exercises cross-binary gates without any simulator."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_flow
import test_generic_flow
from xs_paper_flow import auditor, evaluation, paper_report, paper_run, runner, schemas, visual_pack
from xs_paper_flow.__main__ import main
from xs_paper_flow.common import digest, load, save, sha256


class CrossBinaryTests(test_flow.Fixture):
    def setUp(self):
        super().setUp()
        # Two native points suffice for coverage and raw arithmetic checks.
        self.dataset['points'] = self.dataset['points'][:2]
        metadata = {}
        for point in self.dataset['points']:
            metadata.setdefault(point['workload'], dict(insts=point['instructions'], points={}))['points'][point['id'].rsplit('/', 1)[1]] = point['weight']
        save(self.archive / 'json/checkpoints_cov0.3.json', metadata)
        self.enterContext(patch.object(runner, 'submit', side_effect=AssertionError('No simulation')))
        self.enterContext(patch.object(runner, 'probe_all', side_effect=AssertionError('No remote probe')))

    def cross_pair(self):
        baseline, candidate = self.pair()
        binary = self.root / 'candidate.bin'
        binary.write_text('independent static code fix')
        candidate['identity'].update(binary=str(binary), binary_sha256=sha256(binary), git_sha='c' * 40)
        for ledger in (baseline, candidate):
            ledger['comparison_mode'] = 'cross_binary'
        self.rebind(candidate)
        return baseline, candidate

    def rebind(self, ledger):
        """Create independent candidate logs/launch records, retaining native stats."""
        for point in ledger['points']:
            old = Path(point['log']).parent
            folder = self.root / 'candidate-raw' / point['id']
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'driver.py').write_bytes((old / 'driver.py').read_bytes())
            launch = load(old / 'launch.json')
            launch['job']['identity'] = deepcopy(ledger['identity'])
            launch['command'][0] = ledger['identity']['binary']
            launch['command'][2] = str(folder / 'driver.py')
            save(folder / 'launch.json', launch)
            log = folder / 'run.log'
            log.write_text('command line: ' + shlex.join(launch['command']) +
                           '\nExiting @ tick 999 because a thread reached the max instruction count\n')
            point.update(log=str(log), log_sha256=sha256(log))

    def test_different_binaries_require_explicit_policy_and_labeled_ledgers(self):
        baseline, candidate = self.cross_pair()
        default = auditor.audit(baseline, candidate, self.dataset)
        self.assertFalse(default['passed'])
        self.assertFalse(default['checks']['same_binary'])
        result = auditor.audit(baseline, candidate, self.dataset, comparison_mode='cross_binary')
        self.assertTrue(result['passed'], result['errors'])
        self.assertTrue(result['full_signoff'])
        self.assertEqual(result['comparison_mode'], 'cross_binary')
        self.assertNotIn('same_binary', result['checks'])
        self.assertFalse(result['agent_auto_accept'])
        del candidate['comparison_mode']
        self.assertFalse(auditor.audit(baseline, candidate, self.dataset, comparison_mode='cross_binary')['passed'])
        with self.assertRaises(ValueError):
            auditor.audit(baseline, candidate, self.dataset, comparison_mode='unknown')

    def test_every_shared_artifact_identity_remains_mandatory(self):
        baseline, candidate = self.cross_pair()
        for key in ('source_base_git_sha', 'ref_sha256', 'config_script_sha256', 'profile_sha256', 'restorer_sha256'):
            changed = deepcopy(candidate)
            changed['identity'][key] = 'd' * (40 if key == 'source_base_git_sha' else 64)
            with self.subTest(key=key):
                result = auditor.audit(baseline, changed, self.dataset, comparison_mode='cross_binary')
                self.assertFalse(result['passed'])

    def test_independent_manifests_and_raw_denominators_weights_are_required(self):
        baseline, candidate = self.cross_pair()
        with patch.object(auditor, 'verify_impl', side_effect=[True, False]) as proof:
            result = auditor.audit(baseline, candidate, self.dataset,
                baseline_impl={'proof': 'baseline'}, candidate_impl={'proof': 'candidate'}, comparison_mode='cross_binary')
        self.assertEqual(proof.call_count, 2)
        self.assertFalse(result['checks']['build_identity_proven'])
        mutations = [lambda v: v['points'][0].update(instructions=19_999_999),
                     lambda v: v['points'][0].update(cycles=30_000_001),
                     lambda v: v['points'][0].update(checkpoint_sha256='wrong'),
                     lambda v: v['points'][0].update(counters={'invented.counter': 123}),
                     lambda v: v['points'][0].update(log_sha256='wrong'),
                     lambda v: v['summary'].update(delta_spec06=.25),
                     lambda v: v.update(declared_config_changes=['system.*']),
                     lambda v: v['points'].pop()]
        for i, mutation in enumerate(mutations):
            changed = deepcopy(candidate)
            mutation(changed)
            with self.subTest(mutation=i):
                self.assertFalse(auditor.audit(baseline, changed, self.dataset, comparison_mode='cross_binary')['passed'])
        ini = self.root / 'drift.ini'
        ini.write_text(Path(candidate['points'][0]['ini']).read_text() + '\n[system.cache]\nsize=42\n')
        changed = deepcopy(candidate)
        changed['points'][0].update(ini=str(ini), ini_sha256=sha256(ini))
        self.assertFalse(auditor.audit(baseline, changed, self.dataset, comparison_mode='cross_binary')['checks']['ini_whitelist_only'])

    def prepare_cross(self):
        config = test_generic_flow.GenericFlowTests.prepare(self)
        binary = self.root / 'new-binary'
        binary.write_text('new static implementation')
        info = load(config['build_info'])
        info.update(binary=str(binary), git_sha='c' * 40, base_git_sha=self.initial['identity']['source_base_git_sha'])
        save(config['build_info'], info)
        manifest = dict(schema_version=1, paper_id=config['paper_id'], variant='off',
            worktree=str(self.root / 'baseline-source'), identity=self.initial['identity'],
            build_receipt=info['build_receipt'], source_patch=info['source_patch'],
            source_patch_sha256=sha256(info['source_patch']), parameter_args=[], declared_config_changes=[],
            hardware_bits={'complete_hardware_bits': 0}, tests={}, agent_auto_accept=False)
        save(self.root / 'baseline_impl.json', schemas.validate('impl_manifest', manifest))
        settings = load(self.config_path)
        settings.update(comparison_mode='cross_binary', baseline_impl=str(self.root / 'baseline_impl.json'), input_kind='pr')
        save(self.config_path, settings)
        return paper_run._config(self.config_path)

    def populate_cross(self):
        config = self.prepare_cross()
        paper_run.run_stage(self.config_path, 'freeze')
        candidate_path = self.experiment / 'v1/eval_ledger.json'
        ledger = load(candidate_path)
        ledger.update(points=deepcopy(self.initial['points']), launches=list(self.initial['launches']))
        self.rebind(ledger)
        save(candidate_path, ledger)
        return config

    def test_freeze_imports_baseline_and_gate1_never_requests_off_equivalence(self):
        config = self.populate_cross()
        before = (self.experiment / 'off/eval_ledger.json').read_bytes()
        frozen = load(self.experiment / 'off/eval_ledger.json')
        candidate = load(self.experiment / 'v1/eval_ledger.json')
        self.assertNotEqual(frozen['identity']['binary_sha256'], candidate['identity']['binary_sha256'])
        self.assertNotEqual(load(self.experiment / 'off/impl_manifest.json')['worktree'], config['worktree'])
        with (patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)) as measured,
              patch.object(auditor, 'off_equivalence', side_effect=AssertionError('Cross-binary is not OFF equivalence'))):
            result = paper_run.run_stage(self.config_path, 'gate1')
        self.assertTrue(result['v1']['passed'])
        self.assertEqual(measured.call_count, 1)
        self.assertEqual((self.experiment / 'off/eval_ledger.json').read_bytes(), before)
        receipt = load(self.experiment / 'off/functional_equivalence.json')
        self.assertEqual(receipt['comparison_kind'], 'frozen_baseline_ledger_consistency')
        self.assertEqual(receipt['comparison_mode'], 'cross_binary')
        self.assertTrue(receipt['passed'])
        settings = load(self.config_path)
        settings['comparison_mode'] = 'same_binary'
        save(self.config_path, settings)
        with self.assertRaisesRegex(ValueError, 'Frozen inputs changed'):
            paper_run.run_stage(self.config_path, 'gate1')

    def test_freeze_rejects_missing_manifest_and_wrong_source_base(self):
        config = self.prepare_cross()
        config.pop('baseline_impl')
        with self.assertRaisesRegex(ValueError, 'baseline_impl'):
            paper_run.freeze(config)
        config = paper_run._config(self.config_path)
        info = load(config['build_info'])
        info['base_git_sha'] = 'f' * 40
        save(config['build_info'], info)
        with self.assertRaisesRegex(ValueError, 'same source_base'):
            paper_run.freeze(config)

    def test_imported_baseline_is_immutable_in_every_later_stage(self):
        self.populate_cross()
        path = self.experiment / 'off/eval_ledger.json'
        ledger = load(path)
        ledger['run_id'] = 'replaced-baseline'
        save(path, ledger)
        for stage in ('gate1', 'evaluate', 'diagnose', 'adapt', 'finalize'):
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, 'baseline ledger changed'):
                paper_run.run_stage(self.config_path, stage)

    def test_same_binary_retains_legacy_frozen_config_fingerprint(self):
        config = test_generic_flow.GenericFlowTests.prepare(self)
        relevant = {key: config.get(key) for key in ('paper_id', 'target', 'baseline_variant', 'variants',
                    'common_args', 'config_script', 'baseline_policy', 'worktree')}
        self.assertEqual(paper_run.frozen_inputs(config)['config_sha256'], digest(relevant))

    def test_funnel_finalize_and_both_reports_keep_explicit_mode(self):
        config = self.populate_cross()
        with patch.object(runner, 'evaluate', side_effect=lambda path, *a: load(path)):
            result = paper_run.run_stage(self.config_path, 'evaluate')
        self.assertEqual(result['v1']['comparison_mode'], 'cross_binary')
        paper_run.run_stage(self.config_path, 'diagnose')
        summary = paper_run.run_stage(self.config_path, 'finalize')
        self.assertTrue(summary['local_full_coverage'])
        self.assertFalse(summary['ci_verified'])
        self.assertFalse(summary['full_signoff'])
        self.assertEqual(summary['comparison_mode'], 'cross_binary')
        self.assertEqual(load(self.experiment / 'audit_verdict.json')['comparison_mode'], 'cross_binary')
        archived = self.root / 'archived.md'
        paper_report.from_archive(self.experiment, archived)
        self.assertIn('cross_binary', archived.read_text())
        self.assertNotIn('同二进制对照', archived.read_text())
        packed = visual_pack.build_pack(self.experiment, self.root / 'pack', focus_points=[])
        self.assertTrue(packed['offline_audit']['passed'])
        html = (self.root / 'pack/index.html').read_text()
        self.assertIn('cross_binary', html)
        self.assertIn('pr', html)
        args = dict(spec=load(self.experiment / 'paper_spec.json'), dataset_path=config['dataset'],
            baseline_path=self.experiment / 'off/eval_ledger.json', baseline_impl_path=self.experiment / 'off/impl_manifest.json',
            candidate_path=self.experiment / 'v1/eval_ledger.json', impl_path=self.experiment / 'v1/impl_manifest.json', output=self.root / 'reject')
        with self.assertRaisesRegex(ValueError, 'cannot mix'):
            evaluation.funnel(**args)
        # Direct audit CLI derives authorization from experiment.json, not ledgers.
        command = ['audit', '--dataset', config['dataset'], '--baseline', str(args['baseline_path']),
                   '--ledger', str(args['candidate_path']), '--baseline-impl', str(args['baseline_impl_path']),
                   '--impl', str(args['impl_path'])]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(command), 1)
            self.assertEqual(main([*command, '--experiment', str(self.config_path)]), 0)

    def test_issue_report_uses_problem_and_change_context(self):
        config = self.populate_cross()
        spec = load(self.experiment / 'paper_spec.json')
        spec.update(input_kind='issue', problem_statement='Empty queue returns the wrong result',
                    acceptance_criteria=['Reproducer passes', 'No guard regression'], code_changes=['Handle empty queue'])
        baseline = load(self.experiment / 'off/eval_ledger.json')
        candidate = load(self.experiment / 'v1/eval_ledger.json')
        metrics, rows, _ = paper_run.diagnostics.score(self.dataset, baseline, candidate, comparison_mode='cross_binary')
        result = dict(metrics=metrics, contributions=rows, baseline_run_id=baseline['run_id'], candidate_run_id=candidate['run_id'])
        body = paper_report.markdown(config, spec, {'v1': result}, len(baseline['population']))
        for text in ('issue', 'Empty queue', 'Handle empty queue', 'Reproducer passes', 'cross_binary'):
            self.assertIn(text, body)
        for text in ('论文作者', '发表年份', '同二进制对照'):
            self.assertNotIn(text, body)


class ImplementationProofTests(unittest.TestCase):
    """Exercise real local Git verification separately from raw-evidence fixtures."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'source'
        self.git('init', '-q', '--initial-branch=main', str(self.repo), repository=False)
        (self.repo / 'implementation').write_text('base')
        self.commit()
        self.base = self.git('rev-parse', 'HEAD')
        (self.repo / 'implementation').write_text('candidate')
        self.commit()
        revision = self.git('rev-parse', 'HEAD')
        source_patch = self.root / 'source.patch'
        source_patch.write_text(self.git('diff', '--no-ext-diff', self.base, 'HEAD', strip=False))
        binary = self.root / 'binary'
        binary.write_text('compiled fixture')
        build = self.root / 'build.json'
        save(build, dict(binary_sha256=sha256(binary), source_patch_sha256=sha256(source_patch)))
        identity = dict(git_sha=revision, source_base_git_sha=self.base, binary=str(binary), binary_sha256=sha256(binary),
            ref='ref', ref_sha256='r', config_script='config', config_script_sha256='c', profile_sha256='p', restorer_sha256='s')
        self.ledger = dict(identity=identity, parameter_args=[], declared_config_changes=[])
        self.impl = dict(schema_version=1, paper_id='fix', variant='v1', worktree=str(self.repo), identity=identity,
            build_receipt=str(build), source_patch=str(source_patch), source_patch_sha256=sha256(source_patch),
            parameter_args=[], declared_config_changes=[], hardware_bits={}, tests={}, agent_auto_accept=False)
        script = self.root / 'perf/01_audit/audit_identity.py'
        script.parent.mkdir(parents=True)
        script.write_text('import json,sys\nfrom pathlib import Path\na=json.load(sys.stdin)\n'
                          'b=json.loads(Path(sys.argv[sys.argv.index("--build")+1]).read_text())\n'
                          'print(json.dumps({"passed":a["binary_sha256"]==b["binary_sha256"] and '
                          'a["source_patch_sha256"]==b["source_patch_sha256"]}))\n')
        self.enterContext(patch.object(auditor, 'PERF', self.root / 'perf'))

    def git(self, *args, repository=True, strip=True):
        result = subprocess.check_output(['git', *(['-C', str(self.repo)] if repository else []), *args], text=True)
        return result.strip() if strip else result

    def commit(self):
        self.git('add', 'implementation')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', 'commit', '-qm', 'fixture')

    def test_real_revision_patch_build_and_cleanliness_proof(self):
        self.assertTrue(auditor.verify_impl(self.impl, self.ledger))
        (self.repo / 'untracked').write_text('dirty')
        self.assertFalse(auditor.verify_impl(self.impl, self.ledger))
        (self.repo / 'untracked').unlink()
        (self.repo / 'implementation').write_text('uncommitted change')
        self.assertFalse(auditor.verify_impl(self.impl, self.ledger))
        self.git('add', 'implementation')
        self.assertFalse(auditor.verify_impl(self.impl, self.ledger))

    def test_forged_patch_git_or_build_identity_cannot_pass(self):
        for key, value in [('git_sha', self.base), ('source_base_git_sha', 'f' * 40)]:
            identity = dict(self.impl['identity'], **{key: value})
            with self.subTest(key=key):
                self.assertFalse(auditor.verify_impl(dict(self.impl, identity=identity), dict(self.ledger, identity=identity)))
        path = Path(self.impl['source_patch'])
        original = path.read_text()
        path.write_text('fabricated diff')
        forged = dict(self.impl, source_patch_sha256=sha256(path))
        self.assertFalse(auditor.verify_impl(forged, self.ledger))
        path.write_text(original)
        save(self.impl['build_receipt'], dict(binary_sha256='wrong', source_patch_sha256=sha256(path)))
        self.assertFalse(auditor.verify_impl(self.impl, self.ledger))
