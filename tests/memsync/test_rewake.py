from collections.abc import Callable
import json
import time
import unittest

from tests.memsync.test_hooks import HookCase

# helpers puts lib/ on sys.path, so it is imported first.
# isort: split
from memsync import hooks
from memsync import repo
from memsync import state
from memsync.config import Ctx

ENV = {'CLAUDE_CODE_SESSION_ATTENDED': '1', 'CLAUDE_CODE_ENTRYPOINT': 'cli', 'CLAUDE_PID': '1'}
DATA = {'session_id': 's', 'stop_hook_active': False, 'prompt_id': 'p1'}


class RewakeTest(HookCase):

    def setUp(self) -> None:
        super().setUp()
        self.ctx = self.a

    def arm(self) -> None:
        state.add_touched(self.ctx, 's', '/home/u/proj/a.py', 100.0)

    def rewake(self,
               data: dict = DATA,
               env: dict[str, str] = ENV,
               sleep: Callable[[float], object] = lambda _: None,
               alive: Callable[[int], bool] = lambda pid: True) -> str | None:
        return hooks.rewake(self.ctx, data, env, sleep=sleep, clock=lambda: 1000.0, alive=alive)

    def test_not_armed_without_changes_or_when_unattended(self) -> None:
        self.assertFalse(hooks.should_arm(self.ctx, DATA, ENV))
        self.arm()
        self.assertTrue(hooks.should_arm(self.ctx, DATA, ENV))
        self.assertTrue(hooks.should_arm(self.ctx, DATA, {**ENV, 'CLAUDE_CODE_ENTRYPOINT': 'claude-vscode'}))
        self.assertFalse(hooks.should_arm(self.ctx, DATA, {**ENV, 'CLAUDE_CODE_SESSION_ATTENDED': '0'}))
        self.assertFalse(hooks.should_arm(self.ctx, DATA, {**ENV, 'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}))
        self.assertFalse(hooks.should_arm(self.ctx, {**DATA, 'stop_hook_active': True}, ENV))
        self.assertFalse(hooks.should_arm(self.ctx, {**DATA, 'agent_id': 'x'}, ENV))
        self.assertFalse(hooks.should_arm(self.ctx, DATA, {}))

    def test_not_armed_after_the_memo_was_written(self) -> None:
        self.arm()
        state.update_session(self.ctx, 's', lambda s: s.update(handoff='handoff/x.md', handoff_at=200.0))
        self.assertFalse(hooks.should_arm(self.ctx, DATA, ENV))
        state.add_touched(self.ctx, 's', '/home/u/proj/b.py', 300.0)
        self.assertTrue(hooks.should_arm(self.ctx, DATA, ENV))

    def test_wakes_after_ten_minutes_of_silence(self) -> None:
        self.arm()
        slept = []
        msg = self.rewake(sleep=slept.append)
        self.assertEqual(sum(slept), 600)
        self.assertTrue(msg.startswith('自動追記: 返答から 10 分'))
        self.assertIn('対応するメモ: なし（新しく作る）', msg)
        self.assertFalse(hooks.should_arm(self.ctx, DATA, ENV))

    def test_message_names_the_note_of_the_session(self) -> None:
        self.arm()
        state.update_session(self.ctx, 's', lambda s: s.update(handoff='handoff/p-x.md'))
        self.assertIn('対応するメモ: handoff/p-x.md', self.rewake())

    def test_a_new_prompt_cancels_it(self) -> None:
        self.arm()
        calls = []

        def sleep(_: float) -> None:
            if not calls:
                hooks.prompt(self.ctx, {'session_id': 's', 'prompt_id': 'p2'}, time.time())
            calls.append(1)

        self.assertIsNone(self.rewake(sleep=sleep))
        self.assertEqual(len(calls), 1)
        self.assertTrue(hooks.should_arm(self.ctx, DATA, ENV))

    def test_a_newer_stop_takes_over(self) -> None:
        self.arm()
        results = []

        def sleep(_: float) -> None:
            if not results:
                results.append(self.rewake())

        self.assertIsNone(self.rewake(sleep=sleep))
        self.assertIn('自動追記', results[0])

    def test_a_stop_that_starts_after_the_next_prompt_does_nothing(self) -> None:
        self.arm()
        hooks.prompt(self.ctx, {'session_id': 's', 'prompt_id': 'p2'}, time.time())
        slept = []
        self.assertIsNone(self.rewake(sleep=slept.append))
        self.assertEqual(slept, [])
        self.assertIn('自動追記', self.rewake(data={**DATA, 'prompt_id': 'p2'}))

    def test_prompt_cancels_before_it_waits_for_the_pull(self) -> None:
        self.arm()
        state.update_session(self.ctx, 's', lambda s: s.update(stop_token='old-timer', prompt_id='p1'))
        seen = []
        real = repo.request_sync

        def slow_pull(ctx: Ctx, wait: float = 0) -> bool:
            seen.append(state.load_session(ctx, 's').get('stop_token'))
            return real(ctx, wait)

        repo.request_sync = slow_pull
        self.addCleanup(setattr, repo, 'request_sync', real)
        hooks.prompt(self.ctx, {'session_id': 's', 'prompt_id': 'p2'}, time.time())
        self.assertEqual(seen, [''])

    def test_a_closed_session_cancels_it(self) -> None:
        self.arm()
        self.assertIsNone(self.rewake(alive=lambda pid: False))

    def test_memo_written_during_the_wait_cancels_it(self) -> None:
        self.arm()

        def sleep(_: float) -> None:
            state.update_session(self.ctx, 's', lambda s: s.update(handoff_at=500.0))

        self.assertIsNone(self.rewake(sleep=sleep))

    def test_entry_exits_2_with_the_message_on_stderr(self) -> None:
        self.arm()
        p = self.run_entry('rewake', json.dumps(DATA), **ENV, AI_MEMORY_REWAKE_AFTER='0')
        self.assertEqual((p.returncode, p.stdout), (2, ''))
        self.assertIn('自動追記', p.stderr)

    def test_entry_exits_0_at_once_in_print_mode(self) -> None:
        self.arm()
        began = time.monotonic()
        env = {**ENV, 'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli', 'CLAUDE_CODE_SESSION_ATTENDED': '0'}
        p = self.run_entry('rewake', json.dumps(DATA), **env)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        self.assertLess(time.monotonic() - began, 2)


if __name__ == '__main__':
    unittest.main()
