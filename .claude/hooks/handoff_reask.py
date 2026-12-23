#!/usr/bin/env python3
"""SessionStart hook (resume, asyncRewake): ask again the question a move to VS Code closed.

claude-handoff-open closes the question, leaves ~/.claude/handoff/moved/<session id> and
resumes the session in VS Code. Exit code 2 wakes the session with the text on stderr.
"""
import json
import pathlib
import re
import sys

MOVED = pathlib.Path.home() / '.claude' / 'handoff' / 'moved'
MESSAGE = ('このセッションを VS Code へ移した。直前の質問か許可の確認は、移すためにスクリプトが閉じたもので、'
           'ユーザーは答えても断ってもいない。'
           '質問なら、要点を短く示してから、同じ内容の AskUserQuestion をもう一度出す。'
           '許可の確認なら、その操作は行わず、何のための操作かを示して、進めてよいかを AskUserQuestion で聞く。')


def main() -> int:
    try:
        session = json.load(sys.stdin).get('session_id')
    except (ValueError, AttributeError):
        return 0
    if not isinstance(session, str) or not re.fullmatch(r'[0-9a-fA-F-]{36}', session):
        return 0
    try:
        (MOVED / session).unlink()
    except OSError:
        return 0
    print(MESSAGE, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
