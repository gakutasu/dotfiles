"""Handoff notes: the part the script writes (state of the work repositories) and closing."""

import contextlib
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from . import config
from . import notes
from . import state
from .config import Ctx

# Upper bound for one refresh, whatever the number of repositories.
TOTAL_CAP = 10.0
MAX_FILES = 5


def _git(cwd: str, *args, timeout: float) -> str | None:
    if timeout <= 0:
        return None
    try:
        proc = subprocess.Popen(
            ['git', '--no-optional-locks', '-C', cwd, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # The folder may be on a mount that hangs: do not wait for it.
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        return None
    return out if proc.returncode == 0 else ''


def toplevel(ctx: Ctx, path: str, cache: dict[str, str | None], timeout: float | None = None) -> str | None:
    """Repository that holds path, found without walking the tree ourselves."""
    folder = os.path.dirname(path)
    if Path(path).is_relative_to(ctx.repo):
        return None
    if folder in cache:
        return cache[folder] or None
    out = _git(folder, 'rev-parse', '--show-toplevel', timeout=config.REPO_GIT_CAP if timeout is None else timeout)
    if out is None:
        return None
    cache[folder] = out.strip()
    return cache[folder] or None


def _label(ctx: Ctx, top: str) -> str:
    path = Path(top)
    return str(path.relative_to(ctx.home)) if path.is_relative_to(ctx.home) else top


def repo_summary(ctx: Ctx, top: str, timeout: float | None = None) -> str:
    """One line on the repository, or None when git does not answer in time."""
    deadline = time.monotonic() + (config.REPO_GIT_CAP if timeout is None else timeout)
    status = _git(top, 'status', '--porcelain=v1', '-b', '-z', timeout=deadline - time.monotonic())
    if not status:
        return None
    last = _git(top, 'log', '-1', '--format=%h %s', timeout=deadline - time.monotonic())
    if last is None:
        return None
    entries = iter(status.split('\0'))
    branch = next(entries, '')[3:]
    branch = branch.removeprefix('No commits yet on ').split('...')[0] or '?'
    files = []
    for entry in entries:
        if len(entry) < 4:
            continue
        files.append(entry[3:])
        if 'R' in entry[:2] or 'C' in entry[:2]:
            next(entries, None)
    if files:
        shown = ', '.join(f'`{name}`' for name in files[:MAX_FILES])
        dirty = f'未コミット {len(files)} 件: {shown}' + (' ほか' if len(files) > MAX_FILES else '')
    else:
        dirty = '未コミットなし'
    commit = f'直近 `{last.strip()}`' if last.strip() else 'コミットなし'
    return f'- `{_label(ctx, top)}` ブランチ `{branch}`、{commit}、{dirty}'


def _markers(host: str) -> tuple[str, str]:
    return f'<!-- machine:{host}:begin -->', f'<!-- machine:{host}:end -->'


def _repo_of(line: str) -> str:
    match = re.match(r'- `([^`]*)`', line)
    return match.group(1) if match else line


def machine_block(host: str, stamp: str, lines: list[str]) -> str:
    begin, end = _markers(host)
    return '\n'.join([begin, f'### {host} の作業ツリー（{stamp} 自動記録）', *lines, end])


def _block_pattern(host: str) -> re.Pattern[str]:
    begin, end = _markers(host)
    return re.compile(re.escape(begin) + r'.*?' + re.escape(end), re.DOTALL)


def replace_block(text: str, host: str, block: str) -> str:
    """Put the host's block in place.

    Each machine owns one block, so two machines that update the same note do not touch the same lines.
    """
    pattern = _block_pattern(host)
    if pattern.search(text):
        return pattern.sub(lambda _: block, text, count=1)
    ends = list(re.finditer(r'<!-- machine:[^:>]+:end -->\n?', text))
    if ends:
        at = ends[-1].end()
        return text[:at].rstrip('\n') + '\n\n' + block + '\n' + text[at:]
    meta, body = notes.parse_frontmatter(text)
    head = text[:len(text) - len(body)] if meta or body != text else ''
    return head.rstrip('\n') + ('\n\n' if head else '') + block + '\n\n' + body.lstrip('\n')


def collect(ctx: Ctx, sid: str) -> list[str] | None:
    """Lines for this session's work repositories, or None when there is no open note.

    Each repository gets REPO_GIT_CAP in total, and one that does not answer
    in time is left out. Run it outside repo_lock.
    """
    session = state.load_session(ctx, sid)
    rel = session.get('handoff')
    if not rel or not (ctx.repo / rel).is_file():
        return None
    if notes.parse_frontmatter((ctx.repo / rel).read_text(encoding='utf-8',
                                                          errors='replace'))[0].get('status') == 'done':
        return None
    cache = dict(session.get('toplevels') or {})
    known = len(cache)
    started = time.monotonic()
    spent, order = {}, []
    for _, path in state.touched(ctx, sid):
        if time.monotonic() - started > TOTAL_CAP:
            break
        before = time.monotonic()
        top = toplevel(ctx, path, cache)
        if top:
            if top not in spent:
                spent[top] = 0.0
                order.append(top)
            spent[top] += time.monotonic() - before
    if len(cache) != known:
        state.update_session(ctx, sid, lambda s: s.update(toplevels=cache))
    lines = []
    for top in order:
        if time.monotonic() - started > TOTAL_CAP:
            break
        line = repo_summary(ctx, top, timeout=config.REPO_GIT_CAP - spent[top])
        if line:
            lines.append(line)
    return lines


def write_machine_part(ctx: Ctx, sid: str, lines: list[str], now: float) -> bool:
    """Rewrite this host's block when its content changed. Call under repo_lock."""
    rel = state.load_session(ctx, sid).get('handoff')
    if not rel or not lines:
        return False
    path = ctx.repo / rel
    try:
        before = path.stat().st_mtime_ns
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return False
    current = _block_pattern(ctx.host).search(text)
    old = current.group(0).split('\n')[2:-1] if current else []
    # Another session of this host may work on the same task in other
    # repositories: keep its lines, replace the ones for ours.
    merged = {_repo_of(line): line for line in old}
    merged.update({_repo_of(line): line for line in lines})
    lines = list(merged.values())
    if lines == old:
        return False
    stamp = time.strftime('%Y-%m-%d %H:%M', time.localtime(now))
    new = replace_block(text, ctx.host, machine_block(ctx.host, stamp, lines))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(new)
        os.chmod(tmp, path.stat().st_mode & 0o777)
        # Claude may have edited the note since it was read.
        if path.stat().st_mtime_ns != before:
            raise OSError('changed while rewriting')
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        return False
    return True


def update_machine_part(ctx: Ctx, sid: str, now: float) -> bool:
    lines = collect(ctx, sid)
    return bool(lines) and write_machine_part(ctx, sid, lines, now)


def move_done(ctx: Ctx) -> list[str]:
    """Move notes marked done into handoff/done. Return where they went."""
    moved = []
    try:
        candidates = sorted(p for p in ctx.handoff.iterdir() if p.is_file() and p.suffix == '.md')
    except OSError:
        return moved
    for path in candidates:
        try:
            meta = notes.parse_frontmatter(path.read_text(encoding='utf-8', errors='replace'))[0]
        except OSError:
            continue
        if meta.get('status') != 'done':
            continue
        ctx.done.mkdir(parents=True, exist_ok=True)
        target, n = ctx.done / path.name, 1
        while target.exists():
            n += 1
            target = ctx.done / f'{path.stem}-{n}{path.suffix}'
        path.rename(target)
        moved.append(str(target.relative_to(ctx.repo)))
    return moved
