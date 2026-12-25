import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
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

# Stands in for pkexec with pkttyagent: prompts like it, echo included, then runs the command unprivileged.
PKEXEC = r"""#!/bin/bash
echo '==== AUTHENTICATING FOR org.freedesktop.policykit.exec ===='
echo 'Authenticating as: u'
printf 'Password: '
stty -echo; read -r -t 5 p < /dev/tty; stty echo
if [ "$p" != right ]; then echo '==== AUTHENTICATION FAILED ===='; exit 127; fi
echo '==== AUTHENTICATION COMPLETE ===='
exec "$@"
"""


class RootRunTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name, body in (('pkexec', PKEXEC), ('pkttyagent', '#!/bin/sh\nexec sleep 5\n')):
            (self.dir / name).write_text(body)
            (self.dir / name).chmod(0o755)
        path = mock.patch.dict(os.environ, {'PATH': '%s:%s' % (self.dir, os.environ['PATH'])})
        path.start()
        self.addCleanup(path.stop)

    def main(self, script: str, answers: list) -> tuple[int, str, mock.Mock]:
        file = self.dir / 'script.sh'
        file.write_text(script)
        out = io.TextIOWrapper(io.BytesIO(), encoding='utf-8')
        argv = ['claude-root-run', '--title', 't', '--summary', 's', str(file)]
        with mock.patch.object(root_run, 'ask', side_effect=answers) as ask, \
                mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(sys, 'stdout', out), mock.patch.object(sys, 'stderr', io.StringIO()):
            status = root_run.main()
        return status, out.buffer.getvalue().decode(), ask

    def test_runs_the_script_and_keeps_its_status(self) -> None:
        script = 'echo "a \'b\' $((1 + 2))"\ncat\n[ -t 1 ] && echo tty\nexit 7\n'
        status, out, _ = self.main(script, ['right'])
        self.assertEqual((status, out), (7, "a 'b' 3\n"))

    def test_asks_again_after_a_wrong_password(self) -> None:
        status, out, ask = self.main('echo ok\n', ['wrong', 'right'])
        self.assertEqual((status, out), (0, 'ok\n'))
        self.assertIn('パスワードが違う', ask.call_args_list[1].args[5])

    def test_gives_up_after_three_wrong_passwords(self) -> None:
        status, out, _ = self.main('echo ok\n', ['wrong'] * 3)
        self.assertEqual((status, out), (root_run.FAILED, ''))

    def test_runs_nothing_without_approval(self) -> None:
        for answer in (root_run.CANCELLED, root_run.TIMED_OUT):
            with mock.patch.object(root_run, 'run') as run:
                self.assertEqual(self.main('echo ok\n', [answer])[0], answer)
            run.assert_not_called()

    def test_a_prompt_from_the_script_does_not_get_the_password(self) -> None:
        script = 'printf "AUTHENTICATING FOR x\\nPassword: "\nsleep 1.5\n'
        _, out, _ = self.main(script, ['right'])
        self.assertNotIn('right', out)

    def test_refuses_characters_the_dialog_would_hide(self) -> None:
        for text in ('echo a\u202eb\n', 'echo a\rb\n', 'echo a\u200bb\n'):
            self.assertEqual(self.main(text, [])[0], root_run.FAILED)


if __name__ == '__main__':
    unittest.main()
