import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

LIB = pathlib.Path(__file__).resolve().parent.parent / 'lib'
sys.path.insert(0, str(LIB))
import vscode_settings as vs  # noqa: E402

SETTINGS = """// head { "a": 1 }
{
  "a": [1, 2,], // tail, "x"
  /* { */
  "workbench.externalUriOpeners": {
    "localhost:*": "workbench.integratedBrowser", // mine
  },
  "u": "http://x/*y*/ \\" }",
  "[cpp]": { "githubPullRequests.openPullLinks": true, },
  "workbench.settings.applyToAllProfiles": [ // list
    "b",
  ],
  "z": -1.5e3,
}
"""


def value(text: str) -> dict:
    return vs.Json(text).value


class VscodeSettings(unittest.TestCase):

    def check(self, text: str) -> dict:
        """Update the text; what is wanted is there, and a second run changes nothing."""
        out = vs.update(text)
        new = value(out)
        self.assertIs(new[vs.PULL_LINKS], False)
        self.assertEqual(next(iter(new[vs.OPENERS].items())), ('*', 'default'))
        self.assertLessEqual({vs.PULL_LINKS, vs.OPENERS, *vs.CHAT}, set(new[vs.SHARED]))
        self.assertLessEqual(set(vs.CHAT), set(new))
        self.assertEqual(vs.update(out), out)
        return new

    def test_only_adds_lines(self) -> None:
        out = vs.update(SETTINGS)
        new = self.check(SETTINGS)
        self.assertEqual(new[vs.OPENERS]['localhost:*'], 'workbench.integratedBrowser')
        self.assertIn('b', new[vs.SHARED])
        # Without what was added, it is the old text.
        for added in ('\n  "githubPullRequests.openPullLinks": false,', '\n    "*": "default",',
                      '\n  "claudeCode.newLook": true,', '\n  "claudeCode.focusView": true,',
                      '\n    "githubPullRequests.openPullLinks",\n    "workbench.externalUriOpeners",'
                      '\n    "claudeCode.newLook",\n    "claudeCode.focusView",'):
            self.assertEqual(out.count(added), 1, added)
            out = out.replace(added, '')
        self.assertEqual(out, SETTINGS)

    def test_more_settings(self) -> None:
        out = vs.update(SETTINGS, vs.USAGE)
        new = value(out)
        self.assertLessEqual(vs.USAGE.items(), new.items())
        self.assertLessEqual(set(vs.USAGE), set(new[vs.SHARED]))
        self.assertEqual(set(vs.USAGE), set(new[vs.NOT_SYNCED]))
        self.assertNotIn(vs.NOT_SYNCED, value(vs.update(SETTINGS)))
        self.assertEqual(vs.update(out, vs.USAGE), out)
        empty = '{"claudeCodeUsage.dataDirectory": "", "settingsSync.ignoredSettings": ["x"]}'
        new = value(vs.update(empty, vs.USAGE))
        self.assertLessEqual(vs.USAGE.items(), new.items())
        self.assertIn('x', new[vs.NOT_SYNCED])
        mine = '{"claudeCodeUsage.dataDirectory": "/mine"}'
        self.assertEqual(value(vs.update(mine, vs.USAGE))['claudeCodeUsage.dataDirectory'], '/mine')

    def test_other_values(self) -> None:
        self.check('')
        self.check('{}')
        self.check('{ // only a comment\n}')
        self.assertTrue(vs.update('// a').startswith('// a\n{'))
        self.check('// a')
        self.check('/* { */\n')
        self.assertNotIn('\n', vs.update('// a\r\n').replace('\r\n', ''))
        for end in ('\r', '\u2028', '\u2029'):
            self.assertEqual(self.check('// a%s{"x": 16}' % end)['x'], 16)
        new = self.check('{"githubPullRequests.openPullLinks": true, "x": {"y": [{}]}}')
        self.assertEqual(new['x'], {'y': [{}]})
        self.check('{"workbench.externalUriOpeners": {\n  // x\n  "*": "c"\n}}')
        self.check('{"workbench.externalUriOpeners": {\n  // x\n  "*": "c"}}')
        for openers in ('{"a.com": "b", "*": "c"}', '{"a.com": "b", "*": "default",}', '{"*": "c"}', '{}', 'null'):
            new = self.check('{"workbench.externalUriOpeners": %s}' % openers)
            self.assertEqual(new[vs.OPENERS].get('a.com'), 'b' if 'a.com' in openers else None)

    def test_chat_settings_of_the_person_stay(self) -> None:
        self.assertIs(self.check('{}')['claudeCode.focusView'], True)
        self.assertIs(self.check('{"claudeCode.focusView": false}')['claudeCode.focusView'], False)

    def test_white_space_is_that_of_vscode(self) -> None:
        for space in '\v\f\xa0\u1680\u2000\u200b\u202f\u205f\u3000\ufeff\u2028':
            self.assertEqual(self.check(f'{{{space}"x"{space}:{space}1{space},{space}}}{space}')['x'], 1, repr(space))
        for other in '\x1c\x85\u180e':
            with self.assertRaises(ValueError):
                vs.update(f'{{{other}"x": 1}}')

    def test_moved_rule_keeps_crlf(self) -> None:
        out = vs.update('{"workbench.externalUriOpeners": {\r\n"a": "b",\r\n"*": // x\r\n"c"\r\n}}')
        self.assertNotIn('\r\r', out)
        self.assertEqual(out.count('\n'), out.count('\r\n'))

    def test_moved_rule_keeps_its_comments(self) -> None:
        rules = '"a": "b", // 1\n /* 2 */ "*" /* 3 */: /* 4 */ "c" /* 5 */%s // 6\n'
        rules = '{"workbench.externalUriOpeners": {' + rules + '}}'
        for comma in (',', ''):
            out = vs.update(rules % comma)
            self.check(rules % comma)
            for n in range(1, 7):
                self.assertEqual(out.count(f'// {n}') + out.count(f'/* {n} */'), 1, (n, out))
        self.assertIn('{"*": /* x */ "default"}', vs.update('{"workbench.externalUriOpeners": {"*": /* x */ "c"}}'))

    def test_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = pathlib.Path(tmp) / 'Code' / 'User' / 'settings.json'
            env = {**os.environ, 'XDG_CONFIG_HOME': tmp}

            def run() -> tuple[int, str]:
                out = subprocess.run([sys.executable, LIB / 'vscode_settings.py'],
                                     capture_output=True,
                                     text=True,
                                     env=env)
                self.assertEqual(bool(out.stderr), out.returncode != 0)
                return out.returncode, out.stdout.strip()

            self.assertEqual(run(), (0, 'changed'))
            self.assertEqual(run(), (0, ''))
            for broken in ('{"a": ', '[1]', '{"a": 1}}', '{"a":1/}', '{,}', '{"a": 1,,}', '{"a" 1}', '{"a": "x',
                           '{"a": NaN}', '{"a": -Infinity}'):
                file.write_text(broken)
                self.assertEqual(run(), (1, ''), broken)
                self.assertEqual(file.read_text(), broken)
            kept = file.with_name('settings.json.new')
            kept.write_text('mine')
            file.write_bytes('\ufeff{\r\n  "a": 1 // あ\r\n}\r\n'.encode())
            file.chmod(0o600)
            self.assertEqual(run(), (0, 'changed'))
            out = file.read_bytes().decode()
            self.assertTrue(out.startswith('\ufeff{'))
            self.assertEqual(out.count('\n'), out.count('\r\n'))
            self.assertTrue(vs.update('{\r\n}\n').endswith('\r\n}\n'))
            self.assertTrue(out.endswith('\r\n  "a": 1 // あ\r\n}\r\n'))
            self.assertEqual((file.stat().st_mode & 0o777, kept.read_text()), (0o600, 'mine'))
            self.assertEqual(sorted(p.name for p in file.parent.iterdir()), ['settings.json', 'settings.json.new'])


if __name__ == '__main__':
    unittest.main()
