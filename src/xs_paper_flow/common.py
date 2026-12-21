"""Small shared filesystem and process primitives."""

from __future__ import annotations

import hashlib
import json
import os
import math
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def environment():
    """Optional repository-local defaults; process environment takes precedence."""
    path = ROOT / 'env.json'
    defaults = json.loads(path.read_text()) if path.is_file() else {}
    return {**defaults, **os.environ}


WORK = (ROOT / Path(environment().get('XS_WORK_ROOT', ROOT.parent)).expanduser()).resolve()
RUNTIME = ROOT / Path(environment().get('XS_RUNTIME_DIR', Path.home() / '.tmp/xs-paper-flow')).expanduser()
PERF = ROOT / Path(environment().get('XS_PERF_ROOT', str(WORK / 'xs-perf'))).expanduser()
DB_TOOLS = WORK / 'XiangShan-Dashboard-wt-diff-db/internal/data_import'
FAST_EVAL = ROOT / Path(environment().get('XS_FAST_EVAL_ROOT', str(WORK / 'warmup_fingerprint/src'))).expanduser()
ARCHIVE = ROOT / Path(environment().get('XS_CHECKPOINT_ARCHIVE', 'local/checkpoints')).expanduser()
SOURCE_DB = ROOT / Path(environment().get('XS_SOURCE_DB', 'local/performance.sqlite')).expanduser()
INT_BENCHMARKS = {'perlbench', 'bzip2', 'gcc', 'mcf', 'gobmk', 'hmmer', 'sjeng',
                  'libquantum', 'h264ref', 'omnetpp', 'astar', 'xalancbmk'}


def load(path):
    return json.loads(Path(path).read_text())


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + '.new')
    pending.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
    pending.replace(path)


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def readonly_python(script, args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(RUNTIME))
    result = subprocess.run([sys.executable, str(script), *map(str, args)],
                            env=env, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f'{script}: {result.stdout}\n{result.stderr}')
    return json.loads(result.stdout)


def fast_eval_imports():
    if str(FAST_EVAL) not in sys.path:
        sys.path.insert(0, str(FAST_EVAL))
    # Imports from the protected reference must never write bytecode there.
    sys.dont_write_bytecode = True


def profile_path(dataset, profile_sha256):
    """Explicit profile or discover a unique matching legacy archive profile."""
    configured = dataset.get('profile') or environment().get('XS_PROFILE')
    paths = [ROOT / Path(configured).expanduser()] if configured else list((ARCHIVE / 'json').glob('*.json'))
    matching = [p for p in paths if p.is_file() and sha256(p) == profile_sha256]
    if len(matching) != 1:
        raise ValueError('Set dataset.profile or XS_PROFILE to the frozen profile')
    return matching[0]


def restorer_path():
    return ROOT / Path(environment().get('XS_RESTORER', str(ARCHIVE / 'gcpt/gcpt.bin'))).expanduser()


def checkpoint_path(name, dataset=None):
    if dataset is not None:
        point = next(p for p in dataset['points'] if p['id'] == name)
        if point.get('checkpoint'):
            return ROOT / Path(point['checkpoint']).expanduser()
    # The legacy archive layout is optional; no specific suite or host is required.
    files = list((ARCHIVE / 'checkpoint' / name).glob('*_memory_.*'))
    if len(files) != 1:
        raise ValueError('Checkpoint not uniquely identified: ' + name)
    return files[0]


def check_population(dataset, profile_sha256):
    profile = load(profile_path(dataset, profile_sha256))
    expected = {wl + '/' + pt: (wl, float(weight), float(data['insts']), data)
                for wl, data in profile.items() for pt, weight in data['points'].items()}
    points = dataset['points']
    if not points or len(points) != len({p['id'] for p in points}) or set(expected) != {p['id'] for p in points}:
        raise ValueError('Dataset differs from frozen profile population')
    groups, suites, sums, lengths = {}, {}, {}, {}
    for p in points:
        wl, weight, instructions, meta = expected[p['id']]
        bm, suite = p['benchmark'], p['suite']
        # New profiles explicitly state benchmark/suite. Old profiles use their
        # conventional workload names; do not impose a SPEC suite on new data.
        expected_bm = meta.get('benchmark', wl.split('_')[0])
        if (p['workload'] != wl or bm != expected_bm or suite != meta.get('suite', suite)
                or not bm or not suite or groups.get(wl, bm) != bm or suites.get(bm, suite) != suite
                or p['weight'] != weight or p['instructions'] != instructions
                or not math.isfinite(instructions) or instructions <= 0
                or not math.isfinite(weight) or weight <= 0):
            raise ValueError('Dataset mapping, length or weight differs: ' + p['id'])
        groups[wl], suites[bm] = bm, suite
        sums[wl] = sums.get(wl, 0.) + weight
        lengths[wl] = instructions
    benchmark_mass = {}
    for wl, length in lengths.items():
        bm = groups[wl]
        benchmark_mass[bm] = benchmark_mass.get(bm, 0.) + length
    mass = {}
    for p in points:
        bm, wl = p['benchmark'], p['workload']
        mass[bm] = mass.get(bm, 0.) + p['weight'] / sums[wl] * lengths[wl] / benchmark_mass[bm]
    if any(not math.isclose(v, 1., abs_tol=1e-12) for v in mass.values()):
        raise ValueError('Profile normalization does not conserve benchmark mass')
    return True
