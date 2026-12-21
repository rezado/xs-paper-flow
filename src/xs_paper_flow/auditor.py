"""Independent read-only verification; hashes never replace denominator checks."""

from __future__ import annotations

import configparser
import fnmatch
import math
from pathlib import Path
import re
import shlex
import json
import hashlib
import difflib
import subprocess
import sys

from . import common, profile
from .common import PERF, check_population, load, sha256
from .schemas import validate


def flatten_ini(path):
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    if not parser.read(path):
        raise ValueError('Missing config.ini: ' + str(path))
    return {section + '.' + key: value for section in parser.sections()
            for key, value in parser[section].items()}


def _undeclared(changes, allowed):
    return {key: values for key, values in changes.items()
            if not any(fnmatch.fnmatchcase(key, p) for p in allowed)}


def ini_diff(before, after, allowed):
    a, b = flatten_ini(before), flatten_ini(after)
    changes = {key: [a.get(key), b.get(key)] for key in sorted(a.keys() | b.keys())
               if a.get(key) != b.get(key)}
    return _undeclared(changes, allowed)


def independent_counts(path):
    # Deliberately independent of runner.parse_stats.
    text = Path(path).read_text()
    if (not text.count('Begin Simulation Statistics')
            or text.count('Begin Simulation Statistics') != text.count('End Simulation Statistics')):
        raise ValueError('Truncated stats')
    last = text.rsplit('Begin Simulation Statistics', 1)[1].split('End Simulation Statistics', 1)[0]
    values = {}
    for line in last.splitlines():
        match = re.match(r'^(\S+)\s+([-+0-9.eE]+)(?:\s|$)', line)
        if match:
            values[match[1]] = float(match[2])
    return values


def verify_impl(impl, ledger):
    if impl is None:
        return False
    validate('impl_manifest', impl)
    if impl['identity'] != ledger['identity'] or impl['parameter_args'] != ledger['parameter_args']:
        return False
    if sha256(impl['source_patch']) != impl['source_patch_sha256']:
        return False
    git_sha = subprocess.check_output(['git', '-C', impl['worktree'], 'rev-parse', 'HEAD'], text=True).strip()
    if git_sha != ledger['identity']['git_sha']:
        return False
    if subprocess.run(['git', '-C', impl['worktree'], 'diff', '--quiet', 'HEAD'], capture_output=True).returncode:
        return False
    patch = subprocess.check_output(['git', '-C', impl['worktree'], 'diff', '--no-ext-diff',
                                    ledger['identity']['source_base_git_sha'], 'HEAD'])
    if hashlib.sha256(patch).hexdigest() != impl['source_patch_sha256']:
        return False
    adapter = dict(binary=impl['identity']['binary'], binary_sha256=impl['identity']['binary_sha256'],
                   source_patch_sha256=impl['source_patch_sha256'])
    command = [sys.executable, str(PERF / '01_audit/audit_identity.py'), 'identity',
               '--manifest', '/dev/stdin', '--build', impl['build_receipt'],
               '--source-patch', impl['source_patch']]
    import os
    result = subprocess.run(command, input=json.dumps(adapter), capture_output=True, text=True,
                            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
    return result.returncode == 0 and json.loads(result.stdout)['passed'] is True


def off_equivalence(frozen, fresh_off, points):
    """Cross-build functional proof only; never compute a performance ratio."""
    validate('eval_ledger', frozen)
    validate('eval_ledger', fresh_off)
    before = {p['id']: p for p in frozen['points'] if p['status'] == 'success'}
    after = {p['id']: p for p in fresh_off['points'] if p['status'] == 'success'}
    rows = []
    for name in points:
        if name not in before or name not in after:
            rows.append(dict(id=name, passed=False, error='Missing successful OFF pair'))
            continue
        a, b = before[name], after[name]
        folders = [Path(p['ini']).parent for p in (a, b)]
        values = []
        for p in (a, b):
            values.append(''.join(line for line in Path(p['stats']).read_text().splitlines(keepends=True)
                                  if not (line.split() and line.split()[0].startswith('host'))))
        names = [{str(p.relative_to(folder)) for p in folder.rglob('*')
                  if p.is_file() and 'profile' not in p.relative_to(folder).parts and p.name != 'stats.txt'}
                 for folder in folders]
        changed = []
        for relative in sorted(names[0] & names[1]):
            raw = [(folder / relative).read_bytes().replace(str(folder).encode(), b'<M5OUT>') for folder in folders]
            if raw[0] != raw[1]:
                changed.append(relative)
        stats_match = values[0] == values[1]
        row = dict(id=name, ini_zero_diff=not ini_diff(a['ini'], b['ini'], []),
             roi_counts_equal=(a['instructions'], a['cycles']) == (b['instructions'], b['cycles']),
             nonhost_stats_byte_equal=stats_match, deterministic_file_sets_equal=names[0] == names[1],
             deterministic_files=len(names[0]), changed_files=changed,
             stats_diff=[] if stats_match else list(difflib.unified_diff(values[0].splitlines(), values[1].splitlines()))[:60])
        row['passed'] = (row['ini_zero_diff'] and row['roi_counts_equal'] and stats_match
                         and names[0] == names[1] and not changed
                         and a['checkpoint_sha256'] == b['checkpoint_sha256']
                         and a['difftest_failures'] == b['difftest_failures'] == 0)
        rows.append(row)
    return dict(comparison_kind='OFF_functional_equivalence_only', baseline_run_id=frozen['run_id'],
        candidate_run_id=fresh_off['run_id'], points=rows, passed=bool(rows) and all(p['passed'] for p in rows),
        performance_delta=None, agent_auto_accept=False)


def independently_weighted_scores(dataset, raw_cpis):
    """Recompute the published arithmetic independently of diagnostics.score."""
    coverage, lengths, bm_lengths = {}, {}, {}
    for p in dataset['points']:
        coverage[p['workload']] = coverage.get(p['workload'], 0.) + p['weight']
        lengths[p['workload']] = p['instructions']
    workload_bm = {p['workload']: p['benchmark'] for p in dataset['points']}
    for wl, length in lengths.items():
        bm = workload_bm[wl]
        bm_lengths[bm] = bm_lengths.get(bm, 0.) + length
    before, after, suites = {}, {}, {}
    for p in dataset['points']:
        bm, wl, name = p['benchmark'], p['workload'], p['id']
        suites[bm] = p['suite']
        if name not in raw_cpis[0] or name not in raw_cpis[1]:
            continue
        weight = p['weight'] / coverage[wl] * lengths[wl] / bm_lengths[bm]
        before[bm] = before.get(bm, 0.) + weight * raw_cpis[0][name]
        after[bm] = after.get(bm, 0.) + weight * raw_cpis[1][name]
    answer = {}
    for key, members in [('delta_spec06', list(suites)),
                         ('delta_specint', [b for b in suites if suites[b] == 'int']),
                         ('delta_specfp', [b for b in suites if suites[b] == 'fp'])]:
        answer[key] = (math.expm1(math.fsum(math.log(before[b] / after[b]) for b in members) / len(members))
                       if members and set(members) <= before.keys() else None)
    return answer


def audit(baseline, candidate, dataset, expected_points=None, allowed_changes=None,
          baseline_impl=None, candidate_impl=None, expected_ini_diff=None):
    errors, evidence, checks = [], [], {}
    for label, ledger in [('baseline', baseline), ('candidate', candidate)]:
        try:
            validate('eval_ledger', ledger)
            checks[label + '_contract'] = True
        except ValueError as exc:
            checks[label + '_contract'] = False
            errors.append(str(exc))
    a, b = baseline['identity'], candidate['identity']
    checks['same_measurement'] = all(baseline[k] == candidate[k] == profile.measurement(dataset)[k] for k in profile.DEFAULT_MEASUREMENT)
    checks['same_binary'] = a['binary_sha256'] == b['binary_sha256']
    checks['same_source_base'] = a['source_base_git_sha'] == b['source_base_git_sha']
    checks['source_revision_valid'] = all(re.fullmatch(r'[0-9a-f]{40}', x[k]) is not None
        for x in (a, b) for k in ('git_sha', 'source_base_git_sha'))
    try:
        checks['build_identity_proven'] = verify_impl(baseline_impl, baseline) and verify_impl(candidate_impl, candidate)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        checks['build_identity_proven'] = False
        errors.append(str(exc))
    for name in ('ref_sha256', 'config_script_sha256', 'profile_sha256', 'restorer_sha256'):
        checks['same_' + name] = a[name] == b[name]
    checks['auto_accept_disabled'] = baseline['agent_auto_accept'] is False and candidate['agent_auto_accept'] is False
    allowed = allowed_changes if allowed_changes is not None else []
    checks['whitelist_bound_to_spec'] = (candidate['declared_config_changes'] == allowed
        and all(pattern.startswith('system.') and not pattern.startswith('system.*')
                for pattern in allowed))
    population = {p['id'] for p in dataset['points']}
    checks['population_complete'] = (bool(population) and len(population) == len(dataset['points']) and set(baseline['population']) == population
                                     and set(candidate['population']) == population)
    wanted = set(expected_points if expected_points is not None else candidate['tiers']['3'])
    checks['declared_scope_valid'] = bool(wanted) and wanted <= population
    rows = [{p['id']: p for p in ledger['points'] if p['status'] == 'success'}
            for ledger in (baseline, candidate)]
    checks['scope_complete'] = wanted <= rows[0].keys() and wanted <= rows[1].keys()
    checks['zero_duplicate_jobs'] = all(len(v['launches']) == len(set(v['launches'])) for v in (baseline, candidate))
    checks['artifact_integrity'] = True
    checks['native_flags_and_window'] = True
    checks['raw_denominators_match'] = True
    checks['raw_counters_match'] = True
    checks['normal_terminal_and_difftest'] = True
    checks['ini_whitelist_only'] = True
    if expected_ini_diff is not None:
        checks['expected_ini_diff'] = checks['scope_complete']
    checks['checkpoint_identity'] = True
    checks['launch_identity_and_seed'] = True
    for identity in (a, b):
        for file_key, hash_key in [('binary', 'binary_sha256'), ('ref', 'ref_sha256'),
                                    ('config_script', 'config_script_sha256')]:
            try:
                if sha256(identity[file_key]) != identity[hash_key]:
                    raise ValueError('Hash mismatch: ' + identity[file_key])
                evidence.append(identity[file_key])
            except (OSError, ValueError) as exc:
                checks['artifact_integrity'] = False
                errors.append(str(exc))
    checkpoint_hashes = {}
    raw_cpis = [{}, {}]
    for name in sorted(wanted & rows[0].keys() & rows[1].keys()):
        left, right = rows[0][name], rows[1][name]
        if not left['checkpoint_sha256'] or left['checkpoint_sha256'] != right['checkpoint_sha256']:
            checks['checkpoint_identity'] = False
        try:
            actual = ini_diff(left['ini'], right['ini'], [])
            drift = _undeclared(actual, allowed)
            if drift:
                checks['ini_whitelist_only'] = False
                errors.append(name + ': undeclared INI drift ' + str(drift))
            if expected_ini_diff is not None and actual != expected_ini_diff:
                checks['expected_ini_diff'] = False
                errors.append(f'{name}: expected INI changes {expected_ini_diff}, observed {actual}')
        except (OSError, ValueError, configparser.Error) as exc:
            checks['ini_whitelist_only'] = False
            if expected_ini_diff is not None:
                checks['expected_ini_diff'] = False
            errors.append(str(exc))
        for side, (ledger, row) in enumerate(((baseline, left), (candidate, right))):
            try:
                for key in ('ini', 'stats', 'log'):
                    if sha256(row[key]) != row[key + '_sha256']:
                        raise ValueError('Hash mismatch: ' + row[key])
                    evidence.append(row[key])
                ini = flatten_ini(row['ini'])
                cpus = [key[:-5] for key, v in ini.items() if key.endswith('.type') and v in ('BaseO3CPU', 'DerivO3CPU', 'RiscvO3CPU')]
                if len(cpus) != 1:
                    raise ValueError('Single CPU configuration required')
                cpu = cpus[0]
                for flag in ('enable_difftest', 'enable_mem_dedup', 'enableTea', 'enableDip'):
                    if ini.get(cpu + '.' + flag) not in ('true', 'True'):
                        checks['native_flags_and_window'] = False
                warmup, roi = ledger['warmup_instructions'], ledger['roi_instructions']
                if ini.get(cpu + '.warmupInstCount') != str(warmup) or ini.get(cpu + '.max_insts_any_thread') != str(warmup + roi):
                    checks['native_flags_and_window'] = False
                counts = independent_counts(row['stats'])
                if any(counts.get(key) != value for key, value in row['counters'].items()):
                    checks['raw_counters_match'] = False
                blocks = re.findall(r'Begin Simulation Statistics(.*?)End Simulation Statistics',
                                    Path(row['stats']).read_text(), re.S)
                matches = [re.search(r'^' + re.escape(cpu) + r'\.committedInsts\s+(\d+)', block, re.M) for block in blocks]
                if any(m is None for m in matches):
                    raise ValueError('Missing raw retired-instruction denominator')
                retired = [int(m[1]) for m in matches]
                if len(retired) != 2 or retired[0] < warmup or sum(retired) < warmup + roi or retired[1] <= 0:
                    checks['raw_denominators_match'] = False
                if (counts.get(cpu + '.committedInsts') != row['instructions'] or row['instructions'] <= 0
                        or counts.get(cpu + '.numCycles') != row['cycles'] or row['cycles'] <= 0):
                    checks['raw_denominators_match'] = False
                if counts.get(cpu + '.committedInsts', 0) > 0 and counts.get(cpu + '.numCycles', 0) > 0:
                    raw_cpis[side][name] = counts[cpu + '.numCycles'] / counts[cpu + '.committedInsts']
                text = Path(row['log']).read_text(errors='replace')
                terminals = re.findall(r'^Exiting @ tick \d+ because (.+)$', text, re.M)
                if (not terminals or terminals[-1] != 'a thread reached the max instruction count'
                        or re.search(r'DIFFTEST MISMATCH|(?:DiffTest|difftest).*(?:failed|mismatch)|Assertion.*failed|panic:|fatal:', text)
                        or row['returncode'] != 0 or row['difftest_failures'] != 0):
                    checks['normal_terminal_and_difftest'] = False
                folder = Path(row['log']).parent
                launch = load(folder / 'launch.json')
                command, job = launch['command'], launch['job']
                identity = ledger['identity']
                checkpoint = common.checkpoint_path(name, dataset)
                if Path(job['checkpoint']).resolve() != checkpoint.resolve():
                    checks['checkpoint_identity'] = False
                else:
                    key = str(checkpoint)
                    if key not in checkpoint_hashes:
                        checkpoint_hashes[key] = sha256(checkpoint)
                    if checkpoint_hashes[key] != row['checkpoint_sha256']:
                        checks['checkpoint_identity'] = False
                driver = Path(command[2])
                expected_driver = (f'import runpy,sys\nfrom _m5 import core\ncore.seedRandom({ledger["seed"]})\n'
                    + f'sys.path.insert(0, {str(Path(identity["config_script"]).parent.parent)!r})\n'
                    + f'runpy.run_path({identity["config_script"]!r}, run_name="__m5_main__")\n')
                if (job.get('measurement', profile.DEFAULT_MEASUREMENT) != {k: ledger[k] for k in profile.DEFAULT_MEASUREMENT}
                        or job['identity'] != identity or job['id'] != name
                        or job['parameter_args'] != ledger['parameter_args']
                        or command[0] != identity['binary'] or driver.read_text() != expected_driver
                        or '--difftest-ref-so=' + identity['ref'] not in command
                        or '--generic-rv-cpt=' + job['checkpoint'] not in command
                        or '--gcpt-restorer=' + str(common.restorer_path()) not in command
                        or ini.get(cpu + '.difftest_ref_so') != identity['ref']
                        or launch['checkpoint_sha256'] != row['checkpoint_sha256']):
                    checks['launch_identity_and_seed'] = False
                logged = [shlex.split(line.removeprefix('command line: ')) for line in text.splitlines()
                          if line.startswith('command line: ')]
                if logged != [command]:
                    checks['launch_identity_and_seed'] = False
                evidence.extend([str(folder / 'launch.json'), str(driver)])
            except (OSError, ValueError, KeyError) as exc:
                checks['artifact_integrity'] = False
                errors.append(name + ': ' + str(exc))
    try:
        checks['weight_conservation'] = check_population(dataset, a['profile_sha256'])
        checks['restorer_identity_proven'] = (sha256(common.restorer_path()) == a['restorer_sha256'])
    except (OSError, ValueError) as exc:
        checks['weight_conservation'] = False
        checks['restorer_identity_proven'] = False
        errors.append(str(exc))
    calculated = independently_weighted_scores(dataset, raw_cpis) if checks['weight_conservation'] else dict.fromkeys(candidate['summary'])
    checks['weighted_formula_conservation'] = checks['weight_conservation'] and all(
        value is None or (calculated[key] is not None and math.isclose(value, calculated[key], rel_tol=1e-9, abs_tol=1e-12))
        for key, value in candidate['summary'].items())
    errors.extend(key for key, value in checks.items() if not value and key not in errors)
    passed = all(checks.values())
    return validate('audit_verdict', dict(schema_version=1, paper_id=candidate['paper_id'],
        baseline_run_id=baseline['run_id'], candidate_run_id=candidate['run_id'],
        passed=passed, full_signoff=passed and wanted == population,
        checks=checks, evidence=sorted(set(evidence)), errors=errors, agent_auto_accept=False))
