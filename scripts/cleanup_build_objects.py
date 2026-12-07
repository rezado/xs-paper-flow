"""Preview or remove object files from explicitly selected worktrees."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from xs_paper_flow.common import RUNTIME
from xs_paper_flow.runner import PROBE


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--worktree', type=Path, action='append', default=[])
    parser.add_argument('--runtime', type=Path, default=RUNTIME)
    args = parser.parse_args(argv)
    runtime = args.runtime.expanduser().resolve()
    if args.apply and args.worktree:
        health = json.loads(subprocess.check_output([sys.executable, '-c', PROBE], text=True,
            env=dict(os.environ, XS_RUNTIME_DIR=str(runtime))))
        if health['task_pids'] or health['task_worker_pids']:
            raise RuntimeError('Task processes remain; keep build artifacts until native validation closes')
    records = []
    for worktree in args.worktree:
        worktree = worktree.expanduser().resolve()
        root = (worktree / 'build').resolve()
        if not (root.is_relative_to(worktree) or root.is_relative_to(runtime)):
            raise RuntimeError('Unexpected build root: ' + str(root))
        files = [p for p in root.rglob('*') if p.is_file() and p.suffix in {'.o', '.fo', '.to', '.pyo'}]
        sizes = [p.stat().st_size for p in files]
        before = int(subprocess.check_output(['du', '-s', '-B1', str(root)], text=True).split()[0])
        if args.apply:
            for path in files:
                path.unlink()
        after = int(subprocess.check_output(['du', '-s', '-B1', str(root)], text=True).split()[0])
        records.append(dict(build_root=str(root), object_files=len(files), logical_object_bytes=sum(sizes),
                            allocated_tree_bytes_before=before, allocated_tree_bytes_after=after))
    receipt = dict(applied=args.apply, created_at=datetime.now(timezone.utc).isoformat(), records=records,
        retained='gem5.fast, GTest executables, libraries, source patches, receipts, raw measurement evidence',
        agent_auto_accept=False)
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
