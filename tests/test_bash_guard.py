import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    'bash_guard',
    Path(__file__).resolve().parents[1] / '.claude' / 'hooks' / 'bash_guard.py')
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)
REMOTE_BRANCH = guard.remote_branch

HOME = '/home/u'
MOUNTS = [('/', 'ext4'), ('/home/u/albion_robot', 'fuse.sshfs'), ('/mnt/share', 'nfs4')]
LOCAL = '/home/u/albion/src/pkg'
ROBOT = '/home/u/albion_robot/ros'


def decide(command: str, cwd: str = LOCAL, mounts: list[tuple[str, str]] = MOUNTS, night: bool = False) -> str | None:
    return 'deny' if guard.decide(command, cwd, HOME, mounts, night) else None


def at_night(command: str, cwd: str = LOCAL) -> str | None:
    return decide(command, cwd, night=True)


class Unlocked(unittest.TestCase):
    """Runs as a day session even when the test runner is the patrol session."""

    def setUp(self) -> None:
        patcher = mock.patch.dict('os.environ')
        patcher.start()
        self.addCleanup(patcher.stop)
        guard.os.environ.pop('BASH_GUARD_NIGHT', None)


class Case(unittest.TestCase):

    def denied(self, commands: tuple[str, ...], cwd: str = LOCAL, night: bool = False) -> None:
        for command in commands:
            self.assertEqual(decide(command, cwd, night=night), 'deny', command)

    def passes(self, commands: tuple[str, ...], cwd: str = LOCAL, night: bool = False) -> None:
        for command in commands:
            self.assertIsNone(decide(command, cwd, night=night), command)


class BuildTest(Case):

    def test_local_build_passes(self) -> None:
        self.passes((
            'source ~/dotfiles/ros2_alias.sh && cd ~/albion && cb albion_bringup',
            'colcon build --packages-select x',
            'make -j8',
            'colcon test --packages-select x',
            'cmake --build build',
        ))

    def test_build_on_sshfs_is_denied(self) -> None:
        self.denied(('cb albion_bringup', 'colcon build', 'make', 'cbt', 'catkin build', 'ninja', 'cmake --build .'),
                    ROBOT)

    def test_cd_is_followed(self) -> None:
        self.denied((
            'cd ~/albion_robot/ros && colcon build',
            'cd $HOME/albion_robot/ros; source x; cb pkg',
            'cd /mnt/share/ws\ncolcon build',
        ))
        self.passes((
            'cd ~/albion && cb pkg',
            'cd ~/albion_robot/ros && git status; cd; cd albion && cb pkg',
            'cd ~/albion_robot/ros && ls; cd - && make',
        ))
        self.passes(('cd ~/albion && cb pkg',), ROBOT)

    def test_pushd_popd_and_subshells(self) -> None:
        self.passes(('pushd ~/albion_robot/ros; git log -1; popd; cb pkg', '(cd ~/albion_robot/ros && ls); make'))
        self.denied(('(cd ~/albion && ls); colcon build', 'pushd ~/albion; popd; make'), ROBOT)

    def test_unmounted_robot_mount_point_is_denied(self) -> None:
        self.assertEqual(decide('colcon build', '/home/u/pochi_robot/go2_ws', [('/', 'ext4')]), 'deny')

    def test_directory_options_are_checked(self) -> None:
        self.denied((
            'make -C ~/albion_robot/ros/build/x',
            'colcon --log-base /tmp/l build --base-paths /home/u/albion_robot/ros/src',
            'cmake --build /mnt/share/b',
        ))

    def test_build_over_ssh_is_denied(self) -> None:
        self.denied((
            "ssh albion 'cd ~/ros && colcon build'",
            'ssh -p 2222 -o BatchMode=yes albion "source ~/ros2_alias.sh; cb pkg"',
            "ssh albion bash -lc 'cd ros && make'",
            'ssh gakutasu-sb colcon build',
            "ssh pochi 'docker exec jazzy bash -c \"cd /ws && colcon build\"'",
            'ssh pochi docker exec -it -w /ws jazzy colcon build',
            "ssh albion bash -s <<'EOF'\ncd ~/ros && colcon build\nEOF",
            'ssh albion <<EOF\ncolcon build\nEOF',
            "cat <<'EOF' | ssh albion bash\ncolcon build\nEOF",
        ))

    def test_shell_syntax_around_a_build(self) -> None:
        self.denied(
            (
                'x=$(pwd); colcon build',
                'if [ -d build ]; then colcon build; fi',
                'for p in a b; do colcon build --packages-select $p; done',
                '{ colcon build; }',
                '! colcon build',
                '(cd src && ls); colcon build',
                'FOO=1 nice -n 5 colcon build',
                'timeout 600 make',
                "# it's on the robot\ncolcon build",
            ),
            ROBOT,
        )
        self.denied(
            ("bash -c 'cd ~/albion_robot/ros && colcon build'", "# it's there\ncd ~/albion_robot/ros && colcon build"))

    def test_commands_that_only_mention_a_build_pass(self) -> None:
        self.passes(
            (
                "git commit -m 'make it work'",
                "grep -rn 'colcon build' .",
                'echo make',
                'colcon list',
                "cat <<'EOF' > notes.txt\nmake all\ncolcon build\nEOF",
                'ls # make sure; make it',
                "# don't run make here\nls",
                'command -v make',
                'make --version',
                'colcon build --help',
                'colcon test-result --test-result-base build',
            ),
            ROBOT,
        )
        self.passes((
            "ssh albion 'ros2 topic list'",
            "ssh albion 'cat Makefile | grep make'",
            "ssh albion 'which make; make --version'",
            "ssh albion 'colcon test-result --test-result-base build'",
            "# what's running\nssh albion 'ps aux | grep make'",
            'diff <(ls a) <(ls b)',
            'ls 2>&1 | tail',
        ))


class GitTest(Case):
    PUSHES = (
        'git push',
        'git push -u origin feature/x',
        'git -C ~/dotfiles push',
        'cd repo && git add a && git commit -m x && git push',
        "git -c core.sshCommand='ssh -i k' push origin main",
        "ssh gakutasu-sb 'cd dotfiles && git push'",
        'BR=$(git branch --show-current); git push origin "$BR"',
        'if git diff --quiet; then git push; fi',
        'for r in a b; do git -C $r push; done',
        '(cd repo && git commit -m x)&& git push',
        'git commit -m x && { git push || true; }',
        "cat > /tmp/m.txt <<'EOF' && git push\nmsg\nEOF",
        "git commit -F - <<'EOF' && git push origin x\nmsg\nEOF",
        "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\" && git push",
    )

    def test_push_is_denied_only_at_night(self) -> None:
        self.passes(self.PUSHES)
        self.denied(self.PUSHES, night=True)

    def test_other_git_passes_at_night(self) -> None:
        self.passes(
            (
                'git status',
                'git log --oneline -5',
                "git commit -m 'push later'",
                'git stash push',
                'git pull',
                "# don't git push yet\ngit status",
            ),
            night=True,
        )

    def test_worktree_add_is_denied(self) -> None:
        self.denied(('git worktree add ../x feature', 'git -C repo worktree add ../x'))
        self.passes(('git worktree list',))


class GhTest(Case):

    def test_reads_pass_at_night(self) -> None:
        self.passes(
            (
                'gh pr list --repo a/b --state open',
                'gh pr view 12 --json title',
                'gh pr diff 12',
                'gh -R a/b issue view 3',
                'gh repo view a/b --json nameWithOwner',
                'gh api repos/a/b/pulls/1/comments',
                'gh api -X GET search/issues -f q=x',
                "gh api repos/a/b/git/trees/main?recursive=1 --jq '.tree[].path'",
                "gh api graphql -f query='query{viewer{login}}'",
                'gh search prs --review-requested=@me',
                'gh run view 1 --log-failed',
                'gh secret list',
                'gh auth status',
                'gh pr --help',
            ),
            night=True,
        )

    def test_writes_are_denied_only_at_night(self) -> None:
        writes = (
            'gh pr create --title t --body b',
            'gh pr merge 1',
            'gh pr review 1 --approve',
            'gh pr comment 1 -b x',
            'gh issue create --title t',
            'gh issue close 1',
            'gh repo delete a/b',
            'gh repo create a/b --private',
            'gh api repos/a/b/pulls -f base=main -f head=x',
            'gh api -X POST repos/a/b/issues/1/comments -f body=x',
            'gh api --method DELETE repos/a/b',
            "gh api graphql -f query='mutation{x}'",
            'gh release create v1',
            'gh workflow run ci.yml',
            'gh auth token',
            "# don't forget\ngh pr merge 1",
            "git commit -m x && gh pr create --title t --body \"$(cat <<'EOF'\nbody\nEOF\n)\"",
        )
        self.passes(writes)
        self.denied(writes, night=True)


class NightTest(Case):

    def test_ssh_and_root_are_denied_at_night(self) -> None:
        commands = (
            "ssh albion 'ros2 topic list'",
            'ssh albion-vpn ls',
            'ssh -t user@pochi',
            'ssh 192.168.1.10 ls',
            'sshpass -p x ssh albion ls',
            'scp a.py albion:~/ros/src/',
            'rsync -a src/ user@albion:ros/src/',
            'sudo apt install x',
            'pkexec sh x.sh',
            "# it's ready\nsudo apt install x",
        )
        self.passes(commands)
        self.denied(commands, night=True)
        self.passes(
            ("ssh gakutasu-sb 'ls'", 'ssh -G albion', 'ssh -T git@github.com', 'PATH=/usr/bin/sudo ls',
             'rsync -a a/ b/'),
            night=True,
        )

    def test_writing_on_the_robot_side_is_denied_at_night(self) -> None:
        writes = (
            'cd ~/albion_robot/ros && git checkout -b x && sed -i s/a/b/ src/a.py',
            'echo x > ~/albion_robot/ros/src/a.py',
            'cp a.py ~/albion_robot/ros/src/',
            'rm -rf ~/albion_robot/ros/build',
            'git -C ~/albion_robot/ros commit -am x',
            'python3 tool.py --out=/home/u/albion_robot/ros/x',
        )
        self.passes(writes)
        self.denied(writes, night=True)
        self.denied(('touch a', 'git commit -m x', 'python3 x.py'), ROBOT, night=True)

    def test_reading_the_robot_side_passes_at_night(self) -> None:
        self.passes(
            (
                'cat ~/albion_robot/ros/src/a.py',
                'grep -rn foo ~/albion_robot/ros/src | head',
                'git -C ~/albion_robot/ros log --oneline -3',
                'cd ~/albion_robot/ros && git status && git diff',
                'sed -n 1,5p ~/albion_robot/ros/a.py',
                "find ~/albion_robot/ros -name '*.py'",
                'cat ~/albion_robot/ros/a.py > /tmp/a.py',
                'cd ~/albion && touch a && git commit -m x',
            ),
            night=True,
        )

    def test_unparseable_command(self) -> None:
        self.assertIsNone(decide("git push origin 'unterminated"))
        self.assertEqual(at_night("echo 'unterminated"), 'deny')
        self.assertEqual(decide("ssh albion 'colcon build"), 'deny')

    def test_huge_command_takes_the_coarse_path(self) -> None:
        huge = "echo '" + 'x' * (guard.MAX_PARSE + 1) + "'"
        started = time.time()
        self.assertIsNone(decide(huge))
        self.assertEqual(at_night(huge), 'deny')
        self.assertLess(time.time() - started, 1)

    def test_edits_on_the_robot_side_are_denied_at_night(self) -> None:
        robot = '/home/u/albion_robot/ros/src/a.py'
        self.assertIsNone(guard.decide_edit(robot, LOCAL, HOME, MOUNTS, night=False))
        self.assertTrue(guard.decide_edit(robot, LOCAL, HOME, MOUNTS, night=True))
        self.assertTrue(guard.decide_edit('~/pochi_robot/x', LOCAL, HOME, [('/', 'ext4')], night=True))
        self.assertIsNone(guard.decide_edit('/home/u/albion/src/a.py', LOCAL, HOME, MOUNTS, night=True))


class TmuxTest(Case):

    def test_typing_into_a_pane_is_denied_only_at_night(self) -> None:
        sends = (
            "tmux -L handoff send-keys -t s1 'はい' Enter",
            'tmux send -t s1 y Enter',
            'tmux -Lhandoff send-k -t s1 y',
            'tmux -S /tmp/sock -2u send-keys -t s1 y',
            'tmux -f /dev/null -L handoff send-keys -t s1 y',
            'tmux -L handoff paste-buffer -t s1',
            'tmux pasteb -t s1',
            'tmux paste -t s1',
            'tmux loadb /tmp/x',
            'tmux load-buffer -b x /tmp/x',
            "tmux setb 'はい'",
            "tmux set-buffer 'はい'",
            'tmux -L handoff has-session -t s1 \\; send-keys -t s1 y Enter',
            "tmux -L handoff has-session -t s1 ';' send-keys -t s1 y Enter",
            'tmux has-session -t s1\\; send-keys -t s1 y',
            "tmux if-shell true 'send-keys -t s1 y Enter'",
            "tmux run-shell 'tmux -L handoff send-keys -t s1 y'",
            'tmux new-window -d "tmux send-keys -t s1 y Enter"',
            "tmux -c 'tmux send-keys -t s1 y'",
            '/usr/bin/tmux send-keys -t s1 y',
            'env TMUX= tmux send-keys -t s1 y',
            "bash -c 'tmux send-keys -t s1 y'",
            'ssh gakutasu-sb tmux -L handoff send-keys -t s1 y',
        )
        self.passes(sends)
        self.denied(sends, night=True)

    def test_other_tmux_commands_pass_at_night(self) -> None:
        self.passes(
            (
                'tmux -L handoff ls',
                "tmux -L handoff list-sessions -F '#{session_name}'",
                'tmux -L handoff has-session -t s1',
                'tmux -L handoff capture-pane -p -t s1',
                "tmux -L patrol display-message -p '#{pane_pid}'",
                'tmux set -g mouse on',
                'tmux set-option -g mouse on',
                "tmux new-session -d -s x 'python3 a.py'",
                'tmux -L handoff kill-session -t s1',
                'echo send-keys',
                'paste a b',
            ),
            night=True,
        )


class NetworkTest(Case):

    def test_writes_are_denied_only_at_night(self) -> None:
        writes = (
            'curl -X POST https://hooks.slack.com/x',
            'curl -sSXPOST https://api.example.com/x',
            'curl --request DELETE https://api.example.com/x/1',
            "curl -d 'text=hi' https://example.com",
            'curl -sd@body.json https://example.com',
            'curl --data-binary @f https://example.com',
            "curl --json '{\"a\":1}' https://example.com",
            'curl -F file=@a.png https://example.com',
            'curl --form-string a=b https://example.com',
            'curl -T a.txt https://example.com/up',
            'curl --upload-file a.txt https://example.com/up',
            'curl -K cfg https://example.com',
            "wget --post-data 'a=b' https://example.com",
            'wget --post-file=body https://example.com',
            'wget --method=PUT https://example.com',
            'wget --body-data x https://example.com',
            'wget -e post_data=a=b https://example.com',
            'http POST example.com a=b',
            'http example.com a=b',
            'https PUT example.com/x',
            'http --raw x example.com',
            'xargs -I{} curl -X POST {}',
            'ls && curl -XPATCH https://example.com',
            "curl --js '{}' https://example.com",
            'curl --upl f https://example.com',
            'curl --upload f https://example.com',
            'curl --conf cfg https://example.com',
            'wget --post-d=a https://example.com',
            'wget --meth=PUT https://example.com',
            'wget --body-f=x https://example.com',
        )
        self.passes(writes)
        self.denied(writes, night=True)

    def test_reads_pass_at_night(self) -> None:
        self.passes(
            (
                'curl -sSL https://example.com/a.json | jq .',
                'curl -fsSLo out.tgz https://example.com/a.tgz',
                'curl -X GET https://example.com',
                'curl -I https://example.com',
                "curl -H 'Accept: application/json' -A x https://example.com",
                'curl -o -d https://example.com',
                'wget -qO- https://example.com',
                'wget --method=HEAD https://example.com',
                'wget --meth=GET https://example.com',
                'curl --compressed --connect-timeout 5 https://example.com',
                'http GET example.com q==x',
                'http HEAD example.com',
                'http --help',
            ),
            night=True,
        )


class ConfigTest(Case):
    CHANGES = (
        'echo x >> ~/.claude/settings.json',
        'sed -i s/a/b/ ~/.claude/skills/patrol/pending_review.py',
        'cp /tmp/x.py ~/dotfiles/.claude/skills/patrol/watch.py',
        "cat > ~/.claude/hooks/bash_guard.py <<'EOF'\npass\nEOF",
        'sed -i s/a/b/ ~/dotfiles/.claude/hooks/bash_guard.py',
        'cd ~/dotfiles/.claude && sed -i s/a/b/ CLAUDE.md',
        'cd ~/dotfiles/.claude/hooks && rm bash_guard.py',
        'tee ~/.claude/CLAUDE.md < x',
        'cp x ~/.claude/settings.local.json',
        'cp x y ~/dotfiles/.config/systemd/user/',
        'mv ~/.claude/hooks ~/.claude/hooks.off',
        'rm -rf ~/.claude',
        'rm -rf ~/dotfiles/.claude',
        'ln -sf /tmp/x ~/.claude/settings.json',
        'chmod -x ~/.claude/hooks/bash_guard.py',
        'python3 x.py --out=/home/u/.claude/settings.json',
        'git -C ~/dotfiles checkout .claude/settings.json',
        'cd ~/dotfiles && git restore .claude/hooks/bash_guard.py',
        'echo x > ~/dotfiles/.local/bin/claude-patrol.sh',
        "echo '{}' > ~/albion/.claude/settings.local.json",
        'rm ~/.cache/claude-bash-guard/night/s',
        "bash -c 'echo x > ~/.claude/settings.json'",
        'cp /tmp/settings.json ~/.claude/',
        'cp -r /tmp/dotclaude/. ~/dotfiles/.claude/',
        'rsync -a /tmp/h/ ~/.claude/',
        'tar -xf a.tar -C ~/.claude',
        'cd ~/.claude && tar xzf a.tgz',
        'unzip -o a.zip -d ~/dotfiles/.claude',
        'cd ~/dotfiles && patch -p1 < /tmp/x.patch',
        'perl -pi -e s/a/b/ ~/.claude/settings.json',
        'cd ~/dotfiles && git stash',
        'cd ~/dotfiles && git checkout -- .',
        'git -C ~/dotfiles reset --hard HEAD~3',
        'cd ~/dotfiles && git pull',
        'cd ~/dotfiles && git apply /tmp/x.patch',
        'cp /tmp/x ~/.local/bin/claude-handoff-notify',
        'rm -rf ~/.claude/handoff',
        'echo x > ~/.config/claude-handoff/ntfy-topic',
        'sed -i s/a/b/ ~/dotfiles/userscripts/claude-handoff-open.user.js',
    )

    def test_changes_are_denied_only_at_night(self) -> None:
        self.passes(self.CHANGES)
        self.denied(self.CHANGES, night=True)

    def test_reading_and_running_config_pass_at_night(self) -> None:
        self.passes(
            (
                'cat ~/.claude/settings.json',
                'grep -n matcher ~/dotfiles/.claude/settings.json',
                'python3 ~/.claude/hooks/usage.py --line',
                'python3 -I ~/.claude/skills/codex-consult/run.py new --root /tmp/c --topic t --prompt-file p.md',
                'bash ~/.claude/hooks/migrate_history.sh --hook',
                'cp ~/.claude/settings.json /tmp/settings.json',
                'git -C ~/dotfiles diff .claude/settings.json',
                'cd ~/dotfiles && git add .claude/skills/patrol/SKILL.md && git commit -m x',
                'cd ~/dotfiles && git add . && git commit -m x',
                'echo x >> ~/dotfiles/.claude/rules/x.md',
                'sed -i s/a/b/ ~/dotfiles/.claude/skills/patrol/SKILL.md',
                'rm -rf ~/.claude/patrol/tmp',
                'rm -rf /tmp/x',
                'cd ~/dotfiles && git stash list && git log -3',
                'cd ~/albion && git stash && git pull && git checkout -b x',
                'tar -czf /tmp/c.tgz -C ~/.claude skills',
                'cp a.md ~/dotfiles/.claude/skills/pr-review/',
                'cd ~/albion && patch -p1 < /tmp/x.patch',
                "python3 -c 'print(1)' ~/albion/a.txt",
                'python3 -I ~/.claude/skills/patrol/pending_review.py create o/r 5 /tmp/r.json --replace',
            ),
            night=True,
        )

    def test_edits_of_config_are_denied_at_night(self) -> None:
        for path in (
                '~/.claude/settings.json',
                '/home/u/.claude/hooks/bash_guard.py',
                '/home/u/dotfiles/.claude/CLAUDE.md',
                '/home/u/dotfiles/.config/systemd/user/claude-patrol.service',
                '/home/u/work/repo/.claude/settings.json',
                '/home/u/dotfiles/.claude/skills/patrol/pending_review.py',
                '~/.claude/skills/patrol/watch.py',
                '~/.claude/patrol/pending.json',
                '~/.local/bin/claude-handoff-notify',
                '~/.local/bin/claude-handoff-open',
                '~/dotfiles/.local/bin/claude-handoff-notify',
                '~/dotfiles/.local/bin/claude-handoff-open',
                '~/dotfiles/userscripts/claude-handoff-open.user.js',
                '~/.config/claude-handoff/ntfy-topic',
                '~/.claude/handoff/sessions/x.json',
        ):
            self.assertIsNone(guard.decide_edit(path, LOCAL, HOME, MOUNTS, night=False), path)
            self.assertTrue(guard.decide_edit(path, LOCAL, HOME, MOUNTS, night=True), path)
        for path in ('~/dotfiles/.claude/skills/patrol/SKILL.md', '~/dotfiles/.claude/rules/x.md',
                     '~/.claude/patrol/state.json'):
            self.assertIsNone(guard.decide_edit(path, LOCAL, HOME, MOUNTS, night=True), path)

    def test_symlinks_are_resolved(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            home = str(Path(d).resolve())
            real = Path(home, 'dotfiles', '.claude')
            (real / 'hooks').mkdir(parents=True)
            (real / 'skills').mkdir()
            (real / 'settings.json').write_text('{}')
            Path(home, '.claude').mkdir()
            Path(home, '.claude', 'hooks').symlink_to(real / 'hooks')
            Path(home, '.claude', 'skills').symlink_to(real / 'skills')
            Path(home, 'link.json').symlink_to(real / 'settings.json')
            Path(home, 'hooks-alias').symlink_to(real / 'hooks')
            mounts = [('/', 'ext4')]
            for path in ('~/.claude/hooks/bash_guard.py', '~/link.json', '~/hooks-alias/x.py'):
                self.assertTrue(guard.decide_edit(path, home, home, mounts, night=True), path)
                self.assertTrue(guard.decide('echo x > %s' % path, home, home, mounts, night=True), path)
            self.assertIsNone(guard.decide_edit('~/.claude/skills/a/SKILL.md', home, home, mounts, night=True))
            self.assertIsNone(guard.decide('echo x > ~/.claude/skills/a.md', home, home, mounts, night=True))


class McpTest(unittest.TestCase):

    def test_only_reads_the_task_board_and_solidcraft_pass_at_night(self) -> None:
        for tool in (
                'mcp__claude-artifacts__db_write',
                'mcp__claude-artifacts__publish_version',
                'mcp__claude_ai_Gmail__get_thread',
                'mcp__claude_ai_Gmail__search_threads',
                'mcp__claude_ai_Claude_Docs__read',
                'mcp__claude_ai_Claude_Docs__query',
                'mcp__claude-code-remote__list_events',
                'mcp__claude-vscode__getDiagnostics',
                'mcp__solidcraft__find_commands',
                'mcp__solidcraft__call_command',
                'mcp__solidcraft__run_script',
                'mcp__x__describe_type',
                'mcp__x__fetch',
                'mcp__claude_ai_Slack__slack_read_thread',
                'mcp__claude_ai_Slack__slack_search_public_and_private',
                'mcp__claude_ai_Google_Drive__read_file_content',
                'mcp__claude_ai_Google_Drive__search_files',
        ):
            self.assertIsNone(guard.night_mcp(tool), tool)
        for tool in (
                'mcp__claude_ai_Slack__slack_send_message',
                'mcp__claude_ai_Slack__slack_send_message_draft',
                'mcp__claude_ai_Slack__slack_schedule_message',
                'mcp__claude_ai_Slack__slack_add_reaction',
                'mcp__claude_ai_Gmail__send_message',
                'mcp__claude_ai_Gmail__create_draft',
                'mcp__claude_ai_Google_Drive__share_file',
                'mcp__claude_ai_Google_Calendar__create_event',
                'mcp__x__update',
        ):
            self.assertTrue(guard.night_mcp(tool), tool)


class FlagTest(Unlocked):

    def test_control_switches_one_session(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(guard.night_mode('s1', d))
            self.assertIn('away mode: on', guard.control('night-on', {'session_id': 's1'}, d))
            self.assertTrue(guard.night_mode('s1', d))
            self.assertFalse(guard.night_mode('s2', d))
            self.assertIn('away mode: on', guard.control('status', {'session_id': 's1', 'permission_mode': 'auto'}, d))
            self.assertIn('permission mode: auto',
                          guard.control('status', {
                              'session_id': 's1',
                              'permission_mode': 'auto'
                          }, d))
            self.assertIn('away mode: off', guard.control('night-off', {'session_id': 's1'}, d))
            self.assertFalse(guard.night_mode('s1', d))

    def test_subagent_cannot_switch_off(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            guard.control('night-on', {'session_id': 's1'}, d)
            answer = guard.control('night-off', {'session_id': 's1', 'agent_id': 'a'}, d)
            self.assertIn('away mode: on', answer)
            self.assertIn('サブエージェント', answer)

    def test_locked_session_stays_in_night_mode(self) -> None:
        env = {'BASH_GUARD_NIGHT': 'locked'}
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(guard.night_mode('s1', d, env=env))
            self.assertFalse(guard.night_mode('s1', d, env={'BASH_GUARD_NIGHT': '1'}))
            answer = guard.control('night-off', {'session_id': 's1'}, d, env=env)
            self.assertIn('固定', answer)
            self.assertIn('away mode: on (locked)', answer)
            guard.control('night-on', {'session_id': 's1'}, d, env=env)
            self.assertIn('away mode: on (locked)', guard.control('night-off', {'session_id': 's1'}, d, env=env))
            self.assertTrue(guard.night_mode('s1', d, env=env))
            self.assertTrue(guard.night_mode('s1', d, env={}))
            self.assertIn('away mode: on (locked)', guard.control('status', {'session_id': 's1'}, d, env=env))

    def test_until_user_environment_is_on_until_the_user_acts(self) -> None:
        env = {'BASH_GUARD_NIGHT': 'until-user'}
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as u:
            self.assertTrue(guard.night_mode('s1', d, env=env, until_dir=u))
            self.assertIn('away mode: on (until user)',
                          guard.control('status', {'session_id': 's1'}, d, env=env, until_dir=u))
            answer = guard.control('away-off', {'session_id': 's1', 'agent_id': 'a'}, d, env=env, until_dir=u)
            self.assertIn('サブエージェント', answer)
            answer = guard.control('away-off', {'session_id': 's1'}, d, env=env, until_dir=u)
            self.assertIn('返事を待っている', answer)
            self.assertIn('away mode: on (until user)', answer)
            guard.release(os.path.join(u, 's1'))
            self.assertFalse(guard.night_mode('s1', d, env=env, until_dir=u))
            self.assertTrue(guard.night_mode('s2', d, env=env, until_dir=u))
            open(os.path.join(d, 's3.released'), 'w').close()
            self.assertFalse(guard.night_mode('s3', d, env=env, until_dir=u))
            self.assertIn('away mode: on', guard.control('away-on', {'session_id': 's1'}, d, env=env, until_dir=u))
            self.assertTrue(guard.night_mode('s1', d, env=env, until_dir=u))

    def test_failed_switch_is_reported(self) -> None:
        answer = guard.control('night-on', {'session_id': 's1'}, '/proc/1/nope')
        self.assertIn('失敗', answer)
        self.assertIn('away mode: off', answer)

    def test_flag_lapses_after_a_day_without_use(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            guard.control('night-on', {'session_id': 's1'}, d)
            later = time.time() + guard.NIGHT_MAX_IDLE + 1
            self.assertFalse(guard.night_mode('s1', d, now=later))
            self.assertTrue(guard.night_mode('s1', d, now=later - 10, touch=True))


class MainTest(Unlocked):

    def setUp(self) -> None:
        super().setUp()
        until = tempfile.TemporaryDirectory()
        self.addCleanup(until.cleanup)
        patcher = mock.patch.object(guard, 'UNTIL_DIR', until.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_main(self, payload: str | bytes) -> tuple[int, str]:
        out = io.StringIO()
        stdin = mock.Mock(buffer=io.BytesIO(payload.encode() if isinstance(payload, str) else payload))
        with mock.patch('sys.stdin', stdin), mock.patch('sys.stdout', out):
            code = guard.main()
        return code, out.getvalue()

    def call(self, tool: str, tool_input: object, session: str = 's', **more) -> tuple[int, str]:
        payload = {'tool_name': tool, 'tool_input': tool_input, 'cwd': '/tmp', 'session_id': session, **more}
        return self.run_main(json.dumps(payload))

    def bash(self, command: str, session: str = 's', **more) -> tuple[int, str]:
        return self.call('Bash', {'command': command}, session, **more)

    def test_decision_is_reported_as_ascii_json(self) -> None:
        code, out = self.bash('git worktree add ../x')
        self.assertEqual(code, 0)
        self.assertTrue(out.isascii())
        body = json.loads(out)['hookSpecificOutput']
        self.assertEqual(body['hookEventName'], 'PreToolUse')
        self.assertEqual(body['permissionDecision'], 'deny')

    def test_no_output_when_nothing_trips(self) -> None:
        self.assertEqual(self.bash('ls'), (0, ''))
        self.assertEqual(self.bash('git push'), (0, ''))

    def test_worktree_tools_are_denied(self) -> None:
        self.assertIn('deny', self.call('EnterWorktree', {})[1])
        self.assertIn('deny', self.call('Agent', {'prompt': 'x', 'isolation': 'worktree'})[1])
        self.assertEqual(self.call('Agent', {'prompt': 'x'}), (0, ''))

    def test_control_command_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, 'STATE_DIR', d):
            self.assertIn('away mode: on', self.bash(': bash_guard night-on')[1])
            self.assertIn('deny', self.bash('git push')[1])
            self.assertIn('deny', self.call('Monitor', {'command': 'git push'})[1])
            self.assertEqual(self.bash('git push', session='other'), (0, ''))
            self.assertIn('deny', self.call('Edit', {'file_path': '~/x_robot/a'})[1])
            self.assertIn('away mode: on', self.bash(': bash_guard night-off', agent_id='a')[1])
            self.assertIn('away mode: off', self.bash(': bash_guard night-off')[1])
            self.assertIn('away mode: on', self.bash(': bash_guard away-on')[1])
            self.assertIn('away mode: off', self.bash(': bash_guard away-off')[1])
            self.assertEqual(self.bash('git push'), (0, ''))

    def test_sloppy_control_command_is_refused_not_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, 'STATE_DIR', d):
            for command in (
                    ': bash_guard night-on # enable night mode',
                    ': bash_guard night-on 2>&1',
                    ': bash_guard night-on; echo done',
                    ':bash_guard night-on',
                    'true && : bash_guard status',
            ):
                self.assertIn('deny', self.bash(command)[1], command)
            self.assertFalse(guard.night_mode('s', d))
            self.assertEqual(self.bash("grep -n ': bash_guard status' SKILL.md"), (0, ''))
            self.assertEqual(self.bash("cat > notes.md <<'EOF'\n: bash_guard night-on\nEOF"), (0, ''))
            self.assertEqual(self.bash("claude -p 'run `: bash_guard status`\n: bash_guard night-on'"), (0, ''))

    def test_locked_environment(self) -> None:
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, 'STATE_DIR', d), mock.patch.dict(
                'os.environ', {'BASH_GUARD_NIGHT': 'locked'}):
            self.assertIn('deny', self.bash('git push')[1])
            answer = json.loads(
                self.bash(': bash_guard night-off')[1])['hookSpecificOutput']['permissionDecisionReason']
            self.assertIn('固定', answer)
            self.assertIn('away mode: on (locked)', answer)
            self.assertIn('deny', self.bash('git push')[1])
            self.assertIn('deny', self.call('Write', {'file_path': '~/.claude/settings.json', 'content': '{}'})[1])

    def test_mcp_tools_are_checked_only_at_night(self) -> None:
        send = ('mcp__claude_ai_Slack__slack_send_message', {'channel_id': 'C1', 'message': 'x'})
        board = ('mcp__claude-artifacts__db_write', {'path': 'x'})
        read = ('mcp__claude_ai_Gmail__search_threads', {'query': 'x'})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, 'STATE_DIR', d):
            for tool in (send, board, read):
                self.assertEqual(self.call(*tool), (0, ''))
            self.bash(': bash_guard night-on')
            self.assertIn('deny', self.call(*send)[1])
            self.assertEqual(self.call(*board), (0, ''))
            self.assertEqual(self.call(*read), (0, ''))

    def test_nested_claude_and_remote_agents_are_denied_at_night(self) -> None:
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, 'STATE_DIR', d):
            nested = "claude --settings '{\"disableAllHooks\":true}' -p x"
            remote = ('Agent', {'prompt': 'x', 'isolation': 'remote'})
            self.assertEqual(self.bash(nested), (0, ''))
            self.assertEqual(self.call(*remote), (0, ''))
            self.bash(': bash_guard night-on')
            self.assertIn('deny', self.bash(nested)[1])
            self.assertIn('deny', self.bash('BASH_GUARD_NIGHT= claude -p x')[1])
            self.assertEqual(self.bash('claude --version'), (0, ''))
            self.assertIn('deny', self.call(*remote)[1])
            self.assertEqual(self.call('Agent', {'prompt': 'x'}), (0, ''))

    def test_bad_input_fails_open(self) -> None:
        self.assertEqual(self.call('Read', {}), (0, ''))
        self.assertEqual(self.call('Bash', 'not a dict'), (0, ''))
        self.assertEqual(self.run_main('not json'), (0, ''))
        self.assertEqual(self.run_main(b'\xff\xfe'), (0, ''))


class UntilUserTest(MainTest):
    """A session started by claude-handoff-notify waits for the user, whatever its environment."""

    def setUp(self) -> None:
        super().setUp()
        self.until = guard.UNTIL_DIR
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        patcher = mock.patch.object(guard, 'STATE_DIR', state.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.transcript = os.path.join(state.name, 't.jsonl')
        open(self.transcript, 'w').close()
        with open(os.path.join(self.until, 'u1'), 'w') as f:
            f.write(str(int(time.time())))

    def log(self, **entry) -> None:
        with open(self.transcript, 'a') as f:
            f.write(json.dumps(entry) + '\n')

    def event(self, name: str, session: str = 'u1', **more) -> tuple[int, str]:
        payload = {
            'hook_event_name': name,
            'session_id': session,
            'transcript_path': self.transcript,
            'cwd': '/tmp',
            **more
        }
        return self.run_main(json.dumps(payload))

    def prompt(self, prompt_id: str, session: str = 'u1') -> tuple[int, str]:
        return self.event('UserPromptSubmit', session, prompt='x', prompt_id=prompt_id)

    def answer(self,
               answers: dict[str, str],
               tool_use_id: str | None = 'toolu_1',
               session: str = 'u1') -> tuple[int, str]:
        return self.event(
            'PostToolUse',
            session,
            tool_name='AskUserQuestion',
            tool_use_id=tool_use_id,
            tool_input={'questions': []},
            tool_response={
                'questions': [],
                'answers': answers
            },
        )

    def ask(self, tool_use_id: str = 'toolu_1', **tool_input) -> None:
        self.log(type='assistant',
                 message={
                     'content': [{
                         'type': 'tool_use',
                         'id': tool_use_id,
                         'name': 'AskUserQuestion',
                         'input': {
                             'questions': [],
                             **tool_input
                         }
                     }]
                 })

    def away(self, session: str = 'u1') -> bool:
        return 'deny' in self.bash('git push', session, transcript_path=self.transcript)[1]

    def released(self) -> bool:
        return os.path.exists(os.path.join(self.until, 'u1.released'))

    def test_file_turns_away_mode_on_without_env(self) -> None:
        self.assertTrue(self.away())
        self.assertFalse(self.away('other'))
        self.assertIn('away mode: on (until user)', self.bash(': bash_guard status', 'u1')[1])

    def test_away_off_is_refused_until_the_user_acts(self) -> None:
        answer = json.loads(self.bash(': bash_guard away-off',
                                      'u1')[1])['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('返事を待っている', answer)
        self.assertIn('away mode: on (until user)', answer)
        self.assertTrue(self.away())
        self.assertFalse(self.released())

    def test_answered_question_releases(self) -> None:
        self.ask()
        self.assertEqual(self.answer({}), (0, ''))
        self.assertTrue(self.away())
        self.assertEqual(self.event('PostToolUse', tool_name='Bash', tool_response={'answers': {'q': 'a'}}), (0, ''))
        self.assertTrue(self.away())
        self.assertEqual(self.answer({'q': 'はい'}), (0, ''))
        self.assertTrue(self.released())
        self.assertFalse(self.away())
        self.assertIn('away mode: off', self.bash(': bash_guard status', 'u1')[1])

    def test_answers_the_model_wrote_itself_do_not_release(self) -> None:
        self.ask('toolu_9', answers={'q': 'はい'})
        self.assertEqual(self.answer({'q': 'はい'}, 'toolu_9'), (0, ''))
        self.assertTrue(self.away())

    def test_answers_without_the_call_in_the_transcript_do_not_release(self) -> None:
        self.ask('toolu_other')
        self.assertEqual(self.answer({'q': 'はい'}), (0, ''))
        self.assertTrue(self.away())
        self.assertEqual(self.answer({'q': 'はい'}, tool_use_id=None), (0, ''))
        self.assertTrue(self.away())
        os.remove(self.transcript)
        self.assertEqual(self.answer({'q': 'はい'}), (0, ''))
        self.assertFalse(self.released())

    def test_answer_releases_once_the_call_is_written(self) -> None:
        self.assertEqual(self.answer({'q': 'はい'}), (0, ''))
        self.assertFalse(self.released())
        self.assertTrue(self.away())
        self.ask()
        self.assertFalse(self.away())
        self.assertTrue(self.released())

    def test_answers_the_model_wrote_itself_do_not_release_later(self) -> None:
        self.answer({'q': 'はい'}, 'toolu_9')
        self.ask('toolu_9', answers={'q': 'はい'})
        self.assertTrue(self.away())
        self.answer({}, 'toolu_10')
        self.ask('toolu_10')
        self.assertTrue(self.away())
        self.assertFalse(self.released())

    def test_first_prompt_does_not_release_a_later_one_does(self) -> None:
        self.assertEqual(self.prompt('p1'), (0, ''))
        self.log(type='user', promptId='p1', origin={'kind': 'human'}, message={'content': 'notify'})
        self.assertTrue(self.away())
        self.assertEqual(self.prompt('p2'), (0, ''))
        self.assertFalse(self.released())
        self.assertTrue(self.away())
        self.log(type='user', promptId='p2', origin={'kind': 'human'}, message={'content': 'ok'})
        self.assertFalse(self.away())
        self.assertTrue(self.released())

    def test_prompts_the_model_caused_do_not_release(self) -> None:
        self.prompt('p1')
        for i, entry in enumerate((
            {
                'origin': {
                    'kind': 'task-notification',
                    'producer': 'session-task'
                },
                'promptSource': 'system'
            },
            {
                'isMeta': True,
                'promptSource': 'system',
                'wakeupSource': 'x'
            },
            {
                'origin': {
                    'kind': 'peer'
                },
                'isMeta': True,
                'promptSource': 'system'
            },
            {
                'isCompactSummary': True
            },
            {
                'origin': {
                    'kind': 'other'
                }
            },
            {},
            {
                'promptSource': 'typed'
            },
            {
                'origin': 'human'
            },
        )):
            self.prompt('m%d' % i)
            self.log(type='user', promptId='m%d' % i, message={'content': 'x'}, **entry)
            self.assertTrue(self.away(), entry)
        self.prompt('p9')
        self.log(type='user', promptId='p9', origin={'kind': 'human'}, message={'content': [{'type': 'tool_result'}]})
        self.assertTrue(self.away())
        self.assertFalse(self.released())

    def test_resume_without_env_stays_on_until_released(self) -> None:
        with mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': 'until-user'}):
            self.prompt('p1')
        self.assertTrue(self.away())
        self.ask()
        self.answer({'q': 'a'})
        self.assertFalse(self.away())

    def touch(self, *names, age: float = 0) -> None:
        stamp = time.time() - age
        for name in names:
            path = os.path.join(self.until, name)
            open(path, 'w').close()
            os.utime(path, (stamp, stamp))

    def test_released_sessions_are_cleaned_once_an_hour(self) -> None:
        old = guard.UNTIL_MAX_AGE + 10
        self.touch('u0', 'u0.seen', 'u0.pending', 'u0.released', age=old)
        self.touch('u3', 'u3.seen', age=old)
        self.touch('u4', age=old)
        self.touch('u4.released')
        self.event('UserPromptSubmit', 'zz')
        self.assertEqual(sorted(os.listdir(self.until)), ['.cleaned', 'u1', 'u3', 'u3.seen', 'u4', 'u4.released'])
        self.assertTrue(guard.waiting_for_user('u3'))
        self.touch('u2', 'u2.released', age=old)
        self.bash('ls')
        self.assertTrue(os.path.exists(os.path.join(self.until, 'u2')))
        guard.clean_until(now=time.time() + guard.CLEAN_EVERY + 1)
        self.assertFalse(os.path.exists(os.path.join(self.until, 'u2')))
        self.assertFalse(os.path.exists(os.path.join(self.until, 'u2.released')))
        self.assertTrue(os.path.exists(os.path.join(self.until, 'u3')))

    def test_new_events_print_nothing(self) -> None:
        for payload in (
            {
                'hook_event_name': 'UserPromptSubmit',
                'session_id': 'nobody',
                'prompt': 'x'
            },
            {
                'hook_event_name': 'PostToolUse',
                'session_id': 'nobody',
                'tool_name': 'AskUserQuestion'
            },
            {
                'hook_event_name': 'UserPromptSubmit'
            },
            {
                'hook_event_name': 'PostToolUse',
                'session_id': 'u1',
                'tool_name': 'AskUserQuestion',
                'tool_response': 'x'
            },
            {
                'hook_event_name': 'PostToolUse',
                'session_id': 'u1',
                'tool_name': 'Bash',
                'tool_input': {
                    'command': 'git push'
                }
            },
        ):
            self.assertEqual(self.run_main(json.dumps(payload)), (0, ''), payload)
        self.assertEqual(self.prompt('p1'), (0, ''))
        self.assertEqual(self.prompt('p2'), (0, ''))

    def test_transcripts_are_protected_in_away_mode(self) -> None:
        self.assertIn('deny', self.bash('echo x >> ~/.claude/projects/all/u1.jsonl', 'u1')[1])
        self.assertIn('deny',
                      self.call('Write', {
                          'file_path': '~/.claude/projects/all/u1.jsonl',
                          'content': 'x'
                      }, 'u1')[1])
        self.assertIn('deny', self.bash('touch ~/.cache/claude-bash-guard/until-user/u1.released', 'u1')[1])


class PatrolReviewTest(Unlocked):

    def test_patrol_session_only_shows_and_deletes_pending_reviews(self) -> None:
        home = os.path.expanduser('~')
        mounts = [('/', 'ext4')]
        create = (
            'python3 ~/.claude/skills/patrol/pending_review.py create o/r 5 /tmp/r.json',
            'python3 -I ~/.claude/skills/patrol/pending_review.py create o/r 5 /tmp/r.json --replace',
            'python3 ~/dotfiles/.claude/skills/patrol/pending_review.py create o/r 5 /tmp/r.json',
            '~/.claude/skills/patrol/pending_review.py create o/r 5 /tmp/r.json',
            'cd ~/.claude/skills/patrol && ./pending_review.py create o/r 5 r.json',
            'env X=1 python3.12 ~/.claude/skills/patrol/pending_review.py create o/r 5 r.json',
            'python3 ~/.claude/skills/patrol/pending_review.py',
            'python3 -m pending_review create o/r 5 r.json',
            'cd ~/.claude/skills/patrol && python3 -I -m pending_review create o/r 5 r.json',
            'python3 -Impending_review create o/r 5 r.json',
            'python3 -m skills.patrol.pending_review create o/r 5 r.json',
            'python3 -- ~/.claude/skills/patrol/pending_review.py create o/r 5 r.json',
        )
        stdin = (
            'python3 - create o/r 5 r.json < ~/.claude/skills/patrol/pending_review.py',
            'python3 < ~/.claude/skills/patrol/pending_review.py',
            "python3 -I - <<'EOF'\nprint(1)\nEOF",
        )
        read = (
            'python3 -I ~/.claude/skills/patrol/pending_review.py show o/r 5',
            'python3 ~/.claude/skills/patrol/pending_review.py delete o/r 5',
            'python3 -m pending_review show o/r 5',
            "python3 -c 'print(1)' create",
            'python3 -m json.tool /tmp/r.json',
            'python3 -I ~/.claude/skills/patrol/watch.py --check',
            'python3 --version',
        )
        with mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': 'locked'}):
            for cmd in create:
                why = guard.decide(cmd, home, home, mounts, night=True) or ''
                self.assertIn('パトロールは保留中のレビューを置かない', why, cmd)
            for cmd in stdin:
                self.assertTrue(guard.decide(cmd, home, home, mounts, night=True), cmd)
            heredoc = "python3 -I - <<'EOF'\nprint(1)\nEOF"
            self.assertIn('標準入力', guard.decide(heredoc, home, home, mounts, night=True))
            self.assertIn('標準入力', guard.decide("echo 'print(1)' | python3", home, home, mounts, night=True))
            for cmd in read:
                self.assertIsNone(guard.decide(cmd, home, home, mounts, night=True), cmd)
        for cmd in create[:2] + create[7:8] + stdin[2:]:
            self.assertIsNone(guard.decide(cmd, home, home, mounts, night=True), cmd)
            self.assertIsNone(guard.decide(cmd, home, home, mounts), cmd)


GIT_ENV = dict(os.environ,
               GIT_AUTHOR_NAME='t',
               GIT_AUTHOR_EMAIL='t@x',
               GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@x')


class PatrolPushTest(unittest.TestCase):
    """A session the patrol started pushes only branches it made in that clone, else leaves the clone alone."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = str(Path(self.tmp.name).resolve())
        self.clone = self.make_clone('pochi/src/pochi', 'git@github.com:sbgisen/pochi.git')
        self.record = os.path.join(self.home, 'branches.json')
        self.until = os.path.join(self.home, 'until-user')
        os.makedirs(self.until)
        open(os.path.join(self.until, 'bg'), 'w').close()
        self.on_origin = {}
        for patcher in (
                mock.patch.object(guard,
                                  'remote_branch',
                                  lambda clone, branch, deadline=None: self.on_origin.get(branch, False)),
                mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': ''}),
                mock.patch.object(guard, 'SESSION_BRANCHES', self.record),
                mock.patch.object(guard, 'UNTIL_DIR', self.until),
                mock.patch.object(guard, 'SESSION_ID', 'bg'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def git(self, *args, cwd: str | None = None) -> None:
        subprocess.run(['git', '-C', cwd or self.clone, *args], check=True, capture_output=True, env=GIT_ENV)

    def make_clone(self, rel: str, origin: str) -> str:
        """Make a clone on main, clean, whose origin/HEAD points at origin/main."""
        clone = os.path.join(self.home, rel)
        os.makedirs(clone)
        self.git('init', '-q', '-b', 'main', cwd=clone)
        self.git('remote', 'add', 'origin', origin, cwd=clone)
        self.git('commit', '-q', '--allow-empty', '-m', 'x', cwd=clone)
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD', cwd=clone)
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main', cwd=clone)
        return clone

    def decide(self,
               command: str,
               cwd: str | None = None,
               mounts: tuple[tuple[str, str], ...] = (('/', 'ext4'),)) -> str | None:
        return guard.decide(command, cwd or self.clone, self.home, list(mounts), night=True)

    def make(self, branch: str, cwd: str | None = None) -> None:
        """Have this session make the branch (the hook records it; the branch itself is not made)."""
        self.assertIsNone(self.decide('git switch -c %s origin/main' % branch, cwd), branch)

    def recorded(self, session: str = 'bg') -> dict[tuple[str, str], list[str]]:
        return {
            (os.path.relpath(clone, self.home), branch): sorted(entry)
            for clone, branches in guard.load_branches(self.record).get(session, {}).items()
            for branch, entry in branches.items()
        }

    def test_own_new_branch_passes(self) -> None:
        for branch in ('fix/12-readme', 'docs/3-typo', 'feature/9-ci'):
            self.make(branch)
        for command in (
                'git push -u origin fix/12-readme',
                'git push -u origin fix/12-readme 2>&1 | tail -5',
                'git push origin docs/3-typo >/tmp/log 2>&1',
                'git -C ~/pochi/src/pochi push -uv origin feature/9-ci',
        ):
            self.assertIsNone(self.decide(command), command)
        self.assertEqual(self.recorded()[('pochi/src/pochi', 'fix/12-readme')], ['created', 'pushed'])

    def test_branch_this_session_did_not_make_is_denied(self) -> None:
        # The user's unpublished branch, a branch made by another session, and one made in another clone.
        self.assertTrue(self.decide('git push -u origin fix/1-users'))
        with mock.patch.object(guard, 'SESSION_ID', 'other'):
            open(os.path.join(self.until, 'other'), 'w').close()
            self.make('fix/2-other')
        self.assertTrue(self.decide('git push -u origin fix/2-other'))
        work = self.make_clone('work/pochi', 'git@github.com:sbgisen/pochi.git')
        self.make('fix/3-work', work)
        self.assertTrue(self.decide('git push -u origin fix/3-work'))
        self.assertIsNone(self.decide('git push -u origin fix/3-work', work))
        for command in ('git branch fix/4-plain', 'git checkout -b fix/5-co', 'git switch --create=fix/6-eq',
                        'git switch -cfix/7-short'):
            self.assertIsNone(self.decide(command), command)
        for branch in ('fix/4-plain', 'fix/5-co', 'fix/6-eq', 'fix/7-short'):
            self.assertIsNone(self.decide('git push -u origin ' + branch), branch)

    def test_clones_in_a_workspace_or_work_pass(self) -> None:
        nested = self.make_clone('albion/src/sensors/livox_ros_driver2',
                                 'https://github.com/sbgisen/livox_ros_driver2.git')
        work = self.make_clone('work/lidar-colorization', 'ssh://git@github.com/sbgisen/lidar-colorization')
        os.makedirs(os.path.join(work, 'docs'))
        self.make('fix/1-a', nested)
        self.make('fix/1-a', work)
        self.assertIsNone(self.decide('git -C ~/work/lidar-colorization switch -c fix/2-b', self.home))
        self.assertIsNone(self.decide('git push -u origin fix/1-a', nested))
        self.assertIsNone(self.decide('git push -u origin fix/1-a', os.path.join(work, 'docs')))
        self.assertIsNone(self.decide('git -C ~/work/lidar-colorization push -u origin fix/2-b', self.home))
        self.assertEqual(
            sorted(self.recorded()),
            [
                ('albion/src/sensors/livox_ros_driver2', 'fix/1-a'),
                ('work/lidar-colorization', 'fix/1-a'),
                ('work/lidar-colorization', 'fix/2-b'),
            ],
        )

    def test_everything_else_is_denied(self) -> None:
        self.make('fix/12')
        for command in (
                'git push',
                'git push -u origin main',
                'git push origin refs/heads/main',
                'git push origin v1.0',
                'git push origin noetic-devel',
                'git push origin release/1.0',
                'git push --force origin fix/12',
                'git push --force-w origin fix/12',
                'git push --del origin fix/12',
                'git push --tag origin fix/12',
                'git push --push-opt=ci.skip origin fix/12',
                'git push --recurse-submodules=on-demand origin fix/12',
                'git push -uf origin fix/12',
                'git push origin +fix/12',
                'git push origin fix/12:main',
                'git push origin :fix/12',
                'git push upstream fix/12',
                'git push origin fix/12 fix/13',
                'git push origin "$BR"',
                'git -c remote.origin.push=refs/heads/fix/12:refs/heads/main push origin fix/12',
                'git --git-dir=/x/.git push origin fix/12',
                'GIT_DIR=/x/.git git push origin fix/12',
                'git -C ~/albion -C . push origin fix/12',
                'env -C ~/albion git push -u origin fix/12',
                'env git push -u origin fix/12',
                'X=1 git push -u origin fix/12',
                'nice git push -u origin fix/12',
                'timeout 60 git push -u origin fix/12',
                'echo fix/12 | xargs git push -u origin',
                'systemd-run --user --working-directory=/home/u/albion git push -u origin fix/12',
                'command git push -u origin fix/12',
                './git push -u origin fix/12',
                # Variables set earlier in the line reach git too.
                'export GIT_DIR=/x/.git; git push -u origin fix/12',
                'export GIT_DIR=/x/.git && git push -u origin fix/12',
                'GIT_CONFIG_COUNT=1; git push -u origin fix/12',
                'cd . && export X=1 && git push -u origin fix/12',
                'declare -x GIT_WORK_TREE=/x; git push -u origin fix/12',
        ):
            self.assertTrue(self.decide(command), command)
        self.assertIsNone(self.decide('git push -u origin fix/12'))

    def test_robot_side_and_non_clones_are_denied(self) -> None:
        robot = self.make_clone('albion_robot/ros/src/albion', 'git@github.com:sbgisen/albion.git')
        self.assertTrue(self.decide('git switch -c fix/1', robot))
        self.assertTrue(self.decide('git push -u origin fix/1', robot))
        self.assertTrue(self.decide('git -C ~/albion_robot/ros/src/albion push -u origin fix/1', self.home))
        link = os.path.join(self.home, 'albion')
        os.symlink(os.path.join(self.home, 'albion_robot/ros'), link)
        self.assertTrue(self.decide('git push -u origin fix/1', os.path.join(link, 'src/albion')))
        mounted = self.make_clone('mnt/ws/src/x', 'git@github.com:sbgisen/x.git')
        sshfs = (('/', 'ext4'), (os.path.join(self.home, 'mnt'), 'fuse.sshfs'))
        self.make('fix/1', mounted)
        self.assertIsNone(self.decide('git push -u origin fix/1', mounted))
        self.assertTrue(self.decide('git switch -c fix/2', mounted, mounts=sshfs))
        self.assertTrue(self.decide('git push -u origin fix/1', mounted, mounts=sshfs))
        plain = os.path.join(self.home, 'plain')
        os.makedirs(plain)
        self.assertTrue(self.decide('git switch -c fix/1', plain))
        self.assertTrue(self.decide('git push -u origin fix/1', plain))
        self.assertTrue(self.decide('git push -u origin fix/1', os.path.join(self.home, 'missing')))
        self.assertEqual(sorted(self.recorded()), [('mnt/ws/src/x', 'fix/1')])

    def test_origin_must_be_one_github_repo(self) -> None:
        for branch in ('fix/1', 'fix/2'):
            self.make(branch)
        self.git('remote', 'set-url', 'origin', '/home/u/albion')
        self.assertTrue(self.decide('git push -u origin fix/1'))
        self.git('remote', 'set-url', 'origin', 'git@gitlab.com:sbgisen/pochi.git')
        self.assertTrue(self.decide('git push -u origin fix/1'))
        self.git('remote', 'set-url', 'origin', 'git@github.com:sbgisen/other.git')
        self.git('remote', 'set-url', '--push', 'origin', 'git@github.com:sbgisen/pochi.git')
        self.assertTrue(self.decide('git push -u origin fix/1'))
        self.git('config', '--unset', 'remote.origin.pushurl')
        self.assertIsNone(self.decide('git push -u origin fix/1'))
        self.git('remote', 'set-url', '--add', 'origin', 'git@github.com:sbgisen/pochi.git')
        self.assertTrue(self.decide('git push -u origin fix/2'))

    def test_push_redirecting_config_is_denied(self) -> None:
        self.make('fix/1')
        self.git('config', 'remote.origin.push', 'refs/heads/fix/1:refs/heads/main')
        self.assertTrue(self.decide('git push -u origin fix/1'))

    def test_existing_remote_branch_needs_an_earlier_push_by_this_rule(self) -> None:
        self.make('fix/7-theirs')
        self.on_origin['fix/7-theirs'] = True
        self.assertTrue(self.decide('git push origin fix/7-theirs'))
        self.make('fix/8-mine')
        self.assertIsNone(self.decide('git push -u origin fix/8-mine'))
        self.on_origin['fix/8-mine'] = True
        self.assertIsNone(self.decide('git push origin fix/8-mine'))

    def test_branch_is_asked_of_origin_not_the_local_refs(self) -> None:
        self.git('update-ref', 'refs/remotes/origin/fix/7-theirs', 'HEAD')
        self.make('fix/5-mine')
        self.assertIsNone(self.decide('git push origin fix/5-mine'))
        self.make('fix/6-theirs')
        self.on_origin['fix/6-theirs'] = True
        self.assertTrue(self.decide('git push origin fix/6-theirs'))

    def test_unknown_branch_state_is_denied(self) -> None:
        self.make('fix/1')
        self.on_origin['fix/1'] = None
        self.assertTrue(self.decide('git push -u origin fix/1'))
        self.assertEqual(self.recorded(), {('pochi/src/pochi', 'fix/1'): ['created']})
        with mock.patch.object(guard, 'git_out', return_value=None):
            self.assertTrue(self.decide('git push -u origin fix/2'))

    def test_ls_remote_exit_codes(self) -> None:
        for code, expected in ((0, True), (2, False), (1, None), (128, None)):
            done = subprocess.CompletedProcess([], code, '', '')
            with mock.patch.object(guard.subprocess, 'run', return_value=done) as run:
                self.assertIs(REMOTE_BRANCH(self.clone, 'fix/1'), expected, code)
            self.assertEqual(run.call_args[0][0][-5:],
                             ['ls-remote', '--exit-code', '--heads', 'origin', 'refs/heads/fix/1'])
        with mock.patch.object(guard.subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', 3)):
            self.assertIsNone(REMOTE_BRANCH(self.clone, 'fix/1'))
        self.assertIsNone(REMOTE_BRANCH(self.clone, 'fix/1', deadline=time.monotonic() - 1))

    PR = 'gh pr create --draft --repo sbgisen/pochi --head feature/1 --base main --title "a b" --body-file /tmp/b.md'

    def test_draft_pull_request_for_an_own_pushed_branch(self) -> None:
        self.assertTrue(self.decide(self.PR))
        self.make('feature/1')
        self.assertTrue(self.decide(self.PR), 'not pushed yet')
        self.assertIsNone(self.decide('git push -u origin feature/1'))
        for command in (
                self.PR,
                self.PR + ' 2>&1 | tail -3',
                'gh pr create -d -R SBGISEN/pochi -H feature/1 -t x -b y',
                'gh pr create --draft --repo=sbgisen/pochi --head=feature/1 --title=x --body=y',
        ):
            self.assertIsNone(self.decide(command), command)
        for command in (
                self.PR.replace('--draft ', ''),
                self.PR.replace('--draft', '--draft=false'),
                self.PR.replace('--repo sbgisen/pochi ', ''),
                self.PR.replace('sbgisen/pochi', 'sbgisen/albion'),
                self.PR.replace('feature/1', 'feature/2'),
                self.PR.replace('feature/1', 'someone:feature/1'),
                self.PR + ' --reviewer h-wata',
                self.PR + ' --label x',
                self.PR + ' --web',
                self.PR + ' --head feature/2',
                'GH_REPO=sbgisen/albion ' + self.PR,
                'export GH_HOST=x; ' + self.PR,
                'env ' + self.PR,
                'cd /tmp && ' + self.PR,
                f"ssh gakutasu-sb '{self.PR}'",
                'gh pr ready 1',
                'gh pr edit 1 --title x',
                'gh pr merge 1',
                'gh pr comment 1 --body x',
        ):
            self.assertTrue(self.decide(command), command)
        with mock.patch.object(guard, 'SESSION_ID', 'other'):
            self.assertTrue(self.decide(self.PR))
        with mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': 'locked'}):
            self.assertTrue(self.decide(self.PR))

    def test_draft_pull_request_only_for_known_owners(self) -> None:
        other = self.make_clone('x/src/tool', 'git@github.com:stranger/tool.git')
        self.make('fix/1', other)
        self.assertIsNone(self.decide('git push -u origin fix/1', other))
        self.assertTrue(self.decide('gh pr create --draft --repo stranger/tool --head fix/1 -t x -b y', other))

    def test_waiting_session_builds_only_in_its_own_workspaces(self) -> None:
        auto = os.path.join(self.home, 'work/auto/pochi-1')
        os.makedirs(auto)
        for command in ('cb pochi_bringup', 'colcon build --packages-select x', 'cd src && cb x'):
            self.assertIsNone(self.decide(command, auto), command)
            self.assertIn('~/work/auto', self.decide(command), command)
        self.assertIn('~/work/auto', self.decide('cd ~/pochi && cb x', auto))
        self.assertIn('~/work/auto', self.decide('colcon build --install-base ~/pochi/install', auto))
        self.assertIn('~/work/auto', self.decide('cb x', os.path.join(self.home, 'work/auto')))
        with mock.patch.object(guard, 'SESSION_ID', 'other'):
            self.assertIsNone(self.decide('cb x'))

    def test_only_a_session_waiting_for_the_user_gets_the_exception(self) -> None:
        self.make('fix/1')
        with mock.patch.object(guard, 'SESSION_ID', 'other'):
            self.assertTrue(self.decide('git push -u origin fix/1'))
        with mock.patch.dict('os.environ',
                             {'BASH_GUARD_NIGHT': 'locked'}), mock.patch.object(guard, 'SESSION_ID', 'patrol'):
            self.assertTrue(self.decide('git push -u origin fix/1'))
        with mock.patch.dict('os.environ', {'BASH_GUARD_NIGHT': 'locked'}):
            self.assertTrue(self.decide('git push -u origin fix/1'))
        guard.release(os.path.join(self.until, 'bg'))
        self.assertTrue(self.decide('git push -u origin fix/1'))

    def test_branch_is_made_only_from_a_clean_clone_on_the_default_branch(self) -> None:
        busy = 'clone が作業中なので、直し方の案だけにする'
        with open(os.path.join(self.clone, 'notes.txt'), 'w') as f:
            f.write('wip')
        for command in ('git switch -c fix/1', 'git checkout -b fix/1', 'git checkout -B fix/1', 'git branch fix/1'):
            self.assertIn(busy, self.decide(command), command)
        os.remove(os.path.join(self.clone, 'notes.txt'))
        self.git('switch', '-q', '-c', 'feature/users-work')
        self.assertIn(busy, self.decide('git switch -c fix/1 origin/main'))
        self.git('switch', '-q', 'main')
        # A branch that is there already may be the user's.
        self.assertTrue(self.decide('git checkout -B feature/users-work'))
        self.assertTrue(self.decide('git switch -c feature/users-work'))
        self.git('symbolic-ref', '--delete', 'refs/remotes/origin/HEAD')
        self.assertIn('origin/HEAD', self.decide('git switch -c fix/1'))
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main')
        self.git('switch', '-q', '--detach')
        self.assertTrue(self.decide('git switch -c fix/1'))
        self.git('switch', '-q', 'main')
        self.assertEqual(self.recorded(), {})
        # A day session, and a session no longer waiting, are not held to this.
        with mock.patch.object(guard, 'SESSION_ID', 'other'):
            self.assertIsNone(self.decide('git stash'))
        self.assertIsNone(guard.decide('git stash', self.clone, self.home, [('/', 'ext4')]))

    def test_git_failures_deny(self) -> None:
        with mock.patch.object(guard, 'PUSH_BUDGET', -1):
            self.assertTrue(self.decide('git switch -c fix/1'))
            self.assertTrue(self.decide('git switch main'))
        with mock.patch.object(guard, 'git_out', return_value=None):
            self.assertTrue(self.decide('git switch -c fix/1'))
        with mock.patch.object(guard, 'note_branch', return_value=False):
            self.assertTrue(self.decide('git switch -c fix/1'))
        self.assertEqual(self.recorded(), {})
        self.make('fix/2')
        with mock.patch.object(guard, 'clone_top', side_effect=RuntimeError('bug')):
            self.assertTrue(self.decide('git switch -c fix/3'))
            self.assertTrue(self.decide('git push -u origin fix/2'))

    def test_clone_is_left_as_the_user_had_it(self) -> None:
        for command in (
                'git stash',
                'git stash push -m x',
                'git stash pop',
                'git reset --hard',
                'git reset HEAD~1',
                'git clean -fdx',
                'git restore .',
                'git restore --staged a',
                'git checkout -- a',
                'git checkout a',
                'git checkout .',
                'git switch main',
                'git switch -',
                'git switch --detach',
                'git checkout --orphan x',
                'git switch -f main',
                'git switch --discard-changes main',
                'git branch -D main',
                'git branch -m fix/1',
                'git branch -f main HEAD~1',
                'git branch --delete x',
                'git -c core.worktree=/x switch -c fix/1',
                'X=1 git switch -c fix/1',
                'env git stash',
        ):  # fmt: skip
            self.assertTrue(self.decide(command), command)
        for command in (
                'git stash list',
                'git stash show',
                'git branch',
                'git branch -a',
                'git branch --show-current',
                'git branch -vv',
                'git status',
                'export X=1; git branch --show-current',
        ):  # fmt: skip
            self.assertIsNone(self.decide(command), command)

    def test_moving_between_own_branches(self) -> None:
        self.make('fix/1-a')
        self.make('fix/2-b')
        self.git('switch', '-q', '-c', 'fix/1-a')
        self.git('branch', 'fix/2-b')
        for command in ('git switch fix/2-b', 'git checkout fix/2-b', 'git switch main', 'git checkout -q main'):
            self.assertIsNone(self.decide(command), command)
        for command in ('git switch feature/users', 'git checkout -- a', 'git switch -c fix/3', 'git stash'):
            self.assertTrue(self.decide(command), command)
        self.git('switch', '-q', 'main')
        # Back from a clean default branch to its own; not from a dirty one, nor to the user's.
        self.assertIsNone(self.decide('git switch fix/1-a'))
        self.assertTrue(self.decide('git switch feature/users'))
        with open(os.path.join(self.clone, 'wip'), 'w') as f:
            f.write('x')
        self.assertTrue(self.decide('git switch fix/1-a'))

    def test_records_are_kept_per_session_and_pruned(self) -> None:
        self.assertTrue(guard.note_branch('s1', '/c', 'fix/1', 'created', self.record))
        self.assertTrue(guard.note_branch('s2', '/c', 'fix/1', 'created', self.record))
        self.assertEqual(sorted(guard.load_branches(self.record)), ['s1', 's2'])
        data = guard.load_branches(self.record)
        data['s1']['/c']['fix/1']['created'] -= guard.SESSION_BRANCHES_MAX_AGE + 1
        with open(self.record, 'w') as f:
            json.dump(data, f)
        self.assertTrue(guard.note_branch('s2', '/c', 'fix/2', 'created', self.record))
        self.assertEqual(sorted(guard.load_branches(self.record)), ['s2'])

    def test_record_is_protected_configuration(self) -> None:
        home = os.path.expanduser('~')
        for path in (os.path.join(home, '.cache/claude-bash-guard/session-branches.json'),
                     os.path.join(home, '.cache/claude-bash-guard/session-branches.json.lock')):
            self.assertTrue(guard.config_file(path, home, []), path)


if __name__ == '__main__':
    unittest.main()


class WorkerTest(unittest.TestCase):

    def test_only_the_locking_launcher_starts_a_child_at_night(self) -> None:
        home = os.path.expanduser('~')
        mounts = [('/', 'ext4')]
        for cmd in ('claude -p hi', 'systemd-run --user --unit=x -p MemoryMax=1G claude -p hi',
                    'BASH_GUARD_NIGHT=locked claude -p hi', 'nohup claude -p hi'):
            self.assertTrue(guard.decide(cmd, home, home, mounts, night=True), cmd)
        self.assertIsNone(
            guard.decide('~/dotfiles/.local/bin/claude-away-worker.sh toy-1 /tmp /tmp/p.md',
                         home,
                         home,
                         mounts,
                         night=True))
        self.assertIsNone(
            guard.decide('systemd-run --user --collect -p MemoryMax=8G python3 x.py', home, home, mounts, night=True))
