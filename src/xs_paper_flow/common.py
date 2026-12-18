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
PERF = WORK / 'xs-perf'
DB_TOOLS = WORK / 'XiangShan-Dashboard-wt-diff-db/internal/data_import'
FAST_EVAL = WORK / 'warmup_fingerprint/src'
ARCHIVE = ROOT / Path(environment().get('XS_CHECKPOINT_ARCHIVE',
    '/nfs/home/share/checkpoints_profiles/spec06_gcc16_rva23_novec_260820')).expanduser()
_source_db_path = Path(environment().get(
    'XS_SOURCE_DB', Path.home() / '.tmp/xs-paper-flow/source-performance.sqlite')).expanduser()
SOURCE_DB = (_source_db_path if _source_db_path.is_absolute() else ROOT / _source_db_path).resolve()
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


def check_population(dataset, profile_sha256):
    profile_path = ARCHIVE / 'json/checkpoints_cov0.3.json'
    if sha256(profile_path) != profile_sha256:
        raise ValueError('Canonical cov0.3 profile identity mismatch')
    profile = load(profile_path)
    expected = {wl + '/' + pt: (wl, float(weight), float(data['insts']))
                for wl, data in profile.items() for pt, weight in data['points'].items()}
    points = dataset['points']
    if len(points) != 145 or len(expected) != 145 or len({p['id'] for p in points}) != 145:
        raise ValueError('Require exactly 145 unique canonical points')
    if set(expected) != {p['id'] for p in points}:
        raise ValueError('Dataset differs from canonical profile population')
    sums, lengths, benchmark_mass = {}, {}, {}
    for p in points:
        wl, weight, instructions = expected[p['id']]
        if (p['workload'] != wl or p['benchmark'] != wl.split('_')[0]
                or p['suite'] != ('int' if p['benchmark'] in INT_BENCHMARKS else 'fp')
                or p['weight'] != weight or p['instructions'] != instructions
                or not math.isfinite(instructions) or instructions <= 0
                or not math.isfinite(weight) or weight <= 0):
            raise ValueError('Dataset mapping, length or weight differs: ' + p['id'])
        sums[wl] = sums.get(wl, 0.) + weight
        lengths[wl] = instructions
    for wl, length in lengths.items():
        bm = wl.split('_')[0]
        benchmark_mass[bm] = benchmark_mass.get(bm, 0.) + length
    mass = {}
    for p in points:
        bm, wl = p['benchmark'], p['workload']
        mass[bm] = mass.get(bm, 0.) + p['weight'] / sums[wl] * lengths[wl] / benchmark_mass[bm]
    if len(lengths) != 55 or len(mass) != 29 or any(not math.isclose(v, 1., abs_tol=1e-12) for v in mass.values()):
        raise ValueError('Profile normalization does not conserve benchmark mass')
    return True
