"""Tests for lib/model_routing.py."""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'lib'))
import model_routing  # noqa: E402


class Effort(unittest.TestCase):

    def read(self, text: str, stage: str = 'work') -> str | None:
        with tempfile.TemporaryDirectory() as tmp:
            rules = pathlib.Path(tmp) / 'rules.md'
            rules.write_text(text, encoding='utf-8')
            return model_routing.effort(stage, rules)

    def test_the_rules_file_has_every_stage(self) -> None:
        for stage in ('light', 'work', 'retry'):
            self.assertIn(model_routing.effort(stage), model_routing.LEVELS, stage)

    def test_reads_the_row_of_the_stage(self) -> None:
        text = '| `light` | `low` | a |\n| `work` | `max` | b |\n'
        self.assertEqual(self.read(text), 'max')
        self.assertEqual(self.read(text, 'light'), 'low')

    def test_none_when_missing_or_unknown(self) -> None:
        self.assertIsNone(self.read('no table'))
        self.assertIsNone(self.read('| `work` | `extreme` | b |\n'))
        self.assertIsNone(model_routing.effort('work', pathlib.Path('/nonexistent/rules.md')))


if __name__ == '__main__':
    unittest.main()
