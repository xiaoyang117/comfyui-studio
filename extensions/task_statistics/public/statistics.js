import {el,section,hint} from '/assets/workbench-api.js';

export function mount(root,ctx){
  const counts=el('dl',{class:'status-grid'});
  const caption=hint('');
  function update({jobs,statuses}){
    caption.textContent=`当前可见的最近 ${jobs.length} 条生成记录；随工作台自动更新。`;
    counts.replaceChildren(...Object.entries(statuses).map(([status,label])=>el('div',{class:'status-item'},
      el('dt',{},label),el('dd',{},String(jobs.filter(job=>job.status===status).length)))));
  }
  root.append(section('生成记录概览',caption,counts,el('a',{class:'button quiet',href:'#gallery'},'查看最近生成')));
  update(ctx.getState());
  return ctx.onSnapshot(update);
}
