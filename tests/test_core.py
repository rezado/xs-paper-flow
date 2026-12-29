"""Run the real CLI, migration and HTTP service; all fixtures live in ~/.tmp."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from xs_paper_flow.migrate import import_root, sha256, verify
from xs_paper_flow.store import Store

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = Path.home() / '.tmp' / 'xs-paper-flow-tests'
SCRATCH.mkdir(parents=True, exist_ok=True)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, XS_PAPER_FLOW_DB=''))
        self.tmp = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'shared'
        self.store = Store(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args, success=True, env=None):
        result = subprocess.run([str(ROOT / 'scripts/xpf'), '--home', str(self.home), *args],
                                text=True, capture_output=True, env=env)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout.splitlines()[-1])
        self.assertNotEqual(result.returncode, 0)
        return result

    def test_cli_lifecycle_and_history(self):
        run = self.cli('start', '--id', 'probe', '--title', 'bank conflict', '--goal', 'reduce replay', '--worktree', str(ROOT))
        self.assertTrue(Path(run['task']).is_file())
        task = Path(run['task']).read_text()
        self.assertIn('Bottleneck-First', task)
        self.assertIn(str(self.store.path), task)
        self.assertIn('--home', task)
        self.assertIn('不要再次 start', task)
        self.assertIn('Berti', task)
        first = self.cli('iterate', '--id', 'first', '--run', 'probe', '--variant', 'D2',
                         '--hypothesis', 'fewer conflicts', '--expect', 'replay/KI and CPI decrease')
        updated = self.cli('update', 'iteration', 'first', '--data', json.dumps(dict(status='promising',
            metrics={'gain': .01, 'scope': 'subset', 'workload_gains': {'milc': -.001}}, root_cause='ports', lessons='watch coupling')))
        self.assertEqual(updated['hypothesis'], first['hypothesis'])
        self.assertEqual(json.loads(updated['metrics_json'])['gain'], .01)
        second = self.cli('iterate', '--id', 'second', '--run', 'probe', '--parent', 'first', '--variant', 'D4',
                         '--hypothesis', 'more banks', '--expect', 'CPI below D2', '--data', '{"status":"completed"}')
        self.assertEqual(second['parent_id'], 'first')
        self.assertEqual(second['status'], 'completed')
        self.assertEqual(len(self.cli('query', 'coupling')['iterations']), 1)
        self.assertEqual(len(self.cli('list', 'iterations', '--run', 'probe')), 2)
        events = self.cli('list', 'events')
        self.assertEqual([r['action'] for r in events if r['entity_id'] == 'first'], ['update', 'create'])

    def test_validation_rolls_back_and_cycle_rejected(self):
        self.store.put('runs', dict(id='r', title='r'))
        self.store.put('iterations', dict(id='a', run_id='r', hypothesis='h'))
        self.store.put('iterations', dict(id='b', run_id='r', parent_id='a', hypothesis='h'))
        before = self.store.stats()['counts']
        self.cli('update', 'iteration', 'a', '--data', '{"parent_id":"b"}', success=False)
        self.cli('update', 'run', 'r', '--data', '{"status":"bogus"}', success=False)
        self.cli('update', 'run', 'r', '--data', '{"injected_column":1}', success=False)
        self.cli('update', 'run', 'r', '--data', '{"paper_id":"missing"}', success=False)
        self.assertEqual(before, self.store.stats()['counts'])

    def test_no_duplicate_event_for_same_update(self):
        row = dict(id='r', title='idempotent', status='running')
        self.store.put('runs', row)
        before = self.store.stats()['revision']
        self.store.put('runs', row)
        self.assertEqual(before, self.store.stats()['revision'])

    def test_iteration_parent_cannot_cross_run(self):
        self.store.put('runs', dict(id='a', title='a'))
        self.store.put('runs', dict(id='b', title='b'))
        self.store.put('iterations', dict(id='i', run_id='a', hypothesis='h'))
        with self.assertRaisesRegex(ValueError, 'same run'):
            self.store.put('iterations', dict(id='j', run_id='b', parent_id='i', hypothesis='h'))

    def test_concurrent_process_writes(self):
        self.cli('init')
        def writer(index):
            return self.cli('start', '--id', f'parallel-{index}', '--title', 'concurrent', '--goal', 'test')
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(writer, range(20)))
        self.assertEqual(len({r['id'] for r in rows}), 20)
        result = self.cli('stats')
        self.assertEqual(result['counts']['runs'], 20)
        self.assertEqual(result['integrity'], 'ok')
        self.assertEqual(result['journal_mode'], 'delete')

    def test_lock_timeout_does_not_steal(self):
        self.cli('init')
        self.store.lock.mkdir()
        (self.store.lock / 'owner.json').write_text('{"pid":12345}')
        with self.assertRaises(TimeoutError):
            Store(self.home, timeout=.05).put('runs', dict(id='blocked', title='blocked'))
        self.assertEqual(self.store.stats()['counts']['runs'], 0)
        self.assertTrue(self.store.lock.exists())

    def test_readers_never_initialize_lock_or_change_permissions(self):
        for args in [('stats',), ('query', 'name'), ('show', 'runs', 'r'), ('list', 'runs'), ('verify',)]:
            self.assertIn('Ledger not found', self.cli(*args, success=False).stderr)
        self.assertFalse(self.home.exists())
        self.store.put('runs', dict(id='r', title='name'))
        db = self.store.path
        db.chmod(0o440)
        self.home.chmod(0o550)
        try:
            with self.store.connect(readonly=True) as conn:
                self.assertTrue(conn.in_transaction)
                self.assertFalse(self.store.lock.exists())
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("DELETE FROM runs")
            self.assertEqual(self.cli('stats')['counts']['runs'], 1)
            self.assertTrue(self.cli('query', 'name')['runs'])
            self.assertEqual(self.cli('show', 'runs', 'r'), self.cli('list', 'runs')[0])
            self.assertTrue(self.cli('verify', '--full')['passed'])
            self.assertEqual(db.stat().st_mode & 0o777, 0o440)
            self.assertEqual(list(self.home.iterdir()), [db])
        finally:
            self.home.chmod(0o770)

    def test_paper_sources_and_resume_by_id(self):
        a, b = self.root/'a.pdf', self.root/'b.pdf'
        a.write_bytes(b'%PDF-1.4\nfixture')
        b.write_bytes(a.read_bytes())
        first = self.cli('paper', '--title', 'P', '--path', a, '--id', 'paper-a')
        legacy = json.loads(first['metadata_json'])
        legacy.pop('source_paths')
        self.cli('update', 'paper', 'paper-a', '--data', json.dumps({'metadata': legacy}))
        for _ in range(2):
            second = self.cli('paper', '--title', 'P', '--path', b, '--data', '{"metadata":{"venue":"ISCA"}}')
        data = json.loads(second['metadata_json'])
        self.assertEqual(data['source_paths'], [str(a), str(b)])
        self.assertEqual(data['source_path'], str(b))
        self.assertEqual(data['venue'], 'ISCA')
        self.assertEqual(self.cli('stats')['counts']['papers'], 1)
        run = self.cli('start', '--id', 'r', '--paper-id', 'paper-a', '--title', 'P',
                       '--goal', 'debug', '--bottleneck', 'long obsolete phrase')
        task = Path(run['task']).read_text()
        self.assertIn('xpf show runs r\nxpf show papers paper-a', task)
        self.assertNotIn('query ' + "'long obsolete phrase'", task)
        self.assertIn('report_standard.md', task)
        self.cli('update', 'run', 'r', '--data', '{"bottleneck":"访存等待","provenance":{"seed":1}}')
        miss = subprocess.run([ROOT/'scripts/xpf', '--home', self.home, 'query', 'long obsolete phrase'],
                              text=True, capture_output=True, check=True)
        self.assertFalse(any(json.loads(miss.stdout).values()))
        self.assertIn('show runs', miss.stderr)
        self.assertTrue(self.cli('query', '访存')['runs'])
        for key in ['evidence', 'created_at', 'updated_at']:
            err = self.cli('update', 'run', 'r', '--data', json.dumps({key:{}}), success=False)
            self.assertIn('provenance', err.stderr)
            self.assertIn(key, err.stderr)


    def fixture(self):
        source = self.root / 'legacy'
        (source / 'papers').mkdir(parents=True)
        (source / 'papers/a.pdf').write_bytes(b'%PDF-1.4\nfixture paper\n')
        experiment = source / 'experiments/test'
        experiment.mkdir(parents=True)
        (experiment / 'experiment.json').write_text(json.dumps(dict(title='Paper A', paper='papers/a.pdf', subsystem='cache')))
        (experiment / 'experiment_summary.json').write_text(json.dumps(dict(variants={
            'lite': dict(status='completed', metrics={'delta_spec06': .012}, full_signoff=False, measured_points=12)})))
        (source / 'findings.md').write_text('Negative result: dirty-reuse regresses; preserve age trajectory.\n')
        (source / 'broken-link').symlink_to('missing-target')
        return source

    def test_light_migration_idempotent_and_reference_only(self):
        source = self.fixture()
        raw = source / 'experiments/test/lite/raw'
        raw.mkdir(parents=True)
        with (raw / 'large.csv').open('wb') as stream:
            stream.truncate(4 * 1024 ** 3)
        for i in range(200):
            (raw / f'{i}.log').write_text('raw log must never enter SQLite')
        first = self.cli('migrate', '--root', str(source))
        self.assertEqual(first[0]['errors'], [])
        before = self.cli('stats')
        second = self.cli('migrate', '--root', str(source))
        after = self.cli('stats')
        self.assertEqual(before['counts'], after['counts'])
        self.assertEqual(before['revision'], after['revision'])
        self.assertEqual(second[0]['counts']['changed'], 0)
        self.assertEqual(after['counts']['papers'], 1)
        self.assertEqual(after['counts']['runs'], 2)
        self.assertEqual(after['counts']['iterations'], 1)
        self.assertNotIn('artifacts', after['counts'])
        self.assertFalse((self.home / 'archive').exists())
        self.assertLess(self.store.path.stat().st_size, 1024 ** 2)
        run = next(r for r in self.cli('list', 'runs') if r['title'] == 'Paper A')
        self.assertEqual(run['artifact_path'], str(source / 'experiments/test'))
        self.assertTrue(self.cli('query', 'age trajectory')['runs'])
        self.assertEqual(self.cli('list', 'papers')[0]['title'], 'Paper A')
        self.assertTrue(self.cli('verify', '--full')['passed'])
        self.assertTrue((raw / 'large.csv').exists())

    def test_malformed_summary_is_reported_without_raw_copy(self):
        source = self.fixture()
        summary = source / 'experiments/test/eval_ledger.json'
        summary.write_text('{partial')
        result = self.cli('migrate', '--root', str(source), success=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Structured parse failed', result.stdout)
        self.assertFalse((self.home / 'archive').exists())
        self.assertEqual(self.cli('stats')['counts']['iterations'], 1)
        self.assertEqual(summary.read_text(), '{partial')

    def test_nonfinite_metric_and_oversized_summary_are_explicit_errors(self):
        source = self.fixture()
        (source / 'experiments/test/diagnosis.json').write_text('{"metrics":{"gain":NaN}}')
        with (source / 'experiments/test/analysis.json').open('wb') as stream:
            stream.truncate(9 * 1024 ** 2)
        result = self.cli('migrate', '--root', str(source), success=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Nonfinite', result.stdout)
        self.assertIn('compact summary', result.stdout)
        self.assertTrue(self.cli('verify', '--full')['passed'])

    def test_only_paper_library_is_copied_including_index_and_abstract(self):
        source = self.fixture()
        (source / 'experiments/test/figure.pdf').write_bytes(b'%PDF figure is not a paper')
        (source / 'papers/abstract.md').write_text('paper abstract')
        (source / 'papers/index.bib').write_text('@article{fixture}')
        (source / 'papers/implementation.cc').write_text('excluded code')
        (source / 'papers/external.pdf').symlink_to(source / 'experiments/test/figure.pdf')
        result = self.cli('migrate', '--root', str(source))[0]
        self.assertEqual(result['counts']['paper_assets'], 3)
        self.assertEqual(len(list((self.home / 'papers').iterdir())), 3)
        self.assertEqual(self.cli('stats')['counts']['papers'], 1)
        self.assertTrue(self.cli('verify', '--full')['passed'])

    def test_verify_detects_paper_and_non_pdf_asset_corruption(self):
        source = self.fixture()
        (source / 'papers/abstract.md').write_text('paper abstract')
        result = self.cli('migrate', '--root', str(source))[0]
        asset = next(a for a in result['paper_assets'] if a['source_path'].endswith('.md'))
        Path(asset['local_path']).write_text('corrupted')
        self.assertEqual(self.cli('verify', '--full', success=False).returncode, 1)

    def test_compact_result_drops_embedded_raw_points(self):
        source = self.fixture()
        path = source / 'experiments/test/experiment_summary.json'
        path.write_text(json.dumps(dict(status='completed', metrics={'gain': .01},
                                       points=[{'log': 'raw', 'frames': list(range(100))}] * 300)))
        self.cli('migrate', '--root', str(source))
        row = self.cli('list', 'iterations')[0]
        self.assertNotIn('points', json.loads(row['metrics_json']))
        self.assertLess(len(json.dumps(row)), 4000)

    def test_curated_history_preserves_evolution_and_negative_results(self):
        source = self.root / 'history.json'
        source.write_text(json.dumps(dict(runs=[dict(id='case', title='reviewed', status='completed',
            artifact_path=str(self.root), iterations=[dict(id='v1', variant='first', hypothesis='h', status='rejected',
            metrics={'gain': -.01}), dict(id='v2', parent_id='v1', variant='evolved', hypothesis='fix',
            root_cause='age update', lessons='preserve dirty reuse')])])) )
        self.cli('migrate', '--root', str(source))
        revision = self.cli('stats')['revision']
        self.cli('migrate', '--root', str(source))
        self.assertEqual(revision, self.cli('stats')['revision'])
        self.assertEqual(self.cli('show', 'iterations', 'v2')['parent_id'], 'v1')
        self.assertTrue(self.cli('query', 'dirty reuse')['iterations'])

    def test_updated_metadata_import_is_idempotent(self):
        source = self.fixture()
        self.cli('migrate', '--root', str(source))
        experiment = source / 'experiments/test/experiment.json'
        data = json.loads(experiment.read_text())
        data['goal'] = 'new goal'
        experiment.write_text(json.dumps(data))
        self.cli('migrate', '--root', str(source))
        before = self.cli('stats')
        self.cli('migrate', '--root', str(source))
        after = self.cli('stats')
        self.assertEqual(before['counts'], after['counts'])
        self.assertEqual(before['revision'], after['revision'])
        self.assertTrue(self.cli('verify', '--full')['passed'])

    def test_metadata_only_paper_keeps_sources_across_worktrees(self):
        for name in ('worktree-a', 'worktree-b'):
            experiment = self.root / name / 'experiments/task'
            experiment.mkdir(parents=True)
            (experiment / 'experiment.json').write_text('{"title":"same paper","paper_id":"p"}')
        roots = ['--root', str(self.root / 'worktree-a'), '--root', str(self.root / 'worktree-b')]
        self.cli('migrate', *roots)
        before = self.cli('stats')
        self.cli('migrate', *roots)
        self.assertEqual(before['revision'], self.cli('stats')['revision'])
        paper = self.cli('list', 'papers')[0]
        self.assertEqual(len(json.loads(paper['metadata_json'])['summary_sources']), 2)

    def test_nested_experiments_and_explicit_lineage(self):
        source = self.fixture()
        child = source / 'experiments/test/round2'
        child.mkdir()
        (child / 'experiment.json').write_text('{"title":"nested task","goal":"new question"}')
        (child / 'experiment_summary.json').write_text(json.dumps(dict(variants={
            'v1': dict(run_id='old-v1', status='completed'),
            'v2': dict(parent_id='old-v1', status='completed')})))
        self.cli('migrate', '--root', str(source))
        rows = self.cli('list', 'runs')
        nested = next(r for r in rows if r['title'] == 'nested task')
        parent = next(r for r in rows if r['title'] == 'Paper A')
        self.assertEqual(nested['parent_id'], parent['id'])
        variants = {r['variant']: r for r in self.cli('list', 'iterations', '--run', nested['id'])}
        self.assertEqual(variants['v2']['parent_id'], variants['v1']['id'])
        revision = self.cli('stats')['revision']
        self.cli('migrate', '--root', str(source))
        self.assertEqual(revision, self.cli('stats')['revision'])

    def test_environment_and_explicit_db_override(self):
        override = self.root / 'separate' / 'ledger.sqlite3'
        env = dict(os.environ, XS_PAPER_FLOW_HOME=str(self.root / 'env'), XS_PAPER_FLOW_DB=str(override))
        result = self.cli('init', env=env)
        self.assertEqual(result['database'], str(override))
        # --home in cli() overrides the environment's home, while explicit --db wins too.
        explicit = self.root / 'explicit.sqlite3'
        result = subprocess.run([str(ROOT / 'scripts/xpf'), '--home', str(self.home), '--db', str(explicit), 'init'],
                                env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)['database'], str(explicit))

    @contextmanager
    def http(self):
        process = subprocess.Popen([str(ROOT / 'scripts/xpf'), '--home', str(self.home), 'dashboard', '--port', '0'],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            from select import select
            self.assertTrue(select([process.stdout], [], [], 10)[0], 'server failed to start')
            address = json.loads(process.stdout.readline())['url']
            yield address
        finally:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    def test_dashboard_paging_and_paper_filter_on_readonly_ledger(self):
        with self.store.connect() as conn:
            self.store.put('papers', dict(id='p', title='paper'), conn)
            for n in range(101):
                self.store.put('runs', dict(id=f'R{n:03}', title=str(n), paper_id='p' if n < 2 else None), conn)
        self.home.chmod(0o550)
        try:
            with self.http() as url:
                def fetch(path):
                    with urlopen(url + '/api/' + path, timeout=5) as response:
                        return json.load(response)
                first = fetch('snapshot')
                self.assertEqual((first['run_total'], len(first['runs'])), (101, 100))
                with urlopen(url + '/api/runs', timeout=5) as response:
                    self.assertEqual(response.headers['X-Total-Count'], '101')
                    self.assertEqual(len(json.load(response)), 100)
                with urlopen(url + '/api/runs?status=blocked', timeout=5) as response:
                    self.assertEqual(response.headers['X-Total-Count'], '0')
                    self.assertEqual(json.load(response), [])
                last = fetch('snapshot?offset=100')
                self.assertEqual(last['runs'][0]['id'], 'R000')
                self.assertEqual(fetch('runs?offset=100')[0]['id'], 'R000')
                filtered = fetch('snapshot?limit=1&offset=1&paper=p')
                self.assertEqual((filtered['run_total'], filtered['counts']['runs']), (2, 101))
                self.assertEqual(filtered['runs'][0]['id'], 'R000')
                self.assertEqual(fetch('snapshot?run=R000')['selected_run']['id'], 'R000')
                for key in ('offset=-1', 'limit=1001', 'limit=0'):
                    with self.assertRaises(HTTPError) as error:
                        fetch('snapshot?' + key)
                    self.assertEqual(error.exception.code, 400)
        finally:
            self.home.chmod(0o770)

    def test_real_http_live_create_update_lineage_paper_and_errors(self):
        def fetch(url):
            with urlopen(url, timeout=10) as response:
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                return response.read()
        self.cli('init')
        with self.http() as url:
            page = fetch(url).decode()
            self.assertIn('setInterval(refresh,2000)', page)
            initial = json.loads(fetch(url + '/api/snapshot'))
            self.cli('start', '--id', 'live', '--title', '<script>literal</script>', '--goal', 'visibility')
            created = json.loads(fetch(url + '/api/snapshot'))
            self.assertGreater(created['revision'], initial['revision'])
            self.assertEqual(created['runs'][0]['id'], 'live')
            self.cli('update', 'run', 'live', '--data', '{"status":"promising","root_cause":"live update"}')
            updated = json.loads(fetch(url + '/api/snapshot'))
            self.assertEqual(updated['runs'][0]['status'], 'promising')
            self.assertGreater(updated['revision'], created['revision'])
            with self.assertRaises(HTTPError) as error:
                fetch(url + '/api/runs?limit=-1')
            self.assertEqual(error.exception.code, 400)
            with self.assertRaises(HTTPError) as error:
                fetch(url + '/does-not-exist')
            self.assertEqual(error.exception.code, 404)


if __name__ == '__main__':
    unittest.main()
