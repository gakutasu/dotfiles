import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'lib'))
import tampermonkey  # noqa: E402

# The hash function of Tampermonkey 5.5.1 (background.js), with node's sha256.
JS = """
const sha = (s) => require('crypto').createHash('sha256').update(s, 'utf8').digest('hex');
const h = (r) => {
  const s = typeof r;
  if (s === 'object') {
    if (r === null) return sha(`${s}:${r}`);
    return sha((Array.isArray(r) ? r : Object.keys(r).sort().map((k) => r[k])).map(h).join(''));
  }
  return sha(`${s}:${r}`);
};
console.log(h(JSON.parse(require('fs').readFileSync(0, 'utf8'))));
"""


class Tampermonkey(unittest.TestCase):

    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_hash_is_the_one_tampermonkey_calculates(self) -> None:
        for value in (tampermonkey.import_file('// 下書き\n'), {'b': [1, None, False], 'a': {'z': 'x', 'B': ''}}):
            out = subprocess.run(['node', '-e', JS],
                                 input=json.dumps(value),
                                 capture_output=True,
                                 text=True,
                                 check=True)
            self.assertEqual(tampermonkey.content_hash(value), out.stdout.strip())

    def test_profiles_with_user_scripts_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name, value in (('Default', {
                    'location': 1,
                    'user_scripts_enabled': True
            }), ('Profile 1', {
                    'location': 1
            }), ('Profile 2', None)):
                d = pathlib.Path(tmp) / name
                d.mkdir()
                settings = {tampermonkey.EXTENSION: value} if value else {}
                (d / 'Preferences').write_text(json.dumps({'extensions': {'settings': settings}}))
            with mock.patch.object(tampermonkey, 'CHROME', pathlib.Path(tmp)):
                self.assertEqual(tampermonkey.user_scripts_off(), ['Profile 1'])


if __name__ == '__main__':
    unittest.main()
