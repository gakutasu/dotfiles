#!/usr/bin/env python3
"""PermissionRequest hook of AskUserQuestion: close the question when another session's message arrives.

A session does not read messages while a question is open. This hook runs next to the dialog, and denies the call
once the transcript shows an unread message; the session then reads it and asks again. The user can answer all the
while. It ends without a decision once the question is answered or the session is gone.
"""
import json
import re
import select
import sys

POLL_MS = 1000
CLOSED = 'ほかのセッションから連絡が届いたので、フックが質問を一度閉じた。'
MESSAGE = CLOSED + ('ユーザーは答えても断ってもいない。届いた連絡を読んで対応し、そのあと AskUserQuestion で聞き直す。'
                    '連絡で内容が変わったら、質問と選択肢にも反映する。下書きのセッションは、判断材料と投稿する本文の全文も'
                    'もう一度示す（~/.claude/skills/patrol/draft-session.md の「見せ方」）。')
FROM_SESSION = re.compile(r'\s*<cross-session-message\b')
RELEVANT = (b'"queue-operation"', b'AskUserQuestion', b'"tool_result"')


class Watcher:
    """Follows a transcript: messages not read yet, and the results of the questions."""

    def __init__(self, path: str) -> None:
        self.path, self.offset, self.rest = path, 0, b''
        self.unread, self.asked, self.results = [], set(), 0

    def read(self) -> None:
        try:
            with open(self.path, 'rb') as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return
        self.offset += len(data)
        *lines, self.rest = (self.rest + data).split(b'\n')
        for line in lines:
            if any(word in line for word in RELEVANT):
                try:
                    self.see(json.loads(line))
                except (ValueError, AttributeError):
                    continue

    def see(self, entry: dict) -> None:
        if entry.get('type') == 'queue-operation':
            operation, content = entry.get('operation'), entry.get('content')
            if operation == 'enqueue':
                if isinstance(content, str) and FROM_SESSION.match(content):
                    self.unread.append(content)
            elif operation == 'remove' and content:
                self.unread = [c for c in self.unread if c != content]
            else:
                # A dequeue does not say what it took. Missing a message is better than closing for one already read.
                self.unread = []
            return
        if entry.get('type') not in ('assistant', 'user'):
            return
        content = (entry.get('message') or {}).get('content')
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get('type') == 'tool_use' and block.get('name') == 'AskUserQuestion':
                self.asked.add(block.get('id'))
            elif block.get('type') == 'tool_result' and block.get('tool_use_id') in self.asked:
                self.results += 1
                # Never close twice for the same message.
                if CLOSED in json.dumps(block.get('content'), ensure_ascii=False):
                    self.unread = []


def session_gone(poller: select.poll) -> bool:
    """Wait a moment; whether Claude Code has closed the other end of our stdout."""
    return bool(poller.poll(POLL_MS))


def message_arrives(path: str) -> bool:
    """Wait for an unread message; False once the question has a result or the session is gone."""
    poller = select.poll()
    poller.register(sys.stdout.fileno(), 0)
    watcher = Watcher(path)
    watcher.read()
    before = watcher.results
    while watcher.results == before:
        if watcher.unread:
            return True
        if session_gone(poller):
            return False
        watcher.read()
    return False


def main() -> None:
    try:
        data = json.load(sys.stdin)
        path = data.get('transcript_path')
    except (ValueError, AttributeError):
        return
    if data.get('tool_name') != 'AskUserQuestion' or data.get('agent_id') or not path:
        return
    if message_arrives(path):
        decision = {'behavior': 'deny', 'message': MESSAGE}
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': decision}}))


if __name__ == '__main__':
    main()
