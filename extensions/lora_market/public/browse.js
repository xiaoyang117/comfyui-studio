import {translationGroup,button,el,input,select,row,grid,hint,section,notice,doAction,dialog} from '/assets/workbench-api.js';
import {tabs,route} from './tabs.js';
const market={q:'',base:'',sort:'popular',index:0,pages:[],pending:false,searchEpoch:0,controller:null,modelController:null,versionEpoch:0,modelEpoch:0};
const options=values=>values.map(v=>[v,v]);
const fmt=bytes=>`${(bytes/1048576).toFixed(1)} MB`;
const params=v=>new URLSearchParams(v).toString();
const page=()=>market.pages[market.index];

export async function mount(root,ctx){
  const api=ctx.request, admin=ctx.getState().access.admin;
  const context=await api('/api/market/context');if(ctx.signal.aborted)return;
  if(!context.presets?.includes(market.preset))market.preset='';
  const redraw=()=>{if(!ctx.signal.aborted)root.replaceChildren(renderMarket(redraw));};
  ctx.signal.addEventListener('abort',()=>{
    if(market.pending)cancelSearch();if(market.loading)clearSelection();
  },{once:true});
  function clearSelection(){market.modelController?.abort('cancel');market.modelController=null;market.loading=false;market.pick=null;market.model=null;market.detail=null;market.version=null;market.file=null;market.modelEpoch++;market.versionEpoch++;}
  function cancelSearch(redraw){
    market.searchEpoch++;market.controller?.abort('cancel');market.controller=null;market.pending=false;
    if(redraw)redraw();
  }
  function syncSource(){
    const scope=JSON.stringify([admin,context.enabled,context.source]);
    if(scope!==market.scope){cancelSearch();Object.assign(market,{scope,index:0,pages:[],bases:context.bases,preset:'',pending:false,liveBases:false});clearSelection();}
  }
  async function search(redraw,next=false){
    if(next && market.pending)return;
    if(next && market.index+1<market.pages.length){market.index++;clearSelection();redraw();return;}
    if(next && !page()?.next_cursor)return;
    market.controller?.abort('replace');
    let direct;const scope=market.scope,epoch=++market.searchEpoch;
    const controller=market.controller=new AbortController();

    market.pending=true;redraw();
    try{
      const args=next?{...market.query,cursor:page().next_cursor}:{q:market.q.trim(),base:market.base,sort:market.sort};
      const reply=await api('/api/market/search?'+params(args),undefined,'GET',{signal:controller.signal});
      if(scope!==market.scope || epoch!==market.searchEpoch)return;
      if(next){market.pages.push(reply);market.index++;}else{market.pages=[reply];market.index=0;market.query=args;}
      clearSelection(); direct=reply.items.length===1 && reply.items[0].direct && reply.items[0];
    }catch(error){
      if(epoch===market.searchEpoch && controller.signal.reason!=='cancel' && controller.signal.reason!=='replace'){
        notice(error.message,true);
      }
    }finally{

      if(scope===market.scope && epoch===market.searchEpoch){market.pending=false;market.controller=null;redraw();}
    }
    if(direct && epoch===market.searchEpoch)chooseModel(direct,redraw);
  }
  async function chooseModel(item,redraw){
    clearSelection();const epoch=market.modelEpoch;
    const controller=market.modelController=new AbortController();

    market.loading=true;market.pick=item.id;redraw();
    try{
      const reply=await api('/api/market/model/'+item.id + (item.selected_version_id ? '?version='+item.selected_version_id : ''),undefined,'GET',{signal:controller.signal});
      if(epoch!==market.modelEpoch)return;
      market.model=reply;
      const selected=item.selected_version_id || reply.selected_version_id || reply.versions.find(v=>!market.query?.base || v.base_model===market.query.base)?.id || reply.versions[0]?.id;
      chooseVersion(selected,redraw,false);
    }catch(error){
      if(epoch===market.modelEpoch && controller.signal.reason!=='cancel'){
        notice(error.message,true);
      }
    }finally{

      if(epoch===market.modelEpoch){market.loading=false;market.modelController=null;redraw();}
    }
  }
  function chooseVersion(id,redraw,render=true){
    ++market.versionEpoch;market.detail=null;
    const version=market.model?.versions.find(v=>Number(v.id)===Number(id));
    market.version=version;
    market.file=(version?.files.find(f=>f.primary)||version?.files[0])?.id;
    if(render)redraw();
  }
  async function syncBases(control,redraw){
    await doAction(control,async()=>{
      const reply=await api('/api/market/bases?refresh=1');market.liveBases=true;
      if(ctx.signal.aborted)return;
      market.bases=[...new Set([...reply.items,...market.bases])];
      notice(reply.warning?'无法同步，继续使用内置系列：'+reply.warning:'已同步 '+reply.items.length+' 个底模系列', Boolean(reply.warning));redraw();
    });
  }
  function statistic(stats){
    const keys={downloadCount:'下载',rating:'评分',ratingCount:'评分人数',thumbsUpCount:'点赞',thumbsDownCount:'不喜欢',favoriteCount:'收藏',commentCount:'评论'};
    return Object.entries(stats||{}).map(([key,value])=>`${keys[key]||key} ${value}`).join(' · ');
  }
  function marketPreviews(items){
    const urls=items.map(item=>typeof item==='string'?item:item?.url).filter(url=>typeof url==='string'&&url);
    if(!urls.length)return hint('此版本没有可展示的示例图。');
    const status=el('p',{class:'hint',role:'status',hidden:''});
    let failed=0;
    const samples=urls.map((url,i)=>{
      const image=el('img',{alt:`示例图 ${i+1}`,loading:'lazy',onerror:()=>{
        image.replaceWith(hint(`示例图 ${i+1} 加载失败`));
        failed++;
        status.hidden=false;
        status.textContent=(failed===urls.length?'示例图均未加载成功。':`${failed} 张示例图未加载成功。`)+
          '可检查 LoRA 超市接入配置中的代理，或在 C 站查看。';
      }});
      image.src='/api/market/preview?'+params({url});
      return image;
    });
    return el('div',{class:'stack'},el('div',{class:'sample-grid'},samples),status);
  }
  async function details(control){
    const model=market.model, version=market.version;
    await doAction(control,async()=>{
      const detail=await api(`/api/market/model/${model.id}/${version.id}`);
      const links=detail.previews||[];
      const words=(detail.trigger_words||[]).join(', ');
      const translation=translationGroup(['模型说明中文译文','版本说明中文译文','触发词中文译文'],undefined,{available:()=>context.translation});
      // Keep the original complete; bound the background request for exceptionally long descriptions.
      const description=text=>text?.length>3000 ? text.slice(0,3000).replace(/[\uD800-\uDBFF]$/, '')+'…' : text;
      translation.update([description(model.description),description(detail.description),words],
        [model.description,detail.description].some(text=>text?.length>3000));
      if(ctx.signal.aborted)return;
      const modal=dialog(model.name,el('div',{class:'stack'},hint(`${model.creator||'作者未注明'} · ${detail.base_model} · ${detail.name}`),
        hint([statistic(model.stats),statistic(detail.stats),detail.published].filter(Boolean).join('  /  ')),
        hint(model.tags?.length?'标签：'+model.tags.join(' · '):''),
        translation.controls,
        model.description?el('div',{class:'description'},model.description):hint('没有作者说明。'),
        translation.outputs[0],
        detail.description?el('div',{class:'description'},el('strong',{},'版本说明'),el('div',{},detail.description)):null,
        translation.outputs[1],
        words?el('div',{class:'actions'},hint('触发词：'+words),button('复制触发词',e=>doAction(e.currentTarget,async()=>{
          await navigator.clipboard.writeText(words);notice('已复制原文触发词');
        })),ctx.getState().shared_workspace?submitWords(words):null):null,
        translation.outputs[2],
        marketPreviews(links),
        el('a',{href:`https://${context.source}/models/${model.id}?modelVersionId=${detail.id}`,target:'_blank',rel:'noreferrer'},'在 C 站打开')));
      const close=()=>modal.close();ctx.signal.addEventListener('abort',close,{once:true});
      modal.addEventListener('close',()=>ctx.signal.removeEventListener('abort',close),{once:true});
    });
  }
  function submitWords(words){
    return button('提交触发词',e=>doAction(e.currentTarget,async()=>{
      if(await ctx.drafts.send(words,{appendSeparator:'\n'}))notice('触发词已写入你选择的文字框');
    }),'quiet');
  }
  function renderMarket(redraw){
    syncSource();
    if(!context.enabled)return el('div',{},tabs(ctx),section('LoRA 超市尚未启用',
      hint(admin?'打开接入配置，选择资源源并保存。':'请联系工作台维护者启用 LoRA 超市。'),admin?el('a',{href:'#'+route('settings')},'打开接入配置'):null));
    if(!market.liveBases){market.liveBases=true;api('/api/market/bases').then(reply=>{
      if(ctx.signal.aborted)return;
      market.bases=[...new Set([...reply.items,...market.bases])];
      const control=root.querySelector('#market-bases');
      if(control&&!ctx.signal.aborted)control.replaceChildren(...market.bases.map(v=>new Option(v,v)));
    }).catch(()=>{});}
    const filter=el('form',{class:'stack',onsubmit:e=>{e.preventDefault();search(redraw);}},
      row('关键词 / 模型 ID / 页面链接',input(market.q,v=>market.q=v,{placeholder:'留空浏览热门 LoRA',maxlength:350})),
      grid(row('筛选底模系列',input(market.base,v=>market.base=v,{list:'market-bases',placeholder:'全部系列'})),
        row('排序',select([['最多下载','popular'],['最新发布','latest'],['最高评分','liked']],market.sort,v=>market.sort=v))),
      el('datalist',{id:'market-bases'},market.bases.map(v=>el('option',{value:v}))),el('div',{class:'actions'},
      el('button',{class:'primary'},market.pending?'重新搜索':'搜索 LoRA'),market.pending?button('取消等待',()=>cancelSearch(redraw),'quiet'):null,
      button('同步底模系列',e=>syncBases(e.currentTarget,redraw))));
    const p=page();
    const matches=el('div',{class:'stack'},filter,hint(p?`第 ${market.index+1} 页 · ${p.items.length} 个结果`:'可查找资源、查看说明与触发词。'),
      el('div',{class:'result-list'},...(p?.items||[]).map(item=>el('button',{type:'button','aria-pressed':market.pick===item.id,
        onclick:()=>chooseModel(item,redraw)},el('span',{},el('strong',{},item.name),el('small',{},[item.creator,...item.bases].filter(Boolean).join(' · ')))))),
      p && el('div',{class:'actions'},button('上一页',()=>{market.index--;clearSelection();redraw();},'',market.pending||market.index===0),
        button('下一页',()=>search(redraw,true),'',market.pending||(!p.next_cursor&&market.index+1>=market.pages.length))));
    const v=market.version, model=market.model;
    const info=el('div',{class:'stack'});
    if(market.loading)info.append(hint('正在读取版本信息…'));
    else if(!model)info.append(hint('选择一项资源，查看版本、触发词和文件。'));
    else{
      info.append(...[el('h3',{},model.name),hint(model.creator),
        row('版本',select(model.versions.map(v=>[[v.name,v.base_model].filter(Boolean).join(' · '),String(v.id)]),String(v?.id),id=>chooseVersion(id,redraw))),
        row('文件',select((v?.files||[]).map(f=>[`${f.name} · ${fmt(f.size_bytes||0)}`,String(f.id)]),String(market.file),id=>market.file=Number(id))),
        admin?row('下载方式',select([[context.auto_install?'自动匹配同系列预设':'仅下载到便携库',''],...options(context.presets)],market.preset||'',name=>{market.preset=name;redraw();})):null,
        v?.trigger_words?.length?hint('触发词：'+v.trigger_words.join(', ')):hint('这个版本未提供触发词。'),
        el('div',{class:'actions'},button('查看详情',e=>details(e.currentTarget),'',!v),
          v?.trigger_words?.length?button('复制触发词',e=>doAction(e.currentTarget,async()=>{await navigator.clipboard.writeText(v.trigger_words.join(', '));notice('已复制触发词');})):null,
          ctx.getState().shared_workspace&&v?.trigger_words?.length?submitWords(v.trigger_words.join(', ')):null,
          admin?button(market.preset?'下载并关联':'开始下载',e=>doAction(e.currentTarget,async()=>{
            await api('/api/market/download',{version:v.id,file:market.file,preset:market.preset||''});
            notice('已加入下载队列');ctx.navigate(route('downloads'));
          }),'primary',!v||!market.file):hint('下载与模型关联由工作台维护者管理。'))].filter(Boolean));
    }
    return el('div',{},tabs(ctx),el('div',{class:'columns'},section('资源检索',matches),section(admin?'版本与下载':'版本信息',info)));
  }
  redraw();
}
