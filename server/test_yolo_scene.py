"""Class-labelled object cues and event routing with no real images, GPU, or alert sender."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

_scratch=tempfile.TemporaryDirectory(prefix='scene-cue-tests-')
os.environ['CAMERA_DATA_DIR']=_scratch.name
import store
import worker


class SceneCueTests(unittest.TestCase):
    def test_yolo_uses_checkpoint_labels_and_keeps_only_people_in_person_boxes(self):
        model=worker.Models.__new__(worker.Models)
        model.device='cpu';model.conf=.35
        model.yolo=Mock()
        model.yolo.names={0:'background',7:'knife',9:'person'}
        person=[1,5,16,23];knife=[4,8,6,11]
        boxes=Mock()
        boxes.cls.cpu.return_value.tolist.return_value=[7.,0.,9.]
        boxes.xyxy.cpu.return_value.tolist.return_value=[knife,[0,0,10,10],person]
        model.yolo.predict.return_value=[SimpleNamespace(boxes=boxes)]
        self.assertEqual(model.detect_scene(Path('synthetic.jpg')),([person],True))
        model.yolo.predict.assert_called_once_with(source='synthetic.jpg',classes=[7,9],
                                                  conf=.35,device='cpu',verbose=False)
        model.yolo.names={0:'person',43:'other'}
        boxes.cls.cpu.return_value.tolist.return_value=[43.]
        boxes.xyxy.cpu.return_value.tolist.return_value=[knife]
        self.assertEqual(model.detect_scene(Path('synthetic.jpg')),([],False))
        model.yolo.names={0:'background'}
        with self.assertRaisesRegex(ValueError,'person class'):
            model.detect_scene(Path('synthetic.jpg'))

    def test_knife_only_enters_assessment_and_keeps_family_person_tracking_separate(self):
        event={'id':'test', 'expected_frames':2}
        frames=[{'id':'first','photo_index':1},{'id':'second','photo_index':2}]
        detect_scene=Mock(side_effect=[([],False),([],True)])
        assess=Mock(return_value=('normal','Kitchen tool on a table.',None,[]))
        model=SimpleNamespace(detect_scene=detect_scene,detect_people=Mock(side_effect=AssertionError),assess_event=assess)
        def inspect(_event,_frames,paths,people):
            self.assertEqual([people(path) for path in paths],[[],[]])
            return {'family_evidence':None,'sightings':None,'check':{'status':'no_face'}}
        with patch('event_queue.claim_event',return_value=(event,frames)), \
                patch('server_faces.inspect_visit',side_effect=inspect), \
                patch('event_queue.finish_event',return_value={'alarm_decision':{'decision':'no_alert'}}) as finish, \
                patch('event_queue.fail_event') as fail:
            self.assertTrue(worker.process_one(model))
        fail.assert_not_called();model.detect_people.assert_not_called()
        self.assertEqual(detect_scene.call_count,2)
        self.assertEqual([bool(f.get('knife_candidate')) for f in assess.call_args.args[1]],[False,True])
        self.assertEqual(finish.call_args.args[2],'normal')

    def test_legacy_knife_only_job_receives_same_visual_check(self):
        model=SimpleNamespace(detect_scene=lambda path:([],True),
              assess_event=Mock(return_value=('normal','Kitchen tool on a table.',None,[])))
        with store.db() as c:
            c.execute("""INSERT INTO jobs (id,digest,device,event,photo_index,night,received,state)
                         VALUES ('legacy','hash','cam','burst',3,0,?,'queued')""",(store.now(),))
        self.assertTrue(worker.process_one(model))
        self.assertEqual(model.assess_event.call_args.args[1],
                         [{'photo_index':3,'expected_frames':1,'knife_candidate':True}])
        with store.db() as c:
            self.assertEqual(c.execute("SELECT state FROM jobs WHERE id='legacy'").fetchone()[0],'discarded')
            self.assertEqual(c.execute('SELECT count(*) FROM push_events').fetchone()[0],0)


if __name__=='__main__':
    unittest.main()
