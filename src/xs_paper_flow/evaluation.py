"""Audited Full tiers with fixed subset scope, reuse and measured stop decisions."""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

from . import auditor, diagnostics, runner
from .common import FAST_EVAL, ROOT, RUNTIME, check_population, load, save


def refresh_dataset(dataset, baseline):
    result = deepcopy(dataset)
    rows = {p['id']: p for p in baseline['points'] if p['status'] == 'success'}
    if set(rows) != set(baseline['population']) or len(rows) != 145:
        raise ValueError('Fresh Full145 OFF baseline is required')
    check_population(dataset, baseline['identity']['profile_sha256'])
    for p in result['points']:
        row = rows[p['id']]
        p['baseline_cpi'] = row['cycles'] / row['instructions']
        p['seconds'] = row['wall_seconds']
    result['limitations'].append('A CPI and execution cost refreshed from this binary OFF; TEA vectors retain their declared historical selection scope.')
    return result


def subset(ledger, names):
    result = dict(ledger)
    result['points'] = [p for p in ledger['points'] if p['id'] in set(names)]
    return result


def canonical_run_key(identity, parameter_args):
    """Order-invariant content identity for exact-once GEM5 scheduling."""
    from .common import digest
    normalized_args = sorted(str(a) for a in parameter_args)
    return digest(dict(identity=identity, parameter_args=normalized_args))


def _unexplained_winner(contributions, speedup_floor=.05, log_floor=.002):
    max_speedup = max((p.get('speedup', 0.) for p in contributions if p.get('speedup') is not None), default=0.)
    pos_log = sum(max(0., p.get('spec_log_contribution', 0.)) for p in contributions)
    return max_speedup >= speedup_floor or pos_log >= log_floor


def decision(tier, estimate, stress_gains, contributions):
    """Fractions, not percent points; separates candidate rejection from route abandonment."""
    if estimate is None:
        raise ValueError('Missing complete benchmark estimate for this tier')
    winner_signal = _unexplained_winner(contributions)
    if tier == 1:
        stop = estimate < -.002 and not any(gain > 0 for gain in stress_gains)
        route_status = (
            'continue_route_distill' if (stop and winner_signal)
            else ('reject_candidate' if stop else 'promote')
        )
        return dict(action='diagnose' if stop else 'tier2', threshold=-.002,
                    unexplained_winner=winner_signal, route_status=route_status,
                    reason='Tier1 loss with unexplained positive slice; diagnose winner before abandoning route'
                    if (stop and winner_signal)
                    else ('Tier1 loss with no positive stress point' if stop else 'Tier1 continuation condition satisfied'))
    if tier == 2:
        positive = sum(max(0., p['spec_log_contribution']) for p in contributions)
        negative = -sum(min(0., p['spec_log_contribution']) for p in contributions)
        cancellation = min(positive, negative) > .002 and abs(positive - negative) < .25 * max(positive, negative)
        stop = estimate < 0 or cancellation
        route_status = (
            'continue_route_distill' if (stop and (winner_signal or cancellation))
            else ('reject_candidate' if stop else 'promote')
        )
        return dict(action='diagnose' if stop else 'tier3', threshold=0.,
                    positive_log_contribution=positive, negative_log_contribution=negative,
                    cancellation_floor=.002, cancellation_net_fraction=.25,
                    cancellation_trigger=cancellation,
                    unexplained_winner=winner_signal, route_status=route_status,
                    reason='Tier2 regression or arithmetic cancellation' if stop else 'Tier2 nonnegative continuation')
    return dict(action='full_complete', threshold=None, unexplained_winner=winner_signal,
                route_status='complete', reason='All 145 native Full points completed')


def fast_eval(args, receipt):
    env = dict(os.environ, PYTHONPATH=str(FAST_EVAL), PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(RUNTIME))
    command = [sys.executable, '-m', 'warmup_fp.ai_fast_eval', *map(str, args)]
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    save(receipt, dict(command=command, returncode=result.returncode, stdout=result.stdout, stderr=result.stderr))
    if result.returncode:
        raise RuntimeError('ai_fast_eval failed: ' + result.stderr)
    return json.loads(result.stdout)


def funnel(spec, dataset_path, baseline_path, baseline_impl_path, candidate_path, impl_path, output,
           nodes=runner.NODES, jobs=64):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    dataset, baseline = load(dataset_path), load(baseline_path)
    candidate = load(candidate_path)
    if baseline['identity']['binary_sha256'] != candidate['identity']['binary_sha256']:
        raise ValueError('Funnel cannot mix a frozen old binary baseline with a new candidate')
    dataset = refresh_dataset(dataset, baseline)
    save(output / 'dataset.json', dataset)
    # The A-only point plan is bound before any new candidate result is read.
    fast_eval(['plan-tier0', '--dataset', output / 'dataset.json', '--module', 'memory',
               '--mode', 'screening', '--strategy', 'bm_stratified_weight', '--first-wave', '29',
               '--screening-policy', 'score_neg_0.2pp', '--seed', '1', '--slots', str(jobs),
               '--output', output / 'fast_plan.json'], output / 'fast_plan_receipt.json')
    plan = load(output / 'fast_plan.json')
    if set(plan['first_wave']) != set(candidate['tiers']['1']):
        raise ValueError('Candidate Tier1 differs from the frozen A-only plan')
    baseline_impl, impl = load(baseline_impl_path), load(impl_path)
    stages = []
    for tier in (1, 2, 3):
        candidate = runner.evaluate(candidate_path, dataset, tier, nodes, jobs)
        names = candidate['tiers'][str(tier)]
        scoped = subset(candidate, names)
        metrics, contributions, ratios = diagnostics.score(dataset, baseline, scoped)
        scoped['summary'] = metrics
        verdict = auditor.audit(baseline, scoped, dataset, names,
                                spec['declared_config_changes'], baseline_impl, impl)
        save(output / f'tier{tier}_audit.json', verdict)
        if not verdict['passed']:
            raise ValueError('Formal tier rejected by independent audit: ' + str(verdict['errors']))
        candidate['summary'] = metrics
        save(candidate_path, candidate)
        controls = {p['id']: p for p in baseline['points'] if p['status'] == 'success'}
        measured = {p['id']: p for p in scoped['points'] if p['status'] == 'success'}
        stress = [(controls[n]['cycles'] / controls[n]['instructions']) /
                  (measured[n]['cycles'] / measured[n]['instructions']) - 1
                  for n in spec['stress_points'] if n in measured]
        choice = decision(tier, metrics['delta_spec06'], stress, contributions)
        result = dict(tier=tier, covered_points=len(measured), scope='full145' if tier == 3 else 'subset_estimate',
             metrics=metrics, benchmark_ratios=ratios, contributions=contributions, stress_gains=stress,
             decision=choice, unique_gem5_jobs=len(candidate['launches']),
             duplicate_gem5_jobs=len(candidate['launches']) - len(set(candidate['launches'])), agent_auto_accept=False)
        save(output / f'tier{tier}.json', result)
        stages.append(result)
        if tier == 1:
            save(output / 'fast_results.json', {n: measured[n]['cycles'] / measured[n]['instructions'] for n in names})
            fast_eval(['stream-decide', '--plan', output / 'fast_plan.json', '--results', output / 'fast_results.json',
                       '--state', output / 'fast_state.json', '--mode', 'screening', '--tiered'],
                      output / 'fast_decide_receipt.json')
        if choice['action'] in ('diagnose', 'full_complete'):
            break
    summary = dict(run_id=candidate['run_id'], tiers=stages, final_tier=stages[-1]['tier'],
                   full_signoff=stages[-1]['tier'] == 3, agent_auto_accept=False)
    save(output / 'funnel.json', summary)
    return summary


def marginal(dataset, baseline, control, candidate, names):
    """Compare three states on exactly the same covered points."""
    a, _, _ = diagnostics.score(dataset, baseline, subset(control, names))
    b, _, _ = diagnostics.score(dataset, baseline, subset(candidate, names))
    return {key: (1 + b[key]) / (1 + a[key]) - 1 if a[key] is not None and b[key] is not None else None
            for key in a}
