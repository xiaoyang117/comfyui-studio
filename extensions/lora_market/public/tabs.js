import {el} from '/assets/workbench-api.js';
export const route=page=>'ext/lora_market/'+page;
export function tabs(ctx){
  const links=[['资源检索',route('browse')],['下载记录',route('downloads')]];
  if(ctx.getState().access.admin)links.push(['本地 LoRA',route('library')],['接入配置',route('settings')]);
  return el('nav',{class:'tabs','aria-label':'超市页面'},links.map(([label,to])=>
    el('a',{href:'#'+to,'aria-current':to===route(ctx.page)?'page':null},label)));
}
