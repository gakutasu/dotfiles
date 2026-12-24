import contextlib
from datetime import datetime
from datetime import timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    'patrol_turn',
    Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'patrol' / 'turn.py')
turn = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(turn)

OLD, NEW = 'a' * 40, 'b' * 40
NOW = datetime(2026, 12, 24, 23, tzinfo=timezone.utc).timestamp()
HOUR = 3600


def at(hour: int) -> str:
    return f'2026-12-24T{hour:02}:00:00Z'


def said(who: str, hour: int, body: str = 'text', kind: str = 'User', **extra: str) -> dict:
    return {
        'author': {
            '__typename': kind,
            'login': who
        },
        'createdAt': at(hour),
        'submittedAt': at(hour),
        'body': body,
        'url': f'u{hour}',
        **extra
    }


def asked(hour: int, who: str = 'me') -> dict:
    return {'createdAt': at(hour), 'requestedReviewer': {'login': who}}


def written(is_open: bool, head: str, hour: int = 3) -> dict:
    """Return a draft of a review for head, last changed at hour."""
    return {'review': True, 'open': is_open, 'heads': [head], 'written': NOW - (23 - hour) * HOUR}


def pull(**changes: object) -> dict:
    """Return a pull request of "author", reviewed by me at 4, with changes over it."""
    pr = {
        '__typename': 'PullRequest',
        'assignees': {
            'nodes': []
        },
        'createdAt': at(0),
        'url': 'pull/1',
        'body': '',
        'state': 'OPEN',
        'isDraft': False,
        'headRefOid': NEW,
        'author': {
            'login': 'author'
        },
        'requests': [],
        'asked': [asked(1)],
        'reviews': [said('me', 4, state='CHANGES_REQUESTED')],
        'comments': [],
        'threads': [],
        **changes
    }
    nodes = {'reviewRequests': 'requests', 'timelineItems': 'asked', 'reviews': 'reviews', 'comments': 'comments'}
    for key, name in nodes.items():
        pr[key] = {'nodes': pr[name]}
    pr['reviewThreads'] = {'nodes': [{'first': {'nodes': t[:1]}, 'comments': {'nodes': t}} for t in pr['threads']]}
    return pr


def issue(who: str, *comments: dict, body: str = 'text', assigned: str = 'other') -> dict:
    return turn.fetched({
        '__typename': 'Issue',
        **said(who, 1, body), 'assignees': {
            'nodes': [{
                'login': assigned
            }]
        },
        'comments': {
            'nodes': list(comments)
        }
    })


class Turn(unittest.TestCase):

    def lines(self, pr: dict, draft: dict | None = None, known: dict | None = None) -> list[str]:
        return list(turn.turn('o/r#1', pr, 'me', {'o/team'}, draft, known or {}, NOW))

    def test_new_commits_after_my_review_are_not_my_turn(self) -> None:
        for is_open in (False, True):
            lines = self.lines(pull(), written(is_open, OLD))
            self.assertEqual(lines, ['WAIT o/r#1 review submitted, not requested again'])

    def test_requested_again_is_a_follow_up_once(self) -> None:
        pr = pull(requests=[asked(0)], asked=[asked(1), asked(6)], threads=[[said('me', 4), said('author', 5)]])
        key = f'{at(6)}@{NEW}'
        # Also without a new commit, when the author has only answered.
        for heads in ([OLD], [NEW]):
            self.assertEqual(self.lines(pr, written(False, heads[0]))[0], f'TURN follow o/r#1 rerequest {key}')
        self.assertTrue(self.lines(pr, None, {'request': at(6), 'head': NEW})[0].startswith('WAIT'))
        # Reviewed since, and asked once more.
        pr = pull(requests=[asked(0)], asked=[asked(6), asked(9)], reviews=[said('me', 8, state='APPROVED')])
        self.assertIn(f'rerequest {at(9)}', self.lines(pr, None, {'request': at(6), 'head': OLD})[0])

    def test_my_answer_in_a_thread_does_not_hide_a_request(self) -> None:
        reviews = [said('me', 4, state='CHANGES_REQUESTED'), said('me', 7, '', state='COMMENTED')]
        pr = pull(requests=[asked(0)], asked=[asked(1), asked(6)], reviews=reviews)
        self.assertIn('rerequest', self.lines(pr)[0])

    def test_request_of_my_team(self) -> None:
        team = {'requestedReviewer': {'slug': 'Team', 'organization': {'login': 'O'}}}
        # The one from before my review stays on GitHub.
        old = pull(requests=[team], asked=[{**team, 'createdAt': at(1)}])
        self.assertTrue(self.lines(old)[0].startswith('WAIT'))
        self.assertIn('rerequest', self.lines(pull(requests=[team], asked=[{**team, 'createdAt': at(6)}]))[0])
        other = {'requestedReviewer': {'slug': 'x', 'organization': {'login': 'o'}}}
        self.assertTrue(
            self.lines(pull(requests=[other], asked=[{
                **other, 'createdAt': at(6)
            }]))[0].startswith('WAIT'))

    def test_first_review(self) -> None:
        pr = pull(requests=[asked(0)], reviews=[said('me', 4, state='PENDING', submittedAt=None)])
        key = f'{at(1)}@{NEW}'
        self.assertEqual(self.lines(pr), [f'TURN review o/r#1 {key}'])
        self.assertTrue(self.lines(pr, None, {'request': at(1), 'head': NEW})[0].startswith('WAIT'))
        self.assertEqual(self.lines(pr, written(True, NEW[:7])), ['WAIT o/r#1 draft waits for me'])
        # A draft that I have yet to submit goes along with the commits.
        draft = written(True, OLD)
        self.assertEqual(self.lines(pr, draft), [f'TURN follow o/r#1 head {key}'])
        self.assertTrue(self.lines(pr, draft, {'request': at(1), 'head': NEW})[0].startswith('WAIT'))

    def test_draft_closed_and_own(self) -> None:
        requests = {'requests': [asked(0)], 'asked': [asked(6)]}
        self.assertEqual(self.lines(pull(isDraft=True, **requests)), ['WAIT o/r#1 draft'])
        self.assertEqual(self.lines(pull(state='MERGED', **requests)), [])
        self.assertEqual(self.lines(pull(author={'login': 'me'}, **requests)), [])

    def test_answers_to_my_review(self) -> None:
        threads = [
            [said('me', 4), said('author', 5, 'which\none?')],
            [said('me', 4), said('author', 5), said('me', 6)],
            [said('me', 4), said('ci', 7, kind='Bot')],
            [said('other', 4), said('author', 7)],
            [said('other', 4), said('author', 9, '@me ok?')],
            [said('other', 4), said('me', 5), said('author', 10, 'so?')],
        ]
        comments = [said('author', 6, 'done'), said('other', 7, 'cc @me-too'), said('other', 8, 'hey @me')]
        pr = pull(threads=threads, comments=comments)
        lines = self.lines(pr)
        self.assertEqual(lines, [
            f'TURN replies o/r#1 5 replies:{at(10)}', '  to u4: "text"', '  u5 author: "which one?"',
            '  to u4: "text"', '  u6 author: "done"', '  u8 other: "hey @me"', '  u9 author: "@me ok?"',
            '  to u5: "text"', '  u10 author: "so?"'
        ])
        self.assertEqual(len(self.lines(pr, None, {'replies': at(6)})), 6)
        self.assertTrue(self.lines(pr, None, {'replies': at(10)})[0].startswith('WAIT'))
        # The work on a request covers the answers before it.
        self.assertEqual(len(self.lines(pr, None, {'request': at(7), 'head': NEW})), 6)

    def test_answers_to_my_comment_anywhere(self) -> None:
        talk = [said('other', 4), said('me', 5, 'may I?'), said('ci', 6, kind='Bot'), said('other', 7, 'sure')]
        expected = [f'TURN replies o/r#1 1 replies:{at(7)}', '  to u5: "may I?"', '  u7 other: "sure"']
        for state in ('OPEN', 'MERGED', 'CLOSED'):
            for draft in (False, True):
                pr = pull(state=state, isDraft=draft, asked=[], reviews=[], comments=talk)
                self.assertEqual(self.lines(pr), expected)
        self.assertEqual(self.lines(issue('author', *talk)), expected)
        self.assertEqual(self.lines(issue('author', *talk), None, {'replies': at(7)}), [])
        self.assertEqual(self.lines(issue('author', *talk, said('me', 8))), [])
        # Others among themselves, before I said anything.
        self.assertEqual(self.lines(issue('author', said('other', 4), said('author', 5))), [])

    def test_answers_in_what_i_opened(self) -> None:
        self.assertEqual(self.lines(issue('me', said('other', 4)))[1:], ['  u4 other: "text"'])
        threads = [[said('other', 5, 'why?')], [said('other', 6), said('me', 7)]]
        review = said('other', 8, 'see below', state='CHANGES_REQUESTED')
        mine = pull(author={'login': 'me'}, reviews=[review], threads=threads)
        self.assertEqual(self.lines(mine)[1:], ['  u5 other: "why?"', '  u8 other: "see below"'])
        mine['reviewThreads']['nodes'][0]['isResolved'] = True
        self.assertEqual(self.lines(mine)[1:], ['  u8 other: "see below"'])

    def test_one_answer_in_a_thread_leaves_the_others_open(self) -> None:
        # GitHub keeps an answer in a thread as a review without a text.
        empty = said('me', 7, '', state='COMMENTED')
        threads = [[said('other', 5, '@me why?')], [said('other', 6, '@me how?'), said('me', 7)]]
        for who in ('me', 'author'):
            pr = pull(author={'login': who}, asked=[], reviews=[empty], threads=threads)
            self.assertEqual(self.lines(pr)[1:], ['  u5 other: "@me why?"'])
        # A review of my own pull request does not cover them either.
        own = pull(author={'login': 'me'}, reviews=[said('me', 7, state='COMMENTED')], threads=threads)
        self.assertEqual(self.lines(own)[1:], ['  u5 other: "@me why?"'])

    def test_handing_out_the_first_review_keeps_the_question(self) -> None:
        talk = [said('me', 3, 'may I?'), said('author', 5, 'why?')]
        pr = pull(requests=[asked(0)], asked=[asked(6)], reviews=[], comments=talk)
        self.assertEqual(self.lines(pr, None, {'request': at(6), 'head': NEW})[-1], '  u5 author: "why?"')

    def test_talk_of_others_after_my_comment(self) -> None:
        talk = [said('me', 5), said('author', 6, '@other can you test it?')]
        self.assertEqual(self.lines(issue('author', *talk)), [])
        # My review counts as what the author answers.
        pr = pull(reviews=[said('me', 4, 'may I?', state='COMMENTED')], comments=[said('author', 5, 'sure')])
        self.assertEqual(self.lines(pr)[1:], ['  to u4: "may I?"', '  u5 author: "sure"'])

    def test_answer_with_a_draft_is_not_asked_for_again(self) -> None:
        pr = pull(comments=[said('author', 5, 'ok?'), said('author', 6, 'and?')])
        draft = {'review': False, 'open': False, 'heads': [], 'written': 0, 'answers': {'u5'}}
        self.assertEqual(self.lines(pr, draft)[2:], ['  u6 author: "and?"'])

    def test_session_is_the_one_of_what_was_answered(self) -> None:
        threads = [[said('me', 4), said('author', 6, 'ok?')], [said('me', 5)]]
        seen = []
        list(turn.turn('o/r#1', pull(threads=threads), 'me', set(), None, {}, NOW, lambda said: seen.extend(said)))
        self.assertEqual([c['url'] for c in seen], ['u4'])

    def test_comment_i_have_yet_to_submit(self) -> None:
        pr = turn.fetched(pull(threads=[[said('author', 5, '@me ok?'), said('me', 6, createdAt=None)]]))
        self.assertEqual(self.lines(pr)[1:], ['  u5 author: "@me ok?"'])

    def test_issue_that_names_me(self) -> None:
        for reviews, found in (([], 1), ([said('me', 4, state='APPROVED')], 0)):
            pr = pull(body='@me ok?', createdAt=at(1), reviews=reviews, asked=[])
            self.assertEqual(sum('ok?' in line for line in self.lines(pr)), found)
        self.assertEqual(self.lines(issue('author', body='@me ok?'))[1:], ['  u1 author: "@me ok?"'])
        self.assertEqual(self.lines(issue('author', body='@me ok?', assigned='me')), [])

    def test_only_a_comment_for_the_other_answers_them(self) -> None:
        question = said('author', 5, 'ok?')
        for mine, answered in (('@claude review', False), ('@author yes', True), ('yes', True)):
            lines = self.lines(pull(comments=[question, said('me', 6, mine)]))
            self.assertEqual(lines[0].startswith('WAIT'), answered, mine)

    def test_long_answer_is_marked_as_cut(self) -> None:
        line = self.lines(pull(comments=[said('author', 5, 'x' * 9000)]))[-1]
        self.assertTrue(line.endswith(turn.CUT + '"'))

    def test_question_shows_next_to_a_request(self) -> None:
        pr = pull(requests=[asked(0)], asked=[asked(6)], threads=[[said('me', 4), said('author', 5, 'ok?')]])
        self.assertEqual([line.split()[1] for line in self.lines(pr)], ['follow', 'replies', 'u4:', 'author:'])

    def test_answer_in_a_thread_before_my_review_keeps_the_request(self) -> None:
        pr = pull(requests=[asked(0)], reviews=[said('me', 4, '', state='COMMENTED')])
        self.assertTrue(self.lines(pr)[0].startswith('TURN review'))

    def test_requested_again_after_a_draft_i_threw_away(self) -> None:
        pr = pull(requests=[asked(0)], asked=[asked(1), asked(6)], reviews=[])
        for known in ({}, {'request': at(1), 'head': OLD}):
            self.assertIn('follow o/r#1 rerequest', self.lines(pr, written(False, OLD), known)[0])
        # New commits do not bring it back, however long ago that was.
        pr = pull(requests=[asked(0)], reviews=[])
        for draft in (written(False, OLD), None):
            self.assertTrue(self.lines(pr, draft, {'request': at(1), 'head': OLD})[0].startswith('WAIT'))

    def test_request_of_me_is_not_mixed_with_one_of_my_team(self) -> None:
        team = {'requestedReviewer': {'slug': 'team', 'organization': {'login': 'o'}}}
        # Mine from 6 was taken back.
        pr = pull(requests=[team], asked=[{**team, 'createdAt': at(1)}, asked(6)])
        self.assertTrue(self.lines(pr)[0].startswith('WAIT'))

    def test_work_without_a_draft_comes_back(self) -> None:
        pr = pull(requests=[asked(0)], asked=[asked(6)])
        known = {'request': at(6), 'head': NEW, 'request_at': NOW - 7 * HOUR, 'request_tries': 1}
        self.assertIn('rerequest', self.lines(pr, written(False, NEW), known)[0])
        # Written before the session was done, or after.
        for hour in (15, 17):
            self.assertTrue(self.lines(pr, written(True, NEW, hour), known)[0].startswith('WAIT'))
        self.assertTrue(self.lines(pr, None, {**known, 'request_at': NOW - HOUR})[0].startswith('WAIT'))
        self.assertTrue(self.lines(pr, None, {**known, 'request_at': None})[0].startswith('WAIT'))
        self.assertTrue(self.lines(pr, None, {**known, 'request_tries': 3})[0].startswith('TURN failed o/r#1 '))
        # A first review, a draft that went along, and an answer.
        self.assertTrue(
            self.lines(pull(requests=[asked(0)], asked=[asked(6)], reviews=[]), None,
                       known)[0].startswith('TURN review'))
        first = pull(requests=[asked(0)], asked=[asked(6)], reviews=[])
        self.assertIn(' head ', self.lines(first, written(True, OLD), known)[0])
        pr = pull(threads=[[said('me', 4), said('author', 5, 'ok?')]])
        known = {'replies': at(5), 'replies_from': '', 'replies_at': NOW - 7 * HOUR, 'replies_tries': 1}
        self.assertTrue(self.lines(pr, None, known)[0].startswith('TURN replies o/r#1 1 '))
        self.assertTrue(self.lines(pr, None, {**known, 'replies_tries': 3})[0].startswith('TURN failed'))
        self.assertTrue(self.lines(pr, written(False, OLD, 17), known)[0].startswith('WAIT'))


class State(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for name, path in (('STATE', 'd/turn.json'), ('HANDOFF', 'handoff'), ('INBOX', 'inbox'),
                           ('TARGETS', 'targets'), ('PROJECTS', 'projects')):
            patch = mock.patch.object(turn, name, self.home / path)
            patch.start()
            self.addCleanup(patch.stop)
        (self.home / 'handoff' / 'done').mkdir(parents=True)
        for name in ('inbox', 'targets', 'projects/all'):
            (self.home / name).mkdir(parents=True)

    def test_done_is_remembered_and_a_wrong_key_is_refused(self) -> None:
        self.assertEqual(turn.remember('O/r#1', f'{at(6)}@{NEW}', False), 0)
        # The answers a session has read may be later than those it was asked for, never earlier.
        for hour in (7, 5):
            self.assertEqual(turn.remember('o/r#1', f'replies:{at(hour)}', False), 0)
        entry = turn.load()['o/r#1']
        self.assertEqual((entry['request'], entry['head'], entry['replies']), (at(6), NEW, at(7)))
        self.assertEqual((entry['request_at'], entry['replies_at']), (None, None))
        with contextlib.redirect_stderr(io.StringIO()):
            for ref, key in (('o/r', f'{at(6)}@{NEW}'), ('o/r#1', 'x'), ('o/r#1', 'replies:x'), ('o/r#1',
                                                                                                 f'@{NEW[:7]}')):
                self.assertEqual(turn.remember(ref, key, True), 2)

    def test_tries_count_until_a_draft_is_written(self) -> None:
        for key, what in ((f'{at(6)}@{NEW}', 'request'), (f'replies:{at(7)}', 'replies')):
            for tries in (1, 2):
                turn.remember('o/r#1', key, True)
                self.assertEqual(turn.load()['o/r#1'][f'{what}_tries'], tries)
        self.assertEqual(turn.load()['o/r#1']['replies_from'], '')
        memo = self.home / 'handoff' / 'a-reply.md'
        memo.write_text('---\ngithub: o/r#1\n---\n')
        os.utime(memo, (time.time() + 9, time.time() + 9))
        turn.remember('o/r#1', f'replies:{at(8)}', True)
        entry = turn.load()['o/r#1']
        self.assertEqual((entry['replies_tries'], entry['replies_from']), (1, at(7)))

    def test_work_that_an_open_session_has_yet_to_take_is_not_lost(self) -> None:
        for ref in ('o/r#1', 'o/r#11'):
            turn.remember(ref, f'{at(6)}@{NEW}', True)
        state = turn.load()
        for entry in state.values():
            entry['request_at'] = 1
        turn.STATE.write_text(json.dumps(state))
        (turn.INBOX / 'session').write_text(json.dumps({'prompt': '（O/r#11）'}))
        turn.still_waiting()
        state = turn.load()
        self.assertEqual((state['o/r#1']['request_at'], state['o/r#11']['request_at'] > 1), (1, True))

    def session(self, target: str, *lines: tuple[str, str]) -> None:
        name = target.replace('/', '-')
        (self.home / 'targets' / f'{name}.json').write_text(json.dumps({'session': name, 'key': target}))
        text = '\n'.join(json.dumps({'timestamp': when, 'text': text}) for when, text in lines)
        (self.home / 'projects' / 'all' / f'{name}.jsonl').write_text(text)

    def test_session_that_wrote_my_comment(self) -> None:
        first, second = (said('me', hour, url=f'https://x/1#issuecomment-{hour}00') for hour in (5, 7))
        self.assertIsNone(turn.posted_by([first, second]))
        self.session('o/a#1', ('2026-12-24T05:00:03.100Z', 'posted 500'), (at(9), 'issuecomment-700'))
        self.session('o/b#1', (at(8), 'read issuecomment-500'), ('2026-12-24T07:00:02Z', 'number 17001'))
        # Who only reads it later did not write it, and a longer number is another comment.
        self.assertEqual(turn.posted_by([first, second]), 'o/a#1')
        self.session('o/c#1', ('2026-12-24T07:00:02Z', '{"id":700}'))
        self.session('o/d#1', ('2026-12-24T07:01:00Z', 'read 700'))
        self.assertEqual(turn.posted_by([first, second]), 'o/c#1')
        self.assertEqual(turn.posted_by([first]), 'o/a#1')
        self.assertIsNone(turn.posted_by([]))

    def test_review_requests_survive_another_search_that_fails(self) -> None:
        answers = {'user': '{"login": "me"}', 'user/teams?per_page=100': '[]'}

        def search(query: str) -> set[str]:
            if 'requested' not in query:
                raise RuntimeError('no')
            return {'o/r#1'}

        out = io.StringIO()
        with mock.patch.object(turn, 'gh', answers.get), mock.patch.object(turn, 'search', search), \
                mock.patch.object(turn, 'fetch', lambda ref: pull(requests=[asked(0)], reviews=[])), \
                contextlib.redirect_stdout(out):
            self.assertEqual(turn.check(), 0)
        self.assertEqual([line.split()[0] for line in out.getvalue().splitlines()], ['ERROR'] * 4 + ['TURN'])

    def test_commented(self) -> None:
        nodes = [{'issue': {'number': n, 'updatedAt': at(n), 'repository': {'nameWithOwner': 'O/R'}}} for n in (3, 5)]
        answer = json.dumps({'data': {'viewer': {'issueComments': {'nodes': nodes}}}})
        with mock.patch.object(turn, 'gh', lambda *a: answer):
            self.assertEqual(turn.commented(at(4)), {'o/r#5'})

    def test_drafts(self) -> None:
        folder = self.home / 'handoff'
        text = '---\nstatus: {}\ngithub: O/r#{}\n---\n- PR: O/r#{}（作者 x、head `{}`）\n返信先: https://x/3#issuecomment-1\n'
        for name, *values in (('a-review.md', 'open', 1, 1, NEW), ('done/b-review.md', 'done', 2, 2, OLD[:7]),
                              ('c-reply.md', 'open', 3, 9, OLD)):
            (folder / name).write_text(text.format(*values))
            os.utime(folder / name, (50, 50))
        self.assertEqual(
            turn.drafts(), {
                'o/r#1': {
                    'review': True,
                    'open': True,
                    'heads': [NEW],
                    'written': 50,
                    'answers': set()
                },
                'o/r#2': {
                    'review': True,
                    'open': False,
                    'heads': [OLD[:7]],
                    'written': 50,
                    'answers': set()
                },
                'o/r#3': {
                    'review': False,
                    'open': False,
                    'heads': [],
                    'written': 50,
                    'answers': {'https://x/3#issuecomment-1'}
                }
            })

    def test_check_reads_what_the_searches_and_open_drafts_name(self) -> None:
        (self.home / 'handoff' / 'a-review.md').write_text(f'---\nstatus: open\n---\n- PR: o/r#3（head `{OLD}`）\n')
        answers = {'user': '{"login": "me"}', 'user/teams?per_page=100': '[]'}

        def fetch(ref: str) -> dict:
            if ref == 'o/r#2':
                raise RuntimeError('no')
            if ref == 'o/r#4':
                comments = [said('me', 5, url='https://x/4#issuecomment-55'), said('other', 6)]
                return {k: v for k, v in issue('author', *comments).items() if k != 'reviews'}
            return pull(requests=[asked(0)], reviews=[])

        self.session('o/a#1', (at(5), 'issuecomment-55'))
        out = io.StringIO()
        with mock.patch.object(turn, 'gh', answers.get), mock.patch.object(turn, 'fetch', fetch), \
                mock.patch.object(turn, 'search', lambda q: {'o/r#1'} if 'requested' in q else {'o/r#2'}), \
                mock.patch.object(turn, 'commented', lambda since: {'o/r#4'}), \
                mock.patch.object(turn.time, 'time', lambda: NOW), \
                contextlib.redirect_stdout(out):
            self.assertEqual(turn.check(), 0)
        self.assertEqual([line.split()[:2] for line in out.getvalue().splitlines()],
                         [['TURN', 'review'], ['ERROR', 'o/r#2'], ['TURN', 'follow'], ['TURN', 'replies'],
                          ['session-of', 'o/a#1'], ['to', 'https://x/4#issuecomment-55:'], ['u6', 'other:']])


if __name__ == '__main__':
    unittest.main()
