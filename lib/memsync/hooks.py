"""What each hook does, for Claude Code and Codex. Hooks return at once; git runs in detached processes."""

from collections.abc import Callable
from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
import sys
import time

from . import config
from . import notes
from . import state
from .config import Ctx

ATTENDED_ENTRYPOINTS = ('cli', 'claude-vscode')
REWAKE_MESSAGE = """自動追記: 返答から 10 分、次の指示が無い。\
このセッションの作業を引き継ぎメモに残す（書き方は rule「引き継ぎメモ」）。
対応するメモ: {note}
引き継ぐことが無ければ、メモを作らず、何も出力せずに終える\
（「引き継ぎ不要」とも書かない）。確認の質問はしない。"""

# Codex does not load the memory index or the rules by itself: its session start gets them from the hook.
CODEX_INTRO = ('AI のメモリ（~/ai-memory/memory/、Claude Code と共有）。下は索引 MEMORY.md。'
               '今の作業に関係する行があれば、そのファイルを読んでから始める。')
CODEX_RULES = """メモリを書く時: ~/ai-memory/memory/<短い名前>.md に 1 ファイル 1 事実で書き、\
索引に 1 行（`- [題](ファイル名.md) — 要点`、約 40 文字まで）を足す。\
index-<プロジェクト>.md があるプロジェクトはそこへ、ほかは MEMORY.md の合う見出しの下へ（無ければ作る）。\
ファイルの先頭は既存のファイルと同じ frontmatter\
（name、description、metadata.type は user / feedback / project / reference）。\
次のセッションでも効く事実だけを書く。\
リポジトリや git 履歴で分かること、今回の作業だけの経過は書かない。
引き継ぎメモ（~/ai-memory/handoff/）の書き方: ~/.claude/rules/handoff.md を読む。
同期はフックが行う。~/ai-memory の中で git コマンドを使わない。秘密鍵、トークン、パスワードは書かない。"""
# apply_patch (Codex) names the files only inside the patch text. Codex trims
# the header lines, so they may be indented; a context line that looks like a
# header only costs a needless sync.
PATCH_PATH = re.compile(r'^[ \t]*\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$', re.M)


def pull_mode(now: float, last_attempt: float | None) -> str:
    elapsed = now - (last_attempt or 0)
    if elapsed <= config.SKIP_WITHIN:
        return 'skip'
    return 'background' if elapsed <= config.WAIT_AFTER else 'wait'


def _sid(data: dict) -> str:
    return str(data.get('session_id') or 'unknown')


def _change_lines(ctx: Ctx, session: dict) -> list[str]:
    if not isinstance(session.get('seen'), dict):
        # No session start was seen (the hooks were added mid-session, or a
        # Codex sub-agent): start from now instead of listing every note.
        session['seen'], session['own'] = notes.snapshot(ctx), {}
        return []
    lines, current = notes.changes(ctx, session['seen'], session.get('own') or {})
    session['seen'], session['own'] = current, {}
    return [notes.CHANGES_HEADER, *notes.capped(lines)] if lines else []


def _blocked_lines(ctx: Ctx, session: dict, blocked: dict[str, str]) -> list[str]:
    told = session.get('blocked_seen') or {}
    lines, now_told = [], {}
    for rel, kind in sorted(blocked.items()):
        try:
            mtime = (ctx.repo / rel).stat().st_mtime_ns
        except OSError:
            mtime = 0
        now_told[rel] = mtime
        if told.get(rel) != mtime:
            lines.append(f'- 秘密らしき文字列（{kind}）があり、同期を止めている: {rel}。値を消して書き直す')
    session['blocked_seen'] = now_told
    return lines


def _failure_lines(ctx: Ctx, session: dict, g: dict, now: float) -> list[str]:
    count = int(g.get('fail_count') or 0)
    if count < config.FAIL_NOTICE_FROM:
        return []
    last = session.get('fail_notice_at')
    if last is not None and now - last < config.FAIL_NOTICE_EVERY:
        return []
    session['fail_notice_at'] = now
    success = g.get('last_success')
    when = time.strftime('%Y-%m-%d %H:%M', time.localtime(success)) if success else 'なし'
    return [f"- メモリの同期が {count} 回続けて失敗。最後の成功は {when}。ログ: {ctx.state / 'sync.log'}"]


def _index_lines(ctx: Ctx) -> list[str]:
    from . import index

    out = []
    for path in [ctx.memory / 'MEMORY.md', *sorted(ctx.memory.glob('index-*.md'))]:
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        size, count = index.index_size(text)
        if path.name != 'MEMORY.md':
            limit = config.PROJECT_INDEX_WARN_CHARS
            if len(text) > limit:
                out.append(f'- {path.name} が {len(text)} 文字（{limit} まで）。長い行を短くする')
        elif size > config.INDEX_WARN_BYTES or count > config.INDEX_WARN_LINES:
            out.append(f'- MEMORY.md が {size} バイト、{count} 行（読まれるのは先頭 200 行または 25KB まで）。'
                       '長い行を短くする')
    return out


def _codex_lines(ctx: Ctx) -> list[str]:
    try:
        text = (ctx.memory / 'MEMORY.md').read_text(encoding='utf-8')
    except OSError:
        return [CODEX_RULES]
    kept, size = [], 0
    for line in text.splitlines()[:config.INDEX_READ_LINES]:
        size += len(line.encode('utf-8')) + 1
        if size > config.INDEX_READ_BYTES:
            break
        kept.append(line)
    return [CODEX_INTRO, '', *kept, '', CODEX_RULES, '']


def _fit(lines: list[str], index_lines: list[str] = ()) -> list[str]:
    """Shorten the output so that Claude Code shows all of it. The index gives way to the other lines."""
    if len('\n'.join([*lines, *index_lines])) <= config.HOOK_OUTPUT_CHARS:
        return [*lines, *index_lines]
    width = config.HOOK_LINE_CHARS
    every = [line if len(line) <= width else line[:width - 1] + '…' for line in [*lines, *index_lines]]
    size = 0
    for i, line in enumerate(every):
        size += len(line) + 1
        if size > config.HOOK_OUTPUT_CHARS - 100:
            return [*every[:i], f'- 長いので、残り {len(every) - i} 行を省いた。続きは ~/ai-memory/ を読む']
    return every


def session_start(ctx: Ctx, data: dict, now: float, harness: str = 'claude') -> str | None:
    from . import repo

    sid = _sid(data)
    state.prune_sessions(ctx)
    before = notes.snapshot(ctx)
    repo.request_sync(ctx, wait=config.WAIT_CAP)
    g = state.load_global(ctx)
    cwd = Path(data.get('cwd') or ctx.home)
    warnings, changed = [], []

    def update(session: dict) -> None:
        resumed = data.get('source') in ('resume', 'compact') and isinstance(session.get('seen'), dict)
        if not resumed:
            # Whether Claude Code read the index before or after this pull is
            # not known, so report everything the pull brought.
            session['seen'], session['own'] = before, {}
        session['prompt_id'] = ''
        changed.extend(_change_lines(ctx, session))
        warnings.extend(line for line in map(notes.conflict_line, notes.conflict_copies(ctx)) if line not in changed)
        warnings.extend(_blocked_lines(ctx, session, g.get('blocked') or {}))
        warnings.extend(_index_lines(ctx))
        warnings.extend(_failure_lines(ctx, session, g, now))

    state.update_session(ctx, sid, update)
    lines = [*warnings, *changed, *notes.handoff_list(ctx, cwd)]
    project = notes.project_index(ctx, cwd)
    # The whole output reaches Codex (additionalContextLimit: 0).
    out = [*_codex_lines(ctx), *lines, *project] if harness == 'codex' else _fit(lines, project)
    return '\n'.join(out) or None


def prompt(ctx: Ctx, data: dict, now: float, harness: str = 'claude') -> str | None:
    if data.get('agent_id'):
        # Codex runs this hook for sub-agents too; the notes go to the parent.
        return None
    sid = _sid(data)

    def cancel(session: dict) -> None:
        # A new instruction cancels the pending auto-append of this session.
        # Done first: the pull below may take seconds.
        session['stop_token'] = ''
        session['prompt_id'] = str(data.get('prompt_id') or '')

    state.update_session(ctx, sid, cancel)
    mode = pull_mode(now, state.load_global(ctx).get('pull_attempt'))
    arrived = True
    if mode != 'skip':
        from . import repo

        finished = repo.request_sync(ctx, wait=config.WAIT_CAP if mode == 'wait' else 0)
        arrived = finished or mode != 'wait'
    g = state.load_global(ctx)
    out = []

    def update(session: dict) -> None:
        if arrived:
            out.extend(_change_lines(ctx, session))
        out.extend(_blocked_lines(ctx, session, g.get('blocked') or {}))
        out.extend(_failure_lines(ctx, session, g, now))

    state.update_session(ctx, sid, update)
    return '\n'.join(out if harness == 'codex' else _fit(out)) or None


def _tool_paths(data: dict) -> list[str]:
    tool_input = data.get('tool_input')
    if not isinstance(tool_input, dict):
        return []
    if data.get('tool_name') == 'apply_patch':
        command = tool_input.get('command')
        return PATCH_PATH.findall(command) if isinstance(command, str) else []
    raw = tool_input.get('file_path') or tool_input.get('notebook_path')
    return [raw] if isinstance(raw, str) and raw else []


def post_tool(ctx: Ctx, data: dict, now: float) -> None:
    sid = _sid(data)
    reading = data.get('tool_name') == 'Read'
    wrote = False
    for raw in _tool_paths(data):
        path = Path(os.path.abspath(os.path.join(data.get('cwd') or '/', os.path.expanduser(raw))))
        if not path.is_relative_to(ctx.repo):
            if not reading:
                state.add_touched(ctx, sid, str(path), now)
            continue
        rel = str(path.relative_to(ctx.repo))
        is_note = path.parent == ctx.handoff and path.suffix == '.md'
        if reading:
            # Reading a note to pick up its task ties the session to it; a later
            # write to another note wins.
            if is_note:
                state.update_session(ctx, sid, lambda s, rel=rel: s.setdefault('handoff', rel))
            continue
        try:
            st = path.stat()
            stat = [st.st_mtime_ns, st.st_size]
        except OSError:
            stat = None

        def update(session: dict, rel: str = rel, stat: list[int] = stat, is_note: bool = is_note) -> None:
            session.setdefault('own', {})[rel] = stat
            if is_note:
                session['handoff'], session['handoff_at'] = rel, now

        state.update_session(ctx, sid, update)
        wrote = True
    if wrote:
        from . import repo

        repo.request_sync(ctx)
    return None


def stop(ctx: Ctx, data: dict, now: float) -> None:
    from . import repo

    repo.spawn(ctx, 'stop-worker', _sid(data))
    return None


def stop_worker(ctx: Ctx, sid: str, now: float) -> None:
    from . import handoff
    from . import repo

    lines = handoff.collect(ctx, sid)
    if lines:
        with repo.repo_lock(ctx):
            handoff.write_machine_part(ctx, sid, lines, now)
    if repo.unsent(ctx) or pull_mode(now, state.load_global(ctx).get('pull_attempt')) != 'skip':
        repo.sync(ctx)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def should_arm(ctx: Ctx, data: dict, env: Mapping[str, str]) -> bool:
    """Whether this stop should lead to an auto-append if no instruction follows."""
    if env.get('CLAUDE_CODE_SESSION_ATTENDED') != '1' or env.get('CLAUDE_CODE_ENTRYPOINT') not in ATTENDED_ENTRYPOINTS:
        # claude -p waits for the hook to end before it exits.
        return False
    if data.get('agent_id') or data.get('stop_hook_active'):
        return False
    session = state.load_session(ctx, _sid(data))
    since = max(session.get('handoff_at') or 0, session.get('rewake_at') or 0)
    return any(at > since for at, _ in state.touched(ctx, _sid(data)))


def rewake(ctx: Ctx,
           data: dict,
           env: Mapping[str, str],
           sleep: Callable[[float], object] = time.sleep,
           clock: Callable[[], float] = time.time,
           alive: Callable[[int], bool] = pid_alive) -> str | None:
    """Sleep through the quiet period. Return the text that wakes the model, or None."""
    if not should_arm(ctx, data, env):
        return None
    sid = _sid(data)
    token = f'{os.getpid()}-{clock()}'
    mine = str(data.get('prompt_id') or '')

    def claim(session: dict) -> None:
        # The next instruction may already have arrived (a queued prompt is
        # sent the moment the turn ends); then this stop is stale.
        if mine and session.get('prompt_id') and session['prompt_id'] != mine:
            return
        session['stop_token'] = token

    if state.update_session(ctx, sid, claim).get('stop_token') != token:
        return None
    try:
        claude_pid = int(env.get('CLAUDE_PID') or 0)
    except ValueError:
        claude_pid = 0
    waited = 0.0
    while waited < config.REWAKE_AFTER:
        step = min(config.REWAKE_STEP, config.REWAKE_AFTER - waited)
        sleep(step)
        waited += step
        if state.load_session(ctx, sid).get('stop_token') != token:
            return None
        if claude_pid and not alive(claude_pid):
            return None
    if not should_arm(ctx, data, env):
        return None
    session = state.update_session(ctx, sid, lambda s: s.update(rewake_at=clock()))
    return REWAKE_MESSAGE.format(note=session.get('handoff') or 'なし（新しく作る）')


CONTEXT_EVENTS = {'session-start': ('SessionStart', session_start), 'prompt': ('UserPromptSubmit', prompt)}
SILENT_EVENTS = {'post-tool': post_tool, 'stop': stop}


def main(argv: list[str], read_stdin: Callable[[], str], env: Mapping[str, str]) -> int:
    harness = 'codex' if '--harness=codex' in argv else 'claude'
    argv = [a for a in argv if not a.startswith('--')]
    ctx = Ctx.from_env(env)
    if not argv or not ctx.ready():
        return 0
    event, now = argv[0], time.time()
    # The workers are started by the hooks, not by the harness: no hook input.
    if event == 'sync':
        from . import repo

        repo.sync(ctx)
        return 0
    if event == 'stop-worker':
        if len(argv) > 1:
            stop_worker(ctx, argv[1], now)
        return 0
    try:
        data = json.loads(read_stdin())
    except ValueError:
        return 0
    if not isinstance(data, dict):
        return 0
    if event == 'rewake':
        message = rewake(ctx, data, env)
        if message:
            sys.stderr.write(message + '\n')
            return 2
        return 0
    if event in SILENT_EVENTS:
        SILENT_EVENTS[event](ctx, data, now)
    elif event in CONTEXT_EVENTS:
        name, handler = CONTEXT_EVENTS[event]
        text = handler(ctx, data, now, harness)
        if text:
            print(
                json.dumps({'hookSpecificOutput': {
                    'hookEventName': name,
                    'additionalContext': text
                }},
                           ensure_ascii=False))
    return 0
