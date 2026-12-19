import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "pending_review", Path(__file__).resolve().parents[1] / ".claude" / "skills" / "duty" / "pending_review.py"
)
pr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pr)

HEAD = "e2cb49e42f3abd64b15e40f53a6db0bd49333873"


def review(**extra):
    r = {"commit_id": HEAD, "body": "summary", "comments": [{"path": "a.py", "line": 3, "side": "RIGHT", "body": "x"}]}
    r.update(extra)
    return r


class FakeGitHub:
    def __init__(self, reviews=(), head=HEAD, state="open"):
        self.reviews = list(reviews)
        self.head, self.state = head, state
        self.calls = []

    def __call__(self, *args, payload=None):
        self.calls.append((args, payload))
        path = args[0]
        if path == "user":
            return {"login": "me"}
        if path.endswith("/reviews?per_page=100"):
            return self.reviews
        if "--method" in args and "DELETE" in args:
            rid = int(path.rsplit("/", 1)[1])
            self.reviews = [r for r in self.reviews if r["id"] != rid]
            return None
        if "--method" in args and "POST" in args:
            made = {"id": 99, "state": "PENDING", "html_url": "u"}
            self.reviews.append({"id": 99, "state": "PENDING", "user": {"login": "me"}})
            return made
        return {"state": self.state, "head": {"sha": self.head}}


class PendingReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "pending.json")
        self.real_gh = pr.gh

    def tearDown(self):
        pr.gh = self.real_gh
        self.tmp.cleanup()

    def use(self, fake):
        pr.gh = fake
        return fake

    def test_event_is_refused(self):
        with self.assertRaises(pr.Refused):
            pr.validate(review(event="APPROVE"))

    def test_short_sha_and_bad_comment_are_refused(self):
        with self.assertRaises(pr.Refused):
            pr.validate(review(commit_id=HEAD[:7]))
        with self.assertRaises(pr.Refused):
            pr.validate(review(comments=[{"path": "a.py", "body": "no line"}]))

    def test_create_posts_without_event_and_records_id(self):
        fake = self.use(FakeGitHub())
        out = pr.create("o/r", "5", review(), state_path=self.state)
        self.assertEqual(out["id"], 99)
        payload = [p for a, p in fake.calls if p is not None][0]
        self.assertNotIn("event", payload)
        self.assertEqual(pr.load_state(self.state), {"o/r#5": 99})

    def test_create_refuses_when_head_moved(self):
        self.use(FakeGitHub(head="f" * 40))
        with self.assertRaises(pr.Refused):
            pr.create("o/r", "5", review(), state_path=self.state)

    def test_users_own_pending_review_is_never_replaced(self):
        fake = self.use(FakeGitHub(reviews=[{"id": 7, "state": "PENDING", "user": {"login": "me"}}]))
        with self.assertRaises(pr.Refused):
            pr.create("o/r", "5", review(), replace=True, state_path=self.state)
        self.assertFalse(any("DELETE" in a for a, _ in fake.calls))

    def test_replace_deletes_only_the_recorded_review(self):
        pr.save_state({"o/r#5": 7}, self.state)
        fake = self.use(FakeGitHub(reviews=[{"id": 7, "state": "PENDING", "user": {"login": "me"}}]))
        pr.create("o/r", "5", review(), replace=True, state_path=self.state)
        deleted = [a[0] for a, _ in fake.calls if "DELETE" in a]
        self.assertEqual(deleted, ["repos/o/r/pulls/5/reviews/7"])
        self.assertEqual(pr.load_state(self.state), {"o/r#5": 99})

    def test_delete_refuses_a_review_duty_did_not_make(self):
        self.use(FakeGitHub(reviews=[{"id": 7, "state": "PENDING", "user": {"login": "me"}}]))
        with self.assertRaises(pr.Refused):
            pr.delete("o/r", "5", state_path=self.state)

    def test_main_rejects_bad_repo(self):
        self.assertEqual(pr.main(["create", "o/r;rm", "5", "x.json"]), 2)


if __name__ == "__main__":
    unittest.main()
