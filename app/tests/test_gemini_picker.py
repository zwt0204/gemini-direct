import importlib.util
import base64
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest


PICKER = Path(__file__).resolve().parents[1] / 'gemini_picker.py'


class PickerTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(PICKER.is_file(), 'Native folder picker module is required')
        spec = importlib.util.spec_from_file_location('picker_test_module', PICKER)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.exe = Path(self.temp.name) / 'powershell.exe'
        self.exe.touch()

    def test_native_selection_preserves_unicode_windows_path(self):
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout=json.dumps({'cancelled': False, 'path': 'D:\\项目\\应用'}, ensure_ascii=False), stderr='')
        result = self.module.pick_project_path(self.exe, runner=run)
        self.assertEqual(result, {'supported': True, 'cancelled': False, 'path': 'D:\\项目\\应用'})
        self.assertEqual(calls[0][0][0], str(self.exe))
        self.assertIn('-STA', calls[0][0])
        self.assertLessEqual(calls[0][1]['timeout'], 180)

    def test_cancel_is_a_normal_result(self):
        for output in ('{"cancelled":true}', '{"picker_pid":1234}\n{"cancelled":true}'):
            with self.subTest(output=output):
                result = self.module.pick_project_path(self.exe, runner=lambda *a, **k:
                    SimpleNamespace(returncode=0, stdout=output, stderr=''))
                self.assertEqual(result, {'supported': True, 'cancelled': True})

    def test_pid_header_and_unicode_result(self):
        output = '\ufeff{"picker_pid":1234}\n' + json.dumps(
            {'cancelled': False, 'path': 'D:\\项目\\应用'}, ensure_ascii=False)
        result = self.module.pick_project_path(self.exe, runner=lambda *a, **k:
            SimpleNamespace(returncode=0, stdout=output, stderr=''))
        self.assertEqual(result['path'], 'D:\\项目\\应用')

    def test_timeout_cleans_only_matching_picker_process(self):
        calls = []
        def run(args, **kwargs):
            calls.append((args, kwargs))
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(args, kwargs['timeout'],
                    output=b'\xef\xbb\xbf{"picker_pid":1234}\n', stderr=b'private diagnostic')
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        with self.assertRaises(self.module.PickerError) as caught:
            self.module.pick_project_path(self.exe, runner=run)
        self.assertEqual(len(calls), 2)
        cleanup = base64.b64decode(calls[1][0][-1]).decode('utf-16le')
        self.assertIn('1234', cleanup)
        self.assertIn('Win32_Process', cleanup)
        self.assertIn('CommandLine.Contains', cleanup)
        self.assertIn(calls[0][0][-1], cleanup)
        self.assertIn('Stop-Process', cleanup)
        self.assertLessEqual(calls[1][1]['timeout'], 10)
        self.assertLessEqual(sum(call[1]['timeout'] for call in calls), 180)
        self.assertNotIn('private', str(caught.exception))
        picker = base64.b64decode(calls[0][0][-1]).decode('utf-16le')
        self.assertLess(picker.index('picker_pid'), picker.index('ShowDialog()'))
        self.assertIn('[Console]::Out.Flush()', picker)

    def test_timeout_without_valid_owned_pid_never_attempts_cleanup(self):
        for output in (None, b'not json', '{"picker_pid":true}',
                       '{"picker_pid":"1234"}', '{"picker_pid":0}',
                       '{"picker_pid":2147483648}', 'x' * 32769, b'x' * 32769,
                       '{"cancelled":true}\n{"picker_pid":1234}'):
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                raise subprocess.TimeoutExpired(args, kwargs['timeout'], output=output)
            with self.subTest(output=str(output)[:60]):
                with self.assertRaises(self.module.PickerError):
                    self.module.pick_project_path(self.exe, runner=run)
                self.assertEqual(len(calls), 1)

    def test_cleanup_failure_does_not_retry_or_leak_diagnostics(self):
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            raise subprocess.TimeoutExpired(args, kwargs['timeout'],
                output='{"picker_pid":1234}\n', stderr='private diagnostic')
        with self.assertRaises(self.module.PickerError) as caught:
            self.module.pick_project_path(self.exe, runner=run)
        self.assertEqual(len(calls), 2)
        self.assertNotIn('private', str(caught.exception))

    def test_missing_windows_picker_keeps_manual_fallback(self):
        def run(*args, **kwargs):
            self.fail('Unavailable picker must not launch a process')
        result = self.module.pick_project_path(Path(self.temp.name) / 'missing.exe', runner=run)
        self.assertEqual(result, {'supported': False, 'cancelled': True})

    def test_invalid_result_and_timeout_are_safe_errors(self):
        for output in ('not-json secret', '{"cancelled":false,"path":17}', '{"cancelled":"no"}', '{"cancelled":false,"path":""}',
                       '{"picker_pid":"1234"}\n{"cancelled":true}',
                       '{"picker_pid":1234}\nnot-json secret',
                       '{"picker_pid":1234}\n{"cancelled":true}\n{"cancelled":true}'):
            with self.subTest(output=output), self.assertRaises(self.module.PickerError) as caught:
                self.module.pick_project_path(self.exe, runner=lambda *a, **k:
                    SimpleNamespace(returncode=0, stdout=output, stderr='secret diagnostic'))
            self.assertNotIn('secret', str(caught.exception))
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], 180)
        with self.assertRaises(self.module.PickerError):
            self.module.pick_project_path(self.exe, runner=timeout)


if __name__ == '__main__':
    unittest.main()
