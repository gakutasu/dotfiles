#!/usr/bin/env python3
"""PreToolUse guard for Bash, Monitor, Edit, Write, MCP and the worktree tools.

Always:
  deny  a build on the robot side: inside an ssh command line, on a remote
        mount (sshfs and the like), or under a robot mount point (~/*_robot,
        mounted or not); and every way to make a git worktree

In away mode, which a session turns on for itself when it is left to work
unattended (see the away skill; the mode was called night mode before), also:
  deny  `git push`, gh commands that write, nested `claude`, remote agents,
        curl / wget / httpie requests that
        are not GET or HEAD, ssh / scp / rsync to any host not listed in
        NIGHT_SSH_ALLOW, sudo / pkexec, anything but reading on the robot side,
        changes to Claude's own configuration (CONFIG_PATHS), MCP tools that
        are not on the read list (night_mcp), and command lines this hook
        cannot parse

Night mode is switched by a no-op command that this hook intercepts:
  : bash_guard away-on | away-off | status   (night-on / night-off still work)
The command is always denied; the reason carries the answer. A session whose
`: bash_guard status` runs instead of being denied does not have the hook.
A session started with BASH_GUARD_NIGHT=locked in its environment (the duty
session) is in away mode for good: away-off is refused.
A session started with BASH_GUARD_NIGHT=until-user (claude-handoff-notify) is in
away mode until it runs away-off, which it does once the user has answered.

CLAUDE.md states the same rules in prose. This hook is the part that does not
depend on the model following them, which matters when nobody is watching.

It fails open: on any error it prints nothing and exits 0, so a bug here never
blocks a session. It is a guard against mistakes, not against a command built
to get around it.
"""

import functools
import json
import os
import re
import shlex
import subprocess
import sys
import time

STATE_DIR = os.path.expanduser("~/.cache/claude-bash-guard/night")
NIGHT_MAX_IDLE = 24 * 3600
# shlex is quadratic in the length of one token; past this size only the
# coarse check runs, so the hook stays inside its timeout.
MAX_PARSE = 100_000
NIGHT_SSH_ALLOW = {"gakutasu-sb", "localhost", "127.0.0.1", "github.com"}
CONTROL = re.compile(r"^\s*:\s+bash_guard\s+(away-on|away-off|night-on|night-off|status)\s*$")
LOCK_ENV = "BASH_GUARD_NIGHT"
UNTIL_USER = "until-user"
# Claude's own configuration, which an unattended session must not change.
# Skill texts and rules are left out on purpose: the duty session tunes its own.
CONFIG_PATHS = (
    "~/.claude/hooks/", "~/.claude/settings.json", "~/.claude/settings.local.json", "~/.claude/CLAUDE.md",
    "~/dotfiles/.claude/hooks/", "~/dotfiles/.claude/settings.json", "~/dotfiles/.claude/CLAUDE.md",
    "~/dotfiles/.local/bin/claude-duty.sh", "~/dotfiles/.config/systemd/user/",
    "~/.local/bin/claude-duty.sh", "~/.config/systemd/user/", "~/.cache/claude-bash-guard/",
    # The duty session's scripts: pending_review.py is the only way it writes to GitHub.
    "~/dotfiles/.claude/skills/duty/pending_review.py", "~/dotfiles/.claude/skills/duty/watch.py",
    "~/.claude/skills/duty/pending_review.py", "~/.claude/skills/duty/watch.py", "~/.claude/duty/pending.json",
)  # fmt: skip
# Project settings can switch hooks off too.
CONFIG_ANYWHERE = re.compile(r"(^|/)\.claude/settings(\.local)?\.json$")
# Programs that may remove or replace a whole directory of configuration.
DESTRUCTIVE = {"rm", "rmdir", "mv", "unlink", "ln", "chmod", "chown"}
# The first positional argument of these is a script to run, not a file to write.
INTERPRETERS = {"python", "python3", "node", "perl", "ruby", "bash", "sh", "zsh", "dash"}
INTERPRETER_OPTIONS_WITH_ARG = {"-W", "-X"}
COPIERS = {"cp", "install", "rsync"}
# git subcommands that rewrite the working tree without naming a file.
GIT_TREE_WRITE = {
    "stash", "checkout", "switch", "reset", "restore", "pull", "merge", "rebase", "apply", "am",
    "cherry-pick", "revert",
}  # fmt: skip
# claude options that would start a child session without these hooks.
CLAUDE_INFO = {"--version", "-v", "--help", "-h"}
# solidcraft: local CAD, nothing leaves the machine (allowed 2026-12-21).
MCP_ALLOW_PREFIXES = ("mcp__claude-artifacts__", "mcp__solidcraft__")
MCP_READ_VERBS = ("read", "search", "list", "get", "fetch", "find", "describe", "query")

REMOTE_FS = ("fuse.sshfs", "nfs", "nfs4", "cifs", "smb3", "fuse.rclone")
ROBOT_MOUNT = re.compile(r"^[^/]+_robot(/|$)")

SEPARATOR_CHARS = set("();&|")
KEYWORDS = {"if", "then", "else", "elif", "while", "until", "do", "{", "}", "!"}
# Wrapper programs, with the options of each that take a value.
WRAPPERS = {
    "time": (),
    "nice": ("-n",),
    "ionice": ("-c", "-n", "-p"),
    "nohup": (),
    "stdbuf": ("-i", "-o", "-e"),
    "unbuffer": (),
    "command": (),
    "builtin": (),
    "exec": ("-a",),
    "env": ("-u", "-C", "-S"),
    "sudo": ("-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U"),
    "pkexec": ("--user",),
    "timeout": ("-k", "-s"),
    "xargs": ("-I", "-n", "-P", "-d", "-L", "-s", "-E"),
    "sshpass": ("-p", "-f", "-d", "-P"),
    "systemd-run": ("-p", "--property", "-E", "--setenv", "-u", "--unit", "--working-directory",
                    "--slice", "--description", "--uid", "--gid", "--nice", "-M", "--machine",
                    "--on-active", "--on-calendar"),
}
SHELLS = {"bash", "sh", "zsh", "dash"}
BUILD_DIR_OPTIONS = {
    "make": ("-C", "--directory"),
    "gmake": ("-C", "--directory"),
    "ninja": ("-C",),
    "cmake": ("--build",),
    "colcon": ("--base-paths", "--build-base", "--install-base"),
}
COLCON_GLOBAL_OPTIONS = {"--log-base", "--log-level"}
SSH_OPTIONS_WITH_ARG = set("BbcDEeFIiJLlmOoPpQRSWw")
CONTAINER_EXEC_OPTIONS = {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir", "--detach-keys"}
GIT_OPTIONS_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
GIT_READ = {
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree", "remote",
    "blame", "describe", "cat-file", "grep", "shortlog", "reflog",
}  # fmt: skip
GH_OPTIONS_WITH_ARG = {"-R", "--repo", "--hostname"}
# The duty session may push a branch of its own from its private clones.
DUTY_REPOS = "~/.claude/duty/repos/"
DUTY_BRANCHES = os.path.expanduser("~/.cache/claude-bash-guard/duty-branches.json")
PUSH_OPTIONS = {"-u", "--set-upstream", "-v", "--verbose", "-q", "--quiet", "-n", "--dry-run", "--porcelain", "--progress"}
DUTY_BRANCH = re.compile(r"^(feature|fix|hotfix|bugfix|docs|chore|ci|refactor|test)/\w[\w.-]*(/[\w.-]+)*$")
# Settings that send a push somewhere other than the named branch of origin.
PUSH_CONFIG = r"^(remote\.origin\.(push|pushurl|mirror)|push\.(recursesubmodules|followtags|pushoption))$"
GH_READ = {
    "pr": {"list", "view", "diff", "checks", "status", "checkout"},
    "issue": {"list", "view", "status"},
    "repo": {"list", "view", "clone"},
    "run": {"list", "view", "watch", "download"},
    "release": {"list", "view", "download"},
    "workflow": {"list", "view"},
    "label": {"list"},
    "gist": {"list", "view"},
    "cache": {"list"},
    "ruleset": {"list", "view", "check"},
    "project": {"list", "view", "item-list", "field-list"},
    "org": {"list"},
    "extension": {"list"},
    "secret": {"list"},
    "variable": {"list", "get"},
    "auth": {"status"},
}
GH_READ_GROUPS = {"search", "status", "help", "version", "completion"}
GH_API_FIELD_OPTIONS = {"-f", "-F", "--field", "--raw-field", "--input"}
SAFE_METHODS = {"GET", "HEAD"}
CURL_SHORT_WITH_ARG = set("AbcCdDeEFHKmoPQrtTuUwxXyYz")
CURL_SHORT_WRITE = set("dFTK")
CURL_LONG_WRITE = ("--data", "--json", "--form", "--upload-file", "--config")
WGET_WRITE = ("--post-data", "--post-file", "--body-data", "--body-file", "--config")
# curl and wget take any unambiguous abbreviation of a long option.
MIN_ABBREVIATION = 4
WGETRC_WRITE = ("postdata", "postfile", "bodydata", "bodyfile")
HTTPIE = {"http", "https", "xh", "xhs"}
HTTPIE_OPTIONS_WITH_ARG = {
    "-a", "--auth", "-A", "--auth-type", "-o", "--output", "-p", "--print", "-P", "--history-print",
    "--session", "--session-read-only", "--verify", "--cert", "--cert-key", "--cert-key-pass", "--timeout",
    "--pretty", "-s", "--style", "--max-redirects", "--max-headers", "--proxy", "--boundary",
    "--default-scheme", "--format-options", "--response-charset", "--response-mime", "--ssl", "--ciphers",
}  # fmt: skip
# Programs that only read, for the night rule about the robot side.
READ_ONLY = {
    "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "wc", "stat", "file", "tree",
    "du", "df", "diff", "cmp", "pwd", "echo", "printf", "test", "[", "true", "false", ":", "findmnt",
    "realpath", "readlink", "dirname", "basename", "sort", "uniq", "cut", "awk", "jq", "less",
    "md5sum", "sha256sum", "xxd", "hexdump", "date", "which", "type", "cd", "pushd", "popd",
    "source", ".", "export", "for", "case", "esac", "fi", "done", "in",
}  # fmt: skip

HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w.-]*)\1([^\n]*)\n(?:(.*?)\n)?[ \t]*\2[ \t]*(?=\n|$)", re.S)
WORD_SSH = re.compile(r"(?<![\w./-])ssh(?![\w.-])")
WORD_SHELL = re.compile(r"(?<![\w./-])(bash|sh|zsh|dash)(?![\w.-])")
COARSE_BUILD = re.compile(r"(?<![\w./-])(colcon\s+build|catkin\s+build|catkin_make|cmake\s+--build|make|ninja|cbt?)(?![\w.-])")
REMOTE_PATH = re.compile(r"^(?:[^/:@\s]+@)?([^/:\s]+):")

READ_HINT = "読むだけのコマンド（ls、cat、grep、git status など）は通る"
NO_CONFIG = "離席モードでは Claude Code の設定（フック、settings.json、CLAUDE.md、当番の起動と unit、当番のスクリプトと保留レビューの記録）を書き換えない。変えたい時は報告の「ユーザーが決めること」に書く"
NO_WORKTREE = "git worktree は使わない（CLAUDE.md）。必要なら、作る前にユーザーに聞く"


def read_mounts():
    mounts = []
    with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 3:
                mounts.append((parts[1].replace("\\040", " "), parts[2]))
    return mounts


def lexical_side(path, home, mounts):
    if path == home or path.startswith(home + os.sep):
        rel = os.path.relpath(path, home)
        if ROBOT_MOUNT.match(rel):
            return "実機をマウントする場所 (~/%s)" % rel.split(os.sep)[0]
    best = ("", "")
    for target, fstype in mounts:
        if (path == target or path.startswith(target.rstrip("/") + "/")) and len(target) >= len(best[0]):
            best = (target, fstype)
    if best[1] in REMOTE_FS:
        return "リモートのファイルシステム (%s, %s)" % best
    return None


def robot_side(path, home, mounts):
    """Why `path` counts as the robot side, or None."""
    path = os.path.normpath(path)
    # The spelled path is checked first: realpath on an sshfs mount asks the
    # robot, which can hang.
    why = lexical_side(path, home, mounts)
    if why:
        return why
    real = os.path.realpath(path)
    return lexical_side(real, os.path.realpath(home), mounts) if real != path else None


def resolve(path, cwd, home):
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    path = path.replace("${HOME}", home).replace("$HOME", home)
    return os.path.normpath(os.path.join(cwd, path))


def strip_comments(text):
    out = []
    quote = None
    prev = " "
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c == "\\" and i + 1 < n:
            out.append(text[i : i + 2])
            i += 1
        elif c in "'\"":
            quote = c
            out.append(c)
        elif c == "#" and (prev.isspace() or prev in ";&|("):
            end = text.find("\n", i)
            i = n if end < 0 else end
            prev = " "
            continue
        else:
            out.append(c)
        prev = c
        i += 1
    return "".join(out)


def split_heredocs(text):
    """Return the text without heredoc bodies, and (opening line, body) pairs."""
    bodies = []

    def keep_rest(match):
        start = text.rfind("\n", 0, match.start()) + 1
        bodies.append((text[start : match.start()] + match.group(3), match.group(4) or ""))
        return match.group(3)

    return HEREDOC.sub(keep_rest, text), bodies


def simple_commands(text):
    """Yield each simple command as a list of words, and "(" / ")" as such."""
    text = strip_comments(text).replace("\\\n", " ").replace("\n", " ; ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    current = []
    for token in lexer:
        if token and set(token) <= SEPARATOR_CHARS:
            if current:
                yield current
            current = []
            for char in token:
                if char in "()":
                    yield char
        else:
            current.append(token)
    if current:
        yield current


def strip_prefix(words):
    """Drop shell keywords, env assignments and wrapper programs.

    Returns the remaining words and the wrappers that were dropped.
    """
    words = list(words)
    wrappers = []
    while words:
        head = words[0]
        name = os.path.basename(head)
        if head in KEYWORDS or re.match(r"^[A-Za-z_]\w*=", head):
            words.pop(0)
        elif name in WRAPPERS:
            words.pop(0)
            if name == "command" and words and words[0] in ("-v", "-V"):
                return [], wrappers
            wrappers.append(name)
            while words and words[0].startswith("-"):
                if words.pop(0) in WRAPPERS[name] and words:
                    words.pop(0)
            if name == "timeout" and words:
                words.pop(0)
        else:
            break
    return words, wrappers


def positional(args, options_with_arg):
    """Arguments left after dropping options and the values they take."""
    out = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in options_with_arg:
            skip = True
        elif arg.startswith("-"):
            continue
        else:
            out.append(arg)
    return out


def option_values(args, names):
    values = []
    for i, arg in enumerate(args):
        if arg in names and i + 1 < len(args):
            values.append(args[i + 1])
        for name in names:
            if name.startswith("--") and arg.startswith(name + "="):
                values.append(arg[len(name) + 1 :])
            elif not name.startswith("--") and arg.startswith(name) and len(arg) > len(name):
                values.append(arg[len(name) :])
    return values


def is_build(program, args):
    if any(a in ("--help", "-h", "--version") for a in args):
        return False
    if program in ("make", "gmake"):
        return "-v" not in args
    if program in ("ninja", "catkin_make", "cb", "cbt"):
        return True
    if program in ("colcon", "catkin"):
        return positional(args, COLCON_GLOBAL_OPTIONS)[:1] == ["build"]
    if program == "cmake":
        return "--build" in args
    return False


def gh_writes(args):
    rest = positional(args, GH_OPTIONS_WITH_ARG)
    if not rest or any(a in ("--help", "-h", "--version") for a in args):
        return False
    group = rest[0]
    if group in GH_READ_GROUPS:
        return False
    if group == "api":
        if rest[1:2] == ["graphql"]:
            return any("mutation" in a for a in args)
        method = (option_values(args, ("-X", "--method")) or [""])[-1].upper()
        if method:
            return method != "GET"
        return any(a in GH_API_FIELD_OPTIONS or a.startswith("--field=") or a.startswith("--raw-field=") for a in args)
    return not (len(rest) > 1 and rest[1] in GH_READ.get(group, ()))


def without_redirects(words):
    """`words` minus output redirections such as `2>&1` and `>/tmp/log`."""
    out, skip = [], False
    for i, word in enumerate(words):
        if skip:
            skip = False
        elif word and set(word) <= set("<>&|"):
            skip = True
            if out and out[-1].isdigit():
                out.pop()
        else:
            out.append(word)
    return out


def git_out(clone, *args):
    try:
        done = subprocess.run(["git", "-C", clone, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else ("" if done.returncode == 1 else None)


def load_duty_branches(path=None):
    try:
        with open(path or DUTY_BRANCHES) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def duty_push(raw, args, cwd, home, path=None):
    """Whether this `git push` is the duty session pushing a branch of its own.

    Only `git [-C dir]... push [-u|-v|-q|-n...] origin <prefix>/<name>` from a clone under
    DUTY_REPOS whose origin is github.com/<owner>/<repo> passes, and only for a branch that
    origin does not have yet or that this rule let through before.
    """
    if not night_locked() or any(re.match(r"^GIT_\w*=", w) for w in raw):
        return False
    words = without_redirects(args)
    if "push" not in words:
        return False
    head, tail = words[: words.index("push")], words[words.index("push") + 1 :]
    for i in range(0, len(head), 2):
        if head[i] != "-C" or i + 1 >= len(head):
            return False
        cwd = resolve(head[i + 1], cwd, home)
    options = [w for w in tail if w.startswith("-")]
    if any(o not in PUSH_OPTIONS and not re.fullmatch(r"-[uvqn]+", o) for o in options):
        return False
    rest = [w for w in tail if not w.startswith("-")]
    if len(rest) != 2 or rest[0] != "origin" or not DUTY_BRANCH.match(rest[1]) or ".." in rest[1]:
        return False
    branch = rest[1]
    repos = os.path.realpath(home + DUTY_REPOS[1:].rstrip("/"))
    clone = os.path.realpath(cwd)
    parts = os.path.relpath(clone, repos).split(os.sep)
    if len(parts) != 2 or parts[0] in (".", ".."):
        return False
    owner, repo = parts
    url = git_out(clone, "remote", "get-url", "--push", "--all", "origin")
    if not url or not re.fullmatch(r"(git@github\.com:|ssh://git@github\.com/|https://github\.com/)%s/%s(\.git)?\n"
                                    % (re.escape(owner), re.escape(repo)), url):
        return False
    if git_out(clone, "config", "--get-regexp", PUSH_CONFIG) != "":
        return False
    key = "%s/%s:%s" % (owner, repo, branch)
    known = load_duty_branches(path)
    exists = git_out(clone, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/" + branch)
    if exists and key not in known:
        return False
    known[key] = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        os.makedirs(os.path.dirname(path or DUTY_BRANCHES), exist_ok=True)
        with open(path or DUTY_BRANCHES, "w") as f:
            json.dump(known, f, indent=1, sort_keys=True)
    except OSError:
        return False
    return True


def abbreviates(name, options):
    return len(name) >= MIN_ABBREVIATION and any(option.startswith(name) for option in options)


def curl_writes(args):
    i = 0
    while i < len(args):
        arg = args[i]
        following = args[i + 1] if i + 1 < len(args) else ""
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name.startswith(CURL_LONG_WRITE) or abbreviates(name, CURL_LONG_WRITE):
                return True
            if abbreviates(name, ("--request",)) and (value if eq else following).upper() not in SAFE_METHODS:
                return True
        elif arg.startswith("-") and len(arg) > 1:
            for j, letter in enumerate(arg[1:], 2):
                if letter in CURL_SHORT_WRITE:
                    return True
                if letter in CURL_SHORT_WITH_ARG:
                    value = arg[j:]
                    if letter == "X" and (value or following).upper() not in SAFE_METHODS:
                        return True
                    i += 0 if value else 1
                    break
        i += 1
    return False


def wget_writes(args):
    for i, arg in enumerate(args):
        name, eq, value = arg.partition("=")
        value = value if eq else (args[i + 1] if i + 1 < len(args) else "")
        if name.startswith(WGET_WRITE) or abbreviates(name, WGET_WRITE):
            return True
        if abbreviates(name, ("--method",)) and value.upper() not in SAFE_METHODS:
            return True
    for command in option_values(args, ("-e", "--execute")):
        key, _, value = re.sub(r"[-_\s]", "", command.lower()).partition("=")
        if key in WGETRC_WRITE or (key == "method" and value.upper() not in SAFE_METHODS):
            return True
    return False


def httpie_writes(args):
    if any(a in ("--help", "--version") for a in args):
        return False
    if any(a == "--raw" or a.startswith("--raw=") for a in args):
        return True
    rest = positional(args, HTTPIE_OPTIONS_WITH_ARG)
    # Without a method, httpie sends POST when it has data or stdin is not a tty.
    return bool(rest) and rest[0].upper() not in SAFE_METHODS


def ssh_target(args):
    """Return (host, remote command) of an ssh command line."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("-") and len(arg) > 1:
            i += 2 if (len(arg) == 2 and arg[1] in SSH_OPTIONS_WITH_ARG) else 1
        else:
            return arg.rsplit("@", 1)[-1], " ".join(args[i + 1 :])
    return "", ""


def container_command(args):
    """The command line handed to `docker exec` / `podman exec`, or ""."""
    if args[:1] != ["exec"]:
        return ""
    skip = False
    for i, arg in enumerate(args[1:], 1):
        if skip:
            skip = False
        elif arg in CONTAINER_EXEC_OPTIONS:
            skip = True
        elif not arg.startswith("-"):
            return " ".join(args[i + 1 :])
    return ""


def write_targets(words):
    """Files an output redirection in `words` writes to."""
    targets = []
    for i, token in enumerate(words[:-1]):
        if ">" in token and set(token) <= set("<>&|"):
            target = words[i + 1]
            if not (target.isdigit() or target == "/dev/null"):
                targets.append(target)
    return targets


def reads_only(program, args):
    if program == "git":
        rest = positional(args, GIT_OPTIONS_WITH_ARG)
        if rest[:1] == ["branch"]:
            return len(rest) == 1
        return bool(rest) and rest[0] in GIT_READ
    if program == "sed":
        return not any(a.startswith("-i") or a.startswith("--in-place") for a in args)
    if program == "find":
        return not any(a in ("-delete", "-exec", "-execdir", "-ok", "-okdir") for a in args)
    return program in READ_ONLY


def robot_touch(program, args, words, cwd, home, mounts):
    """At night: why this command may change the robot side, or None."""
    paths = [cwd]
    if program == "git":
        paths += [resolve(v, cwd, home) for v in option_values(args, ("-C",))]
    for word in args[:200]:
        if word.startswith("-") and "=" in word:
            word = word.split("=", 1)[1]
        if "/" in word or word.startswith("~"):
            paths.append(resolve(word, cwd, home))
    touched = next((p for p in paths if robot_side(p, home, mounts)), None)
    if not touched:
        return None
    for target in write_targets(words):
        if robot_side(resolve(target, cwd, home), home, mounts):
            return "離席モードでは実機側のファイルを書き換えない: %s" % target
    if reads_only(program, args):
        return None
    return "離席モードでは、実機側 (%s) で書き換えうるコマンドを実行しない。%s: %s" % (
        touched,
        READ_HINT,
        " ".join(words)[:120],
    )


@functools.lru_cache(maxsize=8)
def config_entries(home):
    entries = set()
    for entry in CONFIG_PATHS:
        path = home + entry[1:].rstrip("/")
        entries.add((path, entry.endswith("/")))
        entries.add((os.path.realpath(path), entry.endswith("/")))
    return entries


def config_file(path, home, mounts, ancestors=False):
    """Whether `path` is (or, with `ancestors`, contains) Claude's own configuration."""
    path = os.path.normpath(path)
    # realpath on the robot side can hang, and nothing there is configuration.
    if lexical_side(path, home, mounts):
        return False
    entries = config_entries(home)
    for candidate in {path, os.path.realpath(path)}:
        if CONFIG_ANYWHERE.search(candidate):
            return True
        for entry, is_dir in entries:
            if candidate == entry or (is_dir and candidate.startswith(entry + "/")):
                return True
            if ancestors and entry.startswith(candidate.rstrip("/") + "/"):
                return True
    return False


def drop_script(program, args):
    """The arguments without the script or inline code the interpreter runs."""
    skip = False
    for i, arg in enumerate(args):
        if skip:
            skip = False
        elif arg in INTERPRETER_OPTIONS_WITH_ARG:
            skip = True
        elif arg in ("-c", "-m", "-e") or (program in ("perl", "ruby") and re.match(r"^-[a-zA-Z]*e$", arg)):
            return args[:i] + args[i + 2 :]
        elif not arg.startswith("-"):
            return args[:i] + args[i + 1 :]
    return args


def extracts(program, args):
    if program == "unzip":
        return True
    first = args[0] if args else ""
    return any(a in ("-x", "--extract", "--get") for a in args) or (
        not first.startswith("--") and "x" in first.lstrip("-")
    )


def config_touch(program, args, words, cwd, home, mounts):
    """At night: why this command may change Claude's own configuration, or None."""
    for target in write_targets(words):
        if config_file(resolve(target, cwd, home), home, mounts):
            return "%s: %s" % (NO_CONFIG, target)
    if reads_only(program, args):
        return None
    ancestors = program in DESTRUCTIVE
    if program in INTERPRETERS:
        args = drop_script(program, args)
    elif program in COPIERS:
        # A copy into a directory replaces the files of the same name in it.
        args = option_values(args, ("-t", "--target-directory")) or positional(args, ())[-1:]
        ancestors = True
    elif program in ("tar", "unzip", "patch"):
        if program == "tar" and not extracts(program, args):
            return None
        names = {"tar": ("-C", "--directory"), "unzip": ("-d",), "patch": ("-d", "--directory")}[program]
        args = option_values(args, names) or ["."]
        ancestors = True
    elif program == "git":
        cwd = ([cwd] + [resolve(v, cwd, home) for v in option_values(args, ("-C",))])[-1]
        rest = positional(args, GIT_OPTIONS_WITH_ARG)
        if (
            rest[:1]
            and rest[0] in GIT_TREE_WRITE
            and rest[:2] not in (["stash", "list"], ["stash", "show"])
            and config_file(cwd, home, mounts, ancestors=True)
        ):
            return "%s。このリポジトリでは作業ツリーを書き換える git コマンドを実行しない: %s" % (NO_CONFIG, " ".join(words)[:120])
    for word in args[:200]:
        if word.startswith("-"):
            if "=" not in word:
                continue
            word = word.split("=", 1)[1]
        if word and config_file(resolve(word, cwd, home), home, mounts, ancestors):
            return "%s: %s" % (NO_CONFIG, " ".join(words)[:120])
    return None


class Walk:
    """Working-directory tracking across cd, pushd / popd and subshells."""

    def __init__(self, cwd, home):
        self.cwd, self.home = cwd, home
        self.previous = cwd
        self.pushed = []
        self.subshells = []

    def move(self, target):
        self.previous, self.cwd = self.cwd, target

    def step(self, program, args):
        target = positional(args, ())[:1]
        if program == "cd":
            if args[:1] == ["-"]:
                self.move(self.previous)
            elif not target:
                self.move(self.home)
            else:
                self.move(resolve(target[0], self.cwd, self.home))
        elif program == "pushd" and target:
            self.pushed.append(self.cwd)
            self.move(resolve(target[0], self.cwd, self.home))
        elif program == "popd" and self.pushed:
            self.move(self.pushed.pop())

    def paren(self, char):
        if char == "(":
            self.subshells.append((self.cwd, self.previous, list(self.pushed)))
        elif self.subshells:
            self.cwd, self.previous, self.pushed = self.subshells.pop()


def inspect(text, cwd, home, mounts, night=False, remote=None, depth=0):
    """Yield a reason for every rule the command line trips."""
    if depth > 4:
        return
    text, heredocs = split_heredocs(text)
    for opener, body in heredocs:
        if WORD_SSH.search(opener):
            yield from inspect(body, cwd, home, mounts, night, "ssh 先", depth + 1)
        elif WORD_SHELL.search(opener):
            yield from inspect(body, cwd, home, mounts, night, remote, depth + 1)

    walk = Walk(cwd, home)
    for raw in simple_commands(text):
        if raw in ("(", ")"):
            walk.paren(raw)
            continue
        words, wrappers = strip_prefix(raw)
        if night and ("sudo" in wrappers or "pkexec" in wrappers):
            yield "離席モードでは root 権限のコマンドを実行しない: %s" % " ".join(raw)[:120]
        if not words:
            continue
        program, args = os.path.basename(words[0]), words[1:]

        if program in ("cd", "pushd", "popd"):
            if not remote:
                walk.step(program, args)
        elif program in SHELLS:
            for i, arg in enumerate(args):
                if re.match(r"^-[a-zA-Z]*c$", arg) and i + 1 < len(args):
                    yield from inspect(args[i + 1], walk.cwd, home, mounts, night, remote, depth + 1)
                    break
        elif program == "eval":
            yield from inspect(" ".join(args), walk.cwd, home, mounts, night, remote, depth + 1)
        elif program == "ssh":
            if "-G" in args or "-V" in args:
                continue
            host, command = ssh_target(args)
            if night and host not in NIGHT_SSH_ALLOW:
                yield "離席モードでは %s に ssh しない（通すのは %s だけ）" % (host, ", ".join(sorted(NIGHT_SSH_ALLOW)))
            if command:
                yield from inspect(command, walk.cwd, home, mounts, night, "ssh 先", depth + 1)
        elif program in ("scp", "rsync", "sftp"):
            hosts = {m.group(1) for m in map(REMOTE_PATH.match, args) if m}
            blocked = sorted(hosts - NIGHT_SSH_ALLOW)
            if night and blocked:
                yield "離席モードでは %s へ %s しない" % (", ".join(blocked), program)
        elif program in ("docker", "podman") and remote:
            command = container_command(args)
            if command:
                yield from inspect(command, walk.cwd, home, mounts, night, remote, depth + 1)
        elif is_build(program, args):
            if remote:
                yield "ビルドは %s では実行しない: %s" % (remote, " ".join(words)[:120])
                continue
            options = BUILD_DIR_OPTIONS.get(program, ())
            for directory in [walk.cwd] + [resolve(v, walk.cwd, home) for v in option_values(args, options)]:
                why = robot_side(directory, home, mounts)
                if why:
                    yield "ビルドは実機側では実行しない。%s: %s" % (why, directory)
                    break
            continue
        elif program == "git":
            rest = positional(args, GIT_OPTIONS_WITH_ARG)
            if rest[:2] == ["worktree", "add"]:
                yield NO_WORKTREE
            elif night and rest[:1] == ["push"] and (remote or not duty_push(raw, args, walk.cwd, home)):
                yield (
                    "離席モードでは git push しない（当番だけは、自分の clone %s から "
                    "`git push -u origin <fix/ などの接頭辞>/<名前>` で自分のブランチを push できる）。"
                    "報告の「ユーザーが決めること」に書く: %s" % (DUTY_REPOS, " ".join(words)[:120])
                )
        elif program in ("curl", "wget") or program in HTTPIE:
            writes = {"curl": curl_writes, "wget": wget_writes}.get(program, httpie_writes)
            if night and writes(args):
                hint = "メソッドを `%s GET <URL>` と明示すれば通る。" % program if program in HTTPIE else ""
                yield "離席モードでは %s で外へ書き込まない（GET と HEAD は通る）。%s報告の「ユーザーが決めること」に書く: %s" % (
                    program,
                    hint,
                    " ".join(words)[:120],
                )
        elif program == "claude":
            # Parallel unattended work goes through claude-away-worker.sh, which locks the
            # child in away mode (BASH_GUARD_NIGHT=locked); a bare nested claude is not locked.
            if night and not (args and set(args) <= CLAUDE_INFO):
                yield "離席モードでは claude を入れ子で起動しない（子のセッションは離席モードにならない）: %s" % " ".join(words)[:120]
        elif program == "gh":
            if night and gh_writes(args):
                yield "離席モードでは書き込む gh コマンドを実行しない。報告の「ユーザーが決めること」に書く: gh %s" % " ".join(
                    args[:3]
                )

        if night and not remote:
            why = robot_touch(program, args, words, walk.cwd, home, mounts)
            if why:
                yield why
            why = config_touch(program, args, words, walk.cwd, home, mounts)
            if why:
                yield why


def coarse(text, cwd, home, mounts, night=False):
    """Check for a command line that is not parsed."""
    if COARSE_BUILD.search(text) and (WORD_SSH.search(text) or "_robot" in text or robot_side(cwd, home, mounts)):
        yield "ビルドは実機側では実行しない（コマンドを解析できなかったので、文字列で判定した）"
    if night:
        yield "離席モードでは、解析できないコマンドを実行しない。引用符の対応を直すか、短く分けて書き直す"


def decide(command, cwd, home=None, mounts=None, night=False):
    """Return the reason to deny a Bash command line, or None."""
    home = home or os.path.expanduser("~")
    mounts = read_mounts() if mounts is None else mounts
    found = []
    if len(command) > MAX_PARSE:
        found.extend(coarse(command, cwd, home, mounts, night))
    else:
        try:
            for reason in inspect(command, cwd, home, mounts, night):
                found.append(reason)
        except ValueError:
            found.extend(coarse(command, cwd, home, mounts, night))
    return found[0] if found else None


def decide_edit(path, cwd, home=None, mounts=None, night=False):
    """Return the reason to deny an edit of `path`, or None."""
    if not night or not path:
        return None
    home = home or os.path.expanduser("~")
    mounts = read_mounts() if mounts is None else mounts
    full = resolve(path, cwd, home)
    why = robot_side(full, home, mounts)
    if why:
        return "離席モードでは実機側のファイルを書き換えない。%s: %s" % (why, path)
    if config_file(full, home, mounts):
        return "%s: %s" % (NO_CONFIG, path)
    return None


def night_mcp(tool):
    """At night: the reason to deny an MCP tool, or None."""
    if tool.startswith(MCP_ALLOW_PREFIXES):
        return None
    name = tool.rsplit("__", 1)[-1]
    if name.lower().startswith(MCP_READ_VERBS):
        return None
    return "離席モードでは、読むだけの MCP ツール（名前が %s で始まるもの）とタスクボード以外を使わない: %s" % (
        " / ".join(MCP_READ_VERBS),
        tool,
    )


def flag_path(session_id, state_dir=None):
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")
    return os.path.join(state_dir or STATE_DIR, name)


def night_locked(env=None):
    return (os.environ if env is None else env).get(LOCK_ENV) == "locked"


def until_user(env=None):
    return (os.environ if env is None else env).get(LOCK_ENV) == UNTIL_USER


def night_mode(session_id, state_dir=None, now=None, touch=False, env=None):
    """Whether away mode is on. It lapses after a day without a tool call."""
    if night_locked(env):
        return True
    path = flag_path(session_id, state_dir)
    if until_user(env) and not os.path.exists(path + ".released"):
        return True
    try:
        active = (now or time.time()) - os.path.getmtime(path) < NIGHT_MAX_IDLE
        if active and touch:
            os.utime(path, None)
    except OSError:
        return False
    return active


def control(action, data, state_dir=None, env=None):
    """Switch or report away mode. Returns the text to hand back."""
    session_id = data.get("session_id") or ""
    path = flag_path(session_id, state_dir)
    locked = night_locked(env)
    note = ""
    try:
        if action in ("away-on", "night-on"):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(str(int(time.time())))
        elif action in ("away-off", "night-off"):
            if locked:
                note = "このセッションは離席モードに固定されている（%s=locked）。切れない。" % LOCK_ENV
            elif data.get("agent_id"):
                note = "サブエージェントからは切れない。"
            else:
                if until_user(env):
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    open(path + ".released", "w", encoding="utf-8").close()
                if os.path.exists(path):
                    os.remove(path)
    except OSError as error:
        note = "切り替えに失敗した: %s。" % error
    cwd = data.get("cwd") or os.getcwd()
    side = "robot side" if robot_side(cwd, os.path.expanduser("~"), read_mounts()) else "local"
    return "制御コマンドを受け取った（実行はしない）。%saway mode: %s, permission mode: %s, cwd: %s" % (
        note,
        ("on (locked)" if locked else "on") if night_mode(session_id, state_dir, env=env) else "off",
        data.get("permission_mode") or "unknown",
        side,
    )


def sloppy_control(command):
    """A control command that is not on its own, which would run as a no-op."""
    if "bash_guard" not in command or len(command) > MAX_PARSE:
        return False
    try:
        for words in simple_commands(split_heredocs(command)[0]):
            if words[:2] == [":", "bash_guard"] or words[:1] == [":bash_guard"]:
                return True
    except ValueError:
        pass
    return False


def reason_for(data):
    tool = data.get("tool_name")
    tool_input = data.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    cwd = data.get("cwd") or os.getcwd()
    session_id = data.get("session_id") or ""
    if tool in ("Bash", "Monitor"):
        command = tool_input.get("command") or ""
        match = CONTROL.match(command)
        if match:
            return control(match.group(1), data)
        if sloppy_control(command):
            return "bash_guard の制御コマンドは、ほかのコマンドやコメントを付けず、単独で実行する（例: `: bash_guard status`）"
        return decide(command, cwd, night=night_mode(session_id, touch=True))
    if tool in ("Edit", "Write", "NotebookEdit"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        return decide_edit(path, cwd, night=night_mode(session_id, touch=True))
    if isinstance(tool, str) and tool.startswith("mcp__"):
        return night_mcp(tool) if night_mode(session_id, touch=True) else None
    if tool in ("Agent", "Task") and tool_input.get("isolation") == "remote":
        if night_mode(session_id, touch=True):
            return "離席モードではクラウドのエージェント（isolation: remote）を起動しない。このフックが効かない"
        return None
    if tool == "EnterWorktree" or (tool in ("Agent", "Task") and tool_input.get("isolation") == "worktree"):
        return NO_WORKTREE
    return None


def main():
    try:
        reason = reason_for(json.loads(sys.stdin.buffer.read().decode("utf-8", "replace")))
        if reason:
            json.dump(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": "[bash_guard] " + reason,
                    }
                },
                sys.stdout,
            )
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
