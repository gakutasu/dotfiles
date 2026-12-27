from collections.abc import Callable
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest import mock

from tests.memsync.helpers import ENTRY
from tests.memsync.helpers import git
from tests.memsync.helpers import PairCase
from tests.memsync.helpers import write
from tests.memsync.test_notes import HO
from tests.memsync.test_notes import MEM

# helpers puts lib/ on sys.path, so it is imported first.
# isort: split
from memsync import config
from memsync import hooks
from memsync import notes
from memsync import repo
from memsync import state
from memsync.config import Ctx

LATER = 10_000


class HookCase(PairCase):

    def wait_until(self, condition: Callable[[], object], timeout: float = 15) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail('condition not met in time')

    def start(self, ctx: Ctx, sid: str = 's', cwd: Path | None = None, source: str = 'startup') -> str | None:
        return hooks.session_start(ctx, {
            'session_id': sid,
            'cwd': str(cwd or ctx.home),
            'source': source
        }, time.time())

    def run_entry(self, event: str, stdin: str, *args, ctx: Ctx | None = None, **env) -> subprocess.CompletedProcess:
        ctx = ctx or self.a
        full = {
            **os.environ,
            'AI_MEMORY_REPO': str(ctx.repo),
            'AI_MEMORY_STATE': str(ctx.state),
            'AI_MEMORY_HOST': ctx.host,
            **env,
        }
        return subprocess.run(
            [sys.executable, str(ENTRY), event, *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=full,
            timeout=60,
        )


class PullModeTest(unittest.TestCase):

    def test_pull_mode(self) -> None:
        self.assertEqual(
            [hooks.pull_mode(1000, 1000 - d) for d in (0, 60, 61, 300, 301)],
            ['skip', 'skip', 'background', 'background', 'wait'],
        )
        self.assertEqual(hooks.pull_mode(1000, 0), 'wait')
        self.assertEqual(hooks.pull_mode(1000, None), 'wait')
        self.assertEqual(hooks.pull_mode(1000, 2000), 'skip')


class PromptTest(HookCase):

    def test_prompt_injects_what_arrived_from_the_other_machine(self) -> None:
        self.assertIsNone(self.start(self.a))
        write(self.b, 'memory/new.md', MEM)
        repo.sync(self.b)
        out = hooks.prompt(self.a, {'session_id': 's'}, time.time() + LATER)
        self.assertEqual(out.splitlines(), [notes.CHANGES_HEADER, '- メモリ 追加: memory/new.md — 要点'])
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 's'}, time.time()))

    def test_busy_prompts_do_not_wait_and_get_the_news_next_time(self) -> None:
        self.start(self.a)
        write(self.b, 'memory/new.md', MEM)
        repo.sync(self.b)
        state.update_global(self.a, lambda g: g.update(pull_attempt=time.time() - 120))
        began = time.monotonic()
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 's'}, time.time()))
        self.assertLess(time.monotonic() - began, 1.0)
        self.wait_until(lambda: (self.a.memory / 'new.md').exists())
        self.assertIn('memory/new.md', hooks.prompt(self.a, {'session_id': 's'}, time.time()))

    def test_more_than_ten_changes_are_counted(self) -> None:
        self.start(self.a)
        for i in range(13):
            write(self.b, f'memory/m{i:02}.md', MEM)
        repo.sync(self.b)
        lines = hooks.prompt(self.a, {'session_id': 's'}, time.time() + LATER).splitlines()
        self.assertEqual(len(lines), 12)
        self.assertEqual(lines[-1], '- ほか 3 件')

    def test_own_writes_are_sent_but_not_echoed(self) -> None:
        self.start(self.a)
        path = write(self.a, 'memory/mine.md', MEM)
        hooks.post_tool(self.a, {
            'session_id': 's',
            'tool_name': 'Write',
            'tool_input': {
                'file_path': str(path)
            }
        }, time.time())
        self.wait_until(lambda: not repo.unsent(self.a))
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 's'}, time.time()))
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'mine.md').exists())

    def test_another_session_on_the_same_machine_is_told(self) -> None:
        self.start(self.a, sid='one')
        self.start(self.a, sid='two')
        path = write(self.a, 'memory/mine.md', MEM)
        hooks.post_tool(self.a, {
            'session_id': 'one',
            'tool_name': 'Write',
            'tool_input': {
                'file_path': str(path)
            }
        }, time.time())
        self.assertIn('memory/mine.md', hooks.prompt(self.a, {'session_id': 'two'}, time.time()))

    def test_post_tool_records_work_files_and_handoff(self) -> None:
        data = {'session_id': 's', 'tool_name': 'Edit', 'cwd': '/home/u/proj', 'tool_input': {'file_path': 'a.py'}}
        hooks.post_tool(self.a, data, 5.0)
        self.assertEqual(state.touched(self.a, 's'), [(5.0, '/home/u/proj/a.py')])
        hooks.post_tool(self.a, {
            'session_id': 's',
            'tool_name': 'Read',
            'tool_input': {
                'file_path': '/home/u/proj/b.py'
            }
        }, 5.5)
        self.assertEqual(len(state.touched(self.a, 's')), 1)
        path = write(self.a, 'handoff/p-x.md', HO)
        hooks.post_tool(self.a, {'session_id': 's', 'tool_name': 'Write', 'tool_input': {'file_path': str(path)}}, 6.0)
        s = state.load_session(self.a, 's')
        self.assertEqual((s['handoff'], s['handoff_at']), ('handoff/p-x.md', 6.0))
        self.assertEqual(len(state.touched(self.a, 's')), 1)
        hooks.post_tool(self.a, {'session_id': 's', 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}, 7.0)
        self.wait_until(lambda: not repo.unsent(self.a))

    def test_reading_a_note_ties_the_session_to_it(self) -> None:
        write(self.a, 'handoff/p-x.md', HO)
        write(self.a, 'handoff/p-y.md', HO)
        read = {'session_id': 's', 'tool_name': 'Read', 'tool_input': {'file_path': str(self.a.handoff / 'p-x.md')}}
        hooks.post_tool(self.a, read, 1.0)
        s = state.load_session(self.a, 's')
        self.assertEqual(s['handoff'], 'handoff/p-x.md')
        self.assertNotIn('handoff_at', s)
        read['tool_input']['file_path'] = str(self.a.handoff / 'p-y.md')
        hooks.post_tool(self.a, read, 2.0)
        self.assertEqual(state.load_session(self.a, 's')['handoff'], 'handoff/p-x.md')
        hooks.post_tool(self.a, {**read, 'tool_name': 'Edit'}, 3.0)
        self.assertEqual(state.load_session(self.a, 's')['handoff'], 'handoff/p-y.md')
        self.wait_until(lambda: not repo.unsent(self.a))

    def test_session_start_lists_handoffs_and_what_the_pull_brought(self) -> None:
        write(self.b, 'handoff/albion-door.md', HO)
        repo.sync(self.b)
        out = self.start(self.a, sid='s2', cwd=self.a.home / 'albion')
        self.assertIn(notes.LIST_HEADER, out)
        self.assertIn('- albion-door.md — ドア再試行', out)
        self.assertIn('- 引き継ぎ 追加: handoff/albion-door.md', out)
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 's2'}, time.time()))

    def test_resume_reports_what_changed_while_away(self) -> None:
        self.start(self.a)
        write(self.b, 'memory/new.md', MEM)
        repo.sync(self.b)
        self.assertIn('memory/new.md', self.start(self.a, source='resume'))

    def test_session_start_output_stays_under_the_limit(self) -> None:
        for count in (60, 200):
            items = ''.join(f'- [{i}]({i}.md) — ' + 'あ' * 200 + '\n' for i in range(count))
            write(self.a, 'memory/index-albion.md', '<!-- paths: albion -->\n\n' + items)
            out = self.start(self.a, sid=f's{count}', cwd=self.a.home / 'albion') or ''
            self.assertLessEqual(len(out), config.HOOK_OUTPUT_CHARS)
            self.assertIn('- [0](0.md)', out)
            self.assertIn('行を省いた', out)

    def test_the_index_gives_way_to_warnings_and_handoffs(self) -> None:
        items = ''.join(f'- [{i}]({i}.md) — ' + 'あ' * 60 + '\n' for i in range(200))
        write(self.a, 'memory/index-albion.md', '<!-- paths: albion -->\n\n' + items)
        write(self.a, 'memory/a.conflict-desktop.md', MEM)
        write(self.a, 'handoff/albion-door.md', HO)
        state.update_global(self.a, lambda g: g.update(blocked={'memory/key.md': 'x'}, fail_count=5))
        with mock.patch.object(repo, 'request_sync'):
            out = self.start(self.a, cwd=self.a.home / 'albion') or ''
        self.assertLessEqual(len(out), config.HOOK_OUTPUT_CHARS)
        for part in ('- 衝突:', '秘密らしき文字列', '続けて失敗', 'albion-door.md', 'index-albion.md が', '(0.md)'):
            self.assertIn(part, out)

    def test_many_long_changes_do_not_hide_the_prompt_output(self) -> None:
        self.start(self.a)
        for i in range(10):
            write(self.a, f'memory/m{i}.md', MEM.replace('description: ', 'description: ' + 'あ' * 1200))
        with mock.patch.object(repo, 'request_sync'):
            out = hooks.prompt(self.a, {'session_id': 's'}, time.time()) or ''
        self.assertIn('memory/m9.md', out)
        self.assertLessEqual(len(out), config.HOOK_OUTPUT_CHARS)

    def test_session_start_gives_the_index_of_the_folder(self) -> None:
        big = 'あ' * 7000
        write(self.a, 'memory/index-albion.md', f'<!-- paths: albion -->\n\n## albion\n- [x](x.md) — {big}\n')
        repo.sync(self.a)
        self.assertNotIn('(x.md)', self.start(self.a) or '')
        out = self.start(self.a, sid='s2', cwd=self.a.home / 'albion') or ''
        self.assertIn('- [x](x.md)', out)
        self.assertIn('- index-albion.md が 70', out)

    def test_session_start_mentions_conflict_copies_and_a_big_index(self) -> None:
        write(self.a, 'memory/a.conflict-desktop.md', MEM)
        write(self.a, 'memory/MEMORY.md', '- [x](x.md) — ' + 'あ' * 8000 + '\n')
        repo.sync(self.a)
        out = self.start(self.a)
        self.assertIn('- 衝突: memory/a.md と memory/a.conflict-desktop.md', out)
        self.assertIn('MEMORY.md が 24', out)
        self.assertIn('- 衝突:', self.start(self.a, sid='other'))

    def test_blocked_and_failure_lines(self) -> None:
        now = time.time()
        write(self.a, 'memory/k.md', 'x\n')
        state.update_global(self.a,
                            lambda g: g.update(blocked={'memory/k.md': 'aws-key'}, fail_count=3, pull_attempt=now))
        out = hooks.prompt(self.a, {'session_id': 's'}, now)
        self.assertIn('- 秘密らしき文字列（aws-key）があり、同期を止めている: memory/k.md。値を消して書き直す', out)
        self.assertIn('- メモリの同期が 3 回続けて失敗。最後の成功は なし。ログ: ', out)
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 's'}, now + 10))
        state.update_global(self.a, lambda g: g.update(pull_attempt=now + 1801))
        self.assertIn('続けて失敗', hooks.prompt(self.a, {'session_id': 's'}, now + 1801))
        state.update_global(self.a, lambda g: g.update(fail_count=2, pull_attempt=now + 4000))
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 's'}, now + 4000))

    def test_offline_prompt_returns_within_the_cap(self) -> None:
        self.start(self.a)
        self.origin.rename(self.origin.with_name('gone.git'))
        write(self.a, 'memory/offline.md', MEM)
        began = time.monotonic()
        hooks.prompt(self.a, {'session_id': 's'}, time.time() + LATER)
        self.assertLess(time.monotonic() - began, config.WAIT_CAP + 1)
        self.wait_until(lambda: state.load_global(self.a).get('fail_count', 0) >= 1)
        self.origin.with_name('gone.git').rename(self.origin)
        self.assertTrue(repo.sync(self.a).pushed)

    def test_stop_worker_updates_the_block_and_sends(self) -> None:
        work = self.a.home / 'proj'
        work.mkdir()
        git(self.tmp, 'init', '-q', '-b', 'main', str(work))
        (work / 'a.py').write_text('x\n')
        git(work, 'add', '-A')
        git(work, 'commit', '-q', '-m', 'feat: first')
        path = write(self.a, 'handoff/p-x.md', HO)
        hooks.post_tool(self.a, {
            'session_id': 's',
            'tool_name': 'Write',
            'tool_input': {
                'file_path': str(path)
            }
        }, time.time())
        hooks.post_tool(self.a, {
            'session_id': 's',
            'tool_name': 'Edit',
            'tool_input': {
                'file_path': str(work / 'a.py')
            }
        }, time.time())
        hooks.stop_worker(self.a, 's', time.time())
        repo.sync(self.b)
        text = (self.b.handoff / 'p-x.md').read_text()
        self.assertIn('<!-- machine:laptop:begin -->', text)
        self.assertIn('- `proj` ブランチ `main`', text)

    def test_stop_hook_returns_at_once_and_sends_in_the_background(self) -> None:
        write(self.a, 'memory/by-bash.md', MEM)
        began = time.monotonic()
        hooks.stop(self.a, {'session_id': 's'}, time.time())
        self.assertLess(time.monotonic() - began, 0.5)
        self.wait_until(lambda: not repo.unsent(self.a))


class EntryTest(HookCase):

    def test_entry_bad_input_and_missing_repo_do_nothing(self) -> None:
        for stdin in ('', 'not json', '[]'):
            p = self.run_entry('prompt', stdin)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))
        plain = self.tmp / 'plain'
        (plain / 'memory').mkdir(parents=True)
        stdin = json.dumps({'session_id': 's', 'cwd': '/', 'source': 'startup'})
        for event in ('session-start', 'prompt', 'post-tool', 'stop', 'rewake', 'sync'):
            p = self.run_entry(event, stdin, AI_MEMORY_REPO=str(plain))
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''), event)
        self.assertEqual(sorted(x.name for x in plain.iterdir()), ['memory'])
        self.assertEqual(self.run_entry('no-such-event', stdin).returncode, 0)

    def test_entry_prints_one_json_object(self) -> None:
        self.start(self.a, sid='s9')
        write(self.b, 'memory/new.md', MEM)
        repo.sync(self.b)
        state.update_global(self.a, lambda g: g.update(pull_attempt=0))
        p = self.run_entry('prompt', json.dumps({'session_id': 's9', 'cwd': str(self.a.home)}))
        out = json.loads(p.stdout)
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')
        self.assertIn('memory/new.md', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.run_entry('prompt', json.dumps({'session_id': 's9'})).stdout, '')

    def test_entry_session_start_names_its_event(self) -> None:
        write(self.a, 'handoff/p-x.md', HO)
        p = self.run_entry('session-start',
                           json.dumps({
                               'session_id': 's',
                               'cwd': str(self.a.home),
                               'source': 'startup'
                           }))
        self.assertEqual(json.loads(p.stdout)['hookSpecificOutput']['hookEventName'], 'SessionStart')

    def test_entry_sync_needs_no_input(self) -> None:
        write(self.a, 'memory/n.md', MEM)
        self.assertEqual(self.run_entry('sync', '').returncode, 0)
        self.assertFalse(repo.unsent(self.a))

    def test_entry_survives_a_crash_inside(self) -> None:
        blocker = self.tmp / 'not-a-folder'
        blocker.write_text('x')
        p = self.run_entry('prompt', json.dumps({'session_id': 's'}), AI_MEMORY_STATE=str(blocker))
        self.assertEqual((p.returncode, p.stdout), (0, ''))
        self.assertNotIn('Traceback', p.stderr)


if __name__ == '__main__':
    unittest.main()
