from datetime import datetime
from datetime import timedelta
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    'patrol_watch',
    Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'patrol' / 'watch.py')
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)

FULL_A = 'e2cb49e42f3abd64b15e40f53a6db0bd49333873'  # pragma: allowlist secret
FULL_B = 'abcdef1234567890abcdef1234567890abcdef12'  # pragma: allowlist secret


def note(tid: str,
         updated: str,
         reason: str = 'review_requested',
         number: str = '91',
         title: str = 'Fuse odom') -> dict:
    return {
        'id': tid,
        'updated_at': updated,
        'reason': reason,
        'repository': {
            'full_name': 'sbgisen/pochi'
        },
        'subject': {
            'title': title,
            'url': f'https://api.github.com/repos/sbgisen/pochi/pulls/{number}'
        }
    }


class NotificationTest(unittest.TestCase):

    def test_new_thread_is_reported_once(self) -> None:
        lines, seen = watch.new_notifications([note('1', '2026-12-20T00:00:00Z')], {})
        self.assertEqual(lines, [
            'EVENT notification review_requested sbgisen/pochi#91 Fuse odom '
            'https://api.github.com/repos/sbgisen/pochi/pulls/91'
        ])
        again, _ = watch.new_notifications([note('1', '2026-12-20T00:00:00Z')], seen)
        self.assertEqual(again, [])

    def test_same_thread_with_newer_update_is_reported_again(self) -> None:
        _, seen = watch.new_notifications([note('1', '2026-12-20T00:00:00Z')], {})
        lines, _ = watch.new_notifications([note('1', '2026-12-20T01:00:00Z', reason='mention')], seen)
        self.assertEqual(len(lines), 1)
        self.assertIn('mention', lines[0])

    def test_quiet_reasons_are_recorded_but_not_reported(self) -> None:
        lines, seen = watch.new_notifications([note('3', 't', reason='ci_activity')], {})
        self.assertEqual(lines, [])
        self.assertEqual(seen, {'3': 't'})

    def test_title_is_flattened_and_missing_fields_tolerated(self) -> None:
        item = {'id': 2, 'updated_at': 'x', 'subject': {'title': 'a\nb', 'url': None}}
        lines, _ = watch.new_notifications([item], {})
        self.assertEqual(lines, ['EVENT notification ? ? a b'])


class HeadTest(unittest.TestCase):

    def test_first_sight_is_silent_then_change_is_reported_once(self) -> None:
        lines, known = watch.head_events({}, {'sbgisen/pochi#91': FULL_A})
        self.assertEqual(lines, [])
        lines, known = watch.head_events(known, {'sbgisen/pochi#91': FULL_B})
        self.assertEqual(lines, ['EVENT head sbgisen/pochi#91 e2cb49e..abcdef1'])
        lines, _ = watch.head_events(known, {'sbgisen/pochi#91': FULL_B})
        self.assertEqual(lines, [])

    def test_unreadable_head_keeps_the_known_one(self) -> None:
        lines, known = watch.head_events({'a/b#1': FULL_A}, {'a/b#1': None})
        self.assertEqual((lines, known), ([], {'a/b#1': FULL_A}))


class DraftRefsTest(unittest.TestCase):

    def test_only_open_drafts(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            h = Path(d)
            (h / 'done').mkdir()
            (h / 'pochi-pr91-review.md').write_text('## 要約\n\n- PR: sbgisen/pochi#91（作者 x）\n')
            (h / 'done' / 'a-pr4-review.md').write_text('- PR: a/b#4\n')
            (h / 'dotfiles-patrol.md').write_text('- PR: sbgisen/other#9\n')
            (h / 'c-pr5-review.md').write_text('no pr line\n')
            refs = watch.draft_refs(h)
        self.assertEqual(refs, {'sbgisen/pochi#91'})


class ResponseTest(unittest.TestCase):

    def test_parse_gh_api_include_output(self) -> None:
        text = 'HTTP/2.0 200 OK\nX-Poll-Interval: 60\r\nContent-Type: application/json\r\n\r\n[{"id": "1"}]'
        headers, body = watch.parse_response(text)
        self.assertEqual((headers['x-poll-interval'], body), ('60', [{'id': '1'}]))


HOLDER = """
import fcntl, os, sys, time
lock = open(sys.argv[1], "a+")
fcntl.flock(lock, fcntl.LOCK_EX)
lock.seek(0); lock.truncate(); lock.write(f"{os.getpid()} {sys.argv[2]}"); lock.flush()
print("held", flush=True)
time.sleep(60)
"""


class LockTest(unittest.TestCase):

    def hold(self, tmp: str, name: str, owner: int) -> tuple[subprocess.Popen, Path]:
        script = Path(tmp) / name
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(HOLDER)
        lock = Path(tmp) / 'watch.lock'
        if name.endswith('watch.py'):
            saved = watch.SELF
            watch.SELF = os.path.realpath(script)
            self.addCleanup(setattr, watch, 'SELF', saved)
        proc = subprocess.Popen(
            [sys.executable, str(script), str(lock), str(owner)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline().strip(), 'held')
        return proc, lock

    def test_free_lock_records_own_pid_and_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock, status = watch.take_lock(Path(tmp) / 'watch.lock', owner=4242)
            self.assertEqual(status, 'ok')
            self.assertEqual((Path(tmp) / 'watch.lock').read_text(), f'{os.getpid()} 4242')
            lock.close()

    def test_watcher_of_an_ended_session_is_stopped_and_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, lock = self.hold(tmp, 'patrol/watch.py', owner=1111)
            held, status = watch.take_lock(lock, wait=5, owner=4242)
            self.assertEqual(status, 'ok')
            self.assertIsNotNone(proc.wait(timeout=5))
            self.assertEqual(lock.read_text(), f'{os.getpid()} 4242')
            held.close()

    def test_watcher_of_the_same_session_is_left_running(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, lock = self.hold(tmp, 'patrol/watch.py', owner=4242)
            self.assertEqual(watch.take_lock(lock, wait=1, owner=4242), (None, 'same'))
            self.assertIsNone(proc.poll())
            self.assertEqual(watch.check(lock, 4242), 'running')
            self.assertEqual(watch.check(lock, 1111), 'none')

    def test_other_process_holding_the_lock_is_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, lock = self.hold(tmp, 'other.py', owner=4242)
            self.assertEqual(watch.take_lock(lock, wait=1, owner=4242), (None, 'busy'))
            self.assertIsNone(proc.poll())

    def test_unrelated_process_with_a_similar_path_is_not_a_watcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, lock = self.hold(tmp, 'notpatrol/watch.py', owner=1111)
            watch.SELF = os.path.realpath(Path(tmp) / 'patrol' / 'watch.py')
            self.assertFalse(watch.is_watcher(proc.pid))
            self.assertEqual(watch.take_lock(lock, wait=1, owner=4242), (None, 'busy'))
            self.assertIsNone(proc.poll())

    def test_relative_script_path_is_resolved_from_its_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'patrol' / 'watch.py'
            script.parent.mkdir()
            script.write_text('import time; time.sleep(60)')
            proc = subprocess.Popen([sys.executable, 'watch.py'], cwd=script.parent)
            self.addCleanup(proc.kill)
            time.sleep(0.3)
            saved = watch.SELF
            watch.SELF = os.path.realpath(script)
            self.addCleanup(setattr, watch, 'SELF', saved)
            self.assertTrue(watch.is_watcher(proc.pid))

    def test_check_without_a_watcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(watch.check(Path(tmp) / 'watch.lock', 4242), 'none')

    def test_owner_is_an_ancestor_named_claude_or_zero(self) -> None:
        owner = watch.owner_claude()
        if owner:
            self.assertEqual(Path(f'/proc/{owner}/comm').read_text().strip(), 'claude')


class WindowTest(unittest.TestCase):

    def test_quiet_until_the_first_window(self) -> None:
        for clock, left in (((1, 59), 0), ((2, 0), 5 * 3600), ((6, 59), 60), ((7, 0), 0), ((23, 0), 0)):
            self.assertEqual(watch.quiet_left(datetime(2026, 12, 28, *clock)), left)

    def test_each_window_is_opened_once(self) -> None:
        state: dict = {}
        opened = []
        for minute in range(24 * 60):
            now = datetime(2026, 12, 28) + timedelta(minutes=minute)
            opened += [f'{now:%H:%M} {line}' for line in watch.window_due(now, state)]
        self.assertEqual(opened, ['07:01 EVENT window 07:00', '12:01 EVENT window 12:00', '17:01 EVENT window 17:00'])
        self.assertTrue(watch.window_due(datetime(2026, 12, 29, 7, 1), state))

    def test_a_window_hour_long_past_is_skipped(self) -> None:
        self.assertEqual(watch.window_due(datetime(2026, 12, 28, 8, 0), {}), [])

    def test_nothing_is_polled_in_the_quiet_hours(self) -> None:
        order = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.multiple(watch, STATE_DIR=Path(tmp), STATE_FILE=Path(tmp) / 'watch.json',
                                    LOCK_FILE=Path(tmp) / 'watch.lock', poll_heads=lambda state: None,
                                    quiet_left=mock.Mock(side_effect=[3600, 60, 0]),
                                    window_due=lambda now, state: ['EVENT window 07:00'],
                                    poll_notifications=lambda state: order.append('poll') or 60), \
                mock.patch.object(watch.time, 'sleep', side_effect=order.append), \
                mock.patch.object(watch.OUT, 'count', 0), mock.patch.object(signal, 'signal'):
            self.assertEqual(watch.main(['--once']), 0)
        self.assertEqual(order, [300, 60, 'poll'])


class OnceTest(unittest.TestCase):

    def test_once_exits_after_the_first_poll_with_events(self) -> None:
        calls = []

        def notifications(state: dict) -> int:
            calls.append(1)
            if len(calls) == 2:
                watch.emit(['EVENT notification mention sbgisen/pochi#91 x'])
            return 0

        saved = (watch.STATE_DIR, watch.STATE_FILE, watch.LOCK_FILE, watch.poll_notifications, watch.poll_heads,
                 watch.OUT.count, watch.MIN_POLL)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with tempfile.TemporaryDirectory() as tmp:
            watch.STATE_DIR = Path(tmp)
            watch.STATE_FILE = Path(tmp) / 'watch.json'
            watch.LOCK_FILE = Path(tmp) / 'watch.lock'
            watch.poll_notifications = notifications
            watch.poll_heads = lambda state: None
            watch.OUT.count = 0
            try:
                with mock.patch.object(watch, 'quiet_left', return_value=0), \
                        mock.patch.object(watch, 'window_due', return_value=[]):
                    self.assertEqual(watch.main(['--once']), 0)
                self.assertEqual(len(calls), 2)
                self.assertIn('next_poll', watch.load(watch.STATE_FILE, {}))
            finally:
                (watch.STATE_DIR, watch.STATE_FILE, watch.LOCK_FILE, watch.poll_notifications, watch.poll_heads,
                 watch.OUT.count, watch.MIN_POLL) = saved


if __name__ == '__main__':
    unittest.main()
