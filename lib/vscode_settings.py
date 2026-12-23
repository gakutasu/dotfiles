#!/usr/bin/env python3
"""Have VS Code open every link in the system browser, in all profiles.

Usage: vscode_settings.py [settings.json]   (default: the settings of the default profile)

The settings of the default profile reach the others through workbench.settings.applyToAllProfiles.
Only what is missing is written; comments and all other settings stay as they are.
"""
import json
import os
import pathlib
import re
import sys

FILE = pathlib.Path.home() / '.config' / 'Code' / 'User' / 'settings.json'
SHARED = 'workbench.settings.applyToAllProfiles'
WANTED = {
    # The GitHub extension opens issues and pull requests inside VS Code without this.
    'githubPullRequests.openPullLinks': False,
    'workbench.externalUriOpeners': {
        '*': 'default'
    },
}
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\n]*|/\*.*?\*/|[{}\[\],:]|[^\s{}\[\],:"/]+', re.S)


def parse(text: str) -> tuple[dict, dict]:
    """Return (settings, {key: (start, end) of its value}) of a JSON file with comments and trailing commas."""
    tokens = [m for m in TOKEN.finditer(text) if not m.group().startswith(('//', '/*'))]
    kept = [m.group() for i, m in enumerate(tokens)
            if not (m.group() == ',' and i + 1 < len(tokens) and tokens[i + 1].group() in '}]')]  # yapf: disable
    settings = json.loads(' '.join(kept))
    if not isinstance(settings, dict):
        raise ValueError('not an object')
    spans, depth, key, start = {}, 0, None, 0
    for before, m in zip([None, *tokens], tokens):
        t = m.group()
        if depth == 1 and t in ',}' and key is not None:
            spans[key], key = (start, before.end()), None
        elif depth == 1 and before.group() == ':' and key is not None:
            start = m.start()
        elif depth == 1 and key is None and t.startswith('"'):
            key = json.loads(t)
        depth += (t in '{[') - (t in '}]')
    return settings, spans


def merged(settings: dict) -> dict:
    """Return the settings to write."""
    want = {}
    for key, value in WANTED.items():
        have = settings.get(key)
        want[key] = {**have, **value} if isinstance(value, dict) and isinstance(have, dict) else value
    shared = settings.get(SHARED)
    shared = shared if isinstance(shared, list) else []
    want[SHARED] = shared + [k for k in WANTED if k not in shared]
    return {k: v for k, v in want.items() if k not in settings or settings[k] != v}


def update(text: str) -> str:
    """Return the text with the wanted settings in it."""
    text = text if text.strip() else '{\n}\n'
    settings, spans = parse(text)
    new = merged(settings)
    # From the end, so that the spans before stay right.
    for key in sorted((k for k in new if k in spans), key=lambda k: -spans[k][0]):
        start, end = spans[key]
        text = text[:start] + json.dumps(new[key], indent=2, ensure_ascii=False).replace('\n', '\n  ') + text[end:]
    added = [f'\n  {json.dumps(k)}: ' + json.dumps(v, indent=2, ensure_ascii=False).replace('\n', '\n  ')
             for k, v in new.items() if k not in spans]  # yapf: disable
    if added:
        at = next(m.end() for m in TOKEN.finditer(text) if m.group() == '{')
        text = text[:at] + ','.join(added) + (',' if settings else '') + text[at:]
    if merged(parse(text)[0]):
        raise ValueError('could not add the settings')
    return text


def main() -> int:
    file = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else FILE
    try:
        before = file.read_text() if file.exists() else ''
        after = update(before)
    except (OSError, ValueError) as e:
        print(f'{file}: {e}', file=sys.stderr)
        return 1
    if after != before:
        file = file.resolve()
        file.parent.mkdir(parents=True, exist_ok=True)
        temp = file.with_name(file.name + '.new')
        temp.write_text(after)
        if file.exists():
            temp.chmod(file.stat().st_mode & 0o777)
        os.replace(temp, file)
        print('changed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
