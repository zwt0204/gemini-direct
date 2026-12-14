"""Private, bounded, atomic records for Gemini Direct (never native AGY history)."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid


class HistoryError(Exception):
    """An actionable persistence error safe to display."""


class HistoryStore:
    MAX_RECORD = 24 * 1024 * 1024
    MAX_TOTAL = 128 * 1024 * 1024
    MAX_RECORDS = 200
    MAX_TURNS = 100
    _locks = {}
    _locks_guard = threading.Lock()

    def __init__(self, data_dir=None):
        self.root = Path(data_dir or Path.home() / '.local/share/gemini-web-direct')
        try:
            if self.root.is_symlink():
                raise OSError
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.root.chmod(0o700)
            self.root = self.root.resolve()
        except OSError:
            raise HistoryError('Cannot open private history directory. Check its permissions.') from None
        with self._locks_guard:
            self.lock = self._locks.setdefault(str(self.root), threading.RLock())

    @staticmethod
    def now(): return datetime.now(timezone.utc).isoformat()

    def _job_file(self):
        try:
            fd=os.open(self.root / '.job-lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
            os.fchmod(fd,0o600)
            return fd
        except OSError:
            raise HistoryError('Cannot open the private chat job lease. Check directory permissions.') from None

    def acquire_job(self,task_id):
        """Hold a kernel lease for the worker lifetime, including runtime cleanup."""
        self._path(task_id)
        fd=self._job_file()
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise HistoryError('A chat turn is running in another window. Stop it there or wait for completion.') from None
        except OSError:
            os.close(fd)
            raise HistoryError('Cannot acquire the private chat job lease. Check directory permissions.') from None
        try:
            raw=json.dumps({'task_id':task_id,'pid':os.getpid()}).encode()
            os.ftruncate(fd,0)
            if os.pwrite(fd,raw,0)!=len(raw): raise OSError
            os.fsync(fd)
            return fd
        except OSError:
            self.release_job(fd)
            raise HistoryError('Cannot save chat job ownership. Check disk space and permissions.') from None

    @staticmethod
    def release_job(fd):
        if fd is not None:
            try: fcntl.flock(fd,fcntl.LOCK_UN)
            finally: os.close(fd)

    def job_owner(self):
        """Metadata is trusted only while its lease is held; PID liveness alone is insufficient."""
        fd=self._job_file()
        try:
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    owner=json.loads(os.pread(fd,1024,0))
                    if not isinstance(owner,dict) or not isinstance(owner.get('pid'),int) or owner['pid']<=0 or not isinstance(owner.get('task_id'),str) or not re.fullmatch(r'[0-9a-f]{32}',owner['task_id']):
                        raise ValueError
                    return owner
                except (ValueError,UnicodeError,OSError):
                    # Never turn a held but temporarily unreadable lease into a destructive recovery.
                    return {'task_id':None,'pid':None}
            else:
                fcntl.flock(fd,fcntl.LOCK_UN)
                return None
        finally: os.close(fd)

    @contextmanager
    def transaction(self):
        # The process lock covers read/modify/write; flock covers independent MCP processes.
        with self.lock:
            try:
                fd = os.open(self.root / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                os.fchmod(fd, 0o600)
            except OSError:
                raise HistoryError('Cannot lock private history. Check directory permissions.') from None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _path(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r'[0-9a-f]{32}', identifier):
            raise HistoryError('Choose a valid saved conversation.')
        return self.root / (identifier + '.json')

    def _validate(self, record):
        if not isinstance(record, dict): raise HistoryError('Invalid conversation record.')
        record.setdefault('mode','accept-edits'); record.setdefault('effort','medium'); record.setdefault('archived',False)
        if record['mode'] not in ('auto','accept-edits','plan'): raise HistoryError('Invalid execution mode.')
        if record['effort'] not in ('none','low','medium','high','xhigh','max'): raise HistoryError('Invalid reasoning effort.')
        if not isinstance(record['archived'],bool): raise HistoryError('Invalid archive setting.')
        queue=record.setdefault('queued_messages',[])
        if not isinstance(queue,list) or len(queue)>10: raise HistoryError('Invalid message queue.')
        queue_ids=set()
        for item in queue:
            if not isinstance(item,dict) or set(item)!={'id','prompt','attachments'}: raise HistoryError('Invalid queued message.')
            self._path(item['id'])
            if item['id'] in queue_ids: raise HistoryError('Duplicate queued message.')
            queue_ids.add(item['id'])
            prompt=item['prompt']; files=item['attachments']
            if not isinstance(prompt,str) or not prompt.strip() or '\0' in prompt or len(prompt)>65536: raise HistoryError('Invalid queued prompt.')
            if not isinstance(files,list) or len(files)>5: raise HistoryError('Invalid queued attachments.')
            total=0
            for file in files:
                if not isinstance(file,dict) or set(file)!={'name','mime','content'}: raise HistoryError('Queue supports text attachments only.')
                name=file['name']; mime=file['mime']; content=file['content']
                if not isinstance(name,str) or not name.strip() or len(name)>200 or any(c in name for c in ('/','\\','\0')): raise HistoryError('Invalid queued attachment name.')
                if not isinstance(mime,str) or len(mime)>100 or mime.startswith('image/'): raise HistoryError('Invalid queued attachment type.')
                if not isinstance(content,str) or '\0' in content: raise HistoryError('Invalid queued attachment content.')
                total+=len(content.encode('utf-8'))
            if total>49152 or len((prompt+''.join('\n\nAttached file: '+f['name']+'\n'+f['content'] for f in files)).encode('utf-8'))>65536-128: raise HistoryError('Queued message exceeds prompt budget.')
        self._path(record.get('id'))
        for key, limit in (('title',200), ('model',100), ('account',100), ('project_path',4096),
                           ('updated_at',100), ('native_session_id',200), ('active_task_id',32)):
            value = record.get(key)
            if not isinstance(value,str) or len(value)>limit or '\0' in value:
                raise HistoryError('Invalid conversation ' + key + '.')
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,100}',record['model']): raise HistoryError('Invalid conversation model.')
        sid = record['native_session_id']
        if sid and not re.fullmatch(r'[A-Za-z0-9._-]{1,200}',sid): raise HistoryError('Invalid native session binding.')
        if not isinstance(record.get('manual_title'),bool): raise HistoryError('Invalid title setting.')
        turns=record.get('turns')
        if not isinstance(turns,list) or len(turns)>self.MAX_TURNS: raise HistoryError('Conversation turn limit reached. Start a new chat.')
        seen=set()
        for turn in turns:
            if not isinstance(turn,dict): raise HistoryError('Invalid saved turn.')
            self._path(turn.get('id'))
            if turn['id'] in seen: raise HistoryError('Duplicate saved turn.')
            seen.add(turn['id'])
            for key,limit in (('question',65536),('answer',262144),('error',4096),('task_id',32)):
                if not isinstance(turn.get(key),str) or len(turn[key])>limit or '\0' in turn[key]:
                    raise HistoryError('Invalid saved turn ' + key + '.')
            if turn.get('status') not in ('running','succeeded','failed','cancelled'): raise HistoryError('Invalid saved turn status.')
            for key,limit in (('attachments',5),('events',256),('changes',200)):
                if not isinstance(turn.get(key),list) or len(turn[key])>limit: raise HistoryError('Invalid saved turn '+key+'.')
            for attachment in turn['attachments']:
                if not isinstance(attachment,dict) or not isinstance(attachment.get('name'),str) or len(attachment['name'])>200:
                    raise HistoryError('Invalid saved attachment.')
                mime=attachment.get('mime')
                if not isinstance(mime,str) or len(mime)>100: raise HistoryError('Invalid saved attachment type.')
                content=attachment.get('content',attachment.get('data'))
                if not isinstance(content,str) or '\0' in content or len(content)>2800000:
                    raise HistoryError('Invalid saved attachment content.')
            for event in turn['events']:
                if not isinstance(event,dict) or not isinstance(event.get('sequence'),int) or not isinstance(event.get('type'),str) or not isinstance(event.get('text'),str) or len(event['text'])>4096:
                    raise HistoryError('Invalid saved event.')
        try:
            raw=json.dumps(record,ensure_ascii=False,allow_nan=False).encode('utf-8')
        except (TypeError,ValueError,UnicodeError): raise HistoryError('Invalid conversation data.') from None
        if len(raw)>self.MAX_RECORD: raise HistoryError('Conversation storage limit reached. Start a new chat or remove attachments.')
        return raw

    def _read(self, identifier):
        path=self._path(identifier)
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd,'rb') as stream: raw=stream.read(self.MAX_RECORD+1)
            if len(raw)>self.MAX_RECORD: raise ValueError
            record=json.loads(raw)
            self._validate(record)
            if record['id']!=identifier: raise ValueError
            return record
        except FileNotFoundError: raise HistoryError('Conversation does not exist. Refresh History.') from None
        except (OSError,ValueError,UnicodeError,HistoryError):
            raise HistoryError('Saved conversation is corrupt or unreadable. Preserve the file and repair or restore it before retrying.') from None

    def get(self, identifier):
        with self.transaction(): return deepcopy(self._read(identifier))

    def list(self):
        with self.transaction():
            paths=list(self.root.glob('*.json'))
            if len(paths)>self.MAX_RECORDS: raise HistoryError('History record limit exceeded. Archive old conversations.')
            return sorted((self._read(path.stem) for path in paths),key=lambda r:r['updated_at'],reverse=True)

    def _save(self,record):
        raw=self._validate(record); target=self._path(record['id'])
        paths=list(self.root.glob('*.json'))
        if not target.exists() and len(paths)>=self.MAX_RECORDS: raise HistoryError('History limit reached. Delete an old conversation.')
        try:
            total=sum(path.stat().st_size for path in paths if path!=target)
            if total+len(raw)>self.MAX_TOTAL: raise HistoryError('Total history storage limit reached. Delete old conversations.')
            fd,name=tempfile.mkstemp(prefix='.conversation-',dir=self.root)
            try:
                with os.fdopen(fd,'wb') as stream:
                    os.fchmod(stream.fileno(),0o600); stream.write(raw); stream.flush(); os.fsync(stream.fileno())
                os.replace(name,target)
                directory=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
                try: os.fsync(directory)
                finally: os.close(directory)
            finally:
                if os.path.exists(name): os.unlink(name)
        except OSError: raise HistoryError('Cannot finish saving history. Check disk space and permissions; preserve the existing file before retrying.') from None
        return deepcopy(record)

    def save(self,record):
        with self.transaction(): return self._save(record)

    def create(self,model='gemini-auto',account='account1',project_path=''):
        record={'id':uuid.uuid4().hex,'title':'New chat','manual_title':False,'model':model,'account':account,
                'project_path':project_path,'updated_at':self.now(),'turns':[], 'native_session_id':'','active_task_id':''}
        return self.save(record)

    def mutate(self,identifier,callback):
        with self.transaction():
            record=self._read(identifier)
            callback(record)
            record['updated_at']=self.now()
            return self._save(record)

    def delete(self,identifier):
        with self.transaction():
            record=self._read(identifier)
            if record['active_task_id']: raise HistoryError('Wait for the active turn or stop it before deleting this conversation.')
            try: self._path(identifier).unlink()
            except OSError: raise HistoryError('Cannot delete conversation. Check directory permissions.') from None
