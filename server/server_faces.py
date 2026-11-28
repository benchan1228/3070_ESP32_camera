"""Owner-scoped face templates and conservative server-side family recognition."""
import io
import logging
import math
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
import cv2
import numpy as np

MODEL_VERSION='opencv-sface-2021dec-v1'
MODEL_DIR=Path(__file__).resolve().parent/'face-models'
DETECTOR='face_detection_yunet_2023mar.onnx'
RECOGNIZER='face_recognition_sface_2021dec.onnx'
MATCH_THRESHOLD=0.50
MATCH_MARGIN=0.10
REVIEW_ONLY_SCOPE='manual_review_only'
_lock=threading.Lock()
_engine=None

class FaceError(ValueError):pass

def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS server_face_samples (
        id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, member_id TEXT NOT NULL,
        model_version TEXT NOT NULL, embedding BLOB NOT NULL, created_at REAL NOT NULL)''')
    c.execute('CREATE INDEX IF NOT EXISTS server_faces_member ON server_face_samples(owner_id,member_id)')

def available():
    return ((MODEL_DIR/DETECTOR).is_file() and (MODEL_DIR/RECOGNIZER).is_file()
            and hasattr(cv2,'FaceDetectorYN') and hasattr(cv2,'FaceRecognizerSF'))

def _models():
    global _engine
    if _engine is None:
        if not available():raise FaceError('Face recognition is not ready. Please try again later.')
        _engine=(cv2.FaceDetectorYN.create(str(MODEL_DIR/DETECTOR),'',(320,320),0.9,0.3,5000),
                 cv2.FaceRecognizerSF.create(str(MODEL_DIR/RECOGNIZER),''))
    return _engine

def decode(data):
    from PIL import Image,ImageOps,UnidentifiedImageError
    if not data or len(data)>2*1024*1024:raise FaceError('Use a photo smaller than 2 MB.')
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>12000000:
                raise FaceError('Use a JPEG, PNG or WebP photo under 12 megapixels.')
            im=ImageOps.exif_transpose(im).convert('RGB')
            im.thumbnail((1280,1280))
            return cv2.cvtColor(np.asarray(im),cv2.COLOR_RGB2BGR)
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as error:
        raise FaceError('This photo cannot be read. Choose another photo.') from error

def extract(image,enrollment=False):
    if image is None:raise FaceError('Photo is missing or unreadable.')
    h,w=image.shape[:2]
    scale=min(1.0,1280/max(w,h))
    if scale<1:image=cv2.resize(image,(round(w*scale),round(h*scale)))
    with _lock:
        detector,recognizer=_models()
        height,width=image.shape[:2]
        detector.setInputSize((width,height))
        _,faces=detector.detect(image)
        fallback=False
        if faces is None or len(faces)==0:
            # YuNet can miss a large, close-up face at the native image scale.
            small_width,small_height=round(w*.5),round(h*.5)
            if small_width>=width or small_height>=height:
                small_width,small_height=width//2,height//2
            if min(small_width,small_height)>=64:
                small=cv2.resize(image,(small_width,small_height))
                detector.setInputSize((small_width,small_height))
                _,faces=detector.detect(small)
                if faces is not None and len(faces):
                    faces=np.asarray(faces,dtype=np.float32).copy()
                    # x,y,w,h and all five landmark pairs precede the detector score.
                    faces[:,0:14:2]*=width/small_width
                    faces[:,1:14:2]*=height/small_height
                    fallback=True
        faces=[] if faces is None else faces
        if enrollment and len(faces)!=1:
            raise FaceError('Use a photo with exactly one clearly visible face.')
        if len(faces)>16:raise FaceError('Too many faces to verify reliably.')
        result=[]
        for face in faces:
            x,y,fw,fh=face[:4]
            box=[float(x/scale),float(y/scale),float((x+fw)/scale),float((y+fh)/scale)]
            valid=bool(min(fw,fh)>=(64 if enrollment else 40) and x>=0 and y>=0 and
                       x+fw<=image.shape[1] and y+fh<=image.shape[0])
            feature=None
            if valid:
                aligned=recognizer.alignCrop(image,face)
                # Low-detail crops must not become confident identities.
                gray=cv2.cvtColor(aligned,cv2.COLOR_BGR2GRAY)
                valid=float(cv2.Laplacian(gray,cv2.CV_64F).var())>=20
                if valid:
                    vector=np.asarray(recognizer.feature(aligned),dtype=np.float32).reshape(-1)
                    norm=float(np.linalg.norm(vector))
                    if vector.size==128 and np.isfinite(vector).all() and norm>0:
                        feature=vector/norm
            if enrollment and feature is None:
                raise FaceError('Move closer and use a sharp, well-lit photo with the whole face visible.')
            result.append({'bbox':box,'feature':feature,'fallback_scale':fallback})
        return result

def templates(c,owner,*,include_paused=False):
    return [dict(r) for r in c.execute('''SELECT s.*,m.display_name FROM server_face_samples s
        JOIN family_members m ON m.id=s.member_id AND m.owner_id=s.owner_id
        WHERE s.owner_id=? AND s.model_version=? AND (m.enabled=1 OR ?) AND m.deleted_at IS NULL''',
        (owner,MODEL_VERSION,int(include_paused)))]

def _similarity(feature, sample):
    try:
        vector=np.frombuffer(sample['embedding'],dtype='<f4')
    except (TypeError,ValueError):
        return None
    if vector.size==128 and np.isfinite(vector).all():
        return float(np.dot(feature,vector))
    return None

def match(feature,samples):
    if feature is None:return None
    best={}
    for sample in samples:
        score=_similarity(feature,sample)
        if score is None:continue
        if score>best.get(sample['member_id'],(-2,None))[0]:best[sample['member_id']]=(score,sample)
    ranked=sorted(best.values(),key=lambda v:v[0],reverse=True)
    if not ranked or ranked[0][0]<MATCH_THRESHOLD:return None
    if len(ranked)>1 and ranked[0][0]-ranked[1][0]<MATCH_MARGIN:return None
    score,sample=ranked[0]
    return {'member_id':sample['member_id'],'sample_id':sample['id'],
            'display_name':sample['display_name'],'score':round(score,5)}

def enroll(c,owner,member_id,features):
    import face_registry as registry
    member=registry._member(c,owner,member_id)
    if not member['enabled']:raise FaceError('Enable this member before saving face photos.')
    if not 1<=len(features)<=5:raise FaceError('Choose between one and five face photos.')
    for i,a in enumerate(features):
        if any(float(np.dot(a,b))<MATCH_THRESHOLD for b in features[i+1:]):
            raise FaceError('The photos do not consistently match one person. Use clear photos of the same person.')
    others=[s for s in templates(c,owner,include_paused=True) if s['member_id']!=member_id]
    for feature in features:
        for other in others:
            score=_similarity(feature,other)
            if score is not None and score>=MATCH_THRESHOLD:
                raise FaceError('This face overlaps another saved member profile. Check the existing profiles and choose clearer photos.')
    c.execute('DELETE FROM server_face_samples WHERE owner_id=? AND member_id=?',(owner,member_id))
    for feature in features:
        c.execute('INSERT INTO server_face_samples VALUES(?,?,?,?,?,?)',
            (uuid.uuid4().hex,owner,member_id,MODEL_VERSION,feature.astype('<f4').tobytes(),time.time()))
    return len(features)

def summaries(c,owner,members):
    for member in members:
        row=c.execute('SELECT count(*) AS count,max(created_at) AS saved FROM server_face_samples WHERE owner_id=? AND member_id=? AND model_version=?',
                      (owner,member['id'],MODEL_VERSION)).fetchone()
        member['face_enrollment']={'sample_count':row['count'],'saved_at':row['saved'],
                                   'active':bool(member['enabled'] and row['count'])}
    return members

def _accounts_for_people(people, faces, identities, *, allow_fallback=False):
    if (len(people) != len(faces) or any(identity is None for identity in identities)
            or (not allow_fallback and any(face.get('fallback_scale') for face in faces))):
        return False
    if len({identity['member_id'] for identity in identities}) != len(identities):
        return False
    assignments = set()
    for face in faces:
        x1, y1, x2, y2 = face['bbox']
        candidates = [i for i, (a, b, c, d) in enumerate(people)
                      if a <= x1 < x2 <= c and b <= y1 < y2 <= d and (y1+y2)/2 <= b+.55*(d-b)]
        if len(candidates) != 1 or candidates[0] in assignments:
            return False
        assignments.add(candidates[0])
    return True


def inspect_visit(event, frames, paths, detect_people):
    """Record repeated face matches; separately establish whole-burst coverage for alarms."""
    import store
    indices = [f['photo_index'] for f in frames]
    expected = event['expected_frames'] if 'expected_frames' in event.keys() else len(indices)
    check = {'status': 'unavailable', 'frames_expected': expected, 'frames_checked': 0,
             'frames_with_faces': 0, 'frames_with_usable_faces': 0, 'frames_with_candidates': 0}
    result = {'family_evidence': None, 'review_family_evidence': None, 'sightings': None, 'check': check}
    if len(indices) != len(paths) or len(set(indices)) != len(indices) or not indices:
        return result
    with store.db() as c:
        if event['owner_id'] is None or not c.execute(
            'SELECT 1 FROM devices WHERE device=? AND owner_id=?', (event['device'],event['owner_id'])
        ).fetchone():
            check['status'] = 'camera_unregistered'
            return result
        if not available():
            return result
        samples = templates(c, event['owner_id'])
    if not samples:
        check['status'] = 'not_enrolled'
        return result

    observations = []
    appearances = Counter()
    native_appearances = Counter()
    all_accounted = len(indices) == expected
    fallback_frames = []
    for index, path in zip(indices, paths):
        try:
            faces = extract(cv2.imread(str(path)))
        except (FaceError, cv2.error) as error:
            logging.warning('Face recognition could not process frame %s (%s)', index, type(error).__name__)
            all_accounted = False
            continue
        check['frames_checked'] += 1
        check['frames_with_faces'] += int(bool(faces))
        check['frames_with_usable_faces'] += int(any(f['feature'] is not None for f in faces))
        identities = [match(face['feature'], samples) for face in faces]
        # Two apparent faces matching the same member in one photo cannot give independent evidence.
        counts = Counter(identity['member_id'] for identity in identities if identity is not None)
        matches = [identity for identity in identities if identity and counts[identity['member_id']] == 1]
        if matches:
            check['frames_with_candidates'] += 1
            appearances.update(identity['member_id'] for identity in matches)
            observations.append({'frame_index': index, 'matches': matches})
        if all_accounted:
            all_accounted = _accounts_for_people(detect_people(path), faces, identities, allow_fallback=True)
            if all_accounted:
                if any(f.get('fallback_scale') for f in faces):
                    fallback_frames.append(index)
                else:
                    native_appearances.update(m['member_id'] for m in identities)

    repeated = {member for member, count in appearances.items() if count >= 2}
    if not repeated:
        if appearances:
            check['status'] = 'insufficient_frames'
        elif check['frames_with_usable_faces']:
            check['status'] = 'no_match'
        elif check['frames_with_faces']:
            check['status'] = 'no_clear_face'
        elif check['frames_checked']:
            check['status'] = 'no_face'
        return result
    sightings = []
    for observation in observations:
        matches = [m for m in observation['matches'] if m['member_id'] in repeated]
        if matches:
            sightings.append({'frame_index': observation['frame_index'], 'matches': matches})
    evidence = {'model_version': MODEL_VERSION, 'frames': sightings, 'checked_frames': indices}
    check['status'] = 'confirmed'
    result['sightings'] = evidence
    # A second-scale detection can corroborate a review-only visit, but every person
    # still needs independent matches in two full-scale frames and a unique body box.
    if all_accounted and all(native_appearances[member] >= 2 for member in appearances):
        if fallback_frames:
            result['review_family_evidence'] = {**evidence, 'coverage_scope': REVIEW_ONLY_SCOPE,
                                                'fallback_frame_indices': fallback_frames}
        else:
            result['family_evidence'] = evidence
            result['review_family_evidence'] = evidence
    return result


def inspect_event(event, frames, paths, detect_people):
    return inspect_visit(event, frames, paths, detect_people)['family_evidence']


def _verify(c, event, frames, evidence, *, whole_visit):
    indices = [f['photo_index'] for f in frames]
    if (not isinstance(evidence, dict) or evidence.get('model_version') != MODEL_VERSION
            or evidence.get('checked_frames') != indices or len(set(indices)) != len(indices)
            or not isinstance(evidence.get('frames'), list)):
        return []
    if whole_visit and 'expected_frames' in event.keys() and len(indices) != event['expected_frames']:
        return []
    if not c.execute('SELECT 1 FROM devices WHERE device=? AND owner_id=?',
                     (event['device'], event['owner_id'])).fetchone():
        return []
    samples = {s['id']: s for s in templates(c, event['owner_id'])}
    seen_frames = set()
    members = {}
    for observation in evidence['frames']:
        if not isinstance(observation, dict):
            return []
        index = observation.get('frame_index')
        matches = observation.get('matches')
        if (type(index) is not int or index not in indices or index in seen_frames
                or not isinstance(matches, list) or not matches):
            return []
        seen_frames.add(index)
        seen_members = set()
        for identity in matches:
            if not isinstance(identity, dict) or not isinstance(identity.get('member_id'), str):
                return []
            member = identity['member_id']
            if member in seen_members:
                return []
            seen_members.add(member)
            sample_id, score = identity.get('sample_id'), identity.get('score')
            sample = samples.get(sample_id) if isinstance(sample_id, str) else None
            if (sample is None or sample['member_id'] != member or type(score) not in (int, float)
                    or not math.isfinite(score) or not MATCH_THRESHOLD <= score <= 1.00001):
                if whole_visit:
                    return []
                continue
            entry = members.setdefault(member, {'member_id': member, 'display_name': sample['display_name'],
                                                'frame_indices': []})
            entry['frame_indices'].append(index)
    repeated = [entry for entry in members.values() if len(entry['frame_indices']) >= 2]
    if whole_visit and len(repeated) != len(members):
        return []
    return repeated


def verified_sightings(c, event, frames, sightings):
    """Recheck ownership, current enrollment and distinct frames inside the write transaction."""
    return _verify(c, event, frames, sightings, whole_visit=False)


def valid_evidence(c, event, frames, evidence):
    return (isinstance(evidence,dict) and evidence.get('coverage_scope') is None
            and bool(_verify(c, event, frames, evidence, whole_visit=True)))


def valid_review_evidence(c, event, frames, evidence):
    """Check the current enrollment and full-scale corroboration for a review decision."""
    if not isinstance(evidence,dict) or evidence.get('coverage_scope') != REVIEW_ONLY_SCOPE:
        return valid_evidence(c, event, frames, evidence)
    members = _verify(c, event, frames, evidence, whole_visit=True)
    fallback = evidence.get('fallback_frame_indices')
    matched = {index for member in members for index in member['frame_indices']}
    if (not isinstance(fallback,list) or not fallback
            or any(type(i) is not int or i not in matched for i in fallback)
            or len(set(fallback)) != len(fallback)):
        return False
    return all(len(set(member['frame_indices']).difference(fallback)) >= 2 for member in members)
