"""Read-only literature indexing and lexical retrieval, independent of runners."""

import csv
import html
from html.parser import HTMLParser
from io import StringIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from . import common

SUFFIXES = {'.pdf', '.md', '.txt', '.json', '.jsonl', '.csv', '.bib', '.bibtex', '.html', '.htm'}
MAX_TEXT = 131072
MAX_FILES = 2000
PATENT = re.compile(r'(?<![a-z0-9])(?:US|EP|WO|CN|JP|KR|GB|DE)[ -]?\d{5,14}(?:[ -]?[ABCY]\d?)?(?![a-z0-9])', re.I)
STOP = set('a an the of for to in on and or with by from as is are be this that we use using try auto idea paper'.split())
# The useful bilingual topic vocabulary from the old library, without its scheduler.
TOPICS = {
    'prefetch': r'prefetch|预取',
    'mdp': r'memory dependen|store[ -]sets?|load[ -]store|\bmdp\b|访存依赖|存储依赖',
    'branch': r'branch|\bbtb\b|\btage\b|分支',
    'tlb': r'tlb|page walk|地址翻译',
    'cache': r'cach|replacement|缓存|替换',
    'backend': r'issue queue|out.of.order|register|wakeup|scheduler|乱序|寄存器|发射',
    'frontend': r'instruction fetch|front.end|取指|前端',
    'memory': r'memory|dram|内存|访存',
}


def _strings(value):
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int)) and str(v).strip()]
    return []


def tokens(text):
    text = str(text).casefold()
    result = {w for w in re.findall(r'[a-z0-9]+', text) if len(w) > 1 and w not in STOP}
    for phrase in re.findall(r'[\u4e00-\u9fff]+', text):
        result.update(phrase[i:i + 2] for i in range(len(phrase) - 1))
    result.update(name for name, pattern in TOPICS.items() if re.search(pattern, text))
    return result


def relative(path, root):
    return os.path.relpath(Path(path).resolve(), root)


def configured_paths(library=None, *, root=None, env=None):
    """Explicit roots replace defaults; relative roots belong to the flow root."""
    root = Path(root or common.ROOT)
    env = common.environment() if env is None else env
    value = library
    if value is None:
        value = env.get('XS_PAPER_LIBRARY', env.get('XS_PAPERS_DIR'))
    if value is None:
        value = ['papers'] if (root / 'papers').is_dir() else []
    if isinstance(value, (str, Path)):
        value = str(value).split(os.pathsep)
    if not isinstance(value, (list, tuple)) or any(not isinstance(p, (str, Path)) for p in value):
        raise ValueError('library / XS_PAPER_LIBRARY must be paths or a path list')
    return list(dict.fromkeys((root / Path(os.path.expandvars(str(p))).expanduser()).resolve()
                             for p in value if str(p).strip()))


def validate_options(config):
    if 'search_related' in config and not isinstance(config['search_related'], bool):
        raise ValueError('search_related must be true or false')
    if 'library' in config:
        configured_paths(config['library'], env={})


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.meta, self.title = [], {}, []
        self.hidden = 0
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style'):
            self.hidden += 1
        if tag == 'title':
            self.in_title = True
        if tag == 'meta':
            self.meta[(attrs.get('name') or attrs.get('property') or '').lower()] = attrs.get('content', '')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
        if tag == 'title':
            self.in_title = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            if self.in_title:
                self.title.append(data)


def clean(text):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', str(text))).split())


def _bib(text):
    for entry in re.split(r'(?m)^\s*@', text)[1:]:
        if re.match(r'(?i)(comment|preamble|string)\b', entry):
            continue
        fields = {}
        for field in re.finditer(r'(?i)(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|"(?:[^"\\]|\\.)*"|\d+)', entry):
            fields[field[1].lower()] = re.sub(r'[{}]', '', field[2].strip('"'))
        yield fields


def _markdown(text):
    """Accept both the old eight-column survey and ordinary title/link tables."""
    headings = dict(re.findall(r'^#### \d+\. (.+?) — [*]?(.+?)[*]?$', text, re.M))
    for line in text.splitlines():
        if not line.lstrip().startswith('|'):
            continue
        cols = [c.strip(' *') for c in line.strip().strip('|').split('|')]
        links = re.findall(r'\[([^\]]+)\]\(([^)\s]+)\)', line)
        if not links or len(cols) < 2:
            continue
        name = clean(re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', cols[0]))
        if re.fullmatch(r'(?i)paper|patent|title|论文|标题|专利', name):
            continue
        yield dict(title=headings.get(name, name), name=name, urls=[u for _, u in links],
                   abstract='; '.join(cols[1:-1]), venue=cols[1],
                   _text=line)
    for label, target in re.findall(r'^\s*[-*]\s+\[([^\]]+)\]\(([^)\s]+)\)', text, re.M):
        yield dict(title=label, url=target)


def _records(path, errors, deadline):
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        executable = shutil.which('pdftotext')
        if executable is None:
            errors.append(dict(path=str(path), reason='pdftotext unavailable; filename metadata only'))
            yield {}
            return
        try:
            result = subprocess.run([executable, '-f', '1', '-l', '2', '-layout', str(path), '-'],
                                    capture_output=True, text=True, errors='replace',
                                    timeout=max(.05, min(3., deadline - time.monotonic())))
            if result.returncode or not result.stdout.strip():
                raise ValueError('PDF has no extractable text; filename metadata only')
            text = result.stdout[:MAX_TEXT]
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            errors.append(dict(path=str(path), reason=str(exc)[:300]))
            yield {}
            return
    else:
        with path.open(encoding='utf-8-sig', errors='replace') as stream:
            text = stream.read(MAX_TEXT + 1)
        if len(text) > MAX_TEXT:
            errors.append(dict(path=str(path), reason='Text truncated at size limit'))
            text = text[:MAX_TEXT]
    if suffix in ('.json', '.jsonl'):
        if suffix == '.jsonl':
            for number, line in enumerate(text.splitlines(), 1):
                if line.strip():
                    try:
                        yield json.loads(line)
                    except ValueError as exc:
                        errors.append(dict(path=str(path), record=number, reason=str(exc)))
            return
        data = json.loads(text)
        if isinstance(data, dict):
            collections = [(k, data[k]) for k in ('papers', 'patents', 'entries', 'results') if isinstance(data.get(k), list)]
            if collections:
                for name, collection in collections:
                    for item in collection:
                        if name == 'patents':
                            item = dict(item, kind='patent') if isinstance(item, dict) else dict(title=item, kind='patent')
                        yield item
                return
            # Receipts and unrelated JSON are not literature entries.
            if not any(k in data for k in ('title', 'name', 'patent', 'patent_number', 'publication_number')):
                return
            data = [data]
        if not isinstance(data, list):
            raise ValueError('Expected a literature object or list')
        yield from data
    elif suffix == '.csv':
        yield from csv.DictReader(StringIO(text))
    elif suffix in ('.bib', '.bibtex'):
        yield from _bib(text)
    elif suffix in ('.html', '.htm'):
        doc = _HTML()
        doc.feed(text)
        body = clean(' '.join(doc.parts))
        yield dict(title=doc.meta.get('dc.title') or doc.meta.get('citation_title') or clean(' '.join(doc.title)),
                   abstract=doc.meta.get('description', body[:3000]), _text=body)
    else:
        if suffix == '.md':
            rows = list(_markdown(text))
            if rows:
                yield from rows
                return
        lines = [s.strip() for s in text.splitlines() if s.strip()]
        heading = re.search(r'(?m)^#\s+(.+)', text)
        if lines and re.match(r'^20\d\d IEEE', lines[0]):
            lines.pop(0)
        title = heading[1] if heading else lines[0] if lines else ''
        if suffix == '.pdf' and len(lines) > 1 and (title.endswith(' and') or re.match(r'via |for |on |in |Prediction |Dependence |using ', lines[1], re.I)):
            title += ' ' + lines[1]
        yield dict(title=title, abstract=clean(text)[:3000], _text=text)


def _url(value):
    return isinstance(value, str) and value.startswith(('https://', 'http://'))


def metadata(raw, path, root, provider=None):
    if isinstance(raw, str):
        raw = dict(title=raw)
    if not isinstance(raw, dict):
        raise ValueError('Literature entry must be an object or title')
    title = clean(raw.get('title') or raw.get('name') or path.stem.replace('_', ' '))[:500]
    urls = _strings(raw.get('urls'))
    locations = []
    for key in ('path', 'file', 'pdf', 'paper', 'url', 'source', 'official_source'):
        for value in _strings(raw.get(key)):
            (urls if _url(value) else locations).append(value)
    doi = str(raw.get('doi') or raw.get('DOI') or '').removeprefix('https://doi.org/')
    if doi.startswith('10.'):
        urls.append('https://doi.org/' + doi)
    urls = [u for u in dict.fromkeys(urls) if _url(u)]
    # Markdown links can point to PDFs relative to their index.
    for value in _strings(raw.get('urls')):
        if not _url(value) and not re.match(r'^\w+:', value):
            locations.append(value)
    paths = [relative(path.parent / Path(value).expanduser(), root) for value in locations
             if '\n' not in value and '\x00' not in value]
    if not provider:
        paths.append(relative(path, root))
    text = ' '.join(_strings(raw.get('_text')) + _strings(raw.get('abstract')) +
                    _strings(raw.get('summary')) + _strings(raw.get('claim')) +
                    _strings(raw.get('observations')) + _strings(raw.get('findings')))
    patent = next(iter(_strings(raw.get('patent_number') or raw.get('publication_number') or raw.get('patent'))), '')
    match = PATENT.search(' '.join([patent, title, path.name, *urls]))
    patent = re.sub(r'[ -]', '', match[0]).upper() if match else patent
    kind = 'patent' if (patent or str(raw.get('kind', raw.get('type', ''))).lower() in ('patent', '专利')
                        or any(p.casefold() in ('patents', 'patent', '专利') for p in path.parts)) else 'paper'
    abstract = clean(raw.get('abstract') or raw.get('summary') or raw.get('claim') or text)[:3000]
    venue = clean(raw.get('venue') or raw.get('booktitle') or raw.get('container-title') or raw.get('journal') or '')[:250]
    year = re.search(r'\b(?:19|20)\d{2}\b', str(raw.get('year') or raw.get('publication_date') or venue))
    keywords = _strings(raw.get('keywords')) + _strings(raw.get('topics')) + _strings(raw.get('target'))
    source = provider or relative(path, root)
    return dict(kind=kind, title=title, path=paths[0] if paths else '', paths=list(dict.fromkeys(paths)),
                url=urls[0] if urls else '', urls=urls, patent_number=patent,
                abstract=abstract, venue=venue, year=year[0] if year else '',
                keywords=keywords or sorted(tokens(title))[:16], source=source, sources=[source],
                _text=(text + ' ' + str(raw.get('name', '')) + ' ' + path.stem + ' ' + path.parent.name)[:MAX_TEXT],
                _quality=2 if raw.get('title') or raw.get('name') else 0)


def _keys(entry):
    keys = {'title:' + entry['kind'] + ':' + re.sub(r'[^\w]', '', entry['title'].casefold())}
    if entry['patent_number']:
        number = re.match(r'[A-Z]+\d+', entry['patent_number'])
        keys.add('patent:' + (number[0] if number else entry['patent_number']))
    for url in entry['urls']:
        url = re.sub(r'[?#].*', '', url).rstrip('/').casefold()
        if 'doi.org/' in url or 'arxiv.org/' in url or '/patent/' in url:
            keys.add('url:' + re.sub(r'(arxiv.org)/(?:pdf|abs)/(.+?)(?:v\d+)?(?:\.pdf)?$', r'\1/abs/\2', url))
    return keys


def merge(entries):
    groups, seen = [], {}
    for entry in entries:
        keys = _keys(entry)
        matches = {seen[k] for k in keys if k in seen}
        index = min(matches) if matches else len(groups)
        if not matches:
            groups.append(dict(entry))
        else:
            old = groups[index]
            for other in [groups[i] for i in matches if i != index] + [entry]:
                for key in ('paths', 'urls', 'sources', 'keywords'):
                    old[key] = list(dict.fromkeys(old[key] + other[key]))
                old['_text'] = (old['_text'] + ' ' + other['_text'])[:MAX_TEXT]
                if (other.get('_quality', 0), len(other['title'])) > (old.get('_quality', 0), len(old['title'])):
                    old['title'], old['_quality'] = other['title'], other.get('_quality', 0)
                for key in ('abstract', 'venue', 'year', 'patent_number'):
                    if len(other[key]) > len(old[key]):
                        old[key] = other[key]
            for key, value in list(seen.items()):
                if value in matches:
                    seen[key] = index
            for other_index in matches - {index}:
                groups[other_index] = None
        for key in keys:
            seen[key] = index
    result = []
    for entry in filter(None, groups):
        entry['path'] = next((p for p in entry['paths'] if Path(p).suffix.lower() == '.pdf'),
                             entry['paths'][0] if entry['paths'] else '')
        entry['url'] = entry['urls'][0] if entry['urls'] else ''
        entry['id'] = common.digest(sorted(_keys(entry)))[:16]
        result.append(entry)
    return result


def index_library(paths, *, root=None, budget=15):
    root = Path(root or common.ROOT)
    deadline = time.monotonic() + budget
    entries, errors, files = [], [], set()
    exhausted = False
    for source in paths:
        source = Path(source)
        if not source.exists():
            errors.append(dict(path=str(source), reason='Library path does not exist'))
            continue
        if source.is_file():
            candidates = iter([source])
        else:
            def walk():
                for directory, names, filenames in os.walk(source, onerror=lambda e: errors.append(dict(path=e.filename, reason=str(e)))):
                    names[:] = sorted(n for n in names if not n.startswith('.') and n != '__pycache__')
                    for name in sorted(filenames):
                        yield Path(directory) / name
            candidates = walk()
        for path in candidates:
            if time.monotonic() >= deadline or len(files) >= MAX_FILES:
                exhausted = True
                break
            if path.suffix.lower() not in SUFFIXES or path.resolve() in files:
                continue
            files.add(path.resolve())
            try:
                for number, raw in enumerate(_records(path, errors, deadline), 1):
                    try:
                        entries.append(metadata(raw, path, root))
                    except (ValueError, TypeError, OSError) as exc:
                        errors.append(dict(path=str(path), record=number, reason=str(exc)))
            except (OSError, ValueError, csv.Error) as exc:
                errors.append(dict(path=str(path), reason=str(exc)))
        if exhausted:
            errors.append(dict(path=str(source), reason='Index time/file budget reached; partial results'))
            break
    for error in errors:
        if error.get('path'):
            error['path'] = relative(error['path'], root)
    return merge(entries), errors, len(files)


def rank(entries, query, *, limit=10, kind='all'):
    terms = tokens(query)
    results = []
    for entry in entries:
        if kind != 'all' and entry['kind'] != kind:
            continue
        fields = [(6, entry['title'] + ' ' + entry['patent_number']), (4, ' '.join(entry['keywords'])),
                  (2, entry['abstract']), (1, entry.get('_text', ''))]
        score, hits = 0, set()
        for weight, text in fields:
            matched = terms & tokens(text)
            score += weight * len(matched)
            hits.update(matched)
        if score:
            results.append(dict({k: v for k, v in entry.items() if not k.startswith('_')},
                                score=score, matched_keywords=sorted(hits)))
    return sorted(results, key=lambda e: (-e['score'], e['kind'], e['title']))[:limit]


def search(query, library=None, *, root=None, limit=10, kind='all', online=False, providers=None, timeout=5):
    from .literature_online import search_online, search_links
    root = Path(root or common.ROOT)
    if not isinstance(query, str) or not query.strip():
        raise ValueError('A non-empty literature query is required')
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100 or kind not in ('all', 'paper', 'patent'):
        raise ValueError('limit must be 1..100; kind must be all, paper or patent')
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not .1 <= timeout <= 15:
        raise ValueError('timeout must be finite and in 0.1..15 seconds')
    paths = configured_paths(library, root=root)
    entries, errors, scanned = index_library(paths, root=root)
    online_state = dict(status='disabled', providers=[])
    if online:
        remote, online_state = search_online(query, root=root, providers=providers, limit=limit, kind=kind, timeout=timeout)
        entries = merge(entries + remote)
    status = 'partial' if errors or online_state['status'] in ('partial', 'unavailable') else 'ok' if paths or online else 'no_library'
    return dict(schema_version=1, query=query, status=status, library=[relative(p, root) for p in paths],
                scanned_files=scanned, indexed_entries=len(entries), results=rank(entries, query, limit=limit, kind=kind),
                errors=errors, online=online_state, search_links=search_links(query), agent_auto_accept=False)


def query_for(config, root):
    values = [str(config.get(k) or '') for k in ('title', 'input', 'goal', 'subsystem') if config.get(k) != 'auto']
    source = config.get('source_ref', {})
    if source.get('type') == 'file':
        path = Path(root) / source['ref']
        if path.suffix.lower() in ('.md', '.txt', '.json') and path.is_file():
            with path.open(errors='replace') as stream:
                values.append(stream.read(8192))
    return ' '.join(values)[:12000]


def attach(config, folder, root):
    """Add a sidecar reference without expanding the existing spec contract."""
    if not (config.get('input_kind') == 'idea' or config.get('search_related') or config.get('library') is not None):
        return
    result = search(query_for(config, root), config.get('library'), root=root)
    path = Path(folder) / 'related_literature.json'
    common.save(path, result)
    config['related_literature'] = relative(path, root)
    config['source_ref'] = dict(config.get('source_ref', {}), related_literature=relative(path, root))


def handoff(config, root):
    import shlex
    from importlib.resources import files
    source = config.get('source_ref', {})
    if not (config.get('related_literature') or config.get('input_kind') == 'idea' or not source.get('sha256')):
        return ''
    path = config.get('related_literature')
    result = common.load(Path(root) / path) if path else dict(results=[], status='not_requested')
    hits = [{k: entry[k] for k in ('kind', 'title', 'path', 'url', 'score', 'matched_keywords', 'source', 'abstract')}
            for entry in result['results']]
    for hit in hits:
        hit['abstract'] = hit['abstract'][:700]
    data = json.dumps(hits, ensure_ascii=False, indent=2).replace('`', '\\u0060')
    query = ' '.join(sorted(tokens(query_for(config, root))))[:500] or config['title']
    output = str(Path(config['experiment_dir']) / 'related_literature.online.json')
    template = files('xs_paper_flow').joinpath('literature_handoff.md').read_text(encoding='utf-8')
    return template.format(status=result['status'], hits=data,
                           query=shlex.quote(query), output=shlex.quote(output))
