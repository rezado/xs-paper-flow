"""Read-only local libraries and opt-in HTTP providers, always offline in tests."""

from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from xs_paper_flow import common, inputs, library, literature_online, paper_run, rtl_migration, schemas
from xs_paper_flow import __main__ as cli
from xs_paper_flow.common import load, save


class LiteratureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for module in (common, paper_run, rtl_migration, cli):
            self.enterContext(patch.object(module, 'ROOT', self.root))
        # A process environment must never point tests at the server's real library.
        self.enterContext(patch.dict(os.environ, {'XS_PAPER_LIBRARY': '', 'XS_PAPERS_DIR': ''}))
        self.network = self.enterContext(patch.object(literature_online, 'urlopen', side_effect=AssertionError('Unexpected HTTP')))
        self.enterContext(patch('urllib.request.urlopen', side_effect=AssertionError('Unexpected HTTP')))
        self.commands = self.enterContext(patch('subprocess.run', side_effect=AssertionError('Unexpected process')))

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, (dict, list)):
            save(path, data)
        else:
            path.write_text(data)
        return path

    def search(self, query='cache prefetch', library_paths=None, **options):
        return library.search(query, ['library'] if library_paths is None else library_paths, root=self.root, **options)

    def run_cli(self, *args, status=0):
        with redirect_stdout(io.StringIO()) as output:
            code = cli.main(list(args))
        self.assertEqual(code, status, output.getvalue())
        return json.loads(output.getvalue()) if output.getvalue() else None

    def populated(self):
        self.write('library/catalog.json', {'papers': [dict(title='Cache prefetch mechanism', abstract='Filter memory requests',
            keywords=['prefetch'], url='https://doi.org/10.1234/cache', path='cache.pdf')],
            'patents': [dict(title='Cache prefetch filtering patent', patent_number='US12345678B2', abstract='A memory request filter',
                             url='https://patents.google.com/patent/US12345678B2/en')]})

    def test_configuration_precedence_alias_expansion_and_multiple_roots(self):
        env = {'XS_PAPER_LIBRARY': ['one', '~/literature'], 'XS_PAPERS_DIR': 'ignored'}
        self.assertEqual(library.configured_paths(['explicit'], root=self.root, env=env), [self.root / 'explicit'])
        self.assertEqual(library.configured_paths(root=self.root, env=env), [self.root / 'one', Path.home() / 'literature'])
        self.assertEqual(library.configured_paths(root=self.root, env={'XS_PAPERS_DIR': 'a' + os.pathsep + 'b'}),
                         [self.root / 'a', self.root / 'b'])
        self.write('papers/p.md', '# Cache')
        self.assertEqual(library.configured_paths(root=self.root, env={}), [self.root / 'papers'])
        self.assertEqual(library.configured_paths([], root=self.root, env=env), [])

    def test_local_env_json_is_used_with_process_override(self):
        self.write('env.json', {'XS_PAPER_LIBRARY': ['configured']})
        with patch.dict(os.environ):
            os.environ.pop('XS_PAPER_LIBRARY', None)
            self.assertEqual(library.configured_paths(root=self.root), [self.root / 'configured'])
            os.environ['XS_PAPER_LIBRARY'] = 'override'
            self.assertEqual(library.configured_paths(root=self.root), [self.root / 'override'])

    def test_json_paper_patent_metadata_scores_and_kind_filter(self):
        self.populated()
        result = self.search()
        self.assertEqual({r['kind'] for r in result['results']}, {'paper', 'patent'})
        self.assertFalse(result['agent_auto_accept'])
        self.assertEqual(result['online']['status'], 'disabled')
        paper = next(r for r in result['results'] if r['kind'] == 'paper')
        self.assertEqual(paper['path'], 'library/cache.pdf')
        self.assertIn('prefetch', paper['matched_keywords'])
        self.assertGreater(paper['score'], 0)
        self.assertEqual(len(self.search(kind='patent')['results']), 1)
        self.assertEqual(self.search('US12345678B2')['results'][0]['kind'], 'patent')
        self.network.assert_not_called()

    def test_legacy_survey_headings_and_target_claims(self):
        self.write('library/survey.md', '''# Survey
| Paper | Venue | Target | Claim | Cost | Fit | Rank | Links |
| **PAGE** | HPCA 2026 | 跨页预取 | reduce pollution | bits | high | **P0** | [DOI](https://doi.org/10.1234/page) |
#### 1. PAGE — *Cross Page Cache Prefetching*
''')
        result = self.search('跨页预取')
        self.assertEqual(result['results'][0]['title'], 'Cross Page Cache Prefetching')
        self.assertIn('https://doi.org/10.1234/page', result['results'][0]['urls'])
        self.assertIn('reduce pollution', result['results'][0]['abstract'])

    def test_markdown_link_index_and_local_paths(self):
        self.write('library/index.md', '# Papers\n- [Cache sharing](papers/cache.pdf)\n- [Cache patent](https://patents.google.com/patent/US87654321B2/en)\n')
        result = self.search('cache')
        self.assertEqual(len(result['results']), 2)
        self.assertIn('library/papers/cache.pdf', [r['path'] for r in result['results']])
        self.assertEqual({r['kind'] for r in result['results']}, {'paper', 'patent'})

    def test_jsonl_partial_errors_csv_and_bibtex(self):
        self.write('library/a.jsonl', '{"title":"Cache alpha"}\ninvalid\n{"title":"Cache beta"}\n')
        self.write('library/b.csv', 'title,kind,keywords\nCache gamma,patent,cache\n')
        self.write('library/c.bib', '@inproceedings{key, title={Cache {Delta} mechanism}, year={2026}, doi={10.1234/delta}}')
        result = self.search('cache')
        self.assertEqual(len(result['results']), 4)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['errors'][0]['record'], 2)
        self.assertEqual(next(r for r in result['results'] if 'Delta' in r['title'])['year'], '2026')

    def test_google_patent_html_strips_scripts_and_reads_meta(self):
        self.write('library/US87654321B2.html', '''<html><head><meta name="DC.title" content="Cache indexing">
<meta name="description" content="A prefetch mechanism"><script>irrelevantsecret</script></head>
<body>cache useful mechanism</body></html>''')
        hit = self.search()['results'][0]
        self.assertEqual(hit['title'], 'Cache indexing')
        self.assertEqual(hit['kind'], 'patent')
        self.assertEqual(hit['patent_number'], 'US87654321B2')
        self.assertFalse(self.search('irrelevantsecret')['results'])

    def test_pdf_optional_extraction_first_pages_and_timeout(self):
        self.write('library/cache.pdf', '%PDF fixture')
        with patch.object(library.shutil, 'which', return_value='pdftotext'):
            self.commands.side_effect = None
            self.commands.return_value = subprocess.CompletedProcess([], 0, 'Cache prefetch\nAbstract cache design', '')
            result = self.search()
        self.assertEqual(result['results'][0]['title'], 'Cache prefetch')
        argv = self.commands.call_args.args[0]
        self.assertEqual(argv[:5], ['pdftotext', '-f', '1', '-l', '2'])
        self.assertEqual(argv[-1], '-')
        self.assertLessEqual(self.commands.call_args.kwargs['timeout'], 3)
        self.assertFalse(list((self.root / 'library').glob('*.txt')))

    def test_pdf_filename_fallback_for_missing_tool_empty_text_and_failure(self):
        self.write('library/cache-prefetch.pdf', '%PDF fixture')
        for mode in ('missing', 'empty', 'timeout'):
            with self.subTest(mode=mode), patch.object(library.shutil, 'which', return_value=None if mode == 'missing' else 'pdftotext'):
                self.commands.side_effect = subprocess.TimeoutExpired('pdftotext', 3) if mode == 'timeout' else None
                self.commands.return_value = subprocess.CompletedProcess([], 0, '', '')
                result = self.search()
                self.assertTrue(result['results'])
                self.assertEqual(result['status'], 'partial')
                self.assertIn('pdf', result['results'][0]['path'])

    def test_patent_reading_metadata_merges_scanned_pdf(self):
        self.write('library/patents/US6108770.pdf', '%PDF scanned')
        self.write('library/patents/US6108770-reading.json', dict(patent='US6108770A', title='Memory dependence store sets',
            findings=['SSIT and LFST merge confidence'], official_source='https://example.org/6108770'))
        self.write('library/patents/US6108770-receipt.json', dict(returncode=0, source='https://example.org/6108770'))
        with patch.object(library.shutil, 'which', return_value=None):
            entries, errors, _ = library.index_library([self.root / 'library'], root=self.root)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['title'], 'Memory dependence store sets')
        self.assertEqual(entries[0]['path'], 'library/patents/US6108770.pdf')
        self.assertIn('LFST', entries[0]['abstract'])
        self.assertEqual(len(entries[0]['sources']), 2)

    def test_duplicate_title_doi_arxiv_and_transitive_merge(self):
        self.write('library/a.json', [dict(title='Cache one', url='https://doi.org/10.1234/shared'),
            dict(title='Cache two', url='https://arxiv.org/abs/2601.12345v2'),
            dict(title='Cache one', urls=['https://doi.org/10.1234/shared', 'https://arxiv.org/pdf/2601.12345.pdf'])])
        self.assertEqual(self.search('cache')['indexed_entries'], 1)
        self.assertEqual(len(self.search('cache')['results'][0]['urls']), 3)

    def test_read_only_sources_hidden_files_symlinks_and_deterministic_results(self):
        path = self.write('library/a.md', '# Cache prefetch\nA mechanism')
        self.write('library/.hidden/z.md', '# Cache hidden')
        (self.root / 'library/alias.md').symlink_to(path)
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        first = self.search()
        self.assertEqual(first, self.search())
        self.assertEqual(first['scanned_files'], 1)
        self.assertEqual(before, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_bilingual_relevance_ranking_and_unrelated_exclusion(self):
        self.write('library/items.json', [dict(title='Cache prefetch filter'), dict(title='Unrelated astronomy'),
            dict(title='A method', abstract='cache prefetch filter')])
        result = self.search('预取 缓存')
        self.assertEqual(result['results'][0]['title'], 'Cache prefetch filter')
        self.assertEqual(len(result['results']), 2)
        self.assertIn('prefetch', result['results'][0]['matched_keywords'])

    def test_missing_library_corrupt_records_and_no_configuration(self):
        result = self.search(library_paths=[])
        self.assertEqual(result['status'], 'no_library')
        self.assertEqual(result['results'], [])
        self.assertEqual(self.search()['status'], 'partial')
        self.write('library/bad.json', '{bad')
        self.write('library/items.json', [None, dict(title='Cache valid')])
        self.assertEqual(len(self.search('cache')['results']), 1)
        self.assertEqual(len(self.search('cache')['errors']), 2)

    def test_index_size_file_and_time_budgets(self):
        self.write('library/a.txt', 'Cache ' + 'x' * (library.MAX_TEXT + 10))
        self.write('library/b.txt', 'Cache second')
        with patch.object(library, 'MAX_FILES', 1):
            result = self.search('cache')
        self.assertEqual(result['scanned_files'], 1)
        self.assertTrue(any('size' in e['reason'] for e in result['errors']))
        self.assertTrue(any('budget' in e['reason'] for e in result['errors']))
        entries, errors, _ = library.index_library([self.root / 'library'], root=self.root, budget=0)
        self.assertEqual(entries, [])
        self.assertTrue(errors)

    def test_validation_rejects_invalid_values_before_network(self):
        for options in [dict(limit=0), dict(limit=101), dict(kind='book'), dict(timeout=float('nan')),
                        dict(timeout=100), dict(timeout=-1)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.search(**options)
        with self.assertRaises(ValueError):
            self.search(' ')
        with self.assertRaises(ValueError):
            library.configured_paths(123)
        self.network.assert_not_called()

    def test_start_idea_sidecar_lightweight_refs_and_embedded_handoff_both_targets(self):
        self.populated()
        for target in ('gem5', 'rtl'):
            result = paper_run.start(dict(input='Cache prefetch filtering', kind='idea', paper_id=target,
                                           title='Cache idea', library=['library'], target=target))
            folder = Path(result['experiment']).parent
            config = load(result['experiment'])
            sidecar = load(folder / 'related_literature.json')
            self.assertEqual({e['kind'] for e in sidecar['results']}, {'paper', 'patent'})
            self.assertEqual(config['source_ref']['related_literature'], config['related_literature'])
            contract = 'paper_spec' if target == 'gem5' else 'rtl_plan'
            spec = schemas.validate(contract, load(folder / (contract + '.json')))
            self.assertEqual(spec['source_ref'], config['source_ref'])
            task = Path(result['ai_task']).read_text()
            for expected in ('Cache prefetch mechanism', 'US12345678B2', '--online', 'sources', 'observations', '在动手设计/实现前', '不得写入脚本或代码'):
                self.assertIn(expected, task)
            for artifact in folder.iterdir():
                self.assertNotIn(str(self.root), artifact.read_text())
            self.assertFalse(config['agent_auto_accept'])
        self.network.assert_not_called()

    def test_idea_without_library_never_blocks_and_handoff_requires_supplement(self):
        result = paper_run.start(dict(input='Queue sharing idea', paper_id='empty'))
        folder = Path(result['experiment']).parent
        self.assertEqual(load(folder / 'related_literature.json')['results'], [])
        self.assertEqual(load(folder / 'related_literature.json')['status'], 'no_library')
        self.assertIn('空清单也必须继续补检索', Path(result['ai_task']).read_text())
        self.network.assert_not_called()
        self.commands.assert_not_called()

    def test_general_input_search_opt_in_library_or_flag_and_paper_missing_original(self):
        self.populated()
        for options in (dict(library=['library']), dict(search_related=True)):
            identifier = 'with-library' if 'library' in options else 'with-flag'
            result = paper_run.start(dict(input='Cache failure', kind='issue', paper_id=identifier, **options))
            self.assertTrue((Path(result['experiment']).parent / 'related_literature.json').exists())
        result = paper_run.start(dict(input='https://example.org/cache.pdf', kind='paper', paper_id='paper'))
        self.assertFalse((Path(result['experiment']).parent / 'related_literature.json').exists())
        self.assertIn('实施前的论文与专利检索', Path(result['ai_task']).read_text())

    def test_title_goal_subsystem_and_local_idea_content_feed_query(self):
        self.populated()
        self.write('idea.md', '# Mechanism\nCache prefetch filtering')
        result = paper_run.start(dict(input='idea.md', kind='idea', paper_id='file', title='Proposal',
                                     goal='reduce pollution', subsystem='l1d', library=['library']))
        sidecar = load(Path(result['experiment']).parent / 'related_literature.json')
        for word in ('Proposal', 'reduce pollution', 'l1d', 'Cache prefetch'):
            self.assertIn(word, sidecar['query'])
        self.assertTrue(sidecar['results'])

    def test_request_library_paths_and_cli_overrides(self):
        self.write('requests/lib/a.md', '# Cache prefetch')
        request = self.write('requests/request.json', dict(input='Cache proposal', kind='idea', id='request', library=['lib']))
        result = self.run_cli('start', '--request', str(request))
        self.assertEqual(load(result['experiment'])['library'], ['requests/lib'])
        self.populated()
        result = self.run_cli('start', '--request', str(request), '--id', 'override', '--library', 'library')
        self.assertEqual(load(result['experiment'])['library'], ['library'])

    def test_legacy_spec_validation_unchanged_and_no_automatic_candidate_evidence(self):
        self.populated()
        result = paper_run.start(dict(input='Cache idea', paper_id='spec', library=['library']))
        spec = load(Path(result['experiment']).parent / 'paper_spec.json')
        self.assertEqual(spec['sources'], ['Cache idea'])
        self.assertEqual(spec['observations'], [])
        legacy = deepcopy(spec)
        for key in ('input_kind', 'source_ref', 'problem_statement', 'acceptance_criteria', 'code_changes'):
            legacy.pop(key)
        schemas.validate('paper_spec', legacy)
        with self.assertRaises(ValueError):
            schemas.validate('paper_spec', dict(legacy, related_literature=[]))

    def test_invalid_start_options_fail_before_creating_experiment(self):
        for options in (dict(search_related='yes'), dict(library=123), dict(agent_auto_accept=True)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                paper_run.start(dict(input='Idea', paper_id='invalid', **options))
        self.assertFalse((self.root / 'experiments').exists())

    def test_cli_related_alias_output_and_flags(self):
        self.populated()
        result = self.run_cli('related', '--query', 'cache', '--library', 'library', '--kind', 'patent')
        self.assertEqual(len(result['results']), 1)
        output = self.root / 'result.json'
        self.run_cli('search-literature', '--query', 'cache', '--library', 'library', '--output', str(output))
        self.assertEqual(len(load(output)['results']), 2)
        self.run_cli('related', '--query', 'cache', '--provider', 'arxiv', status=2)
        self.run_cli('related', '--query', 'cache', '--limit', '0', status=2)
        self.network.assert_not_called()

    def mock_responses(self, *values):
        def respond(*args, **kwargs):
            value = values[respond.index]
            respond.index += 1
            if isinstance(value, BaseException):
                raise value
            body = json.dumps(value).encode() if isinstance(value, dict) else value
            return io.BytesIO(body)
        respond.index = 0
        self.network.side_effect = respond

    def test_online_crossref_request_parse_and_local_remote_deduplication(self):
        self.populated()
        self.mock_responses({'message': {'items': [dict(title=['Cache prefetch mechanism'], DOI='10.1234/cache',
            abstract='<jats:p>Latest cache study</jats:p>', **{'container-title': ['HPCA'], 'published': {'date-parts': [[2026, 1, 2]]}})]}})
        result = self.search(online=True, providers=['crossref'], timeout=1)
        self.assertEqual(result['online']['status'], 'ok')
        self.assertEqual(len(result['results']), 2)
        hit = next(r for r in result['results'] if r['kind'] == 'paper')
        self.assertIn('crossref', hit['sources'])
        self.assertEqual(hit['year'], '2026')
        request = self.network.call_args.args[0]
        params = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(params['sort'], ['published'])
        self.assertLessEqual(self.network.call_args.kwargs['timeout'], 1)

    def test_online_arxiv_atom_newest_first_and_error_feed(self):
        self.mock_responses(b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Cache prefetch</title>
<id>https://arxiv.org/abs/2601.12345</id><summary>A cache method</summary><published>2026-01-02</published></entry></feed>''')
        result = self.search(library_paths=[], online=True, providers=['arxiv'])
        self.assertEqual(result['results'][0]['year'], '2026')
        self.assertEqual(result['results'][0]['venue'], 'arXiv')
        params = parse_qs(urlsplit(self.network.call_args.args[0].full_url).query)
        self.assertEqual(params['sortBy'], ['submittedDate'])
        self.mock_responses(b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://arxiv.org/api/errors#bad</id></entry></feed>')
        self.assertEqual(self.search(library_paths=[], online=True, providers=['arxiv'])['online']['status'], 'unavailable')

    def test_online_patent_parse_and_paper_provider_exclusion(self):
        self.mock_responses({'results': {'cluster': [{'result': [{'patent': dict(title='<b>Cache</b> indexing',
            publication_number='US12345678B2', snippet='Prefetch cache method', publication_date='2026-01-02')}]}]}})
        result = self.search(library_paths=[], online=True, kind='patent')
        hit = result['results'][0]
        self.assertEqual(hit['title'], 'Cache indexing')
        self.assertEqual(hit['kind'], 'patent')
        self.assertEqual(hit['year'], '2026')
        self.assertEqual(self.network.call_count, 1)
        self.assertIn('patents.google.com', self.network.call_args.args[0].full_url)

    def test_online_partial_failure_preserves_local_results_and_provider_reasons(self):
        self.populated()
        self.mock_responses(TimeoutError('deadline'), {'feed': 'wrong'}, URLError('offline'))
        result = self.search(online=True)
        self.assertEqual(len(result['results']), 2)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['online']['status'], 'unavailable')
        self.assertEqual(len(result['online']['providers']), 3)
        self.assertTrue(all(p['reason'] for p in result['online']['providers']))
        self.assertIn('patents', result['search_links'])

    def test_online_mixed_success_and_http_error(self):
        self.mock_responses({'message': {'items': []}}, HTTPError('https://example.org', 429, 'limited', {}, None))
        result = self.search(library_paths=[], online=True, providers=['crossref', 'patents'])
        self.assertEqual(result['online']['status'], 'partial')
        self.assertIn('429', result['online']['providers'][1]['reason'])

    def test_online_response_size_and_time_budget(self):
        self.mock_responses(b'x' * (literature_online.MAX_RESPONSE + 1))
        result = self.search(library_paths=[], online=True, providers=['crossref'])
        self.assertIn('size limit', result['online']['providers'][0]['reason'])
        with patch.object(literature_online.time, 'monotonic', side_effect=[0., 10.]):
            _, state = literature_online.search_online('cache', root=self.root, providers=['crossref'], timeout=1)
        self.assertIn('budget', state['providers'][0]['reason'])

    def test_online_invalid_json_xml_schema_and_providers_are_explainable(self):
        for provider, body in (('crossref', b'{'), ('arxiv', b'<broken'), ('arxiv', b'<html/>'),
                               ('patents', b'{}'), ('crossref', b'[]')):
            with self.subTest(provider=provider, body=body):
                self.mock_responses(body)
                result = self.search(library_paths=[], online=True, providers=[provider])
                self.assertEqual(result['online']['status'], 'unavailable')
                self.assertTrue(result['online']['providers'][0]['reason'])
        for providers in ([], ['unknown']):
            with self.assertRaises(ValueError):
                literature_online.search_online('cache', root=self.root, providers=providers)

    def test_cli_online_requires_explicit_flag_and_serializes_failure_status(self):
        self.mock_responses(URLError('offline'))
        result = self.run_cli('related', '--query', 'cache', '--online', '--provider', 'patents', '--timeout', '0.1')
        self.assertEqual(result['online']['status'], 'unavailable')
        self.assertEqual(result['results'], [])
        self.assertFalse(result['agent_auto_accept'])


if __name__ == '__main__':
    unittest.main()
