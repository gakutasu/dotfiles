# ruff: noqa: A005
from pathlib import Path
import re

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ('private-key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----')),
    ('github-token', re.compile(r'\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_[A-Za-z0-9_]{22,}')),
    ('anthropic-key', re.compile(r'\bsk-ant-[A-Za-z0-9_-]{20,}')),
    ('openai-key', re.compile(r'\bsk-(?!ant-)[A-Za-z0-9_-]{20,}')),
    ('aws-key', re.compile(r'\b(AKIA|ASIA)[0-9A-Z]{16}\b')),
    (
        'slack-token',
        re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}|https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}'),
    ),
]


def scan_text(text: str) -> list[tuple[int, str]]:
    found = []
    # split("\n") keeps line numbers aligned with git and editors (splitlines also breaks on \f, \u2028, ...)
    for lineno, line in enumerate(text.split('\n'), start=1):
        for kind, pattern in PATTERNS:
            if pattern.search(line):
                found.append((lineno, kind))
    return found


def scan_file(path: Path) -> list[tuple[int, str]]:
    try:
        data = Path(path).read_bytes()
    except OSError:
        return []
    return scan_text(data.decode('utf-8', errors='replace'))
