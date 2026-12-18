"""State kept outside the repository: one global file, one per session, locks and a log."""

import contextlib
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path

LOG_LIMIT = 1_000_000


def log(ctx, msg):
    try:
        ctx.state.mkdir(parents=True, exist_ok=True)
        path = ctx.state / "sync.log"
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            data = path.read_bytes()
            path.write_bytes(data[len(data) // 2:])
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {os.getpid()} {msg}\n")
    except OSError:
        pass


@contextlib.contextmanager
def locked(path, blocking=True):
    """Hold an flock on path. Yields whether the lock was taken."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _update(ctx, path, fn):
    with locked(ctx.state / "state.lock"):
        data = _read(path)
        fn(data)
        _write(path, data)
    return data


def _session_path(ctx, sid, suffix=".json"):
    # Session ids are UUIDs, but they come from hook input.
    safe = "".join(c for c in str(sid) if c.isalnum() or c in "-_") or "unknown"
    return ctx.state / "sessions" / (safe + suffix)


def load_global(ctx):
    return _read(ctx.state / "global.json")


def update_global(ctx, fn):
    return _update(ctx, ctx.state / "global.json", fn)


def load_session(ctx, sid):
    return _read(_session_path(ctx, sid))


def update_session(ctx, sid, fn):
    return _update(ctx, _session_path(ctx, sid), fn)


def add_touched(ctx, sid, path, at):
    target = _session_path(ctx, sid, ".touched")
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps([at, path], ensure_ascii=False) + "\n"
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def touched(ctx, sid):
    try:
        lines = _session_path(ctx, sid, ".touched").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            at, path = json.loads(line)
            out.append((float(at), str(path)))
        except (ValueError, TypeError):
            continue
    return out


def prune_sessions(ctx, older_than=30 * 86400):
    limit = time.time() - older_than
    try:
        entries = list((ctx.state / "sessions").iterdir())
    except OSError:
        return
    for entry in entries:
        with contextlib.suppress(OSError):
            if entry.stat().st_mtime < limit:
                entry.unlink()
