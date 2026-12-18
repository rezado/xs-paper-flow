"""Controlled OFF/Lite/s25 and leave-one-out execution using native workers."""

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import json
import fcntl
from pathlib import Path
import shlex
import subprocess
import time

from .common import ROOT, RUNTIME, digest, load, save, sha256
from .prefetch_contracts import split_points
from .runner import NODES, SSH, probe_all, revalidate, reserved_slots


def evaluate(plan, split, checkpoints, identity, output, nodes=NODES, jobs=24, adopt_running=False, node_jobs=24):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output/'supervisor.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _evaluate(plan, split, checkpoints, identity, output, nodes, jobs, adopt_running, node_jobs)


def _evaluate(plan, split, checkpoints, identity, output, nodes, jobs, adopt_running, node_jobs):
    points = split_points(split)
    if plan['split_sha256'] != digest(split):
        raise ValueError('Frozen evaluation split mismatch')
    if not nodes or not set(nodes) <= set(NODES) or not 1 <= jobs <= 240 or not 1 <= node_jobs <= 32:
        raise ValueError('Disallowed node or concurrency')
    allowed = {'holdout'} if plan['partition'] == 'holdout' else {'train', 'screen'}
    if any(p not in points or points[p]['partition'] not in allowed for p in plan['points']):
        raise ValueError('Evaluation partition leakage')
    if not plan['points'] or not plan['variants']:
        raise ValueError('Evaluation requires points and variants')
    by_id = {p['id']: p for p in checkpoints}
    for p in plan['points']:
        if by_id[p]['checkpoint_sha256'] != points[p]['checkpoint_sha256']:
            raise ValueError('Evaluation checkpoint identity mismatch')
    for field in ('binary','ref','config_script'):
        if sha256(identity[field]) != identity[field+'_sha256']:
            raise ValueError('Evaluation artifact changed: '+field)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    freeze = dict(plan=plan, checkpoints=checkpoints, identity=identity)
    frozen = output/'freeze.json'
    if frozen.exists() and load(frozen) != freeze:
        raise ValueError('Cannot resume a different evaluation')
    save(frozen, freeze)
    previous = load(output/'evaluation.json') if (output/'evaluation.json').exists() else {}
    receipt = dict(freeze_sha256=digest(freeze), points=[], admissions=previous.get('admissions', []), complete=False,
                   failed=[], started_at=time.time())
    pending=[]
    adopted=[]
    supervisors_lock=RUNTIME/'prefetch-dispatch.lock'
    supervisors_lock.parent.mkdir(parents=True,exist_ok=True)
    def point_output(variant, point):
        override=plan.get('output_paths',{}).get(variant+'|'+point)
        return Path(override).resolve() if override else output/variant/point
    for variant, args in plan['variants'].items():
        for p in plan['points']:
            out=point_output(variant,p)
            if (out/'result.json').exists():
                original=load(out/'launch.json')['job']
                if (original['identity']!=identity or original['parameter_args']!=args or
                        original['id']!=p or original['checkpoint']!=by_id[p]['checkpoint']):
                    raise ValueError('Existing result has a different identity: '+str(out))
                record=revalidate(out)
                receipt['points'].append(record)
                if record['status'] != 'success':
                    receipt['failed'].append(str(out))
                continue
            job=dict(id=p, output=str(out.resolve()), identity=identity, checkpoint=by_id[p]['checkpoint'],
                     archive=by_id[p]['archive'], checkpoint_sha256=by_id[p]['checkpoint_sha256'],
                     parameter_args=args)
            if (out/'launch.json').exists():
                if not adopt_running:
                    raise ValueError('Unfinished launch requires --adopt-running: '+str(out))
                launch=load(out/'launch.json')
                original=launch['job']
                if any(original[k]!=job[k] for k in ('id','output','identity','checkpoint','parameter_args')):
                    raise ValueError('Cannot adopt a different launch: '+str(out))
                node=launch['hostname'].split('.')[0]
                if node not in nodes:
                    raise ValueError('Adopted worker outside selected nodes')
                adopted.append((node,job,launch['pid']))
            else:
                pending.append(job)
    def run(node,job):
        out=Path(job['output']);out.mkdir(parents=True,exist_ok=True)
        command=['env','PYTHONPATH='+str(ROOT/'src'),'XS_RUNTIME_DIR='+str(RUNTIME),
            'TMPDIR='+str(RUNTIME),'PYTHONDONTWRITEBYTECODE=1','python3','-m',
            'xs_paper_flow.runner','worker','--job',json.dumps(job)]
        launch=[*SSH,node,shlex.join(command)]
        save(out/'submission.json',dict(node=node,command=launch))
        with (out/'submission.log').open('w') as stream:
            rc=subprocess.run(launch,stdout=stream,stderr=subprocess.STDOUT).returncode
        if rc or not (out/'result.json').exists():
            return dict(id=job['id'],status='failed',node=node,
                        error='SSH/worker failed: '+str(out/'submission.log'))
        return revalidate(out)
    def adopt(node,job,pid):
        out=Path(job['output'])
        while not (out/'result.json').exists():
            command=['python3','-c','import os,sys; os.kill(int(sys.argv[1]),0)',str(pid)]
            alive=subprocess.run([*SSH,node,shlex.join(command)],capture_output=True,timeout=30)
            if alive.returncode:
                raise RuntimeError('Adopted worker disappeared; inspect '+str(out))
            time.sleep(10)
        return revalidate(out)
    point_order={p:i for i,p in enumerate(plan['points'])}
    pending.sort(key=lambda job: point_order[job['id']])
    with ThreadPoolExecutor(jobs) as pool:
        futures={pool.submit(adopt,*item):item[:2] for item in adopted}
        last_probe=0.
        while pending or futures:
            now=time.monotonic()
            if pending and len(futures)<jobs and (now-last_probe>=30 or not futures):
                with supervisors_lock.open('w') as dispatch_lock:
                    fcntl.flock(dispatch_lock,fcntl.LOCK_EX)
                    snapshots=probe_all(nodes)
                    receipt['admissions'].append(snapshots)
                    slots=[]
                    for sample in sorted(snapshots,key=lambda x:x.get('cpu_busy',1)):
                        if (sample.get('error') or sample['cpu_busy'] > .70 or
                                sample['available_gib'] < 100 or reserved_slots(sample) >= node_jobs):
                            continue
                        scheduled=sum(1 for n,_ in futures.values() if n==sample['node'])
                        unseen=max(0,scheduled-len(sample.get('task_worker_pids',[])))
                        room=min(node_jobs-reserved_slots(sample)-unseen,int((.80-sample['cpu_busy'])*192),
                                 int((sample['available_gib']-100)/10))
                        slots.extend([sample['node']]*max(0,room))
                    launched=[]
                    for node in slots[:min(jobs-len(futures),len(pending))]:
                        job=pending.pop(0)
                        futures[pool.submit(run,node,job)]=(node,job)
                        launched.append((node,job))
                    # Wait only for workers to publish their launch identity,
                    # not for GEM5 completion, before releasing admission.
                    deadline=time.monotonic()+30
                    while launched and time.monotonic()<deadline:
                        launched=[(n,j) for n,j in launched if not (Path(j['output'])/'launch.json').exists()
                                  and not (Path(j['output'])/'result.json').exists()]
                        if launched:
                            time.sleep(.25)
                last_probe=now
                save(output/'evaluation.json',receipt)
                if not futures:
                    raise RuntimeError('No admitted compute slots; frozen evaluation can resume')
            done,_=wait(futures,timeout=10,return_when=FIRST_COMPLETED)
            for future in done:
                node,job=futures.pop(future)
                try:
                    record=future.result()
                except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
                    record=dict(id=job['id'],status='failed',node=node,error=str(exc))
                receipt['points'].append(record)
                if record['status']!='success':
                    receipt['failed'].append(record)
                save(output/'evaluation.json',receipt)
            if done:
                last_probe=0.
    receipt['complete']=not receipt['failed']
    receipt['finished_at']=time.time()
    save(output/'evaluation.json',receipt)
    return receipt


def review(plan, split, profile, evaluation):
    """Feed controlled performance, traffic and ablation results back to search."""
    from .common import INT_BENCHMARKS
    from .diagnostics import score
    from .runner import parse_stats
    points = split_points(split)
    if plan['split_sha256'] != digest(split):
        raise ValueError('Review split mismatch')
    allowed = {'holdout'} if plan['partition']=='holdout' else {'train','screen'}
    if any(points[p]['partition'] not in allowed for p in plan['points']):
        raise ValueError('Review partition leakage')
    evaluation=Path(evaluation).resolve()
    frozen=load(evaluation/'freeze.json')
    if frozen['plan']!=plan:
        raise ValueError('Review plan differs from executed freeze')
    dataset={'points':[]}
    for key in plan['points']:
        wl,pt=key.rsplit('/',1)
        benchmark=profile[wl].get('benchmark',wl.split('_')[0])
        dataset['points'].append(dict(id=key,workload=wl,benchmark=benchmark,
            suite=profile[wl].get('suite','int' if benchmark in INT_BENCHMARKS else 'fp'),
            weight=float(profile[wl]['points'][pt]),instructions=float(profile[wl]['insts'])))
    ledgers, traffic, activation = {}, {}, {}
    for variant,args in plan['variants'].items():
        records=[];traffic[variant]={};activation[variant]=0
        for key in plan['points']:
            override=plan.get('output_paths',{}).get(variant+'|'+key)
            out=Path(override).resolve() if override else evaluation/variant/key
            if not (out/'result.json').exists():
                continue
            launch=load(out/'launch.json')['job']
            if launch['identity']!=frozen['identity'] or launch['parameter_args']!=args:
                raise ValueError('Mixed evaluation identity: '+str(out))
            record=revalidate(out)
            if record['status']!='success':
                continue
            records.append(record)
            raw=(out/'m5out/stats.txt').read_text()
            blocks=raw.split('Begin Simulation Statistics')[1:]
            memory=[]
            for block in blocks:
                values={}
                for line in block.splitlines():
                    cells=line.split()
                    if len(cells)>=2 and cells[0] in ('system.mem_ctrls.bytesRead::total','system.mem_ctrls.bytesWritten::total'):
                        values[cells[0]]=float(cells[1])
                # Native zero-suppressed write vectors omit ::total until the
                # first write. The parent read vector anchors producer identity.
                memory.append(sum(values.values()) if 'system.mem_ctrls.bytesRead::total' in values else None)
            if len(memory)!=2 or any(value is None for value in memory):
                raise ValueError('Missing cumulative DRAM read/write counters: '+str(out))
            stats=parse_stats(out/'m5out/stats.txt')
            traffic[variant][key]=(memory[1]-memory[0])/record['instructions']
            activation[variant]+=sum(stats.get('system.cpu.dcache.prefetcher.pfIssued_srcs::Residual'+str(i),0) for i in range(4))
        ledgers[variant]=dict(identity=frozen['identity'],points=records)
    def compare(control,candidate):
        counts=[len(ledgers[k]['points']) for k in (control,candidate)]
        result=dict(control=control,candidate=candidate,completed=counts,total=len(plan['points']),status='pending')
        if counts!=[len(plan['points'])]*2:
            return result
        summary,contributions,ratios=score(dataset,ledgers[control],ledgers[candidate])
        q={p['id']:p['full_profile_weight'] for p in contributions}
        programs={p['benchmark'] for p in dataset['points']}
        memory={v:sum(q[k]*bpi for k,bpi in traffic[v].items())/len(programs) for v in (control,candidate)}
        denominators={v:{r['id']:r['cycles']/r['instructions'] for r in ledgers[v]['points']}
                      for v in (control,candidate)}
        bandwidth={v:sum(sum(q[p['id']]*traffic[v][p['id']] for p in dataset['points'] if p['benchmark']==b)/
                        sum(q[p['id']]*denominators[v][p['id']] for p in dataset['points'] if p['benchmark']==b)*1000/333
                        for b in programs)/len(programs) for v in (control,candidate)}
        result.update(status='complete',performance=summary,
            benchmarks={b:(1/r-1)*100 for b,r in ratios.items()},
            points=contributions,dram_bytes_per_instruction=memory,
            dram_bpi_change_pct=(memory[candidate]/memory[control]-1)*100,
            dram_bandwidth_GBs=bandwidth,
            residual_issued=activation[candidate],
            recommendation='next_tier' if summary['delta_spec06']>0 and activation[candidate]>0 else 'no_gain_or_inactive')
        return result
    comparisons=[];ablations=[]
    for label in plan['variants']:
        if label=='off':
            continue
        control='off' if label in ('lite','s25') else 'lite' if label.startswith('lite') else 's25'
        comparisons.append(compare(control,label))
        if '-without-' in label and control+'+all' in plan['variants']:
            ablations.append(compare(label,control+'+all'))
    expected={wl+'/'+str(pt) for wl,item in profile.items() for pt in item['points']}
    return dict(schema_version=1,split_sha256=digest(split),partition=plan['partition'],
        freeze_sha256=digest(frozen),scope='full_profile' if set(plan['points'])==expected else 'screen_subset_proxy',
        comparisons=comparisons,leave_one_out=ablations,agent_auto_accept=False,
        limitations=['Subset proxies normalize only measured workloads/points; they are not full SPEC scores.',
                     'Hardware/RTL feasibility and regression guards require review; positive IPC is not acceptance.'])
