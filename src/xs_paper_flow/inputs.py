"""Offline input classification and portable source provenance. Never fetch inputs."""

import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from .common import sha256

KINDS = ('auto', 'paper', 'idea', 'issue', 'pr')
FILE_SUFFIXES = {'.pdf', '.md', '.txt', '.patch', '.diff', '.json'}
TASKS = {
    'paper': '读原文→抽取机制、预期信号与硬件开销→实现与验证净收益。区分原文、适配和新假设。',
    'idea': '提炼核心假设与可证伪判据→先测机制触发与收益上界→有依据地迭代或止损；保留负结果。',
    'issue': '定位故障现象、复现条件与受影响子系统→根因分析→实现修复并补齐回归与护栏验证。',
    'pr': '读取 PR diff / patch / 分支范围→冻结 base 基线→验证功能、性能、回归与代价→给出合入或改进建议。',
}


def local_path(value, base):
    if not isinstance(value, str) or not value or '\n' in value or '\x00' in value:
        return None
    if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', value):
        return None
    path = Path(value).expanduser()
    try:
        path = (base / path).resolve()
        if path.is_file() or (Path(value).suffix.lower() in FILE_SUFFIXES and len(value) < 4096):
            return path
    except (OSError, ValueError):
        pass
    return None


def normalize(request, root):
    """Paths in a request file use its directory; stored paths use the flow root."""
    result = dict(request)
    base = Path(result.pop('_input_base', root))
    bases = result.pop('_input_bases', {})
    input_key = 'input' if 'input' in result else 'paper'
    value = result.get('input', result.get('paper', ''))
    if not isinstance(value, str) or not value.strip():
        raise ValueError('Provide --input / --paper or request.json input / paper')
    value = value.strip()
    kind = result.get('kind', result.get('input_kind', 'auto'))
    if kind not in KINDS:
        raise ValueError('kind must be auto, paper, idea, issue or pr')
    path = local_path(value, Path(bases.get(input_key, base)))
    source = urlsplit(value) if re.match(r'^https?://', value, re.I) else None
    text, payload = value, {}
    if path and path.is_file() and path.suffix.lower() in {'.md', '.txt', '.json'}:
        with path.open(errors='replace') as stream:
            text = stream.read(65536)
        if path.suffix.lower() == '.json':
            try:
                payload = json.loads(text)
                if not isinstance(payload, dict):
                    payload = {}
            except ValueError:
                pass
    if kind == 'auto':
        urlpath = source.path.lower() if source else value.lower()
        if (re.search(r'(?:^|/)(?:pull|pulls|merge_requests)/\d+', urlpath)
                or re.fullmatch(r'[\w.-]+/[\w.-]+#\d+', value)
                or path and path.suffix.lower() in {'.patch', '.diff'}
                or re.fullmatch(r'[^\s:]+\.\.{1,2}[^\s:]+', value)
                or payload.get('pull_request') is not None or payload.get('object_kind') == 'merge_request'):
            kind = 'pr'
        elif (re.search(r'(?:^|/)issues/\d+', urlpath)
              or path and path.suffix.lower() in {'.md', '.txt', '.json'} and ('issue' in path.stem.lower() or 'bug' in path.stem.lower())
              or payload.get('object_kind') == 'issue'
              or 'title' in payload and ('body' in payload or 'description' in payload) and ('number' in payload or 'iid' in payload)
              or re.match(r'\s*(?:issue|bug|fix|regression|error|crash)\b|\s*(?:故障|问题|修复|复现)', text, re.I)
              or re.search(r'(?:steps to reproduce|expected behavior|actual behavior|复现步骤|实际行为)', text, re.I)):
            kind = 'issue'
        elif (path and path.suffix.lower() == '.pdf'
              or source
              or re.search(r'\b(?:abstract|arxiv|doi)\b|论文|摘要', text, re.I)):
            kind = 'paper'
        else:
            kind = 'idea'
    ref = os.path.relpath(path, root) if path else value
    provenance = dict(kind=kind, type='file' if path else 'url' if source else 'text', ref=ref)
    if path and path.is_file():
        provenance['sha256'] = sha256(path)
    for key in ('repo', 'base_ref', 'head_ref', 'patch'):
        item = result.get(key)
        if item is not None:
            if not isinstance(item, str) or not item.strip() or '\x00' in item:
                raise ValueError('Invalid source context: ' + key)
            item_base = Path(bases.get(key, base))
            candidate = local_path(item, item_base) if key in ('repo', 'patch') else None
            # Repositories are directories, which local_path deliberately excludes.
            if key == 'repo' and not re.match(r'^[\w+.-]+://|^git@', item):
                proposed = (item_base / Path(item).expanduser()).resolve()
                if proposed.is_dir() or Path(item).is_absolute() or item.startswith(('./', '../', '~')):
                    candidate = proposed
            item = os.path.relpath(candidate, root) if candidate else item
            result[key] = provenance[key] = item
            if key == 'patch' and candidate and candidate.is_file():
                provenance['patch_sha256'] = sha256(candidate)
    result.update(input=ref, paper=ref, kind=kind, input_kind=kind, source_ref=provenance)
    if result.get('library') is not None:
        from .library import configured_paths
        result['library'] = [os.path.relpath(p, root) for p in configured_paths(
            result['library'], root=Path(bases.get('library', base)), env={})]
    if not result.get('title'):
        result['title'] = ((unquote(Path(source.path).stem) or source.netloc).replace('_', ' ').replace('-', ' ')
                           if source else path.stem.replace('_', ' ').replace('-', ' ') if path else value.splitlines()[0][:64])
    return result


def task_context(config):
    kind = config.get('input_kind', 'paper')
    context = '\n'.join(f'{key}: {value}' for key, value in config.get('source_ref', {}).items())
    return f"来源类型：{kind}\n{TASKS[kind]}\n\n来源上下文：\n{context}"
