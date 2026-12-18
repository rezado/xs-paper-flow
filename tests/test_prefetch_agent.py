"""Synthetic contracts/replay tests; none are performance measurements."""

from copy import deepcopy
import csv
import json
import subprocess
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow.common import digest, sha256
from xs_paper_flow import prefetch_contracts as c, prefetch_evidence as e, prefetch_search as s
from xs_paper_flow.prefetch_agent import evaluation_plan, cli

HEADER = '''#include "subprefetcher.hh"
namespace candidate {
struct Predictor {
    uint64_t previous = 0;
    unsigned access(const prefetch_agent::Access &a,
                    prefetch_agent::Prediction *out, unsigned capacity) {
        previous = a.line;
        if (!capacity) return 0;
        out[0].line = previous + 4;
        return 1;
    }
};
}
'''


class PrefetchAgent(unittest.TestCase):
    def setUp(self):
        root = Path(os.environ.get('TMPDIR', Path.home()/'.tmp'))
        root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.split = dict(schema_version=1, points=[
            dict(id=p, partition=p, checkpoint_sha256=digest(p)) for p in ('train','screen','holdout')])
        trace = self.root/'events.csv'
        with trace.open('w') as stream:
            w=csv.writer(stream)
            w.writerow(['tick','event','pc','vaddr','paddr','miss','late','source','secure','merged'])
            for i in range(256):
                w.writerow([i*1000,'demand',256,i*64,i*64,1,0,0,0,0])
        self.inputs = dict(schema_version=1, split_sha256=digest(self.split), runs=[
            dict(point='train', baseline='lite', trace=str(trace), trace_sha256=sha256(trace),
                 stats=None, stats_sha256=None, tea=None, tea_sha256=None,
                 dip=None, dip_sha256=None, weight=1., instructions=1000)])

    def cases(self, scale=1/333):
        return e.slice_traces(self.split,self.inputs,e.diagnose(self.split,self.inputs),
                              self.root/'slices',cycles_per_tick=scale)

    def test_adapter_and_causal_minimal_case(self):
        result=e.diagnose(self.split,self.inputs)
        a=result['anomalies'][0]
        self.assertEqual(a['uncovered'],256)
        self.assertIsNone(a['tea_memory_cpi'])
        cases=self.cases()
        self.assertTrue(cases['cases'][0]['passed'])
        families=e.classify(self.split,self.inputs,cases)
        self.assertEqual(c.check_families(families,self.split,self.inputs,cases),families)
        families['families'][0]['targets'].append('unverified')
        with self.assertRaisesRegex(ValueError,'Unverified'):
            c.check_families(families,self.split,self.inputs,cases)

    def test_late_merged_and_evicted_are_distinct(self):
        path=Path(self.inputs['runs'][0]['trace'])
        with path.open('a') as f:
            f.write('256000,unused,0,0,32768,0,0,4,0,0\n')
            f.write('257000,demand,256,32768,32768,1,0,0,0,0\n')
            f.write('258000,demand,256,32832,32832,1,1,4,0,0\n')
            f.write('259000,demand,256,32832,32832,1,0,0,0,1\n')
        self.inputs['runs'][0]['trace_sha256']=sha256(path)
        a=e.diagnose(self.split,self.inputs)['anomalies'][0]
        self.assertEqual([a[k] for k in ('late','evicted_unused','demand_merged')],[1,1,1])
        self.assertEqual(sum(a[k] for k in ('late','evicted_unused','demand_merged','uncovered')),a['misses'])

    def test_holdout_and_alias_leakage(self):
        bad=deepcopy(self.inputs);bad['runs'][0]['point']='holdout'
        with self.assertRaisesRegex(ValueError,'leakage'):c.check_inputs(self.split,bad)
        bad=deepcopy(self.split);bad['points'][2]['checkpoint_sha256']=bad['points'][0]['checkpoint_sha256']
        with self.assertRaisesRegex(ValueError,'overlaps'):c.split_points(bad)
        protected=[dict(point='holdout',sha256=self.inputs['runs'][0]['trace_sha256'])]
        with self.assertRaisesRegex(ValueError,'Holdout artifact'):c.audit_workspace(self.split,protected,self.root)

    def test_stale_evidence_rejected(self):
        cases=self.cases();families=e.classify(self.split,self.inputs,cases)
        Path(cases['cases'][0]['slice']).write_text('changed')
        with self.assertRaisesRegex(ValueError,'changed'):c.check_families(families,self.split,self.inputs,cases)

    def test_interleaving_and_timing_preserved(self):
        cases=self.cases();case=cases['cases'][0]
        lines=Path(case['replay']).read_text().splitlines()
        self.assertEqual(len(lines),case['accesses'])
        self.assertGreater(int(lines[-1].split()[0]),0)

    def test_codegen_surface(self):
        s.validate_header(HEADER)
        for source in ('#include <fstream>\n'+HEADER, HEADER+'\nextern int x;'):
            with self.assertRaises(ValueError):s.validate_header(source)

    @unittest.skipUnless(shutil.which('g++') and shutil.which('clang++') and shutil.which('bwrap'),'C++/bubblewrap required')
    def test_bounded_cxx_replay_and_budget_rejection(self):
        header=self.root/'predictor.hh';header.write_text(HEADER)
        result=s.replay(header,self.cases()['cases'],self.root/'replay',latency=3)
        self.assertTrue(result['passed'])
        self.assertEqual(result['state_bytes'],8)
        self.assertIn('state_ast_sha256',result)
        self.assertGreater(result['totals']['useful'],0)
        self.assertLessEqual(result['totals']['useful'],result['totals']['issued'])
        with self.assertRaises(RuntimeError):s.replay(header,self.cases()['cases'],self.root/'too-small',budget=1)

    @unittest.skipUnless(shutil.which('g++') and shutil.which('clang++') and shutil.which('bwrap'),'C++/bubblewrap required')
    def test_external_or_pointer_storage_rejected(self):
        cases=self.cases()
        for i,source in enumerate((HEADER.replace('namespace candidate {',
                'namespace candidate { uint64_t hidden[1024]{};'),
                HEADER.replace('previous = a.line;', 'static uint64_t hidden = 0; ++hidden; previous = a.line;'),
                HEADER.replace('uint64_t previous = 0;', 'uint64_t *previous = nullptr;').replace(
                    'previous = a.line;', '(void)a;').replace('previous + 4', 'uint64_t(4)'))):
            header=self.root/f'invalid-{i}.hh';header.write_text(source)
            with self.assertRaises(ValueError):
                s.replay(header,cases['cases'],self.root/f'invalid-replay-{i}')

    def test_plan_leave_one_out_and_holdout(self):
        b=dict(off=[],lite=['--lite'],s25=['--s25'])
        p=evaluation_plan(['a','b'],b,self.split,['screen'],'explore')
        self.assertTrue(p['variants']['lite-without-a'][-1].endswith('=2'))
        self.assertEqual(len(p['variants']),9)
        self.assertEqual(len(evaluation_plan(['a'],b,self.split,['screen'],'explore')['variants']),5)
        cross=evaluation_plan(['a'],b,self.split,['screen'],'explore',True)
        self.assertTrue(any('residual_cross_page=True' in a for a in cross['variants']['s25+all']))
        self.assertTrue(any('residual_cross_page=True' in a for a in cross['variants']['s25-without-a']))
        with self.assertRaisesRegex(ValueError,'partition'):evaluation_plan(['a'],b,self.split,['holdout'],'explore')

    def test_ai_minimal_case_proof_must_be_real(self):
        cases=self.cases();families=e.classify(self.split,self.inputs,cases)
        case=cases['cases'][0]
        receipt=self.root/'proof.json';receipt.write_text('{"passed":false}')
        header=self.root/'proof.hh';header.write_text(HEADER)
        case['ai_proof']=dict(receipt=str(receipt),receipt_sha256=sha256(receipt),
                            header=str(header),header_sha256=sha256(header))
        families['minimal_cases_sha256']=digest(cases)
        with self.assertRaisesRegex(ValueError,'Invalid AI'):
            c.check_families(families,self.split,self.inputs,cases)

    def test_evaluator_rejects_holdout_before_scheduling(self):
        from xs_paper_flow.prefetch_eval import evaluate
        plan=dict(split_sha256=digest(self.split),partition='explore',points=['holdout'])
        with patch('xs_paper_flow.prefetch_eval.probe_all',side_effect=AssertionError('scheduled')):
            with self.assertRaisesRegex(ValueError,'leakage'):
                evaluate(plan,self.split,[],{},self.root/'eval',['node032'])
            with self.assertRaisesRegex(ValueError,'Disallowed'):
                evaluate(plan,self.split,[],{},self.root/'eval',['node033'])

    @unittest.skipUnless(shutil.which('g++') and shutil.which('clang++') and shutil.which('bwrap'),'C++/bubblewrap required')
    def test_codegen_to_screening_runs_real_compiler_and_replay(self):
        cases=self.cases(1);families=e.classify(self.split,self.inputs,cases)
        actual_run=subprocess.run
        def generate(command, **kwargs):
            if command[0]!='fixture-generator':
                return actual_run(command,**kwargs)
            response=Path(command[command.index('--output-last-message')+1])
            response.write_text(json.dumps(dict(name='fixture',family_id='constant_delta',
                mechanism='synthetic fixture only',state_layout='one uint64_t',header=HEADER,
                read_ports=1,write_ports=1,latency_cycles=1)))
            return subprocess.CompletedProcess(command,0)
        with patch.object(s.subprocess,'run',side_effect=generate):
            ledger=s.search(self.split,self.inputs,families,cases,self.root/'generated',
                            count=2,rounds=1,agent_command=['fixture-generator'])
        self.assertEqual(len(ledger['selected']),2)
        self.assertTrue(all(r['score']['target_coverage']>0 for r in ledger['candidates']))
        screened=s.screen(ledger,families,cases,self.root/'screened')
        self.assertEqual(screened['selected'],ledger['selected'])
        bad=deepcopy(ledger);bad['split_sha256']='changed'
        with self.assertRaisesRegex(ValueError,'provenance'):
            s.screen(bad,families,cases,self.root/'bad-screen')

    def test_generator_timeout_is_audited(self):
        cases=self.cases();families=e.classify(self.split,self.inputs,cases)
        with patch.object(s.subprocess,'run',side_effect=subprocess.TimeoutExpired('fixture',1)):
            ledger=s.search(self.split,self.inputs,families,cases,self.root/'timeout',
                            count=2,rounds=1,agent_command=['fixture'])
        self.assertEqual(len(ledger['candidates']),2)
        self.assertFalse(ledger['selected'])
        self.assertTrue(all('timed out' in r['error'] for r in ledger['candidates']))

    @unittest.skipUnless(shutil.which('g++') and shutil.which('clang++') and shutil.which('bwrap'),'C++/bubblewrap required')
    def test_cross_page_replay_charges_translation_capacity(self):
        cases=self.cases(1)
        header=self.root/'cross.hh';header.write_text(HEADER.replace('previous + 4','previous + 64'))
        blocked=s.replay(header,cases['cases'],self.root/'same-page')
        enabled=s.replay(header,cases['cases'],self.root/'cross-page',cross_page=True)
        delayed=s.replay(header,cases['cases'],self.root/'cross-delayed',cross_page=True,
                         translation_latency=1000000)
        self.assertEqual(blocked['totals']['issued'],0)
        self.assertGreater(enabled['totals']['cross_page_useful'],0)
        self.assertGreater(delayed['totals']['translation_drops'],0)
        self.assertLess(delayed['coverage'],enabled['coverage'])

    def test_simulator_feedback_rejects_holdout(self):
        cases=self.cases();families=e.classify(self.split,self.inputs,cases)
        with self.assertRaisesRegex(ValueError,'Holdout'):
            s.search(self.split,self.inputs,families,cases,self.root/'feedback',
                     simulator_feedback=dict(partition='holdout',split_sha256=digest(self.split)))

    def test_review_scores_native_evidence_and_keeps_missing_unknown(self):
        from xs_paper_flow.prefetch_eval import review
        split=dict(schema_version=1,points=[dict(id=p+'/0',partition=p,checkpoint_sha256=digest(p))
                    for p in ('train','screen','holdout')])
        variants={'off':[],'lite':['L'],'s25':['S'],'lite+all':['L','7'],
                  'lite-without-a':['L','6']}
        plan=dict(split_sha256=digest(split),partition='explore',points=['train/0','screen/0'],variants=variants)
        identity={'binary_sha256':'a'*64}
        (self.root/'freeze.json').write_text(json.dumps(dict(plan=plan,identity=identity)))
        factors={'off':40,'lite':36,'s25':34,'lite+all':32,'lite-without-a':34}
        def native(out):
            mode=out.relative_to(self.root).parts[0]
            return dict(id='/'.join(out.parts[-2:]),status='success',cycles=factors[mode]*1000000,instructions=20000000)
        for mode,args in variants.items():
            for point in plan['points']:
                out=self.root/mode/point;(out/'m5out').mkdir(parents=True)
                (out/'result.json').write_text('{}')
                (out/'launch.json').write_text(json.dumps(dict(job=dict(identity=identity,parameter_args=args))))
                (out/'m5out/stats.txt').write_text(''.join(
                    'Begin Simulation Statistics\n'
                    f'system.mem_ctrls.bytesRead::total {n}\n'
                    f'system.mem_ctrls.bytesWritten::total {n}\n'
                    'system.cpu.dcache.prefetcher.pfIssued_srcs::Residual0 32\n'
                    'End Simulation Statistics\n' for n in (1024,2048)))
        profile={p:dict(insts=1000,points={'0':1}) for p in ('train','screen')}
        with patch('xs_paper_flow.prefetch_eval.revalidate',side_effect=native):
            result=review(plan,split,profile,self.root)
            row=next(c for c in result['comparisons'] if c['candidate']=='lite+all')
            self.assertAlmostEqual(row['performance']['delta_spec06'],.125)
            self.assertAlmostEqual(result['leave_one_out'][0]['performance']['delta_spec06'],.0625)
            (self.root/'lite+all/train/0/result.json').unlink()
            result=review(plan,split,profile,self.root)
            row=next(c for c in result['comparisons'] if c['candidate']=='lite+all')
            self.assertEqual(row['status'],'pending')

    def test_evaluator_submits_and_resumes_identical_native_work(self):
        from xs_paper_flow.prefetch_eval import evaluate
        split=dict(schema_version=1,points=[dict(id=p+'/0',partition=p,checkpoint_sha256=digest(p))
                    for p in ('train','screen','holdout')])
        plan=dict(split_sha256=digest(split),partition='explore',points=['train/0'],variants={'off':[]})
        files={k:self.root/k for k in ('binary','ref','config_script')}
        identity={}
        for k,p in files.items():
            p.write_text(k);identity.update({k:str(p),k+'_sha256':sha256(p)})
        checkpoints=[dict(id='train/0',checkpoint='fixture',checkpoint_sha256=digest('train'),archive='fixture')]
        native=dict(id='train/0',status='success',cycles=100,instructions=100)
        sample=dict(node='node032',admitted=True,cpu_busy=.1,available_gib=512,
                    gem5_pids=[],task_worker_pids=[],task_pids=[])
        def remote(command,**kwargs):
            import shlex
            args=shlex.split(command[-1]);job=json.loads(args[args.index('--job')+1])
            out=Path(job['output']);(out/'result.json').write_text('{}')
            (out/'launch.json').write_text(json.dumps(dict(job=job,hostname='node032',pid=1)))
            return subprocess.CompletedProcess(command,0)
        with patch('xs_paper_flow.prefetch_eval.RUNTIME',self.root), \
             patch('xs_paper_flow.prefetch_eval.probe_all',return_value=[sample]), \
             patch('xs_paper_flow.prefetch_eval.subprocess.run',side_effect=remote) as run, \
             patch('xs_paper_flow.prefetch_eval.revalidate',return_value=native):
            result=evaluate(plan,split,checkpoints,identity,self.root/'evaluation',['node032'],1)
            self.assertTrue(result['complete']);self.assertEqual(run.call_count,1)
            result=evaluate(plan,split,checkpoints,identity,self.root/'evaluation',['node032'],1)
            self.assertTrue(result['complete']);self.assertEqual(run.call_count,1)
        with self.assertRaisesRegex(ValueError,'different evaluation'):
            evaluate(dict(plan,variants={'off':['changed']}),split,checkpoints,identity,
                     self.root/'evaluation',['node032'],1)

    def test_incomplete_probe_tail_fails_loudly(self):
        trace=Path(self.inputs['runs'][0]['trace'])
        with trace.open('a') as f:f.write('999999,demand,')
        self.inputs['runs'][0]['trace_sha256']=sha256(trace)
        with self.assertRaisesRegex(ValueError,'Incomplete residual event'):
            e.diagnose(self.split,self.inputs)

    def test_export_requires_offline_winner(self):
        with self.assertRaisesRegex(ValueError,'offline winner'):
            s.export(dict(candidates=[dict(id='x',status='rejected')]),['x'],self.root)


if __name__ == '__main__':
    unittest.main()
