import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HOOK = pathlib.Path(__file__).resolve().parent.parent / '.claude' / 'hooks' / 'skill_redirect.py'


class SkillRedirectTest(unittest.TestCase):

    def run_hook(self, skill: str, **data: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith('BASH_GUARD')}
        env.update(data.pop('env', {}))
        payload = {'session_id': 'test-skill-redirect', 'tool_name': 'Skill', 'tool_input': {'skill': skill}, **data}
        with tempfile.TemporaryDirectory() as home:
            done = subprocess.run([sys.executable, str(HOOK)],
                                  input=json.dumps(payload),
                                  capture_output=True,
                                  text=True,
                                  check=True,
                                  env={
                                      **env, 'HOME': home
                                  })
        if not done.stdout:
            return ''
        output = json.loads(done.stdout)['hookSpecificOutput']
        self.assertEqual(output['permissionDecision'], 'deny')
        return output['permissionDecisionReason']

    def test_names_grilling(self) -> None:
        for skill in ('superpowers:brainstorming', 'brainstorming', '/superpowers:brainstorming'):
            self.assertIn('mattpocock-skills:grilling を呼び', self.run_hook(skill))

    def test_other_skills_pass(self) -> None:
        for skill in ('mattpocock-skills:grilling', 'superpowers:systematic-debugging', 'commit'):
            self.assertEqual(self.run_hook(skill), '')

    def test_nobody_to_answer(self) -> None:
        for data in ({'agent_id': 'a1'}, {'env': {'BASH_GUARD_NIGHT': 'locked'}}):
            self.assertIn('グリリングも使わない', self.run_hook('superpowers:brainstorming', **data))


if __name__ == '__main__':
    unittest.main()
