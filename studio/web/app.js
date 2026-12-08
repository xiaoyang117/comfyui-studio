import {$,state,api,isAdmin,el,button,select,input,row,hint,section,notice,dialog} from './ui.js';
import {DeviceMonitorView} from './monitor.js';
const managerPage=key=>isAdmin()&&(key==='manage-extensions'||(key==='models'&&!plugin));
const shellPage=(key=current)=>managerPage(key)||key==='status'||key==='gallery'||key==='lora'||key.split('/')[0]==='ext';
const extensionRoute=p=>`ext/${p.plugin}/${p.key}`;
// Load the SDK only on an extension route; a missing extension asset cannot break the host.
function renderExtension(page){
  const node=el('div',{},hint('正在打开插件页…'));
  let view,closed=false;
  import('./workbench-api.js').then(({openExtension})=>{
    if(closed)return;
    view=openExtension(page,{
      activeModule:modelPage.split('/')[0]||null,
      beforeDraft:key=>builtins?.prepareSharedDraft(key),
      afterDraft:(key,result)=>builtins?.receiveSharedDraft(key,result),
    });node.replaceChildren(view.node);
  }).catch(()=>{if(!closed)node.replaceChildren(hint('插件接口未能加载，请刷新页面重试。'));});
  return {node,close(){closed=true;view?.close();},notify(){view?.notify();}};
}
const pages={
  status:['当前状态','查看设备负载、生成队列和下载状态。'],
  models:['模型模块','选择已加载的模块，进入它的生成页。'],
  'manage-extensions':['通用插件管理','安装和更新工作台工具。点卡片查看说明和插件注册的功能。'],
  gallery:['最近生成','浏览成图、下载原图和查看任务详情。'],
  generation:['ComfyUI 连接','设置工作台使用的 ComfyUI 地址。'],
  lora:['LoRA 管理','查看和删除本机可管理的 LoRA 文件，不依赖超市。'],
  ai:['AI 接入','配置提示词优化、参考图识别和中文翻译服务。']
};
let current='status', plugin='', modelPage='', moduleConfig=false, live=true, booted=false, bootstrapReady=false, bootstrapRunning=false, bootstrapTimer=null;
let snapshotStatus='loading', catalogStatus='unchecked', catalogTime='';
let deviceView=null,deviceSample=null,deviceState='loading';
let managementView=null, extensionView=null, builtins=null, loadingBuiltins=null, builtinError='', modelBindings=null;
function loadBuiltins(){
  if(loadingBuiltins)return loadingBuiltins;
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),BOOTSTRAP_TIMEOUT);
  builtinError='';
  loadingBuiltins=Promise.all([import('./drawing.js'),import('./settings.js'),
    api('/api/bootstrap?scope=models',undefined,'GET',{signal:controller.signal})]).then(([draw,settings,payload])=>{
    Object.assign(state,payload);builtins={...draw,...settings};
  }).catch(error=>{builtinError=error.message||'请稍后重试';}).finally(()=>{
    clearTimeout(timeout);loadingBuiltins=null;
    // The user may have started editing an extension while this was in flight.
    if(!shellPage()){if(builtins)route();else render();}
  });
  return loadingBuiltins;
}
let galleryQuery='', galleryStatus='', galleryPage=0;
const GALLERY_PAGE_SIZE=24;
const SNAPSHOT_CACHE_KEY='studio.snapshot.v1';
const DEVICE_CACHE_KEY='studio.device.v1';
const THEME_KEY='studio.theme.v1';
const BOOTSTRAP_TIMEOUT=12000;
const managedPages=new Set(['generation','lora','ai','manage-extensions']);
function cacheRead(key){
  try{
    const storage=globalThis.localStorage;
    if(!storage)return null;
    const raw=storage.getItem(key);
    return raw?JSON.parse(raw):null;
  }catch{return null;}
}
function cacheWrite(key,value){
  try{
    const storage=globalThis.localStorage;
    if(storage)storage.setItem(key,JSON.stringify(value));
  }catch{/* Private mode or a full storage quota should not block the workbench. */}
}
function workspaceCacheId(){return String(state.token||'').slice(0,24);}
// Only visiting a model page changes the sidebar destination. Sending material never does.
const modelPageStorageKey=()=>'studio.model-page:'+workspaceCacheId();
const modelDestination=()=>modelPage?'models/'+modelPage:'models';
function restoreModelPage(){
  try{
    const saved=globalThis.sessionStorage?.getItem(modelPageStorageKey())||'';
    return /^[a-z][a-z0-9_]*(?:\/config)?$/.test(saved)?(isAdmin()?saved:saved.split('/')[0]):'';
  }catch{return '';}
}
function rememberModelPage(page){
  if(modelPage===page)return;
  modelPage=page;
  try{if(page)globalThis.sessionStorage?.setItem(modelPageStorageKey(),page);
    else globalThis.sessionStorage?.removeItem(modelPageStorageKey());}catch{}
}
function clearSnapshotState(){
  Object.assign(state,{jobs:[],downloads:[],bindings:0,active:0});
  snapshotStatus='loading';
}
function restoreCaches(){
  let restored=false;
  const snapshot=cacheRead(SNAPSHOT_CACHE_KEY);
  const workspace=workspaceCacheId();
  if(snapshot && snapshot.workspace===workspace
      && Array.isArray(snapshot.jobs) && Array.isArray(snapshot.downloads)){
    Object.assign(state,{jobs:snapshot.jobs,downloads:snapshot.downloads,bindings:snapshot.bindings||0,active:snapshot.active||0});
    snapshotStatus='ready';
    restored=true;
  }else if(snapshot && snapshot.workspace && snapshot.workspace!==workspace){
    // A browser can retain a previous workspace snapshot after its cookie expires.
    // Never render that snapshot while the server is assigning a new workspace.
    clearSnapshotState();
  }
  const device=cacheRead(DEVICE_CACHE_KEY);
  if(device?.sample && typeof device.sample==='object'){
    deviceSample=device.sample;deviceState='ready';
  }
  return restored;
}
function saveSnapshotCache(){
  cacheWrite(SNAPSHOT_CACHE_KEY,{workspace:workspaceCacheId(),saved_at:Date.now(),
    jobs:state.jobs.slice(0,200),downloads:state.downloads.slice(0,100),
    bindings:state.bindings,active:state.active});
}
function saveDeviceCache(sample){
  if(sample)cacheWrite(DEVICE_CACHE_KEY,{saved_at:Date.now(),sample});
}
function redrawPage(key=current){ if(current===key)render(); }
// Keep bookmarks working when an entry is moved or merged.
const movedPages=new Map([['manage-models','models'],['market','ext/lora_market/browse'],['downloads','ext/lora_market/downloads'],
    ['civitai','ext/lora_market/settings'],['ext/workspace_tools/statistics','ext/task_statistics/statistics']]);
function route(){
  const old=location.hash.slice(1),dest=old==='civitai'&&!isAdmin()?'status':(movedPages.get(old)??old);
  if(dest!==old)window.history.replaceState(null,'','#'+dest);
  const raw=dest.split('/');
  const legacy=['plugins','draw','presets'].includes(raw[0]);
  current=raw[0]==='ext'?raw.join('/'):legacy?'models':raw[0]==='tasks'?'gallery':Object.hasOwn(pages,raw[0])?raw[0]:'status';
  if(!isAdmin() && managedPages.has(current)){current='status';window.history.replaceState(null,'','#status');}
  if(raw[0]==='tasks')window.history.replaceState(null,'','#gallery');
  if(legacy)window.history.replaceState(null,'','#models'+(raw[1]?'/'+raw[1]:''));
  plugin=current==='models'?(raw[1]||''):'';
  if(plugin&&builtins&&!state.plugins.some(p=>p.key===plugin)){
    plugin='';window.history.replaceState(null,'','#models');
  }
  moduleConfig=Boolean(plugin)&&raw[2]==='config'&&isAdmin();
  if(bootstrapReady&&current==='models'&&(!plugin||builtins))rememberModelPage(plugin+(moduleConfig?'/config':''));
  if(!shellPage()&&!builtins){
    render();
    if(bootstrapReady)return loadBuiltins();
    return;
  }
  render();
  if(!shellPage()&&['models','generation'].includes(current)&&catalogStatus==='unchecked')catalog(false);
}
let navigation;
function paintNavigation(extensionPages,extension){
  const nav=$('nav'),admin=isAdmin(),model=modelDestination();
  // A page switch changes the highlight, not the sidebar links or their focus.
  if(!navigation||navigation.pages!==extensionPages||navigation.admin!==admin||navigation.model!==model){
    const links=new Map();
    const link=(label,page)=>{const node=el('a',{href:'#'+page},label);links.set(page,node);return node;};
    const pluginLinks=extensionPages.filter(p=>!p.parent).map(p=>link(p.title,extensionRoute(p)));
    nav.replaceChildren(...[
      link('当前状态','status'),link('模型模块',model),link('最近生成','gallery'),
      admin?link('LoRA 管理','lora'):null,
      pluginLinks.length?el('div',{class:'extension-nav-group',role:'group','aria-label':'通用插件页面'},pluginLinks):null,
      ...(admin?['manage-extensions','generation','ai'].map(p=>link(pages[p][0],p)):[])
    ].filter(Boolean));
    navigation={pages:extensionPages,admin,model,links};
  }
  const selected=current==='models'?model:extension?.parent?`ext/${extension.plugin}/${extension.parent}`:current;
  const active=navigation.links.get(selected);
  if(navigation.active!==active){
    navigation.active?.setAttribute('aria-current','false');active?.setAttribute('aria-current','page');navigation.active=active;
  }
  // Keep the active entry in view without scrolling the page or a closed drawer.
  if(active?.getBoundingClientRect && !$('workspace-sidebar')?.inert){
    const row=active.getBoundingClientRect(), bounds=nav.getBoundingClientRect();
    if(row.top<bounds.top)nav.scrollTop+=row.top-bounds.top;
    else if(row.bottom>bounds.bottom)nav.scrollTop+=row.bottom-bounds.bottom;
  }
}
function managerRefreshState(reading,locked=false){
  const refresh=$('refresh');refresh.textContent=reading?'刷新中…':'刷新';refresh.disabled=reading||locked;
  refresh.setAttribute('aria-busy',String(reading));
}
async function syncExtensionNavigation(external=false){
  const next=await api('/api/bootstrap?scope=workbench');
  const findPage=pages=>pages?.find(p=>extensionRoute(p)===current);
  const before=findPage(state.extension_pages),after=findPage(next.extension_pages);
  Object.assign(state,{extension_pages:next.extension_pages,extension_errors:next.extension_errors,extension_revision:next.extension_revision});
  if(before?.entry!==after?.entry)render(); // Dispose a removed or replaced page, not another editor.
  else paintNavigation(next.extension_pages||[],after);
  if(external&&current==='manage-extensions')await managementView?.sync();
}
function render(){
  if(!booted)return;
  managementView=null;
  deviceView?.stop();deviceView=null;
  extensionView?.close();extensionView=null;
  const extensionRouteActive=current.split('/')[0]==='ext';
  const extensionPages=state.extension_pages||[];
  const extension=extensionPages.find(p=>extensionRoute(p)===current);
  const modelModule=current==='models'&&builtins?state.plugins.find(p=>p.key===plugin):null;
  const [title,subtitle]=extensionRouteActive?[extension?.title||'插件页不可用',extension?.summary||'']:modelModule?[modelModule.title,modelModule.summary]:pages[current];$('title').textContent=title;$('subtitle').textContent=subtitle;
  if($('workspace-mode'))$('workspace-mode').textContent=isAdmin()?'本机管理':'免登录 · 网页工作台';
  $('section').textContent=extensionRouteActive?'STUDIO / EXTENSIONS':current==='status'?'STUDIO / OVERVIEW':current==='models'?'STUDIO / WORKSPACE':current==='gallery'?'STUDIO / GALLERY':'STUDIO / LIBRARY & SETTINGS';
  $('workbench-head')?.classList.toggle('management-head',managerPage(current));
  if(managerPage(current))managerRefreshState(false,true);
  else{const refresh=$('refresh');refresh.disabled=!shellPage()&&catalogStatus==='checking';refresh.setAttribute('aria-busy','false');
    refresh.textContent=extensionRouteActive?'刷新插件页':current==='status'?'刷新状态':current==='gallery'?'刷新记录':current==='lora'?'刷新 LoRA':'刷新模型';}
  paintNavigation(extensionPages,extension);
  let content;
  const key=current, redraw=(full=true)=>{if(full)redrawPage(key);else poll();};
  if(extension){extensionView=renderExtension(extension);content=extensionView.node;}
  else if(extensionRouteActive)content=hint(bootstrapReady?'此插件页未安装，或当前访问地址无权打开。':'尚未连接工作台，请稍后重试。');
  else if(managerPage(key)){
    content=el('div',{},hint('正在读取管理列表…'));
    import('./management.js').then(({renderManagement})=>{
      if(!content.isConnected)return;
      managementView=renderManagement(key==='models'?'models':'extensions',async group=>{
        if(group==='extensions')return syncExtensionNavigation();
        else if(builtins)Object.assign(state,await api('/api/bootstrap?scope=models'));
        if(managerPage(current))paintNavigation(state.extension_pages||[],null);
      },(reading,locked)=>{if(content.isConnected)managerRefreshState(reading,locked);});
      content.replaceChildren(managementView.node);
    }).catch(()=>{if(content.isConnected){managerRefreshState(false);content.replaceChildren(hint('管理页面未能加载，请点右上角「刷新」重试。'));}});
  }
  else if(key==='status')content=renderStatus();
  else if(key==='gallery')content=renderGallery();
  else if(key==='lora'){extensionView=renderExtension({plugin:'',key,entry:'./lora-library.js'});content=extensionView.node;}
  else if(!builtins)content=builtinError?section('此页面暂时无法加载',hint(builtinError),button('重试',()=>loadBuiltins())):hint('正在加载工作台页面…');
  else if(key==='models')content=modelModule?renderModelWorkspace(modelModule,redraw):renderModelIndex();
  else content=builtins.renderSettings(key,redraw);
  $('page').replaceChildren(content);
  if(current==='status')deviceView?.start();
  updateDynamic();
}
const modelPages=new Map();
function renderModelIndex(){
  const modules=state.plugins||[];
  return el('div',{class:'stack'},
    modules.length?el('div',{class:'model-module-list'},modules.map(item=>el('a',{
      class:'surface model-module-card',href:'#models/'+item.key,
    },el('strong',{},item.title),hint(item.summary),el('span',{},'打开模块 →')))):
      hint('没有可用的模型模块。'),
    ...Object.entries(state.plugin_errors||{}).map(([key,error])=>hint(`模型模块 ${key} 异常：${error}`)));
}
function renderModelWorkspace(item,redraw){
  const config=moduleConfig;
  const refresh=()=>{if(current==='models'&&plugin===item.key&&moduleConfig===config)redraw();};
  const body=el('div',{class:'stack'},hint('正在打开模型模块…'));
  const show=async page=>{
    if(!config&&!builtins.sharedDraftReady(item.key)){
      await builtins.readSharedDraft(item.key);
      if(!body.isConnected)return;
    }
    const renderPage=config?(page.renderConfig||(({module,redraw})=>builtins.renderModelConfig(module,redraw))):page.renderPage;
    if(!renderPage){body.replaceChildren(hint('此模型模块没有提供配置页。'));return;}
    try{body.replaceChildren(renderPage({key:item.key,module:item,redraw:refresh}));}
    catch{body.replaceChildren(hint('此模型模块的页面加载失败，请返回模型列表。'));}
    builtins.updateResult(item.key);
  };
  if(!item.page_asset)show({renderPage:({key,redraw})=>builtins.renderDrawing(key,redraw)});
  else{
    let entry=modelPages.get(item.page_asset);
    if(!entry){
      entry={};modelPages.set(item.page_asset,entry);
      entry.pending=import(item.page_asset).then(module=>{
        if(typeof module.renderPage!=='function')throw new Error('Missing renderPage');
        return entry.render=module;
      }).catch(()=>{modelPages.delete(item.page_asset);return null;});
    }
    if(entry.render)show(entry.render);
    else entry.pending.then(renderPage=>{
      if(!body.isConnected)return;
      if(renderPage)show(renderPage);
      else body.replaceChildren(hint('此模型模块的页面加载失败，请返回模型列表。'));
    });
  }
  const base='#models/'+item.key;
  return el('div',{class:'stack'},el('div',{class:'actions model-workspace-nav'},el('a',{href:'#models',class:'button quiet'},'← 模型模块'),
    isAdmin()?el('nav',{class:'tabs','aria-label':'模型模块页面'},
      el('a',{href:base,'aria-current':!config?'page':null},'生成'),
      el('a',{href:base+'/config','aria-current':config?'page':null},'配置')):null),body);
}
const statusLink=(label,page)=>el('a',{class:'button',href:'#'+page},label);
function renderStatus(){
  deviceView=new DeviceMonitorView((sample,status)=>{deviceSample=sample;deviceState=status;if(status==='ready')saveDeviceCache(sample);updateConnection();updateStatus();});
  if(deviceSample){deviceView.latest=deviceSample;deviceView.update(deviceSample);}
  return el('div',{class:'stack'},section('工作台概览',el('div',{id:'status-overview'}),
    el('div',{class:'actions'},statusLink('打开模型模块',modelDestination()),statusLink('查看最近生成','gallery'),
      (state.extension_pages||[]).some(p=>extensionRoute(p)==='ext/lora_market/downloads')?statusLink('查看下载记录','ext/lora_market/downloads'):null)),deviceView.node,
    isAdmin()&&Object.keys(state.extension_errors||{}).length?section('通用插件加载失败',
      Object.entries(state.extension_errors).map(([key,error])=>hint(`${key}：${error}`))):null);
}
function updateStatus(){
  const overview=$('status-overview');
  if(!overview)return;
  const summary=items=>items.length?items.length+' 项':'无';
  const generating=state.jobs.filter(job=>['pending','preparing','running'].includes(job.status));
  const downloading=state.downloads.filter(job=>['queued','downloading','checking'].includes(job.status));
  const waiting=snapshotStatus==='loading', interrupted=snapshotStatus==='error';
  const counts=items=>waiting?'读取中…':`${summary(items)}${interrupted?'（上次）':''}`;
  const connected=deviceSample?.comfy?.connected;
  const comfy=deviceState==='error'?'更新中断':connected===true?'已连接':connected===false?'未连接':'检查中…';
  const queue=connected===true?`运行 ${deviceSample.comfy.queue?.running??'—'} · 等待 ${deviceSample.comfy.queue?.pending??'—'}${deviceState==='error'?'（上次）':''}`:'—';
  const stats=[['ComfyUI',comfy,deviceState==='error'?'error':connected===true?'ok':connected===false?'error':''],
    ['生成队列',connected===true?queue:counts(generating)],['LoRA 下载中',counts(downloading)]];
  const signature=JSON.stringify([stats,deviceSample?.sampled_at,deviceState,snapshotStatus]);
  if(overview.dataset.signature!==signature){
    overview.dataset.signature=signature;
    overview.replaceChildren(el('dl',{class:'status-grid'},stats.map(([label,value,tone])=>el('div',{class:'status-item'},
      el('dt',{},label),el('dd',{},el('span',{class:tone?'badge '+tone:null},value))))),
      ...(interrupted?[hint('工作台连接中断，生成与下载状态暂未更新。')]:[]));
  }
}
function renderGallery(){
  const refilter=()=>{galleryPage=0;updateGallery();};
  const move=delta=>{galleryPage+=delta;updateGallery();$('gallery-toolbar').scrollIntoView({block:'nearest'});};
  const previous=button('上一页',()=>move(-1),'quiet'), next=button('下一页',()=>move(1),'quiet');
  previous.id='gallery-previous';next.id='gallery-next';
  return el('div',{class:'gallery'},
    el('div',{class:'surface gallery-toolbar',id:'gallery-toolbar'},
      el('div',{},el('div',{class:'job-meta'},el('h2',{},'生成记录'),el('span',{class:'badge',id:'gallery-count',role:'status'})),
        hint('选择图片可预览、下载原图并查看实际提示词。')),
      el('div',{class:'gallery-filters'},
        row('搜索成图和任务',input(galleryQuery,value=>{galleryQuery=value;refilter();},{type:'search',placeholder:'提示词 / 模型 / 编号 / 文件名'})),
        row('任务状态',select([['全部状态',''],...Object.entries(state.statuses).map(([key,label])=>[label,key])],galleryStatus,value=>{galleryStatus=value;refilter();})))),
    el('p',{id:'gallery-warning',class:'hint',role:'status',hidden:''}),el('div',{id:'gallery-grid',class:'gallery-grid'}),
    el('nav',{class:'gallery-pager','aria-label':'生成记录分页',id:'gallery-pager',hidden:''},previous,el('span',{id:'gallery-page-label',role:'status'}),next));
}
const imageFile=url=>url.split('/').at(-1);
const taskSize=job=>job.width&&job.height?`${job.width} × ${job.height}`:'';
const taskNote=job=>[job.error,job.warning].filter(Boolean).join('；');
function galleryRecords(){
  const needle=galleryQuery.trim().toLowerCase(), records=[], images=[];
  for(const job of state.jobs){
    if(galleryStatus && job.status!==galleryStatus)continue;
    const urls=[...new Set(job.images||[])], model=job.preset?.name||job.unet||'', prompt=job.prompt?.trim()||'';
    if(needle && ![prompt,job.positive_prompt,model,job.unet,job.id,job.error,job.warning,...urls.map(imageFile)].join(' ').toLowerCase().includes(needle))continue;
    const title=prompt||'未填写提示词';
    const info=[job.time,model,taskSize(job)].filter(Boolean).join(' · ');
    const cover=needle?Math.max(0,urls.findIndex(url=>imageFile(url).toLowerCase().includes(needle))):0;
    records.push({job,title,info,start:images.length,count:urls.length,cover});
    images.push(...urls.map(url=>({job,url,file:imageFile(url),title,info,alpha:Boolean(job.has_alpha)})));
  }
  return {records,images};
}
function galleryImage(entry,large=false){
  const placeholder=el('span',{class:'gallery-missing',hidden:''},'原图不可用');
  const image=el('img',{src:entry.url,alt:large?entry.title:'',loading:large?'eager':'lazy',decoding:'async',
    onerror:()=>{image.hidden=true;placeholder.hidden=false;}});
  return el('div',{class:(large?'gallery-full':'gallery-thumb')+(entry.alpha?' checker':'')},image,placeholder);
}
const downloadImage=entry=>el('a',{class:'button quiet',href:entry.url+'?download=1',download:entry.file},'下载原图');
function showGalleryImage(entries,start){
  let index=start;
  const details=el('div',{class:'stack'}), position=el('span',{role:'status'});
  const previous=button('上一张',()=>move(-1),'quiet'),next=button('下一张',()=>move(1),'quiet');
  const box=dialog('图片预览',details,[previous,position,next]);
  box.classList.add('gallery-dialog');
  box.setAttribute('aria-label','图片预览');
  function move(delta){const target=index+delta;if(target>=0 && target<entries.length){index=target;draw();}}
  function draw(){
    const entry=entries[index];
    const job=state.jobs.find(item=>item.id===entry.job.id)||entry.job;
    details.replaceChildren(galleryImage(entry,true),el('div',{class:'gallery-caption'},el('strong',{},entry.title),hint([entry.file,entry.info].filter(Boolean).join(' · '))),
      el('div',{class:'actions'},downloadImage(entry)),
      el('details',{class:'subform'},el('summary',{},'任务详情'),taskDetails(job)));
    position.textContent=`${index+1} / ${entries.length}`;previous.disabled=index===0;next.disabled=index===entries.length-1;
  }
  box.addEventListener('keydown',e=>{
    if(e.target.tagName==='INPUT' || !['ArrowLeft','ArrowRight'].includes(e.key))return;
    e.preventDefault();move(e.key==='ArrowLeft'?-1:1);
  });
  draw();
}
function updateGallery(){
  const target=$('gallery-grid');if(!target)return;
  const {records,images}=galleryRecords(), pages=Math.ceil(records.length/GALLERY_PAGE_SIZE);
  galleryPage=Math.max(0,Math.min(galleryPage,pages-1));
  const start=galleryPage*GALLERY_PAGE_SIZE;
  const signature=JSON.stringify([snapshotStatus,start,galleryQuery.trim(),galleryStatus,records]);
  if(target.dataset.signature===signature)return;
  target.dataset.signature=signature;
  $('gallery-count').textContent=snapshotStatus==='loading'?'读取中…':`${records.length} 个任务 · ${images.length} 张成图`;
  const warning=$('gallery-warning');warning.hidden=snapshotStatus!=='error'||!records.length;
  warning.textContent='工作台连接中断，正在显示上次加载的记录。';
  $('gallery-pager').hidden=pages<=1;$('gallery-page-label').textContent=`${galleryPage+1} / ${pages}`;
  $('gallery-previous').disabled=galleryPage===0;$('gallery-next').disabled=galleryPage>=pages-1;
  const cards=records.slice(start,start+GALLERY_PAGE_SIZE).map(record=>galleryCard(record,images));
  const filtered=Boolean(galleryQuery.trim()||galleryStatus);
  target.replaceChildren(...(cards.length?cards:[el('div',{class:'surface gallery-empty'},
    el('h2',{},snapshotStatus==='loading'?'正在读取记录…':snapshotStatus==='error'?'暂时无法读取记录':filtered?'没有匹配的任务':'还没有生成记录'),
    snapshotStatus==='ready'&&!filtered?hint('从模型模块提交任务后，状态和成图会自动出现在这里。'):null,
    snapshotStatus==='ready'&&!filtered?statusLink('打开模型模块',modelDestination()):null)]));
}
function galleryCard({job,title,info,start,count,cover},images){
  const entry=count?images[start+cover]:null;
  const open=()=>showGalleryImage(images,start+cover);
  const thumb=entry?el('button',{type:'button',class:'gallery-open',onclick:open,'aria-label':`预览任务 ${job.id} 的 ${count} 张成图`},
    galleryImage(entry),count>1?el('span',{class:'gallery-batch'},`${count} 张成图`):null):
    el('div',{class:'gallery-thumb gallery-no-image'},el('span',{},'尚无成图'));
  const note=taskNote(job);
  return el('article',{class:'gallery-card'},thumb,el('div',{class:'gallery-card-info'},
    el('div',{class:'job-meta'},taskBadge(job)),
    el('strong',{title},title),el('small',{title:info||job.id},info||job.id),
    note?el('p',{class:'gallery-task-note',title:note},note):null,
    el('div',{class:'actions'},button('查看详情',()=>showTask(job,images,start,count),'quiet'),entry?downloadImage(entry):null)));
}
const taskBadge=job=>el('span',{class:'badge'+(job.status==='done'?' ok':job.status==='failed'?' error':'')},state.statuses[job.status]||job.status);
function fillTaskPrompt(section,job){
  const final=typeof job.positive_prompt==='string';
  const waiting=['pending','preparing','running'].includes(job.status);
  const recorded=!final && !job.optimize_prompt && Boolean(job.prompt);
  const title=recorded?'任务记录中的提示词':'实际生图提示词';
  const text=final?(job.positive_prompt||'（空提示词）'):recorded?job.prompt:
    waiting?'提示词尚未准备好。':'此任务没有记录实际生图提示词。';
  const signature=JSON.stringify([title,text]);
  if(section.dataset.signature===signature)return;
  section.dataset.signature=signature;
  section.replaceChildren(el('strong',{},title),el('div',{class:'description'},text));
}
function updateOpenTaskPrompts(){
  for(const section of document.querySelectorAll?.('dialog[open] [data-task-prompt]')||[]){
    const job=state.jobs.find(item=>item.id===section.dataset.taskPrompt);
    if(job)fillTaskPrompt(section,job);
  }
}
function taskDetails(job){
  const meta=[job.id,job.time,job.preset?.name,job.unet||job.preset?.unet,taskSize(job),job.seed==null?'':'种子 '+job.seed].filter(Boolean).join(' · ');
  const note=taskNote(job);
  const prompt=el('div',{'data-task-prompt':job.id});fillTaskPrompt(prompt,job);
  return el('div',{class:'stack'},el('div',{class:'job-meta'},taskBadge(job),hint(meta)),
    note?hint(note):null,prompt,
    job.sampling?hint(Object.entries(job.sampling).map(([k,v])=>`${k} ${v}`).join(' · ')):null,
    job.loras?.length?hint('LoRA：'+job.loras.join('；')):null);
}
function showTask(job,images,start,count){
  const samples=images.slice(start,start+count).map((entry,i)=>el('button',{type:'button',class:'gallery-open',
    'aria-label':`预览第 ${i+1} 张成图`,onclick:()=>{box.close();showGalleryImage(images,start+i);}},galleryImage(entry)));
  const box=dialog('任务 '+job.id,el('div',{class:'stack'},taskDetails(job),
    samples.length?el('div',{class:'sample-grid gallery-task-samples'},samples):null));
  box.setAttribute('aria-label','任务 '+job.id);
}
function updateDynamic(){
  if(!shellPage()&&!builtins)return;
  if(current==='status')updateStatus();else if(current==='models'&&plugin)builtins.updateResult(plugin);
  else if(current==='gallery')updateGallery();
}
async function poll(){
  if(!live||!booted||!bootstrapReady||document.hidden)return;
  live=false;
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),12000);
  try{
    const shellOnly=shellPage()||!builtins;
    const path=shellOnly?'/api/snapshot?scope=workbench':'/api/snapshot?bindings='+(modelBindings??'');
    const reply=await api(path,undefined,'GET',{signal:controller.signal});
    if(shellOnly!==(shellPage()||!builtins))return;
    if(reply.extension_revision&&reply.extension_revision!==state.extension_revision)await syncExtensionNavigation(true);
    if(!shellOnly&&reply.settings_version>state.settings_version){
      const next=await api('/api/bootstrap?scope=models',undefined,'GET',{signal:controller.signal});
      if(shellPage())return;
      Object.assign(state,next);
    }
    if(!shellOnly)modelBindings=reply.civitai_revision;
    if(!shellOnly && reply.models && reply.settings_version===state.settings_version){state.models=reply.models;state.config.generation.lora_compatibility=reply.rules;}
    Object.assign(state,{jobs:reply.jobs,downloads:reply.downloads,bindings:reply.civitai_revision,active:reply.active});
    saveSnapshotCache();
    extensionView?.notify();
    snapshotStatus='ready';
    updateConnection();updateDynamic();updateOpenTaskPrompts();
    if(builtins&&state.shared_workspace&&current==='models'&&plugin&&!moduleConfig){
      const opened=plugin;
      const editing=()=>!!document.activeElement?.closest?.('#page :is(input,textarea,select),dialog');
      if(!editing())void builtins.readSharedDraft(opened,{editing}).then(changed=>{
        if(changed&&current==='models'&&plugin===opened&&!moduleConfig&&!editing())render();
      });
    }
  }catch(e){snapshotStatus='error';updateConnection();updateDynamic();}
  finally{clearTimeout(timeout);live=true;}
}
function updateConnection(){
  const node=$('connection');
  const status=current==='status' && deviceSample && deviceState!=='error' ? (deviceSample.comfy?.connected?['已连接',' ok']:['未连接',' error']) :
    current==='status' && deviceState==='error'?['状态更新中断',' error']:{unchecked:['尚未检查',''],checking:['检查中',''],online:['已连接',' ok'],offline:['未连接',' error']}[catalogStatus];
  node.textContent=snapshotStatus==='error'?'工作台连接中断':'ComfyUI · '+status[0];
  node.className='badge'+(snapshotStatus==='error'?' error':status[1]);
}
async function catalog(visible=true){
  const b=$('refresh');b.disabled=true;catalogStatus='checking';updateConnection();updateStatus();
  try{
    state.catalog=await api('/api/catalog');state.online=true;catalogStatus='online';
    if(visible && current!=='status')notice(`已读取 ${state.catalog.unets?.length||0} 个底模与 ${state.catalog.loras?.length||0} 个 LoRA`);
    if(!shellPage() && (visible || ((current==='generation'||moduleConfig) && !['INPUT','SELECT','TEXTAREA'].includes(document.activeElement?.tagName))))render();
  }catch(e){state.online=false;catalogStatus='offline';if(visible)notice(e.message,true);}
  finally{catalogTime=new Date().toLocaleTimeString('zh-CN',{hour12:false});if(!managerPage(current))b.disabled=false;updateConnection();updateStatus();}
}
$('refresh').onclick=()=>{if(managerPage(current)){if(managementView)void managementView.refresh();else render();return;}if(!shellPage()&&!builtins){loadBuiltins();return;}if(current==='lora'||current.split('/')[0]==='ext'){render();poll();return;}if(current==='gallery'){poll();return;}if(current==='status'){poll();deviceView?.refresh();return;}catalog();};
// Only the two local package managers take over a browser file drop.
for(const type of ['dragover','drop'])window.addEventListener(type,e=>{
  if(!managerPage(current)||!e.dataTransfer?.types.includes('Files'))return;
  e.preventDefault();
  const allowed=managementView?.canDropZip();
  if(type==='dragover')e.dataTransfer.dropEffect=allowed?'copy':'none';
  else if(allowed)void managementView.installZip(Array.from(e.dataTransfer.files));
});
const themeButton=$('theme-toggle');
function currentTheme(){return document.documentElement?.dataset?.theme==='light'?'light':'dark';}
function setTheme(theme,persist=false){
  const selected=theme==='light'?'light':'dark';
  if(document.documentElement?.dataset)document.documentElement.dataset.theme=selected;
  const next=selected==='dark'?'浅色':'深色',label=`切换到${next}主题`;
  if($('theme-label'))$('theme-label').textContent=next;
  if($('theme-icon'))$('theme-icon').textContent=selected==='dark'?'☼':'☾';
  if(themeButton){
    themeButton.setAttribute('aria-label',label);themeButton.title=label;
    themeButton.setAttribute('aria-pressed',String(selected==='dark'));
  }
  if(persist){try{globalThis.localStorage?.setItem(THEME_KEY,selected);}catch{/* Theme preference is optional when storage is unavailable. */}}
}
setTheme(currentTheme());
if(themeButton)themeButton.onclick=()=>setTheme(currentTheme()==='dark'?'light':'dark',true);
// The plugin manager reads its own list. It doesn't need an extra workspace snapshot on entry.
function pollAfterNavigation(){if(current!=='manage-extensions')void poll();}
window.addEventListener('hashchange',()=>{if(booted){const ready=route();window.scrollTo(0,0);if(ready)return ready.then(pollAfterNavigation);pollAfterNavigation();}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll();});
function scheduleBootstrapRetry(){
  if(bootstrapTimer!=null)return;
  bootstrapTimer=setTimeout(()=>{bootstrapTimer=null;loadBootstrap();},5000);
}
async function loadBootstrap(){
  if(bootstrapRunning || bootstrapReady)return;
  bootstrapRunning=true;
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),BOOTSTRAP_TIMEOUT);
  try{
    Object.assign(state,await api('/api/bootstrap?scope=workbench',undefined,'GET',{signal:controller.signal}));
    bootstrapReady=true;
    modelPage=restoreModelPage();
    restoreCaches();
    booted=true;await route();pollAfterNavigation();
  }catch(e){
    // The workspace token is unavailable, so a cached snapshot cannot be attributed safely.
    clearSnapshotState();
    snapshotStatus='error';
    booted=true;route();updateConnection();updateDynamic();
    scheduleBootstrapRetry();
  }finally{
    clearTimeout(timeout);bootstrapRunning=false;
  }
}
loadBootstrap();
setInterval(poll,1600);
