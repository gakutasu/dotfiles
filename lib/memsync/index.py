import re

# The title may itself contain parentheses, so the target is the "(...)" right after "]".
_ITEM = re.compile(r'- \[.*?\]\(([^)]*)\)')
_HEADING = '## '


def is_index(name: str) -> bool:
    """MEMORY.md is read in every session, index-<project>.md only in the folders it lists."""
    return name == 'MEMORY.md' or name.startswith('index-') and name.endswith('.md')


def _blank(line: str) -> bool:
    return not line.strip()


def _local_target(line: str) -> str | None:
    m = _ITEM.match(line)
    if not m:
        return None
    target = m.group(1)
    if '/' in target or ':' in target:
        return None
    return target


def _lines_to_drop(lines: list[str], existing: set[str], base: str | None) -> set[int]:
    base_lines = {b.rstrip() for b in base.split('\n')} if base is not None else set()
    drop: set[int] = set()
    by_target: dict[str, list[int]] = {}
    in_section = False
    for i, line in enumerate(lines):
        if line.startswith(_HEADING):
            in_section = True
            continue
        if not in_section:
            continue
        target = _local_target(line)
        if target is None:
            continue
        if target in existing:
            by_target.setdefault(target, []).append(i)
        else:
            drop.add(i)
    for positions in by_target.values():
        if len(positions) < 2:
            continue
        changed = [i for i in positions if lines[i].rstrip() not in base_lines]
        keep = (changed or positions)[-1]
        drop.update(i for i in positions if i != keep)
    return drop


def _split_blank_tail(body: list[str]) -> tuple[list[str], list[str]]:
    end = len(body)
    while end and _blank(body[end - 1]):
        end -= 1
    return body[:end], body[end:]


def _join_parts(parts: list[list[str]]) -> list[str]:
    if len(parts) == 1:
        return parts[0]
    # The first part's trailing blanks separate it from the next section, so they stay last.
    joined, tail = _split_blank_tail(parts[0])
    for part in parts[1:]:
        core = _split_blank_tail(part)[0]
        while core and _blank(core[0]):
            core = core[1:]
        joined = joined + core
    return joined + tail


def tidy_index(text: str, existing: set[str], base: str | None = None) -> str:
    lines = text.split('\n')
    drop = _lines_to_drop(lines, existing, base)

    preamble: list[str] = []
    headings: dict[str, str] = {}
    parts: dict[str, list[list[str]]] = {}
    body = preamble
    for i, line in enumerate(lines):
        if line.startswith(_HEADING):
            name = line.rstrip()
            headings.setdefault(name, line)
            body = []
            parts.setdefault(name, []).append(body)
        elif i not in drop:
            body.append(line)

    out = list(preamble)
    for name, heading in headings.items():
        joined = _join_parts(parts[name])
        if any(not _blank(b) for b in joined):
            out.append(heading)
            out.extend(joined)

    result: list[str] = []
    for line in out:
        if _blank(line) and result and _blank(result[-1]):
            continue
        result.append(line)
    while result and _blank(result[-1]):
        result.pop()
    return '\n'.join(result) + '\n' if result else ''


def index_size(text: str) -> tuple[int, int]:
    lines = text.count('\n') + (1 if text and not text.endswith('\n') else 0)
    return len(text.encode('utf-8')), lines
