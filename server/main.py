import asyncio
import hashlib
import os
import re
import secrets
import json
import time
import cv2
import numpy as np
import uvicorn
from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from typing import Literal
from datetime import datetime
from urllib.parse import urlsplit
from manual_review import decide, ReviewConflict
from store import ROOT, INCOMING, PHOTOS, db, now, report_for
from ownership import current_owner, device_owner, install_ownership
from event_queue import ensure_event, register_frame, frames_for, expire_events, EventConflict
from event_audio import attach as attach_audio, metadata as audio_metadata, reconcile as reconcile_audio
from demo_alarm import latest as latest_demo_alarm
from behavior_safety import CONFLICT_REVIEW_MESSAGE, describes_personal_harm

app = FastAPI(title='Surveillance Dashboard')
UPLOAD_LOCK = asyncio.Lock()
UPLOAD_TOKEN = os.environ.get('UPLOAD_TOKEN', '')
MAX_PENDING = int(os.environ.get('MAX_PENDING', '200'))

MAX_JPEG_BYTES = 4 * 1024 * 1024
BURST_TYPE = 'application/vnd.ee3070.jpeg-burst'


def prepare_photos(device, event, indices, sizes, body):
    from identity_ingest import jpeg_dimensions
    frames = []
    offset = 0
    for index, size in zip(indices, sizes):
        data = memoryview(body)[offset:offset+size]
        # Inspect dimensions before allocating decoded pixels. Only five small
        # view objects refer to the received body; decoded images are released here.
        jpeg_dimensions(data)
        image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise HTTPException(422, 'Invalid JPEG')
        del image
        key = hashlib.sha256(json.dumps([device, event, str(index)]).encode()).hexdigest()
        frames.append((index, key, hashlib.sha256(data).hexdigest(), data))
        offset += size
    return frames


def save_photos(request, device, event, expected, frames, captured_at, batch):
    from event_queue import seal_event
    expire_events()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        owner = device_owner(request, device, c)
        prior = c.execute('SELECT * FROM events WHERE device=? AND event=?', (device,event)).fetchone()
        if prior:
            if prior['owner_id'] != owner or prior['expected_frames'] != expected:
                raise HTTPException(409, 'Camera owner or expected frame count changed')
            if c.execute('SELECT 1 FROM event_identity_protocol WHERE event_key=?',(prior['id'],)).fetchone():
                raise HTTPException(409, 'V2 event requires immutable image and identity upload')
            if batch:
                received = {r[0] for r in c.execute('SELECT photo_index FROM jobs WHERE event_key=?',(prior['id'],))}
                if not received.issubset({f[0] for f in frames}):
                    raise HTTPException(409,'Burst manifest omits an already received photo')
        missing = []
        old = None
        for frame in frames:
            index, key, digest, _ = frame
            old = c.execute('SELECT * FROM jobs WHERE id=?', (key,)).fetchone()
            if old is None:
                missing.append(frame)
            elif old['owner_id'] != owner or old['digest'] != digest or old['captured_at'] != captured_at:
                raise HTTPException(409, 'Event/index reused for different photo, owner or capture time')
            elif batch and (prior is None or old['event_key'] != prior['id']):
                raise HTTPException(409, 'Historical single-frame jobs cannot be combined into a burst')
        if not missing:
            if batch:
                seal_event(c, prior['id'])
            return old['event_key'], prior['state'] if prior else old['state'], True
        pending = c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('collecting','queued','processing','review')").fetchone()[0]
        if pending + len(missing) > MAX_PENDING:
            raise HTTPException(503, 'Analysis/review queue full; inspect worker and review folder')
        created_paths = []
        try:
            row = ensure_event(c,device,event,owner,expected_frames=expected)
            for index, key, digest, data in missing:
                path = INCOMING / (key + '.jpg')
                temp = path.with_suffix('.tmp')
                try:
                    with temp.open('wb') as f:
                        f.write(data)
                        f.flush()
                        os.fsync(f.fileno())
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
                created_paths.append(path)
                c.execute('''INSERT INTO jobs(id,digest,device,event,photo_index,night,received,owner_id,event_key,captured_at,state)
                             VALUES(?,?,?,?,?,?,?,?,?,?, 'collecting')''',
                          (key,digest,device,event,index,int(request.headers.get('x-night-capture')=='true'),
                           now(),owner,row['id'],captured_at))
            state = register_frame(c,row['id'])
            if batch:
                seal_event(c,row['id'])
            c.commit()
        except Exception as error:
            # Unwind only new files, under the same database writer lock.
            for path in created_paths:
                path.unlink(missing_ok=True)
            if isinstance(error, EventConflict):
                raise HTTPException(409, str(error)) from error
            raise
    return row['id'], state, False


@app.post('/api/device/upload', status_code=201)
async def upload(request: Request):
    content_type = request.headers.get('content-type','').split(';')[0].strip().lower()
    if content_type not in ('image/jpeg', BURST_TYPE):
        raise HTTPException(415, 'Send a JPEG or JPEG burst')
    device = request.headers.get('x-device-id','')
    event = request.headers.get('x-event-id','')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',device) or not re.fullmatch(r'[A-Za-z0-9_-]{1,48}',event):
        raise HTTPException(400,'Missing/invalid device or event ID')
    expected_header = request.headers.get('x-expected-photos','5')
    if expected_header not in ('1','2','3','4','5'):
        raise HTTPException(400,'Expected photos must be 1-5')
    expected = int(expected_header)
    batch = content_type == BURST_TYPE
    if batch:
        lengths = request.headers.get('x-frame-lengths','').split(',')
        if len(lengths) != expected or any(not re.fullmatch(r'0|[1-9][0-9]{0,6}',n) for n in lengths):
            raise HTTPException(400, 'Provide an ordered length for every expected photo')
        sizes = list(map(int,lengths))
        if any(n > MAX_JPEG_BYTES for n in sizes):
            raise HTTPException(413,'Maximum 4 MiB per photo')
        # A zero preserves an omitted capture's position in the five-shot burst.
        indices = [i for i,n in enumerate(sizes,1) if n]
        sizes = [n for n in sizes if n]
        if not sizes:
            raise HTTPException(400,'Burst contains no photos')
        limit = sum(sizes)
    else:
        index = request.headers.get('x-photo-index','')
        if index not in ('1','2','3','4','5') or int(index) > expected:
            raise HTTPException(400,'Invalid photo index')
        indices = [int(index)]
        limit = MAX_JPEG_BYTES
    captured_at = request.headers.get('x-captured-at')
    if captured_at is not None:
        try:
            if len(captured_at)>64:raise ValueError()
            captured=datetime.fromisoformat(captured_at.replace('Z','+00:00'))
            if captured.utcoffset() is None:raise ValueError()
            captured_at=captured.isoformat()
        except ValueError:
            raise HTTPException(400,'X-Captured-At must be an ISO 8601 timestamp with timezone')
    from audio_api import audio_db
    with (audio_db() if batch else db()) as c:
        device_owner(request,device,c)
        if batch:
            c.execute("""INSERT INTO audio_presence(device,owner_id,seen,ready,state)
                         SELECT device,owner_id,?,0,'uploading' FROM devices WHERE device=? AND owner_id IS NOT NULL
                         ON CONFLICT(device) DO UPDATE SET owner_id=excluded.owner_id, seen=excluded.seen,
                         ready=excluded.ready, state=excluded.state""",(time.time(),device))
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, 'Upload exceeds declared or maximum JPEG size')
        body.extend(chunk)
    if batch and len(body) != limit:
        raise HTTPException(422, 'Truncated burst')
    frames = await asyncio.to_thread(prepare_photos, device, event, indices, sizes if batch else [len(body)], body)
    async with UPLOAD_LOCK:
        event_key, state, duplicate = await asyncio.to_thread(save_photos, request, device, event, expected, frames, captured_at, batch)
    if batch:
        return Response(status_code=204, headers={'X-Burst-Received':event,'X-Event-Audio-Encoding':'deflate','Cache-Control':'no-store'})
    if 'return=minimal' in [p.strip() for p in request.headers.get('prefer','').lower().split(',')]:
        return Response(status_code=204, headers={'Preference-Applied':'return=minimal','Cache-Control':'no-store'})
    receipt = {'saved':True,'job_id':frames[0][1],'event_key':event_key,'analysis_status':state}
    if duplicate:
        receipt['duplicate']=True
    return receipt



@app.get('/')
def dashboard(request:Request):
    if request.state.user['role']=='admin': return RedirectResponse('/admin',303)
    return FileResponse(ROOT/'index.html')

@app.get('/review.js')
def review_script():
    return FileResponse(ROOT/'review.js',media_type='text/javascript')

@app.get('/api/device/status')
def device_status(request:Request):
    uid=current_owner(request)
    with db() as connection:
        row=connection.execute('SELECT * FROM jobs WHERE owner_id=? ORDER BY seq DESC LIMIT 1',(uid,)).fetchone()
        demo = latest_demo_alarm(connection, uid)
    return {'last_received':row['received'] if row else None,'device_id':row['device'] if row else None,
            'photo_index':row['photo_index'] if row else None,'night':bool(row['night']) if row else False,
            'classroom_demo':demo if demo['phase']=='delivered' else None}

def burst_summary(row):
    if row is None:
        return None
    burst = dict(row)
    try:
        report = json.loads(burst.pop('report') or '{}')
    except (ValueError, TypeError):
        report = {}
    if not isinstance(report, dict):
        report = {}
    state = burst['state']
    source = None
    verdict = report.get('model_verdict')
    if state in ('discarded', 'suspicious', 'exempted', 'review'):
        if report.get('review_source') == 'human':
            source = 'human'
        elif verdict in ('normal', 'suspicious'):
            source = 'worker'
        elif state == 'review':
            # Historical timeouts, failed inference and genuine uncertainty can
            # share the same stored verdict. Never display a raw review error.
            source = 'review'
    confirmed = source in ('worker', 'human')
    description = report.get('description')
    text = ' '.join(description.split())[:500] if confirmed and isinstance(description, str) else None
    conflict = False
    if isinstance(description, str):
        if source == 'worker' and state == 'discarded' and verdict == 'normal':
            conflict = describes_personal_harm(description)
        elif source == 'review' and state == 'review' and verdict == 'uncertain':
            conflict = description.startswith(CONFLICT_REVIEW_MESSAGE)
    timestamp = report.get('analyzed_at')
    burst.update(source=source, outcome=verdict if confirmed and verdict in ('normal','suspicious','uncertain') else None,
                 analyzed_at=timestamp if source and isinstance(timestamp, str) and len(timestamp)<=64 else None,
                 description=text or None, assessment_conflict=conflict)
    return burst


@app.get('/api/health')
def health(request:Request):
    if request.state.user['role']=='admin': return {'server':'running','role':'admin'}
    uid=current_owner(request)
    expire_events()
    with db() as connection:
        counts={r['state']:r['n'] for r in connection.execute('SELECT state,COUNT(*) n FROM jobs WHERE owner_id=? GROUP BY state',(uid,))}
        events={r['state']:r['n'] for r in connection.execute('SELECT state,COUNT(*) n FROM events WHERE owner_id=? GROUP BY state',(uid,))}
        legacy={r['state']:r['n'] for r in connection.execute('SELECT state,COUNT(*) n FROM jobs WHERE owner_id=? AND event_key IS NULL GROUP BY state',(uid,))}
        recent = connection.execute('''SELECT e.device,e.state,e.expected_frames,e.received,e.report,
            (SELECT count(*) FROM jobs j WHERE j.event_key=e.id) AS arrived
            FROM events e WHERE e.owner_id=? ORDER BY e.seq DESC LIMIT 1''', (uid,)).fetchone()
    from worker_status import worker_mode
    return {'server':'running','shared_dashboard':hasattr(request.app.state,'shared_owner_id'),'login_required':False,'jobs':counts,'events':events,'legacy_jobs':legacy,'upload_auth_enabled':bool(UPLOAD_TOKEN),
            'inference_mode':os.environ.get('AI_RUNTIME_MODE','gpu_required'),
            'worker_state':worker_mode(DATA), 'recent_burst':burst_summary(recent)}

def report_rows(connection,owner,before=9223372036854775807,limit=1):
    # Existing job sequence cursors remain valid; an event uses its first frame.
    return connection.execute('''SELECT * FROM (
        SELECT id,received,report,device,event,owner_id,seq AS sort_seq FROM jobs
        WHERE owner_id=? AND state='suspicious' AND event_key IS NULL
        UNION ALL
        SELECT e.id,e.received,e.report,e.device,e.event,e.owner_id,(SELECT MIN(j.seq) FROM jobs j WHERE j.event_key=e.id) AS sort_seq
        FROM events e WHERE e.owner_id=? AND e.state='suspicious'
        ) WHERE sort_seq<? ORDER BY sort_seq DESC LIMIT ?''',(owner,owner,before,limit)).fetchall()

@app.get('/api/analysis/latest')
def latest(request:Request):
    uid=current_owner(request)
    with db() as connection:
        rows=report_rows(connection,uid)
        row=rows[0] if rows else None
        return attach_audio(connection,report_for(row),row) if row else {'analysis_status':'pending','description':'No suspicious activity reports yet. Processing and review counts appear below.','timestamp':None}

@app.get('/api/analysis/history')
def history(request:Request,limit:int=Query(100,ge=1,le=100),before:int|None=Query(None,ge=1)):
    uid=current_owner(request)
    with db() as connection:
        rows=report_rows(connection,uid,before or 9223372036854775807,limit+1)
        return {'items':[attach_audio(connection,report_for(r),r) for r in rows[:limit]],'next_cursor':str(rows[limit-1]['sort_seq']) if len(rows)>limit else None}

@app.get('/api/photos')
def photos(request:Request):
    uid=current_owner(request)
    with db() as connection:
        rows=connection.execute("SELECT * FROM jobs WHERE state='suspicious' AND owner_id=? ORDER BY seq DESC",(uid,)).fetchall()
        return [{'name':r['id']+'.jpg','url':'/photos/'+r['id']+'.jpg',
                 'download_url':'/photos/'+r['id']+'.jpg?download=true','captured_at':r['received'],
                 'report_id':r['event_key'] or r['id'],
                 'audio':audio_metadata(connection,r['device'],r['event'],uid)} for r in rows]

@app.get('/photos/{name}')
def photo(name:str,request:Request,download:bool=False):
    uid=current_owner(request)
    if not re.fullmatch(r'[a-f0-9]{64}\.jpg',name):
        raise HTTPException(404)
    with db() as connection:
        row=connection.execute("SELECT id FROM jobs WHERE id=? AND state='suspicious' AND owner_id=?",(name[:-4],uid)).fetchone()
    if not row or not (PHOTOS/name).is_file():
        raise HTTPException(404)
    return FileResponse(PHOTOS/name,media_type='image/jpeg',filename=name if download else None)

class ReviewDecision(BaseModel):
    action: Literal['keep','dismiss','retry']
    description: str = Field(default='',max_length=2000)

def review_access(request):
    return current_owner(request)

@app.get('/api/review')
def review_list(request:Request):
    uid=review_access(request)
    expire_events()
    with db() as connection:
        rows=connection.execute("SELECT * FROM jobs WHERE state='review' AND owner_id=? AND event_key IS NULL ORDER BY seq DESC",(uid,)).fetchall()
        events=connection.execute("SELECT * FROM events WHERE state='review' AND owner_id=? ORDER BY seq DESC",(uid,)).fetchall()
        items=[]
        for event in events:
            frames=frames_for(connection,event['id'])
            present={f['photo_index'] for f in frames}
            missing=[i for i in range(1,event['expected_frames']+1) if i not in present]
            photos=[{'id':f['id'],'photo_index':f['photo_index'],'captured_at':f['captured_at'],
                     'received_at':f['received'],'photo_url':'/api/review/'+event['id']+'/photo?frame_index='+str(f['photo_index'])} for f in frames]
            report=report_for(event) or {}
            items.append({'id':event['id'],'event_id':event['event'],'received_at':event['received'],
                          'description':event['error'] or report.get('description') or 'AI could not complete analysis',
                          'device_id':event['device'],'frame_count':len(frames),'expected_frames':event['expected_frames'],
                          'input_complete':not missing,'missing_indices':missing,'frames':photos,
                          'evidence_frame_indices':report.get('evidence_frame_indices',[]),
                          'audio':audio_metadata(connection,event['device'],event['event'],uid),
                          'photo_url':photos[0]['photo_url'] if photos else None})
        items.extend([{'id':r['id'],'received_at':r['received'],'description':r['error'] or 'AI could not complete analysis',
                      'device_id':r['device'],'photo_index':r['photo_index'],
                      'audio':audio_metadata(connection,r['device'],r['event'],uid),
                      'photo_url':'/api/review/'+r['id']+'/photo'} for r in rows])
    return {'items':sorted(items,key=lambda r:r['received_at'],reverse=True)}

@app.get('/api/review/{job_id}/photo')
def review_photo(job_id:str,request:Request,frame_index:int|None=Query(None,ge=1,le=5)):
    uid=review_access(request)
    if not re.fullmatch(r'[a-f0-9]{64}',job_id): raise HTTPException(404)
    with db() as connection:
        event=connection.execute("SELECT id FROM events WHERE id=? AND state='review' AND owner_id=?",(job_id,uid)).fetchone()
        if event:
            row=connection.execute('SELECT id FROM jobs WHERE event_key=? AND owner_id=? AND (? IS NULL OR photo_index=?) ORDER BY photo_index LIMIT 1',
                                   (job_id,uid,frame_index,frame_index)).fetchone()
        else:
            row=connection.execute("SELECT id FROM jobs WHERE id=? AND state='review' AND owner_id=? AND event_key IS NULL",(job_id,uid)).fetchone()
    if not row: raise HTTPException(404,'Photo no longer awaiting review')
    job_id=row['id']
    path=INCOMING/(job_id+'.jpg')
    if not path.is_file(): path=PHOTOS/(job_id+'.jpg')
    if not path.is_file(): raise HTTPException(404,'Photo file is missing')
    return FileResponse(path,media_type='image/jpeg',headers={'Cache-Control':'no-store'})

@app.post('/api/review/{job_id}')
def review_decision(job_id:str,body:ReviewDecision,request:Request):
    uid=review_access(request)
    origin=request.headers.get('origin')
    if origin and urlsplit(origin).netloc!=request.headers.get('host'):
        raise HTTPException(403,'Use the dashboard on this server')
    if not re.fullmatch(r'[a-f0-9]{64}',job_id): raise HTTPException(404)
    description=body.description.strip()
    if body.action=='keep' and not description:
        raise HTTPException(422,'Add a description of what you observed')
    try:
        result=decide(job_id,body.action,description or ('Dismissed by reviewer' if body.action=='dismiss' else 'AI retry requested by reviewer'),owner_id=uid)
        reconcile_audio()
        return result
    except ReviewConflict as error: raise HTTPException(409,str(error))
    except FileNotFoundError as error: raise HTTPException(404,str(error))

from device_alarm_api import install_device_alarm_api
from store import db as alarm_db
install_device_alarm_api(app, alarm_db)

from user_auth import install_user_auth
from store import DATA
install_user_auth(app, ROOT, DATA)
install_ownership(app)
from push_dispatcher import install_dispatcher
from push_api import install_push_api
install_dispatcher(app)
install_push_api(app)

from audio_api import install_audio_api
install_audio_api(app)
from intercom_api import install_intercom_api
install_intercom_api(app)
from alarm_control import install_alarm_control
install_alarm_control(app)

from identity_ingest import install_identity_api
install_identity_api(app, UPLOAD_LOCK)
from member_api import install_member_api
from device_commands import install_device_commands
from family_events import install_family_events
install_member_api(app)
install_device_commands(app)
install_family_events(app)

if __name__=='__main__':
    uvicorn.run(app,host='0.0.0.0',port=8000)
