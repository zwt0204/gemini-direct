import unittest
from pathlib import Path
import sys
import os
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_browser import BrowserManager, BrowserError


class Fake:
    def __init__(self):
        self.closed = False
        self.fail = False
    def request(self, data):
        if self.fail:
            raise BrowserError('timeout')
        return {'url': data.get('url', 'http://localhost/'), 'text': 'fixture', 'can_go_back': True, 'can_go_forward': False}
    def close(self):
        self.closed = True


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.created = []
        def factory():
            f = Fake(); self.created.append(f); return f
        self.manager = BrowserManager('/tmp/fixture', factory)
        self.cid = 'a' * 32
    def tearDown(self):
        self.manager.close()
    def test_native_controls_and_strict_arguments(self):
        self.manager.call(self.cid, 'open', url='https://example.com')
        for action, args in [('forward', {}), ('screenshot', {}), ('input', {'text': 'hello'}), ('key', {'key': 'Tab', 'shift': True})]:
            self.assertTrue(self.manager.call(self.cid, action, **args)['active'])
        for action, args in [('input', {'text': 'x'*8001}), ('input', {}), ('key', {'key': 'F12'}), ('key', {'key': 'Tab', 'shift': 1}), ('screenshot', {'text': 'x'}), ('forward', {'url': 'https://example.com'})]:
            with self.assertRaises(BrowserError): self.manager.call(self.cid, action, **args)
    def test_screenshot_requires_existing_session_and_preserves_backend_flags(self):
        with self.assertRaisesRegex(BrowserError, 'Open a browser URL first'):
            self.manager.call(self.cid, 'screenshot')
        self.assertEqual(self.created, [])
        self.manager.call(self.cid, 'open', url='https://example.com')
        result = self.manager.call(self.cid, 'screenshot')
        self.assertIs(result['can_go_back'], True)
        self.assertIs(result['can_go_forward'], False)
    def test_screenshot_failure_preserves_owned_session_until_explicit_close(self):
        from unittest.mock import Mock
        eid = 'f'*32 + ':0'
        session = Mock()
        def request(data):
            if data['action'] == 'screenshot':
                raise BrowserError('transient capture failed')
            if data['action'] in ('type', 'click'):
                self.assertEqual(data['element_id'], eid)
            return {'elements': [{'id': eid}]}
        session.request.side_effect = request
        manager = BrowserManager('/tmp/fixture', lambda: session)
        try:
            manager.call(self.cid, 'open', url='https://example.com')
            self.assertEqual(manager.call(self.cid, 'read')['elements'][0]['id'], eid)
            with self.assertRaisesRegex(BrowserError, 'transient capture failed'):
                manager.call(self.cid, 'screenshot')
            self.assertIs(manager._sessions[self.cid], session)
            session.close.assert_not_called()
            self.assertTrue(manager.call(self.cid, 'status')['active'])
            manager.call(self.cid, 'type', element_id=eid, text='continue')
            manager.call(self.cid, 'click', element_id=eid)
            manager.call(self.cid, 'close')
            session.close.assert_called_once()
            self.assertFalse(manager.call(self.cid, 'status')['active'])
        finally:
            manager.close()
    def test_viewport_dimensions_are_paired_bounded_integers(self):
        self.manager.call(self.cid, 'open', url='https://example.com', width=480, height=600)
        self.assertTrue(self.manager.call(self.cid, 'resize', width=400, height=500)['active'])
        for action, args in [('open', {'url': 'https://example.com', 'width': 480}), ('resize', {}), ('resize', {'width': True, 'height': 500}), ('resize', {'width': float('nan'), 'height': 500}), ('resize', {'width': 239, 'height': 500}), ('resize', {'width': 480, 'height': 901}), ('screenshot', {'width': 480, 'height': 600})]:
            with self.assertRaises(BrowserError): self.manager.call(self.cid, action, **args)
    def test_status_does_not_launch_and_sessions_isolated(self):
        self.assertFalse(self.manager.call(self.cid, 'status')['active'])
        self.assertEqual(self.created, [])
        self.manager.call(self.cid, 'open', url='http://localhost:3000/')
        self.manager.call('b'*32, 'open', url='https://example.com/')
        self.manager.call(self.cid, 'close')
        self.assertTrue(self.created[0].closed)
        self.assertFalse(self.created[1].closed)
        self.assertTrue(self.manager.call('b'*32, 'status')['active'])
    def test_url_and_argument_validation_precedes_launch(self):
        for url in ['file:///etc/passwd', 'javascript:alert(1)', 'data:text/plain,hi', 'https://u:p@example.com', 'http://host:bad', 'https://example.com\n']:
            with self.assertRaises(BrowserError):
                self.manager.call(self.cid, 'open', url=url)
        for cid in ['../x', 'A'*32, 'a'*31]:
            with self.assertRaises(BrowserError):self.manager.call(cid, 'status')
        with self.assertRaises(BrowserError):self.manager.call(self.cid, 'click', x=float('nan'), y=1)
        with self.assertRaises(BrowserError):self.manager.call(self.cid, 'type', element_id='bad', text='x')
        with self.assertRaises(BrowserError):self.manager.call(self.cid, 'scroll', direction='sideways')
        self.assertEqual(self.created, [])
    def test_failure_closes_owned_session_and_read_requires_open(self):
        with self.assertRaises(BrowserError):self.manager.call(self.cid, 'read')
        self.manager.call(self.cid, 'open', url='https://example.com')
        self.created[0].fail = True
        with self.assertRaisesRegex(BrowserError, 'timeout'):self.manager.call(self.cid, 'read')
        self.assertTrue(self.created[0].closed)
        self.assertFalse(self.manager.call(self.cid, 'status')['active'])


class TransportLifecycleTests(unittest.TestCase):
    def make_transport(self):
        import io
        from unittest.mock import Mock, patch
        from gemini_browser import _Transport
        process = Mock()
        process.stdin = io.StringIO()
        process.stdout = io.StringIO('')
        with patch('gemini_browser.subprocess.check_output', return_value='C:\\fixture.ps1'), patch('gemini_browser.subprocess.Popen', return_value=process):
            transport = _Transport()
        return transport, process

    def test_timeout_kills_reaps_and_disposes_streams(self):
        import queue
        import subprocess
        from unittest.mock import Mock
        transport, process = self.make_transport()
        transport.lines = Mock()
        transport.lines.get.side_effect = queue.Empty
        transport.lines.get_nowait.side_effect = queue.Empty
        with self.assertRaisesRegex(BrowserError, 'timed out'):
            transport.request({'action': 'read'})
        process.wait.side_effect = [subprocess.TimeoutExpired('fixture', 8), 0]
        transport.close()
        self.assertEqual(process.wait.call_count, 2)
        process.kill.assert_called_once()
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        transport.close()
        process.kill.assert_called_once()

    def test_eof_is_failure_and_normal_close_reaps(self):
        transport, process = self.make_transport()
        with self.assertRaisesRegex(BrowserError, 'stopped unexpectedly'):
            transport.request({'action': 'read'})
        transport.close()
        process.wait.assert_called_once_with(timeout=8)
        process.kill.assert_not_called()
        self.assertTrue(process.stdout.closed)

    def test_cleanup_failure_preserves_original_operation_error(self):
        from unittest.mock import Mock
        session = Mock()
        session.request.side_effect = BrowserError('original operation failed')
        session.close.side_effect = RuntimeError('cleanup failed')
        manager = BrowserManager('/tmp/fixture', lambda: session)
        with self.assertRaisesRegex(BrowserError, 'original operation failed'):
            manager.call('a'*32, 'open', url='http://localhost/')
        self.assertFalse(manager.call('a'*32, 'status')['active'])

    def test_profile_cleanup_failure_is_visible_and_streams_close(self):
        import queue
        transport, process = self.make_transport()
        transport._reader.join(timeout=1)
        transport.lines = queue.Queue()
        transport.lines.put('{"cleanup_error":"Owned temporary browser profile could not be removed"}')
        with self.assertRaisesRegex(BrowserError, 'profile could not be removed'):
            transport.close()
        process.wait.assert_called_once_with(timeout=8)
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)

    def test_manager_closes_other_sessions_when_profile_cleanup_fails(self):
        from unittest.mock import Mock
        first, second = Mock(), Mock()
        first.request.return_value = second.request.return_value = {}
        first.close.side_effect = BrowserError('profile cleanup failed')
        sessions = iter([first, second])
        manager = BrowserManager('/tmp/fixture', lambda: next(sessions))
        manager.call('a'*32, 'open', url='http://localhost/')
        manager.call('b'*32, 'open', url='http://localhost/')
        with self.assertRaisesRegex(BrowserError, 'profile cleanup failed'):
            manager.close()
        second.close.assert_called_once()
        self.assertFalse(manager.call('b'*32, 'status')['active'])


@unittest.skipUnless(os.environ.get('GEMINI_BROWSER_NATIVE_TESTS') == '1', 'Opt in to isolated Windows Chrome integration')
class NativeBrowserTests(unittest.TestCase):
    def test_real_history_input_and_screenshot_preserve_element_ids(self):
        import threading
        import uuid
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        class Page(BaseHTTPRequestHandler):
            count = 0
            def log_message(self, *args): pass
            def handle(self):
                try: super().handle()
                except ConnectionResetError: pass  # Chrome may abandon speculative connections on close.
            def do_GET(self):
                Page.count += 1
                body = f'<title>{self.path}:{Page.count}</title><input aria-label="Note" onkeydown="if(event.key===\'Enter\')document.title=\'entered:\'+this.value"><button onclick="document.title=\'clicked\'">Apply</button><script>document.title+=":width:"+innerWidth;onresize=()=>document.title="width:"+innerWidth</script>'.encode()
                self.send_response(200); self.send_header('Content-Type', 'text/html'); self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        manager = BrowserManager('/tmp/native-browser-test')
        sessions = []
        cid = uuid.uuid4().hex
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            first = manager.call(cid, 'open', url=base+'/one', width=480, height=600)
            sessions = list(manager._sessions.values())
            self.assertIn(':width:480', first['title'])
            self.assertEqual(first['screenshot']['width'], 480)
            self.assertEqual(first['screenshot']['height'], 600)
            self.assertFalse(first['can_go_forward'])
            unchanged = manager.call(cid, 'input', text='body typing has no editable target')
            self.assertEqual(unchanged['title'], first['title'])
            self.assertTrue(manager.call(cid, 'status')['active'])
            blank = manager.call(cid, 'back')
            self.assertEqual(blank['url'], 'about:blank')
            self.assertFalse(blank['can_go_back']); self.assertTrue(blank['can_go_forward'])
            self.assertEqual(manager.call(cid, 'forward')['url'], base+'/one')
            second = manager.call(cid, 'open', url=base+'/two')
            self.assertTrue(second['can_go_back']); self.assertFalse(second['can_go_forward'])
            back = manager.call(cid, 'back')
            self.assertEqual(back['url'], base+'/one'); self.assertTrue(back['can_go_forward'])
            forward = manager.call(cid, 'forward')
            self.assertEqual(forward['url'], base+'/two'); self.assertFalse(forward['can_go_forward'])
            reload = manager.call(cid, 'reload')
            self.assertNotEqual(reload['title'], forward['title'])
            eid = next(e['id'] for e in reload['elements'] if e['tag']=='input')
            resized = manager.call(cid, 'resize', width=400, height=500)
            self.assertEqual(resized['title'], 'width:400')
            self.assertEqual(resized['screenshot']['width'], 400)
            self.assertEqual(resized['screenshot']['height'], 500)
            self.assertNotIn('elements', resized)
            shot = manager.call(cid, 'screenshot')
            self.assertIn('screenshot', shot); self.assertNotIn('elements', shot); self.assertNotIn('text', shot)
            manager.call(cid, 'type', element_id=eid, text='start')
            manager.call(cid, 'input', text=' finish')
            self.assertEqual(manager.call(cid, 'key', key='Enter')['title'], 'entered:start finish')
            current = manager.call(cid, 'read')
            bid = next(e['id'] for e in current['elements'] if e['tag']=='button')
            manager.call(cid, 'screenshot')
            self.assertEqual(manager.call(cid, 'click', element_id=bid)['title'], 'clicked')
        finally:
            try: manager.close()
            finally: server.shutdown(); server.server_close()
            self.assertEqual(manager._sessions, {})
            self.assertTrue(all(s.process.poll() is not None for s in sessions))

if __name__ == '__main__': unittest.main()
