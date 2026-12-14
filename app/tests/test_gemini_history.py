import concurrent.futures
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gemini_history import HistoryStore, HistoryError

class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HistoryStore(self.tmp.name)
    def tearDown(self): self.tmp.cleanup()
    def test_atomic_reopen_and_permissions(self):
        record = self.store.create()
        record['title'] = 'Saved title'
        self.store.save(record)
        self.assertEqual(HistoryStore(self.tmp.name).get(record['id'])['title'], 'Saved title')
        self.assertEqual(os.stat(self.tmp.name).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(Path(self.tmp.name) / (record['id'] + '.json')).st_mode & 0o777, 0o600)
        self.store.delete(record['id'])
        self.assertEqual(self.store.list(), [])
    def test_concurrent_independent_stores(self):
        def create(_): return HistoryStore(self.tmp.name).create()['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(create, range(24)))
        self.assertEqual(len(set(ids)), 24)
        self.assertEqual(len(self.store.list()), 24)
    def test_corruption_and_failure_preserve_good_data(self):
        good = self.store.create()
        target = Path(self.tmp.name) / (good['id'] + '.json')
        original = target.read_bytes()
        good['turns'] = [{}]
        with self.assertRaises(HistoryError): self.store.save(good)
        self.assertEqual(target.read_bytes(), original)
        target.write_text('{broken')
        with self.assertRaisesRegex(HistoryError, 'corrupt'): self.store.get(good['id'])
        self.assertEqual(target.read_text(), '{broken')
    def test_invalid_ids_and_record_limits(self):
        for value in ('../secret', '', 'a'*32):
            with self.assertRaises(HistoryError): self.store.get(value)
        record = self.store.create()
        record['title'] = 'x' * 201
        with self.assertRaises(HistoryError): self.store.save(record)

    def test_replace_failure_preserves_original_and_removes_temporary_file(self):
        record=self.store.create()
        target=Path(self.tmp.name)/(record['id']+'.json'); original=target.read_bytes()
        record['title']='Updated'
        with patch('gemini_history.os.replace',side_effect=OSError('disk failure')):
            with self.assertRaises(HistoryError): self.store.save(record)
        self.assertEqual(target.read_bytes(),original)
        self.assertEqual(list(Path(self.tmp.name).glob('.conversation-*')),[])

    def test_concurrent_read_modify_write_keeps_all_changes(self):
        record=self.store.create(); record['title']='0'; self.store.save(record)
        def increment(_):
            def update(r): r['title']=str(int(r['title'])+1)
            HistoryStore(self.tmp.name).mutate(record['id'],update)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(increment,range(24)))
        self.assertEqual(self.store.get(record['id'])['title'],'24')
