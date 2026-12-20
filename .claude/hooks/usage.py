#!/usr/bin/env python3
"""Claude and Codex rate limit usage, with a policy for choosing models.

  usage.py [--line] [--max-age SECONDS] [--fable-cap N] [--day-cap N]
           [--night-cap N] [--weekly-cap N]

Claude usage comes from `claude -p /usage` (no API call), cached for
--max-age seconds. Codex usage comes from the newest ~/.codex/sessions
rollout file. Prints one JSON line, or a human-readable line with --line.
Never fails: what cannot be read becomes null and the exit code is 0.
"""
import argparse
import datetime
import glob
import json
import math
import os
import subprocess
import sys
import time

CACHE = os.path.expanduser("~/.cache/claude-statusline/usage.json")
CODEX_SESSIONS = os.path.expanduser("~/.codex/sessions")
PROBE_ENV = "CLAUDE_USAGE_PROBE"
PROBE_CMD = ["claude", "--setting-sources", "", "--no-session-persistence",
             "-p", "/usage", "--output-format", "stream-json", "--verbose"]
PROBE_TIMEOUT = 60
MAX_AGE = 300

FABLE_CAP = 70
DAY_CAP = 50
NIGHT_CAP = 85
WEEKLY_CAP = 80
DAY_HOURS = (9, 19)
# Parallel away-mode workers: min(MAX, by 5h headroom, by weekly headroom per day left).
WORKERS_MAX = 4
WORKERS_SESSION_CAP = 60
WORKERS_SESSION_STEP = 12
WORKERS_WEEKLY_STEP = 1.5


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def epoch(value):
    if number(value) is not None:
        return int(value)
    if isinstance(value, str):
        try:
            return int(datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    return None


def find_rate_limits(obj, depth=0):
    if depth > 20:
        return None
    if isinstance(obj, dict):
        limits = obj.get("rate_limits")
        if isinstance(limits, dict) and isinstance(limits.get("limits"), list):
            return limits
        children = obj.values()
    elif isinstance(obj, list):
        children = obj
    else:
        return None
    for child in children:
        found = find_rate_limits(child, depth + 1)
        if found is not None:
            return found
    return None


def window(percent, resets_at):
    percent = number(percent)
    if percent is None:
        return None
    return {"percent": percent, "resets_at": epoch(resets_at)}


def parse_claude(text):
    """Parse the stream-json output of `claude -p /usage`."""
    for line in text.splitlines():
        try:
            limits = find_rate_limits(json.loads(line))
        except ValueError:
            continue
        if limits is None:
            continue
        result = {"session": None, "weekly_all": None, "scoped": {}}
        for item in limits["limits"]:
            if not isinstance(item, dict):
                continue
            w = window(item.get("percent"), item.get("resets_at"))
            if w is None:
                continue
            kind = item.get("kind")
            if kind in ("session", "weekly_all"):
                result[kind] = w
            elif kind == "weekly_scoped":
                scope = item.get("scope") or {}
                model = scope.get("model") if isinstance(scope, dict) else None
                name = model.get("display_name") if isinstance(model, dict) else None
                if name:
                    result["scoped"][str(name)] = w
        return result
    return None


def parse_codex_lines(lines):
    """The last Codex rate limits in rollout lines, or None."""
    found = None
    for line in lines:
        if "rate_limits" not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        payload = event.get("payload") if isinstance(event, dict) else None
        limits = payload.get("rate_limits") if isinstance(payload, dict) else None
        if not isinstance(limits, dict):
            continue
        result = {}
        for key in ("primary", "secondary"):
            w = limits.get(key)
            result[key] = window(w.get("used_percent"), w.get("resets_at")) if isinstance(w, dict) else None
        if result["primary"] is None and result["secondary"] is None:
            continue
        result["as_of"] = epoch(event.get("timestamp"))
        found = result
    return found


def read_codex(root=CODEX_SESSIONS):
    try:
        files = glob.glob(os.path.join(root, "**", "rollout-*.jsonl"), recursive=True)
        files.sort(key=os.path.getmtime, reverse=True)
    except OSError:
        return None
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                found = parse_codex_lines(f)
            if found is not None:
                if found["as_of"] is None:
                    found["as_of"] = int(os.path.getmtime(path))
                return found
        except OSError:
            continue
    return None


def current(w, now):
    """A window whose reset time has passed counts as 0%."""
    if not isinstance(w, dict):
        return None
    resets_at = w.get("resets_at")
    if resets_at is not None and resets_at <= now:
        return {"percent": 0, "resets_at": None}
    return w


def expire(claude, codex, now):
    if claude is not None:
        claude = {"session": current(claude.get("session"), now),
                  "weekly_all": current(claude.get("weekly_all"), now),
                  "scoped": {k: current(v, now) for k, v in (claude.get("scoped") or {}).items()}}
    if codex is not None:
        codex = dict(codex, primary=current(codex.get("primary"), now),
                     secondary=current(codex.get("secondary"), now))
    return claude, codex


def is_daytime(local):
    return local.tm_wday < 5 and DAY_HOURS[0] <= local.tm_hour < DAY_HOURS[1]


def policy(claude, local, fable_cap=FABLE_CAP, day_cap=DAY_CAP, night_cap=NIGHT_CAP,
           weekly_cap=WEEKLY_CAP):
    """local: time.struct_time in local time."""
    if claude is None:
        return {"fable_ok": None, "autonomous_ok": None, "light_only": None,
                "reasons": ["claude usage unavailable"]}
    reasons = []
    fable = next((v for k, v in (claude.get("scoped") or {}).items() if "fable" in k.lower()),
                 None)
    if fable is None:
        fable_ok = True
    else:
        fable_ok = fable["percent"] < fable_cap
        if not fable_ok:
            reasons.append(f"Fable weekly {fable['percent']:.0f}% >= {fable_cap:g}%")

    weekly = claude.get("weekly_all")
    if weekly is None:
        light_only = None
        reasons.append("weekly usage unknown")
    else:
        light_only = weekly["percent"] >= weekly_cap
        if light_only:
            reasons.append(f"weekly {weekly['percent']:.0f}% >= {weekly_cap:g}%")

    session = claude.get("session")
    daytime = is_daytime(local)
    cap = day_cap if daytime else night_cap
    if session is None:
        session_ok = None
        reasons.append("5h usage unknown")
    else:
        session_ok = session["percent"] < cap
        if not session_ok:
            label = "daytime" if daytime else "off-hours"
            reasons.append(f"5h {session['percent']:.0f}% >= {label} cap {cap:g}%")

    if session_ok is False or light_only is True:
        autonomous_ok = False
    elif session_ok is None or light_only is None:
        autonomous_ok = None
    else:
        autonomous_ok = True
    return {"fable_ok": fable_ok, "autonomous_ok": autonomous_ok, "light_only": light_only,
            "reasons": reasons}


def max_workers(claude, now, weekly_cap=WEEKLY_CAP):
    """How many away-mode worker sessions may run at once; None when usage is unknown."""
    session = (claude or {}).get("session")
    weekly = (claude or {}).get("weekly_all")
    if session is None or weekly is None:
        return None
    by_session = math.floor((WORKERS_SESSION_CAP - session["percent"]) / WORKERS_SESSION_STEP)
    resets_at = weekly.get("resets_at")
    days_left = 7.0 if resets_at is None else max((resets_at - now) / 86400, 0.5)
    by_weekly = math.floor((weekly_cap - weekly["percent"]) / days_left / WORKERS_WEEKLY_STEP)
    return max(0, min(WORKERS_MAX, by_session, by_weekly))


def build(claude, codex, now, local, caps, updated_at=None):
    claude, codex = expire(claude, codex, now)
    p = policy(claude, local, **caps)
    p["max_workers"] = max_workers(claude, now, caps.get("weekly_cap", WEEKLY_CAP))
    return {"updated_at": int(now if updated_at is None else updated_at), "claude": claude,
            "codex": codex, "policy": p}


def reset_at(resets_at, now):
    if resets_at is None or resets_at <= now:
        return ""
    fmt = "%H:%M" if resets_at - now < 20 * 3600 else "%m/%d %H:%M"
    return " -> " + time.strftime(fmt, time.localtime(resets_at))


def pct(w):
    return "?" if w is None else f"{w['percent']:.0f}%"


def render_line(data, now):
    parts = []
    claude = data.get("claude")
    if claude is None:
        parts.append("Claude 不明")
    else:
        session = claude.get("session")
        parts.append(f"Claude 5h {pct(session)}{reset_at(session and session['resets_at'], now)}")
        parts.append(f"週 {pct(claude.get('weekly_all'))}")
        for name, w in sorted((claude.get("scoped") or {}).items()):
            parts.append(f"{name} 週 {pct(w)}{reset_at(w and w['resets_at'], now)}")
    codex = data.get("codex")
    if codex is None:
        parts.append("Codex 不明")
    else:
        parts.append(f"Codex 5h {pct(codex.get('primary'))}")
        parts.append(f"週 {pct(codex.get('secondary'))}")
    return " | ".join(parts)


def load_cache(path=None):
    try:
        path = path or CACHE
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and number(data.get("updated_at")) is not None:
            return data
    except (OSError, ValueError):
        pass
    return None


def save_cache(claude, now, path=None):
    path = path or CACHE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"updated_at": int(now), "claude": claude}, f)
    os.replace(tmp, path)


def probe_claude():
    try:
        proc = subprocess.run(PROBE_CMD, capture_output=True, text=True, timeout=PROBE_TIMEOUT,
                              stdin=subprocess.DEVNULL, cwd=os.path.expanduser("~"),
                              env=dict(os.environ, **{PROBE_ENV: "1"}))
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_claude(proc.stdout)


def claude_usage(now, max_age, env=os.environ):
    """(claude, updated_at). Uses the cache when fresh or when probing would recurse."""
    cache = load_cache()
    cached = cache.get("claude") if cache else None
    if cache and (env.get(PROBE_ENV) or 0 <= now - cache["updated_at"] < max_age):
        return cached, cache["updated_at"]
    if env.get(PROBE_ENV):
        return None, now
    claude = probe_claude()
    if claude is None:
        return None, now
    try:
        save_cache(claude, now)
    except OSError:
        pass
    return claude, now


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--line", action="store_true")
    parser.add_argument("--workers", action="store_true", help="print only max_workers")
    parser.add_argument("--max-age", type=int, default=MAX_AGE)
    parser.add_argument("--fable-cap", type=float, default=FABLE_CAP)
    parser.add_argument("--day-cap", type=float, default=DAY_CAP)
    parser.add_argument("--night-cap", type=float, default=NIGHT_CAP)
    parser.add_argument("--weekly-cap", type=float, default=WEEKLY_CAP)
    args = parser.parse_args()
    caps = {"fable_cap": args.fable_cap, "day_cap": args.day_cap,
            "night_cap": args.night_cap, "weekly_cap": args.weekly_cap}
    now = time.time()
    try:
        claude, updated_at = claude_usage(now, args.max_age)
    except Exception:
        claude, updated_at = None, now
    try:
        codex = read_codex()
    except Exception:
        codex = None
    try:
        data = build(claude, codex, now, time.localtime(now), caps, updated_at)
        if args.workers:
            w = data["policy"]["max_workers"]
            print(0 if w is None else w)
        else:
            print(render_line(data, now) if args.line else json.dumps(data, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"updated_at": int(now), "claude": None, "codex": None,
                          "policy": None, "error": f"{type(e).__name__}: {e}"}))


if __name__ == "__main__":
    main()
