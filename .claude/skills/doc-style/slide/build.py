#!/usr/bin/env python3
"""Pack a deck into one HTML file: styles, script, pictures, movies and the used letters of the font.

python3 build.py <source.html> <output.html>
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


def data_uri(path: pathlib.Path) -> str:
    kind = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    return f'data:{kind};base64,{base64.b64encode(path.read_bytes()).decode()}'


def last_frame(movie: pathlib.Path, folder: str) -> str:
    out = pathlib.Path(folder) / f'{movie.stem}.jpg'
    subprocess.run(
        ['ffmpeg', '-y', '-loglevel', 'error', '-sseof', '-0.2', '-i', movie, '-update', '1', '-q:v', '3', out],
        check=True,
    )
    return data_uri(out)


def fonts(text: str, folder: str) -> str:
    letters = pathlib.Path(folder) / 'letters.txt'
    letters.write_text(''.join(sorted(set(text) | {chr(c) for c in range(32, 127)})))
    css = ''
    for weight, name in ((400, 'Regular'), (700, 'Bold')):
        out = pathlib.Path(folder) / f'{name}.woff2'
        subprocess.run(
            [
                sys.executable, '-m', 'fontTools.subset',
                FONT.format(name), '--font-number=0', f'--text-file={letters}', '--flavor=woff2',
                f'--output-file={out}', '--layout-features=*'
            ],
            check=True,
        )
        source = f'url({data_uri(out)}) format("woff2")'
        css += f'@font-face{{font-family:"Noto Sans JP";font-weight:{weight};src:{source}}}\n'
    return css


def pack(source: pathlib.Path, folder: str) -> str:
    base = source.parent
    page = source.read_text()

    def local(url: str) -> pathlib.Path | None:
        return None if re.match(r'(?:[a-z]+:|#|//)', url) else base / html.unescape(url)

    def style(m: re.Match) -> str:
        return f'<style>\n{(base / m[1]).read_text()}</style>'

    def script(m: re.Match) -> str:
        return f'<script>\n{(base / m[1]).read_text()}</script>'

    page = re.sub(r'<link rel="stylesheet" href="([^":]+)">', style, page)
    page = re.sub(r'<script src="([^":]+)"></script>', script, page)
    letters = html.unescape(page)

    def movie(m: re.Match) -> str:
        path = local(m[2])
        if not path:
            return m[0]
        still = last_frame(path, folder)
        label = re.search(r'aria-label="([^"]*)"', m[0])
        alt = label[1] if label else ''
        return f'{m[1]}{data_uri(path)}" poster="{still}"{m[3]}</video><img class="still" src="{still}" alt="{alt}">'

    page = re.sub(r'(<video\b[^>]*?\bsrc=")([^"]+)"([^>]*>)\s*</video>', movie, page)

    def picture(m: re.Match) -> str:
        path = local(m[2])
        return f'{m[1]}{data_uri(path)}"' if path else m[0]

    page = re.sub(r'(<img\b[^>]*?\bsrc=")([^"]+)"', picture, page)
    return page.replace('<style>', '<style>\n' + fonts(letters, folder), 1)


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, out = map(pathlib.Path, sys.argv[1:])
    with tempfile.TemporaryDirectory() as folder:
        page = pack(source.resolve(), folder)
    out.write_text(page)
    print(f'{out}: {len(page.encode()) / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
