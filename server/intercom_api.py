"""Live PCM intercom. One process, bounded transient buffers, no audio on disk."""
import asyncio
import anyio
import contextlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import Field
from audio_api import audio_db, registered, own_camera, camera_availability, StartTalk
from demo_alarm import RETRY_SECONDS as DEMO_RETRY_SECONDS
from ownership import current_owner
from user_auth import COOKIE

FRAME_BYTES = 1280  # 40 ms, mono PCM16 little endian at 16 kHz
LEASE = 30
SLEEP_ACK_SECONDS = 6
# The camera may receive a retried demo command and then start its 90-second idle window.
DEMO_ADMISSION_SECONDS = DEMO_RETRY_SECONDS + 90


class SleepRequest(StartTalk):
    wake_id: str = Field(pattern=r'^[0-9a-f]{24}$')


@dataclass
class Peer:
    socket: WebSocket
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(16))
    ready: bool = False
    seen: float = field(default_factory=time.monotonic)
    owner: int | None = None
    credential_digest: str | None = None
    event_id: str | None = None
    demo_granted: bool = False
    wake_id: str = field(default_factory=lambda: secrets.token_hex(12))
    supports_sleep: bool = False
    sleep_id: str | None = None
    sleep_ack: asyncio.Future | None = None
    sleep_state: str | None = None

    def offer(self, value):
        # Only session transitions discard stale speech. Heartbeats and status
        # updates must not punch periodic holes in either audio direction.
        transition = isinstance(value, dict) and (
            value.get('type') in ('start', 'stop', 'ended', 'sleep') or
            (value.get('type') == 'camera' and not value.get('ready')))
        if transition:
            keep = []
            while not self.queue.empty():
                old = self.queue.get_nowait()
                if isinstance(old, dict): keep.append(old)
            for old in keep[-8:]: self.queue.put_nowait(old)
        if self.queue.full():
            pending = []
            while not self.queue.empty(): pending.append(self.queue.get_nowait())
            audio = next((i for i,v in enumerate(pending) if isinstance(v,bytes)), None)
            if audio is None:
                for old in pending: self.queue.put_nowait(old)
                return
            del pending[audio]
            for old in pending: self.queue.put_nowait(old)
        self.queue.put_nowait(value)

    async def send(self):
        while True:
            item = await self.queue.get()
            action = self.socket.send_bytes(item) if isinstance(item, bytes) else self.socket.send_json(item)
            await asyncio.wait_for(action, 5)
            if isinstance(item,dict) and item.get('type') == 'ended': return


@dataclass
class Call:
    id: str
    device: str
    owner: int
    cookie: str
    camera_token: str
    event_id: str
    seen: float = field(default_factory=time.monotonic)
    browser: Peer | None = None
    camera_lost_at: float | None = None


class Hub:
    def __init__(self):
        self.devices = {}
        self.calls = {}
        self.demo_reconnects = {}

    def call_for(self, device):
        return next((c for c in self.calls.values() if c.device == device), None)

    def end(self, call, reason='ended', *, notify_device=True):
        if self.calls.get(call.id) is not call: return
        del self.calls[call.id]
        device = self.devices.get(call.device)
        if device and notify_device: device.offer({'type':'stop'})
        if call.browser: call.browser.offer({'type':'ended', 'reason':reason})

    def expire(self):
        now = time.monotonic()
        for device, (_, deadline) in list(self.demo_reconnects.items()):
            if deadline <= now: del self.demo_reconnects[device]
        for call in list(self.calls.values()):
            if call.camera_lost_at is not None and now-call.camera_lost_at >= LEASE:
                self.end(call, 'Camera disconnected. Start a new call when it is ready.', notify_device=False)
            elif now-call.seen > LEASE:
                self.end(call, 'Connection lost. Start the intercom again.')


def browser_identity(ws):
    origin = urlsplit(ws.headers.get('origin', ''))
    # The Cloudflare proxy rewrites a same-origin browser Origin to its upstream.
    if origin.scheme not in ('http','https') or origin.netloc != ws.headers.get('host'):
        raise HTTPException(403, 'WebSocket origin rejected')
    account = ws.app.state.accounts.session(ws.cookies.get(COOKIE, ''))
    if not account or account['role'] != 'viewer': raise HTTPException(403, 'Browser session expired')
    return account['id']


def event_allows_call(c, device, peer):
    if not peer.event_id:
        return False
    event = c.execute("""SELECT e.state, EXISTS (
                            SELECT 1 FROM classroom_alarm_runs d WHERE d.event_key=e.id
                              AND d.device=e.device AND d.owner_id=e.owner_id AND d.delivered>=?
                        ) AS delivered_demo
                        FROM events e WHERE e.device=? AND e.event=? AND e.owner_id=?""",
                      (time.time() - DEMO_ADMISSION_SECONDS, device, peer.event_id, peer.owner)).fetchone()
    if event is None:
        return False
    if event['delivered_demo']:
        peer.demo_granted = True
    return peer.demo_granted or event['state'] in ('review', 'suspicious')


async def receive(peer):
    message = await asyncio.wait_for(peer.socket.receive(), 20)
    if message['type'] == 'websocket.disconnect': raise WebSocketDisconnect()
    binary = message.get('bytes')
    if binary is not None:
        if not binary or len(binary) > FRAME_BYTES or len(binary) % 2:
            raise ValueError('Invalid PCM frame')
        return binary
    raw = message.get('text') or ''
    if len(raw) > 2048: raise ValueError('Control message too large')
    value = json.loads(raw)
    if not isinstance(value, dict): raise ValueError('Invalid control message')
    return value


async def connected(peer, handler):
    sender = asyncio.create_task(peer.send())
    receiver = asyncio.create_task(handler())
    try:
        done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
        for task in done: task.result()
    except (WebSocketDisconnect, asyncio.TimeoutError, asyncio.CancelledError, ValueError, RuntimeError, HTTPException):
        pass
    finally:
        with anyio.CancelScope(shield=True):
            for task in (sender, receiver): task.cancel()
            await asyncio.gather(sender, receiver, return_exceptions=True)
            with contextlib.suppress(Exception): await peer.socket.close()


def install_intercom_api(app):
    hub = Hub()
    app.state.intercom = hub

    @app.on_event('startup')
    async def startup():
        async def sweep():
            while True:
                hub.expire()
                await asyncio.sleep(1)
        app.state.intercom_sweep = asyncio.create_task(sweep())

    @app.on_event('shutdown')
    async def shutdown():
        app.state.intercom_sweep.cancel()
        await asyncio.gather(app.state.intercom_sweep, return_exceptions=True)
        for call in list(hub.calls.values()): hub.end(call, 'Server restarting.')

    @app.get('/api/intercom/devices')
    async def devices(request: Request):
        owner = current_owner(request)
        hub.expire()
        with audio_db() as c:
            rows = c.execute('''SELECT d.device,d.token_digest AS registered_token,p.owner_id,p.seen,p.ready,p.state FROM devices d
                LEFT JOIN audio_presence p ON p.device=d.device WHERE d.owner_id=? ORDER BY d.device''', (owner,)).fetchall()
            result = []
            for row in rows:
                value = camera_availability(row, owner, time.time())
                peer = hub.devices.get(row['device'])
                if peer and (peer.owner!=owner or peer.credential_digest!=row['registered_token']):
                    peer=None
                live = bool(peer and peer.ready and time.monotonic()-peer.seen < 20)
                call=hub.call_for(row['device'])
                allowed=live and (call is not None or event_allows_call(c,row['device'],peer))
                value.update(live_audio=allowed, available=bool(allowed and not peer.sleep_state), busy=call is not None,
                             sleep_available=bool(live and peer.supports_sleep and peer.sleep_state in (None,'sleep_unconfirmed')),
                             supports_sleep=bool(peer and peer.supports_sleep), wake_id=peer.wake_id if peer else None)
                if allowed: value['state'] = 'ready'
                elif live: value['state']='event_closed' if peer.event_id else 'event_update_required'
                elif value['state'] == 'ready': value['state'] = 'update_required'
                if peer and peer.sleep_state:
                    value['state']=peer.sleep_state
                result.append(value)
        return {'devices':result}

    @app.post('/api/intercom/start')
    async def start(body: StartTalk, request: Request):
        hub.expire()
        with audio_db() as c:
            camera = own_camera(request, body.device_id, c)
            # Prevent competing legacy HTTP talk and WebSocket playback.
            old = c.execute('SELECT 1 FROM talk_sessions WHERE device=? AND active=1 AND updated>?',
                            (body.device_id,time.time()-30)).fetchone()
            if old: raise HTTPException(409, 'End the existing talk session first.')
            peer = hub.devices.get(body.device_id)
            if not peer or not peer.ready or peer.owner!=camera['owner_id'] or peer.credential_digest!=camera['token_digest'] or time.monotonic()-peer.seen >= 20:
                raise HTTPException(409, 'Camera is not ready for live audio. Wake it and check that the new firmware is installed.')
            if not event_allows_call(c,body.device_id,peer):
                raise HTTPException(409,'Live intercom opens for a demo received by this camera, suspicious activity, or manual review.')
        if peer.sleep_state: raise HTTPException(409,'The camera has a pending sleep request.')
        if hub.call_for(body.device_id): raise HTTPException(409, 'Another browser is using this intercom.')
        call = Call(secrets.token_hex(16), body.device_id, current_owner(request),
                    app.state.accounts.digest(request.cookies[COOKIE]), camera['token_digest'],peer.event_id)
        hub.calls[call.id] = call
        return {'session_id':call.id, 'sample_rate':16000, 'frame_bytes':FRAME_BYTES}

    @app.post('/api/intercom/sleep')
    async def sleep(body: SleepRequest, request: Request):
        hub.expire()
        with audio_db() as c:
            camera=own_camera(request,body.device_id,c)
        peer=hub.devices.get(body.device_id)
        if (not peer or not peer.supports_sleep or peer.wake_id!=body.wake_id
                or peer.owner!=camera['owner_id'] or peer.credential_digest!=camera['token_digest']
                or time.monotonic()-peer.seen>=20):
            raise HTTPException(409,'This camera connection cannot accept sleep. Refresh its status.')
        call=hub.call_for(body.device_id)
        if call and call.cookie!=app.state.accounts.digest(request.cookies.get(COOKIE,'')):
            raise HTTPException(409,'Another browser is using this camera.')
        if peer.sleep_ack is None:
            if not peer.ready: raise HTTPException(409,'The camera is not ready.')
            peer.sleep_id=secrets.token_hex(16)
            peer.sleep_ack=asyncio.get_running_loop().create_future()
            peer.sleep_state='sleep_requested'
            peer.offer({'type':'sleep','id':peer.sleep_id})
        elif peer.sleep_state=='sleep_unconfirmed' and peer.ready:
            # A retry targets the same connected camera with the same command ID.
            peer.sleep_state='sleep_requested'
            peer.offer({'type':'sleep','id':peer.sleep_id})
        try:
            state=await asyncio.wait_for(asyncio.shield(peer.sleep_ack),SLEEP_ACK_SECONDS)
        except asyncio.TimeoutError:
            if not peer.sleep_ack.done(): peer.sleep_state='sleep_unconfirmed'
            raise HTTPException(504,'The camera did not acknowledge sleep. Check its status before retrying.')
        if not state:
            raise HTTPException(409,'The camera connection ended before it acknowledged sleep.')
        return {'status':'accepted','state':state}

    @app.post('/api/intercom/{sid}/stop')
    async def stop(sid: str, request: Request):
        call = hub.calls.get(sid)
        if call:
            if call.owner != current_owner(request) or call.cookie != app.state.accounts.digest(request.cookies[COOKIE]):
                raise HTTPException(403, 'This call belongs to another browser.')
            hub.end(call)
        return {'ok':True}

    @app.websocket('/api/intercom/browser/{sid}')
    async def browser(ws: WebSocket, sid: str):
        call = hub.calls.get(sid)
        try:
            owner = browser_identity(ws)
            if not call or call.owner != owner or call.cookie != app.state.accounts.digest(ws.cookies.get(COOKIE,'')):
                raise HTTPException(403, 'Call unavailable')
            if call.browser: raise HTTPException(409, 'Call already connected')
        except HTTPException:
            await ws.close(code=1008); return
        await ws.accept()
        peer = Peer(ws)
        try:
            auth = await asyncio.wait_for(ws.receive_json(), 5)
            expected = app.state.accounts.csrf(ws.cookies[COOKIE])
            if hub.calls.get(sid) is not call or not isinstance(auth,dict) or not hmac.compare_digest(str(auth.get('csrf','')), expected):
                await ws.close(code=1008); return
            call.browser = peer
            call.seen = time.monotonic()
            device = hub.devices.get(call.device)
            if device and device.ready: device.offer({'type':'start'})
            peer.offer({'type':'connected', 'camera_ready':bool(device and device.ready)})

            async def handle():
                validated = 0
                while hub.calls.get(sid) is call:
                    data = await receive(peer)
                    if hub.calls.get(sid) is not call:
                        await asyncio.Future()  # Let the sender deliver the existing Ended message.
                    if time.monotonic()-validated > 5:
                        browser_identity(ws)
                        with audio_db() as c:
                            row = c.execute('SELECT owner_id,token_digest FROM devices WHERE device=?',(call.device,)).fetchone()
                        if not row or row['owner_id'] != call.owner or row['token_digest'] != call.camera_token:
                            hub.end(call, 'Camera access changed.'); break
                        validated = time.monotonic()
                    call.seen = time.monotonic()
                    device = hub.devices.get(call.device)
                    if isinstance(data, bytes):
                        if device and device.ready: device.offer(data)
                    elif data.get('type') == 'ping':
                        peer.offer({'type':'pong','camera_ready':bool(device and device.ready)})
                    elif data.get('type') == 'stop':
                        hub.end(call)
                        await asyncio.Future()  # Sender delivers Ended before closing.
            await connected(peer, handle)
        finally:
            if call.browser is peer:
                call.browser = None
                device = hub.devices.get(call.device)
                if device and hub.calls.get(sid) is call: device.offer({'type':'stop'})
                # Reserve the call briefly for automatic browser reconnection.

    @app.websocket('/api/device/intercom')
    async def camera_socket(ws: WebSocket):
        device = ws.headers.get('x-device-id','')
        event_id = ws.headers.get('x-event-id')
        try:
            with audio_db() as c: camera = dict(registered(ws, device, c))
        except HTTPException:
            await ws.close(code=1008); return
        if device in hub.devices or (event_id is not None and not re.fullmatch('[A-Za-z0-9_-]{1,48}',event_id)):
            await ws.close(code=1008); return
        peer = Peer(ws,owner=camera['owner_id'],credential_digest=camera['token_digest'],event_id=event_id)
        identity = (event_id, peer.owner, peer.credential_digest)
        previous, deadline = hub.demo_reconnects.pop(device, (None, 0))
        peer.demo_granted = previous == identity and deadline > time.monotonic()
        old = hub.call_for(device)
        if old and (old.event_id!=event_id or old.owner!=peer.owner or old.camera_token!=peer.credential_digest):
            hub.end(old,'The camera has started a different wake.',notify_device=False)
        hub.devices[device] = peer
        async def handle():
            while True:
                data = await receive(peer)
                if isinstance(data,dict) and data.get('type')=='ready':
                    hub.expire()
                call = hub.call_for(device)
                if isinstance(data,bytes):
                    if call and call.browser and peer.ready: call.browser.offer(data)
                    continue
                kind = data.get('type')
                if kind not in ('ready','ping','error','sleeping','sleep_ack'): continue
                with audio_db() as c:
                    row = registered(ws, device, c)
                    if row['owner_id'] != camera['owner_id'] or row['token_digest'] != camera['token_digest']:
                        raise HTTPException(403, 'Camera access changed')
                    if kind=='sleep_ack':
                        if (not peer.sleep_ack or peer.sleep_ack.done() or data.get('id')!=peer.sleep_id
                                or data.get('state') not in ('waiting_for_alarm','closing')):
                            continue
                        peer.sleep_state=data['state']
                        if call: hub.end(call,'Camera accepted the sleep request.',notify_device=False)
                        peer.sleep_ack.set_result(peer.sleep_state)
                    elif kind=='ready':
                        peer.supports_sleep=data.get('supports_sleep') is True
                        if call: call.camera_lost_at=None
                    state = 'ready' if kind in ('ready','ping') else kind
                    if peer.sleep_state in ('waiting_for_alarm','closing','sleeping') and kind not in ('error','sleeping'):
                        state=peer.sleep_state
                    if kind in ('sleeping','error'):
                        peer.sleep_state=kind if peer.sleep_id else None
                        if peer.sleep_ack and not peer.sleep_ack.done(): peer.sleep_ack.set_result(None)
                    peer.ready = state == 'ready'
                    c.execute('INSERT INTO audio_presence(device,owner_id,seen,ready,state) VALUES(?,?,?,?,?) '
                              'ON CONFLICT(device) DO UPDATE SET owner_id=excluded.owner_id,seen=excluded.seen,ready=excluded.ready,state=excluded.state',
                              # Only the old HTTP polling transport sets the HTTP talk-ready flag.
                              (device,row['owner_id'],time.time(),0,state))
                peer.seen = time.monotonic()
                peer.offer({'type':'pong'})
                if kind == 'ready' and call and call.browser: peer.offer({'type':'start'})
                if call and call.browser: call.browser.offer({'type':'camera','ready':peer.ready})
                if kind in ('error','sleeping') and call: hub.end(call, 'Camera '+kind+'.')
        try:
            await ws.accept()
            await connected(peer, handle)
        finally:
            if hub.devices.get(device) is peer: del hub.devices[device]
            if peer.ready and peer.demo_granted and not peer.sleep_state:
                # A brief Wi-Fi drop during a long demo call is still the same wake.
                hub.demo_reconnects[device] = (identity, time.monotonic() + LEASE)
            if peer.sleep_ack and not peer.sleep_ack.done(): peer.sleep_ack.set_result(None)
            call = hub.call_for(device)
            if call:
                # Browser heartbeats alone cannot reserve a missing camera forever.
                if call.camera_lost_at is None: call.camera_lost_at=time.monotonic()
                if call.browser: call.browser.offer({'type':'camera','ready':False})
            with audio_db() as c:
                c.execute("UPDATE audio_presence SET ready=0,state=CASE WHEN state='sleeping' THEN state ELSE 'offline' END WHERE device=?", (device,))
