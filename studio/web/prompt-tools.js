import {state, api, el, button, input, row, grid, hint, check, dialog, notice} from './ui.js';

const toggleKey = (page, model) => 'studio.prompt-ai.v1:'+JSON.stringify([page,model?.name??null,model?.filename??'']);
const memoryToggles = new Map();
export function optimizationEnabled(page, model) {
  const key=toggleKey(page,model);
  if(memoryToggles.has(key))return memoryToggles.get(key);
  try{return globalThis.localStorage?.getItem(key)==='true';}catch{return false;}
}
export function setOptimizationEnabled(page, model, value) {
  const key=toggleKey(page,model);memoryToggles.set(key,Boolean(value));
  try{globalThis.localStorage?.setItem(key,String(Boolean(value)));}catch{}
}
const COMBINED_TAG_LIMIT=6001; // Prior per-field limits plus the joining newline.
const usesCombinedTags=key=>state.plugins?.some(plugin=>plugin.key===key && plugin.combined_character_tags===true);
export function promptParts(d,key) {
  if(usesCombinedTags(key))return {character_detail_tags:d.characterDetailTags||'',lora_tags:d.loraTags||''};
  return {character_tags:d.characterTags||'',feature_tags:d.featureTags||'',lora_tags:d.loraTags||''};
}
export function addTags(current, text) {
  const next=(text||'').trim(), previous=(current||'').trim();
  if(!next || previous.split('\n').some(line=>line.trim().toLowerCase()===next.toLowerCase()))return previous;
  return [previous,next].filter(Boolean).join('\n');
}
export async function copyPromptText(text, title='标签') {
  if(!String(text||'').trim()){notice('没有可复制的'+title+'。',true);return false;}
  try{
    if(!globalThis.navigator?.clipboard?.writeText)throw new Error('clipboard unavailable');
    await navigator.clipboard.writeText(text);notice('已复制'+title);return true;
  }catch{
    const field=el('textarea',{rows:5,readonly:true,'aria-label':'手动复制'+title});field.value=text;
    dialog('复制'+title,el('div',{class:'stack'},hint('浏览器未允许自动复制，请选中下方内容复制。'),field));
    field.focus();field.select?.();return false;
  }
}
const copyButton=(label,text,title)=>{
  const control=button(label,async()=>{
    const copied=await copyPromptText(typeof text==='function'?text():text,title);
    if(!copied)return;
    const status=control.closest?.('dialog')?.querySelector?.('[data-copy-status]');
    const message='已复制'+title;
    if(status)status.textContent=message;
    control.textContent='已复制';
    control.setAttribute('aria-label',label+'（已复制）');
    clearTimeout(control._copyReset);
    control._copyReset=setTimeout(()=>{
      control.textContent=label;
      control.setAttribute('aria-label',label);
      if(status?.textContent===message)status.textContent='';
    },1800);
  },'quiet');
  control.setAttribute('aria-label',label);
  return control;
};
function tagsField(label,value,oninput,maxlength,placeholder) {
  const field=el('textarea',{rows:2,maxlength,placeholder,oninput:e=>oninput(e.target.value)});field.value=value||'';
  return row(label,field);
}

export function renderPromptTagFields(d, key, redraw) {
  if(usesCombinedTags(key))return el('div',{class:'prompt-tag-cluster stack'},
    tagsField('角色与特征标签',d.characterDetailTags,v=>d.characterDetailTags=v,COMBINED_TAG_LIMIT,'例如：角色英文名、所属作品、发色、瞳色、服装'),
    d.characterDetailTags?el('div',{class:'actions'},
      copyButton('复制角色与特征',()=>d.characterDetailTags,'角色与特征标签'),
      button('清空角色与特征',()=>{d.characterDetailTags='';redraw();},'quiet')):null);
  return el('div',{class:'prompt-tag-cluster stack'},
    grid(
      tagsField('角色标签',d.characterTags,v=>d.characterTags=v,2000,'例如：角色英文名、所属作品标签'),
      tagsField('特征标签',d.featureTags,v=>d.featureTags=v,4000,'例如：发色、瞳色、发型、服装')),
    (d.characterTags||d.featureTags)?el('div',{class:'actions'},
      copyButton('复制角色',()=>d.characterTags,'角色标签'),
      copyButton('复制特征',()=>d.featureTags,'特征标签'),
      copyButton('复制角色与特征',()=>[d.characterTags,d.featureTags].filter(Boolean).join(', '),'角色与特征标签'),
      button('清空角色与特征',()=>{d.characterTags='';d.featureTags='';redraw();},'quiet')):null);
}

export function renderCharacterTools(d,key,redraw) {
  d.characterSearch??={query:d.characterQuery||'',items:[],total:0};
  const search=d.characterSearch;
  const box=el('details',{class:'subform character-tools',ontoggle:e=>d.charactersOpen=e.target.open},el('summary',{},'角色搜索与特征标签'));
  box.open=d.charactersOpen??Boolean(search.searched);
  const query=input(search.query,v=>d.characterQuery=search.query=v,{type:'search',maxlength:120,placeholder:'角色中文名、英文名或作品名','aria-label':'角色名或作品名'});
  const runSearch=async()=>{
    const q=search.query.trim();if(!q){notice('请输入角色名或作品名。',true);query.focus();return;}
    search.controller?.abort('replace');
    const sequence=search.sequence=(search.sequence||0)+1;
    const controller=search.controller=new AbortController();

    search.busy=true;search.error='';search.warning='';search.translated='';
    submit.textContent='取消搜索';
    try{
      const reply=await api('/api/characters/search?q='+encodeURIComponent(q)+'&limit=20',undefined,'GET',{signal:controller.signal});
      if(sequence!==search.sequence)return;
      search.items=reply.items||[];search.total=reply.total||0;search.searched=q;search.warning=reply.warning||'';search.translated=reply.translated_query||'';
    }catch(err){
      if(sequence===search.sequence && controller.signal.reason!=='cancel' && controller.signal.reason!=='replace'){
        search.error=err.message;
      }
    }finally{

      if(sequence===search.sequence){search.busy=false;search.controller=null;redraw();}
    }
  };
  const submit=button(search.busy?'取消搜索':'搜索角色',()=>{
    if(search.busy){search.sequence=(search.sequence||0)+1;search.controller?.abort('cancel');search.controller=null;search.busy=false;redraw();return;}
    return runSearch();
  });
  const form=el('form',{class:'prompt-search',onsubmit:e=>{e.preventDefault();runSearch();}},query,submit);
  const inner=el('div',{class:'stack'},form,hint(usesCombinedTags(key)?'按名字或作品搜索，选择后自动填入上方「角色与特征标签」框。':'按名字或作品搜索，选择后自动填入上方角色标签与特征标签框。'));
  if(search.error)inner.append(el('p',{class:'hint prompt-error',role:'alert'},search.error));
  if(search.warning)inner.append(hint(search.warning));
  if(search.translated)inner.append(hint('英文检索：'+search.translated));
  if(search.searched&&!search.busy){
    inner.append(hint(search.items.length?`找到 ${search.total} 项${search.total>search.items.length?'，先显示前 '+search.items.length+' 项，请增加关键词缩小范围':''}`:'没有找到角色，试试英文名或作品名；也可以直接在上方填写标签。'));
    const results=el('div',{class:'character-results','aria-label':'角色搜索结果'});
    for(const character of search.items){
      const tags=character.character_tags||'',features=character.feature_tags||'';
      const add=()=>{
        if(usesCombinedTags(key)){
          const next=[tags,features].flatMap(text=>text.split('\n')).reduce(addTags,d.characterDetailTags||'');
          if(next.length>COMBINED_TAG_LIMIT){notice('标签过长，请先精简上方已有标签后再加入。',true);return;}
          d.characterDetailTags=next;
        }else{
          const nextCharacter=addTags(d.characterTags,tags),nextFeatures=addTags(d.featureTags,features);
          if(nextCharacter.length>2000||nextFeatures.length>4000){notice('标签过长，请先精简上方已有标签后再加入。',true);return;}
          d.characterTags=nextCharacter;d.featureTags=nextFeatures;
        }
        notice('已加入角色与特征标签');redraw();
      };
      results.append(el('article',{class:'character-result'},
        el('div',{class:'prompt-item-heading'},el('strong',{},character.name||character.id),character.copyright_name?el('small',{},character.copyright_name):null),
        tags?el('p',{class:'tag-preview'},tags):null,
        el('div',{class:'actions'},button('加入角色与特征',add,'quiet'),copyButton('复制角色标签',tags,'角色标签'),
          features?copyButton('复制特征',features,'特征标签'):null,copyButton('复制全部',[tags,features].filter(Boolean).join(', '),'角色与特征标签'))));
    }
    inner.append(results);
  }
  box.append(inner);return box;
}

export function renderOptimization(key, model, redraw) {
  const configured=state.config.ai?.enabled===true,enabled=optimizationEnabled(key,model);
  const toggle=check(configured&&enabled,value=>{setOptimizationEnabled(key,model,value);redraw();},'AI 优化提示词');
  toggle.querySelector('input').disabled=!configured||!model;
  return el('div',{class:'prompt-optimization-line'},toggle);
}
