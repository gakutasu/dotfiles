import importlib.util
import io
import json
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


class FlagTest(unittest.TestCase):
    def test_control_switches_one_session(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(guard.night_mode("s1", d))
            self.assertIn("night mode: on", guard.control("night-on", {"session_id": "s1"}, d))
            self.assertTrue(guard.night_mode("s1", d))
            self.assertFalse(guard.night_mode("s2", d))
            self.assertIn("night mode: on", guard.control("status", {"session_id": "s1", "permission_mode": "auto"}, d))
            self.assertIn("permission mode: auto", guard.control("status", {"session_id": "s1", "permission_mode": "auto"}, d))
            self.assertIn("night mode: off", guard.control("night-off", {"session_id": "s1"}, d))
            self.assertFalse(guard.night_mode("s1", d))

    def test_subagent_cannot_switch_off(self):
        with tempfile.TemporaryDirectory() as d:
            guard.control("night-on", {"session_id": "s1"}, d)
            answer = guard.control("night-off", {"session_id": "s1", "agent_id": "a"}, d)
            self.assertIn("night mode: on", answer)
            self.assertIn("サブエージェント", answer)

    def test_failed_switch_is_reported(self):
        answer = guard.control("night-on", {"session_id": "s1"}, "/proc/1/nope")
        self.assertIn("失敗", answer)
        self.assertIn("night mode: off", answer)

    def test_flag_lapses_after_a_day_without_use(self):
        with tempfile.TemporaryDirectory() as d:
            guard.control("night-on", {"session_id": "s1"}, d)
            later = time.time() + guard.NIGHT_MAX_IDLE + 1
            self.assertFalse(guard.night_mode("s1", d, now=later))
            self.assertTrue(guard.night_mode("s1", d, now=later - 10, touch=True))


class MainTest(unittest.TestCase):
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
            self.assertIn("night mode: on", self.bash(": bash_guard night-on")[1])
            self.assertIn("deny", self.bash("git push")[1])
            self.assertIn("deny", self.call("Monitor", {"command": "git push"})[1])
            self.assertEqual(self.bash("git push", session="other"), (0, ""))
            self.assertIn("deny", self.call("Edit", {"file_path": "~/x_robot/a"})[1])
            self.assertIn("night mode: on", self.bash(": bash_guard night-off", agent_id="a")[1])
            self.assertIn("night mode: off", self.bash(": bash_guard night-off")[1])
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

    def test_bad_input_fails_open(self):
        self.assertEqual(self.call("Read", {}), (0, ""))
        self.assertEqual(self.call("Bash", "not a dict"), (0, ""))
        self.assertEqual(self.run_main("not json"), (0, ""))
        self.assertEqual(self.run_main(b"\xff\xfe"), (0, ""))


if __name__ == "__main__":
    unittest.main()
