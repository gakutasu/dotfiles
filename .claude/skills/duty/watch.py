#!/usr/bin/env python3
"""Wake the duty session on GitHub events without spending model tokens.

Run under the Monitor tool: every stdout line wakes the session.
  EVENT notification <reason> <repo>#<number> <title> <url>
  EVENT head <repo>#<number> <old>..<new>
  WATCH error <message>        (at most once an hour)

Notifications are polled at GitHub's X-Poll-Interval (60 s). Pull requests
listed in ~/.claude/duty/heads.json ({"owner/repo#n": "<head sha>"}, written
by the duty session after each draft) are checked for new commits every
HEAD_INTERVAL seconds.
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_DIR = Path.home() / ".claude" / "duty"
SEEN_FILE = STATE_DIR / "watch.json"
HEADS_FILE = STATE_DIR / "heads.json"
HEAD_INTERVAL = 600
ERROR_INTERVAL = 3600
MIN_POLL = 60


def gh_json(path):
    proc = subprocess.run(["gh", "api", "-i", path], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip().splitlines()[-1:] or "gh failed")
    head, _, body = proc.stdout.partition("\r\n\r\n")
    if not body:
        head, _, body = proc.stdout.partition("\n\n")
    headers = {}
    for line in head.splitlines()[1:]:
        key, _, value = line.partition(":")
        headers[key.strip().lower()] = value.strip()
    return headers, json.loads(body or "null")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def pr_ref(subject_url, repo):
    tail = (subject_url or "").rstrip("/").rsplit("/", 1)[-1]
    return f"{repo}#{tail}" if tail.isdigit() else repo


def new_notifications(items, seen):
    """Return event lines for threads not seen at this updated_at, and the new seen map."""
    lines, seen = [], dict(seen)
    for n in sorted(items, key=lambda n: n.get("updated_at", "")):
        tid, updated = str(n.get("id")), n.get("updated_at", "")
        if seen.get(tid) == updated:
            continue
        seen[tid] = updated
        repo = (n.get("repository") or {}).get("full_name", "?")
        subject = n.get("subject") or {}
        ref = pr_ref(subject.get("url"), repo)
        title = " ".join((subject.get("title") or "").split())[:80]
        lines.append(f"EVENT notification {n.get('reason', '?')} {ref} {title} {subject.get('url') or ''}".rstrip())
    return lines, seen


def head_events(heads, current):
    """heads: recorded {ref: sha}; current: {ref: sha or None}."""
    lines = []
    for ref, old in sorted(heads.items()):
        new = current.get(ref)
        if new and old and new != old:
            lines.append(f"EVENT head {ref} {old[:7]}..{new[:7]}")
    return lines


def load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def current_heads(refs):
    out = {}
    for ref in refs:
        repo, _, number = ref.partition("#")
        try:
            _, pr = gh_json(f"repos/{repo}/pulls/{number}")
            out[ref] = pr["head"]["sha"] if pr.get("state") == "open" else None
        except Exception:
            out[ref] = None
    return out


def emit(lines):
    for line in lines:
        print(line, flush=True)


def main():
    state = load(SEEN_FILE, {})
    seen = state.get("seen", {})
    since = state.get("since") or iso(datetime.now(timezone.utc))
    last_heads = 0.0
    last_error = 0.0
    reported_heads = {}
    while True:
        poll = MIN_POLL
        try:
            now = datetime.now(timezone.utc)
            headers, items = gh_json(f"notifications?all=true&participating=true&since={since}&per_page=50")
            poll = max(MIN_POLL, int(headers.get("x-poll-interval", MIN_POLL)))
            lines, seen = new_notifications(items or [], seen)
            emit(lines)
            since = iso(now - timedelta(minutes=5))
            cutoff = iso(now - timedelta(days=7))
            seen = {k: v for k, v in seen.items() if v >= cutoff}
            if time.time() - last_heads >= HEAD_INTERVAL:
                last_heads = time.time()
                heads = load(HEADS_FILE, {})
                current = current_heads(list(heads))
                fresh = {r: s for r, s in current.items() if s and reported_heads.get(r) != s}
                emit(head_events(heads, fresh))
                reported_heads.update(fresh)
            save(SEEN_FILE, {"since": since, "seen": seen})
        except Exception as exc:
            if time.time() - last_error >= ERROR_INTERVAL:
                last_error = time.time()
                print(f"WATCH error {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        time.sleep(poll)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
