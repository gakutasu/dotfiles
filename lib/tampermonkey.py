#!/usr/bin/env python3
"""Have Tampermonkey import the handoff userscript by itself, through Chrome's managed policy.

Usage: tampermonkey.py policy   write the import file if there is none, and print the Chrome policy for it
       tampermonkey.py toggle   exit with 1 when a Chrome profile has Tampermonkey but not "Allow User Scripts"

Tampermonkey (5.5 or later) imports the file at the policy's url once, when its hash matches. The file is
therefore written once and kept; later versions of the userscript come through its @downloadURL.
https://www.tampermonkey.net/documentation.php?q=deploying
"""
import base64
import hashlib
import json
import pathlib
import sys
import time
import urllib.request

EXTENSION = 'dhdgffkkebhmkfjojejmpbldmpobfkfo'
BASE = 'http://127.0.0.1:47613'
NAME = 'Claude handoff: open in VS Code'
FILE = pathlib.Path.home() / '.config' / 'claude-handoff' / 'tampermonkey.json'
CHROME = pathlib.Path.home() / '.config' / 'google-chrome'


def content_hash(value: object) -> str:
    """Tampermonkey's hash of parsed JSON: sha256 of "type:value", and of the joined hashes of the children."""
    if isinstance(value, dict):
        text = ''.join(content_hash(value[k]) for k in sorted(value))
    elif isinstance(value, list):
        text = ''.join(content_hash(v) for v in value)
    elif value is None:
        text = 'object:null'
    elif isinstance(value, bool):
        text = f'boolean:{str(value).lower()}'
    elif isinstance(value, str):
        text = f'string:{value}'
    else:
        text = f'number:{value}'
    return hashlib.sha256(text.encode()).hexdigest()


def fetch(url: str, tries: int = 20) -> str:
    """Read from the daemon, which may just be starting."""
    for left in reversed(range(tries)):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.read().decode()
        except OSError:
            if not left:
                raise
            time.sleep(0.25)
    raise AssertionError


def import_file(source: str) -> dict:
    return {
        'version':
            '1',
        'scripts': [{
            'name': NAME,
            'file_url': f'{BASE}/claude-handoff-open.user.js',
            'enabled': True,
            'position': 1,
            'source': base64.b64encode(source.encode()).decode(),
        }],
    }


def policy(value: dict) -> dict:
    entry = {'hash': f'1:{content_hash(value)}', 'url': f'{BASE}/{FILE.name}', 'installAsSystemScripts': False}
    return {'3rdparty': {'extensions': {EXTENSION: {'jsonImport': [entry]}}}}


def user_scripts_off() -> list[str]:
    """Chrome profiles with Tampermonkey where it may not run userscripts."""
    off = []
    for f in CHROME.glob('*/Preferences'):
        found = None
        for name in ('Preferences', 'Secure Preferences'):
            try:
                settings = json.loads(f.with_name(name).read_text())['extensions']['settings']
                found = settings.get(EXTENSION) or found
            except (OSError, ValueError, KeyError, TypeError):
                continue
        if found and 'location' in found and not found.get('user_scripts_enabled'):
            off.append(f.parent.name)
    return off


def main() -> int:
    if sys.argv[1:] == ['policy']:
        if not FILE.is_file():
            FILE.parent.mkdir(parents=True, exist_ok=True)
            FILE.write_text(json.dumps(import_file(fetch(f'{BASE}/claude-handoff-open.user.js'))))
        print(json.dumps(policy(json.loads(FILE.read_text())), indent=2))
        return 0
    if sys.argv[1:] == ['toggle']:
        off = user_scripts_off()
        print(', '.join(off))
        return 1 if off else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
