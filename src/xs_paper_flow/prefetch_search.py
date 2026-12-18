"""Bounded C++ synthesis, sandbox replay, feedback and GEM5 export."""

import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess

from .common import digest, load, save, sha256
from .prefetch_contracts import check_families, check_inputs

ASSETS = Path(__file__).with_name('prefetch_assets')
RESPONSE_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        k: {'type': 'string'} for k in ('name', 'family_id', 'mechanism', 'state_layout', 'header')
    } | {'read_ports': {'type': 'integer'}, 'write_ports': {'type': 'integer'},
         'latency_cycles': {'type': 'integer'}},
    'required': ['name', 'family_id', 'mechanism', 'state_layout', 'header',
                 'read_ports', 'write_ports', 'latency_cycles']}


def limits():
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (16*1024**2, 16*1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def validate_header(source):
    # Restrict the compilation surface as well as runtime execution.
    text = re.sub(r'//[^\n]*|/\*.*?\*/', '', source, flags=re.S)
    includes = re.findall(r'^\s*#\s*include\s*([^\n]+)', text, re.M)
    allowed = {'"subprefetcher.hh"', '<array>', '<cstdint>', '<cstddef>', '<algorithm>', '<limits>'}
    if any(i.strip() not in allowed for i in includes):
        raise ValueError('Candidate includes unsupported dependencies')
    if re.search(r'^\s*#\s*(?!include\b|pragma\s+once\b)', text, re.M):
        raise ValueError('Unsupported preprocessor directive')
    if re.search(r'\b(new|delete|malloc|free|realloc|extern|asm|__asm__|thread_local|volatile|system|syscall|fopen|open|socket|printf|puts|cout|cerr|cin|fstream|iostream|getenv|main|_Pragma|__attribute__)\b', text):
        raise ValueError('Candidate must use bounded self-contained state')
    if not re.search(r'namespace\s+candidate\s*\{', text):
        raise ValueError('Expected namespace candidate')
    body = re.sub(r'^\s*#.*$', '', text, flags=re.M)
    body = re.sub(r'"(?:\\.|[^"\\])*"', '""', body)
    while match := re.search(r'namespace\s+candidate\s*\{', body):
        start, end, depth = match.start(), match.end(), 1
        while end < len(body) and depth:
            depth += (body[end] == '{') - (body[end] == '}')
            end += 1
        if depth:
            raise ValueError('Unbalanced candidate namespace')
        body = body[:start] + body[end:]
    if body.strip(' \t\n;'):
        raise ValueError('All candidate declarations must be inside namespace candidate')



def check_state_ast(output):
    """Reject storage outside the budgeted object, including pointer fields."""
    command = ['clang++', '-std=c++17', '-Wno-pragma-once-outside-header', '-x', 'c++', '-fsyntax-only',
               '-Xclang', '-ast-dump=json', '-Xclang', '-ast-dump-filter=candidate', 'candidate.hh']
    checked(command, output, 45, output/'state-ast.json')
    raw = (output/'state-ast.json').read_text()
    decoder, position = json.JSONDecoder(), 0
    def visit(node, in_function=False, in_record=False):
        kind = node.get('kind', '')
        in_function |= kind in ('FunctionDecl','CXXMethodDecl','CXXConstructorDecl','CXXDestructorDecl')
        in_record |= kind in ('RecordDecl','CXXRecordDecl')
        typ = node.get('type', {}).get('desugaredQualType', node.get('type', {}).get('qualType', ''))
        if kind == 'FieldDecl' and any(v in typ for v in ('*','&')):
            raise ValueError('Pointer/reference state is not budgeted hardware storage')
        if kind == 'VarDecl' and (not in_function or node.get('storageClass') == 'static'):
            if not ((in_record or in_function) and node.get('constexpr')
                    and not any(v in typ for v in ('*','&','[','<'))):
                raise ValueError('Candidate has storage outside Predictor')
        for child in node.get('inner', []):
            visit(child, in_function, in_record)
    while position < len(raw):
        if raw[position].isspace():
            position += 1
            continue
        node, position = decoder.raw_decode(raw, position)
        visit(node)


def checked(command, cwd, timeout, log):
    with Path(log).open('w') as stream:
        result = subprocess.run(command, cwd=cwd, env=dict(PATH=os.environ.get('PATH', '/usr/bin:/bin'), TMPDIR=str(cwd), LANG='C'),
            stdout=stream, stderr=subprocess.STDOUT, preexec_fn=limits, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f'Command failed ({result.returncode}): {log}')


def replay(header, cases, output, budget=4096, latency=80, entries=512, issue_gap=1, ports=1,
           min_coverage=.001, cross_page=False, translation_latency=64, translation_entries=8):
    """Compile once; execute each trace in a network/filesystem namespace."""
    if not cases:
        raise ValueError('Replay needs nonempty minimal cases')
    if not shutil.which('clang++'):
        raise RuntimeError('Replay requires clang++ for storage contract inspection')
    if not shutil.which('bwrap'):
        raise RuntimeError('Replay requires bubblewrap (bwrap) for isolated execution')
    if not 0 < budget <= 8192 or min(latency, entries, issue_gap, ports) <= 0:
        raise ValueError('Invalid replay hardware limits')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    source = Path(header).read_text()
    validate_header(source)
    (output / 'candidate.hh').write_text(source)
    shutil.copyfile(ASSETS / 'subprefetcher.hh', output / 'subprefetcher.hh')
    shutil.copyfile(ASSETS / 'replay.cc', output / 'replay.cc')
    command = ['g++', '-std=c++17', '-O2', '-Wall', '-Wextra', '-Werror',
               '-fsanitize=undefined,bounds', '-fno-sanitize-recover=all',
               '-DSTATE_BUDGET=' + str(budget), 'replay.cc', '-o', 'replay']
    receipt = dict(header_sha256=sha256(header), contract_sha256=sha256(ASSETS / 'subprefetcher.hh'),
        compiler=subprocess.check_output(['g++', '--version'], text=True).splitlines()[0],
        harness_sha256=sha256(ASSETS/'replay.cc'),
        compile_command=command, model=dict(latency_cycles=latency, entries=entries,
        issue_gap_cycles=issue_gap, issue_ports=ports, min_coverage=min_coverage,
        cross_page=cross_page, translation_latency_cycles=translation_latency,
        translation_entries=translation_entries), results=[], passed=False)
    save(output / 'receipt.json', receipt)
    checked(command, output, 45, output / 'compile.log')
    check_state_ast(output)
    receipt['state_ast_sha256'] = sha256(output/'state-ast.json')
    receipt['replay_binary_sha256'] = sha256(output/'replay')
    for i, case in enumerate(cases):
        if sha256(case['replay']) != case['replay_sha256']:
            raise ValueError('Replay input changed')
        shutil.copyfile(case['replay'], output / 'trace.txt')
        sandbox = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session']
        for path in ('/usr', '/lib', '/lib64'):
            if Path(path).exists():
                sandbox += ['--ro-bind', path, path]
        sandbox += ['--proc', '/proc', '--dev', '/dev', '--ro-bind', str(output), '/work',
                    '--chdir', '/work', '/work/replay', '/work/trace.txt', str(latency),
                    str(entries), str(issue_gap), str(ports), str(int(case['pc'], 0)),
                    str(int(cross_page)), str(translation_latency), str(translation_entries)]
        log = output / f'replay-{i}.json'
        checked(sandbox, output, 15, log)
        result = load(log)
        result.update(case_id=case['id'], pc_key=case['pc_key'], point=case['point'], pc=case['pc'],
                      replay_sha256=case['replay_sha256'])
        receipt['results'].append(result)
    sums = {k: sum(r[k] for r in receipt['results']) for k in
            ('accesses', 'residual_misses', 'issued', 'useful', 'late', 'unused', 'port_drops',
             'target_misses', 'target_useful', 'target_late', 'cross_page_issued',
             'cross_page_useful', 'translation_drops')}
    receipt.update(totals=sums, state_bytes=receipt['results'][0]['state_bytes'],
        coverage=sums['useful']/max(1,sums['residual_misses']),
        accuracy=sums['useful']/max(1,sums['issued']),
        timeliness=sums['useful']/max(1,sums['useful']+sums['late']),
        target_coverage=sums['target_useful']/max(1,sums['target_misses']))
    receipt['passed'] = receipt['coverage'] > min_coverage and receipt['target_coverage'] > min_coverage and receipt['accuracy'] >= .2 and receipt['timeliness'] >= .5
    receipt['limitations'] = ['Fixed direct-mapped prefetch residency proxy; no IPC prediction or demand-cache pollution model.',
        'Only first timely use on a baseline residual miss is credited; baseline hits give no coverage credit.',
        'State bytes include C++ padding; cache model state is not charged to the predictor.']
    (output / 'trace.txt').unlink()
    save(output / 'receipt.json', receipt)
    return receipt


def search(split, inputs, families, cases, output, count=3, rounds=2, agent_command=None,
           *, diagnose_unexplained=False, cross_page=False, simulator_feedback=None):
    if diagnose_unexplained:
        check_inputs(split, inputs)
        if cases['split_sha256'] != digest(split) or cases['inputs_sha256'] != digest(inputs):
            raise ValueError('Unexplained cases have stale provenance')
        for case in cases['cases']:
            if sha256(case['slice']) != case['slice_sha256'] or sha256(case['replay']) != case['replay_sha256']:
                raise ValueError('Unexplained slice changed')
    else:
        check_families(families, split, inputs, cases)
    if simulator_feedback is not None:
        if (simulator_feedback['partition'] != 'explore' or
                simulator_feedback['split_sha256'] != digest(split)):
            raise ValueError('Holdout or foreign simulator feedback cannot guide synthesis')
    if count < 2 or not 1 <= rounds <= 5:
        raise ValueError('Synthesis needs multiple candidates and one to five iterations')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    ledger = dict(schema_version=1, split_sha256=digest(split), inputs_sha256=digest(inputs),
        families_sha256=digest(families), candidates=[], selected=[], agent_auto_accept=False,
        purpose='diagnosis' if diagnose_unexplained else 'subprefetcher_search')
    save(output / 'candidates.json', ledger)
    approved = {c['id']: c for c in cases['cases']}
    all_cases = list(approved.values())
    for index in range(count):
        family = families['families'][index % len(families['families'])]
        feedback = None
        for iteration in range(rounds):
            run = output / f'candidate-{index}-r{iteration}'
            run.mkdir()
            context = dict(family=family,
                cases=[{k:v for k,v in approved[e].items() if k not in ('slice', 'replay')}
                       for e in family['evidence']], previous_feedback=feedback,
                simulator_feedback=simulator_feedback, diversity_index=index,
                other_mechanisms=[c.get('mechanism') for c in ledger['candidates']])
            # Include approved data, not paths into the full experiment archive.
            sample = {}
            for e in family['evidence'][:4]:
                lines = Path(approved[e]['replay']).read_text().splitlines()
                pc = int(approved[e]['pc'], 0)
                sample[e] = dict(interleaved=lines[:128], target_pc=[line for line in lines
                    if int(line.split()[1]) == pc][:128])
            prompt = ('Generate one original bounded causal hardware sub-prefetcher. Return JSON only. '
                'Use no tools and do not read external files. All evidence is below. '
                'Different candidates must explore distinct mechanisms supported by the evidence. '
                'Define namespace candidate { struct Predictor { unsigned access(const '
                'prefetch_agent::Access&, prefetch_agent::Prediction* out, unsigned capacity); }; }. '
                'Include "subprefetcher.hh". Only <array>, <cstdint>, <cstddef>, <algorithm>, <limits> allowed. '
                'All state must be inline fixed-size arrays/integers inside Predictor; no globals, pointers '
                '(except output argument), heap, static mutable state, syscalls, IO, data values or future accesses. '
                'Addresses and outputs are 64-byte line numbers. PC/address literals or benchmark-specific routing forbidden. '
                'The hardware supplies output capacity one; respect capacity. Proposals may be suppressed by the external gate after access; there is no issue acknowledgement. Zero initialization. '
                'Do not use include guards or other macros; #pragma once is allowed. '
                'Use direct-mapped tagged tables with explicit conflicts; describe every field, ports and latency. '
                'The gate trains on at most one demand/cycle and emits only when the baseline generated nothing; '
                + ('Cross-page predictions use an existing finite prefetch PTB queue, one translation/cycle; offline charges 64 cycles with 8 outstanding. ' if cross_page
                   else 'The gate rejects cross-page targets. ')
                + 'Budget one read/write port per engine and 1-2 cycles lookup. '
                'Avoid signed overflow and unsigned subtraction mistakes. Honor the family byte budget. '
                'Predict before learning the current transition. Prioritize residual complementarity.\n'
                + (ASSETS/'subprefetcher.hh').read_text() + '\n'
                + json.dumps(dict(context=context, trace_samples=sample), ensure_ascii=False))
            (run/'prompt.txt').write_text(prompt)
            save(run/'schema.json', RESPONSE_SCHEMA)
            command = list(agent_command or ['codex', 'exec', '--sandbox', 'read-only',
                '--disable', 'shell_tool', '--skip-git-repo-check'])
            command += ['--output-schema', str(run/'schema.json'), '--output-last-message', str(run/'response.json'), '-']
            record = dict(id=run.name, family_id=family['id'], iteration=iteration,
                prompt_sha256=sha256(run/'prompt.txt'), agent_command=command,
                agent_returncode=None, status='rejected')
            try:
                with (run/'agent.log').open('w') as log:
                    result = subprocess.run(command, input=prompt, text=True, cwd=run,
                        env=dict(os.environ, TMPDIR=str(output)), stdout=log,
                        stderr=subprocess.STDOUT, timeout=600)
                record['agent_returncode'] = result.returncode
                if result.returncode:
                    raise RuntimeError('Generator failed; inspect agent.log')
                response = load(run/'response.json')
                if response['family_id'] != family['id']:
                    raise ValueError('Generator changed target family')
                if (response['read_ports'] != 1 or response['write_ports'] != 1
                        or response['latency_cycles'] not in (1, 2)):
                    raise ValueError('Gate supports one read/write port and 1-2 cycles lookup')
                header = run/'candidate.hh'
                header.write_text(response.pop('header'))
                record.update(response, header=str(header), header_sha256=sha256(header))
                score = replay(header, all_cases, run/'replay', family['hardware_budget_bytes'],
                               latency=81 + response['latency_cycles'], cross_page=cross_page)
                target_keys = set(family['targets'])
                target_results = [r for r in score['results'] if r['pc_key'] in target_keys]
                target_useful = sum(r['target_useful'] for r in target_results)
                target_misses = sum(r['target_misses'] for r in target_results)
                target_passed = target_useful >= 8 and target_useful / max(1, target_misses) >= .01
                record.update(score=score, family_target_coverage=target_useful/max(1,target_misses),
                    status='offline_pass' if score['passed'] and target_passed else 'rejected')
                if record['status'] == 'offline_pass':
                    ledger['selected'].append(record['id'])
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                record['error'] = str(exc)
            ledger['candidates'].append(record)
            save(output/'candidates.json', ledger)
            feedback = record
            if record['status'] == 'offline_pass':
                break
    return ledger


def export(ledger, selected, gem5):
    if not 1 <= len(selected) <= 4 or len(set(selected)) != len(selected):
        raise ValueError('Select one to four distinct screened engines')
    records = {r['id']: r for r in ledger['candidates']}
    target = Path(gem5).resolve()/'src/mem/cache/prefetch/residual'
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob('engine[0-3].hh'):
        if int(stale.stem[-1]) >= len(selected):
            stale.unlink()
    shutil.copyfile(ASSETS/'subprefetcher.hh', target/'subprefetcher.hh')
    members, branches, includes, latencies = [], [], [], []
    for slot, name in enumerate(selected):
        r = records[name]
        if r['status'] != 'offline_pass' or sha256(r['header']) != r['header_sha256']:
            raise ValueError('Export requires unchanged offline winner')
        body = re.sub(r'namespace\s+candidate\b', 'namespace residual_slot'+str(slot), Path(r['header']).read_text())
        (target/f'engine{slot}.hh').write_text(body)
        includes.append(f'#include "engine{slot}.hh"')
        members.append(f'    residual_slot{slot}::Predictor engine{slot}{{}};')
        branches.append(f'          case {slot}: return engine{slot}.access(a, out, capacity);')
        latencies.append(f'          case {slot}: return {r["latency_cycles"]};')
    registry = ('#ifndef PREFETCH_AGENT_REGISTRY_HH\n#define PREFETCH_AGENT_REGISTRY_HH\n'
        + '\n'.join(includes) + '\nnamespace prefetch_agent {\nstruct Engines {\n'
        + f'    static constexpr unsigned Count = {len(selected)};\n'
        + '    static unsigned latency(unsigned slot) {\n        switch (slot) {\n'
        + '\n'.join(latencies) + '\n          default: return 1;\n        }\n    }\n'
        + '\n'.join(members) + '\n    unsigned access(unsigned slot, const Access &a, Prediction *out, unsigned capacity) {\n'
        + '        switch (slot) {\n' + '\n'.join(branches)
        + '\n          default: return 0;\n        }\n    }\n};\n}\n#endif\n')
    (target/'registry.hh').write_text(registry)
    return dict(selected=selected, ledger_sha256=digest(ledger),
        exported={str(p):sha256(p) for p in sorted(target.glob('*.hh'))})


def analyze_unexplained(split, inputs, cases, output, count=3, rounds=2, cross_page=False):
    """Let AI propose causal hypotheses beyond the built-in pattern vocabulary."""
    unresolved = [c for c in cases['cases'] if not c['passed']]
    if not unresolved:
        raise ValueError('No unexplained residual cases')
    proposals = []
    for i, case in enumerate(unresolved[:count]):
        proposals.append(dict(id='unexplained_' + str(i), mechanism='unexplained',
            targets=[case['pc_key']],
            description='Explain the measured residual using a new causal address-pattern hypothesis; '
                        'a bounded executable predictor must reproduce coverage on the target PC.',
            coverage_upper_bound=1., hardware_budget_bytes=4096,
            guard_points=sorted({r['point'] for r in inputs['runs']}), evidence=[case['id']]))
    families = dict(schema_version=1, split_sha256=digest(split), inputs_sha256=digest(inputs),
                    minimal_cases_sha256=digest(cases), families=proposals)
    ledger = search(split, inputs, families, cases, output, count, rounds, diagnose_unexplained=True, cross_page=cross_page)
    augmented = json.loads(json.dumps(cases))
    by_id = {c['id']: c for c in augmented['cases']}
    for record in ledger['candidates']:
        if record['status'] != 'offline_pass':
            continue
        proposal = next(f for f in proposals if f['id'] == record['family_id'])
        receipt = Path(record['header']).parent/'replay/receipt.json'
        for result in record['score']['results']:
            if result['case_id'] not in proposal['evidence'] or result['target_useful'] < 8:
                continue
            coverage = result['target_useful']/max(1,result['target_misses'])
            if coverage < .01:
                continue
            case = by_id[result['case_id']]
            name = record['name']
            case.update(passed=True, mechanism=name,
                ai_proof=dict(receipt=str(receipt), receipt_sha256=sha256(receipt),
                              header=record['header'], header_sha256=record['header_sha256']))
            case['proofs'][name] = dict(predictions=result['issued'],correct=result['target_useful'],
                accuracy=result['useful']/max(1,result['issued']),coverage=coverage)
    save(Path(output)/'minimal_cases.json', augmented)
    return ledger


def screen(ledger, families, cases, output, cross_page=False):
    """Rescreen generated implementations with frozen exploration evidence."""
    if ledger['split_sha256'] != families['split_sha256']:
        raise ValueError('Screening cannot change the frozen split provenance')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    result = json.loads(json.dumps(ledger))
    result.update(parent_ledger_sha256=digest(ledger), inputs_sha256=families['inputs_sha256'],
                  families_sha256=digest(families),
                  screening_cases_sha256=digest(cases), selected=[])
    family_map = {f['id']: f for f in families['families']}
    next_candidates=[]
    for record in result['candidates']:
        record['previous_status'] = record['status']
        if 'error' in record:
            record['previous_error'] = record.pop('error')
        record['status'] = 'rejected'
        if 'header' not in record:
            next_candidates.append(record)
            continue
        if sha256(record['header']) != record['header_sha256']:
            raise ValueError('Generated source changed before screening')
        family = family_map[record['family_id']]
        try:
            score = replay(record['header'], cases['cases'], output/record['id'],
                family['hardware_budget_bytes'],81 + record['latency_cycles'], cross_page=cross_page)
            target_keys = set(family['targets'])
            target = [r for r in score['results'] if r['pc_key'] in target_keys]
            useful = sum(r['target_useful'] for r in target)
            misses = sum(r['target_misses'] for r in target)
            record.update(score=score,family_target_coverage=useful/max(1,misses))
            if score['passed'] and useful >= 8 and useful / max(1,misses) >= .01:
                record['status'] = 'offline_pass'
                result['selected'].append(record['id'])
                if record['id'] not in ledger['selected']:
                    record['screen_reconsidered'] = True
                    next_candidates.append(record)
        except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
            record['error'] = str(exc)
            if record.get('previous_status') == 'offline_pass':
                next_candidates.append(record)
    result['candidates']=next_candidates
    save(output/'candidates.json',result)
    return result
