#!/usr/bin/env python3
"""Status line: model, context usage, and 5-hour / 7-day rate limit usage.

Reads the status line JSON from stdin and prints one line. The latest rate
limits are also saved to a cache file so that other tools can read them.
Never fails: on any error it prints what it can and exits 0.
"""
import json
import os
import sys
import time

CACHE = os.path.expanduser('~/.cache/claude-statusline/rate_limits.json')
YELLOW, RED, RESET = '\033[33m', '\033[31m', '\033[0m'


def pct(value: object, color: bool = True) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    text = f'{value:.0f}%'
    if not color or value < 70:
        return text
    return f'{RED if value >= 90 else YELLOW}{text}{RESET}'


def reset_at(epoch: float, now: float) -> str:
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool) or epoch <= now:
        return ''
    t = time.localtime(epoch)
    fmt = '%H:%M' if epoch - now < 20 * 3600 else '%m/%d %H:%M'
    return ' -> ' + time.strftime(fmt, t)


def window(limits: dict, key: str, label: str, now: float, color: bool) -> str | None:
    w = limits.get(key)
    if not isinstance(w, dict):
        return None
    used = pct(w.get('used_percentage'), color)
    if used is None:
        return None
    return f"{label} {used}{reset_at(w.get('resets_at'), now)}"


def render(data: dict, now: float | None = None, color: bool = True) -> str:
    now = time.time() if now is None else now
    parts = []
    model = data.get('model')
    if isinstance(model, dict) and model.get('display_name'):
        parts.append(str(model['display_name']))
    ctx = data.get('context_window')
    if isinstance(ctx, dict):
        used = pct(ctx.get('used_percentage'), color)
        if used is not None:
            parts.append(f'ctx {used}')
    limits = data.get('rate_limits')
    if isinstance(limits, dict):
        for key, label in (('five_hour', '5h'), ('seven_day', '7d')):
            part = window(limits, key, label, now, color)
            if part:
                parts.append(part)
    return ' | '.join(parts)


def save(data: dict, now: float, path: str = CACHE) -> None:
    limits = data.get('rate_limits')
    if not isinstance(limits, dict):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'updated_at': int(now), 'rate_limits': limits}, f)
    os.replace(tmp, path)


def main() -> None:
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return
    except Exception:
        return
    now = time.time()
    try:
        save(data, now)
    except Exception:
        pass
    try:
        print(render(data, now, color='NO_COLOR' not in os.environ))
    except Exception:
        pass


if __name__ == '__main__':
    main()
