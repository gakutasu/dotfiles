import importlib.util
import json
import os
import tempfile
import time
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.claude', 'hooks', 'usage.py')
spec = importlib.util.spec_from_file_location('usage', SCRIPT)
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)

NOW = 1_800_000_000
CAPS = {'fable_cap': 70, 'day_cap': 50, 'night_cap': 85, 'weekly_cap': 80}


def local(wday: int, hour: int) -> time.struct_time:
    return time.struct_time((2027, 1, 4, hour, 0, 0, wday, 4, 0))


def usage_stream(limits: list[dict]) -> str:
    report = {'session': {}, 'rate_limits': {'limits': limits, 'extra_usage': {}}}
    lines = [
        {
            'type': 'system',
            'subtype': 'init'
        },
        {
            'type': 'assistant',
            'message': {
                'content': [{
                    'type': 'text',
                    'text': '...'
                }]
            },
            'usage_report': report
        },
        {
            'type': 'result',
            'subtype': 'success'
        },
    ]
    return '\n'.join(json.dumps(x) for x in lines) + '\nnot json\n'


LIMITS = [
    {
        'kind': 'session',
        'group': 'session',
        'percent': 26,
        'resets_at': '2026-12-19T17:40:00+00:00',
        'scope': None
    },
    {
        'kind': 'weekly_all',
        'group': 'weekly',
        'percent': 46,
        'resets_at': '2026-12-24T01:00:00+00:00',
        'scope': None
    },
    {
        'kind': 'weekly_scoped',
        'group': 'weekly',
        'percent': 89,
        'resets_at': '2026-12-24T01:00:00+00:00',
        'scope': {
            'model': {
                'display_name': 'Fable'
            },
            'surface': None
        }
    },
]


def claude(session: float = 26, weekly: float = 46, fable: float | None = 89) -> dict:
    c = {
        'session': {
            'percent': session,
            'resets_at': NOW + 3600
        },
        'weekly_all': {
            'percent': weekly,
            'resets_at': NOW + 3 * 86400
        },
        'scoped': {}
    }
    if fable is not None:
        c['scoped']['Fable'] = {'percent': fable, 'resets_at': NOW + 3 * 86400}
    return c


def codex_line(primary: float, secondary: float, ts: str = '2026-12-18T18:36:00.062Z') -> str:
    return json.dumps({
        'timestamp': ts,
        'type': 'event_msg',
        'payload': {
            'type': 'token_count',
            'rate_limits': {
                'limit_id': 'codex',
                'primary': {
                    'used_percent': primary,
                    'window_minutes': 300,
                    'resets_at': NOW + 600
                },
                'secondary': {
                    'used_percent': secondary,
                    'window_minutes': 10080,
                    'resets_at': NOW + 86400
                },
                'plan_type': 'team'
            }
        }
    })


class ParseClaudeTest(unittest.TestCase):

    def test_nested_report(self) -> None:
        c = usage.parse_claude(usage_stream(LIMITS))
        self.assertEqual(c['session'], {'percent': 26, 'resets_at': 1797702000})
        self.assertEqual(c['weekly_all']['percent'], 46)
        self.assertEqual(c['scoped'], {'Fable': {'percent': 89, 'resets_at': 1798074000}})

    def test_missing_and_bad_items(self) -> None:
        limits = [{
            'kind': 'session',
            'percent': None
        }, 'x', {
            'kind': 'weekly_scoped',
            'percent': 5,
            'scope': None
        }, {
            'kind': 'weekly_all',
            'percent': 10,
            'resets_at': 'bad'
        }]
        c = usage.parse_claude(usage_stream(limits))
        self.assertEqual(c, {'session': None, 'scoped': {}, 'weekly_all': {'percent': 10, 'resets_at': None}})

    def test_no_report(self) -> None:
        self.assertIsNone(usage.parse_claude('{"type": "result"}\n'))
        self.assertIsNone(usage.parse_claude(''))

    def test_text_when_limits_are_null(self) -> None:
        text = ('You are currently using your subscription\n\n'
                'Current session: 2% used · 22m of 5h · resets Dec 23, 1am (Asia/Tokyo)\n'
                'Current week (all models): 85% used · day 6 of 7 · resets Dec 24, 10am (Asia/Tokyo)\n'
                'Current week (Fable): 96.5% used · resets Dec 24, 10:30pm (Asia/Tokyo)\n')
        stream = '\n'.join([
            json.dumps({
                'type': 'assistant',
                'usage_report': {
                    'rate_limits': {
                        'limits': None
                    }
                }
            }),
            json.dumps({
                'type': 'result',
                'result': text
            })
        ])
        now = 1797938000  # 2026-12-22 20:13 JST
        c = usage.parse_claude(stream, now)
        self.assertEqual(c['session'], {'percent': 2, 'resets_at': 1797955200})
        self.assertEqual(c['weekly_all'], {'percent': 85, 'resets_at': 1798074000})
        self.assertEqual(c['scoped'], {'Fable': {'percent': 96.5, 'resets_at': 1798074000 + 45000}})

    def test_text_reset_rolls_into_next_year(self) -> None:
        now = 1798686000  # 2026-12-31 12:00 JST
        self.assertEqual(usage.text_reset('Jan 2', '9', None, 'am', 'Asia/Tokyo', now), 1798848000)

    def test_text_without_limits(self) -> None:
        stream = json.dumps({'type': 'result', 'result': "What's contributing to your usage?"})
        self.assertIsNone(usage.parse_claude(stream))


class CodexTest(unittest.TestCase):

    def test_last_value_wins(self) -> None:
        lines = [codex_line(1.0, 10.0), '{"type": "other"}', 'rate_limits junk', codex_line(3.0, 14.0)]
        c = usage.parse_codex_lines(lines)
        self.assertEqual(c['primary'], {'percent': 3.0, 'resets_at': NOW + 600})
        self.assertEqual(c['secondary']['percent'], 14.0)
        self.assertEqual(c['as_of'], 1797618960)

    def test_newest_file_first(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            day = os.path.join(root, '2026', '12', '19')
            os.makedirs(day)
            paths = {}
            for name, line in (('old', codex_line(50.0, 60.0)), ('new', codex_line(3.0, 14.0)),
                               ('newest', '{"type": "session_meta"}')):
                paths[name] = os.path.join(day, f'rollout-{name}.jsonl')
                with open(paths[name], 'w') as f:
                    f.write(line + '\n')
            for i, name in enumerate(('old', 'new', 'newest')):
                os.utime(paths[name], (NOW + i, NOW + i))
            self.assertEqual(usage.read_codex(root)['primary']['percent'], 3.0)

    def test_no_files(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(usage.read_codex(root))


class PolicyTest(unittest.TestCase):

    def test_ok(self) -> None:
        p = usage.policy(claude(fable=10), local(0, 10), **CAPS)
        self.assertEqual((p['fable_ok'], p['autonomous_ok'], p['light_only'], p['reasons']), (True, True, False, []))

    def test_fable_row_is_matched_by_name_fragment(self) -> None:
        c = claude(fable=None)
        c['scoped']['Claude Fable 5'] = {'percent': 90, 'resets_at': NOW + 86400}
        self.assertFalse(usage.policy(c, local(0, 10), **CAPS)['fable_ok'])

    def test_fable_cap(self) -> None:
        p = usage.policy(claude(fable=70), local(0, 10), **CAPS)
        self.assertFalse(p['fable_ok'])
        self.assertIn('Fable weekly 70% >= 70%', p['reasons'])
        self.assertTrue(usage.policy(claude(fable=None), local(0, 10), **CAPS)['fable_ok'])

    def test_day_and_night_caps(self) -> None:
        c = claude(session=60)
        self.assertFalse(usage.policy(c, local(0, 9), **CAPS)['autonomous_ok'])
        self.assertFalse(usage.policy(c, local(4, 18), **CAPS)['autonomous_ok'])
        self.assertTrue(usage.policy(c, local(0, 19), **CAPS)['autonomous_ok'])
        self.assertTrue(usage.policy(c, local(0, 8), **CAPS)['autonomous_ok'])
        self.assertTrue(usage.policy(c, local(5, 12), **CAPS)['autonomous_ok'])
        p = usage.policy(claude(session=85), local(6, 23), **CAPS)
        self.assertFalse(p['autonomous_ok'])
        self.assertIn('5h 85% >= off-hours cap 85%', p['reasons'])

    def test_weekly_cap(self) -> None:
        p = usage.policy(claude(weekly=80), local(5, 3), **CAPS)
        self.assertEqual((p['autonomous_ok'], p['light_only']), (False, True))
        self.assertIn('weekly 80% >= 80%', p['reasons'])

    def test_custom_caps(self) -> None:
        caps = dict(CAPS, fable_cap=95, day_cap=20)
        p = usage.policy(claude(session=30, fable=90), local(1, 12), **caps)
        self.assertEqual((p['fable_ok'], p['autonomous_ok']), (True, False))

    def test_unknown(self) -> None:
        p = usage.policy(None, local(0, 10), **CAPS)
        self.assertEqual((p['fable_ok'], p['autonomous_ok'], p['light_only']), (None, None, None))
        self.assertEqual(p['reasons'], ['claude usage unavailable'])
        c = claude()
        c['session'] = None
        p = usage.policy(c, local(0, 10), **CAPS)
        self.assertIsNone(p['autonomous_ok'])
        self.assertIn('5h usage unknown', p['reasons'])


class WorkersTest(unittest.TestCase):
    # claude(): 5h 26% resetting in 1 h, weekly 46% resetting in 3 days; local(0, 22) is off-hours (cap 85)
    def test_default_rate(self) -> None:
        w = usage.workers(claude(), NOW, local(0, 22), **CAPS)
        # (85 - 26) / (9 * 1) = 6.6 -> capped at 4
        self.assertEqual(w['max_workers'], 4)
        self.assertEqual(w['rate_source'], 'default')
        c = claude(session=60)
        c['session']['resets_at'] = NOW + 3 * 3600
        # (85 - 60) / (9 * 3) = 0.93 -> 0
        self.assertEqual(usage.workers(c, NOW, local(0, 22), **CAPS)['max_workers'], 0)

    def test_daytime_cap(self) -> None:
        c = claude(session=26)
        c['session']['resets_at'] = NOW + 2 * 3600
        # (50 - 26) / (9 * 2) = 1.33 -> 1
        self.assertEqual(usage.workers(c, NOW, local(0, 10), **CAPS)['max_workers'], 1)

    def test_measured_rate_per_running_agent(self) -> None:
        c = claude(session=40)
        c['session']['resets_at'] = NOW + 2 * 3600
        r = NOW + 2 * 3600
        hist = [{
            't': NOW - 1800,
            's': 30,
            's_reset': r,
            'w': 46,
            'w_reset': c['weekly_all']['resets_at']
        }, {
            't': NOW,
            's': 40,
            's_reset': r,
            'w': 46,
            'w_reset': c['weekly_all']['resets_at']
        }]
        # 20 pt/h over 2 running agents -> 10 per agent; (85 - 40) / (10 * 2) = 2.25 -> 2
        w = usage.workers(c, NOW, local(0, 22), running=2, history=hist, **CAPS)
        self.assertEqual(w['rate_source'], 'measured')
        self.assertEqual(w['per_agent_rate'], 10.0)
        self.assertEqual(w['max_workers'], 2)

    def test_rate_ignores_the_previous_5h_window(self) -> None:
        hist = [{
            't': NOW - 1800,
            's': 90,
            's_reset': NOW - 60
        }, {
            't': NOW - 900,
            's': 1,
            's_reset': NOW + 5 * 3600
        }, {
            't': NOW,
            's': 3,
            's_reset': NOW + 5 * 3600
        }]
        self.assertAlmostEqual(usage.burn_rate(hist, NOW), 8.0)
        self.assertIsNone(usage.burn_rate(hist[:2], NOW))

    def test_weekly_daily_budget(self) -> None:
        c = claude(session=10, weekly=70)
        wr = c['weekly_all']['resets_at']
        start = usage.day_start(NOW)
        hist = [{
            't': start + 60,
            's': 0,
            's_reset': None,
            'w': 67,
            'w_reset': wr
        }, {
            't': NOW,
            's': 10,
            's_reset': None,
            'w': 70,
            'w_reset': wr
        }]
        # budget = (80 - 67) / (3 to 4 days left at the day's first sample) = 3.25..4.33 pt
        w = usage.workers(c, NOW, local(0, 22), running=0, history=hist, **CAPS)
        self.assertEqual(w['weekly_spent_today'], 3)
        self.assertEqual(w['max_workers'], 4)
        hist[-1]['w'] = 72
        w = usage.workers(claude(session=10, weekly=72), NOW, local(0, 22), history=hist, **CAPS)
        self.assertEqual(w['weekly_spent_today'], 5)
        self.assertEqual(w['max_workers'], 0)
        self.assertEqual(usage.workers(claude(weekly=80), NOW, local(0, 22), **CAPS)['max_workers'], 0)

    def test_next_check(self) -> None:
        self.assertIsNone(usage.workers(claude(), NOW, local(0, 22), **CAPS)['next_check'])
        c = claude(session=60)
        c['session']['resets_at'] = NOW + 3 * 3600
        self.assertEqual(usage.workers(c, NOW, local(0, 22), **CAPS)['next_check'], NOW + 3 * 3600)
        c = claude(weekly=80)
        self.assertEqual(usage.workers(c, NOW, local(0, 22), **CAPS)['next_check'], c['weekly_all']['resets_at'])
        wr = claude()['weekly_all']['resets_at']
        start = usage.day_start(NOW)
        hist = [{
            't': start + 60,
            's': 0,
            's_reset': None,
            'w': 67,
            'w_reset': wr
        }, {
            't': NOW,
            's': 10,
            's_reset': None,
            'w': 72,
            'w_reset': wr
        }]
        w = usage.workers(claude(session=10, weekly=72), NOW, local(0, 22), history=hist, **CAPS)
        self.assertEqual(w['next_check'], usage.day_start(start + 30 * 3600))
        lt = time.localtime(w['next_check'] + 300)
        self.assertEqual(w['next_check_cron'], f'{lt.tm_min} {lt.tm_hour} {lt.tm_mday} {lt.tm_mon} *')
        self.assertIsNone(usage.cron_at(None))

    def test_unknown(self) -> None:
        self.assertIsNone(usage.workers(None, NOW, local(0, 10))['max_workers'])

    def test_history_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'h.jsonl')
            usage.append_history(claude(), NOW - 9 * 86400, path)
            usage.append_history(claude(), NOW, path)
            rows = usage.load_history(path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['s'], 26)

    def test_in_build(self) -> None:
        data = usage.build(claude(), None, NOW, local(0, 22), CAPS)
        self.assertEqual(data['policy']['max_workers'], 4)


class BuildTest(unittest.TestCase):

    def test_expired_windows_are_zero(self) -> None:
        c = claude(session=95)
        c['session']['resets_at'] = NOW - 1
        x = usage.parse_codex_lines([codex_line(99.0, 14.0)])
        x['primary']['resets_at'] = NOW
        data = usage.build(c, x, NOW, local(0, 10), CAPS)
        self.assertEqual(data['claude']['session'], {'percent': 0, 'resets_at': None})
        self.assertEqual(data['codex']['primary']['percent'], 0)
        self.assertEqual(data['codex']['secondary']['percent'], 14.0)
        self.assertTrue(data['policy']['autonomous_ok'])
        json.dumps(data)

    def test_line(self) -> None:
        x = usage.parse_codex_lines([codex_line(3.0, 14.0)])
        data = usage.build(claude(), x, NOW, local(0, 10), CAPS)
        five = time.strftime('%H:%M', time.localtime(NOW + 3600))
        week = time.strftime('%m/%d %H:%M', time.localtime(NOW + 3 * 86400))
        self.assertEqual(usage.render_line(data, NOW), f'Claude 5h 26% -> {five} | 週 46% | Fable 週 89% -> {week}'
                         ' | Codex 5h 3% | 週 14%')

    def test_line_unknown(self) -> None:
        data = usage.build(None, None, NOW, local(0, 10), CAPS)
        self.assertEqual(usage.render_line(data, NOW), 'Claude 不明 | Codex 不明')


class CacheTest(unittest.TestCase):

    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, 'sub', 'usage.json')
        # Keep tests away from the real cache and history (a test once wiped the history file).
        for name, value in (('CACHE', self.path), ('HISTORY', os.path.join(self.dir.name, 'history.jsonl'))):
            patcher = mock.patch.object(usage, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def save(self, at: float) -> None:
        usage.save_cache(claude(), at, self.path)

    def test_fresh_cache_skips_probe(self) -> None:
        self.save(NOW - 100)
        with mock.patch.object(usage, 'probe_claude') as probe:
            c, at = usage.claude_usage(NOW, 300, env={})
        probe.assert_not_called()
        self.assertEqual((c['session']['percent'], at), (26, NOW - 100))

    def test_stale_cache_probes_and_saves(self) -> None:
        self.save(NOW - 400)
        with mock.patch.object(usage, 'probe_claude', return_value=claude(session=40)):
            c, at = usage.claude_usage(NOW, 300, env={})
        self.assertEqual((c['session']['percent'], at), (40, NOW))
        self.assertEqual(usage.load_cache(self.path)['updated_at'], NOW)

    def test_future_cache_is_stale(self) -> None:
        self.save(NOW + 100)
        with mock.patch.object(usage, 'probe_claude', return_value=None) as probe:
            usage.claude_usage(NOW, 300, env={})
        probe.assert_called_once()

    def test_failed_probe_keeps_cache(self) -> None:
        self.save(NOW - 400)
        with mock.patch.object(usage, 'probe_claude', return_value=None):
            self.assertEqual(usage.claude_usage(NOW, 300, env={}), (None, NOW))
        self.assertEqual(usage.load_cache(self.path)['updated_at'], NOW - 400)

    def test_probe_env_never_probes(self) -> None:
        with mock.patch.object(usage, 'probe_claude') as probe:
            self.assertEqual(usage.claude_usage(NOW, 300, env={'CLAUDE_USAGE_PROBE': '1'}), (None, NOW))
            self.save(NOW - 10_000)
            _, at = usage.claude_usage(NOW, 300, env={'CLAUDE_USAGE_PROBE': '1'})
        probe.assert_not_called()
        self.assertEqual(at, NOW - 10_000)


if __name__ == '__main__':
    unittest.main()
