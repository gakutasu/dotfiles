import base64
import contextlib
import hashlib
import http.client
import importlib.machinery
import importlib.util
import io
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
link = daemon.link


class FakeGitHub:
    """The git refs and blobs of the repository the PCs share."""

    def __init__(self) -> None:
        self.refs, self.objects, self.down = {}, {}, False
        # Called before a request, to act as another PC in between.
        self.before = lambda method, path: None

    def __call__(self, method: str, path: str, body: dict | None = None) -> tuple[bool, object]:
        if self.down:
            raise link.UnreachableError('down')
        path = path.removeprefix(f'repos/{link.REPO}').removeprefix('/git/')
        self.before(method, path)
        if path in ('blobs', 'commits'):
            text = body['content'] if path == 'blobs' else body['message']
            sha = hashlib.sha256(f'{path} {text}'.encode()).hexdigest()
            self.objects[sha] = (path, text)
            return True, {'sha': sha}
        if path.startswith(('blobs/', 'commits/')):
            kind, sha = path.split('/')
            if self.objects[sha][0] != kind:
                return False, {'message': 'Not Found'}
            text = self.objects[sha][1]
            return True, {
                'message': text
            } if kind == 'commits' else {
                'content': base64.b64encode(text.encode()).decode()
            }
        if path.startswith('matching-refs/'):
            prefix = 'refs/' + path.removeprefix('matching-refs/').split('?')[0]
            return True, [{'ref': r, 'object': {'sha': s}} for r, s in self.refs.items() if r.startswith(prefix)]
        if path == 'refs':
            if body['ref'] in self.refs:
                return False, {'message': 'Reference already exists'}
            self.refs[body['ref']] = body['sha']
            return True, {}
        if path == 'graphql':
            update = body['variables']['i']['refUpdates'][0]
            old, new = update['beforeOid'], update['afterOid']
            # Like GitHub: commits only.
            if self.refs.get(update['name']) != old or self.objects[old][0] != 'commits':
                return False, {}
            if new == link.NO_OBJECT:
                del self.refs[update['name']]
            elif self.objects[new][0] == 'commits':
                self.refs[update['name']] = new
            else:
                return False, {}
            return True, {}
        if path == '':
            return True, {'node_id': 'R'}
        if path not in self.refs:
            return False, {'message': 'Reference does not exist'}
        if method == 'DELETE':
            del self.refs[path]
        else:
            self.refs[path] = body['sha']
        return True, {}


# The tests act as the development PC and never reach the real repository.
link.HOST = link.DEV
link.gh = FakeGitHub()


def pr(state: str = 'OPEN',
       author: str = 'alice',
       users: tuple = (),
       teams: tuple = (),
       reviewed: tuple = (),
       pending: tuple = (),
       draft: bool = False,
       verdicts: tuple = ('COMMENTED',)) -> dict:
    nodes = [{'requestedReviewer': {'login': u}} for u in users]
    nodes += [{'requestedReviewer': {'slug': s, 'organization': {'login': o}}} for o, s in teams]
    return {
        '__typename': 'PullRequest',
        'state': state,
        'isDraft': draft,
        'author': {
            'login': author
        },
        'reviewRequests': {
            'nodes': nodes
        },
        'reviews': {
            'nodes': []
        },
        'myReviews': {
            'nodes': [{
                'state': v
            } for r in reviewed if r == 'me' for v in verdicts]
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
        # The sessions the PC remembers and runs are never looked at from here.
        for module in (notify, daemon.notify_mod):
            for name in ('TARGETS', 'INBOX', 'MOVED', 'SESSIONS', 'STATE', 'REQUESTED', 'LOCKS', 'UNTIL_USER'):
                self.patch(module, name, self.home / name.lower())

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

    def test_approved_waits_for_the_merge(self) -> None:
        # An answer in a thread after the approval does not undo it.
        for verdicts in (('APPROVED',), ('CHANGES_REQUESTED', 'APPROVED'), ('APPROVED', 'COMMENTED')):
            s = daemon.github_state(pr(reviewed=['me'], verdicts=verdicts), 'me')
            self.assertEqual((s['state'], s.get('label')), ('waiting', 'マージ待ち'))

    def test_no_merge_label_without_a_standing_approval(self) -> None:
        for verdicts in (('COMMENTED',), ('APPROVED', 'CHANGES_REQUESTED'), ('APPROVED', 'DISMISSED')):
            s = daemon.github_state(pr(reviewed=['me'], verdicts=verdicts), 'me')
            self.assertEqual((s['state'], s.get('label')), ('waiting', None))

    def test_approved_and_requested_again_is_todo(self) -> None:
        s = daemon.github_state(pr(users=['me'], reviewed=['me'], verdicts=('APPROVED',)), 'me')
        self.assertEqual((s['state'], s.get('label')), ('todo', None))

    def test_merged_is_done(self) -> None:
        self.assertEqual(daemon.github_state(pr(state='MERGED', users=['me']), 'me')['state'], 'done')

    def test_pending_only_is_not_reviewed(self) -> None:
        s = daemon.github_state(pr(pending=[7]), 'me')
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


def fix_pr(number: int = 7,
           state: str = 'OPEN',
           branch: str = 'feature/1-x',
           author: str = 'me',
           repo: str = 'O/r',
           merged: str | None = None) -> dict:
    return {
        'number': number,
        'url': f'https://github.com/{repo}/pull/{number}',
        'state': state,
        'mergedAt': merged,
        'headRefName': branch,
        'author': {
            'login': author
        },
        'repository': {
            'nameWithOwner': repo
        },
    }


class FixedIssue(unittest.TestCase):
    """An issue whose work goes on at a pull request."""

    def state(self, *prs: dict, last: str = 'me', linked: tuple = ()) -> dict:
        item = issue(author='me', assignees=('me',), last=last)
        item['mentions'] = {'nodes': [{'source': p} for p in prs] + [{'source': {}}, {}]}
        item['closedByPullRequestsReferences'] = {'nodes': list(linked)}
        return daemon.github_state(item, 'me', target='o/r#1')

    def test_open_pull_request(self) -> None:
        s = self.state(fix_pr())
        self.assertEqual((s['state'], s['label'], s['link']), ('pr', 'PR 作成済み（#7）', 'https://github.com/O/r/pull/7'))
        self.assertIn('bob', self.state(fix_pr(), last='bob')['reason'])
        self.assertEqual(self.state(linked=(fix_pr(branch='any'),))['state'], 'pr')
        self.assertEqual(self.state(fix_pr(), linked=(fix_pr(),))['label'], 'PR 作成済み（#7）')

    def test_one_that_only_mentions_the_issue_does_not_count(self) -> None:
        for branch in ('feature/1', '1-x', 'fix/issue-1-x'):
            self.assertEqual(self.state(fix_pr(branch=branch))['state'], 'pr', branch)
        for other in (fix_pr(branch='feature/12-x'), fix_pr(branch='feature/x-1'), fix_pr(branch='main'),
                      fix_pr(author='alice'), fix_pr(repo='o/other')):
            self.assertEqual(self.state(other)['state'], 'todo', other)

    def test_merged_and_closed(self) -> None:
        merged = fix_pr(7, 'MERGED', merged='2026-12-21T00:00:00Z')
        self.assertEqual(self.state(merged)['state'], 'handled')
        self.assertEqual(self.state(merged, fix_pr(8, 'CLOSED'))['state'], 'handled')
        self.assertEqual(self.state(fix_pr(8, 'CLOSED'))['state'], 'todo')
        # All of them must be settled.
        self.assertEqual(self.state(merged, fix_pr(8))['label'], 'PR 作成済み（#8）')
        self.assertEqual(self.state(fix_pr(8), fix_pr(9))['label'], 'PR 作成済み（#9 ほか 1 件）')

    def test_word_after_the_merge_is_my_turn_again(self) -> None:
        self.assertEqual(self.state(fix_pr(7, 'MERGED', merged='2026-12-19T00:00:00Z'), last='bob')['state'], 'todo')
        self.assertEqual(
            self.state(fix_pr(7, 'MERGED', merged='2026-12-21T00:00:00Z'), last='bob')['state'], 'handled')

    def test_closed_issue_is_done(self) -> None:
        merged = fix_pr(8, 'MERGED', merged='2026-12-19T00:00:00Z')
        for prs, want in (((), ('done', None)), ((fix_pr(),), ('done', None)), ((merged,), ('handled', '対応済み')),
                          ((fix_pr(9, 'CLOSED'),), ('done', None))):
            item = {**issue(author='me', last='bob'), 'state': 'CLOSED'}
            item['mentions'] = {'nodes': [{'source': p} for p in prs]}
            state = daemon.github_state(item, 'me', target='o/r#1')
            self.assertEqual((state['state'], state.get('label')), want)

    def test_opened_again_after_the_merge(self) -> None:
        for at, want in (('2026-12-18T00:00:00Z', 'handled'), ('2026-12-20T00:00:00Z', 'todo')):
            item = issue(author='me', assignees=('me',), last='me')
            item['mentions'] = {'nodes': [{'source': fix_pr(7, 'MERGED', merged='2026-12-19T00:00:00Z')}]}
            item['reopened'] = {'nodes': [{'createdAt': at}]}
            self.assertEqual(daemon.github_state(item, 'me', target='o/r#1')['state'], want)

    def test_null_nodes(self) -> None:
        null = {'nodes': [None, {'number': 1, 'repository': None}]}
        item = {**issue(author='me', assignees=('me',), last='me'), 'mentions': {'nodes': [None]}, 'reopened': None}
        item['closedByPullRequestsReferences'] = {'nodes': [None]}
        self.assertEqual(daemon.github_state(item, 'me', target='o/r#1')['state'], 'todo')
        item = {**pr(author='me'), 'closingIssuesReferences': null}
        self.assertEqual(daemon.github_state(item, 'me', target='o/r#7')['issues'], [])

    def test_long_list_fits_one_argument(self) -> None:
        sent = []
        self.enterContext(
            mock.patch.object(daemon.subprocess, 'run', lambda cmd, **k: sent.append(cmd) or mock.Mock(stdout='')))
        daemon.graphql([f'owner-name/a-rather-long-repository#{n}' for n in range(200)])
        self.assertLess(max(len(a.encode()) for a in sent[0]), 128 * 1024)

    def test_pull_request_knows_its_issues(self) -> None:
        item = {**pr(author='me'), 'headRefName': 'feature/1-x'}
        item['closingIssuesReferences'] = {'nodes': [{'number': 5, 'repository': {'nameWithOwner': 'O/r'}}]}
        self.assertEqual(daemon.github_state(item, 'me', target='O/r#7')['issues'], ['o/r#5', 'o/r#1'])
        self.assertEqual(daemon.github_state({**item, 'author': {'login': 'x'}}, 'me', target='o/r#7')['issues'], [])


class GithubCache(unittest.TestCase):

    def setUp(self) -> None:
        self.asked = []
        self.now = 1000.0
        for name, value in (('github_cache', {}), ('gh_login', lambda: 'me'), ('my_teams', frozenset), ('graphql',
                                                                                                        self.graphql)):
            patcher = mock.patch.object(daemon, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(daemon.time, 'time', lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def graphql(self, targets: list) -> dict:
        self.asked.append(list(targets))
        return {'data': {f'r{i}': {'issueOrPullRequest': pr(state='MERGED')} for i in range(len(targets))}}

    def test_asks_again_every_third_poll(self) -> None:
        for _ in range(7):
            self.assertEqual(daemon.github_status(['o/r#1'])['o/r#1']['state'], 'done')
            self.now += 5
        self.assertEqual(len(self.asked), 3)

    def test_one_stale_target_refreshes_all(self) -> None:
        daemon.github_status(['o/r#1'])
        self.now += 5
        daemon.github_status(['o/r#1', 'o/r#2'])
        self.now += 10
        daemon.github_status(['o/r#1', 'o/r#2'])
        self.assertEqual(self.asked, [['o/r#1'], ['o/r#1', 'o/r#2']])

    def test_nothing_wanted_asks_nothing(self) -> None:
        self.assertEqual(daemon.github_status([]), {})
        self.assertEqual(self.asked, [])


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

    def test_assigned_issue_is_fix(self) -> None:
        self.assertEqual(self.args(issue(assignees=['me'])), ['--task', 'o/r#1', '--kind', 'triage'])
        with mock.patch.object(daemon.notify_mod, 'ALLOWED_OWNERS', ('o',)):
            self.assertEqual(self.args(issue(assignees=['me'])), ['--task', 'o/r#1', '--kind', 'fix'])
            self.assertEqual(self.args(issue(author='me', assignees=['me'], last='me')),
                             ['--task', 'o/r#1', '--kind', 'fix'])

    def test_pull_requests_keep_the_old_kind(self) -> None:
        self.assertEqual(daemon.task_args('o/r#1', {
            'kind': 'pr',
            'mine': True
        }), ['--task', 'o/r#1', '--kind', 'pr', '--mine'])
        self.assertEqual(daemon.task_args('o/r#1', {}), ['--task', 'o/r#1', '--kind', 'pr'])
        self.assertEqual(notify.task_kind('reply', False, 'o/r#1', {}), 'reply')
        self.assertEqual(notify.task_url('o/r#1', 'reply', 'reply'), 'https://github.com/o/r/issues/1')


class OwnIssue(unittest.TestCase):

    def state(self, **extra: object) -> dict:
        return daemon.github_state({**issue(author='me', assignees=['me'], last='me'), **extra}, 'me')

    def test_waits_only_for_an_open_pull_request(self) -> None:
        self.assertEqual(self.state()['state'], 'todo')
        linked = self.state(closedByPullRequestsReferences={'nodes': [{'number': 7}]})
        self.assertEqual((linked['state'], linked['reason']), ('waiting', 'PR #7 が open'))
        # Someone else's issue I answered last, and my own that is not assigned to me.
        for item in (issue(assignees=['me'], last='me'), issue(author='me', last='me')):
            self.assertEqual(daemon.github_state(item, 'me')['state'], 'waiting')

    def test_patrol_takes_new_assignments_only(self) -> None:
        for at, who, auto in (('2026-12-23T03:23:26Z', 'me', True), ('2026-12-22T14:59:59Z', 'me', False),
                              ('2026-12-23T03:23:26Z', 'bob', False)):
            nodes = [{'createdAt': at, 'assignee': {'login': who}}]
            self.assertIs(self.state(timelineItems={'nodes': nodes})['auto'], auto, (at, who))


class Status(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(daemon, 'STATE', self.home / 'sessions')
        self.patch(daemon, 'PATROL', self.home / 'patrol')
        self.patch(daemon.notify_mod, 'MEMOS', self.home / 'memos')
        self.patch(daemon, 'patrol_blocked', lambda: None)
        # Never look at the real clones or GitHub from here.
        self.patch(daemon, 'clone_cache', {})
        self.patch(daemon.notify_mod, 'HOME', self.home)
        self.patch(daemon.notify_mod, 'ROS_CACHE', self.home / 'ros.json')
        self.patch(daemon.notify_mod, 'home_mounts', lambda *a: [])
        self.patch(daemon.notify_mod, 'ALLOWED_OWNERS', ('o',))
        self.patch(daemon.notify_mod, 'gh_json', self.no_github)
        (self.home / 'patrol').mkdir()
        (self.home / 'memos').mkdir()
        self.patch(daemon, 'github_cache', {})

    def test_session_open_in_vscode_shows(self) -> None:
        self.patch(daemon, 'github_status', lambda wanted: {'o/r#1': {'state': 'waiting', 'kind': 'pr'}})
        rec = {'session': 's1', 'github': 'o/r#1', 'name': 'n', 'url': 'https://claude.ai/code/session_x'}
        daemon.notify_mod.remember('o/r#1', rec)
        live = {'entrypoint': 'claude-vscode', 'status': 'idle'}
        self.patch(daemon.notify_mod, 'live_session', lambda session: live)
        entry = daemon.status(['O/R#1'])['targets']['o/r#1']
        self.assertEqual((entry['state'], entry['known'], entry['session']), ('waiting', True, 'n'))
        for live['status'], state in (('waiting', 'ready'), ('busy', 'working')):
            self.assertEqual(daemon.status(['o/r#1'])['targets']['o/r#1']['state'], state)

    def test_answered_session_left_open_is_no_draft(self) -> None:
        self.patch(daemon, 'github_status', lambda wanted: {'o/r#1': {'state': 'waiting', 'kind': 'pr'}})
        self.patch(daemon.notify_mod, 'UNTIL_USER', self.home / 'until-user')
        for d in ('sessions', 'until-user'):
            (self.home / d).mkdir()
        rec = {'github': 'O/r#1', 'session': 's1', 'pid': 1, 'name': 'n', 'url': 'u', 'tmux': 't', 'cwd': '/'}
        (self.home / 'sessions' / 'a.json').write_text(json.dumps(rec))
        live = {'status': 'idle'}
        self.patch(daemon.notify_mod, 'session_info', lambda pid: live)
        memo, flag = self.home / 'memos' / 'x.md', self.home / 'until-user' / 's1'

        def states() -> tuple[str, str]:
            return daemon.status(['o/r#1'])['targets']['o/r#1']['state'], daemon.live_here()['o/r#1']['state']

        self.assertEqual(states(), ('waiting', 'idle'))
        entry = daemon.status(['o/r#1'])['targets']['o/r#1']
        self.assertEqual((entry['url'], entry['session'], entry.get('pc')), ('u', 'n', None))
        # It asks, or works.
        for live['status'], state in (('waiting', 'ready'), ('busy', 'working')):
            self.assertEqual(states(), (state, state))
        live['status'] = 'idle'
        # The user has not answered yet.
        flag.write_text('0')
        self.assertEqual(states(), ('ready', 'ready'))
        # The hook marks the answer; the flag stays until the next --gc.
        flag.with_name('s1.released').write_text('0')
        self.assertEqual(states(), ('waiting', 'idle'))
        # The draft is still open.
        memo.write_text('---\nstatus: open\ngithub: o/r#1\n---\n')
        self.assertEqual(states(), ('ready', 'ready'))
        memo.write_text('---\nstatus: done\ngithub: o/r#1\n---\n')
        self.assertEqual(states(), ('waiting', 'idle'))
        # The patrol noted its start, not its end.
        started = {'ts': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'started': {'target': 'o/r#1'}}
        (self.home / 'patrol' / 'log.jsonl').write_text(json.dumps(started) + '\n')
        self.assertEqual(states(), ('waiting', 'idle'))
        # Without GitHub the way to the session stays.
        self.patch(daemon, 'github_status', lambda wanted: {})
        entry = daemon.status(['o/r#1'])['targets']['o/r#1']
        self.assertEqual((entry['label'], entry['url']), ('セッションあり', 'u'))

    def test_session_of_an_issue_shows_at_its_pull_request(self) -> None:
        github = {
            'o/r#1': {'state': 'pr', 'kind': 'issue', 'label': 'PR 作成済み（#7）', 'link': 'l'},
            'o/r#7': {'state': 'waiting', 'kind': 'pr', 'issues': ['o/r#1']},
        }  # yapf: disable
        self.patch(daemon, 'github_status', lambda wanted: {t: dict(github[t]) for t in wanted})
        memo = self.home / 'memos' / 'x.md'
        memo.write_text('---\nstatus: open\n---\nhttps://github.com/o/r/pull/7\n')
        rec = {'session': 's1', 'github': 'o/r#1', 'name': 'n', 'url': 'https://claude.ai/code/session_x'}
        daemon.notify_mod.remember('o/r#1', rec)
        live = {'entrypoint': 'claude-vscode', 'status': 'waiting'}
        self.patch(daemon.notify_mod, 'live_session', lambda session: live)
        for wanted in (['o/r#7'], ['o/r#1', 'o/r#7']):
            entry = daemon.status(wanted)['targets']['o/r#7']
            self.assertEqual((entry['state'], entry['url'], entry['via']), ('ready', rec['url'], 'o/r#1'))
            self.assertNotIn('issues', entry)
        self.assertEqual(daemon.status(['o/r#1'])['targets']['o/r#1']['label'], 'PR 作成済み（#7）')
        # Of two issues, everything comes from the one at work. A follow-up to a pull request is no issue.
        github['o/r#7']['issues'] = ['o/r#2', 'o/r#1']
        github['o/r#9'] = {'state': 'waiting', 'kind': 'pr', 'issues': ['o/r#7']}
        self.patch(daemon, 'live_elsewhere', lambda: {'o/r#2': {'state': 'idle', 'pc': 'B', 'url': 'b', 'reason': ''}})
        entry = daemon.status(['o/r#7', 'o/r#9'])['targets']['o/r#7']
        self.assertEqual((entry['url'], entry['via'], entry.get('pc')), (rec['url'], 'o/r#1', None))
        self.patch(daemon, 'live_elsewhere', dict)
        # Once the session has ended, a draft of the pull request itself opens, else that session again.
        self.patch(daemon.notify_mod, 'live_session', lambda session: None)
        entry = daemon.status(['o/r#7'])['targets']['o/r#7']
        self.assertEqual((entry['state'], entry.get('known'), entry.get('via')), ('draft', None, None))
        memo.unlink()
        entry = daemon.status(['o/r#7'])['targets']['o/r#7']
        self.assertEqual((entry['known'], entry['via']), (True, 'o/r#1'))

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

    def test_submitted_review_requested_again_is_not_a_draft(self) -> None:
        self.assertEqual(self.pending_status(pr(users=['me'], reviewed=['me']))['state'], 'todo')

    def test_reviewed_is_not_read_from_latest_reviews(self) -> None:
        # GitHub leaves out of latestReviews whoever is requested again.
        self.assertNotIn('latestReviews', daemon.GITHUB_FIELDS)
        item = pr(users=['me'], reviewed=['me'])
        item['latestReviews'] = {'nodes': []}
        self.assertTrue(daemon.github_state(item, 'me')['reviewed'])

    def test_pending_review_still_there_is_a_draft(self) -> None:
        for reviewed in ((), ('me',)):
            item = pr(users=['me'], reviewed=reviewed, pending=[6425115315])
            self.assertEqual(self.pending_status(item)['state'], 'draft')

    def test_draft_waits_while_it_is_the_turn_of_the_author(self) -> None:
        for item in (pr(reviewed=['me'], pending=[6425115315]), pr(teams=[('o', 'x')],
                                                                   draft=True), pr(users=['me'], draft=True)):
            entry = self.pending_status(item)
            # The way to the draft stays.
            self.assertEqual((entry['state'], entry['start']), ('waiting', True))
            self.assertIn('未投稿の下書きあり', entry['reason'])
            self.assertNotIn('theirs', entry)
        # My own pull request is a draft of mine.
        self.assertNotIn('theirs', daemon.github_state(pr(author='me', users=['x'], draft=True), 'me'))
        # They asked something: the answer waits for me, whoever has the turn on the review.
        memo = self.home / 'memos' / 'x-reply.md'
        memo.write_text('---\nstatus: open\ngithub: o/r#1\n---\n')
        self.assertEqual(self.pending_status(item)['state'], 'draft')
        memo.write_text('---\nstatus: done\ngithub: o/r#1\n---\n')
        self.assertEqual(self.pending_status(item)['state'], 'waiting')

    def test_draft_on_an_approved_one_keeps_the_merge_label(self) -> None:
        entry = self.pending_status(pr(reviewed=['me'], pending=[6425115315], verdicts=('APPROVED',)))
        self.assertEqual((entry['state'], entry.get('label')), ('waiting', 'マージ待ち'))

    def test_unknown_github_state_keeps_the_draft(self) -> None:
        target = 'o/r#1'
        (self.home / 'patrol' / 'pending.json').write_text(json.dumps({target: {'id': 7}}))
        self.assertEqual(daemon.status([])['targets'][target]['state'], 'draft')

    def no_github(self, path: str) -> object:
        raise AssertionError(f'status() asked GitHub: {path}')

    def test_repository_without_a_clone_offers_no_draft(self) -> None:
        # The ROS check is read from notify's cache, however old; GitHub is never asked.
        old = time.time() - 10 * daemon.notify_mod.ROS_TTL
        (self.home / 'ros.json').write_text(
            json.dumps({
                'o/drv': {
                    'ros': True,
                    'at': old
                },
                'o/r': {
                    'ros': False,
                    'at': old
                }
            }))
        scans = []
        real_index = daemon.notify_mod.clone_index
        self.patch(daemon.notify_mod, 'clone_index', lambda: scans.append(1) or real_index())
        targets_asked = ['O/drv#1', 'o/r#2', 'x/y#3', 'o/new#4']
        for target in targets_asked:
            daemon.github_cache[target.lower()] = (time.time() + 3600, daemon.github_state(pr(users=['me']), 'me'))
        targets = daemon.status(targets_asked)['targets']
        self.assertEqual(targets['o/drv#1']['state'], 'needs_clone')
        self.assertEqual(targets['o/drv#1']['reason'], 'ws に clone が要る')
        self.assertNotIn('request', targets['o/drv#1'])
        self.assertNotIn('patrol', targets['o/drv#1'])
        self.assertTrue(targets['o/r#2']['request'])
        self.assertEqual((targets['x/y#3']['state'], targets['x/y#3']['reason']),
                         ('needs_clone', 'clone が無い（許可外の owner）'))
        # Not in the cache: notify decides when ▶ is pressed.
        self.assertEqual((targets['o/new#4']['state'], targets['o/new#4']['request']), ('todo', True))
        spawned = []
        self.patch(daemon, 'spawn_session', lambda *a: spawned.append(a))
        self.assertEqual(daemon.draft('o/drv#1')[0], 409)
        self.assertEqual(daemon.draft('x/y#3')[0], 409)
        self.assertEqual(daemon.draft('o/r#2')[0], 200)
        self.assertEqual([a[0] for a in spawned], ['o/r#2'])
        # The local clones are scanned once per CLONE_TTL.
        self.assertEqual(len(scans), 1)
        # Patrol's mark labels it too; once cloned (any owner, any folder name), the draft is offered again.
        (self.home / 'patrol' / 'seen.json').write_text(
            json.dumps({'pr:o/new#4': {
                'needs_clone': True,
                'reason': 'x'
            }}))
        self.assertEqual(daemon.status(['o/new#4'])['targets']['o/new#4']['state'], 'needs_clone')
        git_clone(self.home / 'work' / 'other-name', 'git@github.com:o/new.git')
        git_clone(self.home / 'work' / 'y', 'https://github.com/X/Y')
        self.patch(daemon, 'clone_cache', {})
        targets = daemon.status(['o/new#4', 'x/y#3'])['targets']
        self.assertTrue(targets['o/new#4']['request'])
        self.assertTrue(targets['x/y#3']['request'])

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
        f.write_text(f'a {self.home}/pochi\\040robot fuse.sshfs rw 0 0\nb / ext4 rw 0 0\nc {self.home} ext4 rw 0 0\n'
                     'd /mnt/robot fuse.sshfs rw 0 0\ne /mnt/disk ext4 rw 0 0\n')
        self.assertEqual(notify.home_mounts(str(f)), [self.home / 'pochi robot', pathlib.Path('/mnt/robot')])

    def test_memo_path_through_a_link_to_the_robot_is_skipped(self) -> None:
        (self.home / 'albion_robot' / 'ros' / 'src' / 'x').mkdir(parents=True)
        (self.home / 'ros').symlink_to(self.home / 'albion_robot' / 'ros')
        self.assertIsNone(notify.workdir({'paths': ['ros/src/x']}, mounts=[]))


def git_clone(d: pathlib.Path, origin: str, built: bool = True) -> pathlib.Path:
    """Make a clone with the origin; with built, the workspace above its src gets a build folder."""
    d.mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', str(d)], check=True)
    subprocess.run(['git', '-C', str(d), 'remote', 'add', 'origin', origin], check=True)
    for p in d.parents:
        if built and p.name == 'src':
            (p.parent / 'build').mkdir(exist_ok=True)
            break
    return d


class Locate(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(notify, 'HOME', self.home)
        self.patch(notify, 'ROS_CACHE', self.home / 'ros.json')
        self.patch(notify, 'ALLOWED_OWNERS', ('o', 'sbgisen'))
        self.gh = {}
        self.asked = []
        self.patch(notify, 'gh_json', self.fake_gh)

    def fake_gh(self, path: str) -> object:
        self.asked.append(path)
        return self.gh.get(path)

    def tree(self, *paths: str, truncated: bool = False, repo: str = 'o/repo') -> None:
        self.gh[f'repos/{repo}/git/trees/HEAD?recursive=1'] = {
            'tree': [{
                'path': p
            } for p in paths],
            'truncated': truncated
        }

    def test_workspace_clone(self) -> None:
        git_clone(self.home / 'ws' / 'src' / 'group' / 'repo', 'git@github.com:o/repo.git')
        git_clone(self.home / 'x_robot' / 'src' / 'repo', 'git@github.com:o/repo.git')
        git_clone(self.home / 'other' / 'src' / 'repo', 'git@github.com:someone/repo.git')
        git_clone(self.home / 'mnt' / 'src' / 'repo', 'git@github.com:o/repo.git')
        (self.home / 'sub' / 'src' / 'repo').mkdir(parents=True)
        (self.home / 'sub' / 'build').mkdir()
        (self.home / 'sub' / 'src' / 'repo' / '.git').write_text('gitdir: elsewhere\n')
        self.assertEqual(notify.locate('o/repo', 'o/repo#1', mounts=[self.home / 'mnt']),
                         notify.Place(self.home / 'ws'))
        self.assertEqual(notify.locate('O/Repo', mounts=[self.home / 'mnt']).cwd, self.home / 'ws')
        self.assertEqual(self.asked, [])

    def test_clones_are_found_by_origin_not_folder_name(self) -> None:
        git_clone(self.home / 'soar' / 'src' / 'emcl2', 'git@github.com:sbgisen/emcl2_ros2.git', built=False)
        (self.home / 'soar' / 'src' / 'emcl2' / 'package.xml').write_text('')
        git_clone(self.home / 'deep' / 'src' / 'a' / 'b' / 'drv', 'ssh://git@github.com/SBGISEN/Drv/')
        git_clone(self.home / 'deeper' / 'src' / 'a' / 'b' / 'c' / 'far', 'git@github.com:sbgisen/far.git')
        self.assertEqual(notify.locate('sbgisen/emcl2_ros2', mounts=[]), notify.Place(self.home / 'soar'))
        self.assertEqual(notify.locate('sbgisen/drv', mounts=[]).cwd, self.home / 'deep')
        self.tree('package.xml', repo='sbgisen/far')
        self.assertEqual(notify.locate('sbgisen/far', mounts=[]).why, 'needs-clone')
        self.assertEqual(notify.origin_repo(self.home / 'soar' / 'src' / 'emcl2'), 'sbgisen/emcl2_ros2')

    def test_folders_with_src_that_are_not_workspaces(self) -> None:
        git_clone(self.home / 'mmseg-venv' / 'src' / 'repo', 'git@github.com:o/repo.git', built=False)
        (self.home / 'mmseg-venv' / 'pyvenv.cfg').write_text('')
        (self.home / 'mmseg-venv' / 'build').mkdir()
        (self.home / 'mmseg-venv' / 'src' / 'repo' / 'package.xml').write_text('')
        git_clone(self.home / 'tools' / 'src' / 'repo', 'git@github.com:o/repo.git', built=False)
        self.tree('package.xml')
        self.assertEqual(notify.locate('o/repo', mounts=[]).why, 'needs-clone')
        # Built once, or never built but holding a ROS package (~/soar).
        (self.home / 'tools' / 'log').mkdir()
        self.assertEqual(notify.locate('o/repo', mounts=[]).cwd, self.home / 'tools')
        (self.home / 'tools' / 'log').rmdir()
        git_clone(self.home / 'tools' / 'src' / 'pkgs', 'git@github.com:o/pkgs.git', built=False)
        (self.home / 'tools' / 'src' / 'pkgs' / 'a' / 'b').mkdir(parents=True)
        (self.home / 'tools' / 'src' / 'pkgs' / 'a' / 'b' / 'package.xml').write_text('')
        self.assertEqual(notify.locate('o/repo', mounts=[]).cwd, self.home / 'tools')

    def test_links_to_the_robot_side_are_left_out(self) -> None:
        git_clone(self.home / 'albion_robot' / 'ros' / 'src' / 'repo', 'git@github.com:o/repo.git')
        (self.home / 'albion').symlink_to(self.home / 'albion_robot' / 'ros')
        git_clone(self.home / 'pochi' / 'src' / 'real', 'git@github.com:o/other.git')
        (self.home / 'pochi' / 'src' / 'repo').symlink_to(self.home / 'albion_robot' / 'ros' / 'src' / 'repo')
        git_clone(self.home / 'mnt' / 'work' / 'repo', 'git@github.com:o/repo.git')
        (self.home / 'work').symlink_to(self.home / 'mnt' / 'work')
        mounts = [self.home / 'mnt']
        self.tree('README.md')
        # Neither the linked workspace, the linked clone, nor ~/work on a mount; nothing to clone into either.
        self.assertEqual(notify.locate('o/repo', mounts=mounts).why, 'off-limits')
        self.assertEqual(notify.clone_index(mounts), {'o/other': [('ws', self.home / 'pochi' / 'src' / 'real')]})
        self.assertIsNone(notify.usable(self.home / 'work' / 'repo', mounts))
        self.assertEqual(notify.usable(self.home / 'pochi', mounts), self.home / 'pochi')

    def two_workspaces(self) -> None:
        git_clone(self.home / 'albion' / 'src' / 'repo', 'https://github.com/o/repo')
        git_clone(self.home / 'orion' / 'src' / 'drivers' / 'repo', 'git@github.com:o/repo.git')
        (self.home / 'albion' / 'install').mkdir()

    def test_several_workspaces_go_by_the_pull_request(self) -> None:
        self.two_workspaces()
        self.gh['repos/o/repo/pulls/5'] = {'title': 'Fix timestamps', 'body': 'Seen on Orion.', 'head': {'ref': 'x'}}
        self.assertEqual(notify.locate('o/repo', 'o/repo#5', mounts=[]),
                         notify.Place(self.home / 'orion', (self.home / 'albion',)))
        self.gh['repos/o/repo/pulls/5'] = {'title': 'Fix', 'body': None, 'head': {'ref': 'feature/orion_imu'}}
        self.assertEqual(notify.locate('o/repo', 'o/repo#5', mounts=[]).cwd, self.home / 'orion')
        # The branch or a [] in the title goes before the body.
        self.gh['repos/o/repo/issues/6'] = {'title': '[orion] bridge', 'body': 'Like on albion.'}
        self.assertEqual(notify.locate('o/repo', 'o/repo#6', mounts=[]).cwd, self.home / 'orion')
        self.assertEqual(self.asked[-2:], ['repos/o/repo/pulls/6', 'repos/o/repo/issues/6'])
        # Both named: the one with an install directory, as without any.
        self.gh['repos/o/repo/issues/6'] = {'title': 'bridge', 'body': 'albion-orion'}
        self.assertEqual(notify.locate('o/repo', 'o/repo#6', mounts=[]).cwd, self.home / 'albion')

    def test_workspace_names_with_separators_and_generic_names(self) -> None:
        git_clone(self.home / 'albion_ws' / 'src' / 'repo', 'git@github.com:o/repo.git')
        git_clone(self.home / 'ws' / 'src' / 'repo', 'git@github.com:o/repo.git')
        (self.home / 'ws' / 'install').mkdir()
        self.gh['repos/o/repo/pulls/1'] = {'title': 'x', 'body': '', 'head': {'ref': 'fix/albion-ws-imu'}}
        self.assertEqual(notify.locate('o/repo', 'o/repo#1', mounts=[]).cwd, self.home / 'albion_ws')
        # "ws" is too common a word to pick ~/ws by; the old rule (install) picks it.
        self.gh['repos/o/repo/pulls/2'] = {'title': 'x', 'body': 'build the ws, not albion', 'head': {'ref': 'x'}}
        self.assertEqual(notify.locate('o/repo', 'o/repo#2', mounts=[]).cwd, self.home / 'ws')
        self.gh['repos/o/repo/pulls/3'] = {'title': 'x', 'body': 'albion_ws only', 'head': {'ref': 'x'}}
        self.assertEqual(notify.locate('o/repo', 'o/repo#3', mounts=[]).cwd, self.home / 'albion_ws')

    def test_several_workspaces_without_a_name_keep_the_old_rule(self) -> None:
        self.two_workspaces()
        self.gh['repos/o/repo/pulls/5'] = {'title': 'orion', 'body': 'albionic', 'head': {'ref': 'fix/1'}}
        self.assertEqual(notify.locate('o/repo', 'o/repo#5', mounts=[]),
                         notify.Place(self.home / 'albion', (self.home / 'orion',)))
        # Reading GitHub failed: the old rule too.
        self.assertEqual(notify.locate('o/repo', 'o/repo#7', mounts=[]).cwd, self.home / 'albion')
        (self.home / 'albion' / 'install').rmdir()
        for ws, at in (('albion/src/repo', 2000), ('orion/src/drivers/repo', 1000)):
            (self.home / ws / '.git' / 'index').write_text('')
            os.utime(self.home / ws / '.git' / 'index', (at, at))
        self.assertEqual(notify.locate('o/repo', 'o/repo#7', mounts=[]).cwd, self.home / 'albion')
        os.utime(self.home / 'orion/src/drivers/repo/.git/index', (3000, 3000))
        self.assertEqual(notify.locate('o/repo', 'o/repo#7', mounts=[]).cwd, self.home / 'orion')

    def test_work_clone(self) -> None:
        git_clone(self.home / 'work' / 'repo', 'https://github.com/o/repo.git')
        self.assertEqual(notify.locate('o/repo', mounts=[]), notify.Place(self.home / 'work' / 'repo'))
        self.assertEqual(self.asked, [])

    def test_other_clone_in_home(self) -> None:
        git_clone(self.home / 'Documents' / 'repo', 'git@github.com:o/repo.git')
        self.assertEqual(notify.locate('o/repo', mounts=[]), notify.Place(self.home / 'Documents' / 'repo'))

    def test_missing_ros_repository_needs_a_clone(self) -> None:
        self.tree('README.md', 'src/pkg/package.xml')
        self.assertEqual(notify.locate('o/repo', mounts=[]), notify.Place(None, why='needs-clone'))
        self.assertEqual(notify.offline_state('o/repo', notify.clone_index([]), mounts=[]), 'needs-clone')

    def test_missing_other_repository_is_cloned_to_work(self) -> None:
        self.tree('README.md', 'setup.py', 'docs/package.xml.md')
        self.assertEqual(notify.locate('o/repo', mounts=[]),
                         notify.Place(self.home / 'work' / 'repo', clone_to=self.home / 'work' / 'repo'))
        self.assertIsNone(notify.offline_state('o/repo', {}, mounts=[]))

    def test_unknown_is_not_taken_for_ros(self) -> None:
        self.assertEqual(notify.locate('o/repo', mounts=[]).why, 'unknown')
        self.tree('README.md', truncated=True)
        self.assertEqual(notify.locate('o/repo', mounts=[]).why, 'unknown')
        self.assertFalse((self.home / 'ros.json').exists())
        self.assertIsNone(notify.offline_state('o/repo', {}, mounts=[]))

    def test_ros_check_is_cached_for_a_day(self) -> None:
        self.tree('README.md')
        self.assertIs(notify.repo_is_ros('o/repo'), False)
        self.tree('package.xml')
        self.assertIs(notify.repo_is_ros('O/Repo'), False)
        self.assertEqual(len(self.asked), 1)
        cache = json.loads((self.home / 'ros.json').read_text())
        cache['o/repo']['at'] -= notify.ROS_TTL + 1
        (self.home / 'ros.json').write_text(json.dumps(cache))
        # A day after "not ROS", it is asked again before cloning.
        self.assertEqual(notify.locate('o/repo', mounts=[]).why, 'needs-clone')

    def test_other_owners_are_not_cloned(self) -> None:
        self.tree('README.md', repo='stranger/repo')
        self.assertEqual(notify.locate('stranger/repo', mounts=[]), notify.Place(None, why='not-allowed'))
        self.assertEqual(self.asked, [])
        self.assertEqual(notify.offline_state('stranger/repo', {}, mounts=[]), 'not-allowed')
        # A clone the user put there opens, whoever owns the repository.
        git_clone(self.home / 'work' / 'theirs', 'git@github.com:stranger/repo.git')
        self.assertEqual(notify.locate('stranger/repo', mounts=[]), notify.Place(self.home / 'work' / 'theirs'))
        self.assertIsNone(notify.offline_state('stranger/repo', notify.clone_index([]), mounts=[]))

    def test_work_folder_of_another_repository_is_left_alone(self) -> None:
        git_clone(self.home / 'work' / 'repo', 'git@github.com:someone/repo.git')
        self.tree('README.md')
        self.assertEqual(notify.locate('o/repo', mounts=[]).why, 'taken')

    def test_target_parts(self) -> None:
        self.gh['repos/o/repo/pulls/1'] = {'title': 'T', 'body': 'B', 'head': {'ref': 'feature/x'}}
        self.assertEqual(notify.target_parts('o/repo#1'), ('feature/x', 'T', 'B'))
        self.gh['repos/o/repo/issues/2'] = {'title': 'T', 'body': None}
        self.assertEqual(notify.target_parts('o/repo#2'), ('', 'T', ''))
        self.assertEqual(notify.target_parts('o/repo#3'), ('', '', ''))

    def test_origin_url_parsing(self) -> None:
        d = self.home / 'c'
        (d / '.git').mkdir(parents=True)
        (d / '.git' / 'config').write_text(
            '[core]\n\turl = nope\n[remote "upstream"]\n\turl = git@github.com:a/b.git\n'
            '[remote "origin"]\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
            '\turl = https://user@github.com/O/R.git\n')
        self.assertEqual(notify.origin_repo(d), 'o/r')
        (d / '.git' / 'config').write_text('[remote "origin"]\n\turl = git@gitlab.com:o/r.git\n')
        self.assertIsNone(notify.origin_repo(d))


class Clone(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(notify, 'ALLOWED_OWNERS', ('o',))
        self.dest = self.home / 'work' / 'tool'

    def test_clone_goes_to_a_hidden_folder_first(self) -> None:
        seen = []

        def run_clone(repo: str, dest: pathlib.Path) -> None:
            seen.append(dest)
            git_clone(dest, f'https://github.com/{repo}.git')

        self.patch(notify, 'run_clone', run_clone)
        notify.clone_repo('o/tool', self.dest)
        self.assertEqual(seen, [self.home / 'work' / f'.tool.cloning-{os.getpid()}'])
        self.assertEqual(notify.origin_repo(self.dest), 'o/tool')
        self.assertEqual(sorted(p.name for p in (self.home / 'work').iterdir()), ['tool'])

    def test_failure_removes_the_hidden_folder(self) -> None:
        for error, origin in (('boom', 'https://github.com/o/tool.git'), (None, 'https://github.com/o/other.git')):

            def run_clone(repo: str, dest: pathlib.Path) -> str | None:
                git_clone(dest, origin)
                return error

            self.patch(notify, 'run_clone', run_clone)
            with self.assertRaises(SystemExit):
                notify.clone_repo('o/tool', self.dest)
            self.assertEqual(list((self.home / 'work').iterdir()), [])

    def test_timeout_kills_the_clone_and_removes_the_folder(self) -> None:
        real = subprocess.Popen
        self.patch(notify, 'CLONE_TIMEOUT', 0.3)
        self.patch(notify.subprocess, 'Popen',
                   lambda cmd, **k: real(['sh', '-c', f'mkdir -p {cmd[4]}; sleep 30'], **k))
        start = time.time()
        with self.assertRaises(SystemExit) as raised:
            notify.clone_repo('o/tool', self.dest)
        self.assertLess(time.time() - start, 10)
        self.assertIn('timed out', str(raised.exception.code))
        self.assertEqual(list((self.home / 'work').iterdir()), [])

    def test_other_owners_are_never_cloned(self) -> None:
        self.patch(notify, 'run_clone', lambda *a: self.fail('cloned'))
        with self.assertRaises(SystemExit):
            notify.clone_repo('stranger/tool', self.dest)


class GhJson(unittest.TestCase):

    def test_get_only(self) -> None:
        done = subprocess.CompletedProcess([], 0, '{"a": 1}', '')
        with mock.patch.object(notify.subprocess, 'run', return_value=done) as run:
            self.assertEqual(notify.gh_json('repos/o/r'), {'a': 1})
        self.assertEqual(run.call_args[0][0], ['gh', 'api', '--method', 'GET', 'repos/o/r'])
        with mock.patch.object(notify.subprocess,
                               'run',
                               return_value=subprocess.CompletedProcess([], 1, '', 'HTTP 404')):
            self.assertIsNone(notify.gh_json('repos/o/r'))


class Trust(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.patch(notify, 'HOME', self.home)
        self.patch(notify, 'LOCKS', self.home / 'locks')
        self.ws = self.home / 'ws'
        self.ws.mkdir()
        self.f = self.home / '.claude.json'

    def write(self, value: object, mode: int = 0o600) -> None:
        self.f.write_text(value if isinstance(value, str) else json.dumps(value))
        os.chmod(self.f, mode)

    def trust(self, *folders: pathlib.Path, mounts: list | None = None) -> str | None:
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CONFIG_DIR'}
        with mock.patch.dict(os.environ, env, clear=True):
            return notify.trust_folders(list(folders) or [self.ws], mounts=mounts or [])

    def test_creates_a_missing_entry_and_keeps_the_rest(self) -> None:
        other = {'allowedTools': ['x'], 'hasTrustDialogAccepted': False}
        self.write({'numStartups': 3, 'projects': {'/elsewhere': {'a': 1}, str(self.ws): other}})
        robot = self.home / 'x_robot'
        robot.mkdir()
        self.assertIsNone(self.trust(self.ws, self.home / 'new', robot))
        data = json.loads(self.f.read_text())
        self.assertEqual(data['numStartups'], 3)
        self.assertEqual(
            data['projects'], {
                '/elsewhere': {
                    'a': 1
                },
                str(self.ws): {
                    **other, 'hasTrustDialogAccepted': True
                },
                str(self.home / 'new'): {
                    'hasTrustDialogAccepted': True
                },
            })
        self.assertEqual(oct(os.stat(self.f).st_mode & 0o777), '0o600')
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ['.claude.json', 'locks', 'ws', 'x_robot'])
        self.assertTrue((self.home / 'locks' / 'claude-json.lock').exists())

    def test_projects_key_is_added(self) -> None:
        self.write({'numStartups': 1}, mode=0o640)
        self.trust()
        self.assertEqual(json.loads(self.f.read_text())['projects'], {str(self.ws): {'hasTrustDialogAccepted': True}})
        self.assertEqual(oct(os.stat(self.f).st_mode & 0o777), '0o640')

    def test_already_trusted_is_not_written(self) -> None:
        self.write({'projects': {str(self.ws): {'hasTrustDialogAccepted': True}}})
        os.utime(self.f, (1, 1))
        self.trust()
        self.assertEqual(os.stat(self.f).st_mtime, 1)

    def test_broken_or_missing_file_is_left_alone(self) -> None:
        self.write('{"projects": ')
        self.assertIn('could not read', self.trust())
        self.assertEqual(self.f.read_text(), '{"projects": ')
        self.f.unlink()
        self.assertIn('could not read', self.trust())
        self.assertFalse(self.f.exists())
        self.write({'projects': []})
        self.assertIn('no projects', self.trust())
        self.assertEqual(json.loads(self.f.read_text()), {'projects': []})

    def test_a_write_in_between_is_read_again(self) -> None:
        self.write({'numStartups': 1})
        real_dump, calls = json.dump, []

        def dump(data: object, out: object, **k: object) -> None:
            calls.append(1)
            if len(calls) == 1:
                # Claude Code writes the file while this one is being written.
                self.f.write_text(json.dumps({'numStartups': 2, 'extra': True}))
            real_dump(data, out, **k)

        with mock.patch.object(notify.json, 'dump', dump):
            self.assertIsNone(self.trust())
        data = json.loads(self.f.read_text())
        self.assertEqual((data['numStartups'], data['extra']), (2, True))
        self.assertEqual(data['projects'], {str(self.ws): {'hasTrustDialogAccepted': True}})
        self.assertEqual(len(calls), 2)
        self.assertEqual([p.name for p in self.home.iterdir() if p.name.endswith('.tmp')], [])

    def test_entry_lost_after_the_write_is_reported(self) -> None:
        self.write({'numStartups': 1})
        real_replace = os.replace

        def replace(src: object, dst: object) -> None:
            real_replace(src, dst)
            # Claude Code puts back what it had read before.
            self.f.write_text(json.dumps({'numStartups': 1}))

        with mock.patch.object(notify.os, 'replace', replace):
            self.assertIn('did not stay', self.trust())

    def test_place_follows_claude_config_dir(self) -> None:
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': '/c'}):
            self.assertEqual(notify.claude_config(), pathlib.Path('/c/.claude.json'))
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CONFIG_DIR'}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(notify.claude_config(), self.home / '.claude.json')
        self.assertIn('CLAUDE_CONFIG_DIR', notify.KEEP_ENV)


class Labels(TempHome):

    def test_same_as_the_title_hook(self) -> None:
        spec = importlib.util.spec_from_file_location(
            'stp', BIN.parent.parent / '.claude' / 'hooks' / 'session_title_prefix.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        with mock.patch.dict(os.environ, {'HOME': str(self.home)}):
            for p in (self.home / 'albion', self.home / 'work' / 'lidar-colorization', self.home,
                      pathlib.Path('/opt/x')):
                self.assertEqual(notify.folder_label(p), hook.folder_label(str(p)), p)
            self.assertEqual(notify.folder_label(self.home / 'work' / 'lidar-colorization'), 'work/lidar-colorization')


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

    def test_always_opus(self) -> None:
        with mock.patch.object(notify.model_routing, 'effort', return_value='xhigh') as effort:
            self.assertEqual(notify.model_args(), ['--model', 'opus', '--effort', 'xhigh'])
        effort.assert_called_once_with('work')
        with mock.patch.object(notify.model_routing, 'effort', return_value=None):
            self.assertEqual(notify.model_args(), ['--model', 'opus'])
        self.assertFalse(hasattr(notify, 'FABLE_LIMIT'))


class Questions(TempHome):

    def line(self, *blocks: dict, role: str = 'assistant') -> str:
        return json.dumps({'type': role, 'message': {'content': list(blocks)}})

    def test_pending_and_answered(self) -> None:
        f = self.home / 't.jsonl'
        use = {'type': 'tool_use', 'name': 'AskUserQuestion', 'id': 'a'}
        other = {'type': 'tool_use', 'name': 'Bash', 'id': 'b'}
        f.write_text('\n'.join([self.line(other), self.line(use), 'garbage']))
        self.assertEqual(notify.read_transcript(f)[:2], (True, False))
        f.write_text('\n'.join([self.line(use), self.line({'type': 'tool_result', 'tool_use_id': 'a'}, role='user')]))
        self.assertEqual(notify.read_transcript(f)[:2], (False, True))
        self.assertEqual(notify.read_transcript(None)[:2], (False, False))

    def result(self, text: str) -> str:
        return json.dumps({
            'type': 'user',
            'message': {
                'role': 'user',
                'content': [{
                    'type': 'tool_result',
                    'tool_use_id': 't',
                    'content': [{
                        'type': 'text',
                        'text': text
                    }]
                }]
            }
        })

    def notification(self, task: str, status: str) -> str:
        text = (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>t</tool-use-id>\n'
                f'<status>{status}</status>\n<summary>x</summary>\n</task-notification>')
        return json.dumps({'type': 'user', 'message': {'role': 'user', 'content': text}})

    def test_background_work(self) -> None:
        f = self.home / 't.jsonl'
        started = [
            self.result('Command running in background with ID: bo0uvb38f. Output is being written to: /tmp/x'),
            self.result(
                'Command did not complete within its 120s timeout and was moved to the background (ID: bks2nw309).'),
            self.result('Async agent launched successfully. (internal)\nagentId: agentnine (internal ID)'),
            self.result('Monitor started (task b3kx7fd8i, expires in 30m unless the source ends first)'),
        ]
        f.write_text('\n'.join(started))
        self.assertEqual(notify.read_transcript(f).background, {'bo0uvb38f', 'bks2nw309', 'agentnine', 'b3kx7fd8i'})
        ended = [
            self.notification('bo0uvb38f', 'completed'),
            self.notification('agentnine', 'failed'),
            self.notification('b3kx7fd8i', 'running'),
            self.result('{"message":"Successfully stopped task: bks2nw309 (sleep 30)"}'),
        ]
        f.write_text('\n'.join(started + ended))
        self.assertEqual(notify.read_transcript(f).background, {'b3kx7fd8i'})
        # The text quoted in a prompt or a reply does not count.
        f.write_text(
            json.dumps({
                'type': 'assistant',
                'message': {
                    'role': 'assistant',
                    'content': [{
                        'type': 'text',
                        'text': 'Command running in background with ID: bx'
                    }]
                }
            }))
        self.assertEqual(notify.read_transcript(f).background, frozenset())

    def wait(self, steps: list) -> tuple[str, int]:
        """wait_for_question over (status, background ids) per poll; the outcome and the polls used."""
        polls = iter(steps)
        current = {}

        def status(pid: int) -> str | None:
            current['step'] = next(polls, (None, ()))
            return current['step'][0]

        self.patch(notify, 'live_status', status)
        self.patch(notify, 'transcript', lambda session, cwd: None)
        self.patch(notify,
                   'read_transcript',
                   lambda path, since=0: notify.Transcript(False, False, frozenset(current.get('step', (None,
                                                                                                        ()))[1])))
        self.patch(notify.time, 'sleep', lambda s: None)
        outcome = notify.wait_for_question(1, 's', self.home, timeout=60)
        return outcome, len(steps) - len(list(polls))

    def test_background_work_that_ends_within_a_turn(self) -> None:
        f = self.home / 't.jsonl'

        def left(*lines: str) -> set:
            f.write_text('\n'.join(lines))
            return set(notify.read_transcript(f).background)

        def queued(prompt: str, mode: str = 'task-notification') -> str:
            attachment = {'type': 'queued_command', 'commandMode': mode, 'prompt': prompt}
            return json.dumps({'type': 'attachment', 'attachment': attachment})

        def note(task: str, rest: str) -> str:
            return f'<task-notification>\n<task-id>{task}</task-id>\n{rest}\n</task-notification>'

        started = self.result('Command running in background with ID: b1. Output is being written to: /tmp/x')
        done = note('b1', '<status>completed</status>')
        self.assertEqual(left(started, queued(done)), set())
        # The user quotes one.
        self.assertEqual(left(started, queued(done, mode='prompt')), {'b1'})
        # The status is that of the next one.
        both = note('b1', '<event>x</event>') + '\n' + note('b2', '<status>completed</status>')
        self.assertEqual(left(started, queued(both)), {'b1'})
        # A copy of what came before.
        self.assertEqual(left(started, queued(done), json.dumps({
            **json.loads(started), 'type': 'api-request-blob'
        })), set())
        # A Monitor that ran out, and one that tells of something.
        for event, still in (('[Monitor expired after 30m with no events delivered.]', set()), ('expired', {'b1'})):
            self.assertEqual(left(started, queued(note('b1', f'<event>{event}</event>'))), still)
        # An agent goes on after its end.
        resumed = self.result('{"success":true,"message":"Resuming agent b1","resumedAgentId":"b1"}')
        self.assertEqual(left(started, queued(done), resumed), {'b1'})
        self.assertEqual(left(started, queued(done), resumed, queued(done)), set())

    def test_background_work_of_an_earlier_process_does_not_count(self) -> None:
        result = {'type': 'tool_result', 'content': 'Command running in background with ID: b1'}
        entry = {'timestamp': '2026-12-23T00:00:10.000Z', 'message': {'role': 'user', 'content': [result]}}
        f = self.home / 't.jsonl'
        f.write_text(json.dumps(entry) + '\n')
        start = notify.entry_time(entry)
        self.assertEqual(notify.read_transcript(f, start - 5).background, {'b1'})
        self.assertEqual(notify.read_transcript(f, start + 5).background, set())

    def test_idle_with_background_work_is_not_stopped(self) -> None:
        # The session ended its turn while Codex ran in the background (orion_electrical#48, 2026-12-23).
        steps = [('busy', ())] + [('idle', ('bo0uvb38f',))] * 20 + [('busy', ())] + [('idle', ())] * 3
        self.assertEqual(self.wait(steps), ('stopped', len(steps)))
        steps = [('busy', ())] + [('shell', ())] * 20 + [('idle', ())] * 3
        self.assertEqual(self.wait(steps), ('stopped', len(steps)))
        self.assertEqual(self.wait([('busy', ())] + [('idle', ())] * 5)[1], 4)

    def test_waiting_status_is_a_question(self) -> None:
        # The question is not in the transcript until it is answered (Claude Code 2.1.357).
        self.assertEqual(self.wait([('busy', ()), ('waiting', ())]), ('asked', 2))
        self.patch(notify, 'waits_for_permission', lambda pid: True)
        self.assertEqual(self.wait([('busy', ()), ('waiting', ())]), ('permission', 2))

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

    def test_one_that_works_or_waits_is_kept(self) -> None:
        for status in ('busy', 'shell', 'waiting', ''):
            self.patch(notify, 'live_status', lambda pid, status=status: status)
            self.assertEqual(notify.existing('o/r#1', 'o_r_1')['session'], 'u1')
        # Its state cannot be read, but it runs.
        self.patch(notify, 'live_status', lambda pid: None)
        self.patch(notify, 'process_alive', lambda pid, start=None: True)
        self.assertEqual(notify.existing('o/r#1', 'o_r_1')['session'], 'u1')
        self.assertEqual(self.killed, [])

    def test_same_tmux_name_of_another_target_is_not_the_same(self) -> None:
        self.patch(notify, 'live_status', lambda pid: 'idle')
        self.patch(notify, 'tmux_alive', lambda name: False)
        self.assertIsNone(notify.existing('o/r_1#1', 'o_r_1'))
        self.assertEqual(self.killed, [])
        self.assertNotEqual(notify.safe_name('o/a.b#1'), notify.safe_name('o/a_b#1'))
        self.assertNotEqual(notify.target_path('o/a.b#1'), notify.target_path('o/a_b#1'))

    def test_tmux_listing_failure_leaves_records(self) -> None:
        self.patch(notify, 'tmux_sessions', lambda: None)
        with self.assertRaises(SystemExit) as raised:
            notify.existing('o/r#1', 'o_r_1')
        self.assertIn('tmux', raised.exception.code)
        self.assertTrue((self.home / 'sessions' / 's.json').exists())
        self.assertEqual(self.killed, [])

    def test_record_whose_tmux_appeared_after_the_listing_is_kept(self) -> None:
        self.patch(notify, 'tmux_sessions', lambda: {})
        self.patch(notify, 'live_status', lambda pid: 'busy')
        self.assertEqual(notify.existing('o/r#1', 'o_r_1')['session'], 'u1')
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

    def test_remembered_session_goes_with_its_transcript(self) -> None:
        self.patch(notify, 'HOME', self.home)
        with mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.home)}):
            for n in '12':
                notify.remember(f'o/r#{n}', {'session': f's{n}', 'cwd': '/'})
            (self.home / 'projects' / 'all').mkdir(parents=True)
            (self.home / 'projects' / 'all' / 's1.jsonl').write_text('')
            notify.gc()
        self.assertEqual([f.name for f in notify.TARGETS.glob('*')], ['o%2Fr%231.json'])

    def test_old_session_at_work_is_kept(self) -> None:
        f = self.record('old', time.time() - notify.MAX_AGE - 10)
        self.alive = {'old': 0}
        self.patch(notify, 'live_status', lambda pid: 'busy')
        notify.gc()
        self.assertEqual((f.exists(), self.killed), (True, []))
        # An old question closes; VS Code asks it again when the session is opened.
        self.patch(notify, 'live_status', lambda pid: 'waiting')
        notify.gc()
        self.assertEqual((f.exists(), self.killed), (False, ['old']))
        self.assertEqual((notify.MOVED / 'u1').read_text(), 'draft')

    def test_request_left_by_an_ended_session_starts_again(self) -> None:
        for session in ('ended', 'open'):
            notify.put_request(session, 'p', ['--task', 'o/r#1'])
        self.patch(notify, 'live_session', lambda session: {'pid': 1} if session == 'open' else None)
        self.patch(notify, 'LOG', self.home / 'notify.log')
        with mock.patch.object(notify.subprocess, 'Popen') as popen:
            notify.gc()
        self.assertEqual([c.args[0][1:] for c in popen.call_args_list], [['--task', 'o/r#1']])
        self.assertEqual([f.name for f in notify.INBOX.iterdir()], ['open'])

    def test_closed_session_is_remembered(self) -> None:
        f = self.record('a', 0)
        notify.forget(f, {'session': 'u1', 'github': 'o/r#1', 'tmux': 'a', 'pid': 1})
        self.patch(notify, 'transcript', lambda session, cwd: self.home)
        self.assertEqual(notify.remembered('O/R#1')['session'], 'u1')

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

    outcome = 'asked'

    def test_marker_removed_on_failure(self) -> None:
        self.patch(notify, 'HOME', self.home)
        self.patch(notify, 'MEMOS', self.home / 'memos')
        self.patch(notify, 'REQUESTED', self.home / 'requested')
        self.patch(notify, 'TOPIC_FILE', self.home / 'no-topic')
        (self.home / 'requested').mkdir()
        marker = notify.requested_path('o/r#1')
        marker.write_text('{}')
        with mock.patch.object(sys, 'argv', ['x', '--task', 'o/r#1', '--kind', 'pr']), \
                mock.patch.object(notify, 'home_mounts', lambda: []):
            with self.assertRaises(SystemExit):
                notify.main()
        self.assertFalse(marker.exists())

    def start(self, *argv: str) -> None:
        """Run main with tmux, claude and ntfy faked; fills self.tmux, self.sent and self.out."""
        self.patch(notify, 'HOME', self.home)
        self.config = self.home / '.claude'
        self.config.mkdir(exist_ok=True)
        if not (self.config / '.claude.json').exists():
            (self.config / '.claude.json').write_text('{}')
        for name in ('STATE', 'REQUESTED', 'LOCKS', 'UNTIL_USER'):
            self.patch(notify, name, self.home / '.claude' / name.lower())
        self.patch(notify, 'MEMOS', self.home / 'memos')
        self.patch(notify, 'ROS_CACHE', self.home / 'ros.json')
        self.patch(notify, 'LOG', self.home / 'notify.log')
        self.patch(notify, 'ALLOWED_OWNERS', ('o', 'sbgisen'))
        (self.home / 'topic').write_text('t')
        self.patch(notify, 'TOPIC_FILE', self.home / 'topic')
        self.patch(notify, 'gh_json', lambda path: self.gh.get(path))
        self.patch(notify, 'home_mounts', lambda: [])
        self.patch(notify, 'existing', lambda github, tmux_name: None)
        self.patch(notify, 'wait_for_question', lambda *a, **k: self.outcome)
        self.patch(notify, 'session_record', lambda session, name: (1, {'bridgeSessionId': 'session_x'}))
        self.tmux, self.sent, self.cloned, real = [], [], [], subprocess.run
        if not getattr(self, 'keep_notify', False):
            self.patch(notify, 'notify', lambda *a: self.sent.append(a))

        def run_clone(repo: str, dest: pathlib.Path) -> None:
            self.cloned.append((repo, dest))
            git_clone(dest, f'https://github.com/{repo}.git')

        self.patch(notify, 'run_clone', run_clone)

        def run(cmd: list, *a: object, **k: object) -> subprocess.CompletedProcess:
            if cmd[:3] == ['gh', 'repo', 'clone']:
                raise AssertionError('cloned outside run_clone')
            if cmd[:2] != ['tmux', '-L']:
                return real(cmd, *a, **k)
            self.tmux.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '', '')

        self.patch(notify.subprocess, 'run', run)
        out = io.StringIO()
        try:
            with mock.patch.object(sys, 'argv', ['x', *argv]), \
                    mock.patch.object(notify.shutil, 'which', lambda c: '/c'), \
                    mock.patch.dict(os.environ, {'HOME': str(self.home), 'CLAUDE_CONFIG_DIR': str(self.config)}), \
                    contextlib.redirect_stdout(out):
                notify.main()
        finally:
            self.out = out.getvalue()

    def opened(self, cmd: list) -> tuple[pathlib.Path, str, list]:
        """(cwd, name, --add-dir values) of a tmux new-session command."""
        cwd = pathlib.Path(cmd[cmd.index('-c') + 1])
        name = cmd[cmd.index('--name') + 1]
        return cwd, name, [cmd[i + 1] for i, a in enumerate(cmd) if a == '--add-dir']

    def test_target_of_another_pc_does_not_start(self) -> None:
        self.gh = {}
        self.patch(notify.link, 'gh', FakeGitHub())
        with mock.patch.object(link, 'HOST', 'laptop'):
            link.claim('o/r#1')
        with self.assertRaises(SystemExit) as e:
            self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertEqual(e.exception.code, notify.CLAIMED)
        self.assertIn('claimed o/r#1 laptop', self.out)
        self.assertEqual((self.tmux, self.sent), ([], []))

    def test_failed_start_gives_up_only_a_claim_of_its_own(self) -> None:
        self.gh = {}
        github = FakeGitHub()
        self.patch(notify.link, 'gh', github)
        for before in (False, True):
            if before:
                link.claim('o/r#1')
            with mock.patch.object(notify, 'place_for', mock.Mock(side_effect=SystemExit(1))):
                with self.assertRaises(SystemExit):
                    self.start('--task', 'o/r#1', '--kind', 'review')
            self.assertEqual(len(github.refs), int(before))

    def test_without_an_answer_from_github_it_does_not_start(self) -> None:
        self.gh = {}
        github = FakeGitHub()
        github.down = True
        self.patch(notify.link, 'gh', github)
        with self.assertRaises(SystemExit) as e:
            self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertEqual((e.exception.code, self.tmux), (notify.UNKNOWN, []))

    def test_every_kind_opens_the_workspace_named_like_the_title_hook(self) -> None:
        git_clone(self.home / 'albion' / 'src' / 'albion', 'git@github.com:sbgisen/albion.git')
        self.gh = {}
        for kind, text in (('review', 'レビューの下書き'), ('triage', '調査メモ')):
            self.start('--task', 'sbgisen/albion#250', '--kind', kind)
            self.assertEqual(self.opened(self.tmux[0]),
                             (self.home / 'albion', f'【albion】sbgisen/albion#250 の{text}', []))
            self.assertEqual(self.sent[0][0], f'【albion】sbgisen/albion#250 の{text}')

    def test_other_workspaces_are_added(self) -> None:
        git_clone(self.home / 'albion' / 'src' / 'livox', 'git@github.com:o/livox.git')
        git_clone(self.home / 'orion' / 'src' / 'livox', 'git@github.com:o/livox.git')
        self.gh = {'repos/o/livox/pulls/9': {'title': 'For Orion', 'body': '', 'head': {'ref': 'x'}}}
        self.start('--task', 'o/livox#9', '--kind', 'review')
        self.assertEqual(self.opened(self.tmux[0]),
                         (self.home / 'orion', '【orion】o/livox#9 のレビューの下書き', [str(self.home / 'albion')]))
        self.assertLess(self.tmux[0].index('--add-dir'), self.tmux[0].index('--permission-mode'))
        projects = json.loads((self.config / '.claude.json').read_text())['projects']
        self.assertEqual(
            projects,
            {str(d.resolve()): {
                 'hasTrustDialogAccepted': True
             } for d in (self.home / 'orion', self.home / 'albion')})

    def test_missing_ros_repository_does_not_start(self) -> None:
        self.gh = {'repos/o/drv/git/trees/HEAD?recursive=1': {'tree': [{'path': 'src/a/package.xml'}]}}
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'o/drv#3', '--kind', 'review')
        self.assertEqual(raised.exception.code, notify.NEEDS_CLONE)
        self.assertIn('claude-handoff-notify: needs-clone o/drv', self.out)
        self.assertEqual(self.tmux, [])
        self.assertFalse((self.home / 'work').exists())
        self.assertEqual(self.sent[0][:2], ('【o/drv#3】ws に clone が要る', 'https://github.com/o/drv/pull/3'))

    def test_needs_clone_message_names_the_target(self) -> None:
        self.gh = {'repos/o/drv/git/trees/HEAD?recursive=1': {'tree': [{'path': 'package.xml'}]}}
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'o/drv#3', '--kind', 'triage')
        self.assertEqual(raised.exception.code, notify.NEEDS_CLONE)
        self.assertEqual(self.sent[0][0], '【o/drv#3】ws に clone が要る')
        with self.assertRaises(SystemExit):
            self.start('--dry-run', '--task', 'o/drv#3', '--kind', 'triage')
        self.assertEqual(self.sent, [])

    def test_unknown_does_not_start_nor_send(self) -> None:
        self.gh = {}
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'o/drv#3', '--kind', 'review')
        self.assertEqual(raised.exception.code, notify.UNKNOWN)
        self.assertIn('claude-handoff-notify: unknown o/drv', self.out)
        self.assertEqual((self.tmux, self.sent, self.cloned), ([], [], []))

    def test_other_owner_without_a_clone_does_not_start(self) -> None:
        self.gh = {'repos/stranger/tool/git/trees/HEAD?recursive=1': {'tree': [{'path': 'README.md'}]}}
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'stranger/tool#1', '--kind', 'fix')
        self.assertEqual(raised.exception.code, notify.NEEDS_CLONE)
        self.assertIn('needs-clone stranger/tool', self.out)
        self.assertEqual(self.sent[0][:2],
                         ('【stranger/tool#1】clone が無い（許可外の owner）', 'https://github.com/stranger/tool/issues/1'))
        self.assertEqual((self.tmux, self.cloned), ([], []))
        self.assertEqual(json.loads((self.config / '.claude.json').read_text()), {})
        # A clone the user put in ~/work opens, and is trusted.
        git_clone(self.home / 'work' / 'tool', 'git@github.com:stranger/tool.git')
        self.start('--task', 'stranger/tool#1', '--kind', 'review')
        self.assertEqual(self.opened(self.tmux[0])[0], self.home / 'work' / 'tool')
        self.assertIn(str(self.home / 'work' / 'tool'),
                      json.loads((self.config / '.claude.json').read_text())['projects'])

    def test_failed_message_keeps_the_exit_code(self) -> None:
        self.keep_notify = True
        self.gh = {'repos/o/drv/git/trees/HEAD?recursive=1': {'tree': [{'path': 'package.xml'}]}}
        with mock.patch.object(notify.urllib.request, 'urlopen', side_effect=TimeoutError('slow')):
            with self.assertRaises(SystemExit) as raised:
                self.start('--task', 'o/drv#3', '--kind', 'review')
        self.assertEqual(raised.exception.code, notify.NEEDS_CLONE)
        self.assertIn('slow', (self.home / 'notify.log').read_text())

    def test_trust_failure_does_not_start(self) -> None:
        git_clone(self.home / 'albion' / 'src' / 'albion', 'git@github.com:sbgisen/albion.git')
        self.gh = {}
        self.config = self.home / '.claude'
        self.config.mkdir()
        (self.config / '.claude.json').write_text('not json')
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'sbgisen/albion#1', '--kind', 'review')
        self.assertIn('trusted', str(raised.exception.code))
        self.assertEqual(self.tmux, [])
        self.assertTrue(self.sent[0][0].startswith('【albion】'))
        self.assertIn('信頼の設定に失敗', self.sent[0][2])

    def test_missing_other_repository_is_cloned_to_work(self) -> None:
        self.gh = {'repos/o/tool/git/trees/HEAD?recursive=1': {'tree': [{'path': 'README.md'}]}}
        self.start('--task', 'o/tool#4', '--kind', 'triage')
        self.assertEqual(self.cloned, [('o/tool', self.home / 'work' / f'.tool.cloning-{os.getpid()}')])
        name = '【work/tool】o/tool#4 の調査メモ'
        self.assertEqual(self.opened(self.tmux[0]), (self.home / 'work' / 'tool', name, []))
        self.start('--task', 'o/tool#5', '--kind', 'review')
        self.assertEqual(self.cloned, [])
        self.assertEqual(self.opened(self.tmux[0])[0], self.home / 'work' / 'tool')
        self.assertIn('--model', self.tmux[0])
        self.assertNotIn('--remote-control', self.tmux[0])
        self.assertEqual(self.tmux[0][self.tmux[0].index('--model') + 1], 'opus')

    def test_memo_opens_its_paths_named_like_the_title_hook(self) -> None:
        (self.home / 'pochi' / 'src' / 'pochi').mkdir(parents=True)
        memo = self.memo('m.md', '---\nproject: pochi\ntitle: EKF\npaths:\n  - pochi/src/pochi\n---\n')
        self.gh = {}
        self.start(str(memo))
        self.assertEqual(self.opened(self.tmux[0]), (self.home / 'pochi', '【pochi】EKF', []))
        self.assertEqual(self.sent[0][0], '【pochi】EKF')

    def test_work_folder_of_another_repository_does_not_start(self) -> None:
        git_clone(self.home / 'work' / 'tool', 'git@github.com:someone/tool.git')
        self.gh = {'repos/o/tool/git/trees/HEAD?recursive=1': {'tree': []}}
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'o/tool#4', '--kind', 'triage')
        self.assertIn('another repository', str(raised.exception.code))
        self.assertEqual(self.tmux, [])

    def test_fix_opens_a_workspace_of_its_own(self) -> None:
        user = git_clone(self.home / 'albion' / 'src' / 'albion', 'git@github.com:sbgisen/albion.git')
        (self.home / 'albion' / 'install').mkdir()
        (self.home / 'albion' / 'install' / 'setup.bash').touch()
        self.gh = {}
        ws = self.home / 'work' / 'auto' / 'albion-203'
        self.start('--task', 'sbgisen/Albion#203', '--kind', 'fix')
        self.assertEqual(self.cloned, [('sbgisen/Albion', ws / 'src' / f'.albion.cloning-{os.getpid()}')])
        self.assertEqual(self.opened(self.tmux[0])[0], ws)
        self.assertIn(f'作業フォルダ: {ws}（', self.tmux[0][-1])
        self.assertIn(f'土台にする ws: {self.home / "albion"}', self.tmux[0][-1])
        self.assertEqual([p.name for p in user.iterdir()], ['.git'])
        # The clone made for the issue is reused, and never taken for the user's.
        self.start('--task', 'sbgisen/albion#203', '--kind', 'fix')
        self.assertEqual(self.cloned, [])
        self.assertEqual(notify.locate('sbgisen/albion', mounts=[]).cwd, self.home / 'albion')

    def test_fix_place_limits(self) -> None:
        self.patch(notify, 'HOME', self.home)
        self.patch(notify, 'ALLOWED_OWNERS', ('o',))
        self.assertEqual(notify.fix_place('stranger/r', 'stranger/r#1', []).why, 'not-allowed')
        git_clone(self.home / 'work' / 'auto' / 'r-1' / 'src' / 'r', 'git@github.com:x/r.git')
        self.assertEqual(notify.fix_place('o/r', 'o/r#1', []).why, 'taken')
        self.assertEqual(notify.fix_place('o/r', 'o/r#2', [self.home / 'work']).why, 'off-limits')
        user = git_clone(self.home / 'ws' / 'src' / 'r', 'git@github.com:o/r.git')
        (self.home / 'work' / 'auto' / 'r-3').mkdir()
        (self.home / 'work' / 'auto' / 'r-3' / 'src').symlink_to(user.parent)
        self.assertEqual(notify.fix_place('o/r', 'o/r#3', []).why, 'off-limits')

    def workspace(self) -> None:
        self.gh = {}
        git_clone(self.home / 'work' / 'r', 'https://github.com/o/r.git')

    def arg(self, name: str) -> str | None:
        cmd = self.tmux[0]
        return cmd[cmd.index(name) + 1] if name in cmd else None

    def transcript_of(self, session: str) -> None:
        d = self.home / '.claude' / 'projects' / 'all'
        d.mkdir(parents=True, exist_ok=True)
        (d / f'{session}.jsonl').write_text('')

    def test_message_title_is_the_session_name(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertEqual(self.sent[0][0], self.arg('--name'))
        self.assertIn('o/r#1', self.sent[0][0])
        self.outcome = 'permission'
        self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertEqual(self.sent[0][0], self.arg('--name'))
        self.assertIn('許可', self.sent[0][2])

    def test_record_of_a_later_start_is_kept(self) -> None:
        self.workspace()
        self.outcome = 'exited'
        self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertEqual(list(notify.STATE.glob('*.json')), [])

        def restarted(*a: object, **k: object) -> str:
            f = next(notify.STATE.glob('*.json'))
            f.write_text(json.dumps({**json.loads(f.read_text()), 'pid': 2}))
            return 'exited'

        real, wait = self.patch, restarted
        self.patch = lambda t, n, v: real(t, n, wait if n == 'wait_for_question' else v)
        self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertEqual(len(list(notify.STATE.glob('*.json'))), 1)

    def test_next_request_goes_on_in_the_same_session(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        first, name = self.arg('--session-id'), self.arg('--name')
        self.transcript_of(first)
        flag = self.home / '.claude' / 'until_user' / first
        flag.with_name(first + '.released').write_text('')
        self.start('--task', 'O/R#1', '--kind', 'follow')
        self.assertEqual((self.arg('--resume'), self.arg('--session-id')), (first, None))
        self.assertEqual((self.arg('--name'), self.sent[0][0]), (name, name))
        self.assertTrue(self.tmux[0][-1].startswith(notify.AGAIN))
        # Nobody watches the new turn: away mode is on again.
        self.assertTrue(flag.exists())
        self.assertFalse(flag.with_name(first + '.released').exists())
        self.start('--task', 'o/r#2', '--kind', 'review')
        self.assertIsNotNone(self.arg('--session-id'))

    def test_pull_request_goes_on_in_the_session_of_its_issue(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        first = self.arg('--session-id')
        self.transcript_of(first)
        self.start('--task', 'o/r#7', '--kind', 'pr', '--mine', '--session-of', 'o/r#1')
        self.assertEqual((self.arg('--resume'), self.arg('--session-id')), (first, None))
        self.start('--task', 'o/r#7', '--kind', 'pr', '--mine')
        self.assertEqual(self.arg('--resume'), first)
        self.start('--task', 'o/r#8', '--kind', 'pr', '--mine', '--session-of', 'o/r#2')
        self.assertIsNone(self.arg('--resume'))

    def test_answer_goes_to_the_session_that_wrote_the_comment(self) -> None:
        self.workspace()
        sessions = []
        for target in ('o/r#1', 'o/r#2'):
            self.start('--task', target, '--kind', 'review')
            sessions.append(self.arg('--session-id'))
            self.transcript_of(sessions[-1])
        self.start('--task', 'o/r#1', '--kind', 'reply', '--session-of', 'o/r#2')
        self.assertEqual(self.arg('--resume'), sessions[1])
        # Running, it gets the request, and nothing is stopped for that.
        live = {'sessionId': sessions[1], 'entrypoint': 'claude-vscode', 'status': 'busy', 'pid': 1}
        self.patch(notify, 'live_session', lambda s: live if s == sessions[1] else None)
        self.start('--task', 'o/r#1', '--kind', 'reply', '--session-of', 'o/r#2')
        self.assertEqual((self.tmux, (notify.INBOX / sessions[1]).exists()), ([], True))
        # The other requests stay with the session that the target has itself.
        self.start('--task', 'o/r#1', '--kind', 'follow')
        self.assertEqual(self.arg('--resume'), sessions[0])

    def test_answer_in_a_repository_without_a_clone(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        first, folder = self.arg('--session-id'), self.opened(self.tmux[0])[0]
        self.transcript_of(first)
        self.start('--task', 'stranger/x#7', '--kind', 'reply', '--session-of', 'o/r#1')
        self.assertEqual((self.arg('--resume'), self.opened(self.tmux[0])[0]), (first, folder))
        # What is in a clone of a stranger is not trusted for an answer.
        git_clone(self.home / 'work' / 'x', 'https://github.com/stranger/x.git')
        self.start('--task', 'stranger/x#8', '--kind', 'reply')
        self.assertEqual((self.arg('--resume'), self.opened(self.tmux[0])[0]), (None, self.home))
        self.assertEqual(self.cloned, [])
        with self.assertRaises(SystemExit) as raised:
            self.start('--task', 'stranger/y#9', '--kind', 'review')
        self.assertEqual(raised.exception.code, notify.NEEDS_CLONE)

    def test_session_whose_transcript_is_gone_is_not_resumed(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        self.start('--task', 'o/r#1', '--kind', 'review')
        self.assertIsNone(self.arg('--resume'))

    def test_running_session_gets_the_request(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        session, name = self.arg('--session-id'), self.arg('--name')
        self.transcript_of(session)
        live = {'sessionId': session, 'entrypoint': 'claude-vscode', 'status': 'busy', 'pid': 1}
        flag = self.home / '.claude' / 'until_user' / (session + '.released')
        flag.write_text('')
        self.patch(notify, 'live_session', lambda s: live if s == session else None)
        self.patch(notify, 'taken', lambda s: self.took)
        # At work, waiting for an answer, or idle and taking it: nothing to tell the user yet.
        for live['status'], self.took in (('busy', False), ('waiting', False), ('idle', True)):
            self.start('--task', 'o/r#1', '--kind', 'follow')
            self.assertEqual((self.tmux, self.sent), ([], []))
            box = json.loads((notify.INBOX / session).read_text())
            self.assertIn('「follow」', box['prompt'])
            self.assertEqual([r['argv'] for r in box['requests']], [['--task', 'o/r#1', '--kind', 'follow']])
        # The user may be at work in it: the mode changes when the request is taken.
        self.assertTrue(flag.exists())
        self.took = False
        self.start('--task', 'o/r#1', '--kind', 'follow')
        self.assertEqual(self.sent, [])
        (notify.INBOX / session).unlink()
        self.start('--task', 'o/r#1', '--kind', 'follow')
        self.assertEqual((self.tmux, self.sent[0][0]), ([], name))
        self.assertTrue((notify.INBOX / session).exists())

    def test_requests_left_for_a_session_add_up(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        session = self.arg('--session-id')
        self.transcript_of(session)
        box = notify.INBOX / session
        box.parent.mkdir(parents=True, exist_ok=True)
        # As written before a box held several.
        box.write_text(json.dumps({'prompt': notify.AGAIN + 'first', 'argv': ['--task', 'o/r#1']}))
        for prompt in ('second', 'second'):
            notify.put_request(session, prompt, ['--memo', prompt])
        prompt = json.loads(box.read_text())['prompt']
        self.assertEqual([prompt.count(t) for t in (notify.AGAIN, 'first', 'second')], [1, 1, 1])
        self.patch(notify, 'live_session', lambda s: None)
        self.patch(notify, 'LOG', self.home / 'notify.log')
        with mock.patch.object(notify.subprocess, 'Popen') as popen:
            notify.start_left_requests()
        self.assertEqual([c.args[0][1:] for c in popen.call_args_list], [['--task', 'o/r#1'], ['--memo', 'second']])

    def test_resumed_session_gets_what_was_left_for_it(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        session = self.arg('--session-id')
        self.transcript_of(session)
        notify.put_request(session, 'left before', [])
        notify.MOVED.mkdir()
        (notify.MOVED / session).write_text('question')
        self.start('--task', 'o/r#1', '--kind', 'follow')
        self.assertEqual(self.arg('--resume'), session)
        self.assertIn('left before', self.tmux[-1][-1])
        self.assertIn('「follow」', self.tmux[-1][-1])
        self.assertEqual([*notify.INBOX.iterdir(), *notify.MOVED.iterdir()], [])

    def test_session_started_before_targets_is_found(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        session = self.arg('--session-id')
        self.transcript_of(session)
        notify.target_path('o/r#1').unlink()
        self.start('--task', 'o/r#1', '--kind', 'follow')
        self.assertEqual(self.arg('--resume'), session)

    def test_watch_sends_the_outcome(self) -> None:
        self.workspace()
        self.start('--task', 'o/r#1', '--kind', 'review')
        session, name = self.arg('--session-id'), self.arg('--name')
        self.patch(notify, 'live_session', lambda s: {'pid': 1} if s == session else None)
        self.outcome = 'stopped'
        self.start('--watch', session)
        self.assertEqual((self.tmux, self.sent[0][0]), ([], name))
        self.assertIn('質問なし', self.sent[0][2])


class SessionInfo(TempHome):

    def test_ended_process_and_reused_pid(self) -> None:
        notify.SESSIONS.mkdir()
        me = os.getpid()
        start = pathlib.Path('/proc/self/stat').read_text().rpartition(')')[2].split()[19]
        f = notify.SESSIONS / f'{me}.json'
        for info, runs in (({'procStart': start}, True), ({}, True), ({'procStart': '1'}, False)):
            f.write_text(json.dumps({'sessionId': 's', 'status': 'idle', **info}))
            self.assertEqual(notify.live_session('s') is not None, runs)
            self.assertEqual(notify.live_status(me), 'idle' if runs else None)
        f.rename(notify.SESSIONS / '999999999.json')
        self.assertIsNone(notify.live_status(999999999))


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


def dialog(ask: str, answer: str | None = None) -> list[dict]:
    """Transcript lines of a question answered, or dismissed with Escape."""
    result = {'type': 'tool_result', 'tool_use_id': ask, 'content': answer or notify.REJECTED + '. STOP'}
    lines = [
        {
            'message': {
                'role': 'assistant',
                'content': [{
                    'type': 'tool_use',
                    'id': ask,
                    'name': 'AskUserQuestion'
                }]
            }
        },
        {
            'message': {
                'role': 'user',
                'content': [{
                    **result, 'is_error': answer is None
                }]
            }
        },
    ]
    text = [{'type': 'text', 'text': notify.INTERRUPTED + ' for tool use]'}]
    return lines + ([] if answer else [{'message': {'role': 'user', 'content': text}}])


class OpenSession(TempHome):

    SESSION = '0f9f5a3e-1111-4222-8333-444455556666'

    def setUp(self) -> None:
        super().setUp()
        self.patch(daemon, 'STATE', self.home / 'sessions')
        self.patch(daemon, 'OPEN_TIMEOUT', 0)
        self.patch(daemon, 'DIALOG_TIMEOUT', 0.3)
        self.patch(daemon.shutil, 'which', lambda name: f'/usr/bin/{name}')
        self.patch(daemon, 'open_in_vscode', lambda cwd, **k: self.calls.append(('vscode', k)))
        nm = daemon.notify_mod
        self.patch(nm, 'LOCKS', self.home / 'locks')
        self.patch(nm, 'transcript', lambda session, cwd: self.home / 't.jsonl')
        self.patch(nm, 'live_status', lambda pid: self.status)
        self.patch(daemon, 'session_status', lambda rec: self.status)
        (self.home / 'sessions').mkdir()
        self.record = self.home / 'sessions' / 'session_x.json'
        rec = {'name': 'n', 'github': 'o/r#1', 'tmux': 'o_r_1', 'cwd': '/w', 'session': self.SESSION, 'pid': 0}
        rec['url'] = 'https://claude.ai/code/session_x'
        self.record.write_text(json.dumps(rec))
        self.write([])
        self.calls, self.status = [], 'waiting'
        self.on_escape = lambda: self.write(dialog('q1'), 'idle')

        def run(cmd: list, **k: object) -> subprocess.CompletedProcess:
            self.calls.append(cmd[3])
            if cmd[3] == 'send-keys':
                self.on_escape()
            return subprocess.CompletedProcess(cmd, 0, '', '')

        self.patch(daemon.subprocess, 'run', run)

    def write(self, lines: list, status: str | None = None) -> None:
        (self.home / 't.jsonl').write_text(''.join(json.dumps(line) + '\n' for line in lines))
        self.status = status or getattr(self, 'status', None)

    def marker(self) -> bool:
        return (self.home / 'moved' / self.SESSION).exists()

    def assert_left_alone(self, code: int) -> None:
        self.assertEqual(daemon.open_session(lambda: daemon.record('session_x'))[0], code)
        self.assertNotIn('kill-session', self.calls)
        self.assertTrue(self.record.exists())
        self.assertFalse(self.marker())

    def test_question_is_closed_before_the_session_stops(self) -> None:
        self.assertEqual(daemon.open_session(lambda: daemon.record('session_x'))[0], 200)
        self.assertEqual(self.calls, ['send-keys', 'kill-session', ('vscode', {'session': self.SESSION})])
        self.assertTrue(self.marker())
        self.assertFalse(self.record.exists())
        self.assertEqual(daemon.session_for('o/r#1')['session'], self.SESSION)

    def test_vscode_that_does_not_open_leaves_no_marker(self) -> None:

        def fail(cwd: str, **k: object) -> None:
            raise subprocess.CalledProcessError(1, 'code')

        self.patch(daemon, 'open_in_vscode', fail)
        self.assertEqual(daemon.open_session(lambda: daemon.record('session_x'))[0], 500)
        self.assertFalse(self.marker())
        self.assertTrue(self.record.exists())

    def test_question_closed_earlier_is_asked_again(self) -> None:
        self.write(dialog('q1'), 'idle')
        self.assertEqual(daemon.open_session(lambda: daemon.record('session_x'))[0], 200)
        self.assertNotIn('send-keys', self.calls)
        self.assertTrue(self.marker())

    def test_answered_session_is_not_asked_again(self) -> None:
        self.write(dialog('q1', 'A'), 'idle')
        self.assertEqual(daemon.open_session(lambda: daemon.record('session_x'))[0], 200)
        self.assertFalse(self.marker())

    def test_escape_that_does_not_arrive_stops_nothing(self) -> None:
        self.on_escape = lambda: None
        self.assert_left_alone(500)

    def test_question_missing_from_the_transcript_stops_nothing(self) -> None:
        self.on_escape = lambda: self.write([], 'idle')
        self.assert_left_alone(500)

    def test_answer_from_the_phone_meanwhile_stops_nothing(self) -> None:
        for status in ('busy', 'idle'):
            self.status = 'waiting'
            self.on_escape = lambda status=status: self.write(dialog('q1', 'A'), status)
            self.assert_left_alone(409)
            self.write([])

    def test_remembered_session_is_opened_again(self) -> None:
        rec = json.loads(self.record.read_text())
        daemon.notify_mod.remember('o/r#1', rec)
        self.record.unlink()
        self.status = 'busy'
        for find in (lambda: daemon.record('session_x'), lambda: daemon.session_for('O/R#1')):
            self.calls.clear()
            self.assertEqual(daemon.open_session(find)[0], 200)
            self.assertEqual(self.calls, [('vscode', {'session': self.SESSION})])
            self.assertFalse(self.marker())
        # Closed with a draft to decide on: it asks by itself. Open in VS Code, it is only shown.
        self.assertEqual(daemon.open_session(lambda: daemon.session_for('o/r#1'), drafted=True)[0], 200)
        self.assertEqual((self.home / 'moved' / self.SESSION).read_text(), 'draft')
        (self.home / 'moved' / self.SESSION).unlink()
        self.patch(daemon.notify_mod, 'live_session', lambda session: {'status': 'idle'})
        self.assertEqual(daemon.open_session(lambda: daemon.session_for('o/r#1'), drafted=True)[0], 200)
        self.assertFalse(self.marker())

    def test_working_session_is_left_alone(self) -> None:
        for self.status in ('busy', 'shell'):
            self.assert_left_alone(409)
        for status in ('idle', 'waiting'):
            result = {'type': 'tool_result', 'content': 'Command running in background with ID: b1'}
            self.write([{'message': {'role': 'user', 'content': [result]}}], status)
            self.assert_left_alone(409)
        self.assertEqual(self.calls, [])


class Reask(TempHome):

    HOOK = BIN.parent.parent / '.claude' / 'hooks' / 'handoff_reask.py'

    def env(self, entrypoint: str) -> dict:
        return {**os.environ, 'HOME': str(self.home), 'CLAUDE_CODE_ENTRYPOINT': entrypoint}

    def run_hook(self, stdin: str, entrypoint: str = 'claude-vscode') -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.HOOK)],
                              input=stdin,
                              capture_output=True,
                              text=True,
                              env=self.env(entrypoint))

    def flag(self, suffix: str = '') -> pathlib.Path:
        return self.home / '.cache' / 'claude-bash-guard' / 'until-user' / (OpenSession.SESSION + suffix)

    def test_wakes_a_moved_session_once(self) -> None:
        moved = self.home / '.claude' / 'handoff' / 'moved'
        moved.mkdir(parents=True)
        (moved / OpenSession.SESSION).write_text('')
        stdin = json.dumps({'session_id': OpenSession.SESSION})
        # The one in tmux does not take what is meant for VS Code.
        self.assertEqual(self.run_hook(stdin, 'cli').returncode, 0)
        self.flag().parent.mkdir(parents=True)
        self.flag('.released').write_text('')
        first = self.run_hook(stdin)
        self.assertEqual(first.returncode, 2)
        self.assertIn('AskUserQuestion', first.stderr)
        # Nobody started that turn.
        self.assertEqual((self.flag('.seen').exists(), self.flag('.released').exists()), (True, False))
        self.assertEqual(self.run_hook(stdin).returncode, 0)

    def status(self, value: str, session: str = OpenSession.SESSION) -> None:
        f = self.home / '.claude' / 'sessions' / f'{self.claude.pid}.json'
        f.write_text(json.dumps({'sessionId': session, 'status': value}))

    def waiting(self, session: str = OpenSession.SESSION, entrypoint: str = 'claude-vscode') -> subprocess.Popen:
        base = self.home / '.claude'
        (base / 'handoff' / 'targets').mkdir(parents=True, exist_ok=True)
        (base / 'sessions').mkdir(exist_ok=True)
        (base / 'handoff' / 'targets' / 't.json').write_text(json.dumps({'session': OpenSession.SESSION}))
        self.claude = subprocess.Popen(['sleep', '60'])
        self.addCleanup(self.claude.wait)
        self.addCleanup(self.claude.kill)
        self.status('idle', session)
        return self.hook(session, entrypoint)

    def hook(self, session: str = OpenSession.SESSION, entrypoint: str = 'claude-vscode') -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, str(self.HOOK)],
                             stdin=subprocess.PIPE,
                             stderr=subprocess.PIPE,
                             text=True,
                             env=self.env(entrypoint))
        p.stdin.write(json.dumps({'session_id': session}))
        p.stdin.close()
        p.stdin = None
        return p

    def test_request_is_taken_once_idle(self) -> None:
        self.patch(notify, 'INBOX', self.home / '.claude' / 'handoff' / 'inbox')
        for entrypoint in ('claude-vscode', 'cli'):
            p = self.waiting(entrypoint=entrypoint)
            self.status('waiting')
            notify.put_request(OpenSession.SESSION, 'follow it', [], dry_run=True)
            time.sleep(2.5)
            self.assertIsNone(p.poll())
            self.assertFalse(self.flag('.seen').exists() and entrypoint == 'claude-vscode')
            self.status('idle')
            self.assertEqual((p.communicate(timeout=8)[1], p.returncode), (notify.AGAIN + 'follow it\n', 2))
            self.assertTrue(self.flag('.seen').exists())
            self.assertEqual(list(notify.INBOX.iterdir()), [])
            self.claude.kill()
            self.claude.wait()

    def test_waiter_ends_with_its_session(self) -> None:
        p = self.waiting()
        time.sleep(0.5)
        self.claude.kill()
        self.claude.wait()
        self.assertEqual((p.communicate(timeout=8)[1], p.returncode), ('', 0))

    def test_newer_waiter_stays(self) -> None:
        waiter = self.home / '.claude' / 'handoff' / 'waiters' / OpenSession.SESSION
        old = self.waiting()
        time.sleep(0.5)
        new = self.hook()
        self.assertEqual(old.communicate(timeout=8)[1], '')
        self.assertEqual(waiter.read_text(), str(new.pid))
        self.assertIsNone(new.poll())
        self.claude.kill()
        self.claude.wait()
        new.communicate(timeout=8)
        self.assertFalse(waiter.exists())

    def test_other_sessions_do_not_wait(self) -> None:
        p = self.waiting('1' + OpenSession.SESSION[1:])
        self.assertEqual((p.communicate(timeout=5)[1], p.returncode), ('', 0))
        p = self.waiting(entrypoint='sdk-cli')
        self.assertEqual((p.communicate(timeout=5)[1], p.returncode), ('', 0))

    def test_other_input_does_nothing(self) -> None:
        for stdin in ('', '[]', '{}', json.dumps({'session_id': '../x'})):
            out = self.run_hook(stdin)
            self.assertEqual((out.returncode, out.stderr), (0, ''))


class Claims(TempHome):

    def setUp(self) -> None:
        super().setUp()
        self.github = FakeGitHub()
        self.patch(link, 'gh', self.github)
        self.patch(link, 'values', {})

    def host(self, name: str) -> None:
        self.patch(link, 'HOST', name)

    def test_only_the_first_pc_gets_a_target(self) -> None:
        self.assertEqual(link.claim('O/r#1'), (None, True))
        self.assertEqual(link.claim('o/r#1'), (None, False))
        self.host('laptop')
        self.assertEqual(link.claim('o/r#1'), ('main', False))
        link.release('o/r#1')
        self.assertEqual(link.claim('o/r#1'), ('main', False))
        self.assertEqual(link.claim('o/r#2'), (None, True))
        self.host('main')
        link.release('o/r#1')
        self.host('laptop')
        self.assertEqual(link.claim('o/r#1'), (None, True))

    def interfere(self, method: str, start: str, act: object) -> None:
        """Run act once, just before the first such request."""

        def before(m: str, path: str) -> None:
            if m == method and path.startswith(start):
                self.github.before = lambda *a: None
                act()

        self.github.before = before

    def test_claim_lost_while_it_is_renewed_is_not_taken_back(self) -> None:
        link.claim('o/r#1')
        name = link.claim_name('o/r#1')

        def other_pc() -> None:
            link.drop(name)
            link.create(name, {'target': 'o/r#1', 'host': 'laptop', 'at': time.time()})

        self.interfere('POST', 'graphql', other_pc)
        self.assertEqual(link.claim('o/r#1'), ('laptop', False))
        self.assertEqual(link.snapshot()[name]['host'], 'laptop')

    def test_release_leaves_a_claim_another_pc_got_meanwhile(self) -> None:
        link.claim('o/r#1')
        name = link.claim_name('o/r#1')

        def other_pc() -> None:
            link.drop(name)
            link.create(name, {'target': 'o/r#1', 'host': 'laptop', 'at': time.time()})

        self.interfere('POST', 'graphql', other_pc)
        link.release('o/r#1')
        self.assertEqual(link.snapshot()[name]['host'], 'laptop')

    def test_silent_pc_loses_its_claim_only_by_hand(self) -> None:
        name = link.claim_name('o/r#1')
        link.create(name, {'target': 'o/r#1', 'host': 'laptop', 'at': time.time() - 2 * link.SILENT})
        self.assertEqual(link.claim('o/r#1')[0], 'laptop')
        self.assertEqual(link.claim('o/r#1', take=True), (None, True))

    def test_failed_update_is_an_error(self) -> None:
        link.put('state/main', {'n': 1})
        real = self.github.__call__
        self.patch(link,
                   'gh',
                   lambda m, p, b=None: (False, {
                       'message': 'Bad gateway'
                   }) if m == 'PATCH' else real(m, p, b))
        with self.assertRaises(link.UnreachableError):
            link.put('state/main', {'n': 2})

    def test_claim_of_a_pc_gone_for_long_is_taken_over(self) -> None:
        old = time.time() - 2 * link.CLAIM_MAX
        name = link.claim_name('o/r#1')
        link.create(name, {'target': 'o/r#1', 'host': 'laptop', 'at': old})
        link.put('state/laptop', {'host': 'laptop', 'at': time.time()})
        self.assertEqual(link.claim('o/r#1'), ('laptop', False))
        link.put('state/laptop', {'host': 'laptop', 'at': old})
        self.assertEqual(link.claim('o/r#1'), (None, True))
        self.assertEqual(link.snapshot()[name]['host'], 'main')

    def test_takeover_is_lost_when_another_was_faster(self) -> None:
        name = link.claim_name('o/r#1')
        link.create(name, {'target': 'o/r#1', 'host': 'laptop', 'at': 0})
        old = link.refs()[name]
        link.drop(name)
        link.create(name, {'target': 'o/r#1', 'host': 'third', 'at': time.time()})
        self.assertFalse(link.swap(name, old, {'host': 'main'}))
        self.assertEqual(link.snapshot()[name]['host'], 'third')

    def test_no_answer_is_not_a_claim(self) -> None:
        self.github.down = True
        with self.assertRaises(link.UnreachableError):
            link.claim('o/r#1')


class TwoPcs(TempHome):
    """The daemons of the development PC and of a laptop, taking turns in this process."""

    def setUp(self) -> None:
        super().setUp()
        self.github = FakeGitHub()
        self.patch(link, 'gh', self.github)
        self.patch(link, 'values', {})
        self.patch(daemon, 'patrol_blocked', lambda: None)
        self.patch(daemon, 'clone_state', lambda target, marked=False: self.clones[link.HOST].get(target))
        self.patch(daemon, 'github_status', lambda wanted: {t: dict(self.todo) for t in wanted})
        self.patch(daemon, 'spawn_session', lambda target, *a: self.spawned.append((link.HOST, target)))
        self.patch(daemon, 'live_here', lambda: self.live[link.HOST])
        self.patch(daemon.notify_mod, 'MEMOS', self.home / 'memos')
        self.todo = {'state': 'todo', 'kind': 'pr', 'reason': 'レビュー依頼'}
        self.spawned = []
        self.live = {'main': {}, 'laptop': {}, 'third': {}}
        self.clones = {'main': {}, 'laptop': {}, 'third': {}}
        self.syncs = {h: daemon.new_sync() for h in self.live}

    @contextlib.contextmanager
    def on(self, host: str) -> None:
        with mock.patch.object(link, 'HOST', host), \
                mock.patch.object(daemon, 'sync', self.syncs[host]), \
                mock.patch.object(daemon, 'PATROL', self.home / f'patrol-{host}'), \
                mock.patch.object(daemon.notify_mod, 'REQUESTED', self.home / f'requested-{host}'), \
                mock.patch.object(daemon, 'STATE', self.home / f'state-{host}'):
            (self.home / f'patrol-{host}').mkdir(exist_ok=True)
            yield

    def rounds(self, *hosts: str) -> None:
        for host in hosts:
            with self.on(host):
                daemon.sync_once()

    def label(self, host: str, target: str = 'o/r#1') -> dict:
        with self.on(host):
            daemon.view([target])
            return daemon.status([target])['targets'].get(target) or {}

    def test_work_on_one_pc_shows_on_the_other_and_is_not_started_there(self) -> None:
        for here, there, name in (('main', 'laptop', '開発 PC'), ('laptop', 'main', 'laptop')):
            with self.subTest(here=here):
                self.live[here] = {'o/r#1': {'state': 'working', 'session': 'n', 'url': 'u'}}
                self.rounds(here, there)
                entry = self.label(there)
                self.assertEqual((entry['state'], entry['pc'], entry['url']), ('working', name, 'u'))
                self.assertNotIn('request', entry)
                with self.on(there):
                    self.assertEqual(daemon.draft('o/r#1')[0], 409)
                    self.assertEqual(link.claim('o/r#1'), (here, False))
                self.live[here] = {}
                # The claim outlives the session only for the grace period.
                with mock.patch.object(daemon, 'CLAIM_GRACE', 0), mock.patch.object(daemon, 'GONE_MIN', 0):
                    self.rounds(here, there)
                self.assertTrue(self.label(there)['request'])
        self.assertEqual(self.spawned, [])

    def test_open_session_elsewhere_keeps_the_label_but_offers_no_run(self) -> None:
        self.live['main'] = {'o/r#1': {'state': 'idle', 'session': 'n', 'url': 'u'}}
        self.rounds('main', 'laptop')
        entry = self.label('laptop')
        self.assertEqual((entry['state'], entry['pc']), ('todo', '開発 PC'))
        self.assertNotIn('request', entry)

    def test_issue_session_of_another_pc_shows_at_the_pull_request(self) -> None:
        self.todo['issues'] = ['o/r#1']
        for state in ('ready', 'idle'):
            self.live['main'] = {'o/r#1': {'state': state, 'session': 'n', 'url': 'u'}}
            self.syncs['main']['sent'] = (0, None)
            self.rounds('main', 'laptop')
            entry = self.label('laptop', 'o/r#7')
            self.assertEqual((entry['pc'], entry['url'], entry.get('request')), ('開発 PC', 'u', None))

    def test_request_does_not_cover_a_pull_request_label(self) -> None:
        self.patch(daemon, 'sync', {**daemon.sync, 'asked': {'o/r#1': {'id': 'x', 'at': 0}}, 'failed': {}})
        for state in ('pr', 'handled', 'done'):
            targets = {'o/r#1': {'state': state}}
            daemon.show_asked(targets)
            self.assertEqual(targets['o/r#1']['state'], state)

    def test_run_here(self) -> None:
        self.rounds('main', 'laptop')
        with self.on('laptop'):
            self.assertEqual(daemon.draft('o/r#1')[0], 200)
        self.assertEqual(self.spawned, [('laptop', 'o/r#1')])

    def test_run_on_the_development_pc_from_any_other(self) -> None:
        for host in ('laptop', 'third'):
            self.spawned.clear()
            with self.on(host):
                self.assertEqual(daemon.ask_dev('o/r#1', 'draft')[0], 200)
                daemon.ask_dev('o/r#1', 'draft')
            self.assertEqual(self.label(host)['state'], 'asked')
            self.rounds('laptop', 'main', 'main')
            self.assertEqual(self.spawned, [('main', 'o/r#1')])
            self.rounds(host)
            self.assertEqual(self.label(host)['state'], 'todo')
            self.assertFalse([r for r in self.github.refs if '/req/' in r])

    def test_refused_request_tells_why(self) -> None:
        with self.on('laptop'):
            daemon.ask_dev('o/r#1', 'start')
        self.rounds('main', 'laptop')
        self.assertEqual(self.label('laptop')['answer'], '下書きがありません。')
        self.assertEqual(self.spawned, [])

    def test_old_request_is_not_started(self) -> None:
        request = {'id': 'x', 'target': 'o/r#1', 'action': 'draft', 'host': 'laptop', 'at': 0}
        link.create('req/x', request)
        self.rounds('main')
        self.assertEqual(self.spawned, [])

    def test_bad_requests(self) -> None:
        for target, action in (('o/r', 'draft'), ('o/r#1; x', 'draft'), ('o/r#1', 'open')):
            with self.on('laptop'):
                self.assertEqual(daemon.ask_dev(target, action)[0], 404)
            link.create('req/x', {'id': 'x', 'target': target, 'action': action, 'at': time.time()})
            self.rounds('main')
        self.assertEqual(self.spawned, [])

    def test_clones_decide_where_it_can_run(self) -> None:
        for main, laptop, state, runs in ((None, 'needs-clone', 'todo', True), ('needs-clone', None, 'needs_clone',
                                                                                True), ('needs-clone', 'needs-clone',
                                                                                        'needs_clone', False)):
            self.clones = {'main': {'o/r#1': main}, 'laptop': {'o/r#1': laptop}}
            self.label('laptop')
            self.syncs['laptop']['sent'] = self.syncs['main']['sent'] = (0, None)
            self.rounds('laptop', 'main', 'laptop')
            entry = self.label('laptop')
            self.assertEqual((entry['state'], entry.get('request', False)), (state, runs))
            if runs:
                self.assertEqual((bool(entry['dev']), bool(entry['here'])), (bool(main), bool(laptop)))
            with self.on('laptop'):
                self.assertEqual(daemon.draft('o/r#1')[0], 409 if laptop else 200)

    def test_patrol_state_comes_from_the_development_pc(self) -> None:
        with self.on('main'):
            (daemon.PATROL / 'pending.json').write_text(json.dumps({'o/r#2': {'id': 7, 'snapshot': ['x']}}))
            (daemon.PATROL / 'seen.json').write_text(json.dumps({'notif:5': {'reason': 'bot', 'updated_at': 'y'}}))
        self.rounds('main', 'laptop')
        self.assertEqual(self.label('laptop', 'o/r#2')['state'], 'draft')
        with self.on('laptop'):
            self.assertEqual(daemon.status([])['notifs']['5']['state'], 'skip')

    def test_state_is_sent_only_when_it_changes(self) -> None:
        self.rounds('main')
        value = self.syncs['main']['sent'][1]
        at = time.time() - daemon.SEND_GAP - 5
        self.syncs['main']['sent'] = (at, value)
        self.rounds('main')
        self.assertEqual(self.syncs['main']['sent'], (at, value))
        self.live['main'] = {'o/r#1': {'state': 'working'}}
        self.rounds('main')
        self.assertGreater(self.syncs['main']['sent'][0], at)

    def test_pages_in_two_windows_do_not_keep_it_busy(self) -> None:
        with self.on('laptop'):
            for target in ('o/r#1', 'o/r#2'):
                daemon.view([target])
            daemon.sync_wake.clear()
            for target in ('o/r#1', 'o/r#2') * 3:
                daemon.view([target])
            self.assertFalse(daemon.sync_wake.is_set())
            self.assertEqual(daemon.published({})['wanted'], ['o/r#1', 'o/r#2'])

    def test_session_that_is_gone_for_a_moment_keeps_its_claim(self) -> None:
        self.live['main'] = {'o/r#1': {'state': 'working'}}
        with mock.patch.object(daemon, 'CLAIM_GRACE', 0):
            self.rounds('main')
            self.live['main'] = {}
            self.rounds('main', 'main')
            self.assertEqual([v['host'] for n, v in link.snapshot().items() if n.startswith('claim/')], ['main'])
            self.syncs['main']['gone'] = {'o/r#1': time.time() - daemon.GONE_MIN - 1}
            self.rounds('main')
        self.assertEqual([n for n in link.snapshot() if n.startswith('claim/')], [])

    def test_own_session_keeps_its_label(self) -> None:
        self.live['laptop'] = {'o/r#1': {'state': 'idle', 'session': 'old', 'url': 'theirs'}}
        self.rounds('laptop', 'main')
        rec = {'session': 's1', 'github': 'o/r#1', 'name': 'n', 'url': 'mine'}
        daemon.notify_mod.remember('o/r#1', rec)
        self.patch(daemon.notify_mod, 'live_session', lambda s: {'entrypoint': 'claude-vscode', 'status': 'busy'})
        entry = self.label('main')
        self.assertEqual((entry['state'], entry['url'], entry.get('pc')), ('working', 'mine', None))

    def test_unanswered_request_is_taken_back_by_running_here(self) -> None:
        with self.on('laptop'):
            daemon.ask_dev('o/r#1', 'draft')
        entry = self.label('laptop')
        self.assertEqual((entry['state'], entry['request'], entry['dev']), ('asked', True, '依頼済み'))
        with self.on('laptop'):
            self.assertEqual(daemon.draft('o/r#1')[0], 200)
        self.rounds('main')
        self.assertEqual(self.spawned, [('laptop', 'o/r#1')])

    def test_request_the_development_pc_has_is_not_run_here_too(self) -> None:
        with self.on('laptop'):
            daemon.ask_dev('o/r#1', 'draft')
        self.rounds('main')
        with self.on('laptop'):
            self.assertEqual(daemon.draft('o/r#1')[0], 409)
        self.assertEqual(self.spawned, [('main', 'o/r#1')])

    def test_silent_pc_can_be_taken_over(self) -> None:
        self.live['laptop'] = {'o/r#1': {'state': 'idle', 'session': 'n', 'url': 'u'}}
        self.rounds('laptop')
        value = {**link.snapshot()['state/laptop'], 'at': time.time() - 2 * link.SILENT}
        link.put('state/laptop', value)
        name = link.claim_name('o/r#1')
        link.drop(name)
        link.create(name, {'target': 'o/r#1', 'host': 'laptop', 'at': value['at']})
        self.rounds('main')
        entry = self.label('main')
        self.assertTrue(entry['silent'] and entry['request'])
        args = []
        self.patch(daemon, 'spawn_session', lambda target, *a: args.extend(a))
        with self.on('main'):
            self.assertEqual(daemon.draft('o/r#1')[0], 200)
        self.assertEqual(args[0], '--take')

    def test_run_button_of_a_pull_request_goes_on_with_the_issue(self) -> None:
        self.todo.update(kind='pr', mine=True, issues=['o/r#1'])
        args = []
        self.patch(daemon, 'spawn_session', lambda target, *a: args.extend((target, *a)))
        rec = {'session': 's1', 'github': 'o/r#1', 'name': 'n', 'url': 'u'}
        self.patch(daemon, 'remembered_sessions', lambda: [rec])
        self.patch(daemon.notify_mod, 'live_session', lambda s: None)
        with self.on('main'):
            self.assertEqual(daemon.draft('o/r#7')[0], 200)
        self.assertEqual((args[:3], args[-2:]), (['o/r#7', '--task', 'o/r#7'], ['--session-of', 'o/r#1']))

    def test_start_that_comes_to_nothing_is_told_where_it_was_asked(self) -> None:
        with self.on('laptop'):
            daemon.ask_dev('o/r#1', 'draft')
        self.rounds('main', 'laptop')
        with self.on('main'):
            daemon.watch_start(mock.Mock(wait=lambda: notify.CLAIMED), 'o/r#1')
        self.rounds('main', 'laptop')
        self.assertEqual(self.label('laptop')['answer'], daemon.START_FAILED[notify.CLAIMED])
        self.assertEqual(self.label('main')['answer'], daemon.START_FAILED[notify.CLAIMED])

    def test_ended_session_is_opened_again_only_when_free(self) -> None:
        rec = {'session': 's1', 'github': 'o/r#1', 'name': 'n', 'cwd': '/', 'url': 'u'}
        self.patch(daemon.notify_mod, 'live_session', lambda s: None)
        with self.on('laptop'):
            link.claim('o/r#1')
        with self.on('main'):
            self.assertEqual(daemon.hold(rec)[0], 409)
            self.github.down = True
            self.assertEqual(daemon.hold(rec)[0], 502)
            self.github.down = False
            self.assertIsNone(daemon.hold({**rec, 'github': 'o/r#2'}))
        with self.on('laptop'):
            self.assertEqual(link.claim('o/r#2')[0], 'main')

    def test_broken_state_does_not_end_the_loop(self) -> None:
        link.put('state/laptop', {'host': 'laptop', 'viewing': True, 'at': 'x', 'live': [1]})
        rounds = []

        def wait(timeout: float) -> bool:
            rounds.append(timeout)
            if len(rounds) == 2:
                raise KeyboardInterrupt
            return False

        event = mock.Mock(wait=wait)
        with self.on('main'), mock.patch.object(daemon, 'sync_wake', event), \
                mock.patch.object(daemon.time, 'sleep'), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyboardInterrupt):
                daemon.sync_loop()
        self.assertEqual(len(rounds), 2)

    def test_unreachable_github_keeps_what_was_known(self) -> None:
        self.live['main'] = {'o/r#1': {'state': 'working'}}
        self.rounds('main', 'laptop')
        self.github.down = True
        with self.assertRaises(link.UnreachableError):
            self.rounds('laptop')
        self.assertEqual(self.label('laptop')['state'], 'working')
        with self.on('laptop'):
            self.assertEqual(daemon.ask_dev('o/r#2', 'draft')[0], 502)


class LiveHere(TempHome):

    def test_every_kind_of_session_is_told(self) -> None:
        for name in ('STATE', 'PATROL'):
            self.patch(daemon, name, self.home / f'd-{name.lower()}')
            (self.home / f'd-{name.lower()}').mkdir()
        daemon.notify_mod.REQUESTED.mkdir()
        (daemon.STATE / 'a.json').write_text(json.dumps({'github': 'O/r#1', 'pid': 1, 'name': 'a', 'url': 'ua'}))
        (daemon.STATE / 'b.json').write_text(json.dumps({'github': 'o/r#2', 'pid': 2, 'name': 'b', 'url': 'ub'}))
        (daemon.STATE / 'broken.json').write_text('[')
        self.patch(daemon.notify_mod, 'session_info', lambda pid: {'status': 'busy'} if pid == 1 else None)
        daemon.notify_mod.remember('o/r#3', {'github': 'o/r#3', 'session': 's3', 'name': 'c', 'url': 'uc'})
        self.patch(daemon.notify_mod, 'live_session', lambda s: {'status': 'idle'})
        (daemon.notify_mod.REQUESTED / 'd.json').write_text(json.dumps({'target': 'o/r#4', 'at': time.time()}))
        started = {'ts': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'started': {'target': 'o/r#5'}}
        (daemon.PATROL / 'log.jsonl').write_text(json.dumps(started) + '\n')
        found = {t: e['state'] for t, e in daemon.live_here().items()}
        self.assertEqual(found, {
            'o/r#1': 'working',
            'o/r#3': 'idle',
            'o/r#4': 'working',
            'o/r#5': 'working',
        })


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

    def test_userscript_loads_its_body(self) -> None:
        headers = {'Host': f'127.0.0.1:{self.port}'}
        code, _, loader = self.request('GET', '/claude-handoff-open.user.js', headers)
        self.assertEqual(code, 200)
        self.assertRegex(loader, r'// @version +26\.\d+\n')
        self.assertIn('claude-handoff-open.js', loader)
        self.assertEqual(self.request('GET', '/claude-handoff-open.js', headers)[0], 403)
        code, _, body = self.request('GET', '/claude-handoff-open.js', {**headers, 'X-Claude-Handoff': '1'})
        self.assertEqual((code, body.partition('\n')[2]), (200, daemon.BODY.read_text()))

    def test_status_tells_of_a_newer_body(self) -> None:
        headers = {'Host': f'127.0.0.1:{self.port}', 'X-Claude-Handoff': '1'}
        name = daemon.BODY.name
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(daemon, 'BODY', pathlib.Path(tmp) / name), \
                mock.patch.object(daemon, 'status', lambda wanted: {}), mock.patch.object(daemon, 'view'), \
                mock.patch.object(daemon, 'pc_info', dict):
            seen = []
            for code in ('a();', 'b();'):
                daemon.BODY.write_text(code)
                version = json.loads(self.request('GET', '/status', headers)[2])['script']
                body = self.request('GET', '/claude-handoff-open.js', headers)[2]
                self.assertEqual(body, f"const SCRIPT = '{version}';\n{code}")
                seen.append(version)
        self.assertNotEqual(*seen)

    def test_refusals(self) -> None:
        headers = {'Host': f'127.0.0.1:{self.port}'}
        self.assertEqual(self.request('POST', '/ask?github=o/r%231&action=draft', headers)[0], 403)
        self.assertEqual(self.request('POST', '/start?github=o/r%231', headers)[0], 403)
        self.assertEqual(self.request('GET', '/start?github=o/r%231', {**headers, 'X-Claude-Handoff': '1'})[0], 405)
        self.assertEqual(self.request('GET', '/status', {'Host': 'rebind.example'})[0], 403)


if __name__ == '__main__':
    unittest.main()
