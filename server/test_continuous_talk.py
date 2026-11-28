"""Long-call and presence regressions. Uses test_shared_dashboard's isolated DB."""
import time
import unittest
from test_shared_dashboard import SharedDashboardTests
from audio_api import audio_db


class ContinuousTalkTests(SharedDashboardTests):
    def poll_audio(self, **params):
        return self.device.get('/api/device/talk',
            params={'device_id':'shared-camera', **params}, headers=self.device_headers)

    def start_audio(self):
        self.assertEqual(self.poll_audio().status_code,204)
        self.headers=self.browser_headers()
        response=self.client.post('/api/audio/talk/start',json={'device_id':'shared-camera'},headers=self.headers)
        self.assertEqual(response.status_code,200,response.text)
        self.assertIsNone(response.json()['max_seconds'])
        return response.json()['session_id']

    def send_audio(self, sid, sequence=0):
        return self.client.post('/api/audio/talk/'+sid,content=b'\0\0'*16000,
            headers={**self.headers,'Content-Type':'application/octet-stream','X-Audio-Sequence':str(sequence)})

    def availability(self):
        return self.client.get('/api/audio/devices').json()['devices'][0]

    def test_active_call_survives_old_time_limit_and_long_sequence(self):
        sid=self.start_audio()
        with audio_db() as c:
            c.execute('UPDATE talk_sessions SET created=? WHERE id=?',(time.time()-4*3600,sid))
        self.assertEqual(self.send_audio(sid,10000).status_code,200)
        response=self.poll_audio()
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['X-Talk-Active'],'1')
        self.assertEqual(response.headers['X-Talk-Session'],sid)
        self.assertEqual(len(response.content),32000)
        # A live call with a temporarily empty queue must still keep the board awake.
        response=self.poll_audio()
        self.assertEqual(response.status_code,204)
        self.assertEqual(response.headers['X-Talk-Active'],'1')

    def test_stop_revokes_keepawake_and_discards_queued_speech(self):
        sid=self.start_audio();self.send_audio(sid)
        response=self.client.post('/api/audio/talk/'+sid+'/stop',headers=self.headers)
        self.assertEqual(response.status_code,200)
        response=self.poll_audio()
        self.assertEqual(response.status_code,204)
        self.assertEqual(response.headers['X-Talk-Active'],'0')
        self.assertNotIn('X-Talk-Session',response.headers)
        self.assertFalse(self.client.get('/api/audio/talk/'+sid+'/status').json()['active'])
        self.assertEqual(self.send_audio(sid,1).status_code,409)

    def test_lost_browser_does_not_keep_camera_awake(self):
        sid=self.start_audio();self.send_audio(sid)
        with audio_db() as c:
            c.execute('UPDATE talk_sessions SET updated=? WHERE id=?',(time.time()-31,sid))
        response=self.poll_audio()
        self.assertEqual(response.status_code,204)
        self.assertEqual(response.headers['X-Talk-Active'],'0')
        self.assertFalse(self.client.get('/api/audio/talk/'+sid+'/status').json()['active'])
        self.assertEqual(self.send_audio(sid,1).status_code,409)

    def test_explicit_presence_states_and_stale_ready(self):
        self.assertEqual(self.availability()['state'],'offline')
        self.assertIsNone(self.availability()['last_seen'])
        for state in ('uploading','error','sleeping'):
            self.assertEqual(self.poll_audio(ready='false',state=state).status_code,204)
            result=self.availability()
            self.assertEqual(result['state'],state)
            self.assertFalse(result['available'])
            self.assertIsNotNone(result['last_seen'])
        self.poll_audio()
        self.assertEqual(self.availability()['state'],'ready')
        self.assertTrue(self.availability()['available'])
        with audio_db() as c:c.execute('UPDATE audio_presence SET seen=?',(time.time()-16,))
        result=self.availability()
        self.assertEqual(result['state'],'offline')
        self.assertFalse(result['available'])

    def test_sleep_report_cancels_call_without_inventing_sleep_from_timeout(self):
        sid=self.start_audio();self.send_audio(sid)
        self.poll_audio(ready='false',state='sleeping')
        self.assertEqual(self.availability()['state'],'sleeping')
        self.assertFalse(self.client.get('/api/audio/talk/'+sid+'/status').json()['active'])
        self.assertEqual(self.poll_audio().headers['X-Talk-Active'],'0')
        self.poll_audio(ready='false')  # Legacy firmware only says "not ready".
        self.assertEqual(self.availability()['state'],'offline')

    def test_unauthenticated_presence_cannot_change_camera_state(self):
        self.poll_audio()
        response=self.device.get('/api/device/talk?device_id=shared-camera&state=sleeping&ready=false',
            headers={'Authorization':'Bearer invalid'})
        self.assertEqual(response.status_code,401)
        self.assertEqual(self.availability()['state'],'ready')
        self.assertEqual(self.poll_audio(state='invented').status_code,422)

    def test_other_browser_cannot_end_existing_call(self):
        sid=self.start_audio()
        response=self.other.post('/api/audio/talk/'+sid+'/stop',headers=self.browser_headers(self.other))
        self.assertEqual(response.status_code,403)
        self.assertEqual(self.poll_audio().headers['X-Talk-Active'],'1')


if __name__=='__main__':
    # Inherited tests also verify photos, audio, family, CSRF and camera credentials.
    unittest.main(defaultTest='ContinuousTalkTests')
