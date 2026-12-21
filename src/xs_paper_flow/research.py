"""A persistent, evidence-bound hypothesis loop, independent of agent/backend."""

import fcntl
from pathlib import Path

from .common import digest, load, save, sha256


def update(folder, proposal=None, result=None, budget=None):
    """Register a hypothesis before its experiment; attach results afterwards.

    This deliberately leaves research judgment to the caller, not fixed agent
    roles or brittle inference rules. Unfinished/negative attempts are retained.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'research.json'
    with (folder / 'research.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load(path) if path.exists() else dict(budget=budget, rounds=[], agent_auto_accept=False)
        if budget is not None:
            if type(budget) is not int or budget <= 0 or budget != state['budget']:
                raise ValueError('Set a positive immutable round budget on creation')
        if proposal is not None and result is not None:
            raise ValueError('Register a proposal before recording its results')
        if proposal is not None:
            if state['budget'] is None:
                raise ValueError('Specify a research budget before the first proposal')
            if len(state['rounds']) >= state['budget']:
                raise ValueError('Research budget exhausted')
            if state['rounds'] and state['rounds'][-1]['result'] is None:
                raise ValueError('Complete or explicitly mark the previous round inconclusive')
            required = ('hypothesis', 'falsifier', 'change', 'expected_signal', 'control')
            if any(not isinstance(proposal.get(k), str) or not proposal[k].strip() for k in required):
                raise ValueError('Proposal requires hypothesis, falsifier, change, expected_signal and control')
            identity = digest({k: proposal[k] for k in required})
            if any(r['proposal_sha256'] == identity for r in state['rounds']):
                raise ValueError('Duplicate hypothesis/experiment; reuse earlier evidence')
            state['rounds'].append(dict(round=len(state['rounds']) + 1, proposal=proposal,
                                        proposal_sha256=identity, result=None))
        if result is not None:
            if not state['rounds'] or state['rounds'][-1]['result'] is not None:
                raise ValueError('No pending research round')
            if result.get('outcome') not in ('supported', 'refuted', 'inconclusive'):
                raise ValueError('Explicitly classify the hypothesis, not just performance')
            if not result.get('analysis') or not result.get('evidence'):
                raise ValueError('Research conclusion requires analysis and evidence')
            artifacts = []
            for name in result['evidence']:
                artifact = (folder / name).resolve()
                if not artifact.is_file() or not artifact.is_relative_to(folder.resolve()):
                    raise ValueError('Evidence must be a file inside this research directory')
                artifacts.append(dict(path=str(artifact.relative_to(folder.resolve())), sha256=sha256(artifact)))
            state['rounds'][-1]['result'] = dict(result, evidence=artifacts)
        state['remaining_rounds'] = None if state['budget'] is None else state['budget'] - len(state['rounds'])
        save(path, state)
        return state
