"""Independent read-only verification; hashes never replace denominator checks."""

from __future__ import annotations

import configparser
import fnmatch
import math
from pathlib import Path
import re

from .common import load, sha256
from .schemas import validate


def flatten_ini(path):
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    if not parser.read(path):
        raise ValueError('Missing config.ini: ' + str(path))
    return {section + '.' + key: value for section in parser.sections()
            for key, value in parser[section].items()}


def ini_diff(before, after, allowed):
    a, b = flatten_ini(before), flatten_ini(after)
    return {key: [a.get(key), b.get(key)] for key in sorted(a.keys() | b.keys())
            if a.get(key) != b.get(key) and not any(fnmatch.fnmatchcase(key, p) for p in allowed)}


def independent_counts(path):
    # Deliberately independent of runner.parse_stats.
    text = Path(path).read_text()
    if 'End Simulation Statistics' not in text:
        raise ValueError('Truncated stats')
    last = text.rsplit('Begin Simulation Statistics', 1)[1].split('End Simulation Statistics', 1)[0]
    values = {}
    for line in last.splitlines():
        match = re.match(r'^(\S+)\s+([-+0-9.eE]+)(?:\s|$)', line)
        if match:
            values[match[1]] = float(match[2])
    return values


def audit(baseline, candidate, dataset, expected_points=None):
    errors, evidence, checks = [], [], {}
    for label, ledger in [('baseline', baseline), ('candidate', candidate)]:
        try:
            validate('eval_ledger', ledger)
            checks[label + '_contract'] = True
        except ValueError as exc:
            checks[label + '_contract'] = False
            errors.append(str(exc))
    a, b = baseline['identity'], candidate['identity']
    checks['same_binary'] = a['binary_sha256'] == b['binary_sha256']
    checks['same_source_base'] = a['source_base_git_sha'] == b['source_base_git_sha']
    for name in ('ref_sha256', 'config_script_sha256', 'profile_sha256', 'restorer_sha256'):
        checks['same_' + name] = a[name] == b[name]
    checks['auto_accept_disabled'] = baseline['agent_auto_accept'] is False and candidate['agent_auto_accept'] is False
    population = {p['id'] for p in dataset['points']}
    checks['population_complete'] = (len(population) == 145 and set(baseline['population']) == population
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
    checks['normal_terminal_and_difftest'] = True
    checks['ini_whitelist_only'] = True
    checks['checkpoint_identity'] = True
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
    for name in sorted(wanted & rows[0].keys() & rows[1].keys()):
        left, right = rows[0][name], rows[1][name]
        if not left['checkpoint_sha256'] or left['checkpoint_sha256'] != right['checkpoint_sha256']:
            checks['checkpoint_identity'] = False
        try:
            drift = ini_diff(left['ini'], right['ini'], candidate['declared_config_changes'])
            if drift:
                checks['ini_whitelist_only'] = False
                errors.append(name + ': undeclared INI drift ' + str(drift))
        except (OSError, ValueError, configparser.Error) as exc:
            checks['ini_whitelist_only'] = False
            errors.append(str(exc))
        for row in (left, right):
            try:
                for key in ('ini', 'stats', 'log'):
                    if sha256(row[key]) != row[key + '_sha256']:
                        raise ValueError('Hash mismatch: ' + row[key])
                    evidence.append(row[key])
                ini = flatten_ini(row['ini'])
                cpus = [key[:-5] for key, v in ini.items() if key.endswith('.type') and v in ('DerivO3CPU', 'RiscvO3CPU')]
                if len(cpus) != 1:
                    raise ValueError('Single CPU configuration required')
                cpu = cpus[0]
                for flag in ('enable_difftest', 'enable_mem_dedup', 'enableTea', 'enableDip'):
                    if ini.get(cpu + '.' + flag) not in ('true', 'True'):
                        checks['native_flags_and_window'] = False
                if ini.get(cpu + '.warmupInstCount') != '20000000' or ini.get(cpu + '.max_insts_any_thread') != '40000000':
                    checks['native_flags_and_window'] = False
                counts = independent_counts(row['stats'])
                if (counts.get(cpu + '.committedInsts') != row['instructions'] or row['instructions'] != 20000000
                        or counts.get(cpu + '.numCycles') != row['cycles'] or row['cycles'] <= 0):
                    checks['raw_denominators_match'] = False
                text = Path(row['log']).read_text(errors='replace')
                if ('a thread reached the max instruction count' not in text
                        or re.search(r'DIFFTEST MISMATCH|(?:DiffTest|difftest).*(?:failed|mismatch)|panic:|fatal:', text)
                        or row['returncode'] != 0 or row['difftest_failures'] != 0):
                    checks['normal_terminal_and_difftest'] = False
            except (OSError, ValueError, KeyError) as exc:
                checks['artifact_integrity'] = False
                errors.append(name + ': ' + str(exc))
    # Verify full-profile weights; missing inputs never disappear from denominator.
    workloads = {}
    for p in dataset['points']:
        workloads.setdefault(p['workload'], []).append(p)
    checks['weight_conservation'] = len(workloads) == 55
    benchmarks = {}
    for points in workloads.values():
        total = math.fsum(p['weight'] for p in points)
        if total <= 0 or any(not math.isfinite(p['weight']) or p['weight'] <= 0 for p in points):
            checks['weight_conservation'] = False
        benchmarks.setdefault(points[0]['benchmark'], []).extend(
            (p['instructions'], p['weight'] / total) for p in points)
    checks['weight_conservation'] &= len(benchmarks) == 29
    errors.extend(key for key, value in checks.items() if not value and key not in errors)
    passed = all(checks.values())
    return validate('audit_verdict', dict(schema_version=1, paper_id=candidate['paper_id'],
        baseline_run_id=baseline['run_id'], candidate_run_id=candidate['run_id'],
        passed=passed, full_signoff=passed and wanted == population,
        checks=checks, evidence=sorted(set(evidence)), errors=errors, agent_auto_accept=False))
