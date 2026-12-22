"""Generic inputs create portable offline handoffs, including legacy contracts."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import common, inputs, paper_run, rtl_migration, schemas
from xs_paper_flow.__main__ import main
from xs_paper_flow.common import load, save, sha256


class InputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        from xs_paper_flow import __main__ as cli_module
        for module in (common, paper_run, rtl_migration, cli_module):
            self.enterContext(patch.object(module, 'ROOT', self.root))
        self.enterContext(patch('subprocess.run', side_effect=AssertionError('Offline init must not execute commands')))
        self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError('Offline init must not fetch')))

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            status = main(list(args))
        self.assertEqual(status, 0, out.getvalue())
        return json.loads(out.getvalue())

    def test_auto_urls_shorthand_range_and_descriptions(self):
        cases = [
            ('https://github.com/owner/repo/pull/31', 'pr'),
            ('https://gitlab.example/group/project/-/merge_requests/32', 'pr'),
            ('owner/repo#33', 'pr'), ('release/v1..topic/fix', 'pr'), ('abc123...HEAD', 'pr'),
            ('owner/repo/pull/33', 'pr'), ('group/project/merge_requests/9', 'pr'),
            ('https://github.com/owner/repo/issues/34', 'issue'),
            ('https://gitlab.example/group/project/-/issues/35', 'issue'),
            ('Bug: wrong answer after restore', 'issue'), ('Crash on an empty queue', 'issue'),
            ('复现步骤：空队列返回错误结果', 'issue'),
            ('Try sharing tags across banks', 'idea'),
            ('https://arxiv.org/abs/2601.00001', 'paper'),
            ('https://example.org/mechanism.pdf?download=1', 'paper'),
            ('Abstract: We propose an alternative replacement policy.', 'paper'),
        ]
        for value, kind in cases:
            with self.subTest(value=value):
                result = inputs.normalize(dict(input=value), self.root)
                self.assertEqual(result['input_kind'], kind)
                self.assertEqual(result['source_ref']['ref'], value)

    def test_local_files_are_paths_with_hashes_and_inferred_types(self):
        cases = [('source.PDF', b'%PDF fixture', 'paper'),
                 ('notes.md', b'# A mechanism idea', 'idea'),
                 ('notes.txt', b'Queue tags could be shared', 'idea'),
                 ('issue.md', b'# A failure description', 'issue'),
                 ('bug.txt', b'Observed incorrect result', 'issue'),
                 ('report.md', b'## Steps to reproduce\nRestore an empty queue', 'issue'),
                 ('issue-analysis.pdf', b'%PDF fixture', 'paper'),
                 ('changes.patch', b'diff --git a/file b/file', 'pr'),
                 ('changes.diff', b'--- a/file\n+++ b/file', 'pr'),
                 ('ticket.json', b'{"number":1,"title":"Failure","body":"Steps"}', 'issue'),
                 ('pr.json', b'{"pull_request":{"url":"example"}}', 'pr'),
                 ('proposal.json', b'{"hypothesis":"Sharing tags"}', 'idea')]
        for name, body, kind in cases:
            with self.subTest(name=name):
                file = self.root / name
                file.write_bytes(body)
                result = inputs.normalize(dict(input=str(file)), self.root)
                self.assertEqual(result['input_kind'], kind)
                self.assertEqual(result['input'], name)
                self.assertEqual(result['source_ref'], dict(kind=kind, type='file', ref=name, sha256=sha256(file)))

    def test_missing_local_file_still_records_a_path_without_fetch(self):
        value = inputs.normalize(dict(input='future.patch'), self.root)
        self.assertEqual(value['input_kind'], 'pr')
        self.assertEqual(value['source_ref']['type'], 'file')
        self.assertNotIn('sha256', value['source_ref'])

    def test_typed_tasks_and_metadata_for_both_targets(self):
        for target in ('gem5', 'rtl'):
            for kind in ('paper', 'idea', 'issue', 'pr'):
                with self.subTest(target=target, kind=kind):
                    identifier = target + '-' + kind
                    result = self.cli('start', '--input', 'ambiguous description', '--kind', kind,
                        '--id', identifier, '--target', target, '--repo', 'owner/repo',
                        '--base-ref', 'stable', '--head-ref', 'fix', '--patch', 'change.diff')
                    config = load(result['experiment'])
                    self.assertEqual(config['input_kind'], kind)
                    self.assertEqual(config['source_ref']['base_ref'], 'stable')
                    self.assertEqual(config['source_ref']['patch'], 'change.diff')
                    task = Path(result['ai_task']).read_text()
                    self.assertIn(inputs.TASKS[kind], task)
                    self.assertIn('same_binary', task)
                    folder = Path(result['experiment']).parent
                    contract = 'paper_spec' if target == 'gem5' else 'rtl_plan'
                    spec = schemas.validate(contract, load(folder / (contract + '.json')))
                    self.assertEqual(spec['source_ref'], config['source_ref'])
                    for path in folder.iterdir():
                        self.assertNotIn(str(self.root), path.read_text())

    def test_request_paths_and_cli_alias_override(self):
        request_dir = self.root / 'requests'
        request_dir.mkdir()
        (request_dir / 'notes.md').write_text('Try sharing queue tags')
        (request_dir / 'repo').mkdir()
        (request_dir / 'change.patch').write_text('diff fixture')
        request = request_dir / 'request.json'
        save(request, dict(input='notes.md', kind='idea', repo='repo', patch='change.patch', id='from-json'))
        result = self.cli('start', '--request', str(request))
        config = load(result['experiment'])
        self.assertEqual(config['input'], 'requests/notes.md')
        self.assertEqual(config['repo'], 'requests/repo')
        self.assertEqual(config['patch'], 'requests/change.patch')
        overridden = self.cli('start', '--request', str(request), '--paper', 'https://arxiv.org/abs/2601.00001',
                              '--kind', 'auto', '--id', 'override')
        self.assertEqual(load(overridden['experiment'])['input_kind'], 'paper')
        legacy = request_dir / 'legacy.json'
        save(legacy, dict(paper='https://example.org/old.pdf', id='legacy'))
        self.assertEqual(load(self.cli('start', '--request', str(legacy))['experiment'])['input_kind'], 'paper')

    def test_init_paper_generic_flags_and_old_schema(self):
        result = self.cli('init-paper', '--input', 'base..head', '--kind', 'pr', '--repo', 'owner/repo',
                          '--paper-id', 'init-pr', '--title', 'Fix')
        spec = load(Path(result['experiment']).parent / 'paper_spec.json')
        self.assertEqual(spec['input_kind'], 'pr')
        legacy = deepcopy(spec)
        for key in ('input_kind', 'source_ref', 'problem_statement', 'acceptance_criteria', 'code_changes'):
            del legacy[key]
        self.assertIs(schemas.validate('paper_spec', legacy), legacy)
        for key, invalid in [('input_kind', 'unknown'), ('source_ref', []), ('acceptance_criteria', 'not-a-list')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                schemas.validate('paper_spec', dict(legacy, **{key: invalid}))
        with self.assertRaises(ValueError):
            schemas.validate('paper_spec', dict(legacy, undeclared_field='invalid'))
        exported = schemas.json_schema(schemas.PaperSpec)
        self.assertNotIn('input_kind', exported['required'])
        self.assertIn('input_kind', exported['properties'])

    def test_legacy_paper_paths_and_cli_override_paths_keep_repository_base(self):
        folder = self.root / 'requests'
        folder.mkdir()
        (self.root / 'paper.pdf').write_bytes(b'%PDF fixture')
        request = folder / 'request.json'
        save(request, dict(paper='paper.pdf', id='legacy-local'))
        config = load(self.cli('start', '--request', str(request))['experiment'])
        self.assertEqual(config['paper'], 'paper.pdf')
        self.assertEqual(config['source_ref']['sha256'], sha256(self.root / 'paper.pdf'))
        (self.root / 'notes.md').write_text('Share queue tags')
        overridden = self.cli('start', '--request', str(request), '--input', 'notes.md', '--id', 'cli-local')
        config = load(overridden['experiment'])
        self.assertEqual(config['input'], 'notes.md')
        self.assertEqual(config['source_ref']['sha256'], sha256(self.root / 'notes.md'))

    def test_invalid_input_kind_and_auto_accept_fail_before_creation(self):
        for config in [dict(input='text', kind='other'), dict(input=' '),
                       dict(input='text', agent_auto_accept=True), dict(input='text', comparison_mode='anything')]:
            with self.subTest(config=config), self.assertRaises(ValueError):
                paper_run.start(config)
        self.assertFalse((self.root / 'experiments').exists())
