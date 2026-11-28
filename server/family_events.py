"""Recognised visits and their owner-scoped photo links."""
import json
import os
from datetime import datetime,timezone,timedelta
from fastapi import HTTPException,Request,Query
from fastapi.responses import FileResponse
import store
from ownership import current_owner


def _photo_path(job_id):
    for directory in (store.PHOTOS, store.INCOMING):
        path = directory / (job_id + '.jpg')
        if path.is_file():
            return path
    return None


def _remove_media(c,event):
    report=json.loads(event['report'])
    report['media_deleted']=True;report['photo_cleanup_pending']=True;report['photo_url']=None
    for frame in report.get('frames',[]): frame['photo_url']=None
    c.execute('UPDATE events SET report=? WHERE id=?',(json.dumps(report),event['id']))
    return [r['id'] for r in c.execute('SELECT id FROM jobs WHERE event_key=? AND owner_id IS ?',
                                      (event['id'],event['owner_id']))]


def _purge_photos(events):
    if not events:
        return
    for keys in events.values():
        for key in keys:
            for directory in (store.INCOMING,store.PHOTOS):
                (directory/(key+'.jpg')).unlink(missing_ok=True)
    with store.db() as c:
        c.executemany("""UPDATE events SET report=json_remove(report,'$.photo_cleanup_pending')
                         WHERE id=? AND json_extract(report,'$.photo_cleanup_pending')=1""",
                      [(key,) for key in events])


def cleanup_exempted():
    try:days=int(os.environ.get('FAMILY_EXEMPTION_RETENTION_DAYS','7'))
    except ValueError:days=0
    cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat() if days>0 else None
    purge={}
    with store.db() as c:
        c.execute('BEGIN IMMEDIATE')
        for event in c.execute(f"""SELECT * FROM events WHERE (state='exempted' OR ({store.FAMILY_NO_ALERT_SQL}))
                AND ((received<? AND COALESCE(json_extract(report,'$.media_deleted'),0)=0)
                     OR json_extract(report,'$.photo_cleanup_pending')=1)""",(cutoff,)).fetchall():
            purge[event['id']]=_remove_media(c,event)
    _purge_photos(purge)


def _available_frames(c, event, report):
    if report.get('media_deleted'):
        return []
    by_index = {frame['photo_index']: frame for frame in report.get('frames',[]) if 'photo_index' in frame}
    available = []
    for job in c.execute('''SELECT id,photo_index,state FROM jobs WHERE event_key=? AND owner_id=?
                            ORDER BY photo_index''', (event['id'], event['owner_id'])):
        index = job['photo_index']
        if event['state'] == 'suspicious':
            if job['state'] != 'suspicious' or not (store.PHOTOS / (job['id'] + '.jpg')).is_file():
                continue
            url = f"/photos/{job['id']}.jpg"
        else:
            if _photo_path(job['id']) is None:
                continue
            route = '/api/review/' if event['state'] == 'review' else '/api/family/events/'
            url = f"{route}{event['id']}/photo?frame_index={index}"
        available.append({**by_index.get(index,{}), 'photo_index': index, 'photo_url': url})
    return available


def _visit_report(c, row):
    report=store.report_for(row)
    report.pop('photo_cleanup_pending',None)
    outcome=row['state']
    members=report.get('family_members',[])
    if outcome=='exempted' and not members:
        # Visits recorded before individual sightings were stored.
        evidence=report.get('alarm_decision',{}).get('family_evidence',{})
        previous={}
        for frame in evidence.get('frames',[]):
            for match in frame.get('matches',[]):
                member=previous.setdefault(match['member_id'],{
                    'member_id':match['member_id'],'display_name':match['display_name'],'frame_indices':[]})
                member['frame_indices'].append(frame['frame_index'])
        members=list(previous.values())
    if outcome!='exempted':
        report={key:report.get(key) for key in ('id','event_id','device_id','detected_at','timestamp','media_deleted')
                if key in report}
    if outcome in ('exempted','suspicious','review') or row['family_no_alert']:
        report['frames']=_available_frames(c, row, report)
        urls=[frame['photo_url'] for frame in report['frames']]
        if report.get('photo_url') not in urls:
            report['photo_url']=urls[0] if urls else None
    return {**report,'family_members':members,'family_outcome':outcome}


def install_family_events(app):
    @app.get('/api/family/events')
    def events(request:Request,limit:int=Query(50,ge=1,le=100)):
        owner=current_owner(request);cleanup_exempted()
        with store.db() as c:
            rows=c.execute(f'''SELECT *, ({store.FAMILY_NO_ALERT_SQL}) AS family_no_alert FROM events WHERE owner_id=? AND
                (state='exempted' OR (state IN ('suspicious','review','discarded')
                AND json_array_length(CASE WHEN json_valid(report) THEN report END,'$.family_members')>0))
                ORDER BY seq DESC LIMIT ?''',(owner,limit)).fetchall()
            recent=c.execute('''SELECT device,received,json_extract(report,'$.family_check') AS face_check
                FROM events WHERE owner_id=? AND
                json_type(CASE WHEN json_valid(report) THEN report END,'$.family_check')='object'
                ORDER BY seq DESC LIMIT 1''',(owner,)).fetchone()
            items=[_visit_report(c,row) for row in rows]
        latest_check=({**json.loads(recent['face_check']),'detected_at':recent['received'],'device_id':recent['device']}
                      if recent else None)
        return {'items':items,'latest_check':latest_check}

    @app.get('/api/family/events/{event_id}/photo')
    def photo(event_id:str,request:Request,frame_index:int=Query(...,ge=1,le=5)):
        owner=current_owner(request);cleanup_exempted()
        with store.db() as c:
            event=c.execute(f"""SELECT * FROM events WHERE id=? AND owner_id=?
                          AND (state='exempted' OR ({store.FAMILY_NO_ALERT_SQL}))""",(event_id,owner)).fetchone()
            if event is None or json.loads(event['report']).get('media_deleted'):raise HTTPException(404,'Private photo unavailable')
            frame=c.execute('SELECT id FROM jobs WHERE event_key=? AND owner_id=? AND photo_index=?',
                            (event_id,owner,frame_index)).fetchone()
        path=_photo_path(frame['id']) if frame else None
        if path is None:raise HTTPException(404,'Private photo unavailable')
        return FileResponse(path,media_type='image/jpeg',headers={'Cache-Control':'no-store'})

    @app.delete('/api/family/events/{event_id}')
    def delete(event_id:str,request:Request):
        owner=current_owner(request)
        with store.db() as c:
            c.execute('BEGIN IMMEDIATE')
            event=c.execute(f"""SELECT * FROM events WHERE id=? AND owner_id=?
                          AND (state='exempted' OR ({store.FAMILY_NO_ALERT_SQL}))""",(event_id,owner)).fetchone()
            if event is None:raise HTTPException(404,'Private event unavailable')
            keys=_remove_media(c,event)
        _purge_photos({event_id:keys})
        return {'deleted':True,'event_id':event_id}
