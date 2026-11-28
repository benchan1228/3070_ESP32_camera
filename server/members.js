(() => {
'use strict';
const $=id=>document.getElementById(id),make=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
let latest=null,busy=false;
const previews=new Set();
function message(text,error=false){$('members-message').textContent=text;$('members-message').className='message'+(error?' error':'');}
async function api(path,method='GET',body){
 const r=await fetch(path,{method,cache:'no-store',headers:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
 const v=await r.json().catch(()=>null);
 if(!r.ok)throw Error(typeof v?.detail==='string'?v.detail:'The dashboard returned HTTP '+r.status+'. Please try again.');
 if(v===null)throw Error('The dashboard sent an unreadable response. Please try again.');
 return v;
}
function btn(text,fn,cls){const b=make('button',text,cls);b.type='button';b.onclick=fn;return b;}
async function photoData(file){
 if(file.size>25*1024*1024)throw Error('Choose a photo smaller than 25 MB.');
 // Some Android galleries return pictures with an empty or generic MIME type.
 const header=new Uint8Array(await file.slice(0,12).arrayBuffer());
 const matches=(offset,bytes)=>bytes.every((byte,i)=>header[offset+i]===byte);
 let type;
 if(matches(0,[0xff,0xd8,0xff]))type='image/jpeg';
 else if(matches(0,[0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]))type='image/png';
 else if(matches(0,[0x52,0x49,0x46,0x46])&&matches(8,[0x57,0x45,0x42,0x50]))type='image/webp';
 else throw Error('Choose a JPEG, PNG or WebP photo.');
 let bitmap;
 try{bitmap=await createImageBitmap(file.slice(0,file.size,type),{imageOrientation:'from-image'});}
 catch{throw Error('Choose a JPEG, PNG or WebP photo that opens on this device.');}
 try{
  const scale=Math.min(1,1280/Math.max(bitmap.width,bitmap.height));
  const canvas=document.createElement('canvas');canvas.width=Math.round(bitmap.width*scale);canvas.height=Math.round(bitmap.height*scale);
  canvas.getContext('2d').drawImage(bitmap,0,0,canvas.width,canvas.height);
  return canvas.toDataURL('image/jpeg',.9).split(',')[1];
 }finally{bitmap.close();}
}
function renderMember(member){
 const card=make('article',undefined,'card'),face=member.face_enrollment||{sample_count:0};card.id='member-'+member.id;
 const head=make('div',undefined,'member-top'),title=make('div',undefined,'member-title');
 title.append(make('h3',member.display_name),make('span',!member.enabled?'Paused':face.active?'Face saved · '+face.sample_count+' photo'+(face.sample_count===1?'':'s'):'Face not added','badge'+(face.active?' active':'')));
 head.append(make('div',member.display_name.slice(0,1).toUpperCase(),'avatar'),title);card.append(head);
 const actions=make('div',undefined,'actions'),panel=make('section',undefined,'enroll-panel');panel.hidden=true;
 const edit=btn(face.sample_count?'Update face':'Add face',()=>{panel.hidden=!panel.hidden;},'primary');edit.disabled=!member.enabled||!latest.server_recognition_ready;
 const rename=make('form',undefined,'add-form rename');rename.hidden=true;
 const input=make('input');input.type='text';input.value=member.display_name;input.maxLength=80;input.required=true;input.setAttribute('aria-label','New name');
 const saveName=make('button','Save');saveName.type='submit';rename.append(input,saveName);
 rename.onsubmit=e=>{e.preventDefault();change(member,'PATCH',{display_name:input.value},'Name updated.');};
 actions.append(edit,btn('Rename',()=>{rename.hidden=!rename.hidden;if(!rename.hidden)input.focus();}),
  btn(member.enabled?'Pause':'Enable',()=>change(member,'PATCH',{enabled:!member.enabled},member.enabled?'Recognition paused for this member.':'Recognition enabled.')),
  btn('Delete',()=>{if(confirm('Delete '+member.display_name+' and their saved face templates?'))change(member,'DELETE',undefined,'Member and face templates deleted.');},'danger'));
 panel.append(make('h3',face.sample_count?'Update face photos':'Add face photos'),make('p','Choose 1–5 JPEG, PNG or WebP photos from your gallery or files. Each photo should show this person’s whole face clearly.','muted'));
 if(face.sample_count)panel.append(make('p','Saving replaces the previous face photos.','note'));
 let files=[],urls=[];
 const row=make('div',undefined,'photo-actions'),thumbs=make('div',undefined,'previews'),status=make('p','','panel-status');status.setAttribute('role','status');
 const library=make('input');library.type='file';library.accept='image/jpeg,image/png,image/webp';library.multiple=true;
 library.setAttribute('aria-label','Choose photos');status.setAttribute('role','status');
 function select(chosen){
  files=[...chosen];urls.forEach(u=>{URL.revokeObjectURL(u);previews.delete(u);});urls=[];thumbs.replaceChildren();
  for(const file of files){const img=make('img');img.alt='Selected face photo';img.src=URL.createObjectURL(file);urls.push(img.src);previews.add(img.src);thumbs.append(img);}
  save.disabled=!files.length;status.textContent=files.length?files.length+' photo'+(files.length===1?'':'s')+' selected.':'';
 }
 library.onchange=()=>{
  if(!library.files.length)return;
  if(library.files.length>5){library.value='';select([]);status.textContent='Choose up to five photos.';return;}
  select(library.files);
 };
 row.append(library);
 const save=btn('Save face',async()=>{
  if(busy||!files.length)return;busy=true;card.classList.add('busy');save.disabled=true;status.textContent='Checking and saving face photos…';
  try{
   const photos=[];
   for(const [index,file] of files.entries()){
    try{photos.push(await photoData(file));}
    catch(error){throw Error('Photo '+(index+1)+' ('+file.name+'). '+(error.name==='EncodingError'?'Choose a JPEG, PNG or WebP photo that opens on this device.':error.message));}
   }
   await api('/api/family/members/'+encodeURIComponent(member.id)+'/faces','POST',{photos});
   message('Face saved for '+member.display_name+'. Trigger a new camera burst to check for a match.');await reload();
  }catch(e){status.textContent=e.message;message(e.message,true);}
  finally{busy=false;card.classList.remove('busy');save.disabled=!files.length;}
 },'primary');save.disabled=true;
 panel.append(row,thumbs,status,save);card.append(actions,rename,panel);return card;
}
async function change(member,method,body,text){
 if(busy)return;busy=true;
 try{await api('/api/family/members/'+encodeURIComponent(member.id),method,body);message(text);await reload();}
 catch(e){message(e.message,true);}finally{busy=false;}
}
function showLatestCheck(check){
 const panel=$('latest-face-check');
 panel.replaceChildren(make('h3','Latest recorded face check'));
 if(!check){
  panel.append(make('p','No face check has been recorded yet. After saving photos, trigger a new camera burst and refresh when analysis finishes.','muted'));
  return;
 }
 const checked=check.frames_checked,withFace=check.frames_with_faces;
 const descriptions={
  confirmed:'A family face matched in at least two photos.',
  no_face:'No face was detected. Look toward the camera for the full burst and check that your face is visible in the original photos.',
  no_clear_face:'A face was detected, but no face was clear enough to compare. Move closer or improve the lighting.',
  no_match:'The visible faces did not match confidently. If a family member was present, try clearer reference photos from a similar angle.',
  insufficient_frames:'The camera burst did not provide a match in two photos. Keep your face visible through the burst.',
  not_enrolled:'There were no active reference photos to compare. Enable a member and save their face photos.',
  camera_unregistered:'This camera is not registered for family recognition.',
  unavailable:'The face check was unavailable for this burst. Check that the face models and the analysis worker are ready.'
 };
 panel.append(make('p',descriptions[check.status]||'The result of this face check is unavailable.'));
 const details=[];
 if(check.detected_at)details.push(new Date(check.detected_at).toLocaleString());
 if(check.device_id)details.push(check.device_id);
 if(Number.isInteger(checked)&&checked>0&&Number.isInteger(withFace))details.push('Face detected in '+withFace+' of '+checked+' photos');
 const usable=check.frames_with_usable_faces;
 if(Number.isInteger(usable)&&usable>=0&&usable<withFace&&withFace<=checked)
  details.push('Face usable for identification in '+usable+' of '+checked+' photos');
 if(details.length)panel.append(make('p',details.join(' · '),'muted'));
}
async function loadEvents(){
 const {items,latest_check}=await api('/api/family/events?limit=10'),container=$('family-events');container.replaceChildren();
 showLatestCheck(latest_check);
 if(!items.length){container.append(make('p','No recognised visits yet. After saving reference photos, face the camera through a new burst. Then refresh visits after analysis finishes.','empty'));return;}
 for(const item of items){
  const card=make('article',undefined,'card');
  const members=item.family_members||[];
  const names=members.map(m=>m.display_name).filter(Boolean);
  const outcome=item.family_outcome||item.status;
  const labels={exempted:'Family only · No alarm',suspicious:'Suspicious activity',review:'Manual review',discarded:'No alarm'};
  card.append(make('h3',names.length?names.join(', '):'Family recognised'),make('span',labels[outcome]||'Outcome unavailable','badge'+(outcome==='exempted'?' active':'')));
  for(const member of members){
   const count=member.frame_indices?.length||0;
   if(count)card.append(make('p',member.display_name+' matched in '+count+(count===1?' photo.':' photos.'),'muted'));
  }
  const time=item.detected_at||item.timestamp;card.append(make('p',time?new Date(time).toLocaleString():'Time unavailable','muted'));
  let hasPhotos=false;
  const linkPattern=outcome==='suspicious'?/^\/photos\/[a-f0-9]{64}\.jpg$/:
   outcome==='review'?/^\/api\/review\/[a-f0-9]{64}\/photo\?frame_index=[1-5]$/:
   /^\/api\/family\/events\/[a-zA-Z0-9_-]+\/photo\?frame_index=[1-5]$/;
  for(const [i,f] of (item.frames||[]).entries())if(!item.media_deleted && typeof f.photo_url==='string'&&linkPattern.test(f.photo_url)){
   hasPhotos=true;
   const a=make('a','Photo '+(f.photo_index||i+1));a.href=f.photo_url;a.target='_blank';a.rel='noopener';card.append(a);
  }
  if(hasPhotos && (outcome==='exempted'||outcome==='discarded'))card.append(btn('Delete photos',async()=>{
   if(busy||!confirm('Delete the photos for this visit?'))return;busy=true;
   try{await api('/api/family/events/'+encodeURIComponent(item.id||item.event_id||item.report_id),'DELETE');await loadEvents();}catch(e){message(e.message,true);}finally{busy=false;}
  },'text-button'));
  if(!hasPhotos)card.append(make('p','Photos are no longer available for this visit.','muted'));
  container.append(card);
 }
}
async function reload(){
 latest=await api('/api/family/members');previews.forEach(u=>URL.revokeObjectURL(u));previews.clear();
 const modes={offline:'The analysis worker is offline. Camera bursts will wait for it to start.',
  starting:'The analysis worker is starting.',cpu_review:'The worker is in manual-review mode. Start the GPU worker to recognise visits.',
  gpu_ready:'The analysis worker is ready to check new camera bursts.'};
 $('recognition-status').textContent=latest.server_recognition_ready?
  'Photo enrollment ready. '+(modes[latest.worker_state]||'Analysis worker status unavailable.'):
  'Photo enrollment is unavailable. Check the server’s face recognition models.';
 $('member-count').textContent='('+latest.members.length+')';$('member-list').replaceChildren(...latest.members.map(renderMember));
 if(!latest.members.length)$('member-list').append(make('p','No family members yet. Add a name, then save their face photos.','empty'));
 try{await loadEvents();}catch{$('family-events').replaceChildren(make('p','Could not load visits. Tap Refresh to retry.','muted'));}
}
$('refresh-visits').onclick=async e=>{
 const button=e.currentTarget;button.disabled=true;
 try{await loadEvents();}catch(error){message(error.message,true);}finally{button.disabled=false;}
};
$('member-create').onsubmit=async e=>{
 e.preventDefault();if(busy)return;busy=true;const form=e.currentTarget,b=form.querySelector('button');b.disabled=true;
 try{const result=await api('/api/family/members','POST',{display_name:form.elements.display_name.value});form.reset();await reload();
  const card=$('member-'+result.member.id);card.querySelector('.enroll-panel').hidden=false;card.scrollIntoView({behavior:'smooth',block:'center'});message('Name added. Save face photos below to enable recognition.');
 }catch(error){message(error.message,true);}finally{busy=false;b.disabled=false;}
};
$('refresh').onclick=async()=>{if(busy)return;busy=true;try{await reload();message('Updated.');}catch(e){message(e.message,true);}finally{busy=false;}};
(async()=>{try{if(await window.authReady)await reload();}catch(e){message(e.message,true);}})();
window.addEventListener('pagehide',()=>{previews.forEach(u=>URL.revokeObjectURL(u));});
})();
