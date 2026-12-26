#!/usr/bin/env python3
"""Have VS Code open links in the system browser and keep Claude Code chats short, in all profiles.

Usage: vscode_settings.py [settings.json]   (default: the settings of the default profile)

The settings of the default profile reach the others through workbench.settings.applyToAllProfiles.
Only what is missing is written; comments and all other settings stay as they are.
On the PC that gathers the logs of both (claude-usage-merge), Claude Code Usage also gets pointed at them.
"""
import json
import os
import pathlib
import re
import socket
import sys
import tempfile

CONFIG = pathlib.Path(os.environ.get('XDG_CONFIG_HOME') or pathlib.Path.home() / '.config')
FILE = CONFIG / 'Code' / 'User' / 'settings.json'
# The GitHub extension opens issues and pull requests inside VS Code without this.
PULL_LINKS = 'githubPullRequests.openPullLinks'
OPENERS = 'workbench.externalUriOpeners'
# Each is a start value: one that is there already, on or off, stays.
CHAT = ('claudeCode.newLook', 'claudeCode.focusView')
# The PC and the folder of .local/bin/claude-usage-merge.
USAGE_HUB = 'main'
USAGE_LOGS = pathlib.Path.home() / '.local/share/claude-usage-merged'
USAGE = {
    'claudeCodeUsage.dataDirectory': str(USAGE_LOGS / 'claude'),
    'claudeCodeUsage.codex.dataDirectory': str(USAGE_LOGS / 'codex'),
}
SHARED = 'workbench.settings.applyToAllProfiles'
# Settings Sync would take the folders to the other PC, which does not have them.
NOT_SYNCED = 'settingsSync.ignoredSettings'
# White space and line ends as VS Code's own parser takes them.
SPACE = r' \t\v\f\xa0\u1680\u2000-\u200b\u202f\u205f\u3000\ufeff\r\n\u2028\u2029'
BLANK = rf'[{SPACE}]+|//[^\r\n\u2028\u2029]*|/\*.*?\*/'
TOKEN = re.compile(BLANK + rf'|("(?:[^"\\]|\\.)*"|[{{}}\[\],:]|[^{SPACE}{{}}\[\],:"/]+)', re.S)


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
        self.value = json.loads(' '.join(kept), parse_constant=self.refuse)
        if not isinstance(self.value, dict):
            raise ValueError('not an object')

    @staticmethod
    def refuse(name: str) -> None:
        """VS Code does not take NaN and Infinity, which Python does."""
        raise ValueError(f'{name} is not JSON')

    def members(self, name: str | None = None) -> dict:
        """Return {key: (its start, start and end of its value, place of the comma)}, of all or of one object."""
        at = 0
        if name is not None:
            start = self.members()[name][1]
            at = next(i for i, m in enumerate(self.tokens) if m.start() == start)
        found, depth, first = {}, 0, None
        for i in range(at, len(self.tokens)):
            t = self.tokens[i].group()
            if depth == 1 and first is not None and t in ',}':
                key, value, last = self.tokens[first], self.tokens[first + 2], self.tokens[i - 1]
                comma = self.tokens[i].start() if t == ',' else None
                found[json.loads(key.group())] = (key.start(), value.start(), last.end(), comma)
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
        added = re.sub(r'\r?\n', '\r\n', added)
    return text[:at + 1] + added + (',' if others else '') + text[at + 1:]


def step(text: str, more: dict) -> str:
    """Make one change towards the wanted settings, or return the text as it is."""
    doc = Json(text)
    have, spans = doc.value, doc.members()
    top = next(m.start() for m in doc.tokens)
    wanted = ((PULL_LINKS, False), (OPENERS, {
        '*': 'default'
    }), *((key, True) for key in CHAT), *more.items(), *([(NOT_SYNCED, [*more])] if more else []),
              (SHARED, [PULL_LINKS, OPENERS, *CHAT, *more]))
    for key, value in wanted:
        if key not in have:
            return put_first(text, top, f'\n  {json.dumps(key)}: {json.dumps(value)}', bool(have))
        _, start, end, _ = spans[key]
        old = have[key]
        # An empty folder setting is the same as none.
        if type(old) is not type(value) or key in more and not old:
            return text[:start] + json.dumps(value) + text[end:]
        if key == PULL_LINKS and old is not False:
            return text[:start] + 'false' + text[end:]
        # The first rule that matches counts, so this one goes before the others.
        if key == OPENERS and next(iter(old.items()), None) != ('*', 'default'):
            rule = '"*": "default"'
            if '*' in old:
                first, value_at, last, comma = doc.members(OPENERS)['*']
                if next(iter(old)) == '*':
                    return text[:value_at] + '"default"' + text[last:]
                # Comments inside the rule go with it, those after it stay.
                rule = text[first:value_at] + '"default"'
                rest = text[last:] if comma is None else text[last:comma] + text[comma + 1:]
                if re.match(r'[ \t]*\r?\n', rest):
                    first = len(text[:first].rstrip())
                text = text[:first] + rest
            return put_first(text, start, f'\n    {rule}', bool(old))
        missing = [k for k in value if k not in old] if key in (SHARED, NOT_SYNCED) else []
        if missing:
            return put_first(text, start, ''.join(f'\n    {json.dumps(k)},' for k in missing)[:-1], bool(old))
    return text


def update(text: str, more: dict | None = None) -> str:
    """Return the text with the wanted settings in it, and with more start values if there are any."""
    if not re.sub(BLANK, '', text, flags=re.S):
        end = '\r\n' if '\r\n' in text else '\n'
        text += ('' if not text or text.endswith('\n') else end) + '{' + end + '}' + end
    for _ in range(20):
        after = step(text, more or {})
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
        more = USAGE if socket.gethostname().split('.')[0] == USAGE_HUB else {}
        after = mark + update(before.removeprefix(mark), more)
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
