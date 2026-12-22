"""Unit tests for deep-exploration agent flow upgrades."""

import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from xs_paper_flow import diagnostics, evaluation, mvp, reporting, runner


class DeepExploreFlowTests(unittest.TestCase):
    def test_archived_mdp_evidence_preserves_contribution_and_control_composition(self):
        path = Path(__file__).resolve().parents[1] / 'docs/examples/mdp.evidence.json'
        evidence = json.loads(path.read_text())
        pg = evidence['pg1024_55']
        self.assertAlmostEqual(math.expm1(pg['positive_log'] + pg['negative_log']), pg['delta_ipc'])
        pc = pg['tagged_pc_violations']
        self.assertAlmostEqual(pc['repeated_after_first'] / pc['tagged_violations'], pc['repeated_fraction'])
        small = evidence['pg128_55']
        self.assertGreater(small['pg128_vs_native128'], 0)
        self.assertLess(small['pg128_vs_native1024'], 0)
        self.assertAlmostEqual((1 + small['native128_vs_native1024']) *
                               (1 + small['pg128_vs_native128']) - 1,
                               small['pg128_vs_native1024'])
        for variant in evidence['pg_followup'].values():
            for tier in variant.values():
                self.assertAlmostEqual(math.expm1(tier['positive_log'] + tier['negative_log']),
                                       tier['metrics']['delta_spec06'])
        oracle = evidence['oracle55']
        deltas = oracle['delta_ipc']
        self.assertAlmostEqual((1 + oracle['wait_over_filter']) *
                               (1 + deltas['ss_oracle_filter']) - 1, deltas['oracle_wait'])
        self.assertAlmostEqual((1 + oracle['smb_over_wait']) *
                               (1 + deltas['oracle_wait']) - 1, deltas['oracle_smb'])
        self.assertFalse(oracle['full_signoff'])
        self.assertTrue(evidence['pg_delivery']['evidence_checks_passed'])
        self.assertFalse(evidence['pg_delivery']['passed'])

    def test_configured_forbidden_nodes_rejected_before_ssh(self):
        with (patch.object(runner, 'NODES', ('compute-a',)),
              patch.object(runner, 'FORBIDDEN_NODES', ('denied-a','denied-b')),
              patch('subprocess.run') as run):
            for bad in ('denied-a','denied-b','unlisted'):
                with self.assertRaises(ValueError):
                    runner.probe(bad)
                with self.assertRaises(ValueError):
                    runner.evaluate(None, None, 1, nodes=[bad])
            run.assert_not_called()

    def test_mvp_defaults_use_permitted_compute_pool(self):
        self.assertEqual(mvp.NODES, list(runner.NODES))
        self.assertTrue(set(mvp.NODES).isdisjoint(runner.FORBIDDEN_NODES))

    def test_cleanup_uses_default_or_explicit_permitted_node(self):
        for node in (None, 'fixture-worker'):
            with (self.subTest(node=node), tempfile.TemporaryDirectory() as tmp,
                  patch.object(runner, 'NODES', ('fixture-worker',)),
                  patch.object(reporting, 'EXPERIMENT', Path(tmp)),
                  patch('subprocess.run', return_value=subprocess.CompletedProcess(
                      [], 0, '{"applied": true}', '')) as run):
                reporting.ensure_cleanup(node)
                self.assertEqual(run.call_count, 2)
                rsync_node = run.call_args_list[0].args[0][-1].split(':')[0]
                ssh_node = run.call_args_list[1].args[0][len(runner.SSH)]
                expected = runner.NODES[0] if node is None else node
                self.assertEqual(rsync_node, expected)
                self.assertEqual(ssh_node, expected)
                self.assertNotIn(ssh_node, runner.FORBIDDEN_NODES)
                self.assertTrue(json.loads((Path(tmp) / 'cleanup.json').read_text())['applied'])

    def test_cleanup_rejects_forbidden_or_out_of_pool_nodes_before_subprocess(self):
        for node in (*runner.FORBIDDEN_NODES, 'unconfigured-worker'):
            with self.subTest(node=node), patch('subprocess.run') as run:
                with self.assertRaises(ValueError):
                    reporting.ensure_cleanup(node)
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
