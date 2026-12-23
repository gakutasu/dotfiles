#!/usr/bin/env python3
"""PreToolUse guard for Bash, Monitor, Edit, Write, MCP and the worktree tools.

It also watches PostToolUse (AskUserQuestion) and UserPromptSubmit, to see the
user answer a session that waits for them (below).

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
        are not on the read list (night_mcp), tmux commands that type into a
        pane (send-keys, paste-buffer and the like; typed text counts as the
        user's), and command lines this hook cannot parse

Night mode is switched by a no-op command that this hook intercepts:
  : bash_guard away-on | away-off | status   (night-on / night-off still work)
The command is always denied; the reason carries the answer. A session whose
`: bash_guard status` runs instead of being denied does not have the hook.
A session started with BASH_GUARD_NIGHT=locked in its environment (the patrol
session) is in away mode for good: away-off is refused. It may run
pending_review.py only to show or delete a pending review, not to create one.

A session that waits for the user is in away mode until the user acts, whatever
its environment, in tmux or resumed in VS Code. claude-handoff-notify marks it:
it picks the session id, creates UNTIL_DIR/<id> and starts
`claude --session-id <id>` (BASH_GUARD_NIGHT=until-user still works). away-off
is refused there; only this hook releases it (writes <id>.released), on
  PostToolUse of AskUserQuestion with answers, once the transcript shows the
    call and the model did not fill the answers in itself; Claude Code writes the
    call only after this event, so its id waits in <id>.pending like a prompt
  UserPromptSubmit after the first one (the first is notify's own prompt); the
    prompt id is kept in <id>.pending and counts once the transcript shows the
    prompt came from a person (origin human), since scheduled wakeups, task
    notifications and messages from other sessions fire UserPromptSubmit too
Only such a session may push a branch it made itself in a local clone
(patrol_push); it may make one only from a clean clone on its default branch,
and may not stash, reset, clean, restore or switch away (session_git). It may
open a draft pull request for a branch it pushed that way (draft_pr), and may
build only under AUTO_DIR, where claude-handoff-notify clones for it.
Released sessions older than UNTIL_MAX_AGE are removed from UNTIL_DIR, at most
once per CLEAN_EVERY; a session not released keeps its file, since removing it
would release it. For these two events the hook prints nothing.

CLAUDE.md states the same rules in prose. This hook is the part that does not
depend on the model following them, which matters when nobody is watching.

It fails open: on any error it prints nothing and exits 0, so a bug here never
blocks a session. It is a guard against mistakes, not against a command built
to get around it.
"""

from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterator
from collections.abc import Mapping
import fcntl
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import time

STATE_DIR = os.path.expanduser('~/.cache/claude-bash-guard/night')
NIGHT_MAX_IDLE = 24 * 3600
UNTIL_DIR = os.path.expanduser('~/.cache/claude-bash-guard/until-user')
UNTIL_MAX_AGE = 7 * 24 * 3600
CLEAN_EVERY = 3600
# Only the end of the transcript is searched for a prompt or a question.
TRANSCRIPT_TAIL = 8 << 20
PENDING_MAX = 20
# A faked prompt in the transcript would release a session that waits for the user.
TRANSCRIPT = re.compile(r'(^|/)\.claude/projects/[^/]+/[^/]+\.jsonl$')
PATROL_REVIEW_READ = {'show', 'delete'}
# Set from the hook input, for patrol_push and session_git.
SESSION_ID = ''
# Set by decide(): the whole command line, and the deadline its git commands share.
COMMAND_TEXT = ''
DEADLINE = None
# shlex is quadratic in the length of one token; past this size only the
# coarse check runs, so the hook stays inside its timeout.
MAX_PARSE = 100_000
NIGHT_SSH_ALLOW = {'gakutasu-sb', 'localhost', '127.0.0.1', 'github.com'}
CONTROL = re.compile(r'^\s*:\s+bash_guard\s+(away-on|away-off|night-on|night-off|status)\s*$')
LOCK_ENV = 'BASH_GUARD_NIGHT'
UNTIL_USER = 'until-user'
# Claude's own configuration, which an unattended session must not change.
# Skill texts and rules are left out on purpose: the patrol session tunes its own.
CONFIG_PATHS = (
    '~/.claude/hooks/',
    '~/.claude/settings.json',
    '~/.claude/settings.local.json',
    '~/.claude/CLAUDE.md',
    '~/dotfiles/.claude/hooks/',
    '~/dotfiles/.claude/settings.json',
    '~/dotfiles/.claude/CLAUDE.md',
    '~/dotfiles/.local/bin/claude-patrol.sh',
    '~/dotfiles/.config/systemd/user/',
    '~/.local/bin/claude-patrol.sh',
    '~/.config/systemd/user/',
    '~/.cache/claude-bash-guard/',
    # The patrol session's scripts: pending_review.py is the only way it writes to GitHub.
    '~/dotfiles/.claude/skills/patrol/pending_review.py',
    '~/dotfiles/.claude/skills/patrol/watch.py',
    '~/.claude/skills/patrol/pending_review.py',
    '~/.claude/skills/patrol/watch.py',
    '~/.claude/patrol/pending.json',
    # What starts and marks a session that waits for the user.
    '~/.local/bin/claude-handoff-notify',
    '~/.local/bin/claude-handoff-open',
    '~/dotfiles/.local/bin/claude-handoff-notify',
    '~/dotfiles/.local/bin/claude-handoff-open',
    '~/dotfiles/userscripts/',
    '~/.config/claude-handoff/',
    '~/.claude/handoff/',
)  # fmt: skip
# Project settings can switch hooks off too.
CONFIG_ANYWHERE = re.compile(r'(^|/)\.claude/settings(\.local)?\.json$')
# Programs that may remove or replace a whole directory of configuration.
DESTRUCTIVE = {'rm', 'rmdir', 'mv', 'unlink', 'ln', 'chmod', 'chown'}
# The first positional argument of these is a script to run, not a file to write.
INTERPRETERS = {'python', 'python3', 'node', 'perl', 'ruby', 'bash', 'sh', 'zsh', 'dash'}
INTERPRETER_OPTIONS_WITH_ARG = {'-W', '-X'}
COPIERS = {'cp', 'install', 'rsync'}
# git subcommands that rewrite the working tree without naming a file.
GIT_TREE_WRITE = {
    'stash',
    'checkout',
    'switch',
    'reset',
    'restore',
    'pull',
    'merge',
    'rebase',
    'apply',
    'am',
    'cherry-pick',
    'revert',
}  # fmt: skip
# claude options that would start a child session without these hooks.
CLAUDE_INFO = {'--version', '-v', '--help', '-h'}
# solidcraft: local CAD, nothing leaves the machine (allowed 2026-12-21).
MCP_ALLOW_PREFIXES = ('mcp__claude-artifacts__', 'mcp__solidcraft__')
MCP_READ_VERBS = ('read', 'search', 'list', 'get', 'fetch', 'find', 'describe', 'query')

REMOTE_FS = ('fuse.sshfs', 'nfs', 'nfs4', 'cifs', 'smb3', 'fuse.rclone')
ROBOT_MOUNT = re.compile(r'^[^/]+_robot(/|$)')

SEPARATOR_CHARS = set('();&|')
KEYWORDS = {'if', 'then', 'else', 'elif', 'while', 'until', 'do', '{', '}', '!'}
# Wrapper programs, with the options of each that take a value.
WRAPPERS = {
    'time': (),
    'nice': ('-n',),
    'ionice': ('-c', '-n', '-p'),
    'nohup': (),
    'stdbuf': ('-i', '-o', '-e'),
    'unbuffer': (),
    'command': (),
    'builtin': (),
    'exec': ('-a',),
    'env': ('-u', '-C', '-S'),
    'sudo': ('-u', '-g', '-C', '-D', '-h', '-p', '-r', '-t', '-T', '-U'),
    'pkexec': ('--user',),
    'timeout': ('-k', '-s'),
    'xargs': ('-I', '-n', '-P', '-d', '-L', '-s', '-E'),
    'sshpass': ('-p', '-f', '-d', '-P'),
    'systemd-run': ('-p', '--property', '-E', '--setenv', '-u', '--unit', '--working-directory', '--slice',
                    '--description', '--uid', '--gid', '--nice', '-M', '--machine', '--on-active', '--on-calendar'),
}
SHELLS = {'bash', 'sh', 'zsh', 'dash'}
BUILD_DIR_OPTIONS = {
    'make': ('-C', '--directory'),
    'gmake': ('-C', '--directory'),
    'ninja': ('-C',),
    'cmake': ('--build',),
    'colcon': ('--base-paths', '--build-base', '--install-base'),
}
COLCON_GLOBAL_OPTIONS = {'--log-base', '--log-level'}
SSH_OPTIONS_WITH_ARG = set('BbcDEeFIiJLlmOoPpQRSWw')
CONTAINER_EXEC_OPTIONS = {'-e', '--env', '--env-file', '-u', '--user', '-w', '--workdir', '--detach-keys'}
GIT_OPTIONS_WITH_ARG = {'-C', '-c', '--git-dir', '--work-tree', '--namespace', '--exec-path'}
GIT_READ = {
    'status',
    'log',
    'diff',
    'show',
    'rev-parse',
    'ls-files',
    'ls-tree',
    'remote',
    'blame',
    'describe',
    'cat-file',
    'grep',
    'shortlog',
    'reflog',
}  # fmt: skip
GH_OPTIONS_WITH_ARG = {'-R', '--repo', '--hostname'}
# tmux commands that type into a pane. tmux takes any unambiguous prefix of a name.
TMUX_INPUT = ('send-keys', 'paste-buffer', 'load-buffer', 'set-buffer')
TMUX_INPUT_ALIASES = {'send', 'pasteb', 'loadb', 'setb'}
TMUX_OTHER_ALIASES = {'set'}
TMUX_GLOBAL_WITH_ARG = set('cfLST')
# A session the patrol started (one that waits for the user) may push only a branch it made itself in that
# clone: {session: {clone realpath: {branch: {"created": ts, "pushed": ts}}}}. Under ~/.cache/claude-bash-guard/,
# which CONFIG_PATHS keeps away from unattended sessions.
SESSION_BRANCHES = os.path.expanduser('~/.cache/claude-bash-guard/session-branches.json')
SESSION_BRANCHES_MAX_AGE = 30 * 24 * 3600
PUSH_OPTIONS = {
    '-u', '--set-upstream', '-v', '--verbose', '-q', '--quiet', '-n', '--dry-run', '--porcelain', '--progress'
}
# The hook gets 5 s (settings.json); past that Claude Code runs the command anyway.
PUSH_BUDGET = 3.5
# Where claude-handoff-notify makes a workspace per issue, the only place such a session builds.
AUTO_DIR = '~/work/auto'
PR_OWNERS = ('gakutasu', 'sbgisen', 'sbgisen-confidential')
# The only options of `gh pr create` in such a session: {spelling: name}. No reviewer, label or --web.
PR_OPTIONS = {
    '-t': 'title',
    '--title': 'title',
    '-b': 'body',
    '--body': 'body',
    '-F': 'body-file',
    '--body-file': 'body-file',
    '-B': 'base',
    '--base': 'base',
    '-H': 'head',
    '--head': 'head',
    '-R': 'repo',
    '--repo': 'repo'
}
# Variables that can point gh at another repository, host or account.
GH_ENV = re.compile(r"(?:^|[\s;&|(`'\"])(?:GH_|GITHUB_)\w*=")
PATROL_BRANCH = re.compile(r'^(feature|fix|hotfix|bugfix|docs|chore|ci|refactor|test)/\w[\w.-]*(/[\w.-]+)*$')
# Variables that can point git at another repository or config (GIT_DIR, GIT_CONFIG_COUNT, ...), anywhere in the line.
GIT_ENV = re.compile(r"(?:^|[\s;&|(`'\"])(?:(?:export|declare|typeset|readonly|local)\s|GIT_\w*=)")
# git commands a session that waits for the user may not run in the user's clone, and those checked first.
SESSION_GIT_DENY = {'stash', 'reset', 'clean', 'restore'}
SESSION_GIT_CHECK = SESSION_GIT_DENY | {'switch', 'checkout', 'branch'}
SWITCH_OPTIONS = {'-q', '--quiet', '-t', '--track', '--no-track', '--no-guess'}
BRANCH_LIST_OPTIONS = {
    '-l',
    '--list',
    '-a',
    '--all',
    '-r',
    '--remotes',
    '-v',
    '-vv',
    '--verbose',
    '--show-current',
    '--contains',
    '--no-contains',
    '--merged',
    '--no-merged',
    '--points-at',
    '--sort',
    '--format',
    '--column',
    '--no-column',
    '-i',
    '--ignore-case',
    '--omit-empty',
}  # fmt: skip
BRANCH_LIST_PREFIXES = ('--contains=', '--no-contains=', '--merged=', '--no-merged=', '--points-at=', '--sort=',
                        '--format=', '--column=')
NO_SESSION_GIT = ('ユーザーの返事を待つ裏のセッションでは、ユーザーの clone の作業ツリーとブランチを動かさない'
                  '（stash、reset、clean、restore、ブランチの切り替え・改名・削除）。'
                  '直すのは、clone がきれいな時に自分で切ったブランチの上だけ: %s')
CLONE_BUSY = 'clone が作業中なので、直し方の案だけにする（%s）: %s'
# Settings that send a push somewhere other than the named branch of origin.
PUSH_CONFIG = r'^(remote\.origin\.(push|pushurl|mirror)|push\.(recursesubmodules|followtags|pushoption))$'
GH_READ = {
    'pr': {'list', 'view', 'diff', 'checks', 'status', 'checkout'},
    'issue': {'list', 'view', 'status'},
    'repo': {'list', 'view', 'clone'},
    'run': {'list', 'view', 'watch', 'download'},
    'release': {'list', 'view', 'download'},
    'workflow': {'list', 'view'},
    'label': {'list'},
    'gist': {'list', 'view'},
    'cache': {'list'},
    'ruleset': {'list', 'view', 'check'},
    'project': {'list', 'view', 'item-list', 'field-list'},
    'org': {'list'},
    'extension': {'list'},
    'secret': {'list'},
    'variable': {'list', 'get'},
    'auth': {'status'},
}
GH_READ_GROUPS = {'search', 'status', 'help', 'version', 'completion'}
GH_API_FIELD_OPTIONS = {'-f', '-F', '--field', '--raw-field', '--input'}
SAFE_METHODS = {'GET', 'HEAD'}
CURL_SHORT_WITH_ARG = set('AbcCdDeEFHKmoPQrtTuUwxXyYz')  # pragma: allowlist secret
CURL_SHORT_WRITE = set('dFTK')
CURL_LONG_WRITE = ('--data', '--json', '--form', '--upload-file', '--config')
WGET_WRITE = ('--post-data', '--post-file', '--body-data', '--body-file', '--config')
# curl and wget take any unambiguous abbreviation of a long option.
MIN_ABBREVIATION = 4
WGETRC_WRITE = ('postdata', 'postfile', 'bodydata', 'bodyfile')
HTTPIE = {'http', 'https', 'xh', 'xhs'}
HTTPIE_OPTIONS_WITH_ARG = {
    '-a',
    '--auth',
    '-A',
    '--auth-type',
    '-o',
    '--output',
    '-p',
    '--print',
    '-P',
    '--history-print',
    '--session',
    '--session-read-only',
    '--verify',
    '--cert',
    '--cert-key',
    '--cert-key-pass',
    '--timeout',
    '--pretty',
    '-s',
    '--style',
    '--max-redirects',
    '--max-headers',
    '--proxy',
    '--boundary',
    '--default-scheme',
    '--format-options',
    '--response-charset',
    '--response-mime',
    '--ssl',
    '--ciphers',
}  # fmt: skip
# Programs that only read, for the night rule about the robot side.
READ_ONLY = {
    'ls',
    'cat',
    'head',
    'tail',
    'grep',
    'egrep',
    'fgrep',
    'rg',
    'ag',
    'wc',
    'stat',
    'file',
    'tree',
    'du',
    'df',
    'diff',
    'cmp',
    'pwd',
    'echo',
    'printf',
    'test',
    '[',
    'true',
    'false',
    ':',
    'findmnt',
    'realpath',
    'readlink',
    'dirname',
    'basename',
    'sort',
    'uniq',
    'cut',
    'awk',
    'jq',
    'less',
    'md5sum',
    'sha256sum',
    'xxd',
    'hexdump',
    'date',
    'which',
    'type',
    'cd',
    'pushd',
    'popd',
    'source',
    '.',
    'export',
    'for',
    'case',
    'esac',
    'fi',
    'done',
    'in',
}  # fmt: skip

HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w.-]*)\1([^\n]*)\n(?:(.*?)\n)?[ \t]*\2[ \t]*(?=\n|$)", re.S)
WORD_SSH = re.compile(r'(?<![\w./-])ssh(?![\w.-])')
WORD_SHELL = re.compile(r'(?<![\w./-])(bash|sh|zsh|dash)(?![\w.-])')
COARSE_BUILD = re.compile(
    r'(?<![\w./-])(colcon\s+build|catkin\s+build|catkin_make|cmake\s+--build|make|ninja|cbt?)(?![\w.-])')
REMOTE_PATH = re.compile(r'^(?:[^/:@\s]+@)?([^/:\s]+):')

READ_HINT = '読むだけのコマンド（ls、cat、grep、git status など）は通る'
NO_CONFIG = ('離席モードでは Claude Code の設定（フック、settings.json、CLAUDE.md、パトロールの起動と unit、'
             'パトロールのスクリプトと保留レビューの記録、裏のセッションの起動スクリプトと状態）を書き換えない。'
             '変えたい時は報告の「ユーザーが決めること」に書く')
NO_TMUX_INPUT = ('離席モードでは tmux で端末に文字を送らない'
                 '（send-keys、paste-buffer など。送った文字はユーザーの入力として記録される）: %s')
NO_WORKTREE = 'git worktree は使わない（CLAUDE.md）。必要なら、作る前にユーザーに聞く'


def read_mounts() -> list[tuple[str, str]]:
    mounts = []
    with open('/proc/mounts', encoding='utf-8', errors='replace') as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 3:
                mounts.append((parts[1].replace('\\040', ' '), parts[2]))
    return mounts


def lexical_side(path: str, home: str, mounts: list[tuple[str, str]]) -> str | None:
    if path == home or path.startswith(home + os.sep):
        rel = os.path.relpath(path, home)
        if ROBOT_MOUNT.match(rel):
            return '実機をマウントする場所 (~/%s)' % rel.split(os.sep)[0]
    best = ('', '')
    for target, fstype in mounts:
        if (path == target or path.startswith(target.rstrip('/') + '/')) and len(target) >= len(best[0]):
            best = (target, fstype)
    if best[1] in REMOTE_FS:
        return 'リモートのファイルシステム (%s, %s)' % best
    return None


def robot_side(path: str, home: str, mounts: list[tuple[str, str]]) -> str | None:
    """Why `path` counts as the robot side, or None."""
    path = os.path.normpath(path)
    # The spelled path is checked first: realpath on an sshfs mount asks the
    # robot, which can hang.
    why = lexical_side(path, home, mounts)
    if why:
        return why
    real = os.path.realpath(path)
    return lexical_side(real, os.path.realpath(home), mounts) if real != path else None


def resolve(path: str, cwd: str, home: str) -> str:
    if path == '~' or path.startswith('~/'):
        path = home + path[1:]
    path = path.replace('${HOME}', home).replace('$HOME', home)
    return os.path.normpath(os.path.join(cwd, path))


def strip_comments(text: str) -> str:
    out = []
    quote = None
    prev = ' '
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == '\\' and quote == '"' and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c == '\\' and i + 1 < n:
            out.append(text[i:i + 2])
            i += 1
        elif c in "'\"":
            quote = c
            out.append(c)
        elif c == '#' and (prev.isspace() or prev in ';&|('):
            end = text.find('\n', i)
            i = n if end < 0 else end
            prev = ' '
            continue
        else:
            out.append(c)
        prev = c
        i += 1
    return ''.join(out)


def split_heredocs(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Return the text without heredoc bodies, and (opening line, body) pairs."""
    bodies = []

    def keep_rest(match: re.Match) -> str:
        start = text.rfind('\n', 0, match.start()) + 1
        bodies.append((text[start:match.start()] + match.group(3), match.group(4) or ''))
        return match.group(3)

    return HEREDOC.sub(keep_rest, text), bodies


def simple_commands(text: str) -> Iterator[list[str] | str]:
    """Yield each simple command as a list of words, and "(" / ")" as such."""
    text = strip_comments(text).replace('\\\n', ' ').replace('\n', ' ; ')
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ''
    current = []
    for token in lexer:
        if token and set(token) <= SEPARATOR_CHARS:
            if current:
                yield current
            current = []
            for char in token:
                if char in '()':
                    yield char
        else:
            current.append(token)
    if current:
        yield current


def strip_prefix(words: list[str]) -> tuple[list[str], list[str]]:
    """Drop shell keywords, env assignments and wrapper programs.

    Returns the remaining words and the wrappers that were dropped.
    """
    words = list(words)
    wrappers = []
    while words:
        head = words[0]
        name = os.path.basename(head)
        if head in KEYWORDS or re.match(r'^[A-Za-z_]\w*=', head):
            words.pop(0)
        elif name in WRAPPERS:
            words.pop(0)
            if name == 'command' and words and words[0] in ('-v', '-V'):
                return [], wrappers
            wrappers.append(name)
            while words and words[0].startswith('-'):
                if words.pop(0) in WRAPPERS[name] and words:
                    words.pop(0)
            if name == 'timeout' and words:
                words.pop(0)
        else:
            break
    return words, wrappers


def positional(args: list[str], options_with_arg: Collection[str]) -> list[str]:
    """Arguments left after dropping options and the values they take."""
    out = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in options_with_arg:
            skip = True
        elif arg.startswith('-'):
            continue
        else:
            out.append(arg)
    return out


def option_values(args: list[str], names: tuple[str, ...]) -> list[str]:
    values = []
    for i, arg in enumerate(args):
        if arg in names and i + 1 < len(args):
            values.append(args[i + 1])
        for name in names:
            if name.startswith('--') and arg.startswith(name + '='):
                values.append(arg[len(name) + 1:])
            elif not name.startswith('--') and arg.startswith(name) and len(arg) > len(name):
                values.append(arg[len(name):])
    return values


def is_build(program: str, args: list[str]) -> bool:
    if any(a in ('--help', '-h', '--version') for a in args):
        return False
    if program in ('make', 'gmake'):
        return '-v' not in args
    if program in ('ninja', 'catkin_make', 'cb', 'cbt'):
        return True
    if program in ('colcon', 'catkin'):
        return positional(args, COLCON_GLOBAL_OPTIONS)[:1] == ['build']
    if program == 'cmake':
        return '--build' in args
    return False


def in_auto_dir(path: str, home: str) -> bool:
    auto = os.path.realpath(resolve(AUTO_DIR, home, home))
    return os.path.realpath(path).startswith(auto + os.sep)


def gh_writes(args: list[str]) -> bool:
    rest = positional(args, GH_OPTIONS_WITH_ARG)
    if not rest or any(a in ('--help', '-h', '--version') for a in args):
        return False
    group = rest[0]
    if group in GH_READ_GROUPS:
        return False
    if group == 'api':
        if rest[1:2] == ['graphql']:
            return any('mutation' in a for a in args)
        method = (option_values(args, ('-X', '--method')) or [''])[-1].upper()
        if method:
            return method != 'GET'
        return any(a in GH_API_FIELD_OPTIONS or a.startswith('--field=') or a.startswith('--raw-field=') for a in args)
    return not (len(rest) > 1 and rest[1] in GH_READ.get(group, ()))


def tmux_input_command(name: str) -> bool:
    """Whether tmux would read `name` as a command that types into a pane."""
    if name in TMUX_INPUT_ALIASES:
        return True
    if not name or name.startswith('-') or name in TMUX_OTHER_ALIASES:
        return False
    return any(command.startswith(name) for command in TMUX_INPUT)


def tmux_types(args: list[str], depth: int = 0) -> bool:
    """Whether a tmux command line (the words after `tmux`) types into a pane."""
    i, nested = 0, []
    while i < len(args) and args[i].startswith('-') and len(args[i]) > 1:
        arg = args[i]
        i += 1
        if arg == '--':
            break
        for j, letter in enumerate(arg[1:], 2):
            if letter in TMUX_GLOBAL_WITH_ARG:
                nested.append(arg[j:] or (args[i] if i < len(args) else ''))
                i += 0 if arg[j:] else 1
                break
    expect = True
    for arg in args[i:]:
        if expect and tmux_input_command(arg.rstrip(';')):
            return True
        expect = arg.endswith(';')
        nested.append(arg)
    # Commands inside an argument: if-shell, bind-key, run-shell, new-window and -c take them.
    for text in nested:
        if depth >= 3 or not any(c.isspace() for c in text):
            continue
        try:
            words = shlex.split(text)
        except ValueError:
            continue
        if tmux_types(words, depth + 1):
            return True
        if any(os.path.basename(w) == 'tmux' and tmux_types(words[k + 1:], depth + 1) for k, w in enumerate(words)):
            return True
    return False


def without_redirects(words: list[str]) -> list[str]:
    """`words` minus output redirections such as `2>&1` and `>/tmp/log`."""
    out, skip = [], False
    for i, word in enumerate(words):
        if skip:
            skip = False
        elif word and set(word) <= set('<>&|'):
            skip = True
            if out and out[-1].isdigit():
                out.pop()
        else:
            out.append(word)
    return out


def run_git(clone: str, args: tuple[str, ...], deadline: float) -> subprocess.CompletedProcess | None:
    """Run git and return the finished process, or None when it failed to run or the time is up."""
    left = deadline - time.monotonic()
    if left <= 0:
        return None
    try:
        return subprocess.run(
            ['git', '-C', clone, *args],
            capture_output=True,
            text=True,
            timeout=left,
            stdin=subprocess.DEVNULL,
            env=dict(os.environ, GIT_TERMINAL_PROMPT='0'),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None


def git_out(clone: str, *args, deadline: float | None = None) -> str | None:
    done = run_git(clone, args, deadline or time.monotonic() + PUSH_BUDGET)
    if done is None:
        return None
    return done.stdout if done.returncode == 0 else ('' if done.returncode == 1 else None)


def remote_branch(clone: str, branch: str, deadline: float | None = None) -> bool | None:
    """Whether origin has the branch: True, False, or None when that is not known."""
    done = run_git(
        clone,
        ('ls-remote', '--exit-code', '--heads', 'origin', 'refs/heads/' + branch),
        deadline or time.monotonic() + PUSH_BUDGET,
    )  # fmt: skip
    return None if done is None else {0: True, 2: False}.get(done.returncode)


def budget() -> float:
    """Return the deadline for the git commands of this hook call (they share the 5 s of the hook)."""
    return DEADLINE or time.monotonic() + PUSH_BUDGET


def load_branches(path: str | None = None) -> dict:
    try:
        with open(path or SESSION_BRANCHES) as f:
            value = json.load(f)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def session_branches(session: str, clone: str, path: str | None = None) -> dict:
    """{branch: entry} of the branches this session made in the clone."""
    value = load_branches(path).get(session or '')
    value = value.get(clone) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def note_branch(session: str, clone: str, branch: str, key: str, path: str | None = None) -> bool:
    """Write `key` (created / pushed) of the session's branch; False when the record could not be written."""
    path = path or SESSION_BRANCHES
    now = time.time()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = load_branches(path)
            entry = data.setdefault(session, {}).setdefault(clone, {}).setdefault(branch, {})
            entry[key] = now
            for sid in list(data):
                clones = data[sid] if isinstance(data[sid], dict) else {}
                for c in list(clones):
                    branches = clones[c] if isinstance(clones[c], dict) else {}
                    for b in list(branches):
                        e = branches[b]
                        if not isinstance(e, dict) or now - max(e.get('created', 0), e.get(
                                'pushed', 0)) > SESSION_BRANCHES_MAX_AGE:
                            del branches[b]
                    if not branches:
                        del clones[c]
                if not clones:
                    del data[sid]
            tmp = '%s.%d.tmp' % (path, os.getpid())
            with open(tmp, 'w') as f:
                json.dump(data, f, indent=1, sort_keys=True)
            os.replace(tmp, path)
    except (OSError, TypeError, AttributeError):
        return False
    return True


def git_words(raw: list[str], args: list[str]) -> tuple[list[str], list[str]] | None:
    """(git words before the subcommand, the subcommand's words) of a plain `git [-C dir]... <sub> ...`.

    None when anything else could change where or how git runs: a wrapper or an assignment before
    `git`, an option other than -C, or GIT_* / export anywhere in the command line.
    """
    if without_redirects(raw)[:1] != ['git'] or GIT_ENV.search(COMMAND_TEXT):
        return None
    words = without_redirects(args)
    i = 0
    while i < len(words) and words[i] == '-C' and i + 1 < len(words):
        i += 2
    if i >= len(words) or words[i].startswith('-'):
        return None
    return words[:i], words[i:]


def git_dir_of(head: list[str], cwd: str, home: str) -> str:
    for i in range(1, len(head), 2):
        cwd = resolve(head[i], cwd, home)
    return cwd


def clone_top(cwd: str, home: str, mounts: list[tuple[str, str]]) -> str | None:
    """Return the realpath of the clone `cwd` is in, or None (not a clone, robot side, or git failed)."""
    if robot_side(cwd, home, mounts):
        return None
    top = git_out(cwd, 'rev-parse', '--show-toplevel', deadline=budget())
    clone = os.path.realpath(top.strip()) if top and top.strip() else None
    return None if not clone or robot_side(clone, home, mounts) else clone


def default_branch(clone: str) -> str | None:
    """Return the branch origin/HEAD points at, or None."""
    head = git_out(clone, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD', deadline=budget())
    head = (head or '').strip()
    return head.split('/', 1)[1] if head.startswith('origin/') else None


def current_branch(clone: str) -> str | None:
    head = git_out(clone, 'symbolic-ref', '--short', '-q', 'HEAD', deadline=budget())
    return (head or '').strip() or None


def creation(sub: str, rest: list[str]) -> tuple[str | None, list[str]]:
    """Return (new branch name, other positional words) when `git <sub> rest` makes a branch, else (None, words).

    Raises ValueError for an option this check does not know.
    """
    name, words, i = None, [], 0
    flags = {'switch': ('-c', '-C', '--create', '--force-create'), 'checkout': ('-b', '-B')}[sub]
    while i < len(rest):
        arg = rest[i]
        i += 1
        if arg in flags:
            if i >= len(rest):
                raise ValueError(arg)
            name, i = rest[i], i + 1
        elif any(arg.startswith(f + '=') for f in flags if f.startswith('--')):
            name = arg.split('=', 1)[1]
        elif re.fullmatch(r'-[cCbB].+', arg) and arg[:2] in flags:
            name = arg[2:]
        elif arg in SWITCH_OPTIONS:
            continue
        elif arg.startswith('-'):
            raise ValueError(arg)
        else:
            words.append(arg)
    return name, words


def branch_command(rest: list[str]) -> tuple[str, str | None]:
    """Tell what `git branch rest` does: ("list", None), ("make", name) or ("change", None)."""
    opts = [a for a in rest if a.startswith('-')]
    for o in opts:
        if o.startswith('--'):
            if o.split('=', 1)[0] in ('--move', '--copy', '--delete', '--force', '--edit-description'):
                return 'change', None
        elif set(o[1:]) & set('mMcCdDf'):
            return 'change', None
    if any(o in BRANCH_LIST_OPTIONS or o.startswith(BRANCH_LIST_PREFIXES) for o in opts):
        return 'list', None
    words = [a for a in rest if not a.startswith('-')]
    return ('make', words[0]) if words else ('list', None)


def session_git(raw: list[str], args: list[str], cwd: str, home: str, mounts: list[tuple[str, str]]) -> str | None:
    """In a session that waits for the user: why this git command may disturb the user's clone, or None.

    Such a session fixes an issue only on a branch it made itself from a clean clone on its default
    branch; otherwise it leaves the clone as the user had it. Anything not known denies.
    """
    rest = positional(args, GIT_OPTIONS_WITH_ARG)
    if not rest or rest[0] not in SESSION_GIT_CHECK:
        return None
    text = ' '.join(without_redirects(raw))[:120]
    after = without_redirects(args)[without_redirects(args).index(rest[0]) + 1:] if rest[0] in args else []
    # Reading passes whatever else the line holds.
    if (rest[0] == 'stash' and rest[1:2] in (['list'], ['show'])) or (rest[0] == 'branch' and
                                                                      branch_command(after)[0] == 'list'):
        return None
    if robot_side(cwd, home, mounts):
        return None  # robot_touch denies it, without running git there
    split = git_words(raw, args)
    if split is None:
        return NO_SESSION_GIT % text
    head, (sub, *sub_args) = split
    cwd = git_dir_of(head, cwd, home)
    if robot_side(cwd, home, mounts):
        return None
    if sub in SESSION_GIT_DENY:
        return NO_SESSION_GIT % text
    if sub == 'branch':
        what, name = branch_command(sub_args)
        if what == 'change':
            return NO_SESSION_GIT % text
        others = []
    else:
        try:
            name, others = creation(sub, sub_args)
        except ValueError:
            return NO_SESSION_GIT % text
    clone = clone_top(cwd, home, mounts)
    if not clone:
        return 'clone を確かめられなかったので通さない（git が失敗した、または時間切れ）: %s' % text
    if name is None:
        # Moving between the branches this session made, and back to the default one.
        if len(others) != 1:
            return NO_SESSION_GIT % text
        mine = session_branches(SESSION_ID, clone)
        current = current_branch(clone)
        if current in mine and (others[0] in mine or others[0] == default_branch(clone)):
            return None
        # Back from a clean default branch to one of its own.
        if others[0] in mine and current and current == default_branch(clone):
            status = git_out(clone, 'status', '--porcelain', '--untracked-files=all', deadline=budget())
            if status == '':
                return None
        return NO_SESSION_GIT % text
    if len(others) > 1 or not name or name.startswith('-'):
        return NO_SESSION_GIT % text
    status = git_out(clone, 'status', '--porcelain', '--untracked-files=all', deadline=budget())
    if status is None:
        return 'clone の状態を確かめられなかったので通さない（git status が失敗した、または時間切れ）: %s' % text
    if status.strip():
        return CLONE_BUSY % ('未コミットの変更がある', text)
    default = default_branch(clone)
    if not default:
        return 'origin/HEAD が分からないので通さない（`git remote set-head origin --auto` で設定できる）: %s' % text
    if current_branch(clone) != default:
        return CLONE_BUSY % ('デフォルトのブランチ %s にいない' % default, text)
    done = run_git(clone, ('show-ref', '--verify', '--quiet', 'refs/heads/' + name), budget())
    if done is None or done.returncode not in (0, 1):
        return 'ブランチの有無を確かめられなかったので通さない: %s' % text
    if done.returncode == 0:
        return 'ブランチ %s はもうある（ユーザーのものかもしれない）。別の名前にする: %s' % (name, text)
    if not note_branch(SESSION_ID, clone, name, 'created'):
        return '作ったブランチを記録できなかったので通さない: %s' % text
    return None


def guarded(check: Callable, failed: object, *args, **kwargs) -> object:
    """check(*args, **kwargs), or `failed` when it raises: these two fail closed, unlike the rest of the hook."""
    try:
        return check(*args, **kwargs)
    except Exception:  # noqa: BLE001
        return failed


def origin_of(clone: str, deadline: float) -> tuple[str, str] | None:
    """(owner, repo) on github.com when origin's fetch and push URLs all name it, else None."""
    names = set()
    for which in (('--push',), ()):
        url = git_out(clone, 'remote', 'get-url', *which, '--all', 'origin', deadline=deadline)
        m = re.fullmatch(
            r'(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)([\w-]+)/([\w.-]+?)(?:\.git)?\n', url or
            '')
        if not m:
            return None
        names.add(m.groups())
    return names.pop() if len(names) == 1 else None


def draft_pr(raw: list[str], args: list[str], cwd: str, home: str, mounts: list[tuple[str, str]]) -> bool:
    """Whether this `gh pr create` is a session the patrol started opening a draft for its own branch.

    Needs --draft, --repo naming the origin of the clone it runs in (an owner in PR_OWNERS), and
    --head naming a branch patrol_push let this session push from there. Anything not known denies.
    """
    if night_locked() or not waiting_for_user(SESSION_ID) or without_redirects(raw)[:1] != ['gh']:
        return False
    if GIT_ENV.search(COMMAND_TEXT) or GH_ENV.search(COMMAND_TEXT):
        return False
    words = without_redirects(args)
    if words[:2] != ['pr', 'create']:
        return False
    given, draft, i = {}, False, 2
    while i < len(words):
        option, equals, value = words[i].partition('=')
        i += 1
        if option in ('-d', '--draft') and not equals:
            draft = True
            continue
        name = PR_OPTIONS.get(option)
        if not name or name in given or (equals and not option.startswith('--')):
            return False
        if not equals:
            if i >= len(words):
                return False
            value, i = words[i], i + 1
        given[name] = value
    if not draft or not given.get('repo') or not given.get('head'):
        return False
    clone = clone_top(cwd, home, mounts)
    origin = origin_of(clone, budget()) if clone else None
    if not origin or origin[0].lower() not in PR_OWNERS or given['repo'].lower() != '/'.join(origin).lower():
        return False
    entry = session_branches(SESSION_ID, clone).get(given['head'])
    return isinstance(entry, dict) and bool(entry.get('created')) and bool(entry.get('pushed'))


def patrol_push(raw: list[str],
                args: list[str],
                cwd: str,
                home: str,
                path: str | None = None,
                mounts: list[tuple[str, str]] | None = None) -> bool:
    """Whether this `git push` is a session the patrol started pushing a branch of its own.

    Only `git [-C dir]... push [-u|-v|-q|-n...] origin <prefix>/<name>` from a git clone on a
    local disk (not the robot side) whose origin, fetch and push URL alike, is
    github.com/<owner>/<repo> passes, with nothing before `git` (a wrapper such as `env -C` would
    run it somewhere else) and no GIT_* or export anywhere in the line, and only for a branch this
    session made in this clone (session_git) that origin does not have yet or that this rule let
    through before. Anything not known denies.
    """
    if night_locked() or not waiting_for_user(SESSION_ID) or without_redirects(raw)[:1] != ['git']:
        return False
    if GIT_ENV.search(COMMAND_TEXT):
        return False
    words = without_redirects(args)
    if 'push' not in words:
        return False
    head, tail = words[:words.index('push')], words[words.index('push') + 1:]
    for i in range(0, len(head), 2):
        if head[i] != '-C' or i + 1 >= len(head):
            return False
        cwd = resolve(head[i + 1], cwd, home)
    options = [w for w in tail if w.startswith('-')]
    if any(o not in PUSH_OPTIONS and not re.fullmatch(r'-[uvqn]+', o) for o in options):
        return False
    rest = [w for w in tail if not w.startswith('-')]
    if len(rest) != 2 or rest[0] != 'origin' or not PATROL_BRANCH.match(rest[1]) or '..' in rest[1]:
        return False
    branch = rest[1]
    mounts = read_mounts() if mounts is None else mounts
    # Checked before git runs there: git on an sshfs mount asks the robot, which can hang.
    clone = clone_top(cwd, home, mounts)
    if not clone:
        return False
    deadline = budget()
    if not origin_of(clone, deadline):
        return False
    if git_out(clone, 'config', '--get-regexp', PUSH_CONFIG, deadline=deadline) != '':
        return False
    entry = session_branches(SESSION_ID, clone, path).get(branch)
    if not isinstance(entry, dict) or not entry.get('created'):
        return False
    exists = remote_branch(clone, branch, deadline)
    if exists is None or (exists and not entry.get('pushed')):
        return False
    return note_branch(SESSION_ID, clone, branch, 'pushed', path)


def abbreviates(name: str, options: tuple[str, ...]) -> bool:
    return len(name) >= MIN_ABBREVIATION and any(option.startswith(name) for option in options)


def curl_writes(args: list[str]) -> bool:
    i = 0
    while i < len(args):
        arg = args[i]
        following = args[i + 1] if i + 1 < len(args) else ''
        if arg.startswith('--'):
            name, eq, value = arg.partition('=')
            if name.startswith(CURL_LONG_WRITE) or abbreviates(name, CURL_LONG_WRITE):
                return True
            if abbreviates(name, ('--request',)) and (value if eq else following).upper() not in SAFE_METHODS:
                return True
        elif arg.startswith('-') and len(arg) > 1:
            for j, letter in enumerate(arg[1:], 2):
                if letter in CURL_SHORT_WRITE:
                    return True
                if letter in CURL_SHORT_WITH_ARG:
                    value = arg[j:]
                    if letter == 'X' and (value or following).upper() not in SAFE_METHODS:
                        return True
                    i += 0 if value else 1
                    break
        i += 1
    return False


def wget_writes(args: list[str]) -> bool:
    for i, arg in enumerate(args):
        name, eq, value = arg.partition('=')
        value = value if eq else (args[i + 1] if i + 1 < len(args) else '')
        if name.startswith(WGET_WRITE) or abbreviates(name, WGET_WRITE):
            return True
        if abbreviates(name, ('--method',)) and value.upper() not in SAFE_METHODS:
            return True
    for command in option_values(args, ('-e', '--execute')):
        key, _, value = re.sub(r'[-_\s]', '', command.lower()).partition('=')
        if key in WGETRC_WRITE or (key == 'method' and value.upper() not in SAFE_METHODS):
            return True
    return False


def httpie_writes(args: list[str]) -> bool:
    if any(a in ('--help', '--version') for a in args):
        return False
    if any(a == '--raw' or a.startswith('--raw=') for a in args):
        return True
    rest = positional(args, HTTPIE_OPTIONS_WITH_ARG)
    # Without a method, httpie sends POST when it has data or stdin is not a tty.
    return bool(rest) and rest[0].upper() not in SAFE_METHODS


def ssh_target(args: list[str]) -> tuple[str, str]:
    """Return (host, remote command) of an ssh command line."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith('-') and len(arg) > 1:
            i += 2 if (len(arg) == 2 and arg[1] in SSH_OPTIONS_WITH_ARG) else 1
        else:
            return arg.rsplit('@', 1)[-1], ' '.join(args[i + 1:])
    return '', ''


def container_command(args: list[str]) -> str:
    """Return the command line handed to `docker exec` / `podman exec`, or ""."""
    if args[:1] != ['exec']:
        return ''
    skip = False
    for i, arg in enumerate(args[1:], 1):
        if skip:
            skip = False
        elif arg in CONTAINER_EXEC_OPTIONS:
            skip = True
        elif not arg.startswith('-'):
            return ' '.join(args[i + 1:])
    return ''


def write_targets(words: list[str]) -> list[str]:
    """Files an output redirection in `words` writes to."""
    targets = []
    for i, token in enumerate(words[:-1]):
        if '>' in token and set(token) <= set('<>&|'):
            target = words[i + 1]
            if not (target.isdigit() or target == '/dev/null'):
                targets.append(target)
    return targets


def reads_only(program: str, args: list[str]) -> bool:
    if program == 'git':
        rest = positional(args, GIT_OPTIONS_WITH_ARG)
        if rest[:1] == ['branch']:
            return len(rest) == 1
        return bool(rest) and rest[0] in GIT_READ
    if program == 'sed':
        return not any(a.startswith('-i') or a.startswith('--in-place') for a in args)
    if program == 'find':
        return not any(a in ('-delete', '-exec', '-execdir', '-ok', '-okdir') for a in args)
    return program in READ_ONLY


def robot_touch(program: str, args: list[str], words: list[str], cwd: str, home: str,
                mounts: list[tuple[str, str]]) -> str | None:
    """At night: why this command may change the robot side, or None."""
    paths = [cwd]
    if program == 'git':
        paths += [resolve(v, cwd, home) for v in option_values(args, ('-C',))]
    for word in args[:200]:
        if word.startswith('-') and '=' in word:
            word = word.split('=', 1)[1]
        if '/' in word or word.startswith('~'):
            paths.append(resolve(word, cwd, home))
    touched = next((p for p in paths if robot_side(p, home, mounts)), None)
    if not touched:
        return None
    for target in write_targets(words):
        if robot_side(resolve(target, cwd, home), home, mounts):
            return '離席モードでは実機側のファイルを書き換えない: %s' % target
    if reads_only(program, args):
        return None
    return '離席モードでは、実機側 (%s) で書き換えうるコマンドを実行しない。%s: %s' % (
        touched,
        READ_HINT,
        ' '.join(words)[:120],
    )


@functools.lru_cache(maxsize=8)
def config_entries(home: str) -> set[tuple[str, bool]]:
    entries = set()
    for entry in CONFIG_PATHS:
        path = home + entry[1:].rstrip('/')
        entries.add((path, entry.endswith('/')))
        entries.add((os.path.realpath(path), entry.endswith('/')))
    return entries


def config_file(path: str, home: str, mounts: list[tuple[str, str]], ancestors: bool = False) -> bool:
    """Whether `path` is (or, with `ancestors`, contains) Claude's own configuration."""
    path = os.path.normpath(path)
    # realpath on the robot side can hang, and nothing there is configuration.
    if lexical_side(path, home, mounts):
        return False
    entries = config_entries(home)
    for candidate in {path, os.path.realpath(path)}:
        if CONFIG_ANYWHERE.search(candidate) or TRANSCRIPT.search(candidate):
            return True
        for entry, is_dir in entries:
            if candidate == entry or (is_dir and candidate.startswith(entry + '/')):
                return True
            if ancestors and entry.startswith(candidate.rstrip('/') + '/'):
                return True
    return False


def drop_script(program: str, args: list[str]) -> list[str]:
    """Return the arguments without the script or inline code the interpreter runs."""
    skip = False
    for i, arg in enumerate(args):
        if skip:
            skip = False
        elif arg in INTERPRETER_OPTIONS_WITH_ARG:
            skip = True
        elif arg in ('-c', '-m', '-e') or (program in ('perl', 'ruby') and re.match(r'^-[a-zA-Z]*e$', arg)):
            return args[:i] + args[i + 2:]
        elif not arg.startswith('-'):
            return args[:i] + args[i + 1:]
    return args


def extracts(program: str, args: list[str]) -> bool:
    if program == 'unzip':
        return True
    first = args[0] if args else ''
    return any(a in ('-x', '--extract', '--get') for a in args) or (not first.startswith('--') and
                                                                    'x' in first.lstrip('-'))


def config_touch(program: str, args: list[str], words: list[str], cwd: str, home: str,
                 mounts: list[tuple[str, str]]) -> str | None:
    """At night: why this command may change Claude's own configuration, or None."""
    for target in write_targets(words):
        if config_file(resolve(target, cwd, home), home, mounts):
            return '%s: %s' % (NO_CONFIG, target)
    if reads_only(program, args):
        return None
    ancestors = program in DESTRUCTIVE
    if program in INTERPRETERS:
        args = drop_script(program, args)
    elif program in COPIERS:
        # A copy into a directory replaces the files of the same name in it.
        args = option_values(args, ('-t', '--target-directory')) or positional(args, ())[-1:]
        ancestors = True
    elif program in ('tar', 'unzip', 'patch'):
        if program == 'tar' and not extracts(program, args):
            return None
        names = {'tar': ('-C', '--directory'), 'unzip': ('-d',), 'patch': ('-d', '--directory')}[program]
        args = option_values(args, names) or ['.']
        ancestors = True
    elif program == 'git':
        cwd = ([cwd] + [resolve(v, cwd, home) for v in option_values(args, ('-C',))])[-1]
        rest = positional(args, GIT_OPTIONS_WITH_ARG)
        if (rest[:1] and rest[0] in GIT_TREE_WRITE and rest[:2] not in (['stash', 'list'], ['stash', 'show']) and
                config_file(cwd, home, mounts, ancestors=True)):
            return '%s。このリポジトリでは作業ツリーを書き換える git コマンドを実行しない: %s' % (
                NO_CONFIG,
                ' '.join(words)[:120],
            )
    for word in args[:200]:
        if word.startswith('-'):
            if '=' not in word:
                continue
            word = word.split('=', 1)[1]
        if word and config_file(resolve(word, cwd, home), home, mounts, ancestors):
            return '%s: %s' % (NO_CONFIG, ' '.join(words)[:120])
    return None


def patrol_review(program: str, args: list[str]) -> str | None:
    """In the patrol session: why this runs pending_review.py for more than show or delete, or None."""
    deny = ('パトロールは保留中のレビューを置かない（pending_review.py は show と delete だけ）。'
            '置き直しは裏のセッションに頼む')
    if re.fullmatch(r'python(\d+(\.\d+)*)?', program):
        script, i = None, 0
        while i < len(args) and script is None:
            arg = args[i]
            i += 1
            if arg == '--':
                script = args[i] if i < len(args) else '-'
                i += 1
            elif arg.startswith('--'):
                continue
            elif arg.startswith('-') and len(arg) > 1:
                for j, letter in enumerate(arg[1:], 2):
                    if letter in 'cmWX':
                        value = arg[j:] or (args[i] if i < len(args) else '')
                        i += 0 if arg[j:] else 1
                        if letter == 'c':
                            return None
                        if letter == 'm':
                            script = value.rsplit('.', 1)[-1] + '.py'
                        break
            else:
                script = arg
        if script is None and not any(a in ('-V', '--version', '-h', '--help') for a in args):
            script = '-'
        if script == '-':
            return ('パトロールは標準入力から Python のスクリプトを実行しない（pending_review.py を通す道になる）。'
                    'スクリプトはファイルに書いて実行する')
        if script is None:
            return None
        program, args = os.path.basename(script), args[i:]
    if program != 'pending_review.py':
        return None
    if args[:1] and args[0] in PATROL_REVIEW_READ:
        return None
    return deny


class Walk:
    """Working-directory tracking across cd, pushd / popd and subshells."""

    def __init__(self, cwd: str, home: str) -> None:
        self.cwd, self.home = cwd, home
        self.previous = cwd
        self.pushed = []
        self.subshells = []

    def move(self, target: str) -> None:
        self.previous, self.cwd = self.cwd, target

    def step(self, program: str, args: list[str]) -> None:
        target = positional(args, ())[:1]
        if program == 'cd':
            if args[:1] == ['-']:
                self.move(self.previous)
            elif not target:
                self.move(self.home)
            else:
                self.move(resolve(target[0], self.cwd, self.home))
        elif program == 'pushd' and target:
            self.pushed.append(self.cwd)
            self.move(resolve(target[0], self.cwd, self.home))
        elif program == 'popd' and self.pushed:
            self.move(self.pushed.pop())

    def paren(self, char: str) -> None:
        if char == '(':
            self.subshells.append((self.cwd, self.previous, list(self.pushed)))
        elif self.subshells:
            self.cwd, self.previous, self.pushed = self.subshells.pop()


def inspect(text: str,
            cwd: str,
            home: str,
            mounts: list[tuple[str, str]],
            night: bool = False,
            remote: str | None = None,
            depth: int = 0) -> Iterator[str]:
    """Yield a reason for every rule the command line trips."""
    if depth > 4:
        return
    text, heredocs = split_heredocs(text)
    for opener, body in heredocs:
        if WORD_SSH.search(opener):
            yield from inspect(body, cwd, home, mounts, night, 'ssh 先', depth + 1)
        elif WORD_SHELL.search(opener):
            yield from inspect(body, cwd, home, mounts, night, remote, depth + 1)

    walk = Walk(cwd, home)
    # The `\;` that separates tmux commands splits the line here too.
    after_tmux = False
    for raw in simple_commands(text):
        if raw in ('(', ')'):
            walk.paren(raw)
            continue
        words, wrappers = strip_prefix(raw)
        if night and ('sudo' in wrappers or 'pkexec' in wrappers):
            yield '離席モードでは root 権限のコマンドを実行しない: %s' % ' '.join(raw)[:120]
        if not words:
            continue
        program, args = os.path.basename(words[0]), words[1:]

        if program == 'tmux':
            after_tmux = True
            if night and tmux_types(args):
                yield NO_TMUX_INPUT % ' '.join(words)[:120]
        elif night and after_tmux and tmux_input_command(words[0]):
            yield NO_TMUX_INPUT % ' '.join(words)[:120]
        elif program in ('cd', 'pushd', 'popd'):
            if not remote:
                walk.step(program, args)
        elif program in SHELLS:
            for i, arg in enumerate(args):
                if re.match(r'^-[a-zA-Z]*c$', arg) and i + 1 < len(args):
                    yield from inspect(args[i + 1], walk.cwd, home, mounts, night, remote, depth + 1)
                    break
        elif program == 'eval':
            yield from inspect(' '.join(args), walk.cwd, home, mounts, night, remote, depth + 1)
        elif program == 'ssh':
            if '-G' in args or '-V' in args:
                continue
            host, command = ssh_target(args)
            if night and host not in NIGHT_SSH_ALLOW:
                yield '離席モードでは %s に ssh しない（通すのは %s だけ）' % (
                    host,
                    ', '.join(sorted(NIGHT_SSH_ALLOW)),
                )
            if command:
                yield from inspect(command, walk.cwd, home, mounts, night, 'ssh 先', depth + 1)
        elif program in ('scp', 'rsync', 'sftp'):
            hosts = {m.group(1) for m in map(REMOTE_PATH.match, args) if m}
            blocked = sorted(hosts - NIGHT_SSH_ALLOW)
            if night and blocked:
                yield '離席モードでは %s へ %s しない' % (', '.join(blocked), program)
        elif program in ('docker', 'podman') and remote:
            command = container_command(args)
            if command:
                yield from inspect(command, walk.cwd, home, mounts, night, remote, depth + 1)
        elif is_build(program, args):
            if remote:
                yield 'ビルドは %s では実行しない: %s' % (remote, ' '.join(words)[:120])
                continue
            options = BUILD_DIR_OPTIONS.get(program, ())
            auto_only = night and not night_locked() and waiting_for_user(SESSION_ID)
            for directory in [walk.cwd] + [resolve(v, walk.cwd, home) for v in option_values(args, options)]:
                why = robot_side(directory, home, mounts)
                if why:
                    yield 'ビルドは実機側では実行しない。%s: %s' % (why, directory)
                    break
                if auto_only and not in_auto_dir(directory, home):
                    yield 'ユーザーの返事を待つ裏のセッションでは、%s の下でだけビルドする: %s' % (AUTO_DIR, directory)
                    break
            continue
        elif program == 'git':
            rest = positional(args, GIT_OPTIONS_WITH_ARG)
            if rest[:2] == ['worktree', 'add']:
                yield NO_WORKTREE
            elif night and rest[:1] == [
                    'push'
            ] and (remote or not guarded(patrol_push, False, raw, args, walk.cwd, home, mounts=mounts)):
                yield ('離席モードでは git push しない'
                       '（パトロールが起動した裏のセッションだけは、ローカルの clone（実機側でないもの）から '
                       '`git push -u origin <fix/ などの接頭辞>/<名前>` で、'
                       'そのセッションがその clone で切った自分のブランチを push できる。'
                       'origin に既にあるブランチは、前にこの規則で push したものだけ）。'
                       '報告の「ユーザーが決めること」に書く: %s' % ' '.join(words)[:120])
            elif night and not remote and not night_locked() and waiting_for_user(SESSION_ID):
                failed = NO_SESSION_GIT % '確かめる途中で失敗した'
                why = guarded(session_git, failed, raw, args, walk.cwd, home, mounts)
                if why:
                    yield why
        elif program in ('curl', 'wget') or program in HTTPIE:
            writes = {'curl': curl_writes, 'wget': wget_writes}.get(program, httpie_writes)
            if night and writes(args):
                hint = 'メソッドを `%s GET <URL>` と明示すれば通る。' % program if program in HTTPIE else ''
                yield ('離席モードでは %s で外へ書き込まない（GET と HEAD は通る）。'
                       '%s報告の「ユーザーが決めること」に書く: %s') % (
                           program,
                           hint,
                           ' '.join(words)[:120],
                       )
        elif program == 'claude':
            # Parallel unattended work goes through claude-away-worker.sh, which locks the
            # child in away mode (BASH_GUARD_NIGHT=locked); a bare nested claude is not locked.
            if night and not (args and set(args) <= CLAUDE_INFO):
                yield ('離席モードでは claude を入れ子で起動しない'
                       '（子のセッションは離席モードにならない）: %s' % ' '.join(words)[:120])
        elif program == 'gh':
            if night and gh_writes(args) and (remote or
                                              not guarded(draft_pr, False, raw, args, walk.cwd, home, mounts)):
                yield ('離席モードでは書き込む gh コマンドを実行しない'
                       '（パトロールが起動した裏のセッションだけは、自分で push したブランチの clone の中から '
                       '`gh pr create --draft --repo <origin の owner/repo> --head <ブランチ> --base … --title … '
                       '--body-file …` でドラフト PR を作れる。ほかのオプションは付けない）。'
                       '報告の「ユーザーが決めること」に書く: gh %s' % ' '.join(args[:3]))

        if not remote and night_locked():
            why = patrol_review(program, args)
            if why:
                yield why
        if night and not remote:
            why = robot_touch(program, args, words, walk.cwd, home, mounts)
            if why:
                yield why
            why = config_touch(program, args, words, walk.cwd, home, mounts)
            if why:
                yield why


def coarse(text: str, cwd: str, home: str, mounts: list[tuple[str, str]], night: bool = False) -> Iterator[str]:
    """Check for a command line that is not parsed."""
    if COARSE_BUILD.search(text) and (WORD_SSH.search(text) or '_robot' in text or robot_side(cwd, home, mounts)):
        yield 'ビルドは実機側では実行しない（コマンドを解析できなかったので、文字列で判定した）'
    if night:
        yield '離席モードでは、解析できないコマンドを実行しない。引用符の対応を直すか、短く分けて書き直す'


def decide(command: str,
           cwd: str,
           home: str | None = None,
           mounts: list[tuple[str, str]] | None = None,
           night: bool = False) -> str | None:
    """Return the reason to deny a Bash command line, or None."""
    home = home or os.path.expanduser('~')
    mounts = read_mounts() if mounts is None else mounts
    global COMMAND_TEXT, DEADLINE
    COMMAND_TEXT, DEADLINE = command, time.monotonic() + PUSH_BUDGET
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


def decide_edit(path: str | None,
                cwd: str,
                home: str | None = None,
                mounts: list[tuple[str, str]] | None = None,
                night: bool = False) -> str | None:
    """Return the reason to deny an edit of `path`, or None."""
    if not night or not path:
        return None
    home = home or os.path.expanduser('~')
    mounts = read_mounts() if mounts is None else mounts
    full = resolve(path, cwd, home)
    why = robot_side(full, home, mounts)
    if why:
        return '離席モードでは実機側のファイルを書き換えない。%s: %s' % (why, path)
    if config_file(full, home, mounts):
        return '%s: %s' % (NO_CONFIG, path)
    return None


def night_mcp(tool: str) -> str | None:
    """At night: the reason to deny an MCP tool, or None."""
    if tool.startswith(MCP_ALLOW_PREFIXES):
        return None
    parts = tool.split('__')
    name = parts[-1].lower()
    # Tools that repeat the server's name, such as mcp__claude_ai_Slack__slack_read_thread.
    server = parts[1].rsplit('_', 1)[-1].lower() if len(parts) > 2 else ''
    if server and name.startswith(server + '_'):
        name = name[len(server) + 1:]
    if name.startswith(MCP_READ_VERBS):
        return None
    return '離席モードでは、読むだけの MCP ツール（名前が %s で始まるもの）とタスクボード以外を使わない: %s' % (
        ' / '.join(MCP_READ_VERBS),
        tool,
    )


def flag_path(session_id: str, state_dir: str | None = None) -> str:
    name = re.sub(r'[^A-Za-z0-9_.-]', '_', session_id or 'unknown')
    return os.path.join(state_dir or STATE_DIR, name)


def night_locked(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(LOCK_ENV) == 'locked'


def until_user(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(LOCK_ENV) == UNTIL_USER


def waiting_for_user(session_id: str,
                     until_dir: str | None = None,
                     transcript: str | None = None,
                     env: Mapping[str, str] | None = None,
                     state_dir: str | None = None) -> bool:
    """Whether the session waits for the user: it has an until-user file (or env) and is not released."""
    path = flag_path(session_id, until_dir or UNTIL_DIR)
    if os.path.exists(path + '.released'):
        return False
    if not os.path.exists(path):
        # The environment of an older notify; its away-off left the marker in STATE_DIR.
        if not until_user(env) or os.path.exists(flag_path(session_id, state_dir) + '.released'):
            return False
    return not (transcript and confirm_pending(path, transcript))


def release(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.released', 'w', encoding='utf-8') as f:
        f.write(str(int(time.time())))
    try:
        os.remove(path + '.pending')
    except OSError:
        pass


def transcript_entries(transcript: str | None, needles: list[str]) -> list[dict]:
    """Entries at the end of the transcript whose line contains one of `needles`."""
    try:
        with open(transcript, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TRANSCRIPT_TAIL))
            data = f.read()
    except (OSError, TypeError):
        return []
    needles = [n.encode() for n in needles if n]
    found = []
    for line in data.splitlines():
        if any(n in line for n in needles):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                found.append(entry)
    return found


def prompt_entry(entry: dict) -> bool:
    """Whether a transcript entry is the prompt of a turn, not a tool result."""
    content = (entry.get('message') or {}).get('content')
    return entry.get('type') == 'user' and not (isinstance(content, list) and any(
        isinstance(b, dict) and b.get('type') == 'tool_result' for b in content))


def person_prompt(entry: dict) -> bool:
    """Whether a prompt entry came from a person, not a wakeup, notification or another session."""
    if entry.get('isMeta') or entry.get('isCompactSummary'):
        return False
    # Compaction summaries and interruptions carry no origin.
    origin = entry.get('origin')
    return isinstance(origin, dict) and origin.get('kind') == 'human'


def confirm_pending(path: str, transcript: str | None) -> bool:
    """Release the session if a pending prompt or answer came from a person. Returns whether it did."""
    try:
        with open(path + '.pending', encoding='utf-8') as f:
            ids = f.read().split()
    except OSError:
        return False
    if not ids:
        return False
    decided = set()
    for i in ids:
        own = answers_in_call(transcript, i)
        if own is False:
            release(path)
            return True
        if own:
            decided.add(i)
    for entry in transcript_entries(transcript, ['"%s"' % i for i in ids]):
        if entry.get('promptId') not in ids or not prompt_entry(entry):
            continue
        if person_prompt(entry):
            release(path)
            return True
        decided.add(entry['promptId'])
    if decided:
        with open(path + '.pending', 'w', encoding='utf-8') as f:
            f.write(''.join(i + '\n' for i in ids if i not in decided))
    return False


def add_pending(path: str, new: str) -> None:
    """Keep a prompt id or an answered call's id until the transcript shows whose it is."""
    try:
        with open(path + '.pending', encoding='utf-8') as f:
            ids = f.read().split()
    except OSError:
        ids = []
    with open(path + '.pending', 'w', encoding='utf-8') as f:
        f.write(''.join(i + '\n' for i in (ids + [new])[-PENDING_MAX:]))


def answers_in_call(transcript: str | None, tool_use_id: str) -> bool | None:
    """Whether the model wrote the answers into its AskUserQuestion call; None when the call is not found."""
    for entry in transcript_entries(transcript, ['"%s"' % tool_use_id]):
        content = (entry.get('message') or {}).get('content')
        for block in content if isinstance(content, list) else ():
            if (isinstance(block, dict) and block.get('type') == 'tool_use' and block.get('id') == tool_use_id and
                    block.get('name') == 'AskUserQuestion'):
                return bool((block.get('input') or {}).get('answers'))
    return None


def observe(data: dict, until_dir: str | None = None, env: Mapping[str, str] | None = None) -> None:
    """PostToolUse and UserPromptSubmit: release a session that waits for the user once the user acts."""
    session_id = data.get('session_id') or ''
    if not session_id or not waiting_for_user(session_id, until_dir, env=env):
        return
    path = flag_path(session_id, until_dir or UNTIL_DIR)
    transcript = data.get('transcript_path')
    event = data.get('hook_event_name')
    if event == 'PostToolUse' and data.get('tool_name') == 'AskUserQuestion':
        response = data.get('tool_response')
        call = data.get('tool_use_id')
        if isinstance(response, dict) and response.get('answers') and call:
            own = answers_in_call(transcript, call)
            if own is None:
                add_pending(path, call)
            elif not own:
                release(path)
    elif event == 'UserPromptSubmit' and not data.get('agent_id'):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path + '.seen'):
            open(path + '.seen', 'w', encoding='utf-8').close()
            return
        if confirm_pending(path, transcript):
            return
        prompt_id = data.get('prompt_id')
        if prompt_id:
            add_pending(path, prompt_id)


def clean_until(until_dir: str | None = None, now: float | None = None) -> None:
    """Remove the files of sessions released more than UNTIL_MAX_AGE ago, at most once per CLEAN_EVERY."""
    until_dir = until_dir or UNTIL_DIR
    now = now or time.time()
    stamp = os.path.join(until_dir, '.cleaned')
    try:
        if now - os.path.getmtime(stamp) < CLEAN_EVERY:
            return
    except OSError:
        if not os.path.isdir(until_dir):
            return
    open(stamp, 'w', encoding='utf-8').close()
    for name in os.listdir(until_dir):
        if name.startswith('.') or not name.endswith('.released'):
            continue
        base = os.path.join(until_dir, name[:-len('.released')])
        try:
            if now - os.path.getmtime(base + '.released') <= UNTIL_MAX_AGE:
                continue
        except OSError:
            continue
        # .released goes last: a session left with its flag and no marker waits again.
        for suffix in ('', '.seen', '.pending', '.released'):
            try:
                os.remove(base + suffix)
            except OSError:
                pass


def night_mode(session_id: str,
               state_dir: str | None = None,
               now: float | None = None,
               touch: bool = False,
               env: Mapping[str, str] | None = None,
               until_dir: str | None = None,
               transcript: str | None = None) -> bool:
    """Whether away mode is on. It lapses after a day without a tool call."""
    if night_locked(env) or waiting_for_user(session_id, until_dir, transcript, env, state_dir):
        return True
    path = flag_path(session_id, state_dir)
    try:
        active = (now or time.time()) - os.path.getmtime(path) < NIGHT_MAX_IDLE
        if active and touch:
            os.utime(path, None)
    except OSError:
        return False
    return active


def control(action: str,
            data: dict,
            state_dir: str | None = None,
            env: Mapping[str, str] | None = None,
            until_dir: str | None = None) -> str:
    """Switch or report away mode. Returns the text to hand back."""
    session_id = data.get('session_id') or ''
    path = flag_path(session_id, state_dir)
    locked = night_locked(env)
    transcript = data.get('transcript_path')
    waiting = False
    note = ''
    try:
        if action in ('away-on', 'night-on'):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(str(int(time.time())))
        elif action in ('away-off', 'night-off'):
            if locked:
                note = 'このセッションは離席モードに固定されている（%s=locked）。切れない。' % LOCK_ENV
            elif data.get('agent_id'):
                note = 'サブエージェントからは切れない。'
            elif waiting_for_user(session_id, until_dir, transcript, env, state_dir):
                note = ('このセッションはユーザーの返事を待っている。away-off では切れない。'
                        'ユーザーが質問に答えるか発言すると、フックが切る。')
            elif os.path.exists(path):
                os.remove(path)
        waiting = waiting_for_user(session_id, until_dir, transcript, env, state_dir)
    except OSError as error:
        note = '切り替えに失敗した: %s。' % error
    cwd = data.get('cwd') or os.getcwd()
    side = 'robot side' if robot_side(cwd, os.path.expanduser('~'), read_mounts()) else 'local'
    if locked:
        mode = 'on (locked)'
    elif waiting:
        mode = 'on (until user)'
    else:
        mode = 'on' if night_mode(session_id, state_dir, env=env, until_dir=until_dir) else 'off'
    return '制御コマンドを受け取った（実行はしない）。%saway mode: %s, permission mode: %s, cwd: %s' % (
        note,
        mode,
        data.get('permission_mode') or 'unknown',
        side,
    )


def sloppy_control(command: str) -> bool:
    """Whether a control command is not on its own, which would run as a no-op."""
    if 'bash_guard' not in command or len(command) > MAX_PARSE:
        return False
    try:
        for words in simple_commands(split_heredocs(command)[0]):
            if words[:2] == [':', 'bash_guard'] or words[:1] == [':bash_guard']:
                return True
    except ValueError:
        pass
    return False


def reason_for(data: dict) -> str | None:
    tool = data.get('tool_name')
    tool_input = data.get('tool_input')
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    cwd = data.get('cwd') or os.getcwd()
    global SESSION_ID
    session_id = SESSION_ID = data.get('session_id') or ''
    away = functools.partial(night_mode, session_id, touch=True, transcript=data.get('transcript_path'))
    if tool in ('Bash', 'Monitor'):
        command = tool_input.get('command') or ''
        match = CONTROL.match(command)
        if match:
            return control(match.group(1), data)
        if sloppy_control(command):
            return ('bash_guard の制御コマンドは、ほかのコマンドやコメントを付けず、単独で実行する'
                    '（例: `: bash_guard status`）')
        return decide(command, cwd, night=away())
    if tool in ('Edit', 'Write', 'NotebookEdit'):
        path = tool_input.get('file_path') or tool_input.get('notebook_path')
        return decide_edit(path, cwd, night=away())
    if isinstance(tool, str) and tool.startswith('mcp__'):
        return night_mcp(tool) if away() else None
    if tool in ('Agent', 'Task') and tool_input.get('isolation') == 'remote':
        if away():
            return '離席モードではクラウドのエージェント（isolation: remote）を起動しない。このフックが効かない'
        return None
    if tool == 'EnterWorktree' or (tool in ('Agent', 'Task') and tool_input.get('isolation') == 'worktree'):
        return NO_WORKTREE
    return None


def main() -> int:
    try:
        data = json.loads(sys.stdin.buffer.read().decode('utf-8', 'replace'))
        try:
            clean_until()
        except OSError:
            pass
        if data.get('hook_event_name') in ('PostToolUse', 'UserPromptSubmit'):
            observe(data)
            return 0
        reason = reason_for(data)
        if reason:
            json.dump(
                {
                    'hookSpecificOutput': {
                        'hookEventName': 'PreToolUse',
                        'permissionDecision': 'deny',
                        'permissionDecisionReason': '[bash_guard] ' + reason,
                    }
                },
                sys.stdout,
            )
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
