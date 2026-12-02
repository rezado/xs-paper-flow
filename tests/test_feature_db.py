"""Feature identity, matching, ranking and scope, using small offline evidence."""

from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_history_kb import TEMP, snapshot, commit, run
from xs_paper_flow import history_kb as h, feature_db as f


def evidence():
    data = snapshot()
    cs = [commit('a',None,1,'base'),commit('b','a',2,'cpu: Enable MBTB victim caches'),
          commit('c','b',3,'mem: set L2 pfq num as 128'),commit('d','c',4,'mem: align xs-stream depth'),
          commit('e','d',5,'fix deferred sbuffer load order'),commit('g','e',6,'Revert stream changes'),
          commit('i','g',7,'ci: adjust workflow')]
    paths = {'a':['src/cpu/o3/lsq.cc'],'b':['src/cpu/pred/btb/mbtb.cc'],
             'c':['configs/common/PrefetcherConfig.py'],
             'd':['src/mem/cache/prefetch/xs_stream.cc'],
             'e':['src/cpu/o3/lsq.cc','src/mem/cache/mshr.cc'],
             'g':['src/mem/cache/prefetch/xs_stream.cc'],'i':['.github/workflows/ci.yml']}
    for c in cs:
        c['paths']=paths[c['commit_sha']]
    runs = []
    for config in ('kmhv3','idealkmhv3','smt'):
        for sha,values in [('a',{}),('b',{'mcf':.9,'milc':1.2,'gobmk':.9}),
                           ('c',{'mcf':.95,'milc':1.25,'gobmk':.92}),
                           ('d',{'mcf':.8,'milc':1.35,'gobmk':.8}),
                           ('e',{'mcf':1.,'milc':1.35,'gobmk':.8}),('g',{}),('i',{})]:
            runs.append(run(config+sha,sha,values,config))
    data['production']['databases'][0].update(commits=cs,runs=runs)
    data['gem5_git']={c['commit_sha']:c for c in cs}
    return data


class FeatureDBTests(unittest.TestCase):
    def setUp(self):
        TEMP.mkdir(parents=True,exist_ok=True)
        tmp=tempfile.TemporaryDirectory(dir=TEMP)
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/'history.sqlite'
        self.data=evidence()

    def build(self):
        h.materialize(self.path,self.data,'2026-12-02')
        c=sqlite3.connect(self.path)
        c.row_factory=sqlite3.Row
        self.addCleanup(c.close)
        return c

    def test_namespace_classification_and_configuration_title(self):
        self.assertEqual(f.classify(['src/mem/cache/prefetch/xs_stream.cc'],'fetch next stream')[0], 'l2_cache_prefetch')
        self.assertNotIn('frontend',f.classify(['src/mem/cache/prefetch/base.hh'],'prefetch worker')[1])
        self.assertEqual(f.classify(['src/mem/cache/prefetch/base.hh'],'fix frontend integration')[0], 'l2_cache_prefetch')
        for path in ['src/mem/cache/base.cc','src/mem/cache/cache.hh','src/mem/cache/tags/base_set_assoc.hh']:
            self.assertEqual(f.classify([path],'repair cache state')[0],'cache_core')
        for title,subsystem in [('set L3 capacity','l3_cache'),('enable BTB','bpu'),
                                ('enlarge LSQ and sbuffer','lsu'),('enlarge IQ and ROB','issue_scheduler')]:
            self.assertEqual(f.classify(['configs/example/kmhv3.py'],title)[0],subsystem)

    def test_granularity_excludes_infra_revert_dataset_and_mixed_modules(self):
        t=dict(title='fix lsu',commits_json='[]',paths_json='["src/cpu/o3/lsq.cc"]',
               comparability_status='same_profile_history',commit_count=1)
        self.assertEqual(f.granularity(t),'clean_single')
        t['commit_count']=3
        self.assertEqual(f.granularity(t),'clean_small')
        self.assertEqual(f.granularity(t,subsystems=['lsu','bpu','tlb_ptw']),'mixed_interval')
        for title in ['Revert load change','Use new checkpoints','dataset replacement']:
            self.assertEqual(f.granularity({**t,'title':title}),'revert_or_infra')
        self.assertEqual(f.granularity({**t,'paths_json':'["docs/bpu.md"]'}),'revert_or_infra')
        self.assertEqual(f.granularity({**t,'commit_count':8}),'mixed_interval')

    def test_one_feature_per_commit_preserves_configuration_scores_and_vectors(self):
        c=self.build()
        features=f.load(c)
        mbtb=next(v for v in features if v['target_commit']=='b')
        self.assertEqual(len(f.preferred(mbtb)),3)
        self.assertEqual(f.primary_result(mbtb)['config'],'kmhv3')
        self.assertEqual(len(f.primary_result(mbtb)['benchmark_deltas']),29)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM feature_catalog WHERE target_commit='b'").fetchone()[0],1)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM feature_evidence").fetchone()[0],18)

    def test_clean_measurement_is_chosen_ahead_of_weekly_mixed_interval(self):
        db=self.data['production']['databases'][0]
        db['runs'] += [run('weekly-a','a',config='kmhv3',profile='weekly'),
                       run('weekly-e','e',{'mcf':3.},config='kmhv3',profile='weekly')]
        c=self.build()
        feature=next(v for v in f.load(c) if v['target_commit']=='e')
        self.assertEqual(feature['granularity'],'clean_single')
        self.assertEqual(f.primary_result(feature)['base_commit'],'d')
        self.assertTrue(any(r['granularity']=='mixed_interval' for r in feature['results']))

    def test_keyword_synonyms_and_file_results_are_deduplicated_and_explained(self):
        c=self.build()
        r=f.similar(c,query='MBTB victim cache')
        self.assertEqual(r['features'][0]['target_commit'],'b')
        self.assertIn('mbtb',r['features'][0]['match_reasons']['words'])
        chinese=f.similar(c,query='分支预测')
        self.assertEqual(chinese['features'][0]['target_commit'],'b')
        pf=f.similar(c,query='L2 prefetch queue depth stream')
        self.assertEqual({v['target_commit'] for v in pf['features'][:2]},{'c','d'})
        by_file=f.similar(c,files=['src/cpu/o3/lsq.cc'])
        self.assertEqual(by_file['features'][0]['target_commit'],'e')
        self.assertIn('src/cpu/o3/lsq.cc',by_file['features'][0]['match_reasons']['exact_files'])
        self.assertEqual(len({v['target_commit'] for v in r['features']}),len(r['features']))

    def test_file_idf_downweights_frequent_configuration_file(self):
        cs=self.data['gem5_git']
        for sha in ('b','c','d','e'):
            cs[sha]['paths'].append('configs/example/kmhv3.py')
        c=self.build()
        result=f.similar(c,files=['configs/example/kmhv3.py','src/cpu/o3/lsq.cc'])
        feature=next(v for v in result['features'] if v['target_commit']=='e')
        idfs=feature['match_reasons']['file_idf']
        self.assertLess(idfs['configs/example/kmhv3.py'],idfs['src/cpu/o3/lsq.cc'])
        combination=f.similar(c,query='sbuffer',files=['src/cpu/o3/lsq.cc'])
        self.assertEqual(combination['features'][0]['target_commit'],'e')

    def test_cosine_direction_overlap_zero_and_numeric_validation(self):
        weights={b:1 for b in ['mcf','milc','gobmk']}
        left=dict(mcf=-10,milc=20,gobmk=-5)
        match=f.cosine(left,left,weights)
        self.assertAlmostEqual(match['cosine'],1.)
        self.assertEqual(match['common_negative'],['gobmk','mcf'])
        opposite=f.cosine(left,{b:-v for b,v in left.items()},weights)
        self.assertAlmostEqual(opposite['cosine'],-1.)
        self.assertEqual(len(opposite['opposite']),3)
        self.assertIsNone(f.cosine(left,dict(mcf=1,milc=2),weights))
        self.assertIsNone(f.cosine(left,{b:0 for b in left},weights))
        for text in ['mcf:0,milc:0,gobmk:0','mcf:nan,milc:1,gobmk:2','mcf:1,milc:2','missing:1,milc:2,gobmk:3']:
            with self.assertRaises(ValueError):
                f.performance_input(text)

    def test_performance_similarity_returns_true_neighbors_and_scope(self):
        c=self.build()
        r=f.similar(c,perf_delta='mcf:-10,milc:+20,gobmk:-10')
        self.assertEqual(r['features'][0]['target_commit'],'b')
        match=r['features'][0]['match_reasons']['performance']
        self.assertEqual(match['overlap'],3)
        self.assertIn('milc',match['common_positive'])
        self.assertIn('mcf',match['common_negative'])
        summary=dict(best_variant='v1',variants=dict(v1=dict(measured_points=29,full_signoff=False,
            tiers=[dict(benchmark_ratios=dict(mcf=1/.9,milc=1/1.2,gobmk=1/.9))])))
        p=self.root/'summary.json';p.write_text(json.dumps(summary))
        r=f.similar(c,summary=p,variant='v1')
        self.assertTrue(r['performance_scope']['subset_only'])
        self.assertEqual(r['features'][0]['target_commit'],'b')

    def test_diff_modes_handle_staged_untracked_spaces_and_renames(self):
        repo=self.root/'repo';repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git','-C',str(repo),*args],text=True).strip()
        git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.test')
        path=repo/'old name.cc';path.write_text('initial\n')
        git('add','.');git('commit','-qm','initial');base=git('rev-parse','HEAD')
        git('mv','old name.cc','new name.cc')
        (repo/'untracked file.cc').write_text('x')
        paths,_=f.changed_files(repo)
        self.assertTrue({'old name.cc','new name.cc','untracked file.cc'}<=set(paths))
        git('add','.');git('commit','-qm','rename')
        paths,context=f.changed_files(diff_range=f'{repo}:{base}..HEAD')
        self.assertIn('new name.cc',paths)
        self.assertEqual(context[0]['kind'],'revision_range')
        with self.assertRaises(ValueError):
            f.changed_files(diff_range=str(repo))

    def test_catalog_filters_manual_and_prior_have_clean_first_tier(self):
        c=self.build()
        result=f.catalog(c,'bpu','GEM5',True,0.,50)
        self.assertEqual(len(result['features']),1)
        self.assertEqual(result['features'][0]['target_commit'],'b')
        self.assertTrue(all(v['granularity'] in f.CLEAN for v in f.catalog(c,clean_only=True)['features']))
        f.export_manual(c,self.root)
        text=(self.root/'feature_catalog_zh.md').read_text()
        self.assertIn('BPU 与分支预测',text)
        self.assertIn('BTB 牺牲缓存',text)
        self.assertNotIn('### Revert',text)
        prior=h.prior(c,'bpu')
        self.assertTrue(prior['clean_features']['count'])
        self.assertIn('第一梯队',h.render(prior,'prior'))

    def test_mixed_background_supplement_is_explicit_and_optional(self):
        # No intermediate tested commits means a genuine multi-commit range.
        self.data['production']['databases'][0]['runs']=[run('a','a'),run('e','e',{'mcf':2.})]
        c=self.build()
        result=f.similar(c,query='sbuffer')
        self.assertEqual(result['clean_matches'],0)
        self.assertEqual(result['supplemented'],1)
        self.assertTrue(result['features'][0]['supplemental'])
        self.assertEqual(result['features'][0]['granularity'],'mixed_interval')
        self.assertIn('不足',result['note'])
        explicit=f.similar(c,query='sbuffer',include_mixed=True)
        self.assertEqual(explicit['supplemented'],0)
        self.assertEqual(len(explicit['features']),1)

    def test_curated_unmeasured_experiment_is_searchable_without_fake_metrics(self):
        change=dict(feature_key='fixture-priority',repo_key='xiangshan-gem5',target_commit_sha=None,
            base_commit_sha='e',scope_kind='dirty_patch',created_at='2026-11-01',change_id='patch-id',
            title='保留预取队列原始优先级',primary_subsystem='l2_cache_prefetch',
            subsystems_json='["l2_cache_prefetch"]',files_changed_json='["src/mem/cache/prefetch/queued.cc"]',
            before_behavior='优先级统一置1',after_behavior='保留原优先级',commits_json='[]',commit_count=1)
        self.data['paper']['features']=[dict(feature_key='fixture-priority')]
        self.data['paper']['code_changes']=[change]
        c=self.build()
        result=f.similar(c,query='原始优先级')
        experiment=next(v for v in result['features'] if v['source']=='experiment')
        self.assertEqual(experiment['configurations'],[])
        self.assertEqual(experiment['scope_kind'],'dirty_patch')
        self.assertIsNone(experiment['primary_result'])
        self.assertIn('未关联实测', '\n'.join(f.feature_lines(experiment)))

    def test_targets_have_quantified_top_six_and_distinct_floor(self):
        c=self.build()
        result=h.targets(c,'bpu',29)
        self.assertEqual(len(result['targets']),29)
        self.assertLessEqual(len(result['layers']['core_sensitive']),6)
        self.assertLessEqual(len(result['layers']['regression_sentinels']),6)
        self.assertTrue(result['layers']['remaining_coverage'])
        self.assertLess(sum(t['historical_high_sensitivity'] for t in result['targets']),29)
        for row in result['layers']['core_sensitive']:
            self.assertGreater(row['sensitivity_evidence']['mean_abs_pct'],0)
        self.assertIn('④ 其余保底覆盖点',h.render(result,'targets'))

    def test_workload_card_and_turning_points_deduplicate_configuration_mirrors(self):
        c=self.build()
        result=h.workload(c,'mcf')
        self.assertIsNotNone(result['current_card']['kmhv3_score'])
        self.assertIsNotNone(result['current_card']['ideal_gap_pct'])
        turns=result['turning_points']
        identities=[(r['platform'],r['target_commit']) for r in turns]
        self.assertEqual(len(identities),len(set(identities)))
        self.assertTrue(result['clean_turning_points'])
        self.assertIn('现状名片',h.render(result,'workload'))

    def test_cli_json_chinese_combined_modes_and_argument_errors(self):
        self.build()
        for args in [['catalog','--clean-only'],['similar','--query','MBTB victim cache'],
                     ['similar','--files','src/cpu/o3/lsq.cc'],
                     ['similar','--query','sbuffer','--perf-delta','mcf:10,milc:-2,gobmk:3']]:
            with redirect_stdout(io.StringIO()) as out:
                status=h.main([*args,'--db',str(self.path),'--json'])
            self.assertEqual(status,0)
            self.assertIsInstance(json.loads(out.getvalue()),dict)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(h.main(['similar','--query','MBTB','--db',str(self.path)]),0)
        self.assertIn('匹配',out.getvalue())
        for kw in [dict(),dict(query='x',top=0),dict(query='x',variant='v1')]:
            c=sqlite3.connect(self.path);c.row_factory=sqlite3.Row
            try:
                with self.assertRaises(ValueError):
                    f.similar(c,**kw)
            finally:
                c.close()


if __name__=='__main__':
    unittest.main()
