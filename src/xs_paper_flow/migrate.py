"""Bounded summary import. Copy paper assets; reference all experiment evidence.

Discovery probes known metadata names in experiment roots, never walks raw run
folders. Unknown files are deliberately ignored. Imports are source snapshots,
not a new validation or a claim that historical jobs are still running.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile

from .store import encode, identity, now, shared_dir

PAPER_SUFFIXES = {'.pdf', '.md', '.markdown', '.txt', '.json', '.bib', '.csv'}
RESULTS = ('experiment_summary.json', 'mvp_summary.json', 'eval_ledger.json',
           'diagnosis.json', 'analysis.json', 'summary.json', 'measured145.json', 'audit145.json')
MAX_SUMMARY = 8 * 1024 * 1024
MAX_PAPER = 16 * 1024 * 1024
MAX_PAPER_TOTAL = 32 * 1024 * 1024


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(source, destination, scratch):
    """Only used for paper assets: stable source, immutable name, full SHA256."""
    source, destination = Path(source), Path(destination)
    before = source.stat()
    if before.st_size > MAX_PAPER:
        raise ValueError(f'Paper asset exceeds {MAX_PAPER} bytes: {source}')
    with tempfile.NamedTemporaryFile(dir=scratch) as tmp:
        with source.open('rb') as stream:
            shutil.copyfileobj(stream, tmp)
        tmp.flush()
        digest = sha256(tmp.name)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f'Paper changed during copy: {source}')
        shared_dir(destination.parent)
        if destination.exists():
            if sha256(destination) != digest:
                raise ValueError(f'Paper checksum mismatch: {destination}')
        else:
            try:
                with destination.open('xb') as target, open(tmp.name, 'rb') as stream:
                    shutil.copyfileobj(stream, target)
                    target.flush()
                    os.fsync(target.fileno())
                destination.chmod(0o660)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
        if sha256(destination) != digest:
            raise ValueError(f'Paper checksum mismatch: {destination}')
    return destination, digest, before.st_size, before.st_mtime_ns


def read_json(path):
    if path.stat().st_size > MAX_SUMMARY:
        raise ValueError(f'Summary exceeds {MAX_SUMMARY} bytes; provide a compact summary: {path}')
    def invalid(value):
        raise ValueError(f'Nonfinite JSON number: {value}')
    return json.loads(path.read_text(encoding='utf-8'), parse_constant=invalid)


def compact(value, depth=0):
    """Bound aggregate fields even if a legacy summary embeds point-level data."""
    if depth > 5:
        return None
    if isinstance(value, dict):
        return {str(k): compact(v, depth + 1) for k, v in list(value.items())[:64]
                if k not in ('points', 'runs', 'frames', 'population', 'contributions', 'tiers')}
    if isinstance(value, list):
        return [compact(v, depth + 1) for v in value[:16]]
    return value[:4000] if isinstance(value, str) else value


def metrics(data, context):
    keys = ('metrics', 'scope', 'identity', 'full_signoff', 'measured_points', 'population_points',
            'successful_points', 'failed_points', 'seed', 'warmup_instructions', 'roi_instructions',
            'gain', 'worst_gain', 'workload_gains', 'unit', 'cost', 'benchmark_ratios')
    result = {k: compact(data.get(k, context.get(k))) for k in keys if k in data or k in context}
    result.setdefault('scope', 'historical summary; see source for population, weights and measurement identity')
    # A result without a completion flag can still document a closed measurement.
    return result


def status(data):
    state = data.get('status')
    if state in ('completed', 'success', 'promising', 'rejected', 'blocked'):
        return 'completed' if state == 'success' else state
    if data.get('full_signoff') is True or data.get('completed') is True:
        return 'completed'
    return 'blocked'


def discover(root):
    """At most two nested experiment levels; no descent into variant/raw trees."""
    found = []
    def add(directory, depth=0):
        metadata = directory / 'experiment.json'
        summaries = [directory / n for n in RESULTS if (directory / n).is_file()]
        if metadata.is_file() or summaries or (directory == root and (root / 'findings.md').is_file()):
            found.append((directory, metadata if metadata.is_file() else None, summaries))
        if metadata.is_file() and depth < 2:
            for p in sorted(directory.iterdir()):
                if p.is_dir() and not p.is_symlink() and (p / 'experiment.json').is_file():
                    add(p, depth + 1)
    if root.is_file():
        if root.name == 'history.json':
            return []
        raise ValueError('Use a workspace directory or an explicit history.json manifest')
    add(root)
    experiments = root / 'experiments'
    names = set()
    if experiments.is_dir() and not experiments.is_symlink():
        for p in sorted(experiments.iterdir()):
            if p.is_dir() and not p.is_symlink():
                names.add(p.name)
                add(p)
    for category in ('reports', 'baselines'):
        directory = root / category
        if directory.is_dir() and not directory.is_symlink():
            for p in sorted(directory.iterdir()):
                if p.is_dir() and not p.is_symlink() and p.name not in names:
                    add(p)
    return found


def import_root(store, root):
    root = Path(root).expanduser().resolve()
    if not root.exists() or root == store.home or store.home.is_relative_to(root):
        raise ValueError(f'Invalid import source: {root}')
    lock = store.home / 'migration.lock'
    shared_dir(store.home)
    try:
        lock.mkdir(mode=0o770)
    except FileExistsError:
        raise ValueError(f'Migration already locked: {lock}; inspect owner.json')
    try:
        owner = lock / 'owner.json'
        owner.write_text(encode(dict(host=socket.gethostname(), pid=os.getpid(), root=str(root), since=now())))
        owner.chmod(0o660)
        return _import_root(store, root)
    finally:
        (lock / 'owner.json').unlink(missing_ok=True)
        lock.rmdir()


def _import_root(store, root):
    started, errors, assets = now(), [], []
    counts = dict(paper_assets=0, paper_bytes=0, summaries=0, papers=0, runs=0, iterations=0, changed=0)
    scratch = shared_dir(Path.home() / '.tmp' / 'xs-paper-flow-import')
    paper_root = root / 'papers'
    if paper_root.is_dir() and not paper_root.is_symlink():
        for parent, dirs, names in os.walk(paper_root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not (Path(parent) / d).is_symlink() and not d.startswith('.'))
            for name in sorted(names):
                source = Path(parent) / name
                if source.is_symlink() or source.suffix.lower() not in PAPER_SUFFIXES:
                    continue
                try:
                    size = source.stat().st_size
                    if counts['paper_bytes'] + size > MAX_PAPER_TOTAL:
                        raise ValueError('Paper library exceeds 32 MiB; select actual paper assets')
                    digest = sha256(source) if size <= MAX_PAPER else ''
                    target = store.home / 'papers' / (digest + source.suffix.lower())
                    destination, actual, size, _ = snapshot(source, target, scratch)
                    if actual != digest:
                        raise ValueError(f'Paper changed before publication: {source}')
                    assets.append(dict(source_path=str(source), local_path=str(destination), sha256=digest, bytes=size))
                    counts['paper_assets'] += 1
                    counts['paper_bytes'] += size
                except (OSError, ValueError) as e:
                    errors.append(dict(path=str(source), error=str(e)))
    groups = discover(root)
    curated = read_json(root) if root.is_file() else {}
    with store.connect() as conn:
        before = conn.execute('SELECT coalesce(max(seq),0) FROM events').fetchone()[0]
        paper_ids, run_ids, iteration_ids = set(), set(), set()
        def put(table, row):
            return store.put(table, row, conn=conn)
        def paper(item, source):
            ref = item.get('paper') or item.get('path') or item.get('local_path')
            filename = Path(ref).name if isinstance(ref, str) else ''
            existing = [dict(r) for r in conn.execute('SELECT * FROM papers')]
            old = next((r for r in existing if filename and filename in json.loads(r['metadata_json']).get('original_names', [])), None)
            pid = old['id'] if old else 'metadata-' + identity(item.get('paper_id') or item.get('id') or item['title'])[:24]
            old = old or next((r for r in existing if r['id'] == pid), None)
            metadata = json.loads(old['metadata_json']) if old else {}
            described = bool(metadata.get('summary_sources'))
            refs = metadata.setdefault('summary_sources', {})
            refs[str(source)] = {k: compact(item[k]) for k in ('paper_id', 'venue_year', 'authors', 'sources') if k in item}
            row = dict(id=pid, title=old['title'] if old and described else item['title'], metadata_json=metadata)
            if not described:
                row.update(subsystem=str(item.get('subsystem') or item.get('target_subsystem') or ''),
                           insight=str(item.get('core_insight') or item.get('core_mechanism') or ''))
            put('papers', row)
            paper_ids.add(pid)
            return pid
        for asset in assets:
            source = Path(asset['source_path'])
            if source.suffix.lower() != '.pdf':
                continue
            pid = 'paper-' + asset['sha256'][:24]
            old = conn.execute('SELECT * FROM papers WHERE id=?', (pid,)).fetchone()
            metadata = json.loads(old['metadata_json']) if old else {}
            metadata.update(sha256=asset['sha256'], bytes=asset['bytes'])
            metadata['original_names'] = sorted(set(metadata.get('original_names', []) + [source.name]))
            metadata['source_paths'] = sorted(set(metadata.get('source_paths', []) + [metadata.get('source_path', str(source)), str(source)]))
            put('papers', dict(id=pid, title=old['title'] if old else source.stem,
                              local_path=asset['local_path'], metadata_json=metadata))
            paper_ids.add(pid)
        for directory, meta, summaries in groups:
            try:
                data = read_json(meta) if meta else {}
                if not isinstance(data, dict):
                    raise ValueError('Experiment metadata must be an object')
                spec = directory / 'paper_spec.json'
                paper_data = {**data, **(read_json(spec) if spec.is_file() else {})}
                pid = paper(paper_data, spec if spec.is_file() else meta) if paper_data.get('title') else None
                rid = 'history-' + identity(str(directory))[:24]
                ancestors = [p for p, _, _ in groups if p != directory and p in directory.parents]
                parent = 'history-' + identity(str(max(ancestors, key=lambda p: len(p.parts))))[:24] if ancestors else None
                lessons = ''
                findings = directory / 'findings.md'
                if findings.is_file():
                    with findings.open() as stream:
                        lessons = stream.read(6000)
                put('runs', dict(id=rid, title=data.get('title') or directory.name, goal=data.get('goal', ''),
                    paper_id=pid, parent_id=parent, bottleneck=data.get('bottleneck', ''), hypothesis=data.get('hypothesis', ''),
                    status='blocked', lessons=lessons, worktree=data.get('worktree'), artifact_path=str(directory),
                    provenance_json=dict(source_root=str(root), source=str(meta) if meta else str(directory),
                        historical=True, note='只读历史摘要；未在本轮重跑验收，旧 running 不代表活进程')))
                run_ids.add(rid)
                for source in summaries:
                    try:
                        result = read_json(source)
                        if not isinstance(result, dict):
                            raise ValueError('Result summary must be an object')
                        entries = result.get('variants')
                        entries = entries if isinstance(entries, dict) else {result.get('variant', source.stem): result}
                        digest = sha256(source)
                        aliases, parents = {}, []
                        for variant, entry in entries.items():
                            if not isinstance(entry, dict):
                                continue
                            iid = 'history-' + identity(str(source), str(variant))[:24]
                            put('iterations', dict(id=iid, run_id=rid, variant=str(variant),
                                hypothesis=entry.get('hypothesis') or '历史结果摘要；假设未记载时不推断因果',
                                expected_observation=entry.get('expected_observation', ''), status=status(entry),
                                root_cause=str(entry.get('root_cause') or entry.get('diagnosis') or '')[:4000],
                                lessons=str(entry.get('lessons') or '')[:4000], artifact_path=str(source.parent),
                                log_path=str(source), metrics_json=metrics(entry, result),
                                evidence_json=dict(source=str(source), source_sha256=digest,
                                    original_run_id=entry.get('run_id'), original_parent=entry.get('parent_id'),
                                    historical=True, revalidated=False)))
                            iteration_ids.add(iid)
                            for alias in (str(variant), entry.get('run_id')):
                                if alias:
                                    aliases.setdefault(alias, set()).add(iid)
                            if entry.get('parent_id'):
                                parents.append((iid, entry['parent_id']))
                        for iid, alias in parents:
                            matches = aliases.get(alias, set())
                            if len(matches) == 1:
                                put('iterations', dict(id=iid, parent_id=next(iter(matches))))
                        counts['summaries'] += 1
                    except (ValueError, OSError) as e:
                        errors.append(dict(path=str(source), error=f'Structured parse failed: {e}'))
            except (ValueError, OSError) as e:
                errors.append(dict(path=str(meta or directory), error=f'Structured import failed: {e}'))
        # Explicitly reviewed report digests; no automatic prose-to-measurement guessing.
        for entry in curated.get('papers', []):
            put('papers', entry)
            paper_ids.add(entry['id'])
        for entry in curated.get('runs', []):
            row = dict(entry)
            iterations = row.pop('iterations', [])
            for field in ('metrics', 'provenance'):
                if field in row:
                    row[field + '_json'] = row.pop(field)
            put('runs', row)
            run_ids.add(row['id'])
            for item in iterations:
                item = dict(item, run_id=row['id'])
                for field in ('metrics', 'evidence'):
                    if field in item:
                        item[field + '_json'] = item.pop(field)
                put('iterations', item)
                iteration_ids.add(item['id'])
        counts.update(papers=len(paper_ids), runs=len(run_ids), iterations=len(iteration_ids),
                      changed=conn.execute('SELECT coalesce(max(seq),0) FROM events').fetchone()[0] - before)
        import_id = identity(str(root))
        conn.execute('INSERT INTO imports(id,root,started_at,finished_at,counts_json,errors_json) VALUES(?,?,?,?,?,?) '
                     'ON CONFLICT(id) DO UPDATE SET started_at=excluded.started_at,finished_at=excluded.finished_at,'
                     'counts_json=excluded.counts_json,errors_json=excluded.errors_json',
                     (import_id, str(root), started, now(), encode(counts), encode(errors)))
    report = dict(mode='summaries-and-paper-assets', root=str(root), counts=counts, paper_assets=assets, errors=errors)
    path = shared_dir(store.home / 'migration') / (identity(str(root))[:24] + '.json')
    path.write_text(encode(report) + '\n')
    path.chmod(0o660)
    return report


def verify(store, full=False):
    with store.connect(readonly=True) as conn:
        integrity = conn.execute('PRAGMA integrity_check').fetchone()[0]
        foreign_keys = [tuple(r) for r in conn.execute('PRAGMA foreign_key_check')]
        papers = [dict(r) for r in conn.execute('SELECT * FROM papers WHERE local_path IS NOT NULL')]
    assets = {r['local_path']: dict(local_path=r['local_path'], **json.loads(r['metadata_json'])) for r in papers}
    for path in (store.home / 'migration').glob('*.json'):
        for asset in read_json(path).get('paper_assets', []):
            assets[asset['local_path']] = asset
    errors = []
    for filename, asset in assets.items():
        path = Path(filename)
        if not path.is_file() or (asset.get('bytes') is not None and path.stat().st_size != asset['bytes']) or (full and asset.get('sha256') and sha256(path) != asset['sha256']):
            errors.append(dict(path=filename, error='Paper asset missing or checksum/size mismatch'))
    return dict(paper_assets=len(assets), papers=len(papers), full_sha256=full, integrity=integrity,
                foreign_key_errors=foreign_keys, errors=errors, passed=not errors and integrity == 'ok' and not foreign_keys)
