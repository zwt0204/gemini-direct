#!/usr/bin/env python3
"""Dependency-free MCP stdio adapter for configured local Gemini accounts."""
import argparse
from http.client import HTTPException
import json
import math
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener

VERSIONS = ('2024-11-05', '2025-03-26', '2025-06-18')
MAX_RESPONSE = 8 * 1024 * 1024
UI_URI = 'ui://gemini-direct/chat.html'
UI_MIME_TYPE = 'text/html;profile=mcp-app'


class ToolError(Exception):
    pass


class Bridge:
    def __init__(self, accounts, app_only=False, data_dir=None):
        self.accounts = accounts
        self.app_only = app_only
        self.http = build_opener(ProxyHandler({}))
        self.projects = None
        self.chat_state = None
        self.browser = None
        self.data_dir = data_dir

    def catalog(self):
        account = {'type': 'string', 'enum': list(self.accounts), 'default': 'account1'}
        tools = [
            {'name': 'gemini_list_accounts', 'description': 'List configured accounts and check their health.',
             'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
            {'name': 'gemini_models', 'description': 'List available models for an account.',
             'inputSchema': {'type': 'object', 'properties': {'account': account}, 'additionalProperties': False}},
            {'name': 'gemini_chat', 'description': 'Send a prompt to a Gemini account.',
             'inputSchema': {'type': 'object', 'properties': {
                 'account': account, 'prompt': {'type': 'string', 'minLength': 1},
                 'model': {'type': 'string', 'minLength': 1, 'default': 'gemini-auto'}},
                 'required': ['prompt'], 'additionalProperties': False}},
        ]

        if self.app_only:
            identifier = {'type': 'string', 'minLength': 1}
            tools.extend([
                {'name': 'gemini_project_open', 'description': 'Open a local Windows or WSL project directory.',
                 'inputSchema': {'type': 'object', 'properties': {'path': identifier},
                                 'required': ['path'], 'additionalProperties': False}},
                {'name': 'gemini_project_file', 'description': 'Preview a text file inside the selected project.',
                 'inputSchema': {'type': 'object', 'properties': {
                     'project_id': identifier, 'path': identifier},
                     'required': ['project_id', 'path'], 'additionalProperties': False}},
                {'name': 'gemini_task_start', 'description': 'Run a local project task using the Gemini Web account.',
                 'inputSchema': {'type': 'object', 'properties': {
                     'project_id': identifier, 'prompt': identifier, 'account': account,
                     'model': {'type': 'string', 'minLength': 1, 'default': 'gemini-auto'},
                     'session_id': identifier},
                     'required': ['project_id', 'prompt'], 'additionalProperties': False}},
                {'name': 'gemini_task_status', 'description': 'Read project task progress and the final result.',
                 'inputSchema': {'type': 'object', 'properties': {
                     'task_id': identifier, 'after': {'type': 'string', 'minLength': 1, 'default': '0'}},
                     'required': ['task_id'], 'additionalProperties': False}},
                {'name': 'gemini_task_cancel', 'description': 'Stop a running project task.',
                 'inputSchema': {'type': 'object', 'properties': {'task_id': identifier},
                     'required': ['task_id'], 'additionalProperties': False}},
                {'name': 'gemini_project_list', 'description': 'Browse a directory inside the selected project.',
                 'inputSchema': {'type': 'object', 'properties': {'project_id': identifier,
                     'path': {'type': 'string', 'minLength': 1, 'default': '.'},
                     'query': {'type': 'string', 'maxLength': 200, 'default': ''}},
                     'required': ['project_id'], 'additionalProperties': False}},
                {'name':'gemini_project_git','description':'Read local branches or switch an idle project without forcing changes.',
                 'inputSchema':{'type':'object','properties':{'project_id':identifier,
                     'action':{'type':'string','enum':['status','branches','switch']},
                     'branch':{'type':'string','maxLength':200}},'required':['project_id','action'],'additionalProperties':False}},
                {'name': 'gemini_project_pick', 'description': 'Choose a Windows project folder.',
                 'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
                {'name': 'gemini_history', 'description': 'Manage saved Gemini Direct conversations.',
                 'inputSchema': {'type': 'object', 'properties': {
                     'action': {'type': 'string', 'enum': ['list', 'create', 'get', 'update', 'rename', 'delete', 'search', 'fork', 'archive', 'enqueue', 'dequeue', 'start_queued']},
                     'conversation_id': identifier, 'title': identifier, 'data': {'type': 'string'}},
                     'required': ['action'], 'additionalProperties': False}},
                {'name': 'gemini_turn_start', 'description': 'Send a Gemini conversation turn with optional files.',
                 'inputSchema': {'type': 'object', 'properties': {'conversation_id': identifier,
                     'prompt': identifier, 'attachments': {'type': 'string', 'default': '[]'},
                     'replace_turn': identifier},
                     'required': ['conversation_id', 'prompt'], 'additionalProperties': False}},
                {'name': 'gemini_turn_status', 'description': 'Read streaming answer and tool progress.',
                 'inputSchema': {'type': 'object', 'properties': {'task_id': identifier,
                     'after': {'type': 'string', 'minLength': 1, 'default': '0'}},
                     'required': ['task_id'], 'additionalProperties': False}},
                {'name': 'gemini_turn_cancel', 'description': 'Stop a Gemini conversation turn.',
                 'inputSchema': {'type': 'object', 'properties': {'task_id': identifier},
                     'required': ['task_id'], 'additionalProperties': False}},
                {'name': 'gemini_browser', 'description': 'Read or control the isolated browser belonging to this conversation.',
                 'inputSchema': {'type': 'object', 'properties': {
                     'conversation_id': identifier,
                     'action': {'type': 'string', 'enum': ['status', 'open', 'resize', 'read', 'screenshot', 'click', 'type', 'input', 'key', 'scroll', 'back', 'forward', 'reload', 'close']},
                     'width': {'type': 'integer', 'minimum': 240, 'maximum': 1280},
                     'height': {'type': 'integer', 'minimum': 160, 'maximum': 900},
                     'key': {'type': 'string', 'enum': ['Enter', 'Tab', 'Backspace', 'Delete', 'Escape', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown']},
                     'shift': {'type': 'boolean'},
                     'url': {'type': 'string', 'maxLength': 4096},
                     'element_id': {'type': 'string', 'maxLength': 100},
                     'text': {'type': 'string', 'maxLength': 8000},
                     'x': {'type': 'number', 'minimum': 0, 'maximum': 1280},
                     'y': {'type': 'number', 'minimum': 0, 'maximum': 900},
                     'direction': {'type': 'string', 'enum': ['up', 'down']}},
                     'required': ['conversation_id', 'action'], 'additionalProperties': False}},
            ])
            for tool in tools:
                tool['_meta'] = {'ui': {'visibility': ['app']}}
            tools.append({'name': 'gemini_open', 'description': 'Open Gemini Direct.',
                          'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
                          '_meta': {'ui': {'resourceUri': UI_URI, 'visibility': ['app']},
                                    'com.google.antigravity/ui': {
                                        'entrypoints': [{'type': 'global', 'title': 'Gemini Direct'}]}}})
        return tools

    @staticmethod
    def object_result(value):
        return {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}],
                'structuredContent': value, 'isError': False}

    def get_projects(self):
        from gemini_project import ProjectManager
        if self.projects is None:
            self.projects = ProjectManager(self.accounts)
        return self.projects

    def get_chat_state(self):
        from gemini_chat_state import ChatState
        if self.chat_state is None:
            self.chat_state = ChatState(self.accounts, self.get_projects(), self.data_dir)
        if self.browser is not None:
            self.chat_state.browser = self.browser
        return self.chat_state

    def browser_call(self, arguments):
        from gemini_browser import BrowserError, BrowserManager
        from gemini_history import HistoryError
        try:
            state = self.get_chat_state()
            conversation_id = arguments['conversation_id']
            state.store.get(conversation_id)
            action = arguments['action']
            # Screenshot observation preserves the agent's existing element IDs.
            if action not in ('status', 'screenshot') and state.is_busy():
                raise ToolError('Wait for the current answer to finish before operating the browser.')
            if self.browser is None:
                self.browser = BrowserManager(state.store.root)
                state.browser = self.browser
            values = {key: value for key, value in arguments.items() if key not in ('conversation_id', 'action')}
            return self.object_result(self.browser.call(conversation_id, action, **values))
        except (BrowserError, HistoryError) as error:
            raise ToolError(str(error)) from None

    def chat_call(self, name, arguments):
        try:
            from gemini_chat_state import ChatError, HistoryError
            from gemini_project import ProjectError
        except ImportError:
            raise ToolError('Conversation runtime is missing. Restore the local app files.') from None
        try:
            self.get_chat_state()
            if name == 'gemini_project_git':
                value=self.chat_state.project_git(arguments['project_id'],arguments['action'],arguments.get('branch',''))
            elif name == 'gemini_chat':
                with self.chat_state.legacy_lease():
                    return self.chat_text(arguments)
            elif name == 'gemini_task_start':
                value = self.chat_state.start_legacy_project(arguments['project_id'], arguments['prompt'],
                    account=arguments.get('account', 'account1'), model=arguments.get('model', 'gemini-auto'),
                    session_id=arguments.get('session_id', ''))
            elif name == 'gemini_history':
                value = self.chat_state.history(arguments['action'],
                    conversation_id=arguments.get('conversation_id', ''),
                    title=arguments.get('title', ''), data=arguments.get('data', ''))
            elif name == 'gemini_turn_start':
                value = self.chat_state.start(arguments['conversation_id'], arguments['prompt'],
                    attachments=arguments.get('attachments', '[]'),
                    replace_turn=arguments.get('replace_turn', ''))
            elif name == 'gemini_turn_status':
                value = self.chat_state.status(arguments['task_id'], arguments.get('after', '0'))
            else:
                value = self.chat_state.cancel(arguments['task_id'])
        except (ChatError, HistoryError, ProjectError) as error:
            raise ToolError(str(error)) from None
        return self.object_result(value)

    def chat_text(self, arguments):
        account = arguments.get('account', 'account1')
        base = self.accounts[account]['base_url'].rstrip('/')
        payload = {'model': arguments.get('model', 'gemini-auto'),
                   'messages': [{'role': 'user', 'content': arguments['prompt']}], 'stream': False}
        raw = self.request(base + '/chat/completions', payload, timeout=180)
        try:
            text = json.loads(raw)['choices'][0]['message']['content']
            if not isinstance(text, str) or not text.strip():
                raise ValueError
        except (ValueError, KeyError, IndexError, TypeError):
            raise ToolError('Upstream returned an invalid or empty response.') from None
        if text.lstrip().startswith('[ERROR] after '):
            try:
                from gemini_chat_state import provider_error
            except ImportError:
                raise ToolError('Google Gemini Web reported a request failure.') from None
            failure = provider_error(text)
            if failure:
                raise ToolError(failure)
        return {'content': [{'type': 'text', 'text': text}], 'isError': False}

    def project_call(self, name, arguments):
        try:
            from gemini_project import ProjectError
        except ImportError:
            raise ToolError('Project runtime is missing. Restore the local project files.') from None
        try:
            self.get_projects()
            if name == 'gemini_project_open':
                value = self.projects.open_project(arguments['path'])
            elif name == 'gemini_project_file':
                value = self.projects.read_file(arguments['project_id'], arguments['path'])
            elif name == 'gemini_task_start':
                value = self.projects.start(arguments['project_id'], arguments['prompt'],
                                            account=arguments.get('account', 'account1'),
                                            model=arguments.get('model', 'gemini-auto'),
                                            session_id=arguments.get('session_id', ''))
            elif name == 'gemini_task_status':
                value = self.projects.status(arguments['task_id'], arguments.get('after', '0'))
            elif name == 'gemini_project_list':
                value = self.projects.list_files(arguments['project_id'], arguments.get('path', '.'), **({'query':arguments['query']} if 'query' in arguments else {}))
            else:
                value = self.projects.cancel(arguments['task_id'])
        except ProjectError as error:
            raise ToolError(str(error)) from None
        return self.object_result(value)

    def close(self):
        if self.chat_state is not None:
            self.chat_state.close()
        if self.browser is not None:
            self.browser.close()
        if self.projects is not None:
            self.projects.close()

    def request(self, url, payload=None, timeout=3):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8')
        request = Request(url, data=data, headers={'Content-Type': 'application/json'})
        try:
            with self.http.open(request, timeout=timeout) as response:
                body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise ToolError('Upstream response exceeds size limit.')
            return body
        except HTTPError as error:
            error.close()
            raise ToolError(f'Upstream HTTP failure ({error.code}).') from None
        except (HTTPException, URLError, TimeoutError, OSError, ValueError):
            raise ToolError('Upstream is unreachable.') from None

    def call(self, name, arguments):
        try:
            if self.app_only and name == 'gemini_browser':
                return self.browser_call(arguments)
            if self.app_only and name in ('gemini_chat', 'gemini_task_start', 'gemini_project_git'):
                return self.chat_call(name, arguments)
            if name in ('gemini_history', 'gemini_turn_start', 'gemini_turn_status', 'gemini_turn_cancel'):
                return self.chat_call(name, arguments)
            if name == 'gemini_project_pick':
                try:
                    from gemini_picker import PickerError, pick_project_path
                except ImportError:
                    raise ToolError('Folder picker is unavailable. Enter a project path manually.') from None
                try:
                    return self.object_result(pick_project_path())
                except PickerError as error:
                    raise ToolError(str(error)) from None
            if name == 'gemini_chat':
                return self.chat_text(arguments)
            if name in ('gemini_project_open', 'gemini_project_file', 'gemini_task_start',
                        'gemini_task_status', 'gemini_task_cancel', 'gemini_project_list'):
                return self.project_call(name, arguments)
            if name == 'gemini_open':
                return {'content': [{'type': 'text', 'text': 'Gemini Direct ready.'}],
                        'structuredContent': {'account': 'account1', 'model': 'gemini-auto'},
                        'isError': False}
            if name == 'gemini_list_accounts':
                accounts = []
                for key, entry in self.accounts.items():
                    parsed = urlsplit(entry['base_url'])
                    health_url = urlunsplit((parsed.scheme, parsed.netloc, '/health', '', ''))
                    try:
                        self.request(health_url)
                        reachable = True
                    except ToolError:
                        reachable = False
                    accounts.append({'id': key, 'label': entry['label'], 'reachable': reachable})
                text = json.dumps(accounts, ensure_ascii=False)
            else:
                account = arguments.get('account', 'account1')
                base = self.accounts[account]['base_url'].rstrip('/')
                raw = self.request(base + '/models', timeout=3)
                try:
                    result = json.loads(raw)
                    if not isinstance(result, dict) or not isinstance(result.get('data'), list):
                        raise ValueError
                    text = json.dumps({'data': result['data']}, ensure_ascii=False)
                except (ValueError, KeyError, IndexError, TypeError):
                    raise ToolError('Upstream returned an invalid or empty response.') from None
            return {'content': [{'type': 'text', 'text': text}], 'isError': False}
        except ToolError as error:
            return {'content': [{'type': 'text', 'text': str(error)}], 'isError': True}

    def handle(self, message):
        if (not isinstance(message, dict) or message.get('jsonrpc') != '2.0'
                or not isinstance(message.get('method'), str)
                or ('id' in message and (isinstance(message['id'], bool)
                                         or not isinstance(message['id'], (str, int))))):
            return self.error(None, -32600, 'Invalid request.')
        if 'id' not in message:
            return None
        request_id = message['id']
        method = message['method']
        params = message.get('params', {})
        if not isinstance(params, dict):
            return self.error(request_id, -32602, 'Invalid params.')
        if method == 'initialize':
            version = params.get('protocolVersion')
            if not isinstance(version, str):
                return self.error(request_id, -32602, 'Invalid params.')
            result = {'protocolVersion': version if version in VERSIONS else VERSIONS[-1],
                      'capabilities': {'tools': {}, **({'resources': {}} if self.app_only else {})},
                      'serverInfo': {'name': 'gemini_direct' if self.app_only else 'gemini_local',
                                     'version': '3.0.0' if self.app_only else '1.0.0'}}
        elif method == 'ping':
            result = {}
        elif method == 'tools/list':
            result = {'tools': self.catalog()}
        elif self.app_only and method == 'resources/list':
            result = {'resources': [{'uri': UI_URI, 'name': 'Gemini Direct', 'mimeType': UI_MIME_TYPE}]}
        elif self.app_only and method == 'resources/templates/list':
            result = {'resourceTemplates': []}
        elif self.app_only and method == 'resources/read':
            uri = params.get('uri')
            if not isinstance(uri, str) or not uri:
                return self.error(request_id, -32602, 'Invalid resource URI.')
            if uri != UI_URI:
                return self.error(request_id, -32002, 'Resource not found.')
            try:
                text = Path(__file__).with_name('gemini-chat.html').read_text(encoding='utf-8')
                for marker, filename, tag in [('<!-- NATIVE_STYLE -->','gemini-native.css','style'),('<!-- NATIVE_ASSETS -->','gemini-native-assets.js','script'),('<!-- NATIVE_UX -->','gemini-native-ui.js','script')]:
                    if marker in text:
                        asset=Path(__file__).with_name(filename).read_text(encoding='utf-8')
                        if '</'+tag in asset.lower(): raise UnicodeError('Invalid inline asset.')
                        text=text.replace(marker,'<'+tag+'>'+asset+'</'+tag+'>')
                if '<!-- NATIVE_PREFERENCES -->' in text:
                    preferences={'displayName':''}
                    try:
                        raw=Path(__file__).with_name('ui-preferences.json').read_text(encoding='utf-8')
                        if len(raw)>4096: raise ValueError('Preferences are too large.')
                        value=json.loads(raw)
                        name=value.get('displayName','') if isinstance(value,dict) else ''
                        if isinstance(name,str) and '\x00' not in name: preferences['displayName']=name.strip()[:80]
                    except (OSError,UnicodeError,ValueError):
                        pass
                    payload=json.dumps(preferences,ensure_ascii=True).replace('<','\\u003c')
                    text=text.replace('<!-- NATIVE_PREFERENCES -->','<script type="application/json" id="nativePreferences">'+payload+'</script>')
            except (OSError, UnicodeError):
                return self.error(request_id, -32603, 'UI resource is unavailable.')
            result = {'contents': [{'uri': UI_URI, 'mimeType': UI_MIME_TYPE, 'text': text,
                                    '_meta': {'ui': {'csp': {'connectDomains': [], 'resourceDomains': [],
                                                             'frameDomains': []}, 'prefersBorder': False}}}]}
        elif method == 'tools/call':
            name = params.get('name')
            arguments = params.get('arguments', {})
            schemas = {tool['name']: tool['inputSchema'] for tool in self.catalog()}
            if not isinstance(name, str) or name not in schemas:
                return self.error(request_id, -32602, 'Unknown or invalid tool name.')
            schema = schemas[name]
            properties = schema['properties']
            if (not isinstance(arguments, dict) or set(arguments) - set(properties)
                    or any(key not in arguments for key in schema.get('required', []))):
                return self.error(request_id, -32602, 'Invalid tool arguments.')
            for key, value in arguments.items():
                rule = properties[key]
                if name == 'gemini_browser' and rule.get('type') == 'boolean':
                    if type(value) is not bool:
                        return self.error(request_id, -32602, 'Invalid tool arguments.')
                    continue
                if name == 'gemini_browser' and rule.get('type') == 'integer':
                    if type(value) is not int or not rule['minimum'] <= value <= rule['maximum']:
                        return self.error(request_id, -32602, 'Invalid tool arguments.')
                    continue
                if rule.get('type') == 'number':
                    if (type(value) not in (int, float) or not math.isfinite(value)
                            or value < rule.get('minimum', -math.inf) or value > rule.get('maximum', math.inf)):
                        return self.error(request_id, -32602, 'Invalid tool arguments.')
                    continue
                if (not isinstance(value, str)
                        or ('minLength' in properties[key] and not value.strip())
                        or ('enum' in properties[key] and value not in properties[key]['enum'])):
                    return self.error(request_id, -32602, 'Invalid tool arguments.')
            result = self.call(name, arguments)
        else:
            return self.error(request_id, -32601, 'Method not found.')
        return {'jsonrpc': '2.0', 'id': request_id, 'result': result}

    @staticmethod
    def error(request_id, code, message):
        return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--app-only', action='store_true', help='Expose Gemini Direct as an MCP app.')
    parser.add_argument('--data-dir', help='Override the private Gemini Direct conversation directory.')
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        with open(args.config, encoding='utf-8') as config_file:
            accounts = json.load(config_file)['accounts']
        if not isinstance(accounts, dict) or not accounts:
            raise ValueError
        for key, entry in accounts.items():
            parsed = urlsplit(entry['base_url'])
            if (not isinstance(key, str) or not isinstance(entry['label'], str)
                    or parsed.scheme != 'http' or parsed.hostname not in ('localhost', '127.0.0.1', '::1')
                    or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment):
                raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print('Invalid or unreadable account configuration.', file=sys.stderr)
        return 1
    bridge = Bridge(accounts, app_only=args.app_only, data_dir=args.data_dir)
    try:
        for line in sys.stdin:
            try:
                response = bridge.handle(json.loads(line))
            except (ValueError, UnicodeError):
                response = bridge.error(None, -32700, 'Parse error.')
            if response is not None:
                print(json.dumps(response, ensure_ascii=False), flush=True)
    finally:
        bridge.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
