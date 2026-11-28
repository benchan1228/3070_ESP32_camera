import os
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

_data=tempfile.TemporaryDirectory()
os.environ.update(CAMERA_DATA_DIR=_data.name,SHARED_DASHBOARD='1',GOOGLE_APPLICATION_CREDENTIALS='')
from fastapi.testclient import TestClient
import main
import monitor_push as push
from event_queue import ensure_event
from push_events import enqueue_event
from store import db

class MonitorDelivery(unittest.TestCase):
    def setUp(self):
        self.owner=main.app.state.shared_owner_id
        self.client=TestClient(main.app,base_url='https://testserver')
        self.addCleanup(self.client.close)
        with db() as c:
            for table in ('monitor_start','monitor_deliveries','push_events','events'):c.execute('DELETE FROM '+table)
        push.install(self.owner)
        self.sender=Mock()
    def seed(self,name,device=push.DEVICE,owner=None):
        with db() as c:
            row=ensure_event(c,device,name,self.owner if owner is None else owner,1)
            event=row['id']
            c.execute("UPDATE events SET state='suspicious' WHERE id=?",(event,))
            enqueue_event(c,event)
        return event
    def test_shared_delivery_once_and_feed_cursor(self):
        old=self.seed('old')
        with db() as c:c.execute('UPDATE push_events SET created=created-10000 WHERE id=?',(old,))
        self.seed('test',device='manual-test');self.seed('replay',device='demo-replay-abcd')
        self.seed('private',owner=self.owner+100)
        self.assertFalse(push.process(self.owner,self.sender))
        feed='/api/push/monitor-feed'
        baseline=self.client.get(feed).json()
        self.assertEqual(baseline['reports'],[])
        event=self.seed('new')
        self.assertTrue(push.process(self.owner,self.sender))
        self.assertFalse(push.process(self.owner,self.sender))
        push.install(self.owner)
        self.assertFalse(push.process(self.owner,self.sender))
        self.sender.send_monitor.assert_called_once_with(event)
        reply=self.client.get(feed,params={'after':baseline['cursor']}).json()
        self.assertEqual([x['id'] for x in reply['reports']],[event])
        self.assertEqual(reply['demo']['phase'],'idle')
        self.assertEqual(self.client.get(feed,params={'after':reply['cursor']}).json()['reports'],[])
        self.assertEqual(self.client.get('/api/push/status').json()['monitor_push_ready'],False)
    def test_retries_and_ignores_dismissal(self):
        event=self.seed('retry')
        self.sender.send_monitor.side_effect=OSError('isolated test failure')
        self.assertFalse(push.process(self.owner,self.sender))
        self.assertFalse(push.process(self.owner,self.sender))
        self.assertEqual(self.sender.send_monitor.call_count,1)
        with db() as c:
            c.execute('UPDATE monitor_deliveries SET next_try=0')
            c.execute("UPDATE events SET state='discarded' WHERE id=?",(event,))
        self.assertFalse(push.process(self.owner,self.sender))
        self.assertFalse(push.feed(self.owner,0,0)['reports'])

    def test_latest_delivery_distinguishes_configuration_retry_expiry_and_acceptance(self):
        def status():
            return self.client.get('/api/push/status').json()['monitor_last_delivery']
        self.seed('unrelated',device='manual-test')
        self.assertEqual(status(),'none')
        event=self.seed('camera-alert')
        self.assertEqual(status(),'pending')
        with db() as c:
            c.execute("INSERT INTO monitor_deliveries(id,attempts) VALUES(?,2)",(event,))
        self.assertEqual(status(),'retrying')
        with patch.object(push.time,'time',return_value=time.time()+push.TTL+2):
            self.assertEqual(push.last_delivery(self.owner),'expired')
        with db() as c:c.execute("UPDATE monitor_deliveries SET status='failed' WHERE id=?",(event,))
        self.assertEqual(status(),'failed')
        next_event=self.seed('next-alert')
        with db() as c:c.execute("INSERT INTO monitor_deliveries(id,status) VALUES(?,'sent')",(next_event,))
        self.assertEqual(status(),'sent')
