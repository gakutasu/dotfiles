#!/usr/bin/env python3
"""Measures a finished document: text sizes, contrast, overflow, control sizes, links.

  measure.py pdf    <file.pdf>              A4 and other printed matter
  measure.py slides <file.pdf>              slides exported to PDF
  measure.py slides <url|file.html> -n 15   HTML slides that open slide k at #k
  measure.py web    <url|file.html>         a page, at 1280 and 390 px

  --views DIR   also writes each page as seen in grey and with P and D type colour vision
  --no-links    does not open the external links

Exit code: 0 nothing is against the rules, 1 something is, 2 it could not be measured.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import field
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import numpy as np
from numpy.typing import ArrayLike
from PIL import Image

HERE = Path(__file__).resolve().parent
# kind: (unit, not below this, below this only for notes and lists)
SIZES = {'pdf': ('pt', 12, 12), 'slides': ('pt', 12, 24), 'web': ('px', 14, 16)}
SLIDE_WIDTH_PT = 960  # 13.333 in, the width of a 16:9 slide in PowerPoint
TARGET_PX = 44
ZOOM = 3  # pdftohtml rounds to whole numbers and goes no further than 3
PLAY = {'pdf': .34, 'slides': .34, 'web': .1}  # from that rounding
DPI = 144
# Machado et al. 2009, severity 1.0, on linear RGB
VISION = {
    'P': [[.152286, 1.052583, -.204868], [.114503, .786281, .099216], [-.003882, -.048116, 1.051998]],
    'D': [[.367322, .860646, -.227968], [.280085, .672501, .047413], [-.011820, .042940, .968881]],
}


@dataclass
class Text:
    text: str
    box: tuple[float, float, float, float]  # x, y, width, height in pixels of the image
    size: float  # in the unit of the kind
    bold: bool
    color: tuple[int, int, int]
    alpha: float = 1
    ruby: bool = False
    unsure: bool = False  # the size may be read too small


@dataclass
class Page:
    name: str
    image: Image.Image
    texts: list[Text]
    controls: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def linear(rgb: ArrayLike) -> np.ndarray:
    c = np.asarray(rgb, float) / 255
    return np.where(c <= .04045, c / 12.92, ((c + .055) / 1.055)**2.4)


def contrast(a: ArrayLike, b: ArrayLike) -> float:
    hi, lo = sorted((float(linear(c) @ [.2126, .7152, .0722]) for c in (a, b)), reverse=True)
    return (hi + .05) / (lo + .05)


def seen_as(image: Image.Image, kind: str) -> Image.Image:
    if kind == 'grey':
        return image.convert('L').convert('RGB')
    c = np.clip(linear(np.asarray(image)) @ np.array(VISION[kind]).T, 0, 1)
    return Image.fromarray(
        (np.where(c <= .0031308, c * 12.92, 1.055 * c**(1 / 2.4) - .055) * 255).round().astype('uint8'))


def background(image: Image.Image, box: tuple[float, float, float, float],
               ink: ArrayLike) -> tuple[tuple[int, int, int], float] | None:
    """Return the commonest colour around a text and its share of the area."""
    x, y, w, h = box
    left, top, right, bottom = max(0,
                                   round(x) - 2), max(0, round(y)), min(image.width,
                                                                        round(x + w) + 2), min(
                                                                            image.height, round(y + h))
    if right <= left or bottom <= top:
        return None
    area = image.crop((left, top, right, bottom))
    colours, counts = np.unique(np.asarray(area).reshape(-1, 3), axis=0, return_counts=True)
    order = counts.argsort()[::-1]
    best = order[0]
    # A solid mark such as ■ covers most of its own box
    if contrast(colours[best], ink) < 1.1:
        best = next((i for i in order[1:20] if counts[i] > .1 * counts.sum() and contrast(colours[i], ink) > 1.5),
                    best)
    return tuple(int(v) for v in colours[best]), 1.0 if best != order[0] else counts[best] / counts.sum()


def type3_fonts(file: str) -> set[str]:
    """Names of the fonts whose sizes pdftohtml guesses from the glyphs."""
    rows = subprocess.run(['pdffonts', file], check=True, capture_output=True, text=True).stdout.splitlines()[2:]
    return {re.split(r'[-,]', r.split()[0])[0] for r in rows if ' Type 3 ' in r}


def pdf_pages(file: str, kind: str, tmp: Path) -> list[Page]:
    xml = subprocess.run(['pdftohtml', '-xml', '-i', '-stdout', '-fontfullname', '-zoom',
                          str(ZOOM), file],
                         check=True,
                         capture_output=True).stdout
    subprocess.run(['pdftoppm', '-r', str(DPI), '-png', file, str(tmp / 'p')], check=True)
    images = sorted(tmp.glob('p-*.png'))
    # Control characters are not allowed in XML, but pdftohtml passes them on
    root = ET.fromstring(re.sub(rb'[\x00-\x08\x0b\x0c\x0e-\x1f]', b'', xml))
    fonts, pages, guessed = {}, [], type3_fonts(file)
    for node, image in zip(root.iter('page'), images, strict=True):
        fonts |= {f.get('id'): f for f in node.iter('fontspec')}
        page = Page(f'{node.get("number")} ページ', Image.open(image).convert('RGB'), [])
        width, height = float(node.get('width')), float(node.get('height'))
        px, pt = page.image.width / width, (SLIDE_WIDTH_PT / width if kind == 'slides' else 1 / ZOOM)
        for t in node.iter('text'):
            s, font = ''.join(t.itertext()).strip(), fonts[t.get('font')]
            if not s:
                continue
            x, y, w, h = (float(t.get(k)) for k in ('left', 'top', 'width', 'height'))
            colour = font.get('color').lstrip('#')[:6]
            size = float(font.get('size')) * pt
            page.texts.append(
                Text(
                    s,
                    (x * px, y * px, w * px, h * px),
                    size,
                    'bold' in font.get('family').lower() or t.find('b') is not None,
                    tuple(int(colour[i:i + 2], 16) for i in (0, 2, 4)),
                    ruby=size < 8.5 and re.fullmatch(r'[ぁ-ゖー\s]+', s) is not None,
                    # Only Japanese text comes out right in a guessed font
                    unsure=font.get('family').split('-')[0] in guessed and not re.search(r'[ぁ-ヿ一-鿿]', s)))
            if x < 0 or y < 0 or x + w > width + ZOOM or y + h > height + ZOOM:
                page.problems.append(f'紙からはみ出す: {s[:30]}')
        pages.append(page)
    return pages


def html_pages(target: str, kind: str, slides: int, tmp: Path) -> tuple[list[Page], list[str], list[str]]:
    url = target if re.match(r'https?://|file://', target) else Path(target).resolve(strict=True).as_uri()
    if kind == 'slides':
        jobs = [{'width': 1600, 'height': 900, 'hash': f'#{n}', 'fixed': True} for n in range(1, slides + 1)]
    else:
        jobs = [{'width': 1280, 'height': 900}, {'width': 390, 'height': 844}]
    run = subprocess.run(['node', HERE / 'page.mjs', url, tmp, json.dumps(jobs)],
                         capture_output=True,
                         text=True,
                         check=False)
    if run.returncode:
        raise RuntimeError(run.stderr.strip()[-600:])
    data = json.loads(run.stdout)
    pages, links = [], []
    for n, (job, p) in enumerate(zip(jobs, data['pages'], strict=True)):
        scale = SLIDE_WIDTH_PT / job['width'] if kind == 'slides' else 1
        texts = [
            Text(t['text'], (t['x'], t['y'], t['w'], t['h']), t['size'] * scale, t['bold'], tuple(t['color']),
                 t['alpha'], t['ruby']) for t in p['texts']
        ]
        page = Page(f'{n + 1} 枚目' if kind == 'slides' else f'幅 {job["width"]}px',
                    Image.open(tmp / f'{n}.png').convert('RGB'), texts)
        if kind == 'slides':
            page.problems += [
                f'画面からはみ出す: {t.text[:30]}' for t in texts
                if t.box[0] < -1 or t.box[1] < -1 or t.box[0] + t.box[2] > 1601 or t.box[1] + t.box[3] > 901
            ]
        else:
            page.controls = p['controls']
            if p['scrollWidth'] > job['width']:
                page.problems.append(f'横にはみ出す: 中身の幅 {p["scrollWidth"]}px' +
                                     ('' if p['viewport'] else '（viewport の指定が無い）'))
            if p['cut']:
                page.notes.append('長いので、濃さは上から 16000px までだけを見た')
        pages.append(page)
        links += p['links']
    return pages, links, [e.splitlines()[0][:200] for e in data['errors']]


def judge(page: Page, kind: str) -> tuple[list[str], list[str]]:
    """Return what is against the rules, and what a person or an AI has to look at."""
    unit, least, normal = SIZES[kind]
    bad, look = list(page.problems), list(page.notes)
    sizes: dict[tuple[float, bool], list[str]] = {}
    for t in page.texts:
        if t.ruby:
            continue
        if t.size < normal - PLAY[kind]:
            sizes.setdefault((round(t.size, 1), t.unsure), []).append(t.text[:16])
        found = background(page.image, t.box, t.color)
        if not found:
            continue
        back, share = found
        ink = tuple(t.alpha * c + (1 - t.alpha) * b for c, b in zip(t.color, back))
        ratio = contrast(ink, back)
        large = t.size >= (18 if unit == 'pt' else 24) or (t.bold and t.size >= (14 if unit == 'pt' else 18.66))
        if ratio < (3 if large else 4.5):
            why = '背景が一色でない' if share <= .4 else '記号だけ' if not re.search(r'\w', t.text) else ''
            line = f'文字が薄い: {ratio:.1f}:1「{t.text[:24]}」'
            (look if why else bad).append(f'{line}（{why}）' if why else line)
    for (size, unsure), texts in sorted(sizes.items()):
        what = f'{size}{unit} が {len(texts)} か所「{"」「".join(list(dict.fromkeys(texts))[:3])}」'
        if size >= least - PLAY[kind]:
            look.append(f'補足や一覧の字か: {what}')
        elif unsure:
            look.append(f'文字が小さいかもしれない（この書体は小さめに読まれる）: {what}')
        else:
            bad.append(f'文字が小さい: {what}')
    for c in page.controls:
        if min(c['w'], c['h']) < TARGET_PX - .5:
            bad.append(f'押す所が小さい: {c["w"]:.0f}×{c["h"]:.0f}px「{c["text"][:24]}」')
    return bad, look


def is_local(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ''
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return host == 'localhost' or '.' not in host


def open_link(url: str) -> str | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15):
            return None
    except urllib.error.HTTPError as e:
        return f'{e.code} {url}'
    except (OSError, ValueError) as e:
        return f'{getattr(e, "reason", e)} {url}'


def show(title: str, lines: list[str], limit: int = 12) -> None:
    counted = list(dict.fromkeys(lines))
    print(f'  {title}: {len(counted)} 件')
    for line in counted[:limit]:
        print(f'    - {line}')
    if len(counted) > limit:
        print(f'    - ほか {len(counted) - limit} 件')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('kind', choices=SIZES)
    ap.add_argument('target')
    ap.add_argument('-n', '--slides', type=int, default=0)
    ap.add_argument('--views', type=Path)
    ap.add_argument('--no-links', action='store_true')
    a = ap.parse_args()
    is_pdf = a.target.lower().endswith('.pdf')
    if (a.kind == 'pdf' and not is_pdf) or (a.kind == 'web' and is_pdf) or (a.kind == 'slides' and not is_pdf and
                                                                            a.slides < 1):
        ap.error('pdf needs a .pdf file, web needs a page, HTML slides need -n')
    with tempfile.TemporaryDirectory() as d:
        try:
            if is_pdf:
                pages, errors = pdf_pages(a.target, a.kind, Path(d)), []
                urls = subprocess.run(['pdfinfo', '-url', a.target], check=True, capture_output=True, text=True).stdout
                links = re.findall(r'https?://\S+', urls)
            else:
                pages, links, errors = html_pages(a.target, a.kind, a.slides, Path(d))
        except (OSError, RuntimeError, subprocess.CalledProcessError, ET.ParseError) as e:
            print(f'測れなかった: {e}', file=sys.stderr)
            return 2
        for page in pages:
            page.image.load()
    if not any(p.texts for p in pages):
        print('測れなかった: 文字が 1 つも見つからない（画像だけの資料か、開けていない）', file=sys.stderr)
        return 2
    unit = SIZES[a.kind][0]
    failed = bool(errors)
    for page in pages:
        bad, look = judge(page, a.kind)
        failed |= bool(bad)
        sizes = [t.size for t in page.texts if not t.ruby]
        print(f'{page.name}: ' + (f'一番小さい字 {min(sizes):.1f}{unit}' if sizes else '文字なし') +
              ('' if bad or look else '、問題なし'))
        if bad:
            show('NG', bad)
        if look:
            show('要確認', look, 5)
    if errors:
        show('NG ページの中のエラー（動かないので、測った結果も当てにならない）', errors)
    if not a.no_links:
        targets = sorted({u.split('#')[0] for u in links if u.startswith('http')} - {a.target.split('#')[0]})
        with ThreadPoolExecutor(8) as pool:
            dead = [r for r in pool.map(open_link, [u for u in targets if not is_local(u)]) if r]
        print(f'リンク: {len(targets)} 件、開けない {len(dead)} 件（ログインが要るだけの場合もある）')
        for r in dead:
            print(f'  - {r}')
        if local := [u for u in targets if is_local(u)]:
            failed = True
            print('  NG 渡した相手が開けないリンク: ' + '、'.join(local[:5]))
    if a.views:
        a.views.mkdir(parents=True, exist_ok=True)
        for n, page in enumerate(pages, 1):
            im = page.image
            im.thumbnail((1000, 4000))
            sheet = Image.new('RGB', (im.width * 2 + 10, im.height * 2 + 10), 'grey')
            for i, v in enumerate((im, seen_as(im, 'grey'), seen_as(im, 'P'), seen_as(im, 'D'))):
                sheet.paste(v, (i % 2 * (im.width + 10), i // 2 * (im.height + 10)))
            sheet.save(a.views / f'{n:02d}.png')
        print(f'見え方の画像: {a.views}（左上から順に、元、白黒、P 型、D 型）')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
