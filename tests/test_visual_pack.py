"""Verify evidence arithmetic, offline portability and the visualization CLI."""

from copy import deepcopy
from itertools import combinations
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import visual_pack as visual
from xs_paper_flow.visual_ci import roi_endpoint
from xs_paper_flow.__main__ import main


class VisualPackTests(unittest.TestCase):
    def setUp(self):
        temp_root = Path(os.environ.get('TMPDIR', visual.TEMP_ROOT))
        temp_root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=temp_root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def evidence(self):
        # Synthetic arithmetic fixture; never presented as measured performance.
        names = ('mcf', 'milc', 'bwaves', 'gobmk')
        ratios = {'off': (1, 1, 1, 1), 'v1': (1.2, .8, .94, 1.1), 'v2': (1.02, .85, .95, 1.1)}
        ledgers = {v: dict(points=[dict(id=bm+'/1', status='success', cycles=1000*r, instructions=1000)
                                  for bm, r in zip(names, values)]) for v, values in ratios.items()}
        diagnoses = {v: dict(contributions=[dict(id=bm+'/1', benchmark=bm, before_cpi=1., after_cpi=r,
                        spec_log_contribution=-math.log(r)/len(names)) for bm, r in zip(names, ratios[v])]) for v in ('v1', 'v2')}
        transitions = [dict(before=a, after=b, common_scope_points=[bm+'/1' for bm in names],
            metrics=dict(delta_spec06=math.expm1(math.fsum(math.log(x/y) for x,y in zip(ratios[a],ratios[b]))/len(names))))
            for a,b in combinations(ledgers, 2)]
        return dict(transitions=transitions), diagnoses, ledgers

    def test_positive_negative_contributions_reproduce_all_three_transitions(self):
        summary, diagnoses, ledgers = self.evidence()
        data = visual.model(summary, diagnoses, ledgers)
        self.assertEqual(len(data['benchmarks']), 4)
        mcf = next(r for r in data['benchmarks'] if r['benchmark']=='mcf')
        self.assertAlmostEqual(mcf['off-v1']['speedup'], 1/1.2-1)
        self.assertAlmostEqual(mcf['v1-v2']['speedup'], 1.2/1.02-1)
        self.assertTrue(any(r['off-v1']['log'] > 0 for r in data['benchmarks']))
        self.assertTrue(any(r['off-v1']['log'] < 0 for r in data['benchmarks']))

    def test_changed_summary_or_raw_cpi_is_rejected(self):
        for change in ('summary', 'raw'):
            summary, diagnoses, ledgers = self.evidence()
            if change == 'summary':
                summary['transitions'][0]['metrics']['delta_spec06'] += .01
            else:
                ledgers['v1']['points'][0]['cycles'] += 50
            with self.assertRaises(ValueError):
                visual.model(summary, diagnoses, ledgers)

    def test_different_scope_is_rejected_before_packaging(self):
        summary, diagnoses, ledgers = self.evidence()
        summary['transitions'][1]['common_scope_points'].pop()
        with self.assertRaisesRegex(ValueError, 'scope'):
            visual.model(summary, diagnoses, ledgers)

    def test_pack_separates_recorded_scopes_without_changing_evidence(self):
        summary, diagnoses, ledgers = self.evidence()
        # Synthetic mixed-funnel fixture: v1 measures one point per BM;
        # v2 measures two. Every chart still has all four fixture BMs.
        for v in ('off', 'v2'):
            copies = [dict(p, id=p['id'].replace('/1', '/2')) for p in ledgers[v]['points']]
            ledgers[v]['points'] += copies
        second = [dict(r, id=r['id'].replace('/1', '/2'),
                       spec_log_contribution=r['spec_log_contribution']/2)
                  for r in diagnoses['v2']['contributions']]
        for row in diagnoses['v2']['contributions']:
            row['spec_log_contribution'] /= 2
        diagnoses['v2']['contributions'] += second
        for transition in summary['transitions']:
            if transition['before'] == 'off' and transition['after'] == 'v2':
                transition['common_scope_points'] = [p['id'] for p in ledgers['v2']['points']]
        summary.update(paper_id='synthetic-scope-fixture', benchmark_count=4,
                       baseline_variant='off', full_signoff=False)
        experiment = self.root/'experiment'
        experiment.mkdir()
        (experiment/'experiment.json').write_text(json.dumps(dict(
            variants={v:{} for v in ledgers}, use_xs_perf=False)))
        (experiment/'experiment_summary.json').write_text(json.dumps(summary))
        for v, ledger in ledgers.items():
            folder = experiment/v
            folder.mkdir()
            ledger['population'] = [p['id'] for p in ledgers['off']['points']]
            (folder/'eval_ledger.json').write_text(json.dumps(ledger))
            (folder/'audit_verdict.json').write_text(json.dumps(dict(passed=True, full_signoff=False)))
            if v != 'off':
                (folder/'diagnostics').mkdir()
                (folder/'diagnostics/diagnosis.json').write_text(json.dumps(diagnoses[v]))
        original = {p:p.read_bytes() for p in experiment.rglob('*') if p.is_file()}
        result = visual.build_pack(experiment, self.root/'pack', focus_points=[])
        self.assertTrue(result['offline_audit']['passed'])
        self.assertEqual({g['points']:g['variants'] for g in result['scope_groups']},
                         {4:['off','v1'], 8:['off','v2']})
        self.assertEqual(original, {p:p.read_bytes() for p in original})
        # Splitting valid scopes must not relax the original within-group guard.
        summary['transitions'][1]['common_scope_points'].pop()
        (experiment/'experiment_summary.json').write_text(json.dumps(summary))
        with self.assertRaisesRegex(ValueError, 'scope'):
            visual.build_pack(experiment, self.root/'invalid-pack', focus_points=[])

    def test_offline_check_accepts_inline_svg_and_local_nested_resources(self):
        (self.root/'img').mkdir()
        (self.root/'img/chart.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"><defs><path id="p"/></defs><use href="#p"/></svg>')
        (self.root/'index.html').write_text('<meta charset="utf-8"><a href="#图">中文</a><img src="img/chart.svg"><img src="data:image/svg+xml;base64,PHN2Zy8+">', encoding='utf-8')
        audit = visual.check_offline(self.root)
        self.assertTrue(audit['passed'])
        self.assertEqual(audit['external_resources'], 0)

    def test_offline_check_rejects_external_missing_and_outside_resources(self):
        for resource in ('https://cdn.example/chart.js', '//cdn.example/style.css', '/absolute/chart.svg', '../outside.svg', 'missing.svg', 'C:\\images\\chart.svg'):
            (self.root/'index.html').write_text('<img src="'+resource+'">')
            with self.subTest(resource=resource), self.assertRaises(ValueError):
                visual.check_offline(self.root)

    def test_offline_check_rejects_css_and_svg_dependencies(self):
        for text in ('<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example/image.png"/></svg>',
                     '<svg xmlns="http://www.w3.org/2000/svg"><style>@import "font.css";</style></svg>',
                     '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(https://example/a.svg)"/></svg>'):
            (self.root/'chart.svg').write_text(text)
            with self.assertRaises(ValueError):
                visual.check_offline(self.root)

    def test_history_slot_hidden_when_absent_and_escaped_when_present(self):
        data = visual.model(*self.evidence())
        plain = visual.overview(data, [], None)
        self.assertNotIn('id="history"', plain)
        supplied = visual.overview(data, [], {'note': '<script>alert(1)</script>', 'value': None})
        self.assertIn('id="history"', supplied)
        self.assertIn('&lt;script&gt;', supplied)
        self.assertNotIn('<script>alert(1)', supplied)

    def test_history_schema_renders_cohorts_guardrails_and_ideal_space(self):
        cohort = dict(platform='GEM5', config='kmhv3', count=63, descriptive_percentile=9.5238,
                      comparability_status='archive_conditions_unknown', closest=[dict(
                          title='stream <script>unsafe</script>', date='2026-08-10', delta_spec06_pct=-.758,
                          commits=[dict(sha='hidden-detail')])])
        history = dict(schema_version='xs-history-context/v1', subsystem='l2_cache_prefetch',
            variants=[dict(variant='v1', measured_points=29, delta_spec06_pct=-.708184,
                historical_cohorts=[cohort, dict(platform='RTL', config='DefaultConfig', count=5,
                    descriptive_percentile=0., comparability_status='historical_provisional', closest=[])]),
                dict(variant='v2', measured_points=29, delta_spec06_pct=-.403057, historical_cohorts=[])],
            historical_prior=dict(sentinels=[dict(subsystem='l2_cache_prefetch', name='mcf', platform='GEM5',
                config='kmhv3', group_key='abc123456789', transitions=20, significant_count=4, negative_count=3,
                mean_abs_pct=.815, worst_pct=-4.5627), dict(subsystem='frontend', name='unrelated-sentinel')],
                ideal_headroom=[dict(benchmark='bwaves', base_score=40.012, ideal_score=48.760, gap_pct=21.86344,
                    date='2026-11-19', dataset='GEM5 Weekly')]))
        rendered = visual.history_section(history)
        for text in ('29 点子集描述位置，非等价全量排名', '当前论文 v1', '当前论文 v2', 'GEM5', 'RTL',
                     '<td>63</td>', '<td>5</td>', '9.5%', '0.0%', '−0.708%', '−0.403%',
                     '档案条件未核实', '暂定历史证据', 'stream &lt;script&gt;', '-0.76%',
                     'mcf', 'abc12345', '-4.56%', '21.86%', 'idealkmhv3 / kmhv3',
                     'evidence/history_context.json'):
            self.assertIn(text, rendered)
        for text in ('952.4%', '2186.34%', 'hidden-detail', 'unrelated-sentinel', '<script>', '<pre>'):
            self.assertNotIn(text, rendered)

    def test_large_unknown_history_has_bounded_top_level_summary(self):
        history = dict(schema_version='future/v2', note='中文' * 500000,
                       nested=dict(secret='nested-payload'), records=['large-record'] * 10000, value=None)
        rendered = visual.history_section(history)
        self.assertLess(len(rendered.encode('utf-8')), 4000)
        self.assertIn('列表（10000 项）', rendered)
        self.assertIn('对象（1 个键）', rendered)
        self.assertIn('N/A', rendered)
        self.assertIn('evidence/history_context.json', rendered)
        self.assertNotIn('nested-payload', rendered)
        self.assertNotIn('large-record', rendered)
        self.assertNotIn('<pre>', rendered)
        many_keys = visual.history_section({str(i): 'v' for i in range(10000)})
        self.assertEqual(many_keys.count('<tr>'), 13)
        self.assertIn('列表（10000 项）', visual.history_section(['x'] * 10000))

    def test_cli_dispatch_keeps_report_output_separate_from_json_output(self):
        with patch.object(visual, 'build_pack', return_value=dict(status='complete')) as build, patch('builtins.print'):
            result = main(['report-pack', '--experiment-dir', str(self.root/'experiment'),
                           '--output-dir', str(self.root/'pack'), '--history-context', str(self.root/'history.json')])
        self.assertEqual(result, 0)
        build.assert_called_once_with(self.root/'experiment', self.root/'pack', self.root/'history.json')

    def test_ci_adapter_preserves_raw_data_and_records_ledger_completion(self):
        raw = self.root/'raw'
        raw.mkdir()
        for name in ('stats.txt', 'config.ini', 'system.cpu.tea.csv', 'system.cpu.dip.csv', 'run.log'):
            (raw/name).write_text('real fixture bytes\n')
        point = dict(id='mcf/1', status='success', returncode=0)
        for k, name in (('stats','stats.txt'), ('ini','config.ini'), ('log','run.log')):
            point[k] = str(raw/name)
            point[k+'_sha256'] = visual.sha256(raw/name)
        ledger = dict(points=[point], variant='off', run_id='fixture', parameter_args=[], identity=dict(git_sha='a'*40, ref='fixture-ref'))
        diagnosis = dict(contributions=[dict(id='mcf/1', full_profile_weight=.4)])
        original = {f.name:f.read_bytes() for f in raw.iterdir()}
        sources = visual.ci_archive(ledger, ['mcf/1'], diagnosis, {'mcf':dict(insts=1234567)}, self.root/'archive')
        self.assertEqual(original, {f.name:f.read_bytes() for f in raw.iterdir()})
        self.assertEqual(sources[0]['returncode'], 0)
        self.assertTrue((self.root/'archive/spec_all/mcf_1/m5out').is_symlink())
        self.assertIn('exit_status: 0', (self.root/'archive/spec_all/mcf_1/log.txt').read_text())
        failed = deepcopy(ledger)
        failed['points'][0]['returncode'] = 1
        with self.assertRaisesRegex(ValueError, 'unsuccessful'):
            visual.ci_archive(failed, ['mcf/1'], diagnosis, {}, self.root/'failed')

    def test_native_group_retirement_uses_completed_cumulative_endpoint(self):
        (self.root/'config.ini').write_text('[system.cpu]\nenableTea=true\nenableDip=true\nwarmupInstCount=20000000\nmax_insts_any_thread=40000000\n')
        def stats(warmup, roi):
            return ''.join(f'---------- Begin Simulation Statistics ----------\nsystem.cpu.committedInsts {n}\nsystem.cpu.numCycles 100\n---------- End Simulation Statistics ----------\n' for n in (warmup, roi))
        (self.root/'stats.txt').write_text(stats(20000024, 19999979))
        self.assertEqual(roi_endpoint(self.root)['roi_retired'], 19999979)
        (self.root/'stats.txt').write_text(stats(20000000, 19999979))
        with self.assertRaisesRegex(ValueError, 'endpoint'):
            roi_endpoint(self.root)

    def test_ci_adapter_preserves_partial_input_weights(self):
        # Input A covers 25% of 200 instructions; B covers 75% of 100.
        # The CI consumer normalizes points within each input before merging.
        raw = self.root/'raw'
        raw.mkdir()
        for name in ('stats.txt', 'config.ini', 'system.cpu.tea.csv', 'system.cpu.dip.csv', 'run.log'):
            (raw/name).write_text('synthetic weighting fixture\n')
        points = []
        for name in ('bm_a/1', 'bm_b/1'):
            point = dict(id=name, status='success', returncode=0)
            for key, file in (('stats', 'stats.txt'), ('ini', 'config.ini'), ('log', 'run.log')):
                point[key] = str(raw/file)
                point[key+'_sha256'] = visual.sha256(raw/file)
            points.append(point)
        ledger = dict(points=points, variant='off', run_id='fixture', parameter_args=[],
                      identity=dict(git_sha='a'*40, ref='fixture-ref'))
        diagnosis = dict(contributions=[dict(id='bm_a/1', full_profile_weight=1/6),
                                        dict(id='bm_b/1', full_profile_weight=1/4)])
        visual.ci_archive(ledger, [p['id'] for p in points], diagnosis,
                          {'bm_a': dict(insts='200'), 'bm_b': dict(insts='100')}, self.root/'archive')
        profile = json.loads((self.root/'archive/cluster.json').read_text())
        total = sum(p['insts'] for p in profile.values())
        ratio = sum(profile[wl]['insts']/total * cpi
                    for wl, cpi in (('bm_a', 2), ('bm_b', .5)))
        self.assertAlmostEqual(ratio, 1.1)


if __name__ == '__main__':
    unittest.main()
