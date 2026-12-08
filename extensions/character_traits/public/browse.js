import {el, button, row, hint, select, section, dialog} from '/assets/workbench-api.js';
import {groupTags, draftText} from './tags.js';

function openCharacter(item, ctx) {
  const tags=groupTags(item), text={base:draftText(tags,false), dressed:draftText(tags,true)};
  const preview=el('textarea',{rows:4,spellcheck:'false',maxlength:6000,'aria-label':'将写入草稿的标签'});
  const status=el('p',{class:'hint',role:'status'});
  const mode=select([['仅角色（不含服装）','base'],['角色＋服装（含配饰）','dressed']],'base',refresh,{'aria-label':'写入内容'});
  const canSend=ctx.getState().shared_workspace===true;
  let sending=false;
  const send=button('写入草稿',async()=>{
    const value=preview.value.trim(); if(!value || !canSend || sending)return;
    sending=true;
    refreshButtons();
    status.textContent='请选择草稿位置；只有确认后才会写入。';
    try {
      const saved=await ctx.drafts.send(value);
      if(!ctx.signal.aborted)status.textContent=saved?`已写入「${saved.moduleTitle || saved.module}」草稿，未提交生成。`:'已取消，草稿未改动。';
    } catch(e) {if(!ctx.signal.aborted)status.textContent=e.message;}
    finally {sending=false;refreshButtons();}
  },'primary');
  const copy=button('复制标签',async()=>{
    try {await navigator.clipboard.writeText(preview.value); status.textContent='已复制当前预览。';}
    catch {preview.focus();preview.select();status.textContent='已选中标签，请使用系统复制。';}
  });
  function refresh(){
    preview.value=text[mode.value];
    refreshButtons();
    status.textContent=!canSend?'当前不是共享工作台，可以复制标签；写草稿请打开共享工作台。':'';
  }
  preview.addEventListener('input',()=>{text[mode.value]=preview.value;refreshButtons();if(canSend)status.textContent='';});
  function refreshButtons(){
    const empty=!preview.value.trim();
    send.disabled=sending || !canSend || empty;
    copy.disabled=sending || empty;
    mode.disabled=sending;
    preview.readOnly=sending;
  }
  const detail=dialog(item.name,el('div',{class:'stack'},hint(item.copyright_name || '未标注作品'),
    row('写入内容',mode),
    hint(tags.outfit.length?'识别到的服装与配饰：'+tags.outfit.join(', '):'这条记录没有可识别的服装标签。'),
    tags.other.length?el('details',{},el('summary',{},'其他原始标签（不自动写入）'),hint(tags.other.join(', '))):null,
    row('将写入草稿的标签',preview,'可直接修改预览；写入时再选模型、文字框，以及追加或替换。'),
    el('div',{class:'actions'},send,copy),status));
  detail.setAttribute('aria-label',item.name);
  refresh();
  const close=()=>detail.close();ctx.signal.addEventListener('abort',close,{once:true});
  detail.addEventListener('close',()=>ctx.signal.removeEventListener('abort',close),{once:true});
}

export function mount(root, ctx) {
  const query=el('input',{type:'search',maxlength:120,required:'',placeholder:'例如：初音、hatsune miku、东方','aria-label':'角色名或作品名'});
  const submit=el('button',{type:'submit',class:'primary'},'查询角色');
  const status=el('p',{class:'hint',role:'status'},'只查插件自带的离线角色库。按角色名或作品搜索，也可以用「角色名，作品名」缩小范围。');
  const list=el('div',{class:'character-results','aria-label':'候选角色'});
  let ticket=0;
  async function run(q) {
    const current=++ticket;
    list.replaceChildren();
    if(!q){status.textContent='请输入角色名或作品名。';return;}
    status.textContent='正在查询随包角色库…';
    try {
      const result=await ctx.call('search',{query:q});
      if(current!==ticket || ctx.signal.aborted)return;
      const n=result.items.length;
      status.textContent=n ? (result.total>n ? `「${q}」找到 ${result.total} 项，显示前 ${n} 项。可加作品名缩小范围。` : `「${q}」找到 ${n} 项。`)
        : `随包角色库没有找到「${q}」，可换英文名、罗马字或作品名。`;
      for(const item of result.items){
        list.append(el('article',{class:'character-result'},el('strong',{},item.name),hint(item.copyright_name || '未标注作品'),
          el('div',{class:'actions'},button('查看标签',()=>openCharacter(item,ctx),'quiet'))));
      }
    } catch(e){if(current===ticket && !ctx.signal.aborted)status.textContent='查询失败：'+e.message;}
  }
  const form=el('form',{class:'prompt-search',onsubmit:e=>{e.preventDefault();run(query.value.trim());}},query,submit);
  root.append(section('查找角色',form,status,list));
}
