from collections.abc import Iterable
import fcntl
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location(
    'pending_review',
    Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'patrol' / 'pending_review.py')
pr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pr)

HEAD = 'e2cb49e42f3abd64b15e40f53a6db0bd49333873'  # pragma: allowlist secret


def review(**extra) -> dict:
    r = {'commit_id': HEAD, 'body': 'summary', 'comments': [{'path': 'a.py', 'line': 3, 'side': 'RIGHT', 'body': 'x'}]}
    r.update(extra)
    return r


def pending(rid: int, body: str = 'summary') -> dict:
    return {'id': rid, 'state': 'PENDING', 'user': {'login': 'me'}, 'body': body}


def record(rid: int, comments: list[dict], body: str = 'summary') -> dict:
    return {'id': rid, 'body': pr.digest(body), 'snapshot': pr.snapshot(comments)}


class FakeGitHub:

    def __init__(self,
                 reviews: Iterable[dict] = (),
                 head: str = HEAD,
                 state: str = 'open',
                 comments: dict[int, list[dict]] | None = None,
                 fail_post: bool = False,
                 error: str | None = None) -> None:
        self.reviews = list(reviews)
        self.head, self.state = head, state
        self.comments = comments or {}
        self.fail_post, self.error = fail_post, error
        self.calls = []
        self.on_post = None

    def lists(self, path: str) -> list[dict]:
        self.calls.append((('--paginate', path), None))
        if path.endswith('/comments?per_page=100'):
            return self.comments.get(int(path.split('/')[-2]), [])
        return self.reviews

    def __call__(self, *args, payload: dict | None = None) -> dict | None:
        self.calls.append((args, payload))
        path = args[0]
        if path == 'user':
            return {'login': 'me'}
        if '--method' in args and 'DELETE' in args:
            rid = int(path.rsplit('/', 1)[1])
            self.reviews = [r for r in self.reviews if r['id'] != rid]
            return None
        if '--method' in args and 'POST' in args:
            if self.fail_post:
                raise subprocess.CalledProcessError(1, 'gh', stderr='gh: Unprocessable (HTTP 422)')
            if self.on_post:
                self.on_post()
            self.reviews.append(pending(99, payload.get('body')))
            self.comments[99] = [{'id': 1, 'body': 'x'}]
            return {'id': 99, 'state': 'PENDING', 'html_url': 'u', 'body': payload.get('body')}
        if '/reviews/' in path:
            if self.error:
                raise subprocess.CalledProcessError(1, 'gh', stderr=self.error)
            rid = int(path.rsplit('/', 1)[1])
            found = [r for r in self.reviews if r['id'] == rid]
            return found[0] if found else {'state': 'COMMENTED', 'submitted_at': 't', 'body': 'b'}
        return {'state': self.state, 'head': {'sha': self.head}}


class PendingReviewTest(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, 'pending.json')
        self.real = (pr.gh, pr.gh_list)

    def tearDown(self) -> None:
        pr.gh, pr.gh_list = self.real
        self.tmp.cleanup()

    def use(self, fake: FakeGitHub) -> FakeGitHub:
        pr.gh, pr.gh_list = fake, fake.lists
        return fake

    def deletes(self, fake: FakeGitHub) -> list[str]:
        return [a[0] for a, _ in fake.calls if 'DELETE' in a]

    def test_event_is_refused(self) -> None:
        with self.assertRaises(pr.RefusedError):
            pr.validate(review(event='APPROVE'))

    def test_short_sha_and_bad_comment_are_refused(self) -> None:
        with self.assertRaises(pr.RefusedError):
            pr.validate(review(commit_id=HEAD[:7]))
        with self.assertRaises(pr.RefusedError):
            pr.validate(review(comments=[{'path': 'a.py', 'body': 'no line'}]))

    def test_create_posts_without_event_and_records_snapshot(self) -> None:
        fake = self.use(FakeGitHub())
        out = pr.create('o/r', '5', review(), state_path=self.state)
        self.assertEqual(out['id'], 99)
        payload = [p for a, p in fake.calls if p is not None][0]
        self.assertNotIn('event', payload)
        self.assertEqual(pr.load_state(self.state)['o/r#5'], record(99, [{'id': 1, 'body': 'x'}]))

    def test_create_refuses_when_head_moved(self) -> None:
        self.use(FakeGitHub(head='f' * 40))
        with self.assertRaises(pr.RefusedError):
            pr.create('o/r', '5', review(), state_path=self.state)

    def test_users_own_pending_review_is_never_replaced(self) -> None:
        fake = self.use(FakeGitHub(reviews=[pending(7)]))
        with self.assertRaises(pr.RefusedError):
            pr.create('o/r', '5', review(), replace=True, state_path=self.state)
        self.assertEqual(self.deletes(fake), [])

    def test_patrol_review_edited_by_the_user_is_not_replaced(self) -> None:
        pr.save_state({'o/r#5': record(7, [{'id': 1, 'body': 'x'}])}, self.state)
        fake = self.use(FakeGitHub(reviews=[pending(7)], comments={7: [{'id': 1, 'body': 'edited'}]}))
        self.assert_refused_to_touch(fake)

    def test_patrol_review_whose_summary_the_user_edited_is_not_replaced(self) -> None:
        pr.save_state({'o/r#5': record(7, [{'id': 1, 'body': 'x'}])}, self.state)
        fake = self.use(FakeGitHub(reviews=[pending(7, 'summary, edited')], comments={7: [{'id': 1, 'body': 'x'}]}))
        self.assert_refused_to_touch(fake)
        self.assertTrue(pr.show('o/r', '5', state_path=self.state)['edited'])

    def test_old_record_without_body_is_not_untouched(self) -> None:
        pr.save_state({'o/r#5': {'id': 7, 'snapshot': pr.snapshot([{'id': 1, 'body': 'x'}])}}, self.state)
        fake = self.use(FakeGitHub(reviews=[pending(7)], comments={7: [{'id': 1, 'body': 'x'}]}))
        self.assert_refused_to_touch(fake)
        self.assertTrue(pr.show('o/r', '5', state_path=self.state)['edited'])

    def assert_refused_to_touch(self, fake: FakeGitHub) -> None:
        with self.assertRaises(pr.RefusedError):
            pr.create('o/r', '5', review(), replace=True, state_path=self.state)
        with self.assertRaises(pr.RefusedError):
            pr.delete('o/r', '5', state_path=self.state)
        self.assertEqual(self.deletes(fake), [])

    def test_replace_deletes_only_the_untouched_recorded_review(self) -> None:
        pr.save_state({'o/r#5': record(7, [{'id': 1, 'body': 'x'}])}, self.state)
        fake = self.use(FakeGitHub(reviews=[pending(7)], comments={7: [{'id': 1, 'body': 'x'}]}))
        pr.create('o/r', '5', review(), replace=True, state_path=self.state)
        self.assertEqual(self.deletes(fake), ['repos/o/r/pulls/5/reviews/7'])
        self.assertEqual(pr.load_state(self.state)['o/r#5']['id'], 99)

    def test_delete_removes_the_untouched_recorded_review(self) -> None:
        pr.save_state({'o/r#5': record(7, [{'id': 1, 'body': 'x'}]), 'o/r#6': record(8, [])}, self.state)
        fake = self.use(FakeGitHub(reviews=[pending(7)], comments={7: [{'id': 1, 'body': 'x'}]}))
        self.assertEqual(pr.delete('o/r', '5', state_path=self.state), {'deleted': 7})
        self.assertEqual(self.deletes(fake), ['repos/o/r/pulls/5/reviews/7'])
        self.assertEqual(list(pr.load_state(self.state)), ['o/r#6'])

    def test_state_is_locked_from_read_to_write_back(self) -> None:
        fake = self.use(FakeGitHub())
        held = []

        def try_lock() -> None:
            with open(self.state + '.lock') as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held.append(False)
                except BlockingIOError:
                    held.append(True)

        fake.on_post = try_lock
        pr.create('o/r', '5', review(), state_path=self.state)
        self.assertEqual(held, [True])

    def test_two_updates_in_a_row_keep_both_records(self) -> None:
        self.use(FakeGitHub())
        pr.create('o/r', '5', review(), state_path=self.state)
        self.use(FakeGitHub())
        pr.create('o/r', '6', review(), state_path=self.state)
        self.assertEqual(sorted(pr.load_state(self.state)), ['o/r#5', 'o/r#6'])
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ['pending.json', 'pending.json.lock'])

    def test_failed_post_after_delete_drops_the_record(self) -> None:
        pr.save_state({'o/r#5': record(7, [])}, self.state)
        self.use(FakeGitHub(reviews=[pending(7)], fail_post=True))
        with self.assertRaises(subprocess.CalledProcessError):
            pr.create('o/r', '5', review(), replace=True, state_path=self.state)
        self.assertEqual(pr.show('o/r', '5', state_path=self.state), {'state': 'NO_RECORD'})

    def test_show_reports_gone_only_on_404(self) -> None:
        pr.save_state({'o/r#5': {'id': 7, 'snapshot': []}}, self.state)
        self.use(FakeGitHub(error='gh: Not Found (HTTP 404)'))
        self.assertEqual(pr.show('o/r', '5', state_path=self.state)['state'], 'GONE')
        self.use(FakeGitHub(error='gh: Bad credentials (HTTP 401)'))
        with self.assertRaises(subprocess.CalledProcessError):
            pr.show('o/r', '5', state_path=self.state)

    def test_show_returns_submitted_comments(self) -> None:
        pr.save_state({'o/r#5': record(7, [{'id': 1, 'body': 'x'}], body='b')}, self.state)
        self.use(FakeGitHub(comments={7: [{'id': 1, 'body': 'x', 'path': 'a.py', 'line': None, 'original_line': 3}]}))
        out = pr.show('o/r', '5', state_path=self.state)
        self.assertEqual(out['state'], 'COMMENTED')
        self.assertFalse(out['edited'])
        self.assertEqual(out['comments'][0]['original_line'], 3)

    def test_paginated_output_is_joined(self) -> None:
        real = pr.subprocess.run
        pr.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='[{"id":1}]\n[{"id":2}]')
        try:
            self.assertEqual(self.real[1]('x'), [{'id': 1}, {'id': 2}])
        finally:
            pr.subprocess.run = real

    def test_main_rejects_bad_arguments(self) -> None:
        self.assertEqual(pr.main(['create', 'o/r;rm', '5', 'x.json']), 2)
        self.assertEqual(pr.main(['show', 'o/r', '５']), 2)
        self.assertEqual(pr.main(['create', 'o/r', '5', '/nonexistent.json']), 3)


if __name__ == '__main__':
    unittest.main()
