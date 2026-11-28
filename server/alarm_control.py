"""A stop request is scoped to one physical alarm and acknowledged by its camera."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import re
import time

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from audio_api import own_camera, registered
from ownership import current_owner
from store import ROOT, db

ACK_SECONDS = 5
MAX_ALARM_MS = 30_000
ALARM_ID = r'^[0-9a-f]{32}$'
DEVICE_ID = r'^[A-Za-z0-9_-]{1,40}$'
EVENT_ID = r'^[A-Za-z0-9_-]{1,48}$'


class StopAlarm(BaseModel):
    device_id: str = Field(pattern=DEVICE_ID)
    event_id: str = Field(pattern=EVENT_ID)
    alarm_id: str = Field(pattern=ALARM_ID)


@dataclass
class SoundingAlarm:
    socket: WebSocket
    owner: int
    credential: str
    event_id: str
    alarm_id: str
    kind: str
    connected_at: float
    expires: float
    acknowledgment: asyncio.Future
    requested: bool = False
    send_again: bool = True

    def finish(self, stopped=False):
        if not self.acknowledgment.done():
            self.acknowledgment.set_result(stopped)


async def read_control(socket, timeout):
    message = await asyncio.wait_for(socket.receive(), timeout)
    if message['type'] == 'websocket.disconnect':
        raise WebSocketDisconnect()
    text = message.get('text')
    if not isinstance(text, str) or len(text) > 256:
        raise ValueError('Invalid alarm message')
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError('Invalid alarm message')
    return value


def install_alarm_control(app):
    active = {}
    # Keep a short receipt after socket closure so a lost HTTP response can be retried.
    receipts = {}

    @app.get('/alarm-control.js')
    def script(request: Request):
        current_owner(request)
        return FileResponse(ROOT / 'alarm-control.js', media_type='text/javascript')

    @app.get('/api/alarms/active')
    async def list_active(request: Request):
        owner = current_owner(request)
        now = time.monotonic()
        alarms = []
        candidates = [(d,a) for d,a in active.items() if a.owner == owner and a.expires > now]
        if candidates:
            with db() as c:
                for device, alarm in candidates:
                    registration = c.execute('SELECT token_digest FROM devices WHERE device=? AND owner_id=?',
                                             (device,owner)).fetchone()
                    if registration and registration['token_digest'] == alarm.credential:
                        alarms.append(dict(device_id=device,event_id=alarm.event_id,alarm_id=alarm.alarm_id,
                                           kind=alarm.kind,remaining_ms=max(1,int((alarm.expires-now)*1000))))
        return JSONResponse({'alarms':alarms},headers={'Cache-Control':'no-store'})

    @app.post('/api/alarms/stop')
    async def stop(body: StopAlarm, request: Request):
        with db() as c:
            camera = own_camera(request, body.device_id, c)
        key = (camera['owner_id'],camera['token_digest'],body.event_id,body.alarm_id)
        alarm = active.get(body.device_id)
        if alarm is None:
            receipt = receipts.get(body.device_id)
            if receipt and receipt[0] == key and receipt[1] > time.monotonic():
                return {'status':'stopped'}
        if (alarm is None or (alarm.owner,alarm.credential,alarm.event_id,alarm.alarm_id) != key
                or alarm.expires <= time.monotonic()):
            raise HTTPException(409,'This alarm has ended or its camera is disconnected.')
        try:
            if alarm.send_again:
                alarm.requested = True
                alarm.send_again = False
                await asyncio.wait_for(alarm.socket.send_json({'type':'stop_alarm','alarm_id':alarm.alarm_id}), 2)
            stopped = await asyncio.wait_for(asyncio.shield(alarm.acknowledgment), ACK_SECONDS)
        except asyncio.TimeoutError:
            alarm.send_again = True
            raise HTTPException(504,'The camera did not confirm that its alarm stopped.')
        except (WebSocketDisconnect, OSError, RuntimeError):
            raise HTTPException(409,'The camera disconnected before confirming the stop.')
        if not stopped:
            raise HTTPException(409,'The alarm ended or disconnected before the camera confirmed your request.')
        return {'status':'stopped'}

    @app.websocket('/api/device/alarm-control')
    async def device_control(socket: WebSocket):
        headers = socket.headers
        device = headers.get('x-device-id','')
        event = headers.get('x-event-id','')
        identifier = headers.get('x-alarm-id','')
        kind = headers.get('x-alarm-kind','')
        if (not re.fullmatch(DEVICE_ID,device) or not re.fullmatch(EVENT_ID,event)
                or not re.fullmatch(ALARM_ID,identifier) or kind not in ('suspicious','demo')):
            await socket.close(code=1008)
            return
        try:
            with db() as c:
                registration = registered(socket,device,c)
        except HTTPException:
            await socket.close(code=1008)
            return
        owner, credential = registration['owner_id'], registration['token_digest']
        alarm = None
        try:
            connected_at = time.monotonic()
            await socket.accept()
            started = await read_control(socket,5)
            ms = started.get('remaining_ms')
            if started.get('type') != 'sounding' or type(ms) is not int or not 1 <= ms <= MAX_ALARM_MS:
                return
            now = time.monotonic()
            for d in list(receipts):
                if receipts[d][1] <= now: del receipts[d]
            key = (owner,credential,event,identifier)
            if receipts.get(device,(None,))[0] == key:
                return
            # Supersede a broken connection only after the new one reports its actual timer.
            previous = active.get(device)
            if previous:
                if previous.connected_at > connected_at:
                    return
                previous.finish()
            receipts.pop(device,None)
            alarm = SoundingAlarm(socket,owner,credential,event,identifier,kind,connected_at,now+ms/1000,
                                  asyncio.get_running_loop().create_future())
            active[device] = alarm
            while active.get(device) is alarm:
                message = await read_control(socket,max(0,alarm.expires+ACK_SECONDS-time.monotonic()))
                if active.get(device) is not alarm:
                    break
                if message.get('alarm_id') != identifier:
                    continue
                if message.get('type') == 'alarm_finished':
                    break
                if message.get('type') == 'alarm_stopped' and alarm.requested:
                    with db() as c:
                        row = registered(socket,device,c)
                    if row['owner_id'] == owner and row['token_digest'] == credential:
                        receipts[device] = (key,time.monotonic()+MAX_ALARM_MS/1000)
                        alarm.finish(stopped=True)
                    break
        except (WebSocketDisconnect, ValueError, asyncio.TimeoutError, RuntimeError, OSError, HTTPException):
            pass
        finally:
            if alarm:
                if active.get(device) is alarm: del active[device]
                alarm.finish()
            with suppress(WebSocketDisconnect, RuntimeError, OSError):
                await socket.close()
