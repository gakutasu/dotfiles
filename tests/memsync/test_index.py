import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))

from memsync import index  # noqa: E402

INDEX = """note line

## ~/a
- [One](one.md) — first
- [Two](two.md) — second

## ~/b
- [Three](three.md) — third
"""


class TidyIndexTest(unittest.TestCase):
    def test_clean_index_is_unchanged(self):
        self.assertEqual(index.tidy_index(INDEX, {"one.md", "two.md", "three.md"}), INDEX)

    def test_missing_file_is_dropped_and_empty_section_removed(self):
        out = index.tidy_index(INDEX, {"one.md", "two.md"})
        self.assertNotIn("three.md", out)
        self.assertNotIn("## ~/b", out)
        self.assertIn("note line", out)

    def test_duplicate_prefers_the_line_that_differs_from_base(self):
        merged = INDEX.replace(
            "- [One](one.md) — first\n",
            "- [One](one.md) — first\n- [One](one.md) — short\n",
        )
        out = index.tidy_index(merged, {"one.md", "two.md", "three.md"}, base=INDEX)
        self.assertIn("- [One](one.md) — short", out)
        self.assertNotIn("— first", out)

    def test_duplicate_without_base_keeps_the_last(self):
        merged = INDEX + "- [Three again](three.md) — newer\n"
        out = index.tidy_index(merged, {"one.md", "two.md", "three.md"})
        self.assertEqual(out.count("(three.md)"), 1)
        self.assertIn("newer", out)

    def test_same_heading_sections_are_joined(self):
        merged = INDEX + "\n## ~/a\n- [Four](four.md) — fourth\n"
        out = index.tidy_index(merged, {"one.md", "two.md", "three.md", "four.md"})
        self.assertEqual(out.count("## ~/a"), 1)
        self.assertLess(out.index("(four.md)"), out.index("## ~/b"))

    def test_links_to_other_places_are_kept(self):
        text = INDEX + "- [Doc](https://example.com/x.md) — url\n"
        self.assertIn("example.com", index.tidy_index(text, {"one.md", "two.md", "three.md"}))


class IndexSizeTest(unittest.TestCase):
    def test_size_counts_bytes(self):
        self.assertEqual(index.index_size("あ\nb\n"), (6, 2))


if __name__ == "__main__":
    unittest.main()
