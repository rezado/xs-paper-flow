"""Contracts and provenance checks for the residual-prefetch loop."""

from pathlib import Path

from .common import digest, load, sha256
from .schemas import validate_type, PrefetchSplit, PrefetchInputs, PatternFamilies


def split_points(split):
    validate_type(split, PrefetchSplit)
    points = split['points']
    if len({p['id'] for p in points}) != len(points):
        raise ValueError('Duplicate split point')
    if {p['partition'] for p in points} != {'train', 'screen', 'holdout'}:
        raise ValueError('Require nonempty train, screen and holdout')
    owners = {}
    for p in points:
        if len(p['checkpoint_sha256']) != 64:
            raise ValueError('Require checkpoint SHA-256')
        old = owners.setdefault(p['checkpoint_sha256'], p['partition'])
        if old != p['partition']:
            raise ValueError('Checkpoint overlaps partitions')
    return {p['id']: p for p in points}


def check_inputs(split, inputs, stage='explore'):
    points = split_points(split)
    validate_type(inputs, PrefetchInputs)
    if inputs['split_sha256'] != digest(split):
        raise ValueError('Split changed after input freeze')
    allowed = {'holdout'} if stage == 'holdout' else {'train', 'screen'}
    identities = set()
    for r in inputs['runs']:
        if r['point'] not in points or points[r['point']]['partition'] not in allowed:
            raise ValueError('Partition leakage: ' + r['point'])
        identity = (r['baseline'], r['point'])
        if identity in identities:
            raise ValueError('Duplicate baseline/point input')
        identities.add(identity)
        if r['instructions'] <= 0 or r['weight'] <= 0:
            raise ValueError('Positive actual denominator and weight required')
        for field in ('trace', 'stats', 'tea', 'dip'):
            path, expected = r[field], r[field + '_sha256']
            if (path is None) != (expected is None):
                raise ValueError('Incomplete artifact identity: ' + field)
            if path is not None and sha256(path) != expected:
                raise ValueError('Artifact changed: ' + str(path))
    if not identities:
        raise ValueError('No trace inputs')
    return points


def check_families(value, split, inputs, cases):
    validate_type(value, PatternFamilies)
    check_inputs(split, inputs)
    if (value['split_sha256'] != digest(split) or value['inputs_sha256'] != digest(inputs)
            or value['minimal_cases_sha256'] != digest(cases)):
        raise ValueError('Family evidence identity mismatch')
    known = {(r['baseline'], r['point']) for r in inputs['runs']}
    evidence = {c['id']: c for c in cases['cases'] if c['passed']}
    ids = set()
    for f in value['families']:
        if f['id'] in ids or not f['targets'] or not f['evidence']:
            raise ValueError('Require unique families, targets and runnable evidence')
        ids.add(f['id'])
        if not 0 <= f['coverage_upper_bound'] <= 1 or not 0 < f['hardware_budget_bytes'] <= 8192:
            raise ValueError('Invalid coverage or state budget')
        if not f['guard_points'] or any(p not in {r[1] for r in known} for p in f['guard_points']):
            raise ValueError('Guard points must belong to exploration inputs')
        witnessed = set()
        for e in f['evidence']:
            if e not in evidence:
                raise ValueError('Family lacks passed minimal case: ' + e)
            c = evidence[e]
            if (c['baseline'], c['point']) not in known:
                raise ValueError('Minimal case outside inputs')
            if c.get('ai_proof'):
                proof = c['ai_proof']
                if (sha256(proof['receipt']) != proof['receipt_sha256'] or
                        sha256(proof['header']) != proof['header_sha256'] or
                        not load(proof['receipt'])['passed']):
                    raise ValueError('Invalid AI minimal case receipt')
            witnessed.add(c['pc_key'])
            if sha256(c['slice']) != c['slice_sha256']:
                raise ValueError('Minimal slice changed')
        if not set(f['targets']) <= witnessed:
            raise ValueError('Unverified family target')
    if not ids:
        raise ValueError('No verified pattern families')
    return value


def audit_workspace(split, protected_artifacts, workspace):
    """Detect accidentally copied or symlinked holdout files by content."""
    points = split_points(split)
    protected = set()
    for a in protected_artifacts:
        if points[a['point']]['partition'] != 'holdout':
            raise ValueError('Protected inventory must contain only holdout')
        protected.add(a['sha256'])
    leaks = [str(p.resolve()) for p in Path(workspace).rglob('*')
             if p.is_file() and sha256(p) in protected]
    if leaks:
        raise ValueError('Holdout artifact in exploration workspace: ' + ', '.join(leaks))
    return dict(passed=True, protected_artifacts=len(protected))
