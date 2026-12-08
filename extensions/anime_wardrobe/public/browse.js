import {el, button, dialog, notice, doAction} from '/assets/workbench-api.js';
const tops = ['coat','jacket','cardigan','robe','hoodie','sweater','knit','turtleneck','blouse','shirt','vest','camisole','corset'];
const bottoms = ['skirt','jeans','pants','shorts'];
const modifiers = ['pleated','denim','floral','lace','frill','ribbon','wool','chiffon','satin','leather','velvet','corduroy','mesh','tulle','polka-dot','suede','knit'];
function describe(id, tags, terms, category) {
  const has = t => tags.includes(t), top = tops.find(has), bottom = bottoms.find(has);
  const one = has('dress') ? 'dress' : has('swimsuit') ? 'swimsuit' : (has('bra') || has('briefs')) && !top && !bottom ? 'bra' : null;
  const parts = one ? [one] : [top,bottom].filter(Boolean);
  const titlePart = parts.length ? parts.map(t=>t==='bra'?'内衣':terms[t]).join(' · ') : category+'搭配';
  const mods = modifiers.filter(t=>has(t) && !parts.includes(t));
  const name = parts.length===1 && mods.length ? `${terms[mods[0]]}${titlePart}` : titlePart;
  return {id, tags, name, category, labels:tags.map(t=>terms[t])};
}


const SOURCE='https://ai-costume-anime-gallery.pages.dev/';
const REPO='https://github.com/Atom-kkk/AI-Costume-Anime-Resource-Library';
const STORE='extension.anime_wardrobe.favorites.v1', PAGE_SIZE=12;
const external=(text,url,cls='')=>el('a',{href:url,target:'_blank',rel:'noopener noreferrer',class:cls},text);
const action=(text,fn,cls='')=>{const b=button(text,()=>doAction(b,fn),cls);return b;};
const eyebrow=t=>el('span',{class:'aw-kicker'},t);
const normal=s=>s.normalize('NFKC').toLowerCase().trim();
function readSaved(){try{const a=JSON.parse(localStorage.getItem(STORE)||'[]');return new Set(Array.isArray(a)?a.filter(k=>typeof k==='string'):[]);}catch{return new Set();}}

function decode(bytes){return Uint8Array.from(atob(bytes),c=>c.charCodeAt(0));}
function picture(item,kind){
  const img=el('img',{'data-outfit':item.id,alt:item.id+(kind==='thumbs'?' 原版缩略图':' 完整展示图'),decoding:'async',hidden:''});
  const msg=el('span',{},'正在读取图片…');
  return el('div',{class:'aw-photo'},img,msg);
}
function display(img,src){
  return new Promise(resolve=>{
    const done=ok=>{img.onload=img.onerror=null;img.hidden=!ok;img.nextElementSibling.hidden=ok;resolve(ok);};
    img.onload=()=>done(true);img.onerror=()=>done(false);img.src=src;
  });
}
function galleryReader(ctx){
  return async function load(container,kind){
    if(!container.isConnected||ctx.signal.aborted)return;
    const images=[...container.querySelectorAll('img[data-outfit]')];
    const shown=await Promise.all(images.map(img=>display(img,ctx.assetUrl(`offline/${kind}/${img.dataset.outfit}.webp`))));
    const missing=images.filter((img,i)=>!shown[i]&&img.isConnected);
    if(!missing.length||ctx.signal.aborted)return;
    // Legacy installs may have their pictures only in the workbench data directory.
    let result={},error='未找到这张图片';
    try{result=await ctx.call('gallery-images',{kind,ids:missing.map(img=>img.dataset.outfit)});}
    catch(e){error=e?.status===429?'请求过于频繁，请稍后重试':'图片请求失败，请刷新后重试';}
    await Promise.all(missing.map(async img=>{
      if(!img.isConnected||ctx.signal.aborted)return;
      const bytes=result[img.dataset.outfit];
      if(!bytes){img.nextElementSibling.textContent=error;return;}
      const url=URL.createObjectURL(new Blob([decode(bytes)],{type:'image/webp'}));
      try{if(!await display(img,url))img.nextElementSibling.textContent='这张图片无法解码';}
      finally{URL.revokeObjectURL(url);}
    }));
  };
}
function showDetail(item, ctx, onSave, saved, restoreFocus, load){
  const file=el('input',{type:'file',accept:'image/png,image/jpeg,image/webp','aria-label':'选择单张本地参考图'});
  const prompt=el('textarea',{readonly:'',rows:3,'aria-label':'英文服装关键词',spellcheck:'false'},item.tags.join(', '));
  const message=el('p',{class:'aw-message',role:'status'});
  const preview=el('img',{class:'aw-upload-preview',alt:'选中的本地参考图',hidden:''});
  let objectUrl=null, selected=null;
  async function send(value){
    const result=await ctx.drafts.send(value);
    if (result&&!ctx.signal.aborted) message.textContent='已写入所选模型草稿，尚未提交生成。';
  }
  const importOriginal=action('上传',async()=>{
    message.textContent='正在读取 '+item.id+' 的服装图…';
    try{
      const {bytes,format}=await ctx.call('selected-image',{id:item.id});
      if(!box.open || ctx.signal.aborted)return;
      const original=new File([decode(bytes)],item.id+'.'+format,{type:'image/'+format});
      message.textContent='请选择素材位置；取消不会上传。';
      const result=await ctx.drafts.send(original);
      if(box.open)message.textContent=result?'已将 '+original.name+' 上传到所选素材位置。':'已取消，未上传素材。';
    }catch(err){if(box.open)message.textContent=err.message || '上传未完成，请重试。';}
  },'aw-primary');
  const sendFile=action('把这张图放入草稿',()=>send(selected));sendFile.disabled=true;
  function release(){if(objectUrl)URL.revokeObjectURL(objectUrl);objectUrl=null;}
  file.addEventListener('change',()=>{
    release();selected=null;sendFile.disabled=true;preview.hidden=true;preview.removeAttribute('src');message.textContent='';
    const f=file.files[0];if(!f)return;
    if(!['image/png','image/jpeg','image/webp'].includes(f.type)||!f.size||f.size>20*1024*1024){message.textContent='请选择一张不超过 20 MB 的 PNG、JPEG 或 WebP 图片。';file.value='';return;}
    selected=f;objectUrl=URL.createObjectURL(f);preview.src=objectUrl;preview.hidden=false;sendFile.disabled=false;
  });
  const star=button('',()=>{saved=onSave(item.id);setStar();});
  function setStar(){star.textContent=saved?'已收藏':'收藏这套';star.setAttribute('aria-pressed',String(saved));}setStar();
  const copy=action('复制英文词',async()=>{
    try{await navigator.clipboard.writeText(prompt.value);message.textContent='已复制英文服装词。';}
    catch{prompt.focus();prompt.select();message.textContent='已选中英文词，请使用系统复制。';}
  });
  const tags=el('div',{class:'aw-tags'},item.labels.map(t=>el('span',{},t)));
  const box=dialog(item.name,el('div',{class:'aw-detail'},
    el('div',{class:'aw-sheet'},el('div',{class:'aw-code'},item.category+'  /  '+item.id),picture(item,'img')),
    el('div',{class:'aw-actions'},importOriginal,external('查看原站参考图 ↗',SOURCE+'png/'+item.id+'.png','button'),star),
    el('h3',{},'服装关键词'),tags,prompt,
    el('div',{class:'aw-actions'},action('将英文词放入草稿',()=>send(prompt.value)),copy),
    el('details',{class:'aw-local'},el('summary',{},'使用已保存的单张参考图'),
      el('p',{},'在原站打开并保存所需图片，再从本机选择。选好草稿位置后才会上传，不会自动生图。'),file,preview,sendFile),message));
  box.classList.add('aw-dialog');box.setAttribute('aria-label',item.id+' 服装资料');
  void load(box,'img');
  const abort=()=>box.close();ctx.signal.addEventListener('abort',abort,{once:true});
  box.addEventListener('close',()=>{release();ctx.signal.removeEventListener('abort',abort);if(!ctx.signal.aborted)restoreFocus();},{once:true});
}

export async function mount(root,ctx){
  const css=el('link',{rel:'stylesheet',href:ctx.assetUrl('wardrobe.css')});
  const status=el('p',{class:'hint',role:'status'},'正在读取本地服装索引…');root.append(css,status);
  let data;
  try{const r=await fetch(ctx.assetUrl('index.json'),{signal:ctx.signal});if(!r.ok)throw Error();data=await r.json();}
  catch{if(!ctx.signal.aborted)status.replaceChildren('服装索引未能读取。 ',button('重新加载',()=>{root.replaceChildren();void mount(root,ctx);}));return;}
  if(ctx.signal.aborted)return;
  status.remove();
  const records=Object.entries(data.items).map(([id,tags])=>{
    const prefix=id.slice(0,3), x=describe(id,tags,data.terms,data.categories[prefix]);
    return {...x,prefix,search:normal([id,x.category,x.name,...tags,...x.labels].join(' '))};
  });
  const load=galleryReader(ctx);let timer;ctx.signal.addEventListener('abort',()=>clearTimeout(timer),{once:true});
  let saved=readSaved(), cat='', onlySaved=false, page=0;
  const count=el('span',{role:'status'}), grid=el('div',{class:'aw-grid'});
  const query=el('input',{type:'search',placeholder:'搜索：百褶、denim 或 SPR-0001','aria-label':'搜索服装',oninput:resetPage});
  const favFilter=button('',()=>{onlySaved=!onlySaved;resetPage();},'aw-filter');
  const categories=el('div',{class:'aw-categories',role:'group','aria-label':'服装分类'});
  for(const [key,label] of [['','全部'],...Object.entries(data.categories)]){
    const b=button(label,()=>{cat=key;resetPage();});b.dataset.key=key;categories.append(b);
  }
  const previous=button('上一页',()=>turn(-1)),next=button('下一页',()=>turn(1)),pageLabel=el('span',{});
  const pager=el('nav',{class:'aw-pager','aria-label':'服装分页'},previous,pageLabel,next);
  const results=el('div',{class:'aw-results'},eyebrow('CATALOGUE'),count);
  function clear(){query.value='';cat='';onlySaved=false;resetPage();query.focus();}
  function resetPage(){page=0;render();}
  function turn(step){page+=step;render();results.scrollIntoView({block:'nearest'});grid.querySelector('button')?.focus({preventScroll:true});}
  function toggle(id){
    // Merge with the latest copy so toggling one outfit doesn't erase saves made in another tab.
    let persisted;try{persisted=localStorage.getItem(STORE);}catch{}
    if(persisted!=null)saved=readSaved();
    if(saved.has(id))saved.delete(id);else saved.add(id);
    try{localStorage.setItem(STORE,JSON.stringify([...saved]));}catch{notice('浏览器未允许保存，收藏只在当前页面保留。');}
    render();return saved.has(id);
  }
  function card(x){
    const b=el('button',{class:'aw-card',type:'button','data-id':x.id,'aria-label':`${x.id} ${x.name}，查看资料`,onclick:()=>showDetail(x,ctx,toggle,saved.has(x.id),()=>{(grid.querySelector(`[data-id="${x.id}"]`)||query).focus({preventScroll:true});},load)},
      el('div',{class:'aw-figure'},el('div',{class:'aw-meta'},el('span',{},x.id),el('span',{},saved.has(x.id)?'★ 已收藏':x.category)),picture(x,'thumbs')),
      el('div',{class:'aw-caption'},el('strong',{},x.name),el('span',{class:'aw-tagline'},x.labels.slice(0,5).join(' / '))));
    return b;
  }
  function render(){
    const words=normal(query.value).split(/[\s,，、]+/).filter(Boolean);
    const matches=records.filter(x=>(!cat||cat===x.prefix)&&(!onlySaved||saved.has(x.id))&&words.every(w=>x.search.includes(w)));
    const pages=Math.max(1,Math.ceil(matches.length/PAGE_SIZE));page=Math.max(0,Math.min(page,pages-1));
    for(const b of categories.children)b.setAttribute('aria-pressed',String(b.dataset.key===cat));
    favFilter.textContent=`收藏夹 (${saved.size})`;favFilter.setAttribute('aria-pressed',String(onlySaved));
    count.textContent=`${matches.length.toLocaleString('zh-CN')} 套服装`;pageLabel.textContent=`${page+1} / ${pages}`;
    previous.disabled=page===0;next.disabled=page===pages-1;pager.hidden=pages<=1;
    grid.replaceChildren(...matches.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE).map(card));
    clearTimeout(timer);if(matches.length)timer=setTimeout(()=>load(grid,'thumbs'),100);
    if(!matches.length)grid.append(el('div',{class:'aw-empty'},el('h3',{},onlySaved&&!saved.size?'还没有收藏的服装':'没有符合条件的服装'),
      el('p',{},onlySaved&&!saved.size?'打开服装资料，点「收藏这套」即可留在此浏览器。':'可以减少关键词，或切换到其他分类。'),button('查看全部服装',clear)));
  }
  window.addEventListener('storage',e=>{if(e.key===STORE||e.key===null){saved=readSaved();render();}},{signal:ctx.signal});
  const info=el('details',{class:'aw-source'},el('summary',{},'素材来源与使用说明'),
    el('p',{},'原图库：ギア的「衣装集 アニメ版」。卡片和详情分别使用对应编号的原版缩略图和完整展示图。'),
    el('p',{},'原站允许逐张用于创作参考；禁止批量抓图、转载、再分发或转售图片，请勿用于表现真实人物或未成年人。以原站当前说明为准。'),
    el('div',{class:'aw-actions'},external('原图库及使用规则 ↗',SOURCE),external('GitHub 中文索引 ↗',REPO+'/tree/'+data.revision)));
  root.append(el('div',{class:'aw'},el('header',{class:'aw-head'},el('div',{},eyebrow('ATELIER  /  衣装档案'),el('h2',{},'服装索引'),
    el('p',{},'按标签找搭配。点开服装查看完整展示图，或把所选图片上传到素材。')),
    el('div',{class:'aw-edition'},eyebrow('COLLECTION'),el('strong',{},`${records.length.toLocaleString('zh-CN')}`),el('span',{},`${Object.keys(data.categories).length} 个分类`))),
    el('div',{class:'aw-tools'},el('div',{class:'aw-query'},query,favFilter),categories),results,grid,pager,info));render();
}
