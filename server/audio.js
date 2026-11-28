(() => {
  'use strict';
  const section=document.createElement('section');
  section.className='gallery-section panel';section.style.padding='22px';
  section.innerHTML=`<h2>Live intercom</h2>
    <p class="notice">When the camera receives a demo alarm, detects suspicious activity or needs manual review, you have 90 seconds to start a call. Choose Start intercom when the camera shows Ready.</p>
    <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin:18px 0">
      <button id="talk-start" type="button" disabled>Start intercom</button>
      <span id="other-intercoms" hidden></span>
      <button id="talk-mic" type="button" hidden>Turn on microphone</button>
      <button id="talk-stop" type="button" hidden>End call</button>
      <button id="camera-sleep" type="button" aria-describedby="audio-ready sleep-availability" disabled>Put camera to sleep</button>
    </div>
    <p id="audio-ready" role="status">Checking camera…</p>
    <p id="sleep-availability" class="notice" hidden></p>
    <p id="talk-target" class="notice" hidden></p>
    <p id="talk-status" role="status" class="notice">Start a call to listen. Turn on your microphone when you want to speak.</p>
    <p id="talk-sound" class="notice" role="status"></p>
    <p id="sleep-feedback" class="notice" role="status" hidden></p>
    <p class="notice">An active call keeps the camera awake. Keep this page open while you talk. Your phone may pause audio when locked or in the background. Use headphones if you hear an echo. Live conversations are not saved.</p>
    <p class="notice">Five-second event recordings stay with their photos in history and manual review. Only suspicious events and events needing review keep their recordings, for up to 7 days.</p>`;
  document.querySelector('main').append(section);
  const $=id=>document.getElementById(id);
  let devices=[],call=null,starting=false,micStarting=false,checking=false,availabilityError=false,sleepSending=false,sleepWake=null;
  async function api(url,options={}) {
    const response=await fetch(url,{...options,signal:AbortSignal.timeout(10000)});
    const value=await response.json().catch(()=>({}));
    if(!response.ok)throw Error(typeof value.detail==='string'?value.detail:'Could not reach the dashboard.');
    return value;
  }
  function controls() {
    const ready=devices.filter(d=>d.available&&!d.busy);
    // The API orders by device ID. Prefer a live, free camera. If all are
    // offline, show the most recently heard camera's reported status.
    const camera=ready[0]||devices.find(d=>d.available)||devices.find(d=>d.sleep_available)||
      devices.reduce((best,d)=>!best||(d.last_seen||'')>(best.last_seen||'')?d:best,null);
    const startButton=$('talk-start');
    startButton.dataset.camera=camera?.id||'';
    startButton.textContent=ready.length>1?'Call '+camera.id:'Start intercom';
    const others=$('other-intercoms');
    const extra=ready.slice(1);
    if(extra.length!==others.children.length||extra.some((d,i)=>others.children[i].dataset.camera!==d.id)){
      others.replaceChildren(...extra.map(d=>{
        const button=document.createElement('button');
        button.type='button';button.dataset.camera=d.id;button.textContent='Call '+d.id;
        button.onclick=()=>start(d.id);
        return button;
      }));
    }
    others.hidden=!!call||starting||availabilityError||!extra.length;
    const target=$('talk-target');
    const visibleId=call?.deviceId||(devices.length>1&&ready.length<=1&&camera?.id);
    target.hidden=!visibleId;target.textContent=visibleId?'Camera: '+visibleId:'';
    $('talk-start').hidden=!!call||starting;
    $('talk-start').disabled=!camera?.available||camera?.busy||availabilityError||starting;
    $('talk-stop').hidden=!call&&!starting;
    $('talk-mic').hidden=!call;$('talk-mic').disabled=micStarting||starting||!call?.node;
    $('talk-mic').textContent=call?.stream?'Mute microphone':'Turn on microphone';
    const selected=call?devices.find(d=>d.id===call.deviceId):camera;
    if(sleepWake&&selected&&!sleepSending&&(selected.id!==sleepWake.deviceId||(selected.wake_id&&selected.wake_id!==sleepWake.wakeId))){
      $('sleep-feedback').hidden=true;sleepWake=null;
    }
    const sleep=$('camera-sleep');
    sleep.dataset.camera=selected?.id||'';sleep.dataset.wake=selected?.wake_id||'';
    sleep.textContent=sleepSending?'Requesting sleep…':(devices.length>1&&selected?'Put '+selected.id+' to sleep':'Put camera to sleep');
    sleep.disabled=sleepSending||starting||availabilityError||!selected?.supports_sleep||!selected?.wake_id||
      (!(selected.sleep_available??selected.available)&&selected.state!=='sleep_unconfirmed')||(selected.busy&&!call);
    const needsFirmware=!availabilityError&&selected?.available&&!selected.supports_sleep;
    const sleepHint=$('sleep-availability');
    sleepHint.hidden=!needsFirmware;
    sleepHint.textContent=needsFirmware?'To enable sleep, upload the intercom sleep firmware to this ESP32 and trigger the PIR again.':'';
    sleep.title=sleepHint.textContent;
    const sleepStates={sleep_requested:'Waiting for the camera to acknowledge sleep…',
      sleep_unconfirmed:'Sleep was not confirmed. You can retry while the camera is connected.',
      waiting_for_alarm:'Sleep accepted. The camera will finish its alarm check or active alarm first.',
      closing:'Sleep accepted. The camera is preparing to sleep.'};
    if(selected&&sleepStates[selected.state]){$('audio-ready').textContent=sleepStates[selected.state];return;}
    if(call){
      $('audio-ready').textContent=call.connected?(call.cameraReady?'Connected — live intercom':'Camera connection lost — reconnecting…'):'Connecting to the intercom…';return;
    }
    let message='No camera registered.';
    if(availabilityError)message='Server unreachable — retrying…';
    else if(camera){
      const states={ready:camera.busy?'In use — another browser has an active call.':'Ready — start the intercom to listen.',sleeping:'Sleeping — the next motion starts a new capture.',uploading:'Busy — capturing or uploading photos and audio.',error:'Audio hardware unavailable — check the Serial Monitor.',offline:camera.busy?'Offline — waiting for the camera to rejoin its call.':'Offline — no live camera connection.',update_required:'Firmware update needed — upload the new Arduino sketch for two-way audio.',
        event_update_required:'Camera online — update its firmware to enable calls for demo alarms, suspicious activity and manual review.',
        event_closed:'Intercom closed for this event. The next demo alarm, suspicious event or event needing manual review can open a new call window.'};
      message=states[camera.state]||states.offline;
    }
    $('audio-ready').textContent=message;
  }
  async function requestSleep(){
    const button=$('camera-sleep');
    if(button.disabled||sleepSending)return;
    const deviceId=button.dataset.camera,wakeId=button.dataset.wake;
    sleepWake={deviceId,wakeId};
    const feedback=$('sleep-feedback');
    feedback.hidden=false;feedback.textContent='Requesting sleep for '+deviceId+'…';
    sleepSending=true;controls();
    try{
      const result=await api('/api/intercom/sleep',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({device_id:deviceId,wake_id:wakeId})});
      if(result.status!=='accepted')throw Error('The camera has not confirmed the request.');
      if(call?.deviceId===deviceId)await stop('Call ended. The camera accepted the sleep request.');
      feedback.textContent=result.state==='waiting_for_alarm'?'Sleep accepted. The camera will finish its alarm first.':'Camera acknowledged the sleep request.';
    }catch(error){feedback.textContent=error.message||'Sleep was not confirmed. Check the camera status.';}
    finally{sleepSending=false;await refreshDevices();controls();}
  }
  async function refreshDevices() {
    if(checking)return;checking=true;
    try{
      devices=(await api('/api/intercom/devices')).devices;availabilityError=false;
    }catch{availabilityError=true;}
    finally{checking=false;controls();} // An unrelated status request cannot end a call.
  }
  function mute(c){
    c.node?.port.postMessage({type:'mic',enabled:false});c.source?.disconnect();c.source=null;
    c.stream?.getTracks().forEach(t=>{t.onended=null;t.stop();});c.stream=null;
  }
  async function stop(message='Call ended. Your microphone is off.'){
    starting=false;const c=call;call=null;
    if(c){
      clearInterval(c.heartbeat);clearTimeout(c.retry);mute(c);
      if(c.socket?.readyState===WebSocket.OPEN)c.socket.send(JSON.stringify({type:'stop'}));
      c.socket?.close();c.node?.disconnect();c.context?.close().catch(()=>{});
      if(c.sid)api('/api/intercom/'+c.sid+'/stop',{method:'POST',keepalive:true}).catch(()=>{});
    }
    $('talk-status').textContent=message;$('talk-sound').textContent='';controls();refreshDevices();
  }
  function connect(c){
    if(call!==c)return;
    const url=new URL('/api/intercom/browser/'+c.sid,location.href);url.protocol=location.protocol==='https:'?'wss:':'ws:';
    const ws=new WebSocket(url);ws.binaryType='arraybuffer';c.socket=ws;
    ws.onopen=()=>{if(call===c)ws.send(JSON.stringify({csrf:c.csrf}));else ws.close();};
    ws.onmessage=({data})=>{
      if(call!==c||c.socket!==ws)return;c.lastContact=Date.now();
      if(data instanceof ArrayBuffer){
        c.lastSound=Date.now();c.node.port.postMessage({type:'audio',bytes:data},[data]);
        $('talk-sound').textContent='Receiving live camera audio.';return;
      }
      let value;try{value=JSON.parse(data);}catch{return;}
      if(value.type==='ended'){stop(value.reason||'Call ended.');return;}
      if(value.type==='connected'||value.type==='pong'){c.connected=true;c.cameraReady=value.camera_ready;}
      if(value.type==='camera')c.cameraReady=value.ready;
      if(!c.cameraReady)c.node.port.postMessage({type:'clear'});controls();
    };
    ws.onclose=()=>{
      if(call!==c||c.socket!==ws)return;
      c.connected=false;c.cameraReady=false;c.node.port.postMessage({type:'clear'});controls();
      c.retry=setTimeout(()=>connect(c),1500);
    };
    ws.onerror=()=>{}; // onclose handles retry; never stop on a single error.
  }
  async function start(deviceId){
    if(call||starting||availabilityError||!devices.some(d=>d.id===deviceId&&d.available&&!d.busy))return;
    const c={deviceId,sid:null,stream:null,context:null,node:null,connected:false,cameraReady:false,lastContact:Date.now(),lastSound:0};
    call=c;starting=true;controls();
    try{
      if(!isSecureContext||!window.AudioWorkletNode)throw Error('Open the HTTPS dashboard in Chrome to use live audio.');
      c.context=new AudioContext();await c.context.resume();
      await c.context.audioWorklet.addModule('/audio-worklet.js?v=audiofix2');if(call!==c)return;
      c.node=new AudioWorkletNode(c.context,'camera-intercom',{outputChannelCount:[1]});c.node.connect(c.context.destination);
      c.node.port.onmessage=({data})=>{
        if(call===c&&c.stream&&c.connected&&c.cameraReady&&c.socket?.readyState===WebSocket.OPEN&&c.socket.bufferedAmount<12800)c.socket.send(data);
        // Skip late speech during congestion; keep the microphone enabled.
      };
      c.context.onstatechange=()=>{if(call===c&&['suspended','interrupted'].includes(c.context.state))$('talk-sound').textContent='Audio paused by your browser — tap here to resume.';};
      c.csrf=(await api('/api/auth/me')).csrf;
      if(call!==c)return;
      const result=await api('/api/intercom/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device_id:c.deviceId})});
      c.sid=result.session_id;
      if(call!==c){api('/api/intercom/'+c.sid+'/stop',{method:'POST'}).catch(()=>{});return;}
      c.lastContact=Date.now();connect(c);
      c.heartbeat=setInterval(()=>{
        if(call!==c)return;
        if(Date.now()-c.lastContact>30000){stop('Connection was lost for 30 seconds. Reconnect when the camera is Ready.');return;}
        if(c.socket?.readyState===WebSocket.OPEN)c.socket.send(JSON.stringify({type:'ping'}));
        if(Date.now()-c.lastContact>12000&&c.socket?.readyState===WebSocket.OPEN)c.socket.close();
        if(c.lastSound&&Date.now()-c.lastSound>5000)$('talk-sound').textContent='Waiting for camera audio…';
      },4000);
      $('talk-status').textContent='Listening. Your microphone is off — turn it on to speak. The call stays active until you end it.';
    }catch(error){if(call===c)await stop(error.message);}
    finally{if(call===c)starting=false;controls();}
  }
  async function toggleMic(){
    const c=call;if(!c||micStarting)return;
    if(c.stream){mute(c);$('talk-status').textContent='Listening. Your microphone is muted.';controls();return;}
    micStarting=true;controls();
    try{
      await c.context.resume();
      const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true},video:false});
      if(call!==c){stream.getTracks().forEach(t=>t.stop());return;}
      c.stream=stream;
      // Device activation can interrupt the shared audio context. Resume after
      // capture is available, keeping the camera playback node connected.
      await c.context.resume();
      if(call!==c){stream.getTracks().forEach(t=>t.stop());return;}
      c.source=c.context.createMediaStreamSource(stream);c.source.connect(c.node);c.node.port.postMessage({type:'mic',enabled:true});
      stream.getAudioTracks()[0].onended=()=>{if(call===c){mute(c);controls();$('talk-status').textContent='Microphone disconnected. You can still listen.';}};
      $('talk-status').textContent='Microphone on — speak now. You can hear the camera at the same time.';
    }catch(error){if(call===c){mute(c);$('talk-status').textContent=error.name==='NotAllowedError'?'Microphone permission denied. Allow it in browser settings; listening is still on.':error.message;}}
    finally{micStarting=false;controls();}
  }
  $('talk-start').onclick=()=>start($('talk-start').dataset.camera);$('talk-stop').onclick=()=>stop();$('talk-mic').onclick=toggleMic;
  $('camera-sleep').onclick=requestSleep;
  $('talk-sound').onclick=()=>call?.context.resume();
  window.addEventListener('pagehide',()=>stop());refreshDevices();setInterval(refreshDevices,5000);
})();
