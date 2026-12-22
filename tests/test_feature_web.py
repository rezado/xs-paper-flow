"""Read-only export, scope preservation, offline retrieval and preview tests."""

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from test_feature_db import evidence
from xs_paper_flow import feature_db as f, feature_web as web, history_kb as h
from xs_paper_flow.__main__ import main

TEMP = Path(os.environ.get('TMPDIR', Path.home()/'.tmp/feature-db-web-20261202'))


class FeatureWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        TEMP.mkdir(parents=True, exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(dir=TEMP)
        cls.root = Path(cls.temporary.name)
        cls.db = cls.root/'history.sqlite'
        h.materialize(cls.db, evidence(), '2026-12-02')
        cls.site = cls.root/'site'
        cls.result = web.export_site(cls.db, cls.site)
        cls.data = json.loads((cls.site/'data/feature_db_data.json').read_text())

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def connect(self):
        c = sqlite3.connect(self.db.as_uri()+'?mode=ro', uri=True)
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def test_source_connection_is_read_only_and_contents_unchanged(self):
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        connect = sqlite3.connect
        with patch.object(web.sqlite3, 'connect', wraps=connect) as call:
            web.export_site(self.db, self.root/'readonly')
        self.assertEqual(call.call_count, 1)
        self.assertTrue(call.call_args.args[0].endswith('?mode=ro'))
        self.assertTrue(call.call_args.kwargs['uri'])
        self.assertEqual(before, hashlib.sha256(self.db.read_bytes()).hexdigest())

    def test_missing_database_is_not_created(self):
        missing = self.root/'missing.sqlite'
        with self.assertRaises(sqlite3.OperationalError):
            web.export_site(missing, self.root/'missing-site')
        self.assertFalse(missing.exists())
        self.assertFalse((self.root/'missing-site').exists())

    def test_counts_come_from_database(self):
        c = self.connect()
        self.assertEqual(self.data['counts']['features'], c.execute('SELECT COUNT(*) FROM feature_catalog').fetchone()[0])
        self.assertEqual(self.data['counts']['runs'], c.execute('SELECT COUNT(*) FROM history_runs').fetchone()[0])
        self.assertEqual(self.data['counts']['points'], c.execute('SELECT COUNT(*) FROM workload_history').fetchone()[0])
        self.assertEqual(self.data['counts']['clean'], sum(v['granularity'] in f.CLEAN for v in f.load(c)))
        self.assertEqual(len(self.data['micro_modules']), 12)
        self.assertEqual(len(self.data['benchmarks']), 29)

    def test_preferred_configurations_and_vectors_match_python(self):
        raw = {v['feature_id']: v for v in f.load(self.connect())}
        for v in self.data['features']:
            original = raw[v['feature_id']]
            self.assertEqual([r['transition_id'] for r in v['results']], [r['transition_id'] for r in f.preferred(original)])
            self.assertEqual(web.primary(v)['transition_id'], f.primary_result(original)['transition_id'])
            for actual, expected in zip(v['results'], f.preferred(original)):
                self.assertEqual(actual['benchmark_deltas'], expected['benchmark_deltas'])
                self.assertEqual(actual['subset_only'], expected['subset_only'])
                self.assertEqual(actual['delta_spec06_pct'], expected['delta_spec06_pct'])

    def test_targets_reuse_original_layers_and_cohorts(self):
        c = self.connect()
        for module in self.data['micro_modules']:
            self.assertEqual(self.data['targets'][module], web.safe_text(f.target_layers(c, module)))

    def test_curve_values_and_groups_preserve_measurement_identity(self):
        c = self.connect()
        for rid, value, formula, coverage in self.data['curves']['mcf']:
            expected = c.execute("SELECT value,formula,coverage_weight FROM workload_history WHERE run_id=? AND name='mcf' AND level='benchmark' AND metric='score'", (rid,)).fetchone()
            self.assertEqual([value, formula, coverage], list(expected))
            self.assertIn('group_key', self.data['runs'][rid])
        self.assertTrue(any(r['changes'] for r in self.data['runs'].values()))

    def test_sanitize_nested_source_text_and_preserve_github_links(self):
        value = {'dataset': 'node999 / open999', 'nested': ['/srv/private/fixtures/secret.txt', 'src/cpu/o3/lsq.cc'],
                 'link': web.github('RTL', 'pull', 6587)}
        safe = web.safe_text(value)
        self.assertNotRegex(json.dumps(safe), r'(?:node|open)\d+|/srv/private')
        self.assertEqual(safe['nested'][1], 'src/cpu/o3/lsq.cc')
        self.assertEqual(safe['link'], 'https://github.com/OpenXiangShan/XiangShan/pull/6587')

    def test_generated_assets_are_local_and_have_no_private_sources(self):
        for file in self.site.rglob('*'):
            if not file.is_file():
                continue
            text = file.read_text()
            self.assertNotRegex(text, r'(?:node|open)\d+|/srv/private|proxy'+'chains')
            if file.suffix in ('.html', '.css'):
                self.assertNotRegex(text, r'(?:src|href)=["\']https?://|@import|url\(["\']?https?://')
        self.assertFalse(list(self.site.rglob('*.sqlite')))
        self.assertNotIn('source_uri', json.dumps(self.data))
        self.assertNotIn('source_path', json.dumps(self.data))

    def test_file_protocol_script_precedes_application_and_json_fallback(self):
        html = (self.site/'index.html').read_text()
        app = (self.site/'app.js').read_text()
        self.assertLess(html.index('src="data/feature_db_data.js"'), html.index('src="app.js"'))
        self.assertIn('data = root.__XS_FEATURE_DB__', app)
        self.assertIn("fetch('data/feature_db_data.json')", app)
        payload = (self.site/'data/feature_db_data.js').read_text()
        self.assertTrue(payload.startswith('window.__XS_FEATURE_DB__ = '))
        self.assertEqual(json.loads(payload.removeprefix('window.__XS_FEATURE_DB__ = ').strip().removesuffix(';')), self.data)

    def test_reports_svg_xml_and_required_analyses(self):
        report = (self.site/'report/feature_db_deep_report.md').read_text()
        for label in ('投入产出', '研究机会', 'RTL 与 GEM5', '高危耦合', '四档验证'):
            self.assertIn(label, report)
        assets = list((self.site/'report/assets').glob('*.svg'))
        self.assertEqual(len(assets), 5)
        for file in assets:
            self.assertEqual(ET.parse(file).getroot().tag, '{http://www.w3.org/2000/svg}svg')
            self.assertNotRegex(file.read_text(), r'NaN|undefined')
        for link in re.findall(r'!\[[^\]]*\]\(([^)]+)\)', report):
            self.assertTrue((self.site/'report'/link).exists())

    def test_unmeasured_feature_stays_null_and_zero_is_a_real_measurement(self):
        sample = evidence()
        sample['paper']['features'] = [dict(feature_key='unmeasured')]
        sample['paper']['code_changes'] = [dict(feature_key='unmeasured', repo_key='xiangshan-gem5', target_commit_sha=None,
            base_commit_sha='e', scope_kind='dirty_patch', created_at='2026-11-01', change_id='patch',
            title='保留预取队列原始优先级', primary_subsystem='l2_cache_prefetch', subsystems_json='["l2_cache_prefetch"]',
            files_changed_json='["src/mem/cache/prefetch/queued.cc"]', before_behavior='之前', after_behavior='之后',
            commits_json='[]', commit_count=1)]
        db = self.root/'unmeasured.sqlite'
        h.materialize(db, sample, '2026-12-02')
        c = sqlite3.connect(db); c.row_factory = sqlite3.Row
        try:
            data = web.collect(c)
        finally:
            c.close()
        feature = next(v for v in data['features'] if v['target_commit'] is None)
        self.assertIsNone(web.primary(feature))
        self.assertEqual(feature['results'], [])
        self.assertIsNone(feature['commit_link'])
        self.assertTrue(any(d == 0 for v in data['features'] for r in v['results'] for d in r['benchmark_deltas'].values()))

    def test_module_statistics_use_unique_features_and_known_denominators(self):
        for row in self.data['insights']['modules']:
            members = [v for v in self.data['features'] if v['granularity'] in f.CLEAN and row['module'] in v['subsystems']]
            measured = [web.primary(v)['delta_spec06_pct'] for v in members if web.primary(v) and web.primary(v)['delta_spec06_pct'] is not None]
            self.assertEqual(row['count'], len(members))
            self.assertEqual(row['measured'], len(measured))
            self.assertEqual(row['positive'], sum(d > 0 for d in measured))
            if row['worst']:
                v = next(v for v in members if v['feature_id'] == row['worst'])
                self.assertLess(web.primary(v)['delta_spec06_pct'], 0)

    def test_no_report_mode_has_no_broken_report_link(self):
        out = self.root/'no-report'
        result = web.export_site(self.db, out, report=False)
        self.assertFalse(result['report'])
        self.assertFalse((out/'report').exists())
        self.assertNotIn('href="report/', (out/'index.html').read_text())

    def test_cli_module_dispatch_and_no_report(self):
        with redirect_stdout(io.StringIO()) as output:
            status = main(['history', 'web', '--db', str(self.db), '--out', str(self.root/'cli'), '--no-report'])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())['features'], self.data['counts']['features'])

    def test_read_only_preview_returns_resources_and_rejects_mutation(self):
        server = web.preview_server(self.site)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}/'
            for resource in ('', 'index.html', 'style.css', 'app.js', 'data/feature_db_data.js', 'data/feature_db_data.json', 'report/feature_db_deep_report.md', 'report/assets/opportunities.svg'):
                with urlopen(base+resource) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.read())
            for method in ('POST', 'PUT', 'DELETE', 'PATCH'):
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(base+'data/feature_db_data.json', method=method, data=b'{}'))
                self.assertEqual(error.exception.code, 405)
        finally:
            server.shutdown(); server.server_close(); thread.join()

    @unittest.skipUnless(shutil.which('node'), 'Node is required for JS/Python retrieval parity')
    def test_javascript_retrieval_matches_python_scores_and_reasons(self):
        c = self.connect()
        cases = [('MBTB', dict(query='MBTB victim cache')), ('L2', dict(query='L2 prefetch queue depth stream')),
                 ('LSQ', dict(files=['src/cpu/o3/lsq.cc'])),
                 ('fingerprint', dict(perf_delta='mcf:-13.9,milc:+23.2,gobmk:-9.2,bwaves:+6.0')),
                 ('Chinese', dict(query='分支预测')),
                 ('combined', dict(query='sbuffer', files=['src/cpu/o3/lsq.cc'])),
                 ('mixed', dict(query='stream', include_mixed=True)),
                 ('directory', dict(files=['src/mem/cache/prefetch/unknown.cc']))]
        expectations = [dict(label=label, options=options, expected=[dict(id=v['feature_id'], score=v['score'], reasons=v['match_reasons']) for v in f.similar(c, **options)['features']]) for label, options in cases]
        path = self.root/'expected.json'
        path.write_text(json.dumps(expectations))
        for file in ('app.js', 'data/feature_db_data.js'):
            subprocess.run(['node', '--check', str(self.site/file)], check=True, capture_output=True)
        result = subprocess.run(['node', str(Path(__file__).with_name('verify_feature_web.js')), str(self.site), str(path)], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'ok')


if __name__ == '__main__':
    unittest.main()
