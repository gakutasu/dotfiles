import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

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
@page {{ size: A4; margin: 15mm }} body {{ margin: 0; font: 16px "BIZ UDPGothic", "DejaVu Sans" }}
</style><p style="color:#222">Readable text</p>{extra}"""


@unittest.skipIf(measure is None, 'needs numpy and Pillow')
class JudgeTest(unittest.TestCase):

    def page(self, back: str = '#ffffff', **kw: object) -> 'measure.Page':
        text = {'text': 'abc', 'box': (10, 10, 60, 20), 'size': 12, 'bold': False, 'color': (0, 0, 0), **kw}
        return measure.Page('p', Image.new('RGB', (100, 50), back), [measure.Text(**text)])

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

    def test_faint_text_fails_and_large_text_may_be_fainter(self) -> None:
        grey = (130, 130, 130)
        self.assertIn('文字が薄い', measure.judge(self.page(color=grey), 'pdf')[0][0])
        self.assertEqual(measure.judge(self.page(color=grey, size=20), 'pdf'), ([], []))

    def test_invisible_text_fails(self) -> None:
        self.assertIn('文字が薄い: 1.0:1', measure.judge(self.page(color=(255, 255, 255)), 'pdf')[0][0])

    def test_transparent_text_is_blended_with_its_background(self) -> None:
        self.assertTrue(measure.judge(self.page(alpha=.3), 'pdf')[0])

    def test_text_outside_the_image_does_not_crash(self) -> None:
        self.assertEqual(measure.judge(self.page(box=(500, 500, 10, 10)), 'pdf'), ([], []))

    def test_local_links(self) -> None:
        for url in ('http://localhost:8765/', 'http://127.0.0.1/a', 'http://192.168.3.100/', 'http://nas/x'):
            self.assertTrue(measure.is_local(url), url)
        self.assertFalse(measure.is_local('https://design.digital.go.jp/dads/'))


@unittest.skipIf(measure is None or not all(map(shutil.which, ('google-chrome', 'node', 'pdftohtml'))),
                 'needs Chrome, Node and poppler')
class CommandTest(unittest.TestCase):

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_on(self, kind: str, extra: str, *options: str) -> tuple[int, str]:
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
        r = subprocess.run([sys.executable, SCRIPT, kind, target, '--no-links', *options],
                           capture_output=True,
                           text=True,
                           timeout=90,
                           check=False)
        return r.returncode, r.stdout + r.stderr

    def test_web(self) -> None:
        self.assertEqual(self.run_on('web', '')[0], 0)
        code, out = self.run_on(
            'web', '<button style="height:30px;width:80px">Go</button><p style="font-size:11px">tiny</p>'
            '<div style="width:900px">wide</div><img src="none.png">')
        self.assertEqual(code, 1)
        for part in ('80×30px「Go」', '11px が 1 か所', '横にはみ出す: 中身の幅 900px', 'none.png'):
            self.assertIn(part, out)

    def test_pdf(self) -> None:
        self.assertEqual(self.run_on('pdf', '')[0], 0)
        code, out = self.run_on('pdf', '<p style="font-size:9pt">tiny</p><p style="color:#bbb">faint</p>', '--views',
                                str(self.dir / 'v'))
        self.assertEqual(code, 1)
        self.assertRegex(out, r'9\.\dpt が 1 か所「tiny」')
        self.assertIn('「faint」', out)
        self.assertTrue((self.dir / 'v/01.png').exists())

    def test_nothing_to_measure_is_not_a_pass(self) -> None:
        self.assertEqual(self.run_on('web', '<style>p{display:none}</style>')[0], 2)


if __name__ == '__main__':
    unittest.main()
