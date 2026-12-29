"""Small live read-only HTTP dashboard. Each poll reads the shared database."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .store import TABLES, encode


def brief(row):
    row = dict(row)
    for key in ('provenance_json', 'evidence_json', 'text_excerpt', 'metadata_json'):
        row.pop(key, None)
    if 'metrics_json' in row:
        value = json.loads(row.pop('metrics_json'))
        row['metrics'] = {k: v for k, v in value.items() if k not in ('points', 'contributions', 'tiers', 'identity')}
    return row


def snapshot(store, run=None, paper=None, limit=100, offset=0):
    if not 1 <= limit <= 1000 or offset < 0:
        raise ValueError('Invalid run page (limit 1..1000, offset >= 0)')
    with store.connect(readonly=True) as conn:
        counts = {t: conn.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in TABLES}
        where, args = (' WHERE paper_id=?', (paper,)) if paper else ('', ())
        total = conn.execute('SELECT count(*) FROM runs' + where, args).fetchone()[0] if paper else counts['runs']
        runs = [brief(r) for r in conn.execute('SELECT * FROM runs' + where
                + ' ORDER BY updated_at DESC,id LIMIT ? OFFSET ?', (*args, limit, offset))]
        papers = [brief(r) for r in conn.execute('SELECT * FROM papers ORDER BY updated_at DESC LIMIT 100')]
        if run:
            iterations = [brief(r) for r in conn.execute('SELECT * FROM iterations WHERE run_id=? ORDER BY created_at,id', (run,))]
        else:
            iterations = [brief(r) for r in conn.execute('SELECT i.* FROM iterations i JOIN runs r ON i.run_id=r.id'
                + (' WHERE r.paper_id=?' if paper else '') + ' ORDER BY i.updated_at DESC LIMIT 100', (paper,) if paper else ())]
        selected = conn.execute('SELECT * FROM runs WHERE id=?', (run,)).fetchone() if run else None
        return dict(database=str(store.path), counts=counts, runs=runs, papers=papers, iterations=iterations,
                    run_total=total, run_limit=limit, run_offset=offset,
                    selected_run=brief(selected) if selected else None,
                    revision=conn.execute('SELECT coalesce(max(seq),0) FROM events').fetchone()[0])


def server(store, host='127.0.0.1', port=8765):
    page = Path(__file__).with_name('dashboard.html').read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            total = None
            parsed = urlparse(self.path)
            args = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            try:
                if parsed.path == '/':
                    return self.reply(page, 'text/html; charset=utf-8')
                if parsed.path == '/api/snapshot':
                    result = snapshot(store, args.get('run'), args.get('paper'),
                                      int(args.get('limit', 100)), int(args.get('offset', 0)))
                elif parsed.path == '/api/search':
                    result = {k: [brief(r) for r in rows] for k, rows in store.search(args.get('q', ''),
                        int(args.get('limit', 30)), int(args.get('offset', 0))).items()}
                elif parsed.path == '/api/record':
                    result = store.show(args.get('table', 'runs'), args.get('id', ''))
                elif parsed.path.startswith('/api/') and parsed.path[5:] in TABLES:
                    result, total = store.list(parsed.path[5:], limit=int(args.get('limit', 100)),
                                               offset=int(args.get('offset', 0)), run=args.get('run'),
                                               status=args.get('status'), subsystem=args.get('subsystem'), with_total=True)
                else:
                    return self.reply(b'Not found', 'text/plain', 404)
                self.reply(encode(result).encode(), 'application/json; charset=utf-8', total=total)
            except (ValueError, TimeoutError) as e:
                self.reply(encode(dict(error=str(e))).encode(), 'application/json', 400 if isinstance(e, ValueError) else 503)

        def reply(self, content, content_type, status=200, total=None):
            self.send_response(status)
            if total is not None:
                self.send_header('X-Total-Count', str(total))
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_):
            pass

    return ThreadingHTTPServer((host, port), Handler)


def serve(store, host, port):
    httpd = server(store, host, port)
    print(encode(dict(url=f'http://{host}:{httpd.server_port}', database=str(store.path), poll_seconds=2)), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
