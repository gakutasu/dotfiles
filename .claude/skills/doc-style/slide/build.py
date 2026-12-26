#!/usr/bin/env python3
"""Pack a deck into one HTML file: styles, script, pictures, movies and the used letters of the font.

python3 build.py <source.html> <output.html>

Stops with a list when a picture, movie, style or script would stay outside the file.
"""

import base64
import html
import mimetypes
import pathlib
import re
import subprocess
import sys
import tempfile

FONT = '/usr/share/fonts/opentype/noto/NotoSansCJK-{}.ttc'
TAG = r'<({})\b((?:"[^"]*"|\'[^\']*\'|[^\'">])*)>'
ATTRIBUTE = re.compile(r'([^\s=/]+)(?:\s*=\s*("[^"]*"|\'[^\']*\'|[^\s"\']+))?')
STYLE = re.compile(r'(<style\b[^>]*>)(.*?)(</style>)', re.DOTALL)
CSS_URL = re.compile(r'url\(\s*(["\']?)(.*?)\1\s*\)')
PLAYER = {'src', 'poster', 'muted', 'loop', 'autoplay', 'playsinline', 'preload', 'controls', 'id', 'aria-label'}


def tags(names: str) -> re.Pattern:
    return re.compile(TAG.format(names), re.IGNORECASE)


def read(attributes: str) -> dict[str, str | None]:
    return {k.lower(): html.unescape(v.strip('"\'')) if v else None for k, v in ATTRIBUTE.findall(attributes)}


def write(name: str, attributes: dict[str, str | None]) -> str:
    return f'<{name}' + ''.join(
        f' {k}' if v is None else f' {k}="{html.escape(v)}"' for k, v in attributes.items()) + '>'


def is_file(url: str | None) -> bool:
    return bool(url) and not re.match(r'[a-z][a-z0-9+.-]*:|#|//', url, re.IGNORECASE)


def data_uri(path: pathlib.Path) -> str:
    kind = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    return f'data:{kind};base64,{base64.b64encode(path.read_bytes()).decode()}'


def last_frame(movie: pathlib.Path, folder: str) -> str:
    out = pathlib.Path(folder) / 'frame.jpg'
    out.unlink(missing_ok=True)
    for near_end in (['-sseof', '-0.5'], []):  # a movie with few frames has none near its end
        subprocess.run([
            'ffmpeg', '-nostdin', '-y', '-loglevel', 'error', *near_end, '-i', movie, '-update', '1', '-q:v', '3', out
        ],
                       check=True)
        if out.exists():
            return data_uri(out)
    sys.exit(f'No picture in the movie: {movie}')


def fonts(text: str, folder: str) -> str:
    letters = pathlib.Path(folder) / 'letters.txt'
    letters.write_text(''.join(sorted(set(text) | {chr(c) for c in range(32, 127)})))
    css = ''
    for weight, name in ((400, 'Regular'), (700, 'Bold')):
        out = pathlib.Path(folder) / f'{name}.woff2'
        subprocess.run([
            sys.executable, '-m', 'fontTools.subset',
            FONT.format(name), '--font-number=0', f'--text-file={letters}', '--flavor=woff2', f'--output-file={out}',
            '--layout-features=*'
        ],
                       check=True)
        source = f'url({data_uri(out)}) format("woff2")'
        css += f'@font-face{{font-family:"Noto Sans JP";font-weight:{weight};src:{source}}}\n'
    return css


def in_css(css: str, base: pathlib.Path) -> str:
    return CSS_URL.sub(lambda m: f'url({data_uri(base / m[2])})' if is_file(m[2]) else m[0], css)


def pack(source: pathlib.Path, folder: str) -> str:
    base = source.parent
    # What is commented out must not reach the reader
    page = re.sub(r'<!--.*?-->', '', source.read_text(), flags=re.DOTALL)
    page = STYLE.sub(lambda m: m[1] + in_css(m[2], base) + m[3], page)

    def link(m: re.Match) -> str:
        a = read(m[2])
        if a.get('rel') != 'stylesheet' or not is_file(a.get('href')):
            return m[0]
        path = base / a['href']
        return f'<style>\n{in_css(path.read_text(), path.parent)}</style>'

    def script(m: re.Match) -> str:
        src = read(m[2]).get('src')
        return f'<script>\n{(base / src).read_text()}' if is_file(src) else m[0]

    page = tags('link').sub(link, page)
    page = tags('script').sub(script, page)
    letters = html.unescape(re.sub(r'data:[^"\')]+', '', page))

    def movie(m: re.Match) -> str:
        a = read(m[2])
        inner = tags('source').search(m[3])
        url = a.get('src') or (read(inner[2]).get('src') if inner else None)
        if not is_file(url):
            return m[0]
        still = last_frame(base / url, folder)
        look = {k: v for k, v in a.items() if k not in PLAYER}
        look['class'] = f'still {look.get("class") or ""}'.strip()
        a |= {'src': data_uri(base / url), 'poster': still}
        return write('video', a) + '</video>' + write('img', look | {'src': still, 'alt': a.get('aria-label') or ''})

    def picture(m: re.Match) -> str:
        a = read(m[2])
        for key in ('src', 'href', 'xlink:href'):
            if is_file(a.get(key)):
                a[key] = data_uri(base / a[key])
                return write(m[1], a)[:-1] + ('/>' if m[0].endswith('/>') else '>')
        return m[0]

    page = re.sub(TAG.format('video') + r'(.*?)</video>', movie, page, flags=re.DOTALL | re.IGNORECASE)
    page = tags('img|image').sub(picture, page)
    page = re.sub(r'(\sstyle=")([^"]*)"', lambda m: f'{m[1]}{in_css(m[2], base)}"', page)
    return page.replace('<head>', '<head>\n<style>\n' + fonts(letters, folder) + '</style>', 1)


def left_outside(page: str) -> list[str]:
    found = []
    for m in tags('img|image|video|audio|source|script|link|iframe|object|embed|use').finditer(page):
        a = read(m[2])
        urls = [a.get(k) for k in ('src', 'href', 'xlink:href', 'poster', 'data', 'srcset')]
        found += [u for u in urls if u and not u.startswith(('data:', '#'))]
    css = ' '.join([m[2] for m in STYLE.finditer(page)] + re.findall(r'\sstyle="([^"]*)"', page))
    found += [u for _, u in CSS_URL.findall(css) if not u.startswith(('data:', '#'))]
    return [u[:100] for u in dict.fromkeys(found)]


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, out = map(pathlib.Path, sys.argv[1:])
    with tempfile.TemporaryDirectory() as folder:
        page = pack(source.resolve(), folder)
    if outside := left_outside(page):
        sys.exit('Not packed, because these would stay outside the file:\n  ' + '\n  '.join(outside))
    out.write_text(page)
    print(f'{out}: {len(page.encode()) / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
