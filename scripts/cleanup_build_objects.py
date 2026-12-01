import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import subprocess
import sys

runtime=Path('/nfs/home/wujiabin/.tmp/xs-paper-flow-mvp-20261201')
sys.path.insert(0,'/nfs/home/wujiabin/work/xs-paper-flow/src')
from xs_paper_flow.runner import PROBE
parser=argparse.ArgumentParser()
parser.add_argument('--apply',action='store_true')
args=parser.parse_args()
health=json.loads(subprocess.check_output([sys.executable,'-c',PROBE],text=True))
if args.apply and (health['task_pids'] or health['task_worker_pids']):
    raise RuntimeError('Task processes remain; keep build artifacts until native validation closes')
records=[]
for name in ('GEM5-wt-paperflow-baseline','GEM5-wt-paperflow-hawkeye'):
    root=(Path('/nfs/home/wujiabin/work')/name/'build').resolve()
    if not root.is_relative_to(runtime):
        raise RuntimeError('Unexpected build root: '+str(root))
    files=[p for p in root.rglob('*') if p.is_file() and p.suffix in {'.o','.fo','.to','.pyo'}]
    sizes=[p.stat().st_size for p in files]
    before=int(subprocess.check_output(['du','-s','-B1',str(root)],text=True).split()[0])
    if args.apply:
        for p in files:p.unlink()
    after=int(subprocess.check_output(['du','-s','-B1',str(root)],text=True).split()[0])
    records.append(dict(build_root=str(root),object_files=len(files),logical_object_bytes=sum(sizes),
                        allocated_tree_bytes_before=before,allocated_tree_bytes_after=after))
receipt=dict(applied=args.apply,created_at=datetime.now(timezone.utc).isoformat(),records=records,
             retained='gem5.fast, GTest executables, libraries, source patches, receipts, raw measurement evidence',
             agent_auto_accept=False)
print(json.dumps(receipt,indent=2))
