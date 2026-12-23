#!/usr/bin/env python3
"""SessionStart (resume) and Stop hook, asyncRewake: wake a handoff session open in VS Code.

Exit code 2 wakes the session with the text on stderr.
  ~/.claude/handoff/moved/<session id>  claude-handoff-open left it when it opened the session there:
    "question" (it closed the question to move the session) or "draft" (a draft waits for a decision)
  ~/.claude/handoff/inbox/<session id>  the next request on the same target, from claude-handoff-notify
Only a session in ~/.claude/handoff/targets waits for the inbox, until its process or a newer waiter ends it.
"""
import json
import os
import pathlib
import re
import sys
import time

HANDOFF = pathlib.Path.home() / '.claude' / 'handoff'
SESSIONS = pathlib.Path.home() / '.claude' / 'sessions'
POLL = 2
MESSAGES = {
    'question': 'このセッションを VS Code へ移した。直前の質問か許可の確認は、移すためにスクリプトが閉じたもので、'
                'ユーザーは答えても断ってもいない。'
                '質問なら、要点を短く示してから、同じ内容の AskUserQuestion をもう一度出す。'
                '許可の確認なら、その操作は行わず、何のための操作かを示して、進めてよいかを AskUserQuestion で聞く。',
    'draft': 'ユーザーが、下書きを確かめるためにこのセッションを開き直した。下書きの今の状態を確かめ、要点を短く示す。'
             'ユーザーの判断がまだ要るなら AskUserQuestion で聞く。'
}


def take(path: pathlib.Path) -> str | None:
    """Read and remove the file; None when there is none."""
    try:
        text = path.read_text()
        path.unlink()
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


def process(session: str) -> str | None:
    for f in SESSIONS.glob('*.json'):
        try:
            if json.loads(f.read_text()).get('sessionId') == session:
                return f.stem
        except (OSError, ValueError, AttributeError):
            continue
    return None


def wait_for_request(session: str) -> str | None:
    waiter = HANDOFF / 'waiters' / session
    waiter.parent.mkdir(parents=True, exist_ok=True)
    me = str(os.getpid())
    waiter.write_text(me)
    pid = process(session)
    while pid and pathlib.Path(f'/proc/{pid}').exists():
        try:
            if waiter.read_text() != me:
                return None
        except OSError:
            return None
        text = take(HANDOFF / 'inbox' / session)
        if text:
            return text
        time.sleep(POLL)
    waiter.unlink(missing_ok=True)
    return None


def main() -> int:
    try:
        session = json.load(sys.stdin).get('session_id')
    except (ValueError, AttributeError):
        return 0
    if not isinstance(session, str) or not re.fullmatch(r'[0-9a-fA-F-]{36}', session):
        return 0
    moved = take(HANDOFF / 'moved' / session)
    text = None if moved is None else MESSAGES.get(moved, MESSAGES['question'])
    if text is None and os.environ.get('CLAUDE_CODE_ENTRYPOINT') == 'claude-vscode' and handled(session):
        text = wait_for_request(session)
    if not text:
        return 0
    print(text, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
