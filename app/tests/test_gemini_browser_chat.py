"""Exercise browser inference using real local SSE transport."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
import test_gemini_chat_state as existing
from gemini_chat_state import ChatError, ChatState


class BrowserArgumentTests(unittest.TestCase):
    def arguments(self, action, mode='accept-edits', **args):
        return ChatState._browser_arguments({'id': 'call1', 'function': {'name': 'gemini_browser', 'arguments': json.dumps({'action': action, **args})}}, mode)

    def test_native_controls_are_bounded_and_plan_only_observes(self):
        for action, args in [('forward', {}), ('input', {'text': 'hello'}), ('key', {'key': 'Tab', 'shift': True})]:
            self.assertEqual(self.arguments(action, **args)['action'], action)
            with self.assertRaises(ChatError): self.arguments(action, mode='plan', **args)
        self.assertEqual(self.arguments('screenshot', mode='plan'), {'action': 'screenshot'})
        for action, args in [('input', {'text': 'x'*8001}), ('key', {'key': 'F12'}), ('key', {'key': 'Tab', 'shift': 1}), ('screenshot', {'text': 'x'})]:
            with self.assertRaises(ChatError): self.arguments(action, **args)


class Browser:
    def __init__(self,active=True): self.active=active; self.calls=[]
    def call(self,conversation_id,action,**args):
        self.calls.append((conversation_id,action,args))
        return {'active':self.active,'supported':True,'title':'Real page','url':'https://example.com','text':'Page contents','screenshot':'PRIVATE_IMAGE','profile':'PRIVATE_PROFILE','elements':[{'id':'e1','text':'Link','pid':'PRIVATE_PID'}]}


class ToolServer(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append((self.path,body))
        self.send_response(200); self.send_header('Content-Type','text/event-stream'); self.end_headers()
        if self.server.scenario in ('delayed','expired'): time.sleep(.08 if self.server.scenario=='delayed' else .2)
        tool_count=sum(message['role']=='tool' for message in body['messages'])
        final=body['messages'][-1]['role']=='tool' and self.server.scenario!='limit'
        if self.server.scenario=='delayed': final=tool_count>=2
        if 'tools' not in body or final:
            frames=[{'choices':[{'delta':{'content':'Verified answer'},'finish_reason':'stop'}]}]
        else:
            name='unknown' if self.server.scenario=='unknown' else 'gemini_browser'
            arguments='bad' if self.server.scenario=='malformed' else json.dumps({'action':'open','url':'https://example.com'})
            frames=[{'choices':[{'delta':{'tool_calls':[{'index':0,'id':'call_1','type':'function','function':{'name':name,'arguments':arguments[:8]}}]}}]},
                    {'choices':[{'delta':{'tool_calls':[{'index':0,'function':{'arguments':arguments[8:]}}]},'finish_reason':'tool_calls'}]}]
        for frame in frames:
            try:
                self.wfile.write(('data: '+json.dumps(frame)+'\n\n').encode()); self.wfile.flush()
            except (BrokenPipeError,ConnectionResetError): return


class BrowserChatTests(unittest.TestCase):
    create=existing.ChatTests.create
    finish=existing.ChatTests.finish
    tearDown=existing.ChatTests.tearDown
    # Reuse lifecycle helpers; inherited regression suite also runs with browser disabled.
    def setUp(self):
        existing.ChatTests.setUp(self)
        self.server.shutdown(); self.server.server_close()
        self.server=ThreadingHTTPServer(('127.0.0.1',0),ToolServer)
        self.server.requests=[]; self.server.release=threading.Event(); self.server.scenario='normal'
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
        self.chat.accounts['account1']['base_url']=f'http://127.0.0.1:{self.server.server_port}/openai/v1'
        self.browser=Browser(); self.chat.browser=self.browser
    def test_browser_navigation_binding_and_private_data(self):
        conv=self.create(); state=self.finish(self.chat.start(conv['id'],'Read this page'))
        self.assertEqual(state['status'],'succeeded'); self.assertEqual(state['answer'],'Verified answer')
        self.assertEqual([call[:2] for call in self.browser.calls],[(conv['id'],'status'),(conv['id'],'open')])
        request=self.server.requests[1][1]
        self.assertEqual(request['messages'][-1]['role'],'tool')
        self.assertIn('Page contents',json.dumps(request))
        self.assertNotIn('PRIVATE',json.dumps(request))
        self.assertNotIn('PRIVATE',json.dumps(self.chat.history('get',conv['id'])))
        self.assertEqual([e['state'] for e in state['events'] if e['type']=='tool'],['RUNNING','DONE'])
    def test_inactive_has_no_tools(self):
        self.browser.active=False; conv=self.create()
        self.assertEqual(self.finish(self.chat.start(conv['id'],'Hello'))['status'],'succeeded')
        self.assertNotIn('tools',self.server.requests[0][1])
    def test_invalid_calls_fail_before_action(self):
        for scenario in ('unknown','malformed'):
            self.server.scenario=scenario; conv=self.create(); before=len(self.browser.calls)
            state=self.finish(self.chat.start(conv['id'],'Do it'))
            self.assertEqual(state['status'],'failed'); self.assertEqual(len(self.browser.calls),before+1)
    def test_step_limit(self):
        self.server.scenario='limit'; conv=self.create()
        state=self.finish(self.chat.start(conv['id'],'Keep navigating'))
        self.assertEqual(state['status'],'failed'); self.assertIn('step limit',state['error'])
        self.assertEqual(sum(c[1]=='open' for c in self.browser.calls),6)
    def test_plan_blocks_navigation(self):
        conv=self.create(mode='plan'); state=self.finish(self.chat.start(conv['id'],'Navigate'))
        self.assertEqual(state['status'],'failed'); self.assertIn('Plan mode',state['error'])

    def test_cancel_during_browser_action_releases_lease_after_cleanup(self):
        entered=threading.Event(); release=threading.Event(); original=self.browser.call
        def blocked(conversation_id,action,**args):
            if action=='open': entered.set(); release.wait(3)
            return original(conversation_id,action,**args)
        self.browser.call=blocked
        conv=self.create(); task=self.chat.start(conv['id'],'Navigate')
        self.assertTrue(entered.wait(2)); self.chat.cancel(task['id'])
        self.assertTrue(self.chat.is_busy()); release.set()
        state=self.finish(task)
        self.assertEqual(state['status'],'cancelled'); self.assertFalse(self.chat.is_busy())
        self.assertEqual(len(self.server.requests),1)
    def test_pathological_multilingual_snapshot_has_serialized_budget(self):
        snapshot={'active':True,'supported':True,'url':'https://example.com/'+('界'*4000),
                  'title':'标题'*4000,'text':'网页正文\n'*30000,'screenshot':'PRIVATE_IMAGE',
                  'elements':[{'id':f'snapshot:{index}','text':'标签'*2048,'label':'标签'*2048,
                               'href':'https://example.com/'+('界'*2048),'profile':'PRIVATE_PROFILE'} for index in range(100)],
                  'links':[{'id':f'link:{index}','text':'链接'*2048,'url':'https://example.com/'+('界'*2048)} for index in range(100)]}
        original=self.browser.call
        def huge(conversation_id,action,**args):
            return original(conversation_id,action,**args) if action=='status' else snapshot
        self.browser.call=huge
        conv=self.create(); state=self.finish(self.chat.start(conv['id'],'Read the page'))
        self.assertEqual(state['status'],'succeeded')
        content=self.server.requests[1][1]['messages'][-1]['content']
        self.assertLessEqual(len(content.encode('utf-8')),self.chat.MAX_BROWSER_CONTEXT_BYTES)
        value=json.loads(content); self.assertTrue(value['truncated'])
        self.assertTrue(value['elements']); self.assertEqual(value['elements'][0]['id'],'snapshot:0')
        self.assertTrue(value['title']); self.assertTrue(value['url']); self.assertNotIn('PRIVATE',content)
        escaped=self.chat._browser_context({'title':'\0'*4000,'url':'\0'*4000,'error':'\0'*4000,'text':'\0'*30000})
        self.assertLessEqual(len(json.dumps(escaped,ensure_ascii=False).encode()),self.chat.MAX_BROWSER_CONTEXT_BYTES)
    def test_browser_exchange_request_limit_fails_without_orphan_request(self):
        self.chat.MAX_BROWSER_REQUEST_BYTES=2000
        original=self.browser.call
        def large(conversation_id,action,**args):
            result=original(conversation_id,action,**args)
            if action!='status': result['text']='界'*3000
            return result
        self.browser.call=large
        conv=self.create(); state=self.finish(self.chat.start(conv['id'],'Read the page'))
        self.assertEqual(state['status'],'failed'); self.assertIn('context limit',state['error'])
        self.assertEqual(len(self.server.requests),1)
    def test_active_browser_has_dedicated_total_deadline(self):
        self.chat.DEADLINE=.12; self.chat.BROWSER_DEADLINE=1
        self.server.scenario='delayed'; conv=self.create()
        state=self.finish(self.chat.start(conv['id'],'Read and navigate'))
        self.assertEqual(state['status'],'succeeded'); self.assertEqual(len(self.server.requests),3)
        self.assertGreater(state['elapsed_ms'],120)
    def test_inactive_and_plain_keep_normal_deadline(self):
        for browser in (Browser(active=False),None):
            self.chat.browser=browser; self.chat.DEADLINE=.06; self.chat.BROWSER_DEADLINE=1
            self.server.scenario='expired'; conv=self.create()
            state=self.finish(self.chat.start(conv['id'],'Read'))
            self.assertEqual(state['status'],'failed')
            self.assertLess(state['elapsed_ms'],180)
            self.assertNotIn('tools',self.server.requests[-1][1])
    def test_browser_budget_exhaustion_is_explicit(self):
        self.chat.DEADLINE=1; self.chat.BROWSER_DEADLINE=.06
        self.server.scenario='expired'; conv=self.create()
        state=self.finish(self.chat.start(conv['id'],'Read'))
        self.assertEqual(state['status'],'failed'); self.assertIn('Browser chat deadline exceeded',state['error'])
