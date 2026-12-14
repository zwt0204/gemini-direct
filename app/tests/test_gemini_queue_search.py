import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gemini_project import ProjectManager, ProjectError

class FilenameSearchTests(unittest.TestCase):
    def test_recursive_search_guards_and_bounds(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root=Path(tmp); (root/'src').mkdir(); (root/'src'/'NativePanel.js').write_text('private contents')
            (root/'.env-match').write_text('secret'); (root/'credentials').mkdir()
            (root/'credentials'/'NativeSecret.js').write_text('secret')
            (Path(outside)/'NativeOutside.js').write_text('outside')
            (root/'link').symlink_to(outside,target_is_directory=True)
            (root/'src'/'cycle').symlink_to(root,target_is_directory=True)
            manager=ProjectManager({}); project=manager.open_project(tmp)
            result=manager.list_files(project['id'],query='native')
            self.assertEqual([f['path'] for f in result['files']],['src/NativePanel.js'])
            self.assertNotIn('private contents',str(result))
            for i in range(220): (root/'src'/('match'+str(i))).touch()
            self.assertEqual(len(manager.list_files(project['id'],query='match')['files']),200)
            for options in ({'query':'x'*201},{'path':'../'},{'path':'credentials','query':'Native'}):
                with self.assertRaises(ProjectError): manager.list_files(project['id'],**options)
