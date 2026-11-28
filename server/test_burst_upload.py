"""Run in its own interpreter with a temporary database; no real cameras or models."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

temp = tempfile.TemporaryDirectory()
os.environ['CAMERA_DATA_DIR'] = temp.name
os.environ['SHARED_DASHBOARD'] = '1'
os.environ.pop('GOOGLE_APPLICATION_CREDENTIALS', None)

import cv2
import numpy as np
from fastapi.testclient import TestClient
import main
import store


class BurstUploadTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(temp.name), store.DATA)
        self.client = TestClient(main.app,base_url='https://testserver',raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.owner = main.app.state.shared_owner_id
        self.camera = 'batch-camera'
        self.headers = {'X-Device-ID':self.camera, 'X-Event-ID':'new', 'X-Expected-Photos':'5',
                        'Authorization':'Bearer test-batch-token'}
        with store.db() as c:
            for table in ['events','jobs','devices']:
                c.execute('DELETE FROM '+table)
            c.execute('INSERT INTO devices VALUES(?,?,?)',
                      (self.camera,self.owner,hashlib.sha256(b'test-batch-token').hexdigest()))
        for path in store.INCOMING.iterdir():
            path.unlink()
        self.frames = [cv2.imencode('.jpg', np.full((16,24,3),i*31,dtype=np.uint8))[1].tobytes() for i in range(5)]

    def batch(self,frames=None,headers=None,body=None):
        frames = self.frames if frames is None else frames
        request_headers = {**self.headers,'Content-Type':main.BURST_TYPE,
                           'X-Frame-Lengths':','.join(str(len(f)) for f in frames),**(headers or {})}
        return self.client.post('/api/device/upload',headers=request_headers,
                                content=b''.join(frames) if body is None else body)

    def single(self,index):
        return self.client.post('/api/device/upload',headers={**self.headers,'Content-Type':'image/jpeg',
                                'X-Photo-Index':str(index)},content=self.frames[index-1])

    def check_rows(self,indices):
        with store.db() as c:
            rows=c.execute('SELECT id,digest,photo_index FROM jobs ORDER BY photo_index').fetchall()
            self.assertEqual(indices,[r['photo_index'] for r in rows])
            for row in rows:
                original=self.frames[row['photo_index']-1]
                self.assertEqual(row['digest'],hashlib.sha256(original).hexdigest())
                self.assertEqual((store.INCOMING/(row['id']+'.jpg')).read_bytes(),original)
            if indices:
                self.assertEqual(c.execute('SELECT state,expected_frames FROM events').fetchone()[:],('queued',5))

    def test_legacy_prefix_then_atomic_retry_and_fallback(self):
        first = self.single(1)
        self.assertEqual(first.status_code,201)
        for _ in range(2):
            reply = self.batch()
            self.assertEqual((reply.status_code,reply.content,reply.headers.get('X-Burst-Received')),(204,b'','new'))
            self.assertEqual(reply.headers.get('X-Event-Audio-Encoding'),'deflate')
        self.assertTrue(self.single(3).json()['duplicate'])
        changed = self.frames.copy()
        changed[4]=self.frames[0]
        self.assertEqual(self.batch(changed).status_code,409)
        self.check_rows([1,2,3,4,5])

    def test_sparse_manifest_preserves_positions_and_queues_immediately(self):
        sparse = [self.frames[0],b'',b'',self.frames[3],self.frames[4]]
        self.assertEqual(self.batch(sparse).status_code,204)
        self.assertEqual(self.batch(sparse).status_code,204)
        reduced = [b'',*sparse[1:]]
        self.assertEqual(self.batch(reduced).status_code,409)
        self.check_rows([1,4,5])

    def test_invalid_manifest_jpeg_or_auth_never_partially_saves(self):
        tests = [(self.batch(headers={'Authorization':'Bearer wrong'}),401),
                 (self.batch(headers={'X-Frame-Lengths':'4,5'}),400),
                 (self.batch(headers={'X-Frame-Lengths':'0,0,0,0,0'}),400),
                 (self.batch(headers={'X-Frame-Lengths':'4194305,0,0,0,0'}),413),
                 (self.batch(body=b''.join(self.frames)[:-1]),422),
                 (self.batch(body=b''.join(self.frames)+b'X'),413),
                 (self.batch([*self.frames[:-1],b'bad jpeg']),422)]
        for result,expected in tests:self.assertEqual(result.status_code,expected,result.text)
        self.check_rows([])
        self.assertEqual(list(store.INCOMING.iterdir()),[])

    def test_write_failure_rolls_back_new_frames_only(self):
        self.assertEqual(self.single(1).status_code,201)
        with patch('main.os.fsync',side_effect=[None,OSError('simulated full disk')]):
            self.assertEqual(self.batch().status_code,500)
        with store.db() as c:
            self.assertEqual(c.execute('SELECT photo_index FROM jobs').fetchall()[0][0],1)
            self.assertEqual(c.execute('SELECT state FROM events').fetchone()[0],'collecting')
        self.assertEqual(len(list(store.INCOMING.iterdir())),1)
        self.assertEqual(self.batch().status_code,204)
        self.check_rows([1,2,3,4,5])


if __name__=='__main__': unittest.main()
