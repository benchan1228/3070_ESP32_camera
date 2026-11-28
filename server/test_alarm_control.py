"""Real HTTP/WebSocket protocol tests with a simulated alarm and a temporary dashboard."""
from concurrent.futures import ThreadPoolExecutor
import secrets
import time
import unittest
from unittest.mock import patch
from starlette.websockets import WebSocketDisconnect

from test_shared_dashboard import SharedDashboardTests, main
from store import db


class AlarmControlTests(unittest.TestCase):
    browser_headers = SharedDashboardTests.browser_headers
    event = 'burst-one'
    def setUp(self):
        SharedDashboardTests.setUp(self)
        self.identifier = secrets.token_hex(16)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.pool = ThreadPoolExecutor(2)
        self.addCleanup(self.pool.shutdown)
        self.headers = self.browser_headers()

    def socket(self, identifier=None, kind='suspicious', **overrides):
        headers = {**self.device_headers,'X-Alarm-ID':identifier or self.identifier,
                   'X-Event-ID':self.event,'X-Alarm-Kind':kind,**overrides}
        return self.client.websocket_connect('/api/device/alarm-control',headers=headers)

    def active(self):
        response = self.client.get('/api/alarms/active')
        self.assertEqual(response.headers['cache-control'],'no-store')
        return response.json()['alarms']

    def sounding(self,socket,identifier=None,remaining=29000):
        socket.send_json({'type':'sounding','remaining_ms':remaining})
        for _ in range(100):
            rows=self.active()
            if rows and rows[0]['alarm_id']==(identifier or self.identifier):
                return rows[0]
            time.sleep(.005)
        self.fail('The simulated alarm was never listed')

    def stop(self,identifier=None,headers=None,event=None):
        return self.client.post('/api/alarms/stop',headers=self.headers if headers is None else headers,
                                json={'device_id':'shared-camera','event_id':event or self.event,
                                      'alarm_id':identifier or self.identifier})

    def test_physical_ack_confirms_two_presses_and_lost_response_retry(self):
        self.assertFalse(self.active())
        with self.socket() as sock:
            row=self.sounding(sock)
            self.assertEqual(row['kind'],'suspicious')
            self.assertEqual(row['device_id'],'shared-camera')
            self.assertGreater(row['remaining_ms'],0)
            first=self.pool.submit(self.stop)
            self.assertEqual(sock.receive_json(),{'type':'stop_alarm','alarm_id':self.identifier})
            second=self.pool.submit(self.stop)
            sock.send_json({'type':'alarm_stopped','alarm_id':'2'*32})
            self.assertFalse(first.done())
            sock.send_json({'type':'alarm_stopped','alarm_id':self.identifier})
            self.assertEqual(first.result(3).json(),{'status':'stopped'})
            self.assertEqual(second.result(3).json(),{'status':'stopped'})
        self.assertFalse(self.active())
        self.assertEqual(self.stop().json(),{'status':'stopped'})

    def test_demo_runs_without_intercom_and_auto_finish_cannot_confirm_stop(self):
        with self.socket(kind='demo') as sock:
            self.assertEqual(self.sounding(sock)['kind'],'demo')
            self.assertFalse(self.client.get('/api/intercom/devices').json()['devices'][0]['available'])
            request=self.pool.submit(self.stop)
            self.assertEqual(sock.receive_json()['type'],'stop_alarm')
            sock.send_json({'type':'alarm_finished','alarm_id':self.identifier})
            self.assertEqual(request.result(3).status_code,409)
        self.assertFalse(self.active())
        self.assertEqual(self.stop().status_code,409)

    def test_replacement_and_late_ack_are_scoped_to_one_activation(self):
        new='2'*32
        with self.socket() as first:
            self.sounding(first)
            request=self.pool.submit(self.stop)
            self.assertEqual(first.receive_json()['alarm_id'],self.identifier)
            with self.socket(new) as second:
                self.sounding(second,new)
                self.assertEqual(request.result(3).status_code,409)
                first.send_json({'type':'alarm_stopped','alarm_id':self.identifier})
                self.assertEqual(self.stop().status_code,409)
                self.assertEqual(self.stop(new,event='other-burst').status_code,409)
                second.send_json({'type':'alarm_stopped','alarm_id':new})
                self.assertEqual(self.active()[0]['alarm_id'],new)
                pending=self.pool.submit(self.stop,new)
                self.assertEqual(second.receive_json()['alarm_id'],new)
                second.send_json({'type':'alarm_stopped','alarm_id':new})
                self.assertEqual(pending.result(3).status_code,200)

    def test_disconnect_then_reconnect_and_timeout_with_explicit_retry(self):
        with self.socket() as first:
            self.sounding(first)
            request=self.pool.submit(self.stop)
            self.assertEqual(first.receive_json()['type'],'stop_alarm')
        self.assertEqual(request.result(3).status_code,409)
        self.assertFalse(self.active())
        with self.socket() as reconnect:
            self.sounding(reconnect)
            with patch('alarm_control.ACK_SECONDS',.15):
                request=self.pool.submit(self.stop)
                self.assertEqual(reconnect.receive_json()['alarm_id'],self.identifier)
                self.assertEqual(request.result(3).status_code,504)
            retry=self.pool.submit(self.stop)
            self.assertEqual(reconnect.receive_json()['alarm_id'],self.identifier)
            reconnect.send_json({'type':'alarm_stopped','alarm_id':self.identifier})
            self.assertEqual(retry.result(3).status_code,200)

    def test_elapsed_alarm_is_not_offered_and_registering_alone_does_not_enable_it(self):
        with self.socket() as sock:
            self.assertFalse(self.active())
            self.sounding(sock,remaining=150)
            time.sleep(.18)
            self.assertFalse(self.active())
            self.assertEqual(self.stop().status_code,409)
        with self.socket() as sock:
            sock.send_json({'type':'sounding','remaining_ms':30001})
            self.assertEqual(sock.receive()['type'],'websocket.close')
            self.assertFalse(self.active())

    def test_auth_csrf_ownership_and_rotated_credentials(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.socket(Authorization='Bearer invalid'): pass
        with self.assertRaises(WebSocketDisconnect):
            with self.socket(kind='other'): pass
        with self.socket() as sock:
            self.sounding(sock)
            self.assertEqual(self.stop(headers={}).status_code,403)
            with db() as c: c.execute('UPDATE devices SET owner_id=? WHERE device=?',(self.owner+100,'shared-camera'))
            self.assertFalse(self.active())
            self.assertEqual(self.stop().status_code,404)
            with db() as c: c.execute('UPDATE devices SET owner_id=? WHERE device=?',(self.owner,'shared-camera'))
            request=self.pool.submit(self.stop)
            self.assertEqual(sock.receive_json()['type'],'stop_alarm')
            with db() as c:c.execute("UPDATE devices SET token_digest='rotated' WHERE device='shared-camera'")
            sock.send_json({'type':'alarm_stopped','alarm_id':self.identifier})
            self.assertEqual(request.result(3).status_code,409)
            self.assertFalse(self.active())
            self.assertEqual(self.stop().status_code,409)
