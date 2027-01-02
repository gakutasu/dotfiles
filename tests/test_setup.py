"""setup.sh asks first and lists what is left last; every module has a README."""

import os
from pathlib import Path
import pty
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
MODULES = sorted(p.parent.name for p in ROOT.glob('modules/*/setup.sh'))

STUB_SUDO = '#!/bin/sh\n[ "$1" = -n ] || echo "sudo $*" >>"$LOG"\nexit ${SUDO_EXIT:-0}\n'
# Stubs stay clear of the words setup.sh looks for to tell whether sudo is needed.
STUB_MODULE = """#!/bin/sh
. "$(dirname "$0")/../../lib/common.sh"
asks=no
can_ask && asks=yes
echo "$(basename "$(dirname "$0")") ${1:-run} asks=$asks" >>"$LOG"
[ "${1:-}" = login ] || request_todo "same step"
"""


class LayoutTest(unittest.TestCase):

    def test_default_modules_are_all_modules(self) -> None:
        text = (ROOT / 'setup.sh').read_text()
        names = re.search(r'^DEFAULT_MODULES="(.*)"$', text, re.M).group(1).split()
        self.assertEqual(sorted(names), MODULES)

    def test_readme_links_every_module(self) -> None:
        text = (ROOT / 'README.md').read_text()
        links = re.findall(r'\(modules/([\w-]+)/README\.md\)', text)
        self.assertEqual(sorted(links), MODULES)

    def test_links_in_readmes_resolve(self) -> None:
        pages = [
            ROOT / 'README.md', ROOT / '.claude/README.md', *ROOT.glob('modules/*/README.md'),
            *ROOT.glob('lib/*/README.md')
        ]
        for page in pages:
            for target in re.findall(r'\]\(([^)#]+)[^)]*\)', page.read_text()):
                if not re.match(r'https?:', target):
                    self.assertTrue((page.parent / target).exists(), f'{page}: {target}')

    def test_scripts_parse(self) -> None:
        for name in MODULES:
            result = subprocess.run(['sh', '-n', ROOT / 'modules' / name / 'setup.sh'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


class InstallDebTest(unittest.TestCase):

    def run_install(self, installed: bool) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            script = f"""
                set -eu
                . {ROOT}/lib/common.sh
                ensure_apt_packages() {{ :; }}
                curl() {{ : >"$4"; }}
                apt_get() {{ echo "$3" >{tmp}/path; {'touch ' + tmp + '/done' if installed else ':'}; }}
                pkg_version() {{ [ ! -e {tmp}/done ] || echo 1.0; }}
                install_deb_from_url foo:i386 https://example.com/foo.deb
            """
            result = subprocess.run(['sh', '-c', script], capture_output=True, text=True)
            return result.returncode, Path(tmp, 'path').read_text().strip()

    def test_path_given_to_apt_has_no_colon(self) -> None:
        status, path = self.run_install(installed=True)
        self.assertEqual(status, 0)
        self.assertTrue(path.endswith('/foo.deb'), path)

    def test_fails_when_apt_installed_nothing(self) -> None:
        self.assertNotEqual(self.run_install(installed=False)[0], 0)


class SetupRunTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / 'dotfiles'
        (self.repo / 'lib').mkdir(parents=True)
        (self.root / 'bin').mkdir()
        (self.root / 'home').mkdir()
        shutil.copy(ROOT / 'setup.sh', self.repo)
        shutil.copy(ROOT / 'lib/common.sh', self.repo / 'lib')
        for name in MODULES:
            self.script(self.repo / 'modules' / name / 'setup.sh', STUB_MODULE)
        self.script(self.root / 'bin/sudo', STUB_SUDO)
        self.log = self.root / 'log'
        self.log.touch()

    def script(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def run_setup(self, *args: str, tty: bool = True, **env: str) -> tuple[int, str, list[str]]:
        full_env = {
            'PATH': f"{self.root / 'bin'}:/usr/bin:/bin",
            'HOME': str(self.root / 'home'),
            'LOG': str(self.log),
            **env
        }
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        out = self.root / 'out'
        with out.open('w') as f:
            status = subprocess.run(['sh', self.repo / 'setup.sh', *args],
                                    env=full_env,
                                    stdout=f,
                                    stdin=slave if tty else subprocess.DEVNULL,
                                    timeout=30,
                                    start_new_session=True).returncode
        os.close(slave)
        return status, out.read_text(), self.log.read_text().splitlines()

    def test_everything_is_asked_before_the_first_module(self) -> None:
        self.script(self.repo / 'modules/vlc/setup.sh', STUB_MODULE + '# ensure_apt_packages\n')
        status, out, log = self.run_setup()
        self.assertEqual(status, 0, out)
        self.assertEqual(log[:4], ['sudo -v', 'git login asks=yes', 'claude login asks=yes', 'codex login asks=yes'])
        self.assertEqual(sorted(log[4:]), sorted(f'{name} run asks=no' for name in MODULES))

    def test_steps_left_are_listed_once_at_the_end(self) -> None:
        _, out, _ = self.run_setup('git', 'codex')
        self.assertEqual(out.count('- same step'), 1)
        self.assertGreater(out.index('- same step'), out.index('==> Done'))

    def test_named_modules_only_log_in_to_what_they_need(self) -> None:
        _, _, log = self.run_setup('vlc', 'codex')
        self.assertEqual(log, ['codex login asks=yes', 'vlc run asks=no', 'codex run asks=no'])

    def test_named_modules_that_use_sudo_ask_first_and_go_on_without_it(self) -> None:
        self.script(self.repo / 'modules/vlc/setup.sh', STUB_MODULE + '# ensure_apt_packages\n')
        for code in ('0', '1'):
            self.log.write_text('')
            _, _, log = self.run_setup('codex', 'vlc', SUDO_EXIT=code)
            self.assertEqual(log, ['sudo -v', 'codex login asks=yes', 'codex run asks=no', 'vlc run asks=no'])

    def test_ctrl_c_skips_one_login_only(self) -> None:
        self.script(self.repo / 'modules/git/setup.sh', STUB_MODULE + '[ "${1:-}" != login ] || kill -INT 0\n')
        status, out, log = self.run_setup('git', 'codex')
        self.assertEqual(status, 0, out)
        self.assertEqual(log, ['git login asks=yes', 'codex login asks=yes', 'git run asks=no', 'codex run asks=no'])

    def test_a_path_is_not_a_module(self) -> None:
        status, out, log = self.run_setup('..')
        self.assertEqual((status, log), (1, []))
        self.assertIn('unknown module: ..', out)

    def test_refused_sudo_stops_before_any_module(self) -> None:
        self.script(self.repo / 'modules/vlc/setup.sh', STUB_MODULE + '# ensure_apt_packages\n')
        status, _, log = self.run_setup(SUDO_EXIT='1')
        self.assertEqual((status, log), (1, ['sudo -v']))

    def test_without_a_terminal_nothing_is_asked(self) -> None:
        _, _, log = self.run_setup('codex', tty=False)
        self.assertEqual(log, ['codex run asks=no'])


if __name__ == '__main__':
    unittest.main()
