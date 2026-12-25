#!/usr/bin/env python3
"""PermissionRequest hook of AskUserQuestion: close the question when another session's message arrives.

A session does not read messages while a question is open. This hook runs next to the dialog, and denies the call
once the transcript shows an unread message; the session then reads it and asks again. The user can answer all the
while. It ends without a decision once the question is answered or the session is gone.
"""
import datetime
import json
import pathlib
import re
import select
import sys
import time

SESSIONS = pathlib.Path.home() / '.claude' / 'sessions'
POLL_MS = 1000
# The user cannot answer this long before the hook starts, and a question comes later than this after the last answer.
START_MARGIN = 0.5
CLOSED = 'ほかのセッションから連絡が届いたので、フックが質問を一度閉じた。'
MESSAGE = CLOSED + ('ユーザーは答えても断ってもいない。届いた連絡を読んで対応し、そのあと AskUserQuestion で聞き直す。'
                    '連絡で内容が変わったら、質問と選択肢にも反映する。下書きのセッションは、判断材料と投稿する本文の全文も'
                    'もう一度示す（~/.claude/skills/patrol/draft-session.md の「見せ方」）。')
# The attributes differ between the entries of one message: only the enqueue has hop-chain.
FROM_SESSION = re.compile(r'\s*<cross-session-message\s+from\b[^>]*>(.*)</cross-session-message>\s*', re.S)
RELEVANT = (b'"queue-operation"', b'"peer"', b'AskUserQuestion', b'"tool_result"')


def entry_time(entry: dict) -> float:
    try:
        return datetime.datetime.fromisoformat(entry['timestamp']).timestamp()
    except (KeyError, TypeError, ValueError):
        return float('inf')


def session_started(session: str | None) -> float:
    """When the process of the session started, in seconds; 0 when unknown."""
    started = 0
    for f in SESSIONS.glob('*.json'):
        try:
            info = json.loads(f.read_text())
            if info.get('sessionId') == session:
                started = max(started, info.get('startedAt') or 0)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return started / 1000


class Watcher:
    """Follows a transcript: the messages not read yet, and whether the question has its result."""

    def __init__(self, path: str, opened: float, since: float) -> None:
        """Take when the question opened, and since when messages count: an earlier process took its own with it."""
        self.path, self.opened, self.since = path, opened, since
        self.offset, self.unread, self.asked, self.done = 0, [], set(), False

    def read(self) -> None:
        with open(self.path, 'rb') as f:
            if f.seek(0, 2) < self.offset:
                raise OSError('the transcript was replaced')
            f.seek(self.offset)
            for line in f:
                if not line.endswith(b'\n'):
                    break
                self.offset += len(line)
                if any(word in line for word in RELEVANT):
                    try:
                        self.see(json.loads(line))
                    except (ValueError, AttributeError):
                        continue

    def see(self, entry: dict) -> None:
        if entry.get('type') == 'queue-operation':
            message = FROM_SESSION.fullmatch(entry.get('content') or '')
            if message and entry.get('operation') == 'enqueue' and entry_time(entry) >= self.since:
                self.unread.append(message[1])
            elif message and entry.get('operation') == 'remove' and message[1] in self.unread:
                self.unread.remove(message[1])
            return
        content = (entry.get('message') or {}).get('content')
        if (entry.get('origin') or {}).get('kind') == 'peer':
            # One read at the start of a turn. The dequeue entry does not say what it took.
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            read = next((m for m in self.unread if m in text), None)
            if read is not None:
                self.unread.remove(read)
            return
        if entry.get('type') not in ('assistant', 'user'):
            return
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_use' and block.get('name') == 'AskUserQuestion':
                self.asked.add(block.get('id'))
            elif block.get('type') == 'tool_result' and block.get('tool_use_id') in self.asked:
                # The hook gets no id of its call, and the transcript may lag: the time tells whose result it is.
                self.done = self.done or entry_time(entry) >= self.opened
                # Claude Code hands over all waiting messages after this result. Never close twice for the same one.
                if CLOSED in json.dumps(block.get('content'), ensure_ascii=False):
                    self.unread = []


def message_arrives(watcher: Watcher) -> bool:
    """Wait for an unread message; False once the question has its result or the session is gone."""
    # Claude Code never stops this process, but the other end of stdout closes with it.
    poller = select.poll()
    poller.register(sys.stdout.fileno(), 0)
    while True:
        try:
            watcher.read()
        except OSError:
            return False
        if watcher.done or watcher.unread:
            return not watcher.done
        if poller.poll(POLL_MS):
            return False


def main() -> None:
    opened = time.time() - START_MARGIN
    try:
        data = json.load(sys.stdin)
        path = data.get('transcript_path')
    except (ValueError, AttributeError):
        return
    if data.get('tool_name') != 'AskUserQuestion' or data.get('agent_id') or not path:
        return
    if message_arrives(Watcher(path, opened, session_started(data.get('session_id')))):
        decision = {'behavior': 'deny', 'message': MESSAGE}
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': decision}}))


if __name__ == '__main__':
    main()
