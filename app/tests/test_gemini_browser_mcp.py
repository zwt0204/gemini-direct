import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_mcp import Bridge


class FakeBrowser:
    def __init__(self):
        self.calls = []
        self.closed = False

    def call(self, conversation_id, action, **arguments):
        self.calls.append((conversation_id, action, arguments))
        return {'conversation_id': conversation_id, 'supported': True, 'active': action != 'status',
                'url': arguments.get('url', ''), 'text': 'real page snapshot'}

    def close(self):
        self.closed = True


class BrowserBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bridge = Bridge({'account1': {'base_url': 'http://127.0.0.1:9/openai/v1'}},
                             app_only=True, data_dir=self.temp.name)
        self.browser = FakeBrowser()
        self.bridge.browser = self.browser
        self.state = self.bridge.get_chat_state()
        self.record = self.state.history('create')

    def tearDown(self):
        self.bridge.close()
        self.temp.cleanup()

    def call(self, **arguments):
        return self.bridge.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                  'params': {'name': 'gemini_browser', 'arguments': arguments}})

    def test_browser_is_app_only_and_uses_the_conversation_controller(self):
        legacy = Bridge(self.bridge.accounts)
        self.assertNotIn('gemini_browser', [tool['name'] for tool in legacy.catalog()])
        reply = self.call(conversation_id=self.record['id'], action='open', url='https://example.com/')
        result = reply['result']
        self.assertFalse(result['isError'])
        self.assertEqual(result['structuredContent'], json.loads(result['content'][0]['text']))
        self.assertEqual(self.browser.calls, [(self.record['id'], 'open', {'url': 'https://example.com/'})])
        self.assertIs(self.state.browser, self.browser)

    def test_coordinates_are_numeric_and_bounded(self):
        reply = self.call(conversation_id=self.record['id'], action='click', x=12.5, y=42)
        self.assertFalse(reply['result']['isError'])
        for coordinates in [{'x': True, 'y': 1}, {'x': float('nan'), 'y': 1},
                            {'x': '12', 'y': 1}, {'x': 1281, 'y': 1}, {'x': 1, 'y': -1}]:
            self.assertEqual(self.call(conversation_id=self.record['id'], action='click', **coordinates)['error']['code'], -32602)
    def test_viewport_and_shift_schema_accept_exact_types(self):
        for action, args in [('open', {'url': 'https://example.com', 'width': 480, 'height': 600}), ('resize', {'width': 400, 'height': 500}), ('key', {'key': 'Tab', 'shift': True})]:
            self.assertFalse(self.call(conversation_id=self.record['id'], action=action, **args)['result']['isError'])
        for args in [{'width': True, 'height': 500}, {'width': 480.0, 'height': 500}, {'width': float('nan'), 'height': 500}, {'width': 239, 'height': 500}]:
            self.assertEqual(self.call(conversation_id=self.record['id'], action='resize', **args)['error']['code'], -32602)
        self.assertEqual(self.call(conversation_id=self.record['id'], action='key', key='Tab', shift=1)['error']['code'], -32602)

    def test_unknown_conversation_cannot_launch_a_browser(self):
        reply = self.call(conversation_id=uuid.uuid4().hex, action='open', url='https://example.com/')
        self.assertTrue(reply['result']['isError'])
        self.assertEqual(self.browser.calls, [])

    def test_active_agent_lease_preserves_browser_element_ids(self):
        lease = self.state.store.acquire_job(uuid.uuid4().hex)
        try:
            reply = self.call(conversation_id=self.record['id'], action='read')
            self.assertTrue(reply['result']['isError'])
            self.assertIn('current answer', reply['result']['content'][0]['text'])
            self.assertEqual(self.browser.calls, [])
            self.assertFalse(self.call(conversation_id=self.record['id'], action='status')['result']['isError'])
            self.assertFalse(self.call(conversation_id=self.record['id'], action='screenshot')['result']['isError'])
            for action, args in [('forward', {}), ('input', {'text': 'hello'}), ('key', {'key': 'Enter'}), ('resize', {'width': 480, 'height': 600})]:
                self.assertTrue(self.call(conversation_id=self.record['id'], action=action, **args)['result']['isError'])
        finally:
            self.state.store.release_job(lease)

    def test_bridge_close_releases_browser_processes(self):
        self.bridge.close()
        self.assertTrue(self.browser.closed)
