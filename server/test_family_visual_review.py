"""A confirmed family-only burst can resolve visual uncertainty without hiding danger or inference failures."""
import json
import unittest
from unittest.mock import MagicMock, patch

from test_family_sightings_worker import FamilySightingsWorkerTests, Models
import event_queue
import store
import worker


class FamilyVisualReviewTests(unittest.TestCase):
    def setUp(self):
        self.fixture = FamilySightingsWorkerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.evidence = {'coverage_scope':'manual_review_only', 'frames':[
            {'frame_index':n, 'matches':[{'member_id':'test-member'}]} for n in (1,2)]}
        self.visit = {'family_evidence':None, 'review_family_evidence':self.evidence,
                      'sightings':self.evidence, 'check':{'status':'confirmed'}}

    def run_model(self, outcome, *, verified=True):
        key = self.fixture.seed()
        model = Models('uncertain')
        error = outcome if isinstance(outcome,Exception) else None
        with patch('server_faces.inspect_visit',return_value=self.visit), \
             patch('server_faces.verified_sightings',return_value=self.fixture.members), \
             patch('server_faces.valid_review_evidence',return_value=verified), \
             patch.object(model,'assess_event',return_value=outcome,side_effect=error):
            self.assertTrue(worker.process_one(model))
        with store.db() as c:
            row = c.execute('SELECT * FROM events WHERE id=?',(key,)).fetchone()
        return key,row,json.loads(row['report'])

    def test_new_uncertain_results_and_inconclusive_visual_findings_resolve(self):
        for result in (('uncertain','The activity is unclear.',None,[1]),worker.InconclusiveVisual('The hands are obscured.')):
            key,row,report = self.run_model(result)
            self.assertEqual(row['state'],'exempted')
            self.assertEqual((report['model_verdict'],report['analysis_status']),('uncertain','completed'))
            self.assertEqual(report['assessment_description'],str(result) if isinstance(result,Exception) else result[1])
            self.assertEqual(report['alarm_decision']['policy_version'],'server-family-visual-review-v1')
            self.assertIn('No alarm',report['description'])
            self.assertEqual(self.fixture.client.get(report['frames'][0]['photo_url']).content,b'synthetic frame')
            with store.db() as c:
                self.assertFalse(c.execute('SELECT 1 FROM push_events WHERE id=?',(key,)).fetchone())

    def test_other_people_invalid_inference_and_confirmed_danger_remain_actionable(self):
        self.assertEqual(self.run_model(worker.InconclusiveVisual('Hands unclear.'),verified=False)[1]['state'],'review')
        with self.assertLogs(level='ERROR'):
            broken=self.run_model(worker.SceneReviewRequired(worker.KNIFE_REVIEW_MESSAGE))[2]
        self.assertNotIn('review_reason',broken)
        for kind in ('knife_held','violence'):
            key,row,_=self.run_model(('suspicious','Confirmed danger.',kind,[1]))
            self.assertEqual(row['state'],'suspicious')
            with store.db() as c:
                self.assertTrue(c.execute('SELECT 1 FROM push_events WHERE id=?',(key,)).fetchone())
        # A clear independent actor finding also prevents resolving an uncertain verdict.
        key=self.fixture.seed()
        event,frames=event_queue.claim_event()
        with patch('server_faces.valid_review_evidence',return_value=True):
            report=event_queue.finish_event(event,frames,'uncertain','Unclear.',family_evidence=self.evidence,
                         actor_assessment={'actions':[{'verdict':'suspicious'}]},visual_review=True)
        self.assertEqual(report['alarm_decision']['decision'],'review')

    def test_visual_exception_requires_valid_independent_observations(self):
        model=worker.Models.__new__(worker.Models)
        model.qwen=MagicMock()
        data={'finding':'unclear','hand_contact':'unclear','description':'Hands are obscured.','evidence_frame_indices':[1]}
        messages=[{'role':'system','content':''},{'role':'user','content':[]}]
        for raw,reason,cues,eligible in [
            (json.dumps(data),'ordinary',[],True),
            (json.dumps(data),'held',[],False),
            (json.dumps(data),'ordinary',[1],False),
            (json.dumps({**data,'finding':'unknown'}),'ordinary',[],False),
            (json.dumps({**data,'hand_contact':'yes'}),'ordinary',[],False),
            (json.dumps({**data,'evidence_frame_indices':[7]}),'ordinary',[],False),
            ('malformed','ordinary',[],False)]:
            with self.subTest(raw=raw,reason=reason,cues=cues), patch.object(model,'_generate',return_value=raw):
                with self.assertRaises(worker.SceneReviewRequired) as cm:
                    model._verify_scene(messages,[1],reason,cues)
                self.assertEqual(isinstance(cm.exception,worker.InconclusiveVisual),eligible)
        with patch.object(model,'_generate',return_value=json.dumps(data)), self.assertRaises(worker.SceneReviewRequired) as cm:
            model._verify_scene(messages,[1],'knife',unconfirmed_risk=True)
        self.assertNotIsInstance(cm.exception,worker.InconclusiveVisual)

    def test_historical_resolution_is_scoped_atomic_and_audited(self):
        with self.assertLogs(level='ERROR'):
            key,row,_=self.run_model(worker.SceneReviewRequired(worker.KNIFE_REVIEW_MESSAGE))
        args={'event_key':key,'expected_report':row['report'],'family_evidence':self.evidence}
        with self.assertRaises(event_queue.EventConflict):
            event_queue.resolve_verified_family_review(**args)
        args['verified_legacy_visual_check']=True
        with patch('server_faces.valid_review_evidence',return_value=False), self.assertRaises(event_queue.EventConflict):
            event_queue.resolve_verified_family_review(**args)
        with patch('server_faces.valid_review_evidence',return_value=True), \
             patch('server_faces.verified_sightings',return_value=self.fixture.members):
            report=event_queue.resolve_verified_family_review(**args)
        with self.assertRaises(event_queue.EventConflict):
            event_queue.resolve_verified_family_review(**args)
        self.assertEqual(report['assessment_description'],worker.KNIFE_REVIEW_MESSAGE)
        self.assertEqual(self.fixture.client.get(report['photo_url']).content,b'synthetic frame')
        with store.db() as c:
            decisions=c.execute('SELECT decision FROM alarm_decisions WHERE event_key=? ORDER BY rowid',(key,))
            self.assertEqual([json.loads(d[0])['decision'] for d in decisions],['review','exempted'])
            self.assertEqual(c.execute("SELECT count(*) FROM jobs WHERE event_key=? AND state='exempted'",(key,)).fetchone()[0],2)

