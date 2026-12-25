import datetime
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = ROOT / '.claude' / 'hooks' / 'reask_on_message.py'
MESSAGE = '<cross-session-message from="uds:/x" from-name="a">\nhello\n</cross-session-message>'
# Only the enqueue entry has the hop-chain.
REPLY = MESSAGE.replace(' from-name', ' hop-chain="4bca" from-name')
OTHER = MESSAGE.replace('hello', 'other')

loader = importlib.machinery.SourceFileLoader('handoff_notify', str(ROOT / '.local' / 'bin' / 'claude-handoff-notify'))
notify = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(notify)


def queue(operation: str, content: str | None = None) -> dict:
    return {'type': 'queue-operation', 'operation': operation, **({'content': content} if content else {})}


def ask(call: str) -> dict:
    block = {'type': 'tool_use', 'name': 'AskUserQuestion', 'id': call, 'input': {}}
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': [block]}}


def stamp(ago: float = 0) -> str:
    then = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=ago)
    return then.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def result(call: str, text: str = 'Your questions have been answered', ago: float = 0) -> dict:
    block = {'type': 'tool_result', 'tool_use_id': call, 'content': text}
    return {'type': 'user', 'timestamp': stamp(ago), 'message': {'role': 'user', 'content': [block]}}


def peer(message: str) -> dict:
    text = f'Another Claude session sent a message:\n{message}\n\nThis came from another Claude session.'
    return {'type': 'user', 'origin': {'kind': 'peer'}, 'message': {'role': 'user', 'content': text}}


class ReaskOnMessage(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / 't.jsonl'
        self.path.write_text('')
        self.home = pathlib.Path(tmp.name)

    def write(self, *entries: dict) -> None:
        with self.path.open('a') as f:
            f.writelines(json.dumps(e, ensure_ascii=False) + '\n' for e in entries)

    def start(self, **data: str) -> subprocess.Popen:
        hook = subprocess.Popen([sys.executable, str(HOOK)],
                                stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,
                                env={
                                    **os.environ, 'HOME': str(self.home)
                                },
                                text=True)
        self.addCleanup(lambda: (hook.kill(), hook.wait(), hook.stdout.close(), hook.stderr.close()))
        json.dump({'tool_name': 'AskUserQuestion', 'transcript_path': str(self.path), **data}, hook.stdin)
        hook.stdin.close()
        return hook

    def assert_waits(self, hook: subprocess.Popen) -> None:
        time.sleep(1.5)
        self.assertIsNone(hook.poll())

    def output(self, hook: subprocess.Popen) -> str:
        self.assertEqual(hook.wait(timeout=5), 0)
        self.assertEqual(hook.stderr.read(), '')
        return hook.stdout.read()

    def assert_closes(self, hook: subprocess.Popen) -> str:
        decision = json.loads(self.output(hook))['hookSpecificOutput']['decision']
        self.assertEqual(decision['behavior'], 'deny')
        return decision['message']

    def test_message_during_the_question(self) -> None:
        self.write(ask('q1'))
        hook = self.start()
        self.assert_waits(hook)
        self.write(queue('enqueue', MESSAGE))
        self.assert_closes(hook)

    def test_message_left_from_before_the_question(self) -> None:
        self.write(queue('enqueue', MESSAGE), ask('q1'))
        self.assert_closes(self.start())

    def test_message_already_read(self) -> None:
        for sent in (MESSAGE, REPLY):
            for read in ([queue('remove', MESSAGE)], [queue('dequeue'), peer(MESSAGE)]):
                with self.subTest(sent=sent, read=read):
                    self.path.write_text('')
                    self.write(queue('enqueue', sent), *read, ask('q1'))
                    self.assert_waits(self.start())

    def test_one_of_two_messages_read(self) -> None:
        for second in (OTHER, MESSAGE):
            with self.subTest(second):
                self.path.write_text('')
                self.write(queue('enqueue', MESSAGE), queue('enqueue', second), queue('remove', MESSAGE), ask('q1'))
                self.assert_closes(self.start())

    def test_dequeue_of_something_else(self) -> None:
        self.write(queue('enqueue', MESSAGE), queue('enqueue', '<task-notification>'), queue('dequeue'), ask('q1'))
        self.assert_closes(self.start())

    def test_message_lost_with_an_earlier_process(self) -> None:
        sessions = self.home / '.claude' / 'sessions'
        sessions.mkdir(parents=True)
        (sessions / '1.json').write_text(json.dumps({'sessionId': 's', 'startedAt': (time.time() - 60) * 1000}))
        self.write({**queue('enqueue', MESSAGE), 'timestamp': stamp(90)}, ask('q1'))
        hook = self.start(session_id='s')
        self.assert_waits(hook)
        self.write({**queue('enqueue', MESSAGE), 'timestamp': stamp()})
        self.assert_closes(hook)

    def test_does_not_close_twice_for_one_message(self) -> None:
        self.write(ask('q1'), queue('enqueue', MESSAGE))
        text = self.assert_closes(self.start())
        self.write(result('q1', text, ago=5), ask('q2'))
        self.assert_waits(self.start())

    def test_other_input_leaves_the_question_open(self) -> None:
        self.write(ask('q1'))
        hook = self.start()
        self.write(queue('enqueue', '<task-notification>\n<task-id>a</task-id>\n</task-notification>'),
                   queue('enqueue', 'typed by the user, about <cross-session-message>'), queue('enqueue'),
                   queue('enqueue', '<cross-session-message> what does this mean?'), result('another tool'))
        self.assert_waits(hook)

    def test_ends_once_answered(self) -> None:
        self.write(ask('q0'), result('q0', ago=5))
        hook = self.start()
        self.assert_waits(hook)
        self.write(ask('q1'), result('q1'), queue('enqueue', MESSAGE))
        self.assertEqual(self.output(hook), '')

    def test_ends_when_answered_before_the_first_look(self) -> None:
        self.write(ask('q1'), result('q1', ago=-1), queue('enqueue', MESSAGE))
        self.assertEqual(self.output(self.start()), '')

    def test_late_result_of_the_previous_question(self) -> None:
        self.write(ask('q0'))
        hook = self.start()
        self.assert_waits(hook)
        self.write(result('q0', ago=5))
        self.assert_waits(hook)

    def test_ends_when_the_transcript_is_lost(self) -> None:
        for lose in (self.path.unlink, lambda: self.path.write_text('')):
            self.write(ask('q1'))
            hook = self.start()
            self.assert_waits(hook)
            lose()
            self.assertEqual(self.output(hook), '')

    def test_ends_with_the_session(self) -> None:
        hook = self.start()
        hook.stdout.close()
        self.assertEqual(hook.wait(timeout=5), 0)

    def test_line_written_in_two_parts(self) -> None:
        hook = self.start()
        line = json.dumps(queue('enqueue', MESSAGE)) + '\n'
        with self.path.open('a') as f:
            f.write(line[:40])
            f.flush()
            time.sleep(1.5)
            f.write(line[40:])
        self.assert_closes(hook)

    def test_handoff_scripts_do_not_take_it_for_the_user(self) -> None:
        self.write(ask('q1'), queue('enqueue', MESSAGE))
        closed = result('q1', self.assert_closes(self.start()))
        closed['message']['content'][0]['is_error'] = True
        self.write(closed)
        self.assertEqual(notify.last_dialog(self.path), (0, False))
        self.assertFalse(notify.read_transcript(self.path).waiting)

    def test_ignores_other_calls(self) -> None:
        self.write(queue('enqueue', MESSAGE))
        for data in ({'tool_name': 'Bash'}, {'agent_id': 'a'}, {'transcript_path': ''}):
            with self.subTest(data):
                self.assertEqual(self.output(self.start(**data)), '')


if __name__ == '__main__':
    unittest.main()
