"""Render one auditable SPEC comparison to PNG, Markdown, Lake HTML and Excel.

All deltas are percentages, never fractions. The input has one row per
measured program (or slice). Only the presentation layer rounds numbers.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import json
import math
from pathlib import Path
from statistics import geometric_mean
import subprocess
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

INT = """400.perlbench 401.bzip2 403.gcc 429.mcf 445.gobmk 456.hmmer
458.sjeng 462.libquantum 464.h264ref 471.omnetpp 473.astar 483.xalancbmk""".split()
FP = """410.bwaves 416.gamess 433.milc 434.zeusmp 435.gromacs 436.cactusADM
437.leslie3d 444.namd 447.dealII 450.soplex 453.povray 454.calculix 459.GemsFDTD
465.tonto 470.lbm 481.wrf 482.sphinx3""".split()
PROGRAMS = INT + FP
NAMES = {key.lower(): name for name in PROGRAMS for key in (name, name[4:])}
GRAY, BLUE, BASE_GRAY, WHITE = '#D1D1D1', '#D9EAF7', '#D8D8D8', '#FFFFFF'
INK, GRID, MUTED = '#111827', '#B8C3CF', '#4B5563'
GREEN, RED, YELLOW, AXIS = '#92D050', '#FF555A', '#FFFF00', '#808080'
DASH = '—'


def label(value):
    if not isinstance(value, str) or not value.strip() or any(
            c in value for c in '\n\r\t|`<>"[]\\') or any(ord(c) < 32 for c in value):
        raise ValueError(f'Invalid table label: {value!r}')
    return value.strip()


def number(x, minimum):
    if type(x) not in (int, float) or not math.isfinite(x) or x <= minimum:
        raise ValueError(f'Expected finite number > {minimum}, got {x!r}')
    return x


@dataclass(frozen=True)
class Row:
    name: str
    group: str
    base: float | None
    opt: float | None
    delta: float | None
    summary: bool = False


def measurement(name, group, data, metric, tolerance):
    a, b, d = (data.get(k) for k in ('base', 'opt', 'delta_pct'))
    if a is not None or b is not None:
        ratio = 100 * (number(b, 0) / number(a, 0) - 1)
        if d is None:
            d = ratio
        elif abs(number(d, -100) - ratio) > tolerance:
            raise ValueError(f'{name}: inconsistent delta_pct and measurements')
    if (a is None) != (metric in ('delta', 'error')):
        raise ValueError(f'{name}: absolute values must match metric')
    return Row(name, group, a, b, number(d, -100))


class Chart:
    def __init__(self, data):
        if not isinstance(data, dict) or not isinstance(data.get('rows'), list) or not data['rows']:
            raise ValueError('Expected non-empty rows array')
        self.metric = data.get('metric', 'delta')
        if self.metric not in ('score', 'score_error', 'ipc', 'delta', 'error'):
            raise ValueError('metric must be score, score_error, ipc, delta or error')
        self.base = label(data.get('baseline', 'Baseline'))
        self.opt = label(data.get('candidate', 'Opt'))
        platform = label(data.get('platform', 'GEM5'))
        scope = label(data.get('scope', 'SPEC06'))
        # Older JSON files carry a display precision. The template fixes it at 3.
        precision = data.get('precision', 3)
        if type(precision) is not int or not 0 <= precision <= 9:
            raise ValueError('precision must be an integer in [0, 9]')
        self.error = self.metric in ('score_error', 'error')
        units = dict(score_error='估计分/GHz', score='Score/GHz', ipc='IPC', delta='Geomean', error='分数误差')
        self.unit = units[self.metric]
        samples = {}
        slices = False
        for raw in data['rows']:
            if not isinstance(raw, dict):
                raise ValueError('Expected row object')
            program = NAMES.get(label(raw.get('name')).lower())
            if not program:
                raise ValueError(f"Unknown SPEC06 program: {raw['name']}")
            name = program
            if 'slice' in raw:
                slices = True
                name = label(raw['slice'])
            if name in samples:
                raise ValueError('Duplicate measurement: ' + name)
            group = 'INT' if program in INT else 'FP'
            samples[name] = (PROGRAMS.index(program), measurement(
                name, group, raw, self.metric, 0.05 if self.metric in ('score', 'score_error') else 0.0051))
        if slices and any('slice' not in row for row in data['rows']):
            raise ValueError('Do not mix individual slices and aggregated programs')
        ordered = [r for _, r in sorted(samples.values(), key=lambda x: x[0])]
        self.full = not slices and len(ordered) == 29
        self.title = f'{platform} · {scope}'
        if self.error and '误差' not in scope:
            self.title += ' · 估计误差'
        if not self.full and '子集' not in scope:
            self.title += ' 实测子集'
        if 'points' in data:
            pts = data['points']
            if type(pts) is not int or pts < len(ordered):
                raise ValueError('Invalid point count')
            self.title += f' ({pts:,} pts)'
        self.identity = [label(data.get(k, DASH)) for k in ('base_ref', 'opt_ref', 'run')]
        self.rows = []
        summaries = data.get('summaries', {})
        if not isinstance(summaries, dict) or set(summaries) - {'INT', 'FP', 'Total'}:
            raise ValueError('Unexpected summary group')
        for g, title in [('INT', 'SPECint2006'), ('FP', 'SPECfp2006'), ('Total', 'SPEC2006')]:
            members = [r for r in ordered if g == 'Total' or r.group == g]
            if g != 'Total':
                self.rows.extend(members)
            suffix = '/GHz' if self.metric in ('score', 'score_error') else f' ({self.unit})'
            name = title + suffix + (':' if g != 'Total' else '')
            if not self.full:
                scope = '切片子集' if slices else '子集'
                name = f'{g} {scope} ({self.unit})'
            a = b = d = None
            if members:
                if members[0].base is not None:
                    a = geometric_mean(r.base for r in members)
                    b = geometric_mean(r.opt for r in members)
                d = 100 * math.expm1(math.fsum(math.log1p(r.delta / 100) for r in members) / len(members))
            if g in summaries:
                if not members or not isinstance(summaries[g], dict):
                    raise ValueError('Missing measured group: ' + g)
                s = measurement(name, g, summaries[g], self.metric, .01)
                # Published CI programs may be rounded to 3dp before export.
                weighted = summaries[g].get('weighted') is True
                if not weighted and (abs(s.delta - d) > .015 or (a is not None and
                        max(abs(s.base - a), abs(s.opt - b)) > .002)):
                    raise ValueError('Inconsistent summary: ' + g)
                a, b, d = s.base, s.opt, s.delta
            self.rows.append(Row(name, g, a, b, d, True))
        values = [r.delta for r in self.rows if r.delta is not None]
        span = max(map(abs, values)) or 1
        self.lo = min(-.13 * span, min(values))
        self.hi = max(.13 * span, max(values))

    def headers(self):
        return [[self.title], ['SPEC06 子项', self.base, self.opt, '变化率'],
                ['Commit', *self.identity]]

    def cells(self, row):
        def absolute(x):
            return DASH if x is None else f'{x:.3f}'
        change = DASH if row.delta is None else percentage(row.delta)
        return [row.name, absolute(row.base), absolute(row.opt), change]

    def bar(self, delta, width, minimum=1):
        """Return a common zero and signed length, in pixels or text slots."""
        scale = width / (self.hi - self.lo)
        zero = round(-self.lo * scale)
        length = 0
        if delta:
            length = max(minimum, round(abs(delta) * scale))
            length = min(length, width - zero) if delta > 0 else -min(length, zero)
        return zero, length

    def markdown(self, png=None, xlsx=None, lake=None):
        scope = 'SPEC06' if self.full else '实测子集'
        title = '分数误差对照' if self.error else '性能差异对照'
        _, head, refs = self.headers()
        lines = [f'### 最终版全子项{title}（{scope}）', '',
                 '<!-- SPEC06_EXCEL_TABLE_START -->', '', f'**{self.title}**', '',
                 '| ' + ' | '.join(head) + ' |', '| --- | ---: | ---: | :--- |',
                 '| ' + ' | '.join(f'**{s}**' for s in refs[:3]) + f' | {refs[3]} |']
        for row in self.rows:
            cells = self.cells(row)
            if row.summary:
                cells[:3] = [f'**{x}**' for x in cells[:3]]
            if row.delta is not None:
                zero, length = self.bar(row.delta, 10)
                # Emoji and CJK spaces can have different advances in code spans.
                left = ('🟥' * -length).rjust(zero, '⬜')
                right = ('🟩' * length).ljust(10 - zero, '⬜')
                # Keep small changes distinguishable in the text fallback.
                number = percentage(row.delta, digits=4, signed=True)
                cells[3] = f'`{left}┊{right}` **{number}**'
            lines.append('| ' + ' | '.join(cells) + ' |')
        lines.extend(['', '<!-- SPEC06_EXCEL_TABLE_END -->'])
        paths = [f'{kind} `{Path(p).resolve()}`'
                 for kind, p in [('PNG', png), ('XLSX', xlsx), ('Lake HTML', lake)] if p]
        if paths:
            lines += ['', '> **表格原件**　' + ' · '.join(paths)]
        return '\n'.join(lines) + '\n'

    def lake_html(self):
        lines = ['<table style="border-collapse: collapse; table-layout: fixed; width: 100%; '
                 'min-width: 720px; font-size: 15px; font-variant-numeric: tabular-nums;">',
                 '<colgroup>' + ''.join(f'<col style="width: {w}%;" />'
                                        for w in (30, 17, 17, 36)) + '</colgroup>', '<tbody>']
        rows = self.headers() + [self.cells(r) for r in self.rows]
        for i, values in enumerate(rows):
            row = self.rows[i - 3] if i >= 3 else None
            lines.append('<tr>')
            for j, value in enumerate(values):
                bg = header_fill(i, j) if row is None else YELLOW if row.summary else WHITE
                align = 'center' if row is None else 'left' if j == 0 else 'right'
                span = ' colspan="4"' if i == 0 else ''
                style = (f'background-color: {bg}; text-align: {align}; vertical-align: middle; '
                         f'border: 1px solid {GRID}; padding: 5px 8px;')
                content = escape(value)
                if (i, j) == (2, 3):
                    style += f' color: {MUTED}; font-size: 12px;'
                elif j == 3 and row is not None:
                    content = self._lake_delta(row.delta, content)
                    style += ' white-space: nowrap;'
                elif row is None or row.summary:
                    content = f'<strong>{content}</strong>'
                lines.append(f'<td{span} style="{style}"><p style="margin: 0; text-align: {align};">'
                             f'{content}</p></td>')
            lines.append('</tr>')
        return '\n'.join(lines + ['</tbody>', '</table>', ''])

    def _lake_delta(self, delta, value):
        # Inline backgrounds survive as coloured spaces even in editors that
        # discard CSS widths. Keep a separate, fixed-width number on the right.
        zero, length = self.bar(delta, 1000, minimum=10)
        slots, blocks = self.bar(delta, 16)

        def segment(width, count, color=None):
            if not width:
                return ''
            style = f'display: inline-block; width: {width / 10:.1f}%; vertical-align: middle; overflow: hidden;'
            if color:
                style += f' background-color: {color};'
            return f'<span style="{style}">{" " * max(count, 1)}</span>'

        neg, pos = max(0, -length), max(0, length)
        axis = (f'<span style="display: inline-block; vertical-align: middle; height: 1.7em; '
                f'border-left: 1px dashed {AXIS}; width: 0;">&#8203;</span>')
        parts = [segment(zero - neg, slots + min(0, blocks)),
                 segment(neg, -blocks, RED), axis, segment(pos, blocks, GREEN),
                 segment(1000 - zero - pos, 16 - slots - max(0, blocks))]
        return ('<span style="display: inline-block; width: calc(100% - 5em - 1px); text-align: left; '
                'line-height: 1.4; vertical-align: middle;">' + ''.join(parts) + '</span>'
                f'<strong style="display: inline-block; width: 5em; text-align: right;">{value}</strong>')


def percentage(delta, digits=2, signed=False):
    # Match Excel's decimal tie handling for archived rates such as -0.075%.
    value = Decimal(str(delta)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return ('+' if signed and delta > 0 else '') + f'{value}%'


def header_fill(i, j):
    if i == 0:
        return GRAY
    return BASE_GRAY if (i, j) == (1, 1) else BLUE


@lru_cache
def font_file(bold):
    family = 'Noto Sans CJK SC:style=' + ('Bold' if bold else 'Regular')
    try:
        result = subprocess.check_output(['fc-match', '-f', '%{file}\n%{index}', family], text=True)
        path, index = result.splitlines()
        return path, int(index)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError('PNG requires fontconfig and a Chinese font (Noto Sans CJK SC)') from exc


@lru_cache(maxsize=128)
def font_at(bold, size):
    from PIL import ImageFont
    path, index = font_file(bold)
    return ImageFont.truetype(path, size, index=index)


@lru_cache(maxsize=4096)
def check_glyph(bold, char):
    if char.isspace():
        return
    font = font_at(bold, 40)
    mask = font.getmask(char)
    if not mask.getbbox() or bytes(mask) == bytes(font.getmask('\U0010ffff')):
        raise ValueError(f'Missing glyph {char!r} in {font.getname()}')


def render_png(chart, path):
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise ValueError('Install Pillow to render PNG') from exc
    # Twice the reference resolution. Preserve row height for short subsets.
    xs = [2, 592, 910, 1228, 1894]
    # 948 × 1728 at 1x, including three slightly taller header rows.
    head = (2, 107, 212, 317)
    height = head[-1] + len(chart.rows) * 98 + 3
    img = Image.new('RGB', (1896, height), 'white')
    draw = ImageDraw.Draw(img)

    def cell(col, top, text, *, fill, bold, right=False, merged=False, color=INK):
        x1, x2 = xs[col], xs[-1 if merged else col + 1]
        bottom = head[head.index(top) + 1] if top < head[-1] else top + 98
        if fill:
            draw.rectangle((x1, top, x2, bottom), fill=fill, outline=GRID, width=2)
        for ch in text:
            check_glyph(bold, ch)
        for size in range(51 if merged else 39 if color == MUTED else 49, 21, -1):
            font = font_at(bold, size)
            left, upper, r, lower = draw.textbbox((0, 0), text, font=font)
            w, h = r - left, lower - upper
            if w <= x2 - x1 - 46 and h < 83:
                break
        else:
            raise ValueError(f'Text does not fit: {text}')
        x = x2 - 24 - w if right else x1 + 26 if top >= head[-1] else (x1 + x2 - w) // 2
        draw.text((x - left, (top + bottom - h) // 2 - upper), text, font=font, fill=color)

    for i, header in enumerate(chart.headers()):
        for j, value in enumerate(header):
            muted = i == 2 and j == 3
            cell(j, head[i], value, bold=not muted, fill=header_fill(i, j),
                 merged=i == 0, color=MUTED if muted else INK)
    edge = xs[3] + 18
    for i, row in enumerate(chart.rows):
        top = head[-1] + i * 98
        bg = YELLOW if row.summary else WHITE
        origin, length = chart.bar(row.delta, xs[4] - 18 - edge, minimum=6)
        zero = edge + origin
        cells = chart.cells(row)
        for j in range(3):
            cell(j, top, cells[j], fill=bg, bold=row.summary, right=j > 0,
                 color='#000000' if row.summary else INK)
        draw.rectangle((xs[3], top, xs[4], top + 98), fill=bg, outline=GRID, width=2)
        if row.delta:
            positive = row.delta > 0
            width = abs(length)
            left, right = (zero, zero + width) if positive else (zero - width, zero)
            draw.rectangle((left, top + 10, right, top + 88), fill=GREEN if positive else RED)
        for y in range(top + 4, top + 94, 15):
            draw.line((zero, y, zero, y + 8), fill=AXIS, width=3)
        cell(3, top, cells[3], fill=None, bold=True, right=True, color='#000000')
    img.save(path, format='PNG', dpi=(192, 192))


# A single-sheet Office Open XML package. Excel 2010's x14 extension adds
# negative fill and axis color to the interoperable base data bar.
MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def _bars(chart, notes):
    region = f'D4:D{len(chart.rows) + 3}'
    low, high = chart.lo / 100, chart.hi / 100
    uid = '{DA7ABA51-AAAA-BBBB-0001-000000000001}'
    base = f"""<conditionalFormatting sqref="{region}"><cfRule type="dataBar" priority="1">
    <dataBar><cfvo type="num" val="{low}"/><cfvo type="num" val="{high}"/>
    <color rgb="FF{GREEN[1:]}"/></dataBar>
    <extLst><ext uri="{{B025F937-C7B1-47D3-B67F-A62EFF666E3E}}"><x14:id>{uid}</x14:id>
    </ext></extLst></cfRule></conditionalFormatting>"""
    ext = f"""<extLst><ext uri="{{78C0D931-6437-407d-A8EE-F0AAD7539E65}}">
    <x14:conditionalFormattings><x14:conditionalFormatting>
    <x14:cfRule type="dataBar" id="{uid}"><x14:dataBar minLength="0" maxLength="100"
    gradient="0" axisPosition="automatic" negativeBarColorSameAsPositive="0">
    <x14:cfvo type="num"><xm:f>{low}</xm:f></x14:cfvo>
    <x14:cfvo type="num"><xm:f>{high}</xm:f></x14:cfvo>
    <x14:negativeFillColor rgb="FF{RED[1:]}"/><x14:axisColor rgb="FF{AXIS[1:]}"/></x14:dataBar>
    </x14:cfRule><xm:sqref>{region}</xm:sqref></x14:conditionalFormatting>
    </x14:conditionalFormattings></ext></extLst>"""
    return base + ('<legacyDrawing r:id="rId1"/>' if notes else '') + ext


def _formulas(chart):
    """Use measured rows only, including for Total. Retain archive overrides."""
    formulas, notes = {}, {}
    groups = {'INT': [], 'FP': []}
    for i, row in enumerate(chart.rows, 4):
        if not row.summary:
            groups[row.group].append(i)
        if row.base is None:
            continue
        address = f'D{i}'
        ratio = f'C{i}/B{i}-1'
        if math.isclose(row.delta / 100, row.opt / row.base - 1, abs_tol=1e-13, rel_tol=1e-12):
            formulas[address] = ratio
        else:
            # A paired rate can have greater precision than the published B/C
            # scores. Editing either input should restore a live comparison.
            formulas[address] = (f'IF(AND(B{i}={row.base},C{i}={row.opt}),'
                                 f'{Decimal(str(row.delta)) / 100},{ratio})')
            notes[address] = (f'归档变化率为 {row.delta}%。两列分数已舍入，直接相除会损失精度。'
                              f'修改任一分数后按 {ratio} 计算。')
        if row.summary:
            ranges = [ids for g, ids in groups.items() if ids and row.group in (g, 'Total')]
            for col, field in [('B', 'base'), ('C', 'opt')]:
                address = f'{col}{i}'
                ref = ','.join(f'{col}{ids[0]}:{col}{ids[-1]}' for ids in ranges)
                mean = geometric_mean(getattr(chart.rows[n - 4], field) for ids in ranges for n in ids)
                if math.isclose(getattr(row, field), mean, rel_tol=1e-13):
                    formulas[address] = f'GEOMEAN({ref})'
                else:
                    notes[address] = (f'保留归档汇总的原始精度。按表内子项等权计算的 '
                                      f'GEOMEAN({ref}) 为 {mean:.12g}，与归档值有差异。')
    return formulas, notes


def _sheet(chart):
    formulas, notes = _formulas(chart)
    rows, styles = [], {}
    palette = (GRAY, BLUE, BASE_GRAY, WHITE, YELLOW)
    for i, data in enumerate(chart.headers() + chart.rows, 1):
        header = i <= 3
        bold = header or data.summary
        values = data if header else [data.name, data.base, data.opt,
                                      data.delta / 100 if data.delta is not None else None]
        cells = []
        for j, value in enumerate(values):
            address = 'ABCD'[j] + str(i)
            bg = header_fill(i - 1, j) if header else YELLOW if bold else WHITE
            fill = 2 + palette.index(bg)
            if value is None:
                value = DASH
            if isinstance(value, str):
                fmt = 0
                body = f't="inlineStr"><is><t>{escape(value)}</t></is>'
            else:
                fmt = 165 if j == 3 else 164
                formula = f'<f>{formulas[address]}</f>' if address in formulas else ''
                body = f't="n">{formula}<v>{value}</v>'
            font = 2 if i == 3 and j == 3 else int(bold or j == 3)
            align = 'center' if header else 'right' if j else 'left'
            style = (f'<xf numFmtId="{fmt}" fontId="{font}" fillId="{fill}" borderId="1" '
                     f'xfId="0" applyNumberFormat="1" applyAlignment="1" applyFont="1" '
                     f'applyFill="1" applyBorder="1"><alignment horizontal="{align}" '
                     'vertical="center" shrinkToFit="1"/></xf>')
            idx = styles.setdefault(style, len(styles) + 1)
            cells.append(f'<c r="{address}" s="{idx}" {body}</c>')
        rows.append(f'<row r="{i}" ht="27" customHeight="1">{"".join(cells)}</row>')
    sheet = f"""<worksheet xmlns="{MAIN}" xmlns:r="{REL}"
    xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
    xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main">
    <sheetViews><sheetView workbookViewId="0"><pane ySplit="3" topLeftCell="A4"
    activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>
    <cols><col min="1" max="1" width="32" customWidth="1"/>
    <col min="2" max="3" width="18" customWidth="1"/>
    <col min="4" max="4" width="40" customWidth="1"/></cols>
    <sheetData>{''.join(rows)}</sheetData>
    <mergeCells count="1"><mergeCell ref="A1:D1"/></mergeCells>{_bars(chart, notes)}</worksheet>"""
    fonts = ''.join(f'<font>{weight}<sz val="{size}"/><color rgb="FF{color[1:]}"/>'
                    '<name val="Noto Sans CJK SC"/></font>'
                    for weight, color, size in [('', INK, 12), ('<b/>', '#000000', 12), ('', MUTED, 10)])
    fills = ''.join(f'<fill><patternFill patternType="solid"><fgColor rgb="FF{c[1:]}"/>'
                    '</patternFill></fill>' for c in palette)
    border = ''.join(f'<{s} style="thin"><color rgb="FF{GRID[1:]}"/></{s}>'
                     for s in ('left', 'right', 'top', 'bottom'))
    style = f"""<styleSheet xmlns="{MAIN}"><numFmts count="2">
    <numFmt numFmtId="164" formatCode="0.000"/><numFmt numFmtId="165" formatCode="0.00%"/></numFmts>
    <fonts count="3">{fonts}</fonts><fills count="{len(palette)+2}"><fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>{fills}</fills>
    <borders count="2"><border/><border>{border}</border></borders>
    <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" borderId="0" fillId="0"/></cellStyleXfs>
    <cellXfs count="{len(styles)+1}"><xf xfId="0"/>{''.join(styles)}</cellXfs>
    <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>"""
    return sheet, style, notes


def _comments(notes, pkg):
    # Excel cell notes consist of comment text and a VML display anchor.
    comments, shapes = [], []
    for ident, (address, note) in enumerate(notes.items(), 1025):
        col, row = 'ABCD'.index(address[0]), int(address[1:]) - 1
        comments.append(f'<comment ref="{address}" authorId="0"><text><t>{escape(note)}</t></text></comment>')
        shapes.append(f"""<v:shape id="_x0000_s{ident}" type="#_x0000_t202"
        style="position:absolute;width:230pt;height:80pt;visibility:hidden" fillcolor="#ffffe1">
        <v:textbox/><x:ClientData ObjectType="Note"><x:MoveWithCells/><x:SizeWithCells/>
        <x:Anchor>{col+1}, 8, {row-1}, 4, {col+4}, 8, {row+2}, 4</x:Anchor>
        <x:Row>{row}</x:Row><x:Column>{col}</x:Column></x:ClientData></v:shape>""")
    return {
        'xl/comments1.xml': f"""<comments xmlns="{MAIN}"><authors><author>xpf</author></authors>
        <commentList>{''.join(comments)}</commentList></comments>""",
        'xl/drawings/vmlDrawing1.vml': f"""<xml xmlns:v="urn:schemas-microsoft-com:vml"
        xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:x="urn:schemas-microsoft-com:office:excel">
        <v:shapetype id="_x0000_t202" coordsize="21600,21600" o:spt="202" path="m,l,21600r21600,l21600,xe">
        <v:stroke joinstyle="miter"/><v:path o:connecttype="rect"/></v:shapetype>{''.join(shapes)}</xml>""",
        'xl/worksheets/_rels/sheet1.xml.rels': f"""<Relationships xmlns="{pkg}/relationships">
        <Relationship Id="rId1" Type="{REL}/vmlDrawing" Target="../drawings/vmlDrawing1.vml"/>
        <Relationship Id="rId2" Type="{REL}/comments" Target="../comments1.xml"/></Relationships>""",
    }


def render_xlsx(chart, path):
    sheet, styles, notes = _sheet(chart)
    pkg = 'http://schemas.openxmlformats.org/package/2006'
    mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml'
    extra = ('<Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
             f'<Override PartName="/xl/comments1.xml" ContentType="{mime}.comments+xml"/>') if notes else ''
    parts = {
        '[Content_Types].xml': f"""<Types xmlns="{pkg}/content-types">
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Default Extension="xml" ContentType="application/xml"/>{extra}
        <Override PartName="/xl/workbook.xml" ContentType="{mime}.sheet.main+xml"/>
        <Override PartName="/xl/styles.xml" ContentType="{mime}.styles+xml"/>
        <Override PartName="/xl/worksheets/sheet1.xml" ContentType="{mime}.worksheet+xml"/></Types>""",
        '_rels/.rels': f"""<Relationships xmlns="{pkg}/relationships">
        <Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>""",
        'xl/workbook.xml': f"""<workbook xmlns="{MAIN}" xmlns:r="{REL}">
        <sheets><sheet name="SPEC06" sheetId="1" r:id="rId1"/></sheets></workbook>""",
        'xl/_rels/workbook.xml.rels': f"""<Relationships xmlns="{pkg}/relationships">
        <Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/>
        <Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/></Relationships>""",
        'xl/styles.xml': styles, 'xl/worksheets/sheet1.xml': sheet,
    }
    if notes:
        parts.update(_comments(notes, pkg))
    with ZipFile(path, 'w') as book:
        for name, xml in parts.items():
            book.writestr(ZipInfo(name), xml, compress_type=ZIP_DEFLATED)


def plot(source, out_png=None, out_xlsx=None, out_md=None, out_lake_html=None):
    paths = [Path(p).resolve() for p in (out_png, out_xlsx, out_md, out_lake_html) if p]
    # Distinct path strings may still alias the input or another output via hard links.
    files = [Path(source).resolve(), *paths]
    if not paths or len(set(files)) != len(files) or any(
            p.samefile(q) for i, p in enumerate(files) if p.exists() for q in files[:i] if q.exists()):
        raise ValueError('Specify at least one output and use distinct input/output paths')
    if any(path.is_dir() for path in paths):
        raise ValueError('Expected output file paths, got a directory')
    chart = Chart(json.loads(Path(source).read_text(encoding='utf-8-sig')))
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
    if out_png:
        render_png(chart, out_png)
    if out_xlsx:
        render_xlsx(chart, out_xlsx)
    if out_md:
        Path(out_md).write_text(chart.markdown(out_png, out_xlsx, out_lake_html), encoding='utf-8')
    if out_lake_html:
        Path(out_lake_html).write_text(chart.lake_html(), encoding='utf-8')
    return {'measurements': len(chart.rows) - 3, 'full': chart.full, 'outputs': list(map(str, paths))}
