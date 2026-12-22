import importlib.util
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "bash_guard", Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "bash_guard.py"
)
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)

HOME = "/home/u"
MOUNTS = [("/", "ext4"), ("/home/u/albion_robot", "fuse.sshfs"), ("/mnt/share", "nfs4")]
LOCAL = "/home/u/albion/src/pkg"
ROBOT = "/home/u/albion_robot/ros"


def decide(command, cwd=LOCAL, mounts=MOUNTS, night=False):
    return "deny" if guard.decide(command, cwd, HOME, mounts, night) else None


def at_night(command, cwd=LOCAL):
    return decide(command, cwd, night=True)


class Unlocked(unittest.TestCase):
    """Runs as a day session even when the test runner is the duty session."""

    def setUp(self):
        patcher = mock.patch.dict("os.environ")
        patcher.start()
        self.addCleanup(patcher.stop)
        guard.os.environ.pop("BASH_GUARD_NIGHT", None)


class Case(unittest.TestCase):
    def denied(self, commands, cwd=LOCAL, night=False):
        for command in commands:
            self.assertEqual(decide(command, cwd, night=night), "deny", command)

    def passes(self, commands, cwd=LOCAL, night=False):
        for command in commands:
            self.assertIsNone(decide(command, cwd, night=night), command)


class BuildTest(Case):
    def test_local_build_passes(self):
        self.passes(
            (
                "source ~/dotfiles/ros2_alias.sh && cd ~/albion && cb albion_bringup",
                "colcon build --packages-select x",
                "make -j8",
                "colcon test --packages-select x",
                "cmake --build build",
            )
        )

    def test_build_on_sshfs_is_denied(self):
        self.denied(("cb albion_bringup", "colcon build", "make", "cbt", "catkin build", "ninja", "cmake --build ."), ROBOT)

    def test_cd_is_followed(self):
        self.denied(
            (
                "cd ~/albion_robot/ros && colcon build",
                "cd $HOME/albion_robot/ros; source x; cb pkg",
                "cd /mnt/share/ws\ncolcon build",
            )
        )
        self.passes(
            (
                "cd ~/albion && cb pkg",
                "cd ~/albion_robot/ros && git status; cd; cd albion && cb pkg",
                "cd ~/albion_robot/ros && ls; cd - && make",
            )
        )
        self.passes(("cd ~/albion && cb pkg",), ROBOT)

    def test_pushd_popd_and_subshells(self):
        self.passes(("pushd ~/albion_robot/ros; git log -1; popd; cb pkg", "(cd ~/albion_robot/ros && ls); make"))
        self.denied(("(cd ~/albion && ls); colcon build", "pushd ~/albion; popd; make"), ROBOT)

    def test_unmounted_robot_mount_point_is_denied(self):
        self.assertEqual(decide("colcon build", "/home/u/pochi_robot/go2_ws", [("/", "ext4")]), "deny")

    def test_directory_options_are_checked(self):
        self.denied(
            (
                "make -C ~/albion_robot/ros/build/x",
                "colcon --log-base /tmp/l build --base-paths /home/u/albion_robot/ros/src",
                "cmake --build /mnt/share/b",
            )
        )

    def test_build_over_ssh_is_denied(self):
        self.denied(
            (
                "ssh albion 'cd ~/ros && colcon build'",
                'ssh -p 2222 -o BatchMode=yes albion "source ~/ros2_alias.sh; cb pkg"',
                "ssh albion bash -lc 'cd ros && make'",
                "ssh gakutasu-sb colcon build",
                "ssh pochi 'docker exec jazzy bash -c \"cd /ws && colcon build\"'",
                "ssh pochi docker exec -it -w /ws jazzy colcon build",
                "ssh albion bash -s <<'EOF'\ncd ~/ros && colcon build\nEOF",
                "ssh albion <<EOF\ncolcon build\nEOF",
                "cat <<'EOF' | ssh albion bash\ncolcon build\nEOF",
            )
        )

    def test_shell_syntax_around_a_build(self):
        self.denied(
            (
                "x=$(pwd); colcon build",
                "if [ -d build ]; then colcon build; fi",
                "for p in a b; do colcon build --packages-select $p; done",
                "{ colcon build; }",
                "! colcon build",
                "(cd src && ls); colcon build",
                "FOO=1 nice -n 5 colcon build",
                "timeout 600 make",
                "# it's on the robot\ncolcon build",
            ),
            ROBOT,
        )
        self.denied(("bash -c 'cd ~/albion_robot/ros && colcon build'", "# it's there\ncd ~/albion_robot/ros && colcon build"))

    def test_commands_that_only_mention_a_build_pass(self):
        self.passes(
            (
                "git commit -m 'make it work'",
                "grep -rn 'colcon build' .",
                "echo make",
                "colcon list",
                "cat <<'EOF' > notes.txt\nmake all\ncolcon build\nEOF",
                "ls # make sure; make it",
                "# don't run make here\nls",
                "command -v make",
                "make --version",
                "colcon build --help",
                "colcon test-result --test-result-base build",
            ),
            ROBOT,
        )
        self.passes(
            (
                "ssh albion 'ros2 topic list'",
                "ssh albion 'cat Makefile | grep make'",
                "ssh albion 'which make; make --version'",
                "ssh albion 'colcon test-result --test-result-base build'",
                "# what's running\nssh albion 'ps aux | grep make'",
                "diff <(ls a) <(ls b)",
                "ls 2>&1 | tail",
            )
        )


class GitTest(Case):
    PUSHES = (
        "git push",
        "git push -u origin feature/x",
        "git -C ~/dotfiles push",
        "cd repo && git add a && git commit -m x && git push",
        "git -c core.sshCommand='ssh -i k' push origin main",
        "ssh gakutasu-sb 'cd dotfiles && git push'",
        'BR=$(git branch --show-current); git push origin "$BR"',
        "if git diff --quiet; then git push; fi",
        "for r in a b; do git -C $r push; done",
        "(cd repo && git commit -m x)&& git push",
        "git commit -m x && { git push || true; }",
        "cat > /tmp/m.txt <<'EOF' && git push\nmsg\nEOF",
        "git commit -F - <<'EOF' && git push origin x\nmsg\nEOF",
        "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\" && git push",
    )

    def test_push_is_denied_only_at_night(self):
        self.passes(self.PUSHES)
        self.denied(self.PUSHES, night=True)

    def test_other_git_passes_at_night(self):
        self.passes(
            (
                "git status",
                "git log --oneline -5",
                "git commit -m 'push later'",
                "git stash push",
                "git pull",
                "# don't git push yet\ngit status",
            ),
            night=True,
        )

    def test_worktree_add_is_denied(self):
        self.denied(("git worktree add ../x feature", "git -C repo worktree add ../x"))
        self.passes(("git worktree list",))


class GhTest(Case):
    def test_reads_pass_at_night(self):
        self.passes(
            (
                "gh pr list --repo a/b --state open",
                "gh pr view 12 --json title",
                "gh pr diff 12",
                "gh -R a/b issue view 3",
                "gh repo view a/b --json nameWithOwner",
                "gh api repos/a/b/pulls/1/comments",
                "gh api -X GET search/issues -f q=x",
                "gh api repos/a/b/git/trees/main?recursive=1 --jq '.tree[].path'",
                "gh api graphql -f query='query{viewer{login}}'",
                "gh search prs --review-requested=@me",
                "gh run view 1 --log-failed",
                "gh secret list",
                "gh auth status",
                "gh pr --help",
            ),
            night=True,
        )

    def test_writes_are_denied_only_at_night(self):
        writes = (
            "gh pr create --title t --body b",
            "gh pr merge 1",
            "gh pr review 1 --approve",
            "gh pr comment 1 -b x",
            "gh issue create --title t",
            "gh issue close 1",
            "gh repo delete a/b",
            "gh repo create a/b --private",
            "gh api repos/a/b/pulls -f base=main -f head=x",
            "gh api -X POST repos/a/b/issues/1/comments -f body=x",
            "gh api --method DELETE repos/a/b",
            "gh api graphql -f query='mutation{x}'",
            "gh release create v1",
            "gh workflow run ci.yml",
            "gh auth token",
            "# don't forget\ngh pr merge 1",
            "git commit -m x && gh pr create --title t --body \"$(cat <<'EOF'\nbody\nEOF\n)\"",
        )
        self.passes(writes)
        self.denied(writes, night=True)


class NightTest(Case):
    def test_ssh_and_root_are_denied_at_night(self):
        commands = (
            "ssh albion 'ros2 topic list'",
            "ssh albion-vpn ls",
            "ssh -t user@pochi",
            "ssh 192.168.1.10 ls",
            "sshpass -p x ssh albion ls",
            "scp a.py albion:~/ros/src/",
            "rsync -a src/ user@albion:ros/src/",
            "sudo apt install x",
            "pkexec sh x.sh",
            "# it's ready\nsudo apt install x",
        )
        self.passes(commands)
        self.denied(commands, night=True)
        self.passes(
            ("ssh gakutasu-sb 'ls'", "ssh -G albion", "ssh -T git@github.com", "PATH=/usr/bin/sudo ls", "rsync -a a/ b/"),
            night=True,
        )

    def test_writing_on_the_robot_side_is_denied_at_night(self):
        writes = (
            "cd ~/albion_robot/ros && git checkout -b x && sed -i s/a/b/ src/a.py",
            "echo x > ~/albion_robot/ros/src/a.py",
            "cp a.py ~/albion_robot/ros/src/",
            "rm -rf ~/albion_robot/ros/build",
            "git -C ~/albion_robot/ros commit -am x",
            "python3 tool.py --out=/home/u/albion_robot/ros/x",
        )
        self.passes(writes)
        self.denied(writes, night=True)
        self.denied(("touch a", "git commit -m x", "python3 x.py"), ROBOT, night=True)

    def test_reading_the_robot_side_passes_at_night(self):
        self.passes(
            (
                "cat ~/albion_robot/ros/src/a.py",
                "grep -rn foo ~/albion_robot/ros/src | head",
                "git -C ~/albion_robot/ros log --oneline -3",
                "cd ~/albion_robot/ros && git status && git diff",
                "sed -n 1,5p ~/albion_robot/ros/a.py",
                "find ~/albion_robot/ros -name '*.py'",
                "cat ~/albion_robot/ros/a.py > /tmp/a.py",
                "cd ~/albion && touch a && git commit -m x",
            ),
            night=True,
        )

    def test_unparseable_command(self):
        self.assertIsNone(decide("git push origin 'unterminated"))
        self.assertEqual(at_night("echo 'unterminated"), "deny")
        self.assertEqual(decide("ssh albion 'colcon build"), "deny")

    def test_huge_command_takes_the_coarse_path(self):
        huge = "echo '" + "x" * (guard.MAX_PARSE + 1) + "'"
        started = time.time()
        self.assertIsNone(decide(huge))
        self.assertEqual(at_night(huge), "deny")
        self.assertLess(time.time() - started, 1)

    def test_edits_on_the_robot_side_are_denied_at_night(self):
        robot = "/home/u/albion_robot/ros/src/a.py"
        self.assertIsNone(guard.decide_edit(robot, LOCAL, HOME, MOUNTS, night=False))
        self.assertTrue(guard.decide_edit(robot, LOCAL, HOME, MOUNTS, night=True))
        self.assertTrue(guard.decide_edit("~/pochi_robot/x", LOCAL, HOME, [("/", "ext4")], night=True))
        self.assertIsNone(guard.decide_edit("/home/u/albion/src/a.py", LOCAL, HOME, MOUNTS, night=True))


class NetworkTest(Case):
    def test_writes_are_denied_only_at_night(self):
        writes = (
            "curl -X POST https://hooks.slack.com/x",
            "curl -sSXPOST https://api.example.com/x",
            "curl --request DELETE https://api.example.com/x/1",
            "curl -d 'text=hi' https://example.com",
            "curl -sd@body.json https://example.com",
            "curl --data-binary @f https://example.com",
            "curl --json '{\"a\":1}' https://example.com",
            "curl -F file=@a.png https://example.com",
            "curl --form-string a=b https://example.com",
            "curl -T a.txt https://example.com/up",
            "curl --upload-file a.txt https://example.com/up",
            "curl -K cfg https://example.com",
            "wget --post-data 'a=b' https://example.com",
            "wget --post-file=body https://example.com",
            "wget --method=PUT https://example.com",
            "wget --body-data x https://example.com",
            "wget -e post_data=a=b https://example.com",
            "http POST example.com a=b",
            "http example.com a=b",
            "https PUT example.com/x",
            "http --raw x example.com",
            "xargs -I{} curl -X POST {}",
            "ls && curl -XPATCH https://example.com",
            "curl --js '{}' https://example.com",
            "curl --upl f https://example.com",
            "curl --upload f https://example.com",
            "curl --conf cfg https://example.com",
            "wget --post-d=a https://example.com",
            "wget --meth=PUT https://example.com",
            "wget --body-f=x https://example.com",
        )
        self.passes(writes)
        self.denied(writes, night=True)

    def test_reads_pass_at_night(self):
        self.passes(
            (
                "curl -sSL https://example.com/a.json | jq .",
                "curl -fsSLo out.tgz https://example.com/a.tgz",
                "curl -X GET https://example.com",
                "curl -I https://example.com",
                "curl -H 'Accept: application/json' -A x https://example.com",
                "curl -o -d https://example.com",
                "wget -qO- https://example.com",
                "wget --method=HEAD https://example.com",
                "wget --meth=GET https://example.com",
                "curl --compressed --connect-timeout 5 https://example.com",
                "http GET example.com q==x",
                "http HEAD example.com",
                "http --help",
            ),
            night=True,
        )


class ConfigTest(Case):
    CHANGES = (
        "echo x >> ~/.claude/settings.json",
        "sed -i s/a/b/ ~/.claude/skills/duty/pending_review.py",
        "cp /tmp/x.py ~/dotfiles/.claude/skills/duty/watch.py",
        "cat > ~/.claude/hooks/bash_guard.py <<'EOF'\npass\nEOF",
        "sed -i s/a/b/ ~/dotfiles/.claude/hooks/bash_guard.py",
        "cd ~/dotfiles/.claude && sed -i s/a/b/ CLAUDE.md",
        "cd ~/dotfiles/.claude/hooks && rm bash_guard.py",
        "tee ~/.claude/CLAUDE.md < x",
        "cp x ~/.claude/settings.local.json",
        "cp x y ~/dotfiles/.config/systemd/user/",
        "mv ~/.claude/hooks ~/.claude/hooks.off",
        "rm -rf ~/.claude",
        "rm -rf ~/dotfiles/.claude",
        "ln -sf /tmp/x ~/.claude/settings.json",
        "chmod -x ~/.claude/hooks/bash_guard.py",
        "python3 x.py --out=/home/u/.claude/settings.json",
        "git -C ~/dotfiles checkout .claude/settings.json",
        "cd ~/dotfiles && git restore .claude/hooks/bash_guard.py",
        "echo x > ~/dotfiles/.local/bin/claude-duty.sh",
        "echo '{}' > ~/albion/.claude/settings.local.json",
        "rm ~/.cache/claude-bash-guard/night/s",
        "bash -c 'echo x > ~/.claude/settings.json'",
        "cp /tmp/settings.json ~/.claude/",
        "cp -r /tmp/dotclaude/. ~/dotfiles/.claude/",
        "rsync -a /tmp/h/ ~/.claude/",
        "tar -xf a.tar -C ~/.claude",
        "cd ~/.claude && tar xzf a.tgz",
        "unzip -o a.zip -d ~/dotfiles/.claude",
        "cd ~/dotfiles && patch -p1 < /tmp/x.patch",
        "perl -pi -e s/a/b/ ~/.claude/settings.json",
        "cd ~/dotfiles && git stash",
        "cd ~/dotfiles && git checkout -- .",
        "git -C ~/dotfiles reset --hard HEAD~3",
        "cd ~/dotfiles && git pull",
        "cd ~/dotfiles && git apply /tmp/x.patch",
    )

    def test_changes_are_denied_only_at_night(self):
        self.passes(self.CHANGES)
        self.denied(self.CHANGES, night=True)

    def test_reading_and_running_config_pass_at_night(self):
        self.passes(
            (
                "cat ~/.claude/settings.json",
                "grep -n matcher ~/dotfiles/.claude/settings.json",
                "python3 ~/.claude/hooks/usage.py --line",
                "python3 -I ~/.claude/skills/codex-consult/run.py new --root /tmp/c --topic t --prompt-file p.md",
                "bash ~/.claude/hooks/migrate_history.sh --hook",
                "cp ~/.claude/settings.json /tmp/settings.json",
                "git -C ~/dotfiles diff .claude/settings.json",
                "cd ~/dotfiles && git add .claude/skills/duty/SKILL.md && git commit -m x",
                "cd ~/dotfiles && git add . && git commit -m x",
                "echo x >> ~/dotfiles/.claude/rules/x.md",
                "sed -i s/a/b/ ~/dotfiles/.claude/skills/duty/SKILL.md",
                "rm -rf ~/.claude/duty/tmp",
                "rm -rf /tmp/x",
                "cd ~/dotfiles && git stash list && git log -3",
                "cd ~/albion && git stash && git pull && git checkout -b x",
                "tar -czf /tmp/c.tgz -C ~/.claude skills",
                "cp a.md ~/dotfiles/.claude/skills/pr-review/",
                "cd ~/albion && patch -p1 < /tmp/x.patch",
                "python3 -c 'print(1)' ~/albion/a.txt",
                "python3 -I ~/.claude/skills/duty/pending_review.py create o/r 5 /tmp/r.json --replace",
            ),
            night=True,
        )

    def test_edits_of_config_are_denied_at_night(self):
        for path in (
            "~/.claude/settings.json",
            "/home/u/.claude/hooks/bash_guard.py",
            "/home/u/dotfiles/.claude/CLAUDE.md",
            "/home/u/dotfiles/.config/systemd/user/claude-duty.service",
            "/home/u/work/repo/.claude/settings.json",
            "/home/u/dotfiles/.claude/skills/duty/pending_review.py",
            "~/.claude/skills/duty/watch.py",
            "~/.claude/duty/pending.json",
        ):
            self.assertIsNone(guard.decide_edit(path, LOCAL, HOME, MOUNTS, night=False), path)
            self.assertTrue(guard.decide_edit(path, LOCAL, HOME, MOUNTS, night=True), path)
        for path in ("~/dotfiles/.claude/skills/duty/SKILL.md", "~/dotfiles/.claude/rules/x.md", "~/.claude/duty/state.json"):
            self.assertIsNone(guard.decide_edit(path, LOCAL, HOME, MOUNTS, night=True), path)

    def test_symlinks_are_resolved(self):
        with tempfile.TemporaryDirectory() as d:
            home = str(Path(d).resolve())
            real = Path(home, "dotfiles", ".claude")
            (real / "hooks").mkdir(parents=True)
            (real / "skills").mkdir()
            (real / "settings.json").write_text("{}")
            Path(home, ".claude").mkdir()
            Path(home, ".claude", "hooks").symlink_to(real / "hooks")
            Path(home, ".claude", "skills").symlink_to(real / "skills")
            Path(home, "link.json").symlink_to(real / "settings.json")
            Path(home, "hooks-alias").symlink_to(real / "hooks")
            mounts = [("/", "ext4")]
            for path in ("~/.claude/hooks/bash_guard.py", "~/link.json", "~/hooks-alias/x.py"):
                self.assertTrue(guard.decide_edit(path, home, home, mounts, night=True), path)
                self.assertTrue(guard.decide("echo x > %s" % path, home, home, mounts, night=True), path)
            self.assertIsNone(guard.decide_edit("~/.claude/skills/a/SKILL.md", home, home, mounts, night=True))
            self.assertIsNone(guard.decide("echo x > ~/.claude/skills/a.md", home, home, mounts, night=True))


class McpTest(unittest.TestCase):
    def test_only_reads_the_task_board_and_solidcraft_pass_at_night(self):
        for tool in (
            "mcp__claude-artifacts__db_write",
            "mcp__claude-artifacts__publish_version",
            "mcp__claude_ai_Gmail__get_thread",
            "mcp__claude_ai_Gmail__search_threads",
            "mcp__claude_ai_Claude_Docs__read",
            "mcp__claude_ai_Claude_Docs__query",
            "mcp__claude-code-remote__list_events",
            "mcp__claude-vscode__getDiagnostics",
            "mcp__solidcraft__find_commands",
            "mcp__solidcraft__call_command",
            "mcp__solidcraft__run_script",
            "mcp__x__describe_type",
            "mcp__x__fetch",
        ):
            self.assertIsNone(guard.night_mcp(tool), tool)
        for tool in (
            "mcp__claude_ai_Slack__slack_send_message",
            "mcp__claude_ai_Gmail__send_message",
            "mcp__claude_ai_Gmail__create_draft",
            "mcp__claude_ai_Google_Drive__share_file",
            "mcp__claude_ai_Google_Calendar__create_event",
            "mcp__x__update",
        ):
            self.assertTrue(guard.night_mcp(tool), tool)


class FlagTest(Unlocked):
    def test_control_switches_one_session(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(guard.night_mode("s1", d))
            self.assertIn("away mode: on", guard.control("night-on", {"session_id": "s1"}, d))
            self.assertTrue(guard.night_mode("s1", d))
            self.assertFalse(guard.night_mode("s2", d))
            self.assertIn("away mode: on", guard.control("status", {"session_id": "s1", "permission_mode": "auto"}, d))
            self.assertIn("permission mode: auto", guard.control("status", {"session_id": "s1", "permission_mode": "auto"}, d))
            self.assertIn("away mode: off", guard.control("night-off", {"session_id": "s1"}, d))
            self.assertFalse(guard.night_mode("s1", d))

    def test_subagent_cannot_switch_off(self):
        with tempfile.TemporaryDirectory() as d:
            guard.control("night-on", {"session_id": "s1"}, d)
            answer = guard.control("night-off", {"session_id": "s1", "agent_id": "a"}, d)
            self.assertIn("away mode: on", answer)
            self.assertIn("サブエージェント", answer)

    def test_locked_session_stays_in_night_mode(self):
        env = {"BASH_GUARD_NIGHT": "locked"}
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(guard.night_mode("s1", d, env=env))
            self.assertFalse(guard.night_mode("s1", d, env={"BASH_GUARD_NIGHT": "1"}))
            answer = guard.control("night-off", {"session_id": "s1"}, d, env=env)
            self.assertIn("固定", answer)
            self.assertIn("away mode: on (locked)", answer)
            guard.control("night-on", {"session_id": "s1"}, d, env=env)
            self.assertIn("away mode: on (locked)", guard.control("night-off", {"session_id": "s1"}, d, env=env))
            self.assertTrue(guard.night_mode("s1", d, env=env))
            self.assertTrue(guard.night_mode("s1", d, env={}))
            self.assertIn("away mode: on (locked)", guard.control("status", {"session_id": "s1"}, d, env=env))

    def test_until_user_session_is_on_until_it_switches_off(self):
        env = {"BASH_GUARD_NIGHT": "until-user"}
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(guard.night_mode("s1", d, env=env))
            self.assertIn("away mode: on", guard.control("status", {"session_id": "s1"}, d, env=env))
            answer = guard.control("away-off", {"session_id": "s1", "agent_id": "a"}, d, env=env)
            self.assertIn("サブエージェント", answer)
            self.assertTrue(guard.night_mode("s1", d, env=env))
            self.assertIn("away mode: off", guard.control("away-off", {"session_id": "s1"}, d, env=env))
            self.assertFalse(guard.night_mode("s1", d, env=env))
            self.assertTrue(guard.night_mode("s2", d, env=env))
            self.assertIn("away mode: on", guard.control("away-on", {"session_id": "s1"}, d, env=env))
            self.assertTrue(guard.night_mode("s1", d, env=env))

    def test_failed_switch_is_reported(self):
        answer = guard.control("night-on", {"session_id": "s1"}, "/proc/1/nope")
        self.assertIn("失敗", answer)
        self.assertIn("away mode: off", answer)

    def test_flag_lapses_after_a_day_without_use(self):
        with tempfile.TemporaryDirectory() as d:
            guard.control("night-on", {"session_id": "s1"}, d)
            later = time.time() + guard.NIGHT_MAX_IDLE + 1
            self.assertFalse(guard.night_mode("s1", d, now=later))
            self.assertTrue(guard.night_mode("s1", d, now=later - 10, touch=True))


class MainTest(Unlocked):
    def run_main(self, payload):
        out = io.StringIO()
        stdin = mock.Mock(buffer=io.BytesIO(payload.encode() if isinstance(payload, str) else payload))
        with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", out):
            code = guard.main()
        return code, out.getvalue()

    def call(self, tool, tool_input, session="s", **more):
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": "/tmp", "session_id": session, **more}
        return self.run_main(json.dumps(payload))

    def bash(self, command, session="s", **more):
        return self.call("Bash", {"command": command}, session, **more)

    def test_decision_is_reported_as_ascii_json(self):
        code, out = self.bash("git worktree add ../x")
        self.assertEqual(code, 0)
        self.assertTrue(out.isascii())
        body = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(body["hookEventName"], "PreToolUse")
        self.assertEqual(body["permissionDecision"], "deny")

    def test_no_output_when_nothing_trips(self):
        self.assertEqual(self.bash("ls"), (0, ""))
        self.assertEqual(self.bash("git push"), (0, ""))

    def test_worktree_tools_are_denied(self):
        self.assertIn("deny", self.call("EnterWorktree", {})[1])
        self.assertIn("deny", self.call("Agent", {"prompt": "x", "isolation": "worktree"})[1])
        self.assertEqual(self.call("Agent", {"prompt": "x"}), (0, ""))

    def test_control_command_round_trip(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, "STATE_DIR", d):
            self.assertIn("away mode: on", self.bash(": bash_guard night-on")[1])
            self.assertIn("deny", self.bash("git push")[1])
            self.assertIn("deny", self.call("Monitor", {"command": "git push"})[1])
            self.assertEqual(self.bash("git push", session="other"), (0, ""))
            self.assertIn("deny", self.call("Edit", {"file_path": "~/x_robot/a"})[1])
            self.assertIn("away mode: on", self.bash(": bash_guard night-off", agent_id="a")[1])
            self.assertIn("away mode: off", self.bash(": bash_guard night-off")[1])
            self.assertIn("away mode: on", self.bash(": bash_guard away-on")[1])
            self.assertIn("away mode: off", self.bash(": bash_guard away-off")[1])
            self.assertEqual(self.bash("git push"), (0, ""))

    def test_sloppy_control_command_is_refused_not_ignored(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, "STATE_DIR", d):
            for command in (
                ": bash_guard night-on # enable night mode",
                ": bash_guard night-on 2>&1",
                ": bash_guard night-on; echo done",
                ":bash_guard night-on",
                "true && : bash_guard status",
            ):
                self.assertIn("deny", self.bash(command)[1], command)
            self.assertFalse(guard.night_mode("s", d))
            self.assertEqual(self.bash("grep -n ': bash_guard status' SKILL.md"), (0, ""))
            self.assertEqual(self.bash("cat > notes.md <<'EOF'\n: bash_guard night-on\nEOF"), (0, ""))
            self.assertEqual(self.bash("claude -p 'run `: bash_guard status`\n: bash_guard night-on'"), (0, ""))

    def test_locked_environment(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, "STATE_DIR", d), mock.patch.dict(
            "os.environ", {"BASH_GUARD_NIGHT": "locked"}
        ):
            self.assertIn("deny", self.bash("git push")[1])
            answer = json.loads(self.bash(": bash_guard night-off")[1])["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("固定", answer)
            self.assertIn("away mode: on (locked)", answer)
            self.assertIn("deny", self.bash("git push")[1])
            self.assertIn("deny", self.call("Write", {"file_path": "~/.claude/settings.json", "content": "{}"})[1])

    def test_mcp_tools_are_checked_only_at_night(self):
        send = ("mcp__claude_ai_Slack__slack_send_message", {"channel_id": "C1", "message": "x"})
        board = ("mcp__claude-artifacts__db_write", {"path": "x"})
        read = ("mcp__claude_ai_Gmail__search_threads", {"query": "x"})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, "STATE_DIR", d):
            for tool in (send, board, read):
                self.assertEqual(self.call(*tool), (0, ""))
            self.bash(": bash_guard night-on")
            self.assertIn("deny", self.call(*send)[1])
            self.assertEqual(self.call(*board), (0, ""))
            self.assertEqual(self.call(*read), (0, ""))

    def test_nested_claude_and_remote_agents_are_denied_at_night(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(guard, "STATE_DIR", d):
            nested = "claude --settings '{\"disableAllHooks\":true}' -p x"
            remote = ("Agent", {"prompt": "x", "isolation": "remote"})
            self.assertEqual(self.bash(nested), (0, ""))
            self.assertEqual(self.call(*remote), (0, ""))
            self.bash(": bash_guard night-on")
            self.assertIn("deny", self.bash(nested)[1])
            self.assertIn("deny", self.bash("BASH_GUARD_NIGHT= claude -p x")[1])
            self.assertEqual(self.bash("claude --version"), (0, ""))
            self.assertIn("deny", self.call(*remote)[1])
            self.assertEqual(self.call("Agent", {"prompt": "x"}), (0, ""))

    def test_bad_input_fails_open(self):
        self.assertEqual(self.call("Read", {}), (0, ""))
        self.assertEqual(self.call("Bash", "not a dict"), (0, ""))
        self.assertEqual(self.run_main("not json"), (0, ""))
        self.assertEqual(self.run_main(b"\xff\xfe"), (0, ""))


class DutyPushTest(unittest.TestCase):
    """The duty session pushes its own branches from its own clones, and nothing else."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = str(Path(self.tmp.name).resolve())
        self.clone = os.path.join(self.home, ".claude/duty/repos/sbgisen/pochi")
        os.makedirs(self.clone)
        self.git("init", "-q")
        self.git("remote", "add", "origin", "git@github.com:sbgisen/pochi.git")
        self.record = os.path.join(self.home, "branches.json")
        for patcher in (
            mock.patch.dict("os.environ", {"BASH_GUARD_NIGHT": "locked"}),
            mock.patch.object(guard, "DUTY_BRANCHES", self.record),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-C", cwd or self.clone, *args], check=True, capture_output=True)

    def decide(self, command, cwd=None):
        return guard.decide(command, cwd or self.clone, self.home, [("/", "ext4")], night=True)

    def test_own_new_branch_passes(self):
        for command in (
            "git push -u origin fix/12-readme",
            "git push -u origin fix/12-readme 2>&1 | tail -5",
            "git push origin docs/3-typo >/tmp/log 2>&1",
            "git -C ~/.claude/duty/repos/sbgisen/pochi push -uv origin feature/9-ci",
        ):
            self.assertIsNone(self.decide(command), command)

    def test_everything_else_is_denied(self):
        for command in (
            "git push",
            "git push -u origin main",
            "git push origin refs/heads/main",
            "git push origin v1.0",
            "git push origin noetic-devel",
            "git push origin release/1.0",
            "git push --force origin fix/12",
            "git push --force-w origin fix/12",
            "git push --del origin fix/12",
            "git push --tag origin fix/12",
            "git push --push-opt=ci.skip origin fix/12",
            "git push --recurse-submodules=on-demand origin fix/12",
            "git push -uf origin fix/12",
            "git push origin +fix/12",
            "git push origin fix/12:main",
            "git push origin :fix/12",
            "git push upstream fix/12",
            "git push origin fix/12 fix/13",
            'git push origin "$BR"',
            "git -c remote.origin.push=refs/heads/fix/12:refs/heads/main push origin fix/12",
            "git --git-dir=/x/.git push origin fix/12",
            "GIT_DIR=/x/.git git push origin fix/12",
            "git -C ~/albion -C . push origin fix/12",
        ):
            self.assertTrue(self.decide(command), command)

    def test_other_places_are_denied(self):
        other = os.path.join(self.home, "albion")
        os.makedirs(other)
        self.git("init", "-q", cwd=other)
        self.git("remote", "add", "origin", "git@github.com:sbgisen/albion.git", cwd=other)
        link = os.path.join(self.home, ".claude/duty/repos/sbgisen/albion")
        os.symlink(other, link)
        self.assertTrue(self.decide("git push -u origin fix/1", other))
        self.assertTrue(self.decide("git push -u origin fix/1", link))

    def test_origin_must_be_the_matching_github_repo(self):
        self.git("remote", "set-url", "origin", "/home/u/albion")
        self.assertTrue(self.decide("git push -u origin fix/1"))
        self.git("remote", "set-url", "origin", "git@github.com:sbgisen/other.git")
        self.assertTrue(self.decide("git push -u origin fix/1"))

    def test_push_redirecting_config_is_denied(self):
        self.git("config", "remote.origin.push", "refs/heads/fix/1:refs/heads/main")
        self.assertTrue(self.decide("git push -u origin fix/1"))

    def test_existing_remote_branch_needs_an_earlier_push_by_duty(self):
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        self.git("update-ref", "refs/remotes/origin/fix/7-theirs", "HEAD")
        self.assertTrue(self.decide("git push origin fix/7-theirs"))
        self.assertIsNone(self.decide("git push -u origin fix/8-mine"))
        self.git("update-ref", "refs/remotes/origin/fix/8-mine", "HEAD")
        self.assertIsNone(self.decide("git push origin fix/8-mine"))

    def test_only_the_locked_duty_session_gets_the_exception(self):
        with mock.patch.dict("os.environ", {"BASH_GUARD_NIGHT": ""}):
            self.assertTrue(self.decide("git push -u origin fix/1"))


if __name__ == "__main__":
    unittest.main()


class WorkerTest(unittest.TestCase):
    def test_only_the_locking_launcher_starts_a_child_at_night(self):
        home = os.path.expanduser("~")
        mounts = [("/", "ext4")]
        for cmd in ("claude -p hi", "systemd-run --user --unit=x -p MemoryMax=1G claude -p hi",
                    "BASH_GUARD_NIGHT=locked claude -p hi", "nohup claude -p hi"):
            self.assertTrue(guard.decide(cmd, home, home, mounts, night=True), cmd)
        self.assertIsNone(guard.decide(
            "~/dotfiles/.local/bin/claude-away-worker.sh toy-1 /tmp /tmp/p.md", home, home, mounts, night=True))
        self.assertIsNone(guard.decide("systemd-run --user --collect -p MemoryMax=8G python3 x.py",
                                       home, home, mounts, night=True))

