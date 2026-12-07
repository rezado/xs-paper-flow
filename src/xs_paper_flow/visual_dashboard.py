"""Serve saved TEA/DIP jobs with the existing internal Dashboard, without workers."""

from __future__ import annotations

import argparse
from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit


if __package__:
    from .common import RUNTIME, WORK
else:  # Also copied into the standalone report bundle.
    WORK = Path(os.environ.get('XS_WORK_ROOT', Path(__file__).resolve().parent))
    RUNTIME = Path(os.environ.get('XS_RUNTIME_DIR', Path.home() / '.tmp/xs-paper-flow'))

TEMP_ROOT = Path(os.environ.get('XS_DASHBOARD_RUNTIME', RUNTIME / 'dashboard'))
DASHBOARD = Path(os.environ.get('XS_DASHBOARD_ROOT', WORK / 'XiangShan-Dashboard-internal'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dashboard-root', type=Path, default=DASHBOARD)
    parser.add_argument('--bundle', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--runtime', type=Path, default=TEMP_ROOT)
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=18062)
    args = parser.parse_args(argv)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.dashboard_root / 'internal'))
    from gem5_analysis import AnalysisService
    from serve_gem5 import Handler

    build = args.dashboard_root / 'dist-internal'
    document = (build / 'index.html').read_text(encoding='utf-8')
    bundle = args.bundle.resolve()
    jobs = json.loads((bundle / 'jobs.json').read_text(encoding='utf-8'))
    args.runtime.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='dashboard-', dir=args.runtime) as runtime:
        cache = Path(runtime)
        service = AnalysisService(bundle, None, cache, extract_jobs=1)
        for label, job in jobs.items():
            service.jobs[job['id']] = job
            directory = cache / 'jobs' / job['id']
            directory.mkdir(parents=True)
            (directory / 'tea-artifact.json').write_text(
                json.dumps({'comparison': job['id']}), encoding='utf-8')
            link = cache / 'tea/comparisons' / job['id']
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(bundle / 'comparisons' / label, target_is_directory=True)

        class PreviewHandler(Handler):
            def do_POST(self):
                self.json({'error': '该预览仅载入已完成结果'}, 405)

            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path == '/':
                    label = parse_qs(parsed.query).get('comparison', [next(iter(jobs))])[0]
                    if label not in jobs:
                        return self.json({'error': '未知比较'}, 404)
                    bootstrap = '<script>sessionStorage.setItem("gem5-analysis-job",' + json.dumps(jobs[label]['id']) + ')</script>'
                    body = document.replace('<head>', '<head>' + bootstrap, 1).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                super().do_GET()

        PreviewHandler.service = service
        try:
            with ThreadingHTTPServer((args.bind, args.port), partial(PreviewHandler, directory=str(build))) as server:
                for label in jobs:
                    print(f'http://{args.bind}:{server.server_port}/?view=gem5&analysis=tea_dip&comparison={label}', flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
        finally:
            service.close()


if __name__ == '__main__':
    main()
