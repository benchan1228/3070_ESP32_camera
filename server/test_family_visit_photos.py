"""Exercise visit media with synthetic photos and an isolated dashboard store."""
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

fixture = tempfile.TemporaryDirectory(prefix='family-photo-api-')
os.environ['CAMERA_DATA_DIR'] = fixture.name

from fastapi import FastAPI
from fastapi.testclient import TestClient
import family_events
import store


class FamilyVisitPhotoTests(unittest.TestCase):
    def setUp(self):
        self.owner = 1
        app = FastAPI()

        @app.middleware('http')
        async def identify(request, next_handler):
            request.state.user = {'id': self.owner, 'role': 'viewer'}
            return await next_handler(request)

        family_events.install_family_events(app)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def visit(self, state='discarded', *, days=0, human=False, family=True):
        key = uuid.uuid4().hex * 2
        received = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        report = {'id':key, 'event_id':key, 'status':'normal', 'detected_at':received}
        if family:
            report['family_members'] = [{'display_name':'Test member','frame_indices':[2,4]}]
        if human:
            report['review_source'] = 'human'
        files = []
        with store.db() as c:
            c.execute('''INSERT INTO events
                (id,device,event,owner_id,expected_frames,received,deadline,state,report)
                VALUES(?,'test-camera',?,?,5,?,0,?,?)''',
                (key,key,self.owner,received,state,json.dumps(report)))
            for index in range(1,6):
                job = uuid.uuid4().hex * 2
                c.execute('''INSERT INTO jobs
                    (id,digest,device,event,photo_index,night,received,owner_id,event_key,state)
                    VALUES(?,?,'test-camera',?,?,0,?,?,?,?)''',
                    (job,job,key,index,received,self.owner,key,state))
                folder = store.INCOMING if index%2 and state!='suspicious' else store.PHOTOS
                file = folder / (job+'.jpg')
                file.write_bytes(b'fake jpeg frame '+bytes([index]))
                files.append(file)
        return key, files

    def get_visit(self, key):
        result=self.client.get('/api/family/events',params={'limit':100})
        self.assertEqual(result.status_code,200)
        return next((v for v in result.json()['items'] if v['id']==key),None)

    def test_legacy_surviving_originals_use_real_burst_numbers_and_owner(self):
        key, files = self.visit()
        files[2].unlink()
        visit = self.get_visit(key)
        self.assertEqual(visit['family_outcome'],'discarded')
        self.assertEqual([f['photo_index'] for f in visit['frames']],[1,2,4,5])
        for f in visit['frames']:
            response = self.client.get(f['photo_url'])
            self.assertEqual(response.content,files[f['photo_index']-1].read_bytes())
            self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertEqual(self.client.get(f'/api/family/events/{key}/photo?frame_index=3').status_code,404)
        self.owner=2
        self.assertIsNone(self.get_visit(key))
        self.assertEqual(self.client.get(visit['photo_url']).status_code,404)
        self.assertEqual(self.client.delete('/api/family/events/'+key).status_code,404)

    def test_delete_only_photos_and_never_relist_after_tombstone(self):
        key, files = self.visit()
        url = self.get_visit(key)['photo_url']
        for _ in range(2):
            self.assertEqual(self.client.delete('/api/family/events/'+key).status_code,200)
        self.assertFalse(any(p.exists() for p in files))
        files[0].write_bytes(b'stale bytes')
        self.assertEqual(self.client.get(url).status_code,404)
        visit = self.get_visit(key)
        self.assertTrue(visit['media_deleted'])
        self.assertEqual(visit['frames'],[])
        self.assertEqual(visit['family_members'][0]['display_name'],'Test member')

    def test_expiry_and_interrupted_delete_are_reconciled(self):
        key, files = self.visit(days=8)
        with patch.dict(os.environ,{'FAMILY_EXEMPTION_RETENTION_DAYS':'7'}):
            self.assertEqual(self.get_visit(key)['frames'],[])
        self.assertFalse(any(p.exists() for p in files))
        key, files = self.visit()
        with patch.object(family_events,'_purge_photos',side_effect=OSError('interrupted cleanup')):
            with self.assertRaises(OSError):
                self.client.delete('/api/family/events/'+key)
        with patch.dict(os.environ,{'FAMILY_EXEMPTION_RETENTION_DAYS':'0'}):
            self.assertTrue(self.get_visit(key)['media_deleted'])
        self.assertFalse(any(p.exists() for p in files))

    def test_human_dismiss_and_unrecognised_never_publish_surviving_bytes(self):
        for options in ({'human':True},{'family':False}):
            key, files = self.visit(**options)
            visit = self.get_visit(key)
            self.assertFalse((visit or {}).get('frames'))
            url = f'/api/family/events/{key}/photo?frame_index=1'
            self.assertEqual(self.client.get(url).status_code,404)
            self.assertEqual(self.client.delete('/api/family/events/'+key).status_code,404)

    def test_alert_and_review_keep_existing_evidence_routes_and_delete_controls(self):
        for state in ('suspicious','review'):
            key, files = self.visit(state)
            urls = [frame['photo_url'] for frame in self.get_visit(key)['frames']]
            expected = (['/photos/'+p.name for p in files] if state=='suspicious' else
                        [f'/api/review/{key}/photo?frame_index={n}' for n in range(1,6)])
            self.assertEqual(urls,expected)
            self.assertEqual(self.client.delete('/api/family/events/'+key).status_code,404)
            self.assertTrue(all(p.exists() for p in files))


if __name__=='__main__':
    unittest.main()
