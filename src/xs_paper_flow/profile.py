"""Suite-neutral evaluation policy; budgets and sensitive points are data."""

import math
from pathlib import PurePosixPath

from .common import digest

# Defaults are protocol defaults, not restrictions; old ledgers remain readable.
DEFAULT_MEASUREMENT = dict(seed=1, warmup_instructions=20_000_000, roi_instructions=20_000_000)
DEFAULT_SCREEN = dict(tier1_loss=-.002, tier2_loss=0., winner_gain=.05,
                      winner_contribution=.002, cancellation_floor=.002,
                      cancellation_fraction=.25)


def measurement(dataset):
    result = dict(DEFAULT_MEASUREMENT, **dataset.get('measurement', {}))
    if set(result) != set(DEFAULT_MEASUREMENT):
        raise ValueError('Unknown measurement policy key')
    if any(type(v) is not int for v in result.values()) or result['seed'] < 0 or min(
            result['warmup_instructions'], result['roi_instructions']) <= 0:
        raise ValueError('Require nonnegative seed and positive measurement windows')
    return result


def screening(dataset):
    result = dict(DEFAULT_SCREEN, **dataset.get('screening', {}))
    if set(result) != set(DEFAULT_SCREEN):
        raise ValueError('Unknown screening policy key')
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in result.values()):
        raise ValueError('Screening thresholds must be finite numbers')
    if any(result[k] < 0 for k in ('winner_gain', 'winner_contribution', 'cancellation_floor', 'cancellation_fraction')):
        raise ValueError('Screening magnitudes cannot be negative')
    if result['cancellation_fraction'] > 1:
        raise ValueError('Cancellation fraction cannot exceed one')
    return result


def plan(dataset):
    points = dataset['points']
    lookup = {p['id']: p for p in points}
    if not points or len(lookup) != len(points):
        raise ValueError('Require nonempty unique point population')
    for name in lookup:
        path = PurePosixPath(name)
        if not name or path.is_absolute() or '..' in path.parts or '\x00' in name:
            raise ValueError('Point IDs must be safe relative identifiers')
    # Pre-registered mechanism points supplement representative points. Never
    # select based on candidate observations in the same experiment.
    policy = dataset.get('selection', {})
    if set(policy) - {'sensitive_points', 'guard_points', 'first_wave_budget', 'second_wave_budget'}:
        raise ValueError('Unknown selection policy key')
    selected = list(dict.fromkeys(policy.get('sensitive_points', []) + policy.get('guard_points', [])))
    if not set(selected) <= lookup.keys():
        raise ValueError('Sensitive/guard point outside population')
    totals = {}
    for p in points:
        totals[p['workload']] = totals.get(p['workload'], 0.) + p['weight']
    def rank(p):
        return (p['weight'] / totals[p['workload']] * p['instructions'] * p.get('baseline_cpi', 1.), p['id'])
    def cover(field):
        for group in sorted({p[field] for p in points}):
            representative = max((p for p in points if p[field] == group), key=rank)['id']
            if representative not in selected:
                selected.append(representative)
    def fill(budget):
        if budget is None:
            return
        if type(budget) is not int or budget < len(selected) or budget > len(points):
            raise ValueError('Tier budget cannot omit required representative and mechanism points')
        candidates = sorted((p for p in points if p['id'] not in selected), key=rank, reverse=True)
        selected.extend(p['id'] for p in candidates[:budget-len(selected)])
    cover('benchmark')
    fill(policy.get('first_wave_budget'))
    first = selected.copy()
    cover('workload')
    fill(policy.get('second_wave_budget'))
    second = selected.copy()
    selected.extend(p['id'] for p in sorted(points, key=lambda p: (-p.get('seconds', 0), p['id']))
                    if p['id'] not in selected)
    return {'1': first, '2': second, '3': selected}


def identity(dataset):
    """Bind point membership, measurement and decision policy independently of runtime estimates."""
    return digest(dict(points=[{k: v for k, v in p.items() if k not in ('seconds', 'baseline_cpi', 'tea')}
                               for p in dataset['points']], measurement=measurement(dataset),
                       screening=screening(dataset), selection=dataset.get('selection', {})))
