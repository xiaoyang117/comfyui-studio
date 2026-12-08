import {el,section,hint} from './ui.js';

const percentage=value=>typeof value==='number' && Number.isFinite(value) ? Math.max(0,Math.min(100,value)) : null;
export function formatBytes(value){
  if(typeof value!=='number' || !Number.isFinite(value) || value<0)return '—';
  if(value<1024)return `${Math.round(value)} B`;
  const units=['KiB','MiB','GiB','TiB'];let n=value/1024,index=0;
  while(n>=1024 && index<units.length-1){n/=1024;index++;}
  return `${n>=100?n.toFixed(0):n.toFixed(1)} ${units[index]}`;
}
const percentText=value=>percentage(value)==null?'暂不可用':`${percentage(value).toFixed(1)}%`;
function metric(title){
  const value=el('strong',{}),detail=hint(''),bar=el('meter',{min:0,max:100,low:70,high:90,optimum:25,'aria-label':title});
  const node=el('article',{class:'device-metric'},el('span',{class:'device-label'},title),value,bar,detail);
  return {node,title,set(text,info,percent,nextTitle){
    if(nextTitle && nextTitle!==this.title){this.title=nextTitle;node.firstChild.textContent=nextTitle;bar.setAttribute('aria-label',nextTitle);}
    value.textContent=text;detail.textContent=info;
    const amount=percentage(percent);bar.hidden=amount==null;if(amount!=null)bar.value=amount;
    node.dataset.level=amount==null?'unknown':amount>=90?'high':amount>=70?'elevated':'normal';
  }};
}
function memoryText(memory){return `${formatBytes(memory?.used_bytes)} / ${formatBytes(memory?.total_bytes)}`;}

export class DeviceMonitorView {
  constructor(onChange=()=>{},options={}){
    this.onChange=onChange;this.request=options.request || this.fetchSample;
    this.setTimer=options.setTimer || ((...args)=>globalThis.setTimeout(...args));this.clearTimer=options.clearTimer || ((...args)=>globalThis.clearTimeout(...args));
    this.document=options.document || document;this.interval=5000;this.timeout=options.timeout || 12000;
    this.active=false;this.running=false;this.timer=null;this.controller=null;this.epoch=0;this.latest=null;
    this.status=hint('正在读取设备状态…');this.status.setAttribute('role','status');
    this.cpu=metric('服务器 CPU 负载');this.memory=metric('服务器内存');this.studio=metric('工作台自身');
    this.localCards=[];
    this.grid=el('div',{class:'device-grid'},this.cpu.node,this.memory.node,this.studio.node);
    this.cpu.set('读取中…','首次采样后，下一次更新显示 CPU 负载。',null);
    this.memory.set('读取中…','服务器已用内存 / 总内存',null);
    this.studio.set('读取中…','当前工作台进程的内存与 CPU',null);
    this.node=section('设备监控',this.status,this.grid);
    this.onVisibility=()=>{
      if(!this.active)return;
      if(this.document.hidden){this.pause();this.status.textContent='页面在后台，设备采样已暂停。';}
      else this.refresh();
    };
  }
  async fetchSample(signal){
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),this.timeout);
    const relay=()=>controller.abort();
    signal?.addEventListener('abort',relay,{once:true});
    try{
      let response=await fetch('/api/device-status',{signal:controller.signal,credentials:'same-origin'});
      if(response.status===401){
        const bootstrap=await fetch('/api/bootstrap?scope=workbench',{signal:controller.signal,credentials:'same-origin'});
        if(!bootstrap.ok)throw new Error('工作区已过期，请刷新网页');
        response=await fetch('/api/device-status',{signal:controller.signal,credentials:'same-origin'});
      }
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.error || '设备状态暂时无法读取');
      return data;
    }finally{
      clearTimeout(timeout);signal?.removeEventListener('abort',relay);
    }
  }
  start(){
    if(this.active)return;
    this.active=true;this.document.addEventListener('visibilitychange',this.onVisibility);
    if(!this.document.hidden)this.refresh();
  }
  pause(){
    this.epoch++;this.clearTimer(this.timer);this.timer=null;
    this.controller?.abort();this.controller=null;this.running=false;
  }
  stop(){
    this.active=false;this.pause();this.document.removeEventListener('visibilitychange',this.onVisibility);
  }
  async refresh(){
    if(!this.active || this.document.hidden || this.running)return;
    this.clearTimer(this.timer);this.timer=null;this.running=true;
    const epoch=this.epoch,controller=this.controller=new AbortController();
    try{
      const data=await this.request(controller.signal);
      if(epoch!==this.epoch || !this.active || this.document.hidden)return;
      this.latest=data;this.update(data);this.onChange(data,'ready');
    }catch(error){
      if(epoch!==this.epoch || !this.active || this.document.hidden || error.name==='AbortError')return;
      this.status.textContent=this.latest?'设备更新中断，正在显示上次采样。':'暂时无法读取设备状态，稍后自动重试。';
      this.onChange(this.latest,'error');
    }finally{
      if(epoch===this.epoch){
        this.running=false;this.controller=null;
        if(this.active && !this.document.hidden)this.timer=this.setTimer(()=>this.refresh(),this.interval);
      }
    }
  }
  update(data){
    const local=data.local || {},studio=local.studio || {},comfy=data.comfy || {};
    const cpu=percentage(local.cpu_percent),ownCpu=percentage(studio.cpu_percent);
    this.cpu.set(cpu==null?'等待下一次采样':percentText(cpu),cpu==null?'首次采样或暂时无法读取。':'整机 CPU 使用率',cpu);
    this.memory.set(memoryText(local.memory),`已使用 ${percentText(local.memory?.percent)} · 可用 ${formatBytes(local.memory?.available_bytes)}`,local.memory?.percent);
    this.studio.set(formatBytes(studio.memory_bytes),`工作台进程内存 · CPU ${ownCpu==null?'等待采样':percentText(ownCpu)}`,ownCpu);
    const localGpus=local.gpus || [];
    const gpus=localGpus.length ? localGpus : (comfy.devices || []);
    const fromLocal=localGpus.length>0;
    const signature=JSON.stringify([fromLocal,gpus.map(d=>[d.index,d.name])]);
    if(this.grid.dataset.devices!==signature){
      this.grid.dataset.devices=signature;
      this.localCards=gpus.map((device,idx)=>metric(gpus.length>1?`显存 · ${device.name || 'GPU '+(device.index??idx+1)}`:(device.name?`显存 · ${device.name}`:'显存')));
      this.grid.replaceChildren(this.cpu.node,this.memory.node,...this.localCards.map(item=>item.node),this.studio.node);
    }
    gpus.forEach((device,index)=>{
      const memory=device.memory || {};
      const detail=fromLocal?
        `已用 ${percentText(memory.percent)} · GPU 负载 ${percentText(device.utilization_percent)} · 温度 ${typeof device.temperature_c==='number'&&Number.isFinite(device.temperature_c)?Math.round(device.temperature_c)+'°C':'暂不可用'}`:
        `已用 ${percentText(memory.percent)}`;
      this.localCards[index].set(memoryText(memory),detail,memory.percent);
    });
    const stamp=new Date(data.sampled_at),time=Number.isNaN(stamp.getTime())?'未知时间':stamp.toLocaleTimeString('zh-CN',{hour12:false});
    this.status.textContent=`最近采样 ${time} · 每 5 秒更新`;
  }
}
