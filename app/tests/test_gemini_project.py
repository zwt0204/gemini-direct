import json
import os
import re
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_project import ProjectManager, ProjectError, map_project_path

class Projects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'hello.txt').write_text('hello')
        (self.project / '.env').write_text('secret')
        self.cli = self.root / 'fake-cli'
        self.cli.write_text('''#!/usr/bin/env python3
import json,sys,time,subprocess
attached=[value[len('--print='):] for value in sys.argv if value.startswith('--print=')]
if not attached:
 print('Error: --print requires attached prompt',file=sys.stderr)
 sys.exit(2)
prompt=attached[0]
open('settings.json','w').write(sys.argv[sys.argv.index('--settings')+1])
print(json.dumps({'event':'init','conversation_id':'session-one','init':{'model':'gemini-api://gemini-auto','agent':'gemini-web-project'}}),flush=True)
if prompt=='startup-error':
 print('Error: invalid CLI configuration api_key=secret-value',file=sys.stderr)
 sys.exit(2)
if prompt=='delay':
 child=subprocess.Popen(['sleep','60'])
 open('child.pid','w').write(str(child.pid))
 time.sleep(60)
if prompt=='edit': open('new.txt','w').write('new')
if prompt=='restore': open('hello.txt','w').write('hello')
if prompt in ('denied','recover'):
 message='permission check failed: Permission denied for command(python3 --version). Matches user-configured deny rule.' if prompt=='denied' else 'Command exited with code 1.'
 print(json.dumps({'event':'step_update','step_update':{'state':'ERROR','step_type':'tool','tool_name':'run_command','tool_info':{'name':'run_command','parameters':{'CommandLine':'python3 --version'},'error':{'type':'TOOL_ERROR','message':message}}}}),flush=True)
if prompt=='tool':
 print(json.dumps({'event':'step_update','step_update':{'state':'DONE','step_type':'tool','tool_name':'run_command','tool_info':{'name':'run_command','parameters':{'CommandLine':'python3 -m unittest -v'},'output':'Command exited with code 0. test_copy ... ok'}}}),flush=True)
print(json.dumps({'event':'step_update','step_update':{'text_delta':'working','state':'DONE','step_type':'agent_response'}}),flush=True)
if prompt!='incomplete':
 print(json.dumps({'event':'result','result':{'conversation_id':'session-one','status':'ERROR' if prompt=='fail' else 'SUCCESS','response':'done'}}),flush=True)
''')
        self.cli.chmod(0o755)
        self.manifest = self.root / 'agent.md'
        self.manifest.write_text('test manifest')
        self.manager = ProjectManager({'account1': {'base_url':'http://127.0.0.1:4981/v1'}}, cli_path=self.cli, manifest_path=self.manifest)
        self.opened = self.manager.open_project(str(self.project))
    def tearDown(self):
        self.manager.close()
        self.tmp.cleanup()
    def finish(self, task):
        for _ in range(200):
            result=self.manager.status(task['id'])
            if result['status']!='running': return result
            time.sleep(.01)
        self.fail('task did not finish')
    def test_paths(self):
        self.assertEqual(map_project_path(r'C:\work\demo'), '/mnt/c/work/demo')
        self.assertEqual([x['name'] for x in self.opened['files']], ['hello.txt'])
        self.assertEqual(self.manager.read_file(self.opened['id'],'hello.txt')['content'],'hello')
        for name in ('../agent.md','.env'):
            with self.assertRaises(ProjectError): self.manager.read_file(self.opened['id'],name)
        (self.project/'outside').symlink_to(self.manifest)
        with self.assertRaises(ProjectError): self.manager.read_file(self.opened['id'],'outside')
        with self.assertRaises(ProjectError): self.manager.open_project('/')
        with self.assertRaises(ProjectError): self.manager.status('unknown')
    def test_cyclic_symlink_boundaries(self):
        cycle=self.project/'cycle'
        cycle.symlink_to('cycle')
        opened=self.manager.open_project(str(self.project))
        self.assertNotIn('cycle',[entry['name'] for entry in opened['files']])
        with self.assertRaises(ProjectError): self.manager.read_file(opened['id'],'cycle')
        self.assertEqual(self.manager.read_file(opened['id'],'hello.txt')['content'],'hello')
        with self.assertRaises(ProjectError): self.manager.open_project(str(cycle))

    def test_success_cursor_and_binding(self):
        result=self.finish(self.manager.start(self.opened['id'],'ok'))
        self.assertEqual(result['status'],'succeeded')
        self.assertEqual(result['answer'],'done')
        self.assertIn('working',[e['text'] for e in result['events']])
        self.assertEqual(self.manager.status(result['id'],result['cursor'])['events'],[])
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'ok',session_id=result['session_id']))['status'],'succeeded')
        with self.assertRaises(ProjectError): self.manager.start(self.opened['id'],'ok',model='other',session_id=result['session_id'])
    def test_failures_and_retry(self):
        for prompt in ('fail','incomplete'):
            self.assertEqual(self.finish(self.manager.start(self.opened['id'],prompt))['status'],'failed')
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'ok'))['status'],'succeeded')
    def test_deadline_and_startup_retry(self):
        self.manager.DEADLINE=.05
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'delay'))['status'],'failed')
        self.manager.cli_path='/missing-project-cli'
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'ok'))['status'],'failed')
        self.manager.cli_path=str(self.cli)
        self.manager.DEADLINE=10
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'ok'))['status'],'succeeded')

    def test_git_excludes_preexisting_edits(self):
        subprocess.run(['git','init','-q'],cwd=self.project,check=True)
        subprocess.run(['git','add','hello.txt'],cwd=self.project,check=True)
        subprocess.run(['git','-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','base'],cwd=self.project,check=True)
        (self.project/'hello.txt').write_text('preexisting')
        result=self.finish(self.manager.start(self.opened['id'],'edit'))
        self.assertTrue(result['changes_supported'])
        self.assertEqual([entry['path'] for entry in result['changes']],['new.txt','settings.json'])

    def test_attached_prompt_and_startup_diagnostic(self):
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'--中文\nsecond line'))['status'],'succeeded')
        result=self.finish(self.manager.start(self.opened['id'],'startup-error'))
        self.assertEqual(result['status'],'failed')
        self.assertIn('invalid CLI configuration',result['error'])
        self.assertNotIn('secret-value',result['error'])

    def test_native_denial_and_recoverable_errors(self):
        result=self.finish(self.manager.start(self.opened['id'],'denied'))
        self.assertEqual(result['status'],'failed')
        self.assertIn('permission',result['error'].lower())
        self.assertIn('python3 --version',result['error'])
        self.assertEqual(result['answer'],'done')
        self.assertIn('Permission denied','\n'.join(e['text'] for e in result['events']))
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'recover'))['status'],'succeeded')

    def test_native_tool_progress(self):
        result=self.finish(self.manager.start(self.opened['id'],'tool'))
        progress='\n'.join(e['text'] for e in result['events'])
        self.assertIn('run_command',progress)
        self.assertIn('python3 -m unittest -v',progress)
        self.assertIn('test_copy',progress)
        readable=self.manager._step_text({'state':'DONE','tool_info':{'name':'read_file','parameters':{'Path':str(self.project/'hello.txt')},'output':'1 lines, 5 bytes'}},self.project)
        self.assertIn('hello.txt',readable)
        self.assertIn('1 lines, 5 bytes',readable)
        redacted=self.manager._step_text({'tool_info':{'name':'run_command','output':'api_key=hidden bearer secret-token'}},self.project)
        self.assertNotIn('hidden',redacted)
        self.assertNotIn('secret-token',redacted)

    def test_restored_preexisting_change(self):
        subprocess.run(['git','init','-q'],cwd=self.project,check=True)
        subprocess.run(['git','add','hello.txt'],cwd=self.project,check=True)
        subprocess.run(['git','-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','base'],cwd=self.project,check=True)
        (self.project/'hello.txt').write_text('dirty')
        result=self.finish(self.manager.start(self.opened['id'],'restore'))
        self.assertTrue(any(c['path']=='hello.txt' and c['status']=='restored' and 'dirty' in c['diff'] for c in result['changes']))

    def test_git_subdirectory_paths(self):
        subprocess.run(['git','init','-q'],cwd=self.project,check=True)
        sub=self.project/'sub'
        sub.mkdir()
        (self.project/'outside.txt').write_text('preexisting')
        opened=self.manager.open_project(str(sub))
        result=self.finish(self.manager.start(opened['id'],'edit'))
        self.assertTrue(result['changes_supported'])
        self.assertEqual([entry['path'] for entry in result['changes']],['new.txt','settings.json'])

    def test_preview_truncation_and_permissions(self):
        (self.project/'unicode.txt').write_text('a'*65535+'中文')
        preview=self.manager.read_file(self.opened['id'],'unicode.txt')
        self.assertTrue(preview['truncated'])
        self.assertEqual(preview['content'],'a'*65535)
        result=self.finish(self.manager.start(self.opened['id'],'ok'))
        settings=json.loads((self.project/'settings.json').read_text())
        rules=settings['permissions']['allow']
        self.assertTrue(any(rule.startswith('command(regex:^') for rule in rules))
        self.assertFalse(any(rule.startswith('run_command(') for rule in rules))
        expressions=[rule[len('command(regex:'):-1] for rule in rules if rule.startswith('command(regex:')]
        self.assertTrue(any(re.fullmatch(pattern,'python3 -m unittest -v') for pattern in expressions))
        for command in ('git status --short','git diff --stat','git ls-files','ls -la','rg --files','rg hello .','pnpm test','yarn run build','python3 -m pytest -q','go test ./...'):
            self.assertTrue(any(re.fullmatch(pattern,command) for pattern in expressions),command)
        for command in ('npm install','rm -rf .','npm test; pwd','ls && pwd','git diff --output=file','git status > leak','rg x $(pwd)','rg --pre sh','go test -exec sh ./...'):
            self.assertFalse(any(re.fullmatch(pattern,command) for pattern in expressions),command)
        (self.project/'invalid.txt').write_bytes(b'bad\xff')
        with self.assertRaises(ProjectError): self.manager.read_file(self.opened['id'],'invalid.txt')

    def test_cancel(self):
        task=self.manager.start(self.opened['id'],'delay')
        deadline=time.monotonic()+5
        while not (self.project/'child.pid').exists() and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertTrue((self.project/'child.pid').exists(), 'fake CLI did not start its child')
        pid=int((self.project/'child.pid').read_text())
        original=self.manager._git
        self.manager._git=lambda root: (time.sleep(.15),original(root))[1]
        self.assertEqual(self.manager.cancel(task['id'])['status'],'running')
        with self.assertRaises(ProjectError): self.manager.start(self.opened['id'],'ok')
        self.assertEqual(self.finish(task)['status'],'cancelled')
        self.manager._git=original
        time.sleep(.05)
        stat=Path('/proc')/str(pid)/'stat'
        self.assertTrue(not stat.exists() or stat.read_text().split()[2]=='Z')
        self.assertEqual(self.finish(self.manager.start(self.opened['id'],'ok'))['status'],'succeeded')

if __name__=='__main__': unittest.main()

class ProjectExtensions(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)/'project'; self.root.mkdir()
        self.manager=ProjectManager({'account1': {'base_url':'http://127.0.0.1:4981/v1'}})
        self.project=self.manager.open_project(str(self.root))
    def tearDown(self): self.manager.close(); self.tmp.cleanup()
    def test_reopen_reuses_distinct_path_and_bounded_directory(self):
        self.assertEqual(self.manager.open_project(str(self.root))['id'],self.project['id'])
        nested=self.root/'src'; nested.mkdir(); (nested/'hello.py').write_text('hello')
        (nested/'.env').write_text('secret'); (nested/'loop').symlink_to(nested)
        (nested/'outside').symlink_to(self.root.parent)
        result=self.manager.list_files(self.project['id'],'src')
        self.assertEqual(result['path'],'src')
        self.assertEqual(result['files'],[{'path':'src/hello.py','name':'hello.py','directory':False}])
        for path in ('../','.env','src/loop/loop','src/outside'):
            with self.assertRaises(ProjectError): self.manager.list_files(self.project['id'],path)
        self.assertEqual(self.manager.list_files(self.project['id'])['path'],'.')
    def test_trusted_restore_is_bound_and_validated(self):
        self.manager.restore_session(self.project['id'],'saved-session','account1','gemini-auto',str(self.root))
        self.assertEqual(self.manager.sessions['saved-session'],(self.project['id'],'account1','gemini-auto'))
        for account,model,path,sid in [('other','gemini-auto',str(self.root),'x'),('account1','gemini-auto','/different','x'),
                                       ('account1','gemini-fast',str(self.root),'saved-session'),('account1','gemini-auto',str(self.root),'../sid')]:
            with self.assertRaises(ProjectError): self.manager.restore_session(self.project['id'],sid,account,model,path)
    def test_structured_events_keep_legacy_shape(self):
        task={'sequence':0,'events':[]}
        self.manager._event(task,'progress','old')
        self.assertEqual(task['events'][0],{'sequence':1,'type':'progress','text':'old'})
        self.manager._event(task,'progress','new',step_index=2,tool_name='read_file',state='DONE',step_type='tool',text_delta='answer')
        self.assertEqual(task['events'][1]['tool_name'],'read_file')
        self.assertEqual(task['events'][1]['text_delta'],'answer')


class NativeProjectTests(unittest.TestCase):
    setUp=Projects.setUp
    tearDown=Projects.tearDown
    finish=Projects.finish

    def test_plan_policy_and_non_git_turn_diff(self):
        task=self.manager.start(self.opened['id'],'edit',mode='plan',effort='high')
        result=self.finish(task)
        settings=json.loads((self.project/'settings.json').read_text())
        self.assertEqual(settings['permissions']['allow'],['read_file('+str(self.project)+')'])
        self.assertIn('write_file(*)',settings['permissions']['deny'])
        self.assertIn('command(*)',settings['permissions']['deny'])
        changed=next(c for c in result['changes'] if c['path']=='new.txt')
        self.assertEqual(changed['status'],'added')
        self.assertEqual(changed['before'],'')
        self.assertEqual(changed['after'],'new')
        self.assertIn('+new',changed['diff'])
        self.assertTrue(result['changes_supported'])
        self.assertFalse(any(c['path']=='.env' for c in result['changes']))
        second=self.finish(self.manager.start(self.opened['id'],'no edit'))
        self.assertFalse(any(c['path']=='new.txt' for c in second['changes']))

    def test_text_snapshot_bounds_do_not_invent_additions(self):
        for index in range(205): (self.project/('file%03d.txt'%index)).write_text('existing')
        snapshot,complete=self.manager._text_snapshot(self.project)
        self.assertFalse(complete)
        self.assertLessEqual(len(snapshot),200)
        self.assertNotIn('.env',snapshot)
