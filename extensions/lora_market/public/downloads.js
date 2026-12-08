import {button,el,hint,section,notice,doAction} from '/assets/workbench-api.js';
import {tabs} from './tabs.js';

export function mount(root,ctx){
  const target=el('div',{}), api=ctx.request,admin=ctx.getState().access.admin;
  root.replaceChildren(tabs(ctx),section('下载记录',target));
  const refresh=async()=>{const data=await api('/api/snapshot');if(!ctx.signal.aborted)show({...ctx.getState(),downloads:data.downloads});};
  function show(state){
    const signature=JSON.stringify(state.downloads);if(target.dataset.signature===signature)return;target.dataset.signature=signature;
    target.replaceChildren(...(!state.downloads.length?[hint('还没有下载。请先到「搜索与下载」挑选 LoRA。')]:state.downloads.map(job=>{
        const running=['queued','downloading','checking'].includes(job.status);
        const action=(title,url)=>button(title,e=>doAction(e.currentTarget,async()=>{const data=await api(`/api/market/job/${job.id}/${url}`,{});notice(data.message);await refresh();}));
        return el('article',{class:'job-row'},el('div',{class:'job-meta'},el('strong',{},job.model_name||`版本 ${job.version_id}`),
          el('span',{class:'badge'},state.download_statuses[job.status]||job.status)),hint(job.message||''),job.trigger_import_warning?hint(job.trigger_import_warning):null,
          job.total?el('progress',{max:job.total,value:Math.min(job.downloaded||0, job.total),'aria-label':'下载进度'}):null,
          admin && job.download_dir?hint(job.download_dir):null,el('div',{class:'actions'},
          admin && running?action('取消','cancel'):null,admin && job.status==='installed'?action('检查识别','refresh'):null,
          admin && state.shared_workspace && job.status==='ready' && job.lora_name?button('提交 LoRA',e=>doAction(e.currentTarget,async()=>{
            if(await ctx.drafts.sendLora(job.lora_name))notice('LoRA 已写入你选择的草稿位置');
          }), 'primary'):null,
          state.shared_workspace && ['saved','installed','ready'].includes(job.status) && job.trigger_words?.length?button('提交触发词',e=>doAction(e.currentTarget,async()=>{
            if(await ctx.drafts.send(job.trigger_words.join(', '),{appendSeparator:'\n'}))notice('触发词已写入你选择的文字框');
          }),'quiet'):null,
          job.status==='ready' && !job.preset?hint('文件已下载，尚未关联模型预设。'):null,
          ['saved','installed','ready'].includes(job.status) && job.trigger_words?.length?button('复制触发词',e=>doAction(e.currentTarget,async()=>{
            await navigator.clipboard.writeText(job.trigger_words.join(', '));notice('已复制触发词');
          }),'quiet'):null,
          admin && ['failed','cancelled','interrupted'].includes(job.status)?button('重新下载',e=>doAction(e.currentTarget,async()=>{
            await api('/api/market/download',{version:job.version_id,file:job.file_id,preset:job.preset||''});notice('已重新加入下载队列');await refresh();
          })):null));
      })));
  }
  show(ctx.getState());return ctx.onSnapshot(show);
}
