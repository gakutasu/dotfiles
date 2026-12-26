import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HOOKS = pathlib.Path(__file__).resolve().parent.parent / '.claude' / 'hooks'
sys.path.insert(0, str(HOOKS))
import readme_check  # noqa: E402

FAKE = """#!/bin/sh
cat >> "$HOME/prompt"
echo "$CLAUDE_CODE_DISABLE_AUTO_MEMORY $*" > "$HOME/args"
echo x >> "$HOME/calls"
[ -f "$HOME/fail" ] && exit 1
cat "$HOME/answer"
"""


class ReadmeCheckTest(unittest.TestCase):

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = pathlib.Path(temp.name)
        (self.home / 'bin').mkdir()
        fake = self.home / 'bin' / 'claude'
        fake.write_text(FAKE)
        fake.chmod(0o755)
        self.env = {
            **os.environ, 'HOME': str(self.home),
            'PATH': f'{self.home}/bin:{os.environ["PATH"]}',
            'GIT_CONFIG_GLOBAL': '/dev/null',
            'GIT_CONFIG_SYSTEM': '/dev/null'
        }
        for name in ('AUTHOR', 'COMMITTER'):
            self.env.update({f'GIT_{name}_NAME': 'a', f'GIT_{name}_EMAIL': 'a@example.com'})
        self.repo = self.home / 'repo'
        self.git(self.home, 'init', '-q', '--bare', '-b', 'main', 'remote.git')
        self.git(self.home, 'clone', '-q', 'remote.git', 'repo')
        self.git(self.repo, 'checkout', '-q', '-B', 'main')
        self.commit('README.md', 'root')
        self.git(self.repo, 'push', '-q', '-u', 'origin', 'main')
        self.answer('OK')

    def git(self, cwd: pathlib.Path, *args: str) -> None:
        subprocess.run(['git', *args], cwd=cwd, env=self.env, check=True, capture_output=True)

    def prompt(self) -> str:
        path = self.home / 'prompt'
        text = path.read_text() if path.exists() else ''
        path.unlink(missing_ok=True)
        return text

    def commit(self, name: str, text: str) -> None:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.git(self.repo, 'add', '.')
        self.git(self.repo, 'commit', '-qm', 'x')

    def answer(self, text: str) -> None:
        (self.home / 'answer').write_text(f'変化:\n- x\n**照合:**\n- NG ではない\n**判定:**\n{text}\n')

    def calls(self) -> int:
        path = self.home / 'calls'
        return len(path.read_text().split()) if path.exists() else 0

    def hook(self, command: str) -> str:
        done = subprocess.run([sys.executable, str(HOOKS / 'readme_check.py')],
                              env=self.env,
                              check=True,
                              input=json.dumps({
                                  'tool_input': {
                                      'command': command
                                  },
                                  'cwd': str(self.repo)
                              }),
                              capture_output=True,
                              text=True)
        return json.loads(done.stdout)['hookSpecificOutput']['permissionDecisionReason'] if done.stdout else ''

    def test_match_passes(self) -> None:
        self.commit('pkg/a.py', 'new')
        self.commit('pkg/README.md', 'package')
        self.assertEqual(self.hook('git push'), '')
        prompt = (self.home / 'prompt').read_text()
        self.assertIn('===== README.md', prompt)
        self.assertIn('===== pkg/README.md', prompt)
        self.assertIn('+new', prompt)

    def test_mismatch_denies_once(self) -> None:
        self.commit('a.py', 'new')
        self.answer('NG README.md: x → y')
        self.assertIn('README.md: x → y', self.hook('git push origin main 2>&1 | tail -3'))
        self.assertEqual(self.hook('git push origin main'), '')
        self.commit('b.py', 'more')
        self.assertIn('x → y', self.hook('git push origin main'))

    def test_failure_denies_once(self) -> None:
        self.commit('a.py', 'new')
        (self.home / 'fail').touch()
        self.assertIn('確認に失敗', self.hook('git push'))
        self.assertEqual(self.hook('git push'), '')

    def test_strange_answer_is_a_failure(self) -> None:
        self.commit('a.py', 'new')
        self.answer('わからない')
        self.assertIn('確認に失敗', self.hook('git push'))

    def test_new_branch_compares_with_the_default_branch(self) -> None:
        self.git(self.repo, 'checkout', '-qb', 'feature/x')
        self.commit('a.py', 'branch work')
        self.assertEqual(self.hook('git push -u origin feature/x'), '')
        self.assertIn('+branch work', (self.home / 'prompt').read_text())

    def test_commit_and_push_in_one_command(self) -> None:
        self.commit('a.py', 'new')
        self.assertIn('別々のコマンド', self.hook('git commit -qm y && git push'))

    def test_finds_the_repository(self) -> None:
        self.commit('a.py', 'new')
        self.answer('NG README.md: x → y')
        self.assertIn('x → y', self.hook(f'cd / && git -C {self.repo} push origin HEAD:main'))

    def test_nothing_to_check(self) -> None:
        self.assertEqual(self.hook('git push'), '')
        self.commit('a.py', 'new')
        for command in ('git push origin --delete old', 'git push origin :old', 'git push --tags', 'git stash push',
                        'echo git push', 'git commit -m "push"', "ssh host 'git push'",
                        'git checkout main && git push origin --delete old'):
            self.assertEqual(self.hook(command), '', command)
        self.assertEqual(self.calls(), 0)

    def test_model_has_no_tools_hooks_or_memory(self) -> None:
        self.commit('a.py', 'new')
        self.hook('git push')
        args = (self.home / 'args').read_text()
        self.assertTrue(args.startswith('1 -p --model haiku'))
        self.assertIn('--tools  --system-prompt', args)
        self.assertIn('"disableAllHooks": true', args)

    def test_every_branch_of_the_push(self) -> None:
        for name in ('b1', 'b2'):
            self.git(self.repo, 'checkout', '-qb', name, 'main')
            self.commit(name, f'work of {name}')
        self.assertEqual(self.hook('git push origin main b1 b2 --tags'), '')
        prompt = self.prompt()
        self.assertIn('+work of b1', prompt)
        self.assertIn('+work of b2', prompt)

    def test_shell_in_a_shell(self) -> None:
        self.commit('a.py', 'new')
        self.hook(f"bash -lc 'cd {self.repo} && git push'")
        self.assertIn('+new', self.prompt())

    def test_unknown_directory(self) -> None:
        self.commit('a.py', 'new')
        for command in ('cd "$(git rev-parse --show-toplevel)" && git push', 'cd $R && git push',
                        f'git --git-dir={self.repo}/.git push'):
            self.assertIn('どのリポジトリ', self.hook(command), command)

    def test_first_push(self) -> None:
        self.git(self.home, 'init', '-q', '--bare', 'empty.git')
        self.git(self.repo, 'remote', 'set-url', 'origin', '../empty.git')
        self.git(self.repo, 'update-ref', '-d', 'refs/remotes/origin/main')
        self.assertEqual(self.hook('git push -u origin main'), '')
        self.assertIn('+root', self.prompt())

    def test_force_push_that_takes_a_commit_back(self) -> None:
        self.commit('a.py', 'gone')
        self.git(self.repo, 'push', '-q')
        self.assertEqual(self.hook('git push --force-with-lease origin HEAD~:main'), '')
        self.assertIn('-gone', self.prompt())

    def test_merged_default_branch_is_left_out(self) -> None:
        self.git(self.repo, 'checkout', '-qb', 'f')
        self.commit('a.py', 'mine')
        self.git(self.repo, 'push', '-q', '-u', 'origin', 'f')
        self.git(self.repo, 'checkout', '-q', 'main')
        self.commit('b.py', 'theirs')
        self.git(self.repo, 'push', '-q', 'origin', 'main')
        self.git(self.repo, 'checkout', '-q', 'f')
        self.git(self.repo, 'merge', '-q', '--no-edit', 'main')
        self.commit('c.py', 'later')
        self.assertEqual(self.hook('git push'), '')
        prompt = self.prompt()
        self.assertIn('+later', prompt)
        self.assertNotIn('+theirs', prompt)

    def test_readme_of_the_old_folder(self) -> None:
        self.commit('a/README.md', 'folder a')
        self.commit('a/x.py', 'same text')
        self.git(self.repo, 'push', '-q')
        (self.repo / 'b').mkdir()
        self.git(self.repo, 'mv', 'a/x.py', 'b/x.py')
        self.git(self.repo, 'commit', '-qm', 'x')
        self.hook('git push')
        self.assertIn('===== a/README.md', self.prompt())

    def test_long_diff_denies_once(self) -> None:
        self.commit('a.py', 'x' * readme_check.MAX_CHARS)
        self.assertIn('までしか見ていない', self.hook('git push'))
        self.assertEqual(self.hook('git push'), '')

    def test_same_content_in_another_commit(self) -> None:
        self.commit('a.py', 'new')
        self.answer('NG README.md: x → y')
        self.assertTrue(self.hook('git push'))
        self.git(self.repo, 'commit', '-q', '--amend', '-m', 'y')
        self.assertEqual(self.hook('git push'), '')

    def test_change_of_head_elsewhere(self) -> None:
        self.commit('a.py', 'new')
        self.git(self.home, 'clone', '-q', 'remote.git', 'other')
        for command in ('git checkout -- a.py && git push', 'git commit --dry-run; git push',
                        f'git -C {self.home}/other commit -m x; git push'):
            self.assertEqual(self.hook(command), '', command)
        self.assertIn('別々のコマンド', self.hook('git commit -m x -- a.py && git push'))

    def test_state_that_cannot_be_written(self) -> None:
        self.commit('a.py', 'new')
        self.answer('NG README.md: x → y')
        (self.home / '.claude').write_text('')
        self.assertEqual(self.hook('git push'), '')

    def test_private_repository(self) -> None:
        self.commit('a.py', 'new')
        self.repo = self.repo.rename(self.home / '.secrets')
        self.assertEqual(self.hook('git push'), '')
        self.assertEqual(self.calls(), 0)

    def test_by_hand(self) -> None:
        self.commit('a.py', 'new')
        self.answer('NG README.md: x → y')
        done = subprocess.run([sys.executable, str(HOOKS / 'readme_check.py'),
                               str(self.repo)],
                              env=self.env,
                              check=True,
                              capture_output=True,
                              text=True)
        self.assertIn('x → y', done.stdout)
        self.assertEqual(self.hook('git push'), '')

    def test_no_readme(self) -> None:
        self.git(self.repo, 'rm', '-q', 'README.md')
        self.commit('a.py', 'new')
        self.assertEqual(self.hook('git push'), '')
        self.assertEqual(self.calls(), 0)

    def test_verdict(self) -> None:
        cases = [
            ('判定: OK', []),
            ('変化:\n- a\n## 判定\nOK', []),
            ('3. 判定:\n- **NG a: b → 判定が変わる**', ['NG a: b → 判定が変わる']),
            ('変化:\n- NG a', None),
            ('判定:\n 分からない', None),
            ('照合: x\n判定:\n- a「b」→ c', ['a「b」→ c']),
            ('判定: NG なし', []),
            ('判定\nOKです', []),
            ('判定:\n1) NG a\n判定: OK', ['NG a']),
        ]
        for answer, expected in cases:
            self.assertEqual(readme_check.verdict(answer), expected, answer)

    def test_words_of_a_push(self) -> None:
        found = readme_check.pushes('git -c a=b push -q origin x:y', '/r', '/h')
        self.assertEqual(found, [('/r', ['-q', 'origin', 'x:y'], [])])


if __name__ == '__main__':
    unittest.main()
