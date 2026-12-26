#!/usr/bin/env python3
"""Tests for .claude/skills/patrol/fix_ws.py, with a local bare repository as origin and gh faked."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / '.claude' / 'skills' / 'patrol' / 'fix_ws.py'
spec = importlib.util.spec_from_file_location('fix_ws', SCRIPT)
fix_ws = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fix_ws)

GIT_ENV = {
    **os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null',
    'GIT_CONFIG_SYSTEM': '/dev/null',
    'GIT_AUTHOR_NAME': 't',
    'GIT_AUTHOR_EMAIL': 't@t',
    'GIT_COMMITTER_NAME': 't',
    'GIT_COMMITTER_EMAIL': 't@t'
}


class FixWs(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.auto = self.home / 'work' / 'auto'
        self.bare = self.home / 'origin.git'
        self.ws = self.auto / 'pochi-7'
        self.clone = self.ws / 'src' / 'pochi'
        self.body = self.home / 'body.md'
        self.body.write_text('body\n')
        seed = self.home / 'seed'
        self.git('init', '-q', '-b', 'main', str(seed), cwd=self.home)
        self.git('commit', '-q', '--allow-empty', '-m', 'x', cwd=seed)
        self.git('clone', '-q', '--bare', str(seed), str(self.bare), cwd=self.home)
        self.clone.parent.mkdir(parents=True)
        self.git('clone', '-q', str(self.bare), str(self.clone), cwd=self.home)
        self.prs, self.issue, self.created, self.readme = [], 'open', [], ''
        real = fix_ws.run

        def run(*cmd: str, **k: object) -> str:
            if cmd[0] == 'git':
                return real(*cmd, **k)
            if cmd[0] == sys.executable:
                return self.readme or real(*cmd, **k)
            if cmd[:3] == ('gh', 'pr', 'list'):
                return json.dumps([p for p in self.prs if p['head'] == cmd[cmd.index('--head') + 1]])
            if cmd[:3] == ('gh', 'pr', 'create'):
                self.created.append(cmd)
                return 'https://github.com/sbgisen/pochi/pull/9'
            if cmd[:3] == ('gh', 'repo', 'view'):
                return json.dumps({'defaultBranchRef': {'name': 'main'}})
            self.assertEqual(cmd, ('gh', 'api', 'repos/sbgisen/pochi/issues/7'))
            return json.dumps({'state': self.issue})

        for name, value in (('AUTO', self.auto), ('run', run), ('origin_of', lambda clone: 'sbgisen/pochi')):
            patcher = mock.patch.object(fix_ws, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': '', 'HOME': str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(['git', *args],
                              cwd=cwd or self.clone,
                              check=True,
                              capture_output=True,
                              text=True,
                              env=GIT_ENV).stdout.strip()

    def commit(self, branch: str | None = 'bugfix/7-x') -> None:
        if branch:
            self.git('switch', '-q', '-c', branch)
        self.git('commit', '-q', '--allow-empty', '-m', 'fix')

    def open_draft(self, cwd: Path | None = None) -> str:
        return fix_ws.open_draft(cwd or self.clone, 'Fix local costmap', self.body)

    def refused(self, text: str, cwd: Path | None = None) -> None:
        with self.assertRaises(fix_ws.RefusedError) as raised:
            self.open_draft(cwd)
        self.assertIn(text, str(raised.exception))
        self.assertEqual(self.created, [])

    def on_origin(self, branch: str) -> str:
        return self.git('for-each-ref', '--format=%(objectname)', f'refs/heads/{branch}', cwd=self.bare)

    def pr(self, state: str, branch: str = 'bugfix/7-x', fork: bool = False) -> dict:
        return {'number': 9, 'url': 'u9', 'state': state, 'isCrossRepository': fork, 'head': branch}

    def test_pushes_and_opens_a_draft(self) -> None:
        self.commit()
        self.assertEqual(self.open_draft(), 'https://github.com/sbgisen/pochi/pull/9')
        self.assertEqual(self.on_origin('bugfix/7-x'), self.git('rev-parse', 'HEAD'))
        self.assertIn('--draft', self.created[0])
        self.assertEqual(self.created[0][self.created[0].index('--base') + 1], 'main')
        # The next push goes to the same pull request.
        self.prs = [self.pr('MERGED', fork=True), self.pr('OPEN')]
        self.commit(None)
        self.assertEqual(self.open_draft(), 'u9')
        self.assertEqual(self.on_origin('bugfix/7-x'), self.git('rev-parse', 'HEAD'))
        self.assertEqual(len(self.created), 1)

    def test_refusals(self) -> None:
        self.refused('not <prefix>/7-<name>')
        self.git('switch', '-q', '-c', 'bugfix/8-other')
        self.refused('not <prefix>/7-<name>')
        self.git('switch', '-q', '-c', 'bugfix/7-x')
        self.refused('no commits')
        self.commit(None)
        (self.clone / 'wip').touch()
        self.refused('uncommitted')
        (self.clone / 'wip').unlink()
        self.git('config', 'remote.origin.push', 'refs/heads/bugfix/7-x:refs/heads/main')
        self.refused('redirect')
        self.git('config', '--unset', 'remote.origin.push')
        self.prs = [self.pr('CLOSED')]
        self.refused('closed')
        self.prs = []
        with mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': 'locked'}):
            self.refused('patrol session')
        self.body.write_text(' \n')
        self.refused('empty')
        self.assertEqual(self.on_origin('bugfix/7-x'), '')

    def test_only_the_clone_of_a_workspace(self) -> None:
        user = self.home / 'pochi' / 'src' / 'pochi'
        user.parent.mkdir(parents=True)
        self.git('clone', '-q', str(self.bare), str(user), cwd=self.home)
        self.refused('not under', user)
        (self.auto / 'pochi-8').mkdir()
        (self.auto / 'pochi-8' / 'src').symlink_to(user.parent)
        self.refused('not under', self.auto / 'pochi-8' / 'src' / 'pochi')
        with mock.patch.object(fix_ws, 'origin_of', lambda clone: 'sbgisen/albion'):
            self.refused('is a clone of')

    def test_branch_of_someone_else_is_left_alone(self) -> None:
        self.git('push', '-q', 'origin', 'main:refs/heads/bugfix/7-x')
        before = self.on_origin('bugfix/7-x')
        self.commit()
        self.refused('use another name')
        self.assertEqual(self.on_origin('bugfix/7-x'), before)

    def test_readme_that_does_not_match(self) -> None:
        self.commit()
        self.readme = 'NG README.md: x → y'
        self.refused('x → y')
        self.assertEqual(self.on_origin('bugfix/7-x'), '')
        self.readme = ''
        self.open_draft()
        self.assertEqual(self.on_origin('bugfix/7-x'), self.git('rev-parse', 'HEAD'))

    def test_readme_check_gets_the_diff_of_the_branch(self) -> None:
        self.git('switch', '-q', '-c', 'bugfix/7-x')
        for name in ('README.md', 'a.py'):
            (self.clone / name).write_text(f'text of {name}\n')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'fix')
        fake = self.home / 'bin' / 'claude'
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\ncat > "$HOME/prompt"\necho "判定:"\necho "NG README.md: x → y"\n')
        fake.chmod(0o755)
        with mock.patch.dict('os.environ', {'PATH': f'{fake.parent}:{os.environ["PATH"]}'}):
            self.refused('x → y')
            self.open_draft()
        self.assertIn('+text of a.py', (self.home / 'prompt').read_text())
        self.assertEqual(self.on_origin('bugfix/7-x'), self.git('rev-parse', 'HEAD'))

    def test_failed_push_opens_nothing(self) -> None:
        self.commit()
        hook = self.bare / 'hooks' / 'pre-receive'
        hook.parent.mkdir(exist_ok=True)
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        # The user's global core.hooksPath would win otherwise.
        self.git('config', 'core.hooksPath', str(hook.parent), cwd=self.bare)
        with self.assertRaises(subprocess.CalledProcessError):
            self.open_draft()
        self.assertEqual(self.created, [])

    def clean(self) -> str:
        return fix_ws.clean(False)[0]

    def test_clean_removes_only_what_is_done(self) -> None:
        self.assertIn('the issue is open', self.clean())
        self.commit()
        self.assertIn('not pushed', self.clean())
        self.open_draft()
        self.prs = [self.pr('OPEN')]
        self.issue = 'closed'
        self.assertIn('pull request is open', self.clean())
        self.prs = [self.pr('MERGED')]
        self.issue = 'open'
        (self.clone / 'wip').touch()
        self.assertIn('uncommitted', self.clean())
        (self.clone / 'wip').unlink()
        (self.ws / 'notes.md').touch()
        self.assertIn('notes.md', self.clean())
        (self.ws / 'notes.md').unlink()
        self.git('checkout', '-q', '--detach')
        self.assertIn('detached', self.clean())
        self.git('switch', '-q', 'main')
        proc = subprocess.Popen(['sleep', '30'], cwd=self.clone)
        try:
            self.assertIn('a process', self.clean())
        finally:
            proc.kill()
            proc.wait()
        self.assertIn('would remove', fix_ws.clean(True)[0])
        self.assertTrue(self.ws.exists())
        self.assertIn('removed', self.clean())
        self.assertFalse(self.ws.exists())

    def test_clean_of_a_question_waits_for_the_issue_to_close(self) -> None:
        self.issue = 'closed'
        self.assertIn('removed', self.clean())

    def test_clean_keeps_what_it_cannot_check(self) -> None:
        user = self.home / 'user'
        user.mkdir()
        (self.auto / 'pochi-7').rename(self.home / 'moved')
        (self.auto / 'pochi-7').symlink_to(self.home / 'moved')
        self.assertIn('could not check', self.clean())
        self.assertTrue((self.home / 'moved' / 'src' / 'pochi').is_dir())


class Origin(unittest.TestCase):

    def test_origin_of(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            subprocess.run(['git', 'init', '-q', tmp], check=True)

            def git(*args: str) -> None:
                subprocess.run(['git', '-C', tmp, *args], check=True)

            git('remote', 'add', 'origin', 'https://github.com/sbgisen/pochi.git')
            self.assertEqual(fix_ws.origin_of(d), 'sbgisen/pochi')
            git('remote', 'set-url', '--push', 'origin', 'git@github.com:sbgisen/albion.git')
            with self.assertRaises(fix_ws.RefusedError):
                fix_ws.origin_of(d)
            git('config', '--unset', 'remote.origin.pushurl')
            for url in ('git@gitlab.com:sbgisen/pochi.git', 'git@github.com:stranger/pochi.git', '/x/pochi'):
                git('remote', 'set-url', 'origin', url)
                with self.assertRaises(fix_ws.RefusedError):
                    fix_ws.origin_of(d)


if __name__ == '__main__':
    unittest.main()
