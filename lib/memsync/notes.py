"""Reading memories and handoff notes: front matter, what changed, what to tell the model."""

from dataclasses import dataclass
from dataclasses import field
import os
from pathlib import Path
import re

from .config import Ctx
from .config import MAX_LINES
from .index import is_index

CONFLICT = re.compile(r'\.conflict-[^/]+?(?=\.[^./]+$)')
# A comment line, not front matter: a merge may keep the line of both sides or drop repeated lines such as "---".
INDEX_PATHS = re.compile(r'^<!-- paths: (.+?) -->\n*', re.M)
LIST_HEADER = '未完了の引き継ぎメモ（~/ai-memory/handoff/）。作業を続ける時は、該当するメモを先に読む:'
CHANGES_HEADER = '前回から増えた・変わったメモ（~/ai-memory/）:'


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Read top-level "key: value" pairs and "- item" lists. Nested mappings are skipped."""
    lines = text.split('\n')
    if lines[0].strip() != '---':
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return {}, text
    meta, key = {}, None
    for line in lines[1:end]:
        if not line.strip():
            continue
        if line[0] in ' \t':
            item = line.strip()
            if key is not None and item.startswith('- ') and meta.get(key) in ('', None) or (
                    key is not None and item.startswith('- ') and isinstance(meta.get(key), list)):
                if not isinstance(meta.get(key), list):
                    meta[key] = []
                meta[key].append(_unquote(item[2:].strip()))
            continue
        name, sep, value = line.partition(':')
        if not sep:
            key = None
            continue
        key = name.strip()
        meta[key] = _unquote(value.strip())
    return meta, '\n'.join(lines[end + 1:])


def _read_meta(path: Path) -> dict:
    try:
        return parse_frontmatter(path.read_text(encoding='utf-8', errors='replace'))[0]
    except OSError:
        return {}


def _scan(folder: Path, prefix: str) -> dict[str, list[int]]:
    out = {}
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return out
    for entry in entries:
        if not entry.name.endswith('.md') or prefix == 'memory' and is_index(
                entry.name) and not CONFLICT.search(entry.name):
            continue
        try:
            if not entry.is_file():
                continue
            st = entry.stat()
        except OSError:
            continue
        out[f'{prefix}/{entry.name}'] = [st.st_mtime_ns, st.st_size]
    return out


def snapshot(ctx: Ctx) -> dict[str, list[int]]:
    return {**_scan(ctx.memory, 'memory'), **_scan(ctx.handoff, 'handoff')}


def conflict_line(rel: str) -> str:
    original = CONFLICT.sub('', rel)
    return f'- 衝突: {original} と {rel} の 2 つの版がある。1 つにまとめ、別名の方を消す'


def _line(ctx: Ctx, rel: str, is_new: bool) -> str:
    if CONFLICT.search(rel):
        return conflict_line(rel)
    meta = _read_meta(ctx.repo / rel)
    verb = '追加' if is_new else '更新'
    if rel.startswith('handoff/'):
        title = meta.get('title') or Path(rel).stem
        return f"- 引き継ぎ {verb}: {rel} — {title}（{meta.get('project') or '?'}、{meta.get('updated') or '?'}）"
    description = meta.get('description')
    return f'- メモリ {verb}: {rel}' + (f' — {description}' if description else '')


def changes(ctx: Ctx, seen: dict[str, list[int]], own: dict[str, list[int]]) -> tuple[list[str], dict[str, list[int]]]:
    """Lines for what is new or changed since seen, minus what the session wrote itself.

    own maps a path to the [mtime_ns, size] it had right after the session
    wrote it, so a later change to the same file by a merge still shows.
    """
    current = snapshot(ctx)
    changed = [rel for rel, stat in current.items() if seen.get(rel) != stat and own.get(rel) != stat]
    changed.sort(key=lambda rel: (not rel.startswith('memory/'), rel))
    return [_line(ctx, rel, rel not in seen) for rel in changed], current


def conflict_copies(ctx: Ctx) -> list[str]:
    return sorted(rel for rel in snapshot(ctx) if CONFLICT.search(rel))


def capped(lines: list[str], limit: int = MAX_LINES) -> list[str]:
    if len(lines) <= limit:
        return lines
    return lines[:limit] + [f'- ほか {len(lines) - limit} 件']


@dataclass
class Handoff:
    rel: str
    project: str
    title: str
    status: str
    updated: str
    paths: list = field(default_factory=list)


def open_handoffs(ctx: Ctx) -> list[Handoff]:
    notes = []
    for rel in _scan(ctx.handoff, 'handoff'):
        if CONFLICT.search(rel):
            continue
        meta = _read_meta(ctx.repo / rel)
        if meta.get('status') == 'done':
            continue
        paths = meta.get('paths')
        notes.append(
            Handoff(
                rel=rel,
                project=meta.get('project') or '?',
                title=meta.get('title') or Path(rel).stem,
                status=meta.get('status') or 'open',
                updated=meta.get('updated') or '?',
                paths=paths if isinstance(paths, list) else [],
            ))
    notes.sort(key=lambda n: n.updated, reverse=True)
    return notes


def matches(paths: list[str], cwd: Path, home: Path) -> bool:
    if not paths or cwd == home:
        return True
    for raw in paths:
        path = Path(os.path.expanduser(raw))
        if not path.is_absolute():
            path = home / path
        if path == cwd or path in cwd.parents or cwd in path.parents:
            return True
    return False


def project_index(ctx: Ctx, cwd: Path) -> list[str]:
    """Return each index-<project>.md whose line <!-- paths: a, b --> matches the working folder."""
    lines = []
    if cwd == ctx.home:
        return lines
    for path in sorted(ctx.memory.glob('index-*.md')):
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        paths = re.split(r',\s*', ', '.join(INDEX_PATHS.findall(text)))
        if any(paths) and not CONFLICT.search(path.name) and matches(paths, cwd, ctx.home):
            body = INDEX_PATHS.sub('', text).strip()
            lines += [f'このフォルダのメモリの索引（~/ai-memory/memory/{path.name}）:', *body.split('\n'), '']
    return lines


def handoff_list(ctx: Ctx, cwd: Path) -> list[str]:
    notes = open_handoffs(ctx)
    if not notes:
        return []
    here = [n for n in notes if matches(n.paths, cwd, ctx.home)]
    lines = [LIST_HEADER]
    lines += [f'- {Path(n.rel).name} — {n.title}（{n.project}、{n.updated}）' for n in here]
    if len(here) < len(notes):
        lines.append(f'- ほか {len(notes) - len(here)} 件（今の作業フォルダに合わないもの）')
    return lines
