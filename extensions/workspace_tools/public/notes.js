import {el,section,row,button,hint,doAction} from '/assets/workbench-api.js';

export async function mount(root,ctx){
  root.append(hint('正在读取便笺…'));
  const note=await ctx.call('read-note');
  if(ctx.signal.aborted)return;
  const text=el('textarea',{rows:9,maxlength:10000,placeholder:'例如：下次试试 832 × 1216，保留同一组种子。'});
  text.value=note.text;
  const feedback=el('p',{class:'hint',role:'status'},'保存在这台工作台，不依赖浏览器缓存。');
  const save=button('保存便笺',e=>doAction(e.currentTarget,async()=>{
    try{
      const result=await ctx.call('save-note',{text:text.value,revision:note.revision});
      note.revision=result.revision;feedback.textContent='已保存到工作台。';
    }catch(error){if(!ctx.signal.aborted)feedback.textContent=error.message;}
  }));
  root.replaceChildren(section('我的便笺',row('便笺内容',text),el('div',{class:'actions'},save),feedback));
}
