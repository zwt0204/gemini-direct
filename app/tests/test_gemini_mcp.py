import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


BRIDGE = Path(__file__).resolve().parents[1] / 'gemini_mcp.py'


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.bridge_path = BRIDGE
        self.reply = {'choices': [{'message': {'content': '你好 Gemini'}}]}
        self.status = 200
        self.truncated = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                owner.requests.append(('GET', self.path, None))
                self.send_response(owner.status)
                self.end_headers()
                self.wfile.write(json.dumps({'data': [{'id': 'gemini-auto'}]}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.requests.append(('POST', self.path, body))
                self.send_response(owner.status)
                if owner.truncated:
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.end_headers()
                    self.wfile.write(b'100\r\npartial-secret-body')
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.end_headers()
                payload = owner.reply
                self.wfile.write(payload if isinstance(payload, bytes) else json.dumps(payload).encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.temp = tempfile.TemporaryDirectory()
        self.config = Path(self.temp.name) / 'accounts.json'
        root = f'http://127.0.0.1:{self.server.server_port}'
        self.config.write_text(json.dumps({'accounts': {
            'account1': {'label': '账号一', 'base_url': root + '/openai/v1'},
            'account2': {'label': '账号二', 'base_url': root + '/second/v1'},
        }}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def exchange(self, *messages, app_only=False):
        completed = subprocess.run(
            [sys.executable, '-u', str(self.bridge_path), '--config', str(self.config)] + (['--app-only'] if app_only else []),
            input=''.join((m if isinstance(m, str) else json.dumps(m, ensure_ascii=False)) + '\n' for m in messages),
            capture_output=True, text=True, encoding='utf-8', timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, '')
        return [json.loads(line) for line in completed.stdout.splitlines()]

    def call(self, name, arguments=None):
        return self.exchange({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                              'params': {'name': name, 'arguments': arguments or {}}})[0]['result']

    def app_fixture(self):
        self.bridge_path = Path(self.temp.name) / 'gemini_mcp.py'
        self.bridge_path.write_text(BRIDGE.read_text(), encoding='utf-8')
        self.html = Path(self.temp.name) / 'gemini-chat.html'
        self.html.write_text('<html>Gemini 测试</html>', encoding='utf-8')

    def project_fixture(self):
        self.app_fixture()
        (Path(self.temp.name) / 'gemini_project.py').write_text('''
from pathlib import Path
class ProjectError(Exception):
    pass
class ProjectManager:
    def __init__(self, accounts):
        self.accounts = accounts
    def open_project(self, path):
        return {'id': 'project', 'name': 'demo', 'path': path,
                'display_path': path, 'runtime': 'WSL', 'files': []}
    def read_file(self, project_id, path):
        if path == '.env':
            raise ProjectError('Credentials cannot be previewed.')
        return {'path': path, 'content': project_id, 'truncated': False}
    def list_files(self, project_id, path='.'):
        return {'path': path, 'files': [{'path': path + '/a.txt', 'name': 'a.txt', 'directory': False}]}
    def start(self, project_id, prompt, account='account1', model='gemini-auto', session_id=''):
        return {'id': 'task', 'status': 'running', 'session_id': session_id,
                'project_id': project_id, 'prompt': prompt, 'account': account, 'model': model}
    def status(self, task_id, after='0'):
        return {'id': task_id, 'status': 'succeeded', 'session_id': 'session',
                'cursor': after, 'events': [], 'answer': 'done', 'error': '', 'changes': []}
    def cancel(self, task_id):
        result = self.status(task_id)
        result['status'] = 'cancelled'
        return result
    def close(self):
        Path(__file__).with_name('controller-closed').write_text('closed')
''', encoding='utf-8')
        (Path(self.temp.name) / 'gemini_chat_state.py').write_text('''
from pathlib import Path
from contextlib import contextmanager
class ChatError(Exception):
    pass
class HistoryError(Exception):
    pass
class ChatState:
    def __init__(self, accounts, projects, data_dir=None):
        self.projects = projects
    @contextmanager
    def legacy_lease(self):
        Path(__file__).with_name('legacy-lease-used').write_text('used')
        yield
    def start_legacy_project(self, *args, **kwargs):
        Path(__file__).with_name('legacy-project-started').write_text('used')
        return self.projects.start(*args, **kwargs)
    def close(self):
        Path(__file__).with_name('chat-state-closed').write_text('closed')
''', encoding='utf-8')

    def chat_state_fixture(self):
        self.project_fixture()
        (Path(self.temp.name) / 'gemini_chat_state.py').write_text('''
from pathlib import Path
from contextlib import contextmanager
import json
class ChatError(Exception):
    pass
class HistoryError(Exception):
    pass
class ChatState:
    def __init__(self, accounts, projects, data_dir=None):
        self.projects = projects
        self.busy = False
    def is_busy(self):
        return self.busy
    @contextmanager
    def legacy_lease(self):
        if self.busy:
            raise ChatError('A turn is running.')
        Path(__file__).with_name('legacy-lease-used').write_text('used')
        self.busy = True
        try:
            yield
        finally:
            self.busy = False
    def start_legacy_project(self, *args, **kwargs):
        if self.busy:
            raise ChatError('A turn is running.')
        Path(__file__).with_name('legacy-project-started').write_text('used')
        return self.projects.start(*args, **kwargs)
    def history(self, action, conversation_id='', title='', data=''):
        if conversation_id == 'missing':
            raise ChatError('Conversation does not exist.')
        if action == 'list':
            return {'conversations': []}
        if action == 'delete':
            return {'id': conversation_id, 'deleted': True}
        return {'id': conversation_id or 'conversation', 'title': title or 'New chat',
                'turns': [], 'action': action, 'settings': json.loads(data or '{}')}
    def start(self, conversation_id, prompt, attachments='[]', replace_turn=''):
        self.busy = True
        return {'id': 'chat-task', 'status': 'running', 'conversation_id': conversation_id,
                'turn_id': replace_turn or 'turn', 'question': prompt, 'attachments': json.loads(attachments)}
    def status(self, task_id, after='0'):
        self.busy = False
        return {'id': task_id, 'status': 'succeeded', 'conversation_id': 'conversation',
                'turn_id': 'turn', 'cursor': after, 'events': [], 'answer': 'done'}
    def cancel(self, task_id):
        result = self.status(task_id)
        result['status'] = 'cancelled'
        return result
    def close(self):
        Path(__file__).with_name('chat-state-closed').write_text('closed')
''', encoding='utf-8')
        (Path(self.temp.name) / 'gemini_picker.py').write_text(
            "class PickerError(Exception):\n    pass\ndef pick_project_path():\n    return {'supported': True, 'cancelled': True}\n", encoding='utf-8')

    def test_newchat_dispatch_and_legacy_inference_gate(self):
        self.chat_state_fixture()
        calls = [
            ('gemini_history', {'action': 'list'}),
            ('gemini_history', {'action': 'create', 'data': '{"model":"gemini-auto"}'}),
            ('gemini_history', {'action': 'rename', 'conversation_id': 'conversation', 'title': '新标题'}),
            ('gemini_project_list', {'project_id': 'project', 'path': 'src'}),
            ('gemini_project_pick', {}),
            ('gemini_turn_start', {'conversation_id': 'conversation', 'prompt': '最新问题',
                                   'attachments': '[{"name":"a.txt","mime":"text/plain","content":"context"}]',
                                   'replace_turn': 'previous-turn'}),
            ('gemini_task_start', {'project_id': 'project', 'prompt': 'duplicate'}),
            ('gemini_chat', {'prompt': 'duplicate'}),
            ('gemini_turn_status', {'task_id': 'chat-task', 'after': '7'}),
            ('gemini_turn_cancel', {'task_id': 'chat-task'}),
            ('gemini_history', {'action': 'get', 'conversation_id': 'missing'}),
        ]
        replies = self.exchange(*[
            {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call',
             'params': {'name': name, 'arguments': arguments}}
            for i, (name, arguments) in enumerate(calls, 1)], app_only=True)
        for i in (0, 1, 2, 3, 4, 5, 8, 9):
            self.assertIn('result', replies[i], json.dumps(replies[i]))
            result = replies[i]['result']
            self.assertFalse(result['isError'], result)
            self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        self.assertEqual(replies[2]['result']['structuredContent']['title'], '新标题')
        self.assertEqual(replies[3]['result']['structuredContent']['files'][0]['path'], 'src/a.txt')
        self.assertTrue(replies[4]['result']['structuredContent']['cancelled'])
        self.assertEqual(replies[5]['result']['structuredContent']['question'], '最新问题')
        self.assertEqual(replies[5]['result']['structuredContent']['turn_id'], 'previous-turn')
        for i in (6, 7, 10):
            self.assertTrue(replies[i]['result']['isError'], replies[i])
        self.assertEqual(replies[8]['result']['structuredContent']['cursor'], '7')
        self.assertEqual(replies[9]['result']['structuredContent']['status'], 'cancelled')
        self.assertTrue((Path(self.temp.name) / 'chat-state-closed').exists())
        self.assertTrue((Path(self.temp.name) / 'controller-closed').exists())
        self.assertEqual(self.requests, [])

    def test_fresh_app_legacy_inference_uses_shared_leases(self):
        self.chat_state_fixture()
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
             'params': {'name': 'gemini_chat', 'arguments': {'prompt': 'legacy'}}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
             'params': {'name': 'gemini_task_start', 'arguments': {'project_id': 'project', 'prompt': 'legacy task'}}},
            app_only=True)
        self.assertFalse(replies[0]['result']['isError'], replies[0])
        self.assertFalse(replies[1]['result']['isError'], replies[1])
        self.assertTrue((Path(self.temp.name) / 'legacy-lease-used').exists())
        self.assertTrue((Path(self.temp.name) / 'legacy-project-started').exists())
        self.assertEqual(replies[0]['result']['content'][0]['text'], '你好 Gemini')
        self.assertEqual(replies[1]['result']['structuredContent']['session_id'], '')

    def test_newchat_schemas_and_legacy_visibility(self):
        calls = [
            ('gemini_history', {'action': 'unknown'}),
            ('gemini_history', {'action': 'create', 'data': {}}),
            ('gemini_turn_start', {'prompt': 'question'}),
            ('gemini_turn_status', {'task_id': 'task', 'after': 1}),
            ('gemini_turn_cancel', {}),
            ('gemini_project_list', {'path': 'src'}),
            ('gemini_project_pick', {'extra': 'x'}),
        ]
        replies = self.exchange(*[
            {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call',
             'params': {'name': name, 'arguments': arguments}}
            for i, (name, arguments) in enumerate(calls, 1)], app_only=True)
        self.assertTrue(all(reply.get('error', {}).get('code') == -32602 for reply in replies))
        legacy = self.exchange({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                'params': {'name': 'gemini_history', 'arguments': {'action': 'list'}}})[0]
        self.assertEqual(legacy['error']['code'], -32602)

    def test_project_tool_dispatch_defaults_and_shutdown_without_inference(self):
        self.project_fixture()
        calls = [
            ('gemini_project_open', {'path': 'D:\\demo'}),
            ('gemini_project_file', {'project_id': 'project', 'path': 'README.md'}),
            ('gemini_task_start', {'project_id': 'project', 'prompt': 'run tests'}),
            ('gemini_task_start', {'project_id': 'project', 'prompt': 'continue',
                                   'account': 'account2', 'model': 'custom', 'session_id': 'session'}),
            ('gemini_task_status', {'task_id': 'task', 'after': '9'}),
            ('gemini_task_cancel', {'task_id': 'task'}),
            ('gemini_project_file', {'project_id': 'project', 'path': '.env'}),
        ]
        replies = self.exchange(*[
            {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call',
             'params': {'name': name, 'arguments': arguments}}
            for i, (name, arguments) in enumerate(calls, 1)], app_only=True)
        for reply in replies[:-1]:
            self.assertIn('result', reply, 'Project tool must dispatch: ' + json.dumps(reply))
            result = reply['result']
            self.assertFalse(result['isError'])
            self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        self.assertEqual(replies[0]['result']['structuredContent']['display_path'], 'D:\\demo')
        self.assertEqual(replies[1]['result']['structuredContent']['content'], 'project')
        self.assertEqual(replies[2]['result']['structuredContent']['account'], 'account1')
        self.assertEqual(replies[2]['result']['structuredContent']['model'], 'gemini-auto')
        self.assertEqual(replies[3]['result']['structuredContent']['session_id'], 'session')
        self.assertEqual(replies[3]['result']['structuredContent']['account'], 'account2')
        self.assertEqual(replies[4]['result']['structuredContent']['cursor'], '9')
        self.assertEqual(replies[5]['result']['structuredContent']['status'], 'cancelled')
        self.assertTrue(replies[6]['result']['isError'])
        self.assertEqual(replies[6]['result']['content'][0]['text'], 'Credentials cannot be previewed.')
        self.assertTrue((Path(self.temp.name) / 'controller-closed').exists())
        self.assertEqual(self.requests, [])

    def test_project_schemas_reject_missing_and_invalid_arguments(self):
        self.project_fixture()
        calls = [
            ('gemini_project_open', {}),
            ('gemini_project_open', {'path': '  '}),
            ('gemini_project_file', {'project_id': 'project'}),
            ('gemini_task_start', {'prompt': 'run tests'}),
            ('gemini_task_start', {'project_id': 'project', 'prompt': 'task', 'account': 'unknown'}),
            ('gemini_task_status', {'task_id': 'task', 'after': 3}),
            ('gemini_task_cancel', {'task_id': 'task', 'extra': 'x'}),
        ]
        replies = self.exchange(*[
            {'jsonrpc': '2.0', 'id': i, 'method': 'tools/call',
             'params': {'name': name, 'arguments': arguments}}
            for i, (name, arguments) in enumerate(calls, 1)], app_only=True)
        self.assertTrue(all(reply.get('error', {}).get('code') == -32602 for reply in replies))
        self.assertFalse((Path(self.temp.name) / 'controller-closed').exists())
        self.assertEqual(self.requests, [])

    def test_app_catalog_initialize_and_open_without_inference(self):
        self.app_fixture()
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'gemini_open', 'arguments': {}}},
            app_only=True)
        self.assertEqual(replies[0]['result']['serverInfo']['name'], 'gemini_direct')
        self.assertEqual(replies[0]['result']['capabilities'], {'tools': {}, 'resources': {}})
        tools = {tool['name']: tool for tool in replies[1]['result']['tools']}
        self.assertEqual(set(tools), {'gemini_open', 'gemini_chat', 'gemini_models', 'gemini_list_accounts',
                                     'gemini_project_open', 'gemini_project_file', 'gemini_task_start',
                                     'gemini_task_status', 'gemini_task_cancel', 'gemini_project_list',
                                     'gemini_project_pick', 'gemini_project_git', 'gemini_history', 'gemini_turn_start',
                                     'gemini_turn_status', 'gemini_turn_cancel', 'gemini_browser'})
        for tool in tools.values():
            self.assertEqual(tool['_meta']['ui']['visibility'], ['app'])
        opener = tools['gemini_open']
        self.assertEqual(opener['_meta']['ui']['resourceUri'], 'ui://gemini-direct/chat.html')
        self.assertEqual(opener['_meta']['com.google.antigravity/ui']['entrypoints'],
                         [{'type': 'global', 'title': 'Gemini Direct'}])
        self.assertEqual(opener['inputSchema'], {'type': 'object', 'properties': {}, 'additionalProperties': False})
        self.assertFalse(replies[2]['result']['isError'])
        self.assertEqual(replies[2]['result']['structuredContent'], {'account': 'account1', 'model': 'gemini-auto'})
        self.assertEqual(self.requests, [])

    def test_app_resource_catalog_and_html(self):
        self.app_fixture()
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'resources/list'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'resources/templates/list'},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'resources/read', 'params': {'uri': 'ui://gemini-direct/chat.html'}},
            app_only=True)
        resource = {'uri': 'ui://gemini-direct/chat.html', 'name': 'Gemini Direct', 'mimeType': 'text/html;profile=mcp-app'}
        self.assertEqual(replies[0]['result'], {'resources': [resource]})
        self.assertEqual(replies[1]['result'], {'resourceTemplates': []})
        content = replies[2]['result']['contents'][0]
        self.assertEqual(content['uri'], resource['uri'])
        self.assertEqual(content['mimeType'], resource['mimeType'])
        self.assertEqual(content['text'], '<html>Gemini 测试</html>')
        self.assertEqual(content['_meta']['ui'], {'csp': {'connectDomains': [], 'resourceDomains': [], 'frameDomains': []}, 'prefersBorder': False})

    def test_app_resource_errors_are_sanitized(self):
        self.app_fixture()
        self.html.unlink()
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'resources/read', 'params': {'uri': 'file:///secret'}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'resources/read', 'params': {}},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'resources/read', 'params': {'uri': 1}},
            {'jsonrpc': '2.0', 'id': 4, 'method': 'resources/read', 'params': {'uri': 'ui://gemini-direct/chat.html'}},
            app_only=True)
        self.assertEqual([reply.get('error', {}).get('code') for reply in replies], [-32002, -32602, -32602, -32603])
        self.assertNotIn(self.temp.name, json.dumps(replies))

    def test_legacy_mode_does_not_advertise_apps(self):
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'resources/list'})
        self.assertEqual(len(replies[0]['result']['tools']), 3)
        self.assertTrue(all('_meta' not in tool for tool in replies[0]['result']['tools']))
        self.assertEqual(replies[1]['error']['code'], -32601)

    def test_initialize_notifications_and_ping(self):
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'method': 'unknown/notification'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'})
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]['result']['protocolVersion'], '2025-03-26')
        self.assertEqual(replies[0]['result']['capabilities'], {'tools': {}})
        self.assertEqual(replies[0]['result']['serverInfo'], {'name': 'gemini_local', 'version': '1.0.0'})
        self.assertEqual(replies[1]['result'], {})

    def test_catalog_and_protocol_errors(self):
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'missing'},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': []},
            {'jsonrpc': '2.0', 'id': 4, 'method': 'initialize', 'params': {'protocolVersion': 'future'}})
        tools = {t['name']: t for t in replies[0]['result']['tools']}
        self.assertEqual(set(tools), {'gemini_list_accounts', 'gemini_models', 'gemini_chat'})
        self.assertEqual(tools['gemini_chat']['inputSchema']['required'], ['prompt'])
        self.assertEqual(tools['gemini_models']['inputSchema']['properties']['account']['enum'], ['account1', 'account2'])
        self.assertEqual(replies[1]['error']['code'], -32601)
        self.assertEqual(replies[2]['error']['code'], -32602)
        self.assertEqual(replies[3]['result']['protocolVersion'], '2025-06-18')

    def test_http_mapping_and_account_selection(self):
        result = self.call('gemini_chat', {'prompt': '你好', 'account': 'account2', 'model': 'custom'})
        self.assertFalse(result['isError'])
        self.assertEqual(result['content'][0]['text'], '你好 Gemini')
        self.assertEqual(self.requests, [('POST', '/second/v1/chat/completions', {
            'model': 'custom', 'messages': [{'role': 'user', 'content': '你好'}], 'stream': False})])
        self.call('gemini_models')
        self.assertEqual(self.requests[-1][:2], ('GET', '/openai/v1/models'))
        accounts = json.loads(self.call('gemini_list_accounts')['content'][0]['text'])
        self.assertEqual(accounts[0], {'id': 'account1', 'label': '账号一', 'reachable': True})
        self.assertEqual([r[1] for r in self.requests[-2:]], ['/health', '/health'])

    def test_invalid_arguments_never_call_upstream(self):
        cases = ({'prompt': 'hello', 'account': 'unknown'},
                 {'prompt': 'hello', 'account': 1}, {}, {'prompt': ''},
                 {'prompt': '   '}, {'prompt': 1}, {'prompt': 'x', 'model': ''},
                 {'prompt': 'x', 'model': 1}, {'prompt': 'x', 'extra': True}, [], None)
        for args in cases:
            with self.subTest(args=args):
                reply = self.exchange({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': 'gemini_chat', 'arguments': args}})[0]
                self.assertEqual(reply.get('error', {}).get('code'), -32602)
                self.assertNotIn('result', reply)
        self.assertEqual(self.requests, [])

    def test_unknown_tool_is_protocol_error(self):
        reply = self.exchange({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                               'params': {'name': 'unknown_tool', 'arguments': {}}})[0]
        self.assertEqual(reply.get('error', {}).get('code'), -32602)
        self.assertNotIn('result', reply)
        self.assertEqual(self.requests, [])

    def test_single_account_catalog_and_default_chat(self):
        config = json.loads(self.config.read_text())
        del config['accounts']['account2']
        self.config.write_text(json.dumps(config))
        catalog = self.exchange({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})[0]
        for tool in catalog['result']['tools']:
            properties = tool['inputSchema']['properties']
            if 'account' in properties:
                self.assertEqual(properties['account']['enum'], ['account1'])
        self.assertFalse(self.call('gemini_chat', {'prompt': 'default'})['isError'])
        self.assertEqual(self.requests, [('POST', '/openai/v1/chat/completions', {
            'model': 'gemini-auto', 'messages': [{'role': 'user', 'content': 'default'}],
            'stream': False})])

    def test_http_error_is_sanitized(self):
        self.status = 401
        self.reply = b'secret-token credentials'
        result = self.call('gemini_chat', {'prompt': 'hello'})
        self.assertTrue(result['isError'])
        self.assertNotIn('secret-token', json.dumps(result))
        self.assertNotIn('credentials', json.dumps(result))

    def test_provider_failure_text_does_not_become_a_successful_answer(self):
        self.reply = {'choices': [{'message': {'content':
            '[ERROR] after 3 attempts: Google Gemini Web returned an error (BardErrorInfo code [13 1100]). secret-token'}}]}
        result = self.call('gemini_chat', {'prompt': 'hello'})
        self.assertTrue(result['isError'])
        self.assertNotIn('secret-token', json.dumps(result))
        self.reply = {'choices': [{'message': {'content': 'Example log: [ERROR] disk full'}}]}
        self.assertFalse(self.call('gemini_chat', {'prompt': 'explain'})['isError'])

    def test_truncated_http_response_preserves_stdio_session(self):
        self.truncated = True
        replies = self.exchange(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
             'params': {'name': 'gemini_chat', 'arguments': {'prompt': 'hello'}}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'})
        self.assertEqual(len(replies), 2)
        self.assertTrue(replies[0]['result']['isError'])
        self.assertNotIn('partial-secret-body', json.dumps(replies[0]))
        self.assertEqual(replies[1], {'jsonrpc': '2.0', 'id': 2, 'result': {}})

    def test_parse_error_and_invalid_request_recover(self):
        replies = self.exchange('not-json', [],
            {'jsonrpc': '2.0', 'id': True, 'method': 'ping'},
            {'jsonrpc': '2.0', 'id': 4, 'method': 'ping'})
        self.assertEqual([r['error']['code'] for r in replies[:3]], [-32700, -32600, -32600])
        self.assertEqual(replies[3]['result'], {})

    def test_failed_health_checks_are_unreachable(self):
        self.status = 503
        result = self.call('gemini_list_accounts')
        self.assertFalse(result['isError'])
        self.assertTrue(all(not a['reachable'] for a in json.loads(result['content'][0]['text'])))

    def test_malformed_and_empty_completions(self):
        for reply in (b'not json secret', {}, {'choices': []}, {'choices': [{'message': {'content': ''}}]}, {'choices': [{'message': {'content': []}}]}):
            with self.subTest(reply=reply):
                self.reply = reply
                result = self.call('gemini_chat', {'prompt': 'hello'})
                self.assertTrue(result['isError'])
                self.assertNotIn('secret', json.dumps(result))


if __name__ == '__main__':
    unittest.main()

class NativeResourceTests(unittest.TestCase):
    def test_native_preferences_are_data_and_cannot_close_the_script(self):
        from unittest.mock import patch
        sys.path.insert(0,str(BRIDGE.parent))
        from gemini_mcp import Bridge, UI_URI
        bridge=Bridge({},app_only=True)
        def read(path,**kwargs):
            if path.name=='gemini-chat.html': return '<!-- NATIVE_PREFERENCES -->'
            return json.dumps({'displayName':'</script><img src=x onerror=alert(1)>'})
        with patch.object(Path,'read_text',read):
            html=bridge.handle({'jsonrpc':'2.0','id':1,'method':'resources/read','params':{'uri':UI_URI}})['result']['contents'][0]['text']
        self.assertEqual(html.count('</script>'),1)
        self.assertIn('type="application/json"',html)
        self.assertNotIn('<img',html)
        self.assertIn('\\u003c/script>',html)
        bridge.close()

    def test_native_preferences_invalid_data_keeps_generic_greeting(self):
        from unittest.mock import patch
        sys.path.insert(0,str(BRIDGE.parent))
        from gemini_mcp import Bridge, UI_URI
        for raw in ['not-json',json.dumps({'displayName':['bad']}),'x'*4097]:
            bridge=Bridge({},app_only=True)
            def read(path,**kwargs):
                return '<!-- NATIVE_PREFERENCES -->' if path.name=='gemini-chat.html' else raw
            with patch.object(Path,'read_text',read):
                html=bridge.handle({'jsonrpc':'2.0','id':1,'method':'resources/read','params':{'uri':UI_URI}})['result']['contents'][0]['text']
            self.assertIn('"displayName": ""',html)
            bridge.close()

    def test_inline_assets_and_missing_asset_fail_closed(self):
        from unittest.mock import patch
        sys.path.insert(0,str(BRIDGE.parent))
        from gemini_mcp import Bridge, UI_URI
        bridge=Bridge({},app_only=True)
        message={'jsonrpc':'2.0','id':1,'method':'resources/read','params':{'uri':UI_URI}}
        def read(path,**kwargs):
            if path.name=='gemini-chat.html': return '<!-- NATIVE_STYLE --><!-- NATIVE_ASSETS -->'
            if path.name=='gemini-native.css': return '.native{color:red}'
            if path.name=='gemini-native-assets.js': return 'window.NATIVE={};'
            raise OSError('missing')
        with patch.object(Path,'read_text',read):
            reply=bridge.handle(message)
        html=reply['result']['contents'][0]['text']
        self.assertIn('<style>.native{color:red}</style>',html)
        self.assertIn('<script>window.NATIVE={};</script>',html)
        with patch.object(Path,'read_text',side_effect=['<!-- NATIVE_STYLE -->',OSError('missing')]):
            self.assertEqual(bridge.handle(message)['error']['code'],-32603)
        bridge.close()
