import contextlib
import importlib.machinery
import importlib.util
import io
import os
import pathlib
import tempfile
import unittest
import unittest.mock

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / '.local' / 'bin' / 'claude-usage-merge'
loader = importlib.machinery.SourceFileLoader('claude_usage_merge', str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
merge = importlib.util.module_from_spec(spec)
loader.exec_module(merge)

LOGS = merge.MERGED / 'logs'
SHOWN = merge.MERGED / merge.CLAUDE
CODEX = merge.MERGED / 'codex'


class ClaudeUsageMerge(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = pathlib.Path(folder.name)
        self.logs = self.home / '.claude' / 'projects' / 'all'
        self.log = self.write(self.logs / 's1.jsonl', '1\n')
        self.write(self.logs / 's1' / 'subagents' / 'agent-a.jsonl', 'a\n')
        self.write(self.logs / 's1' / 'subagents' / 'agent-a.meta.json', '{}')
        self.write(self.logs / 'image.png', 'no')
        self.write(self.home / '.claude' / '.credentials.json', '{}')

    def write(self, file: pathlib.Path, text: str, mtime: int | None = None) -> pathlib.Path:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        if mtime:
            os.utime(file, (mtime, mtime))
        return file

    def other(self, name: str, text: str, mtime: int | None = None) -> pathlib.Path:
        """Write a log as if the laptop had sent it."""
        return self.write(self.home / LOGS / 'laptop' / name, text, mtime)

    def gather(self) -> None:
        self.assertEqual(merge.keep(self.home, 'hub'), 0)
        self.assertEqual(merge.show(self.home), 0)

    def files(self, folder: pathlib.Path) -> list:
        return sorted(str(f.relative_to(folder)) for f in folder.rglob('*') if f.is_file())

    def test_shows_only_logs(self) -> None:
        self.gather()
        wanted = ['hub-all/s1.jsonl', 'hub-all/s1/subagents/agent-a.jsonl', 'hub-all/s1/subagents/agent-a.meta.json']
        self.assertEqual(self.files(self.home / SHOWN), wanted)
        self.gather()
        self.assertEqual(self.files(self.home / SHOWN), wanted)

    def test_added_lines_show_up(self) -> None:
        self.gather()
        with self.log.open('a') as f:
            f.write('2\n')
        self.assertEqual((self.home / SHOWN / 'hub-all' / 's1.jsonl').read_text(), '1\n2\n')

    def test_replaced_log(self) -> None:
        self.gather()
        self.log.unlink()
        self.log.write_text('new\n')
        self.gather()
        self.assertEqual((self.home / SHOWN / 'hub-all' / 's1.jsonl').read_text(), 'new\n')

    def test_deleted_log_is_kept(self) -> None:
        self.gather()
        self.log.unlink()
        self.gather()
        self.assertEqual((self.home / SHOWN / 'hub-all' / 's1.jsonl').read_text(), '1\n')

    def test_one_bad_log_does_not_stop_the_rest(self) -> None:
        self.write(self.logs / 'a.jsonl', 'a\n')
        link = os.link

        def refuse(file: pathlib.Path, to: pathlib.Path) -> None:
            if file.name == 'a.jsonl':
                raise PermissionError(file)
            link(file, to)

        with unittest.mock.patch.object(os, 'link', refuse), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(merge.keep(self.home, 'hub'), 1)
        self.assertIn('hub/claude/projects/all/s1.jsonl', self.files(self.home / LOGS))

    def test_login_is_a_link(self) -> None:
        self.gather()
        self.assertEqual((self.home / merge.MERGED / merge.LOGIN).readlink(),
                         self.home / '.claude' / '.credentials.json')

    def test_same_session_on_both(self) -> None:
        self.other('claude/projects/all/s1.jsonl', '1\n')
        self.gather()
        self.assertEqual(len([f for f in self.files(self.home / SHOWN) if f.endswith('/s1.jsonl')]), 1)
        # The laptop went on with it: the longer one takes over.
        self.other('claude/projects/all/s1.jsonl', '1\n2\n')
        self.gather()
        self.assertEqual([f for f in self.files(self.home / SHOWN) if f.endswith('/s1.jsonl')],
                         ['laptop-all/s1.jsonl'])

    def test_session_that_went_on_on_both(self) -> None:
        self.log.write_text('1\nhub\n')
        self.other('claude/projects/all/s1.jsonl', '1\nlaptop\n')
        self.gather()
        self.assertEqual([f for f in self.files(self.home / SHOWN) if f.endswith('/s1.jsonl')],
                         ['hub-all/s1.jsonl', 'laptop-all/s1.jsonl'])

    def test_codex_session_is_shown_once(self) -> None:
        self.write(self.home / '.codex/sessions/2026/r.jsonl', 'old', 100)
        self.other('codex/sessions/2026/r.jsonl', 'older', 50)
        self.other('codex/archived_sessions/r.jsonl.zst', 'new', 200)
        self.other('codex/sessions/2026/q.jsonl', 'q', 100)
        self.gather()
        self.assertEqual(self.files(self.home / CODEX),
                         ['archived_sessions/laptop/r.jsonl.zst', 'sessions/laptop/2026/q.jsonl'])

    def test_send(self) -> None:
        other = self.home / 'other'
        merge.keep(self.home, 'laptop')
        # Claude Code removes it before it could be sent.
        self.log.unlink()
        self.assertEqual(merge.send(self.home, 'laptop', f'{other}/'), 0)
        self.assertEqual((other / LOGS / 'laptop/claude/projects/all/s1.jsonl').read_text(), '1\n')
        # Only the laptop lets go of it.
        self.assertFalse((self.home / LOGS / 'laptop/claude/projects/all/s1.jsonl').exists())
        self.assertEqual(merge.send(self.home, 'laptop', f'{other}/'), 0)
        self.assertEqual(len(self.files(other / LOGS)), 3)

    def test_failed_send_keeps_all(self) -> None:
        merge.keep(self.home, 'laptop')
        self.log.unlink()
        with contextlib.redirect_stderr(io.StringIO()), unittest.mock.patch.object(merge, 'SSH', 'false'):
            self.assertNotEqual(merge.send(self.home, 'laptop', 'nowhere:'), 0)
        self.assertTrue((self.home / LOGS / 'laptop/claude/projects/all/s1.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
