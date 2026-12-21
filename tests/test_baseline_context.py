"""Offline context contracts: measured facts, conservative identity and safe retests."""

from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from test_feature_db import evidence
from xs_paper_flow import baseline_context as b, feature_db as f, feature_web as web, history_kb as h
from xs_paper_flow.__main__ import main

TEMP = Path(os.environ.get('TMPDIR', Path.home()/'.tmp/baseline-context-kb-20261202'))


class BaselineContextTests(unittest.TestCase):
    def setUp(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root/'history.sqlite'
        h.materialize(self.db, evidence(), '2026-12-02')
        self.c = sqlite3.connect(self.db)
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)
        self.engine = b.ContextEngine(self.c)
        self.feature = next(v for v in self.engine.features.values() if v['target_commit'] == 'b')
        self.fid = self.feature['feature_id']
        self.result = f.primary_result(self.feature)
        self.tid = self.result['transition_id']
        self.observation = self.engine.observations[self.tid]

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as stream:
            code = main(['history', *args])
        self.assertEqual(code, 0, stream.getvalue())
        return json.loads(stream.getvalue())

    def test_build_adds_four_tables_and_preserves_v1_schema(self):
        tables = {r[0] for r in self.c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(len(tables), 15)  # original ten domain tables plus kb_meta
        meta = dict(self.c.execute('SELECT * FROM kb_meta'))
        self.assertEqual(meta['schema_version'], 'xs-history/v1')
        self.assertEqual(meta['context_schema_version'], b.CONTEXT_VERSION)
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM feature_interactions').fetchone()[0], 0)
        self.assertFalse(self.c.execute('PRAGMA foreign_key_check').fetchall())

    def test_only_explicit_same_mechanisms_merge(self):
        def feature(fid, platform, title):
            return dict(self.feature, feature_id=fid, platform=platform, title=title)
        features = [feature('rtl', 'RTL', 'feat(mbtb): implement a fully associative vbtb (#6587)'),
                    feature('gem', 'GEM5', 'cpu: Enable private MBTB victim caches by default (#1235)'),
                    feature('timing', 'GEM5', 'cpu: Move MBTB and TAGE prediction to stage 2 (#1165)'),
                    feature('update', 'GEM5', 'cpu: Add MicroTAGE S3 update (#946)'),
                    feature('refresh', 'GEM5', 'cpu-o3: microtage 2 taken meta refresh fix (#1081)'),
                    feature('stream', 'GEM5', 'mem-cache: Align xsstream active-region qualification (#1223)'),
                    feature('depth', 'GEM5', 'mem: align xs-stream depth (#1026)')]
        concepts, mapping = b.concepts_for(features)
        self.assertEqual(mapping['rtl']['concept_id'], mapping['gem']['concept_id'])
        self.assertEqual(mapping['timing']['concept_id'], 'single:timing')
        self.assertNotEqual(mapping['update']['concept_id'], mapping['refresh']['concept_id'])
        self.assertNotEqual(mapping['stream']['concept_id'], mapping['depth']['concept_id'])
        self.assertEqual(len(concepts), 6)
        self.assertEqual(mapping['refresh']['match_confidence'], 1.)

    def test_manual_override_supports_merge_split_and_json_file(self):
        features = [dict(self.feature, feature_id='a'), dict(self.feature, feature_id='b')]
        overrides = {'a': 'manual:merged', 'b': {'concept_id': 'manual:merged', 'notes': '人工核实'}}
        path = self.root/'override.json'; path.write_text(json.dumps(overrides))
        concepts, mapping = b.concepts_for(features, path)
        self.assertEqual(len(concepts), 1)
        self.assertEqual(mapping['b']['match_source'], 'manual_override')
        overrides['b'] = 'single:b'
        self.assertEqual(len(b.concepts_for(features, overrides)[0]), 2)

    def diagnostic(self, delta=0., vector=None, checks=None, **changes):
        t = dict(self.engine.transitions[self.tid], delta_spec06_pct=delta,
                 comparability_status='same_profile_history', subset_only=0, **changes)
        vector = vector if vector is not None else dict.fromkeys(h.BENCHMARKS, 0.)
        return b.diagnose_observation(t, self.fid, 'test', vector,
                                     self.observation['baseline_context'], checks)

    def test_no_title_inference_without_counters(self):
        observation = self.diagnostic()
        self.assertEqual(observation['activation_status'], 'UNKNOWN')
        self.assertEqual(observation['local_effect_status'], 'UNKNOWN')
        self.assertEqual(observation['diagnostic_label'], 'NEUTRAL_UNKNOWN_MECHANISM')

    def test_true_neutral_and_divergent_workloads_are_distinct(self):
        self.assertEqual(self.diagnostic()['global_effect_status'], 'NEUTRAL')
        vector = dict.fromkeys(h.BENCHMARKS, 0.); vector.update(mcf=2., milc=-2.)
        result = self.diagnostic(vector=vector)
        self.assertEqual(result['global_effect_status'], 'INCONCLUSIVE')
        self.assertTrue(result['baseline_context']['bidirectional_workloads'])
        self.assertEqual(result['baseline_context']['divergent_workloads'], dict(mcf=2., milc=-2.))
        vector.update(mcf=1., milc=0.)
        self.assertEqual(self.diagnostic(vector=vector)['global_effect_status'], 'INCONCLUSIVE')

    def test_subset_changed_dataset_missing_aggregate_or_vector_inconclusive(self):
        for changes in [dict(subset_only=1), dict(comparability_status='no_comparable_metrics'),
                        dict(comparability_status='dataset_change'), dict(delta_spec06_pct=None)]:
            t = dict(self.engine.transitions[self.tid], subset_only=0, delta_spec06_pct=0.,
                     comparability_status='same_profile_history'); t.update(changes)
            result = b.diagnose_observation(t, self.fid, 'test', dict.fromkeys(h.BENCHMARKS, 0.),
                                           self.observation['baseline_context'])
            self.assertEqual(result['global_effect_status'], 'INCONCLUSIVE')
        self.assertEqual(self.diagnostic(vector={'mcf': 0.})['global_effect_status'], 'INCONCLUSIVE')

    def test_counter_checks_use_actual_values_and_classify_local_effect(self):
        checks = [dict(metric='activation', direction='nonzero', after=10., before=None),
                  dict(metric='miss', direction='decrease', before=5., after=3.)]
        result = self.diagnostic(checks=checks)
        self.assertEqual(result['activation_status'], 'VERIFIED')
        self.assertEqual(result['diagnostic_label'], 'LOCAL_EFFECT_ONLY')
        checks[1]['after'] = 5.
        self.assertEqual(self.diagnostic(checks=checks)['diagnostic_label'], 'NO_LOCAL_EFFECT')
        checks[0]['after'] = 0.
        self.assertEqual(self.diagnostic(checks=checks)['diagnostic_label'], 'NOT_ACTIVATED')
        checks[0]['after'] = None; checks[0]['matched'] = True
        self.assertEqual(self.diagnostic(checks=checks)['activation_status'], 'UNKNOWN')
        checks[1]['after'] = 7.
        self.assertEqual(self.diagnostic(checks=checks)['local_effect_status'], 'MIXED')

    def test_evidence_json_prediction_checks_are_consumed(self):
        transition = dict(self.engine.transitions[self.tid], evidence_json=json.dumps(dict(prediction_checks=[
            dict(metric='activate', direction='nonzero', after=9.)])))
        result = b.diagnose_observation(transition, self.fid, 'test', self.engine.vectors[self.tid],
                                        self.observation['baseline_context'])
        self.assertEqual(result['activation_status'], 'VERIFIED')

    def test_external_prediction_checks_can_enrich_v1(self):
        for table in ('observation_diagnostics', 'feature_concept_map', 'feature_interactions', 'feature_concepts'):
            self.c.execute('DROP TABLE '+table)
        b.enrich_in_place(self.c, prediction_checks={self.tid: [dict(metric='active', direction='nonzero', after=10.)]})
        self.assertEqual(self.c.execute('SELECT activation_status FROM observation_diagnostics WHERE transition_id=?', (self.tid,)).fetchone()[0], 'VERIFIED')

    def test_explicit_counter_ingestion_refines_existing_history(self):
        b.enrich_in_place(self.c, prediction_checks={self.tid: [dict(metric='active', direction='nonzero', after=10.)]})
        b.enrich_in_place(self.c)
        self.assertEqual(self.c.execute('SELECT activation_status FROM observation_diagnostics WHERE transition_id=?', (self.tid,)).fetchone()[0], 'VERIFIED')

    def test_manual_split_on_v2_keeps_all_active_concepts_assessable(self):
        b.enrich_in_place(self.c, overrides={self.fid: 'manual:split'})
        engine = b.ContextEngine(self.c)
        self.assertEqual(engine.mapping[self.fid]['concept_id'], 'manual:split')
        for cid in engine.concepts:
            self.assertTrue(engine.assess(concept=cid)['implementations'])

    def test_three_statuses_and_immutable_observations(self):
        before = self.c.execute('SELECT * FROM observation_diagnostics WHERE transition_id=?', (self.tid,)).fetchone()
        a = self.engine.assess(feature=self.fid, baseline_run=self.result['base_run_id'])
        z = self.engine.assess(feature=self.fid)
        self.assertEqual(a['assessment']['transfer_status'], 'FRESH')
        for key in ('mechanism_status', 'performance_status'):
            self.assertEqual(a['assessment'][key], z['assessment'][key])
        self.assertEqual(tuple(before), tuple(self.c.execute('SELECT * FROM observation_diagnostics WHERE transition_id=?', (self.tid,)).fetchone()))

    def test_platform_compatibility_is_separate(self):
        target = self.engine.target(self.result['base_run_id'])
        for platform, config, expected in [('GEM5', target['config'], 1.), ('GEM5', 'smt', .7), ('RTL', 'DefaultConfig', .35)]:
            changed = dict(target, platform=platform, config=config)
            result = self.engine.evaluate(self.feature, self.observation, changed)
            self.assertEqual(result['platform_compatibility'], expected)
            if platform == 'RTL':
                self.assertEqual(result['transfer_status'], 'CROSS_PLATFORM_ONLY')

    def test_missing_scores_headroom_and_counters_are_not_zero(self):
        engine = self.engine
        observation = deepcopy(self.observation)
        observation['baseline_context']['benchmark_scores'] = {}
        observation['baseline_context']['ideal_headroom'] = {}
        result = engine.evaluate(self.feature, observation, engine.target())
        self.assertNotIn('benchmark_scores', result['available_dimensions'])
        self.assertNotIn('ideal_headroom', result['available_dimensions'])
        self.assertEqual(result['headroom_changes'], {})
        self.assertEqual(result['benchmark_score_changes'], {})
        self.assertLess(result['context_coverage'], 1.)
        self.assertIn('microarch_counters', result['missing_dimensions'])

    def test_dataset_changes_do_not_create_score_or_headroom_deltas(self):
        target = dict(self.engine.target(), dataset='different-dataset')
        result = self.engine.evaluate(self.feature, self.observation, target)
        self.assertEqual(result['transfer_status'], 'STALE')
        self.assertEqual(result['benchmark_score_changes'], {})
        self.assertEqual(result['headroom_changes'], {})
        self.assertTrue(all(w['headroom_change_pct'] is None for w in result['recommended_experiment']['workloads']))

    def test_headroom_is_at_or_before_baseline_and_dataset_specific(self):
        base = self.engine.run_context(self.result['base_run_id'])
        self.assertIsNotNone(base['headroom_snapshot'])
        self.assertGreaterEqual(base['headroom_snapshot']['date_difference_days'], 0)
        self.engine.runs[self.result['base_run_id']]['dataset'] = 'unpaired'
        result = self.engine.run_context(self.result['base_run_id'])
        self.assertEqual(result['ideal_headroom'], {})
        self.assertEqual(result['headroom_coverage'], 0.)

    def test_distance_does_not_multiply_coverage(self):
        result = self.engine.evaluate(self.feature, self.observation, self.engine.target())
        dims, weights = result['dimension_drift'], result['dimension_weights']
        expected = sum(weights[k]*v for k,v in dims.items())/sum(weights[k] for k in dims)
        self.assertAlmostEqual(result['context_drift'], expected)
        self.assertAlmostEqual(result['context_similarity'], 1-expected)

    def test_sensitive_workloads_include_actual_large_changes(self):
        sensitive = self.engine.sensitive(self.feature, self.observation)
        self.assertIn('milc', sensitive)
        self.assertIn('mcf', sensitive)
        self.assertLess(len(sensitive), 29)

    def test_pruning_guards_unknown_neutral_subset_and_drift(self):
        for result in self.engine.revival(limit=None, include_saturated=True)['candidates']:
            self.assertFalse(result['allow_prune'])
        observation = deepcopy(self.observation)
        observation.update(activation_status='VERIFIED', local_effect_status='NO_LOCAL_EFFECT', diagnostic_label='REGRESSED')
        same = self.engine.target(self.result['base_run_id'])
        observation['baseline_context'].update(divergent_workloads={}, bidirectional_workloads=False)
        self.assertTrue(self.engine.evaluate(self.feature, observation, same)['allow_prune'])
        self.engine.transitions[self.tid]['delta_spec06_pct'] = 0.
        self.assertFalse(self.engine.evaluate(self.feature, observation, same)['allow_prune'])
        self.engine.transitions[self.tid]['delta_spec06_pct'] = -1.
        self.engine.transitions[self.tid]['subset_only'] = 1
        self.assertFalse(self.engine.evaluate(self.feature, observation, same)['allow_prune'])

    def test_regression_with_winner_or_changed_baseline_is_revisited(self):
        same = self.engine.target(self.result['base_run_id'])
        observation = dict(self.observation, activation_status='VERIFIED', local_effect_status='NO_LOCAL_EFFECT')
        result = self.engine.evaluate(self.feature, observation, same)
        self.assertFalse(result['allow_prune'])
        self.assertIn('local_winner', result['revisit_reasons'])
        rows = self.engine.revival(limit=None, include_saturated=True)['revisit_observations']
        row = next(r for r in rows if r['transition_id'] == self.tid)
        self.assertGreater(row['divergent_workloads_pct']['milc'], 0)
        self.assertLess(row['divergent_workloads_pct']['mcf'], 0)
        other = dict(same, run_id='different')
        result = self.engine.evaluate(self.feature, dict(observation, baseline_context=dict(
            observation['baseline_context'], divergent_workloads={})), other)
        self.assertEqual(result['transfer_status'], 'FRESH')
        self.assertFalse(result['allow_prune'])
        self.assertIn('different_baseline', result['revisit_reasons'])

    def test_interaction_formula_and_record_round_trip(self):
        self.assertAlmostEqual(b.compute_log_interaction(100., 110., 120., 150.), math.log(150/110)-math.log(120/100))
        self.assertAlmostEqual(b.compute_log_interaction(100., 110., 120., 132.), 0.)
        for invalid in [0., -1., float('nan'), float('inf')]:
            with self.assertRaises(ValueError):
                b.compute_log_interaction(invalid, 1., 1., 1.)
        ids = list(self.engine.concepts)
        iid = b.record_interaction(self.c, ids[0], ids[1], 'SYNERGY', evidence_status='experimentally_verified',
                                   log_interaction=.1, evidence={'four_cells': [1,2,3,4]})
        row = dict(self.c.execute('SELECT * FROM feature_interactions WHERE interaction_id=?', (iid,)).fetchone())
        self.assertEqual(row['log_interaction'], .1)
        self.assertEqual(json.loads(row['evidence_json'])['four_cells'], [1,2,3,4])

    def test_interaction_bonus_missing_is_not_penalized(self):
        result = self.engine.assess(feature=self.fid)
        self.assertIn('interaction_bonus', result['assessment']['missing_signals'])
        other = next(cid for cid in self.engine.concepts if cid != self.observation['concept_id'])
        b.record_interaction(self.c, self.observation['concept_id'], other, 'UNMASKS', evidence_status='experimentally_verified')
        updated = b.ContextEngine(self.c).assess(feature=self.fid)
        self.assertEqual(updated['assessment']['signal_breakdown']['interaction_bonus']['value'], 1.)
        self.assertGreater(updated['assessment']['revival_score'], result['assessment']['revival_score'])

    def test_dynamic_six_workloads_are_unique_and_have_roles(self):
        target_run = self.engine.target()['run_id']
        for row in self.engine.headrooms[target_run].values():
            row['gap_pct'] = 10.
        result = self.engine.assess(feature=self.fid)
        workloads = result['recommended_experiment']['workloads']
        self.assertEqual(len(workloads), 6)
        self.assertEqual(len({w['workload'] for w in workloads}), 6)
        self.assertEqual(Counter(w['role'] for w in workloads), dict(historical_sensitive=2, headroom_opportunity=2, regression_sentinel=1, exploration=1))
        self.assertTrue(any(w['historical_delta_pct'] is not None and w['historical_delta_pct'] < 0 for w in workloads if w['role'] == 'regression_sentinel'))
        self.assertIn('禁止', result['recommended_experiment']['zero_result_guard'])
        target = deepcopy(result['current_context']); target['ideal_headroom']['perlbench'] = 900.
        changed = self.engine.experiment(self.feature, self.observation, target, self.engine.sensitive(self.feature, self.observation))
        self.assertIn('perlbench', [w['workload'] for w in changed['workloads']])

    def test_saturated_warning_requires_observed_comparable_shrink(self):
        observation = deepcopy(self.observation)
        self.engine.transitions[self.tid]['delta_spec06_pct'] = 2.
        target = self.engine.target(self.result['base_run_id'])
        sensitive = self.engine.sensitive(self.feature, observation)
        observation['baseline_context']['ideal_headroom'] = dict.fromkeys(sensitive, 30.)
        target['ideal_headroom'] = dict.fromkeys(h.BENCHMARKS, 2.)
        result = self.engine.evaluate(self.feature, observation, target)
        self.assertEqual(result['revival_tier'], 'SATURATED_WARNING')
        target['dataset'] = 'changed'
        self.assertNotEqual(self.engine.evaluate(self.feature, observation, target)['revival_tier'], 'SATURATED_WARNING')

    def test_cli_assess_revival_similar_and_baseline(self):
        assessment = self.cli('assess', '--db', str(self.db), '--feature', self.fid, '--baseline-run', self.result['base_run_id'], '--json')
        self.assertEqual(assessment['assessment']['transfer_status'], 'FRESH')
        candidates = self.cli('revival', '--db', str(self.db), '--limit', '2', '--json')
        self.assertEqual(len(candidates['candidates']), 2)
        similar = self.cli('similar', '--db', str(self.db), '--query', 'MBTB victim cache', '--baseline-run', self.result['base_run_id'], '--json')
        self.assertIn('context_assessment', similar['features'][0])
        self.assertIn('match_reasons', similar['features'][0])
        self.assertIn('recommended_workloads', similar['features'][0]['context_assessment'])

    def test_cli_assess_without_filter_returns_all_concepts(self):
        result = self.cli('assess', '--db', str(self.db), '--json')
        self.assertEqual(len(result['assessments']), len(self.engine.concepts))

    def test_http_handler_resources_and_readonly_methods_without_network(self):
        site = self.root/'site'
        web.export_site(self.db, site)
        class Request:
            def __init__(self, request):
                self.request = request
                self.response = io.BytesIO()
            def makefile(self, *args):
                return io.BytesIO(self.request)
            def sendall(self, data):
                self.response.write(data)
        for method, resource, expected in [('GET', '/index.html', 200),
                ('GET', '/data/feature_db_data.json', 200), ('GET', '/report/assets/revival_landscape.svg', 200),
                ('POST', '/index.html', 405), ('PUT', '/index.html', 405),
                ('DELETE', '/index.html', 405), ('PATCH', '/index.html', 405)]:
            request = Request(f'{method} {resource} HTTP/1.0\r\nHost: localhost\r\n\r\n'.encode())
            with patch.object(web.ReadOnlyHandler, 'log_message'):
                web.ReadOnlyHandler(request, ('127.0.0.1', 0), SimpleNamespace(), directory=str(site))
            self.assertIn(f' {expected} '.encode(), request.response.getvalue().split(b'\r\n')[0])

    def test_enrich_copies_readonly_source_and_rejects_same_or_existing_output(self):
        self.c.commit()
        before = (hashlib.sha256(self.db.read_bytes()).hexdigest(), self.db.stat().st_mtime_ns)
        out = self.root/'context.sqlite'
        summary = self.cli('enrich-context', '--src', str(self.db), '--out', str(out))
        self.assertEqual(summary['context_schema_version'], b.CONTEXT_VERSION)
        self.assertEqual(before, (hashlib.sha256(self.db.read_bytes()).hexdigest(), self.db.stat().st_mtime_ns))
        with self.assertRaises(ValueError): b.enrich_database(self.db, self.db)
        with self.assertRaises(ValueError): b.enrich_database(self.db, out)

    def test_v1_compatibility_no_writes_and_web_bundle(self):
        for table in ('observation_diagnostics', 'feature_concept_map', 'feature_interactions', 'feature_concepts'):
            self.c.execute('DROP TABLE '+table)
        self.c.execute("DELETE FROM kb_meta WHERE key='context_schema_version'"); self.c.commit()
        before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        result = self.engine.assess(feature=self.fid)
        self.assertEqual(b.ContextEngine(self.c).assess(feature=self.fid), result)
        site = self.root/'site'; web.export_site(self.db, site)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(), before)
        data = json.loads((site/'data/feature_db_data.json').read_text())
        self.assertIn('context', data)
        self.assertIn('id="revival"', (site/'index.html').read_text())
        self.assertIn('跨 Baseline 演进与迁移评估', (site/'app.js').read_text())
        self.assertIn('休眠复活候选与防误杀策略', (site/'report/feature_db_deep_report.md').read_text())
        ET.parse(site/'report/assets/revival_landscape.svg')

    def test_reenrichment_preserves_observations_and_old_tables(self):
        original = [tuple(r) for r in self.c.execute('SELECT * FROM observation_diagnostics ORDER BY transition_id')]
        catalog = [tuple(r) for r in self.c.execute('SELECT * FROM feature_catalog ORDER BY feature_id')]
        b.enrich_in_place(self.c)
        self.assertEqual(original, [tuple(r) for r in self.c.execute('SELECT * FROM observation_diagnostics ORDER BY transition_id')])
        self.assertEqual(catalog, [tuple(r) for r in self.c.execute('SELECT * FROM feature_catalog ORDER BY feature_id')])


if __name__ == '__main__':
    unittest.main()
