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
from collections.abc import Iterable
from collections.abc import Mapping
import datetime
import glob
import json
import math
import os
import re
import subprocess
import time
import zoneinfo

CACHE = os.path.expanduser('~/.cache/claude-statusline/usage.json')
CODEX_SESSIONS = os.path.expanduser('~/.codex/sessions')
PROBE_ENV = 'CLAUDE_USAGE_PROBE'
PROBE_CMD = [
    'claude', '--setting-sources', '', '--no-session-persistence', '-p', '/usage', '--output-format', 'stream-json',
    '--verbose'
]
PROBE_TIMEOUT = 60
MAX_AGE = 300

FABLE_CAP = 70
DAY_CAP = 50
NIGHT_CAP = 85
WEEKLY_CAP = 80
DAY_HOURS = (9, 19)
HISTORY = os.path.expanduser('~/.cache/claude-statusline/usage-history.jsonl')
HISTORY_KEEP = 8 * 86400
# Away-mode parallelism. Start no more agents than keep the 5h window under its cap
# until it resets, at the measured burn per agent; the weekly window is a daily budget.
WORKERS_MAX = 4
AGENT_RATE = 9.0  # 5h points per agent-hour (opus, measured 2026-12-20) until measured
AGENT_RATE_RANGE = (3.0, 30.0)
RATE_WINDOW = 3600  # seconds of history used to measure the burn rate
RATE_MIN_SPAN = 600


def number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def epoch(value: object) -> int | None:
    if number(value) is not None:
        return int(value)
    if isinstance(value, str):
        try:
            return int(datetime.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp())
        except ValueError:
            return None
    return None


def find_rate_limits(obj: object, depth: int = 0) -> dict | None:
    if depth > 20:
        return None
    if isinstance(obj, dict):
        limits = obj.get('rate_limits')
        if isinstance(limits, dict) and isinstance(limits.get('limits'), list):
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


def window(percent: object, resets_at: object) -> dict | None:
    percent = number(percent)
    if percent is None:
        return None
    return {'percent': percent, 'resets_at': epoch(resets_at)}


TEXT_LIMIT = re.compile(r'^Current (session|week \((.+?)\)): (\d+(?:\.\d+)?)% used'
                        r'(?:.*?· resets (\w{3} \d{1,2}), (\d{1,2})(?::(\d{2}))?(am|pm) \(([\w/+-]+)\))?')


def text_reset(day: str, hour: str, minute: str | None, ampm: str, tz: str, now: float) -> int | None:
    """Epoch of 'Dec 24', 10, None, 'am', 'Asia/Tokyo': the next such time from about now."""
    try:
        zone = zoneinfo.ZoneInfo(tz)
        h = int(hour) % 12 + (12 if ampm == 'pm' else 0)
        year = datetime.datetime.fromtimestamp(now, zone).year
        for y in (year, year + 1):
            t = datetime.datetime.strptime(f'{day} {y}', '%b %d %Y').replace(hour=h,
                                                                             minute=int(minute or 0),
                                                                             tzinfo=zone).timestamp()
            if t > now - 86400:
                return int(t)
    except (ValueError, zoneinfo.ZoneInfoNotFoundError):
        pass
    return None


def parse_claude_text(text: str, now: float | None = None) -> dict | None:
    """Fallback for when the report has no rate_limits: the lines `/usage` prints."""
    now = time.time() if now is None else now
    result, found = {'session': None, 'weekly_all': None, 'scoped': {}}, False
    for line in text.splitlines():
        m = TEXT_LIMIT.match(line.strip())
        if not m:
            continue
        found = True
        pct = float(m.group(3))
        w = {
            'percent': int(pct) if pct.is_integer() else pct,
            'resets_at': text_reset(*m.group(4, 5, 6, 7, 8), now) if m.group(4) else None
        }
        scope = m.group(2)
        if scope is None:
            result['session'] = w
        elif scope == 'all models':
            result['weekly_all'] = w
        else:
            result['scoped'][scope] = w
    return result if found else None


def parse_claude(text: str, now: float | None = None) -> dict | None:
    """Parse the stream-json output of `claude -p /usage`."""
    printed = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get('result'), str):
            printed.append(event['result'])
        limits = find_rate_limits(event)
        if limits is None:
            continue
        result = {'session': None, 'weekly_all': None, 'scoped': {}}
        for item in limits['limits']:
            if not isinstance(item, dict):
                continue
            w = window(item.get('percent'), item.get('resets_at'))
            if w is None:
                continue
            kind = item.get('kind')
            if kind in ('session', 'weekly_all'):
                result[kind] = w
            elif kind == 'weekly_scoped':
                scope = item.get('scope') or {}
                model = scope.get('model') if isinstance(scope, dict) else None
                name = model.get('display_name') if isinstance(model, dict) else None
                if name:
                    result['scoped'][str(name)] = w
        return result
    # The report sometimes comes with "limits": null while the printed text has the numbers.
    return parse_claude_text('\n'.join(printed), now)


def parse_codex_lines(lines: Iterable[str]) -> dict | None:
    """Return the last Codex rate limits in rollout lines, or None."""
    found = None
    for line in lines:
        if 'rate_limits' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        payload = event.get('payload') if isinstance(event, dict) else None
        limits = payload.get('rate_limits') if isinstance(payload, dict) else None
        if not isinstance(limits, dict):
            continue
        result = {}
        for key in ('primary', 'secondary'):
            w = limits.get(key)
            result[key] = window(w.get('used_percent'), w.get('resets_at')) if isinstance(w, dict) else None
        if result['primary'] is None and result['secondary'] is None:
            continue
        result['as_of'] = epoch(event.get('timestamp'))
        found = result
    return found


def read_codex(root: str = CODEX_SESSIONS) -> dict | None:
    try:
        files = glob.glob(os.path.join(root, '**', 'rollout-*.jsonl'), recursive=True)
        files.sort(key=os.path.getmtime, reverse=True)
    except OSError:
        return None
    for path in files:
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                found = parse_codex_lines(f)
            if found is not None:
                if found['as_of'] is None:
                    found['as_of'] = int(os.path.getmtime(path))
                return found
        except OSError:
            continue
    return None


def current(w: dict | None, now: float) -> dict | None:
    """Return the window, as 0% when its reset time has passed."""
    if not isinstance(w, dict):
        return None
    resets_at = w.get('resets_at')
    if resets_at is not None and resets_at <= now:
        return {'percent': 0, 'resets_at': None}
    return w


def expire(claude: dict | None, codex: dict | None, now: float) -> tuple[dict | None, dict | None]:
    if claude is not None:
        claude = {
            'session': current(claude.get('session'), now),
            'weekly_all': current(claude.get('weekly_all'), now),
            'scoped': {
                k: current(v, now) for k, v in (claude.get('scoped') or {}).items()
            }
        }
    if codex is not None:
        codex = dict(codex, primary=current(codex.get('primary'), now), secondary=current(codex.get('secondary'), now))
    return claude, codex


def is_daytime(local: time.struct_time) -> bool:
    return local.tm_wday < 5 and DAY_HOURS[0] <= local.tm_hour < DAY_HOURS[1]


def policy(claude: dict | None,
           local: time.struct_time,
           fable_cap: float = FABLE_CAP,
           day_cap: float = DAY_CAP,
           night_cap: float = NIGHT_CAP,
           weekly_cap: float = WEEKLY_CAP) -> dict:
    """local: time.struct_time in local time."""
    if claude is None:
        return {'fable_ok': None, 'autonomous_ok': None, 'light_only': None, 'reasons': ['claude usage unavailable']}
    reasons = []
    fable = next((v for k, v in (claude.get('scoped') or {}).items() if 'fable' in k.lower()), None)
    if fable is None:
        fable_ok = True
    else:
        fable_ok = fable['percent'] < fable_cap
        if not fable_ok:
            reasons.append(f"Fable weekly {fable['percent']:.0f}% >= {fable_cap:g}%")

    weekly = claude.get('weekly_all')
    if weekly is None:
        light_only = None
        reasons.append('weekly usage unknown')
    else:
        light_only = weekly['percent'] >= weekly_cap
        if light_only:
            reasons.append(f"weekly {weekly['percent']:.0f}% >= {weekly_cap:g}%")

    session = claude.get('session')
    daytime = is_daytime(local)
    cap = day_cap if daytime else night_cap
    if session is None:
        session_ok = None
        reasons.append('5h usage unknown')
    else:
        session_ok = session['percent'] < cap
        if not session_ok:
            label = 'daytime' if daytime else 'off-hours'
            reasons.append(f"5h {session['percent']:.0f}% >= {label} cap {cap:g}%")

    if session_ok is False or light_only is True:
        autonomous_ok = False
    elif session_ok is None or light_only is None:
        autonomous_ok = None
    else:
        autonomous_ok = True
    return {'fable_ok': fable_ok, 'autonomous_ok': autonomous_ok, 'light_only': light_only, 'reasons': reasons}


def burn_rate(history: list[dict] | None, now: float) -> float | None:
    """5h points per hour over the last RATE_WINDOW, within the current 5h window; or None."""
    if not history:
        return None
    last = history[-1]
    same = [h for h in history if now - h['t'] <= RATE_WINDOW and h.get('s_reset') == last.get('s_reset')]
    if len(same) < 2 or same[-1]['t'] - same[0]['t'] < RATE_MIN_SPAN:
        return None
    return (same[-1]['s'] - same[0]['s']) / (same[-1]['t'] - same[0]['t']) * 3600


def day_start(now: float) -> float:
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def workers(claude: dict | None,
            now: float,
            local: time.struct_time,
            running: int = 0,
            history: list[dict] | None = None,
            day_cap: float = DAY_CAP,
            night_cap: float = NIGHT_CAP,
            weekly_cap: float = WEEKLY_CAP,
            **_) -> dict:
    """How many away-mode agents may run at once, with the numbers behind it."""
    session = (claude or {}).get('session')
    weekly = (claude or {}).get('weekly_all')
    if session is None or weekly is None:
        return {'max_workers': None, 'reason': 'usage unknown'}
    history = history or []
    cap = day_cap if is_daytime(local) else night_cap
    s_reset = session.get('resets_at')
    hours_left = 5.0 if s_reset is None else max((s_reset - now) / 3600, 0.25)
    measured = burn_rate(history, now)
    if running > 0 and measured is not None and measured > 0:
        rate = min(max(measured / running, AGENT_RATE_RANGE[0]), AGENT_RATE_RANGE[1])
        source = 'measured'
    else:
        rate, source = AGENT_RATE, 'default'
    by_session = math.floor((cap - session['percent']) / (rate * hours_left))

    w_reset = weekly.get('resets_at')
    start = day_start(now)
    today = [h for h in history if h['t'] >= start and h.get('w_reset') == w_reset]
    w0 = today[0]['w'] if today else weekly['percent']
    t0 = today[0]['t'] if today else now
    days_left = 7.0 if w_reset is None else max((w_reset - t0) / 86400, 0.5)
    budget = (weekly_cap - w0) / days_left
    spent = weekly['percent'] - w0
    n = max(0, min(WORKERS_MAX, by_session))
    reason = (f"5h {session['percent']:.0f}% of cap {cap:g}%, {rate:.1f} pt/agent-h ({source}), "
              f'{hours_left:.1f} h to reset')
    # next_check: the earliest time max_workers can rise above 0, so a waiting loop can sleep until then
    next_check = None
    if weekly['percent'] >= weekly_cap:
        n, next_check = 0, w_reset
        reason += f"; weekly {weekly['percent']:.0f}% at cap {weekly_cap:g}%"
    elif spent >= budget:
        n, next_check = 0, day_start(start + 30 * 3600)
        reason += f'; weekly budget today {budget:.1f} pt spent ({spent:.1f})'
    elif n == 0:
        next_check = s_reset
    return {
        'max_workers': n,
        'per_agent_rate': round(rate, 2),
        'rate_source': source,
        'hours_to_5h_reset': round(hours_left, 2),
        'weekly_budget_today': round(budget, 2),
        'weekly_spent_today': round(spent, 2),
        'next_check': next_check,
        'next_check_cron': cron_at(next_check),
        'reason': reason
    }


def cron_at(t: float | None) -> str | None:
    """One-shot cron expression (local time) a few minutes after t, or None."""
    if t is None:
        return None
    lt = time.localtime(t + 300)
    return f'{lt.tm_min} {lt.tm_hour} {lt.tm_mday} {lt.tm_mon} *'


def append_history(claude: dict | None, now: float, path: str | None = None) -> None:
    path = path or HISTORY
    session = (claude or {}).get('session')
    weekly = (claude or {}).get('weekly_all')
    if session is None or weekly is None:
        return
    rows = load_history(path)
    rows.append({
        't': int(now),
        's': session['percent'],
        's_reset': session.get('resets_at'),
        'w': weekly['percent'],
        'w_reset': weekly.get('resets_at')
    })
    rows = [r for r in rows if now - r['t'] <= HISTORY_KEEP]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.writelines(json.dumps(r) + '\n' for r in rows)
    os.replace(tmp, path)


def load_history(path: str | None = None) -> list[dict]:
    rows = []
    try:
        with open(path or HISTORY, encoding='utf-8') as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and number(r.get('t')) is not None:
                    rows.append(r)
    except OSError:
        pass
    return rows


def build(claude: dict | None,
          codex: dict | None,
          now: float,
          local: time.struct_time,
          caps: dict[str, float],
          updated_at: float | None = None,
          running: int = 0,
          history: list[dict] | None = None) -> dict:
    claude, codex = expire(claude, codex, now)
    p = policy(claude, local, **caps)
    p['workers'] = workers(claude, now, local, running, history, **caps)
    p['max_workers'] = p['workers']['max_workers']
    return {
        'updated_at': int(now if updated_at is None else updated_at),
        'claude': claude,
        'codex': codex,
        'policy': p
    }


def reset_at(resets_at: float | None, now: float) -> str:
    if resets_at is None or resets_at <= now:
        return ''
    fmt = '%H:%M' if resets_at - now < 20 * 3600 else '%m/%d %H:%M'
    return ' -> ' + time.strftime(fmt, time.localtime(resets_at))


def pct(w: dict | None) -> str:
    return '?' if w is None else f"{w['percent']:.0f}%"


def render_line(data: dict, now: float) -> str:
    parts = []
    claude = data.get('claude')
    if claude is None:
        parts.append('Claude 不明')
    else:
        session = claude.get('session')
        parts.append(f"Claude 5h {pct(session)}{reset_at(session and session['resets_at'], now)}")
        parts.append(f"週 {pct(claude.get('weekly_all'))}")
        for name, w in sorted((claude.get('scoped') or {}).items()):
            parts.append(f"{name} 週 {pct(w)}{reset_at(w and w['resets_at'], now)}")
    codex = data.get('codex')
    if codex is None:
        parts.append('Codex 不明')
    else:
        parts.append(f"Codex 5h {pct(codex.get('primary'))}")
        parts.append(f"週 {pct(codex.get('secondary'))}")
    return ' | '.join(parts)


def load_cache(path: str | None = None) -> dict | None:
    try:
        path = path or CACHE
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and number(data.get('updated_at')) is not None:
            return data
    except (OSError, ValueError):
        pass
    return None


def save_cache(claude: dict | None, now: float, path: str | None = None) -> None:
    path = path or CACHE
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'updated_at': int(now), 'claude': claude}, f)
    os.replace(tmp, path)


def probe_claude() -> dict | None:
    try:
        proc = subprocess.run(PROBE_CMD,
                              capture_output=True,
                              text=True,
                              timeout=PROBE_TIMEOUT,
                              stdin=subprocess.DEVNULL,
                              cwd=os.path.expanduser('~'),
                              env=dict(os.environ, **{PROBE_ENV: '1'}))
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_claude(proc.stdout)


def claude_usage(now: float, max_age: float, env: Mapping[str, str] = os.environ) -> tuple[dict | None, float]:
    """(claude, updated_at). Uses the cache when fresh or when probing would recurse."""
    cache = load_cache()
    cached = cache.get('claude') if cache else None
    if cache and (env.get(PROBE_ENV) or 0 <= now - cache['updated_at'] < max_age):
        return cached, cache['updated_at']
    if env.get(PROBE_ENV):
        return None, now
    claude = probe_claude()
    if claude is None:
        return None, now
    try:
        save_cache(claude, now)
        append_history(claude, now)
    except OSError:
        pass
    return claude, now


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--line', action='store_true')
    parser.add_argument('--workers', action='store_true', help='print only max_workers')
    parser.add_argument('--running', type=int, default=0, help='agents running now')
    parser.add_argument('--max-age', type=int, default=MAX_AGE)
    parser.add_argument('--fable-cap', type=float, default=FABLE_CAP)
    parser.add_argument('--day-cap', type=float, default=DAY_CAP)
    parser.add_argument('--night-cap', type=float, default=NIGHT_CAP)
    parser.add_argument('--weekly-cap', type=float, default=WEEKLY_CAP)
    args = parser.parse_args()
    caps = {
        'fable_cap': args.fable_cap,
        'day_cap': args.day_cap,
        'night_cap': args.night_cap,
        'weekly_cap': args.weekly_cap
    }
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
        data = build(claude, codex, now, time.localtime(now), caps, updated_at, args.running, load_history())
        if args.workers:
            w = data['policy']['max_workers']
            print(0 if w is None else w)
        else:
            print(render_line(data, now) if args.line else json.dumps(data, ensure_ascii=False))
    except Exception as e:
        print(
            json.dumps({
                'updated_at': int(now),
                'claude': None,
                'codex': None,
                'policy': None,
                'error': f'{type(e).__name__}: {e}'
            }))


if __name__ == '__main__':
    main()
