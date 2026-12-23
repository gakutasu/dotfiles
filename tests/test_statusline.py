import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.claude', 'hooks', 'statusline.py')
spec = importlib.util.spec_from_file_location('statusline', SCRIPT)
statusline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(statusline)

NOW = 1_800_000_000


def sample() -> dict:
    return {
        'model': {
            'id': 'claude-fable-5-2',
            'display_name': 'Fable 5.2'
        },
        'context_window': {
            'used_percentage': 8
        },
        'rate_limits': {
            'five_hour': {
                'used_percentage': 23.5,
                'resets_at': NOW + 3600
            },
            'seven_day': {
                'used_percentage': 41.2,
                'resets_at': NOW + 3 * 86400
            },
        },
    }


class RenderTest(unittest.TestCase):

    def test_full(self) -> None:
        out = statusline.render(sample(), NOW, color=False)
        five = time.strftime('%H:%M', time.localtime(NOW + 3600))
        seven = time.strftime('%m/%d %H:%M', time.localtime(NOW + 3 * 86400))
        self.assertEqual(out, f'Fable 5.2 | ctx 8% | 5h 24% -> {five} | 7d 41% -> {seven}')

    def test_no_rate_limits(self) -> None:
        data = sample()
        del data['rate_limits']
        self.assertEqual(statusline.render(data, NOW, color=False), 'Fable 5.2 | ctx 8%')

    def test_one_window_missing(self) -> None:
        data = sample()
        del data['rate_limits']['five_hour']
        out = statusline.render(data, NOW, color=False)
        self.assertNotIn('5h', out)
        self.assertIn('7d 41%', out)

    def test_null_and_wrong_types(self) -> None:
        data = {
            'model': None,
            'context_window': {
                'used_percentage': None
            },
            'rate_limits': {
                'five_hour': {
                    'used_percentage': 'x'
                },
                'seven_day': 3
            }
        }
        self.assertEqual(statusline.render(data, NOW, color=False), '')

    def test_past_reset_is_hidden(self) -> None:
        data = sample()
        data['rate_limits']['five_hour']['resets_at'] = NOW - 1
        self.assertIn('5h 24% |', statusline.render(data, NOW, color=False))

    def test_color_thresholds(self) -> None:
        data = sample()
        data['rate_limits']['five_hour']['used_percentage'] = 75
        data['rate_limits']['seven_day']['used_percentage'] = 95
        out = statusline.render(data, NOW, color=True)
        self.assertIn(f'{statusline.YELLOW}75%{statusline.RESET}', out)
        self.assertIn(f'{statusline.RED}95%{statusline.RESET}', out)
        self.assertNotIn('\033', statusline.render(sample(), NOW, color=True))


class SaveTest(unittest.TestCase):

    def test_save_and_skip(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'sub', 'rate_limits.json')
            statusline.save({'model': {}}, NOW, path)
            self.assertFalse(os.path.exists(path))
            statusline.save(sample(), NOW, path)
            with open(path, encoding='utf-8') as f:
                saved = json.load(f)
            self.assertEqual(saved['updated_at'], NOW)
            self.assertEqual(saved['rate_limits']['five_hour']['used_percentage'], 23.5)
            self.assertEqual(os.listdir(os.path.dirname(path)), ['rate_limits.json'])


class CliTest(unittest.TestCase):

    def run_cli(self, stdin: str, home: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, HOME=home, NO_COLOR='1')
        return subprocess.run([sys.executable, SCRIPT],
                              input=stdin,
                              env=env,
                              capture_output=True,
                              text=True,
                              timeout=10)

    def test_cli(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            r = self.run_cli(json.dumps(sample()), home)
            self.assertEqual(r.returncode, 0)
            self.assertTrue(r.stdout.startswith('Fable 5.2 | ctx 8% | 5h 24%'))
            self.assertTrue(os.path.exists(os.path.join(home, '.cache', 'claude-statusline', 'rate_limits.json')))

    def test_bad_input_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            for stdin in ('', 'not json', '[1, 2]'):
                r = self.run_cli(stdin, home)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))


if __name__ == '__main__':
    unittest.main()
