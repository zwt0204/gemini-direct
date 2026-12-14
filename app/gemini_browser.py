"""Isolated, explicitly owned Chrome sessions (no user browser data)."""
import json
import re
import subprocess
import threading
import queue
from pathlib import Path
from urllib.parse import urlsplit


class BrowserError(RuntimeError):
    pass


BROWSER_KEYS = ('Enter', 'Tab', 'Backspace', 'Delete', 'Escape', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown')


def validate_url(url):
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 32 for c in url):
        raise BrowserError('Invalid browser URL')
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        parsed.port
        if re.search(r'(^|[/?.=&_-])(login|signin|sign-in|accounts?|password|credentials?)([/?.=&_-]|$)', parsed.path + '?' + parsed.query, re.I):
            raise ValueError()
    except ValueError:
        raise BrowserError('Only HTTP(S) URLs without credentials are supported') from None
    return url


class _Transport:
    def __init__(self):
        script = Path(__file__).with_name('gemini-browser.ps1')
        try:
            win_path = subprocess.check_output(['wslpath', '-w', str(script)], text=True, timeout=5).strip()
            self.process = subprocess.Popen(['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', win_path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
        except (OSError, subprocess.SubprocessError) as exc:
            raise BrowserError('Windows Chrome backend unavailable; install Windows Chrome and enable WSL Windows interoperability') from exc
        self._closed = False
        self.lines = queue.Queue()
        def reader():
            for line in self.process.stdout:
                self.lines.put(line)
            self.lines.put(None)
        self._reader = threading.Thread(target=reader, daemon=True)
        self._reader.start()

    def request(self, data):
        try:
            self.process.stdin.write(json.dumps(data, ensure_ascii=True) + '\n')
            self.process.stdin.flush()
            line = self.lines.get(timeout=35)
            if line is None:
                raise BrowserError('Chrome backend stopped unexpectedly')
            result = json.loads(line)
            if result.get('error'):
                raise BrowserError(result['error'])
            return result
        except (OSError, ValueError, queue.Empty) as exc:
            raise BrowserError('Chrome backend failed or timed out') from exc

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=8)
            self._reader.join(timeout=1)
            while True:
                try:
                    line = self.lines.get_nowait()
                except queue.Empty:
                    break
                if line:
                    try:
                        result = json.loads(line)
                    except ValueError:
                        continue
                    if result.get('cleanup_error'):
                        raise BrowserError(result['cleanup_error'])
        finally:
            for stream in (self.process.stdin, self.process.stdout):
                try:
                    stream.close()
                except OSError:
                    pass


class BrowserManager:
    def __init__(self, root, transport_factory=None):
        self.root = Path(root)
        self._factory = transport_factory or _Transport
        self._sessions = {}
        self._lock = threading.RLock()

    def call(self, conversation_id, action, **args):
        if not isinstance(conversation_id, str) or not re.fullmatch('[0-9a-f]{32}', conversation_id):
            raise BrowserError('Conversation ID must be 32 lowercase hexadecimal characters')
        if action not in ('status', 'open', 'resize', 'read', 'screenshot', 'click', 'type', 'input', 'key', 'scroll', 'back', 'forward', 'reload', 'close'):
            raise BrowserError('Unsupported browser action')
        allowed = {'open': {'url', 'width', 'height'}, 'resize': {'width', 'height'}, 'click': {'element_id', 'x', 'y'}, 'type': {'element_id', 'text'}, 'input': {'text'}, 'key': {'key', 'shift'}, 'scroll': {'direction'}}.get(action, set())
        if set(args) - allowed:
            raise BrowserError('Unexpected browser arguments')
        if action == 'open':
            validate_url(args.get('url'))
        if action == 'resize' or 'width' in args or 'height' in args:
            if not all(type(args.get(key)) is int and low <= args[key] <= high for key, low, high in [('width', 240, 1280), ('height', 160, 900)]):
                raise BrowserError('Viewport requires integer width 240..1280 and height 160..900 together')
        if action == 'input' and (not isinstance(args.get('text'), str) or len(args['text']) > 8000):
            raise BrowserError('Input requires at most 8000 characters')
        if action == 'key' and (args.get('key') not in BROWSER_KEYS or ('shift' in args and type(args['shift']) is not bool)):
            raise BrowserError('Invalid browser key or shift modifier')
        if action in ('click', 'type'):
            eid = args.get('element_id')
            if eid is not None and (not isinstance(eid, str) or not re.fullmatch('[0-9a-f]{32}:[0-9]+', eid)):
                raise BrowserError('Invalid element ID')
            if action == 'type' and (eid is None or not isinstance(args.get('text'), str) or len(args['text']) > 8000):
                raise BrowserError('Typing requires an element ID and at most 8000 characters')
            if action == 'click' and not ((eid is not None and 'x' not in args and 'y' not in args) or (eid is None and all(type(args.get(k)) in (int, float) and 0 <= args[k] <= limit for k, limit in [('x', 1280), ('y', 900)]))):
                raise BrowserError('Click requires an element ID or viewport coordinates')
        if action == 'scroll' and args.get('direction') not in ('up', 'down'):
            raise BrowserError('Scroll direction must be up or down')
        with self._lock:
            base = {'supported': True, 'active': conversation_id in self._sessions, 'conversation_id': conversation_id}
            if action == 'status':
                return base
            if action == 'close':
                session = self._sessions.pop(conversation_id, None)
                if session:
                    session.close()
                return {**base, 'active': False}
            if conversation_id not in self._sessions:
                if action != 'open':
                    raise BrowserError('Open a browser URL first')
                if len(self._sessions) >= 8:
                    raise BrowserError('Close a browser session before opening another (limit 8)')
                self._sessions[conversation_id] = self._factory()
            try:
                result = self._sessions[conversation_id].request({'action': action, **args})
                if isinstance(result.get('text'), str):
                    result['text'] = result['text'].encode('utf-8')[:24576].decode('utf-8', errors='ignore')
                return {**result, **base, 'active': True}
            except Exception:
                if action == 'screenshot':
                    # Observers may run under an agent lease: capture failures must
                    # leave its session and element IDs owned until explicit cleanup.
                    raise
                session = self._sessions.pop(conversation_id)
                try:
                    session.close()
                except Exception:
                    pass  # Preserve the operation failure, rather than cleanup failure.
                raise

    def close(self):
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            failure = None
            for session in sessions:
                try:
                    session.close()
                except Exception as exc:
                    if failure is None:
                        failure = exc
            if failure is not None:
                raise failure
