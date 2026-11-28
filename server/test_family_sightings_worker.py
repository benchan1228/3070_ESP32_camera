"""Synthetic event-to-dashboard integration, with inference outputs supplied by the test."""
import os
import tempfile
import unittest
import uuid
from unittest.mock import patch

fixture = tempfile.TemporaryDirectory(prefix='family-visit-events-')
os.environ['CAMERA_DATA_DIR'] = fixture.name

from fastapi import FastAPI
from fastapi.testclient import TestClient
import event_queue
import family_events
import store
import worker


class Models:
    def __init__(self, verdict, people=True):
        self.verdict = verdict
        self.people = people
        self.detections = 0
        self.assessments = 0

    def detect_people(self, path):
        self.detections += 1
        return [[0, 0, 50, 50]] if self.people else []

    def assess_event(self, paths, frames):
        self.assessments += 1
        if self.verdict == 'error':
            raise ValueError('Synthetic assessment unavailable')
        return self.verdict, 'Synthetic observation', None, [1]


class FamilySightingsWorkerTests(unittest.TestCase):
    owner = 7
    members = [{'member_id':'test-member', 'display_name':'Demo member', 'frame_indices':[1,2]}]

    def setUp(self):
        app = FastAPI()
        @app.middleware('http')
        async def owner(request, next_handler):
            request.state.user = {'id':self.owner, 'role':'viewer'}
            return await next_handler(request)
        family_events.install_family_events(app)
        self.client = TestClient(app)
        with store.db() as connection:
            for table in ('events', 'jobs', 'push_events', 'alarm_decisions'):
                connection.execute('DELETE FROM ' + table)

    def seed(self, owner=7):
        name = uuid.uuid4().hex
        with store.db() as connection:
            event = event_queue.ensure_event(connection, 'test-camera', name, owner, 2)
            for index in (1, 2):
                job = uuid.uuid4().hex * 2
                connection.execute('''INSERT INTO jobs
                    (id,digest,device,event,photo_index,night,received,owner_id,event_key,state)
                    VALUES(?,?,?,?,?,0,?,?,?,'collecting')''',
                    (job, job, 'test-camera', name, index, store.now(), owner, event['id']))
                (store.INCOMING / (job + '.jpg')).write_bytes(b'synthetic frame')
                event_queue.register_frame(connection, event['id'])
        return event['id']

    def run_worker(self, verdict, *, people=True, status='confirmed', current=True):
        candidates = status == 'confirmed'
        visit = {'sightings':{'synthetic':True} if candidates else None, 'family_evidence':None,
                 'check':{'status':status, 'frames_expected':2, 'frames_checked':2}}
        models = Models(verdict, people)
        with patch('server_faces.inspect_visit',return_value=visit), \
             patch('server_faces.verified_sightings',return_value=self.members if current else []):
            self.assertTrue(worker.process_one(models))
        self.assertEqual(models.detections, 2)
        return models

    def history(self):
        response = self.client.get('/api/family/events')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_mixed_suspicious_keeps_alert_and_family_history_is_scoped(self):
        key = self.seed()
        self.run_worker('suspicious')
        event = self.history()['items'][0]
        self.assertEqual((event['id'],event['family_outcome'],event['family_members']),
                         (key,'suspicious',self.members))
        self.assertEqual([f['photo_index'] for f in event['frames']],[1,2])
        for frame in event['frames']:
            self.assertRegex(frame['photo_url'],r'^/photos/[a-f0-9]{64}\.jpg$')
        self.assertEqual(self.client.delete('/api/family/events/'+key).status_code,404)
        self.assertEqual(self.client.get('/api/family/events/'+key+'/photo?frame_index=1').status_code,404)
        with store.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM push_events').fetchone()[0],1)
        self.owner = 99
        self.assertEqual(self.history(),{'items':[],'latest_check':None})

    def test_face_without_person_box_runs_behavior_and_preserves_discard(self):
        self.seed()
        self.assertEqual(self.run_worker('normal',people=False).assessments,1)
        result = self.history()
        self.assertEqual(result['items'][0]['family_outcome'],'discarded')
        self.assertEqual(result['latest_check']['status'],'confirmed')
        self.seed()
        self.assertEqual(self.run_worker('normal',people=False,status='no_face').assessments,0)
        result = self.history()
        self.assertEqual(len(result['items']),1)
        self.assertEqual((result['latest_check']['status'],result['latest_check']['device_id']),
                         ('no_face','test-camera'))

    def test_failed_behavior_retains_sighting_in_review_and_after_human_decision(self):
        key = self.seed()
        self.run_worker('error')
        self.assertEqual(self.history()['items'][0]['family_outcome'],'review')
        event_queue.decide_event(key,'dismiss','Synthetic review',owner_id=self.owner)
        result = self.history()
        self.assertEqual(result['items'][0]['family_outcome'],'discarded')
        self.assertEqual(result['items'][0]['family_members'],self.members)
        self.assertEqual(result['latest_check']['status'],'confirmed')

    def test_revoked_sighting_is_not_published_and_unchecked_events_do_not_claim_a_check(self):
        self.seed()
        self.run_worker('normal',current=False)
        result = self.history()
        self.assertEqual(result['items'],[])
        self.assertEqual(result['latest_check']['status'],'no_match')
        self.seed()
        worker.process_review_one()
        self.assertEqual(self.history()['latest_check'],result['latest_check'])

    def test_failed_inspection_updates_latest_check_and_preserves_alert(self):
        self.seed()
        with patch('server_faces.inspect_visit',side_effect=RuntimeError('Synthetic inspection failure')), \
             self.assertLogs(level='ERROR'):
            self.assertTrue(worker.process_one(Models('suspicious')))
        result = self.history()
        self.assertEqual(result['items'],[])
        self.assertEqual((result['latest_check']['status'],result['latest_check']['frames_expected']),
                         ('unavailable',2))
        with store.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM push_events').fetchone()[0],1)

    def test_family_exemption_requires_matches_in_every_suspicious_evidence_frame(self):
        from alarm_policy import decide_in_transaction
        event = {'id':self.seed(), 'device':'test-camera', 'owner_id':self.owner}
        validated = {'frames':[{'frame_index':1,'matches':[{'member_id':'known'}]},
                               {'frame_index':2,'matches':[{'member_id':'known'}]}]}
        with store.db() as c, patch('server_faces.valid_evidence',return_value=True):
            for evidence, expected in (([1,2],'exempted'),([2,3],'alert'),([3],'alert'),([],'alert')):
                with self.subTest(evidence=evidence):
                    decision=decide_in_transaction(c,event,[], 'suspicious',evidence, family_evidence=validated)
                    self.assertEqual(decision['decision'],expected)
            for evidence, expected in (([], 'review'), ([1], 'alert')):
                with self.subTest(partial_violence=evidence):
                    decision=decide_in_transaction(c,event,[],'suspicious',evidence,family_evidence=validated,
                                                   partial=True,activity_type='violence')
                    self.assertEqual(decision['decision'],expected)
            held=decide_in_transaction(c,event,[],'suspicious',[1,2],family_evidence=validated,
                                       activity_type='knife_held')
            self.assertEqual((held['decision'],held['family_exemption_blocked']),('alert','knife_held'))
            actor={'coverage':'complete','actions':[{'actor_track_id':'p1','target_track_ids':[],
                   'description':'The person is looking at the camera and touching their glasses.',
                   'verdict':'suspicious','evidence_frame_indices':[1]}]}
            tracks={'tracks':[{'track_id':'p1','observations':[{'frame_index':1}]}]}
            conflict=decide_in_transaction(c,event,[],'normal',[],actor,tracks,family_evidence=validated)
            self.assertEqual((conflict['decision'],conflict['family_exemption_blocked']),('review','appearance_only'))

    def test_violence_keeps_alert_and_family_sighting_when_all_flagged_frames_match(self):
        key=self.seed()
        recognized={'frames':[{'frame_index':1,'matches':[{'member_id':'test-member'}]},
                              {'frame_index':2,'matches':[{'member_id':'test-member'}]}]}
        visit={'family_evidence':recognized,'sightings':recognized,'check':{'status':'confirmed'}}
        models=Models('suspicious')
        with patch.object(models,'assess_event',return_value=('suspicious','Visible physical harm.','violence',[1,2])), \
             patch('server_faces.inspect_visit',return_value=visit), \
             patch('server_faces.valid_evidence',return_value=True), \
             patch('server_faces.verified_sightings',return_value=self.members):
            self.assertTrue(worker.process_one(models))
        item=self.history()['items'][0]
        self.assertEqual((item['id'],item['family_outcome'],item['family_members']),(key,'suspicious',self.members))
        with store.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM push_events').fetchone()[0],1)
            decision=c.execute('SELECT assessment,decision FROM alarm_decisions WHERE event_key=?',(key,)).fetchone()
            import json
            self.assertEqual(json.loads(decision['assessment'])['activity_type'],'violence')
            self.assertEqual(json.loads(decision['decision'])['family_exemption_blocked'],'violence')

    def test_enrolled_template_flows_through_matching_alarm_policy_and_family_history(self):
        import numpy as np
        import face_registry
        import server_faces
        feature = np.eye(1,128,dtype=np.float32)[0]
        with store.db() as c:
            c.execute("INSERT INTO devices VALUES ('test-camera', ?, 'synthetic')",(self.owner,))
            member = face_registry.create_member(c,self.owner,'Synthetic family')
            server_faces.enroll(c,self.owner,member['id'],[feature])
        face = {'bbox':[5,4,18,15], 'feature':feature}
        for people, expected in ((True,'exempted'),(False,'suspicious')):
            with self.subTest(expected=expected):
                key = self.seed()
                with patch.object(server_faces,'available',return_value=True), \
                     patch.object(server_faces.cv2,'imread',return_value=np.zeros((50,50,3),dtype=np.uint8)), \
                     patch.object(server_faces,'extract',return_value=[face]):
                    self.assertTrue(worker.process_one(Models('suspicious',people)))
                received = self.history()
                newest = received['items'][0]
                self.assertEqual((newest['id'],newest['family_outcome']),(key,expected))
                self.assertEqual(newest['family_members'],[{'member_id':member['id'],
                    'display_name':'Synthetic family','frame_indices':[1,2]}])
                self.assertEqual(received['latest_check']['status'],'confirmed')
                if expected == 'exempted':
                    self.assertEqual(self.client.get(newest['frames'][0]['photo_url']).content,b'synthetic frame')
                with store.db() as c:
                    count = c.execute('SELECT count(*) FROM push_events').fetchone()[0]
                    self.assertEqual(count,int(expected=='suspicious'))


if __name__=='__main__':
    unittest.main()
