"""Bounded, session-scoped local project controller for AGY Gemini."""
import codecs
import difflib
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import threading
import time
import uuid
from urllib.parse import urlsplit, urlunsplit


class ProjectError(Exception):
    """Safe user-facing project failure."""


class _GitSnapshot(dict):
    """Keep the legacy dictionary shape while recording sampling coverage."""

    def __init__(self, *args, complete=True):
        super().__init__(*args)
        self.complete = complete


def map_project_path(value):
    if not isinstance(value, str) or not value or '\0' in value:
        raise ProjectError('Provide an existing absolute project directory.')
    if re.match(r'^[A-Za-z]:[\\/]', value):
        return '/mnt/' + value[0].lower() + '/' + value[3:].replace('\\', '/')
    match = re.match(r'^\\\\wsl(?:\.localhost|\$)\\[^\\]+\\(.*)$', value, re.I)
    if match:
        return '/' + match[1].replace('\\', '/')
    return value


def _blocked(path):
    return any(part.lower().startswith('.env') or part.lower() in
               {'.git', 'node_modules', '__pycache__', '.cache', '.ssh', '.aws', '.gnupg', 'credentials', 'credentials.json', 'secrets.json', 'api_keys.json'}
               or part.lower().endswith(('.pem', '.key', '.p12', '.pfx'))
               or part.lower() in {'id_rsa', 'id_ed25519'} for part in Path(path).parts)


def _directory_entries(path):
    with os.scandir(path) as entries:
        return sorted((Path(entry.path) for entry in itertools.islice(entries, 2000)),
                      key=lambda entry: entry.name.casefold())


SAFE_COMMAND_PATTERNS = (
    r'^(npm|pnpm|yarn) (test|run (build|test|lint|typecheck))$',
    r'^python3 -m (unittest|compileall|pytest)( [A-Za-z0-9_./ -]+)?$',
    r'^pytest( [A-Za-z0-9_./ -]+)?$',
    r'^cargo (test|check)( --(all|workspace|all-targets|all-features))?$',
    r'^go test( -v| -race| -short){0,3}( [A-Za-z0-9_./][A-Za-z0-9_./-]*)+$',
    r'^pwd$',
    r'^ls( -[alhAFR]+)?( [A-Za-z0-9_./-]+)?$',
    r'^rg( --files| -[nil]+)?( [A-Za-z0-9_./][A-Za-z0-9_./-]*){0,2}$',
    r'^git status( --short| --porcelain| -sb)?$',
    r'^git branch --show-current$',
    r'^git rev-parse --abbrev-ref HEAD$',
    r'^git diff( --stat| --name-only| --name-status| --no-ext-diff){0,2}$',
    r'^git ls-files( --cached| --modified| --others| --exclude-standard){0,2}$',
)


class ProjectManager:
    MAX_TEXT = 65536
    MAX_EVENTS = 256
    MAX_TASKS = 32
    DEADLINE = 600
    SNAPSHOT_SECONDS = 1.0

    def __init__(self, accounts, cli_path=None, state_dir=None, manifest_path=None):
        self.accounts = accounts
        self.cli_path = str(cli_path or Path.home() / '.local/bin/agy.bin')
        self.state_dir = Path(state_dir) if state_dir else None
        self.manifest_path = Path(manifest_path) if manifest_path else None
        self.projects = {}
        self.tasks = {}
        self.sessions = {}
        self.lock = threading.RLock()
        self.closed = False
        self._snapshot_context = threading.local()

    def _project(self, project_id):
        if not isinstance(project_id, str) or project_id not in self.projects:
            raise ProjectError('Unknown project. Open the project again.')
        return self.projects[project_id]

    def project_from_prompt(self, prompt):
        """Use an explicit leading local path as the scope of an unbound chat."""
        text=prompt.lstrip()
        if not text or text.startswith('```'): return None
        quotes={'"':'"', "'":"'", '`':'`', '“':'”', '‘':'’'}
        if text[0] in quotes:
            end=text.find(quotes[text[0]],1)
            if end<0: return None
            value=text[1:end]
        else:
            value=text.split(None,1)[0].rstrip(',，')
        if not re.match(r'^(?:[A-Za-z]:[\\/]|/[^/\s]+/|\\\\wsl(?:\.localhost|\$)\\)',value,re.I): return None
        if len(value)>4096 or '\0' in value:
            raise ProjectError('Provide a valid absolute local file or project path.')
        try:
            mapped=Path(map_project_path(value))
            if not mapped.is_absolute() or _blocked(mapped): raise ValueError
            target=mapped.resolve(strict=True)
            if _blocked(target): raise ValueError
            if target.is_dir():
                root=target
            elif target.is_file():
                root=mapped.parent.resolve(strict=True)
                target.relative_to(root)
            else:
                raise ValueError
        except (OSError,ValueError,RuntimeError):
            raise ProjectError('Choose an existing local file or project directory; credentials and file links outside its directory cannot be opened.') from None
        project=self.open_project(str(root))
        project.update(requested_path=value,resolved_path=str(target))
        return project

    def open_project(self, path):
        mapped = Path(map_project_path(path))
        try:
            if not mapped.is_absolute():
                raise ValueError
            root = mapped.resolve(strict=True)
            if not root.is_dir() or root == Path(root.anchor) or re.fullmatch(r'/mnt/[a-z]', str(root)):
                raise ValueError
            files = []
            for entry in _directory_entries(root):
                if _blocked(entry.name):
                    continue
                try:
                    resolved = entry.resolve(strict=True)
                    relative = resolved.relative_to(root)
                    if _blocked(relative) or (entry.is_symlink() and resolved == root):
                        continue
                except (OSError, ValueError, RuntimeError):
                    continue
                files.append({'path': entry.name, 'name': entry.name, 'directory': entry.is_dir()})
                if len(files) == 200:
                    break
        except (OSError, ValueError, RuntimeError):
            raise ProjectError('Provide an existing non-root absolute project directory.') from None
        project_id = uuid.uuid4().hex
        with self.lock:
            existing = next((key for key, value in self.projects.items() if value == root), None)
            if existing:
                project_id = existing
            elif len(self.projects) >= 32:
                raise ProjectError('Project limit reached. Restart Gemini Direct to clear projects.')
            self.projects[project_id] = root
        metadata=self.git(project_id)
        return {'id': project_id, 'name': root.name, 'path': str(root), 'display_path': path,
                'runtime': 'WSL', 'files': files, 'branch':metadata['current_branch'],
                'git':metadata}

    @staticmethod
    def _git_env(root):
        # Trust only the canonical selected root, without persisting Git configuration.
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                   GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
        config = (('safe.directory', ''), ('safe.directory', str(root.resolve())),
                  ('core.hooksPath', '/dev/null'), ('core.fsmonitor', 'false'),
                  ('core.untrackedCache', 'false'))
        env['GIT_CONFIG_COUNT'] = str(len(config))
        for index, (key, value) in enumerate(config):
            env[f'GIT_CONFIG_KEY_{index}'] = key
            env[f'GIT_CONFIG_VALUE_{index}'] = value
        return env

    def _git_run(self,root,args):
        env = self._git_env(root)
        try:
            result=subprocess.run(['git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false',
                                   '-c','core.untrackedCache=false',*args],cwd=root,env=env,
                                  stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5)
            if len(result.stdout)>65536: raise ProjectError('Git metadata exceeds the display limit.')
            return result.returncode,result.stdout.decode('utf-8',errors='replace').strip()
        except (OSError,subprocess.TimeoutExpired):
            raise ProjectError('Local Git is unavailable or timed out.') from None

    def git(self,project_id,action='status',branch=''):
        with self.lock:
            root=self._project(project_id)
            try:
                if not root.is_dir() or root.resolve(strict=True)!=root: raise ValueError
            except (OSError,ValueError,RuntimeError): raise ProjectError('Project directory changed. Open the project again.') from None
            if action not in ('status','branches','switch'): raise ProjectError('Choose a supported Git action.')
            code,top=self._git_run(root,['rev-parse','--show-toplevel'])
            if code or top!=str(root):
                if action=='switch': raise ProjectError('The selected project is not a Git repository root.')
                return {'supported':False,'current_branch':'','branches':[]}
            code,current=self._git_run(root,['symbolic-ref','--quiet','--short','HEAD'])
            if code: current=''
            code,raw=self._git_run(root,['for-each-ref','--count=201','--format=%(refname:short)','refs/heads/'])
            if code: raise ProjectError('Cannot read local Git branches.')
            branches=raw.splitlines() if raw else []
            if len(branches)>200: raise ProjectError('Git branch count exceeds the display limit.')
            if action=='switch':
                if any(t.get('status')=='running' for t in self.tasks.values()): raise ProjectError('Finish or stop the active turn before switching branches.')
                if not isinstance(branch,str) or not branch or len(branch)>200 or '\0' in branch or branch not in branches:
                    raise ProjectError('Choose an existing local branch.')
                code,_=self._git_run(root,['switch','--',branch])
                if code: raise ProjectError('Cannot switch branches. Preserve local changes and resolve Git conflicts first.')
                return self.git(project_id)
            return {'supported':True,'current_branch':current,'branches':branches}

    def list_files(self, project_id, path='.', query=''):
        root = self._project(project_id)
        if not isinstance(query,str) or len(query)>200 or '\0' in query:
            raise ProjectError('Provide a filename search under 200 characters.')
        try:
            if not isinstance(path, str) or not path or len(path) > 4096 or '\0' in path or Path(path).is_absolute() or '..' in Path(path).parts or _blocked(path):
                raise ValueError
            target = (root / path).resolve(strict=True)
            target.relative_to(root)
            if not target.is_dir() or _blocked(target.relative_to(root)):
                raise ValueError
            # Reject links back to an ancestor before resolving a user-supplied path.
            current = root
            for part in Path(path).parts:
                current = current / part
                if current.is_symlink():
                    resolved = current.resolve(strict=True)
                    if resolved == current.parent.resolve() or resolved in current.parent.resolve().parents:
                        raise ValueError
            files = []; pending=[target]; visited=set(); scanned=0
            while pending and scanned<10000:
                directory=pending.pop()
                if directory in visited: continue
                visited.add(directory)
                for entry in _directory_entries(directory):
                    scanned+=1
                    if scanned>10000: break
                    if _blocked(entry.name): continue
                    try:
                        resolved=entry.resolve(strict=True)
                        relative=resolved.relative_to(root)
                        if _blocked(relative) or (entry.is_symlink() and (query or resolved==target or resolved in target.parents)): continue
                        is_dir=resolved.is_dir()
                        if query and is_dir and len(pending)<1000: pending.append(resolved)
                        if query and query.casefold() not in entry.name.casefold(): continue
                        files.append({'path':str(entry.relative_to(root)),'name':entry.name,'directory':is_dir})
                    except (OSError,ValueError,RuntimeError): continue
                    if len(files)>=200: break
                if len(files)>=200 or not query: break
            return {'path': str(target.relative_to(root)), 'files': files}
        except (OSError, ValueError, RuntimeError):
            raise ProjectError('Choose a directory inside the project; credentials and cyclic links cannot be browsed.') from None

    def restore_session(self, project_id, session_id, account, model, project_path):
        """Restore only a server-owned history binding; never expose as a client tool."""
        root = self._project(project_id)
        if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,200}', session_id) or account not in self.accounts or not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', model):
            raise ProjectError('Invalid saved project session binding.')
        if not isinstance(project_path, str) or project_path != str(root):
            raise ProjectError('Saved session belongs to another project directory.')
        binding = (project_id, account, model)
        with self.lock:
            if session_id in self.sessions and self.sessions[session_id] != binding:
                raise ProjectError('Saved session belongs to another project, account, or model.')
            if session_id not in self.sessions and len(self.sessions) >= 128:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[session_id] = binding

    def read_file(self, project_id, path):
        root = self._project(project_id)
        try:
            if not isinstance(path, str) or '\0' in path or Path(path).is_absolute() or _blocked(path):
                raise ValueError
            target = (root / path).resolve(strict=True)
            target.relative_to(root)
            if not target.is_file() or _blocked(target.relative_to(root)):
                raise ValueError
            with target.open('rb') as stream:
                raw = stream.read(self.MAX_TEXT + 1)
            if b'\0' in raw:
                raise ValueError
            decoder = codecs.getincrementaldecoder('utf-8')()
            content = decoder.decode(raw[:self.MAX_TEXT], final=len(raw) <= self.MAX_TEXT)
        except (ValueError, OSError, UnicodeError, RuntimeError):
            raise ProjectError('Choose a UTF-8 text file inside the project; credentials cannot be previewed.') from None
        return {'path': str(target.relative_to(root)), 'content': content, 'truncated': len(raw) > self.MAX_TEXT}

    def _manifest(self, mode="accept-edits"):
        if self.manifest_path:
            if not self.manifest_path.is_file():
                raise ProjectError('Project agent manifest is missing.')
            return
        name = 'gemini-web-plan' if mode == 'plan' else 'gemini-web-project'
        source = Path(__file__).with_name('gemini-plan-agent.md' if mode == 'plan' else 'gemini-project-agent.md')
        target = Path.home() / '.gemini/config/agents' / name / 'agent.md'
        try:
            expected = source.read_bytes()
            if target.exists() and target.read_bytes() != expected:
                raise ProjectError('Project agent manifest differs. Install the repository manifest explicitly.')
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as stream:
                    stream.write(expected)
        except OSError:
            raise ProjectError('Cannot install project agent manifest. Check local directory permissions.') from None

    def start(self, project_id, prompt, account='account1', model='gemini-auto', session_id='', mode='accept-edits', effort='medium'):
        root = self._project(project_id)
        if mode not in ('auto','accept-edits','plan') or effort not in ('none','low','medium','high','xhigh','max'): raise ProjectError('Invalid execution mode or effort.')
        if not isinstance(account, str) or account not in self.accounts or not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', model):
            raise ProjectError('Choose a configured account and valid Gemini model.')
        try:
            valid_prompt = isinstance(prompt, str) and prompt.strip() and '\0' not in prompt and len(prompt.encode('utf-8')) <= self.MAX_TEXT
        except UnicodeError:
            valid_prompt = False
        if not valid_prompt:
            raise ProjectError('Provide a non-empty task prompt under 64 KiB.')
        if not isinstance(session_id, str) or len(session_id) > 200:
            raise ProjectError('Choose a valid project conversation.')
        binding = (project_id, account, model)
        with self.lock:
            if self.closed:
                raise ProjectError('Project controller is closed.')
            if session_id and self.sessions.get(session_id) != binding:
                raise ProjectError('Conversation belongs to another project, account, or model.')
            if any(t['status'] == 'running' for t in self.tasks.values()):
                raise ProjectError('A project task is already running. Cancel it or wait for completion.')
            self._manifest(mode)
            while len(self.tasks) >= self.MAX_TASKS:
                del self.tasks[next(iter(self.tasks))]
            task = {'id': uuid.uuid4().hex, 'status': 'running', 'session_id': session_id,
                    'events': [], 'sequence': 0, 'answer': '', 'error': '', 'changes': [],
                    'mode':mode, 'effort':effort, 'changes_supported': False, 'changes_complete': False,
                    'phase': 'preparing_project', 'started': time.monotonic(), 'elapsed_ms': None,
                    'first_output_ms': None, 'process': None, 'binding': binding, 'cancelled': False}
            self.tasks[task['id']] = task
            thread = threading.Thread(target=self._run, args=(task, root, prompt, account, model), daemon=True)
            task['thread'] = thread
            thread.start()
            return {'id': task['id'], 'status': 'running', 'session_id': session_id}

    def _event(self, task, kind, text, step_index=None, tool_name=None, state=None, step_type=None, text_delta=None):
        with self.lock:
            task['sequence'] += 1
            event = {'sequence': task['sequence'], 'type': kind, 'text': str(text)[:4096]}
            if isinstance(step_index, int) and not isinstance(step_index, bool) and 0 <= step_index <= 1000000:
                event['step_index'] = step_index
            for key, value in (('tool_name', tool_name), ('state', state), ('step_type', step_type)):
                if isinstance(value, str) and re.fullmatch(r'[A-Za-z_]{1,64}', value):
                    event[key] = value
            if isinstance(text_delta, str) and text_delta:
                event['text_delta'] = text_delta[:4096]
            task['events'].append(event)
            del task['events'][:-self.MAX_EVENTS]

    def _step_text(self, payload, root):
        delta = payload.get('text_delta')
        if isinstance(delta, str) and delta:
            return delta
        call = payload.get('tool_info') or payload.get('tool_call')
        if isinstance(call, dict):
            name = call.get('name') or call.get('tool_name') or call.get('function_name')
            if isinstance(name, str) and re.fullmatch(r'[A-Za-z_]{1,64}', name):
                details = []
                arguments = call.get('arguments') or call.get('args') or call.get('parameters')
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        arguments = {}
                if isinstance(arguments, dict):
                    for key in ('Path', 'path', 'file_path', 'relative_path'):
                        value = arguments.get(key)
                        if isinstance(value, str) and not _blocked(value):
                            try:
                                relative = str((root / value).resolve().relative_to(root))
                                details.append(relative[:256])
                            except (ValueError, OSError, RuntimeError):
                                pass
                if isinstance(arguments, dict):
                    command = arguments.get('CommandLine')
                    if isinstance(command, str) and re.fullmatch(r'[A-Za-z0-9_./ -]{1,256}', command):
                        details.append(command)
                failure = call.get('error')
                if isinstance(failure, dict):
                    message = failure.get('message')
                    if isinstance(message, str):
                        details.append(re.sub(r'(?i)(bearer\s+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s]+', r'\1[redacted]', message[:2048]))
                output = call.get('output')
                if isinstance(output, str) and output:
                    safe = re.sub(r'(?i)(bearer\s+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s]+', r'\1[redacted]', output[:2048])
                    details.append(safe)
                state = call.get('status') or payload.get('state')
                if isinstance(state, str) and re.fullmatch(r'[A-Za-z_]{1,32}', state):
                    details.append(state.lower())
                return name + (': ' + ', '.join(details) if details else '')
        step_type = payload.get('step_type')
        state = payload.get('state')
        labels = [label.replace('_', ' ') for label in (step_type, state)
                  if isinstance(label, str) and re.fullmatch(r'[A-Za-z_]{1,64}', label)]
        return ' / '.join(labels) if labels else 'Project task is working.'

    def _git(self, root):
        deadline = self._snapshot_deadline()
        snapshot = _GitSnapshot()
        try:
            if self._snapshot_stopped(deadline):
                return _GitSnapshot(complete=False)
            env = self._git_env(root)
            repository = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=root, env=env,
                                        capture_output=True, timeout=max(.001, deadline-time.monotonic()))
            if repository.returncode:
                if b'not a git repository' in repository.stderr.lower():
                    return snapshot
                return None
            git_root = Path(os.fsdecode(repository.stdout).strip()).resolve()
            if self._snapshot_stopped(deadline):
                return _GitSnapshot(complete=False)
            result = subprocess.run(['git', 'status', '--porcelain', '-z', '--untracked-files=all'],
                                    cwd=root, env=env, capture_output=True,
                                    timeout=max(.001, deadline-time.monotonic()))
            if result.returncode or len(result.stdout) > 262144:
                return None
            entries = result.stdout.split(b'\0')
            skip = False
            for entry in entries:
                if self._snapshot_stopped(deadline):
                    snapshot.complete = False
                    break
                if skip:
                    skip = False
                    continue
                if len(entry) < 4:
                    continue
                status = entry[:2].decode('ascii', 'replace').strip()
                name = entry[3:].decode('utf-8', 'replace')
                skip = 'R' in status or 'C' in status
                target = git_root / name
                try:
                    name = str(target.relative_to(root))
                    if _blocked(name):
                        continue
                    if target.resolve() != target:
                        snapshot.complete = False
                        continue
                except (OSError, ValueError, RuntimeError):
                    continue
                digest = None
                try:
                    if target.is_file():
                        stat = target.stat()
                        if stat.st_size > 8 * 1024 * 1024:
                            snapshot.complete = False
                            continue
                        hasher = hashlib.sha256()
                        with target.open('rb') as stream:
                            remaining = 8 * 1024 * 1024
                            while remaining:
                                if self._snapshot_stopped(deadline):
                                    snapshot.complete = False
                                    return snapshot
                                chunk = stream.read(min(65536, remaining))
                                if not chunk:
                                    break
                                hasher.update(chunk)
                                remaining -= len(chunk)
                        digest = (hasher.hexdigest(), stat.st_size, stat.st_mtime_ns)
                except (OSError, ValueError, RuntimeError):
                    snapshot.complete = False
                    continue
                snapshot[name] = (status, digest)
                if len(snapshot) >= 200:
                    snapshot.complete = False
                    break
            return snapshot
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            return None

    def _snapshot_deadline(self):
        return min(time.monotonic() + self.SNAPSHOT_SECONDS,
                   getattr(self._snapshot_context, 'deadline', float('inf')))

    def _snapshot_stopped(self, deadline):
        task = getattr(self._snapshot_context, 'task', None)
        return bool(task and task['cancelled']) or time.monotonic() >= deadline

    def _snapshots(self, root, task):
        # Keep the sampler signatures compatible with callers and test doubles.
        self._snapshot_context.task = task
        self._snapshot_context.deadline = time.monotonic() + 2 * self.SNAPSHOT_SECONDS
        try:
            git = self._git(root)
            text, complete = self._text_snapshot(root)
            return git, text, complete
        finally:
            del self._snapshot_context.task
            del self._snapshot_context.deadline

    def _text_snapshot(self, root):
        """Bounded actual working-tree text, never a comparison against HEAD."""
        snapshot={}; total=0; inspected=0; complete=True; pending=[root]
        deadline = self._snapshot_deadline()
        while pending:
            if self._snapshot_stopped(deadline): return snapshot,False
            directory = pending.pop()
            entries=[]
            try:
                with os.scandir(directory) as iterator:
                    while True:
                        if self._snapshot_stopped(deadline) or inspected>=2000: return snapshot,False
                        entry=next(iterator,None)
                        if entry is None: break
                        inspected+=1
                        entries.append(entry)
            except OSError:
                complete=False
                continue
            directories=[]
            for entry in sorted(entries,key=lambda item:item.name):
                if self._snapshot_stopped(deadline) or len(snapshot)>=200: return snapshot,False
                path=Path(entry.path); relative=str(path.relative_to(root))
                if _blocked(relative): continue
                try:
                    if entry.is_symlink():
                        snapshot[relative]=None
                        complete=False
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(path)
                        continue
                    if entry.stat(follow_symlinks=False).st_size>65536:
                        snapshot[relative]=None
                        complete=False
                        continue
                    with path.open('rb') as stream:
                        raw=stream.read(65537)
                    if len(raw)>65536 or b'\0' in raw:
                        snapshot[relative]=None
                        complete=False
                        continue
                    content=raw.decode('utf-8')
                except (OSError,UnicodeError):
                    snapshot[relative]=None
                    complete=False
                    continue
                if self._snapshot_stopped(deadline): return snapshot,False
                total+=len(raw)
                if total>2*1024*1024: return snapshot,False
                snapshot[relative]=content
            pending.extend(reversed(directories))
        return snapshot,complete

    def _run(self, task, root, prompt, account, model):
        proc = None
        before = None; before_text = {}; before_complete = False
        result = None
        outcome = 'failed'
        blocked = ''
        try:
            before, before_text, before_complete = self._snapshots(root, task)
            parsed = urlsplit(self.accounts[account]['base_url'])
            base = urlunsplit((parsed.scheme, parsed.netloc, '/gemini', '', ''))
            permissions = {'allow': [f'read_file({root})'] + ([] if task['mode']=='plan' else [f'write_file({root})'] +
                           ['command(regex:' + pattern + ')' for pattern in SAFE_COMMAND_PATTERNS]),
                'deny': ['mcp(*)', 'read_url(*)', 'execute_url(*)', 'download_url(*)'] + (['write_file(*)','command(*)'] if task['mode']=='plan' else [])}
            settings = {'modelProvider': 'gemini', 'customModelsConfig': {'custom_models': [
                {'model_name': 'gemini-api://' + model}]}, 'permissions': permissions}
            command = [self.cli_path, '--settings', json.dumps(settings), '--model', 'gemini-api://' + model,
                       '--output-format', 'stream-json', '--mode', task['mode'], '--effort', task['effort'],
                       '--print-timeout', '10m', '--agent', 'gemini-web-plan' if task['mode']=='plan' else 'gemini-web-project', '--log-file', '/dev/null']
            if task['session_id']:
                command += ['--conversation', task['session_id']]
            command += ['--print=' + prompt]
            env = dict(self._git_env(root), GEMINI_API_KEY='not-needed', GOOGLE_GEMINI_BASE_URL=base)
            # Do not inherit alternative provider secrets into this dedicated runtime.
            for key in list(env):
                if key != 'GEMINI_API_KEY' and any(x in key.upper() for x in ('API_KEY', 'AUTH_TOKEN', 'ACCESS_TOKEN')):
                    env.pop(key)
            with self.lock:
                if task['cancelled']:
                    return
                task['phase'] = 'starting_runtime'
                proc = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, start_new_session=True)
                task['process'] = proc
            selector = selectors.DefaultSelector()
            selector.register(proc.stdout, selectors.EVENT_READ, 'out')
            selector.register(proc.stderr, selectors.EVENT_READ, 'err')
            pending = b''
            diagnostic = b''
            total = 0
            deadline = time.monotonic() + self.DEADLINE
            try:
                while selector.get_map():
                    if task['cancelled'] or time.monotonic() > deadline:
                        self._kill(proc)
                        break
                    for key, _ in selector.select(.1):
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        if total > 2 * 1024 * 1024:
                            raise ProjectError('Runtime output limit exceeded; reduce task scope.')
                        if key.data == 'err':
                            diagnostic = (diagnostic + chunk)[-4096:]
                            continue
                        pending += chunk
                        if len(pending) > 262144:
                            raise ProjectError('Runtime event exceeds size limit.')
                        while b'\n' in pending:
                            line, pending = pending.split(b'\n', 1)
                            try:
                                item = json.loads(line)
                            except (ValueError, UnicodeError):
                                continue
                            if not isinstance(item, dict):
                                continue
                            kind = item.get('event')
                            payload = item.get(kind)
                            if not isinstance(payload, dict):
                                payload = item
                            if kind in ('init', 'result'):
                                sid = item.get('conversation_id') or payload.get('conversation_id')
                                if isinstance(sid, str) and re.fullmatch(r'[A-Za-z0-9._-]{1,200}', sid):
                                    with self.lock:
                                        if sid not in self.sessions and len(self.sessions) >= 128:
                                            self.sessions.pop(next(iter(self.sessions)))
                                        if sid in self.sessions and self.sessions[sid] != task['binding']:
                                            raise ProjectError('Runtime returned a conversation belonging to another project.')
                                        self.sessions[sid] = task['binding']
                                        task['session_id'] = sid
                            if kind == 'init':
                                with self.lock:
                                    task['phase'] = 'waiting_model'
                                self._event(task, 'init', 'Gemini project session started.')
                            elif kind == 'step_update':
                                info = payload.get('tool_info')
                                failure = info.get('error') if isinstance(info, dict) else None
                                message = failure.get('message') if isinstance(failure, dict) else ''
                                if isinstance(message, str) and re.search(r'permission (denied|check failed)', message, re.I):
                                    blocked = self._step_text(payload, root)[:2048]
                                delta = payload.get('text_delta')
                                state = payload.get('state') or (info.get('status') or info.get('state') if isinstance(info, dict) else None)
                                tool = payload.get('tool_name') or payload.get('step_type') == 'tool' or isinstance(info, dict)
                                with self.lock:
                                    if isinstance(delta, str) and delta:
                                        task['phase'] = 'generating'
                                        if task.get('first_output_ms') is None:
                                            task['first_output_ms'] = self._elapsed_ms(task)
                                    elif tool:
                                        task['phase'] = 'waiting_model' if str(state).upper() in ('DONE','ERROR','CANCELLED','COMPLETED','SUCCESS') else 'running_tools'
                                self._event(task, 'progress', self._step_text(payload, root),
                                            step_index=payload.get('step_index'),
                                            tool_name=payload.get('tool_name') or (info.get('name') if isinstance(info, dict) else None),
                                            state=payload.get('state') or (info.get('state') if isinstance(info, dict) else None),
                                            step_type=payload.get('step_type'), text_delta=payload.get('text_delta'))
                            elif kind == 'result':
                                result = payload
                code = proc.wait(timeout=3)
            finally:
                selector.close()
            if not task['cancelled']:
                if code == 0 and result and result.get('status') == 'SUCCESS' and not result.get('error'):
                    response = result.get('response', '')
                    task['answer'] = response[:self.MAX_TEXT] if isinstance(response, str) else ''
                    outcome = 'succeeded'
                else:
                    outcome = 'failed'
                    task['error'] = 'Project runtime did not complete successfully. Check account availability and retry.'
                    if diagnostic:
                        detail = diagnostic.decode('utf-8', 'replace')
                        detail = re.sub(r'(?i)(bearer\s+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*)[^\s]+', r'\1[redacted]', detail)
                        task['error'] += ' CLI diagnostic: ' + detail[:2048]
                if blocked:
                    outcome = 'failed'
                    task['error'] = 'Required operation was blocked by project permissions. ' + blocked
        except Exception as error:
            if not task['cancelled']:
                outcome = 'failed'
                task['error'] = str(error) if isinstance(error, ProjectError) else 'Cannot run project CLI. Check executable installation and retry.'
        finally:
            if proc:
                self._kill(proc)
                for stream in (proc.stdout, proc.stderr):
                    stream.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
            with self.lock:
                task['phase'] = 'checking_changes'
            after, after_text, after_complete = self._snapshots(root, task)
            with self.lock:
                task['changes_supported'] = before is not None and after is not None
                if before is not None and after is not None and before != after:
                    task['changes'] = []
                    for name in sorted(before.keys() | after.keys()):
                        if name not in before and not getattr(before,'complete',True): continue
                        if name not in after and not getattr(after,'complete',True): continue
                        if before.get(name) == after.get(name):
                            continue
                        value = after.get(name)
                        status = value[0] if value else ('restored' if (root / name).exists() else 'deleted')
                        task['changes'].append({'path': name[:1024], 'status': status})
                        if len(task['changes']) >= 200:
                            break
                evidence=[]
                for name in sorted(before_text.keys() | after_text.keys()):
                    if name not in before_text and not before_complete: continue
                    if name not in after_text and (not after_complete or (root/name).exists()): continue
                    if (name in before_text and before_text[name] is None) or (name in after_text and after_text[name] is None): continue
                    old=before_text.get(name,''); new=after_text.get(name,'')
                    if old==new and (name in before_text)==(name in after_text): continue
                    diff=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile='a/'+name,tofile='b/'+name))
                    evidence.append({'path':name,'status':'added' if name not in before_text else 'deleted' if name not in after_text else 'modified','before':old[:16384],'after':new[:16384],'diff':diff[:32768],'truncated':len(old)>16384 or len(new)>16384 or len(diff)>32768})
                    if len(evidence)>=50: break
                by_path={c['path']:c for c in task['changes']}
                for c in evidence:
                    if c['path'] in by_path: c['status']=by_path[c['path']]['status']
                    by_path[c['path']]=c
                task['changes']=list(by_path.values())[:200]
                task['changes_supported']=True
                task['changes_complete'] = (before_complete and after_complete and before is not None and after is not None
                                            and getattr(before,'complete',True) and getattr(after,'complete',True)
                                            and len(evidence)<50 and len(by_path)<=200)
                task['status'] = 'cancelled' if task['cancelled'] else outcome
                task['phase'] = 'finished'
                task['elapsed_ms'] = self._elapsed_ms(task)
                task['process'] = None
                self._event(task, task['status'], 'Task ' + task['status'] + '.')

    @staticmethod
    def _kill(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def status(self, task_id, after='0'):
        if not isinstance(after, str) or not re.fullmatch(r'[0-9]{1,20}', after):
            raise ProjectError('Progress cursor must be a decimal string.')
        with self.lock:
            if not isinstance(task_id, str) or task_id not in self.tasks:
                raise ProjectError('Unknown task. Start a new project task.')
            task = self.tasks[task_id]
            return {key: task[key] for key in ('id', 'status', 'session_id', 'answer', 'error', 'changes', 'changes_supported')} | {
                'phase': task.get('phase', 'finished' if task['status'] != 'running' else 'preparing_project'),
                'elapsed_ms': task.get('elapsed_ms') if task.get('elapsed_ms') is not None else self._elapsed_ms(task),
                'first_output_ms': task.get('first_output_ms'), 'changes_complete': task.get('changes_complete',False),
                'cursor': str(task['sequence']), 'events': [dict(e) for e in task['events'] if e['sequence'] > int(after)]}

    @staticmethod
    def _elapsed_ms(task):
        now = time.monotonic()
        return max(0, int((now-task.get('started',now))*1000))

    def cancel(self, task_id):
        with self.lock:
            if not isinstance(task_id, str) or task_id not in self.tasks:
                raise ProjectError('Unknown task. Start a new project task.')
            task = self.tasks[task_id]
            if task['status'] == 'running':
                task['cancelled'] = True
                if task['process']:
                    self._kill(task['process'])
            return self.status(task_id)

    def close(self):
        with self.lock:
            self.closed = True
            tasks = list(self.tasks.values())
            for task in tasks:
                self.cancel(task['id'])
        for task in tasks:
            task['thread'].join(timeout=5)
