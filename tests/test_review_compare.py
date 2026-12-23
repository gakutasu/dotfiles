import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / '.claude/skills/codex-consult/compare.py'


def review(model: str, **kw: object) -> dict:
    return {
        'model': model,
        'effort': None,
        'findings': 8,
        'must': 1,
        'rejected': 0,
        'decisive': False,
        'seconds': 120,
        'ktokens': None,
        **kw
    }


RECORD = {
    'date': '2026-12-23',
    'target': 'repo abc1234',
    'kind': 'python',
    'author': 'claude-opus-5-6',
    'judge': 'claude-opus-5-6',
    'overlap': 3,
    'rejected_unattributed': 1,
    'note': 'n',
    'reviews': [review('claude-opus-5-6', decisive=True),
                review('gpt-6.3-astra', findings=10, rejected=2, must=None)]
}


class CompareTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, 'REVIEW_COMPARE_DIR': str(self.dir / 'store')}
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def add(self, rec: dict) -> subprocess.CompletedProcess:
        path = self.dir / 'in.json'
        path.write_text(json.dumps(rec), encoding='utf-8')
        return self.run_cli('add', str(path))

    def test_totals_per_model(self) -> None:
        self.assertEqual(self.add(RECORD).returncode, 0)
        out = self.run_cli('summary').stdout
        self.assertIn('| claude-opus-5-6 | 1 | 8 | 100% | 5.0 (1) | 1.0 (1) | 1 | 2.0 (1) |', out)
        self.assertIn('| gpt-6.3-astra | 1 | 10 | 80% | 7.0 (1) | - | 0 | 2.0 (1) |', out)
        self.assertIn('1 more rejected', out)

    def test_same_target_is_not_overwritten(self) -> None:
        self.add(RECORD)
        self.assertEqual(self.add(RECORD).returncode, 1)

    def test_bad_records_are_refused(self) -> None:
        for change in ({'overlap': 9}, {'date': '12/23'}, {'reviews': RECORD['reviews'][:1]}, {'judge': ''}):
            self.assertEqual(self.add({**RECORD, **change}).returncode, 1, change)
        for key, value in (('model', 'opus'), ('rejected', None), ('findings', '8')):
            rec = copy.deepcopy(RECORD)
            rec['reviews'][0][key] = value
            self.assertEqual(self.add(rec).returncode, 1, key)
        self.assertFalse((self.dir / 'store').exists())


if __name__ == '__main__':
    unittest.main()
