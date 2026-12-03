"""Unit tests for deep-exploration agent flow upgrades."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import diagnostics, evaluation, runner


class DeepExploreFlowTests(unittest.TestCase):
    def test_forbidden_nodes_node033_and_node035_rejected_before_ssh(self):
        self.assertNotIn('node033', runner.NODES)
        self.assertNotIn('node035', runner.NODES)
        self.assertEqual(len(runner.NODES), 12)
        for bad in ('node033', 'node035'):
            with patch('subprocess.run') as run:
                with self.assertRaises(ValueError):
                    runner.probe(bad)
                run.assert_not_called()

    def test_probe_uses_comm_and_handles_spaces_in_stat(self):
        self.assertIn("rfind(')')", runner.PROBE)
        self.assertIn("Path(p/'comm')", runner.PROBE)
        self.assertIn('own_gem5_pids', runner.PROBE)
        p = subprocess.run([sys.executable, '-'], input=runner.PROBE, text=True, capture_output=True, check=True)
        data = json.loads(p.stdout)
        for key in ('cpu_busy', 'available_gib', 'gem5_pids', 'own_gem5_pids', 'task_pids', 'task_worker_pids'):
            self.assertIn(key, data)

    def test_select_causal_points_picks_both_losers_and_winners(self):
        rows = [
            dict(id='loser1', spec_log_contribution=-0.010, speedup=-0.15),
            dict(id='loser2', spec_log_contribution=-0.005, speedup=-0.08),
            dict(id='flat', spec_log_contribution=0.000, speedup=0.00),
            dict(id='winner2', spec_log_contribution=0.004, speedup=0.09),
            dict(id='winner1', spec_log_contribution=0.012, speedup=0.23),
        ]
        picked = diagnostics.select_causal_points(rows, losers=2, winners=2)
        self.assertEqual([r['id'] for r in picked], ['loser1', 'loser2', 'winner1', 'winner2'])

    def test_decision_distinguishes_unexplained_winner_from_dead_route(self):
        with_winner = [
            dict(id='mcf', spec_log_contribution=-0.009, speedup=-0.14),
            dict(id='milc', spec_log_contribution=0.003, speedup=0.23),
        ]
        res = evaluation.decision(1, -0.007, [-0.01], with_winner)
        self.assertEqual(res['action'], 'diagnose')
        self.assertTrue(res['unexplained_winner'])
        self.assertEqual(res['route_status'], 'continue_route_distill')

        dead = [dict(id='a', spec_log_contribution=-0.005, speedup=-0.05)]
        res_dead = evaluation.decision(1, -0.005, [-0.01], dead)
        self.assertEqual(res_dead['action'], 'diagnose')
        self.assertFalse(res_dead['unexplained_winner'])
        self.assertEqual(res_dead['route_status'], 'reject_candidate')

    def test_canonical_run_key_invariant_to_flag_order(self):
        ident = dict(binary_sha256='abc', ref_sha256='def')
        k1 = evaluation.canonical_run_key(ident, ['--b=2', '--a=1'])
        k2 = evaluation.canonical_run_key(ident, ['--a=1', '--b=2'])
        self.assertEqual(k1, k2)

    def test_memory_dram_profile_extracts_weighted_latency_requestor_and_parent_pf(self):
        with tempfile.TemporaryDirectory() as tmp:
            m5 = Path(tmp) / 'm5out'
            (m5 / 'dramsim3').mkdir(parents=True)
            dram_ini = Path(tmp) / 'ddr.ini'
            dram_ini.write_text('[timing]\ntCK = 0.625\n')
            ini = m5 / 'config.ini'
            ini.write_text(
                '[system.l2_wrappers.prefetcher]\nis_sub_prefetcher=false\n'
                '[system.l2_wrappers.prefetcher.bop]\nis_sub_prefetcher=true\n'
                f'[system.mem_ctrls]\ntype=DRAMsim3\nconfigFile={dram_ini}\n'
            )
            stats = m5 / 'stats.txt'
            stats.write_text(
                '---------- Begin Simulation Statistics ----------\n'
                'system.cpu.committedInsts 1000000\n'
                'system.cpu.numCycles 500000\n'
                'system.l3.demandMisses::total 2000\n'
                'system.l3.demandMisses::cpu.data 1500\n'
                'system.l3.demandMisses::cpu.inst 500\n'
                'system.l3.demandMissLatency::total 200000000\n'
                'system.l2_wrappers.prefetcher.pfIssued 1000\n'
                'system.l2_wrappers.prefetcher.pfUseful 400\n'
                'system.l2_wrappers.prefetcher.demandMshrMisses 600\n'
                'system.cpu.tea.samples 1000\n'
                'system.cpu.tea.samplesByEvent::ST_LLC 200\n'
                'system.cpu.dip.sampledSlots 2000\n'
                'system.cpu.dip.slotsByCause::S_REN 400\n'
                '---------- End Simulation Statistics ----------\n'
            )
            (m5 / 'dramsim3' / 'dramsim3.json').write_text(json.dumps({
                '0': {'num_reads_done': 100, 'num_writes_done': 50, 'num_read_cmds': 100, 'num_write_cmds': 50,
                      'num_read_row_hits': 80, 'num_write_row_hits': 20, 'num_act_cmds': 50, 'num_pre_cmds': 40,
                      'num_ondemand_pres': 10, 'read_latency': {'100': 100}},
                '1': {'num_reads_done': 300, 'num_writes_done': 50, 'num_read_cmds': 300, 'num_write_cmds': 50,
                      'num_read_row_hits': 240, 'num_write_row_hits': 20, 'num_act_cmds': 90, 'num_pre_cmds': 80,
                      'num_ondemand_pres': 20, 'read_latency': {'200': 300}},
            }))
            prof = diagnostics.memory_dram_profile(dict(stats=str(stats), ini=str(ini), instructions=1000000, cycles=500000))
            self.assertAlmostEqual(prof['caches']['l3']['demand_mpki'], 2.0)
            self.assertTrue(prof['caches']['l3']['requestor_partition_conserved'])
            self.assertIn('system.l2_wrappers.prefetcher', prof['active_prefetchers'])
            self.assertAlmostEqual(prof['active_prefetchers']['system.l2_wrappers.prefetcher']['accuracy_useful_per_issued'], 0.4)
            self.assertAlmostEqual(prof['dram']['average_read_latency_dram_cycles'], 175.0)
            self.assertAlmostEqual(prof['dram']['average_read_latency_ns'], 109.375)
            self.assertIsNone(prof['dram']['write_queue_drain_cycles'])
            self.assertAlmostEqual(prof['tea']['samplesByEvent::ST_LLC']['cpi'], 0.1)
            self.assertAlmostEqual(prof['dip']['slotsByCause::S_REN']['cpi'], 0.1)


if __name__ == '__main__':
    unittest.main()
