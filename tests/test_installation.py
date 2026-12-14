import importlib.util
import json
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('install_agents', ROOT / 'scripts/install_agents.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        for filename in installer.MANIFESTS.values():
            (self.source / filename).write_text(filename)
        self.agents = self.root / 'agents'

    def sync(self, **kwargs):
        return installer.sync_agents(self.source, self.agents, **kwargs)

    def test_create_and_repeat(self):
        self.assertEqual([r['action'] for r in self.sync()], ['create', 'create'])
        self.assertEqual([r['action'] for r in self.sync()], ['unchanged', 'unchanged'])

    def test_dry_run_does_not_create_directories(self):
        self.assertEqual([r['action'] for r in self.sync(dry_run=True)], ['create', 'create'])
        self.assertFalse(self.agents.exists())

    def test_custom_preserved_and_force_backed_up(self):
        self.sync()
        target = self.agents / 'gemini-web-project/agent.md'
        target.write_text('custom user instructions')
        self.assertEqual(self.sync()[0]['action'], 'preserved-custom')
        self.assertEqual(target.read_text(), 'custom user instructions')
        self.sync(dry_run=True, force=True)
        self.assertEqual(target.read_text(), 'custom user instructions')
        self.sync(force=True)
        self.assertEqual(target.read_text(), 'gemini-project-agent.md')
        backups = list(target.parent.glob('agent.md.backup-*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), 'custom user instructions')

    def test_known_legacy_project_upgrades(self):
        self.sync()
        target = self.agents / 'gemini-web-project/agent.md'
        target.write_text('legacy')
        with patch.object(installer, 'OLD_PROJECT', installer.digest(b'legacy')):
            self.assertEqual(self.sync()[0]['action'], 'update')
        self.assertEqual(target.read_text(), 'gemini-project-agent.md')

    def test_reject_symlink(self):
        self.agents.mkdir()
        (self.agents / 'gemini-web-project').symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.sync(force=True)
        self.assertFalse((self.source / 'agent.md').exists())

    def test_invalid_second_manifest_does_not_partially_install(self):
        (self.source / 'gemini-plan-agent.md').unlink()
        with self.assertRaises(FileNotFoundError):
            self.sync()
        self.assertFalse(self.agents.exists())

    def test_atomic_failure_preserves_existing_manifest(self):
        self.sync()
        target = self.agents / 'gemini-web-project/agent.md'
        target.write_text('custom')
        with patch.object(installer.os, 'replace', side_effect=OSError('failed')):
            with self.assertRaises(OSError):
                self.sync(force=True)
        self.assertEqual(target.read_text(), 'custom')
        self.assertFalse(list(target.parent.glob('.agent-*')))

    def test_second_replace_failure_rolls_back_pair(self):
        self.sync()
        project = self.agents / 'gemini-web-project/agent.md'
        plan = self.agents / 'gemini-web-plan/agent.md'
        project.write_text('custom project')
        plan.write_text('custom plan')
        original = installer.os.replace
        count = 0
        def fail_second(source, target):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('second replacement failed')
            return original(source, target)
        with patch.object(installer.os, 'replace', side_effect=fail_second):
            with self.assertRaisesRegex(OSError, 'second replacement'):
                self.sync(force=True)
        self.assertEqual(project.read_text(), 'custom project')
        self.assertEqual(plan.read_text(), 'custom plan')
        self.assertFalse(list(self.agents.glob('*/.agent-*')))

    def test_second_replace_failure_removes_created_first(self):
        original = installer.os.replace
        count = 0
        def fail_second(source, target):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('second replacement failed')
            return original(source, target)
        with patch.object(installer.os, 'replace', side_effect=fail_second):
            with self.assertRaises(OSError):
                self.sync()
        self.assertFalse(list(self.agents.glob('*/agent.md')))

    def test_source_symlink_rejected(self):
        source = self.source / 'gemini-project-agent.md'
        source.unlink()
        source.symlink_to(self.source / 'gemini-plan-agent.md')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.sync()
        self.assertFalse(self.agents.exists())

    def test_config_and_metadata_templates(self):
        config = json.loads((ROOT / 'config/accounts.example.json').read_text())
        self.assertEqual(config['accounts']['account1']['base_url'], 'http://127.0.0.1:4981/openai/v1')
        self.assertNotIn('api_key', config['accounts']['account1'])
        self.assertEqual(json.loads((ROOT / 'plugin/plugin.json').read_text())['name'], 'gemini-web-direct')


@unittest.skipUnless(Path('/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe').exists() and str(ROOT).startswith('/mnt/d/'), 'Windows PowerShell / WSL integration unavailable')
class PowerShellDryRunTests(unittest.TestCase):
    def test_runtime_config_validation_and_ipv6(self):
        powershell = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
        invalid = [
            {'accounts': {}},
            {'accounts': {'other': {'label': 'x', 'base_url': 'http://localhost/v1'}}},
            {'accounts': {'account1': {'base_url': 'http://localhost/v1'}}},
            {'accounts': {'account1': {'label': 1, 'base_url': 'http://localhost/v1'}}},
        ]
        for url in ('https://localhost/v1', 'http://remote.example/v1', 'http://127.1/v1', 'http://u:p@localhost/v1', 'http://@localhost/v1', 'http://localhost/v1?q=x', 'http://localhost/v1#x'):
            invalid.append({'accounts': {'account1': {'label': 'x', 'base_url': url}}})
        valid = {'accounts': {'account1': {'label': 'IPv6', 'base_url': 'http://[::1]:4981/openai/v1'}}}
        with tempfile.TemporaryDirectory(dir=ROOT, prefix='.installation-test-') as temporary:
            directory = Path(temporary)
            target = directory / 'installed'
            windows = lambda path: 'D:\\' + str(path)[len('/mnt/d/'):].replace('/', '\\')
            for index, config in enumerate(invalid + [valid]):
                path = directory / 'accounts.json'
                path.write_text(json.dumps(config))
                completed = subprocess.run([powershell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', windows(ROOT / 'scripts/install.ps1'), '-DryRun', '-ConfigPath', windows(path), '-OutputDirectory', windows(target)], capture_output=True, text=True, errors='replace')
                if index < len(invalid):
                    self.assertNotEqual(completed.returncode, 0, config)
                else:
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    self.assertIn('mcpServers', completed.stdout)
                    self.assertIn('--app-only', completed.stdout)
                    self.assertIn('dry_run', completed.stdout)
                self.assertFalse(target.exists())
                self.assertEqual(json.loads(path.read_text()), config)

if __name__ == '__main__':
    unittest.main()
