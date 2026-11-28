"""Face evidence and enrollment lifecycle tests using synthetic feature vectors only."""
import copy
import sqlite3
import sys
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import face_registry
import server_faces as faces


class ServerFaceSightingTests(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(':memory:')
        self.c.row_factory = sqlite3.Row
        self.addCleanup(self.c.close)
        face_registry.schema(self.c)
        faces.schema(self.c)
        self.c.execute('CREATE TABLE devices(device TEXT PRIMARY KEY,owner_id INTEGER)')
        self.c.execute("INSERT INTO devices VALUES('door',1)")
        self.member = face_registry.create_member(self.c, 1, 'Synthetic member')['id']
        self.known, self.unknown = np.eye(128, dtype=np.float32)[:2]
        faces.enroll(self.c, 1, self.member, [self.known])
        self.box = [0, 0, 90, 200]
        self.familiar = {'bbox': [10, 10, 70, 70], 'feature': self.known}
        self.other = {'bbox': [100, 10, 150, 70], 'feature': self.unknown}

    def inspect(self, detections, people=None, expected=None):
        people = people if people is not None else [[self.box] for _ in detections]
        self.event = {'owner_id': 1, 'device': 'door', 'expected_frames': expected or len(detections)}
        self.frames = [{'photo_index': i+1} for i in range(len(detections))]
        with patch.dict(sys.modules, {'store': SimpleNamespace(db=lambda: nullcontext(self.c))}), \
                patch.object(faces, 'available', return_value=True), \
                patch.object(faces.cv2, 'imread', side_effect=int), \
                patch.object(faces, 'extract', side_effect=lambda i: detections[i]):
            return faces.inspect_visit(self.event, self.frames, range(len(detections)), people.__getitem__)

    def verified(self, result):
        return faces.verified_sightings(self.c, self.event, self.frames, result['sightings'])

    def test_full_visit_requires_distinct_frames_and_coverage(self):
        result = self.inspect([[self.familiar], [self.familiar]])
        self.assertEqual(result['check']['status'], 'confirmed')
        self.assertTrue(faces.valid_evidence(self.c, self.event, self.frames, result['family_evidence']))
        self.assertEqual(result['review_family_evidence'],result['family_evidence'])
        self.assertTrue(faces.valid_review_evidence(self.c, self.event, self.frames, result['review_family_evidence']))
        self.assertEqual(self.verified(result), [
            {'member_id': self.member, 'display_name': 'Synthetic member', 'frame_indices': [1, 2]}])
        for invalid in ('repeated_frame', 'duplicate_member', 'nonfinite'):
            with self.subTest(invalid=invalid):
                evidence = copy.deepcopy(result['family_evidence'])
                if invalid == 'repeated_frame':
                    evidence['frames'][1]['frame_index'] = 1
                elif invalid == 'duplicate_member':
                    matches = evidence['frames'][0]['matches']
                    matches.append(matches[0])
                else:
                    evidence['frames'][0]['matches'][0]['score'] = float('nan')
                self.assertFalse(faces.valid_evidence(self.c, self.event, self.frames, evidence))
        empty_frame = self.inspect([[self.familiar], [], [self.familiar]], [[self.box], [], [self.box]])
        self.assertTrue(faces.valid_evidence(self.c, self.event, self.frames, empty_frame['family_evidence']))

    def test_mixed_or_partial_visit_can_name_member_without_exemption(self):
        for label, detections, people, expected in [
            ('other person', [[self.familiar], [self.familiar, self.other]], [[self.box], [self.box, [95,0,195,200]]], 2),
            ('unseen face', [[self.familiar], [], [self.familiar]], [[self.box]]*3, 3),
            ('close-up', [[self.familiar], [self.familiar]], [[], []], 2),
            ('second scale', [[dict(self.familiar, fallback_scale=True)]]*2, [[self.box]]*2, 2),
            ('incomplete', [[self.familiar], [self.familiar]], [[self.box]]*2, 5),
        ]:
            with self.subTest(label=label):
                result = self.inspect(detections, people, expected)
                self.assertEqual(self.verified(result)[0]['member_id'], self.member)
                self.assertIsNone(result['family_evidence'])
                self.assertIsNone(result['review_family_evidence'])

    def test_secondary_scale_corroborates_review_after_two_full_scale_matches(self):
        alternate = dict(self.familiar, fallback_scale=True)
        detections = [[self.familiar], [alternate], [self.familiar], [self.familiar], [self.familiar]]
        result = self.inspect(detections)
        self.assertIsNone(result['family_evidence'])
        evidence = result['review_family_evidence']
        self.assertEqual([frame['frame_index'] for frame in evidence['frames']], [1,2,3,4,5])
        self.assertEqual(evidence['fallback_frame_indices'],[2])
        self.assertFalse(faces.valid_evidence(self.c,self.event,self.frames,evidence))
        self.assertTrue(faces.valid_review_evidence(self.c,self.event,self.frames,evidence))
        for bad_indices in ([6],[2,2],[1,2,3,4],[]):
            self.assertFalse(faces.valid_review_evidence(self.c,self.event,self.frames,
                                                         dict(evidence,fallback_frame_indices=bad_indices)))
        face_registry.update_member(self.c,1,self.member,enabled=False)
        self.assertFalse(faces.valid_review_evidence(self.c,self.event,self.frames,evidence))

    def test_secondary_scale_cannot_replace_independent_matches_or_account_for_bystanders(self):
        alternate = dict(self.familiar, fallback_scale=True)
        detections = [[self.familiar], [alternate], [self.familiar]]
        for label,frames,people in [
            ('one full scale', [[self.familiar], [alternate], [alternate]], None),
            ('outside person box', detections, [[self.box], [[12,0,90,200]], [self.box]]),
            ('below head region', detections, [[self.box], [[0,0,90,71]], [self.box]]),
            ('extra person', detections, [[self.box], [self.box,[95,0,195,200]], [self.box]]),
        ]:
            with self.subTest(label=label):
                result = self.inspect(frames,people)
                self.assertEqual(self.verified(result)[0]['member_id'],self.member)
                self.assertIsNone(result['review_family_evidence'])
                self.assertIsNone(result['family_evidence'])

        second = face_registry.create_member(self.c,1,'Another member')['id']
        faces.enroll(self.c,1,second,[self.unknown])
        second_fallback = dict(self.other,fallback_scale=True)
        frames = [[self.familiar,self.other],[self.familiar,second_fallback],[self.familiar,second_fallback]]
        two_people = [[self.box,[95,0,195,200]]]*3
        result = self.inspect(frames,two_people)
        self.assertEqual(len(self.verified(result)),2)
        self.assertIsNone(result['review_family_evidence'])
        frames[2][1] = self.other
        result = self.inspect(frames,two_people)
        self.assertTrue(faces.valid_review_evidence(self.c,self.event,self.frames,result['review_family_evidence']))
        self.assertIsNone(result['family_evidence'])

    def test_secondary_scale_restores_landmarks_and_box_before_alignment(self):
        from unittest.mock import Mock
        row = np.array([[100,80,100,100,120,100,170,100,145,128,130,155,165,155,.99]], dtype=np.float32)
        for w,h in [(1024,768),(1920,1080)]:
            with self.subTest(width=w):
                detector,recognizer = Mock(),Mock()
                detector.detect.side_effect = [(None,None),(None,row)]
                recognizer.alignCrop.return_value = np.random.default_rng(7).integers(0,256,(112,112,3),dtype=np.uint8)
                recognizer.feature.return_value = self.known
                with patch.object(faces,'_models',return_value=(detector,recognizer)):
                    result = faces.extract(np.zeros((h,w,3),dtype=np.uint8))
                self.assertEqual(detector.setInputSize.call_args.args[0], (w//2,h//2))
                working,landmarks = recognizer.alignCrop.call_args.args
                factor = working.shape[1]/(w//2)
                np.testing.assert_allclose(landmarks[:14],row[0,:14]*factor,rtol=1e-5)
                self.assertEqual(landmarks[14],row[0,14])
                np.testing.assert_allclose(result[0]['bbox'],[200,160,400,360],rtol=1e-5)
                self.assertTrue(result[0]['fallback_scale'])
                self.assertIsNotNone(result[0]['feature'])
        detector = Mock()
        detector.detect.side_effect = [(None,None),(None,np.repeat(row,2,axis=0))]
        with patch.object(faces,'_models',return_value=(detector,Mock())):
            with self.assertRaisesRegex(faces.FaceError,'exactly one'):
                faces.extract(np.zeros((480,640,3),dtype=np.uint8),enrollment=True)

    def test_diagnostics_and_duplicate_faces(self):
        for case, detections, status, usable, candidates in [
            ('none', [[], []], 'no_face', 0, 0),
            ('blurry', [[dict(self.familiar, feature=None)]]*2, 'no_clear_face', 0, 0),
            ('unfamiliar', [[self.other], [self.other]], 'no_match', 2, 0),
            ('once', [[self.familiar], []], 'insufficient_frames', 1, 1),
            ('reflection', [[self.familiar, self.familiar], [self.familiar]], 'insufficient_frames', 2, 1),
        ]:
            with self.subTest(case=case):
                result = self.inspect(detections)
                self.assertEqual(result['check']['status'], status)
                self.assertEqual(result['check']['frames_checked'], 2)
                self.assertEqual(result['check']['frames_with_usable_faces'], usable)
                self.assertEqual(result['check']['frames_with_candidates'], candidates)
                self.assertEqual(self.verified(result), [])
                self.assertIsNone(result['family_evidence'])

    def test_recheck_handles_reassignment_pause_replacement_and_rename(self):
        result = self.inspect([[self.familiar]]*2)
        face_registry.update_member(self.c, 1, self.member, display_name='Renamed')
        self.assertEqual(self.verified(result)[0]['display_name'], 'Renamed')
        self.c.execute("UPDATE devices SET owner_id=2 WHERE device='door'")
        self.assertEqual(self.verified(result), [])
        self.assertEqual(self.inspect([[self.familiar]]*2)['check']['status'], 'camera_unregistered')
        self.c.execute("UPDATE devices SET owner_id=1 WHERE device='door'")
        face_registry.update_member(self.c, 1, self.member, enabled=False)
        self.assertEqual(self.verified(result), [])
        self.assertEqual(self.inspect([[self.familiar]]*2)['check']['status'], 'not_enrolled')
        face_registry.update_member(self.c, 1, self.member, enabled=True)
        faces.enroll(self.c, 1, self.member, [self.unknown])
        self.assertEqual(self.verified(result), [])

    def test_cannot_save_face_that_matches_multiple_other_profiles(self):
        second = face_registry.create_member(self.c, 1, 'Second')['id']
        third = face_registry.create_member(self.c, 1, 'Third')['id']
        faces.enroll(self.c, 1, second, [self.unknown])
        bridge = (self.known+self.unknown)/np.sqrt(np.float32(2))
        with self.assertRaisesRegex(faces.FaceError, 'another saved member'):
            faces.enroll(self.c, 1, third, [bridge])
        face_registry.update_member(self.c, 1, second, enabled=False)
        with self.assertRaisesRegex(faces.FaceError, 'another saved member'):
            faces.enroll(self.c, 1, third, [self.unknown])
        self.assertEqual(self.c.execute('SELECT COUNT(*) FROM server_face_samples').fetchone()[0], 2)


if __name__ == '__main__':
    unittest.main()
