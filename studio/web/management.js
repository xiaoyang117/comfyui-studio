// Local built-in pages. These inspect host metadata, never import a package to display it.
import {api,el,button,hint,input,notice,state,dialog} from './ui.js';

// New dialog assets may not be served until a previously running host restarts.
const dialogs=()=>import('./package-dialogs.js');

const link=(label,route,cls)=>el('a',{href:'#'+route,class:cls},label);
const badge=(text,tone='')=>el('span',{class:('badge '+tone).trim()},text);
const details=(label,...body)=>el('section',{class:'stack'},el('h3',{},label),...body);
function modelDetails(item){
  return details('查看预设与素材位置',item.presets.length?item.presets.map(p=>el('div',{class:'stack'},el('strong',{},p.name),p.features.map(f=>{
    const slots=xs=>xs.map(s=>s.title).join('、')||'无';
    const direct=f.imageSlots.filter(s=>s.bind!=='visionImages'),vision=f.imageSlots.find(s=>s.bind==='visionImages');
    return el('div',{class:'manager-mode'},el('b',{},f.title),f.slotError?hint(f.slotError):
      [hint('文字：'+slots(f.textSlots)),hint('直接图生图：'+slots(direct)+(direct.length?`（上限 ${f.imageLimit} 张，含原图，不含蒙版）`:'')),
       hint('VLM 看图写提示词：'+(vision?`${vision.title}（单独最多 ${vision.limit} 张）`:'无'))]);
  }))):hint('还没有匹配的模型预设，请在模块配置页设置。'));
}
// A refreshed browser can see the new assets before the running host has restarted.
function withPageMetadata(item){
  if('description' in item)return item;
  const registered=(state.extension_pages||[]).filter(p=>p.plugin===item.key);
  const roots=registered.filter(p=>!p.parent);
  return {...item,description:roots.length===1?roots[0].summary:'',pages:item.pages.map(p=>
    ({...p,parent:registered.find(r=>r.key===p.key)?.parent}))};
}
function extensionPages(item){
  if(!item.pages.length)return hint('仅在后台运行，没有可打开的页面。');
  const pageLink=p=>el('a',{href:`#ext/${item.key}/${p.key}`,class:p.parent?'extension-child':'button extension-open'},
    (p.parent?'':/^[a-z0-9]/i.test(p.title)?'打开 ':'打开')+p.title,
    p.admin&&el('small',{class:'extension-local'},'本机'),!p.parent&&el('span',{'aria-hidden':'true'},'→'));
  return item.pages.filter(p=>!p.parent).map(main=>{
    const children=item.pages.filter(p=>p.parent===main.key);
    return el('div',{class:'extension-pages',role:'group','aria-label':main.title+'的页面'},pageLink(main),
      children.length>0&&el('div',{class:'extension-children'},children.map(pageLink)));
  });
}
function packageName(item,open,busy){
  const control=button(item.title,open,'package-name',busy);
  control.setAttribute('aria-label',item.title+'，查看详情');control.setAttribute('aria-haspopup','dialog');
  return control;
}
function cardHead(item,status,meta,name){
  const mark=(item.title.match(/^[a-z\d]{1,2}/i)?.[0]||Array.from(item.title)[0]||'·').toUpperCase();
  return el('header',{class:'extension-card-head'},el('span',{class:'extension-mark','aria-hidden':'true'},mark),
    el('div',{class:'extension-name'},el('h2',{},name),meta&&el('small',{},meta)),badge(status,item.error?'error':item.loaded?'ok':''));
}
function contributions(item,models){
  if(!item.loaded)return hint('此包当前未加载，没有生效的注册内容。');
  if(models)return [el('div',{class:'actions'},link('打开模型','models/'+item.key,'button quiet'),link('打开模块配置','models/'+item.key+'/config','button quiet')),modelDetails(item)];
  return [el('section',{class:'stack'},el('h3',{},'页面'),extensionPages(item)),el('section',{class:'stack'},el('h3',{},'后台注册'),
    hint('后台操作：'+(item.actions.join('、')||'无')),hint('监听事件：'+(item.events.join('、')||'无')))];
}
function enableSwitch(item,checked,disabled,toggle){
  return el('button',{type:'button',role:'switch',class:'enable-switch',disabled,
    'aria-label':item.title+'：启用插件','aria-checked':String(checked),'data-enable-key':item.key,
    title:'立即启用或停用此插件，保留插件数据。',onclick:toggle},
    '启用插件',el('span',{class:'switch-track','aria-hidden':'true'}));
}
export function renderManagement(group,onUpdated=()=>{},onActivity=()=>{}){
  const models=group==='models', path='/api/manage/'+group, noun=models?'模型模块':'通用插件';
  const root=el('div',{class:'stack manager extension-manager'}), list=el('div',{class:'extension-grid'}), live=el('p',{class:'hint','aria-live':'polite'});
  const total=el('strong',{}), info=hint(''), search=input('',()=>paint(),{type:'search','aria-label':'筛选'+noun,placeholder:models?'搜索模块名称或标识':'搜索插件名称、标识、用途或页面'});
  let canInstall=false,liveToggle=false,installer=null;
  const add=button(models?'＋ 安装模型模块':'＋ 安装插件',()=>openInstall(),'primary',true);
  add.title='也可把 ZIP 文件直接拖到此页';
  function canDropZip(){
    if(!root.isConnected||add.disabled)return false;
    const open=document.querySelector('dialog[open]');
    return !open||(open===installer?.modal&&!installer.working);
  }
  async function openInstall(files){
    try{
      const {showInstall}=await dialogs();if(!canDropZip())return;
      if(!installer?.modal.open){
        const view=showInstall(models,path,async data=>{if(root.isConnected){search.value='';await load();}notice(data.title+' 已安装，可在卡片中加载。');});
        installer=view;view.modal.addEventListener('close',()=>{if(installer===view)installer=null;},{once:true});
      }
      if(files)installer.pickFiles(files);
    }catch(e){if(root.isConnected)notice('安装窗口未能打开：'+e.message,true);}
  }
  root.append(el('div',{class:'extension-toolbar'},el('div',{},el('div',{class:'extension-inventory-title'},
    el('h2',{},models?'已安装模型模块':'已安装插件'),total),info),add,el('div',{class:'extension-search'},search)),live,list);
  let items=[],problem='',readError='',busy=false,reading=false,refreshing=false,updating='';
  const updateLabels={changed:'有本地更新',busy:'正在热更新',failed:'热更新失败',restart:'需要重启工作台',unavailable:'文件不可用'};

  function paint(){
    const q=search.value.trim().toLowerCase(), found=items.filter(i=>{
      const fields=models?[i.key,i.title]:[i.key,i.title,i.description,...i.pages.map(p=>p.title)];
      return fields.some(v=>v?.toLowerCase().includes(q));
    });
    const locked=busy||reading||!!readError;
    onActivity(refreshing,busy||reading);
    add.disabled=!canInstall||locked||!!problem;
    total.textContent=String(items.length);
    live.textContent=refreshing?'正在刷新列表…':reading&&!items.length?'正在读取列表…':readError||problem||(q?`匹配 ${found.length} 项`:'');
    list.replaceChildren(...found.map(item=>{
      const status=item.update?.state==='restart'?'停止异常':item.error?(item.loaded?'运行有提示':'加载失败'):(item.loaded?(models?'已加载':'运行中'):item.awaitingLoad?(item.update?.state==='failed'?'加载失败':'待加载'):'已停用');
      const flip=!models&&enableSwitch(item,item.loaded,!liveToggle||locked||!!problem||item.update?.state==='restart',()=>changeEnabled(item));
      const u=item.update, stage=updating===item.key?'busy':u?.state;
      const firstLoad=!item.loaded&&u?.available&&(item.awaitingLoad||stage==='failed'||stage==='changed');
      const loadButton=firstLoad&&button('加载',()=>loadPackage(item),'quiet',locked||!!problem||stage==='busy');
      const updateText=item.awaitingLoad&&stage==='changed'?'':updateLabels[stage];
      const hot=(updateText||u?.error)?el('div',{class:'manager-update'},
        updateText&&el('span',{class:'update-state','data-state':stage,role:'status'},updateText),
        u?.error&&el('p',{class:'manager-error'},u.error)):null;
      const open=async()=>{
        if(busy)return;
        const content=contributions(item,models);
        if(!canInstall){
          const body=el('div',{class:'stack'},hint('当前是旧版工作台；重启后可安装代码包并查看作者说明。'),content);
          const modal=dialog(item.title,body);modal.setAttribute('aria-label',item.title);
          modal.addEventListener('click',e=>{if(e.target.closest('a'))modal.close();});return;
        }
        try{const {showPackage}=await dialogs();if(root.isConnected&&!document.querySelector('dialog[open]'))showPackage(group,item,status,path,true,content);}
        catch(e){notice('详情未能打开：'+e.message,true);}
      };
      const settings=!models&&item.loaded&&item.pages.find(p=>p.key===item.settingsPage);
      const openModel=models&&item.loaded?link('打开','models/'+item.key,'button quiet'):null;
      const name=packageName(item,open,busy);
      const card=el('article',{class:'surface extension-card package-card','aria-label':item.title},
        cardHead(item,status,models?(item.loaded?`${item.presets.length} 个预设 · ${item.key}`:item.key):(item.version?'版本 '+item.version:item.key),name),
        (item.description||item.summary)&&el('p',{class:'extension-description'},item.description||item.summary),
        item.error&&el('p',{class:'manager-error'},item.error),
        el('footer',{class:'extension-footer'},hot,
          el('div',{class:'extension-footer-tools'},loadButton,openModel,
            settings?link('配置',`ext/${item.key}/${settings.key}`,'button quiet'):null,flip)));
      const primary=openModel||name;
      card.addEventListener('click',e=>{if(!e.target.closest('button,a')&&!window.getSelection()?.toString()){primary.focus();primary.click();}});
      return card;
    }));
    if(readError)list.append(button('重试',()=>load()));
    else if(!reading&&!found.length)list.append(hint(q?(models?'没有匹配项，请换个名称或标识。':'没有匹配项，请换个关键词。'):`还没有发现${noun}。请使用上方的安装入口添加可信包。`));
  }
  function received(data){canInstall=!!data.packageManager;liveToggle=!!data.liveToggle;items=models?data.items:data.items.map(withPageMetadata);problem=data.error;info.textContent=models?
    '点右上角「刷新」热更新已改动的模块，不改底模或预设。'+(data.shared?'':' 当前未开启共享工作台，插件不能交接素材。'):
    '开关立即启停插件；右上角「刷新」热更新已改动的插件。';
    if(!models&&!liveToggle)info.textContent='当前运行的是旧版工作台；请重启一次工作台以使用即时启停。';
    if(!canInstall)info.textContent='当前是旧版工作台。请先重启一次网页工作台以使用安装和完整详情。';
    paint();}
  const applyPackage=item=>api(path,{op:'reload',key:item.key,revision:item.update.revision,disk:item.update.disk});
  async function loadPackage(item){
    if(busy||reading||readError||item.loaded||!item.update?.available)return;
    busy=true;updating=item.key;paint();
    let applied=false;
    try{
      const data=!models&&liveToggle?await api(path,{op:'set_enabled',key:item.key,expected:false,enabled:true}):await applyPackage(item);
      applied=true;received(data);await onUpdated(group);
      if(root.isConnected)notice(item.title+' 已加载。');
    }catch(e){if(root.isConnected){notice((applied?'已更新，但刷新页面信息失败：':'')+e.message,true);await load();}}
    finally{busy=false;updating='';if(root.isConnected)paint();}
  }
  async function changeEnabled(item){
    if(!liveToggle||busy||reading||readError)return;
    const restore=document.activeElement?.dataset?.enableKey===item.key,enable=!item.loaded;
    busy=true;paint();
    try{const data=await api(path,{op:'set_enabled',key:item.key,expected:item.loaded,enabled:enable});
      if(root.isConnected)received(data);
      await onUpdated(group);
      if(root.isConnected)notice(item.title+(enable?' 已启用。':' 已停用。'));}
    catch(e){if(root.isConnected){notice(e.message,true);await load();}}
    finally{busy=false;if(root.isConnected){paint();
      if(restore&&document.activeElement===document.body)list.querySelector(`[data-enable-key="${CSS.escape(item.key)}"]`)?.focus({preventScroll:true});}}
  }
  async function load(manual=false){
    if(reading||(manual&&busy))return;
    reading=true;refreshing=manual||models;readError='';paint();
    try{
      const data=await api(manual&&!models?path+'?check=1':path);if(!root.isConnected)return;
      received(data);if(!manual||problem)return;
      const queue=items.filter(i=>i.loaded&&!i.awaitingLoad&&i.update?.available&&['changed','failed'].includes(i.update.state));
      if(!queue.length){notice(noun+'列表已刷新。');return;}
      // Action replies contain runtime status, not another disk scan. Keep the check
      // result for unchanged revisions until this refresh finishes (including missing files).
      const checked=new Map(items.map(i=>[i.key,i.update]));
      function progress(data){
        if(!models)for(const i of data.items){
          const scan=checked.get(i.key);
          if(scan?.revision===i.update?.revision&&['changed','unavailable'].includes(scan?.state)&&['current','updated'].includes(i.update?.state))i.update=scan;
        }
        received(data);
      }
      let applied=0;const errors=[];
      for(const item of queue){
        updating=item.key;if(root.isConnected)paint();
        try{const latest=await applyPackage(item);applied++;if(root.isConnected)progress(latest);}
        catch(e){errors.push(item.title+'：'+e.message);}
      }
      updating='';
      if(applied){try{await onUpdated(group);}catch(e){errors.push('更新页面入口失败：'+e.message);}}
      if(root.isConnected){
        if(errors.length){notice(errors.join('\n'),true);progress(await api(path));}
        else notice(noun+'已热更新 '+applied+' 项。');
      }
    }catch(e){readError='管理列表读取失败：'+e.message;}
    finally{reading=false;refreshing=false;updating='';if(root.isConnected)paint();}
  }
  void load();return {node:root,refresh:()=>load(true),sync:()=>{if(!busy)return load();},canDropZip,installZip:openInstall};
}
