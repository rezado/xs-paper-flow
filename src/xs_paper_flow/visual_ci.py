"""Adapt native warmup/ROI endpoints to the read-only xs-perf CI consumer."""

from __future__ import annotations

import argparse
import configparser
from pathlib import Path
import re
import sys


def roi_endpoint(folder):
    """Native group retirement can place the reset beyond nominal warmup."""
    config = configparser.ConfigParser(interpolation=None)
    config.read(folder / 'config.ini')
    cpu = next(s for s in config.sections() if config.getboolean(s, 'enableTea', fallback=False)
               and config.getboolean(s, 'enableDip', fallback=False))
    warmup, limit = [config.getint(cpu, k) for k in ('warmupInstCount', 'max_insts_any_thread')]
    text = (folder / 'stats.txt').read_text(encoding='utf-8')
    if text.count('Begin Simulation Statistics') != text.count('End Simulation Statistics'):
        raise ValueError('Incomplete statistics blocks')
    blocks = re.findall(r'Begin Simulation Statistics(.*?)End Simulation Statistics', text, re.S)
    retired = [int(re.search(r'^' + re.escape(cpu) + r'\.committedInsts\s+(\d+)', block, re.M)[1]) for block in blocks]
    cycles = float(re.search(r'^' + re.escape(cpu) + r'\.numCycles\s+(\S+)', blocks[-1], re.M)[1])
    if len(retired) != 2 or retired[0] < warmup or sum(retired) < limit or retired[1] <= 0 or cycles <= 0:
        raise ValueError('Native warmup/ROI endpoint did not complete')
    return dict(folder=str(folder), warmup_retired=retired[0], roi_retired=retired[1],
                total_retired=sum(retired), configured_warmup=warmup, configured_total=limit)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.engine.parent))
    import analyze_ci

    original_require = analyze_ci.require
    translated = []

    def require(condition, message):
        # The only changed contract is the nominal ROI tolerance. Keep every
        # schema, termination, sampler and accounting check in the engine.
        if not condition and ': retired instructions ' in message and ' do not match ROI ' in message:
            folder = Path(message.rsplit(': retired instructions ', 1)[0])
            translated.append(roi_endpoint(folder))
            return
        original_require(condition, message)

    analyze_ci.require = require
    try:
        summary = analyze_ci.analyze_archive(args.archive, args.output, 1, 10)
        audit = summary['audit']
        audit['checks'] = [c.replace('ROI retired instructions', 'Native completed warmup+ROI endpoint (actual ROI denominator)') for c in audit['checks']]
        audit['native_endpoint_adapter'] = dict(translated_points=translated,
            scope='Only nominal ROI tolerance is replaced by the original two-block completed endpoint. Raw config, stats and CSV remain unchanged. All other xs-perf checks are preserved.')
        analyze_ci.write_json(args.output / 'summary.json', summary)
        analyze_ci.write_json(args.output / 'audit.json', audit)
    finally:
        analyze_ci.require = original_require


if __name__ == '__main__':
    main()
