// Browser contract for general workbench extensions. Independent of model plugins.
import {api,state,el,hint,button,select,row,dialog} from './ui.js';
export {el,button,input,check,row,grid,select,hint,section,dialog,notice,doAction} from './ui.js';
export {translationGroup} from './translation.js';
export const apiVersion=2;

function visibleState(){
  // A stable projection: visiting a model page first must not change a general
  // plugin's contract, nor copy model schemas and settings on every snapshot.
  const {jobs,downloads,active,bindings,access,shared_workspace,statuses,download_statuses}=state;
  return structuredClone({jobs:jobs.map(({page,...record})=>record),downloads,active,bindings,access,
    shared_workspace,statuses,download_statuses});
}

// Descriptors are scoped to one feature and a particular shared draft revision.
// No dependency on the model page/DOM: a material plugin can also render its own picker.
function positions(kind,mode,draft){
  if(mode.slotError)throw new Error(mode.slotError);
  const choices=[];
  const add=(label,slot,op,position)=>{
    const placement={slot,op,schema:mode.slotSchema};
    if(position!==undefined)placement.position=position;
    choices.push({label,placement});
  };
  if(kind==='lora')return (mode.loraSlots||[]).map(({op,label})=>({label,
    placement:{kind:'lora',slot:'modelLoRA',op,schema:mode.slotSchema}}));
  const slots=kind==='text'?mode.textSlots:mode.imageSlots;
  const labelFor=s=>slots.some(other=>other.key!==s.key && other.title===s.title)?`${s.title} [${s.key}]`:s.title;
  if(kind==='text'){
    for(const s of slots){
      const {key}=s,title=labelFor(s);
      add('替换 · '+title,key,'replace');add('追加 · '+title,key,'append');
    }
  }else if(kind==='image'){
    const refs=draft.refs||[],limit=mode.imageLimit;
    for(const s of slots){
      const {key,bind,position}=s,title=labelFor(s);
      const vision=bind==='visionImages';
      if(!vision&&(limit<1+refs.length||(bind!=='source'&&!draft.source)))continue;
      if(vision||(bind==='refs'&&position===undefined)){
        const list=vision?(draft.visionImages||[]):refs, canInsert=list.length<s.limit;
        for(const [i,ref] of list.entries()){
          if(canInsert)add(`插在${title} ${i+1} 之前`,key,'insert',i+1);
          add(`替换${title} ${i+1}（${ref.name||'已有图片'}）`,key,'replace',i+1);
        }
        if(canInsert)add(`添加到末尾 · ${title} ${list.length+1}`,key,'insert',list.length+1);
      }else{
        if(bind==='refs' && position>refs.length+1)continue; // Never shift another named role or leave holes.
        const asset=bind==='refs'?refs[position-1]:draft[bind];
        add(asset?`替换 · ${title}（${asset.name||'已有图片'}）`:`添加 · ${title}`,key,asset?'replace':'insert');
      }
    }
  }else throw new Error('素材类型必须是 text、image 或 lora');
  return choices;
}

// Bridge for plugins that have their own UI (or no UI). Only resolve declared, writable positions.
function imagePlacement(mode,draft,{to,replace,before}){
  if(!['direct','vlm'].includes(to)||[replace,before].some(n=>n!==undefined&&(!Number.isSafeInteger(n)||n<1))
    ||(replace!==undefined&&before!==undefined))throw new Error('请选择直接图生图或 VLM 入口，以及一个有效的图片序号（从 1 开始）');
  const vision=to==='vlm', count=vision?(draft.visionImages||[]).length:(draft.source?1+(draft.refs||[]).length:0);
  const index=replace??before??count+1, op=replace!==undefined?'replace':'insert';
  if((replace!==undefined||before!==undefined)&&index>count)throw new Error('选定的图片不存在');
  if(!vision&&before===1)throw new Error('原图是固定位置，不能向前插队；可以替换原图');
  const bind=vision?'visionImages':index===1?'source':'refs';
  const pos=vision?index:index-1;
  const choice=positions('image',mode,draft).find(({placement:p})=>{
    const s=mode.imageSlots.find(s=>s.key===p.slot);
    return s.bind===bind&&p.op===op&&(bind==='source'||(s.position??p.position)===pos);
  });
  if(!choice)throw new Error('所选入口没有开放这个位置，或图片已满；未改动其他入口');
  return choice.placement;
}

async function pickPosition(kind,mode,draft,signal){
  if(signal.aborted)return null;
  const choices=positions(kind,mode,draft);
  if(!choices.length)throw new Error('当前生成方式没有可用的写入位置');
  return new Promise(resolve=>{
    let chosen=null;
    const confirm=button('使用此位置',()=>{
      if(list.value==='')return;
      chosen=choices[Number(list.value)].placement;box.close();
    },'primary',true);
    const list=select([['请选择位置',''],...choices.map((c,i)=>[c.label,String(i)])],'',v=>{confirm.disabled=v==='';});
    const box=dialog('选择写入位置',el('div',{class:'stack'},row('素材位置',list),
      hint(kind==='image'?'图生图与识图参考分别编号。替换原图会清除旧蒙版，识图参考不影响原图。':'追加保留已有文字，替换只改选中的文字框。')),[confirm]);
    box.setAttribute('aria-label','选择写入位置');
    const abort=()=>box.close();
    signal.addEventListener('abort',abort,{once:true});
    box.addEventListener('close',()=>{signal.removeEventListener('abort',abort);resolve(signal.aborted?null:chosen);},{once:true});
  });
}

export function openExtension(page,{beforeDraft,afterDraft,activeModule=null}={}){
  const node=el('div',{class:'stack'},hint('正在打开插件页…'));
  const controller=new AbortController(), {signal}=controller;
  const listeners=new Set();
  let cleanup, sending=false, lastPicked=null;
  function dispose(fn){
    if(typeof fn==='function')Promise.resolve().then(fn).catch(error=>console.error('插件页面清理失败',error));
  }
  function close(){
    if(signal.aborted)return;
    controller.abort();listeners.clear();dispose(cleanup);
  }
  function notify(){
    for(const fn of listeners){
      // Give each listener its own copy; do not let an extension mutate the host's state.
      try{Promise.resolve(fn(visibleState())).catch(console.error);}catch(error){console.error(error);}
    }
  }
  function localPath(path,prefixes){
    const url=new URL(path,location.origin);
    if(url.origin!==location.origin||!prefixes.some(prefix=>url.pathname.startsWith(prefix)))throw new Error('只支持当前工作台的接口或资源地址');
    return url.pathname+url.search;
  }
  function request(path,data,method,{signal:extra}={}){
    const local=localPath(path,['/api/']);
    const url=new URL(local,location.origin);
    if(decodeURIComponent(url.pathname).replace(/\/+$/,'')==='/api/draw'){
      throw new Error('生图请在模型模块中确认并提交');
    }
    // Ordinary task queries should not run model callbacks as a side effect.
    if(['/api/bootstrap','/api/snapshot'].includes(url.pathname)&&!url.searchParams.has('scope')){
      url.searchParams.set('scope','workbench');
    }
    return api(url.pathname+url.search,data,method,{signal:extra?AbortSignal.any([signal,extra]):signal});
  }
  async function blob(path){
    const url=localPath(path,['/api/','/images/','/inputs/','/extensions/']);
    const response=await fetch(url,{credentials:'same-origin',signal});
    if(!response.ok)throw new Error('读取资源失败：'+response.status);
    return response.blob();
  }
  // Explicit draft handoffs use host HTTP contracts, never a model module import.
  function draftPath(key){
    if(typeof key!=='string'||!/^[a-z][a-z0-9_]*$/.test(key))throw new Error('无效的模型模块标识');
    if(!state.shared_workspace)throw new Error('只有共享工作台支持模型草稿交接');
    return '/api/model-drafts/'+key;
  }
  // Resolve the current module configuration once; uploads happen only after an exact placement exists.
  async function putMaterial(key,material,locate){
    if(!key)throw new Error('请先打开目标模型页，或由插件指定接收模块');
    const {draft,revision,mode}=await drafts.current(key);
    if(!mode)throw new Error('请先在模型模块选择要使用的配置');
    const place=locate(mode,draft);
    const value=material instanceof Blob?await drafts.upload(material):material;
    const saved=await drafts.update(key,{placements:[{...place,value}]},revision);
    return {...saved,module:key};
  }
  const drafts=Object.freeze({
    activeModule,
    targets:()=>request('/api/model-drafts'),
    modules:()=>request('/api/model-drafts?scope=modules'),
    async current(key,{lora}={}){const path=draftPath(key);await beforeDraft?.(key);
      return request(path+'/inputs'+(lora===undefined?'':'?lora='+encodeURIComponent(lora)));},
    positions, pickPosition:(kind,mode,draft)=>pickPosition(kind,mode,draft,signal),
    async putImage(image,options={}){
      if(!(image instanceof Blob)&&!(typeof image?.id==='string'&&/^[a-f0-9]{32}$/.test(image.id)))throw new Error('请提供图片文件或已上传的工作台图片');
      if(Object.keys(options).some(k=>!['module','to','replace','before'].includes(k)))throw new Error('不支持的图片位置选项');
      return putMaterial(options.module??activeModule,image,(mode,draft)=>imagePlacement(mode,draft,options));
    },
    async putText(text,{to,append=false,module,...other}={}){
      if(typeof text!=='string'||typeof to!=='string'||!to||typeof append!=='boolean'||Object.keys(other).length)throw new Error('请提供文字和目标文字框标识');
      return putMaterial(module??activeModule,text,(mode,draft)=>{
        const choice=positions('text',mode,draft).find(({placement:p})=>p.slot===to&&p.op===(append?'append':'replace'));
        if(!choice)throw new Error('当前模型没有开放这个文字框；未改动其他文字框');
        return choice.placement;
      });
    },
    sendLora(filename){return drafts.send({kind:'lora',filename});},
    async send(material,{appendSeparator=''}={}){
      if(signal.aborted)return null;
      if(typeof appendSeparator!=='string')throw new Error('文字分隔符必须是字符串');
      if(!state.shared_workspace)throw new Error('只有共享工作台支持模型草稿交接');
      if(sending)throw new Error('请先完成或关闭当前的素材选择窗口');
      sending=true;
      try{
        const {sendMaterial}=await import('./draft-handoff.js');
        const saved=await sendMaterial(drafts,material,activeModule??lastPicked,signal,appendSeparator);
        if(saved)lastPicked=saved.module;
        return saved;
      }finally{sending=false;}
    },
    async upload(file,name=file?.name){
      if(!(file instanceof Blob))throw new Error('请提供图片文件');
      const asset=await request('/api/upload',file);
      return name?{...asset,name:String(name)}:asset;
    },
    async read(key){const path=draftPath(key);await beforeDraft?.(key);return request(path);},
    async update(key,change,revision){
      const path=draftPath(key);await beforeDraft?.(key);
      const result=await request(path+'/edit',{change,revision});
      afterDraft?.(key,structuredClone(result));return result;
    },
    open(key){draftPath(key);if(!signal.aborted)location.hash='#models/'+key;},
  });
  const ctx=Object.freeze({
    apiVersion, plugin:page.plugin, page:page.key, signal, request, blob, drafts, getState:visibleState,
    openDownloadedLora:id=>{
      const job=state.downloads.find(item=>item.id===id&&item.status==='ready');
      if(!job?.lora_name)throw new Error('该下载尚未就绪，请刷新下载记录');
      return drafts.sendLora(job.lora_name);
    },
    call:(name,body={})=>{
      if(!/^[a-z][a-z0-9_-]{0,63}$/.test(name))throw new Error('无效的插件操作名');
      return request(`/api/extensions/${page.plugin}/${name}`,body,'POST');
    },
    onSnapshot:fn=>{if(!signal.aborted)listeners.add(fn);return ()=>listeners.delete(fn);},
    navigate:route=>{if(!signal.aborted)location.hash='#'+String(route).replace(/^#/,'');},
    assetUrl:name=>(page.assetBase||`/extensions/${page.plugin}/assets/`)+name.split('/').map(encodeURIComponent).join('/'),
  });
  (async()=>{
    try{
      const module=await import(page.entry);
      if(signal.aborted)return;
      if(typeof module.mount!=='function')throw new Error('插件页缺少 mount()');
      node.replaceChildren();
      const fn=await module.mount(node,ctx);
      if(signal.aborted)dispose(fn);else cleanup=fn;
    }catch(error){
      if(!signal.aborted){close();node.replaceChildren(hint('插件页未能打开：'+error.message));}
    }
  })();
  return {node,close,notify};
}
