"""Private photos for confirmed, automatic no-alert visits; synthetic frames only."""
import json
import unittest
from unittest.mock import patch

from test_event_queue import EventQueueTests
import event_audio
import event_queue
import store


class FamilyVisitRetentionTests(unittest.TestCase):
    members = [{'member_id': 'member-1', 'display_name': 'Test', 'frame_indices': [3, 5]}]

    def setUp(self):
        self.queue = EventQueueTests()
        self.queue.setUp()
        self.addCleanup(self.queue.doCleanups)

    def assess(self, verdict='normal', *, matched=True):
        event, frames = event_queue.claim_event()
        with patch('server_faces.verified_sightings', return_value=self.members if matched else []):
            return event_queue.finish_event(event, frames, verdict, 'Synthetic observation.',
                                            sightings={'candidate': True}, face_check={'status': 'confirmed'})

    def paths(self, key, folder):
        _, frames = self.queue.rows(key)
        return [folder / (frame['id'] + '.jpg') for frame in frames]

    def test_two_verified_matches_keep_all_five_photos_without_alert_or_audio(self):
        key = self.queue.seed()
        report = self.assess()
        event, frames = self.queue.rows(key)
        self.assertEqual((report['status'], report['alarm_decision']['decision']), ('normal', 'no_alert'))
        self.assertEqual(event['state'], 'discarded')
        self.assertEqual({frame['state'] for frame in frames}, {'discarded'})
        self.assertEqual(report['family_members'], self.members)
        self.assertEqual([frame['photo_url'] for frame in report['frames']], [
            f'/api/family/events/{key}/photo?frame_index={index}' for index in range(1, 6)])
        self.assertEqual(report['photo_url'], report['frames'][0]['photo_url'])
        store.recover()
        self.assertEqual([p.read_bytes() for p in self.paths(key, store.PHOTOS)],
                         [f'synthetic frame {index}'.encode() for index in range(1, 6)])
        self.assertFalse(any(p.exists() for p in self.paths(key, store.INCOMING)))
        self.assertEqual(self.queue.pushed(), [])
        with store.db() as c:
            self.assertEqual(event_audio.policy(c, event['device'], event['event'], event['owner_id'])[0], 'delete')

    def test_no_current_match_discards_all_frames(self):
        key = self.queue.seed()
        self.assess(matched=False)
        self.assertFalse(any(p.exists() for folder in (store.INCOMING, store.PHOTOS)
                             for p in self.paths(key, folder)))

    def test_review_retry_can_keep_recognised_visit_after_reanalysis(self):
        key = self.queue.seed()
        self.assess('uncertain')
        event_queue.decide_event(key, 'retry', 'Try again.', owner_id=7)
        self.assess()
        store.recover()
        self.assertTrue(all(p.is_file() for p in self.paths(key, store.PHOTOS)))

    def test_explicit_dismiss_and_deleted_visit_never_recover_photos(self):
        dismissed = self.queue.seed()
        self.assess('uncertain')
        event_queue.decide_event(dismissed, 'dismiss', 'Dismiss and delete.', owner_id=7)
        self.assertFalse(any(p.exists() for p in self.paths(dismissed, store.INCOMING)))
        # Simulate a stopped process between committing a deletion and unlinking.
        self.paths(dismissed, store.INCOMING)[0].write_bytes(b'interrupted dismissal')
        deleted = self.queue.seed()
        report = self.assess()
        report['media_deleted'] = True
        with store.db() as c:
            c.execute('UPDATE events SET report=? WHERE id=?', (json.dumps(report), deleted))
        store.recover()
        self.assertFalse(any(p.exists() for key in (dismissed, deleted) for folder in (store.INCOMING, store.PHOTOS)
                             for p in self.paths(key, folder)))

    def test_historical_auto_visit_keeps_surviving_originals_in_either_folder(self):
        key = self.queue.seed()
        self.assess()
        photos = self.paths(key, store.PHOTOS)
        incoming = self.paths(key, store.INCOMING)
        photos[0].replace(incoming[0])
        photos[1].unlink()
        store.recover()
        self.assertTrue(incoming[0].is_file())
        self.assertFalse(photos[1].exists())
        self.assertTrue(all(p.is_file() for p in photos[2:]))
