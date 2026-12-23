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
    "localhost:*": "default", // mine
  },
  "u": "http://x/*y*/ \\" }",
  "[cpp]": { "githubPullRequests.openPullLinks": true, },
  "z": -1.5e3,
}
"""


class VscodeSettings(unittest.TestCase):

    def test_adds_what_is_missing_and_keeps_the_rest(self) -> None:
        out = vs.update(SETTINGS)
        new, _ = vs.parse(out)
        old, _ = vs.parse(SETTINGS)
        self.assertIs(new['githubPullRequests.openPullLinks'], False)
        self.assertEqual(new['workbench.externalUriOpeners'], {'localhost:*': 'default', '*': 'default'})
        self.assertEqual(new[vs.SHARED], list(vs.WANTED))
        self.assertEqual({k: new[k] for k in old if k not in vs.WANTED}, {
            k: v for k, v in old.items() if k not in vs.WANTED
        })
        for kept in ('// head { "a": 1 }', '// tail, "x"', '/* { */',
                     '"[cpp]": { "githubPullRequests.openPullLinks": true, }'):
            self.assertIn(kept, out)
        self.assertEqual(vs.update(out), out)

    def test_corrects_a_value_and_adds_to_the_shared_list(self) -> None:
        out = vs.update('{"githubPullRequests.openPullLinks": true, "%s": ["b"]}' % vs.SHARED)
        new, _ = vs.parse(out)
        self.assertIs(new['githubPullRequests.openPullLinks'], False)
        self.assertEqual(new[vs.SHARED], ['b', *vs.WANTED])

    def test_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = pathlib.Path(tmp) / 'User' / 'settings.json'

            def run() -> tuple[int, str]:
                out = subprocess.run([sys.executable, LIB / 'vscode_settings.py', file],
                                     capture_output=True,
                                     text=True)
                return out.returncode, out.stdout.strip()

            self.assertEqual(run(), (0, 'changed'))
            self.assertEqual(run(), (0, ''))
            for broken in ('{"a": ', '[1]', '{"a": 1}}'):
                file.write_text(broken)
                self.assertEqual(run(), (1, ''))
                self.assertEqual(file.read_text(), broken)


if __name__ == '__main__':
    unittest.main()
