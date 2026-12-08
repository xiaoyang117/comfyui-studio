import {button,el,input,select,check,row,grid,hint,section,notice,doAction} from '/assets/workbench-api.js';
import {tabs} from './tabs.js';

export async function mount(root,ctx){
  const path='/api/market/settings';
  async function load(){const data=await ctx.request(path);if(!ctx.signal.aborted)paint(data);}
  function paint({config,settings_version}){
    const d={...config};
    const field=(label,key,type='text')=>row(label,input(d[key],v=>d[key]=v,{type,
      ...(type==='password'?{autocomplete:'new-password',placeholder:'留空保留已保存的密钥'}:{})}));
    const choose=(label,key,choices)=>row(label,select(choices,d[key],v=>d[key]=v));
    root.replaceChildren(tabs(ctx),section('LoRA 超市接入',grid(check(d.enabled,v=>d.enabled=v,'启用 LoRA 超市'),
      choose('资源源','source',[['civitai.red','civitai.red'],['civitai.com','civitai.com']]),
      choose('代理方式','proxy_mode',[['跟随系统','system'],['直连','direct'],['自定义代理','custom']]),
      field('自定义 HTTP 代理地址','proxy_url'),field('C站 API Key','api_key','password'),field('LoRA 下载目录','download_dir'),
      field('单文件大小上限（MB）','max_file_mb','number')),hint('下载目录留空时使用工作台自带的库。代理只用于访问 C 站。')),
      el('div',{class:'actions'},button('保存配置',e=>doAction(e.currentTarget,async()=>{
        const saved=await ctx.request(path,{changes:{civitai:d},settings_version});
        if(!ctx.signal.aborted){notice(saved.message);paint(saved);}
      }),'primary'),button('恢复已保存配置',e=>doAction(e.currentTarget,load),'quiet')));
  }
  await load();
}
