import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

PATH = Path(__file__).resolve().parents[1] / '.local' / 'bin' / 'claude-root-run'
LOADER = importlib.machinery.SourceFileLoader('claude_root_run', str(PATH))
SPEC = importlib.util.spec_from_loader('claude_root_run', LOADER)
root_run = importlib.util.module_from_spec(SPEC)
sys.dont_write_bytecode = True
LOADER.exec_module(root_run)

# Stands in for pkexec with pkttyagent: prints what they print, colours included, then runs the
# command unprivileged. MODE picks a case.
PKEXEC = r"""#!/bin/bash
if [ "$MODE" = noauth ]; then exec "$@"; fi
if [ "$MODE" = drop ]; then kill -9 $PPID; exit; fi
printf '\033[1;31m==== AUTHENTICATING FOR org.freedesktop.policykit.exec ===\n\033[0m'
if [ "$MODE" = choose ]; then printf 'Choose identity to authenticate as (1-2): '; read -r < /dev/tty; exit 127; fi
if [ "$MODE" = silent ]; then sleep 5; exit 127; fi
echo "Authenticating as: ${MODE_USER:-Some One,,, (u)}"
printf 'Password: '
stty -echo; read -r -t 5 p < /dev/tty; stty echo
if [ "$MODE" = echo ]; then echo "$p"; exit 126; fi
if [ "$p" != '~right' ]; then printf '\n\033[1;31m==== AUTHENTICATION FAILED ===\n\033[0m'; exit 127; fi
printf '\n\033[1;31m==== AUTHENTICATION COMPLETE ===\n\033[0m'
exec "$@"
"""
AGENT = '#!/bin/bash\n[ "$MODE" = noagent ] && exit 1\nexec 1>&-\nexec sleep 5\n'
SSH = '#!/bin/bash\n[ "$1" = -tt ] || { echo u; echo far; exit; }\nexec bash -c "${!#}"\n'
RIGHT = '~right'


class RootRunTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, body in (('pkexec', PKEXEC), ('pkttyagent', AGENT), ('ssh', SSH)):
            (self.dir / name).write_text(body)
            (self.dir / name).chmod(0o755)
        for patch in (mock.patch.dict(os.environ, {'PATH': '%s:%s' % (self.dir, os.environ['PATH'])}),
                      mock.patch.object(root_run, 'ECHO_OFF_DELAY',
                                        0.2), mock.patch.object(root_run.getpass, 'getuser', return_value='u')):
            patch.start()
            self.addCleanup(patch.stop)

    def main(self, script: str, answers: list, *options: str, **env: str) -> tuple[int, bytes, str]:
        file = self.dir / 'script.sh'
        file.write_text(script)
        out, err = io.TextIOWrapper(io.BytesIO()), io.StringIO()
        argv = ['claude-root-run', '--title', 't', '--summary', 's', *options, str(file)]
        with mock.patch.object(root_run, 'ask', side_effect=answers) as self.ask, \
                mock.patch.object(sys, 'argv', argv), mock.patch.dict(os.environ, env), \
                mock.patch.object(sys, 'stdout', out), mock.patch.object(sys, 'stderr', err):
            status = root_run.main()
        self.assertNotIn(b'right', out.buffer.getvalue())
        self.assertNotIn('right', err.getvalue())
        return status, out.buffer.getvalue(), err.getvalue()

    def test_output_and_status_are_exact(self) -> None:
        script = 'printf "a\\r\\nb"; echo e >&2\ncat\n[ -t 1 ] && echo tty\nprintf end\nexit 7\n'
        for options in ((), ('--host', 'far')):
            status, out, err = self.main(script, [RIGHT], *options)
            self.assertEqual((status, out), (7, b'a\r\nbe\nend'))
            self.assertIn('実行した', err)

    def test_long_output_is_not_changed(self) -> None:
        _, out, _ = self.main('seq 1 100000\n', [RIGHT])
        self.assertEqual(out, b''.join(b'%d\n' % i for i in range(1, 100001)))

    def test_tells_apart_a_script_that_returns_our_statuses(self) -> None:
        for code in (root_run.TIMED_OUT, root_run.CANCELLED):
            status, _, err = self.main('exit %d\n' % code, [RIGHT])
            self.assertEqual(status, code)
            self.assertIn('実行した', err)
            status, _, err = self.main('exit 0\n', [code])
            self.assertEqual(status, code)
            self.assertIn('何も実行していない', err)

    def test_runs_once_when_polkit_asks_nothing(self) -> None:
        status, out, err = self.main('echo "AUTHENTICATION FAILED"\n', [RIGHT], MODE='noauth')
        self.assertEqual((status, out), (0, b'AUTHENTICATION FAILED\n'))
        self.assertIn('実行した', err)

    def test_asks_again_after_a_wrong_password(self) -> None:
        self.assertEqual(self.main('echo ok\n', ['wrong', RIGHT])[:2], (0, b'ok\n'))
        self.assertIn('パスワードが違う', self.ask.call_args_list[1].args[5])

    def test_gives_up_after_three_wrong_passwords(self) -> None:
        status, out, err = self.main('echo ok\n', ['wrong'] * 3)
        self.assertEqual((status, out), (root_run.FAILED, b''))
        self.assertIn('何も実行していない', err)

    def test_stops_when_it_cannot_authenticate(self) -> None:
        cases = ({'MODE': 'choose'}, {'MODE': 'silent'}, {'MODE': 'noagent'}, {'MODE': 'echo'}, {'MODE_USER': 'other'})
        for env in cases:
            with self.subTest(env), mock.patch.object(root_run, 'AUTH_TIMEOUT', 1.5):
                status, out, err = self.main('echo ok\n', [RIGHT], **env)
                self.assertEqual((status, out), (root_run.FAILED, b''))
                self.assertIn('何も実行していない', err)

    def test_says_so_when_cut_off_halfway(self) -> None:
        status, out, err = self.main('echo half; kill -9 $PPID; sleep 1\n', [RIGHT])
        self.assertEqual((status, out[:5]), (root_run.FAILED, b'half\n'))
        self.assertIn('不明', err)

    def test_a_script_goes_on_when_the_reader_leaves(self) -> None:
        done = self.dir / 'done'
        code = 'import runpy, sys; m = runpy.run_path(sys.argv[1]); ' \
               'o = m["Output"](); [o.write(b"x" * 9999) for _ in range(99)]; open(sys.argv[2], "w")'
        subprocess.run('%s -B -c %r %s %s | head -c 1 >/dev/null' % (sys.executable, code, PATH, done),
                       shell=True,
                       check=True)
        self.assertTrue(done.exists())

    def test_refuses_what_the_dialog_would_not_show_truly(self) -> None:
        for text in ('a\u202eb', 'a\rb', 'a\u200bb', 'a\u2029b', 'a\u3000b', 'a\u3164b', 'a\ufe0fb'):
            self.assertEqual(self.main('echo %s\n' % text, [])[0], root_run.FAILED)
        for first in ('#!/usr/bin/env python3', '#!/bin/bash -e'):
            self.assertEqual(self.main(first + '\n', [])[0], root_run.FAILED)

    def test_refuses_an_empty_host(self) -> None:
        self.assertEqual(self.main('echo ok\n', [], '--host', '')[0], root_run.FAILED)


if __name__ == '__main__':
    unittest.main()
