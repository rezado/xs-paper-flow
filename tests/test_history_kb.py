"""Offline tests of comparison boundaries, history arithmetic, and read-only IO."""

from contextlib import closing, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import history_kb as h, history_sources as sources
from xs_paper_flow.__main__ import main

TEMP = Path(os.environ.get('TMPDIR', Path.home() / '.tmp/xs-paper-flow-tests'))


def commit(sha, parent, day, title='perf(l2): tune prefetch'):
    return dict(commit_sha=sha, parents_json=json.dumps([parent] if parent else []),
                commit_time=f'2026-10-{day:02}T00:00:00+00:00', subject=title,
                paths=['src/mem/cache/prefetch/stride.cc'])


def aggregate(name, value, level='benchmark', metric='score', coverage=1.0):
    return dict(object_id=name, value=value, level=level, metric_id=metric,
                formula_version='fixture/v1', coverage_weight=coverage, status='valid',
                valid_member_count=None, total_member_count=None)


def run(rid, sha, values=None, config='kmhv3', profile='same-profile'):
    values = values or {}
    metrics = [aggregate(b, values.get(b, 1.)) for b in h.BENCHMARKS]
    normalized = [h._metric(a) for a in metrics]
    h._summaries(normalized, 'fixture/v1')
    metrics += [aggregate(m['name'], m['value'], 'suite', 'score_per_ghz', None)
                for m in normalized if m['level'] == 'suite']
    metrics += [aggregate('mcf_input', values.get('mcf', 1.), 'workload', 'equivalent_ipc')]
    return dict(run_id=rid, commit_sha=sha, config=config, comparison_key=config + profile,
                slice_set_id=profile, score_formula_version='fixture/v1', snapshot_at='2026-11-01',
                source_uri='fixture:' + rid, status='published',
                experiment_json=json.dumps(dict(warmup=20, max_instr=40, score_coverage='1.0c')),
                aggregates=metrics)


def snapshot():
    cs = [commit('a', None, 1), commit('b', 'a', 2), commit('c', 'b', 3)]
    db = dict(path='/fixture/gem5.sqlite', snapshot_at='2026-12-02', commits=cs, slice_sets=[],
              features=[], code_changes=[], run_transitions=[], schema={},
              runs=[run('a', 'a'), run('b', 'b', {'mcf': .8, 'gobmk': 1.2}),
                    run('c', 'c', {'mcf': 1.2, 'gobmk': 1.2})])
    paper = dict(path='/fixture/paper.sqlite', snapshot_at='2026-12-02', commits=[], runs=[],
                 slice_sets=[], features=[], code_changes=[], run_transitions=[], schema={})
    return dict(production=dict(git={}, databases=[db], inventory=[], exports=[]),
                archives=[], paper=paper, gem5_git={m['commit_sha']: m for m in cs})


class HistoryKBTests(unittest.TestCase):
    def setUp(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'history.sqlite'

    def build(self, data=None):
        h.materialize(self.path, data or snapshot(), '2026-12-02')
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        self.addCleanup(c.close)
        return c

    def test_all_benchmarks_geomean_and_speedup_direction(self):
        metrics = [h._metric(aggregate(b, 2.)) for b in h.BENCHMARKS]
        h._summaries(metrics, 'geomean/v1')
        self.assertEqual(len(metrics), 32)
        self.assertTrue(all(abs(m['value'] - 2) < 1e-12 for m in metrics))
        self.assertAlmostEqual(h.gain(2., 1., 'weighted_cpi'), 100.)
        self.assertAlmostEqual(h.gain(2., 1.), -50.)
        missing = metrics[:28]
        h._summaries(missing, 'x')
        self.assertEqual(len(missing), 28)
        self.assertIsNone(h.gain(0, 2))
        self.assertIsNone(h.gain(1, float('nan')))

    def test_coverage_and_formula_changes_do_not_become_gains(self):
        a = h._metric(aggregate('mcf', 1))
        b = h._metric(aggregate('mcf', 2, coverage=.5))
        self.assertEqual(h.paired_metrics([a], [b]), [])
        b['coverage_weight'] = 1
        b['formula'] = 'different'
        self.assertEqual(h.paired_metrics([a], [b]), [])
        b['formula'] = a['formula']
        b['status'] = 'partial'
        self.assertEqual(h.paired_metrics([a], [b]), [])

    def test_materialized_transition_and_sensitivity_have_real_denominators(self):
        c = self.build()
        ts = h.rows(c, 'SELECT * FROM feature_transitions ORDER BY date')
        self.assertEqual(len(ts), 2)
        self.assertEqual(ts[0]['scope_kind'], 'single_commit')
        changes = h.rows(c, "SELECT * FROM transition_workloads WHERE name='mcf' ORDER BY delta_pct")
        self.assertAlmostEqual(changes[0]['delta_pct'], -20.)
        self.assertAlmostEqual(changes[-1]['delta_pct'], 50.)
        r = c.execute("SELECT * FROM workload_sensitivity WHERE name='mcf' AND subsystem='l2_cache_prefetch'").fetchone()
        self.assertEqual((r['transitions'], r['significant_count'], r['positive_count'], r['negative_count']), (2, 2, 1, 1))
        self.assertAlmostEqual(r['mean_abs_pct'], 35.)
        self.assertEqual(r['reliability'], 'low_sample')

    def test_distinct_profiles_are_not_connected_and_repeats_not_double_counted(self):
        data = snapshot()
        data['production']['databases'][0]['runs'] += [run('repeat-b', 'b', {'mcf': .8, 'gobmk': 1.2}),
                                                      run('other', 'c', profile='another-profile')]
        c = self.build(data)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM history_runs').fetchone()[0], 5)
        self.assertEqual(c.execute('SELECT COUNT(*) FROM feature_transitions').fetchone()[0], 2)

    def test_changed_benchmark_coverage_invalidates_suite_delta(self):
        data = snapshot()
        target = data['production']['databases'][0]['runs'][1]
        target['aggregates'][0]['coverage_weight'] = .5
        c = self.build(data)
        t = c.execute("SELECT * FROM feature_transitions WHERE target_run_id='b'").fetchone()
        self.assertIsNone(t['delta_spec06_pct'])
        self.assertTrue(t['subset_only'])

    def test_dag_range_retains_every_constituent_and_unknown_ancestry(self):
        cs = {m['commit_sha']: m for m in [commit('a', None, 1), commit('b', 'a', 2), commit('c', 'b', 3)]}
        relation, changes = h.revision_range('a', 'c', cs)
        self.assertEqual(relation, 'ancestor_range')
        self.assertEqual({r['commit_sha'] for r in changes}, {'b', 'c'})
        self.assertEqual(h.revision_range('unknown', 'c', cs)[0], 'adjacent_diagnostic')
        self.assertEqual(h.revision_range('b', 'b', cs), ('same_commit', []))

    def test_ideal_gap_requires_matching_commit_profile_and_runtime(self):
        data = snapshot()
        rs = data['production']['databases'][0]['runs']
        rs.append(run('ideal-c', 'c', {'mcf': 2.4}, config='idealkmhv3'))
        rs.append(run('ideal-wrong-profile', 'b', config='idealkmhv3', profile='other'))
        c = self.build(data)
        gaps = h.latest_gaps(c)
        self.assertEqual(len(gaps), 29)
        mcf = next(r for r in gaps if r['benchmark'] == 'mcf')
        self.assertAlmostEqual(mcf['gap_pct'], 100.)
        self.assertEqual(mcf['base_run_id'], 'c')

    def test_targets_floor_canonical_names_and_unknown_workload(self):
        c = self.build()
        result = h.targets(c, 'l2_cache_prefetch', 29)
        self.assertEqual({r['benchmark'] for r in result['targets']}, set(h.BENCHMARKS))
        mcf = next(r for r in result['targets'] if r['benchmark'] == 'mcf')
        self.assertTrue(mcf['historical_regression_sentinel'])
        self.assertTrue(mcf['historical_high_sensitivity'])
        with self.assertRaisesRegex(ValueError, '29'):
            h.targets(c, 'bpu', 28)
        self.assertEqual(h.canonical('454.Calculix'), 'calculix')
        self.assertEqual(h.canonical('459.GemsFDTD'), 'GemsFDTD')
        self.assertEqual(h._metric(aggregate('505.mcf_r', 1))['benchmark'], 'mcf_r')
        self.assertEqual(h.workload(c, 'nonexistent')['points'], [])

    def test_cli_routing_json_and_chinese_terminal_are_offline(self):
        self.build()
        for command in (['prior', '--subsystem', 'l2_cache_prefetch'], ['workload', '--name', 'mcf'],
                        ['targets', '--subsystem', 'bpu']):
            out = io.StringIO()
            with redirect_stdout(out), patch.object(sources, 'collect', side_effect=AssertionError('query must be offline')):
                self.assertEqual(main(['history', *command, '--db', str(self.path), '--json']), 0)
            self.assertIsInstance(json.loads(out.getvalue()), dict)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(h.main(['targets', '--subsystem', 'bpu', '--db', str(self.path)]), 0)
        self.assertIn('29-BM 全覆盖', out.getvalue())

    def test_source_projection_never_reads_counter_tables_or_writes_source(self):
        source = self.root / 'source.sqlite'
        with closing(sqlite3.connect(source)) as c:
            c.executescript('CREATE TABLE commits(commit_sha TEXT); CREATE TABLE slice_sets(slice_set_id TEXT);'
                'CREATE TABLE runs(run_id TEXT PRIMARY KEY); CREATE TABLE aggregate_results(run_id TEXT,metric_id TEXT,'
                'PRIMARY KEY(run_id,metric_id)); CREATE TABLE counter_values(huge BLOB); CREATE TABLE raw_counter_dumps(huge BLOB);'
                "INSERT INTO runs VALUES ('fixture-run'); INSERT INTO aggregate_results VALUES ('fixture-run','score');")
            c.commit()
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        connect = sqlite3.connect
        calls, queries = [], []
        def guarded(*args, **kwargs):
            calls.append(args[0])
            c = connect(*args, **kwargs)
            c.set_trace_callback(queries.append)
            def authorize(action, table, *_):
                if action == sqlite3.SQLITE_READ and table in ('counter_values', 'raw_counter_dumps'):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            c.set_authorizer(authorize)
            return c
        with patch.object(sources.sqlite3, 'connect', side_effect=guarded):
            result = sources.read_db(source, 'RTL', production=True)
        self.assertIn('?mode=ro&immutable=1', calls[0])
        self.assertIn('PRAGMA busy_timeout=5000', queries)
        self.assertEqual(result['runs'][0]['run_id'], 'fixture-run')
        self.assertTrue(any("WHERE run_id='fixture-run'" in q for q in queries))
        self.assertEqual(before, hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertFalse(source.with_name(source.name + '-journal').exists())

    def test_changing_source_rejects_immutable_projection(self):
        source = self.root / 'source.sqlite'
        with closing(sqlite3.connect(source)) as c:
            c.executescript('CREATE TABLE runs(run_id TEXT); CREATE TABLE aggregate_results(run_id TEXT,metric_id TEXT);')
        with patch.object(sources, 'fingerprint', side_effect=[[1], [2]]):
            with self.assertRaisesRegex(RuntimeError, 'changed'):
                sources.read_db(source, 'RTL', production=True)

    def test_incremental_projection_reuses_cache_without_sql_or_git(self):
        root = self.root / 'production'
        root.mkdir()
        for name in ('performance.sqlite', 'gem5.sqlite'):
            (root / name).write_text('stat only')
        for name in ('mainline-history', 'gem5-history', 'gem5-weekly'):
            (root / name).mkdir()
        digest = hashlib.sha256(json.dumps(sources.fingerprint([root/'performance.sqlite', root/'gem5.sqlite'])).encode()).hexdigest()
        with patch.object(sources, 'read_db', side_effect=AssertionError('cached SQL')), patch.object(sources, 'git_metadata', side_effect=AssertionError('cached Git')):
            self.assertTrue(sources.production(root, digest)['unchanged'])

    def test_offline_build_uses_stable_projection_without_ssh(self):
        cache = self.root / 'production_projection.json'
        cache.write_text(json.dumps(dict(fingerprint='stable', snapshot_at='2026-12-02')))
        before = cache.read_bytes()
        summary = self.root / 'summary.json'
        summary.write_text('{}')
        config = dict(production_root='/production', production_host='fixture-worker', dashboard_data='/dashboard',
                      paper_db='/paper.sqlite', gem5_repo='/gem5', experiment_summary=str(summary))
        with (patch.object(sources.subprocess, 'run', side_effect=AssertionError('offline SSH')),
                patch.object(sources, 'archives', return_value=[]), patch.object(sources, 'read_db', return_value={}),
                patch.object(sources, 'git_metadata', return_value={})):
            result = sources.collect(config, self.root, offline=True)
        self.assertEqual(result['production']['fingerprint'], 'stable')
        self.assertEqual(cache.read_bytes(), before)

    def test_six_month_window_uses_calendar_months(self):
        self.assertEqual(h.window('2026-12-02'), ('2026-06-02', '2026-12-02'))
        self.assertEqual(h.window('2026-08-31'), ('2026-02-28', '2026-08-31'))

    def test_archive_list_notes_split_checkpoint_eras_and_preserve_partial_runs(self):
        root = self.root / 'archives'
        for relative in ('nightly/gem5/xs-dev', 'weekly/gem5/xs-dev', 'weekly/xs/kunminghu-v3'):
            p = root / relative
            p.mkdir(parents=True)
            (p / 'metadata.json').write_text('{}')
        p = root / 'nightly/gem5/xs-dev'
        meta = {str(i): dict(hash=sha, date=1790812800+i*86400, title='perf(l2): fixture')
                for i, sha in enumerate(('a', 'b', 'c'), 1)}
        (p / 'metadata.json').write_text(json.dumps(meta))
        group = p / 'default/spec06/gcc'
        group.mkdir(parents=True)
        (group / 'list.json').write_text(json.dumps(dict(runs=['3', '2', '1'], notes={
            '2': 'Switched to new gcc16 checkpoints. Do not compare with previous runs.',
            '3': '1 out of 1094 checkpoints failed, score may be inaccurate'})))
        for sha in ('a', 'b', 'c'):
            (group / (sha + '.json')).write_text(json.dumps({b: dict(score=1) for b in h.BENCHMARKS}))
        archives = sources.archives(root)
        self.assertEqual(len(archives[0]['records']), 3)  # list.json is metadata, never a run
        self.assertEqual([r['stream']['era'] for r in archives[0]['records']], [0, 1, 1])
        data = snapshot()
        data['production']['databases'][0]['runs'] = []
        data['archives'] = archives
        c = self.build(data)
        ts = h.rows(c, 'SELECT * FROM feature_transitions')
        self.assertEqual(len(ts), 1)
        self.assertTrue(ts[0]['subset_only'])
        self.assertEqual((ts[0]['base_commit'], ts[0]['target_commit']), ('b', 'c'))

    def test_experiment_rank_keeps_subset_scope_and_percentage_units(self):
        c = self.build()
        summary = dict(paper_id='fixture-hawkeye', full_signoff=False, transitions=[], variants=dict(
            off=dict(metrics=dict(delta_spec06=None)),
            v1=dict(measured_points=29, full_signoff=False,
                metrics=dict(delta_spec06=-.01, delta_specint=-.02, delta_specfp=.005),
                tiers=[dict(benchmark_ratios={'mcf': 1.25}, decision=dict(action='stop'))])))
        result = h.rank_experiment(c, summary, 'l2_cache_prefetch')
        self.assertTrue(result['subset_only'])
        self.assertFalse(result['full_signoff'])
        variant = result['variants'][0]
        self.assertEqual(variant['delta_spec06_pct'], -1.)
        self.assertAlmostEqual(variant['benchmark_deltas_pct']['mcf'], -20.)
        self.assertTrue(all(not r['directly_comparable'] for r in variant['historical_cohorts']))
        path = self.root / 'context.json'
        summary_path = self.root / 'summary.json'
        summary_path.write_text(json.dumps(summary))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(h.main(['rank-experiment', '--summary', str(summary_path), '--subsystem',
                'l2_cache_prefetch', '--db', str(self.path), '--output', str(path), '--json']), 0)
        self.assertEqual(json.loads(path.read_text())['scope_kind'], 'common_measured_subset')

    def test_history_report_is_independent_and_optional_experiment_is_generic(self):
        c = self.build()
        build = dict(database=str(self.path), bytes=self.path.stat().st_size,
                     since='2026-06-02', as_of='2026-12-02')
        standalone = self.root / 'standalone'
        h.export_report(c, standalone, {}, build)
        self.assertTrue((standalone / 'history_kb_report.md').is_file())
        self.assertFalse((standalone / 'history_context.json').exists())
        summary = self.root / 'summary.json'
        summary.write_text(json.dumps(dict(paper_id='branch-queue', subsystem='bpu', full_signoff=False,
            transitions=[], variants=dict(v1=dict(measured_points=29, full_signoff=False,
                metrics=dict(delta_spec06=-.01, delta_specint=-.02, delta_specfp=.005))))))
        report = self.root / 'with-experiment'
        h.export_report(c, report, dict(experiment_summary=str(summary)), build)
        context = json.loads((report / 'history_context.json').read_text())
        self.assertEqual(context['subsystem'], 'bpu')
        self.assertEqual(context['paper_id'], 'branch-queue')
        text = (report / 'history_kb_report.md').read_text()
        self.assertIn('当前实验在历史坐标系中的位置', text)
        self.assertNotIn('Hawkeye', text)

    def test_dataset_migration_is_kept_but_excluded_from_feature_prior(self):
        data = snapshot()
        cs = data['gem5_git']
        cs['b']['subject'] = 'tests: Use GCC 16 new checkpoints'
        data['production']['databases'][0]['commits'][1]['subject'] = cs['b']['subject']
        # A source JSON stream has scores but cannot certify its checkpoint era.
        archive = dict(path='/fixture/weekly/gem5/xs-dev', snapshot_at='2026-12-02', fingerprint=[],
                       metadata_entries=2, metadata_commits=2, platform='GEM5', records=[])
        for sha, day, title, value in [('a', 1, 'base', 1), ('b', 2, cs['b']['subject'], 2)]:
            archive['records'].append(dict(path='/fixture/'+sha+'.json', group='default/spec06/gcc', commit=sha,
                metadata=dict(date=1790812800 + day*86400, title=title), scores={bm:dict(score=value) for bm in h.BENCHMARKS}))
        data['archives'] = [archive]
        c = self.build(data)
        migration = c.execute("SELECT * FROM feature_transitions WHERE comparability_status='dataset_change'").fetchone()
        self.assertIsNotNone(migration)
        self.assertNotIn(migration['transition_id'], {r['transition_id'] for r in h.eligible(c, '2026-06-02', '2026-12-02')})


if __name__ == '__main__':
    unittest.main()
