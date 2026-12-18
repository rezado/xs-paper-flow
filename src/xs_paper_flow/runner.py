"""SSH admission, native Full workers and incremental exactly-once tier queues."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import configparser
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

from .common import ARCHIVE, ROOT, RUNTIME, check_population, digest, fast_eval_imports, load, save, sha256
from .schemas import validate

FORBIDDEN_NODES = ('node033', 'node035')
NODES = (
    'node029', 'node030', 'node031', 'node032',
    'node034', 'node036', 'node037', 'node038',
    'node039', 'node040', 'node041', 'node042',
)
MAX_NODE_JOBS = 24
MAX_POOL_JOBS = 240
PROBE = '''import json,os,time
from pathlib import Path
task_root=str(Path(os.environ.get('XS_RUNTIME_DIR', __TASK_RUNTIME__)).expanduser().resolve())
def ticks(): return list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
a=ticks(); time.sleep(1); b=ticks(); d=[y-x for x,y in zip(a,b)]
mem={r.split(':')[0]:int(r.split()[1]) for r in Path('/proc/meminfo').read_text().splitlines()}
uid=os.getuid()
jobs=[]; own_jobs=[]; owned=[]; workers=[]
for p in Path('/proc').glob('[0-9]*'):
 try:
  stat=Path(p/'stat').read_text()
  rparen=stat.rfind(')')
  if rparen<0 or stat[rparen+2:].split()[0]=='Z': continue
  comm=Path(p/'comm').read_text().strip()
  command=(p/'cmdline').read_bytes().decode(errors='replace')
  argv=command.split(chr(0))
  if 'xs_paper_flow.runner' in argv and 'worker' in argv and task_root in command: workers.append(int(p.name))
  is_gem5=comm.startswith('gem5.') or (argv and Path(argv[0]).name.startswith('gem5.'))
  if argv and Path(argv[0]).parent==Path(task_root)/'bin' and Path(argv[0]).suffix in ('.opt','.fast','.debug'): is_gem5=True
  if not is_gem5:
   try: is_gem5=Path(p/'exe').resolve().name.startswith('gem5.')
   except OSError: is_gem5=False
  if not is_gem5: continue
  pid=int(p.name); jobs.append(pid)
  if p.stat().st_uid==uid: own_jobs.append(pid)
  if task_root in command: owned.append(pid)
 except (OSError,IndexError,ValueError): pass
print(json.dumps(dict(cpu_busy=1-(d[3]+d[4])/sum(d),available_gib=mem['MemAvailable']/1024**2,gem5_pids=jobs,own_gem5_pids=own_jobs,task_pids=owned,task_worker_pids=workers)))
'''.replace('__TASK_RUNTIME__', repr(str(RUNTIME)))


def reserved_slots(sample):
    """A hashing/restoring worker already owns its future GEM5 slot."""
    return len(sample['gem5_pids']) + max(0, len(sample.get('task_worker_pids', [])) - len(sample['task_pids']))


def task_slots(snapshots):
    return sum(max(len(s.get('task_pids', [])), len(s.get('task_worker_pids', []))) for s in snapshots)


def probe(node):
    if node in FORBIDDEN_NODES or node not in NODES:
        raise ValueError(f'Node {node!r} is forbidden or not in permitted compute pool (node033 and node035 are never permitted)')
    try:
        p = subprocess.run(['ssh', '-oBatchMode=yes', '-oControlMaster=no', '-oControlPath=none', '-oConnectTimeout=10', node,
                            'python3 -'], input=PROBE, text=True, capture_output=True, timeout=25)
    except subprocess.TimeoutExpired as exc:
        return dict(node=node, admitted=False, error=str(exc))
    if p.returncode:
        return dict(node=node, admitted=False, error=p.stderr)
    value = json.loads(p.stdout)
    value.update(node=node, sampled_at=time.time())
    value['admitted'] = (value['cpu_busy'] <= .70 and value['available_gib'] >= 100
                         and reserved_slots(value) < 24)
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
    if not blocks or text.count('Begin Simulation Statistics') != len(blocks):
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


def native_denominators(path, cpu):
    blocks = re.findall(r'Begin Simulation Statistics(.*?)End Simulation Statistics',
                        Path(path).read_text(), re.S)
    found = [re.search(r'^' + re.escape(cpu) + r'\.committedInsts\s+(\d+)', b, re.M) for b in blocks]
    if any(m is None for m in found):
        raise ValueError('Missing native retired-instruction denominator')
    counts = [int(m[1]) for m in found]
    if len(counts) != 2 or counts[0] < 20000000 or sum(counts) < 40000000 or counts[1] <= 0:
        raise ValueError('Native warmup/terminal retirement counts do not close: ' + str(counts))
    return counts


def validate_native_ini(path):
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    ini.read(path)
    cpus = [s for s in ini if ini.get(s, 'type', fallback='') in ('BaseO3CPU', 'DerivO3CPU', 'RiscvO3CPU')]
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
        if os.uname().nodename.split('.')[0] not in NODES:
            raise ValueError('Worker must execute on an explicitly permitted compute node')
        identity = job['identity']
        archive = Path(job.get('archive', ARCHIVE))
        for path_key, hash_key in [('binary', 'binary_sha256'), ('ref', 'ref_sha256'),
                                    ('config_script', 'config_script_sha256')]:
            if sha256(identity[path_key]) != identity[hash_key]:
                raise ValueError('Worker identity mismatch: ' + path_key)
        if sha256(archive / 'gcpt/gcpt.bin') != identity['restorer_sha256']:
            raise ValueError('Worker restorer identity mismatch')
        checkpoint = job['checkpoint']
        checkpoint_hash = sha256(checkpoint)
        if job.get('checkpoint_sha256') and checkpoint_hash != job['checkpoint_sha256']:
            raise ValueError('Worker checkpoint identity mismatch')
        m5out = out / 'm5out'
        (m5out / 'dramsim3').mkdir(parents=True, exist_ok=True)
        driver = out / 'driver.py'
        driver.write_text('import runpy,sys\nfrom _m5 import core\ncore.seedRandom(1)\n'
                          + f'sys.path.insert(0, {str(Path(identity["config_script"]).parent.parent)!r})\n'
                          + f'runpy.run_path({identity["config_script"]!r}, run_name="__m5_main__")\n')
        command = [identity['binary'], '--outdir=' + str(m5out), str(driver),
                   '--generic-rv-cpt=' + checkpoint, '--difftest-ref-so=' + identity['ref'],
                   '--gcpt-restorer=' + str(archive / 'gcpt/gcpt.bin'),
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
        record = dict(id=job['id'], status='failed', node=os.uname().nodename.split('.')[0],
             returncode=process.returncode, instructions=None, cycles=None,
             difftest_failures=None, wall_seconds=time.monotonic() - start,
             ini=None, ini_sha256=None, stats=None, stats_sha256=None,
             log=str(out / 'run.log'), log_sha256=sha256(out / 'run.log'),
             checkpoint_sha256=checkpoint_hash, counters={})
        record, closure = classify(record, out)
        save(out / 'result.json', record)
        save(out / 'closure.json', closure)
        return record


def classify(record, out):
    """Classify immutable raw evidence, also used after parser corrections."""
    record = dict(record, status='failed', instructions=None, cycles=None, counters={})
    m5out = out / 'm5out'
    command = load(out / 'launch.json')['command']
    error = None
    try:
        logtext = (out / 'run.log').read_text(errors='replace')
        failures = len(re.findall(r'DIFFTEST MISMATCH|DiffTest.*(?:failed|mismatch)|difftest.*(?:failed|mismatch)|Assertion.*failed|panic:|fatal:', logtext))
        record['difftest_failures'] = failures
        ini, stats = m5out / 'config.ini', m5out / 'stats.txt'
        record.update(ini=str(ini), ini_sha256=sha256(ini), stats=str(stats), stats_sha256=sha256(stats))
        cpu = validate_native_ini(ini)
        native_denominators(stats, cpu)
        counts = parse_stats(stats)
        n, cycles = counts[cpu + '.committedInsts'], counts[cpu + '.numCycles']
        key_counts = {key: value for key, value in counts.items()
                      if re.search(r'committedInsts$|numCycles$|replacement_policy\.|'
                                   r'(?:demand|overall)(?:Misses|Accesses|MissLatency)::total$|'
                                   r'prefetcher\.(?:pfIssued|pfUseful|pfUnused|pfLate)$|'
                                   r'\.(?:tea|dip)\.(?:samples|samplesByState.*)$', key)}
        record.update(instructions=int(n), cycles=int(cycles), counters=key_counts)
        if record['returncode'] != 0 or failures or n <= 0 or cycles <= 0:
            raise ValueError('Formal native completion failed: returncode, DiffTest or ROI denominator')
        terminals = re.findall(r'^Exiting @ tick \d+ because (.+)$', logtext, re.M)
        if not terminals or terminals[-1] != 'a thread reached the max instruction count':
            raise ValueError('Expected normal max-instruction terminal event')
        record['status'] = 'success'
    except (OSError, ValueError, KeyError) as exc:
        error = str(exc)
    closure = dict(passed=record['status'] == 'success', error=error,
                   command=command, cwd=str(m5out / 'dramsim3'), native_window=True)
    return record, closure


def revalidate(out):
    """Recheck returned raw evidence without executing GEM5 or losing old verdicts."""
    old = load(out / 'result.json')
    for key in ('ini', 'stats', 'log'):
        if old.get(key) and sha256(old[key]) != old[key + '_sha256']:
            raise ValueError('Returned raw artifact changed: ' + old[key])
    record, closure = classify(old, out)
    if record != old:
        history = out / 'classification_history' / digest(old)[:16]
        history.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out / 'result.json', history / 'result.json')
        if (out / 'closure.json').exists():
            shutil.copy2(out / 'closure.json', history / 'closure.json')
        save(out / 'reclassification.json', dict(previous_result_sha256=sha256(history / 'result.json'),
             raw_artifacts_unchanged=True, gem5_rerun=False, classifier_sha256=sha256(Path(__file__))))
        save(out / 'result.json', record)
    if not (out / 'closure.json').exists() or load(out / 'closure.json') != closure:
        save(out / 'closure.json', closure)
    return record


SSH = ['ssh', '-oBatchMode=yes', '-oControlMaster=no', '-oControlPath=none', '-oConnectTimeout=10']


def submit(node, job):
    # A short connection starts a detached worker; worker.lock + launch.json
    # prevent an ambiguous SSH acknowledgement from launching GEM5 twice.
    if node not in NODES:
        raise ValueError('Cannot submit to a disallowed node')
    script = """import json,os,subprocess,sys
from pathlib import Path
job=json.loads(sys.argv[1]); out=Path(job['output']); out.mkdir(parents=True,exist_ok=True)
env=dict(os.environ,PYTHONPATH=sys.argv[2],PYTHONDONTWRITEBYTECODE='1')
with (out/'worker.log').open('a') as log:
 p=subprocess.Popen(['python3','-m','xs_paper_flow.runner','worker','--job',sys.argv[1]],env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
print(json.dumps(dict(worker_pid=p.pid)))
"""
    command = ['python3', '-c', script, json.dumps(job), str(ROOT / 'src')]
    try:
        result = subprocess.run([*SSH, node, shlex.join(command)], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        result = subprocess.CompletedProcess(command, 255, '', str(exc))
    out = Path(job['output'])
    with (out / 'submission_attempts.jsonl').open('a') as stream:
        stream.write(json.dumps(dict(time=time.time(), returncode=result.returncode,
                                    stdout=result.stdout, stderr=result.stderr)) + '\n')
    return result.returncode == 0


def remote_state(node, root, names):
    if node not in NODES:
        raise ValueError('Disallowed worker node')
    script = """import json,sys
from pathlib import Path
root=Path(sys.argv[1]); names=json.loads(sys.argv[2]); commands=[]
for p in Path('/proc').glob('[0-9]*'):
 try:
  if (p/'stat').read_text().split()[2]!='Z': commands.append((p/'cmdline').read_bytes().decode(errors='replace'))
 except (OSError,IndexError): pass
states={}
for name in names:
 out=root/name
 states[name]=dict(ready=(out/'result.json').exists() and (out/'closure.json').exists(),launched=(out/'launch.json').exists(),busy=any(str(out) in c for c in commands))
print(json.dumps(states))
"""
    command = ['python3', '-c', script, str(root), json.dumps(names)]
    result = subprocess.run([*SSH, node, shlex.join(command)], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError(f'{node}: {result.stderr}')
    return json.loads(result.stdout)


def point_job(ledger, name, out):
    files = list((ARCHIVE / 'checkpoint' / name).glob('*_memory_.*'))
    if len(files) != 1:
        raise ValueError('Checkpoint not uniquely identified: ' + name)
    return dict(id=name, checkpoint=str(files[0]), identity=ledger['identity'],
                parameter_args=ledger['parameter_args'], output=str(out))


@contextmanager
def scheduler_lock():
    """The kernel drops flock on process exit. Never unlink a shared lock inode."""
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / 'scheduler.lock').open('a+') as lock:
        # Batch workers have a wall-time budget and can queue behind another paper.
        flags = 0 if os.environ.get('XS_BATCH_WORKER') else fcntl.LOCK_NB
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | flags)
        except BlockingIOError as exc:
            lock.seek(0)
            raise BlockingIOError('scheduler busy ' + lock.read().strip()) from exc
        lock.truncate(0)
        json.dump(dict(host=os.uname().nodename, pid=os.getpid(), started=time.time()), lock)
        lock.flush()
        try:
            yield
        finally:
            lock.truncate(0)


def start_detached_points(ledger_path, names, nodes=NODES):
    """Admit a small variant cohort before another controller shares the pool.

    Gate1 ON points can run alongside the required same-binary OFF145. They
    retain their own ledger and are later collected with evaluate(), without
    launching any of them again. The normal controller counts pending workers.
    """
    if not set(nodes) <= set(NODES):
        raise ValueError('Disallowed node')
    with scheduler_lock():
        ledger = load(ledger_path)
        validate('eval_ledger', ledger)
        if len(names) != len(set(names)) or not set(names) <= set(ledger['population']):
            raise ValueError('Unknown or repeated Gate1 point')
        root = RUNTIME / 'runs' / ledger['run_id']
        root.mkdir(parents=True, exist_ok=True)
        for name in names:
            if name in ledger['launches']:
                continue
            snapshots = probe_all()
            with (root / 'detached_admissions.jsonl').open('a') as stream:
                for sample in snapshots:
                    stream.write(json.dumps(sample) + '\n')
            available = [s for s in snapshots if s['node'] in nodes and s['admitted']]
            if task_slots(snapshots) >= 64 or not available:
                raise RuntimeError('No compliant slot for detached Gate1 point')
            node = min(available, key=lambda s: (reserved_slots(s), s['cpu_busy']))['node']
            out = root / name
            out.mkdir(parents=True, exist_ok=True)
            ledger['launches'].append(name)
            ledger['points'].append(dict(id=name, status='running', node=node, returncode=None,
                instructions=None, cycles=None, difftest_failures=None, wall_seconds=None,
                ini=None, ini_sha256=None, stats=None, stats_sha256=None, log=None,
                log_sha256=None, checkpoint_sha256=None, counters={}))
            save(ledger_path, ledger)
            submit(node, point_job(ledger, name, out))
            state = remote_state(node, root, [name])[name]
            if not (state['busy'] or state['launched'] or state['ready']):
                raise RuntimeError('Unacknowledged Gate1 worker; reconcile before continuing: ' + name)
        return ledger


def evaluate(ledger_path, dataset, tier, nodes=NODES, max_jobs=64, selected=None):
    if not 1 <= max_jobs <= MAX_POOL_JOBS:
        raise ValueError(f'Total concurrency must be between 1 and {MAX_POOL_JOBS}')
    if not set(nodes) <= set(NODES):
        raise ValueError('Disallowed node (node033 and node035 are never permitted)')
    ledger_path = Path(ledger_path)
    with scheduler_lock():
        ledger = load(ledger_path)
        check_population(dataset, ledger['identity']['profile_sha256'])
        queue = pending(ledger, tier)
        if selected is not None:
            if len(selected) != len(set(selected)) or not set(selected) <= set(ledger['population']):
                raise ValueError('Explicit Gate1 selection must contain unique population points')
            queue = [n for n in selected if n not in ledger['launches']]
        costs = {p['id']: p['seconds'] for p in dataset['points']}
        queue.sort(key=lambda name: (-costs[name], name))
        active = {p['id']: p['node'] for p in ledger['points'] if p['status'] == 'running'}
        if not set(active.values()) <= set(NODES):
            raise ValueError('Disallowed worker in ledger (node033 and node035 are never permitted)')
        local_root = RUNTIME / 'runs' / ledger['run_id']
        local_root.mkdir(parents=True, exist_ok=True)
        missing = {}
        while queue or active:
            snapshots = probe_all()
            samples = {s['node']: s for s in snapshots}
            with (local_root / 'admissions.jsonl').open('a') as stream:
                for sample in snapshots:
                    stream.write(json.dumps(sample) + '\n')
            for node in sorted(set(active.values())):
                names = [n for n, host in active.items() if host == node]
                try:
                    states = remote_state(node, local_root, names)
                except (RuntimeError, subprocess.TimeoutExpired) as exc:
                    print(json.dumps(dict(node=node, recovery_error=str(exc))), flush=True)
                    continue
                for name, state in states.items():
                    out = local_root / name
                    if state['ready']:
                        collect(node, out)
                        result = revalidate(out)
                        ledger['points'] = [p for p in ledger['points'] if p['id'] != name] + [result]
                        del active[name]
                        missing.pop(name, None)
                        validate('eval_ledger', ledger)
                        save(ledger_path, ledger)
                        print(json.dumps(dict(id=name, node=node, status=result['status'], active=len(active))), flush=True)
                        if result['status'] != 'success':
                            queue.clear()
                    elif state['busy']:
                        missing.pop(name, None)
                    elif not state['launched']:
                        sample = samples[node]
                        total = task_slots(snapshots)
                        if sample.get('admitted') and total < max_jobs:
                            submit(node, point_job(ledger, name, out))
                    else:
                        missing[name] = missing.get(name, 0) + 1
                        if missing[name] >= 2:
                            collect(node, out)
                            for p in ledger['points']:
                                if p['id'] == name:
                                    p['status'] = 'failed'
                            save(out / 'interruption.json', dict(error='Launched worker disappeared without completion receipt', measured=False))
                            del active[name]
                            queue.clear()
                            save(ledger_path, ledger)
            if queue and len(active) < max_jobs:
                occupied = max(len(active), task_slots(snapshots))
                available_slots = max(0, max_jobs - occupied)
                for node in nodes:
                    sample = samples[node]
                    if not sample['admitted']:
                        continue
                    slots = min(24 - reserved_slots(sample),
                                24 - sum(n == node for n in active.values()),
                                available_slots, len(queue))
                    available_slots -= slots
                    for _ in range(slots):
                        name = queue.pop(0)
                        out = local_root / name
                        out.mkdir(parents=True, exist_ok=True)
                        job = point_job(ledger, name, out)
                        ledger['launches'].append(name)
                        ledger['points'].append(dict(id=name, status='running', node=node,
                             returncode=None, instructions=None, cycles=None, difftest_failures=None,
                             wall_seconds=None, ini=None, ini_sha256=None, stats=None, stats_sha256=None,
                             log=None, log_sha256=None, checkpoint_sha256=None, counters={}))
                        save(ledger_path, ledger)
                        active[name] = node
                        submit(node, job)
            if queue or active:
                time.sleep(3)
        return ledger


def collect(node, out):
    node = node.split('.')[0]
    if node not in NODES:
        raise ValueError('Cannot collect from a disallowed node')
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(['rsync', '-a', '-e', shlex.join(SSH), node + ':' + str(out) + '/', str(out) + '/'], check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['worker', 'probe'])
    parser.add_argument('--job')
    args = parser.parse_args()
    print(json.dumps(worker(json.loads(args.job)) if args.action == 'worker' else probe_all()))


if __name__ == '__main__':
    main()
