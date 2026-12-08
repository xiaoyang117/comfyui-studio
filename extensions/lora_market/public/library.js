import {button,check,dialog,doAction,el,hint,input,notice,row} from '/assets/workbench-api.js';
import {loraPath,renderLibrary} from '/assets/lora-library.js';
import {copyPromptText} from '/assets/prompt-tools.js';
import {tabs} from './tabs.js';

function scopedDialog(ctx,title,content){
  const box=dialog(title,content),abort=()=>box.close();
  ctx.signal.addEventListener('abort',abort,{once:true});
  box.addEventListener('close',()=>ctx.signal.removeEventListener('abort',abort),{once:true});
  return box;
}

function editTriggers(ctx,filename,reload){
  const content=el('div',{class:'stack'}), box=scopedDialog(ctx,'管理激活词',content);
  const endpoint='/api/lora-triggers?filename='+encodeURIComponent(loraPath(filename));
  let selected=null, reply=null, query='', serial=0;
  async function read(){
    const ticket=++serial;
    try{
      const result=await ctx.request(endpoint+(query?'&query='+encodeURIComponent(query):''));
      if(box.open&&ticket===serial){reply=result;selected=result.entry;show();}
    }catch(e){if(box.open&&ticket===serial)content.replaceChildren(hint(e.message),button('重试',read));}
  }
  async function save(value){
    const {entry}=await ctx.request('/api/lora-triggers',{...value,filename:loraPath(filename)});
    if(!box.open)return;
    reply={...reply,entry};selected=entry;notice('已保存当前 LoRA 的激活词');show();await reload();
  }
  function show(){
    const search=el('form',{class:'prompt-search',onsubmit:e=>{e.preventDefault();read();}},
      row('搜索已有词条',input(query,v=>query=v,{type:'search',maxlength:120})),el('button',{type:'submit'},'查找词条'));
    const choices=(query?reply.items:reply.candidates).filter(entry=>!entry.filename||entry.filename===loraPath(filename));
    content.replaceChildren(hint(filename),search,...(choices.length?[el('div',{class:'actions'},choices.map(entry=>button(entry.name,()=>{selected=entry;show();},'quiet')))]:[hint(query?'没有找到词条。':'没有可绑定的未关联词条。')]),
      selected?el('div',{class:'stack'},el('strong',{},selected.name),selected.segments.map(segment=>el('p',{class:'tag-preview'},`${segment.title}：${segment.text}`)),el('div',{class:'actions'},
        button('编辑激活词',()=>editor(selected)),selected.id!==reply.entry?.id?button('绑定到当前 LoRA',e=>doAction(e.currentTarget,()=>save(selected)),'quiet'):null)):null,
      button('新增激活词条',()=>editor(null),'quiet'));
  }
  function editor(entry){
    const draft={id:entry?.id,name:entry?.name||loraPath(filename).split('/').at(-1).replace(/\.[^.]+$/,''),
      aliases:[...(entry?.aliases||[])],segments:(entry?.segments||[{title:'激活词',text:''}]).map(s=>({...s}))};
    const render=()=>content.replaceChildren(hint('保存后将关联到：'+filename),
      row('词条名称',input(draft.name,v=>draft.name=v,{maxlength:120})),...draft.segments.map((segment,i)=>{
        const field=el('textarea',{rows:3,maxlength:4000,oninput:e=>segment.text=e.target.value});field.value=segment.text;
        return el('div',{class:'trigger-segment stack'},row('分段名称',input(segment.title,v=>segment.title=v,{maxlength:120})),
          row('激活词',field),button('删除此段',()=>{draft.segments.splice(i,1);render();},'quiet'));
      }),el('div',{class:'actions'},button('添加分段',()=>{if(draft.segments.length>=24)return;draft.segments.push({title:'',text:''});render();},'quiet'),
        button('保存激活词',e=>doAction(e.currentTarget,()=>save(draft)),'primary'),button('取消编辑',show,'quiet')));
    render();
  }
  content.append(hint('正在读取激活词…'));void read();
}

function rename(ctx,file,revision,reload){
  const filename=file.filename,basename=loraPath(filename).split('/').at(-1),ext=basename.match(/\.[^.]+$/)?.[0]||'';
  const control=input(basename.slice(0,basename.length-ext.length),()=>{},{maxlength:140,required:''});
  const form=el('form',{class:'stack',onsubmit:e=>{
    e.preventDefault();void doAction(save,async()=>{
      const data=await ctx.request('/api/lora-file/rename',{filename,name:control.value,settings_version:revision});
      if(!ctx.signal.aborted){box.close();notice(data.message);await reload();}
    });
  }},row('新文件名',control),hint(`原文件：${filename}；扩展名和目录不变。`));
  const save=el('button',{type:'submit',class:'primary'},'确认改名');form.append(save);
  const box=scopedDialog(ctx,'重命名文件',form);
}

export function mount(root,ctx){
  return renderLibrary(root,ctx,{toolbar:tabs(ctx),loadExtra:async()=>{
    const {items}=await ctx.request('/api/lora-triggers');
    return new Map(items.filter(entry=>entry.filename).map(entry=>[loraPath(entry.filename),entry]));
  },extraControls(file,entries,data,reload){
    if(file.location==='portable')return hint('便携文件可在下载记录查看触发词；关联到模型库后可管理激活词。');
    const segments=entries instanceof Map?entries.get(loraPath(file.filename))?.segments||[]:[];
    const picked=new Set(),shared=ctx.getState().shared_workspace===true;
    const submit=button('提交所选激活词',e=>doAction(e.currentTarget,async()=>{
      const text=segments.filter((_,i)=>picked.has(i)).map(x=>x.text).join('\n');
      if(!text)return;
      if(await ctx.drafts.send(text,{appendSeparator:'\n'}))notice('激活词已写入你选择的文字框');
    }),'quiet',true);
    return el('div',{class:'stack'},el('div',{class:'actions'},
      file.recognized&&shared?button('提交 LoRA',e=>doAction(e.currentTarget,async()=>{
        if(await ctx.drafts.sendLora(file.filename))notice('LoRA 已写入你选择的草稿位置');
      }),'primary'):null,button('管理激活词',()=>editTriggers(ctx,file.filename,reload),'quiet'),
      file.managed&&file.location==='configured'?button('重命名文件',()=>rename(ctx,file,data.settings_version,reload),'quiet'):null),
      segments.length?el('div',{class:'stack'},el('strong',{},'激活词'),segments.map((segment,index)=>el('div',{class:'trigger-segment stack'},
        shared?check(false,value=>{if(value)picked.add(index);else picked.delete(index);submit.disabled=!picked.size;},segment.title):el('strong',{},segment.title),
        el('p',{class:'tag-preview'},segment.text),button('复制此段',()=>copyPromptText(segment.text,'这段激活词'),'quiet'))),shared?submit:null):hint('未绑定激活词。'));
  }});
}
