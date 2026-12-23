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
import tempfile

CONFIG = pathlib.Path(os.environ.get('XDG_CONFIG_HOME') or pathlib.Path.home() / '.config')
FILE = CONFIG / 'Code' / 'User' / 'settings.json'
# The GitHub extension opens issues and pull requests inside VS Code without this.
PULL_LINKS = 'githubPullRequests.openPullLinks'
OPENERS = 'workbench.externalUriOpeners'
SHARED = 'workbench.settings.applyToAllProfiles'
TOKEN = re.compile(r'\s+|//[^\n]*|/\*.*?\*/|("(?:[^"\\]|\\.)*"|[{}\[\],:]|[^\s{}\[\],:"/]+)', re.S)


class Json:
    """JSON with comments and trailing commas, and where its parts are in the text."""

    def __init__(self, text: str) -> None:
        self.tokens, at = [], 0
        while at < len(text):
            m = TOKEN.match(text, at)
            if not m:
                raise ValueError(f'cannot read it from character {at}')
            if m.group(1):
                self.tokens.append(m)
            at = m.end()
        kept = []
        for i, m in enumerate(self.tokens):
            closes = self.tokens[i + 1].group() in '}]' if i + 1 < len(self.tokens) else False
            if m.group() != ',' or not closes or not kept or kept[-1] in '{[,:':
                kept.append(m.group())
        self.value = json.loads(' '.join(kept))
        if not isinstance(self.value, dict):
            raise ValueError('not an object')

    def members(self, name: str | None = None) -> dict:
        """Return {key: (its start, start and end of its value, end with the comma)}, of all or of one object."""
        at = 0
        if name is not None:
            start = self.members()[name][1]
            at = next(i for i, m in enumerate(self.tokens) if m.start() == start)
        found, depth, first = {}, 0, None
        for i in range(at, len(self.tokens)):
            t = self.tokens[i].group()
            if depth == 1 and first is not None and t in ',}':
                key, value, last = self.tokens[first], self.tokens[first + 2], self.tokens[i - 1]
                end = self.tokens[i].end() if t == ',' else last.end()
                found[json.loads(key.group())] = (key.start(), value.start(), last.end(), end)
                first = None
            elif depth == 1 and first is None and t.startswith('"'):
                first = i
            depth += (t in '{[') - (t in '}]')
            if depth == 0:
                break
        return found


def put_first(text: str, at: int, added: str, others: bool) -> str:
    """Insert into the object or list that opens at the position, with the line ends of the text."""
    if '\r\n' in text:
        added = added.replace('\n', '\r\n')
    return text[:at + 1] + added + (',' if others else '') + text[at + 1:]


def step(text: str) -> str:
    """Make one change towards the wanted settings, or return the text as it is."""
    doc = Json(text)
    have, spans = doc.value, doc.members()
    top = next(m.start() for m in doc.tokens)
    for key, value in ((PULL_LINKS, False), (OPENERS, {'*': 'default'}), (SHARED, [PULL_LINKS, OPENERS])):
        if key not in have:
            return put_first(text, top, f'\n  {json.dumps(key)}: {json.dumps(value)}', bool(have))
        _, start, end, _ = spans[key]
        old = have[key]
        if type(old) is not type(value):
            return text[:start] + json.dumps(value) + text[end:]
        if key == PULL_LINKS and old is not False:
            return text[:start] + 'false' + text[end:]
        # The first rule that matches counts, so this one goes before the others.
        if key == OPENERS and next(iter(old.items()), None) != ('*', 'default'):
            if '*' in old:
                first, _, _, last = doc.members(OPENERS)['*']
                # A line of its own goes as a whole.
                if re.match(r'[ \t]*\r?\n', text[last:]):
                    first = len(text[:first].rstrip())
                return text[:first] + text[last:]
            return put_first(text, start, '\n    "*": "default"', bool(old))
        missing = [k for k in value if k not in old] if key == SHARED else []
        if missing:
            return put_first(text, start, ''.join(f'\n    {json.dumps(k)},' for k in missing)[:-1], bool(old))
    return text


def update(text: str) -> str:
    """Return the text with the wanted settings in it."""
    if not re.sub(r'\s+|//[^\n]*|/\*.*?\*/', '', text, flags=re.S):
        text += '{\n}\n' if not text or text.endswith('\n') else '\n{\n}\n'
    for _ in range(10):
        after = step(text)
        if after == text:
            return text
        text = after
    raise ValueError('could not add the settings')


def main() -> int:
    file = (pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else FILE).resolve()
    try:
        # As bytes: the line ends and a byte order mark stay.
        before = file.read_bytes().decode() if file.exists() else ''
        mark = '\ufeff' if before.startswith('\ufeff') else ''
        after = mark + update(before.removeprefix(mark))
        if after == before:
            return 0
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('wb', dir=file.parent, prefix=file.name + '.', delete=False) as f:
            f.write(after.encode())
        os.chmod(f.name, file.stat().st_mode & 0o777 if file.exists() else 0o644)
        os.replace(f.name, file)
    except (OSError, ValueError) as e:
        print(f'{file}: {e}', file=sys.stderr)
        return 1
    print('changed')
    return 0


if __name__ == '__main__':
    sys.exit(main())
