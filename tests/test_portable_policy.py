"""Validate portable defaults and research decisions without remote simulation."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import subprocess

from xs_paper_flow import baseline, profile, research, runner, schemas
from xs_paper_flow.common import save, check_population, sha256


class PortablePolicyTests(TestCase):
    def test_arbitrary_suite_and_window(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / 'profile.json'
            points = [
                dict(id='input_one/a', workload='input_one', benchmark='bench_alpha', suite='custom', weight=1., instructions=100., seconds=2.),
                dict(id='input_two/b', workload='input_two', benchmark='bench_alpha', suite='custom', weight=.8, instructions=300., seconds=1.),
                dict(id='input_two/c', workload='input_two', benchmark='bench_alpha', suite='custom', weight=.2, instructions=300., seconds=3.),
                dict(id='third/d', workload='third', benchmark='other', suite='custom', weight=1., instructions=100., seconds=1.),
            ]
            metadata = {}
            for pt in points:
                wl = metadata.setdefault(pt['workload'], dict(benchmark=pt['benchmark'], suite=pt['suite'], insts=pt['instructions'], points={}))
                wl['points'][pt['id'].split('/')[-1]] = pt['weight']
            save(p, metadata)
            dataset = dict(points=points, profile=str(p), selection={'sensitive_points':['input_two/c']},
                           measurement={'seed':9,'warmup_instructions':100,'roi_instructions':500})
            self.assertTrue(check_population(dataset, sha256(p)))
            tiers = profile.plan(dataset)
            self.assertIn('input_two/c', tiers['1'])
            self.assertIn('input_two/b', tiers['1'])
            with self.assertRaisesRegex(ValueError, 'budget'):
                profile.plan(dict(dataset, selection={'guard_points': ['input_two/c'], 'first_wave_budget': 2}))
            self.assertEqual(set(tiers['3']), {pt['id'] for pt in points})
            self.assertEqual({pt['benchmark'] for pt in points if pt['id'] in tiers['1']}, {'bench_alpha', 'other'})
            identity = dict(git_sha='a'*40, source_base_git_sha='b'*40, binary='bin', binary_sha256='a',
                            ref='ref', ref_sha256='b', config_script='script', config_script_sha256='c',
                            profile_sha256=sha256(p), restorer_sha256='d')
            ledger = runner.new_ledger('paper', 'off', identity, dataset, [], [])
            self.assertEqual(ledger['seed'], 9)
            self.assertEqual(ledger['roi_instructions'], 500)
            schemas.validate('eval_ledger', ledger)
            other = dict(dataset, measurement={'seed':10, 'warmup_instructions':100, 'roi_instructions':500})
            self.assertNotEqual(ledger['run_id'], runner.new_ledger('paper', 'off', identity, other, [], [])['run_id'])

    def test_remote_default_branch_advances_but_experiment_pin_is_stable(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            upstream=root/'upstream'
            subprocess.run(['git','init','-q','--initial-branch=custom-main',str(upstream)],check=True)
            def commit(text):
                (upstream/'file').write_text(text)
                subprocess.run(['git','-C',str(upstream),'add','file'],check=True)
                subprocess.run(['git','-C',str(upstream),'-c','user.name=Test','-c','user.email=test@example.org','commit','-qm',text],check=True)
            commit('first')
            clone=root/'clone'
            subprocess.run(['git','clone','-q',str(upstream),str(clone)],check=True)
            first=baseline.prepare(clone,root/'first.json')
            self.assertEqual(first['ref'],'refs/heads/custom-main')
            commit('second')
            second=baseline.prepare(clone,root/'second.json')
            self.assertNotEqual(first['revision'],second['revision'])
            self.assertEqual(baseline.prepare(clone,root/'first.json'),first)
            self.assertEqual(baseline.git(clone,'rev-parse','HEAD'),first['revision'])

    def test_research_ledger_is_append_only_and_budgeted(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            proposal=dict(hypothesis='A',falsifier='no improvement',change='toggle',expected_signal='X',control='OFF')
            state=research.update(folder,proposal=proposal,budget=2)
            self.assertEqual(state['remaining_rounds'],1)
            with self.assertRaises(ValueError):
                research.update(folder,proposal=proposal)
            (folder/'result.txt').write_text('negative result')
            state=research.update(folder,result=dict(outcome='refuted',analysis='evidence',evidence=['result.txt']))
            self.assertEqual(state['rounds'][0]['result']['evidence'][0]['sha256'],sha256(folder/'result.txt'))
            with self.assertRaisesRegex(ValueError,'Duplicate'):
                research.update(folder,proposal=proposal)
            research.update(folder,proposal=dict(proposal,hypothesis='B'))
            research.update(folder,result=dict(outcome='inconclusive',analysis='no signal',evidence=['result.txt']))
            with self.assertRaisesRegex(ValueError,'budget'):
                research.update(folder,proposal=dict(proposal,hypothesis='C'))
