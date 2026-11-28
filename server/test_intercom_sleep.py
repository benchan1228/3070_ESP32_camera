"""Real API and simulated WebSocket camera. Each test runs against temporary storage."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import unittest

from test_shared_dashboard import SharedDashboardTests, main
from audio_api import audio_db
from event_queue import ensure_event
import demo_alarm


class SleepTests(unittest.TestCase):
    browser_headers=SharedDashboardTests.browser_headers

    def setUp(self):
        SharedDashboardTests.setUp(self)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.pool=ThreadPoolExecutor(2)
        self.addCleanup(self.pool.shutdown)
        self.headers=self.browser_headers()
        self.event='intercom-burst'
        with audio_db() as c:
            self.event_key=ensure_event(c,'shared-camera',self.event,self.owner)['id']
            c.execute("UPDATE events SET state='review' WHERE id=?",(self.event_key,))

    def camera(self, event=None, *, legacy=False):
        headers=dict(self.device_headers)
        if not legacy:headers['X-Event-ID']=event or self.event
        return self.client.websocket_connect('/api/device/intercom',headers=headers)

    def start(self):
        return self.client.post('/api/intercom/start',json={'device_id':'shared-camera'},headers=self.headers)

    def state(self):
        return self.client.get('/api/intercom/devices').json()['devices'][0]

    def ready(self,device,capable=True):
        device.send_json({'type':'ready','supports_sleep':capable})
        self.assertEqual(device.receive_json()['type'],'pong')
        return self.state()['wake_id']

    def sleep(self,wake,client=None,headers=None):
        return (client or self.client).post('/api/intercom/sleep',headers=self.headers if headers is None else headers,
            json={'device_id':'shared-camera','wake_id':wake})

    def test_idle_sleep_ack_then_disconnect_is_distinct_from_confirmed_sleeping(self):
        with self.camera() as device:
            wake=self.ready(device)
            pending=self.pool.submit(self.sleep,wake)
            command=device.receive_json()
            self.assertEqual(command['type'],'sleep')
            self.assertEqual(self.state()['state'],'sleep_requested')
            device.send_json({'type':'sleep_ack','id':command['id'],'state':'closing'})
            self.assertEqual(pending.result(3).json(),{'status':'accepted','state':'closing'})
            self.assertEqual(self.state()['state'],'closing')
        self.assertEqual(self.state()['state'],'offline')
        with self.camera() as device:
            new=self.ready(device)
            self.assertNotEqual(new,wake)
            self.assertEqual(self.sleep(wake).status_code,409)
            device.send_json({'type':'ping'})
            self.assertEqual(device.receive_json()['type'],'pong')
            self.assertEqual(self.state()['state'],'ready')

    def test_active_call_ends_and_sleep_waits_for_alarm(self):
        with self.camera() as device:
            wake=self.ready(device)
            call=self.client.post('/api/intercom/start',headers=self.headers,json={'device_id':'shared-camera'}).json()
            with self.client.websocket_connect('wss://testserver/api/intercom/browser/'+call['session_id'],headers={'Origin':'https://testserver'}) as browser:
                browser.send_json({'csrf':self.headers['X-CSRF-Token']})
                self.assertEqual(browser.receive_json()['type'],'connected')
                self.assertEqual(device.receive_json()['type'],'start')
                other_headers=self.browser_headers(self.other)
                self.assertEqual(self.sleep(wake,self.other,other_headers).status_code,409)
                pending=self.pool.submit(self.sleep,wake)
                command=device.receive_json()
                device.send_json({'type':'sleep_ack','id':command['id'],'state':'waiting_for_alarm'})
                self.assertEqual(browser.receive_json()['type'],'ended')
                self.assertEqual(pending.result(3).json()['state'],'waiting_for_alarm')
                self.assertEqual(device.receive_json()['type'],'pong')
                device.send_json({'type':'ping'})
                self.assertEqual(device.receive_json()['type'],'pong')
                self.assertEqual(self.state()['state'],'waiting_for_alarm')
                self.assertFalse(self.state()['available'])
                self.assertEqual(self.client.post('/api/intercom/start',headers=self.headers,json={'device_id':'shared-camera'}).status_code,409)
                device.send_json({'type':'sleeping'})
                self.assertEqual(device.receive_json()['type'],'pong')
        self.assertEqual(self.state()['state'],'sleeping')

    def test_timeout_retry_and_wrong_ack_never_confirm_another_request(self):
        with self.camera() as device:
            wake=self.ready(device)
            with patch('intercom_api.SLEEP_ACK_SECONDS',.1):
                pending=self.pool.submit(self.sleep,wake)
                command=device.receive_json()
                device.send_json({'type':'sleep_ack','id':'wrong','state':'closing'})
                self.assertEqual(pending.result(3).status_code,504)
            self.assertEqual(self.state()['state'],'sleep_unconfirmed')
            retry=self.pool.submit(self.sleep,wake)
            self.assertEqual(device.receive_json(),command)
            device.send_json({'type':'sleep_ack','id':command['id'],'state':'closing'})
            self.assertEqual(retry.result(3).json()['state'],'closing')

    def test_no_offline_queue_older_firmware_csrf_and_rotated_camera(self):
        self.assertEqual(self.sleep('a'*24).status_code,409)
        with self.camera() as device:
            wake=self.ready(device,False)
            self.assertFalse(self.state()['supports_sleep'])
            self.assertEqual(self.sleep(wake).status_code,409)
            wake=self.ready(device)
            self.assertEqual(self.sleep(wake,headers={}).status_code,403)
            self.assertEqual(self.sleep(wake,headers={**self.headers,'Origin':'https://other.example'}).status_code,403)
            with audio_db() as c:
                c.execute("UPDATE devices SET token_digest='rotated' WHERE device='shared-camera'")
            self.assertEqual(self.sleep(wake).status_code,409)
            self.assertFalse(self.state()['supports_sleep'])

    def test_disconnect_before_ack_fails_the_request(self):
        with self.camera() as device:
            wake=self.ready(device)
            pending=self.pool.submit(self.sleep,wake)
            self.assertEqual(device.receive_json()['type'],'sleep')
        self.assertEqual(pending.result(3).status_code,409)

    def test_browser_ping_cannot_keep_a_missing_camera_reserved(self):
        with self.camera() as first:
            self.ready(first)
            sid=self.client.post('/api/intercom/start',headers=self.headers,json={'device_id':'shared-camera'}).json()['session_id']
        with self.client.websocket_connect('wss://testserver/api/intercom/browser/'+sid,headers={'Origin':'https://testserver'}) as browser:
            browser.send_json({'csrf':self.headers['X-CSRF-Token']})
            self.assertFalse(browser.receive_json()['camera_ready'])
            browser.send_json({'type':'ping'})
            self.assertFalse(browser.receive_json()['camera_ready'])
            self.assertTrue(self.state()['busy'])
            def elapse_camera_grace():
                main.app.state.intercom.calls[sid].camera_lost_at-=31
            self.client.portal.call(elapse_camera_grace)
            self.assertFalse(self.state()['busy'])
            self.assertEqual(browser.receive_json()['type'],'ended')
        with self.camera() as next_wake:
            wake=self.ready(next_wake)
            other_headers=self.browser_headers(self.other)
            # Both browser sessions connect to the same running ASGI event loop.
            self.client.cookies.clear()
            self.client.cookies.update(self.other.cookies)
            request=self.pool.submit(self.sleep,wake,self.client,other_headers)
            command=next_wake.receive_json()
            self.assertEqual(command['type'],'sleep')
            next_wake.send_json({'type':'sleep_ack','id':command['id'],'state':'closing'})
            self.assertEqual(request.result(3).status_code,200)

    def test_camera_that_reconnects_promptly_keeps_its_call(self):
        with self.camera() as first:
            self.ready(first)
            sid=self.client.post('/api/intercom/start',headers=self.headers,json={'device_id':'shared-camera'}).json()['session_id']
        with self.client.websocket_connect('wss://testserver/api/intercom/browser/'+sid,headers={'Origin':'https://testserver'}) as browser:
            browser.send_json({'csrf':self.headers['X-CSRF-Token']})
            self.assertFalse(browser.receive_json()['camera_ready'])
            with self.camera() as recovered:
                self.ready(recovered)
                self.assertEqual(recovered.receive_json()['type'],'start')
                self.assertTrue(browser.receive_json()['ready'])
                self.assertTrue(self.state()['busy'])
                self.assertIsNone(self.client.portal.call(lambda:main.app.state.intercom.calls[sid].camera_lost_at))

    def test_only_current_scoped_review_and_suspicious_events_can_open_calls(self):
        with self.camera() as device:
            self.ready(device)
            for decision in ('collecting','queued','processing','discarded','exempted','review','suspicious'):
                with self.subTest(decision=decision):
                    with audio_db() as c:c.execute('UPDATE events SET state=? WHERE id=?',(decision,self.event_key))
                    eligible=decision in ('suspicious','review')
                    self.assertEqual(self.state()['available'],eligible)
                    self.assertEqual(self.state()['sleep_available'],True)
                    response=self.start()
                    self.assertEqual(response.status_code,200 if eligible else 409)
                    if eligible:
                        self.client.post('/api/intercom/'+response.json()['session_id']+'/stop',headers=self.headers)
                        self.assertEqual(device.receive_json()['type'],'stop')
            # Real-world race: dismissal after the browser showed ready.
            self.assertTrue(self.state()['available'])
            with audio_db() as c:c.execute("UPDATE events SET state='discarded' WHERE id=?",(self.event_key,))
            self.assertEqual(self.start().status_code,409)

    def test_old_and_wrong_event_cannot_borrow_an_alert_or_use_legacy_http(self):
        with audio_db() as c:
            for name,device,owner in [('another-owner','shared-camera',self.owner+1),('other-camera','second-camera',self.owner)]:
                key=ensure_event(c,device,name,owner)['id']
                c.execute("UPDATE events SET state='suspicious' WHERE id=?",(key,))
        for legacy,event in [(True,None),(False,'not-found'),(False,'another-owner'),(False,'other-camera')]:
            with self.subTest(legacy=legacy,event=event),self.camera(event,legacy=legacy) as device:
                self.ready(device)
                self.assertEqual(self.state()['state'],'event_update_required' if legacy else 'event_closed')
                self.assertFalse(self.state()['available'])
                self.assertTrue(self.state()['sleep_available'])
                self.assertEqual(self.start().status_code,409)
                self.assertEqual(self.client.post('/api/audio/talk/start',headers=self.headers,json={'device_id':'shared-camera'}).status_code,409)

    def test_delivered_demo_opens_two_way_audio_for_its_normal_burst(self):
        name='hardware-demo-wake'
        with audio_db() as c:
            demo_alarm.arm(c,'shared-camera',demo_alarm.time.time())
            key=ensure_event(c,'shared-camera',name,self.owner)['id']
        with self.camera(name) as device:
            self.ready(device)
            self.assertFalse(self.state()['available'])
            self.assertEqual(self.start().status_code,409)
            response=self.client.get('/api/device/event-status',
                params={'device_id':'shared-camera','event_id':name},
                headers={**self.device_headers,'X-Demo-Alarm':'1'})
            self.assertEqual((response.text,response.headers['X-Event-Status']),('demo_alarm','pending'))
            self.assertTrue(self.state()['available'])
            with audio_db() as c:
                c.execute("UPDATE events SET state='discarded' WHERE id=?",(key,))
            self.assertEqual(self.state()['state'],'ready')
            call=self.start()
            self.assertEqual(call.status_code,200)
            sid=call.json()['session_id']
            with self.client.websocket_connect('wss://testserver/api/intercom/browser/'+sid,
                                               headers={'Origin':'https://testserver'}) as browser:
                browser.send_json({'csrf':self.headers['X-CSRF-Token']})
                self.assertTrue(browser.receive_json()['camera_ready'])
                self.assertEqual(device.receive_json()['type'],'start')
                device.send_bytes(b'\x01\x02')
                self.assertEqual(browser.receive_bytes(),b'\x01\x02')
                browser.send_bytes(b'\x03\x04')
                self.assertEqual(device.receive_bytes(),b'\x03\x04')
                browser.send_json({'type':'stop'})
                self.assertEqual(device.receive_json()['type'],'stop')
                self.assertEqual(browser.receive_json()['type'],'ended')
        self.assertEqual(self.start().status_code,409)
        with audio_db() as c:
            self.assertEqual(c.execute('SELECT state FROM events WHERE id=?',(key,)).fetchone()[0],'discarded')
            next_key=ensure_event(c,'shared-camera','next-normal-wake',self.owner)['id']
            c.execute("UPDATE events SET state='discarded' WHERE id=?",(next_key,))
        with self.camera('next-normal-wake') as next_wake:
            self.ready(next_wake)
            self.assertFalse(self.state()['available'])
            self.assertEqual(self.start().status_code,409)

    def test_demo_delivery_is_scoped_to_registered_device_and_owner(self):
        name='demo-owner-check'
        with audio_db() as c:
            demo_alarm.arm(c,'shared-camera',demo_alarm.time.time())
            event=ensure_event(c,'shared-camera',name,self.owner)
            self.assertTrue(demo_alarm.send_on_poll(c,'shared-camera',self.owner,event,demo_alarm.time.time()))
        for camera,owner in [('different-camera',self.owner),('shared-camera',self.owner+1)]:
            with audio_db() as c:
                c.execute('UPDATE classroom_alarm_runs SET device=?,owner_id=? WHERE event_key=?',
                          (camera,owner,event['id']))
            with self.camera(name) as device:
                self.ready(device)
                self.assertFalse(self.state()['available'])
                self.assertEqual(self.start().status_code,409)

    def test_old_demo_cannot_open_a_fresh_wake_but_long_call_can_end_and_reconnect(self):
        name='demo-connection-grace'
        with audio_db() as c:
            demo_alarm.arm(c,'shared-camera',demo_alarm.time.time())
            event=ensure_event(c,'shared-camera',name,self.owner)
            self.assertTrue(demo_alarm.send_on_poll(c,'shared-camera',self.owner,event,demo_alarm.time.time()))
        with self.camera(name) as device:
            self.ready(device)
            sid=self.start().json()['session_id']
            with audio_db() as c:
                c.execute('UPDATE classroom_alarm_runs SET delivered=delivered-86400 WHERE event_key=?',(event['id'],))
            self.assertTrue(self.state()['busy'])
            ended=self.client.post('/api/intercom/'+sid+'/stop',headers=self.headers)
            self.assertEqual(ended.status_code,200)
            self.assertEqual(device.receive_json()['type'],'stop')
            self.assertTrue(self.state()['available'])
        with self.camera(name) as recovered:
            self.ready(recovered)
            self.assertTrue(self.state()['available'])
        def expire_grace_period():
            hub=main.app.state.intercom
            identity,_=hub.demo_reconnects['shared-camera']
            hub.demo_reconnects['shared-camera']=(identity,0)
            hub.expire()
        self.client.portal.call(expire_grace_period)
        with self.camera(name) as stale:
            self.ready(stale)
            self.assertFalse(self.state()['available'])
            self.assertEqual(self.start().status_code,409)

    def test_new_burst_does_not_resume_an_old_call_or_endcall_on_manual_dismiss(self):
        with self.camera() as device:
            self.ready(device)
            session=self.start().json()['session_id']
            with audio_db() as c:c.execute("UPDATE events SET state='discarded' WHERE id=?",(self.event_key,))
            self.assertTrue(self.state()['busy'])
        with self.camera('different-burst') as device:
            self.ready(device)
            self.assertNotIn(session,main.app.state.intercom.calls)
            self.assertFalse(self.state()['available'])


if __name__=='__main__':
    unittest.main()
