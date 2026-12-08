// Host-owned dialogs: package declarations are always displayed as text, never imported as UI.
import {api,el,button,hint,input,row,dialog,state} from './ui.js';

function box(title,body,actions,cls){
  const node=dialog(title,body,actions);
  node.classList.add('package-dialog',cls);node.setAttribute('aria-label',title);
  const leave=()=>{if(node.open)node.close();};
  window.addEventListener('hashchange',leave);node.addEventListener('close',()=>window.removeEventListener('hashchange',leave),{once:true});
  return node;
}
function tabs(labels,panels,initial=0){
  const bar=el('div',{class:'package-tabs',role:'tablist','aria-label':'内容切换'}),id='package-'+crypto.randomUUID();
  const select=i=>controls.forEach((b,n)=>{b.tabIndex=n===i?0:-1;b.setAttribute('aria-selected',String(n===i));panels[n].hidden=n!==i;});
  const controls=labels.map((text,i)=>{
    const b=button(text,()=>select(i),'quiet');b.id=id+'-tab'+i;b.setAttribute('role','tab');b.setAttribute('aria-controls',id+'-p'+i);
    const p=panels[i];p.id=id+'-p'+i;p.setAttribute('role','tabpanel');p.setAttribute('aria-labelledby',b.id);
    b.addEventListener('keydown',e=>{const n=({ArrowRight:(i+1)%labels.length,ArrowLeft:(i+labels.length-1)%labels.length,Home:0,End:labels.length-1})[e.key];if(n!==undefined){e.preventDefault();select(n);controls[n].focus();}});return b;
  });bar.append(...controls);select(initial);return {bar,select};
}
function readme(text){
  // A small, non-executable subset: headings, lists, fenced code and ordinary paragraphs.
  const parts=[],acc=[];let mode='p';
  const flush=()=>{if(acc.length){parts.push(mode==='ul'?el('ul',{},acc.map(t=>el('li',{},t))):el(mode,{},acc.join('\n')));acc.length=0;}};
  for(const line of text.split(/\r?\n/)){
    if(/^```/.test(line)){flush();mode=mode==='pre'?'p':'pre';continue;}
    if(mode==='pre'){acc.push(line);continue;}
    const heading=/^#{1,6}\s+(.+)/.exec(line),bullet=/^\s*[-*+]\s+(.+)/.exec(line);
    if(heading){flush();parts.push(el('h3',{},heading[1]));mode='p';}
    else if(!line.trim()){flush();mode='p';}
    else {const next=bullet?'ul':'p';if(next!==mode)flush();mode=next;acc.push(bullet?bullet[1]:line);}
  }flush();return el('div',{class:'package-readme'},parts);
}
export function showPackage(group,item,status,path,available,components){
  const models=group==='models', title=models?'模型模块详情':'插件详情';
  const metadata=el('dl',{class:'package-meta'}), guide=el('div',{class:'package-pane stack'}), registered=el('div',{class:'package-pane stack'},components);
  const body=el('div',{class:'stack'},el('header',{class:'package-intro'},el('h3',{},item.title),el('span',{class:'badge'},status)),
    (item.description||item.summary)&&el('p',{class:'extension-description'},item.description||item.summary),item.error&&hint(item.error),metadata,
    el('div',{},tabs(['使用说明',models?'模块能力':'已注册内容'],[guide,registered]).bar,guide,registered));
  const modal=box(title,body,[],'package-detail');modal.addEventListener('click',e=>{if(e.target.closest('a[href^="#"]'))modal.close();});
  function info(extra){metadata.replaceChildren(...[['标识',item.key],['版本',extra.version||item.version],['作者',extra.author],['接口版本',extra.apiVersion||item.apiVersion]].filter(([,v])=>v).map(([k,v])=>el('div',{},el('dt',{},k),el('dd',{},String(v)))));}
  async function load(){
    guide.replaceChildren(hint('正在读取包内说明…'));
    try{
      const d=available?await api(`${path}/details/${encodeURIComponent(item.key)}?revision=${encodeURIComponent(item.update?.revision||'')}`):{};
      if(!modal.open)return;info(d);
      const targets=models?(item.loaded?[{key:'model',url:'#models/'+item.key},{key:'config',url:'#models/'+item.key+'/config'}]:[]):(item.pages||[]).map(p=>({key:p.key,url:`#ext/${item.key}/${p.key}`}));
      const jumps=(d.shortcuts||[]).flatMap(s=>{const dest=targets.find(t=>t.key===s.page);return dest?[el('a',{href:dest.url,class:'button quiet'},s.label)]:[];});
      const sections=(d.sections||[]).map(s=>el('section',{class:'package-section'},el('h3',{},s.title),el('p',{},s.text)));
      guide.replaceChildren(...(d.warnings||[]).map(hint),...sections,...(d.readme?[readme(d.readme)]:[]),...(jumps.length?[el('div',{class:'actions'},jumps)]:[]));
      if(!guide.childElementCount)guide.append(hint(models?'模块作者未附使用说明，可在「模块能力」查看预设和素材位置。':'插件作者未附使用说明，可在「已注册内容」查看它提供了什么。'));
    }catch(e){if(modal.open)guide.replaceChildren(hint(e.message),button('重试',load));}
  }info({});void load();return modal;
}
export function showInstall(models,path,onInstalled){
  const title=models?'安装模型模块':'安装插件';let file=null,fileError='',working=false;
  const repo=input('',sync,{type:'url',placeholder:'https://github.com/owner/repo'});
  const fileInput=el('input',{type:'file',accept:'.zip,application/zip','aria-label':'选择 ZIP 压缩包'}),filename=el('span',{},'点击选择或拖入 ZIP 压缩包');
  const drop=el('label',{class:'package-drop'},filename,fileInput);
  fileInput.onchange=()=>pickFiles(Array.from(fileInput.files));
  function pickFiles(files){
    if(working)return;
    select(1);trust.checked=false;
    const f=files[0];
    fileError=files.length!==1?'请一次选择一个 ZIP 文件。':!f.name.toLowerCase().endsWith('.zip')?'请选择 ZIP 格式的压缩包。':
      f.size>32*1024*1024?'ZIP 文件不能超过 32 MiB。':!f.size?'ZIP 文件不能为空。':'';
    file=fileError?null:f;
    if(fileInput.files[0]!==file)fileInput.value='';
    filename.textContent=file?.name||'点击选择或拖入 ZIP 压缩包';sync();
  }
  const github=el('div',{class:'package-pane'},row('公开 GitHub 仓库',repo,'下载默认分支中的单个代码包。')),
    upload=el('div',{class:'package-pane'},drop,hint('最大 32 MiB。包内不应包含模型权重或个人数据。'));
  const trust=el('input',{type:'checkbox',onchange:sync}), message=el('p',{class:'hint',role:'status'});
  const submit=button('安装',send,'primary',true), {bar,select}=tabs(['GitHub','本地 ZIP'],[github,upload]);
  bar.addEventListener('click',sync);bar.addEventListener('keydown',sync);
  const modal=box(title,el('div',{class:'stack'},bar,github,upload,el('label',{class:'check'},trust,'我信任此来源，允许此包在工作台运行。'),hint('安装后可立即点「加载」，也可等下次启动工作台时加载。不会覆盖同名包。'),message),[submit],'package-install');
  function sync(){submit.disabled=working||!trust.checked||!(github.hidden?file:repo.value.trim());message.textContent=github.hidden?fileError:'';}
  async function send(){
    if(submit.disabled)return;const zip=github.hidden;
    if(!zip&&!/^https:\/\/github\.com\/[\w-]+\/[\w.-]+\/?$/.test(repo.value.trim())){message.textContent='请输入公开 GitHub 仓库首页的完整地址。';return;}
    working=true;modal.querySelectorAll('button,input').forEach(n=>n.disabled=true);message.textContent=zip?'正在检查并安装压缩包…':'正在下载并检查代码包…';
    try{const data=await api(path+'/install',zip?file:{repository:repo.value.trim()},'POST',{headers:{'X-Studio-Session':state.token,'X-Studio-Trust':'install','Content-Type':zip?'application/zip':'application/json'}});
      modal.close();await onInstalled(data);
    }catch(e){message.textContent=e.message;}
    finally{working=false;modal.querySelectorAll('button,input').forEach(n=>n.disabled=false);}
  }
  modal.addEventListener('cancel',e=>{if(working)e.preventDefault();});
  return {modal,pickFiles,get working(){return working;}};
}
