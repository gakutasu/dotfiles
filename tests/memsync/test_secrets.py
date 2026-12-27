from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'lib'))

from memsync import secrets  # noqa: E402

CASES = {
    'private-key': '-----BEGIN OPENSSH PRIVATE KEY-----',  # pragma: allowlist secret
    'github-token': 'token ghp_' + 'a' * 36,
    'anthropic-key': 'sk-ant-api03-' + 'b' * 30,
    'openai-key': 'sk-proj-' + 'c' * 30,
    'aws-key': 'AKIA' + 'ABCDEFGHIJKLMNOP',
    'slack-token': 'xoxb-1234567890-abcdefghij',
}


class SecretsTest(unittest.TestCase):

    def test_each_kind_is_found_with_its_line(self) -> None:
        for kind, sample in CASES.items():
            self.assertEqual(secrets.scan_text('first line\n' + sample + '\n'), [(2, kind)], kind)

    def test_ordinary_notes_pass(self) -> None:
        text = 'ssh albion (192.168.128.70)\nsk-learn を使う\n-----BEGIN PUBLIC KEY-----\nghp_short\n'
        self.assertEqual(secrets.scan_text(text), [])


if __name__ == '__main__':
    unittest.main()
