import concurrent.futures
import json
import pathlib
import re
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


# A page with one notification and copies of the body, whose daemon answers each request after the given time.
TWICE = """<!DOCTYPE html><html><head><script>
const answers = %s, seen = [];
const GM_xmlhttpRequest = (o) => {
  const [ms, state] = answers.shift() || [];
  if (state) setTimeout(() => o.onload({ status: 200, responseText: JSON.stringify(
    { targets: { 'a/b#1': { state } }, notifs: {}, pc: { dev: true }, script: 'x' }) }), ms);
};
console.warn = (text) => seen.push(text);
</script></head><body><ul><li class="notifications-list-item">
<a class="notification-list-item-link" href="https://github.com/a/b/pull/1"><p>a/b #1</p></a></li></ul>%s<script>
%s
setTimeout(() => { document.title = [document.querySelectorAll('.chb').length, seen.length].join(); }, 1500);
</script></body></html>"""
BODY = tampermonkey.SOURCE.with_name('claude-handoff-open.js')
# GitHub draws the row anew 60 times in a row.
REDRAW = """let left = 60;
const draw = () => {
  document.querySelector('.claude-handoff-btn')?.remove();
  if (left--) setTimeout(draw, 5);
};
setTimeout(draw, 400);"""
# A slow page: 60 ms pass between any two looks at the clock.
SLOW = 'let clock = 0; performance.now = () => { clock += 60; return clock; };'


class InstalledTwice(unittest.TestCase):

    @unittest.skipUnless(shutil.which('google-chrome'), 'needs google-chrome')
    def test_one_copy_gives_way(self) -> None:
        body = BODY.read_text()
        # A copy from before the guard.
        old = re.sub(r"contested\((target|'page')\)", 'false', body)
        self.assertNotEqual(old, body)
        same, other = [[100, 'ready'], [300, 'ready']], [[100, 'ready'], [300, 'waiting']]
        cases = [('one', [body], same, '1,0'), ('redrawn', [body], same, '1,0', REDRAW),
                 ('slow', [body, body], other, '1,1', SLOW)]
        cases += [(f'{name} {i}', copies, answers, '1,1')
                  for name, copies in (('both', [body, body]), ('old first', [old, body]), ('old last', [body, old]))
                  for i, answers in enumerate((same, same[::-1], other))]

        def title(copies: list[str], answers: list, _: str, extra: str = '') -> str:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                page = pathlib.Path(tmp) / 'page.html'
                page.write_text(TWICE % (json.dumps(answers), ''.join(f'<script>{c}</script>' for c in copies), extra))
                try:
                    out = subprocess.run([
                        'google-chrome', '--headless=new', '--disable-gpu', '--no-first-run',
                        f'--user-data-dir={tmp}/profile', '--virtual-time-budget=3000', '--dump-dom', page.as_uri()
                    ], capture_output=True, text=True, timeout=10).stdout  # yapf: disable
                except subprocess.TimeoutExpired:
                    return 'hung'
            return re.search('<title>(.*?)</title>', out)[1]

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            titles = list(pool.map(lambda c: title(*c[1:]), cases))
        self.assertEqual({c[0]: t for c, t in zip(cases, titles)}, {c[0]: c[3] for c in cases})

    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_session_is_moved_once(self) -> None:
        run = """
        const body = require('fs').readFileSync(process.argv[1], 'utf8');
        const asked = [], waiting = [], el = { style: {}, dataset: {}, appendChild() {}, remove() {} };
        const page = { documentElement: el, body: el, createElement: () => ({ ...el }) };
        const tab = { hostname: 'claude.ai', pathname: '/code/session_a1' };
        for (let i = 0; i < 2; i += 1) {
          new Function('GM_xmlhttpRequest', 'location', 'document', body)(
            (o) => { asked.push(o.url.split('47613')[1]); waiting.push(o); }, tab, page);
        }
        while (waiting.length) waiting.shift().onload({ status: 200, responseText: '{"ok":false}' });
        console.log(asked.join());
        """
        out = subprocess.run(['node', '-e', run, str(BODY)], capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), '/has?id=session_a1,/open?id=session_a1')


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
