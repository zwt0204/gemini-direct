import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_chat_state import ChatState, ChatError
from gemini_project import ProjectError, ProjectManager, map_project_path

class Server(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append((self.path, body))
        prompt = body['messages'][-1]['content']
        if prompt == 'http-error':
            self.send_response(503); self.end_headers(); self.wfile.write(b'private api_key=secret'); return
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
        if prompt == 'stall':
            self.wfile.flush(); self.server.release.wait(8); return
        responses={
            'provider-error':'[ERROR] after 3 attempts: Google Gemini Web returned an error (BardErrorInfo code [13 1100]). api_key=private-value; request included 1 uploaded file.',
            'ordinary-error':'[ERROR] This is an example application log line.',
            'fenced-error':'```text\n[ERROR] after 3 attempts: Google Gemini Web returned an error (BardErrorInfo code [13 1100]).\n```',
            'quoted-error':'The user pasted [ERROR] after 3 attempts: Google Gemini Web returned an error (BardErrorInfo code [13 1100]).',
        }
        chunks = [b'data: {"choices":[{"delta":{"content":"Hello ', '世'.encode()[:1], '世'.encode()[1:], b'", "role":"assistant"}}]}\n\n',
                  b'data: {"choices":[{"delta":{"content":"!"},"finish_reason":"stop"}]}\n\n', b'data: [DONE]\n\n']
        if isinstance(prompt,str) and prompt in responses:
            value=responses[prompt]
            chunks=[('data: '+json.dumps({'choices':[{'delta':{'content':value[:9]}}]})+'\n\n').encode(),
                    ('data: '+json.dumps({'choices':[{'delta':{'content':value[9:]},'finish_reason':'stop'}]})+'\n\n').encode(),
                    b'data: [DONE]\n\n']
        if prompt == 'broken': chunks = [b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n']
        try:
            for chunk in chunks: self.wfile.write(chunk); self.wfile.flush(); time.sleep(.005)
        except (BrokenPipeError, ConnectionResetError): pass

class FakeProjects:
    MAX_TEXT = 65536
    def __init__(self): self.calls = []; self.restores = []; self.tasks = {}; self.closed = False
    def open_project(self, path): return {'id': 'project1', 'path': str(Path(path).resolve()), 'name': 'project', 'files': []}
    def project_from_prompt(self, prompt): return None
    def restore_session(self, project_id, session_id, account, model, project_path):
        self.restores.append((project_id, session_id, account, model, project_path))
    def start(self, project_id, prompt, **kw):
        self.calls.append((prompt, kw)); self.tasks['p'+str(len(self.calls))] = {'status':'running'}
        return {'id':'p'+str(len(self.calls)), 'status':'running'}
    def status(self, task_id, after='0'):
        return {'id':task_id, 'status':self.tasks[task_id]['status'], 'session_id':'verified-session', 'cursor':'1',
                'events':[{'sequence':1,'type':'progress','text':'work','text_delta':'work'}] if after == '0' else [],
                'answer':'project answer', 'error':'', 'changes':[], 'changes_supported':False}
    def cancel(self, task_id): self.tasks[task_id]['status']='cancelled'; return self.status(task_id)
    def close(self): self.closed = True

class ChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = ThreadingHTTPServer(('127.0.0.1',0), Server)
        self.server.daemon_threads = True; self.server.requests=[]; self.server.release=threading.Event()
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
        self.projects=FakeProjects()
        self.accounts={'account1':{'base_url':f'http://127.0.0.1:{self.server.server_port}/openai/v1'}}
        self.chat=ChatState(self.accounts,self.projects,self.tmp.name)
    def tearDown(self):
        self.chat.close(); self.server.release.set(); self.server.shutdown(); self.server.server_close(); self.tmp.cleanup()
    def create(self, **kw): return self.chat.history('create',data=json.dumps(kw))
    def finish(self, task):
        for _ in range(300):
            state=self.chat.status(task['id'])
            if state['status'] != 'running': return state
            time.sleep(.01)
        self.fail('task did not finish')
    def queue(self,conv,prompt):
        return self.chat.history('enqueue',conv['id'],data=json.dumps({'prompt':prompt,'attachments':[]}))
    def local_file(self, name='data.tsv'):
        root=Path(self.tmp.name)/'local-project'
        root.mkdir(exist_ok=True)
        target=root/name
        target.write_text('id\tvalue\n1\tfirst\n2\tlast\n')
        manager=ProjectManager(self.accounts)
        manager.start=self.projects.start
        manager.status=lambda task_id, after='0': self.projects.status(task_id,after) | {'session_id':''}
        manager.cancel=self.projects.cancel
        self.chat.projects=manager
        return target
    def test_explicit_local_file_starts_project_executor_and_returns_scope(self):
        target=self.local_file('selected products.tsv')
        conv=self.create()
        question='"'+str(target)+'" Split the last two records into part4 and part5.'
        task=self.chat.start(conv['id'],question)
        self.assertEqual(len(self.projects.calls),1)
        self.assertEqual(task['project']['path'],str(target.parent))
        self.assertIn('selected products.tsv',[f['name'] for f in task['project']['files']])
        saved=self.chat.store.get(conv['id'])
        self.assertEqual(saved['project_path'],str(target.parent))
        self.assertEqual(saved['turns'][-1]['question'],question)
        self.assertIn(question,self.projects.calls[0][0])
        self.assertEqual(self.server.requests,[])
        self.projects.tasks['p1']['status']='succeeded'
        self.finish(task)
        followup=self.chat.start(conv['id'],'Read the same local file again.')
        self.assertEqual(len(self.projects.calls),2)
        self.projects.tasks['p2']['status']='succeeded'
        self.finish(followup)
    def test_explicit_windows_file_reuses_local_drive_mapping(self):
        from unittest.mock import patch
        target=self.local_file()
        windows=r'D:\projects\demo\data.tsv'
        with patch('gemini_project.map_project_path',side_effect=lambda value: str(target) if value==windows else map_project_path(value)):
            task=self.chat.start(self.create()['id'],'"'+windows+'" 从这个里面把最后两个拆成part4和part5')
        self.assertEqual(len(self.projects.calls),1)
        self.assertEqual(task['project']['path'],str(target.parent))
        self.assertIn(str(target),self.projects.calls[0][0])
        self.assertNotIn(windows,self.projects.calls[0][0])
        self.assertEqual(self.chat.store.get(task['conversation_id'])['turns'][-1]['question'],'"'+windows+'" 从这个里面把最后两个拆成part4和part5')
        self.projects.tasks['p1']['status']='succeeded'
        self.finish(task)
    def test_bare_local_file_and_explicit_directory_select_project_executor(self):
        target=self.local_file()
        for path in (target,target.parent):
            with self.subTest(path=path):
                task=self.chat.start(self.create()['id'],str(path)+' Read the project files.')
                project_task=self.projects.tasks.get('p'+str(len(self.projects.calls)))
                if project_task: project_task['status']='succeeded'
                self.finish(task)
                self.assertEqual(task.get('project',{}).get('path'),str(target.parent))
        self.assertEqual(len(self.projects.calls),2)
        self.assertEqual(self.server.requests,[])
    def test_local_path_retry_preserves_earlier_chat_turns(self):
        target=self.local_file()
        conv=self.create()
        self.finish(self.chat.start(conv['id'],'earlier context'))
        self.finish(self.chat.start(conv['id'],'old refusal'))
        previous=self.chat.store.get(conv['id'])['turns']
        task=self.chat.start(conv['id'],'"'+str(target)+'" Read this file.',replace_turn=previous[-1]['id'])
        self.assertEqual(len(self.projects.calls),1)
        saved=self.chat.store.get(conv['id'])
        self.assertEqual(saved['turns'][0],previous[0])
        self.assertEqual(len(saved['turns']),2)
        self.assertEqual(saved['project_path'],str(target.parent))
        self.assertIn('earlier context',self.projects.calls[0][0])
        self.projects.tasks['p1']['status']='succeeded'
        self.finish(task)
    def test_queued_local_path_binds_project_only_when_started(self):
        target=self.local_file()
        conv=self.create()
        queued=self.queue(conv,'"'+str(target)+'" Read this file.')['queued_messages'][0]
        self.assertEqual(self.chat.store.get(conv['id'])['project_path'],'')
        task=self.chat.history('start_queued',conv['id'],data=json.dumps({'queue_id':queued['id']}))
        self.assertEqual(len(self.projects.calls),1)
        self.assertEqual(self.chat.store.get(conv['id'])['project_path'],str(target.parent))
        self.assertEqual(self.chat.store.get(conv['id'])['queued_messages'],[])
        self.projects.tasks['p1']['status']='succeeded'
        self.finish(task)
    def test_missing_local_path_fails_before_inference_without_changing_history(self):
        target=self.local_file().with_name('missing.tsv')
        conv=self.create()
        original=self.chat.store.get(conv['id'])
        with self.assertRaises(ChatError):
            self.chat.start(conv['id'],'"'+str(target)+'" Read this file.')
        self.assertEqual(self.chat.store.get(conv['id']),original)
        self.assertEqual(self.projects.calls,[])
        self.assertEqual(self.server.requests,[])
    def test_blocked_local_path_cannot_implicitly_open_a_project(self):
        target=self.local_file('secrets.json')
        conv=self.create()
        with self.assertRaises(ChatError):
            self.chat.start(conv['id'],'"'+str(target)+'" Read this file.')
        self.assertEqual(self.chat.store.get(conv['id'])['project_path'],'')
        self.assertEqual(self.projects.calls,[])
        self.assertEqual(self.server.requests,[])
    def test_local_file_symlink_cannot_expand_scope_outside_its_parent(self):
        target=self.local_file()
        outside=target.parent.parent/'outside.tsv'
        outside.write_text('id\n1\n')
        link=target.with_name('linked.tsv')
        link.symlink_to(outside)
        conv=self.create()
        with self.assertRaises(ChatError):
            self.chat.start(conv['id'],'"'+str(link)+'" Read this file.')
        self.assertEqual(self.chat.store.get(conv['id'])['project_path'],'')
        self.assertEqual(self.projects.calls,[])
        self.assertEqual(self.server.requests,[])
    def test_expanded_local_path_budget_is_checked_before_saving_or_inference(self):
        target=self.local_file()
        directory=target.parent/('x'*100)/('y'*100)/('z'*100)
        directory.mkdir(parents=True)
        (directory/'data.tsv').write_text('id\n1\n')
        alias=target.parent.parent/'short'
        alias.symlink_to(directory,target_is_directory=True)
        self.chat.MAX_PROMPT=1024
        prefix='"'+str(alias/'data.tsv')+'" Read this file. '
        question=prefix+'x'*(self.chat.MAX_PROMPT-128-len(prefix.encode('utf-8')))
        conv=self.create()
        original=self.chat.store.get(conv['id'])
        with self.assertRaises(ChatError):
            self.chat.start(conv['id'],question)
        self.assertEqual(self.chat.store.get(conv['id']),original)
        self.assertEqual(self.projects.calls,[])
        self.assertEqual(self.server.requests,[])
    def test_local_path_project_rejects_raster_attachments_before_inference(self):
        target=self.local_file()
        conv=self.create()
        with self.assertRaises(ChatError):
            self.chat.start(conv['id'],'"'+str(target)+'" Read this file.',json.dumps([{'name':'a.png','mime':'image/png','data':'AA=='}]))
        self.assertEqual(self.chat.store.get(conv['id'])['project_path'],'')
        self.assertEqual(self.projects.calls,[])
        self.assertEqual(self.server.requests,[])
    def test_path_in_explanatory_text_or_code_does_not_select_a_project(self):
        target=self.local_file()
        for question in ('Explain the string "'+str(target)+'".', '```text\n'+str(target)+'\n```\nExplain this example.', 'data.tsv is a filename.'):
            conv=self.create()
            self.finish(self.chat.start(conv['id'],question))
            self.assertEqual(self.chat.store.get(conv['id'])['project_path'],'')
        self.assertEqual(self.projects.calls,[])
        self.assertEqual(len(self.server.requests),3)
    def test_explicit_other_path_does_not_replace_a_selected_project(self):
        target=self.local_file()
        selected=target.parent/'selected'
        selected.mkdir()
        conv=self.create(project_path=str(selected))
        task=self.chat.start(conv['id'],'"'+str(target)+'" Read this file.')
        self.assertEqual(self.chat.store.get(conv['id'])['project_path'],str(selected))
        self.assertEqual(len(self.projects.calls),1)
        self.assertEqual(self.server.requests,[])
        self.projects.tasks['p1']['status']='succeeded'
        self.finish(task)
    def test_fork_can_include_completed_answer_without_overwriting_original(self):
        conv=self.create()
        self.finish(self.chat.start(conv['id'],'first'))
        self.finish(self.chat.start(conv['id'],'second'))
        original=self.chat.history('get',conv['id'])
        clone=self.chat.history('fork',conv['id'],data=json.dumps({'turn_id':original['turns'][1]['id'],'include_target':True}))
        self.assertEqual(len(clone['turns']),2)
        self.assertEqual(clone['turns'][1]['answer'],original['turns'][1]['answer'])
        self.assertNotEqual(clone['turns'][1]['id'],original['turns'][1]['id'])
        self.assertEqual(clone['native_session_id'],'')
        self.assertEqual(self.chat.history('get',conv['id'])['turns'],original['turns'])
        with self.assertRaises(ChatError): self.chat.history('fork',conv['id'],data=json.dumps({'turn_id':original['turns'][1]['id'],'include_target':'yes'}))
    def test_queue_success_order_and_explicit_start(self):
        conv=self.create()
        queued=self.queue(conv,'first')['queued_messages'][0]
        self.queue(conv,'second')
        task=self.chat.history('start_queued',conv['id'],data=json.dumps({'queue_id':queued['id']}))
        first=self.finish(task)
        self.assertTrue(first['next_task_id'])
        self.finish({'id':first['next_task_id']})
        saved=self.chat.history('get',conv['id'])
        self.assertEqual([t['question'] for t in saved['turns']],['first','second'])
        self.assertEqual(saved['queued_messages'],[])
        with self.assertRaises(ChatError):
            self.chat.history('start_queued',conv['id'],data=json.dumps({'queue_id':queued['id']}))
    def test_queue_failed_and_cancelled_pause(self):
        for prompt in ('http-error','stall'):
            conv=self.create(); task=self.chat.start(conv['id'],prompt)
            self.queue(conv,'pending')
            if prompt=='stall': self.chat.cancel(task['id'])
            state=self.finish(task)
            self.assertEqual(state['next_task_id'],'')
            self.assertEqual(len(self.chat.history('get',conv['id'])['queued_messages']),1)
    def test_queue_bounds_and_text_only(self):
        conv=self.create()
        for options in ({'prompt':''},{'prompt':'x'*65536},{'prompt':'x','attachments':[{'name':'a.png','mime':'image/png','data':'AA=='}]}):
            with self.assertRaises(ChatError): self.chat.history('enqueue',conv['id'],data=json.dumps(options))
        for i in range(10): self.queue(conv,str(i))
        with self.assertRaises(ChatError): self.queue(conv,'overflow')
        queued=self.chat.history('get',conv['id'])['queued_messages'][0]
        self.chat.history('dequeue',conv['id'],data=json.dumps({'queue_id':queued['id']}))
        self.assertEqual(len(self.chat.history('get',conv['id'])['queued_messages']),9)
    def test_queue_restart_does_not_replay(self):
        conv=self.create(); self.queue(conv,'pending')
        self.chat.close()
        self.chat=ChatState(self.accounts,self.projects,self.tmp.name)
        self.assertEqual(len(self.chat.history('get',conv['id'])['queued_messages']),1)
        self.assertEqual(self.server.requests,[])
    def test_queue_dequeue_race_does_not_start_removed_item(self):
        conv=self.create(); queued=self.queue(conv,'pending')['queued_messages'][0]
        original=self.chat.start
        other=ChatState(self.accounts,FakeProjects(),self.tmp.name)
        def racing_start(*args,**kwargs):
            other.history('dequeue',conv['id'],data=json.dumps({'queue_id':queued['id']}))
            return original(*args,**kwargs)
        self.chat.start=racing_start
        try:
            with self.assertRaises(ChatError):
                self.chat.history('start_queued',conv['id'],data=json.dumps({'queue_id':queued['id']}))
            self.assertEqual(self.server.requests,[])
            self.assertEqual(self.chat.history('get',conv['id'])['turns'],[])
        finally: self.chat.start=original; other.close()
    def test_queue_orphan_recovery_pauses_pending(self):
        conv=self.create(); self.queue(conv,'pending')
        self.chat.store.mutate(conv['id'],lambda r:r.update(active_task_id='a'*32))
        saved=self.chat.history('get',conv['id'])
        self.assertEqual(saved['active_task_id'],'')
        self.assertEqual(len(saved['queued_messages']),1)
        self.assertEqual(self.server.requests,[])

    def test_queue_foreign_controller_readonly(self):
        conv=self.create(); task=self.chat.start(conv['id'],'stall')
        other=ChatState(self.accounts,FakeProjects(),self.tmp.name)
        try:
            with self.assertRaises(ChatError): other.history('enqueue',conv['id'],data='{"prompt":"foreign"}')
            self.assertTrue(other.history('get',conv['id'])['read_only'])
        finally: other.close()
        self.chat.cancel(task['id']); self.finish(task)

    def test_sse_unicode_context_persisted_and_edit(self):
        conv=self.create(); task=self.chat.start(conv['id'],'first'); result=self.finish(task)
        self.assertEqual(result['status'],'succeeded'); self.assertEqual(result['answer'],'Hello 世!')
        self.assertEqual(result['events'][0]['type'],'assistant_delta')
        self.assertEqual(self.chat.status(task['id'],result['cursor'])['events'],[])
        saved=self.chat.history('get',conv['id']); self.assertEqual(saved['title'],'first')
        task2=self.chat.start(conv['id'],'second'); self.finish(task2)
        self.assertEqual(len(self.server.requests[-1][1]['messages']),3)
        task3=self.chat.start(conv['id'],'edited',replace_turn=task2['turn_id']); self.finish(task3)
        messages=self.server.requests[-1][1]['messages']
        self.assertEqual(len(messages),3); self.assertEqual(messages[-1]['content'],'edited')
        self.assertNotIn('second',str(messages))
    def test_crud_and_untrusted_session(self):
        with self.assertRaises(ChatError): self.create(native_session_id='evil')
        conv=self.create()
        self.assertEqual(conv['native_session_id'],'')
        self.chat.history('rename',conv['id'],title='Named')
        self.assertEqual(self.chat.history('list')['conversations'][0]['title'],'Named')
        self.chat.history('update',conv['id'],data='{"model":"gemini-fast"}')
        self.assertEqual(self.chat.history('get',conv['id'])['model'],'gemini-fast')
        self.chat.history('delete',conv['id']); self.assertEqual(self.chat.history('list')['conversations'],[])
    def test_error_and_incomplete_do_not_succeed(self):
        for prompt in ('http-error','broken'):
            conv=self.create(); state=self.finish(self.chat.start(conv['id'],prompt))
            self.assertEqual(state['status'],'failed'); self.assertNotIn('secret',state['error'])
            self.assertEqual(self.chat.history('get',conv['id'])['turns'][0]['status'],'failed')

    def test_provider_diagnostic_is_failed_and_excluded_from_context(self):
        conv=self.create(); task=self.chat.start(conv['id'],'provider-error'); state=self.finish(task)
        self.assertEqual(state['status'],'failed')
        self.assertIn('BardErrorInfo code [13 1100]',state['error'])
        self.assertNotIn('private-value',json.dumps(state)); self.assertEqual(state['answer'],'')
        saved=self.chat.history('get',conv['id'])
        self.assertEqual(saved['turns'][0]['status'],'failed'); self.assertEqual(saved['native_session_id'],'')
        self.finish(self.chat.start(conv['id'],'next question'))
        self.assertEqual(len(self.server.requests[-1][1]['messages']),1)
        for prompt in ('ordinary-error','fenced-error','quoted-error'):
            with self.subTest(prompt=prompt):
                result=self.finish(self.chat.start(self.create()['id'],prompt))
                self.assertEqual(result['status'],'succeeded'); self.assertEqual(result['error'],'')
    def test_cancel_blocked_socket_and_single_job(self):
        conv=self.create(); task=self.chat.start(conv['id'],'stall')
        for _ in range(100):
            if self.server.requests: break
            time.sleep(.01)
        other=self.create()
        with self.assertRaises(ChatError): self.chat.start(other['id'],'another')
        with self.assertRaises(ChatError): self.chat.history('delete',conv['id'])
        start=time.monotonic(); self.chat.cancel(task['id']); result=self.finish(task)
        self.assertEqual(result['status'],'cancelled'); self.assertLess(time.monotonic()-start,2)
        self.assertFalse(self.projects.closed)
    def test_attachments_transport_and_limits(self):
        conv=self.create()
        files=[{'name':'code.txt','mime':'text/plain','content':'attached text'},
               {'name':'photo.png','mime':'image/png','data':base64.b64encode(b'fake raster').decode()}]
        self.finish(self.chat.start(conv['id'],'look',json.dumps(files)))
        content=self.server.requests[-1][1]['messages'][-1]['content']
        self.assertEqual(content[1]['type'],'image_url'); self.assertIn('attached text',content[0]['text'])
        for files in ([{'name':'bad','mime':'text/plain','content':'x'*32769}],
                      [{'name':'bad','mime':'image/svg+xml','data':'AA=='}],
                      [{'name':'bad','mime':'text/plain','content':'a\u0000'}]):
            with self.assertRaises(ChatError): self.chat.start(conv['id'],'look',json.dumps(files))

    def test_account_image_capability_rejects_before_request_and_preserves_text(self):
        self.accounts['account1']['supports_images']=False
        conv=self.create()
        expected={'text_attachments':True,'image_attachments':False}
        self.assertEqual(conv['capabilities'],expected)
        listed=self.chat.history('list')
        self.assertEqual(listed['capabilities'],expected)
        self.assertEqual(listed['conversations'][0]['capabilities'],expected)
        image=[{'name':'image.png','mime':'image/png','data':base64.b64encode(b'raster').decode()}]
        with self.assertRaisesRegex(ChatError,'unavailable for this account'):
            self.chat.start(conv['id'],'look',json.dumps(image))
        self.assertEqual(self.server.requests,[])
        self.assertEqual(self.chat.history('get',conv['id'])['turns'],[])
        text=[{'name':'code.txt','mime':'text/plain','content':'hello'}]
        self.assertEqual(self.finish(self.chat.start(conv['id'],'read',json.dumps(text)))['status'],'succeeded')
        self.accounts['account1']['supports_images']=True
        self.assertTrue(self.chat.history('get',conv['id'])['capabilities']['image_attachments'])
        self.assertEqual(self.finish(self.chat.start(conv['id'],'look',json.dumps(image)))['status'],'succeeded')
    def test_project_monitor_restore_and_regenerate(self):
        conv=self.create(project_path=self.tmp.name)
        task=self.chat.start(conv['id'],'first')
        self.projects.tasks['p1']['status']='succeeded'; self.finish(task)
        saved=self.chat.history('get',conv['id']); self.assertEqual(saved['native_session_id'],'verified-session')
        task2=self.chat.start(conv['id'],'second')
        self.assertEqual(self.projects.calls[-1][1]['session_id'],'verified-session')
        self.projects.tasks['p2']['status']='succeeded'; self.finish(task2)
        task3=self.chat.start(conv['id'],'edited',replace_turn=task2['turn_id'])
        self.assertEqual(self.projects.calls[-1][1]['session_id'],''); self.assertNotIn('second',self.projects.calls[-1][0])
        self.projects.tasks['p3']['status']='succeeded'; self.finish(task3)
        with self.assertRaises(ChatError): self.chat.history('update',conv['id'],data='{"project_path":"/other"}')
        self.chat.close(); self.chat=ChatState(self.accounts,self.projects,self.tmp.name)
        self.chat.history('get',conv['id']); self.assertTrue(self.projects.restores)
        with self.assertRaises(ChatError): self.chat.start(conv['id'],'img',json.dumps([{'name':'a','mime':'image/png','data':'AA=='}]))

    def test_project_phase_timing_and_incomplete_changes_survive_history(self):
        original=self.projects.status
        def status(task_id,after='0'):
            result=original(task_id,after)
            result.update(phase='preparing_project',elapsed_ms=12000,first_output_ms=None,changes_complete=False,events=[],answer='')
            if result['status']!='running':
                result.update(phase='finished',elapsed_ms=12500,first_output_ms=12300,answer='project answer')
            return result
        self.projects.status=status
        conv=self.create(project_path=self.tmp.name)
        task=self.chat.start(conv['id'],'read project')
        deadline=time.monotonic()+1
        while time.monotonic()<deadline:
            current=self.chat.status(task['id'])
            if current.get('phase')=='preparing_project' and current.get('elapsed_ms')==12000: break
            time.sleep(.01)
        self.assertEqual(current.get('phase'),'preparing_project')
        self.assertEqual(current.get('elapsed_ms'),12000)
        self.assertIsNone(current.get('first_output_ms'))
        self.projects.tasks['p1']['status']='succeeded'
        result=self.finish(task)
        self.assertEqual(result.get('phase'),'finished')
        self.assertEqual(result.get('elapsed_ms'),12500)
        self.assertEqual(result.get('first_output_ms'),12300)
        self.assertFalse(result.get('changes_complete',True))
        turn=self.chat.history('get',conv['id'])['turns'][-1]
        self.assertFalse(turn.get('changes_complete',True))
        self.assertEqual(turn.get('first_output_ms'),12300)

    def test_plain_chat_reports_first_output_and_freezes_elapsed_time(self):
        task=self.chat.start(self.create()['id'],'hello')
        result=self.finish(task)
        self.assertEqual(result.get('phase'),'finished')
        self.assertIsInstance(result.get('first_output_ms'),int)
        self.assertGreaterEqual(result['elapsed_ms'],result['first_output_ms'])
        self.assertEqual(self.chat.status(task['id'])['elapsed_ms'],result['elapsed_ms'])

    def test_project_success_provider_diagnostic_is_failed(self):
        conv=self.create(project_path=self.tmp.name)
        task=self.chat.start(conv['id'],'work')
        original=self.projects.status
        def status(task_id,after='0'):
            value=original(task_id,after)
            value['answer']='[ERROR] after 3 attempts: Google Gemini Web returned an error (BardErrorInfo code [13 1100]). api_key=private-value'
            return value
        self.projects.status=status
        self.projects.tasks['p1']['status']='succeeded'
        result=self.finish(task)
        self.assertEqual(result['status'],'failed'); self.assertEqual(result['answer'],'')
        self.assertIn('BardErrorInfo code [13 1100]',result['error'])
        self.assertNotIn('private-value',json.dumps(result))
        saved=self.chat.history('get',conv['id'])
        self.assertEqual(saved['native_session_id'],''); self.assertEqual(saved['turns'][0]['status'],'failed')

    def test_failed_project_native_session_is_discarded_and_prefix_rebuilt(self):
        conv=self.create(project_path=self.tmp.name)
        first=self.chat.start(conv['id'],'good question')
        self.projects.tasks['p1']['status']='succeeded'; self.finish(first)
        failed=self.chat.start(conv['id'],'stale failed question')
        self.projects.tasks['p2']['status']='failed'; self.finish(failed)
        saved=self.chat.history('get',conv['id'])
        self.assertEqual(saved['native_session_id'],'')
        retry=self.chat.start(conv['id'],'fresh question',replace_turn=failed['turn_id'])
        prompt,kw=self.projects.calls[-1]
        self.assertEqual(kw['session_id'],''); self.assertIn('good question',prompt)
        self.assertNotIn('stale failed question',prompt)
        self.projects.tasks['p3']['status']='succeeded'; self.finish(retry)

    def test_interrupted_restart_and_legacy_gate(self):
        conv=self.create()
        def interrupted(r):
            r['active_task_id']='a'*32
            r['native_session_id']='discard'
            r['turns']=[{'id':'b'*32,'question':'old','answer':'partial','status':'running',
                         'attachments':[],'events':[],'changes':[],'error':'','task_id':'a'*32}]
        self.chat.store.mutate(conv['id'],interrupted)
        saved=self.chat.history('get',conv['id'])
        self.assertEqual(saved['active_task_id'],''); self.assertEqual(saved['native_session_id'],'')
        self.assertEqual(saved['turns'][0]['status'],'failed')
        self.projects.tasks['legacy']={'status':'running'}
        self.assertTrue(self.chat.is_busy())
        with self.assertRaises(ChatError): self.chat.start(conv['id'],'new')
        self.projects.tasks['legacy']['status']='succeeded'
        self.finish(self.chat.start(conv['id'],'new',replace_turn='b'*32))
        self.assertFalse(self.chat.is_busy())

    def test_model_change_clears_session_and_rebuilds_prefix_byte_budget(self):
        conv=self.create(project_path=self.tmp.name)
        first=self.chat.start(conv['id'],'completed prefix')
        self.projects.tasks['p1']['status']='succeeded'; self.finish(first)
        self.chat.history('update',conv['id'],data='{"model":"gemini-fast"}')
        next_task=self.chat.start(conv['id'],'latest')
        prompt,kw=self.projects.calls[-1]
        self.assertEqual(kw['session_id'],''); self.assertIn('completed prefix',prompt)
        self.projects.tasks['p2']['status']='succeeded'; self.finish(next_task)
        with self.assertRaises(ChatError): self.chat.start(conv['id'],'世'*22000)
        with self.assertRaises(ChatError): self.chat.history('update',conv['id'],data='{"active_task_id":"evil"}')

    def test_cancelled_project_discards_session(self):
        conv=self.create(project_path=self.tmp.name)
        first=self.chat.start(conv['id'],'completed')
        self.projects.tasks['p1']['status']='succeeded'; self.finish(first)
        second=self.chat.start(conv['id'],'cancelled question')
        self.chat.cancel(second['id']); self.assertEqual(self.finish(second)['status'],'cancelled')
        self.assertEqual(self.chat.history('get',conv['id'])['native_session_id'],'')
        retry=self.chat.start(conv['id'],'new question',replace_turn=second['turn_id'])
        prompt,kw=self.projects.calls[-1]
        self.assertEqual(kw['session_id'],''); self.assertNotIn('cancelled question',prompt)
        self.projects.tasks['p3']['status']='succeeded'; self.finish(retry)

    def test_monitor_failure_waits_for_cleanup_before_terminal(self):
        original_status=self.projects.status
        failures=[True]
        def status(task_id,after='0'):
            if failures:
                failures.pop(); raise ProjectError('Transient monitor failure.')
            return original_status(task_id,after)
        self.projects.status=status
        self.projects.cancel=lambda task_id: original_status(task_id)
        conv=self.create(project_path=self.tmp.name)
        task=self.chat.start(conv['id'],'work')
        time.sleep(.2)
        self.assertEqual(self.chat.status(task['id'])['status'],'running')
        self.assertTrue(self.chat.is_busy())
        self.projects.tasks['p1']['status']='cancelled'
        self.assertEqual(self.finish(task)['status'],'failed')

    def test_another_process_cannot_recover_or_cancel_a_live_job(self):
        code='''import json,sys,time
sys.path.insert(0,sys.argv[1])
from gemini_chat_state import ChatState
class Projects:
 tasks={}
 def project_from_prompt(self,prompt): return None
chat=ChatState(json.loads(sys.argv[2]),Projects(),sys.argv[3])
conv=chat.history('create')
chat.store.mutate(conv['id'],lambda r:r.update(native_session_id='server-saved-session'))
task=chat.start(conv['id'],'stall')
print(json.dumps({'conversation_id':conv['id'],'task_id':task['id']}),flush=True)
sys.stdin.read()
chat.close()
'''
        process=subprocess.Popen([sys.executable,'-u','-c',code,str(Path(__file__).resolve().parents[1]),
                                  json.dumps(self.accounts),self.tmp.name],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertTrue(select.select([process.stdout],[],[],5)[0], 'child controller did not start')
            ids=json.loads(process.stdout.readline())
            saved=self.chat.history('get',ids['conversation_id'])
            self.assertEqual(saved['active_task_id'],ids['task_id'])
            self.assertEqual(saved['turns'][-1]['status'],'running')
            self.assertEqual(saved['native_session_id'],'server-saved-session')
            self.assertTrue(saved['read_only']); self.assertEqual(saved['active_owner']['scope'],'other_process')
            with self.assertRaisesRegex(ChatError,'read-only'):
                self.chat.history('rename',ids['conversation_id'],title='Cannot rename an external active turn')
            self.assertTrue(self.chat.is_busy())
            with self.assertRaises(ChatError): self.chat.start(self.create()['id'],'another')
            for operation in (self.chat.status,self.chat.cancel):
                with self.assertRaisesRegex(ChatError,'another window'): operation(ids['task_id'])
            process.terminate(); process.wait(timeout=5)
            recovered=self.chat.history('get',ids['conversation_id'])
            self.assertEqual(recovered['active_task_id'],''); self.assertEqual(recovered['turns'][-1]['status'],'failed')
            self.assertEqual(recovered['native_session_id'],'')
            self.finish(self.chat.start(ids['conversation_id'],'retry',replace_turn=recovered['turns'][-1]['id']))
        finally:
            if process.poll() is None: process.kill(); process.wait(timeout=5)
            for stream in (process.stdin,process.stdout,process.stderr): stream.close()

    def test_legacy_synchronous_lease_exception_and_race(self):
        other=ChatState(self.accounts,FakeProjects(),self.tmp.name)
        try:
            with self.assertRaises(ValueError):
                with self.chat.legacy_lease():
                    self.assertTrue(other.is_busy())
                    with self.assertRaises(ChatError): other.start(other.history('create')['id'],'another')
                    raise ValueError('callback failure')
            self.assertFalse(other.is_busy())
            barrier=threading.Barrier(2); release=threading.Event(); outcomes=[]
            def compete(controller):
                barrier.wait()
                try:
                    with controller.legacy_lease(): outcomes.append('acquired'); release.wait(2)
                except ChatError: outcomes.append('blocked')
            threads=[threading.Thread(target=compete,args=(controller,)) for controller in (self.chat,other)]
            for thread in threads: thread.start()
            for _ in range(100):
                if len(outcomes)==2: break
                time.sleep(.01)
            release.set()
            for thread in threads: thread.join(3)
            self.assertCountEqual(outcomes,['acquired','blocked'])
            self.assertFalse(self.chat.is_busy())
        finally: other.close()

    def test_legacy_project_preserves_protocol_and_releases_after_cleanup(self):
        task=self.chat.start_legacy_project('project1','old project task',account='account1',model='gemini-auto',session_id='saved')
        self.assertEqual(task,{'id':'p1','status':'running'})
        self.assertEqual(self.projects.calls[-1],('old project task',{'account':'account1','model':'gemini-auto','session_id':'saved'}))
        self.assertEqual(self.chat.history('list')['conversations'],[])
        self.assertTrue(self.chat.is_busy())
        self.chat.close()
        self.assertEqual(self.projects.tasks['p1']['status'],'cancelled')
        self.assertIsNone(self.chat.store.job_owner()); self.assertFalse(self.projects.closed)

    def test_legacy_project_start_failure_releases_lease(self):
        def fail(*args,**kwargs): raise ProjectError('Expected startup failure.')
        self.projects.start=fail
        with self.assertRaisesRegex(ChatError,'startup failure'):
            self.chat.start_legacy_project('project1','task')
        self.assertFalse(self.chat.is_busy())

    def test_legacy_calls_hold_lease_across_processes(self):
        code='''import json,sys
sys.path.insert(0,sys.argv[1])
from gemini_chat_state import ChatState
class Projects:
 def __init__(self): self.tasks={}
 def start(self,*a,**kw):
  self.tasks['legacy']={'status':'running'}
  return {'id':'legacy','status':'running','session_id':'saved'}
 def status(self,task_id): return self.tasks[task_id]
 def cancel(self,task_id): self.tasks[task_id]['status']='cancelled'
chat=ChatState(json.loads(sys.argv[2]),Projects(),sys.argv[3])
if sys.argv[4]=='chat':
 with chat.legacy_lease():
  print('ready',flush=True); sys.stdin.read()
else:
 chat.start_legacy_project('project','task')
 print('ready',flush=True); sys.stdin.read(); chat.close()
'''
        for mode in ('chat','project'):
            with self.subTest(mode=mode):
                process=subprocess.Popen([sys.executable,'-u','-c',code,str(Path(__file__).resolve().parents[1]),
                                          json.dumps(self.accounts),self.tmp.name,mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                try:
                    self.assertTrue(select.select([process.stdout],[],[],5)[0])
                    self.assertEqual(process.stdout.readline().strip(),'ready')
                    self.assertTrue(self.chat.is_busy())
                    with self.assertRaises(ChatError): self.chat.start(self.create()['id'],'cannot bypass legacy')
                    with self.assertRaises(ChatError): self.chat.start_legacy_project('project1','another legacy')
                    with self.assertRaises(ChatError):
                        with self.chat.legacy_lease(): pass
                    process.stdin.close(); process.stdin=None
                    self.assertEqual(process.wait(timeout=5),0)
                    self.assertFalse(self.chat.is_busy())
                finally:
                    if process.poll() is None: process.kill(); process.wait(timeout=5)
                    for stream in (process.stdin,process.stdout,process.stderr):
                        if stream: stream.close()

    def test_native_settings_fork_search_archive_and_context(self):
        conv=self.create(mode='plan',effort='high')
        self.assertEqual((conv['mode'],conv['effort']),('plan','high'))
        first=self.finish(self.chat.start(conv['id'],'first searchable'))
        self.assertEqual(first['context_info']['retained_turns'],0)
        second=self.finish(self.chat.start(conv['id'],'second'))
        saved=self.chat.history('get',conv['id'])
        self.assertEqual(second['context_info']['retained_turns'],1)
        fork=self.chat.history('fork',conv['id'],data=json.dumps({'turn_id':saved['turns'][1]['id']}))
        self.assertEqual(len(fork['turns']),1)
        self.assertNotEqual(fork['turns'][0]['id'],saved['turns'][0]['id'])
        self.assertEqual(fork['native_session_id'],'')
        self.assertEqual(len(self.chat.history('get',conv['id'])['turns']),2)
        matches=self.chat.history('search',data=json.dumps({'query':'SEARCHABLE'}))
        self.assertEqual(len(matches['conversations']),2)
        self.chat.history('archive',conv['id'],data='{"archived":true}')
        self.assertEqual(len(self.chat.history('search',data='{"query":"searchable"}')['conversations']),1)
        for settings in ({'mode':'unsafe'},{'effort':'extreme'}):
            with self.assertRaises(ChatError): self.chat.history('update',conv['id'],data=json.dumps(settings))

    def test_native_settings_clear_session_and_active_update_rejected(self):
        conv=self.create(project_path=self.tmp.name)
        self.chat.store.mutate(conv['id'],lambda r:r.update(native_session_id='saved'))
        changed=self.chat.history('update',conv['id'],data='{"mode":"plan","effort":"low"}')
        self.assertEqual(changed['native_session_id'],'')
        task=self.chat.start(conv['id'],'inspect only')
        self.assertEqual(self.projects.calls[-1][1]['mode'],'plan')
        self.assertEqual(self.projects.calls[-1][1]['effort'],'low')
        with self.assertRaises(ChatError): self.chat.history('update',conv['id'],data='{"mode":"auto"}')
        self.chat.cancel(task['id']); self.finish(task)
