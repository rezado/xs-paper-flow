"""SSH admission, native Full workers and incremental exactly-once tier queues."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import configparser
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

from .common import ARCHIVE, ROOT, RUNTIME, digest, fast_eval_imports, load, save, sha256
from .schemas import validate

NODES = ('node033', 'node030', 'node042', 'node037', 'node041')
PROBE = '''import json,os,time
from pathlib import Path
def ticks(): return list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
a=ticks(); time.sleep(1); b=ticks(); d=[y-x for x,y in zip(a,b)]
mem={r.split(':')[0]:int(r.split()[1]) for r in Path('/proc/meminfo').read_text().splitlines()}
jobs=[]; owned=[]
for p in Path('/proc').glob('[0-9]*'):
 try:
  if Path(p/'stat').read_text().split()[2]=='Z': continue
  exe=Path(p/'exe').resolve().name
  if not exe.startswith('gem5.'): continue
  jobs.append(int(p.name))
  if 'xs-paper-flow-mvp-20261201' in (p/'cmdline').read_bytes().decode(errors='replace'): owned.append(int(p.name))
 except (OSError,IndexError): pass
print(json.dumps(dict(cpu_busy=1-(d[3]+d[4])/sum(d),available_gib=mem['MemAvailable']/1024**2,gem5_pids=jobs,task_pids=owned)))
'''


def probe(node):
    if node not in NODES:
        raise ValueError('Only explicitly permitted compute nodes may be used')
    p = subprocess.run(['ssh', '-oBatchMode=yes', '-oConnectTimeout=10', node,
                        'python3 -'], input=PROBE, text=True, capture_output=True, timeout=25)
    if p.returncode:
        return dict(node=node, admitted=False, error=p.stderr)
    value = json.loads(p.stdout)
    value.update(node=node, sampled_at=time.time())
    value['admitted'] = (value['cpu_busy'] <= .70 and value['available_gib'] >= 100
                         and len(value['gem5_pids']) < 24)
    return value


def probe_all(nodes=NODES):
    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        return list(pool.map(probe, nodes))


def tier_plan(dataset):
    """Reuse A-only ai_fast_eval ranking; extend with one point per missing input.

    Tier 1 is exactly bm_stratified_weight's 29-BM prefix. Tier 2 includes
    every one of the 55 workloads, so the 26 additions cannot be a plain
    benchmark-balanced 55-point prefix. No candidate outcomes enter selection.
    """
    fast_eval_imports()
    from warmup_fp.ai_fast_eval.coreset_ranker import rank_coreset
    from warmup_fp.ai_fast_eval.dataset import Point, coefficients
    points = [Point(**p) for p in dataset['points']]
    if (len(points), len({p.workload for p in points}), len({p.benchmark for p in points})) != (145, 55, 29):
        raise ValueError('Formal population must be 145 points / 55 inputs / 29 BMs')
    first = rank_coreset(points, [], '__unseen__', [], 'bm_stratified_weight', 29, 1)['first_wave']
    lookup, coefs = {p.id: p for p in points}, coefficients(points)
    covered = {lookup[n].workload for n in first}
    second = [max((p for p in points if p.workload == wl), key=lambda p: (coefs[p.id], p.id)).id
              for wl in sorted({p.workload for p in points} - covered)]
    selected = set(first + second)
    third = [p.id for p in sorted(points, key=lambda p: (-p.seconds, p.id)) if p.id not in selected]
    tiers = {'1': first, '2': first + second, '3': first + second + third}
    if [len(tiers[str(i)]) for i in (1, 2, 3)] != [29, 55, 145]:
        raise ValueError('Tier population mismatch')
    return tiers


def pending(ledger, tier):
    validate('eval_ledger', ledger)
    attempted = set(ledger['launches'])
    # A launched point is never silently rerun, including failed/interrupted jobs.
    return [name for name in ledger['tiers'][str(tier)] if name not in attempted]


def new_ledger(paper_id, variant, identity, dataset, args, allowed):
    value = dict(schema_version=1, paper_id=paper_id,
                 run_id='paperflow-' + variant + '-' + digest([identity, args])[:16],
                 variant=variant, identity=identity, seed=1, warmup_instructions=20000000,
                 roi_instructions=20000000, difftest=True, mem_dedup=True, tea=True, dip=True,
                 parameter_args=args, declared_config_changes=allowed,
                 population=[p['id'] for p in dataset['points']], tiers=tier_plan(dataset),
                 points=[], launches=[], summary={'delta_spec06': None, 'delta_specint': None,
                                                 'delta_specfp': None}, agent_auto_accept=False)
    return validate('eval_ledger', value)


def parse_stats(path):
    text = Path(path).read_text()
    blocks = re.findall(r'Begin Simulation Statistics(.*?)End Simulation Statistics', text, re.S)
    if not blocks:
        raise ValueError('No completed statistics block')
    result = {}
    for line in blocks[-1].splitlines():
        cells = line.split()
        if len(cells) < 2:
            continue
        try:
            value = float(cells[1])
        except ValueError:
            continue
        result[cells[0]] = value if math.isfinite(value) else None
    return result


def validate_native_ini(path):
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    ini.read(path)
    cpus = [s for s in ini if ini.get(s, 'type', fallback='') in ('DerivO3CPU', 'RiscvO3CPU')]
    if len(cpus) != 1:
        raise ValueError(f'Expected one O3 CPU, got {cpus}')
    cpu = cpus[0]
    for key in ('enable_difftest', 'enable_mem_dedup', 'enableTea', 'enableDip'):
        if not ini.getboolean(cpu, key):
            raise ValueError('Required native flag disabled: ' + key)
    if ini.getint(cpu, 'warmupInstCount') != 20000000 or ini.getint(cpu, 'max_insts_any_thread') != 40000000:
        raise ValueError('Expected native 20M warmup + 20M ROI')
    return cpu


def worker(job):
    """Runs on a compute node, with per-process output and DRAMsim directory."""
    out = Path(job['output']).resolve()
    out.mkdir(parents=True, exist_ok=True)
    with (out / 'worker.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (out / 'result.json').exists() or (out / 'launch.json').exists():
            raise ValueError('Existing launch: inspect/recover it, never rerun silently')
        identity = job['identity']
        for path_key, hash_key in [('binary', 'binary_sha256'), ('ref', 'ref_sha256'),
                                    ('config_script', 'config_script_sha256')]:
            if sha256(identity[path_key]) != identity[hash_key]:
                raise ValueError('Worker identity mismatch: ' + path_key)
        checkpoint = job['checkpoint']
        checkpoint_hash = sha256(checkpoint)
        m5out = out / 'm5out'
        (m5out / 'dramsim3').mkdir(parents=True, exist_ok=True)
        driver = out / 'driver.py'
        driver.write_text('import runpy,sys\nfrom _m5 import core\ncore.seedRandom(1)\n'
                          + f'sys.path.insert(0, {str(Path(identity["config_script"]).parent.parent)!r})\n'
                          + f'runpy.run_path({identity["config_script"]!r}, run_name="__m5_main__")\n')
        command = [identity['binary'], '--outdir=' + str(m5out), str(driver),
                   '--generic-rv-cpt=' + checkpoint, '--difftest-ref-so=' + identity['ref'],
                   '--gcpt-restorer=' + str(ARCHIVE / 'gcpt/gcpt.bin'),
                   '--enable-difftest', '--enable-mem-dedup', '--enable-tea', '--enable-dip',
                   '--warmup-insts-no-switch=20000000', '--maxinsts=40000000', *job['parameter_args']]
        save(out / 'launch.json', dict(command=command, job=job, started_at=time.time(),
             pid=os.getpid(), hostname=os.uname().nodename, checkpoint_sha256=checkpoint_hash))
        start = time.monotonic()
        env = dict(os.environ, TMPDIR=str(RUNTIME), PYTHONDONTWRITEBYTECODE='1')
        env = {k: v for k, v in env.items() if not k.startswith('GEM5_SAMPLE_')}
        with (out / 'run.log').open('w') as log:
            process = subprocess.run(command, cwd=m5out / 'dramsim3', env=env,
                                     stdout=log, stderr=subprocess.STDOUT)
        record = dict(id=job['id'], status='failed', node=os.uname().nodename,
             returncode=process.returncode, instructions=None, cycles=None,
             difftest_failures=None, wall_seconds=time.monotonic() - start,
             ini=None, ini_sha256=None, stats=None, stats_sha256=None,
             log=str(out / 'run.log'), log_sha256=sha256(out / 'run.log'),
             checkpoint_sha256=checkpoint_hash, counters={})
        error = None
        try:
            logtext = (out / 'run.log').read_text(errors='replace')
            failures = len(re.findall(r'DIFFTEST MISMATCH|DiffTest.*(?:failed|mismatch)|difftest.*(?:failed|mismatch)|Assertion.*failed|panic:|fatal:', logtext))
            record['difftest_failures'] = failures
            ini, stats = m5out / 'config.ini', m5out / 'stats.txt'
            record.update(ini=str(ini), ini_sha256=sha256(ini), stats=str(stats), stats_sha256=sha256(stats))
            cpu = validate_native_ini(ini)
            counts = parse_stats(stats)
            n, cycles = counts[cpu + '.committedInsts'], counts[cpu + '.numCycles']
            key_counts = {key: value for key, value in counts.items()
                          if re.search(r'committedInsts$|numCycles$|replacement_policy\.|'
                                       r'(?:demand|overall)(?:Misses|Accesses|MissLatency)::total$|'
                                       r'prefetcher\.(?:pfIssued|pfUseful|pfUnused|pfLate)$|'
                                       r'\.(?:tea|dip)\.(?:samples|samplesByState.*)$', key)}
            record.update(instructions=int(n), cycles=int(cycles), counters=key_counts)
            if process.returncode or failures or n != 20000000 or cycles <= 0:
                raise ValueError('Formal native completion failed: returncode, DiffTest or ROI denominator')
            if 'a thread reached the max instruction count' not in logtext:
                raise ValueError('Expected normal max-instruction terminal event')
            record['status'] = 'success'
        except (OSError, ValueError, KeyError) as exc:
            error = str(exc)
        save(out / 'result.json', record)
        save(out / 'closure.json', dict(passed=record['status'] == 'success', error=error,
             command=command, cwd=str(m5out / 'dramsim3'), native_window=True))
        return record


def evaluate(ledger_path, dataset, tier, nodes=NODES, max_jobs=64):
    if not 1 <= max_jobs <= 64:
        raise ValueError('Total concurrency must be between 1 and 64')
    if not set(nodes) <= set(NODES):
        raise ValueError('Disallowed node (node035 is never permitted)')
    ledger_path = Path(ledger_path)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    # One controller across variants prevents independent ledgers exceeding 64.
    with (RUNTIME / 'scheduler.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = load(ledger_path)
        queue = pending(ledger, tier)
        active = {}
        lookup = {p['id']: p for p in dataset['points']}
        local_root = RUNTIME / 'runs' / ledger['run_id']
        local_root.mkdir(parents=True, exist_ok=True)
        # Recover receipts from previously started nodes; existing launch IDs stay reserved.
        for p in ledger['points']:
            if p['status'] == 'running':
                collect(p['node'], local_root / p['id'])
                receipt = local_root / p['id'] / 'result.json'
                if receipt.exists():
                    p.update(load(receipt))
                else:
                    raise RuntimeError('Pending remote launch needs reconciliation: ' + p['id'])
        save(ledger_path, ledger)
        streams = {}
        while queue or active:
            for name, (proc, node) in list(active.items()):
                if proc.poll() is None:
                    continue
                streams.pop(name).close()
                collect(node, local_root / name)
                receipt = local_root / name / 'result.json'
                if not receipt.exists():
                    raise RuntimeError('Worker exited without receipt: ' + name)
                result = load(receipt)
                ledger['points'] = [p for p in ledger['points'] if p['id'] != name] + [result]
                del active[name]
                validate('eval_ledger', ledger)
                save(ledger_path, ledger)
                print(json.dumps(dict(id=name, node=node, status=result['status'], active=len(active))), flush=True)
                if result['status'] != 'success':
                    # Drain already launched work and stop launching further points.
                    queue.clear()
            if queue and len(active) < max_jobs:
                snapshots = probe_all(nodes)
                with (local_root / 'admissions.jsonl').open('a') as stream:
                    for sample in snapshots:
                        stream.write(json.dumps(sample) + '\n')
                for sample in snapshots:
                    if not sample['admitted']:
                        continue
                    node = sample['node']
                    slots = min(24 - len(sample['gem5_pids']),
                                24 - sum(n == node for _, n in active.values()),
                                max_jobs - len(active), len(queue))
                    for _ in range(slots):
                        name = queue.pop(0)
                        out = local_root / name
                        out.mkdir(parents=True, exist_ok=True)
                        files = list((ARCHIVE / 'checkpoint' / name).glob('*_memory_.*'))
                        if len(files) != 1:
                            raise ValueError('Checkpoint not uniquely identified: ' + name)
                        job = dict(id=name, checkpoint=str(files[0]), identity=ledger['identity'],
                                   parameter_args=ledger['parameter_args'], output=str(out))
                        ledger['launches'].append(name)
                        ledger['points'].append(dict(id=name, status='running', node=node,
                             returncode=None, instructions=None, cycles=None, difftest_failures=None,
                             wall_seconds=None, ini=None, ini_sha256=None, stats=None, stats_sha256=None,
                             log=None, log_sha256=None, checkpoint_sha256=None, counters={}))
                        save(ledger_path, ledger)
                        remote = ['env', 'PYTHONDONTWRITEBYTECODE=1', 'PYTHONPATH=' + str(ROOT / 'src'),
                                  'python3', '-m', 'xs_paper_flow.runner', 'worker', '--job', json.dumps(job)]
                        stream = (out / 'ssh.log').open('w')
                        streams[name] = stream
                        process = subprocess.Popen(['ssh', '-oBatchMode=yes', node, shlex.join(remote)],
                                                   stdout=stream, stderr=subprocess.STDOUT)
                        active[name] = process, node
            if queue or active:
                time.sleep(2)
        return ledger


def collect(node, out):
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(['rsync', '-a', node + ':' + str(out) + '/', str(out) + '/'], check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['worker', 'probe'])
    parser.add_argument('--job')
    args = parser.parse_args()
    print(json.dumps(worker(json.loads(args.job)) if args.action == 'worker' else probe_all()))


if __name__ == '__main__':
    main()
