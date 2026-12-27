import os
import pathlib
import subprocess
import tempfile
import unittest

ALIAS = pathlib.Path(__file__).resolve().parent.parent / 'ros2_alias.sh'


class LastWorkspaceTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        self.state = self.home / '.local/state/ros_ws'
        for name in ('ros', 'first ws', 'second'):
            pkg = self.home / name / 'src/pkg'
            pkg.mkdir(parents=True)
            (pkg / 'package.xml').touch()
            (self.home / name / 'install').mkdir()
            (self.home / name / 'install/setup.bash').write_text(f'export LOADED="{name}"\n')

    def run_bash(self, command: str, interactive: bool = True, fstype: str = 'ext4') -> list[str]:
        env = {'HOME': str(self.home), 'PATH': os.environ['PATH'], 'TERM': 'dumb'}
        script = f'findmnt() {{ echo {fstype}; }}; source "{ALIAS}"; {command}'
        flags = ['--norc', '--noprofile', '-ic' if interactive else '-c']
        result = subprocess.run(['bash', *flags, script],
                                env=env,
                                capture_output=True,
                                text=True,
                                start_new_session=True,
                                timeout=30)
        return result.stdout.splitlines()

    def loaded(self) -> str:
        return self.run_bash('echo "$LOADED"')[-1]

    def test_new_terminal_loads_the_last_workspace(self) -> None:
        self.assertEqual(self.loaded(), 'ros')
        for name in ('first ws', 'second'):
            self.run_bash(f'cd "{self.home}/{name}/src/pkg" && rossource')
            self.assertEqual(self.loaded(), name)

    def test_removed_workspace_falls_back(self) -> None:
        self.state.parent.mkdir(parents=True)
        self.state.write_text(f'{self.home}/gone\n')
        self.assertEqual(self.loaded(), 'ros')

    def test_scripts_and_sshfs_are_not_remembered(self) -> None:
        command = f'cd "{self.home}/second" && rossource'
        self.assertIn('Sourced', self.run_bash(command, interactive=False)[-1])
        self.assertFalse(self.state.exists())
        self.assertIn('Sourced', self.run_bash(command, fstype='fuse.sshfs')[-1])
        self.assertFalse(self.state.exists())


if __name__ == '__main__':
    unittest.main()
