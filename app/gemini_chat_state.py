"""Conversation orchestration independent of the Gemini Direct iframe lifetime."""
import base64
from contextlib import contextmanager
from copy import deepcopy
from http.client import HTTPConnection
import json
import re
import socket
import threading
import time
from urllib.parse import urlsplit
import uuid

from gemini_history import HistoryStore, HistoryError
from gemini_project import ProjectError


class ChatError(Exception):
    """Safe user-facing chat failure."""


def provider_error(text):
    """Recognize the provider's known text fallback, without treating quoted logs as failures."""
    if not isinstance(text,str): return ''
    match=re.match(r'^\[ERROR\] after ([0-9]{1,4}) attempts?: Google Gemini Web returned an error\b',
                   text.lstrip(),re.I)
    if not match: return ''
    message='Google Gemini Web returned an error after '+match.group(1)+' attempts'
    code=re.search(r'BardErrorInfo code \[([0-9 ,]{1,64})\]',text[:2048])
    if code: message+=' (BardErrorInfo code ['+code.group(1)+'])'
    return message+'. Check account availability and retry the request.'


class ChatState:
    MAX_PROMPT = 65536
    MAX_ANSWER = 262144
    MAX_EVENTS = 256
    MAX_TASKS = 32
    DEADLINE = 180
    _jobs_lock = threading.RLock()
    _jobs = {}

    def __init__(self, accounts, projects, data_dir=None, browser=None):
        self.browser = browser
        self.accounts = accounts
        self.projects = projects
        self.store = HistoryStore(data_dir)
        self.tasks = {}
        self.legacy_projects = {}
        self.project_ids = {}
        self.lock = threading.RLock()
        self.closed = False
        self.scope = str(self.store.root)

    @staticmethod
    def _json(value, expected):
        if not isinstance(value,str) or len(value)>9*1024*1024:
            raise ChatError('Invalid or oversized JSON data.')
        try:
            result=json.loads(value)
        except (ValueError,RecursionError): raise ChatError('Provide valid JSON data.') from None
        if not isinstance(result,expected): raise ChatError('Unexpected JSON data shape.')
        return result

    def _settings(self, data, current=None):
        settings=self._json(data or '{}',dict)
        if set(settings)-{'model','account','project_path','mode','effort'}:
            raise ChatError('History settings accept only model, account, project_path, mode and effort; session and turn state are server-owned.')
        model=settings.get('model',(current or {}).get('model','gemini-auto'))
        account=settings.get('account',(current or {}).get('account','account1'))
        path=settings.get('project_path',(current or {}).get('project_path',''))
        if not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,100}',model):
            raise ChatError('Choose a valid Gemini model.')
        if not isinstance(account,str) or account not in self.accounts:
            raise ChatError('Choose a configured account.')
        if not isinstance(path,str) or len(path)>4096 or '\0' in path:
            raise ChatError('Provide a valid project directory.')
        mode=settings.get('mode',(current or {}).get('mode','accept-edits'))
        effort=settings.get('effort',(current or {}).get('effort','medium'))
        if mode not in ('auto','accept-edits','plan'): raise ChatError('Choose a valid execution mode.')
        if effort not in ('none','low','medium','high','xhigh','max'): raise ChatError('Choose a valid reasoning effort.')
        return model,account,path,mode,effort

    def is_busy(self):
        with self._jobs_lock:
            job=self._jobs.get(self.scope)
            if job and job['status']=='running': return True
        if self.store.job_owner(): return True
        lock=getattr(self.projects,'lock',None)
        if lock:
            with lock: return any(t.get('status')=='running' for t in self.projects.tasks.values())
        return any(t.get('status')=='running' for t in getattr(self.projects,'tasks',{}).values())

    @contextmanager
    def legacy_lease(self):
        """Gate an app-only synchronous legacy callback for its entire invocation."""
        try:
            with self.lock,self._jobs_lock:
                if self.closed: raise ChatError('Chat controller is closed.')
                if self.is_busy(): raise ChatError('A turn is already running. Stop it or wait for completion.')
                fd=self.store.acquire_job(uuid.uuid4().hex)
        except HistoryError as error: raise ChatError(str(error)) from None
        try: yield
        finally: self.store.release_job(fd)

    def project_git(self,project_id,action='status',branch=''):
        if action=='switch':
            with self.legacy_lease():
                return self.projects.git(project_id,action,branch)
        return self.projects.git(project_id,action,branch)

    def start_legacy_project(self,project_id,prompt,account='account1',model='gemini-auto',session_id=''):
        """Preserve the legacy project protocol while owning its inference lease."""
        try:
            with self.lock,self._jobs_lock:
                if self.closed: raise ChatError('Chat controller is closed.')
                if self.is_busy(): raise ChatError('A turn is already running. Stop it or wait for completion.')
                fd=self.store.acquire_job(uuid.uuid4().hex)
                try:
                    started=self.projects.start(project_id,prompt,account=account,model=model,session_id=session_id)
                except Exception as error:
                    self.store.release_job(fd)
                    if isinstance(error,ProjectError): raise
                    raise ChatError('Cannot start the legacy project task. Check local runtime and retry.') from None
                job={'id':started['id'],'lease_fd':fd,'thread':None}
                self.legacy_projects[job['id']]=job
                thread=threading.Thread(target=self._monitor_legacy_project,args=(job,),daemon=True)
                job['thread']=thread
                try: thread.start()
                except Exception:
                    self.projects.cancel(job['id'])
                    self._monitor_legacy_project(job)
                    raise ChatError('Cannot monitor the legacy project task. Retry after checking local runtime.') from None
                return started
        except (HistoryError,ProjectError) as error: raise ChatError(str(error)) from None

    def _monitor_legacy_project(self,job):
        try:
            while True:
                try:
                    if self.projects.status(job['id'])['status']!='running': break
                except Exception:
                    # A failed status read cannot certify process cleanup or release the busy gate.
                    try: self.projects.cancel(job['id'])
                    except Exception: pass
                time.sleep(.05)
        finally:
            with self.lock:
                self.store.release_job(job['lease_fd']); job['lease_fd']=None
                self.legacy_projects.pop(job['id'],None)

    def _recover(self,record):
        if not record['active_task_id']: return record
        with self._jobs_lock:
            live=self._jobs.get(self.scope)
            if live and live['id']==record['active_task_id']: return record
        owner=self.store.job_owner()
        if owner and owner['task_id'] in (None,record['active_task_id']): return record
        def interrupted(r):
            if r['active_task_id']!=record['active_task_id']: return
            for turn in r['turns']:
                if turn['status']=='running':
                    turn['status']='failed'; turn['error']='Chat process stopped before completion. Retry this turn.'
            r['active_task_id']=''; r['native_session_id']=''
        return self.store.mutate(record['id'],interrupted)

    def _open(self, record):
        if not record['project_path']: return None
        project=self.projects.open_project(record['project_path'])
        if project['path']!=record['project_path']:
            raise ChatError('Saved project path no longer matches its canonical directory. Reopen a new conversation.')
        self.project_ids[record['id']]=project['id']
        if record['native_session_id']:
            self.projects.restore_session(project['id'],record['native_session_id'],record['account'],record['model'],record['project_path'])
        return project

    def _full(self,record):
        value=deepcopy(record)
        value['capabilities']=self._capabilities(record['account'])
        if record['active_task_id'] and record['active_task_id'] not in self.tasks:
            owner=self.store.job_owner()
            if owner and owner['task_id'] in (None,record['active_task_id']):
                value['read_only']=True
                value['active_owner']={'scope':'other_process','pid':owner['pid'],'task_id':record['active_task_id']}
                value['owner_message']='This turn is running in another window. View it here; use the owning window to stop it.'
        project=self._open(record)
        if project: value['project']=project
        value.pop('manual_title',None)
        return value

    def _capabilities(self,account):
        return {'text_attachments':True,
                'image_attachments':self.accounts.get(account,{}).get('supports_images',True) is not False}

    def history(self,action,conversation_id='',title='',data=''):
        try:
            with self.lock:
                if self.closed: raise ChatError('Chat controller is closed.')
                if action=='search':
                    options=self._json(data or '{}',dict)
                    query=options.get('query','')
                    if set(options)-{'query','include_archived'} or not isinstance(query,str) or len(query)>500 or not isinstance(options.get('include_archived',False),bool): raise ChatError('Invalid history search.')
                    records=self.store.list()
                    matches=[r for r in records if (options.get('include_archived',False) or not r['archived']) and query.casefold() in (' '.join([r['title']]+[t['question']+' '+t['answer'] for t in r['turns']])).casefold()]
                    return {'conversations':[{key:r[key] for key in ('id','title','model','account','project_path','updated_at','mode','effort','archived')} | {'preview':(r['turns'][-1]['answer'] or r['turns'][-1]['question'])[:200] if r['turns'] else ''} for r in matches]}
                if action=='list':
                    records=self.store.list()
                    return {'capabilities':self._capabilities('account1'),'conversations':[{
                        key:r[key] for key in ('id','title','model','account','project_path','updated_at','mode','effort','archived')
                    } | {'capabilities':self._capabilities(r['account']),
                         'preview':(r['turns'][-1]['answer'] or r['turns'][-1]['question'])[:200] if r['turns'] else '',
                         'status':r['turns'][-1]['status'] if r['turns'] else 'idle'} for r in records]}
                if action=='create':
                    model,account,path,mode,effort=self._settings(data)
                    project=self.projects.open_project(path) if path else None
                    record=self.store.create(model,account,project['path'] if project else '')
                    record.update(mode=mode,effort=effort); self.store.save(record)
                    return self._full(record)
                record=self.store.get(conversation_id)
                if action=='get':
                    # A saved running turn without a live controller is an interrupted job, never a fake success.
                    record=self._recover(record)
                    return self._full(record)
                if record['active_task_id'] and record['active_task_id'] not in self.tasks:
                    owner=self.store.job_owner()
                    if owner and owner['task_id'] in (None,record['active_task_id']):
                        raise ChatError('This conversation is running in another window and is read-only here.')
                if action in ('enqueue','dequeue','start_queued'):
                    options=self._json(data or '{}',dict)
                    record=self._recover(record)
                    if action=='enqueue':
                        if set(options)-{'prompt','attachments'} or 'prompt' not in options or not isinstance(options.get('attachments',[]),list):
                            raise ChatError('Queue accepts a prompt and text attachments.')
                        prompt=options['prompt']
                        files=self._validate_input(prompt,json.dumps(options.get('attachments',[])),record,text_only=True)
                        item={'id':uuid.uuid4().hex,'prompt':prompt,'attachments':files}
                        def enqueue(r):
                            self._queue_owner(r)
                            if len(r['queued_messages'])>=10: raise ChatError('Queue limit reached (10 messages).')
                            r['queued_messages'].append(item)
                        return self._full(self.store.mutate(conversation_id,enqueue))
                    if set(options)!={'queue_id'} or not isinstance(options['queue_id'],str): raise ChatError('Choose a queued message.')
                    if action=='start_queued':
                        return self._start_queued(conversation_id,options['queue_id'])
                    def dequeue(r):
                        self._queue_owner(r)
                        item=next((q for q in r['queued_messages'] if q['id']==options['queue_id']),None)
                        if item is None: raise ChatError('Unknown queued message. Refresh the conversation.')
                        r['queued_messages'].remove(item)
                    return self._full(self.store.mutate(conversation_id,dequeue))
                if action=='fork':
                    options=self._json(data or '{}',dict)
                    if 'turn_id' not in options or set(options)-{'turn_id','include_target'} or not isinstance(options['turn_id'],str) or not isinstance(options.get('include_target',False),bool): raise ChatError('Choose a valid turn to fork.')
                    index=next((i for i,t in enumerate(record['turns']) if t['id']==options['turn_id']),None)
                    if index is None: raise ChatError('Unknown fork turn.')
                    if options.get('include_target'):
                        if record['turns'][index]['status']!='succeeded': raise ChatError('Finish the target turn before including it in a fork.')
                        index+=1
                    clone=self.store.create(record['model'],record['account'],record['project_path'])
                    clone.update(mode=record['mode'],effort=record['effort'],title=record['title'],manual_title=record['manual_title'])
                    clone['turns']=deepcopy([t for t in record['turns'][:index] if t['status']=='succeeded'])
                    for t in clone['turns']: t.update(id=uuid.uuid4().hex,task_id='')
                    self.store.save(clone)
                    return self._full(clone)
                if action=='archive':
                    options=self._json(data or '{}',dict)
                    if set(options)!={'archived'} or not isinstance(options['archived'],bool): raise ChatError('Invalid archive setting.')
                    if record['active_task_id']: raise ChatError('Finish the active turn before archiving.')
                    return self._full(self.store.mutate(conversation_id,lambda r:r.update(archived=options['archived'])))
                if action=='rename':
                    if not isinstance(title,str) or not title.strip() or len(title)>200 or '\0' in title:
                        raise ChatError('Provide a title between 1 and 200 characters.')
                    def rename(r): r.update(title=title.strip(),manual_title=True)
                    return self._full(self.store.mutate(conversation_id,rename))
                if action=='delete':
                    self.store.delete(conversation_id)
                    self.project_ids.pop(conversation_id,None)
                    return {'id':conversation_id,'deleted':True}
                if action=='update':
                    model,account,path,mode,effort=self._settings(data,record)
                    if record['active_task_id']: raise ChatError('Stop or finish the active turn before changing chat settings.')
                    if account!=record['account']: raise ChatError('Account is bound to this conversation. Start a new chat to change it.')
                    if path!=record['project_path'] and record['turns']:
                        raise ChatError('Start a new chat to change projects after the first turn.')
                    project=self.projects.open_project(path) if path else None
                    canonical=project['path'] if project else ''
                    def update(r):
                        if r['active_task_id']: raise ChatError('Finish the active turn before changing settings.')
                        if canonical!=r['project_path'] and r['turns']: raise ChatError('Start a new chat to change projects after the first turn.')
                        if model!=r['model'] or canonical!=r['project_path'] or mode!=r['mode'] or effort!=r['effort']: r['native_session_id']=''
                        r.update(model=model,project_path=canonical,mode=mode,effort=effort)
                    return self._full(self.store.mutate(conversation_id,update))
                raise ChatError('Unknown history action.')
        except (HistoryError,ProjectError) as error: raise ChatError(str(error)) from None

    def _queue_owner(self,record):
        active=record['active_task_id']
        if active and active not in self.tasks:
            raise ChatError('This conversation is read-only in this window.')

    def _validate_input(self,prompt,attachments,record,text_only=False):
        if not isinstance(prompt,str) or not prompt.strip() or '\0' in prompt:
            raise ChatError('Provide a nonempty UTF-8 question.')
        files=self._attachments(attachments,bool(record['project_path']) or text_only,
                                self._capabilities(record['account'])['image_attachments'])
        try: size=len(self._latest(prompt,files).encode('utf-8'))
        except UnicodeError: raise ChatError('Provide valid UTF-8 text.') from None
        if size>self.MAX_PROMPT-128:
            raise ChatError('The latest question and text attachments must fit the 64 KiB prompt budget.')
        return files

    def _start_queued(self,conversation_id,queue_id):
        record=self._recover(self.store.get(conversation_id))
        self._queue_owner(record)
        if record['active_task_id']: raise ChatError('Finish or stop the active turn first.')
        item=next((q for q in record['queued_messages'] if q['id']==queue_id),None)
        if item is None: raise ChatError('Unknown queued message. Refresh the conversation.')
        return self.start(conversation_id,item['prompt'],json.dumps(item['attachments']),queue_id=queue_id)

    def _attachments(self,value,project,images=True):
        attachments=self._json(value or '[]',list)
        if len(attachments)>5: raise ChatError('Attach at most five files.')
        text_total=image_total=0
        for item in attachments:
            if not isinstance(item,dict): raise ChatError('Invalid attachment.')
            name=item.get('name'); mime=item.get('mime')
            if not isinstance(name,str) or not name.strip() or len(name)>200 or '\0' in name or '/' in name or '\\' in name:
                raise ChatError('Attachment names must be simple filenames under 200 characters.')
            if not isinstance(mime,str) or len(mime)>100: raise ChatError('Invalid attachment MIME type.')
            if 'content' in item:
                content=item['content']
                if not isinstance(content,str) or '\0' in content: raise ChatError('Attach UTF-8 text without NUL bytes.')
                try: size=len(content.encode('utf-8'))
                except UnicodeError: raise ChatError('Attach valid UTF-8 text.') from None
                if size>32768: raise ChatError('Each text attachment must be at most 32 KiB.')
                text_total+=size
                if text_total>49152: raise ChatError('Text attachments must total at most 48 KiB.')
                if mime.startswith('image/') or 'data' in item: raise ChatError('Invalid text attachment type.')
            else:
                if project: raise ChatError('Project turns support text attachments only. Use plain chat for raster images.')
                if mime not in ('image/png','image/jpeg','image/webp'): raise ChatError('Only PNG, JPEG and WebP raster images are supported.')
                if not images: raise ChatError('Raster images are unavailable for this account. Attach UTF-8 text files instead.')
                data=item.get('data')
                if not isinstance(data,str) or len(data)>2800000: raise ChatError('Each image must be at most 2 MiB.')
                try: decoded=base64.b64decode(data,validate=True)
                except (ValueError,TypeError): raise ChatError('Provide valid base64 image data.') from None
                if not decoded or len(decoded)>2*1024*1024: raise ChatError('Each image must be nonempty and at most 2 MiB.')
                image_total+=len(decoded)
                if image_total>6*1024*1024: raise ChatError('Images must total at most 6 MiB.')
        return [{k:v for k,v in item.items() if k in ('name','mime','content','data')} for item in attachments]

    @staticmethod
    def _latest(question,attachments):
        return question+''.join('\n\nAttached file: '+a['name']+'\n'+a['content'] for a in attachments if 'content' in a)

    def _content(self,turn):
        text=self._latest(turn['question'],turn['attachments'])
        images=[{'type':'image_url','image_url':{'url':'data:'+a['mime']+';base64,'+a['data']}} for a in turn['attachments'] if 'data' in a]
        return [{'type':'text','text':text}]+images if images else text

    def _context(self,record,turn):
        completed=[t for t in record['turns'] if t['id']!=turn['id'] and t['status']=='succeeded']
        latest=self._latest(turn['question'],turn['attachments'])
        marker='[Older completed context omitted to fit the prompt limit.]\n\n'
        blocks=[]; budget=self.MAX_PROMPT-len(latest.encode('utf-8'))-len(marker.encode())-32
        for old in reversed(completed):
            block='User: '+self._latest(old['question'],old['attachments'])+'\nAssistant: '+old['answer']+'\n\n'
            size=len(block.encode('utf-8'))
            if size>budget: break
            blocks.insert(0,(old,block)); budget-=size
        dropped=len(blocks)<len(completed)
        project_prompt=(marker if dropped else '')+''.join(b for _,b in blocks)+('User: ' if blocks or dropped else '')+latest
        messages=[]
        if dropped: messages.append({'role':'system','content':marker.strip()})
        for old,_ in blocks:
            messages.extend([{'role':'user','content':self._content(old)},{'role':'assistant','content':old['answer']}])
        messages.append({'role':'user','content':self._content(turn)})
        # Retained raster inputs may be large: reject explicitly rather than silently stripping images.
        if len(json.dumps(messages).encode())>16*1024*1024:
            raise ChatError('Image conversation context exceeds the transport limit. Start a new chat.')
        turn['context_info']={'source':'rebuilt_prefix','prompt_bytes':len(project_prompt.encode('utf-8')),'budget_bytes':self.MAX_PROMPT,'retained_turns':len(blocks),'omitted_turns':len(completed)-len(blocks)}
        return project_prompt,messages

    def start(self,conversation_id,prompt,attachments='[]',replace_turn='',queue_id=''):
        try:
            with self.lock,self._jobs_lock:
                if self.closed: raise ChatError('Chat controller is closed.')
                if self.is_busy(): raise ChatError('A turn is already running. Stop it or wait for completion.')
                record=self._recover(self.store.get(conversation_id))
                original_updated_at=record['updated_at']
                if record['active_task_id']: raise ChatError('This conversation has an interrupted or active turn. Reopen it before retrying.')
                files=self._validate_input(prompt,attachments,record)
                if queue_id:
                    item=next((q for q in record['queued_messages'] if q['id']==queue_id),None)
                    if item is None: raise ChatError('Unknown queued message. Refresh the conversation.')
                    record['queued_messages'].remove(item)
                if not isinstance(replace_turn,str): raise ChatError('Choose the last turn to replace.')
                if replace_turn:
                    if not record['turns'] or record['turns'][-1]['id']!=replace_turn:
                        raise ChatError('Only the last turn can be edited or retried.')
                    record['turns'].pop(); record['native_session_id']=''
                project=self._open(record)
                inferred_project=None
                execution_prompt=prompt
                if not project:
                    inferred_project=self.projects.project_from_prompt(prompt)
                    if inferred_project:
                        project=inferred_project
                        record['project_path']=project['path']; record['native_session_id']=''
                        execution_prompt=prompt.replace(inferred_project['requested_path'],inferred_project['resolved_path'],1)
                        files=self._validate_input(execution_prompt,attachments,record)
                        self.project_ids[record['id']]=project['id']
                turn={'id':uuid.uuid4().hex,'question':prompt,'answer':'','status':'running','attachments':files,
                      'events':[],'changes':[],'error':'','task_id':uuid.uuid4().hex}
                context_turn=turn
                if inferred_project:
                    context_turn=dict(turn,question=execution_prompt)
                project_prompt,messages=self._context(record,context_turn)
                turn['context_info']=context_turn['context_info']
                task={'id':turn['task_id'],'conversation_id':conversation_id,'turn_id':turn['id'],'status':'running',
                      'session_id':'','answer':'','error':'','changes':[],'changes_supported':False,'events':[],
                      'sequence':0,'next_task_id':'','cancelled':False,'socket':None,'project_task_id':'','thread':None,'lease_fd':None,
                      'phase':'preparing_project' if project else 'waiting_model','started_at':time.monotonic(),
                      'elapsed_ms':None,'first_output_ms':None,'changes_complete':True}
                turn['context_info']['native_session']=bool(project and record['native_session_id'])
                turn['context_info']['sent_prompt_bytes']=len(self._latest(prompt,files).encode('utf-8')) if project and record['native_session_id'] else turn['context_info']['prompt_bytes']
                task['context_info']=deepcopy(turn['context_info'])
                record['turns'].append(turn); record['active_task_id']=task['id']; record['updated_at']=self.store.now()
                if not record['manual_title'] and len(record['turns'])==1:
                    record['title']=' '.join(prompt.split())[:80] or 'New chat'
                # Save before any inference starts, so invalid/bounded records never trigger a request.
                def begin(current):
                    if current['updated_at']!=original_updated_at or current['active_task_id']:
                        raise ChatError('Conversation changed while starting the turn. Refresh and retry.')
                    current.clear(); current.update(record)
                task['lease_fd']=self.store.acquire_job(task['id'])
                try: self.store.mutate(conversation_id,begin)
                except Exception:
                    self.store.release_job(task['lease_fd']); task['lease_fd']=None
                    raise
                while len(self.tasks)>=self.MAX_TASKS: self.tasks.pop(next(iter(self.tasks)))
                self.tasks[task['id']]=task; self._jobs[self.scope]=task
                try:
                    if project:
                        started=self.projects.start(project['id'],self._latest(prompt,files) if record['native_session_id'] else project_prompt,
                                                    account=record['account'],model=record['model'],session_id=record['native_session_id'],**({'mode':record['mode'],'effort':record['effort']} if record['mode']!='accept-edits' or record['effort']!='medium' else {}))
                        task['project_task_id']=started['id']
                        target=self._monitor_project; args=(task,)
                    else:
                        target=self._http; args=(task,record,messages)
                    thread=threading.Thread(target=target,args=args,daemon=True)
                    task['thread']=thread; thread.start()
                except Exception as error:
                    task['error']=str(error)[:4096] if isinstance(error,(ProjectError,ChatError)) else 'Cannot start the turn. Retry after checking local runtime.'
                    self._finish(task,'failed')
                result={k:task[k] for k in ('id','status','conversation_id','turn_id')}
                if inferred_project: result['project']=deepcopy(inferred_project)
                return result
        except (HistoryError,ProjectError) as error: raise ChatError(str(error)) from None

    @staticmethod
    def _elapsed(task):
        value=task.get('elapsed_ms')
        return value if isinstance(value,int) else max(0,int((time.monotonic()-task['started_at'])*1000))

    def _event(self,task,kind,text,**extra):
        with self.lock:
            if kind=='assistant_delta' and text:
                if task.get('first_output_ms') is None: task['first_output_ms']=self._elapsed(task)
                task['phase']='generating'
            task['sequence']+=1
            task['events'].append({'sequence':task['sequence'],'type':kind,'text':str(text)[:4096]}|extra)
            del task['events'][:-self.MAX_EVENTS]

    def _persist(self,task,terminal=False):
        def update(record):
            turn=next((t for t in record['turns'] if t['id']==task['turn_id']),None)
            if turn is None: raise HistoryError('Active turn disappeared from history.')
            for key in ('answer','error','changes','events','changes_supported'): turn[key]=deepcopy(task[key])
            for key in ('phase','first_output_ms','changes_complete'): turn[key]=deepcopy(task[key])
            turn['elapsed_ms']=self._elapsed(task)
            if terminal:
                turn['status']=task['status']; record['active_task_id']=''
                record['native_session_id']=task['session_id'] if task['status']=='succeeded' else ''
        self.store.mutate(task['conversation_id'],update)

    def _finish(self,task,outcome):
        with self.lock:
            task['elapsed_ms']=self._elapsed(task); task['phase']='finished'
            task['status']='cancelled' if task['cancelled'] else outcome
            self._event(task,task['status'],'Turn '+task['status']+'.')
            try: self._persist(task,True)
            except HistoryError as error:
                task['status']='failed'; task['error']=str(error)[:4096]
            with self._jobs_lock:
                if self._jobs.get(self.scope) is task: self._jobs.pop(self.scope,None)
            self.store.release_job(task['lease_fd']); task['lease_fd']=None
            if task['status']=='succeeded' and not self.closed and not task['cancelled']:
                try:
                    record=self.store.get(task['conversation_id'])
                    if record['queued_messages']:
                        started=self._start_queued(record['id'],record['queued_messages'][0]['id'])
                        task['next_task_id']=started['id']
                except (HistoryError,ChatError,ProjectError) as error:
                    self._event(task,'queue_paused',str(error))

    @staticmethod
    def _shutdown(task):
        sock=task.get('socket')
        if sock:
            try: sock.shutdown(socket.SHUT_RDWR)
            except OSError: pass

    MAX_BROWSER_STEPS = 6
    BROWSER_DEADLINE = 600

    @staticmethod
    def _browser_tools(mode):
        actions=['read','screenshot'] if mode=='plan' else ['open','read','screenshot','click','type','input','key','scroll','back','forward','reload']
        properties={'action':{'type':'string','enum':actions}}
        properties.update({key:{'type':'string'} for key in ('url','element_id','text')})
        properties.update({key:{'type':'integer'} for key in ('x','y')})
        properties['direction']={'type':'string','enum':['up','down']}
        from gemini_browser import BROWSER_KEYS
        properties['key']={'type':'string','enum':list(BROWSER_KEYS)}
        properties['shift']={'type':'boolean'}
        return [{'type':'function','function':{'name':'gemini_browser','description':'Read or control the browser attached to this conversation. Use real element IDs from read results.','parameters':{'type':'object','properties':properties,'required':['action'],'additionalProperties':False}}}]

    @staticmethod
    def _browser_arguments(call,mode):
        if call['function']['name']!='gemini_browser': raise ChatError('Local Gemini requested an unknown tool.')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',call['id']): raise ChatError('Local Gemini returned an invalid tool call ID.')
        try: args=json.loads(call['function']['arguments'])
        except (ValueError,RecursionError): raise ChatError('Local Gemini returned invalid browser tool arguments.') from None
        if not isinstance(args,dict) or set(args)-{'action','url','element_id','x','y','text','direction','key','shift'}: raise ChatError('Invalid browser tool arguments.')
        action=args.get('action')
        if action not in ('open','read','screenshot','click','type','input','key','scroll','back','forward','reload'): raise ChatError('Unknown browser action.')
        if mode=='plan' and action not in ('read','screenshot'): raise ChatError('Plan mode permits only reading the browser. Switch execution mode to control it.')
        for key,value in args.items():
            if key in ('x','y'):
                if type(value) is not int or not 0<=value<=10000: raise ChatError('Invalid browser coordinates.')
            elif key=='shift':
                if type(value) is not bool: raise ChatError('Invalid browser shift modifier.')
            elif not isinstance(value,str) or '\0' in value or len(value)>(8000 if key=='text' else 4096): raise ChatError('Invalid or oversized browser argument.')
        required={'open':{'url'},'type':{'element_id','text'},'input':{'text'},'key':{'key'},'scroll':{'direction'}}.get(action,set())
        if not required<=args.keys() or (action=='click' and not ('element_id' in args or {'x','y'}<=args.keys())): raise ChatError('Browser action is missing required arguments.')
        allowed={'open':{'url'},'read':set(),'screenshot':set(),'click':{'element_id','x','y'},'type':{'element_id','text'},'input':{'text'},'key':{'key','shift'},'scroll':{'direction'},'back':set(),'forward':set(),'reload':set()}[action]|{'action'}
        if set(args)-allowed or ('direction' in args and args['direction'] not in ('up','down')): raise ChatError('Unexpected browser action arguments.')
        from gemini_browser import BROWSER_KEYS
        if action=='key' and args['key'] not in BROWSER_KEYS: raise ChatError('Invalid browser key.')
        return args

    MAX_BROWSER_CONTEXT_BYTES = 24*1024
    MAX_BROWSER_REQUEST_BYTES = 512*1024

    @classmethod
    def _browser_context(cls,result):
        # Allocate the serialized UTF-8 budget to identifiers/elements before page prose.
        if not isinstance(result,dict): return {'error':'Browser returned an invalid result. Read the browser again.'}
        context={'truncated':False,'elements':[],'links':[]}
        def size(value): return len(json.dumps(value,ensure_ascii=False).encode('utf-8'))
        def clipped(value,limit):
            encoded=value.encode('utf-8')
            if len(encoded)>limit:
                context['truncated']=True
                return encoded[:limit].decode('utf-8','ignore')
            return value
        for key in ('supported','active','url','title','error'):
            value=result.get(key)
            if key=='error' and not value and (result.get('supported') is False or result.get('active') is False):
                value='The conversation browser is unavailable. Reopen it and retry.'
            if isinstance(value,bool): context[key]=value
            elif isinstance(value,str): context[key]=clipped(value,2048)
        while size(context)>cls.MAX_BROWSER_CONTEXT_BYTES-64:
            key=max(('url','title','error'),key=lambda name:len(context.get(name,'')))
            context[key]=context[key][:len(context[key])//2]; context['truncated']=True
        for key in ('elements','links'):
            entries=result.get(key,[])
            if not isinstance(entries,list): continue
            if len(entries)>100: context['truncated']=True
            for entry in entries[:100]:
                if not isinstance(entry,dict): continue
                item={}
                # IDs remain exact; omit an invalid oversized identifier rather than corrupting it.
                for name in ('id','element_id','role','tag','type','x','y','text','label','name','href','url'):
                    value=entry.get(name)
                    if not isinstance(value,(str,int,bool)): continue
                    if isinstance(value,str):
                        if name in ('id','element_id'):
                            if len(value.encode('utf-8'))>256:
                                context['truncated']=True; continue
                        else: value=clipped(value,512 if name not in ('href','url') else 1024)
                    item[name]=value
                if not item: continue
                candidate=dict(context); candidate[key]=context[key]+[item]
                # Reserve JSON overhead for the prose field and truncation indicator.
                if size(candidate)>cls.MAX_BROWSER_CONTEXT_BYTES-64:
                    context['truncated']=True; break
                context[key].append(item)
        text=result.get('text')
        if isinstance(text,str):
            remaining=max(0,cls.MAX_BROWSER_CONTEXT_BYTES-size(context)-16)
            text=clipped(text,remaining)
            context['text']=text
            # JSON escaping may expand control characters beyond the raw UTF-8 size.
            while size(context)>cls.MAX_BROWSER_CONTEXT_BYTES:
                context['truncated']=True
                over=size(context)-cls.MAX_BROWSER_CONTEXT_BYTES
                context['text']=context['text'][:-max(1,over)]
        return context

    def _http(self,task,record,messages):
        outcome='failed'; timer=None; deadline=None; tools=[]
        expired=threading.Event()
        def expire():
            expired.set(); self._shutdown(task)
        try:
            if self.browser and not task['cancelled']:
                try: status=self.browser.call(record['id'],'status')
                except Exception: raise ChatError('Cannot read the conversation browser. Reopen the browser and retry.') from None
                if isinstance(status,dict) and status.get('active'): tools=self._browser_tools(record.get('mode','accept-edits'))
            budget=self.BROWSER_DEADLINE if tools else self.DEADLINE
            deadline=time.monotonic()+budget
            timer=threading.Timer(budget,expire); timer.daemon=True; timer.start()
            count=0
            while not task['cancelled']:
                if time.monotonic()>=deadline: raise ChatError('Browser chat deadline exceeded. Retry a smaller task.')
                result=self._http_round(task,record,messages,tools,deadline)
                if result is None: break
                if tools and (expired.is_set() or time.monotonic()>=deadline):
                    raise ChatError('Browser chat deadline exceeded. Retry a smaller task.')
                text,calls=result
                if not calls: outcome='succeeded'; break
                if count+len(calls)>self.MAX_BROWSER_STEPS: raise ChatError('Browser tool step limit reached. Continue with a smaller task.')
                ids=[call['id'] for call in calls]
                if len(ids)!=len(set(ids)): raise ChatError('Local Gemini returned duplicate browser tool call IDs.')
                arguments=[self._browser_arguments(call,record.get('mode','accept-edits')) for call in calls]
                messages.append({'role':'assistant','content':text or None,'tool_calls':calls})
                for call,args in zip(calls,arguments):
                    if task['cancelled']: break
                    if time.monotonic()>=deadline: raise ChatError('Browser chat deadline exceeded. Retry a smaller task.')
                    count+=1; action=args.pop('action')
                    self._event(task,'tool',action,tool_name='gemini_browser',state='RUNNING')
                    try: context=self._browser_context(self.browser.call(record['id'],action,**args))
                    except Exception: context={'error':'Browser action failed. Read the browser again or reopen it before retrying.'}
                    if task['cancelled']: break
                    if context.get('supported') is False or context.get('active') is False:
                        context.setdefault('error','The conversation browser is unavailable. Reopen it and retry.')
                    self._event(task,'tool',context.get('error',action+' completed'),tool_name='gemini_browser',state='DONE',browser_updated=True)
                    messages.append({'role':'tool','tool_call_id':call['id'],'content':json.dumps(context,ensure_ascii=False)})
        except Exception as error:
            if not task['cancelled']:
                if tools and deadline is not None and (expired.is_set() or time.monotonic()>=deadline):
                    task['error']='Browser chat deadline exceeded. Retry a smaller task.'
                else:
                    task['error']=str(error)[:4096] if isinstance(error,ChatError) else 'Cannot complete the local Gemini stream. Check account connectivity and retry.'
        finally:
            if timer: timer.cancel()
            self._finish(task,outcome)

    def _http_round(self,task,record,messages,tools,deadline):
        connection=None; calls={}; terminal=None; round_text=''
        try:
            parsed=urlsplit(self.accounts[record['account']]['base_url'])
            if parsed.scheme!='http' or parsed.hostname not in ('127.0.0.1','localhost','::1') or parsed.username or parsed.password:
                raise ChatError('Chat requires a configured loopback HTTP account endpoint.')
            connection=HTTPConnection(parsed.hostname,parsed.port,timeout=5)
            connection.connect()
            with self.lock:
                task['socket']=connection.sock
                if task['cancelled']: self._shutdown(task); return
            remaining=deadline-time.monotonic()
            if remaining<=0: raise ChatError('Browser chat deadline exceeded. Retry a smaller task.')
            connection.sock.settimeout(remaining)
            payload={'model':record['model'],'messages':messages,'stream':True}
            if tools: payload['tools']=tools
            body=json.dumps(payload,ensure_ascii=False).encode()
            if tools and len(body)>self.MAX_BROWSER_REQUEST_BYTES:
                raise ChatError('Browser chat request exceeds the 512 KiB context limit. Start a new conversation with a smaller question.')
            path=parsed.path.rstrip('/')+'/chat/completions'
            connection.request('POST',path,body,{'Content-Type':'application/json','Accept':'text/event-stream'})
            response=connection.getresponse()
            if response.status!=200: raise ChatError('Local Gemini account returned HTTP '+str(response.status)+'. Check account availability and retry.')
            pending=b''; data=[]; total=0; finished=False
            def frame(lines):
                nonlocal finished, terminal, round_text
                if not lines: return
                raw=b'\n'.join(lines).decode('utf-8')
                if raw.strip()=='[DONE]': finished=True; return
                try: item=json.loads(raw)
                except ValueError: raise ChatError('Local Gemini stream returned invalid JSON.') from None
                if not isinstance(item,dict) or 'error' in item:
                    raise ChatError('Local Gemini stream reported an error. Check account availability and retry.')
                choices=item.get('choices')
                if not isinstance(choices,list): raise ChatError('Local Gemini stream has invalid choices.')
                if not choices: return
                choice=choices[0]
                if not isinstance(choice,dict) or not isinstance(choice.get('delta',{}),dict): raise ChatError('Local Gemini stream has invalid content.')
                fragments=choice.get('delta',{}).get('tool_calls',[])
                if not isinstance(fragments,list): raise ChatError('Local Gemini returned malformed browser tool calls.')
                for fragment in fragments:
                    if not tools or not isinstance(fragment,dict): raise ChatError('Local Gemini returned an unexpected tool call.')
                    index=fragment.get('index')
                    if type(index) is not int or not 0<=index<8: raise ChatError('Invalid browser tool call index.')
                    call=calls.setdefault(index,{'id':'','type':'function','function':{'name':'','arguments':''}})
                    if fragment.get('type','function')!='function': raise ChatError('Unknown browser tool call type.')
                    function=fragment.get('function',{})
                    if not isinstance(function,dict): raise ChatError('Malformed browser tool function.')
                    for target,key,value in ((call,'id',fragment.get('id','')),(call['function'],'name',function.get('name','')),(call['function'],'arguments',function.get('arguments',''))):
                        if not isinstance(value,str): raise ChatError('Malformed browser tool call fragment.')
                        target[key]+=value
                        if len(target[key])>(32768 if key=='arguments' else 128): raise ChatError('Browser tool call exceeds the size limit.')
                text=choice.get('delta',{}).get('content','')
                if text is None: text=''
                if not isinstance(text,str) or '\0' in text: raise ChatError('Local Gemini stream returned invalid text.')
                if text:
                    round_text+=text
                    diagnostic=provider_error(task['answer']+text)
                    if diagnostic:
                        with self.lock:
                            task['answer']=''
                            task['events']=[event for event in task['events'] if event['type']!='assistant_delta']
                        raise ChatError(diagnostic)
                    if len((task['answer']+text).encode())>self.MAX_ANSWER: raise ChatError('Answer exceeds the output limit. Reduce the question scope.')
                    with self.lock:
                        task['answer']+=text
                        for offset in range(0,len(text),4096): self._event(task,'assistant_delta',text[offset:offset+4096])
                        self._persist(task)
                reason=choice.get('finish_reason')
                if reason is not None:
                    terminal=reason
                    if reason not in ('stop','end_turn','tool_calls'): raise ChatError('Local Gemini answer stopped before completion ('+str(reason)[:32]+'). Retry with a smaller request.')
                    finished=True
            while not task['cancelled']:
                chunk=response.read1(8192)
                if not chunk: break
                total+=len(chunk)
                if total>8*1024*1024: raise ChatError('Local Gemini stream exceeds the response limit.')
                pending+=chunk
                if len(pending)>262144: raise ChatError('Local Gemini stream event exceeds the size limit.')
                while b'\n' in pending:
                    line,pending=pending.split(b'\n',1); line=line.rstrip(b'\r')
                    if not line:
                        frame(data); data=[]
                    elif line.startswith(b'data:'): data.append(line[5:].lstrip(b' '))
                if finished: break
            if data: frame(data)
            if task['cancelled']: return None
            if calls:
                if terminal!='tool_calls': raise ChatError('Local Gemini tool calls ended without a tool completion marker.')
                return round_text,[calls[index] for index in sorted(calls)]
            if terminal=='tool_calls': raise ChatError('Local Gemini requested tools without a tool call.')
            if not finished or not round_text.strip(): raise ChatError('Local Gemini stream ended without a finished answer. Retry this turn.')
            return round_text,[]
        finally:
            self._shutdown(task)
            if connection: connection.close()
            with self.lock: task['socket']=None

    def _monitor_project(self,task):
        cursor='0'; outcome='failed'
        try:
            while True:
                if task['cancelled']: self.projects.cancel(task['project_task_id'])
                snapshot=self.projects.status(task['project_task_id'],cursor)
                cursor=snapshot['cursor']
                with self.lock:
                    for key in ('phase','elapsed_ms','first_output_ms','changes_complete'):
                        if key in snapshot: task[key]=deepcopy(snapshot[key])
                    for event in snapshot['events']:
                        extra={key:event[key] for key in ('step_index','tool_name','state','step_type') if key in event}
                        delta=event.get('text_delta')
                        if isinstance(delta,str) and delta:
                            task['answer']=(task['answer']+delta)[:self.MAX_ANSWER]
                            self._event(task,'assistant_delta',delta,**extra)
                        else: self._event(task,'tool' if extra.get('tool_name') else event['type'],event['text'],**extra)
                    for key in ('error','changes','changes_supported','session_id'): task[key]=deepcopy(snapshot.get(key,task[key]))
                    if snapshot['status']!='running':
                        outcome=snapshot['status']
                        task['answer']=snapshot.get('answer','')[:self.MAX_ANSWER]
                        if outcome=='succeeded':
                            diagnostic=provider_error(task['answer'])
                            if diagnostic:
                                outcome='failed'; task['error']=diagnostic; task['answer']=''
                                task['events']=[event for event in task['events'] if event['type']!='assistant_delta']
                            elif not task['answer'].strip():
                                outcome='failed'; task['error']='Project runtime returned an empty answer. Retry this turn.'
                        break
                    self._persist(task)
                time.sleep(.05)
        except Exception as error:
            task['error']=str(error)[:4096] if isinstance(error,(ProjectError,HistoryError)) else 'Cannot monitor the project turn. Check local runtime and retry.'
            # Cancellation requests are not terminal: wait for the runtime's cleanup snapshot.
            # If the controller temporarily cannot report status, retain the monitor and busy gate.
            while True:
                try:
                    self.projects.cancel(task['project_task_id'])
                    if self.projects.status(task['project_task_id'])['status']!='running': break
                except Exception:
                    pass
                time.sleep(.1)
        finally: self._finish(task,outcome)

    def status(self,task_id,after='0'):
        if not isinstance(after,str) or not re.fullmatch(r'[0-9]{1,20}',after): raise ChatError('Progress cursor must be a decimal string.')
        with self.lock:
            if not isinstance(task_id,str) or task_id not in self.tasks:
                self._unknown_task(task_id)
            task=self.tasks[task_id]
            return {key:deepcopy(task[key]) for key in ('id','status','session_id','answer','error','changes','changes_supported','conversation_id','turn_id','context_info','phase','first_output_ms','changes_complete')} | {
                'elapsed_ms':self._elapsed(task),
                'queued_messages':self.store.get(task['conversation_id'])['queued_messages'],'next_task_id':task.get('next_task_id',''),
                'cursor':str(task['sequence']),'events':[deepcopy(e) for e in task['events'] if e['sequence']>int(after)]}

    def cancel(self,task_id):
        with self.lock:
            if not isinstance(task_id,str) or task_id not in self.tasks:
                self._unknown_task(task_id)
            task=self.tasks[task_id]
            if task['status']=='running':
                task['cancelled']=True; self._shutdown(task)
                if task['project_task_id']: self.projects.cancel(task['project_task_id'])
            return self.status(task_id)

    def _unknown_task(self,task_id):
        owner=self.store.job_owner()
        if owner and owner['task_id']==task_id:
            raise ChatError('This turn is owned by another window. Read its saved conversation here; poll or stop it in the owning window.')
        raise ChatError('Unknown chat turn. Reopen its conversation.')

    def close(self):
        with self.lock:
            self.closed=True; tasks=list(self.tasks.values())
            legacy=list(self.legacy_projects.values())
            for task in tasks: self.cancel(task['id'])
            for job in legacy:
                try: self.projects.cancel(job['id'])
                except ProjectError: pass
        for task in tasks:
            if task['thread']: task['thread'].join(timeout=8)
        for job in legacy:
            if job['thread']: job['thread'].join(timeout=8)
