import os
import re
from unittest.mock import patch
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gemini_project import ProjectManager, ProjectError, SAFE_COMMAND_PATTERNS
from gemini_chat_state import ChatState, ChatError

class GitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)/'project'; self.root.mkdir()
        self.manager=ProjectManager({})
        self.run_git('init','-b','main')
        self.run_git('config','user.name','Fixture'); self.run_git('config','user.email','fixture@example.invalid')
        (self.root/'tracked.txt').write_text('main')
        self.run_git('add','tracked.txt'); self.commit('Keep fixture history reproducible')
        self.run_git('switch','-c','feature'); (self.root/'tracked.txt').write_text('feature')
        self.run_git('add','tracked.txt'); self.commit('Provide divergent fixture content for safe branch switching')
        self.run_git('switch','main')
        self.project=self.manager.open_project(str(self.root))
    def tearDown(self): self.tmp.cleanup()
    def run_git(self,*args):
        return subprocess.run(['git','-c','core.hooksPath=/dev/null',*args],cwd=self.root,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    def commit(self,intent):
        self.run_git('commit','-m',intent+'\n\nOnly temporary repository fixtures are committed.\n\nConfidence: high\nScope-risk: narrow\nTested: Fixture setup')
    def test_metadata_switch_and_refresh(self):
        self.assertEqual(self.project['branch'],'main')
        self.assertEqual(self.project['git']['branches'],['feature','main'])
        result=self.manager.git(self.project['id'],'switch','feature')
        self.assertEqual(result['current_branch'],'feature')
        self.assertEqual(self.manager.open_project(str(self.root))['branch'],'feature')
        self.assertEqual((self.root/'tracked.txt').read_text(),'feature')
        with self.assertRaises(ProjectError): self.manager.git(self.project['id'],'switch','missing')
        with self.assertRaises(ProjectError): self.manager.git(self.project['id'],'switch','--detach')
    def test_dirty_conflict_is_preserved_and_hooks_disabled(self):
        (self.root/'tracked.txt').write_text('unsaved')
        with self.assertRaises(ProjectError): self.manager.git(self.project['id'],'switch','feature')
        self.assertEqual((self.root/'tracked.txt').read_text(),'unsaved')
        self.assertEqual(self.manager.git(self.project['id'])['current_branch'],'main')
        (self.root/'tracked.txt').write_text('main')
        hook=self.root/'.git/hooks/post-checkout'; hook.write_text('#!/bin/sh\ntouch '+str(self.root/'HOOK_RAN')+'\n'); hook.chmod(0o700)
        self.manager.git(self.project['id'],'switch','feature')
        self.assertFalse((self.root/'HOOK_RAN').exists())
    def test_app_only_tool_routes_and_refreshes(self):
        from gemini_mcp import Bridge
        bridge=Bridge({'account1':{}},app_only=True,data_dir=str(Path(self.tmp.name)/'bridge-history'))
        bridge.projects=self.manager
        try:
            tool=next(t for t in bridge.catalog() if t['name']=='gemini_project_git')
            self.assertEqual(tool['inputSchema']['required'],['project_id','action'])
            result=bridge.call('gemini_project_git',{'project_id':self.project['id'],'action':'switch','branch':'feature'})
            self.assertFalse(result['isError'])
            self.assertEqual(result['structuredContent']['current_branch'],'feature')
            self.assertNotIn('gemini_project_git',[t['name'] for t in Bridge({'account1':{}}).catalog()])
        finally: bridge.close()

    def test_non_git_stale_and_active_guards(self):
        plain=Path(self.tmp.name)/'plain'; plain.mkdir()
        self.assertFalse(self.manager.open_project(str(plain))['git']['supported'])
        self.manager.tasks['running']={'status':'running'}
        with self.assertRaises(ProjectError): self.manager.git(self.project['id'],'switch','feature')
        self.manager.tasks.clear()
        self.root.rename(self.root.with_name('moved'))
        with self.assertRaises(ProjectError): self.manager.git(self.project['id'])
    def test_inference_lease_guard_and_fresh_history(self):
        data=Path(self.tmp.name)/'history'
        chat=ChatState({'account1':{}},self.manager,str(data))
        other=ChatState({'account1':{}},ProjectManager({}),str(data))
        try:
            conv=chat.history('create',data=__import__('json').dumps({'project_path':str(self.root)}))
            lease=other.store.acquire_job('a'*32)
            try:
                with self.assertRaises(ChatError): chat.project_git(self.project['id'],'switch','feature')
                self.assertEqual(chat.project_git(self.project['id'],'status')['current_branch'],'main')
            finally: other.store.release_job(lease)
            chat.project_git(self.project['id'],'switch','feature')
            self.assertEqual(chat.history('get',conv['id'])['project']['branch'],'feature')
        finally: chat.close(); other.close()

    def test_selected_root_trust_is_ephemeral_and_raw_status_is_preserved(self):
        original_run = subprocess.run
        global_config = Path(self.tmp.name)/'global-config'
        global_config.write_text('[safe]\n\tdirectory = *\n')
        repo_config = (self.root/'.git/config').read_bytes()
        outsider = Path(self.tmp.name)/'outsider'; outsider.mkdir()
        original_run(['git', 'init', '-b', 'main'], cwd=outsider, check=True,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def different_owner(command, **kwargs):
            if command[0] == 'git':
                kwargs['env'] = dict(kwargs.get('env', os.environ),
                                     GIT_TEST_ASSUME_DIFFERENT_OWNER='1')
            return original_run(command, **kwargs)
        hostile = {'GIT_DIR': str(outsider/'.git'), 'GIT_WORK_TREE': str(outsider),
                   'GIT_CONFIG_GLOBAL': str(global_config), 'GIT_CONFIG_COUNT': '1',
                   'GIT_CONFIG_KEY_0': 'safe.directory', 'GIT_CONFIG_VALUE_0': '*'}
        (self.root/' space name.txt').write_text('raw porcelain filename')
        with patch.dict(os.environ, hostile), patch('gemini_project.subprocess.run', side_effect=different_owner):
            opened = self.manager.open_project(str(self.root))
            self.assertTrue(opened['git']['supported'])
            self.assertEqual(opened['branch'], 'main')
            self.assertIn(' space name.txt', self.manager._git(self.root))
            child_env = self.manager._git_env(self.root)
            self.assertNotIn('GIT_DIR', child_env)
            self.assertNotIn('GIT_WORK_TREE', child_env)
            result = different_owner(['git', 'branch', '--show-current'], cwd=self.root,
                                     env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b'main\n')
            rejected = different_owner(['git', 'status', '--porcelain'], cwd=outsider,
                                       env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(b'dubious ownership', rejected.stderr)
        external_env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
        external_env.update(GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                            GIT_TEST_ASSUME_DIFFERENT_OWNER='1')
        external = original_run(['git', 'status', '--porcelain'], cwd=self.root,
                                env=external_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(external.returncode, 0)
        self.assertIn(b'dubious ownership', external.stderr)
        self.assertEqual((self.root/'.git/config').read_bytes(), repo_config)
        self.assertEqual(global_config.read_text(), '[safe]\n\tdirectory = *\n')
        config = dict((child_env[f'GIT_CONFIG_KEY_{i}'], child_env[f'GIT_CONFIG_VALUE_{i}'])
                      for i in range(int(child_env['GIT_CONFIG_COUNT'])))
        self.assertEqual(config['safe.directory'], str(self.root.resolve()))
        self.assertEqual(config['core.hooksPath'], '/dev/null')
        self.assertEqual(config['core.fsmonitor'], 'false')

    def test_only_exact_readonly_branch_commands_are_allowed(self):
        def allowed(command):
            return any(re.fullmatch(pattern, command) for pattern in SAFE_COMMAND_PATTERNS)
        for command in ('git branch --show-current', 'git rev-parse --abbrev-ref HEAD'):
            self.assertTrue(allowed(command), command)
        for command in ('git branch', 'git branch -D main', 'git branch --show-current --all',
                        'git rev-parse --abbrev-ref other', 'git rev-parse --abbrev-ref HEAD; pwd',
                        'git branch --show-current && pwd', 'git branch --show-current\npwd'):
            self.assertFalse(allowed(command), command)
