import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import NoReturn
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.claude', 'skills',
                      'codex-consult', 'run.py')
spec = importlib.util.spec_from_file_location('codex_consult_run', SCRIPT)
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

NOW = 1_800_000_000


def rollout_line(primary: float,
                 secondary: float,
                 primary_reset: float = NOW + 600,
                 secondary_reset: float = NOW + 86400) -> str:
    return json.dumps({
        'timestamp': '2027-01-15T08:00:00Z',
        'type': 'event_msg',
        'payload': {
            'type': 'token_count',
            'rate_limits': {
                'limit_id': 'codex',
                'primary': {
                    'used_percent': primary,
                    'window_minutes': 300,
                    'resets_at': primary_reset
                },
                'secondary': {
                    'used_percent': secondary,
                    'window_minutes': 10080,
                    'resets_at': secondary_reset
                }
            }
        }
    })


def usage(primary: float | None, secondary: float | None) -> dict:
    return {'primary': primary, 'secondary': secondary}


class AdjustTierTest(unittest.TestCase):

    def test_no_usage_keeps_tier(self) -> None:
        for tier in run.TIERS:
            self.assertEqual(run.adjust_tier(tier, None), (tier, None))
            self.assertEqual(run.adjust_tier(tier, usage(None, None)), (tier, None))

    def test_low_usage(self) -> None:
        self.assertEqual(run.adjust_tier('deep', usage(69, 79)), ('deep', None))

    def test_skip(self) -> None:
        for u in (usage(90, 0), usage(0, 90), usage(95, None)):
            for tier in run.TIERS:
                final, reason = run.adjust_tier(tier, u)
                self.assertIsNone(final)
                self.assertIn('>= 90%', reason)

    def test_deep_downgrade(self) -> None:
        self.assertEqual(run.adjust_tier('deep', usage(70, 0)), ('standard', 'Codex 5h usage 70% >= 70%'))
        self.assertEqual(run.adjust_tier('deep', usage(None, 80.0)), ('standard', 'Codex weekly usage 80% >= 80%'))

    def test_other_tiers_not_downgraded(self) -> None:
        for tier in ('check', 'standard'):
            self.assertEqual(run.adjust_tier(tier, usage(85, 85)), (tier, None))


class UsageTest(unittest.TestCase):

    def test_last_line_wins(self) -> None:
        lines = [rollout_line(50.0, 60.0), '{"type": "x"}', 'rate_limits broken', rollout_line(3.0, 14.0)]
        self.assertEqual(run.parse_usage_lines(lines, NOW), usage(3.0, 14.0))

    def test_expired_window_is_zero(self) -> None:
        lines = [rollout_line(95.0, 14.0, primary_reset=NOW)]
        self.assertEqual(run.parse_usage_lines(lines, NOW), usage(0, 14.0))

    def test_nothing(self) -> None:
        self.assertIsNone(run.parse_usage_lines(['{"type": "session_meta"}'], NOW))

    def test_newest_file_first(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            day = Path(root, '2027', '01', '15')
            day.mkdir(parents=True)
            for i, (name, line) in enumerate(
                (('old', rollout_line(80.0,
                                      85.0)), ('new', rollout_line(3.0,
                                                                   14.0)), ('newest', '{"type": "session_meta"}'))):
                path = day / f'rollout-{name}.jsonl'
                path.write_text(line + '\n')
                os.utime(path, (NOW + i, NOW + i))
            self.assertEqual(run.read_usage(root, NOW), usage(3.0, 14.0))

    def test_missing_dir(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(run.read_usage(os.path.join(root, 'none'), NOW))


class SelectTest(unittest.TestCase):

    def select(self,
               tier: str | None,
               model: str | None = None,
               effort: str | None = None,
               fallback: tuple[str, str] | None = None,
               u: dict | None = None) -> dict:
        return run.select(tier, model, effort, fallback, usage_reader=lambda: u)

    def assert_usage_error(self, *args, **kwargs) -> None:
        with self.assertRaises(SystemExit) as cm:
            with open(os.devnull, 'w') as devnull:
                stdout, sys.stdout = sys.stdout, devnull
                try:
                    self.select(*args, **kwargs)
                finally:
                    sys.stdout = stdout
        self.assertEqual(cm.exception.code, 2)

    def test_tiers(self) -> None:
        expected = {
            'check': ('gpt-6.2-sol', 'low'),
            'standard': ('gpt-6.2-sol', 'medium'),
            'deep': ('gpt-6.3-astra', 'high')
        }
        for tier, (model, effort) in expected.items():
            s = self.select(tier)
            self.assertEqual((s['model'], s['effort'], s['tier'], s['skipped']), (model, effort, tier, False))
            run.check_model(model, effort)

    def test_tier_downgrade_is_recorded(self) -> None:
        u = usage(75.0, 10.0)
        s = self.select('deep', u=u)
        self.assertEqual((s['model'], s['effort']), ('gpt-6.2-sol', 'medium'))
        self.assertEqual((s['tier_requested'], s['tier'], s['codex_usage']), ('deep', 'standard', u))
        self.assertIn('70%', s['adjust_reason'])

    def test_tier_skip(self) -> None:
        s = self.select('check', u=usage(10.0, 92.0))
        self.assertTrue(s['skipped'])
        self.assertNotIn('model', s)
        result = run.skipped_result(s)
        self.assertEqual(result['status'], 'skipped')
        self.assertEqual(run.exit_code(result), run.EXIT_SKIPPED)
        self.assertNotIn(run.EXIT_SKIPPED, (0, 1, 2))

    def test_direct_model_is_not_adjusted(self) -> None:

        def reader() -> NoReturn:
            raise AssertionError('usage must not be read')

        s = run.select(None, 'gpt-6.3-astra', 'medium', usage_reader=reader)
        self.assertEqual((s['model'], s['effort'], s['tier'], s['adjust_reason']),
                         ('gpt-6.3-astra', 'medium', None, None))

    def test_resume_fallback(self) -> None:
        s = self.select(None, effort='high', fallback=('gpt-6.2-sol', 'low'))
        self.assertEqual((s['model'], s['effort']), ('gpt-6.2-sol', 'high'))

    def test_resume_keeps_the_tier_unless_overridden(self) -> None:
        meta = {'tier_requested': 'deep'}
        self.assertEqual(run.resume_tier(None, None, None, meta), 'deep')
        self.assertEqual(run.resume_tier('check', None, None, meta), 'check')
        self.assertIsNone(run.resume_tier(None, 'gpt-6.2-sol', 'low', meta))
        self.assertIsNone(run.resume_tier(None, None, None, {}))

    def test_rejections(self) -> None:
        self.assert_usage_error('ultra')
        self.assert_usage_error('deep', model='gpt-6.2-sol')
        self.assert_usage_error(None)
        self.assert_usage_error(None, model='gpt-6.2-sol')
        self.assert_usage_error(None, model='gpt-6.1-sol', effort='low')
        self.assert_usage_error(None, model='gpt-6-astra', effort='high')
        self.assert_usage_error(None, model='gpt-6.3-astra', effort='xhigh')
        self.assert_usage_error(None, model='gpt-6.2-sol', effort='max')


class CliTest(unittest.TestCase):

    def test_bad_tier_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            prompt = Path(d, 'p.md')
            prompt.write_text('x')
            r = subprocess.run([
                sys.executable, '-I', SCRIPT, 'new', '--root', d, '--topic', 't', '--tier', 'ultra', '--cwd', d,
                '--prompt-file',
                str(prompt)
            ],
                               capture_output=True,
                               text=True,
                               timeout=30)
            self.assertEqual(r.returncode, 2)
            self.assertEqual(json.loads(r.stdout)['status'], 'usage_error')
            self.assertEqual(os.listdir(d), ['p.md'])


if __name__ == '__main__':
    unittest.main()
