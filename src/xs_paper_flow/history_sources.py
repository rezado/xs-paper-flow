"""Serial, read-only projections of Dashboard history (also executable over SSH).

Never query counter_values/raw_counter_dumps. Production SQLite uses immutable
readers to avoid taking locks; a changing file invalidates the projection. JSON
exports supplement the small indexed SQL aggregates, never the counter arrays.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time


def stamp():
    return datetime.now(timezone.utc).isoformat()


def fingerprint(paths):
    return [[str(p), p.stat().st_size, p.stat().st_mtime_ns] for p in sorted(paths)]


def read_db(path, platform, production=False):
    """Only small metadata tables and aggregates indexed by each run_id."""
    before = fingerprint([path])
    uri = path.resolve().as_uri() + '?mode=ro' + ('&immutable=1' if production else '')
    with closing(sqlite3.connect(uri, uri=True)) as c:
        c.execute('PRAGMA busy_timeout=5000')
        c.row_factory = sqlite3.Row
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = dict(path=str(path), snapshot_at=stamp(), commits=[], runs=[], slice_sets=[],
                      features=[], code_changes=[], run_transitions=[])
        for name in ('commits', 'slice_sets', 'features', 'code_changes', 'run_transitions'):
            if name in tables:
                result[name] = [dict(r) for r in c.execute('SELECT * FROM ' + name)]
        for row in c.execute('SELECT * FROM runs ORDER BY run_id'):
            run = dict(row)
            run.setdefault('platform', platform)
            run['aggregates'] = [dict(a) for a in c.execute(
                "SELECT * FROM aggregate_results WHERE run_id=? AND metric_id IN "
                "('score','score_per_ghz','equivalent_ipc','weighted_cpi')", (run['run_id'],))]
            result['runs'].append(run)
            if production:
                time.sleep(0.005)
        result['schema'] = {r['name']: r['sql'] for r in c.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table'") if r['name'] in
            ('commits', 'runs', 'aggregate_results', 'slice_sets', 'slices', 'slice_results')}
    if before != fingerprint([path]):
        raise RuntimeError(f'Source changed during read-only projection: {path}; rebuild later')
    result['fingerprint'] = before
    return result


def git_metadata(repo):
    # One low-priority read of metadata and changed paths, including merge diffs
    # against the first parent. No checkout, fetch, index, or Git configuration writes.
    raw = subprocess.run(['git', '--no-optional-locks', '-c', f'safe.directory={repo}',
                          '-C', str(repo), 'log', '--all', '--since=2026-01-01',
                          '--diff-merges=first-parent', '--name-only',
                          '--format=%x1e%H%x1f%P%x1f%cI%x1f%s'],
                         check=True, capture_output=True, text=True).stdout
    commits = {}
    for block in raw.split('\x1e')[1:]:
        header, _, rest = block.partition('\n')
        sha, parents, date, title = header.split('\x1f', 3)
        commits[sha] = dict(commit_sha=sha, parents_json=json.dumps(parents.split()),
                            commit_time=date, subject=title,
                            paths=sorted(set(rest.strip().splitlines())))
    return commits


def production(root, previous=None):
    paths = [root / n for n in ('performance.sqlite', 'gem5.sqlite')]
    for name in ('mainline-history', 'gem5-history', 'gem5-weekly'):
        paths.extend((root / name).glob('*.json'))
    identity = fingerprint(paths)
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    if previous == digest:
        return dict(unchanged=True, fingerprint=digest)
    payload = dict(snapshot_at=stamp(), fingerprint=digest, inventory=[], databases=[],
                   exports=[], git=git_metadata(root / 'XiangShan.git'))
    for name in ('performance.sqlite', 'gem5.sqlite'):
        payload['databases'].append(read_db(root / name, 'RTL' if name.startswith('performance') else 'GEM5', True))
    known = {r['run_id'] for d in payload['databases'] for r in d['runs']}
    for name in ('mainline-history', 'gem5-history', 'gem5-weekly'):
        directory = root / name
        files = list(directory.glob('*.json'))
        manifest_path = directory / 'manifest.json'
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        summary_path = directory / 'update-summary.json'
        update_summary = json.loads(summary_path.read_text()) if summary_path.exists() else None
        payload['inventory'].append(dict(path=str(directory), files=fingerprint(files),
                                        manifest=manifest, update_summary=update_summary))
        # The all-measurements mainline is covered by SQL. These two GEM5
        # exports contain older weekly score histories absent from gem5.sqlite.
        for dataset in manifest.get('datasets', []):
            if dataset['profile'] not in ('gem5-weekly-history:kmhv3', 'gem5-weekly-history:idealkmhv3'):
                continue
            path = directory / (dataset['id'] + '.json')
            data = json.loads(path.read_text())
            runs = []
            for r in data['runs']:
                if r['run_id'] in known:
                    continue
                runs.append({k: v for k, v in r.items() if k not in ('counters', 'results')})
                known.add(r['run_id'])
            payload['exports'].append(dict(path=str(path), dataset=dataset, runs=runs,
                                            commits=manifest.get('commits', [])))
            del data
            time.sleep(0.1)
    # Also reject exports/DB files changing while the serial collection ran.
    if identity != fingerprint(paths):
        raise RuntimeError('Production sources changed while collecting; use the next completed export')
    return payload


def archives(root):
    result = []
    for relative, platform in (('nightly/gem5/xs-dev', 'GEM5'),
                               ('weekly/gem5/xs-dev', 'GEM5'),
                               ('weekly/xs/kunminghu-v3', 'RTL')):
        path = root / relative
        metadata = json.loads((path / 'metadata.json').read_text())
        commits = {m['hash']: m for m in metadata.values()}
        files = sorted(path.rglob('*.json'))
        streams = {}
        for listing in path.rglob('list.json'):
            data = json.loads(listing.read_text())
            breaks = sorted({metadata[rid]['date'] for rid, note in data.get('notes', {}).items()
                             if 'switched' in note.lower() and rid in metadata})
            by_hash = {}
            for ordinal, rid in reversed(list(enumerate(data['runs']))):
                if rid in metadata:
                    m = metadata[rid]
                    by_hash[m['hash']] = dict(actions_run_id=rid, ordinal=ordinal,
                        note=data.get('notes', {}).get(rid, ''),
                        era=sum(m['date'] >= boundary for boundary in breaks))
            streams[str(listing.parent.relative_to(path))] = dict(
                listed_runs=len(data['runs']), notes=data.get('notes', {}),
                boundaries=breaks, by_hash=by_hash)
        records = []
        for f in files:
            if f.name in ('metadata.json', 'subset.json', 'list.json'):
                continue
            parts = f.relative_to(path).parts
            meta = commits.get(f.stem)
            group = '/'.join(parts[:-1])
            records.append(dict(path=str(f), group='/'.join(parts[:-1]), commit=f.stem,
                                metadata=meta, scores=json.loads(f.read_text()),
                                stream=streams.get(group, {}).get('by_hash', {}).get(f.stem, {})))
        result.append(dict(path=str(path), platform=platform, snapshot_at=stamp(),
                           fingerprint=fingerprint(files), metadata_entries=len(metadata),
                           metadata_commits=len(commits), records=records,
                           streams={k: {n: v for n, v in stream.items() if n != 'by_hash'} for k, stream in streams.items()}))
    return result


def collect(config, cache_dir, refresh=False, offline=False):
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / 'production_projection.json'
    old = json.loads(cache.read_text()) if cache.exists() and not refresh else None
    args = [str(config['production_root']), old['fingerprint'] if old else '']
    host = config.get('production_host')
    if offline:
        prod = json.loads(cache.read_text())
    elif host:
        import shlex
        command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', host,
                   shlex.join(['nice', '-n', '19', 'ionice', '-c', '3', 'python3', '-', *args])]
        output = subprocess.run(command, input=Path(__file__).read_text(), text=True,
                                capture_output=True)
        if output.returncode:
            raise RuntimeError('Read-only production projection failed: ' + output.stderr.strip())
        prod = json.loads(output.stdout)
    else:
        prod = production(Path(args[0]), args[1])
    if prod.get('unchanged'):
        prod = old
    elif not offline:
        cache.write_text(json.dumps(prod, ensure_ascii=False, separators=(',', ':')) + '\n')
    return dict(production=prod, production_host=host, archives=archives(Path(config['dashboard_data'])),
                paper=read_db(Path(config['paper_db']), 'GEM5'),
                gem5_git=git_metadata(Path(config['gem5_repo'])),
                experiment_summary=json.loads(Path(config['experiment_summary']).read_text())
                    if config.get('experiment_summary') else None)


if __name__ == '__main__':
    print(json.dumps(production(Path(sys.argv[1]), sys.argv[2] or None),
                     ensure_ascii=False, separators=(',', ':'), allow_nan=False))
