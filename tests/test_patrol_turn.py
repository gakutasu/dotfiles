import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    'patrol_turn',
    Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'patrol' / 'turn.py')
turn = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(turn)

OLD, NEW = 'a' * 40, 'b' * 40
SINCE = '2026-12-20T00:00:00Z'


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


def pull(**changes: object) -> dict:
    """Return a pull request of "author", reviewed by me at 4, with changes over it."""
    pr = {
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


class Turn(unittest.TestCase):

    def lines(self, pr: dict, draft: dict | None = None, known: dict | None = None) -> list[str]:
        return list(turn.turn('o/r#1', pr, 'me', {'o/team'}, draft, known or {}, SINCE))

    def test_new_commits_after_my_review_are_not_my_turn(self) -> None:
        for is_open in (False, True):
            lines = self.lines(pull(), {'open': is_open, 'heads': [OLD]})
            self.assertEqual(lines, ['WAIT o/r#1 review submitted, not requested again'])

    def test_requested_again_is_a_follow_up_once(self) -> None:
        pr = pull(requests=[asked(0)], asked=[asked(1), asked(6)], threads=[[said('me', 4), said('author', 5)]])
        key = f'{at(6)}@{NEW}'
        # Also without a new commit, when the author has only answered.
        for heads in ([OLD], [NEW]):
            self.assertEqual(self.lines(pr, {'open': False, 'heads': heads}), [f'TURN follow o/r#1 rerequest {key}'])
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
        self.assertEqual(self.lines(pr, {'open': True, 'heads': [NEW[:7]]}), ['WAIT o/r#1 draft waits for me'])
        # A draft that I have yet to submit goes along with the commits.
        draft = {'open': True, 'heads': [OLD]}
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
        ]
        comments = [said('author', 6, 'done'), said('other', 7, 'cc @me-too'), said('other', 8, 'hey @me')]
        pr = pull(threads=threads, comments=comments)
        lines = self.lines(pr)
        self.assertEqual(lines, [
            f'TURN replies o/r#1 3 replies:{at(8)}', '  u5 author: "which one?"', '  u6 author: "done"',
            '  u8 other: "hey @me"'
        ])
        self.assertEqual(len(self.lines(pr, None, {'replies': at(6)})), 2)
        self.assertTrue(self.lines(pr, None, {'replies': at(8)})[0].startswith('WAIT'))
        # The work on a request covers the answers before it.
        self.assertEqual(len(self.lines(pr, None, {'request': at(7), 'head': NEW})), 2)


class State(unittest.TestCase):

    def test_done_is_remembered_and_a_wrong_key_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(turn, 'STATE', Path(tmp) / 'd' / 'turn.json'):
            self.assertEqual(turn.done('O/r#1', f'{at(6)}@{NEW}'), 0)
            self.assertEqual(turn.done('o/r#1', f'replies:{at(7)}'), 0)
            entry = turn.load()['o/r#1']
            self.assertEqual((entry['request'], entry['head'], entry['replies']), (at(6), NEW, at(7)))
            with contextlib.redirect_stderr(io.StringIO()):
                for ref, key in (('o/r', f'{at(6)}@{NEW}'), ('o/r#1', 'x'), ('o/r#1', 'replies:x'), ('o/r#1',
                                                                                                     f'@{NEW[:7]}')):
                    self.assertEqual(turn.done(ref, key), 2)

    def test_drafts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(turn, 'HANDOFF', Path(tmp)):
            (Path(tmp) / 'done').mkdir()
            text = '---\nstatus: {}\n---\n- PR: O/r#{}（作者 x、head `{}`）\n'
            (Path(tmp) / 'a-review.md').write_text(text.format('open', 1, NEW))
            (Path(tmp) / 'done' / 'b-review.md').write_text(text.format('done', 2, OLD[:7]))
            self.assertEqual(turn.drafts(0), {
                'o/r#1': {
                    'open': True,
                    'heads': [NEW]
                },
                'o/r#2': {
                    'open': False,
                    'heads': [OLD[:7]]
                }
            })


if __name__ == '__main__':
    unittest.main()
