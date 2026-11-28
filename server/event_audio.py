"""Event-bound recording policy. No model or web framework dependencies."""
import hashlib
import time
from datetime import datetime

RETENTION = 7 * 86400
KEPT = frozenset(('suspicious', 'review'))
PENDING = frozenset(('collecting', 'queued', 'processing'))


def recording_key(device, event):
    return hashlib.sha256((device + '\0' + event).encode()).hexdigest()


def policy(c, device, event, owner):
    """Return keep/pending/delete and the photo event's timestamp (not upload time)."""
    row = c.execute('SELECT * FROM events WHERE device=? AND event=?', (device, event)).fetchone()
    if row is not None:
        if row['owner_id'] != owner:
            return 'delete', row['received']
        state = row['state']
        return ('keep' if state in KEPT else 'pending' if state in PENDING else 'delete'), row['received']
    rows = c.execute('SELECT state,owner_id,received FROM jobs WHERE device=? AND event=? ORDER BY seq',
                     (device, event)).fetchall()
    if not rows or any(r['owner_id'] != owner for r in rows):
        return 'delete', None
    if any(r['state'] in KEPT for r in rows):
        return 'keep', rows[0]['received']
    if any(r['state'] in PENDING for r in rows):
        return 'pending', rows[0]['received']
    # Historical firmware uploaded frames independently. Don't delete the audio
    # after a normal first frame while later frames are still arriving.
    dismissed = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_decisions'").fetchone()
    if dismissed:
        dismissed = c.execute('''SELECT 1 FROM manual_decisions m JOIN jobs j ON j.id=m.job_id
            WHERE j.device=? AND j.event=? AND m.action='dismiss' LIMIT 1''', (device, event)).fetchone()
    if not dismissed and len(rows) < 5 and time.time() - datetime.fromisoformat(rows[-1]['received']).timestamp() < 30:
        return 'pending', rows[0]['received']
    return 'delete', rows[0]['received']


def table_exists(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_audio'").fetchone())


def prune(c):
    """Call under BEGIN IMMEDIATE: serialize deletion with late uploads/retries."""
    from store import DATA
    if not table_exists(c):
        return 0
    removed = 0
    for row in c.execute('SELECT * FROM event_audio').fetchall():
        disposition, _ = policy(c, row['device'], row['event'], row['owner_id'])
        if row['created'] <= time.time() - RETENTION or disposition == 'delete':
            (DATA / 'audio' / (row['id'] + '.wav')).unlink(missing_ok=True)
            c.execute('DELETE FROM event_audio WHERE id=?', (row['id'],))
            removed += 1
    return removed


def reconcile():
    from store import db
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        return prune(c)


def metadata(c, device, event, owner):
    from store import DATA
    if not table_exists(c):
        return None
    disposition, stamp = policy(c, device, event, owner)
    if disposition != 'keep':
        return None
    row = c.execute('SELECT * FROM event_audio WHERE device=? AND event=? AND owner_id=? AND created>?',
                    (device, event, owner, time.time() - RETENTION)).fetchone()
    if row is None or not (DATA / 'audio' / (row['id'] + '.wav')).is_file():
        return None
    return {'id': row['id'], 'url': '/api/audio/recordings/' + row['id'],
            'duration': row['duration'], 'timestamp': stamp, 'received_at': row['received']}


def attach(c, report, row):
    if report is not None:
        report['audio'] = metadata(c, row['device'], row['event'], row['owner_id'])
    return report
