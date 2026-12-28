import http.client
import importlib.machinery
import importlib.util
import os
import pathlib
import socket
import tempfile
import threading
import time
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
        self.server = share_page.serve(self.root, 0, '127.0.0.1')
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
        script = share_page.RELOAD.replace('VERSION', answer.headers['ETag'])
        self.assertEqual(body.decode(), '<title>あ</title>' + script)
        self.assertEqual(self.ask('/deck/', 'HEAD')[0].headers['Content-Length'], str(len(body)))

    def test_head_tells_when_the_page_changed(self) -> None:
        before, body = self.ask('/deck/', 'HEAD')
        self.assertEqual(body, b'')
        new = self.page.with_name('new.1')
        new.write_text('b')
        second = self.page.stat().st_mtime
        os.utime(new, (second, second))
        new.replace(self.page)
        after, _ = self.ask('/deck/', 'HEAD')
        self.assertNotEqual(before.headers['ETag'], after.headers['ETag'])

    def test_unchanged_page_is_not_sent_again(self) -> None:
        first, _ = self.ask('/deck/')
        again, body = self.ask('/deck/', **{'If-None-Match': first.headers['ETag']})
        self.assertEqual((again.status, body), (304, b''))

    def test_link_without_the_last_slash_works(self) -> None:
        answer, _ = self.ask('/deck')
        self.assertEqual((answer.status, answer.headers['Location']), (301, '/deck/'))

    def test_nothing_but_the_pages_can_be_read(self) -> None:
        for path in ('/', '/../secret/', '/%2e%2e/secret/', '/deck/index.html', '/deck/new', '/none/', '//deck//..'):
            with self.subTest(path):
                self.assertEqual(self.ask(path)[0].status, 404)

    def test_a_slow_viewer_gets_the_whole_page(self) -> None:
        self.page.write_bytes(b'x' * 24_000_000)
        with mock.patch.object(share_page.Handler, 'timeout', 1):
            with socket.create_connection(('127.0.0.1', self.server.server_port), timeout=5) as conn:
                conn.sendall(b'GET /deck/ HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
                got = 0
                while data := conn.recv(1_000_000):
                    got += len(data)
                    time.sleep(.1)
        self.assertGreater(got, 24_000_000)

    def test_viewers_who_leave_do_not_stop_the_others(self) -> None:
        self.page.write_bytes(b'x' * 24_000_000)
        with mock.patch.object(self.server, 'handle_error') as error:
            for _ in range(5):
                with socket.create_connection(('127.0.0.1', self.server.server_port), timeout=5) as conn:
                    conn.sendall(b'GET /deck/ HTTP/1.1\r\nHost: x\r\n\r\n')
                    conn.recv(1000)
            self.assertGreater(len(self.ask('/deck/')[1]), 24_000_000)
            time.sleep(.2)
        error.assert_not_called()


class PutTest(unittest.TestCase):

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        self.source = self.home / 'a b.html'
        self.page = self.home / share_page.FOLDER / 'deck' / 'index.html'
        self.print = mock.Mock()
        for patch in (mock.patch.dict(os.environ, HOME=tmp.name), mock.patch('builtins.print', self.print),
                      mock.patch.object(share_page.socket, 'gethostname', return_value=share_page.HOSTNAME),
                      mock.patch.object(share_page, 'link', side_effect=lambda name: name)):
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, text: str) -> None:
        self.source.write_text(text)
        self.assertEqual(share_page.main(['put', str(self.source), 'deck']), 0)

    def listed(self) -> list[str]:
        self.print.reset_mock()
        self.assertEqual(share_page.main(['list']), 0)
        return [call.args[0] for call in self.print.call_args_list]

    def test_put_replaces_the_page_and_rm_takes_it_down(self) -> None:
        for text in ('one', 'two'):
            self.put(text)
            self.assertEqual(self.page.read_text(), text)
        self.assertEqual([p.name for p in self.page.parent.iterdir()], ['index.html'])
        self.assertEqual(self.listed(), ['deck'])
        (self.page.parent / 'new.left').touch()
        self.assertEqual(share_page.main(['rm', 'deck']), 0)
        self.assertFalse(self.page.parent.exists())
        self.assertEqual(self.listed(), [])

    def test_half_a_page_does_not_replace_the_whole_one(self) -> None:
        self.put('whole')
        run = share_page.subprocess.run

        def cut(argv: list[str], stdin: object, **kwargs: object) -> object:
            return run(argv, input=b'ha', **kwargs)

        self.source.write_text('half')
        with mock.patch.object(share_page.subprocess, 'run', side_effect=cut), \
                self.assertRaises(share_page.subprocess.CalledProcessError):
            share_page.main(['put', str(self.source), 'deck'])
        self.assertEqual(self.page.read_text(), 'whole')
        self.assertEqual([p.name for p in self.page.parent.iterdir()], ['index.html'])

    def test_strange_names_are_refused(self) -> None:
        with mock.patch.object(share_page, 'on_host') as run, mock.patch('sys.stderr'):
            for name in ('../x', 'a b', '', 'A', '-rf', 'a/b'):
                self.assertEqual(share_page.main(['put', 'x.html', name]), 2)
                self.assertEqual(share_page.main(['rm', name]), 2)
        run.assert_not_called()
