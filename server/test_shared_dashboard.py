"""Shared dashboard integration checks, using only a fresh temporary data directory.

Run this module in its own process, as run_tests.py does for every test module.
No camera, model service, or notification provider is contacted.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
import wave

temp = tempfile.TemporaryDirectory(prefix='shared-dashboard-tests-')
os.environ['CAMERA_DATA_DIR'] = temp.name
os.environ['SHARED_DASHBOARD'] = '1'
os.environ['UPLOAD_TOKEN'] = 'shared-test-legacy-camera-token'
os.environ.pop('GOOGLE_APPLICATION_CREDENTIALS', None)
os.environ.pop('DASHBOARD_PUBLIC_URL', None)

import cv2
import numpy as np
from fastapi.testclient import TestClient
import main
from audio_api import audio_db, AUDIO
from store import DATA, INCOMING, PHOTOS, db, now
from user_auth import COOKIE


class SharedDashboardTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(DATA).resolve(), Path(temp.name).resolve())
        self.owner = main.app.state.shared_owner_id
        self.accounts = main.app.state.accounts
        with self.accounts.db() as c:
            c.execute('DELETE FROM sessions')
            c.execute('DELETE FROM push_installations')
        with audio_db() as c:
            for table in ('talk_chunks', 'talk_sessions', 'audio_presence', 'event_audio',
                          'member_devices', 'device_commands', 'family_device_state',
                          'family_members', 'push_deliveries', 'push_events', 'jobs',
                          'events', 'devices'):
                c.execute('DELETE FROM ' + table)
        for directory in (INCOMING, PHOTOS, AUDIO):
            for path in directory.iterdir():
                if path.is_file():
                    path.unlink()
        self.client = TestClient(main.app, base_url='https://testserver')
        self.other = TestClient(main.app, base_url='https://testserver')
        self.device = TestClient(main.app, base_url='https://testserver')
        for client in (self.client, self.other, self.device):
            self.addCleanup(client.close)
        self.camera_token = 'shared-test-registered-camera-token'
        self.camera_digest = hashlib.sha256(self.camera_token.encode()).hexdigest()
        with db() as c:
            c.execute('INSERT INTO devices VALUES(?,?,?)',
                      ('shared-camera', self.owner, self.camera_digest))
        self.device_headers = {'Authorization': 'Bearer ' + self.camera_token,
                               'X-Device-ID': 'shared-camera'}
        self.jpeg = cv2.imencode('.jpg', np.zeros((32, 32, 3), dtype=np.uint8))[1].tobytes()

    def browser_headers(self, client=None):
        client = client or self.client
        response = client.get('/api/auth/me')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['id'], self.owner)
        return {'X-CSRF-Token': response.json()['csrf'], 'Origin': 'https://testserver'}

    def seed_job(self, key, event, state='suspicious', owner='shared'):
        if owner == 'shared':
            owner = self.owner
        report = {'id': key, 'report_id': key, 'status': state,
                  'analysis_status': 'completed', 'description': 'Synthetic shared report',
                  'timestamp': now(), 'device_id': 'shared-camera',
                  'photo_url': '/photos/' + key + '.jpg'}
        with db() as c:
            c.execute('''INSERT INTO jobs
                (id,digest,device,event,photo_index,night,received,state,owner_id,report)
                VALUES(?,?,?,?,?,?,?,?,?,?)''',
                      (key, hashlib.sha256(self.jpeg).hexdigest(), 'shared-camera',
                       event, 1, 0, now(), state, owner, json.dumps(report)))
        (INCOMING if state == 'review' else PHOTOS).joinpath(key + '.jpg').write_bytes(self.jpeg)
        return report

    def upload(self, event, token=None, device='shared-camera'):
        return self.device.post('/api/device/upload', content=self.jpeg, headers={
            'Authorization': 'Bearer ' + (self.camera_token if token is None else token),
            'Content-Type': 'image/jpeg', 'X-Device-ID': device, 'X-Event-ID': event,
            'X-Photo-Index': '1', 'X-Expected-Photos': '1'})

    @staticmethod
    def wav_bytes():
        output = io.BytesIO()
        with wave.open(output, 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b'\0\0' * 3200)
        return output.getvalue()

    def test_fresh_browsers_share_reports_without_login(self):
        self.seed_job('a' * 64, 'shared-report')
        for client in (self.client, self.other):
            self.assertEqual(client.get('/', follow_redirects=False).status_code, 200)
            self.assertEqual(client.get('/members').status_code, 200)
            for path in ('/api/analysis/latest', '/api/analysis/history', '/api/photos',
                         '/api/review', '/api/device/status', '/api/health',
                         '/api/audio/recordings', '/api/family/members', '/api/family/events'):
                response = client.get(path)
                self.assertEqual(response.status_code, 200, (path, response.text))
            history = client.get('/api/analysis/history').json()['items']
            self.assertEqual([item['id'] for item in history], ['a' * 64])
            self.assertEqual(client.get('/photos/' + 'a' * 64 + '.jpg').content, self.jpeg)
            self.assertEqual(client.get('/api/analysis/report/' + 'a' * 64).status_code, 200)
            self.assertFalse(client.get('/api/health').json().get('login_required', False))
        self.assertNotEqual(self.client.cookies.get(COOKIE), self.other.cookies.get(COOKIE))

    def test_old_account_pages_redirect_and_admin_apis_are_disabled(self):
        for path in ('/login', '/account', '/admin'):
            response = self.client.get(path, follow_redirects=False)
            self.assertIn(response.status_code, (302, 303, 307, 308), path)
            self.assertEqual(response.headers['location'], '/')
        headers = self.browser_headers()
        requests = [
            ('GET', '/api/admin/users', None),
            ('POST', '/api/admin/users', {'username': 'blocked-user', 'password': 'Unused-test-password!'}),
            ('PATCH', '/api/admin/users/' + str(self.owner), {'active': False}),
            ('POST', '/api/auth/login', {'username': 'anything', 'password': 'anything'}),
            ('POST', '/api/auth/password', {'current_password': 'anything', 'new_password': 'Unused-test-password!'}),
            ('POST', '/api/admin/devices', {'device_id': 'shared-camera', 'owner_id': self.owner}),
        ]
        for method, path, body in requests:
            response = self.client.request(method, path, headers=headers, json=body)
            self.assertIn(response.status_code, (403, 404, 410), (path, response.text))
        with db() as c:
            self.assertEqual(c.execute('SELECT token_digest FROM devices WHERE device=?',
                                       ('shared-camera',)).fetchone()[0], self.camera_digest)

    def test_historical_admin_cookie_becomes_shared_browser_session(self):
        username = 'legacy-shared-test-admin'
        password = 'Synthetic-legacy-admin-password!'
        with self.accounts.db() as c:
            existing = c.execute('SELECT id FROM users WHERE username=?', (username,)).fetchone()
        if existing is None:
            self.accounts.create(username, password, 'admin')
        old_cookie = self.accounts.login(username, password, '127.0.0.1')
        self.client.cookies.set(COOKIE, old_cookie)
        response = self.client.get('/', follow_redirects=False)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('set-cookie', response.headers)
        # Use the server-issued cookie without an additional hostless test cookie.
        self.client.cookies.clear()
        self.client.cookies.update(response.cookies)
        me = self.client.get('/api/auth/me')
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()['id'], self.owner)
        self.assertEqual(me.json()['role'], 'viewer')
        self.assertNotEqual(self.client.cookies.get(COOKIE), old_cookie)

    def test_csrf_and_cross_origin_protect_shared_mutations(self):
        headers = self.browser_headers()
        body = {'display_name': 'Shared family member'}
        self.assertEqual(self.client.post('/api/family/members', json=body).status_code, 403)
        self.assertEqual(self.client.post('/api/family/members', json=body,
                                         headers={**headers, 'Origin': 'https://other.example'}).status_code, 403)
        self.assertEqual(self.client.post('/api/family/members', json=body,
                                         headers={**headers, 'Sec-Fetch-Site': 'cross-site'}).status_code, 403)
        self.assertEqual(self.other.post('/api/family/members', json=body, headers=headers).status_code, 403)
        self.assertEqual(self.client.post('/api/family/members', json=body, headers=headers).status_code, 201)

    def test_shared_review_decision_is_visible_to_every_browser(self):
        key = 'b' * 64
        self.seed_job(key, 'manual-review', state='review')
        self.assertEqual(self.other.get('/api/review').json()['items'][0]['id'], key)
        self.assertEqual(self.other.get('/api/review/' + key + '/photo').content, self.jpeg)
        response = self.client.post('/api/review/' + key,
                                    json={'action': 'keep', 'description': 'Observed activity in synthetic frame.'},
                                    headers=self.browser_headers())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['state'], 'suspicious')
        self.assertEqual(self.other.get('/api/review').json()['items'], [])
        self.assertEqual(self.other.get('/api/analysis/history').json()['items'][0]['id'], key)

    def test_unassigned_history_import_is_complete_and_idempotent(self):
        from shared_dashboard import prepare_shared_owner
        legacy = 'c' * 64
        event = 'd' * 64
        frame = 'e' * 64
        self.seed_job(legacy, 'unassigned-legacy', owner=None)
        report = self.seed_job(frame, 'unassigned-event', owner=None)
        report.update(id=event, report_id=event)
        with db() as c:
            c.execute('''INSERT INTO events
                (id,device,event,owner_id,expected_frames,received,deadline,state,report)
                VALUES(?,?,?,NULL,1,?,?,?,?)''',
                      (event, 'shared-camera', 'unassigned-event', now(), time.time(),
                       'suspicious', json.dumps(report)))
            c.execute('UPDATE jobs SET event_key=? WHERE id=?', (event, frame))
        prepare_shared_owner(self.accounts)
        prepare_shared_owner(self.accounts)
        with db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM jobs WHERE owner_id IS NULL').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM events WHERE owner_id IS NULL').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT count(*) FROM jobs').fetchone()[0], 2)
            self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0], 1)
        for client in (self.client, self.other):
            self.assertEqual({item['id'] for item in client.get('/api/analysis/history').json()['items']},
                             {legacy, event})

    def test_private_replay_survives_shared_dashboard_restart(self):
        from replay_demo import cleanup, enqueue, identifiers
        from shared_dashboard import prepare_shared_owner

        source = self.seed_job('d'*64, 'archive')
        with db() as c:
            c.execute('UPDATE jobs SET event_key=? WHERE id=?',('e'*64,source['id']))
        run = enqueue({'photo_id':source['id'],'id':'e'*64})
        _,_,event_key,frame = identifiers(run)
        try:
            legacy = self.seed_job('f'*64,'other-unassigned',owner=None)
            prepare_shared_owner(self.accounts)
            with db() as c:
                self.assertIsNone(c.execute('SELECT owner_id FROM events WHERE id=?',(event_key,)).fetchone()[0])
                self.assertIsNone(c.execute('SELECT owner_id FROM jobs WHERE id=?',(frame,)).fetchone()[0])
                self.assertEqual(self.owner,c.execute('SELECT owner_id FROM jobs WHERE id=?',(legacy['id'],)).fetchone()[0])
        finally:
            self.assertTrue(cleanup(run))

    def test_camera_token_remains_required_and_legacy_upload_joins_shared_owner(self):
        self.assertEqual(self.upload('bad-token', token='wrong').status_code, 401)
        upload = self.upload('registered-upload')
        self.assertEqual(upload.status_code, 201, upload.text)
        self.assertEqual(self.upload('legacy-bad', token='wrong', device='legacy-camera').status_code, 401)
        legacy = self.upload('legacy-upload', token=os.environ['UPLOAD_TOKEN'], device='legacy-camera')
        self.assertEqual(legacy.status_code, 201, legacy.text)
        with db() as c:
            for payload in (upload.json(), legacy.json()):
                self.assertEqual(c.execute('SELECT owner_id FROM jobs WHERE id=?',
                                          (payload['job_id'],)).fetchone()[0], self.owner)
                self.assertEqual(c.execute('SELECT owner_id FROM events WHERE id=?',
                                          (payload['event_key'],)).fetchone()[0], self.owner)
        for path in ('/api/device/event-status?device_id=shared-camera&event_id=registered-upload',
                     '/api/device/talk?device_id=shared-camera',
                     '/api/device/commands?device_id=shared-camera'):
            self.assertEqual(self.device.get(path, headers={'Authorization': 'Bearer wrong'}).status_code, 401, path)
        self.assertEqual(self.device.get('/api/device/event-status?device_id=shared-camera&event_id=registered-upload',
                                         headers=self.device_headers).status_code, 200)

    def test_audio_recordings_and_talk_work_without_login(self):
        self.seed_job('f' * 64, 'audio-event', state='review')
        wav = self.wav_bytes()
        headers = {**self.device_headers, 'X-Event-ID': 'audio-event', 'Content-Type': 'audio/wav'}
        self.assertEqual(self.device.post('/api/device/audio', content=wav,
                                         headers={**headers, 'Authorization': 'Bearer wrong'}).status_code, 401)
        response = self.device.post('/api/device/audio', content=wav, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        key = response.json()['id']
        self.assertEqual(self.other.get('/api/audio/recordings').json()['items'][0]['id'], key)
        self.assertEqual(self.other.get('/api/audio/recordings/' + key).content, wav)
        poll = '/api/device/talk?device_id=shared-camera&ready=true'
        self.assertEqual(self.device.get(poll, headers=self.device_headers).status_code, 204)
        browser_headers = self.browser_headers()
        start = self.client.post('/api/audio/talk/start', json={'device_id': 'shared-camera'}, headers=browser_headers)
        self.assertEqual(start.status_code, 200, start.text)
        sid = start.json()['session_id']
        audio_headers = {**browser_headers, 'X-Audio-Sequence': '0', 'Content-Type': 'application/octet-stream'}
        payload = b'\x00\x10' * 1600
        send = self.client.post('/api/audio/talk/' + sid, content=payload, headers=audio_headers)
        self.assertEqual(send.status_code, 200, send.text)
        other_headers = {**self.browser_headers(self.other), 'X-Audio-Sequence': '1',
                         'Content-Type': 'application/octet-stream'}
        self.assertIn(self.other.post('/api/audio/talk/' + sid, content=payload, headers=other_headers).status_code,
                      (403, 404, 409))
        delivered = self.device.get(poll, headers=self.device_headers)
        self.assertEqual(delivered.status_code, 200, delivered.text)
        self.assertEqual(delivered.content, payload)
        self.assertEqual(self.device.get(poll, headers=self.device_headers).status_code, 204)
        ack = self.device.post('/api/device/talk/ack', headers={**self.device_headers,
                               'X-Talk-ID': delivered.headers['x-talk-id'], 'X-Playback-OK': 'true'})
        self.assertEqual(ack.status_code, 200, ack.text)
        self.assertEqual(self.client.get('/api/audio/talk/' + sid + '/status').json()['chunks']['played'], 1)
        self.assertEqual(self.client.post('/api/audio/talk/' + sid + '/stop', headers=browser_headers).status_code, 200)

    def test_shared_family_crud_and_camera_enrollment(self):
        headers = self.browser_headers()
        response = self.client.post('/api/family/members', json={'display_name': 'Family one'}, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        member = response.json()['member']['id']
        self.assertEqual(self.other.get('/api/family/members').json()['members'][0]['id'], member)
        other_headers = self.browser_headers(self.other)
        renamed = self.other.patch('/api/family/members/' + member,
                                   json={'display_name': 'Shared family'}, headers=other_headers)
        self.assertEqual(renamed.status_code, 200, renamed.text)
        response = self.client.post('/api/family/members/' + member + '/enrollments',
                                    json={'device_id': 'shared-camera', 'request_id': 'shared-enroll'}, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        command = response.json()['command']
        commands = self.device.get('/api/device/commands?device_id=shared-camera', headers=self.device_headers)
        self.assertEqual(commands.status_code, 200, commands.text)
        self.assertIn(command['id'], [item['id'] for item in commands.json()['commands']])
        ack_body = {'device_id': 'shared-camera', 'member_version': command['member_version'],
                    'result': 'committed', 'database_version': 'shared-db-v1', 'recognizer_version': 'shared-model-v1'}
        ack_path = '/api/device/commands/' + command['id'] + '/ack'
        self.assertEqual(self.device.post(ack_path, json=ack_body,
                                         headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        ack = self.device.post(ack_path, json=ack_body, headers=self.device_headers)
        self.assertEqual(ack.status_code, 200, ack.text)
        self.assertEqual(ack.json()['registration']['state'], 'active')
        removed = self.other.delete('/api/family/members/' + member, headers=other_headers)
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(self.client.get('/api/family/members').json()['members'], [])

    def test_family_history_and_media_are_shared_with_existing_deletion_behavior(self):
        event, frame = '1' * 64, '2' * 64
        report = self.seed_job(frame, 'family-history', state='exempted')
        url = '/api/family/events/' + event + '/photo?frame_index=1'
        report.update(id=event, report_id=event, photo_url=url,
                      frames=[{'photo_index': 1, 'photo_url': url}])
        with db() as c:
            c.execute('''INSERT INTO events
                (id,device,event,owner_id,expected_frames,received,deadline,state,report)
                VALUES(?,?,?,?,1,?,?,?,?)''',
                      (event, 'shared-camera', 'family-history', self.owner, now(),
                       time.time(), 'exempted', json.dumps(report)))
            c.execute('UPDATE jobs SET event_key=? WHERE id=?', (event, frame))
        for client in (self.client, self.other):
            self.assertEqual(client.get('/api/family/events').json()['items'][0]['id'], event)
            self.assertEqual(client.get(url).content, self.jpeg)
            self.assertEqual(client.get('/api/analysis/history').json()['items'], [])
        deleted = self.other.delete('/api/family/events/' + event, headers=self.browser_headers(self.other))
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertTrue(self.client.get('/api/family/events').json()['items'][0]['media_deleted'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
