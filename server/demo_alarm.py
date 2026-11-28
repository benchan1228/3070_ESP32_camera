"""Arm one classroom hardware alarm from the server terminal."""
import argparse
import secrets
import time

ARM_SECONDS = 180
RETRY_SECONDS = 75
PHONE_SECONDS = 300
DEFAULT_DEVICE = 'esp32-camera-1'


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS classroom_alarm_runs (
        id TEXT PRIMARY KEY, device TEXT NOT NULL, owner_id INTEGER,
        after_seq INTEGER NOT NULL, expires REAL NOT NULL,
        event_key TEXT, delivered REAL)''')
    c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS classroom_one_armed
                 ON classroom_alarm_runs(device) WHERE event_key IS NULL''')


def arm(c, device, now):
    camera = c.execute('SELECT owner_id FROM devices WHERE device=?', (device,)).fetchone()
    if camera is None:
        raise ValueError('Register this camera before arming a demo.')
    c.execute('DELETE FROM classroom_alarm_runs WHERE expires<? AND (delivered IS NULL OR delivered<?)',
              (now, now - PHONE_SECONDS))
    cancel(c, device)
    cutoff = c.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
    c.execute('''INSERT INTO classroom_alarm_runs(id,device,owner_id,after_seq,expires)
                 VALUES(?,?,?,?,?)''', (secrets.token_hex(16), device, camera[0], cutoff, now + ARM_SECONDS))


def cancel(c, device):
    return c.execute('DELETE FROM classroom_alarm_runs WHERE device=? AND delivered IS NULL',
                     (device,)).rowcount


def send_on_poll(c, device, owner, event, now):
    # Called only after this camera authenticates. Both the sequence boundary and
    # the event key are server-generated. A retry can recover a lost response.
    if c.execute('SELECT 1 FROM devices WHERE device=? AND owner_id IS ?', (device, owner)).fetchone() is None:
        return False
    retry = c.execute('''SELECT 1 FROM classroom_alarm_runs
                         WHERE device=? AND owner_id IS ? AND event_key=? AND delivered>?''',
                      (device, owner, event['id'], now - RETRY_SECONDS)).fetchone()
    if retry:
        return True
    return bool(c.execute('''UPDATE classroom_alarm_runs SET event_key=?, delivered=?
                             WHERE device=? AND owner_id IS ? AND event_key IS NULL
                             AND expires>? AND after_seq<?''',
                          (event['id'], now, device, owner, now, event['seq'])).rowcount)


def latest(c, owner, now=None):
    if now is None:
        now = time.time()
    row = c.execute('''SELECT id,device,delivered FROM classroom_alarm_runs
                       WHERE owner_id IS ? AND delivered>? ORDER BY delivered DESC LIMIT 1''',
                    (owner, now - PHONE_SECONDS)).fetchone()
    if row:
        return {'id': row[0], 'phase': 'delivered', 'created_at': row[2], 'device_id': row[1]}
    return {'id': None, 'phase': 'idle', 'created_at': None, 'device_id': None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['arm', 'cancel', 'status'])
    parser.add_argument('--device', default=DEFAULT_DEVICE)
    args = parser.parse_args()
    from store import db
    now = time.time()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        schema(c)
        if args.action == 'arm':
            try:
                arm(c, args.device, now)
            except ValueError as error:
                parser.exit(1, str(error) + '\n')
            print(f'Armed {args.device} for {ARM_SECONDS} seconds. Trigger the PIR now.')
        elif args.action == 'cancel':
            print('Demo cancelled.' if cancel(c, args.device) else 'No pending demo to cancel.')
        else:
            row = c.execute('''SELECT expires,delivered FROM classroom_alarm_runs WHERE device=?
                               ORDER BY rowid DESC LIMIT 1''', (args.device,)).fetchone()
            if row and row[1]:
                print(f'Last demo alarm command sent to {args.device} {int(now-row[1])} seconds ago.')
            elif row and row[0] > now:
                print(f'Waiting for the next burst from {args.device}: {int(row[0]-now)} seconds left.')
            else:
                print('No demo armed.')


if __name__ == '__main__':
    main()
