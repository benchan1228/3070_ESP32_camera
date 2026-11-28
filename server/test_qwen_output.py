"""Qwen output recovery: no GPU or production data required."""
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

temporary=tempfile.TemporaryDirectory(prefix='qwen-output-tests-')
os.environ['CAMERA_DATA_DIR']=temporary.name
import worker
import store
import event_queue


def answer(verdict='normal',subtype=None,evidence=None):
    value={'verdict':verdict,'description':'Visible actions in the supplied images.',
           'activity_type':subtype,'evidence_frame_indices':[] if evidence is None else evidence}
    return json.dumps(value)

def described(description,verdict='normal',subtype=None,evidence=None):
    value=json.loads(answer(verdict,subtype,evidence))
    value['description']=description
    return json.dumps(value)

def finding(kind,description,indices=(1,),contact=None):
    contact=contact or ('yes' if kind=='knife_in_hand' else 'no')
    return json.dumps({'finding':kind,'hand_contact':contact,'description':description,'evidence_frame_indices':list(indices)})


class QwenOutputTests(unittest.TestCase):
    def model(self,*outputs):
        model=worker.Models.__new__(worker.Models)
        model._generate=Mock(side_effect=outputs)
        model.qwen=MagicMock()
        model.detect_scene=Mock(return_value=([[0,0,10,10]],False))
        return model

    def event(self,model):
        return model.assess_event([Path('one.jpg'),Path('three.jpg')],
                                 [{'photo_index':1},{'photo_index':3}])

    def test_neutral_null_aliases_do_not_change_verdict(self):
        for verdict in ('normal','uncertain'):
            for empty in (None,'',' None ','null','n/a','not applicable'):
                with self.subTest(verdict=verdict,empty=empty):
                    self.assertEqual(worker.parse_assessment(answer(verdict,empty))[::2],(verdict,None))

    def test_conflicting_categories_still_rejected(self):
        for verdict in ('normal','uncertain'):
            for subtype in ('forced_entry','violence','suspected_theft','suspicious','uncertain',[]):
                with self.subTest(verdict=verdict,subtype=subtype),self.assertRaises(ValueError):
                    worker.parse_assessment(answer(verdict,subtype))
        with self.assertRaises(ValueError):
            store.normalize_activity_type('normal','none')

    def test_conflict_reassessed_as_suspicious_with_original_images(self):
        model=self.model(answer('normal','forced_entry'),answer('suspicious','forced_entry',[3]))
        result=self.event(model)
        self.assertEqual((result[0],result[2],result[3]),('suspicious','forced_entry',[3]))
        calls=model._generate.call_args_list
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0].args[0],calls[1].args[0][:2])
        self.assertIn('Re-examine the original images',calls[1].args[0][-1]['content'][0]['text'])

    def test_bad_frame_indices_retry_without_guessing_indices(self):
        for evidence in ([2],[True],[1,1],['1'],{'frame':1}):
            with self.subTest(evidence=evidence):
                model=self.model(answer('suspicious','violence',evidence),
                                 answer('suspicious','violence',[1]))
                self.assertEqual(self.event(model)[3],[1])
                self.assertEqual(model._generate.call_count,2)

    def test_malformed_json_gets_one_retry(self):
        model=self.model('{"verdict":',answer('uncertain'))
        self.assertEqual(self.event(model)[0],'uncertain')
        self.assertEqual(model._generate.call_count,2)

    def test_valid_answer_has_no_extra_inference(self):
        model=self.model(answer('suspicious','violence',[1]))
        self.assertEqual(self.event(model)[0],'suspicious')
        self.assertEqual(model._generate.call_count,1)

    def test_injury_description_requires_image_recheck_and_localized_confirmation(self):
        caption='The man cut his neck with a knife.'
        model=self.model(described(caption),described(caption,'suspicious','violence',[3]))
        self.assertEqual(self.event(model),('suspicious',caption,'violence',[3]))
        self.assertEqual(model._generate.call_count,2)
        self.assertEqual(model._generate.call_args_list[0].args[0],model._generate.call_args_list[1].args[0][:2])

    def test_disagreement_or_missing_evidence_never_auto_clears_injury_claim(self):
        caption='The man cut his neck with a knife.'
        for replacement in [described(caption),described('He walks away.'),described('Unclear view.','uncertain'),
                            described(caption,'suspicious','violence',[]),described(caption,'suspicious','violence',[5]),
                            described('Visible forced entry.','suspicious','forced_entry',[1]),'invalid JSON']:
            with self.subTest(replacement=replacement):
                model=self.model(described(caption),replacement)
                with self.assertRaisesRegex(ValueError,'Manual review required: conflicting model descriptions'):
                    self.event(model)
                self.assertEqual(model._generate.call_count,2)

    def test_normal_with_injury_caption_retains_all_five_photos_until_resolved(self):
        caption='The man cut his neck with a knife.'
        for replacement,expected in ((described('He is standing in the room.'),'review'),
                                    (described(caption,'suspicious','violence',[3]),'suspicious')):
            with self.subTest(expected=expected):
                keys=[]
                raw=uuid.uuid4().hex
                with store.db() as c:
                    event=event_queue.ensure_event(c,'test-camera',raw,7,5)
                    for index in range(1,6):
                        key=uuid.uuid4().hex*2
                        keys.append(key)
                        c.execute('''INSERT INTO jobs
                            (id,digest,device,event,photo_index,night,received,state,event_key,owner_id)
                            VALUES(?,?,?,?,?,0,?,'collecting',?,7)''',
                            (key,key,'test-camera',raw,index,store.now(),event['id']))
                        (store.INCOMING/(key+'.jpg')).write_bytes(b'synthetic frame')
                        event_queue.register_frame(c,event['id'])
                model=self.model(described(caption),replacement)
                model.detect_people=Mock(return_value=[[0,0,10,10]])
                with self.assertLogs(level='WARNING'):
                    self.assertTrue(worker.process_one(model))
                with store.db() as c:
                    row=c.execute('SELECT * FROM events WHERE id=?',(event['id'],)).fetchone()
                    pushed=c.execute('SELECT count(*) FROM push_events WHERE id=?',(event['id'],)).fetchone()[0]
                self.assertEqual(row['state'],expected)
                self.assertEqual(pushed,int(expected=='suspicious'))
                directory=store.PHOTOS if expected=='suspicious' else store.INCOMING
                self.assertTrue(all((directory/(key+'.jpg')).is_file() for key in keys))
                if expected=='review':
                    self.assertEqual(row['error'],worker.CONFLICT_REVIEW_MESSAGE)

    def test_negation_and_ordinary_tool_or_medical_use_do_not_trigger_an_alert(self):
        benign=['The man does not cut his neck with the knife.',
                'She cuts her apple with the knife.',
                'There is no evidence that he is cutting his neck.',
                'He is not holding a knife against his throat.',
                'She cuts her neck hair.',
                'The medic cuts a bandage around his neck.',
                'The woman cuts the man’s hair.']
        for caption in benign:
            with self.subTest(caption=caption):
                model=self.model(described(caption),finding('ordinary',caption))
                self.assertEqual(self.event(model)[0],'normal')
                self.assertEqual(model._generate.call_count,2)
        self.assertTrue(worker.describes_personal_harm('No blood is visible, but he is cutting his neck.'))

    def test_gaze_alert_and_selfie_omission_reassessed_from_original_frames(self):
        pose='The man put on glasses and looked at the camera.'
        selfie='The man took a selfie and looked at the camera.'
        knife='He is holding a kitchen knife in his right hand.'
        for first,second,expected in [
            (described(pose,'suspicious','suspicious',[1,3]),finding('ordinary',pose,[3]),('normal',pose,None,[3])),
            (described(selfie),finding('knife_in_hand',knife,[1,3]),('suspicious',knife,'knife_held',[1,3])),
            (described(selfie),finding('ordinary',selfie,[1]),('normal',selfie,None,[1]))]:
            with self.subTest(expected=expected):
                model=self.model(first,second)
                self.assertEqual(self.event(model),expected)
                self.assertEqual(model._generate.call_count,2)
                first_images=model._generate.call_args_list[0].args[0][1]['content'][:-1]
                focused=model._generate.call_args_list[1].args[0]
                self.assertEqual(focused[1]['content'][:-1],first_images)
                self.assertFalse(any(message['role']=='assistant' for message in focused))
                model.qwen.disable_adapter.assert_called_once_with()

    def test_confirmed_held_knife_applies_to_ordinary_handling_and_threats_take_priority(self):
        held='The woman is holding a knife to cut vegetables.'
        danger='She points the knife at another person.'
        model=self.model(described(held),finding('knife_in_hand',held,[3]))
        self.assertEqual(self.event(model),('suspicious',held,'knife_held',[3]))
        model=self.model(described(held),finding('immediate_harm',danger,[3]))
        self.assertEqual(self.event(model),('suspicious',danger,'violence',[3]))

    def test_unresolved_held_claim_and_ungrounded_finding_stay_in_review(self):
        initial=described('The man is carrying a kitchen knife.')
        for checked in (finding('ordinary','He is looking at the camera.'),finding('unclear','Hands obscured.'),
                        finding('knife_in_hand','A knife rests on the table.'),finding('knife_in_hand','There is no knife in his hand.'),
                        finding('knife_in_hand','He holds a knife.',[]),finding('knife_in_hand','He holds a knife.',[9]),
                        finding('knife_in_hand','He might be holding a knife.'),'invalid'):
            with self.subTest(checked=checked):
                model=self.model(initial,checked)
                with self.assertRaises(worker.SceneReviewRequired):
                    self.event(model)
                self.assertEqual(model._generate.call_count,2)

    def test_detector_cue_can_recover_omitted_knife_or_confirm_a_stationary_one(self):
        for category,caption,verdict in (('knife_in_hand','He holds a knife.','suspicious'),
                                        ('knife_not_held','The knife is lying on the counter.','normal')):
            with self.subTest(category=category):
                model=self.model(described('Someone stands still.'),finding(category,caption))
                result=model.assess_event([Path('one.jpg')],[{'photo_index':1,'knife_candidate':True}])
                self.assertEqual(result[0],verdict)
                self.assertEqual(model._generate.call_count,2)
        model=self.model(described('A knife is lying on the table.'),finding('knife_not_held','A knife is lying on the table.'))
        self.assertEqual(self.event(model)[0],'normal')
        self.assertEqual(model._generate.call_count,2)

    def test_unmentioned_knife_in_food_preparation_is_checked_without_detector_cue(self):
        caption='The cook is cutting vegetables on a chopping board.'
        model=self.model(described(caption),finding('knife_in_hand',caption,[3],contact='yes'))
        self.assertEqual(self.event(model),('suspicious',caption,'knife_held',[3]))
        model.qwen.disable_adapter.assert_called_once_with()
        model=self.model(described(caption),finding('knife_in_hand',caption,[3],contact='unclear'))
        with self.assertRaises(worker.SceneReviewRequired):
            self.event(model)

    def test_detector_cues_can_only_be_cleared_by_evidence_from_all_cued_frames(self):
        frames=[{'photo_index':i,'knife_candidate':i in (3,5)} for i in (1,3,5)]
        paths=[Path(str(f['photo_index'])+'.jpg') for f in frames]
        caption='The person holds a phone.'
        for cited,cleared in (([1],False),([1,3],False),([3,5],True)):
            model=self.model(described('A person is visible.'),finding('knife_not_held',caption,cited))
            with self.subTest(cited=cited):
                if cleared:
                    self.assertEqual(model.assess_event(paths,frames),('normal',caption,None,cited))
                else:
                    with self.assertRaises(worker.SceneReviewRequired):
                        model.assess_event(paths,frames)
                instruction=model._generate.call_args_list[1].args[0][1]['content'][-1]['text']
                self.assertIn('frame(s) [3, 5]',instruction)

    def test_missing_or_ambiguous_hand_contact_cannot_clear_an_event(self):
        for contact in (None,'unclear','maybe','yes'):
            result={'finding':'ordinary','description':'Someone is present.','evidence_frame_indices':[1]}
            if contact is not None:
                result['hand_contact']=contact
            model=self.model(described('Someone is present.'),json.dumps(result))
            with self.subTest(contact=contact),self.assertRaises(worker.SceneReviewRequired):
                self.event(model)

    def test_single_photo_uses_same_bounded_retry(self):
        model=self.model(answer('normal','violence'),answer('uncertain'))
        self.assertEqual(model.assess(Path('one.jpg'))[0],'uncertain')
        self.assertEqual(model._generate.call_count,2)

    def test_inference_errors_do_not_repeat_gpu_work(self):
        model=self.model(RuntimeError('CUDA failure'))
        with self.assertRaisesRegex(RuntimeError,'CUDA failure'):
            self.event(model)
        self.assertEqual(model._generate.call_count,1)

    def test_repeated_conflict_retains_event_photos_without_alert(self):
        raw=uuid.uuid4().hex
        with store.db() as c:
            event=event_queue.ensure_event(c,'test-camera',raw,None,1)
            key=uuid.uuid4().hex*2
            c.execute('''INSERT INTO jobs
                (id,digest,device,event,photo_index,night,received,state,event_key)
                VALUES(?,?,?,?,?,?,?,?,?)''',
                (key,key,'test-camera',raw,1,0,store.now(),'collecting',event['id']))
            event_queue.register_frame(c,event['id'])
        photo=store.INCOMING/(key+'.jpg')
        photo.write_bytes(b'isolated photo fixture')
        model=self.model(answer('normal','violence'),answer('normal','violence'))
        model.has_person=Mock(return_value=True)
        with patch('worker.logging.exception'),patch('worker.logging.warning'):
            self.assertTrue(worker.process_one(model))
        with store.db() as c:
            row=c.execute('SELECT state,error FROM events WHERE id=?',(event['id'],)).fetchone()
            self.assertEqual(row['state'],'review')
            self.assertIn('after 2 attempts',row['error'])
            self.assertEqual(c.execute('SELECT count(*) FROM push_events WHERE id=?',(event['id'],)).fetchone()[0],0)
        self.assertTrue(photo.is_file())
        self.assertEqual(model._generate.call_count,2)


if __name__=='__main__':
    try:
        unittest.main()
    finally:
        temporary.cleanup()
