"""Read-only snapshots of ledger and worker evidence. No collection or scheduling."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time


def observe(root, names):
    states = {}
    for name in names:
        out = root / name
        launch = out / 'launch.json'
        if (out / 'closure.json').is_file() and (out / 'result.json').is_file():
            result = json.loads((out / 'result.json').read_text())
            states[name] = dict(phase='closed_' + result['status'])
        elif not launch.is_file():
            states[name] = dict(phase='not_visible')
        else:
            started = json.loads(launch.read_text())['started_at']
            stats = out / 'm5out/stats.txt'
            dumps = stats.read_bytes().count(b'End Simulation Statistics') if stats.is_file() else 0
            phase = ('warmup', 'roi', 'closing')[min(dumps, 2)]
            states[name] = dict(phase=phase, elapsed_seconds=int(time.time() - started))
    return states


def summarize(ledger, remote=False):
    from . import runner
    from .schemas import validate

    validate('eval_ledger', ledger)
    root = runner.RUNTIME / 'runs' / ledger['run_id']
    groups = defaultdict(list)
    counts = Counter(p['status'] for p in ledger['points'])
    for p in ledger['points']:
        if p['status'] == 'running':
            groups[p['node']].append(p['id'])
    if remote and not groups.keys() <= set(runner.NODES):
        raise ValueError('Progress requested for a node outside the allowed pool')

    def inspect_node(node):
        names = groups[node]
        if not remote:
            return observe(root, names)
        # Send the same standard-library reader even if the checkout is not shared.
        command = shlex.join(['python3', '-', str(root), json.dumps(names)])
        try:
            result = subprocess.run([*runner.SSH, node, command], input=Path(__file__).read_text(),
                                    text=True, capture_output=True, timeout=30, check=True)
            return json.loads(result.stdout)
        except (subprocess.SubprocessError, OSError, ValueError):
            return {name: dict(phase='unavailable') for name in names}

    details = []
    if groups:
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            for node, states in zip(groups, pool.map(inspect_node, groups)):
                details.extend(dict(id=name, node=node, **state) for name, state in states.items())
    details.sort(key=lambda p: -p.get('elapsed_seconds', 0))
    return dict(run_id=ledger['run_id'], population=len(ledger['population']), launched=len(ledger['launches']),
                ledger=counts, phases=Counter(p['phase'] for p in details), running=details,
                failed=[p['id'] for p in ledger['points'] if p['status'] == 'failed'])


if __name__ == '__main__':
    print(json.dumps(observe(Path(sys.argv[1]), json.loads(sys.argv[2]))))
