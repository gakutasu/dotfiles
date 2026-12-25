#!/usr/bin/env python3
"""Read the effort levels from the table in .claude/rules/model-routing.md, their only source.

Usage: model_routing.py STAGE prints the effort of a stage (light, work, retry), or nothing if it is not there.
"""
import pathlib
import re
import sys

RULES = pathlib.Path(__file__).resolve().parent.parent / '.claude' / 'rules' / 'model-routing.md'
LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')


def effort(stage: str, rules: pathlib.Path = RULES) -> str | None:
    """Return the effort of a stage, or None so that the caller falls back to the user's default."""
    try:
        text = rules.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None
    row = re.search(rf'^\| `{re.escape(stage)}` \| `(\w+)` \|', text, re.MULTILINE)
    return row[1] if row and row[1] in LEVELS else None


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(effort(sys.argv[1]) or '')
