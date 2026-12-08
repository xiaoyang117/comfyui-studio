import {api,el,hint,state} from './ui.js';

const preference='studio.autoTranslation';
let enabled=false;
try{enabled=localStorage.getItem(preference)==='on';}catch{}
const cache=new Map(), pending=new Map(), refreshers=new WeakMap();

function translate(texts,token){
  const key=JSON.stringify([token,state.settings_version,texts]);
  if(cache.has(key))return Promise.resolve(cache.get(key));
  if(pending.has(key))return pending.get(key);
  const request=api('/api/translate',{texts}).then(({translations})=>{
    if(!Array.isArray(translations)||translations.length!==texts.length||
        translations.some(text=>typeof text!=='string'||!text.trim()))throw new Error('未取得有效译文');
    cache.set(key,translations);
    if(cache.size>64)cache.delete(cache.keys().next().value);
    return translations;
  }).finally(()=>pending.delete(key));
  pending.set(key,request);
  return request;
}

export function translationGroup(labels,toggleLabel='自动显示中文译文',{asButton=false,available=()=>state.config?.translation?.enabled===true}={}){
  function setEnabled(value){
    enabled=value;
    try{localStorage.setItem(preference,enabled?'on':'off');}catch{}
    for(const control of document.querySelectorAll('[data-auto-translation]')){
      if(control.tagName==='BUTTON')control.setAttribute('aria-pressed',String(enabled));
      else control.checked=enabled;
      refreshers.get(control)?.();
    }
  }
  const toggle=asButton
    ?el('button',{type:'button',class:'quiet translation-toggle','data-auto-translation':'','aria-pressed':String(enabled),onclick:()=>setEnabled(!enabled)},toggleLabel)
    :el('input',{type:'checkbox',checked:enabled,'data-auto-translation':'',onchange:e=>setEnabled(e.target.checked)});
  const status=hint('');
  status.setAttribute('role','status');
  status.hidden=true;
  const controls=el('div',{},asButton?toggle:el('label',{class:'check'},toggle,toggleLabel),status);
  const outputs=labels.map(()=>{
    const node=el('div',{class:'description hint',lang:'zh-CN'});
    node.hidden=true;
    return node;
  });
  let source=[], partial=false, revision=0;
  function message(text){status.textContent=text;status.hidden=!text;}
  function refresh(){
    const current=++revision;
    outputs.forEach(node=>{node.hidden=true;node.textContent='';});
    message('');
    if(!enabled)return;
    if(!available()){message('尚未启用中文翻译服务。');return;}
    const entries=source.map((text,index)=>[text,index]).filter(([text])=>typeof text==='string'&&text.trim());
    if(!entries.length)return;
    // Drawing and modal content are built before mounting; never request for a discarded view.
    queueMicrotask(async()=>{
      const token=state.token;
      const live=()=>revision===current&&controls.isConnected&&state.token===token;
      if(!live())return;
      message('正在获取中文译文…');
      try{
        const result=await translate(entries.map(([text])=>text),token);
        if(!live())return;
        result.forEach((text,i)=>{
          const index=entries[i][1],node=outputs[index];
          node.append(el('strong',{},labels[index]),el('div',{},text));
          node.hidden=false;
        });
        message(partial?'较长的说明仅翻译开头，完整内容请看原文。':'');
      }catch(error){
        if(live())message(error.message||'暂未取得译文，原文不受影响。');
      }
    });
  }
  refreshers.set(toggle,refresh);
  return {controls,outputs,update(texts,truncated=false){source=texts;partial=truncated;refresh();}};
}
