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

# The loader in a page: replies and time are given, and what it did is printed.
LOADER = """
const vm = require('vm');
const { source, host, replies, now } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = { asked: 0, ran: [], left: [], waits: 0, outside: 'none' };
const timers = [];
const page = vm.createContext({ out, console });
page.window = page;
const known = Object.getOwnPropertyNames(page);
const GM_xmlhttpRequest = (o) => {
  if (!o.url.endsWith('/claude-handoff-open.js')) { out.outside = o.url; return; }
  out.asked += 1;
  const r = replies.shift();
  if (r === undefined) return;
  if (r === null) o.onerror(); else o.onload({ status: 200, responseText: r });
};
const GM_addElement = (parent, tag, { textContent }) => {
  try { vm.runInContext(textContent, page); } catch (e) { /* the page's console */ }
  return { remove() {} };
};
new Function('GM_xmlhttpRequest', 'GM_addElement', 'unsafeWindow', 'document', 'location', 'performance', 'window',
  'setTimeout', source)(GM_xmlhttpRequest, GM_addElement, page, { head: {} }, { hostname: host },
  { now: () => now }, { close: () => out.ran.push('close') }, (f) => timers.push(f));
while (timers.length && out.waits < 20) { out.waits += 1; timers.shift()(); }
out.left = Object.getOwnPropertyNames(page).filter((n) => !known.includes(n));
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which('node'), 'needs node')
class Loader(unittest.TestCase):

    def load(self, *replies: str | None, host: str = 'github.com', now: int = 0) -> dict:
        given = {'source': tampermonkey.userscript(), 'host': host, 'replies': replies, 'now': now}
        out = subprocess.run(['node', '-e', LOADER],
                             input=json.dumps(given),
                             capture_output=True,
                             text=True,
                             check=True)
        return json.loads(out.stdout)

    def test_runs_the_body_and_leaves_nothing(self) -> None:
        out = self.load("out.ran.push('a'); close();")
        self.assertEqual((out['ran'], out['left'], out['asked']), (['a', 'close'], [], 1))

    def test_newer_body_takes_over(self) -> None:
        out = self.load("out.ran.push('a'); restart();", "out.ran.push('b');")
        self.assertEqual((out['ran'], out['asked']), (['a', 'b'], 2))

    def test_broken_body_and_absent_daemon_are_tried_again(self) -> None:
        for bad in (None, 'const = ;', 'throw 1;'):
            out = self.load(bad, bad, "out.ran.push('a');")
            self.assertEqual((out['ran'], out['left'], out['asked'], out['waits']), (['a'], [], 3, 2), bad)

    def test_claude_tab_in_use_is_left_alone(self) -> None:
        self.assertEqual(self.load(None, "out.ran.push('a');", host='claude.ai', now=1000)['ran'], ['a'])
        self.assertEqual(self.load(None, "out.ran.push('a');", host='claude.ai', now=60000)['asked'], 1)

    def test_page_reaches_only_the_daemon(self) -> None:
        ask = "GM_xmlhttpRequest({ url: '%s' });"
        self.assertEqual(self.load(ask % 'http://127.0.0.1:47613/status')['outside'], 'http://127.0.0.1:47613/status')
        for url in ('http://127.0.0.1:8080/x', 'http://127.0.0.1:476130/x', 'https://example.com/'):
            self.assertEqual(self.load(ask % url)['outside'], 'none')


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
