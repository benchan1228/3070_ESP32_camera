"""Event audio lifecycle integration tests. All data is synthetic and temporary."""
import hashlib
import json
import time
import unittest
from unittest.mock import patch

import test_shared_dashboard as base
from store import db, INCOMING, PHOTOS
from event_queue import claim_event, finish_event, fail_event
from event_audio import reconcile, recording_key, RETENTION
from audio_api import AUDIO


class EventAudioTests(base.SharedDashboardTests):
    def audio(self, event, **headers):
        return self.device.post('/api/device/audio', content=self.wav_bytes(), headers={
            **self.device_headers, 'Content-Type': 'audio/wav', 'X-Event-ID': event, **headers})

    def seed_event(self, name='audio-event'):
        result=self.upload(name)
        self.assertEqual(result.status_code,201,result.text)
        return result.json()['event_key']

    def decide_ai(self, verdict):
        event,frames=claim_event()
        finish_event(event,frames,verdict,'Synthetic event assessment.')

    def path(self,event='audio-event'):
        return AUDIO/(recording_key('shared-camera',event)+'.wav')

    def test_pending_audio_is_private_then_joins_alert_with_event_time(self):
        key=self.seed_event()
        response=self.audio('audio-event');self.assertEqual(response.status_code,201,response.text)
        url='/api/audio/recordings/'+response.json()['id']
        self.assertTrue(self.path().exists())
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.client.get('/api/audio/recordings').json()['items'],[])
        with db() as c:
            c.execute("UPDATE events SET received='2026-11-16T10:40:00+00:00' WHERE id=?",(key,))
        self.decide_ai('suspicious')
        for endpoint in ('/api/analysis/latest','/api/analysis/report/'+key):
            report=self.client.get(endpoint).json()
            self.assertEqual(report['audio']['url'],url)
            self.assertEqual(report['audio']['timestamp'],'2026-11-16T10:40:00+00:00')
        self.assertEqual(self.client.get('/api/analysis/history').json()['items'][0]['audio']['url'],url)
        self.assertEqual(self.client.get('/api/photos').json()[0]['audio']['url'],url)
        self.assertEqual(self.client.get(url).content,self.wav_bytes())

    def test_normal_decision_deletes_audio_without_dashboard_polling(self):
        self.seed_event();self.audio('audio-event');self.decide_ai('normal')
        reconcile()
        self.assertFalse(self.path().exists())
        with db() as c:self.assertEqual(c.execute('SELECT count(*) FROM event_audio').fetchone()[0],0)

    def test_audio_arriving_after_normal_verdict_is_acknowledged_but_not_saved(self):
        self.seed_event();self.decide_ai('normal')
        for _ in range(2):
            response=self.audio('audio-event')
            self.assertEqual(response.status_code,201,response.text)
            self.assertTrue(response.json()['saved'])
            self.assertFalse(response.json()['retained'])
            self.assertFalse(self.path().exists())

    def test_late_audio_after_suspicious_is_attached_once(self):
        self.seed_event();self.decide_ai('suspicious')
        response=self.audio('audio-event');self.assertEqual(response.status_code,201)
        self.assertTrue(self.audio('audio-event').json()['duplicate'])
        report=self.client.get('/api/analysis/latest').json()
        self.assertEqual(report['audio']['id'],response.json()['id'])
        with db() as c:self.assertEqual(c.execute('SELECT count(*) FROM event_audio').fetchone()[0],1)

    def test_review_keep_and_dismiss_share_photos_and_audio_lifecycle(self):
        for action in ('keep','dismiss'):
            with self.subTest(action=action):
                name='review-'+action;key=self.seed_event(name);self.audio(name)
                event,frames=claim_event();fail_event(event['id'],'Uncertain scene')
                items=self.client.get('/api/review').json()['items']
                item=next(i for i in items if i['id']==key)
                self.assertIsNotNone(item['audio'])
                result=self.client.post('/api/review/'+key,json={'action':action,'description':'Reviewed scene'},headers=self.browser_headers())
                self.assertEqual(result.status_code,200,result.text)
                self.assertEqual(self.path(name).exists(),action=='keep')
                self.assertEqual(self.client.get(item['audio']['url']).status_code,200 if action=='keep' else 404)
                if action=='dismiss':self.assertFalse(self.audio(name).json()['retained'])

    def test_review_retry_hides_audio_without_deleting_until_final_decision(self):
        key=self.seed_event();self.audio('audio-event')
        event,frames=claim_event();fail_event(key,'Uncertain')
        result=self.client.post('/api/review/'+key,json={'action':'retry'},headers=self.browser_headers())
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(self.path().exists())
        self.assertEqual(self.client.get('/api/audio/recordings').json()['items'],[])
        self.decide_ai('normal');reconcile();self.assertFalse(self.path().exists())

    def test_partial_burst_waits_and_incomplete_event_review_keeps_recording(self):
        response=self.device.post('/api/device/upload',content=self.jpeg,headers={
            **self.device_headers,'Content-Type':'image/jpeg','X-Event-ID':'partial','X-Photo-Index':'1','X-Expected-Photos':'5'})
        key=response.json()['event_key'];self.audio('partial');reconcile()
        self.assertTrue(self.path('partial').exists())
        self.assertEqual(self.client.get('/api/audio/recordings').json()['items'],[])
        with db() as c:c.execute('UPDATE events SET deadline=? WHERE id=?',(time.time()-1,key))
        self.decide_ai('normal')
        item=self.client.get('/api/review').json()['items'][0]
        self.assertFalse(item['input_complete']);self.assertIsNotNone(item['audio'])

    def test_authorization_and_event_owner_are_enforced(self):
        self.seed_event();self.decide_ai('suspicious');self.audio('audio-event')
        self.assertEqual(self.audio('audio-event',Authorization='Bearer wrong').status_code,401)
        url='/api/audio/recordings/'+recording_key('shared-camera','audio-event')
        with db() as c:
            c.execute('UPDATE event_audio SET owner_id=?',(self.owner+99,))
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertIsNone(self.client.get('/api/analysis/latest').json()['audio'])

    def test_expired_and_exempted_audio_is_removed(self):
        key=self.seed_event();self.audio('audio-event');self.decide_ai('suspicious')
        with db() as c:c.execute('UPDATE event_audio SET created=?',(time.time()-RETENTION-1,))
        reconcile();self.assertFalse(self.path().exists())
        self.audio('audio-event')
        with db() as c:
            c.execute("UPDATE events SET state='exempted' WHERE id=?",(key,))
            c.execute("UPDATE jobs SET state='exempted' WHERE event_key=?",(key,))
        reconcile();self.assertFalse(self.path().exists())

    def test_legacy_mixed_frames_keep_audio_until_last_review_is_dismissed(self):
        self.seed_job('a'*64,'legacy','review')
        self.seed_job('b'*64,'legacy','review')
        self.audio('legacy')
        for i,key in enumerate(('a'*64,'b'*64)):
            result=self.client.post('/api/review/'+key,json={'action':'dismiss'},headers=self.browser_headers())
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.path('legacy').exists(),i==0)

    def test_cleanup_thread_works_when_no_browser_is_open(self):
        self.seed_event();self.audio('audio-event');self.decide_ai('normal')
        with base.TestClient(base.main.app,base_url='https://testserver'):
            until=time.monotonic()+6
            while self.path().exists() and time.monotonic()<until:time.sleep(.05)
            self.assertFalse(self.path().exists())


if __name__=='__main__':unittest.main()
