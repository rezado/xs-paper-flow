"""Audited Full tiers with fixed subset scope, reuse and measured stop decisions."""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

from . import auditor, diagnostics, mechanism, runner, profile
from .common import FAST_EVAL, ROOT, RUNTIME, check_population, load, save


def refresh_dataset(dataset, baseline):
    result = deepcopy(dataset)
    rows = {p['id']: p for p in baseline['points'] if p['status'] == 'success'}
    if set(rows) != set(baseline['population']):
        raise ValueError('Complete OFF baseline for the frozen population is required')
    check_population(dataset, baseline['identity']['profile_sha256'])
    for p in result['points']:
        row = rows[p['id']]
        p['baseline_cpi'] = row['cycles'] / row['instructions']
        p['seconds'] = row['wall_seconds']
    result.setdefault('limitations', []).append('A CPI and execution cost refreshed from this binary OFF; TEA vectors retain their declared historical selection scope.')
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


def decision(tier, estimate, stress_gains, contributions, policy=None, route_rows=None):
    """Fractions, not percent points; separates candidate rejection from route abandonment."""
    policy = policy or profile.DEFAULT_SCREEN
    if estimate is None:
        raise ValueError('Missing complete benchmark estimate for this tier')
    observed = contributions if route_rows is None else route_rows
    gains, losses = mechanism.split([p for p in observed if p.get('speedup') is not None])
    winner_signal = (bool(gains and losses) or
                     _unexplained_winner(contributions, policy['winner_gain'], policy['winner_contribution']) or
                     _unexplained_winner(observed, policy['winner_gain'], policy['winner_contribution']))
    if tier == 1:
        stop = estimate < policy['tier1_loss'] and not any(gain > 0 for gain in stress_gains)
        route_status = (
            'continue_route_distill' if (stop and winner_signal)
            else ('reject_candidate' if stop else 'promote')
        )
        return dict(action='diagnose' if stop else 'tier2', threshold=policy['tier1_loss'],
                    unexplained_winner=winner_signal, route_status=route_status,
                    reason='Tier1 loss with unexplained positive slice; diagnose winner before abandoning route'
                    if (stop and winner_signal)
                    else ('Tier1 loss with no positive stress point' if stop else 'Tier1 continuation condition satisfied'))
    if tier == 2:
        positive = sum(max(0., p['spec_log_contribution']) for p in contributions)
        negative = -sum(min(0., p['spec_log_contribution']) for p in contributions)
        cancellation = min(positive, negative) > policy['cancellation_floor'] and abs(positive - negative) < policy['cancellation_fraction'] * max(positive, negative)
        stop = estimate < policy['tier2_loss'] or cancellation
        route_status = (
            'continue_route_distill' if (stop and (winner_signal or cancellation))
            else ('reject_candidate' if stop else 'promote')
        )
        return dict(action='diagnose' if stop else 'tier3', threshold=policy['tier2_loss'],
                    positive_log_contribution=positive, negative_log_contribution=negative,
                    cancellation_floor=policy['cancellation_floor'], cancellation_net_fraction=policy['cancellation_fraction'],
                    cancellation_trigger=cancellation,
                    unexplained_winner=winner_signal, route_status=route_status,
                    reason='Tier2 regression or arithmetic cancellation' if stop else 'Tier2 nonnegative continuation')
    return dict(action='full_complete', threshold=None, unexplained_winner=winner_signal,
                route_status='complete', reason='All frozen population points completed')


def fast_eval(args, receipt):
    env = dict(os.environ, PYTHONPATH=str(FAST_EVAL), PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(RUNTIME))
    command = [sys.executable, '-m', 'warmup_fp.ai_fast_eval', *map(str, args)]
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    save(receipt, dict(command=command, returncode=result.returncode, stdout=result.stdout, stderr=result.stderr))
    if result.returncode:
        raise RuntimeError('ai_fast_eval failed: ' + result.stderr)
    return json.loads(result.stdout)


def funnel(spec, dataset_path, baseline_path, baseline_impl_path, candidate_path, impl_path, output,
           nodes=runner.NODES, jobs=runner.MAX_POOL_JOBS, expected_ini_diff=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    dataset, baseline = load(dataset_path), load(baseline_path)
    candidate = load(candidate_path)
    if baseline['identity']['binary_sha256'] != candidate['identity']['binary_sha256']:
        raise ValueError('Funnel cannot mix a frozen old binary baseline with a new candidate')
    # Membership is decided using only the frozen dataset and prior knowledge.
    # Refreshing timings must not reorder the registered sampling policy.
    if candidate['tiers'] != runner.tier_plan(dataset):
        raise ValueError('Candidate tiers differ from the frozen evaluation plan')
    save(output / 'fast_plan.json', dict(tiers=candidate['tiers'], first_wave=candidate['tiers']['1']))
    dataset = refresh_dataset(dataset, baseline)
    save(output / 'dataset.json', dataset)
    baseline_impl, impl = load(baseline_impl_path), load(impl_path)
    stages = []
    for tier in (1, 2, 3):
        candidate = runner.evaluate(candidate_path, dataset, tier, nodes, jobs)
        names = candidate['tiers'][str(tier)]
        scoped = subset(candidate, names)
        metrics, contributions, ratios = diagnostics.score(dataset, baseline, scoped)
        scoped['summary'] = metrics
        verdict = auditor.audit(baseline, scoped, dataset, names,
                                spec['declared_config_changes'], baseline_impl, impl,
                                expected_ini_diff=expected_ini_diff)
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
        # Extra Gate1 pairs protect the research route only. Tier estimates,
        # stress tests, cancellation and promotion use the audited tier above.
        route_rows = diagnostics.score(dataset, baseline, candidate)[1]
        choice = decision(tier, metrics['delta_spec06'], stress, contributions,
                          profile.screening(dataset), route_rows)
        choice['extra_winners'] = [r['id'] for r in route_rows
                                   if r['id'] not in measured and r['speedup'] >= mechanism.FLOOR]
        result = dict(tier=tier, covered_points=len(measured), scope='full_population' if tier == 3 else 'subset_estimate',
             metrics=metrics, benchmark_ratios=ratios, contributions=contributions, stress_gains=stress,
             decision=choice, unique_gem5_jobs=len(candidate['launches']),
             duplicate_gem5_jobs=len(candidate['launches']) - len(set(candidate['launches'])), agent_auto_accept=False)
        save(output / f'tier{tier}.json', result)
        stages.append(result)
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
