"""Delivery to the public school camera's opted-in Sentinel Monitor phones."""
import time
from store import db
from push_events import schema as outbox_schema

PROJECT = 'ee3070-monitor'
TOPIC = 'ee3070_demo_369c2e670ec936667497e00caf78897d'
DEVICE = 'esp32-camera-1'
TTL = 600

def install(owner):
    with db() as c:
        outbox_schema(c)
        c.execute('CREATE TABLE IF NOT EXISTS monitor_start(owner INTEGER PRIMARY KEY, started REAL NOT NULL)')
        c.execute('''CREATE TABLE IF NOT EXISTS monitor_deliveries (
            id TEXT PRIMARY KEY, attempts INTEGER DEFAULT 0, next_try REAL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending')''')
        c.execute('CREATE INDEX IF NOT EXISTS push_events_owner_created ON push_events(owner_id,created)')
        c.execute('INSERT OR IGNORE INTO monitor_start VALUES(?,?)',(owner,time.time()))

# Only the public physical camera, after this integration was enabled, with a
# currently retained alert. The phone needs only an opaque deep-link ID.
LIVE = '''FROM push_events p JOIN monitor_start s ON s.owner=p.owner_id
          WHERE p.owner_id=? AND p.created>=s.started AND (
            EXISTS(SELECT 1 FROM events e WHERE e.id=p.id AND e.owner_id=p.owner_id
                AND e.device=? AND e.state='suspicious') OR
            EXISTS(SELECT 1 FROM jobs j WHERE j.id=p.id AND j.owner_id=p.owner_id
                AND j.event_key IS NULL AND j.device=? AND j.state='suspicious'))'''

def feed(owner,after,since):
    with db() as c:
        params=(owner,DEVICE,DEVICE)
        if after is None and since is None:
            latest=c.execute('SELECT COALESCE(MAX(p.rowid),0) '+LIVE,params).fetchone()[0]
            return {'cursor':latest,'reports':[],'more':False}
        rows=c.execute('SELECT p.rowid AS seq,p.id,p.created '+LIVE+
            ' AND p.rowid>? AND p.created>=? ORDER BY p.rowid LIMIT 21',
            (*params,after or 0,max(since or 0,time.time()-86400))).fetchall()
        items=[dict(row) for row in rows[:20]]
        return {'cursor':items[-1]['seq'] if items else after or 0,'reports':items,'more':len(rows)>20}

def last_delivery(owner):
    """Status of the latest eligible camera alert. Firebase acceptance is server-side only."""
    with db() as c:
        row=c.execute('WITH latest AS (SELECT p.id,p.created '+LIVE+'''
                 ORDER BY p.rowid DESC LIMIT 1)
            SELECT latest.created,d.status,d.attempts FROM latest
            LEFT JOIN monitor_deliveries d ON d.id=latest.id''',(owner,DEVICE,DEVICE)).fetchone()
    if row is None:return 'none'
    if row['status'] in ('sent','failed'):return row['status']
    if row['created']<=time.time()-TTL:return 'expired'
    return 'retrying' if (row['attempts'] or 0)>1 else 'pending'

def process(owner,sender):
    now=time.time()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT p.id '+LIVE+''' AND p.created>? AND NOT EXISTS
            (SELECT 1 FROM monitor_deliveries d WHERE d.id=p.id AND
            (d.status!='pending' OR d.next_try>?)) ORDER BY p.rowid LIMIT 1''',
            (owner,DEVICE,DEVICE,now-TTL,now)).fetchone()
        if row is None:return False
        event=row[0]
        c.execute('INSERT OR IGNORE INTO monitor_deliveries(id) VALUES(?)',(event,))
        c.execute('UPDATE monitor_deliveries SET attempts=attempts+1,next_try=? WHERE id=?',(now+300,event))
    try:
        sender.send_monitor(event)
    except Exception as exc:
        import logging
        logging.warning('School camera push failed: %s',type(exc).__name__)
        with db() as c:
            c.execute("""UPDATE monitor_deliveries SET next_try=?,status=CASE WHEN attempts>=4
                         THEN 'failed' ELSE 'pending' END WHERE id=?""",(time.time()+30,event))
        return False
    with db() as c:c.execute("UPDATE monitor_deliveries SET status='sent' WHERE id=?",(event,))
    return True
