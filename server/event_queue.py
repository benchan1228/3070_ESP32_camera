"""Transactional, whole-event queue layered over unchanged legacy frame jobs."""
import hashlib
import json
import logging
import math
import os
import time
from datetime import datetime

import store


class EventConflict(ValueError):
    """An upload or result conflicts with an event's frozen metadata/state."""


def schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
        device TEXT NOT NULL, event TEXT NOT NULL, owner_id INTEGER,
        expected_frames INTEGER NOT NULL, received TEXT NOT NULL,
        deadline REAL NOT NULL, state TEXT NOT NULL DEFAULT 'collecting',
        report TEXT, error TEXT, UNIQUE(device,event))''')
    connection.execute('CREATE INDEX IF NOT EXISTS events_state_seq ON events(state,seq)')
    connection.execute('CREATE INDEX IF NOT EXISTS events_owner_state ON events(owner_id,state,seq)')


def event_id(device, event):
    return hashlib.sha256(json.dumps(['event', device, event]).encode()).hexdigest()


def _collection_timing():
    # Allow the camera's bounded 60-second upload/retry cycle to make progress.
    wait = float(os.environ.get('EVENT_WAIT_SECONDS', '75'))
    if not math.isfinite(wait) or wait <= 0:
        raise ValueError('EVENT_WAIT_SECONDS must be finite and positive.')
    maximum = float(os.environ.get('EVENT_MAX_WAIT_SECONDS', str(max(300, wait))))
    if not math.isfinite(maximum) or maximum < wait:
        raise ValueError('EVENT_MAX_WAIT_SECONDS must be finite and at least EVENT_WAIT_SECONDS.')
    return wait, maximum


def _received_seconds(value):
    # Both values come from server receipt time, never a device-supplied clock.
    received = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if received.utcoffset() is None:
        raise ValueError('Receipt time must include a timezone.')
    return received.timestamp()


def ensure_event(connection, device, event, owner_id, expected_frames=5):
    if type(expected_frames) is not int or not 1 <= expected_frames <= 5:
        raise EventConflict('Expected photos must be an integer from 1 to 5.')
    if connection.execute('SELECT 1 FROM jobs WHERE device=? AND event=? AND event_key IS NULL LIMIT 1',
                          (device, event)).fetchone() is not None:
        raise EventConflict('Historical single-frame jobs use this event ID; start a new event ID.')
    row = connection.execute('SELECT * FROM events WHERE device=? AND event=?', (device, event)).fetchone()
    if row is not None:
        if row['owner_id'] != owner_id or row['expected_frames'] != expected_frames:
            raise EventConflict('Event owner and expected photos cannot change; use a new event ID.')
        if row['state'] != 'collecting':
            raise EventConflict('Event is closed to new frames.')
        if time.time() >= row['deadline']:
            raise EventConflict('Event collection deadline has passed.')
        return dict(row)
    wait, _ = _collection_timing()
    key = event_id(device, event)
    connection.execute('''INSERT INTO events
        (id,device,event,owner_id,expected_frames,received,deadline,state)
        VALUES(?,?,?,?,?,?,?,?)''',
        (key, device, event, owner_id, expected_frames, store.now(), time.time() + wait, 'collecting'))
    return dict(connection.execute('SELECT * FROM events WHERE id=?', (key,)).fetchone())


def frames_for(connection, event_key):
    return [dict(row) for row in connection.execute(
        'SELECT * FROM jobs WHERE event_key=? ORDER BY photo_index,seq', (event_key,))]


def _missing(event, frames):
    available = {frame['photo_index'] for frame in frames}
    return [index for index in range(1, event['expected_frames'] + 1) if index not in available]


def register_frame(connection, event_key):
    row = connection.execute('SELECT * FROM events WHERE id=?', (event_key,)).fetchone()
    if row is None or row['state'] != 'collecting':
        raise EventConflict('Event is closed to new frames.')
    if time.time() >= row['deadline']:
        raise EventConflict('Event collection deadline has passed.')
    frames = frames_for(connection, event_key)
    indices = [frame['photo_index'] for frame in frames]
    if any(type(index) is not int or not 1 <= index <= row['expected_frames'] for index in indices):
        raise EventConflict('Frame index exceeds the configured event size.')
    if len(set(indices)) != len(indices):
        raise EventConflict('An event cannot contain duplicate frame indices.')
    if any(frame['owner_id'] != row['owner_id'] or frame['device'] != row['device'] or
           frame['event'] != row['event'] for frame in frames):
        raise EventConflict('Frame metadata does not match the event.')
    state = 'queued' if not _missing(row, frames) else 'collecting'
    deadline = row['deadline']
    if state == 'collecting' and frames:
        wait, maximum = _collection_timing()
        try:
            started = _received_seconds(row['received'])
            latest = max(_received_seconds(frame['received']) for frame in frames)
        except (ValueError, TypeError, AttributeError, OverflowError):
            # Legacy malformed timestamps retain their existing deadline.
            pass
        else:
            # Re-registering identical frames cannot extend their receipt time.
            # Keep an absolute cap even while new unique frames keep arriving.
            deadline = min(started + maximum, max(deadline, latest + wait))
    connection.execute('UPDATE events SET state=?,deadline=? WHERE id=?', (state, deadline, event_key))
    connection.execute('UPDATE jobs SET state=? WHERE event_key=?', (state, event_key))
    return state


def _evidence(indices, frames):
    if indices is None:
        return []
    available = {frame['photo_index'] for frame in frames}
    if not isinstance(indices, list) or any(type(index) is not int or index not in available for index in indices):
        raise ValueError('Evidence frame indices must be a list of available integer indices.')
    if len(set(indices)) != len(indices):
        raise ValueError('Evidence frame indices must be unique.')
    return list(indices)


def build_report(event, frames, verdict, description, activity_type=None,
                 evidence_frame_indices=None, review_source=None):
    activity_type = store.normalize_activity_type(verdict, activity_type)
    if not isinstance(description, str) or not description.strip():
        raise ValueError('Assessment description must be a non-empty string.')
    frames = sorted(frames, key=lambda frame: frame['photo_index'])
    evidence = _evidence(evidence_frame_indices, frames)
    missing = _missing(event, frames)
    public = verdict == 'suspicious'
    details = []
    for frame in frames:
        url = ('/photos/' + frame['id'] + '.jpg') if public else (
            '/api/review/' + event['id'] + '/photo?frame_index=' + str(frame['photo_index']))
        details.append({'id': frame['id'], 'photo_index': frame['photo_index'],
                        'captured_at': frame.get('captured_at'), 'received_at': frame['received'],
                        'photo_url': url})
    representative = next((frame for frame in details if evidence and frame['photo_index'] == evidence[0]),
                          details[0] if details else None)
    analyzed_at = store.now()
    report = {'id': event['id'], 'report_id': event['id'], 'status': verdict,
              'analysis_status': 'review' if verdict == 'uncertain' else 'completed',
              'description': description[:4000], 'timestamp': event['received'],
              'detected_at': event['received'], 'analyzed_at': analyzed_at,
              'device_id': event['device'], 'event_id': event['event'],
              'expected_frames': event['expected_frames'], 'frame_count': len(frames),
              'input_complete': not missing, 'missing_indices': missing,
              'evidence_frame_indices': evidence, 'frames': details,
              'photo_name': representative['id'] + '.jpg' if representative else None,
              'photo_url': representative['photo_url'] if representative else None}
    if activity_type is not None:
        report['activity_type'] = activity_type
    if review_source is not None:
        report['review_source'] = review_source
        report['reviewed_at'] = analyzed_at
    return report


def _set_state(connection, key, state, report=None, error=None):
    serialized = json.dumps(report) if report is not None else None
    connection.execute('UPDATE events SET state=?,report=?,error=? WHERE id=?', (state, serialized, error, key))
    # The aggregate report belongs only to events; individual frame jobs stay addressable.
    connection.execute('UPDATE jobs SET state=?,report=NULL,error=? WHERE event_key=?', (state, error, key))


def seal_event(connection, event_key, *, expired_at=None):
    """Queue the available original indices once. Caller owns the transaction."""
    changed = connection.execute(
        """UPDATE events SET state='queued' WHERE id=? AND state='collecting'
           AND (? IS NULL OR deadline<=?)""", (event_key, expired_at, expired_at)).rowcount
    if changed:
        connection.execute("UPDATE jobs SET state='queued' WHERE event_key=?", (event_key,))
    return bool(changed)


def expire_events(connection=None):
    if connection is None:
        with store.db() as own_connection:
            own_connection.execute('BEGIN IMMEDIATE')
            return expire_events(own_connection)
    # Supplied connections are transaction-owned by callers, including legacy API DBs.
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone() is None:
        return 0
    cutoff = time.time()
    expired = connection.execute("SELECT * FROM events WHERE state='collecting' AND deadline<=? ORDER BY seq",
                                 (cutoff,)).fetchall()
    return sum(seal_event(connection, row['id'], expired_at=cutoff) for row in expired)


def claim_event():
    expire_events()
    with store.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute("SELECT * FROM events WHERE state='queued' ORDER BY seq LIMIT 1").fetchone()
        if row is None:
            return None
        key = row['id']
        event = dict(row)
        frames = frames_for(connection, key)
        if not frames:
            error = 'No frames were received for this event. Manual review required.'
            _set_state(connection, key, 'review', build_report(event, frames, 'uncertain', error), error)
            return None
        _set_state(connection, key, 'processing')
        event['state'], event['report'], event['error'] = 'processing', None, None
        return event, frames_for(connection, key)


def _require_files(frames):
    for frame in frames:
        name = frame['id'] + '.jpg'
        if not (store.INCOMING / name).is_file() and not (store.PHOTOS / name).is_file():
            raise FileNotFoundError('Event frame ' + str(frame['photo_index']) + ' is missing. Retry/keep is unavailable.')


def _retain_frames(frames):
    _require_files(frames)
    for frame in frames:
        source, target = store.INCOMING / (frame['id'] + '.jpg'), store.PHOTOS / (frame['id'] + '.jpg')
        if source.is_file():
            source.replace(target)
        if not target.is_file():
            raise FileNotFoundError('Retained event photo is missing.')


def _delete_frames(frames):
    # Called only after the discard transaction has committed; recover() repeats cleanup.
    for frame in frames:
        for folder in (store.INCOMING, store.PHOTOS):
            (folder / (frame['id'] + '.jpg')).unlink(missing_ok=True)


def _record_sightings(connection,event,frames,report,sightings,face_check):
    if face_check:
        report['family_check']=dict(face_check)
    if sightings:
        from server_faces import verified_sightings
        try:
            members=verified_sightings(connection,event,frames,sightings)
            if members:
                report['family_members']=members
        except Exception:
            logging.exception('Could not verify face sightings; continuing with the original assessment')
        if face_check and face_check.get('status')=='confirmed' and not report.get('family_members'):
            report['family_check']['status']='no_match'


def _family_photo_links(report, key):
    for frame in report['frames']:
        frame['photo_url']=f"/api/family/events/{key}/photo?frame_index={frame['photo_index']}"
    report['photo_url']=next((frame['photo_url'] for frame in report['frames']
                              if frame['id']+'.jpg'==report['photo_name']),None)


def _resolved_family_description(report):
    report['assessment_description']=report['description']
    report.update(status='exempted',analysis_status='completed',
                  description='Only enrolled family members were recognised in this visit. No alarm.')


def finish_event(event, frames, verdict, description, activity_type=None, evidence_frame_indices=None,
                 actor_assessment=None, tracks=None, family_evidence=None, sightings=None, face_check=None,
                 visual_review=False):
    key = event['id']
    with store.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT * FROM events WHERE id=?', (key,)).fetchone()
        if row is None or row['state'] != 'processing':
            raise EventConflict('Event is no longer processing; refusing a stale result.')
        event, frames = dict(row), frames_for(connection, key)
        missing = _missing(event, frames)
        if not frames:
            raise EventConflict('No frames are available for assessment.')
        if missing:
            description = (f"Assessed {len(frames)} of {event['expected_frames']} photos. Missing frames "
                           + ', '.join(map(str, missing)) + '. ' + description)
        report = build_report(event, frames, verdict, description, activity_type, evidence_frame_indices)
        _record_sightings(connection,event,frames,report,sightings,face_check)
        from alarm_policy import decide_in_transaction
        decision=decide_in_transaction(connection,event,frames,verdict,evidence_frame_indices,actor_assessment,tracks,
                                       family_evidence=family_evidence, partial=bool(missing),
                                       activity_type=report.get('activity_type'))
        report['model_verdict']=verdict
        report['alarm_decision']=decision
        if visual_review and verdict=='uncertain':
            report['review_reason']='inconclusive_visual'
        state = {'alert':'suspicious','no_alert':'discarded','review':'review','exempted':'exempted'}[decision['decision']]
        if state=='suspicious':
            report['status']='suspicious'
            report['activity_type']=store.normalize_activity_type('suspicious',activity_type)
            for item in report['frames']:item['photo_url']='/photos/'+item['id']+'.jpg'
            report['photo_url']='/photos/'+report['photo_name'] if report['photo_name'] else None
        if state=='review':
            report['status']='uncertain'; report['analysis_status']='review'
            if verdict=='suspicious':
                # An incomplete alert without localized evidence remains private.
                report.pop('activity_type',None)
                for item in report['frames']:
                    item['photo_url']=f"/api/review/{key}/photo?frame_index={item['photo_index']}"
                representative=next((f for f in report['frames'] if f['id']+'.jpg'==report['photo_name']),None)
                report['photo_url']=representative['photo_url'] if representative else None
        if state=='exempted':
            report['status']='exempted'
            if verdict=='uncertain':
                _resolved_family_description(report)
        family_photos = state == 'exempted' or (state == 'discarded' and bool(report.get('family_members')))
        if family_photos:
            _family_photo_links(report,key)
        if state == 'suspicious' or family_photos:
            _retain_frames(frames)
        _set_state(connection, key, state, report, description[:4000] if state == 'review' else None)
        if state == 'suspicious':
            from push_events import enqueue_event
            enqueue_event(connection, key)
    if state == 'discarded' and not family_photos:
        _delete_frames(frames)
    return report


def resolve_verified_family_review(event_key, *, expected_report, family_evidence, verified_legacy_visual_check=False):
    """Reconcile one still-pending visual review after a fresh whole-burst family inspection."""
    from alarm_policy import decide_in_transaction
    from behavior_safety import KNIFE_REVIEW_MESSAGE
    with store.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row=connection.execute('SELECT * FROM events WHERE id=?',(event_key,)).fetchone()
        if row is None or row['state']!='review' or not expected_report or row['report']!=expected_report:
            raise EventConflict('The event changed after inspection or is no longer awaiting review.')
        report=json.loads(row['report'])
        previous=report.get('alarm_decision') or {}
        # Old reports do not distinguish invalid inference output from a completed but
        # inconclusive inspection. The caller must corroborate the latter independently.
        legacy=(verified_legacy_visual_check and report.get('review_reason') is None
                and report.get('description')==row['error']==KNIFE_REVIEW_MESSAGE
                and report.get('evidence_frame_indices')==[])
        if (report.get('review_reason')!='inconclusive_visual' and not legacy
                or report.get('model_verdict')!='uncertain' or previous.get('decision')!='review'
                or previous.get('family_exemption_blocked') or report.get('review_source')=='human'
                or report.get('activity_type') or report.get('media_deleted') or not report.get('input_complete')):
            raise EventConflict('This event is not an eligible, complete AI visual review.')
        event,frames=dict(row),frames_for(connection,event_key)
        if _missing(event,frames) or not family_evidence:
            raise EventConflict('Complete, current family evidence is required.')
        evidence=report['evidence_frame_indices']
        decision=decide_in_transaction(connection,event,frames,'uncertain',evidence,family_evidence=family_evidence)
        if decision['decision']!='exempted':
            raise EventConflict('The whole-burst family evidence is no longer valid.')
        from server_faces import verified_sightings
        members=verified_sightings(connection,event,frames,family_evidence)
        if not members:
            raise EventConflict('No currently enrolled member was confirmed.')
        report.update(alarm_decision=decision,family_members=members,review_reason='inconclusive_visual',
                      resolved_at=store.now())
        _resolved_family_description(report)
        _family_photo_links(report,event_key)
        _retain_frames(frames)
        _set_state(connection,event_key,'exempted',report)
    return report


def fail_event(event_key, error, *, sightings=None, face_check=None):
    with store.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT * FROM events WHERE id=?', (event_key,)).fetchone()
        if row is None or row['state'] != 'processing':
            return
        error = str(error)[:4000] or 'Event analysis failed; manual review required.'
        frames=frames_for(connection,event_key)
        report = build_report(dict(row),frames,'uncertain',error)
        _record_sightings(connection,dict(row),frames,report,sightings,face_check)
        from alarm_policy import decide_in_transaction
        report['model_verdict']='uncertain'
        report['alarm_decision']=decide_in_transaction(connection,dict(row),frames,'uncertain',[])
        _set_state(connection, event_key, 'review', report, error)


def recover_events(connection):
    for row in connection.execute("SELECT id FROM events WHERE state='processing'").fetchall():
        _set_state(connection, row['id'], 'queued')


def decide_event(event_key, action, description, owner_id=None):
    from manual_review import ReviewConflict
    if action not in ('keep', 'dismiss', 'retry'):
        raise ValueError('Unknown review action.')
    with store.db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT * FROM events WHERE id=?', (event_key,)).fetchone()
        if owner_id is not None and (row is None or row['owner_id'] != owner_id):
            raise FileNotFoundError('Event not found.')
        if row is None or row['state'] != 'review':
            raise ReviewConflict('This event is no longer awaiting review. Refresh the list.')
        event, frames = dict(row), frames_for(connection, event_key)
        if action == 'retry' and not frames:
            raise ReviewConflict('There are no received photos to analyze.')
        if action != 'dismiss':
            _require_files(frames)
        report = None if action == 'retry' else build_report(
            event, frames, 'suspicious' if action == 'keep' else 'normal', description, review_source='human')
        state = {'keep': 'suspicious', 'dismiss': 'discarded', 'retry': 'queued'}[action]
        if report is not None:
            previous = json.loads(event['report']) if event['report'] else {}
            for field in ('family_members','family_check'):
                if field in previous:
                    report[field] = previous[field]
            from alarm_policy import decide_in_transaction
            # Human keep has no validated actor attribution. It conservatively alerts.
            decision=decide_in_transaction(connection,event,frames,'suspicious' if action=='keep' else 'normal',[])
            report['alarm_decision']=decision
            report['model_verdict']='suspicious' if action=='keep' else 'normal'
        connection.execute('CREATE TABLE IF NOT EXISTS manual_decisions (seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, action TEXT, description TEXT, reviewed_at TEXT, original_error TEXT)')
        connection.execute('INSERT INTO manual_decisions(job_id,action,description,reviewed_at,original_error) VALUES(?,?,?,?,?)',
                           (event_key, action, description, store.now(), event['error']))
        if action == 'keep':
            _retain_frames(frames)
        _set_state(connection, event_key, state, report)
        if action == 'keep':
            from push_events import enqueue_event
            enqueue_event(connection, event_key)
    if action == 'dismiss':
        _delete_frames(frames)
    return {'accepted': True, 'state': state, 'job_id': event_key}
