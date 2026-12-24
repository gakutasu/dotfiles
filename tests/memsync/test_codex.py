import contextlib
import io
import json
import time
import tomllib
import unittest
from unittest import mock

from tests.memsync.helpers import PairCase
from tests.memsync.helpers import TmpCase
from tests.memsync.helpers import write
from tests.memsync.test_hooks import HookCase
from tests.memsync.test_notes import HO
from tests.memsync.test_notes import MEM

# helpers puts lib/ on sys.path, so it is imported first.
# isort: split
import codex_sync
from memsync import config
from memsync import hooks
from memsync import notes
from memsync import repo
from memsync import state
from memsync.config import Ctx

START = {'session_id': 'c', 'source': 'startup', 'model': 'm', 'transcript_path': None}


def patch_for(*lines) -> dict[str, str]:
    return {'command': '*** Begin Patch\n' + '\n'.join(lines) + '\n*** End Patch\n'}


class CodexHookTest(HookCase):

    def start_codex(self, ctx: Ctx, **more) -> str | None:
        return hooks.session_start(ctx, {**START, 'cwd': str(ctx.home), **more}, time.time(), 'codex')

    def test_session_start_gives_codex_the_index_and_the_rules(self) -> None:
        write(self.a, 'memory/MEMORY.md', '- [題](a.md) — 要点\n')
        write(self.a, 'handoff/p-x.md', HO)
        out = self.start_codex(self.a).splitlines()
        self.assertEqual(out[0], hooks.CODEX_INTRO)
        self.assertIn('- [題](a.md) — 要点', out)
        self.assertLess(out.index('- [題](a.md) — 要点'), out.index(hooks.CODEX_RULES.splitlines()[0]))
        self.assertLess(out.index(hooks.CODEX_RULES.splitlines()[-1]), out.index(notes.LIST_HEADER))
        self.assertNotIn(hooks.CODEX_INTRO, self.start(self.a, sid='claude') or '')

    def test_index_is_cut_where_claude_code_stops_reading(self) -> None:
        write(self.a, 'memory/MEMORY.md', ''.join(f'- line {i}\n' for i in range(config.INDEX_READ_LINES + 50)))
        out = self.start_codex(self.a).splitlines()
        self.assertIn(f'- line {config.INDEX_READ_LINES - 1}', out)
        self.assertNotIn(f'- line {config.INDEX_READ_LINES}', out)
        write(self.a, 'memory/MEMORY.md', ''.join('あ' * 300 + f' {i}\n' for i in range(100)))
        kept = [line for line in self.start_codex(self.a, session_id='c2').splitlines() if line.startswith('あ')]
        self.assertTrue(0 < len(kept) < 100)
        self.assertLessEqual(sum(len(line.encode()) + 1 for line in kept), config.INDEX_READ_BYTES)

    def test_no_index_still_gives_the_rules(self) -> None:
        (self.a.memory / 'MEMORY.md').unlink()
        self.assertEqual(self.start_codex(self.a), hooks.CODEX_RULES)

    def test_apply_patch_paths_are_read_from_the_patch(self) -> None:
        self.start_codex(self.a)
        mine = write(self.a, 'memory/mine.md', MEM)
        note = write(self.a, 'handoff/p-x.md', HO)
        data = {
            'session_id':
                'c',
            'turn_id':
                't',
            'tool_name':
                'apply_patch',
            'cwd':
                '/home/u/proj',
            'tool_input':
                patch_for(
                    f'*** Add File: {mine}',
                    '+body',
                    '*** Update File: src/a.py',
                    '*** Move to: src/b.py',
                    '@@',
                    '-x',
                    '+y',
                    f'*** Update File: {note}',
                    '@@',
                    '+more',
                    '*** Delete File: /home/u/proj/old.py',
                    '  *** Add File: indented.py',
                    '+*** Add File: not-a-header.py',
                ),
            'tool_response':
                'Success. Updated the following files:\n',
        }
        hooks.post_tool(self.a, data, 5.0)
        self.assertEqual(
            sorted(path for _, path in state.touched(self.a, 'c')),
            ['/home/u/proj/indented.py', '/home/u/proj/old.py', '/home/u/proj/src/a.py', '/home/u/proj/src/b.py'],
        )
        session = state.load_session(self.a, 'c')
        self.assertEqual(sorted(session['own']), ['handoff/p-x.md', 'memory/mine.md'])
        self.assertEqual((session['handoff'], session['handoff_at']), ('handoff/p-x.md', 5.0))
        self.wait_until(lambda: not repo.unsent(self.a))
        self.assertIsNone(
            hooks.prompt(self.a, {
                'session_id': 'c',
                'turn_id': 't2',
                'prompt': 'x'
            }, time.time(), 'codex'))
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'mine.md').exists())

    def test_a_patch_without_paths_and_a_shell_command_do_nothing(self) -> None:
        for tool_input in ({'command': '*** Begin Patch\n*** End Patch\n'}, {'command': 3}, 'text', None):
            hooks.post_tool(self.a, {'session_id': 'c', 'tool_name': 'apply_patch', 'tool_input': tool_input}, 1.0)
        hooks.post_tool(self.a, {'session_id': 'c', 'tool_name': 'Bash', 'tool_input': {'command': 'cat > f'}}, 1.0)
        self.assertEqual(state.touched(self.a, 'c'), [])

    def test_a_sub_agent_and_a_session_without_a_start_are_not_flooded(self) -> None:
        write(self.b, 'memory/new.md', MEM)
        repo.sync(self.b)
        later = time.time() + 10_000
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 'child', 'agent_id': 'a1'}, later, 'codex'))
        self.assertFalse((self.a.state / 'sessions' / 'child.json').exists())
        self.assertIsNone(hooks.prompt(self.a, {'session_id': 'late'}, later))
        write(self.b, 'memory/newer.md', MEM)
        repo.sync(self.b)
        out = hooks.prompt(self.a, {'session_id': 'late'}, later + 10_000)
        self.assertEqual(out.splitlines()[1:], ['- メモリ 追加: memory/newer.md — 要点'])

    def test_a_shell_write_is_sent_at_the_end_of_the_turn(self) -> None:
        write(self.a, 'memory/shell.md', MEM)
        hooks.stop_worker(self.a, 'c', time.time())
        repo.sync(self.b)
        self.assertTrue((self.b.memory / 'shell.md').exists())

    def test_entry_output_has_only_the_keys_codex_accepts(self) -> None:
        stdin = json.dumps({**START, 'cwd': str(self.a.home), 'hook_event_name': 'SessionStart'})
        p = self.run_entry('session-start', stdin, '--harness=codex')
        out = json.loads(p.stdout)
        self.assertEqual(list(out), ['hookSpecificOutput'])
        self.assertEqual(sorted(out['hookSpecificOutput']), ['additionalContext', 'hookEventName'])
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'SessionStart')
        self.assertIn(hooks.CODEX_RULES, out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(
            self.run_entry('--harness=codex', stdin.replace('"c"', '"c2"'), 'session-start').stdout, p.stdout)
        stop = json.dumps({
            'session_id': 'c',
            'turn_id': 't',
            'stop_hook_active': False,
            'last_assistant_message': None
        })
        p = self.run_entry('stop', stop, '--harness=codex')
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, '', ''))


def convert(handler: dict, event: str = 'Stop') -> tuple[dict | None, str]:
    with contextlib.redirect_stdout(io.StringIO()) as out:
        return codex_sync.convert_handler(handler, 'settings.json', None, event), out.getvalue()


class CodexSyncHooksTest(unittest.TestCase):
    ENTRY = 'python3 ~/.claude/hooks/memory_sync.py'

    def test_the_memory_hook_is_mirrored_with_its_argument(self) -> None:
        out, _ = convert({'type': 'command', 'command': f'{self.ENTRY} stop', 'timeout': 5})
        self.assertEqual(out, {'type': 'command', 'command': f'{self.ENTRY} stop --harness=codex', 'timeout': 5})
        out, _ = convert({'type': 'command', 'command': f'{self.ENTRY} session-start', 'timeout': 10}, 'SessionStart')
        self.assertEqual(out['additionalContextLimit'], 0)
        self.assertTrue(out['command'].endswith('session-start --harness=codex'))

    def test_claude_code_only_handlers_are_left_out(self) -> None:
        for handler in (
            {
                'type': 'command',
                'command': f'{self.ENTRY} rewake',
                'asyncRewake': True,
                'timeout': 900
            },
            {
                'type': 'command',
                'command': f'{self.ENTRY} post-tool',
                'if': 'Read(~/ai-memory/handoff/**)'
            },
            {
                'type': 'command',
                'command': 'python3 ~/.claude/hooks/session_title_prefix.py'
            },
            {
                'type': 'command',
                'command': 'sh ~/.claude/hooks/migrate_history.sh --hook'
            },
        ):
            out, log = convert(handler)
            self.assertIsNone(out, handler)
            self.assertTrue(log.startswith('skip\t'), log)

    def test_groups_keep_their_matcher_and_order(self) -> None:
        settings = {
            'SessionStart': [{
                'hooks': [
                    {
                        'type': 'command',
                        'command': 'sh ~/.claude/hooks/migrate_history.sh --hook'
                    },
                    {
                        'type': 'command',
                        'command': f'{self.ENTRY} session-start',
                        'timeout': 10
                    },
                ]
            }],
            'PostToolUse': [
                {
                    'matcher': 'Write|Edit|NotebookEdit',
                    'hooks': [{
                        'type': 'command',
                        'command': f'{self.ENTRY} post-tool'
                    }]
                },
                {
                    'matcher': 'Read',
                    'hooks': [{
                        'type': 'command',
                        'command': f'{self.ENTRY} post-tool',
                        'if': 'Read(x)'
                    }]
                },
            ],
            'Stop': [{
                'hooks': [
                    {
                        'type': 'command',
                        'command': f'{self.ENTRY} stop',
                        'timeout': 5
                    },
                    {
                        'type': 'command',
                        'command': f'{self.ENTRY} rewake',
                        'asyncRewake': True
                    },
                ]
            }],
        }
        target = {}
        with contextlib.redirect_stdout(io.StringIO()):
            codex_sync.merge_hooks(target, settings, 'settings.json')
        self.assertEqual(sorted(target), ['PostToolUse', 'SessionStart', 'Stop'])
        self.assertEqual([g.get('matcher') for g in target['PostToolUse']], ['Write|Edit|NotebookEdit'])
        self.assertEqual([len(g['hooks']) for g in target['SessionStart'] + target['Stop']], [1, 1])


class CodexSyncNativePluginsTest(unittest.TestCase):
    settings = {'enabledPlugins': dict.fromkeys(codex_sync.NATIVE_PLUGINS, True)}
    wanted = sorted(codex_sync.NATIVE_PLUGINS.values())

    def sync(self, previous: list[str], quick: bool, run: object) -> tuple[list[str], str]:
        with mock.patch.object(codex_sync.subprocess, 'run', side_effect=run) as self.run_mock:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                managed = codex_sync.sync_native_plugins(self.settings, previous, quick)
        return managed, out.getvalue()

    def test_quick_asks_codex_only_when_the_wanted_plugins_changed(self) -> None:
        listed = mock.Mock(returncode=0, stdout='{"installed": []}')
        self.assertEqual(self.sync(self.wanted, True, [])[0], self.wanted)
        self.run_mock.assert_not_called()
        self.assertEqual(self.sync([], True, [listed, listed])[0], self.wanted)

    def test_a_server_that_does_not_answer_keeps_the_record(self) -> None:
        managed, out = self.sync(self.wanted, False, codex_sync.subprocess.TimeoutExpired('codex', 1))
        self.assertEqual(managed, self.wanted)
        self.assertIn('no answer', out)


class CodexSyncMainTest(TmpCase):

    def setUp(self) -> None:
        super().setUp()
        self.settings = self.tmp / 'dotfiles/.claude/settings.json'
        self.settings.parent.mkdir(parents=True)
        self.write_hook('one')
        codex_home = self.tmp / 'codex'
        for name, value in (
            ('CODEX_HOME', codex_home),
            ('HOOKS_FILE', codex_home / 'hooks.json'),
            ('RULES_FILE', codex_home / 'claude.rules'),
            ('CONFIG_FILE', codex_home / 'config.toml'),
            ('MANIFEST', codex_home / 'claude-sync.json'),
            ('LEGACY_CODEX_SKILLS', codex_home / 'skills'),
            ('AGENTS_SKILLS', self.tmp / 'agents'),
            ('MEMORY_REPO', self.tmp / 'none'),
            ('INSTALLED_PLUGINS', self.tmp / 'installed_plugins.json'),
            ('sync_native_plugins', lambda *_: []),
        ):
            patcher = mock.patch.object(codex_sync, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_hook(self, command: str) -> None:
        hooks_json = {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}
        self.settings.write_text(json.dumps({'hooks': hooks_json}))

    def todo(self, *args: str) -> bool:
        argv = ['codex_sync.py', str(self.tmp / 'dotfiles'), *args]
        with mock.patch.object(codex_sync.sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()) as out:
            codex_sync.main()
        return '\ntodo\t' in '\n' + out.getvalue()

    def test_an_approval_found_by_the_quick_run_is_told_once_more_by_the_full_run(self) -> None:
        runs = [self.todo('--quick'), self.todo('--quick'), self.todo(), self.todo()]
        self.assertEqual(runs, [True, False, True, False])

    def test_a_broken_settings_file_changes_nothing(self) -> None:
        self.todo()
        before = codex_sync.HOOKS_FILE.read_text()
        self.settings.write_text('{"hooks": ')
        with self.assertRaises(SystemExit):
            self.todo('--quick')
        self.assertEqual(codex_sync.HOOKS_FILE.read_text(), before)


class CodexSyncMemoryRootTest(TmpCase):

    def setUp(self) -> None:
        super().setUp()
        self.config = self.tmp / 'codex' / 'config.toml'
        self.repo = self.tmp / 'ai-memory'
        (self.repo / '.git').mkdir(parents=True)
        for name, value in (('CONFIG_FILE', self.config), ('MEMORY_REPO', self.repo)):
            patcher = mock.patch.object(codex_sync, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_sync(self) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            codex_sync.sync_memory_root()
        return out.getvalue()

    def roots(self) -> list[str]:
        return tomllib.loads(self.config.read_text()).get('sandbox_workspace_write', {}).get('writable_roots')

    def test_the_root_is_added_once_and_the_rest_is_kept(self) -> None:
        self.config.parent.mkdir()
        self.config.write_text('model = "m"\n\n[hooks.state."/x:stop:0:0"]\ntrusted_hash = "sha256:1"\n')
        self.assertTrue(self.run_sync().startswith('ok\t'))
        self.assertEqual(self.roots(), [str(self.repo)])
        parsed = tomllib.loads(self.config.read_text())
        self.assertEqual((parsed['model'], parsed['hooks']['state']['/x:stop:0:0']['trusted_hash']), ('m', 'sha256:1'))
        before = self.config.read_text()
        self.assertIn('up to date', self.run_sync())
        self.assertEqual(self.config.read_text(), before)

    def test_a_missing_config_is_created(self) -> None:
        self.run_sync()
        self.assertEqual(self.roots(), [str(self.repo)])

    def test_an_existing_table_or_profile_is_left_to_the_user(self) -> None:
        self.config.parent.mkdir()
        for text in (
                '[sandbox_workspace_write]\nnetwork_access = true\n',
                '[sandbox_workspace_write]\nwritable_roots = ["/other"]\n',
                'default_permissions = "p"\n',
                'this is = not toml =\n',
        ):
            self.config.write_text(text)
            self.assertTrue(self.run_sync().startswith('warn\t'), text)
            self.assertEqual(self.config.read_text(), text)

    def test_nothing_happens_before_the_repository_is_cloned(self) -> None:
        (self.repo / '.git').rmdir()
        self.assertEqual(self.run_sync(), '')
        self.assertFalse(self.config.exists())


class CodexPairSmokeTest(PairCase):

    def test_codex_on_one_machine_and_claude_code_on_the_other_see_each_other(self) -> None:
        write(self.a, 'memory/from-codex.md', MEM)
        hooks.stop_worker(self.a, 'c', time.time())
        hooks.session_start(self.b, {'session_id': 's', 'cwd': str(self.b.home), 'source': 'startup'}, time.time())
        self.assertTrue((self.b.memory / 'from-codex.md').exists())
        hooks.session_start(self.a, {**START, 'cwd': str(self.a.home)}, time.time(), 'codex')
        write(self.b, 'memory/from-claude.md', MEM)
        repo.sync(self.b)
        out = hooks.prompt(self.a, {'session_id': 'c', 'turn_id': 't'}, time.time() + 10_000, 'codex')
        self.assertIn('memory/from-claude.md', out or '')
