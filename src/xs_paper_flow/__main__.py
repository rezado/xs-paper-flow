"""One command surface; no agent, scheduler, or simulation orchestration layer."""
import argparse
import json
from pathlib import Path
import re
import shlex
import signal
import sqlite3
import sys
import uuid

from .store import STATUSES, TABLES, Store, encode, shared_dir


UPDATE_FIELDS = """可更新字段（JSON 对象整体替换，先解码 show 返回的 *_json 并合并）
  papers: title, local_path, insight, subsystem, survey_status, metadata
  runs: paper_id, parent_id, title, goal, bottleneck, hypothesis, status,
        root_cause, lessons, worktree, artifact_path, log_path, metrics, provenance
  iterations: parent_id, variant, hypothesis, expected_observation, bottleneck,
              status, root_cause, lessons, worktree, artifact_path, log_path,
              metrics, evidence
runs 使用 provenance，iterations 使用 evidence。"""


def payload(text):
    if not text:
        return {}
    value = json.loads(Path(text[1:]).expanduser().read_text() if text.startswith('@') else text)
    if not isinstance(value, dict):
        raise ValueError('--data must be a JSON object')
    # Natural field names also work in --data.
    for field in ('metrics', 'evidence', 'metadata', 'provenance'):
        if field in value:
            value[field + '_json'] = value.pop(field)
    return value


def parser():
    p = argparse.ArgumentParser(description='共享论文、探索账本与实时看板；默认 /nfs/home/share/xs-paper-flow')
    p.add_argument('--home', help='覆盖 XS_PAPER_FLOW_HOME')
    p.add_argument('--db', help='覆盖 XS_PAPER_FLOW_DB')
    sub = p.add_subparsers(dest='command', required=True)
    chart = sub.add_parser('plot-spec', help='从 JSON 生成 SPEC06 对照图、工作簿与语雀片段')
    chart.add_argument('source', type=Path, help='输入 JSON，字段见 docs/report_standard.md')
    chart.add_argument('--out-png', type=Path, help='高清 PNG（需要 Pillow 与中文字体）')
    chart.add_argument('--out-xlsx', type=Path, help='Excel 双向条件数据条')
    chart.add_argument('--out-md', type=Path, help='含替换锚点的四列 Markdown 单表')
    chart.add_argument('--out-lake-html', type=Path, help='语雀 Lake 着色表格 HTML 片段')
    sub.add_parser('init')
    sub.add_parser('stats')
    paper = sub.add_parser('paper', help='登记/更新论文与核心洞察；本地 PDF 自动复制至共享库')
    paper.add_argument('--id')
    paper.add_argument('--title', required=True)
    paper.add_argument('--path')
    paper.add_argument('--insight')
    paper.add_argument('--subsystem')
    paper.add_argument('--survey-status')
    paper.add_argument('--data')
    start = sub.add_parser('start', help='立项并即时入账，生成一份 ai_task.md')
    start.add_argument('--id')
    start.add_argument('--title', required=True)
    start.add_argument('--goal', required=True)
    start.add_argument('--paper-id')
    start.add_argument('--parent')
    start.add_argument('--worktree')
    start.add_argument('--bottleneck')
    start.add_argument('--hypothesis')
    start.add_argument('--data')
    iteration = sub.add_parser('iterate', help='创建一轮可证伪的实验；新变体使用新 id 和父轮 id')
    iteration.add_argument('--id')
    iteration.add_argument('--run', required=True)
    iteration.add_argument('--parent')
    iteration.add_argument('--variant', required=True)
    iteration.add_argument('--hypothesis', required=True)
    iteration.add_argument('--expect', required=True)
    iteration.add_argument('--status', choices=STATUSES)
    iteration.add_argument('--data')
    update = sub.add_parser('update', help='部分字段更新；每次变化保留完整事件快照',
                            description=UPDATE_FIELDS, formatter_class=argparse.RawDescriptionHelpFormatter)
    update.add_argument('kind', choices=('paper', 'run', 'iteration'))
    update.add_argument('id')
    update.add_argument('--data', required=True)
    listing = sub.add_parser('list')
    listing.add_argument('table', choices=TABLES)
    listing.add_argument('--limit', type=int, default=100)
    listing.add_argument('--offset', type=int, default=0)
    listing.add_argument('--run')
    listing.add_argument('--status')
    listing.add_argument('--subsystem')
    query = sub.add_parser('query', help='跨论文、假设、经验、指标和原始证据路径检索')
    query.add_argument('query')
    query.add_argument('--limit', type=int, default=50)
    query.add_argument('--offset', type=int, default=0)
    show = sub.add_parser('show')
    show.add_argument('table', choices=TABLES)
    show.add_argument('id')
    migration = sub.add_parser('migrate', help='只复制论文，导入有界结构化摘要；实验原件只存路径')
    migration.add_argument('--root', action='append', required=True)
    verify = sub.add_parser('verify')
    verify.add_argument('--full', action='store_true', help='完整性与外键检查，重新校验全部论文附件 SHA256')
    dash = sub.add_parser('dashboard')
    dash.add_argument('--host', default='127.0.0.1')
    dash.add_argument('--port', type=int, default=8765)
    return p


def main(argv=None):
    signal.signal(signal.SIGTERM, lambda number, _: sys.exit(128 + number))
    args = parser().parse_args(argv)
    try:
        if args.command == 'plot-spec':
            from .spec_chart import plot
            print(encode(plot(args.source, args.out_png, args.out_xlsx, args.out_md, args.out_lake_html)))
            return 0
        store = Store(args.home, args.db)
        if args.command == 'init':
            with store.connect():
                pass
            result = store.stats()
        elif args.command == 'stats':
            result = store.stats()
        elif args.command == 'paper':
            values = payload(args.data)
            values.update(title=args.title)
            for field in ('id', 'insight', 'subsystem', 'survey_status'):
                if getattr(args, field) is not None:
                    values[field] = getattr(args, field)
            if args.path:
                from .migrate import snapshot
                source = Path(args.path).expanduser().resolve()
                scratch = shared_dir(Path.home() / '.tmp' / 'xs-paper-flow-import')
                # Reuse the migration's verified immutable publication.
                from .migrate import sha256
                digest = sha256(source)
                target = shared_dir(store.home / 'papers') / (digest + source.suffix.lower())
                with store.connect() as conn:
                    destination, actual, _, _ = snapshot(source, target, scratch)
                    if actual != digest:
                        raise ValueError('Paper changed while copying; retry')
                    values['local_path'] = str(destination)
                    if 'id' not in values:
                        known = conn.execute('SELECT id FROM papers WHERE local_path=?', (str(destination),)).fetchone()
                        values['id'] = known[0] if known else 'paper-' + digest[:24]
                    old = conn.execute('SELECT metadata_json FROM papers WHERE id=?', (values['id'],)).fetchone()
                    metadata = json.loads(old[0]) if old else {}
                    extra = values.get('metadata_json', {})
                    if isinstance(extra, str):
                        extra = json.loads(extra)
                    if not isinstance(extra, dict):
                        raise ValueError('Expected a metadata object')
                    paths = set()
                    if metadata.get('sha256', digest) == digest:
                        paths.update(metadata.get('source_paths', []))
                        if metadata.get('source_path'):
                            paths.add(metadata['source_path'])
                    paths.add(str(source))
                    values['metadata_json'] = {**metadata, **extra, 'sha256': digest,
                                               'source_path': str(source), 'source_paths': sorted(paths)}
                    result = store.put('papers', values, conn=conn)
            else:
                result = store.put('papers', values)
        elif args.command == 'start':
            values = payload(args.data)
            rid = args.id or uuid.uuid4().hex
            if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}', rid):
                raise ValueError('Run id must be 1..100 letters, digits, dot, underscore or hyphen')
            values.update(id=rid, title=args.title, goal=args.goal)
            for field, arg in (('paper_id', args.paper_id), ('parent_id', args.parent), ('worktree', args.worktree),
                               ('bottleneck', args.bottleneck), ('hypothesis', args.hypothesis)):
                if arg is not None:
                    values[field] = arg
            directory = shared_dir(store.home / 'runs' / rid)
            values.setdefault('artifact_path', str(directory))
            result = store.put('runs', values)
            task = directory / 'ai_task.md'
            prompt = Path(__file__).with_name('ai_entrypoint.md')
            source_entry = Path(__file__).resolve().parents[2] / 'scripts' / 'xpf'
            entry = [str(source_entry)] if source_entry.is_file() else [sys.executable, '-m', 'xs_paper_flow']
            command = shlex.join([*entry, '--home', str(store.home), '--db', str(store.path)])
            context = {k: result[k] for k in ('id', 'paper_id', 'parent_id', 'goal', 'bottleneck', 'hypothesis', 'worktree', 'artifact_path')}
            paper_command = f"xpf show papers {shlex.quote(result['paper_id'])}\n" if result['paper_id'] else ''
            content = (f'# {args.title}\n\n本任务已立项，继续更新 `{rid}`，不要再次 start。\n\n'
                       f'数据库：`{store.path}`\n\n任务上下文：\n```json\n{encode(context)}\n```\n\n'
                       f'接续前核实主机、数据库与 worktree 可见性。报告标准见 `{prompt.with_name("report_standard.md")}`。\n\n'
                       f'先在 Bash 中绑定本文所有 xpf 命令到实际账本：\n```bash\nxpf() {{ {command} "$@"; }}\n'
                       f'xpf show runs {shlex.quote(rid)}\n{paper_command}```\n\n')
            content += prompt.read_text()
            if not task.exists():
                task.write_text(content)
                task.chmod(0o660)
            result['task'] = str(task)
        elif args.command == 'iterate':
            values = payload(args.data)
            values.update(id=args.id or uuid.uuid4().hex, run_id=args.run, variant=args.variant,
                          hypothesis=args.hypothesis, expected_observation=args.expect)
            if args.status is not None:
                values['status'] = args.status
            values.setdefault('status', 'running')
            if args.parent:
                values['parent_id'] = args.parent
            result = store.put('iterations', values)
        elif args.command == 'update':
            table = dict(paper='papers', run='runs', iteration='iterations')[args.kind]
            record = store.show(table, args.id)
            values = payload(args.data)
            invalid = values.keys() - (record.keys() - {'id', 'run_id', 'created_at', 'updated_at'})
            if invalid:
                raise ValueError(f'Invalid update fields for {table}: {sorted(invalid)}\n{UPDATE_FIELDS}')
            values['id'] = args.id
            result = store.put(table, values)
        elif args.command == 'list':
            result = store.list(args.table, args.limit, args.offset, args.run, args.status, args.subsystem)
        elif args.command == 'query':
            result = store.search(args.query, args.limit, args.offset)
            if not args.offset and not any(result.values()) and (len(args.query.split()) > 1 or len(args.query) >= 12):
                print(encode(dict(hint='按连续子串匹配，请分开搜索短关键词。接续任务用 show runs <id> 或 show papers <id>。')), file=sys.stderr)
        elif args.command == 'show':
            result = store.show(args.table, args.id)
        elif args.command == 'migrate':
            from .migrate import import_root
            result = [import_root(store, root) for root in args.root]
            print(encode(result))
            return 1 if any(r['errors'] for r in result) else 0
        elif args.command == 'verify':
            from .migrate import verify
            result = verify(store, args.full)
            print(encode(result))
            return 0 if result['passed'] else 1
        elif args.command == 'dashboard':
            from .dashboard import serve
            serve(store, args.host, args.port)
            return 0
        print(encode(result))
        return 0
    except (ValueError, OSError, TimeoutError, sqlite3.Error) as e:
        print(encode(dict(error=str(e))), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
