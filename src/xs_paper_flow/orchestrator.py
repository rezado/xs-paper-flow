"""Durable evidence stages, optional adaptation and scoped agent tasks."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

from .common import ROOT, RUNTIME, digest, load, save, sha256
from .schemas import validate

STAGES = ('paper_spec', 'implementation', 'gate1', 'evaluation', 'diagnosis', 'adaptation', 'audit_report')
ROLES = ('paper_analyst', 'gem5_implementer', 'rtl_implementer', 'perf_diagnostician', 'independent_auditor')
ROLE_TASKS = {
    'paper_analyst': 'Read-only: verify source claims and target contracts; return falsifiable hypotheses and evidence.',
    'gem5_implementer': 'Implement only the assigned GEM5 change in the checkout allowed by current Git rules; preserve baseline and unrelated work.',
    'rtl_implementer': 'Implement only the assigned RTL change after contract/cost review; preserve default-off and per-round evidence.',
    'perf_diagnostician': 'Read-only: analyze measured positive/negative contributions, actual activation, alternatives, and the next discriminating experiment.',
    'independent_auditor': 'Read-only: independently verify source/run identity, correctness, scope, score, resource constraints, and unknowns.',
}
AGENT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'role': {'type': 'string', 'enum': list(ROLES)},
        'status': {'type': 'string', 'enum': ['completed', 'blocked']},
        'result_path': {'type': ['string', 'null']},
        'evidence': {'type': 'array', 'items': {'type': 'string'}},
        'limitations': {'type': 'array', 'items': {'type': 'string'}},
        'agent_auto_accept': {'type': 'boolean', 'enum': [False]},
    },
    'required': ['role', 'status', 'result_path', 'evidence', 'limitations', 'agent_auto_accept'],
}


def call_agent(role, context, workspace, output, response_schema=None, history_context=None):
    if role not in ROLES:
        raise ValueError('Unknown role')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    schema = output / 'response.schema.json'
    save(schema, response_schema or AGENT_SCHEMA)
    prompt = (f'Flow repository: {ROOT}\nRole: {role}\n'
              f'Responsibility: {ROLE_TASKS[role]}\n'
              'Complete only the assigned Task context within this role.\n\n'
              + (ROOT / 'prompts/ai_entrypoint.md').read_text()
              + '\n\nTask context:\n' + context)
    history = None
    if history_context is not None:
        history = load(history_context) if isinstance(history_context, (str, Path)) else history_context
        prompt += '\n\nHistorical Feature Knowledge Context:\n' + json.dumps(
            history, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        if 'pruning_guard' in history:
            prompt += ('\nPruning guard: do not prune using stale evidence or near-zero results on an old baseline. '
                       'Verify activation and local effects on the target baseline; agent_auto_accept=false.\n')
    (output / 'prompt.md').write_text(prompt)
    command = ['codex', 'exec', '-C', str(workspace), '--sandbox',
               'workspace-write' if role in ('gem5_implementer', 'rtl_implementer') else 'read-only',
               '--output-schema', str(schema), '--output-last-message', str(output / 'response.json'), '-']
    with (output / 'events.log').open('w') as stream:
        result = subprocess.run(command, input=prompt, text=True, stdout=stream,
                                stderr=subprocess.STDOUT,
                                env=dict(os.environ, TMPDIR=str(RUNTIME), PYTHONDONTWRITEBYTECODE='1'))
    invocation = dict(command=command, returncode=result.returncode,
         prompt_sha256=sha256(output / 'prompt.md'), schema_sha256=sha256(schema))
    if history is not None:
        invocation['history_context_sha256'] = digest(history)
    save(output / 'invocation.json', invocation)
    if result.returncode:
        raise RuntimeError('Agent failed; inspect ' + str(output / 'events.log'))
    value = load(output / 'response.json')
    if value['role'] != role or value['agent_auto_accept'] is not False:
        raise ValueError('Invalid agent response identity or acceptance')
    return value


def check_stage(stage, workspace=ROOT):
    evidence = stage['evidence']
    if not evidence:
        raise ValueError('Every stage needs reviewable evidence')
    for item in evidence:
        path = Path(workspace) / item['path']
        if not path.is_file():
            raise ValueError('Missing stage evidence: ' + str(path))
        if item.get('contract'):
            value = validate(item['contract'], load(path))
            if item['contract'] == 'audit_verdict' and not value['passed']:
                raise ValueError('Audit gate rejected: ' + str(path))
            if (stage['name'] == 'audit_report' and item['contract'] == 'audit_verdict'
                    and not value['full_signoff'] and not stage.get('allow_subset_report', False)):
                raise ValueError('Subset audit cannot satisfy a full-signoff final gate')
    if stage['name'] in ('gate1', 'audit_report') and not any(item.get('contract') == 'audit_verdict' for item in evidence):
        raise ValueError('Gate1/final stage must include an independent audit verdict')


def run(config_path, state_path, approve_spec=False, *, explore=False):
    config = load(config_path)
    workspace = ROOT / config.get('workspace', '.')
    names = [s['name'] for s in config['stages']]
    expected = list(STAGES)
    if 'adaptation' not in names:
        expected.remove('adaptation')
    if names != expected:
        raise ValueError('Required evidence stages must be ordered; adaptation is optional')
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = load(state_path) if state_path.exists() else dict(
            config_sha256=sha256(config_path), completed=[], spec_approved=False,
            status='running', agent_auto_accept=False)
        if state['config_sha256'] != sha256(config_path):
            raise ValueError('Cannot resume a different flow configuration')
        state['spec_approved'] |= approve_spec
        for index, stage in enumerate(config['stages']):
            if stage['name'] in state['completed']:
                check_stage(stage, workspace)
                hashes = {item['path']: sha256(workspace / item['path']) for item in stage['evidence']}
                previous = state.get('completed_evidence', {}).get(stage['name'])
                if previous is not None and previous != hashes:
                    raise ValueError('Completed stage evidence changed: ' + stage['name'])
                continue
            if explore and stage['name'] == 'audit_report':
                state.update(status='exploration_complete', current_stage=None)
                save(state_path, state)
                return state
            if index == 1 and config.get('require_spec_approval', False) and not state['spec_approved']:
                state['status'] = 'awaiting_spec_approval'
                save(state_path, state)
                return state
            state.update(status='running', current_stage=stage['name'])
            save(state_path, state)
            try:
                for ordinal, command in enumerate(stage['commands']):
                    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
                        raise ValueError('Commands must be argument arrays, not shell strings')
                    with (state_path.parent / f'{index}-{ordinal}.log').open('w') as log:
                        subprocess.run(command, cwd=workspace,
                            env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                            stdout=log, stderr=subprocess.STDOUT, check=True)
                check_stage(stage, workspace)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                state.update(status='blocked', error=str(exc))
                save(state_path, state)
                raise
            state.setdefault('completed_evidence', {})[stage['name']] = {item['path']: sha256(workspace / item['path']) for item in stage['evidence']}
            state['completed'].append(stage['name'])
            save(state_path, state)
        final = config['stages'][-1]
        subset_report = any(item.get('contract') == 'audit_verdict' and not load(workspace / item['path'])['full_signoff']
                            for item in final['evidence'])
        state['status'] = 'completed_subset_report' if subset_report else 'completed'
        save(state_path, state)
        return state
