// Pick a destination in the current model draft, never a checkpoint, preset or workflow.
import {el,button,select,row,hint,dialog} from './ui.js';

function imageGroup(title,description,slots,choices,draft,choose){
  if(!slots.length)return null;
  const main=[], replacements=[], more=[];
  for(const {label,placement:p} of choices){
    const s=slots.find(s=>s.key===p.slot);
    if(!s)continue;
    const list=s.bind==='visionImages'?draft.visionImages||[]:s.bind==='refs'&&!s.position?draft.refs||[]:null;
    const ordinary=s.key===s.bind||s.bind==='visionImages', atEnd=list&&p.op==='insert'&&p.position===list.length+1;
    let text=label;
    if(ordinary&&list){
      if(atEnd)text='添加图片';
      else if(p.op==='replace')text=`替换第 ${p.position+(s.bind==='refs'?1:0)} 张 · ${list[p.position-1].name||'已有图片'}`;
      else text=`插在第 ${p.position+(s.bind==='refs'?1:0)} 张之前`;
    }else if(ordinary&&s.bind==='source'){
      text=p.op==='insert'?'添加原图':`替换原图 · ${draft.source?.name||'已有图片'}`;
    }
    const action=button(text,()=>choose(p),'quiet');
    if(s.bind==='mask'||(list&&p.op==='insert'&&!atEnd))more.push(action);
    else if(p.op==='replace')replacements.push(action);
    else main.push(action);
  }
  return el('fieldset',{class:'handoff-group'},el('legend',{},title),hint(description),
    el('div',{class:'actions'},...main,...replacements),
    more.length?el('details',{},el('summary',{},'更多位置'),el('div',{class:'actions'},...more)):null,
    !main.length&&!replacements.length&&!more.length?hint('当前没有可写位置，请在模型页检查图片数量及原图。'):null);
}

function choose(drafts,kind,modules,preferred,warning,signal,value){
  if(signal.aborted)return Promise.resolve(null);
  if(!modules.length)throw new Error('没有可用的模型模块。');
  return new Promise(resolve=>{
    let ticket=0, result=null;
    const selected=modules.find(m=>m.key===preferred) || (!preferred&&modules.length===1?modules[0]:null);
    const label=m=>modules.some(n=>n.key!==m.key&&n.title===m.title)?`${m.title} [${m.key}]`:m.title;
    const module=select([['请选择接收素材的模块',''],...modules.map(m=>[label(m),m.key])],selected?.key||'',()=>{selector.open=!module.value;load();},{'aria-label':'接收模块'});
    const summary=el('summary',{}),selector=el('details',{},summary,row('接收模块',module));
    selector.open=!selected;
    const receiver=modules.length===1&&selected?hint('接收模块：'+label(selected)):selector;
    const content=el('div',{class:'stack','aria-live':'polite'});
    const title={image:'图片放到哪里？',text:'文字放到哪里？',lora:'LoRA 放到哪里？'}[kind];
    const box=dialog(title,el('div',{class:'stack'},warning&&el('p',{role:'alert'},warning),receiver,content));
    box.setAttribute('aria-label',title);
    async function load(){
      const id=++ticket, target=modules.find(m=>m.key===module.value);
      summary.textContent=target?'接收模块：'+label(target)+' · 更换':'选择接收模块';
      content.replaceChildren(hint(target?'正在读取当前草稿…':'请选择接收素材的模型模块。'));
      if(!target)return;
      try{
        const {draft,revision,preset,mode}=await drafts.current(target.key,kind==='lora'?{lora:value}:undefined);
        if(id!==ticket||!box.open||signal.aborted)return;
        if(!mode||mode.slotError){
          content.replaceChildren(hint(mode?.slotError||'这个模块尚无可用的当前草稿，请先到模型页选择要用的配置。'),
            el('a',{class:'button quiet',href:'#models/'+target.key},'打开模型页'));return;
        }
        const pick=placement=>{
          if(!box.open)return;
          const bind=kind==='text'&&placement.op==='append'?mode.textSlots.find(s=>s.key===placement.slot)?.bind:null;
          const existing=bind?.startsWith('fields.')?draft.fields?.[bind.slice(7)]:bind?draft[bind]:null;
          result={module:target.key,moduleTitle:target.title,preset,feature:mode.key,placement,revision,existing};box.close();
        };
        const choices=drafts.positions(kind,mode,draft);
        if(kind==='image'){
          const slots=mode.imageSlots;
          const direct=slots.filter(s=>s.bind!=='visionImages'),vlm=slots.filter(s=>s.bind==='visionImages');
          const groups=[imageGroup('直接图生图',draft.mask?'图片直接交给绘图模型；更换原图会清除旧蒙版。':'图片直接交给绘图模型。',direct,choices,draft,pick),
            imageGroup('VLM 看图写提示词','只放进识图参考，不改图生图原图，也不会自动识图。',vlm,choices,draft,pick)].filter(Boolean);
          content.replaceChildren(...(groups.length?groups:[hint('当前方式没有开放图片入口。')]));
        }else{
          content.replaceChildren(...(kind==='lora'?[hint('LoRA：'+value+' · 预设：'+preset)]:[]),
            choices.length?el('div',{class:'actions'},choices.map(c=>button(c.label,()=>pick(c.placement),'quiet'))):hint(kind==='lora'?'这个模型的当前预设没有开放此 LoRA 的位置。':'当前方式没有开放文字框。'));
        }
      }catch(e){if(id===ticket&&box.open&&!signal.aborted)content.replaceChildren(hint(e.message),button('重试',load));}
    }
    const abort=()=>box.close();signal.addEventListener('abort',abort,{once:true});
    box.addEventListener('close',()=>{++ticket;signal.removeEventListener('abort',abort);resolve(signal.aborted?null:result);},{once:true});
    void load();
  });
}

export async function sendMaterial(drafts,material,preferred,signal,appendSeparator=''){
  const kind=typeof material==='string'?'text':material?.kind==='lora'?'lora':'image';
  if(kind==='lora'&&(typeof material.filename!=='string'||!material.filename||material.filename.length>512))
    throw new Error('请选择已识别的 LoRA 文件');
  if(kind==='image'&&!(material instanceof Blob)&&!(typeof material?.id==='string'&&/^[a-f0-9]{32}$/.test(material.id)))
    throw new Error('请提供一段文字、图片文件或已上传的工作台图片');
  let value=kind==='lora'?material.filename:material, warning='';
  try{
    while(!signal.aborted){
      const modules=await drafts.modules();
      const selected=await choose(drafts,kind,modules,preferred,warning,signal,value);
      if(!selected||signal.aborted)return null;
      if(value instanceof Blob)value=await drafts.upload(value);
      if(signal.aborted)return null;
      const {module,placement,revision,existing,...receiver}=selected;
      const written=typeof existing==='string'&&existing&&appendSeparator&&!existing.endsWith(appendSeparator)?appendSeparator+value:value;
      try{
        const saved=await drafts.update(module,{placements:[{...placement,value:written}]},revision);
        return {...receiver,module,placement,...saved};
      }catch(e){
        if(e.status!==409&&e.status!==404)throw e;
        preferred=module;warning='草稿或可用位置已改变，刚才没有写入。请重新选择。';
      }
    }
  }catch(e){if(!signal.aborted)throw e;}
  return null;
}
