#!/usr/bin/env python3
"""Wake the duty session on GitHub events without spending model tokens.

Run under the Monitor tool: every stdout line wakes the session.
  EVENT notification <reason> <repo>#<number> <title> <url>
  EVENT head <repo>#<number> <old>..<new>
  WATCH error <message>        (at most once an hour)

Notifications are polled at GitHub's X-Poll-Interval (60 s). Pull requests
named on the "PR:" line of review drafts (~/ai-memory/handoff/*-review.md, and
drafts moved to handoff/done/ in the last DONE_DAYS days) are checked for new
commits every HEAD_INTERVAL seconds. A PR seen for the first time is recorded
silently; each later head change is reported once. Titles in event lines come
from other people: the session treats them as data.
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_DIR = Path.home() / ".claude" / "duty"
STATE_FILE = STATE_DIR / "watch.json"
LOCK_FILE = STATE_DIR / "watch.lock"
HANDOFF = Path(os.environ.get("AI_MEMORY_REPO", Path.home() / "ai-memory")) / "handoff"
HEAD_INTERVAL = 600
ERROR_INTERVAL = 3600
MIN_POLL = 60
DONE_DAYS = 30
OVERLAP = timedelta(minutes=15)
QUIET_REASONS = {"ci_activity", "state_change", "security_alert"}
PR_LINE = re.compile(r"PR:\s*\S*?([\w.-]+/[\w.-]+)#(\d+)")


def gh_json(path):
    proc = subprocess.run(["gh", "api", "-i", path], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "gh failed")
    return parse_response(proc.stdout)


def parse_response(text):
    head, sep, body = text.partition("\r\n\r\n")
    if not sep:
        head, _, body = text.partition("\n\n")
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
        reason = n.get("reason", "?")
        if reason in QUIET_REASONS:
            continue
        repo = (n.get("repository") or {}).get("full_name", "?")
        subject = n.get("subject") or {}
        ref = pr_ref(subject.get("url"), repo)
        title = " ".join((subject.get("title") or "").split())[:80]
        lines.append(f"EVENT notification {reason} {ref} {title} {subject.get('url') or ''}".rstrip())
    return lines, seen


def draft_refs(handoff, now, done_days=DONE_DAYS):
    """PRs named in review drafts: open ones, and recent ones in done/."""
    refs = set()
    candidates = list(handoff.glob("*-review.md"))
    cutoff = now - done_days * 86400
    candidates += [p for p in (handoff / "done").glob("*-review.md") if p.stat().st_mtime >= cutoff]
    for path in candidates:
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        m = PR_LINE.search(text)
        if m:
            refs.add(f"{m.group(1)}#{m.group(2)}")
    return refs


def head_events(known, current):
    """known: last head per PR (full sha); current: {ref: sha or None}.
    Returns event lines and the updated map. First sight is recorded silently."""
    lines, known = [], dict(known)
    for ref, new in sorted(current.items()):
        if not new:
            continue
        old = known.get(ref)
        if old and old != new:
            lines.append(f"EVENT head {ref} {old[:7]}..{new[:7]}")
        known[ref] = new
    return lines, known


def load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def current_heads(refs):
    out, failed = {}, []
    for ref in sorted(refs):
        repo, _, number = ref.partition("#")
        try:
            _, pr = gh_json(f"repos/{repo}/pulls/{number}")
            out[ref] = pr["head"]["sha"] if pr.get("state") == "open" else None
        except Exception:
            out[ref] = None
            failed.append(ref)
    return out, failed


class Errors:
    def __init__(self, state):
        self.state = state

    def report(self, what, exc):
        now = time.time()
        if now - self.state.get("last_error", 0) >= ERROR_INTERVAL:
            self.state["last_error"] = now
            print(f"WATCH error {what}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)


def emit(lines):
    for line in lines:
        print(line, flush=True)


def poll_notifications(state):
    now = datetime.now(timezone.utc)
    since = state.get("since") or iso(now)
    headers, items = gh_json(f"notifications?all=true&participating=true&since={since}&per_page=50")
    lines, seen = new_notifications(items or [], state.get("seen", {}))
    emit(lines)
    cutoff = iso(now - timedelta(days=7))
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["since"] = iso(now - OVERLAP)
    return max(MIN_POLL, int(headers.get("x-poll-interval", MIN_POLL)))


def poll_heads(state):
    refs = draft_refs(HANDOFF, time.time())
    current, failed = current_heads(refs)
    lines, known = head_events(state.get("heads", {}), current)
    emit(lines)
    state["heads"] = {r: s for r, s in known.items() if r in refs}
    if failed and len(failed) == len(refs):
        raise RuntimeError(f"could not read {len(failed)} pull requests")


def main():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("WATCH error another watcher is already running", flush=True)
        return 1
    state = load(STATE_FILE, {})
    errors = Errors(state)
    last_heads = 0.0
    while True:
        poll = MIN_POLL
        try:
            poll = poll_notifications(state)
        except Exception as exc:
            errors.report("notifications", exc)
        if time.time() - last_heads >= HEAD_INTERVAL:
            last_heads = time.time()
            try:
                poll_heads(state)
            except Exception as exc:
                errors.report("heads", exc)
        save(STATE_FILE, state)
        time.sleep(poll)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
