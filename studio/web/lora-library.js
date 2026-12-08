import {el,button,input,row,hint,section,notice,doAction,dialog} from './ui.js';

const PAGE_SIZE=24;
export const loraPath=name=>name.replace(/\\/g,'/');

function confirmDeletion(file,revision,ctx,reload){
  const box=dialog('删除 LoRA 文件',el('div',{class:'stack'},
    el('p',{},'将永久删除：'+file.filename),hint('只删除配置的库里的模型文件。会移除该文件的模型适配，历史下载记录和激活词保留。')), [
    button('确认删除',e=>doAction(e.currentTarget,async()=>{
      const result=await ctx.request('/api/lora-file/delete',{filename:file.filename,location:file.location,
        settings_version:revision,confirm:true});
      if(!ctx.signal.aborted){box.close();notice(result.message);await reload();}
    }),'primary')]);
  const abort=()=>box.close();ctx.signal.addEventListener('abort',abort,{once:true});
  box.addEventListener('close',()=>ctx.signal.removeEventListener('abort',abort),{once:true});
}

// The core and market surfaces share a simple inventory; only the market adds editing and handoff.
export function renderLibrary(root,ctx,{toolbar=null,loadExtra,extraControls,emptyHint}={}){
  let data=null, extra=null, query='', page=0, read=0;
  const target=el('div',{class:'stack'}), warning=el('div',{class:'stack','aria-live':'polite'}), pager=el('div',{class:'actions'});
  const open=new Set();
  const render=()=>{
    if(!data||ctx.signal.aborted)return;
    const term=loraPath(query.trim()).toLowerCase();
    const files=data.items.filter(file=>loraPath(file.filename).toLowerCase().includes(term))
      .sort((left,right)=>left.filename.localeCompare(right.filename));
    const pages=Math.max(1,Math.ceil(files.length/PAGE_SIZE));page=Math.min(page,pages-1);
    target.replaceChildren(...files.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE).map(file=>{
      const id=file.location+':'+file.filename;
      const actions=el('div',{class:'actions'}, file.managed?button('删除文件',()=>confirmDeletion(file,data.settings_version,ctx,load),'quiet'):null);
      const card=el('details',{class:'subform lora-entry',ontoggle:e=>e.target.open?open.add(id):open.delete(id)},
        el('summary',{class:'prompt-filename'},loraPath(file.filename)),el('div',{class:'stack'},
          hint(file.portable?'便携库':file.recognized?'ComfyUI 已识别':'未确认识别'),
          hint('适用预设：'+(file.presets.join('、')||'未分配')),
          file.managed?null:hint('未在工作台配置的 LoRA 目录中找到，仅可查看。'),
          actions,extraControls?.(file,extra,data,load)));
      card.open=open.has(id);return card;
    }));
    if(!files.length)target.append(hint(query?'没有匹配的 LoRA。':emptyHint||'没有可查看的 LoRA。'));
    pager.replaceChildren(...(pages>1?[button('上一页',()=>{page--;render();},'quiet',page===0),
      hint(`${page+1} / ${pages}`),button('下一页',()=>{page++;render();},'quiet',page===pages-1)]:[]));
  };
  async function load(){
    const serial=++read;
    warning.replaceChildren(hint('正在读取 LoRA…'));
    try{
      const result=await ctx.request('/api/lora-file/library');
      const additional=loadExtra?await Promise.resolve().then(loadExtra).catch(error=>({error:error.message})):null;
      if(ctx.signal.aborted||serial!==read)return;
      data=result;extra=additional;warning.replaceChildren(...[result.warning,extra?.error].filter(Boolean).map(hint));render();
    }catch(error){if(!ctx.signal.aborted&&serial===read)warning.replaceChildren(hint('无法读取 LoRA：'+error.message));}
  }
  root.replaceChildren(...[toolbar,section('LoRA 列表',el('div',{class:'stack'},
    row('筛选 LoRA',input('',v=>{query=v;page=0;render();},{type:'search',placeholder:'LoRA 文件名'})),
    el('div',{class:'actions'}, button('刷新 LoRA 列表',e=>doAction(e.currentTarget,load),'quiet')),
    warning,target,pager))].filter(Boolean));
  return load();
}

export function mount(root,ctx){return renderLibrary(root,ctx);}
