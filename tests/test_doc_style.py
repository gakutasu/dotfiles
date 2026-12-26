import importlib.util
import io
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

SCRIPT = Path(__file__).resolve().parents[1] / '.claude/skills/doc-style/measure.py'

try:
    from PIL import Image
    spec = importlib.util.spec_from_file_location('doc_style_measure', SCRIPT)
    measure = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = measure
    spec.loader.exec_module(measure)
except ImportError:
    measure = None

PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>
@page {{ size: A4; margin: 15mm }} body {{ margin: 0; font: 16px "DejaVu Sans" }}
</style><p style="color:#222">Readable text</p>{extra}"""


@unittest.skipIf(measure is None, 'needs numpy and Pillow')
class JudgeTest(unittest.TestCase):

    def page(self, back: str = '#ffffff', **kw: object) -> 'measure.Page':
        text = {'text': 'abc', 'boxes': [(10, 10, 60, 20)], 'size': 12, 'bold': False, 'color': (0, 0, 0), **kw}
        image = Image.new('RGB', (100, 50), back)
        ink = tuple(round(255 + text.get('alpha', 1) * (c - 255)) for c in text['color'])
        for x, y, _, _ in text['boxes']:
            image.paste(ink, (x + 5, y + 2, x + 20, y + 8))
        return measure.Page('p', image, [measure.Text(**text)])

    def test_contrast_of_black_and_white(self) -> None:
        self.assertAlmostEqual(measure.contrast((0, 0, 0), (255, 255, 255)), 21)

    def test_text_at_the_limit_passes(self) -> None:
        self.assertEqual(measure.judge(self.page(), 'pdf'), ([], []))

    def test_small_text_fails_but_ruby_does_not(self) -> None:
        self.assertIn('文字が小さい', measure.judge(self.page(size=10), 'pdf')[0][0])
        self.assertEqual(measure.judge(self.page(size=6, ruby=True), 'pdf'), ([], []))

    def test_a_guessed_size_is_only_a_question(self) -> None:
        bad, look = measure.judge(self.page(size=10, unsure=True), 'pdf')
        self.assertEqual((len(bad), len(look)), (0, 1))

    def test_slide_text_below_24_is_a_question(self) -> None:
        bad, look = measure.judge(self.page(size=16), 'slides')
        self.assertEqual((len(bad), len(look)), (0, 1))

    def test_faint_text_fails_in_every_size(self) -> None:
        for kw in ({}, {'size': 20}, {'size': 6, 'ruby': True}):
            self.assertIn('文字が薄い', measure.judge(self.page(color=(130, 130, 130), **kw), 'pdf')[0][0])

    def test_every_line_is_looked_at(self) -> None:
        page = self.page(boxes=[(10, 5, 60, 10), (10, 30, 60, 10)])
        page.image.paste('#333333', (0, 25, 100, 50))
        self.assertIn('文字が薄い', measure.judge(page, 'pdf')[0][0])

    def test_only_hiragana_above_kanji_is_ruby(self) -> None:
        small = measure.Text('はいすいこう', [(10, 10, 30, 6)], 6, False, (0, 0, 0))
        kanji = measure.Text('排水溝', [(10, 16, 30, 14)], 12, False, (0, 0, 0))
        self.assertTrue(measure.is_ruby(small, [small, kanji]))
        self.assertFalse(measure.is_ruby(small, [small]))

    def test_invisible_text_fails(self) -> None:
        self.assertIn('文字が薄い: 1.00:1', measure.judge(self.page(color=(255, 255, 255)), 'pdf')[0][0])

    def test_transparent_text_is_blended_with_its_background(self) -> None:
        self.assertTrue(measure.judge(self.page(alpha=.3), 'pdf')[0])

    def test_text_outside_the_image_does_not_crash(self) -> None:
        self.assertEqual(measure.judge(self.page(boxes=[(500, 500, 10, 10)]), 'pdf'), ([], []))

    def test_local_links(self) -> None:
        for url in ('file:///home/a.pdf', 'http://localhost:8765/', 'http://127.0.0.1/a', 'http://192.168.3.100/',
                    'http://nas/x'):
            self.assertTrue(measure.is_local(url), url)
        self.assertFalse(measure.is_local('https://example.com/'))

    def test_a_background_close_to_the_text_is_a_question(self) -> None:
        page = self.page(back='#000000', color=(255, 255, 255))
        page.image.paste('#ffffff', (0, 0, 45, 50))
        bad, look = measure.judge(page, 'pdf')
        self.assertEqual(bad, [])
        self.assertIn('背景が一色でない', look[0])

    def test_links(self) -> None:
        url = 'https://example.com/資料'

        def answer(code: int) -> urllib.error.HTTPError:
            return urllib.error.HTTPError(url, code, '', None, io.BytesIO())

        with mock.patch('urllib.request.urlopen') as urlopen:
            self.assertIsNone(measure.check_link((url, url)))
            self.assertTrue(urlopen.call_args[0][0].full_url.isascii())
            self.assertIsNone(measure.check_link(('help.html', 'http://localhost:1/help.html')))
            for bad in (('http://localhost:1/', 'http://localhost:1/'), ('http://[x', None), ('http://[x',
                                                                                              'http://[x')):
                self.assertTrue(measure.check_link(bad)[0], bad)
            for error, certain in ((answer(404), True), (answer(403), False), (urllib.error.URLError('no'), False)):
                urlopen.side_effect = error
                self.assertIs(measure.check_link((url, url))[0], certain)


@unittest.skipIf(measure is None or not all(map(shutil.which, ('google-chrome', 'node', 'pdftohtml'))),
                 'needs Chrome, Node and poppler')
class CommandTest(unittest.TestCase):

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_on(self, kind: str, extra: str, *options: str, at: str = '') -> tuple[int, str]:
        html = self.dir / 'page.html'
        html.write_text(PAGE.format(extra=extra), encoding='utf-8')
        target = html
        if kind == 'pdf':
            target = self.dir / 'page.pdf'
            subprocess.run([
                'google-chrome', '--headless=new', '--no-pdf-header-footer', f'--user-data-dir={self.dir}/chrome',
                f'--print-to-pdf={target}',
                html.as_uri()
            ],
                           check=True,
                           capture_output=True,
                           timeout=60)
        r = subprocess.run([sys.executable, SCRIPT, kind, f'{target}{at}', '--no-links', *options],
                           capture_output=True,
                           text=True,
                           timeout=90,
                           check=False)
        return r.returncode, r.stdout + r.stderr

    def test_web(self) -> None:
        self.assertEqual(self.run_on('web', '')[0], 0)
        fine = '<button style="height:24px;width:24px;padding:0">Go</button><p style="font-size:13px">note</p>'
        code, out = self.run_on('web', fine + '<div style="width:320px">wide</div>')
        self.assertEqual(code, 0, out)
        self.assertIn('補足の字か: 13px', out)
        code, out = self.run_on(
            'web', '<button style="height:20px;width:80px">Go</button><p style="font-size:12.9px">tiny</p>'
            '<div style="width:322px">wide</div><img src="none.png">')
        self.assertEqual(code, 1)
        for part in ('80×20px「Go」', '12.9px が 1 か所', '横にはみ出す: 中身の幅 322px', 'none.png'):
            self.assertIn(part, out)

    def test_places_to_press(self) -> None:
        code, out = self.run_on(
            'web', """<p>A sentence with <a href="https://example.com/">a link</a> in it.</p>
            <p style="line-height:24px"><a href="https://example.com/">Line</a></p>
            <p style="line-height:14px;font-size:13px"><a href="https://example.com/">Menu</a></p>
            <button style="width:23px;height:40px;padding:0">b</button><button disabled>Off</button>
            <input id="i" type="checkbox" style="width:30px;height:10px" aria-label="Both">
            <label for="i" style="display:block;width:10px;height:30px;overflow:hidden">x</label>""")
        self.assertEqual(code, 1)
        for part in ('px「Menu」', '23×40px「b」', '30×10px「Both」', '「Off」（押せない部品）'):
            self.assertIn(part, out)
        for part in ('「a link」', '「Line」', 'px「Off」'):
            self.assertNotIn(part, out)

    def test_dark_look(self) -> None:
        self.assertNotIn('暗い表示', self.run_on('web', '')[1])
        code, out = self.run_on(
            'web', '<style>@media(prefers-color-scheme:dark){body{background:#000}}</style><p>also here</p>')
        self.assertEqual(code, 1)
        light, dark = out.split('、暗い表示')
        self.assertNotIn('文字が薄い', light)
        self.assertIn('文字が薄い', dark)

    def test_a_control_without_a_size_does_not_crash(self) -> None:
        self.assertEqual(self.run_on('web', '<button style="width:0;padding:0;border:0"></button>')[0], 0)

    def test_slides(self) -> None:
        slides = """<style>p{display:none}section{position:absolute;left:40px;font-size:40px}</style><script>
          const k = Math.min(3, parseInt(location.hash.slice(1)) || 1);
          document.write(["<section style='top:40px'>one</section>",
            "<section style='top:40px;font-size:15px'>two</section>",
            "<section style='top:840px;line-height:50px'>above<br><span>first line<br>under</span></section>"][k - 1]);
        </script>"""
        code, out = self.run_on('slides', slides, '-n', '4', at='#1')
        short = self.run_on('slides', slides, '-n', '2')[1]
        self.assertEqual(code, 1)
        first, second, third, fourth = re.split(r'\n(?=\d 枚目)', out)
        self.assertIn('問題なし', first)
        self.assertIn('文字が小さい: 9.0pt', second)
        self.assertIn('画面からはみ出す', third)
        self.assertIn('3 枚目と同じ中身', fourth)
        self.assertNotIn('測っていないスライド', out)
        self.assertIn('2 枚より後にも', short)

    def slides(self, *bodies: str) -> list[str]:
        """Return what the command says about each body, all in one run of Chrome."""
        page = """<style>p{display:none}body>*{position:absolute;left:0;width:900px;font-size:40px}
            i{position:absolute;background:#ffc}</style>"""
        page += ''.join(f'<template>{body}</template>' for body in bodies)
        page += """<script>const all = document.querySelectorAll("template"), n = parseInt(location.hash.slice(1));
            document.body.append(all[Math.min(n, all.length) - 1].content.cloneNode(true));</script>"""
        out = self.run_on('slides', page, '-n', str(len(bodies)))[1]
        return re.split(r'\n?\d+ 枚目: ', out)[1:]

    def test_hidden_text(self) -> None:
        cases = (
            ('<div>words</div><div style="background:#ffc">a note</div>', '「words」が「a note」に隠れている'),
            ('<div>own words<i style="inset:0"></i></div>', '「own words」が「i」に隠れている'),
            ('<div>words</div><i style="left:0;height:50px;pointer-events:none"></i>', '「words」が「i」に隠れている'),
            ('<div>a long line of words</div><i style="left:110px;width:70px;height:50px"></i>', '「i」に隠れている'),
            ('<svg><linearGradient id="g"><stop stop-color="red"/></linearGradient><text y="40">label</text>'
             '<rect width="300" height="60" fill="url(#g)"/></svg>', '「label」が「rect」に隠れている'),
        )
        for (body, line), out in zip(cases, self.slides(*(body for body, _ in cases)), strict=True):
            self.assertIn(line, out.split('要確認')[0], body)

    def test_places_to_look_at(self) -> None:
        cases = (
            ('<div>words</div><canvas height="60"></canvas>', '「words」が「canvas」に隠れているかもしれない'),
            ('<svg aria-label="chart"></svg><div style="background:red">tip</div>', '「chart」が「tip」に隠れている'),
            ('<div>table</div><div style="top:10px">page</div>', '「table」が「page」と重なっている'),
            ('<svg><text y="40">one</text><text y="42" x="9">two</text></svg>', '「one」が「two」と重なっている'),
        )
        for (body, line), out in zip(cases, self.slides(*(body for body, _ in cases)), strict=True):
            self.assertIn(line, out, body)
            self.assertNotIn('NG', out, body)

    def test_free_text(self) -> None:
        rows = ''.join(f'<div style="background:#ffc">row {n}</div>' for n in range(4))
        bodies = (
            f'<div style="line-height:1.2">{rows}</div>',
            '<div>words</div><div style="height:60px"></div>',
            '<div>words</div><canvas height="60" style="opacity:0"></canvas>',
            '<svg><text y="40">upper</text><text y="80">lower</text></svg>',
            '<div style="height:60px;background:#ffc"></div><div style="pointer-events:none">label</div>',
        )
        for body, out in zip(bodies, self.slides(*bodies), strict=True):
            self.assertNotRegex(out, '隠れている|重なっている', body)

    def test_what_the_page_hides(self) -> None:
        code, out = self.run_on(
            'web', """<div style="height:3000px"></div><p id="late" style="opacity:0;font-size:10px">late</p>
            <p style="transform:rotate(90deg);width:200px;font-size:9px">turned</p>
            <div style="background:#000">
              <span style="position:absolute;width:1px;height:1px;overflow:hidden">reader</span></div>
            <p style="background:linear-gradient(#000,#333);background-clip:text;color:transparent">gradient</p>
            <iframe srcdoc="x"></iframe><script>new IntersectionObserver(([e]) => {
              if (e.isIntersecting) late.style.opacity = 1; }).observe(late); alert(1);</script>""")
        self.assertEqual(code, 1)
        self.assertIn('10px が 1 か所「late」', out)
        self.assertIn('9px が 1 か所「turned」', out)
        self.assertIn('「gradient」（グラデーションの文字）', out)
        self.assertIn('測っていない: iframe 1 件', out)
        self.assertNotIn('「reader」', out)

    def test_faded_text_in_a_pdf(self) -> None:
        code, out = self.run_on('pdf',
                                '<p style="color:#0004">colour</p><p style="opacity:.25;font-size:30px">group</p>')
        self.assertEqual(code, 1)
        self.assertIn('「colour」', out)
        self.assertIn('「group」（指定の色より薄く描かれている）', out)

    def test_pdf(self) -> None:
        self.assertEqual(self.run_on('pdf', '')[0], 0)
        code, out = self.run_on('pdf', '<p style="font-size:9pt">tiny</p><p style="color:#bbb">faint</p>', '--views',
                                str(self.dir / 'v'))
        self.assertEqual(code, 1)
        self.assertRegex(out, r'9\.\dpt が 1 か所「tiny」')
        self.assertIn('「faint」', out)
        for name in ('view-01-01.png', 'page-01.png'):
            self.assertTrue((self.dir / 'v' / name).exists())

    def test_nothing_to_measure_is_not_a_pass(self) -> None:
        self.assertEqual(self.run_on('web', '<style>p{display:none}</style>')[0], 2)


@unittest.skipIf(
    not all(map(shutil.which, ('ffmpeg', 'google-chrome', 'node'))) or measure is None or
    not importlib.util.find_spec('fontTools') or
    not Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc').exists(),
    'needs Chrome, Node, ffmpeg, fontTools and Noto Sans CJK')
class SlideTemplateTest(unittest.TestCase):

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.deck = Path(shutil.copytree(SCRIPT.parent / 'slide', self.dir / 'deck'))
        self.out = self.dir / 'out.html'

    def build(self, body: str) -> subprocess.CompletedProcess:
        page = self.deck / 'index.html'
        page.write_text(page.read_text().replace('</table></div>', f'</table>{body}</div>'))
        return subprocess.run([sys.executable, self.deck / 'build.py', page, self.out],
                              capture_output=True,
                              text=True,
                              check=False)

    def movie(self, name: str, rate: int) -> None:
        subprocess.run([
            'ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', f'color=red:s=640x360:d=2:r={rate}', self.deck / name
        ],
                       check=True)

    def test_the_template_becomes_one_file_that_passes(self) -> None:
        self.movie('a.mp4', 10)
        self.movie('slow.mp4', 1)
        Image.new('RGB', (32, 18), 'blue').save(self.deck / 'b.png')
        r = self.build("""<video src="a.mp4" class="x" width="160" muted loop aria-label="movie"></video>
            <video muted><source src='slow.mp4'></video><img src='b.png' alt="picture"><!-- <img src="secret.png"> -->
            <svg width="40" height="20"><image href="b.png" width="32" height="18"/></svg>
            <i style="background:url(b.png)"></i>""")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.out.read_text()
        for outside in ('src="a.mp4', 'slow.mp4', 'b.png', 'secret', '<!--'):
            self.assertNotIn(outside, text)
        self.assertRegex(text, r'<img class="still x" width="160" src="data:image/jpeg[^>]* alt="movie">')
        shutil.rmtree(self.deck)
        r = subprocess.run([sys.executable, SCRIPT, 'slides', self.out, '-n', '5', '--no-links'],
                           capture_output=True,
                           text=True,
                           timeout=90,
                           check=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_what_stays_outside_is_an_error(self) -> None:
        r = self.build('<img src="https://example.com/a.png"><iframe src="b.html"></iframe>')
        self.assertEqual(r.returncode, 1)
        self.assertIn('https://example.com/a.png\n  b.html', r.stderr)
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
