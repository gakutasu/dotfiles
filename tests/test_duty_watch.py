import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "duty_watch", Path(__file__).resolve().parents[1] / ".claude" / "skills" / "duty" / "watch.py"
)
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)

FULL_A = "e2cb49e42f3abd64b15e40f53a6db0bd49333873"
FULL_B = "abcdef1234567890abcdef1234567890abcdef12"


def note(tid, updated, reason="review_requested", number="91", title="Fuse odom"):
    return {"id": tid, "updated_at": updated, "reason": reason,
            "repository": {"full_name": "sbgisen/pochi"},
            "subject": {"title": title, "url": f"https://api.github.com/repos/sbgisen/pochi/pulls/{number}"}}


class NotificationTest(unittest.TestCase):
    def test_new_thread_is_reported_once(self):
        lines, seen = watch.new_notifications([note("1", "2026-12-20T00:00:00Z")], {})
        self.assertEqual(lines, ["EVENT notification review_requested sbgisen/pochi#91 Fuse odom "
                                 "https://api.github.com/repos/sbgisen/pochi/pulls/91"])
        again, _ = watch.new_notifications([note("1", "2026-12-20T00:00:00Z")], seen)
        self.assertEqual(again, [])

    def test_same_thread_with_newer_update_is_reported_again(self):
        _, seen = watch.new_notifications([note("1", "2026-12-20T00:00:00Z")], {})
        lines, _ = watch.new_notifications([note("1", "2026-12-20T01:00:00Z", reason="mention")], seen)
        self.assertEqual(len(lines), 1)
        self.assertIn("mention", lines[0])

    def test_quiet_reasons_are_recorded_but_not_reported(self):
        lines, seen = watch.new_notifications([note("3", "t", reason="ci_activity")], {})
        self.assertEqual(lines, [])
        self.assertEqual(seen, {"3": "t"})

    def test_title_is_flattened_and_missing_fields_tolerated(self):
        item = {"id": 2, "updated_at": "x", "subject": {"title": "a\nb", "url": None}}
        lines, _ = watch.new_notifications([item], {})
        self.assertEqual(lines, ["EVENT notification ? ? a b"])


class HeadTest(unittest.TestCase):
    def test_first_sight_is_silent_then_change_is_reported_once(self):
        lines, known = watch.head_events({}, {"sbgisen/pochi#91": FULL_A})
        self.assertEqual(lines, [])
        lines, known = watch.head_events(known, {"sbgisen/pochi#91": FULL_B})
        self.assertEqual(lines, ["EVENT head sbgisen/pochi#91 e2cb49e..abcdef1"])
        lines, _ = watch.head_events(known, {"sbgisen/pochi#91": FULL_B})
        self.assertEqual(lines, [])

    def test_unreadable_head_keeps_the_known_one(self):
        lines, known = watch.head_events({"a/b#1": FULL_A}, {"a/b#1": None})
        self.assertEqual((lines, known), ([], {"a/b#1": FULL_A}))


class DraftRefsTest(unittest.TestCase):
    def test_open_and_recent_done_drafts(self):
        with tempfile.TemporaryDirectory() as d:
            h = Path(d)
            (h / "done").mkdir()
            (h / "pochi-pr91-review.md").write_text("## 要約\n\n- PR: sbgisen/pochi#91（作者 x）\n")
            (h / "done" / "a-pr4-review.md").write_text("- PR: sbgisen-confidential/albion_x_area#4\n")
            old = h / "done" / "b-pr2-review.md"
            old.write_text("- PR: sbgisen/orion#2\n")
            os.utime(old, (time.time() - 60 * 86400,) * 2)
            (h / "dotfiles-duty.md").write_text("- PR: sbgisen/other#9\n")
            (h / "c-pr5-review.md").write_text("no pr line\n")
            refs = watch.draft_refs(h, time.time())
        self.assertEqual(refs, {"sbgisen/pochi#91", "sbgisen-confidential/albion_x_area#4"})


class ResponseTest(unittest.TestCase):
    def test_parse_gh_api_include_output(self):
        text = 'HTTP/2.0 200 OK\nX-Poll-Interval: 60\r\nContent-Type: application/json\r\n\r\n[{"id": "1"}]'
        headers, body = watch.parse_response(text)
        self.assertEqual((headers["x-poll-interval"], body), ("60", [{"id": "1"}]))


if __name__ == "__main__":
    unittest.main()
