#!/usr/bin/env python3
"""Wake the patrol session on GitHub events without spending model tokens.

Run in the background with --once: the watcher prints the events of one poll
and exits, and its exit wakes the session, which starts it again. Without
--once it keeps running (for the Monitor tool, where each line is an event).
  EVENT notification <reason> <repo>#<number> <title> <url>
  EVENT head <repo>#<number> <old>..<new>
  EVENT window <hour>:00       time to open a 5-hour usage window (WINDOW_HOURS)
  WATCH error <message>        (at most once an hour)
  WATCH stopped                a newer watcher took over (or the machine stops)
  WATCH already running        this session's watcher is still running
  WATCH busy <message>         the lock is held by something else

--check prints "running" when this session's watcher holds the lock, else
"none"; it never starts or stops anything.

Notifications are polled at GitHub's X-Poll-Interval (60 s). Pull requests
named on the "PR:" line of review drafts (~/ai-memory/handoff/*-review.md) are
checked for new commits every HEAD_INTERVAL seconds. Once the review is submitted
and its draft is in handoff/done/, commits alone are no event: the author asks for
the review again, which is a notification. A PR seen for the first time is recorded
silently; each later head change is reported once. Titles in event lines come
from other people: the session treats them as data.

The 5-hour usage window opens at the first request after the last one ended. To have
windows start at WINDOW_HOURS, nothing wakes the session in the QUIET hours, so that no
window is open at the first of them; what happened meanwhile is reported afterwards.

Only one watcher runs. The lock file holds the watcher's pid and the pid of
the claude process it runs under. A new watcher leaves a watcher of the same
claude alone, and stops one left over from another (ended) session.
"""
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any, TextIO

STATE_DIR = Path.home() / '.claude' / 'patrol'
STATE_FILE = STATE_DIR / 'watch.json'
LOCK_FILE = STATE_DIR / 'watch.lock'
HANDOFF = Path(os.environ.get('AI_MEMORY_REPO', Path.home() / 'ai-memory')) / 'handoff'
HEAD_INTERVAL = 600
ERROR_INTERVAL = 3600
MIN_POLL = 60
OVERLAP = timedelta(minutes=15)
TAKEOVER_WAIT = 15
# Local time. A window opened before QUIET starts has ended by its end: they are 5 hours apart.
QUIET = (2, 7)
WINDOW_HOURS = (7, 12, 17)
# A window ends on the hour; a request a little later is sure to open the next one.
WINDOW_DELAY = timedelta(minutes=1)
WINDOW_LATE = timedelta(minutes=30)
SELF = os.path.realpath(__file__)
QUIET_REASONS = {'ci_activity', 'state_change', 'security_alert'}
PR_LINE = re.compile(r'PR:\s*\S*?([\w.-]+/[\w.-]+)#(\d+)')


def gh_json(path: str) -> tuple[dict[str, str], Any]:
    proc = subprocess.run(['gh', 'api', '-i', path], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else 'gh failed')
    return parse_response(proc.stdout)


def parse_response(text: str) -> tuple[dict[str, str], Any]:
    head, sep, body = text.partition('\r\n\r\n')
    if not sep:
        head, _, body = text.partition('\n\n')
    headers = {}
    for line in head.splitlines()[1:]:
        key, _, value = line.partition(':')
        headers[key.strip().lower()] = value.strip()
    return headers, json.loads(body or 'null')


def iso(dt: datetime) -> str:
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def pr_ref(subject_url: str | None, repo: str) -> str:
    tail = (subject_url or '').rstrip('/').rsplit('/', 1)[-1]
    return f'{repo}#{tail}' if tail.isdigit() else repo


def new_notifications(items: list[dict], seen: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """Return event lines for threads not seen at this updated_at, and the new seen map."""
    lines, seen = [], dict(seen)
    for n in sorted(items, key=lambda n: n.get('updated_at', '')):
        tid, updated = str(n.get('id')), n.get('updated_at', '')
        if seen.get(tid) == updated:
            continue
        seen[tid] = updated
        reason = n.get('reason', '?')
        if reason in QUIET_REASONS:
            continue
        repo = (n.get('repository') or {}).get('full_name', '?')
        subject = n.get('subject') or {}
        ref = pr_ref(subject.get('url'), repo)
        title = ' '.join((subject.get('title') or '').split())[:80]
        lines.append(f"EVENT notification {reason} {ref} {title} {subject.get('url') or ''}".rstrip())
    return lines, seen


def draft_refs(handoff: Path) -> set[str]:
    """PRs named in open review drafts."""
    refs = set()
    for path in handoff.glob('*-review.md'):
        try:
            text = path.read_text(errors='ignore')
        except OSError:
            continue
        m = PR_LINE.search(text)
        if m:
            refs.add(f'{m.group(1)}#{m.group(2)}')
    return refs


def head_events(known: dict[str, str], current: dict[str, str | None]) -> tuple[list[str], dict[str, str]]:
    """Return event lines and the updated map of heads. First sight is recorded silently.

    known: last head per PR (full sha); current: {ref: sha or None}.
    """
    lines, known = [], dict(known)
    for ref, new in sorted(current.items()):
        if not new:
            continue
        old = known.get(ref)
        if old and old != new:
            lines.append(f'EVENT head {ref} {old[:7]}..{new[:7]}')
        known[ref] = new
    return lines, known


def load(path: Path, default: dict) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def current_heads(refs: set[str]) -> tuple[dict[str, str | None], list[str]]:
    out, failed = {}, []
    for ref in sorted(refs):
        repo, _, number = ref.partition('#')
        try:
            _, pr = gh_json(f'repos/{repo}/pulls/{number}')
            out[ref] = pr['head']['sha'] if pr.get('state') == 'open' else None
        except Exception:
            out[ref] = None
            failed.append(ref)
    return out, failed


def quiet_left(now: datetime) -> float:
    """Seconds until the quiet hours end, 0 outside them."""
    start, end = QUIET
    if not start <= now.hour < end:
        return 0
    return (now.replace(hour=end, minute=0, second=0, microsecond=0) - now).total_seconds()


def window_due(now: datetime, state: dict) -> list[str]:
    """Return the line that opens a usage window, once per window hour."""
    for hour in WINDOW_HOURS:
        late = now - now.replace(hour=hour, minute=0, second=0, microsecond=0)
        key = f'{now:%F} {hour:02}:00'
        if WINDOW_DELAY <= late < WINDOW_LATE and state.get('last_window') != key:
            state['last_window'] = key
            return [f'EVENT window {hour:02}:00']
    return []


class Errors:

    def __init__(self, state: dict) -> None:
        self.state = state

    def report(self, what: str, exc: Exception) -> None:
        now = time.time()
        if now - self.state.get('last_error', 0) >= ERROR_INTERVAL:
            self.state['last_error'] = now
            emit([f'WATCH error {what}: {type(exc).__name__}: {str(exc)[:200]}'])


class Out:

    def __init__(self) -> None:
        self.count = 0

    def emit(self, lines: list[str]) -> None:
        for line in lines:
            print(line, flush=True)
            self.count += 1


OUT = Out()


def emit(lines: list[str]) -> None:
    OUT.emit(lines)


def poll_notifications(state: dict) -> int:
    now = datetime.now(timezone.utc)
    since = state.get('since') or iso(now)
    headers, items = gh_json(f'notifications?all=true&participating=true&since={since}&per_page=50')
    lines, seen = new_notifications(items or [], state.get('seen', {}))
    emit(lines)
    cutoff = iso(now - timedelta(days=7))
    state['seen'] = {k: v for k, v in seen.items() if v >= cutoff}
    state['since'] = iso(now - OVERLAP)
    return max(MIN_POLL, int(headers.get('x-poll-interval', MIN_POLL)))


def poll_heads(state: dict) -> None:
    refs = draft_refs(HANDOFF)
    current, failed = current_heads(refs)
    lines, known = head_events(state.get('heads', {}), current)
    emit(lines)
    state['heads'] = {r: s for r, s in known.items() if r in refs}
    if failed and len(failed) == len(refs):
        raise RuntimeError(f'could not read {len(failed)} pull requests')


def is_watcher(pid: int) -> bool:
    """Whether the process runs this very script (paths resolved from its cwd)."""
    try:
        cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        cwd = os.readlink(f'/proc/{pid}/cwd')
    except OSError:
        return False
    for arg in cmdline[1:]:
        if arg.endswith(b'watch.py'):
            path = os.path.join(cwd, os.fsdecode(arg))
            if os.path.realpath(path) == SELF:
                return True
    return False


def stop_watcher(pid: int) -> bool:
    """Send SIGTERM only if pid still runs this script.

    A pidfd pins the process so a reused pid cannot receive the signal.
    """
    try:
        fd = os.pidfd_open(pid)
    except (AttributeError, OSError):
        return False
    try:
        if not is_watcher(pid):
            return False
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def parent_of(pid: int) -> int:
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except OSError:
        return 0
    return int(stat.rpartition(')')[2].split()[1])


def owner_claude(pid: int | None = None) -> int:
    """Pid of the nearest ancestor named claude, or 0."""
    pid = parent_of(pid or os.getpid())
    while pid > 1:
        try:
            if Path(f'/proc/{pid}/comm').read_text().strip() == 'claude':
                return pid
        except OSError:
            return 0
        pid = parent_of(pid)
    return 0


def lock_holder(lock: TextIO) -> list[int]:
    lock.seek(0)
    words = lock.read().split()
    words = [int(w) for w in words if w.isdigit()]
    return (words + [0, 0])[:2]


def held(lock: TextIO) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    fcntl.flock(lock, fcntl.LOCK_UN)
    return False


def check(path: Path, owner: int) -> str:
    try:
        lock = open(path, 'a+')
    except OSError:
        return 'none'
    with lock:
        pid, holder_owner = lock_holder(lock)
        same = owner and holder_owner == owner and is_watcher(pid)
        return 'running' if same and held(lock) else 'none'


def take_lock(path: Path, wait: float = TAKEOVER_WAIT, owner: int | None = None) -> tuple[TextIO | None, str]:
    """Hold the lock, stopping a watcher left by another session first.

    Returns (file or None, "ok" | "same" | "busy").
    """
    owner = owner_claude() if owner is None else owner
    lock = open(path, 'a+')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        pid, holder_owner = lock_holder(lock)
        if not (pid and pid != os.getpid() and is_watcher(pid)):
            lock.close()
            return None, 'busy'
        if owner and holder_owner == owner:
            lock.close()
            return None, 'same'
        stop_watcher(pid)
        deadline = time.time() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= deadline:
                    lock.close()
                    return None, 'busy'
                time.sleep(0.5)
    lock.seek(0)
    lock.truncate()
    lock.write(f'{os.getpid()} {owner}')
    lock.flush()
    return lock, 'ok'


def stopped(*_) -> None:
    print('WATCH stopped', flush=True)
    sys.exit(0)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if '--check' in args:
        print(check(LOCK_FILE, owner_claude()), flush=True)
        return 0
    once = '--once' in args
    lock, status = take_lock(LOCK_FILE)
    if status == 'same':
        print('WATCH already running', flush=True)
        return 0
    if lock is None:
        print('WATCH busy: the lock is held by a process that is not a watcher', flush=True)
        return 1
    signal.signal(signal.SIGTERM, stopped)
    for tmp in STATE_DIR.glob(STATE_FILE.name + '.*.tmp'):
        tmp.unlink(missing_ok=True)
    state = load(STATE_FILE, {})
    errors = Errors(state)
    # A watcher started right after another one exited still keeps GitHub's
    # poll interval.
    wait = state.get('next_poll', 0) - time.time()
    if wait > 0:
        time.sleep(min(wait, 300))
    while True:
        quiet = quiet_left(datetime.now())
        if quiet:
            time.sleep(min(quiet, 300))
            continue
        emit(window_due(datetime.now(), state))
        poll = MIN_POLL
        try:
            poll = poll_notifications(state)
        except Exception as exc:
            errors.report('notifications', exc)
        if time.time() - state.get('last_heads', 0) >= HEAD_INTERVAL:
            state['last_heads'] = time.time()
            try:
                poll_heads(state)
            except Exception as exc:
                errors.report('heads', exc)
        state['next_poll'] = time.time() + poll
        save(STATE_FILE, state)
        if once and OUT.count:
            return 0
        time.sleep(poll)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
