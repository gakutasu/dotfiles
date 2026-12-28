import http.client
import importlib.machinery
import importlib.util
import os
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / '.local' / 'bin' / 'share-page'
loader = importlib.machinery.SourceFileLoader('share_page', str(SCRIPT))
share_page = importlib.util.module_from_spec(importlib.util.spec_from_loader('share_page', loader))
loader.exec_module(share_page)


class ServeTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / 'pages'
        self.page = self.root / 'deck' / 'index.html'
        self.page.parent.mkdir(parents=True)
        self.page.write_text('<title>あ</title>')
        (self.root.parent / 'secret').mkdir()
        (self.root.parent / 'secret' / 'index.html').write_text('secret')
        self.server = share_page.serve(self.root, 0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        quiet = mock.patch.object(share_page.Handler, 'log_message')
        quiet.start()
        self.addCleanup(quiet.stop)

    def ask(self, path: str, method: str = 'GET', **headers: str) -> tuple[http.client.HTTPResponse, bytes]:
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, headers=headers)
        answer = conn.getresponse()
        return answer, answer.read()

    def test_page_comes_with_the_reload_script(self) -> None:
        answer, body = self.ask('/deck/')
        self.assertEqual(answer.status, 200)
        self.assertEqual(body, '<title>あ</title>'.encode() + share_page.RELOAD)

    def test_head_tells_when_the_page_changed(self) -> None:
        before, body = self.ask('/deck/', 'HEAD')
        self.assertEqual(body, b'')
        os.utime(self.page, (1, 1))
        after, _ = self.ask('/deck/', 'HEAD')
        self.assertNotEqual(before.headers['Last-Modified'], after.headers['Last-Modified'])

    def test_unchanged_page_is_not_sent_again(self) -> None:
        first, _ = self.ask('/deck/')
        again, body = self.ask('/deck/', **{'If-Modified-Since': first.headers['Last-Modified']})
        self.assertEqual((again.status, body), (304, b''))

    def test_link_without_the_last_slash_works(self) -> None:
        answer, _ = self.ask('/deck')
        self.assertEqual((answer.status, answer.headers['Location']), (301, '/deck/'))

    def test_nothing_but_the_pages_can_be_read(self) -> None:
        for path in ('/', '/../secret/', '/%2e%2e/secret/', '/deck/index.html', '/deck/new', '/none/', '//deck//..'):
            with self.subTest(path):
                self.assertEqual(self.ask(path)[0].status, 404)


class PutTest(unittest.TestCase):

    def test_put_replaces_the_page_and_rm_takes_it_down(self) -> None:
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, HOME=home), \
                mock.patch.object(share_page.socket, 'gethostname', return_value=share_page.HOSTNAME), \
                mock.patch.object(share_page, 'link', return_value='link'), mock.patch('builtins.print'):
            source = pathlib.Path(home) / 'a b.html'
            page = pathlib.Path(home) / '.local/share/share-page/deck/index.html'
            for text in ('one', 'two'):
                source.write_text(text)
                self.assertEqual(share_page.main(['put', str(source), 'deck']), 0)
                self.assertEqual(page.read_text(), text)
            self.assertEqual(share_page.main(['rm', 'deck']), 0)
            self.assertFalse(page.parent.exists())

    def test_strange_names_are_refused(self) -> None:
        with mock.patch.object(share_page, 'on_host') as run, mock.patch('sys.stderr'):
            for name in ('../x', 'a b', '', 'A', '-rf', 'a/b'):
                self.assertEqual(share_page.main(['put', 'x.html', name]), 2)
                self.assertEqual(share_page.main(['rm', name]), 2)
        run.assert_not_called()
