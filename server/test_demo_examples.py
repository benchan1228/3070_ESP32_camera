import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from demo_examples import find_examples


class ArchivedExamples(unittest.TestCase):
    key = 'a' * 64
    first, second = 'b' * 64, 'c' * 64

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        (self.data/'photos').mkdir()
        self.db = self.data/'queue.sqlite3'
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript("""
                CREATE TABLE events(seq INTEGER PRIMARY KEY,id,owner_id,state,received,expected_frames,report);
                CREATE TABLE jobs(id,event_key,owner_id,photo_index,digest);
                CREATE TABLE alarm_decisions(seq INTEGER PRIMARY KEY,event_key,assessment,decision);
                CREATE TABLE manual_decisions(job_id,action);
            """)
            report = dict(model_verdict='suspicious', evidence_frame_indices=[2], activity_type='suspicious')
            decision = dict(model_verdict='suspicious', decision='alert')
            c.execute('INSERT INTO events VALUES(1,?,1,?,?,2,?)',
                      (self.key, 'suspicious', '2026-11-21T12:00:00+00:00', json.dumps(report)))
            c.execute('INSERT INTO alarm_decisions VALUES(1,?,?,?)',
                      (self.key, json.dumps(dict(model_verdict='suspicious')), json.dumps(decision)))
            for index, key in enumerate((self.first, self.second), 1):
                data = b'fixture image ' + str(index).encode()
                (self.data/'photos'/(key+'.jpg')).write_bytes(data)
                c.execute('INSERT INTO jobs VALUES(?,?,1,?,?)', (key, self.key, index, hashlib.sha256(data).hexdigest()))

    def test_original_ai_decision_picks_evidence_photo_without_writing(self):
        before = self.db.read_bytes()
        result, = find_examples(self.data)
        self.assertEqual(result['id'], self.key)
        self.assertEqual(result['photo_id'], self.second)
        self.assertEqual(result['frames'], 2)
        self.assertEqual(before, self.db.read_bytes())

    def test_human_review_or_inconsistent_audit_is_excluded(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('INSERT INTO manual_decisions VALUES(?,?)', (self.key, 'keep'))
        self.assertEqual([], find_examples(self.data))
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute('DELETE FROM manual_decisions')
            c.execute('UPDATE alarm_decisions SET assessment=?', (json.dumps({'model_verdict':'uncertain'}),))
        self.assertEqual([], find_examples(self.data))

    def test_changed_or_missing_photos_are_excluded(self):
        path = self.data/'photos'/(self.first+'.jpg')
        path.write_bytes(b'replacement')
        self.assertEqual([], find_examples(self.data))
        path.unlink()
        self.assertEqual([], find_examples(self.data))


if __name__ == '__main__':
    unittest.main()
