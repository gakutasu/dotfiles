import http.client
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

BIN = pathlib.Path(__file__).resolve().parent.parent / '.local' / 'bin'


def load(name: str) -> types.ModuleType:
    loader = importlib.machinery.SourceFileLoader(name.replace('-', '_'), str(BIN / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


notify = load('claude-handoff-notify')
daemon = load('claude-handoff-open')


def pr(state: str = 'OPEN',
       author: str = 'alice',
       users: tuple = (),
       teams: tuple = (),
       reviewed: tuple = (),
       pending: tuple = ()) -> dict:
    nodes = [{'requestedReviewer': {'login': u}} for u in users]
    nodes += [{'requestedReviewer': {'slug': s, 'organization': {'login': o}}} for o, s in teams]
    return {
        '__typename': 'PullRequest',
        'state': state,
        'author': {
            'login': author
        },
        'reviewRequests': {
            'nodes': nodes
        },
        'reviews': {
            'nodes': []
        },
        'latestReviews': {
            'nodes': [{
                'author': {
                    'login': r
                }
            } for r in reviewed]
        },
        'pendingReviews': {
            'nodes': [{
                'fullDatabaseId': str(i),
                'author': {
                    'login': 'me'
                }
            } for i in pending]
        },
        'comments': {
            'nodes': []
        },
        'commits': {
            'nodes': [{
                'commit': {
                    'committedDate': '2026-12-20T00:00:00Z'
                }
            }]
        },
        'participants': {
            'nodes': []
        },
    }


class TempHome(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def patch(self, target: object, name: str, value: object) -> None:
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)

    def memo(self, name: str, text: str) -> pathlib.Path:
        d = self.home / 'memos'
        d.mkdir(exist_ok=True)
        f = d / name
        f.write_text(text)
        return f


class GithubState(unittest.TestCase):

    def test_personal_request(self) -> None:
        self.assertEqual(daemon.github_state(pr(users=['me']), 'me')['state'], 'todo')

    def test_team_request(self) -> None:
        s = daemon.github_state(pr(teams=[('SBGisen', 'Albion')]), 'me', frozenset({'sbgisen/albion'}))
        self.assertEqual(s['state'], 'todo')
        self.assertIn('sbgisen/albion', s['reason'])

    def test_team_request_not_member(self) -> None:
        s = daemon.github_state(pr(teams=[('sbgisen', 'pochi')]), 'me', frozenset({'sbgisen/albion'}))
        self.assertEqual(s['state'], 'skip')

    def test_reviewed_without_rerequest_waits(self) -> None:
        s = daemon.github_state(pr(reviewed=['me']), 'me')
        self.assertEqual(s['state'], 'waiting')
        self.assertTrue(s['final'])

    def test_merged_is_done(self) -> None:
        self.assertEqual(daemon.github_state(pr(state='MERGED', users=['me']), 'me')['state'], 'done')

    def test_pending_only_is_not_reviewed(self) -> None:
        item = pr()
        item['latestReviews']['nodes'] = [{'author': {'login': 'me'}, 'state': 'PENDING'}]
        s = daemon.github_state(item, 'me')
        self.assertFalse(s['reviewed'])
        self.assertEqual(s['state'], 'skip')


def issue(author: str = 'alice', assignees: tuple = (), participants: tuple = (), last: str = 'bob') -> dict:
    return {
        '__typename': 'Issue',
        'state': 'OPEN',
        'author': {
            'login': author
        },
        'comments': {
            'nodes': [{
                'author': {
                    'login': last
                },
                'createdAt': '2026-12-20T00:00:00Z'
            }]
        },
        'assignees': {
            'nodes': [{
                'login': a
            } for a in assignees]
        },
        'participants': {
            'nodes': [{
                'login': u
            } for u in participants]
        },
    }


class TaskArgs(unittest.TestCase):

    def args(self, item: dict) -> list[str]:
        state = daemon.github_state(item, 'me')
        self.assertEqual(state['state'], 'todo')
        return daemon.task_args('o/r#1', state)

    def test_comment_on_my_issue_is_a_reply(self) -> None:
        self.assertEqual(self.args(issue(author='me')), ['--task', 'o/r#1', '--kind', 'reply'])
        self.assertEqual(self.args(issue(author='me', assignees=['me'])), ['--task', 'o/r#1', '--kind', 'reply'])

    def test_issue_i_take_part_in_is_a_reply(self) -> None:
        self.assertEqual(self.args(issue(participants=['me'])), ['--task', 'o/r#1', '--kind', 'reply'])

    def test_assigned_issue_is_triage(self) -> None:
        self.assertEqual(self.args(issue(assignees=['me'])), ['--task', 'o/r#1', '--kind', 'triage'])

    def test_pull_requests_keep_the_old_kind(self) -> None:
        self.assertEqual(daemon.task_args('o/r#1', {
            'kind': 'pr',
            'mine': True
        }), ['--task', 'o/r#1', '--kind', 'pr', '--mine'])
        self.assertEqual(daemon.task_args('o/r#1', {}), ['--task', 'o/r#1', '--kind', 'pr'])
        self.assertEqual(notify.task_kind('reply', False, 'o/r#1', {}), 'reply')
        self.assertEqual(notify.task_url('o/r#1', 'reply', 'reply'), 'https://github.com/o/r/issues/1')


class Status(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(daemon, 'STATE', self.home / 'sessions')
        self.patch(daemon, 'PATROL', self.home / 'patrol')
        self.patch(daemon, 'REQUESTED', self.home / 'requested')
        self.patch(daemon.notify_mod, 'MEMOS', self.home / 'memos')
        self.patch(daemon, 'patrol_blocked', lambda: None)
        (self.home / 'patrol').mkdir()
        (self.home / 'memos').mkdir()
        self.patch(daemon, 'github_cache', {})

    def test_repeated_calls_do_not_change_the_cache(self) -> None:
        target = 'o/r#1'
        (self.home / 'patrol' / 'seen.json').write_text(json.dumps({f'pr:{target}': {'queued': True}}))
        state = daemon.github_state(pr(reviewed=['me']), 'me')
        daemon.github_cache[target] = (time.time() + 3600, state)
        for _ in range(3):
            self.assertEqual(daemon.status([target])['targets'][target]['state'], 'waiting')
        self.assertTrue(daemon.github_cache[target][1]['final'])

    def pending_status(self, item: dict) -> dict:
        target = 'o/r#1'
        (self.home / 'patrol' / 'pending.json').write_text(json.dumps({target: {'id': 6425115315, 'snapshot': []}}))
        daemon.github_cache[target] = (time.time() + 3600, daemon.github_state(item, 'me'))
        return daemon.status([target])['targets'].get(target) or {}

    def test_submitted_pending_review_is_not_a_draft(self) -> None:
        entry = self.pending_status(pr(reviewed=['me']))
        self.assertEqual(entry['state'], 'waiting')
        for key in ('reviewed', 'pending_reviews', 'assigned'):
            self.assertNotIn(key, entry)
        spawned = []
        self.patch(daemon, 'spawn_session', lambda *a: spawned.append(a))
        self.assertIsNone(daemon.start('o/r#1'))
        self.assertEqual(spawned, [])

    def test_pending_review_still_there_is_a_draft(self) -> None:
        self.assertEqual(self.pending_status(pr(reviewed=['me'], pending=[6425115315]))['state'], 'draft')
        self.assertEqual(self.pending_status(pr(users=['me']))['state'], 'draft')

    def test_unknown_github_state_keeps_the_draft(self) -> None:
        target = 'o/r#1'
        (self.home / 'patrol' / 'pending.json').write_text(json.dumps({target: {'id': 7}}))
        self.assertEqual(daemon.status([])['targets'][target]['state'], 'draft')

    def test_malformed_log_lines_are_skipped(self) -> None:
        (self.home / 'patrol' / 'log.jsonl').write_text('nope\n{"x": 1}\n{"ts": "bad"}\n')
        self.assertEqual(daemon.status([])['targets'], {})


class Workdir(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(notify, 'HOME', self.home)

    def test_memo_path_under_src_gives_the_workspace(self) -> None:
        (self.home / 'albion' / 'src' / 'albion_door').mkdir(parents=True)
        (self.home / 'albion_robot' / 'ros').mkdir(parents=True)
        meta = {'paths': ['albion_robot/ros', 'albion/src/albion_door']}
        self.assertEqual(notify.workdir(meta, mounts=[]), self.home / 'albion')

    def test_mounts_are_skipped(self) -> None:
        (self.home / 'mnt' / 'ws').mkdir(parents=True)
        self.assertIsNone(notify.workdir({'paths': ['mnt/ws']}, mounts=[self.home / 'mnt']))

    def test_mounts_file_is_parsed(self) -> None:
        f = self.home / 'mounts'
        f.write_text(f'a {self.home}/pochi\\040robot fuse.sshfs rw 0 0\nb / ext4 rw 0 0\nc {self.home} ext4 rw 0 0\n')
        self.assertEqual(notify.home_mounts(str(f)), [self.home / 'pochi robot'])

    def git(self, d: pathlib.Path, origin: str) -> None:
        d.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(d)], check=True)
        subprocess.run(['git', '-C', str(d), 'remote', 'add', 'origin', origin], check=True)

    def test_clone_workdir(self) -> None:
        self.git(self.home / 'ws' / 'src' / 'group' / 'repo', 'git@github.com:o/repo.git')
        self.git(self.home / 'x_robot' / 'src' / 'repo', 'git@github.com:o/repo.git')
        self.git(self.home / 'other' / 'src' / 'repo', 'git@github.com:someone/repo.git')
        (self.home / 'sub' / 'src' / 'repo').mkdir(parents=True)
        (self.home / 'sub' / 'src' / 'repo' / '.git').write_text('gitdir: elsewhere\n')
        self.assertEqual(notify.clone_workdir('o/repo', mounts=[]), self.home / 'ws')

    def test_clone_workdir_skips_mounted_tops(self) -> None:
        self.git(self.home / 'ws' / 'src' / 'repo', 'https://github.com/o/repo')
        self.assertEqual(notify.clone_workdir('o/repo', mounts=[self.home / 'ws']), self.home)


class MemoTargets(TempHome):

    def test_frontmatter_key(self) -> None:
        f = self.memo(
            'a.md', '---\nstatus: open\ngithub:\n  - o/r#1\n  - https://github.com/o/s/pull/2\n---\n'
            'see https://github.com/x/y/pull/9\n')
        self.assertEqual(notify.memo_targets(f), ['o/r#1', 'o/s#2'])

    def test_scalar_frontmatter_key(self) -> None:
        f = self.memo('a.md', '---\ngithub: o/r#3\n---\n')
        self.assertEqual(notify.memo_targets(f), ['o/r#3'])

    def test_full_url(self) -> None:
        f = self.memo('a.md', '---\nstatus: open\n---\nhttps://github.com/o/r/issues/4 and o/z#5\n')
        self.assertEqual(notify.memo_targets(f), ['o/r#4'])

    def test_short_ref(self) -> None:
        f = self.memo('a.md', '---\npaths:\n  - albion/src/a#1\n---\nreview of sbgisen/pochi#91, then o/r#2\n')
        self.assertEqual(notify.memo_targets(f), ['sbgisen/pochi#91'])

    def test_open_memos(self) -> None:
        self.memo('a.md', '---\nstatus: open\ngithub: O/R#1\n---\n')
        self.memo('b.md', '---\nstatus: done\ngithub: o/r#2\n---\n')
        self.assertEqual(list(notify.open_memos(self.home / 'memos')), ['o/r#1'])


class Kinds(unittest.TestCase):

    def test_mapping(self) -> None:
        memos = {'o/r#1': pathlib.Path('m.md')}
        self.assertEqual(notify.task_kind('pr', False, 'o/r#2', memos), 'review')
        self.assertEqual(notify.task_kind(None, False, 'O/R#1', memos), 'follow')
        self.assertEqual(notify.task_kind('pr', True, 'o/r#1', memos), 'reply')
        self.assertEqual(notify.task_kind('issue', False, 'o/r#1', memos), 'triage')
        for kind in notify.KINDS:
            self.assertEqual(notify.task_kind(kind, True, 'o/r#1', memos), kind)

    def test_urls(self) -> None:
        self.assertEqual(notify.task_url('o/r#1', 'review', 'pr'), 'https://github.com/o/r/pull/1')
        self.assertEqual(notify.task_url('o/r#1', 'reply', 'pr'), 'https://github.com/o/r/pull/1')
        self.assertEqual(notify.task_url('o/r#1', 'triage', None), 'https://github.com/o/r/issues/1')

    def test_prompt_names_the_section(self) -> None:
        p = notify.TASK_PROMPT.format(title='t', url='u', target='o/r#1', kind='follow')
        self.assertIn('draft-session.md の「follow」の節', p)
        self.assertNotIn('away-off', p + notify.MEMO_PROMPT)


class Models(unittest.TestCase):

    def test_thresholds(self) -> None:
        usage = lambda k, v: {'claude': {'scoped': {k: {'percent': v}}}}  # noqa: E731
        self.assertEqual(notify.fable_percent(usage('Claude Fable 5', 35)), 35)
        self.assertEqual(notify.model_args(89), ['--model', 'fable', '--effort', 'high'])
        self.assertEqual(notify.model_args(90), ['--model', 'opus', '--effort', 'high'])
        self.assertEqual(notify.model_args(None), ['--model', 'opus', '--effort', 'high'])
        self.assertIsNone(notify.fable_percent({'claude': None}))
        self.assertIsNone(notify.fable_percent(usage('Opus', 10)))


class Questions(TempHome):

    def line(self, *blocks: dict, role: str = 'assistant') -> str:
        return json.dumps({'type': role, 'message': {'content': list(blocks)}})

    def test_pending_and_answered(self) -> None:
        f = self.home / 't.jsonl'
        use = {'type': 'tool_use', 'name': 'AskUserQuestion', 'id': 'a'}
        other = {'type': 'tool_use', 'name': 'Bash', 'id': 'b'}
        f.write_text('\n'.join([self.line(other), self.line(use), 'garbage']))
        self.assertEqual(notify.questions(f), (True, False))
        f.write_text('\n'.join([self.line(use), self.line({'type': 'tool_result', 'tool_use_id': 'a'}, role='user')]))
        self.assertEqual(notify.questions(f), (False, True))
        self.assertEqual(notify.questions(None), (False, False))

    def test_transcript_path(self) -> None:
        self.patch(notify, 'HOME', self.home)
        d = self.home / 'projects' / 'all'
        d.mkdir(parents=True)
        (d / 'u.jsonl').write_text('')
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.home), 'CLAUDE_CODE_PROJECT_DIR_NAME': 'all'}):
            self.assertEqual(notify.transcript('u', self.home), d / 'u.jsonl')


class Dedupe(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(notify, 'STATE', self.home / 'sessions')
        self.patch(notify, 'UNTIL_USER', self.home / 'until-user')
        (self.home / 'sessions').mkdir()
        (self.home / 'until-user').mkdir()
        self.killed = []
        self.patch(notify, 'kill_tmux', self.killed.append)
        self.patch(notify, 'tmux_sessions', lambda: {'o_r_1': 0})
        self.patch(notify, 'tmux_alive', lambda name: name == 'o_r_1' and name not in self.killed)
        self.patch(notify, 'transcript', lambda session, cwd: None)
        rec = {'name': 'old', 'github': 'o/r#1', 'tmux': 'o_r_1', 'session': 'u1', 'pid': 1, 'cwd': '/'}
        (self.home / 'sessions' / 's.json').write_text(json.dumps(rec))
        (self.home / 'until-user' / 'u1').write_text('0')

    def test_idle_unanswered_is_replaced(self) -> None:
        self.patch(notify, 'live_status', lambda pid: 'idle')
        self.assertIsNone(notify.existing('O/R#1', 'memo_name'))
        self.assertEqual(self.killed, ['o_r_1'])
        self.assertFalse((self.home / 'sessions' / 's.json').exists())
        # Not released: removing the flag would end away mode.
        self.assertTrue((self.home / 'until-user' / 'u1').exists())

    def test_busy_is_left_alone(self) -> None:
        self.patch(notify, 'live_status', lambda pid: 'busy')
        self.assertIn('busy', notify.existing('o/r#1', 'o_r_1'))
        self.assertEqual(self.killed, [])

    def test_answered_is_left_alone(self) -> None:
        self.patch(notify, 'live_status', lambda pid: 'idle')
        (self.home / 'until-user' / 'u1.released').write_text('')
        self.assertIn('answered', notify.existing('o/r#1', 'o_r_1'))
        self.assertEqual(self.killed, [])

    def test_tmux_listing_failure_leaves_records(self) -> None:
        self.patch(notify, 'tmux_sessions', lambda: None)
        self.assertIn('tmux', notify.existing('o/r#1', 'o_r_1'))
        self.assertTrue((self.home / 'sessions' / 's.json').exists())
        self.assertEqual(self.killed, [])

    def test_record_whose_tmux_appeared_after_the_listing_is_kept(self) -> None:
        self.patch(notify, 'tmux_sessions', lambda: {})
        self.patch(notify, 'live_status', lambda pid: 'busy')
        self.assertIn('busy', notify.existing('o/r#1', 'o_r_1'))
        self.assertTrue((self.home / 'sessions' / 's.json').exists())


class TmuxSessions(unittest.TestCase):

    def run_with(self, code: int, stdout: str = '', stderr: str = '') -> dict | None:
        done = subprocess.CompletedProcess([], code, stdout, stderr)
        with mock.patch.object(notify.subprocess, 'run', lambda *a, **k: done):
            return notify.tmux_sessions()

    def test_listing(self) -> None:
        self.assertEqual(self.run_with(0, 'a b 10\nc 20\n'), {'a b': 10, 'c': 20})

    def test_no_server_is_empty(self) -> None:
        self.assertEqual(self.run_with(1, stderr='no server running on /tmp/tmux-1000/handoff\n'), {})
        self.assertEqual(self.run_with(1, stderr='error connecting to /tmp/tmux-1000/handoff (No such file)\n'), {})

    def test_other_failure_is_unknown(self) -> None:
        self.assertIsNone(self.run_with(1, stderr='lost server\n'))
        with mock.patch.object(notify.subprocess, 'run', mock.Mock(side_effect=FileNotFoundError)):
            self.assertIsNone(notify.tmux_sessions())


class Gc(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.until = self.home / 'until-user'
        self.patch(notify, 'STATE', self.home / 'sessions')
        self.patch(notify, 'UNTIL_USER', self.until)
        (self.home / 'sessions').mkdir()
        self.until.mkdir()
        self.killed = []
        self.patch(notify, 'kill_tmux', self.killed.append)
        self.alive = {}
        self.patch(notify, 'tmux_sessions', lambda: self.alive)
        self.patch(notify, 'tmux_alive', lambda name: False)

    def record(self, name: str, started: float, session: str = 'u1') -> pathlib.Path:
        f = self.home / 'sessions' / f'{name}.json'
        notify.write_json(f, {'name': name, 'tmux': name, 'session': session, 'started': started})
        return f

    def flag(self, session: str, *suffixes: str, age: float = 0) -> None:
        for suffix in ('', *suffixes):
            f = self.until / (session + suffix)
            f.write_text('0')
            os.utime(f, (time.time() - age, time.time() - age))

    def test_unreleased_flags_stay(self) -> None:
        f = self.record('old', time.time() - notify.MAX_AGE - 10)
        self.flag('u1', '.seen', age=notify.MAX_AGE + 10)
        self.flag('moved-to-vscode', age=notify.MAX_AGE + 10)
        notify.gc()
        self.assertFalse(f.exists())
        self.assertEqual(self.killed, ['old'])
        self.assertEqual(sorted(p.name for p in self.until.iterdir()), ['moved-to-vscode', 'u1', 'u1.seen'])

    def test_released_flags_go_with_their_markers(self) -> None:
        self.flag('u1', '.released', '.seen', '.pending')
        self.flag('u2', '.released')
        (self.until / 'u3.released').write_text('')
        (self.until / '.cleaned').write_text('')
        notify.gc()
        self.assertEqual([p.name for p in self.until.iterdir()], ['.cleaned'])

    def test_forget_keeps_an_unreleased_flag(self) -> None:
        f = self.record('a', 0)
        self.flag('u1')
        notify.forget(f, {'session': 'u1'})
        self.assertFalse(f.exists())
        self.assertTrue((self.until / 'u1').exists())
        self.flag('u1', '.released')
        notify.forget(f, {'session': 'u1'})
        self.assertEqual(list(self.until.iterdir()), [])

    def test_session_started_after_the_listing_is_not_killed(self) -> None:
        new = self.record('new', time.time())
        notify.gc()
        self.assertTrue(new.exists())
        self.assertEqual(self.killed, [])

    def test_tmux_is_checked_again_before_killing(self) -> None:
        f = self.record('late', time.time() - notify.ORPHAN_AGE - 10)
        self.patch(notify, 'tmux_alive', lambda name: name == 'late')
        notify.gc()
        self.assertTrue(f.exists())
        self.assertEqual(self.killed, [])
        self.patch(notify, 'tmux_alive', lambda name: False)
        notify.gc()
        self.assertFalse(f.exists())

    def test_listing_failure_kills_nothing(self) -> None:
        f = self.record('a', time.time() - notify.ORPHAN_AGE - 10)
        self.alive = None
        notify.gc()
        self.assertTrue(f.exists())
        self.assertEqual(self.killed, [])

    def test_broken_records(self) -> None:
        fresh = self.home / 'sessions' / 'fresh.json'
        fresh.write_text('{"name": ')
        old = self.home / 'sessions' / 'old.json'
        old.write_text('{"name": ')
        os.utime(old, (time.time() - 120, time.time() - 120))
        self.assertEqual(notify.records(), [])
        self.assertTrue(fresh.exists())
        self.assertFalse(old.exists())

    def test_write_json_leaves_no_temporary_file(self) -> None:
        f = self.record('a', 1)
        self.assertEqual(json.loads(f.read_text())['started'], 1)
        self.assertEqual([p.name for p in f.parent.iterdir()], ['a.json'])


class SessionEnv(unittest.TestCase):

    def test_keeps_claude_ai_connectors(self) -> None:
        # The user wants Slack, Gmail and Drive readable here; the hook lets only read tools through.
        with mock.patch.dict(os.environ, {'HOME': '/h', 'SECRET': 'x'}):
            env = notify.session_env()
        self.assertFalse(any(e.startswith('ENABLE_CLAUDEAI_MCP_SERVERS=') for e in env))
        self.assertIn('HOME=/h', env)
        self.assertFalse(any(e.startswith('SECRET=') for e in env))


class NotifyMain(TempHome):

    def test_marker_removed_on_failure(self) -> None:
        self.patch(notify, 'HOME', self.home)
        self.patch(notify, 'MEMOS', self.home / 'memos')
        self.patch(notify, 'REQUESTED', self.home / 'requested')
        self.patch(notify, 'TOPIC_FILE', self.home / 'no-topic')
        self.patch(notify, '_private', {'o/r': True})
        (self.home / 'requested').mkdir()
        marker = notify.requested_path('o/r#1')
        marker.write_text('{}')
        with mock.patch.object(sys, 'argv', ['x', '--task', 'o/r#1', '--kind', 'pr']), \
                mock.patch.object(notify, 'home_mounts', lambda: []):
            with self.assertRaises(SystemExit):
                notify.main()
        self.assertFalse(marker.exists())

    def test_private_title(self) -> None:
        self.patch(notify, '_private', {'sbgisen-confidential/x': True, 'o/r': False})
        target = 'sbgisen-confidential/x#1'
        self.assertEqual(notify.ntfy_title(target, 't', target, 'k'), '【非公開】k')
        self.assertEqual(notify.ntfy_title('o/r#1', 't', 'o/r#1', 'k'), '【o/r#1】t')


class Reasons(unittest.TestCase):

    def test_reasons(self) -> None:
        policy = {
            'reasons': [
                'Fable weekly 96% >= 70%', '5h 52% >= daytime cap 50%', 'weekly 86% >= 80%', 'weekly usage unknown',
                'claude usage unavailable'
            ]
        }
        expected = ['5 時間枠超過（52%、上限 50%）', '週間利用枠超過（86%、上限 80%）']
        self.assertEqual(daemon.blocked_reasons(policy), expected + ['週間利用枠が取れない', '利用率が取れない'])


class Requests(unittest.TestCase):

    def host(self) -> str:
        return f'127.0.0.1:{daemon.PORT}'

    def test_checks(self) -> None:
        check = daemon.check_request
        ok = {'Host': self.host(), 'X-Claude-Handoff': '1'}
        self.assertIsNone(check('GET', '/status', ok))
        self.assertIsNone(check('POST', '/draft', {**ok, 'Host': f'localhost:{daemon.PORT}'}))
        self.assertEqual(check('GET', '/status', {**ok, 'Host': 'evil.example:47613'})[0], 403)
        self.assertEqual(check('GET', '/status', {'Host': self.host()})[0], 403)
        self.assertEqual(check('GET', '/open', ok)[0], 405)
        self.assertEqual(check('POST', '/has', ok)[0], 405)
        self.assertIsNone(check('GET', '/claude-handoff-open.user.js', {'Host': self.host()}))
        self.assertEqual(check('GET', '/claude-handoff-open.user.js', {'Host': 'x'})[0], 403)
        self.assertEqual(check('GET', '/nope', ok)[0], 404)


class Server(unittest.TestCase):

    def setUp(self) -> None:
        self.server = daemon.http.server.ThreadingHTTPServer(('127.0.0.1', 0), daemon.Handler)
        port = self.server.server_address[1]
        p = mock.patch.object(daemon, 'PORT', port)
        p.start()
        self.addCleanup(p.stop)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = port

    def request(self, method: str, path: str, headers: dict) -> tuple[int, str, str]:
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        c.request(method, path, headers=headers)
        r = c.getresponse()
        return r.status, r.getheader('Content-Type'), r.read().decode()

    def test_bad_input_is_not_echoed(self) -> None:
        evil = '%3Cscript%3Ealert(1)%3C/script%3E'
        headers = {'Host': f'127.0.0.1:{self.port}', 'X-Claude-Handoff': '1'}
        code, ctype, body = self.request('POST', f'/start?github={evil}', headers)
        self.assertEqual(code, 404)
        self.assertTrue(ctype.startswith('application/json'))
        self.assertNotIn('script', body)
        code, _, body = self.request('POST', f'/draft?github={evil}', headers)
        self.assertEqual(code, 404)
        self.assertNotIn('script', body)

    def test_refusals(self) -> None:
        headers = {'Host': f'127.0.0.1:{self.port}'}
        self.assertEqual(self.request('POST', '/start?github=o/r%231', headers)[0], 403)
        self.assertEqual(self.request('GET', '/start?github=o/r%231', {**headers, 'X-Claude-Handoff': '1'})[0], 405)
        self.assertEqual(self.request('GET', '/status', {'Host': 'rebind.example'})[0], 403)


if __name__ == '__main__':
    unittest.main()
