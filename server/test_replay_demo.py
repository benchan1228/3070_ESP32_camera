import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import event_queue
import replay_demo as replay
import store
from push_events import enqueue_event, schema as push_schema


class DemoReplay(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        for directory in ('incoming','photos'):
            (root/directory).mkdir()
        settings = patch.multiple(store, DATA=root, INCOMING=root/'incoming', PHOTOS=root/'photos')
        settings.start()
        self.addCleanup(settings.stop)
        self.source = {'photo_id':'a'*64, 'id':'b'*64}
        self.source_path = store.PHOTOS/('a'*64+'.jpg')
        self.source_path.write_bytes(b'original archived image')
        with closing(sqlite3.connect(root/'queue.sqlite3')) as c, c:
            c.executescript("""
                CREATE TABLE devices(device TEXT PRIMARY KEY,owner_id INTEGER,token_digest TEXT);
                CREATE TABLE jobs(seq INTEGER PRIMARY KEY,id UNIQUE,digest,device,event,photo_index INTEGER,
                    night,received,state,owner_id,event_key,captured_at);
                CREATE TABLE alarm_decisions(seq INTEGER PRIMARY KEY,event_key,assessment,decision);
            """)
            event_queue.schema(c)
            push_schema(c)
            c.execute("INSERT INTO jobs(id,event_key,digest,state,owner_id) VALUES(?,?,?,'suspicious',7)",
                      (self.source['photo_id'],self.source['id'],hashlib.sha256(self.source_path.read_bytes()).hexdigest()))

    def test_real_queue_and_alert_isolation(self):
        run = replay.enqueue(self.source)
        device, _, key, frame = replay.identifiers(run)
        with replay.database() as c:
            new = c.execute('SELECT * FROM events WHERE id=?',(key,)).fetchone()
            self.assertEqual((device,None,1,'queued'), (new['device'],new['owner_id'],new['expected_frames'],new['state']))
            c.execute("UPDATE events SET state='processing' WHERE id=?", (key,))
        self.assertFalse(replay.cleanup(run))
        with replay.database() as c:
            c.execute("UPDATE events SET state='suspicious' WHERE id=?", (key,))
            c.execute("UPDATE jobs SET state='suspicious' WHERE id=?", (frame,))
            enqueue_event(c,key)
            self.assertEqual(0,c.execute('SELECT count(*) FROM push_events').fetchone()[0])
            c.execute('INSERT INTO alarm_decisions(event_key) VALUES(?)',(key,))
        self.assertTrue(replay.tidy())
        with replay.database() as c:
            for name in ('events','alarm_decisions','demo_replays','devices','push_events'):
                self.assertEqual(0,c.execute('SELECT count(*) FROM '+name).fetchone()[0],name)
            self.assertEqual([self.source['photo_id']], [r['id'] for r in c.execute('SELECT id FROM jobs')])
        self.assertTrue(self.source_path.exists())
        self.assertFalse((store.INCOMING/(frame+'.jpg')).exists())

    def test_reject_changed_original_and_never_delete_reassigned_camera(self):
        self.source_path.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'original photo changed'):
            replay.enqueue(self.source)
        self.source_path.write_bytes(b'original archived image')
        run = replay.enqueue(self.source)
        device,_,key,_ = replay.identifiers(run)
        with replay.database() as c:
            c.execute('UPDATE devices SET owner_id=7 WHERE device=?',(device,))
        with self.assertRaisesRegex(ValueError,'camera data changed'):
            replay.cleanup(run)
        with replay.database() as c:
            self.assertIsNotNone(c.execute('SELECT 1 FROM events WHERE id=?',(key,)).fetchone())


if __name__ == '__main__':
    unittest.main()
