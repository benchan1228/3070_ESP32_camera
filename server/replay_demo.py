"""Replay one verified archived JPEG through the running worker from the AutoDL terminal."""

import argparse
import hashlib
import json
import re
import secrets
import sqlite3
import sys
import time
from contextlib import closing, contextmanager

import store
from demo_examples import find_examples, matches_upload
from event_queue import ensure_event, event_id, register_frame


def say(message):
    print(message, flush=True)


@contextmanager
def database():
    uri = (store.DATA/'queue.sqlite3').resolve().as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as c, c:
        c.row_factory = sqlite3.Row
        yield c


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS demo_replays (
        run_id TEXT PRIMARY KEY, device TEXT UNIQUE NOT NULL, event_key TEXT UNIQUE NOT NULL,
        frame_id TEXT UNIQUE NOT NULL, digest TEXT NOT NULL, token_digest TEXT NOT NULL)''')


def identifiers(run_id):
    if not re.fullmatch('[a-f0-9]{24}', run_id):
        raise ValueError('Invalid replay identifier.')
    device, event = 'demo-replay-' + run_id, 'archived-' + run_id
    frame_id = hashlib.sha256(json.dumps([device, event, '1']).encode()).hexdigest()
    return device, event, event_id(device, event), frame_id


def enqueue(example):
    run_id = secrets.token_hex(12)
    device, event, key, new_frame = identifiers(run_id)
    # There is no physical device and no usable credential for this camera.
    token_digest = secrets.token_hex(32)
    with database() as c:
        source = c.execute('SELECT digest FROM jobs WHERE id=? AND event_key=? AND state=?',
                           (example['photo_id'], example['id'], 'suspicious')).fetchone()
    if not source:
        raise ValueError('The original photo is no longer in the report.')
    data = (store.PHOTOS/(example['photo_id'] + '.jpg')).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != source['digest']:
        raise ValueError('The original photo changed; stopping the replay.')

    # Commit the private marker first. Cleanup can identify the ownerless
    # camera and its files even if Python stops halfway through queueing.
    with database() as c:
        c.execute('BEGIN IMMEDIATE')
        schema(c)
        c.execute('INSERT INTO devices(device,owner_id,token_digest) VALUES(?,NULL,?)', (device, token_digest))
        c.execute('INSERT INTO demo_replays VALUES(?,?,?,?,?,?)', (run_id,device,key,new_frame,digest,token_digest))
    with database() as c:
        c.execute('BEGIN IMMEDIATE')
        row = ensure_event(c, device, event, None, expected_frames=1)
        if row['id'] != key:
            raise ValueError('Unexpected replay event identifier.')
        with (store.INCOMING/(new_frame + '.jpg')).open('xb') as out:
            out.write(data)
        c.execute('''INSERT INTO jobs(id,digest,device,event,photo_index,night,received,state,owner_id,event_key)
                     VALUES(?,?,?,?,1,0,?,'collecting',NULL,?)''', (new_frame,digest,device,event,store.now(),key))
        register_frame(c,key)
    return run_id


def cleanup(run_id):
    device, event, key, frame = identifiers(run_id)
    with database() as c:
        c.execute('BEGIN IMMEDIATE')
        marker = c.execute('SELECT * FROM demo_replays WHERE run_id=?', (run_id,)).fetchone()
        if not marker:
            return True
        camera = c.execute('SELECT * FROM devices WHERE device=?', (device,)).fetchone()
        if ((marker['device'],marker['event_key'],marker['frame_id']) != (device,key,frame) or
                not camera or camera['owner_id'] is not None or camera['token_digest'] != marker['token_digest']):
            raise ValueError('Replay camera data changed; leaving the rows intact.')
        events = c.execute('SELECT * FROM events WHERE device=? OR id=?', (device,key)).fetchall()
        jobs = c.execute('SELECT * FROM jobs WHERE device=? OR event_key=? OR id=?', (device,key,frame)).fetchall()
        if (len(events)>1 or len(jobs)>1 or any(r['owner_id'] is not None or
                r['event']!=event or r['device']!=device for r in [*events,*jobs]) or
                any(r['id']!=key or r['expected_frames']!=1 for r in events) or
                any(r['id']!=frame or r['event_key']!=key or r['digest']!=marker['digest'] for r in jobs)):
            raise ValueError('Replay data changed; leaving the rows intact.')
        if any(r['state']=='processing' for r in [*events,*jobs]):
            return False
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'push_events' in tables and c.execute('SELECT 1 FROM push_events WHERE id IN (?,?)', (key,frame)).fetchone():
            raise ValueError('Unexpected alert record; refusing cleanup.')
        files = [p/(frame+'.jpg') for p in (store.INCOMING,store.PHOTOS)]
        for path in files:
            if path.is_symlink() or (path.exists() and not matches_upload(path,marker['digest']) and path.exists()):
                raise ValueError('The replay file changed; leaving it intact.')
        # A worker cannot claim a queued row while we hold BEGIN IMMEDIATE.
        for path in files:
            path.unlink(missing_ok=True)
        if 'alarm_decisions' in tables:
            c.execute('DELETE FROM alarm_decisions WHERE event_key=?', (key,))
        c.execute('DELETE FROM jobs WHERE id=? AND event_key=? AND owner_id IS NULL', (frame,key))
        c.execute('DELETE FROM events WHERE id=? AND device=? AND owner_id IS NULL', (key,device))
        c.execute('DELETE FROM devices WHERE device=? AND owner_id IS NULL AND token_digest=?', (device,marker['token_digest']))
        c.execute('DELETE FROM demo_replays WHERE run_id=?', (run_id,))
    return True


def tidy():
    with database() as c:
        schema(c)
        runs = [r[0] for r in c.execute('SELECT run_id FROM demo_replays')]
    return all(cleanup(run) for run in runs)


def wait_for_result(run_id, timeout):
    key = identifiers(run_id)[2]
    deadline = time.monotonic() + timeout
    prior = None
    while time.monotonic() < deadline:
        with database() as c:
            event = c.execute('SELECT state,report FROM events WHERE id=? AND owner_id IS NULL', (key,)).fetchone()
        if not event:
            raise ValueError('Private replay is no longer available.')
        state = event['state']
        if state != prior:
            say('Worker: '+state)
            prior = state
        if event['report']:
            report = json.loads(event['report'])
            say('Fresh worker verdict: '+str(report.get('model_verdict', state)))
            say(str(report.get('description','No description returned.')))
            return
        time.sleep(0.5)
    raise TimeoutError('Timed out waiting for worker.py. Check the worker terminal.')


def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--example', type=int, choices=(1,2,3), default=1, help='Position in the demo_examples.py list.')
    parser.add_argument('--cleanup', action='store_true', help='Remove completed or queued private replays from an interrupted run.')
    parser.add_argument('--wait', type=int, default=180, help='Worker wait in seconds (10–600).')
    args = parser.parse_args()
    if not 10 <= args.wait <= 600:
        parser.error('--wait must be between 10 and 600 seconds.')
    if not (store.DATA/'queue.sqlite3').is_file():
        parser.error('The dashboard database was not found. Run this on the dashboard server.')
    with (store.DATA/'demo-replay.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1,'A replay is already running in another terminal.\n')
        if not tidy():
            parser.exit(1,'A previous replay is still processing. Run this command again after it finishes.\n')
        if args.cleanup:
            say('Private replay cleanup complete.')
            return
        examples = find_examples(store.DATA)
        if len(examples) < args.example:
            parser.exit(1,'This verified example is unavailable. Run python demo_examples.py --image to see the list.\n')
        source = examples[args.example-1]
        say(f"Re-analyzing one archived photo from {source['received']} using the running worker.")
        try:
            run_id = enqueue(source)
            wait_for_result(run_id, args.wait)
        finally:
            if not tidy():
                say('The worker is still processing. After it finishes, run python replay_demo.py --cleanup.')


if __name__ == '__main__':
    try:
        main()
    except (ValueError,OSError,RuntimeError,sqlite3.Error) as error:
        sys.exit(str(error))
