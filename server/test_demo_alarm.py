import hashlib
import os
import tempfile
import unittest
from pathlib import Path

temp_data = tempfile.TemporaryDirectory()
os.environ['CAMERA_DATA_DIR'] = temp_data.name
os.environ['SHARED_DASHBOARD'] = '1'
os.environ.pop('GOOGLE_APPLICATION_CREDENTIALS', None)
from fastapi.testclient import TestClient
import demo_alarm
import main
from event_queue import ensure_event
from store import DATA, db


class ClassroomDemoTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(temp_data.name), DATA)
        self.client = TestClient(main.app, base_url='https://testserver')
        self.addCleanup(self.client.close)
        self.device = 'test-camera'
        self.owner = main.app.state.shared_owner_id
        self.headers = {'Authorization': 'Bearer device-test-only', 'X-Demo-Alarm': '1'}
        with db() as c:
            for table in ('classroom_alarm_runs', 'events', 'devices'):
                c.execute('DELETE FROM ' + table)
            c.execute('INSERT INTO devices VALUES(?,?,?)',
                      (self.device, self.owner, hashlib.sha256(b'device-test-only').hexdigest()))

    def event(self, name):
        with db() as c:
            return ensure_event(c, self.device, name, self.owner, 5)

    def arm(self):
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            demo_alarm.arm(c, self.device, demo_alarm.time.time())

    def poll(self, name, headers=None):
        return self.client.get('/api/device/event-status', params={'device_id':self.device, 'event_id':name},
                               headers=self.headers if headers is None else headers)

    def latest(self):
        response = self.client.get('/api/demo/latest')
        self.assertEqual(200, response.status_code)
        return response.json()

    def test_armed_only_new_burst_and_delivery_retry(self):
        self.event('older')
        self.arm()
        self.assertEqual(self.poll('older').text, 'pending')
        self.assertEqual(self.poll('invented').text, 'not_found')
        self.event('new')
        self.assertEqual(self.poll('new', {'X-Demo-Alarm':'1'}).status_code, 401)
        self.assertEqual(self.poll('new', {'Authorization':self.headers['Authorization']}).text, 'pending')
        self.assertEqual(self.latest()['phase'], 'idle')
        demo=self.poll('new')
        self.assertEqual(demo.text, 'demo_alarm')
        self.assertEqual(demo.headers['X-Event-Status'],'pending')
        alert = self.latest()
        self.assertEqual(alert['phase'], 'delivered')
        self.assertEqual(alert['device_id'], self.device)
        self.assertEqual(len(alert['id']), 32)
        self.assertEqual(self.client.get('/api/device/status').json()['classroom_demo'],alert)
        self.assertEqual(self.poll('new').text, 'demo_alarm')
        self.event('another')
        self.assertEqual(self.poll('another').text, 'pending')
        self.assertEqual(self.latest(), alert)
        with db() as c:
            self.assertEqual(demo_alarm.latest(c, self.owner + 1, alert['created_at'])['phase'],'idle')
            self.assertEqual(c.execute("SELECT state FROM events WHERE event='new'").fetchone()[0],'collecting')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM push_events').fetchone()[0],0)
            self.assertEqual(demo_alarm.latest(c,self.owner,alert['created_at']+301)['phase'],'idle')
        for state,verdict in [('discarded','normal'),('review','review'),('suspicious','suspicious')]:
            with db() as c:c.execute('UPDATE events SET state=? WHERE event=? AND device=?',(state,'new',self.device))
            response=self.poll('new')
            self.assertEqual(response.headers['X-Event-Status'],verdict)
            self.assertEqual(response.text,verdict if verdict=='suspicious' else 'demo_alarm')

    def test_real_suspicious_result_takes_precedence(self):
        self.arm()
        row = self.event('genuine')
        with db() as c:
            c.execute("UPDATE events SET state='suspicious' WHERE id=?",(row['id'],))
        self.assertEqual(self.poll('genuine').text, 'suspicious')
        self.assertEqual(self.latest()['phase'],'delivered')

    def test_cancel_expire_and_rearm(self):
        self.arm()
        with db() as c:
            self.assertEqual(demo_alarm.cancel(c,self.device),1)
        self.event('cancelled')
        self.assertEqual(self.poll('cancelled').text,'pending')
        with db() as c:
            demo_alarm.arm(c,self.device,demo_alarm.time.time()-181)
        self.event('expired')
        self.assertEqual(self.poll('expired').text,'pending')
        self.arm()
        self.arm()
        self.event('rearmed')
        self.assertEqual(self.poll('rearmed').text,'demo_alarm')


if __name__ == '__main__':
    unittest.main()
