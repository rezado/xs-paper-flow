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
import shutil
import subprocess
import sys
import time

from .common import ARCHIVE, ROOT, RUNTIME, check_population, digest, fast_eval_imports, load, save, sha256
from .schemas import validate
from . import common, profile

def _names(key):
    value = common.environment().get(key, [])
    return tuple(value.replace(',', ' ').split() if isinstance(value, str) else value)


FORBIDDEN_NODES = _names('XS_FORBIDDEN_NODES')
NODES = tuple(n for n in _names('XS_NODES') if n not in FORBIDDEN_NODES)
MAX_NODE_JOBS = int(common.environment().get('XS_MAX_NODE_JOBS', 24))
MAX_POOL_JOBS = int(common.environment().get('XS_MAX_JOBS', 64))
MAX_CPU_BUSY = float(common.environment().get('XS_MAX_CPU_BUSY', .70))
MIN_AVAILABLE_GIB = float(common.environment().get('XS_MIN_AVAILABLE_GIB', 100))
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
        raise ValueError(f'Node {node!r} is not in the configured allowed compute pool; forbidden: {FORBIDDEN_NODES}')
    try:
        p = subprocess.run(['ssh', '-oBatchMode=yes', '-oControlMaster=no', '-oControlPath=none', '-oConnectTimeout=10', node,
                            'python3 -'], input=PROBE, text=True, capture_output=True, timeout=25)
    except subprocess.TimeoutExpired as exc:
        return dict(node=node, admitted=False, error=str(exc))
    if p.returncode:
        return dict(node=node, admitted=False, error=p.stderr)
    value = json.loads(p.stdout)
    value.update(node=node, sampled_at=time.time())
    value['admitted'] = (value['cpu_busy'] <= MAX_CPU_BUSY and value['available_gib'] >= MIN_AVAILABLE_GIB
                         and reserved_slots(value) < MAX_NODE_JOBS)
    return value


def probe_all(nodes=NODES):
    if not nodes:
        raise ValueError('Configure XS_NODES before scheduling')
    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        return list(pool.map(probe, nodes))


def tier_plan(dataset):
    return profile.plan(dataset)


def pending(ledger, tier):
    validate('eval_ledger', ledger)
    attempted = set(ledger['launches'])
    # A launched point is never silently rerun, including failed/interrupted jobs.
    return [name for name in ledger['tiers'][str(tier)] if name not in attempted]


def new_ledger(paper_id, variant, identity, dataset, args, allowed, comparison_mode='same_binary'):
    from .comparison import mode
    mode({'comparison_mode': comparison_mode})
    value = dict(schema_version=1, paper_id=paper_id,
                 run_id='paperflow-' + variant + '-' + digest([paper_id, identity, args, profile.identity(dataset)])[:16],
                 variant=variant, identity=identity, **profile.measurement(dataset), difftest=True, mem_dedup=True, tea=True, dip=True,
                 parameter_args=args, declared_config_changes=allowed,
                 population=[p['id'] for p in dataset['points']], tiers=tier_plan(dataset),
                 points=[], launches=[], summary={'delta_spec06': None, 'delta_specint': None,
                                                 'delta_specfp': None}, agent_auto_accept=False)
    if comparison_mode == 'cross_binary':
        value['comparison_mode'] = comparison_mode
        value['run_id'] += '-cross'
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


def native_denominators(path, cpu, measurement=None):
    m = measurement or profile.DEFAULT_MEASUREMENT
    warmup, roi = m['warmup_instructions'], m['roi_instructions']
    blocks = re.findall(r'Begin Simulation Statistics(.*?)End Simulation Statistics',
                        Path(path).read_text(), re.S)
    found = [re.search(r'^' + re.escape(cpu) + r'\.committedInsts\s+(\d+)', b, re.M) for b in blocks]
    if any(m is None for m in found):
        raise ValueError('Missing native retired-instruction denominator')
    counts = [int(m[1]) for m in found]
    if len(counts) != 2 or counts[0] < warmup or sum(counts) < warmup + roi or counts[1] <= 0:
        raise ValueError('Native warmup/terminal retirement counts do not close: ' + str(counts))
    return counts


def validate_native_ini(path, measurement=None):
    m = measurement or profile.DEFAULT_MEASUREMENT
    warmup, roi = m['warmup_instructions'], m['roi_instructions']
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
    if ini.getint(cpu, 'warmupInstCount') != warmup or ini.getint(cpu, 'max_insts_any_thread') != warmup + roi:
        raise ValueError('Native window differs from frozen measurement')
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
        for path_key, hash_key in [('binary', 'binary_sha256'), ('ref', 'ref_sha256'),
                                    ('config_script', 'config_script_sha256')]:
            if sha256(identity[path_key]) != identity[hash_key]:
                raise ValueError('Worker identity mismatch: ' + path_key)
        if sha256(common.restorer_path()) != identity['restorer_sha256']:
            raise ValueError('Worker restorer identity mismatch')
        checkpoint = job['checkpoint']
        checkpoint_hash = sha256(checkpoint)
        m5out = out / 'm5out'
        (m5out / 'dramsim3').mkdir(parents=True, exist_ok=True)
        driver = out / 'driver.py'
        m = job.get('measurement', profile.DEFAULT_MEASUREMENT)
        driver.write_text(f'import runpy,sys\nfrom _m5 import core\ncore.seedRandom({m["seed"]})\n'
                          + f'sys.path.insert(0, {str(Path(identity["config_script"]).parent.parent)!r})\n'
                          + f'runpy.run_path({identity["config_script"]!r}, run_name="__m5_main__")\n')
        command = [identity['binary'], '--outdir=' + str(m5out), str(driver),
                   '--generic-rv-cpt=' + checkpoint, '--difftest-ref-so=' + identity['ref'],
                   '--gcpt-restorer=' + str(common.restorer_path()),
                   '--enable-difftest', '--enable-mem-dedup', '--enable-tea', '--enable-dip',
                   f'--warmup-insts-no-switch={m["warmup_instructions"]}',
                   f'--maxinsts={m["warmup_instructions"] + m["roi_instructions"]}', *job['parameter_args']]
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
    launch = load(out / 'launch.json')
    command = launch['command']
    m = launch.get('job', {}).get('measurement', profile.DEFAULT_MEASUREMENT)
    error = None
    try:
        logtext = (out / 'run.log').read_text(errors='replace')
        failures = len(re.findall(r'DIFFTEST MISMATCH|DiffTest.*(?:failed|mismatch)|difftest.*(?:failed|mismatch)|Assertion.*failed|panic:|fatal:', logtext))
        record['difftest_failures'] = failures
        ini, stats = m5out / 'config.ini', m5out / 'stats.txt'
        record.update(ini=str(ini), ini_sha256=sha256(ini), stats=str(stats), stats_sha256=sha256(stats))
        cpu = validate_native_ini(ini, m)
        native_denominators(stats, cpu, m)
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
        for name in ('result.json', 'closure.json'):
            shutil.copy2(out / name, history / name)
        save(out / 'reclassification.json', dict(previous_result_sha256=sha256(history / 'result.json'),
             raw_artifacts_unchanged=True, gem5_rerun=False, classifier_sha256=sha256(Path(__file__))))
        save(out / 'result.json', record)
        save(out / 'closure.json', closure)
    return record


SSH = ['ssh', '-oBatchMode=yes', '-oControlMaster=no', '-oControlPath=none', '-oConnectTimeout=10']


def remote_environment():
    # Explicitly carry local runtime policy to remote processes; SSH does not
    # forward arbitrary environment variables and an empty node pool is denied.
    return dict(XS_NODES=' '.join(NODES), XS_FORBIDDEN_NODES=' '.join(FORBIDDEN_NODES),
                XS_CHECKPOINT_ARCHIVE=str(common.ARCHIVE), XS_RESTORER=str(common.restorer_path()),
                XS_RUNTIME_DIR=str(RUNTIME), XS_MAX_JOBS=str(MAX_POOL_JOBS),
                XS_MAX_NODE_JOBS=str(MAX_NODE_JOBS), XS_MAX_CPU_BUSY=str(MAX_CPU_BUSY),
                XS_MIN_AVAILABLE_GIB=str(MIN_AVAILABLE_GIB))


def submit(node, job):
    # A short connection starts a detached worker; worker.lock + launch.json
    # prevent an ambiguous SSH acknowledgement from launching GEM5 twice.
    if node not in NODES:
        raise ValueError('Cannot submit to a disallowed node')
    script = """import json,os,subprocess,sys
from pathlib import Path
job=json.loads(sys.argv[1]); out=Path(job['output']); out.mkdir(parents=True,exist_ok=True)
env=dict(os.environ,**json.loads(sys.argv[3]),PYTHONPATH=sys.argv[2],PYTHONDONTWRITEBYTECODE='1')
with (out/'worker.log').open('a') as log:
 p=subprocess.Popen(['python3','-m','xs_paper_flow.runner','worker','--job',sys.argv[1]],env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
print(json.dumps(dict(worker_pid=p.pid)))
"""
    command = ['python3', '-c', script, json.dumps(job), str(ROOT / 'src'), json.dumps(remote_environment())]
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


def point_job(ledger, name, out, dataset=None):
    checkpoint = common.checkpoint_path(name, dataset)
    return dict(id=name, checkpoint=str(checkpoint), identity=ledger['identity'],
                measurement={k: ledger[k] for k in profile.DEFAULT_MEASUREMENT},
                parameter_args=ledger['parameter_args'], output=str(out))


def start_detached_points(ledger_path, names, nodes=NODES):
    """Admit a small variant cohort before another controller shares the pool.

    Gate1 ON points can run alongside the required same-binary OFF145. They
    retain their own ledger and are later collected with evaluate(), without
    launching any of them again. The normal controller counts pending workers.
    """
    if not nodes or not set(nodes) <= set(NODES):
        raise ValueError('Disallowed node')
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / 'scheduler.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
            if task_slots(snapshots) >= MAX_POOL_JOBS or not available:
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


def evaluate(ledger_path, dataset, tier, nodes=NODES, max_jobs=MAX_POOL_JOBS, selected=None):
    if not 1 <= max_jobs <= MAX_POOL_JOBS:
        raise ValueError(f'Total concurrency must be between 1 and {MAX_POOL_JOBS}')
    if not nodes or not set(nodes) <= set(NODES):
        raise ValueError(f'Disallowed node; allowed={NODES}, forbidden={FORBIDDEN_NODES}')
    ledger_path = Path(ledger_path)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with (RUNTIME / 'scheduler.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
                    elif state['busy']:
                        missing.pop(name, None)
                    elif not state['launched']:
                        sample = samples[node]
                        total = task_slots(snapshots)
                        if sample.get('admitted') and total < max_jobs:
                            submit(node, point_job(ledger, name, out, dataset))
                    else:
                        missing[name] = missing.get(name, 0) + 1
                        if missing[name] >= 2:
                            collect(node, out)
                            for p in ledger['points']:
                                if p['id'] == name:
                                    p['status'] = 'failed'
                            save(out / 'interruption.json', dict(error='Launched worker disappeared without completion receipt', measured=False))
                            del active[name]
                            save(ledger_path, ledger)
            if queue and len(active) < max_jobs:
                occupied = max(len(active), task_slots(snapshots))
                available_slots = max(0, max_jobs - occupied)
                for node in nodes:
                    sample = samples[node]
                    if not sample['admitted']:
                        continue
                    slots = min(MAX_NODE_JOBS - reserved_slots(sample),
                                MAX_NODE_JOBS - sum(n == node for n in active.values()),
                                available_slots, len(queue))
                    available_slots -= slots
                    for _ in range(slots):
                        name = queue.pop(0)
                        out = local_root / name
                        out.mkdir(parents=True, exist_ok=True)
                        job = point_job(ledger, name, out, dataset)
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
