#!/usr/bin/env python3
"""SessionStart (resume) and Stop hook, asyncRewake: wake a handoff session.

Exit code 2 wakes the session with the text on stderr. It goes on in away mode until the user acts:
no person started that turn.
  ~/.claude/handoff/moved/<session id>  left when the session went to VS Code: "question" (its question was
    closed to move it) or "draft" (a draft waits for a decision). Taken in VS Code only.
  ~/.claude/handoff/inbox/<session id>  the next request on the same target, from claude-handoff-notify
Only a session in ~/.claude/handoff/targets waits for the inbox, until its process or a newer waiter ends it.
A request is taken while the session is idle, not in the middle of a turn or a question.
"""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import types

HANDOFF = pathlib.Path.home() / '.claude' / 'handoff'
SESSIONS = pathlib.Path.home() / '.claude' / 'sessions'
NOTIFY = pathlib.Path(__file__).resolve().parents[2] / '.local' / 'bin' / 'claude-handoff-notify'
POLL = 2
MESSAGES = {
    'question': 'このセッションを VS Code へ移した。直前の質問か許可の確認は、移すためにスクリプトが閉じたもので、'
                'ユーザーは答えても断ってもいない。'
                '質問なら、判断材料と投稿する本文の全文を省かずにもう一度示してから'
                '（~/.claude/skills/patrol/draft-session.md の「見せ方」）、同じ内容の AskUserQuestion を出す。'
                '許可の確認なら、その操作は行わず、何のための操作かを示して、進めてよいかを AskUserQuestion で聞く。',
    'draft': 'ユーザーが、下書きを確かめるためにこのセッションを開き直した。下書きの今の状態を確かめる。'
             'ユーザーの判断がまだ要るなら、~/.claude/skills/patrol/draft-session.md の「見せ方」のとおりに'
             '判断材料と投稿する本文の全文を示し、AskUserQuestion で聞く。要らないなら、今の状態を短く伝える。'
}


def load_notify() -> types.ModuleType:
    """claude-handoff-notify as a module. Loaded only to wake the session: this hook runs after every turn."""
    loader = importlib.machinery.SourceFileLoader('claude_handoff_notify', str(NOTIFY))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def take(path: pathlib.Path) -> str | None:
    """Move the file away, read and remove it; None when there is none. One written meanwhile stays."""
    mine = path.with_name(f'.{path.name}.{os.getpid()}')
    try:
        os.rename(path, mine)
        text = mine.read_text()
        mine.unlink()
    except OSError:
        return None
    return text


def handled(session: str) -> bool:
    for f in (HANDOFF / 'targets').glob('*.json'):
        try:
            if json.loads(f.read_text()).get('session') == session:
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def running(pid: str) -> dict | None:
    """~/.claude/sessions/<pid>.json while that process runs (procStart tells a reused pid)."""
    try:
        info = json.loads((SESSIONS / f'{pid}.json').read_text())
        start = pathlib.Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()[19]
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) and info.get('procStart') in (None, start) else None


def process(session: str) -> str | None:
    pids = (f.stem for f in SESSIONS.glob('*.json'))
    return next((pid for pid in pids if (running(pid) or {}).get('sessionId') == session), None)


def alone(waiter: pathlib.Path) -> bool:
    try:
        return waiter.read_text() == str(os.getpid())
    except OSError:
        return False


def wait_for_request(session: str) -> str | None:
    """Return the request as claude-handoff-notify wrote it (JSON), taken with the session in away mode."""
    waiter, box = HANDOFF / 'waiters' / session, HANDOFF / 'inbox' / session
    waiter.parent.mkdir(parents=True, exist_ok=True)
    waiter.write_text(str(os.getpid()))
    pid = process(session)
    while pid and alone(waiter) and pathlib.Path(f'/proc/{pid}').exists():
        if box.exists() and (running(pid) or {}).get('status') == 'idle':
            notify = load_notify()
            free = notify.back_to_away(session, seen=True)
            text = take(box)
            if text:
                return text
            if free:
                notify.leave_away(session)
        time.sleep(POLL)
    if alone(waiter):
        waiter.unlink(missing_ok=True)
    return None


def request(session: str) -> str | None:
    text = wait_for_request(session)
    if not text:
        return None
    try:
        value = json.loads(text)
        prompt = value['prompt']
    except (ValueError, TypeError, KeyError):
        return None
    if not value.get('dry_run'):
        subprocess.Popen([str(NOTIFY), '--watch', session],
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         start_new_session=True)
    return prompt


def main() -> int:
    try:
        session = json.load(sys.stdin).get('session_id')
    except (ValueError, AttributeError):
        return 0
    if not isinstance(session, str) or not re.fullmatch(r'[0-9a-fA-F-]{36}', session):
        return 0
    entrypoint, moved = os.environ.get('CLAUDE_CODE_ENTRYPOINT'), HANDOFF / 'moved' / session
    text = None
    if entrypoint == 'claude-vscode' and moved.exists():
        load_notify().back_to_away(session, seen=True)
        why = take(moved)
        text = None if why is None else MESSAGES.get(why, MESSAGES['question'])
    elif entrypoint in ('claude-vscode', 'cli') and handled(session):
        text = request(session)
    if not text:
        return 0
    print(text, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
