"""Shared dashboard: no user login; browser sessions only protect local actions."""
import hmac
import os
import re
import secrets
import time
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from user_auth import Accounts, COOKIE, TTL, IDLE
from store import db


def prepare_shared_owner(accounts):
    # This installation has one historical viewer. Retain its ID so camera
    # credentials, family registrations, reports and phone bindings stay intact.
    with accounts.db() as a:
        viewers = a.execute("SELECT id FROM users WHERE role='viewer' ORDER BY id").fetchall()
    if len(viewers) > 1:
        raise RuntimeError('Shared dashboard migration requires reviewing multiple owners first.')
    uid = viewers[0]['id'] if viewers else accounts.create('shared-dashboard', secrets.token_urlsafe(40))
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        tables = [r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            if not re.fullmatch('[A-Za-z0-9_]+', table):
                continue
            columns = {r['name'] for r in c.execute('PRAGMA table_info("'+table+'")')}
            if 'owner_id' in columns and c.execute('SELECT 1 FROM "'+table+'" WHERE owner_id IS NOT NULL AND owner_id!=? LIMIT 1', (uid,)).fetchone():
                raise RuntimeError('Multiple historical owners require an explicit migration: '+table)
        # Only previously unassigned captures change ownership. All photos and
        # report content stay in place, and existing token digests are untouched.
        for table, key in (('jobs', 'event_key'), ('events', 'id')):
            skip_replay = ''
            if 'demo_replays' in tables:
                # An SSH demo replay stays private across web restarts. Its exact
                # event, temporary camera and credential digest must all match.
                skip_replay = f''' AND NOT EXISTS (
                    SELECT 1 FROM demo_replays r JOIN devices d ON d.device=r.device
                    WHERE r.event_key={table}.{key} AND d.device={table}.device
                      AND d.device='demo-replay-' || r.run_id AND length(r.run_id)=24
                      AND r.run_id NOT GLOB '*[^0-9a-f]*'
                      AND d.owner_id IS NULL AND d.token_digest=r.token_digest)'''
            c.execute(f'UPDATE {table} SET owner_id=? WHERE owner_id IS NULL' + skip_replay, (uid,))
    with accounts.db() as a:
        a.execute('UPDATE users SET active=1 WHERE id=?', (uid,))
    return uid


def install_shared_dashboard(app, root, data):
    root = Path(root)
    accounts = Accounts(Path(data)/'auth')
    uid = prepare_shared_owner(accounts)
    app.state.accounts = accounts
    app.state.shared_owner_id = uid
    secure = os.environ.get('AUTH_ALLOW_HTTP', '') != '1'
    device_routes = {
        ('POST','/api/device/upload'), ('GET','/api/device/event-status'),
        ('POST','/api/device/audio'), ('GET','/api/device/talk'), ('POST','/api/device/talk/ack'),
        ('POST','/api/device/upload-v2'), ('GET','/api/device/commands'), ('POST','/api/device/identity-state'),
        ('POST','/api/push/refresh'), ('POST','/api/push/unregister'),
    }

    @app.middleware('http')
    async def shared_access(request: Request, call_next):
        path, method = request.url.path, request.method
        request.state.user = {'id':uid, 'username':'Shared dashboard', 'role':'viewer'}
        if path in ('/login','/account','/admin') and method in ('GET','HEAD'):
            return RedirectResponse('/', 303, headers={'Cache-Control':'no-store'})
        if path.startswith('/api/admin/') or path in ('/admin.js','/api/auth/login','/api/auth/password'):
            return JSONResponse({'detail':'Account management is disabled in shared mode.'}, 404)
        is_device = (method,path) in device_routes
        is_device |= method == 'POST' and re.fullmatch(r'/api/device/commands/[A-Za-z0-9_-]{1,128}/ack',path) is not None
        is_device |= method == 'GET' and re.fullmatch(r'/api/push/event/[a-f0-9]{64}',path) is not None
        if is_device:
            # Device bearer authentication remains in its existing handlers.
            return await call_next(request)

        raw = request.cookies.get(COOKIE, '')
        session = accounts.session(raw)
        valid = session and session['id'] == uid and session['role'] == 'viewer'
        if method not in ('GET','HEAD','OPTIONS'):
            origin = request.headers.get('origin')
            if request.headers.get('sec-fetch-site') == 'cross-site' or (origin is not None and origin != str(request.base_url).rstrip('/')):
                return JSONResponse({'detail':'Request origin rejected.'}, 403)
            if not valid or not hmac.compare_digest(request.headers.get('x-csrf-token','').encode(), accounts.csrf(raw).encode()):
                return JSONResponse({'detail':'Browser session expired. Reload the page and try again.'}, 403)
        fresh = not valid
        if fresh:
            raw = secrets.token_urlsafe(32)
            clock = int(time.time())
            with accounts.db() as a:
                a.execute('DELETE FROM sessions WHERE expires<=? OR seen<=?', (clock,clock-IDLE))
                a.execute('INSERT INTO sessions VALUES(?,?,?,?)', (accounts.digest(raw),uid,clock+TTL,clock))
        request.state.shared_csrf = accounts.csrf(raw)
        response = await call_next(request)
        if fresh:
            response.set_cookie(COOKIE,raw,max_age=TTL,httponly=True,secure=secure,samesite='strict',path='/')
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                                 'X-Frame-Options':'DENY','Referrer-Policy':'same-origin'})
        return response

    @app.get('/auth.js')
    def script():
        return FileResponse(root/'shared.js', media_type='text/javascript')

    @app.get('/auth.css')
    def style():
        return FileResponse(root/'auth.css', media_type='text/css')

    @app.get('/api/auth/me')
    def me(request: Request):
        return {**request.state.user, 'csrf':request.state.shared_csrf, 'shared':True, 'login_required':False}

    @app.post('/api/auth/logout')
    def logout():
        return {'ok':True, 'shared':True, 'message':'This dashboard does not require sign-in.'}

    return accounts
