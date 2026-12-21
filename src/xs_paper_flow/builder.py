"""Build an owned, committed worktree on an admitted node with source receipts."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import resource
import shlex
import shutil
import subprocess
import sys
import time

from .common import ROOT, RUNTIME, load, save, sha256
from .runner import NODES, PROBE, SSH, probe, reserved_slots, MAX_NODE_JOBS, MAX_CPU_BUSY, MIN_AVAILABLE_GIB, remote_environment
from .baseline import resolve


def remote_build(settings):
    source, attempt = Path(settings['source']), Path(settings['attempt'])
    attempt.mkdir(parents=True, exist_ok=True)
    expected = load(attempt / 'sources.json')
    mismatches = [name for name, expected_hash in expected.items() if sha256(source / name) != expected_hash]
    if mismatches:
        raise ValueError('Transferred source mismatch: ' + str(mismatches))
    dependency = source / 'ext/dramsim3/DRAMsim3'
    if not dependency.exists():
        if not os.environ.get('XS_DRAMSIM3_ROOT'):
            raise ValueError('Initialize ext/dramsim3/DRAMsim3 or set XS_DRAMSIM3_ROOT')
        shutil.copytree(Path(os.environ['XS_DRAMSIM3_ROOT']), dependency,
                        ignore=shutil.ignore_patterns('.git', 'build'))
    build_root = RUNTIME / 'build' / settings['tag']
    build_root.mkdir(parents=True, exist_ok=True)
    link = source / 'build'
    if not link.exists():
        link.symlink_to(build_root, target_is_directory=True)
    if link.resolve() != build_root.resolve():
        raise ValueError('Unexpected build directory')
    sample = json.loads(subprocess.check_output([sys.executable, '-c', PROBE], text=True))
    sample['node'] = os.uname().nodename.split('.')[0]
    sample['admitted'] = (sample['node'] in NODES and sample['cpu_busy'] <= MAX_CPU_BUSY
                          and sample['available_gib'] >= MIN_AVAILABLE_GIB and reserved_slots(sample) < MAX_NODE_JOBS)
    if not sample['admitted']:
        raise ValueError('Build node no longer admitted: ' + str(sample))
    jobs = settings['jobs']
    if not 1 <= jobs <= 32:
        raise ValueError('Remote compile concurrency cannot exceed 32')
    resource.setrlimit(resource.RLIMIT_NOFILE, (65536, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
    env = dict(os.environ, CC='clang', CXX='clang++', CCACHE_DISABLE='1',
               PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(RUNTIME))
    command = ['scons', 'build/RISCV/gem5.fast', '-j' + str(jobs), '--with-lto', '--linker=gold',
               'LINKFLAGS_EXTRA=-Wl,-plugin-opt,jobs=' + str(jobs)]
    receipt = dict(complete=False, returncode=None, source_git_sha=settings['git_sha'],
        source_patch_sha256=settings['patch_sha256'], command=command, admission=sample,
        source_verification=dict(passed=True, checked_files=len(expected)),
        compiler=subprocess.check_output(['clang++', '--version'], text=True),
        dramsim_sha256=sha256(dependency / 'libdramsim3.so'), variants={}, unit_tests=[])
    save(attempt / 'build.json', receipt)
    start = time.monotonic()
    with (attempt / 'build.log').open('w') as log:
        rc = subprocess.run(command, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    receipt.update(returncode=rc, complete=rc == 0, build_wall_seconds=time.monotonic() - start)
    if rc == 0:
        binary = source / 'build/RISCV/gem5.fast'
        receipt['variants']['fast'] = dict(binary=str(binary), binary_sha256=sha256(binary))
        targets = ['build/RISCV/' + name for name in settings['unit_targets']]
        unit_command = ['scons', *targets, '-j' + str(jobs), '--unit-test']
        with (attempt / 'unit_build.log').open('w') as log:
            unit_rc = subprocess.run(unit_command, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        receipt['unit_build'] = dict(command=unit_command, returncode=unit_rc)
        if unit_rc == 0:
            for ordinal, name in enumerate(settings['unit_targets']):
                test_command = [str(source / 'build/RISCV' / name)]
                log_path = attempt / f'gtest-{ordinal}.log'
                with log_path.open('w') as log:
                    result = subprocess.run(test_command, env=env, stdout=log, stderr=subprocess.STDOUT)
                receipt['unit_tests'].append(dict(command=test_command, returncode=result.returncode, log=str(log_path)))
    save(attempt / 'build.json', receipt)
    return receipt


def build(source, node, tag, unit_targets, base=None, jobs=32):
    source = Path(source).resolve()
    if node not in NODES or not 1 <= jobs <= 32:
        raise ValueError('Build requires an allowed node and at most 32 jobs')
    git_dir = subprocess.check_output(['git', '-C', str(source), 'rev-parse', '--git-dir'], text=True).strip()
    common_dir = subprocess.check_output(['git', '-C', str(source), 'rev-parse', '--git-common-dir'], text=True).strip()
    if git_dir == common_dir:
        raise ValueError('Build only an explicitly isolated linked worktree')
    if subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain'], text=True).strip():
        raise ValueError('Commit the reviewed source before freezing a build')
    base = base or resolve(source)['revision']
    base = subprocess.check_output(['git', '-C', str(source), 'rev-parse', base + '^{commit}'], text=True).strip()
    subprocess.run(['git', '-C', str(source), 'merge-base', '--is-ancestor', base, 'HEAD'], check=True)
    sample = probe(node)
    if not sample['admitted']:
        raise ValueError('Node does not meet resource policy: ' + str(sample))
    attempt = RUNTIME / 'build_attempts' / (tag + '-' + str(time.time_ns()))
    attempt.mkdir(parents=True)
    git_sha = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    patch = subprocess.check_output(['git', '-C', str(source), 'diff', '--no-ext-diff', base, 'HEAD'])
    (attempt / 'source.patch').write_bytes(patch)
    names = subprocess.check_output(['git', '-C', str(source), 'ls-files', 'src', 'configs',
                                     'SConstruct', 'site_scons', 'build_opts'], text=True).splitlines()
    save(attempt / 'sources.json', {name: sha256(source / name) for name in names if (source / name).is_file()})
    settings = dict(source=str(source), node=node, tag=tag, jobs=jobs, attempt=str(attempt),
                    git_sha=git_sha, base_git_sha=base, patch_sha256=sha256(attempt / 'source.patch'),
                    unit_targets=unit_targets)
    save(attempt / 'settings.json', settings)
    subprocess.run([*SSH, node, shlex.join(['mkdir', '-p', str(source), str(attempt), str(ROOT)])], check=True)
    transfer = ['rsync', '-a', '-e', shlex.join(SSH)]
    subprocess.run([*transfer, '--exclude=.git', '--exclude=build', '--exclude=__pycache__',
                    str(source) + '/', node + ':' + str(source) + '/'], check=True)
    subprocess.run([*transfer, '--exclude=.git', '--exclude=data', '--exclude=__pycache__',
                    str(ROOT) + '/', node + ':' + str(ROOT) + '/'], check=True)
    subprocess.run([*transfer, str(attempt) + '/', node + ':' + str(attempt) + '/'], check=True)
    command = ['env', *[f'{k}={v}' for k,v in remote_environment().items()], 'PYTHONPATH=' + str(ROOT / 'src'), 'PYTHONDONTWRITEBYTECODE=1',
               'python3', '-m', 'xs_paper_flow.builder', '--remote', str(attempt / 'settings.json')]
    process = subprocess.run([*SSH, node, shlex.join(command)])
    subprocess.run([*transfer, node + ':' + str(attempt) + '/', str(attempt) + '/'], check=True)
    receipt = load(attempt / 'build.json')
    if process.returncode or not receipt['complete']:
        raise RuntimeError('Build failed; evidence retained at ' + str(attempt))
    if receipt.get('unit_build', {}).get('returncode') != 0 or any(r['returncode'] for r in receipt['unit_tests']):
        raise RuntimeError('Unit tests failed; evidence retained at ' + str(attempt))
    build_root = RUNTIME / 'build' / tag
    (build_root / 'RISCV').mkdir(parents=True, exist_ok=True)
    if not (source / 'build').exists():
        (source / 'build').symlink_to(build_root, target_is_directory=True)
    binary = source / 'build/RISCV/gem5.fast'
    subprocess.run([*transfer, node + ':' + str(binary), str(binary)], check=True)
    if sha256(binary) != receipt['variants']['fast']['binary_sha256']:
        raise ValueError('Returned binary identity mismatch')
    ready_payload = dict(
        ready=True, tag=tag, node=node, git_sha=git_sha, base_git_sha=base,
        binary=str(binary), binary_sha256=receipt['variants']['fast']['binary_sha256'],
        build_receipt=str(attempt / 'build.json'), source_patch=str(attempt / 'source.patch'),
        verified_at=time.time(),
    )
    save(attempt / 'ready.json', ready_payload)
    return dict(attempt=str(attempt), build_receipt=str(attempt / 'build.json'),
                ready_receipt=str(attempt / 'ready.json'),
                source_patch=str(attempt / 'source.patch'), binary=str(binary), git_sha=git_sha, base_git_sha=base)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remote', type=Path)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--node', choices=NODES, default=NODES[0] if NODES else None)
    parser.add_argument('--tag')
    parser.add_argument('--base', help='Frozen base SHA; resolves latest upstream default branch when omitted')
    parser.add_argument('--unit-targets', nargs='+')
    parser.add_argument('-j', '--jobs', type=int, default=32)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = remote_build(load(args.remote)) if args.remote else build(
        args.source, args.node, args.tag, args.unit_targets, args.base, args.jobs)
    if args.output:
        save(args.output, result)
    else:
        import json
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
