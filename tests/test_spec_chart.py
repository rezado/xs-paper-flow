"""Regression tests for the offline plotting command."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from xs_paper_flow.spec_chart import Chart, PROGRAMS, GREEN, RED, YELLOW, check_glyph


class SpecChartTest(unittest.TestCase):
    def test_full_order_units_and_geomean(self):
        data = {'metric': 'ipc', 'rows': [
            dict(name=n[4:].lower(), base=2, opt=4 if n.startswith('400') else 2)
            for n in reversed(PROGRAMS)]}
        chart = Chart(data)
        self.assertTrue(chart.full)
        self.assertEqual([r.name for r in chart.rows if not r.summary], PROGRAMS)
        self.assertAlmostEqual(chart.rows[12].opt, 2 * 2 ** (1/12))
        self.assertAlmostEqual(chart.rows[-1].delta, 100 * (2 ** (1/29) - 1))
        self.assertEqual(chart.rows[12].name, 'SPECint2006 (IPC):')
        self.assertEqual(chart.rows[-1].name, 'SPEC2006 (IPC)')
        self.assertNotIn('xychart-beta', chart.markdown())
        self.assertNotIn('/GHz', chart.markdown())

    def test_signed_delta_and_missing_group(self):
        c = Chart(dict(rows=[dict(name='mcf', delta_pct=-.0012)]))
        self.assertEqual(c.cells(c.rows[0]), ['429.mcf', '—', '—', '-0.00%'])
        self.assertIsNone(c.rows[2].delta)
        self.assertFalse(c.full)
        self.assertIn('Geomean', c.markdown())
        self.assertIn('-0.0012%', c.markdown())
        self.assertLess(c.lo, 0)
        self.assertGreater(c.hi, 0)

    def test_score_and_rounding(self):
        c = Chart(dict(metric='score', rows=[dict(name='gcc', base=12, opt=12.001)],
                       summaries={'INT': dict(base=12, opt=12.0011)}))
        self.assertIn('/GHz', c.markdown())
        self.assertAlmostEqual(c.rows[1].opt, 12.0011)
        zero = Chart(dict(rows=[dict(name='gcc', delta_pct=0)]))
        self.assertLess(zero.lo, 0)
        self.assertGreater(zero.hi, 0)

    def test_full_book_formulas_and_styles(self):
        from io import BytesIO
        from xs_paper_flow.spec_chart import render_xlsx
        c = Chart(dict(metric='score', platform='RTL GSIM', scope='SPEC06-1.0c',
                       points=1094, precision=5,
                       rows=[dict(name=n, base=2, opt=3) for n in PROGRAMS]))
        stream = BytesIO()
        render_xlsx(c, stream)
        with ZipFile(stream) as z:
            doc = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
            styles = ET.fromstring(z.read('xl/styles.xml'))
            self.assertNotIn('xl/comments1.xml', z.namelist())
        cells = {v.get('r'): v for v in doc.findall('.//{*}c')}
        self.assertEqual(cells['A1'].findtext('{*}is/{*}t'), 'RTL GSIM · SPEC06-1.0c (1,094 pts)')
        self.assertEqual(doc.find('.//{*}mergeCell').get('ref'), 'A1:D1')
        self.assertEqual(doc.find('.//{*}conditionalFormatting').get('sqref'), 'D4:D35')
        self.assertEqual(doc.find('.//{*}sqref').text, 'D4:D35')
        self.assertEqual(doc.find('.//{*}axisColor').get('rgb'), 'FF808080')
        self.assertEqual(doc.find('.//{*}dataBar/{*}color').get('rgb'), 'FF92D050')
        self.assertEqual(doc.find('.//{*}negativeFillColor').get('rgb'), 'FFFF555A')
        self.assertEqual(len(doc.findall('.//{*}row')), 35)
        formats = {e.get('numFmtId'): e.get('formatCode') for e in styles.find('{*}numFmts')}
        for name, cell in cells.items():
            col, n = name[0], int(name[1:])
            style = styles.find('{*}cellXfs')[int(cell.get('s'))]
            fill = styles.find('{*}fills')[int(style.get('fillId'))]
            actual = fill.find('.//{*}fgColor').get('rgb')
            expected = ('D1D1D1' if n == 1 else 'D8D8D8' if name == 'B2' else 'D9EAF7' if n < 4
                        else 'FFFF00' if n in (16, 34, 35) else 'FFFFFF')
            self.assertEqual(actual, 'FF' + expected, name)
            if n >= 4 and col != 'A':
                self.assertEqual(formats[style.get('numFmtId')], '0.00%' if col == 'D' else '0.000')
                self.assertEqual(style.find('{*}alignment').get('horizontal'), 'right')
            if n >= 4 and col == 'D':
                self.assertEqual(cell.findtext('{*}f'), f'C{n}/B{n}-1')
                self.assertAlmostEqual(float(cell.findtext('{*}v')), .5)
        for col in 'BC':
            for i, ref in [(16, 'X4:X15'), (34, 'X17:X33'), (35, 'X4:X15,X17:X33')]:
                formula = cells[f'{col}{i}'].findtext('{*}f')
                self.assertEqual(formula, 'GEOMEAN(' + ref.replace('X', col) + ')')

    def test_authoritative_values_and_notes(self):
        from io import BytesIO
        from xs_paper_flow.spec_chart import render_xlsx
        c = Chart(dict(metric='score', rows=[
            dict(name='gcc', base=23.962, opt=23.959, delta_pct=-.011),
            dict(name='mcf', base=12, opt=12)],
            summaries={'INT': dict(base=16, opt=15.999, weighted=True)}))
        stream = BytesIO()
        render_xlsx(c, stream)
        with ZipFile(stream) as z:
            for part in z.namelist():
                ET.fromstring(z.read(part))
            doc = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
            notes = ET.fromstring(z.read('xl/comments1.xml'))
        cells = {v.get('r'): v for v in doc.findall('.//{*}c')}
        self.assertEqual(cells['B6'].findtext('{*}v'), '16')
        self.assertIsNone(cells['B6'].find('{*}f'))
        self.assertIn('C4/B4-1', cells['D4'].findtext('{*}f'))
        self.assertAlmostEqual(float(cells['D4'].findtext('{*}v')), -.00011)
        self.assertEqual(cells['D6'].findtext('{*}f'), 'C6/B6-1')
        self.assertIsNone(cells['D7'].find('{*}f'))
        self.assertEqual(cells['B8'].findtext('{*}f'), 'GEOMEAN(B4:B5)')
        self.assertTrue({'B6', 'C6', 'D4'} <= {n.get('ref') for n in notes.findall('.//{*}comment')})

    def test_lake_and_markdown(self):
        chart = Chart(dict(metric='ipc', baseline='A & B', candidate='C', base_ref='123',
                           rows=[dict(name=n, base=2, opt=1 if i == 0 else 3 if i == 1 else 2)
                                 for i, n in enumerate(PROGRAMS)]))
        lake = chart.lake_html()
        self.assertIn('A &amp; B', lake)
        table = ET.fromstring(lake)
        rows = table.findall('tbody/tr')
        self.assertEqual(len(rows), 35)
        self.assertEqual(rows[0][0].get('colspan'), '4')
        self.assertIn('#D1D1D1', rows[0][0].get('style'))
        self.assertIn('#D8D8D8', rows[1][1].get('style'))
        self.assertIn('#D9EAF7', rows[2][1].get('style'))
        for i in (15, 33, 34):
            for cell in rows[i]:
                self.assertIn('#FFFF00', cell.get('style'))
                self.assertIsNotNone(cell.find('.//strong'))
        for i, color, value in [(3, '#FF555A', '-50.00%'), (4, '#92D050', '50.00%')]:
            d = rows[i][3]
            style = ET.tostring(d, encoding='unicode')
            self.assertEqual(d.findtext('p/strong'), value)
            self.assertEqual(style.index(color) < style.index('dashed'), i == 3)
        md = chart.markdown()
        self.assertEqual(md.count('SPEC06_EXCEL_TABLE_START'), 1)
        self.assertEqual(md.count('SPEC06_EXCEL_TABLE_END'), 1)
        self.assertEqual(md.count('| --- |'), 1)
        self.assertIn('🟥┊⬜', md)
        self.assertIn('⬜┊🟩', md)
        self.assertIn('**-50.0000%**', md)
        self.assertNotIn('mermaid', md)
        self.assertEqual([len(line.split('|')) for line in md.splitlines() if line.startswith('|')],
                         [6] * 35)

    def test_bad_inputs(self):
        r = dict(name='gcc', delta_pct=1)
        for data in [dict(rows=[]), dict(rows=[r, dict(r, name='403.gcc')]),
                     dict(rows=[dict(r, name='401.gcc')]), dict(rows=[dict(r, base=2)]),
                     dict(rows=[dict(r, delta_pct=float('nan'))]), dict(rows=[r], metric='score'),
                     dict(rows=[r], candidate='Bad|Table'), dict(rows=[r], points=0),
                     dict(rows=[dict(r, base=1, opt=2)], metric='ipc'),
                     dict(rows=[r], summaries={'FP': dict(delta_pct=2)}),
                     dict(rows=[r], summaries={'Total': dict(delta_pct=-1)})]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                Chart(data)

    def test_reject_input_aliases_before_rendering(self):
        from xs_paper_flow.spec_chart import plot
        with TemporaryDirectory(dir=Path.home()/'.tmp') as scratch:
            root = Path(scratch)
            source = root/'source.json'
            source.write_text('{"rows":[{"name":"gcc","delta_pct":1}]}')
            alias = root/'alias.md'
            alias.hardlink_to(source)
            with self.assertRaises(ValueError):
                plot(source, out_md=alias)
            with self.assertRaises(ValueError):
                plot(source, out_md=root/'spec.md', out_lake_html=root)
            self.assertFalse((root/'spec.md').exists())
            self.assertEqual(json.loads(source.read_text())['rows'][0]['name'], 'gcc')

    def test_slice_scope_and_error_are_not_suite_speedup(self):
        c = Chart(dict(metric='score_error', rows=[
            dict(name='gcc', slice='a', base=2, opt=2.1),
            dict(name='gcc', slice='b', base=2, opt=2.2)]))
        self.assertIn('切片子集', c.markdown())
        self.assertIn('估计误差', c.markdown())
        self.assertFalse(c.full)
        with self.assertRaisesRegex(ValueError, 'mix'):
            Chart(dict(rows=[dict(name='gcc', slice='a', delta_pct=1),
                             dict(name='mcf', delta_pct=1)]))

    def test_cli_offline_and_outputs(self):
        from PIL import Image
        with TemporaryDirectory(dir=Path.home()/'.tmp') as scratch:
            root = Path(scratch)
            inp, png, book, md, lake = (root / ('test.' + ext) for ext in ('json', 'png', 'xlsx', 'md', 'html'))
            inp.write_text(json.dumps(dict(platform='RTL', candidate='短窗对照', rows=[
                dict(name='gcc', slice='gcc/12', delta_pct=-.002),
                dict(name='gcc', slice='gcc/23', delta_pct=13.55)])))
            cmd = [sys.executable, str(ROOT/'scripts/xpf'), '--home', str(root/'unused'),
                   'plot-spec', str(inp)]
            subprocess.run(cmd + ['--out-md', md, '--out-xlsx', book, '--out-png', png, '--out-lake-html', lake],
                           check=True, capture_output=True)
            self.assertFalse((root/'unused').exists())
            self.assertIn('RTL', md.read_text())
            self.assertNotIn('xychart-beta', md.read_text())
            self.assertIn(str(lake), md.read_text())
            self.assertEqual(len(ET.parse(lake).findall('.//tr')), 8)
            self.assertEqual(subprocess.run(cmd + ['--out-lake-html', md, '--out-md', md],
                                            capture_output=True).returncode, 2)
            self.assertNotIn('![', md.read_text())
            with Image.open(png) as img:
                self.assertEqual(img.width, 1896)
                colors = {c for n, c in img.getcolors(1 << 20)}
                for color in [GREEN, RED, YELLOW, '#D1D1D1', '#D9EAF7', '#D8D8D8', '#808080']:
                    self.assertIn(tuple(bytes.fromhex(color[1:])), colors)
            with ZipFile(book) as z:
                for part in z.namelist():
                    ET.fromstring(z.read(part))
                sheet = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
                self.assertEqual(sheet.find('.//{*}mergeCell').get('ref'), 'A1:D1')
                self.assertEqual(sheet.find('.//{*}negativeFillColor').get('rgb'), 'FFFF555A')
                self.assertAlmostEqual(float(sheet.find('.//{*}c[@r="D4"]/{*}v').text), -.00002)
            with self.assertRaises(ValueError):
                check_glyph(True, '\U0010fffe')
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
