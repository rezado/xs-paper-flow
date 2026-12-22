"""Explicit, bounded HTTP literature adapters. Importing this module is offline."""

import json
from pathlib import Path
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from .library import metadata, clean, tokens

PROVIDERS = ('crossref', 'arxiv', 'patents')
MAX_RESPONSE = 2 * 1024 * 1024


def search_links(query):
    return dict(crossref='https://search.crossref.org/?' + urlencode({'q': query}),
                arxiv='https://arxiv.org/search/?' + urlencode({'query': query, 'searchtype': 'all'}),
                patents='https://patents.google.com/?' + urlencode({'q': query, 'sort': 'new'}))


def _crossref(query, limit):
    url = 'https://api.crossref.org/works?' + urlencode(
        {'query': query, 'rows': limit, 'sort': 'published', 'order': 'desc'})
    def parse(body):
        for item in json.loads(body)['message']['items']:
            yield dict(title=' '.join(item.get('title', [])), doi=item.get('DOI', ''),
                       url=item.get('URL', ''), abstract=clean(item.get('abstract', '')),
                       venue=' '.join(item.get('container-title', [])),
                       year=str(item.get('published', {}).get('date-parts', [['']])[0][0]))
    return url, parse


def _arxiv(query, limit):
    # Quoting prevents query text from becoming arXiv's boolean query syntax.
    terms = sorted(tokens(query))[:12]
    url = 'https://export.arxiv.org/api/query?' + urlencode(
        {'search_query': ' AND '.join('all:"' + term + '"' for term in terms), 'max_results': limit,
         'sortBy': 'submittedDate', 'sortOrder': 'descending'})
    def parse(body):
        ns = {'a': 'http://www.w3.org/2005/Atom'}
        tree = ET.fromstring(body)
        if tree.tag != '{http://www.w3.org/2005/Atom}feed':
            raise ValueError('Expected an arXiv Atom feed')
        for entry in tree.findall('a:entry', ns):
            if 'api/errors' in entry.findtext('a:id', '', ns):
                raise ValueError('arXiv returned an API error')
            yield dict(title=entry.findtext('a:title', '', ns), url=entry.findtext('a:id', '', ns),
                       abstract=entry.findtext('a:summary', '', ns), venue='arXiv',
                       year=entry.findtext('a:published', '', ns)[:4])
    return url, parse


def _patents(query, limit):
    # Public search frontend, best effort: its response format can change.
    inner = urlencode({'q': query, 'num': min(limit, 100), 'sort': 'new'})
    url = 'https://patents.google.com/xhr/query?' + urlencode({'url': inner, 'exp': ''})
    def parse(body):
        data = json.loads(body)
        clusters = data['results']['cluster']
        for cluster in clusters:
            for result in cluster.get('result', []):
                item = result['patent']
                number = item['publication_number']
                yield dict(kind='patent', title=clean(item.get('title', number)),
                           patent_number=number, abstract=clean(item.get('snippet', '')),
                           url='https://patents.google.com/patent/' + number + '/en',
                           publication_date=item.get('publication_date', ''), venue='Google Patents')
    return url, parse


def search_online(query, *, root, providers=None, limit=10, kind='all', timeout=5):
    selected = list(dict.fromkeys(providers if providers is not None else PROVIDERS))
    if not selected or any(p not in PROVIDERS for p in selected):
        raise ValueError('Unknown or empty online provider list')
    selected = [p for p in selected if (kind != 'paper' or p != 'patents') and (kind != 'patent' or p == 'patents')]
    entries, states = [], []
    deadline = time.monotonic() + min(15., timeout * len(selected))
    for provider in selected:
        url, parse = {'crossref': _crossref, 'arxiv': _arxiv, 'patents': _patents}[provider](query, limit)
        remaining = deadline - time.monotonic()
        state = dict(provider=provider, url=url, search_url=search_links(query)[provider])
        try:
            if remaining <= 0:
                raise TimeoutError('Online search budget exhausted')
            request = Request(url, headers={'User-Agent': 'xs-paper-flow/0.1', 'Accept': 'application/json, application/atom+xml'})
            with urlopen(request, timeout=min(timeout, remaining)) as response:
                # Enforce a total read deadline as well as the socket timeout.
                chunks, size = [], 0
                read = getattr(response, 'read1', response.read)
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Online response exceeded time budget')
                    chunk = read(min(65536, MAX_RESPONSE + 1 - size))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_RESPONSE:
                        raise ValueError('Online response exceeds size limit')
                    chunks.append(chunk)
            items = list(parse(b''.join(chunks)))[:limit]
            parsed = [metadata(item, Path(root) / provider, root, provider=provider) for item in items]
            entries.extend(parsed)
            state.update(status='ok', count=len(parsed))
        except (OSError, URLError, ValueError, TypeError, KeyError, IndexError, AttributeError, ET.ParseError) as exc:
            state.update(status='unavailable', count=0, reason=str(exc)[:500])
        states.append(state)
    successes = sum(s['status'] == 'ok' for s in states)
    status = 'ok' if successes == len(states) and states else 'partial' if successes else 'unavailable'
    return entries, dict(status=status, providers=states)
