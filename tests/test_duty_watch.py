import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "duty_watch", Path(__file__).resolve().parents[1] / ".claude" / "skills" / "duty" / "watch.py"
)
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)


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

    def test_title_is_flattened_and_missing_fields_tolerated(self):
        item = {"id": 2, "updated_at": "x", "subject": {"title": "a\nb", "url": None}}
        lines, _ = watch.new_notifications([item], {})
        self.assertEqual(lines, ["EVENT notification ? ? a b"])


class HeadTest(unittest.TestCase):
    def test_changed_head_is_reported(self):
        lines = watch.head_events({"sbgisen/pochi#91": "e2cb49e42f"}, {"sbgisen/pochi#91": "abcdef1234"})
        self.assertEqual(lines, ["EVENT head sbgisen/pochi#91 e2cb49e..abcdef1"])

    def test_same_or_unknown_head_is_quiet(self):
        heads = {"a/b#1": "111", "a/b#2": "222"}
        self.assertEqual(watch.head_events(heads, {"a/b#1": "111", "a/b#2": None}), [])


if __name__ == "__main__":
    unittest.main()
