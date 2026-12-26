#!/usr/bin/env python3
"""Measures a finished document: text sizes, contrast, overflow, control sizes, links.

  measure.py pdf    <file.pdf>              A4 and other printed matter
  measure.py slides <file.pdf>              slides exported to PDF
  measure.py slides <url|file.html> -n 15   HTML slides that open slide k at #k
  measure.py web    <url|file.html>         a page, at 1280 and 320 px, and in the dark

  --views DIR   also writes each page, and how it is seen in grey and with P and D type colour vision
  --no-links    does not open the external links

Exit code: 0 nothing is against the rules, 1 something is, 2 it could not be measured.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import field
import http.client
import ipaddress
import json
from pathlib import Path
import re
import string
import subprocess
import sys
import tempfile
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import numpy as np
from numpy.typing import ArrayLike
from PIL import Image

HERE = Path(__file__).resolve().parent
# kind: (unit, not below this, below this only for notes)
SIZES = {'pdf': ('pt', 12, 12), 'slides': ('pt', 12, 24), 'web': ('px', 13, 16)}
SLIDE_HEIGHT_PT = 540  # 7.5 in, the height of both a 16:9 and a 4:3 slide in PowerPoint
TARGET_PX = 24
CONTRAST = 4.5
ZOOM = 3  # pdftohtml rounds to whole numbers and goes no further than 3
PLAY = {'pdf': .34, 'slides': .34, 'web': .01}  # from that rounding
DPI = 144
# Machado et al. 2009, severity 1.0, on linear RGB
VISION = {
    'P': [[.152286, 1.052583, -.204868], [.114503, .786281, .099216], [-.003882, -.048116, 1.051998]],
    'D': [[.367322, .860646, -.227968], [.280085, .672501, .047413], [-.011820, .042940, .968881]],
}

Box = tuple[float, float, float, float]  # x, y, width, height
Link = tuple[str, str | None]  # as written, and the full address if it is a valid one


@dataclass
class Text:
    text: str
    boxes: list[Box]  # one for each line, in pixels of the image
    size: float  # in the unit of the kind
    bold: bool
    color: tuple[int, int, int]
    alpha: float = 1
    ruby: bool = False
    unsure: bool = False  # the size may be read too small
    gradient: bool = False
    off: bool = False  # in a control that cannot be pressed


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


def background(image: Image.Image, box: Box, ink: ArrayLike) -> tuple[tuple[int, int, int], bool, float] | None:
    """Return the commonest colour around a text, whether it is all the text lies on, and the highest contrast."""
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
    light, back = linear(colours) @ [.2126, .7152, .0722], float(linear(colours[best]) @ [.2126, .7152, .0722])
    peak = max((light.max() + .05) / (back + .05), (back + .05) / (light.min() + .05))
    share = 1.0 if best != order[0] else counts[best] / counts.sum()
    own = float(linear(ink) @ [.2126, .7152, .0722])
    ratios = (np.maximum(light, own) + .05) / (np.minimum(light, own) + .05)
    near, between = (
        counts[mask].sum() / counts.sum() for mask in (ratios < 1.2, (ratios >= 1.2) & (ratios < CONTRAST)))
    # In readable text the glyphs took at most 37% of the area, and their soft edges 34%
    plain = share > .4 if contrast(colours[best], ink) < CONTRAST else share > .2 and near < .45 and between < .4
    return tuple(int(v) for v in colours[best]), bool(plain), float(peak)


def type3_fonts(file: str) -> set[str]:
    """Names of the fonts whose sizes pdftohtml guesses from the glyphs."""
    rows = subprocess.run(['pdffonts', file], check=True, capture_output=True, text=True).stdout.splitlines()[2:]
    return {re.split(r'[-,]', r.split()[0])[0] for r in rows if ' Type 3 ' in r}


def is_ruby(t: Text, texts: list[Text]) -> bool:
    """Tell small hiragana right above a larger text with kanji from other small text."""
    if t.size >= 8.5 or not re.fullmatch(r'[ぁ-ゖー\s]+', t.text):
        return False
    x, y, w, _ = t.boxes[0]
    return any(o.size > 1.4 * t.size and re.search(r'[一-鿿々]', o.text) and bx < x + w and x < bx +
               bw and 0 <= by + bh - y < 2 * bh for o in texts for bx, by, bw, bh in o.boxes)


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
        px, pt = page.image.width / width, (SLIDE_HEIGHT_PT / height if kind == 'slides' else 1 / ZOOM)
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
                    [(x * px, y * px, w * px, h * px)],
                    size,
                    'bold' in font.get('family').lower() or t.find('b') is not None,
                    tuple(int(colour[i:i + 2], 16) for i in (0, 2, 4)),
                    float(font.get('opacity', 1)),
                    # Only Japanese text comes out right in a guessed font
                    unsure=font.get('family').split('-')[0] in guessed and not re.search(r'[ぁ-ヿ一-鿿]', s)))
            if x < 0 or y < 0 or x + w > width + ZOOM or y + h > height + ZOOM:
                page.problems.append(f'紙からはみ出す: {s[:30]}')
        for t in page.texts:
            t.ruby = is_ruby(t, page.texts)
        pages.append(page)
    return pages


def html_pages(target: str, kind: str, slides: int, tmp: Path) -> tuple[list[Page], list[Link], list[str]]:
    if kind == 'slides':
        target = target.split('#')[0]
    url = target if re.match(r'https?://|file://', target) else Path(target).resolve(strict=True).as_uri()
    if kind == 'slides':
        # One more than asked for, to see whether there are more
        jobs = [{'width': 1600, 'height': 900, 'hash': f'#{n}', 'fixed': True} for n in range(1, slides + 2)]
    else:
        jobs = [{
            'width': 1280,
            'height': 900
        }, {
            'width': 320,
            'height': 844
        }, {
            'width': 1280,
            'height': 900,
            'dark': True
        }]
    run = subprocess.run(['node', HERE / 'page.mjs', url, tmp, json.dumps(jobs)],
                         capture_output=True,
                         text=True,
                         check=False)
    if run.returncode:
        raise RuntimeError(run.stderr.strip()[-600:])
    data = json.loads(run.stdout)
    pages, links = [], []
    for n, (job, p) in enumerate(zip(jobs, data['pages'], strict=True)):
        scale = SLIDE_HEIGHT_PT / job['height'] if kind == 'slides' else 1
        texts = [
            Text(t['text'],
                 t['boxes'],
                 t['size'] * scale,
                 t['bold'],
                 tuple(t['color']),
                 t['alpha'],
                 t['ruby'],
                 gradient=t['gradient'],
                 off=t['off']) for t in p['texts']
        ]
        name = f'{n + 1} 枚目' if kind == 'slides' else f'幅 {job["width"]}px'
        page = Page(name + '、暗い表示' * bool(job.get('dark')), Image.open(tmp / f'{n}.png').convert('RGB'), texts)
        if kind == 'slides':
            if p['scrollHeight'] > 1.5 * job['height']:
                page.problems.append('1 画面に収まっていない。スクロールするスライドは、PDF にして測る')
                texts = []
            page.problems += [
                f'画面からはみ出す: {t.text[:30]}' for t in texts
                if any(x < -1 or y < -1 or x + w > 1601 or y + h > 901 for x, y, w, h in t.boxes)
            ]
            for c in p['covered']:
                how = {'texts': 'と重なっている', 'maybe': 'に隠れているかもしれない'}.get(c['kind'], 'に隠れている')
                line = f'「{c["text"]}」が「{c["by"]}」{how}'
                (page.problems if c['kind'] == 'text' else page.notes).append(line)
            same = next((q.name for q in pages if q.texts and q.texts == page.texts), None)
            if n == slides:
                if page.texts and not same:
                    pages[-1].problems.append(f'{slides} 枚より後にも、測っていないスライドがある')
                break
            if same:
                page.problems.append(f'{same}と同じ中身。-n が多いか、#番号 で開けないスライド')
        else:
            if job.get('dark') and (texts, page.image.tobytes()) == (pages[0].texts, pages[0].image.tobytes()):
                break  # no dark look
            page.controls = p['controls']
            if p['scrollWidth'] > job['width']:
                page.problems.append(f'横にはみ出す: 中身の幅 {p["scrollWidth"]}px' +
                                     ('' if p['viewport'] else '（viewport の指定が無い）'))
            if p['cut']:
                page.notes.append('長いので、濃さは上から 16000px までだけを見た')
        page.notes += [f'測っていない: {what} {count} 件' for what, count in p['seen']]
        pages.append(page)
        links += map(tuple, p['links'])
    return pages, links, [e.splitlines()[0][:200] for e in data['errors']]


def judge(page: Page, kind: str) -> tuple[list[str], list[str]]:
    """Return what is against the rules, and what a person or an AI has to look at."""
    unit, least, normal = SIZES[kind]
    bad, look = list(page.problems), list(page.notes)
    sizes: dict[tuple[float, bool], list[str]] = {}
    for t in page.texts:
        if not t.ruby and t.size < normal - PLAY[kind]:
            sizes.setdefault((round(t.size, 1), t.unsure), []).append(t.text[:16])
        faint = []
        for back, plain, peak in filter(None, (background(page.image, b, t.color) for b in t.boxes)):
            ink = tuple(t.alpha * c + (1 - t.alpha) * b for c, b in zip(t.color, back))
            ratio = contrast(ink, back)
            mark = not re.search(r'\w', t.text)  # such as ■, which covers most of its own box
            plain = plain or mark
            reasons = {
                '押せない部品': t.off,
                'グラデーションの文字': t.gradient,
                '記号だけ': mark,
                '背景が一色でない': not plain,
            }
            why = next((reason for reason, yes in reasons.items() if yes), '')
            # pdftohtml does not tell the opacity of a group. Small text never reaches its full colour in the image.
            if kind != 'web' and t.size >= 12 - PLAY[kind] and ratio >= CONTRAST > peak:
                ratio, why = peak, '指定の色より薄く描かれている'
            if ratio < CONTRAST or not plain:
                faint.append((bool(why), ratio, why))
        if faint:
            _, ratio, why = min(faint)
            what = f'文字が薄い: {ratio:.2f}:1' if ratio < CONTRAST else '文字が読みにくいかもしれない'
            line = f'{what}「{t.text[:24]}」'
            (look if why else bad).append(f'{line}（{why}）' if why else line)
    for (size, unsure), texts in sorted(sizes.items()):
        what = f'{size}{unit} が {len(texts)} か所「{"」「".join(list(dict.fromkeys(texts))[:3])}」'
        if size >= least - PLAY[kind]:
            look.append(f'補足の字か: {what}')
        elif unsure:
            look.append(f'文字が小さいかもしれない（この書体は小さめに読まれる）: {what}')
        else:
            bad.append(f'文字が小さい: {what}')
    for c in page.controls:
        if min(c['w'], c['h']) < TARGET_PX - .05:
            bad.append(f'押す所が小さい: {round(c["w"], 1):g}×{round(c["h"], 1):g}px「{c["text"][:24]}」')
    return bad, look


def is_local(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ''
    try:
        return parts.scheme == 'file' or not ipaddress.ip_address(host).is_global
    except ValueError:
        return '.' not in host or host.endswith(('.localhost', '.local', '.lan', '.internal'))


def check_link(link: Link) -> tuple[bool, str] | None:
    """Return whether the link is certainly wrong, and what is wrong with it."""
    written, url = link
    try:
        if not url:
            return True, f'書き方が正しくないリンク: {written}'
        if re.match(r'(https?:)?//|file:', written, re.IGNORECASE) and is_local(url):
            return True, f'渡した相手が開けないリンク: {written}'
        request = urllib.request.Request(urllib.parse.quote(url, safe=string.punctuation),
                                         headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(request, timeout=15):
            return None
    except urllib.error.HTTPError as e:
        return e.code in (404, 410), f'開けないリンク: {e.code} {written}'
    except (ValueError, http.client.InvalidURL):
        return True, f'書き方が正しくないリンク: {written}'
    except (OSError, http.client.HTTPException) as e:
        # A relative link to a file that is not there
        return url.startswith('file:'), f'開けないリンク: {getattr(e, "reason", e)} {written}'


def show(title: str, lines: list[str], limit: int = 20) -> None:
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
                links = [(u, u) for u in re.findall(r'(?:https?:|file:)\S+', urls)]
            else:
                pages, links, errors = html_pages(a.target, a.kind, a.slides, Path(d))
        except (OSError, RuntimeError, subprocess.CalledProcessError, ET.ParseError, ValueError) as e:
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
        if not page.texts:
            look.append('文字が見つからない。白紙か、画像だけか、開けていない')
        failed |= bool(bad)
        sizes = [t.size for t in page.texts if not t.ruby]
        print(f'{page.name}: ' + (f'一番小さい字 {min(sizes):.1f}{unit}' if sizes else '文字なし') +
              ('' if bad or look else '、問題なし'))
        if bad:
            show('NG', bad)
        if look:
            show('要確認', look)
    if errors:
        show('NG ページの中のエラー（動かないので、測った結果も当てにならない）', errors)
    if not a.no_links:
        own = a.target.split('#')[0]
        targets = sorted({(w, u and u.split('#')[0])
                          for w, u in links
                          if not u or (re.match('https?:|file:', u) and not w.startswith('#'))} - {(own, own)})
        with ThreadPoolExecutor(8) as pool:
            wrong = [r for r in pool.map(check_link, targets) if r]
        print(f'リンク: {len(targets)} 件' + ('' if wrong else '、問題なし'))
        for title, certain in (('NG', True), ('要確認', False)):
            if lines := [text for bad, text in wrong if bad is certain]:
                show(title, lines)
                failed |= certain
        if any('404 https://github.com/' in text for _, text in wrong):
            print('  （GitHub の非公開リポジトリは、ログインしていないと 404 になる）')
    if is_pdf:
        rows = subprocess.run(['pdffonts', a.target], check=True, capture_output=True,
                              text=True).stdout.splitlines()[2:]
        print('書体: ' + '、'.join(sorted({r.split()[0].split('+')[-1] for r in rows})))
    if a.views:
        a.views.mkdir(parents=True, exist_ok=True)
        for old in (*a.views.glob('view-[0-9][0-9]-[0-9][0-9].png'), *a.views.glob('page-[0-9][0-9].png')):
            old.unlink()
        for n, page in enumerate(pages, 1):
            full = page.image
            full.save(a.views / f'page-{n:02d}.png')
            full.thumbnail((1000, full.height))
            for part, top in enumerate(range(0, full.height, 1500), 1):
                im = full.crop((0, top, full.width, min(top + 1500, full.height)))
                sheet = Image.new('RGB', (im.width * 2 + 10, im.height * 2 + 10), 'grey')
                for i, v in enumerate((im, seen_as(im, 'grey'), seen_as(im, 'P'), seen_as(im, 'D'))):
                    sheet.paste(v, (i % 2 * (im.width + 10), i // 2 * (im.height + 10)))
                sheet.save(a.views / f'view-{n:02d}-{part:02d}.png')
        print(f'画像: {a.views}')
        print('  page はページそのもの。view は左上から順に、元、白黒、P 型、D 型（番号はページと、縦の何枚目か）')
    return 1 if failed else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:  # an exit code of 1 would mean that it was measured
        traceback.print_exc()
        sys.exit(2)
