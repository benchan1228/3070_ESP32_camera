"""Find previously recorded AI alerts with verified, retained photos for a demo."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


PUBLIC_DASHBOARD = 'https://ee3070.panben218031.workers.dev'
HEX_ID = re.compile(r'[0-9a-f]{64}')


def matches_upload(path, digest):
    try:
        actual = hashlib.sha256()
        with path.open('rb') as photo:
            for block in iter(lambda: photo.read(1024 * 1024), b''):
                actual.update(block)
        return actual.hexdigest() == digest
    except FileNotFoundError:
        return False


def json_object(value):
    try:
        parsed = json.loads(value or '{}')
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def find_examples(data_dir, limit=3):
    database = (data_dir / 'queue.sqlite3').resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(database, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        has_reviews = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_decisions'").fetchone()
        events = db.execute("""
            SELECT e.id, e.owner_id, e.received, e.report, e.expected_frames, a.assessment, a.decision
            FROM events e JOIN alarm_decisions a ON a.seq = (
                SELECT max(seq) FROM alarm_decisions WHERE event_key = e.id)
            WHERE e.state='suspicious' AND e.owner_id IS NOT NULL ORDER BY e.seq DESC
        """)
        results = []
        for event in events:
            key = event['id']
            report = json_object(event['report'])
            decision = json_object(event['decision'])
            assessment = json_object(event['assessment'])
            if (not HEX_ID.fullmatch(key) or report.get('review_source') or
                    report.get('model_verdict') != 'suspicious' or assessment.get('model_verdict') != 'suspicious' or
                    decision.get('decision') != 'alert' or decision.get('model_verdict') != 'suspicious'):
                continue
            if has_reviews and db.execute('SELECT 1 FROM manual_decisions WHERE job_id=?', (key,)).fetchone():
                continue
            frames = db.execute('SELECT id,digest,owner_id,photo_index FROM jobs WHERE event_key=? ORDER BY photo_index',
                                (key,)).fetchall()
            if not frames or len(frames) != event['expected_frames']:
                continue
            if not all(frame['owner_id'] == event['owner_id'] and HEX_ID.fullmatch(frame['id']) and
                       matches_upload(data_dir / 'photos' / (frame['id'] + '.jpg'), frame['digest']) for frame in frames):
                continue
            evidence = report.get('evidence_frame_indices') or []
            photo = next((f for f in frames if f['photo_index'] in evidence), frames[0])
            results.append({'id': key, 'received': event['received'], 'photo_id': photo['id'],
                            'frames': len(frames), 'activity_type': report.get('activity_type') or 'suspicious'})
            if len(results) == limit:
                break
        return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path(os.environ.get('CAMERA_DATA_DIR', Path(__file__).parent/'ai-data')))
    parser.add_argument('--image', action='store_true', help='Also show a direct link to a retained evidence photo.')
    parser.add_argument('--dashboard-url', default=PUBLIC_DASHBOARD, help='Public dashboard address.')
    args = parser.parse_args()
    try:
        examples = find_examples(args.data_dir)
    except (sqlite3.Error, OSError) as error:
        parser.exit(1, f'Could not read the dashboard data: {error}\n')
    if not examples:
        parser.exit(1, 'No archived AI alerts with matching audit records and retained photos found.\n')
    print('Previously recorded AI alerts (read-only)')
    base = args.dashboard_url.rstrip('/')
    for item in examples:
        clock = datetime.fromisoformat(item['received'].replace('Z', '+00:00'))
        hk_time = clock.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
        frames = item['frames']
        print(f"\n{hk_time} HKT · {item['activity_type'].replace('_', ' ')} · {frames} photo{'s' if frames != 1 else ''}")
        print(f"  Report  {base}/?report={item['id']}")
        if args.image:
            print(f"  Photo   {base}/photos/{item['photo_id']}.jpg")


if __name__ == '__main__':
    main()
