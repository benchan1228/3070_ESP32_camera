// Wire format remains PCM16 LE, mono, 16 kHz (compatible with existing firmware).
class CameraIntercom extends AudioWorkletProcessor {
  constructor() {
    super();
    this.enabled=false;this.capture=new Int16Array(640);this.offset=0;
    this.phase=0;this.sum=0;this.count=0;
    this.ring=new Float32Array(16000);this.write=0;this.read=0;
    this.buffered=0;this.position=0;this.playing=false;
    this.target=1920; // Start at 120 ms; increase after actual underruns, up to 240 ms.
    this.last=0;this.blend=0;this.anchor=0;
    this.fadeSamples=Math.max(1,Math.round(sampleRate*0.005));
    this.port.onmessage=({data})=>{
      if(data.type==='mic'){
        this.enabled=data.enabled;this.offset=0;this.phase=0;this.sum=0;this.count=0;
      }
      if(data.type==='clear'){
        this.buffered=0;this.read=this.write;this.position=0;this.playing=false;this.target=1920;
      }
      if(data.type!=='audio')return;
      if(!(data.bytes instanceof ArrayBuffer)||data.bytes.byteLength%2||data.bytes.byteLength>1280)return;
      const view=new DataView(data.bytes),length=view.byteLength/2;
      // Bound delay without throwing away the whole playback buffer.
      // Keep a contiguous tail and crossfade across the skipped region.
      if(this.buffered+length>6400){
        const discard=this.buffered+length-3840;
        this.read=(this.read+discard)%16000;this.buffered-=discard;
        this.position=0;this.anchor=this.last;this.blend=this.fadeSamples;
      }
      for(let i=0;i<length;i++){
        this.ring[this.write]=view.getInt16(i*2,true)/32768;
        this.write=(this.write+1)%16000;
      }
      this.buffered+=length;
    };
  }
  process(inputs,outputs) {
    const input=inputs[0]?.[0],output=outputs[0]?.[0];
    if(input&&this.enabled)for(const sample of input){
      this.sum+=sample;this.count++;this.phase+=16000;
      if(this.phase>=sampleRate){
        this.phase-=sampleRate;
        this.capture[this.offset++]=Math.round(Math.max(-1,Math.min(1,this.sum/this.count))*32767);
        this.sum=0;this.count=0;
        if(this.offset===640){
          const bytes=new ArrayBuffer(1280),view=new DataView(bytes);
          for(let i=0;i<640;i++)view.setInt16(i*2,this.capture[i],true);
          this.port.postMessage(bytes,[bytes]);this.offset=0;
        }
      }
    }
    if(output){
      if(!this.playing&&this.buffered>=this.target){
        this.playing=true;this.anchor=this.last;this.blend=this.fadeSamples;
      }
      for(let i=0;i<output.length;i++){
        if(this.playing&&this.buffered<2){
          this.playing=false;this.target=Math.min(3840,this.target+640);
          this.anchor=this.last;this.blend=this.fadeSamples;
        }
        let value=0;
        if(this.playing){
          const a=this.ring[this.read],b=this.ring[(this.read+1)%16000];
          value=a+(b-a)*this.position;this.position+=16000/sampleRate;
          while(this.position>=1&&this.buffered){
            this.position--;this.read=(this.read+1)%16000;this.buffered--;
          }
        }else if(this.last!==0&&this.blend===0){
          this.anchor=this.last;this.blend=this.fadeSamples;
        }
        if(this.blend>0){
          const mix=1-(--this.blend)/this.fadeSamples;
          value=this.anchor*(1-mix)+value*mix;
        }
        output[i]=value;this.last=value;
      }
    }
    return true;
  }
}
registerProcessor('camera-intercom',CameraIntercom);
