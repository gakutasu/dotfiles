"""Git side of the memory sync.

Pull and push are one operation: commit what changed here, fetch, merge, push.
"""

import contextlib
from dataclasses import dataclass
from dataclasses import field
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

from . import index
from . import secrets
from . import state
from .config import BRANCH
from .config import Ctx
from .config import GIT_TIMEOUT

ENTRY = Path(__file__).resolve().parents[2] / '.claude' / 'hooks' / 'memory_sync.py'
UPSTREAM = f'origin/{BRANCH}'
SCP_LIKE = re.compile(r'^([\w.-]+@)?[\w.-]+(?=:(?!//))')
LINK_TARGET = re.compile(r'^\s*[-*]\s*\[[^\]]*\]\(([^)]+)\)')


def _is_index(rel: str) -> bool:
    folder, _, name = rel.rpartition('/')
    return folder == 'memory' and index.is_index(name)


class SyncError(Exception):
    pass


@dataclass
class SyncResult:
    ok: bool = True
    pulled: bool = False
    pushed: bool = False
    blocked: dict = field(default_factory=dict)
    conflicts: list = field(default_factory=list)
    error: str = ''


def ssh_command(ctx: Ctx) -> str:
    # One connection per remote, kept open and shared by every sync, so a
    # fetch costs a round trip instead of a new ssh handshake.
    # The socket path must stay short (108 bytes with ssh's temporary suffix).
    control = shlex.quote(str(Path(os.environ.get('XDG_RUNTIME_DIR') or ctx.state) / 'ai-memsync-%C'))
    return (f'ssh -o ControlMaster=auto -o ControlPath={control} -o ControlPersist=yes'
            ' -o ServerAliveInterval=30 -o ServerAliveCountMax=2 -o ConnectTimeout=3 -o BatchMode=yes')


def _run(cmd: list[str], env: dict[str, str], timeout: float, text: bool = True) -> subprocess.CompletedProcess:
    # Own process group: a timeout must also stop the ssh that git started.
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def git(ctx: Ctx, *args, timeout: float = 10, check: bool = True, text: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, 'GIT_SSH_COMMAND': ssh_command(ctx), 'GIT_TERMINAL_PROMPT': '0'}
    # The user's global hooks (core.hooksPath) are for work repositories.
    # No optional locks: a status that refreshes the index holds index.lock,
    # and a commit of a sync running at that moment fails on it.
    cmd = [
        'git',
        '--no-optional-locks',
        '-C',
        str(ctx.repo),
        '-c',
        'core.hooksPath=/dev/null',
        '-c',
        'commit.gpgsign=false',
        '-c',
        'core.quotePath=false',
        *args,
    ]
    proc = _run(cmd, env, timeout, text)
    if check and proc.returncode != 0:
        err = proc.stderr if text else proc.stderr.decode('utf-8', 'replace')
        raise SyncError(f'git {args[0]}: {_last_line(err) or proc.returncode}')
    return proc


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ''


def _ok(ctx: Ctx, *args) -> bool:
    return git(ctx, *args, check=False).returncode == 0


def changed_files(ctx: Ctx) -> list[str]:
    out = git(ctx, 'status', '--porcelain=v1', '-z', '--untracked-files=all').stdout
    files, entries = [], iter(out.split('\0'))
    for entry in entries:
        if len(entry) < 4:
            continue
        files.append(entry[3:])
        if 'R' in entry[:2] or 'C' in entry[:2]:
            next(entries, None)
    return files


def has_head(ctx: Ctx) -> bool:
    return _ok(ctx, 'rev-parse', '-q', '--verify', 'HEAD')


def has_upstream(ctx: Ctx) -> bool:
    return _ok(ctx, 'rev-parse', '-q', '--verify', f'refs/remotes/{UPSTREAM}')


def ahead(ctx: Ctx) -> bool:
    if not has_head(ctx):
        return False
    if not has_upstream(ctx):
        return True
    return git(ctx, 'rev-list', '--count', f'{UPSTREAM}..HEAD').stdout.strip() != '0'


def unsent(ctx: Ctx) -> bool:
    return bool(changed_files(ctx)) or ahead(ctx)


def notify(ctx: Ctx, msg: str) -> None:
    if os.environ.get('AI_MEMORY_NO_NOTIFY') or not shutil.which('notify-send'):
        return
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        return
    with contextlib.suppress(Exception):
        subprocess.run(
            ['notify-send', 'AI メモリ同期', msg],
            timeout=3,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def _scan_staged(ctx: Ctx) -> dict[str, str]:
    names = git(ctx, 'diff', '--cached', '--name-only', '-z', '--diff-filter=ACMR').stdout
    blocked = {}
    for rel in filter(None, names.split('\0')):
        blob = git(ctx, 'show', f':{rel}', check=False, text=False)
        hits = secrets.scan_text(blob.stdout.decode('utf-8', 'replace')) if blob.returncode == 0 else []
        if hits:
            blocked[rel] = hits[0][1]
    return blocked


def _check_unpushed(ctx: Ctx) -> None:
    """Last line of defence: refuse to push commits that add secret-like text."""
    span = f'{UPSTREAM}..HEAD' if has_upstream(ctx) else 'HEAD'
    # Every blob the push would add, whichever commit holds it: a merge
    # commit or a commit made by hand has not been through the staged scan.
    listed = git(ctx, 'rev-list', '--objects', '--no-object-names', '--filter=object:type=blob', span,
                 timeout=30).stdout
    for blob in listed.split():
        content = git(ctx, 'cat-file', 'blob', blob, check=False, text=False).stdout
        hits = secrets.scan_text(content.decode('utf-8', 'replace'))
        if hits:
            raise SyncError(f'push: secret-like text ({hits[0][1]}) in a commit that is not pushed yet')


def repo_lock(ctx: Ctx) -> contextlib.AbstractContextManager[bool]:
    """Held by whatever rewrites files of the repository outside Claude's own edits."""
    return state.locked(ctx.state / 'git.lock')


def commit_local(ctx: Ctx) -> dict[str, str]:
    """Commit every change that passes the secret scan. Return {path: kind} of the rest."""
    from . import handoff

    handoff.move_done(ctx)
    if not changed_files(ctx):
        blocked = {}
    else:
        # Stage first and scan the staged blobs: what gets committed is
        # exactly what was scanned, even if the file changes meanwhile.
        git(ctx, 'add', '-A')
        blocked = _scan_staged(ctx)
        if blocked:
            unstage = ('reset', '-q', '--') if has_head(ctx) else ('rm', '--cached', '-q', '--ignore-unmatch', '--')
            git(ctx, *unstage, *blocked)
    old = state.load_global(ctx).get('blocked') or {}
    if blocked != old:
        state.update_global(ctx, lambda g: g.update(blocked=blocked))
    fresh = sorted(set(blocked) - set(old))
    if fresh:
        state.log(ctx, f"secret scan: not committing {', '.join(fresh)}")
        notify(ctx, f"秘密らしき文字列があるため同期しません: {', '.join(fresh)}")
    if git(ctx, 'diff', '--cached', '--quiet', check=False).returncode == 1:
        git(ctx, 'commit', '-q', '-m', f"sync: {ctx.host} {time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
    return blocked


def _ssh_target(ctx: Ctx) -> str | None:
    url = git(ctx, 'remote', 'get-url', 'origin', check=False).stdout.strip()
    if url.startswith('ssh://'):
        return url[len('ssh://'):].split('/', 1)[0]
    match = SCP_LIKE.match(url)
    return match.group(0) if match else None


def close_ssh(ctx: Ctx) -> None:
    """Drop the shared connection, which may be dead after a network change."""
    target = _ssh_target(ctx)
    if not target:
        return
    with contextlib.suppress(Exception):
        _run(shlex.split(ssh_command(ctx)) + ['-O', 'exit', target], os.environ.copy(), 3)


def fetch(ctx: Ctx) -> None:
    err = ''
    for attempt in range(2):
        try:
            proc = git(ctx, 'fetch', '--quiet', 'origin', timeout=GIT_TIMEOUT, check=False)
            if proc.returncode == 0:
                return
            err = _last_line(proc.stderr)
        except subprocess.TimeoutExpired:
            err = 'timed out'
        if attempt == 0:
            close_ssh(ctx)
    raise SyncError(f'fetch: {err}')


def unmerged(ctx: Ctx) -> list[str]:
    out = git(ctx, 'diff', '--name-only', '--diff-filter=U', '-z').stdout
    return [name for name in out.split('\0') if name]


def conflict_name(ctx: Ctx, rel: str) -> str:
    path = Path(rel)
    stem = f'{path.stem}.conflict-{ctx.host}'
    candidate, n = path.with_name(stem + path.suffix), 1
    while (ctx.repo / candidate).exists():
        n += 1
        candidate = path.with_name(f'{stem}-{n}{path.suffix}')
    return str(candidate)


def _stage(ctx: Ctx, number: int, rel: str) -> bytes | None:
    proc = git(ctx, 'show', f':{number}:{rel}', check=False, text=False)
    return proc.stdout if proc.returncode == 0 else None


def resolve_conflicts(ctx: Ctx, keep_worktree: bool = False) -> list[str]:
    """Finish a conflicted merge without losing either side. Return the copies made.

    keep_worktree is for a merge found half done: the files may have been
    edited since, so their current content is kept as a copy too.
    """
    copies = []
    for rel in unmerged(ctx):
        ours, theirs = _stage(ctx, 2, rel), _stage(ctx, 3, rel)
        path = ctx.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        edited = None
        if keep_worktree and path.is_file() and path.read_bytes() not in (ours, theirs):
            edited = path.read_bytes()
        if ours is None and theirs is None:
            git(ctx, 'rm', '-q', '--cached', '--ignore-unmatch', '--', rel)
            continue
        if ours is not None and theirs is not None and _is_index(rel):
            lines = dict.fromkeys((ours + b'\n' + theirs).decode('utf-8', 'replace').splitlines())
            path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        elif ours is not None and theirs is not None:
            # Theirs keeps the name so both machines end up with the same file.
            copy = conflict_name(ctx, rel)
            (ctx.repo / copy).write_bytes(ours)
            path.write_bytes(theirs)
            git(ctx, 'add', '--', copy)
            copies.append(copy)
        else:
            path.write_bytes(theirs if ours is None else ours)
        git(ctx, 'add', '--', rel)
        if edited is not None:
            copy = conflict_name(ctx, rel)
            (ctx.repo / copy).write_bytes(edited)
            git(ctx, 'add', '--', copy)
            copies.append(copy)
    if unmerged(ctx):
        git(ctx, 'merge', '--abort', check=False)
        raise SyncError('merge: conflicts left unresolved')
    git(ctx, 'commit', '-q', '--no-edit')
    return copies


def _set_aside_blocked(ctx: Ctx, blocked: dict[str, str]) -> bool:
    """Move files held back by the secret scan out of the way of a merge."""
    moved = False
    for rel in blocked:
        path = ctx.repo / rel
        if not path.is_file():
            continue
        path.rename(ctx.repo / conflict_name(ctx, rel))
        git(ctx, 'checkout', '-q', '--', rel, check=False)
        moved = True
    return moved


def _merge(ctx: Ctx, result: SyncResult) -> None:
    proc = git(ctx, 'merge', '--no-edit', '--quiet', UPSTREAM, check=False, timeout=30)
    if proc.returncode != 0 and not unmerged(ctx) and _set_aside_blocked(ctx, result.blocked):
        proc = git(ctx, 'merge', '--no-edit', '--quiet', UPSTREAM, check=False, timeout=30)
    if proc.returncode == 0:
        return
    if not unmerged(ctx):
        git(ctx, 'merge', '--abort', check=False)
        raise SyncError(f'merge: {_last_line(proc.stderr) or _last_line(proc.stdout)}')
    result.conflicts += resolve_conflicts(ctx)
    state.log(ctx, f"conflict: kept local versions as {', '.join(result.conflicts) or '(none)'}")


def _tidy_indexes(ctx: Ctx, base: str | None, blocked: dict[str, str]) -> None:
    on_disk = {p.name for p in ctx.memory.iterdir()} if ctx.memory.is_dir() else set()
    gone = set()
    if base:
        tracked = git(ctx, 'ls-tree', '--name-only', '-z', base, 'memory/', check=False).stdout
        gone = {Path(name).name for name in tracked.split('\0') if name} - on_disk
    for name in sorted(filter(index.is_index, on_disk)):
        if f'memory/{name}' not in blocked:
            _tidy_index(ctx, f'memory/{name}', base, on_disk, gone)


def _tidy_index(ctx: Ctx, rel: str, base: str | None, on_disk: set[str], gone: set[str]) -> None:
    path = ctx.repo / rel
    try:
        read_at = path.stat().st_mtime_ns
        text = path.read_text(encoding='utf-8')
    except OSError:
        return
    base_text = None
    if base:
        shown = git(ctx, 'show', f'{base}:{rel}', check=False)
        base_text = shown.stdout if shown.returncode == 0 else None
    # Only a file git has seen deleted counts as missing: the line of a memory
    # that is being written right now may be ahead of its file.
    targets = {m.group(1) for m in map(LINK_TARGET.match, text.splitlines()) if m}
    tidy = index.tidy_index(text, on_disk | (targets - gone), base_text)
    if tidy != text:
        # Claude may be adding a line right now; the next merge tidies again.
        if path.stat().st_mtime_ns != read_at:
            return
        path.write_text(tidy, encoding='utf-8')
        git(ctx, 'add', '--', rel)
        git(ctx, 'commit', '-q', '-m', 'sync: tidy index')


def _sync_locked(ctx: Ctx, result: SyncResult) -> None:
    if _ok(ctx, 'rev-parse', '-q', '--verify', 'MERGE_HEAD'):
        # A sync died mid-merge. Both sides are still in the index, so finish
        # it the usual way; aborting could drop what was written since.
        try:
            result.conflicts = resolve_conflicts(ctx, keep_worktree=True)
        except SyncError:
            git(ctx, 'merge', '--abort', check=False)
    result.blocked = commit_local(ctx)
    for attempt in range(2):
        fetch(ctx)
        if has_upstream(ctx) and has_head(ctx):
            if not _ok(ctx, 'merge-base', '--is-ancestor', UPSTREAM, 'HEAD'):
                base = git(ctx, 'merge-base', 'HEAD', UPSTREAM, check=False).stdout.strip()
                _merge(ctx, result)
                result.pulled = True
                _tidy_indexes(ctx, base, result.blocked)
        elif has_upstream(ctx):
            git(ctx, 'checkout', '-q', '-B', BRANCH, UPSTREAM)
            result.pulled = True
        if not ahead(ctx):
            return
        _check_unpushed(ctx)
        push = git(ctx, 'push', '--quiet', 'origin', f'HEAD:{BRANCH}', timeout=GIT_TIMEOUT, check=False)
        if push.returncode == 0:
            result.pushed = True
            return
        if attempt == 1:
            raise SyncError(f'push: {_last_line(push.stderr)}')


def sync(ctx: Ctx) -> SyncResult:
    """Commit, fetch, merge and push. Never raises; failures are counted and logged."""
    result = SyncResult()
    try:
        with contextlib.ExitStack() as queue:
            # A sync that is already waiting will pick up whatever changed.
            if not queue.enter_context(state.locked(ctx.state / 'sync.queued', blocking=False)):
                return result
            with repo_lock(ctx):
                queue.close()
                now = time.time()
                state.update_global(ctx, lambda g: g.update(pull_attempt=now, sync_start=now))
                try:
                    _sync_locked(ctx, result)
                finally:
                    state.update_global(ctx, lambda g: g.update(sync_end=time.time()))
        state.update_global(ctx, lambda g: g.update(fail_count=0, last_success=time.time(), last_error=''))
    except Exception as exc:  # noqa: BLE001
        result.ok = False
        result.error = _last_line(str(exc)) or type(exc).__name__
        failed = state.update_global(
            ctx, lambda g: g.update(fail_count=int(g.get('fail_count') or 0) + 1, last_error=result.error))
        state.log(ctx, f"sync failed ({failed['fail_count']}): {result.error}")
        with contextlib.suppress(Exception):
            if failed['fail_count'] == 1 and ahead(ctx):
                notify(ctx, f'メモリを送れませんでした。次の機会にやり直します: {result.error}')
    return result


def spawn(ctx: Ctx, *args) -> subprocess.Popen:
    """Start the entry script detached from the hook that calls it."""
    env = {
        **os.environ,
        'AI_MEMORY_REPO': str(ctx.repo),
        'AI_MEMORY_STATE': str(ctx.state),
        'AI_MEMORY_HOST': ctx.host,
    }
    return subprocess.Popen(
        [sys.executable, str(ENTRY), *args],
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def request_sync(ctx: Ctx, wait: float = 0) -> bool:
    """Run a sync in the background. With wait, return whether it finished in time."""
    asked = time.time()
    state.update_global(ctx, lambda g: g.update(pull_attempt=asked))
    spawn(ctx, 'sync')
    # The spawned process may leave the work to a sync that is already
    # queued, so its exit proves nothing: watch for a run that began after
    # the request.
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(0.05)
        g = state.load_global(ctx)
        if g.get('sync_start', 0) >= asked and g.get('sync_end', 0) >= g.get('sync_start', 0):
            return True
    return False
