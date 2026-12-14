"""Deterministic snapshot budget, coverage, cancellation and timing regressions."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_project import ProjectManager, _GitSnapshot
import test_gemini_project as project_tests


class SnapshotBudgets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manager = ProjectManager({})

    def tearDown(self):
        self.manager.close()
        self.tmp.cleanup()

    def test_text_deadline_retains_only_completed_reads(self):
        (self.root/'a.txt').write_text('first')
        (self.root/'b.txt').write_text('second')
        expired = False
        original = Path.open
        def open_file(path, *args, **kwargs):
            nonlocal expired
            stream = original(path, *args, **kwargs)
            if path.name == 'b.txt': expired = True
            return stream
        with patch('gemini_project.time.monotonic', side_effect=lambda: 2.0 if expired else 0.0), patch.object(Path, 'open', open_file):
            snapshot, complete = self.manager._text_snapshot(self.root)
        self.assertEqual(snapshot, {'a.txt':'first'})
        self.assertFalse(complete)

    def test_directory_enumeration_stops_at_global_cap(self):
        class Entries:
            count = 0
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def __iter__(self): return self
            def __next__(self):
                self.count += 1
                if self.count > 2000: raise AssertionError('unbounded directory enumeration')
                return object()
        entries = Entries()
        with patch('gemini_project.os.scandir', return_value=entries):
            snapshot, complete = self.manager._text_snapshot(self.root)
        self.assertEqual(entries.count, 2000)
        self.assertEqual(snapshot, {})
        self.assertFalse(complete)

    def test_cancelled_pair_skips_git_process_and_directory_enumeration(self):
        with patch('gemini_project.subprocess.run') as git, patch('gemini_project.os.scandir') as scan:
            before, text, complete = self.manager._snapshots(self.root, {'cancelled':True})
        git.assert_not_called()
        scan.assert_not_called()
        self.assertFalse(before.complete)
        self.assertEqual(text, {})
        self.assertFalse(complete)

    def test_git_subprocesses_share_one_deadline(self):
        clock = [0.0]
        calls = []
        def git(command, **kwargs):
            calls.append(kwargs['timeout'])
            if 'rev-parse' in command:
                clock[0] = .75
                return subprocess.CompletedProcess(command, 0, str(self.root).encode()+b'\n', b'')
            raise subprocess.TimeoutExpired(command, kwargs['timeout'])
        with patch('gemini_project.time.monotonic', side_effect=lambda: clock[0]), patch('gemini_project.subprocess.run', side_effect=git):
            snapshot = self.manager._git(self.root)
        self.assertIsNone(snapshot)
        self.assertEqual(calls, [1.0, .25])

    def test_git_hash_cancellation_omits_partial_file(self):
        (self.root/'a.txt').write_text('first')
        (self.root/'b.txt').write_bytes(b'x'*70000)
        task = {'cancelled':False}
        original = Path.open
        def open_file(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if path.name == 'b.txt': task['cancelled'] = True
            return stream
        def git(command, **kwargs):
            output = str(self.root).encode()+b'\n' if 'rev-parse' in command else b'?? a.txt\0?? b.txt\0'
            return subprocess.CompletedProcess(command, 0, output, b'')
        with patch('gemini_project.subprocess.run', side_effect=git), patch.object(Path, 'open', open_file):
            snapshot, text, complete = self.manager._snapshots(self.root, task)
        self.assertEqual(list(snapshot), ['a.txt'])
        self.assertFalse(snapshot.complete)
        self.assertEqual(text, {})
        self.assertFalse(complete)


class SnapshotTurnEvidence(unittest.TestCase):
    setUp = project_tests.Projects.setUp
    tearDown = project_tests.Projects.tearDown
    finish = project_tests.Projects.finish

    def test_incomplete_snapshots_do_not_invent_additions_or_deletions(self):
        before = _GitSnapshot({'only-before.txt':('M',('one',1,1)), 'both.txt':('M',('old',1,1))}, complete=False)
        after = _GitSnapshot({'only-after.txt':('M',('two',1,1)), 'both.txt':('M',('new',1,1))}, complete=False)
        snapshots = [(before, {'only-before.txt':'old','both.txt':'old'}, False),
                     (after, {'only-after.txt':'new','both.txt':'new'}, False)]
        with patch.object(self.manager, '_snapshots', side_effect=snapshots):
            result = self.finish(self.manager.start(self.opened['id'], 'ok'))
        self.assertEqual([change['path'] for change in result['changes']], ['both.txt'])
        self.assertIn('-old', result['changes'][0]['diff'])
        self.assertTrue(result['changes_supported'])
        self.assertFalse(result['changes_complete'])

    def test_preview_limit_marks_coverage_incomplete(self):
        before = {f'file{index:03}.txt':'old' for index in range(51)}
        after = {name:'new' for name in before}
        snapshots = [(_GitSnapshot(), before, True), (_GitSnapshot(), after, True)]
        with patch.object(self.manager, '_snapshots', side_effect=snapshots):
            result = self.finish(self.manager.start(self.opened['id'], 'ok'))
        self.assertEqual(len(result['changes']), 50)
        self.assertFalse(result['changes_complete'])

    def test_complete_non_git_preview_and_terminal_timing(self):
        result = self.finish(self.manager.start(self.opened['id'], 'edit'))
        self.assertTrue(result['changes_complete'])
        self.assertEqual(result['phase'], 'finished')
        self.assertIsInstance(result['first_output_ms'], int)
        self.assertLessEqual(result['first_output_ms'], result['elapsed_ms'])
        with patch('gemini_project.time.monotonic', return_value=1000000000):
            later = self.manager.status(result['id'])
        self.assertEqual(later['elapsed_ms'], result['elapsed_ms'])

    def test_runtime_phases_and_first_output_are_reported_once(self):
        self.cli.write_text('''#!/usr/bin/env python3
import json
events=[{'event':'init'},
        {'event':'step_update','step_update':{'tool_name':'read_file','state':'RUNNING'}},
        {'event':'step_update','step_update':{'tool_name':'read_file','state':'DONE'}},
        {'event':'step_update','step_update':{'text_delta':'one'}},
        {'event':'step_update','step_update':{'text_delta':'two'}},
        {'event':'result','result':{'status':'SUCCESS','response':'done'}}]
for event in events: print(json.dumps(event),flush=True)
''')
        observed = []
        original_event = self.manager._event
        original_popen = subprocess.Popen
        def event(task, *args, **kwargs):
            observed.append((task['phase'], task['first_output_ms']))
            return original_event(task, *args, **kwargs)
        def popen(*args, **kwargs):
            if args[0][0] == str(self.cli):
                running = next(iter(self.manager.tasks.values()))
                self.assertEqual(running['phase'], 'starting_runtime')
            return original_popen(*args, **kwargs)
        with patch.object(self.manager, '_event', side_effect=event), patch('gemini_project.subprocess.Popen', side_effect=popen):
            result = self.finish(self.manager.start(self.opened['id'], 'ok'))
        self.assertEqual([phase for phase, _ in observed],
                         ['waiting_model','running_tools','waiting_model','generating','generating','finished'])
        self.assertIsNone(observed[2][1])
        self.assertEqual(observed[3][1], observed[4][1])
        self.assertEqual(result['first_output_ms'], observed[3][1])

    def test_preparing_cancellation_never_starts_runtime(self):
        import threading
        entered = threading.Event()
        release = threading.Event()
        original = self.manager._git
        def snapshot(root):
            entered.set()
            self.assertTrue(release.wait(2))
            return original(root)
        with patch.object(self.manager, '_git', side_effect=snapshot), patch('gemini_project.subprocess.Popen') as runtime:
            task = self.manager.start(self.opened['id'], 'ok')
            self.assertTrue(entered.wait(2))
            preparing = self.manager.status(task['id'])
            self.assertEqual(preparing['phase'], 'preparing_project')
            self.assertIsNone(preparing['first_output_ms'])
            self.manager.cancel(task['id'])
            release.set()
            result = self.finish(task)
        runtime.assert_not_called()
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['phase'], 'finished')
        self.assertFalse(result['changes_complete'])


if __name__ == '__main__':
    unittest.main()
