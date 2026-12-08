import {state, api, button, el, input, select, row, grid, hint, section, notice, doAction} from './ui.js';
import {renderPromptTagFields, renderCharacterTools, renderOptimization, optimizationEnabled, promptParts} from './prompt-tools.js';
import {translationGroup} from './translation.js';
const drafts = new Map();
const draftFields = new Set(`width height count prompt seed seedMode lora strength denoise resize model feature
  parameter guidance fields layout refs image source mask role extra media loraOpen loraAutoSelect loraSelection
  charactersOpen characterQuery characterTags featureTags characterDetailTags loraTags filledPrompt
  visionImages visionIntent visionResult visionOpen visionAppliedPrefix visionAppliedResult visionOriginalPrompt
  visionResultFeature visionResultModel visionWrittenPrompt job pendingPrompt pendingSeed`.split(/\s+/));
const localOnlyFields=new Set(['pendingPrompt','pendingSeed']);
const sharedUrl=key=>'/api/model-drafts/'+encodeURIComponent(key);
const canShareDraft=key=>state.shared_workspace===true&&state.plugins?.some(item=>item.key===key);

function flushDraft(key,entry){
  if(entry.writing)return entry.writing;
  if(!entry.dirty.size||!canShareDraft(key))return;
  return entry.writing=writeDraft(key,entry);
}
async function writeDraft(key,entry){
  const snapshot=new Map(entry.dirty);
  entry.dirty.clear();
  entry.inFlight=snapshot;
  try{
    await api(sharedUrl(key),Object.fromEntries(snapshot));
    if(entry.saveError)entry.saveError=false;
  }catch(error){
    for(const [field,value] of snapshot)if(!entry.dirty.has(field))entry.dirty.set(field,value);
    if(!entry.saveError)notice('草稿已留在当前浏览器，未能保存到工作台：'+error.message,true);
    entry.saveError=true;
  }finally{entry.writing=false;entry.inFlight=null;entry.persist();}
  if(entry.dirty.size&&!entry.saveError)scheduleDraft(key,entry);
}
function scheduleDraft(key,entry){
  clearTimeout(entry.timer);
  entry.timer=setTimeout(()=>flushDraft(key,entry),280);
}
// Flush recent field edits before a tool reads or appends to this browser’s draft.
export async function prepareSharedDraft(key){
  const entry=drafts.get(key);
  if(!entry||!canShareDraft(key))return;
  if(entry.writing)await entry.writing;
  if(entry.dirty.size)await flushDraft(key,entry);
  if(entry.dirty.size||entry.saveError)throw new Error('模型页仍有未保存的草稿，请稍后重试');
}
export function sharedDraftReady(key){return !canShareDraft(key)||drafts.get(key)?.hydrated===true;}
export async function readSharedDraft(key,{editing=()=>false}={}){
  if(!canShareDraft(key))return false;
  draftFor(key);
  const entry=drafts.get(key);
  if(entry.dirty.size&&!entry.writing&&entry.saveError)void flushDraft(key,entry);
  if(entry.fetching||entry.writing||entry.dirty.size)return false;
  entry.fetching=true;
  try{
    const result=await api(sharedUrl(key));
    return !editing() && receiveSharedDraft(key,result);
  }catch{ return false; }
  finally{entry.fetching=false;}
}
// A tool may return to an already-opened model page before its next poll.
export function receiveSharedDraft(key,{draft,revision}){
  const entry=drafts.get(key);
  if(!entry||entry.writing||entry.dirty.size||(entry.revision!==null&&revision<=entry.revision))return false;
  const first=!entry.hydrated;
  entry.hydrated=true;
  entry.revision=revision;
  if(!revision)return false;
  let changed=false;
  for(const prop of draftFields){
    if(localOnlyFields.has(prop)||!Object.hasOwn(draft,prop))continue;
    if(JSON.stringify(entry.data[prop])!==JSON.stringify(draft[prop])){
      entry.data[prop]=draft[prop];changed=true;
      if(prop==='lora')entry.data.triggerEntry=null;
    }
  }
  // Local storage is a fallback only; do not echo received values back to the server.
  if(changed||first)entry.persist();
  return changed;
}

const seedLimit=2**48;
const randomSeed=()=>Math.floor(Math.random()*seedLimit);
function advanceSeed(d,job){
  const pending=d.pendingSeed;
  if(!pending || pending.id!==job?.id || active.has(job.status))return;
  d.pendingSeed=null;
  if(job.status!=='done')return;
  const used=job.seed ?? pending.seed;
  if(d.seedMode==='random'){
    const next=randomSeed();
    d.seed=String(next===used?(next+1)%seedLimit:next);
  }else if(!d.seed)d.seed=String(used);
}
const translations = new WeakMap();
const active = new Set(['pending','preparing','running']);
const promptDraftSignature=(d,key)=>JSON.stringify([d.model,d.feature,d.prompt,promptParts(d,key)]);
function fillCompletedPrompt(d,key,job){
  const pending=d.pendingPrompt;
  if(!pending || pending.id!==job?.id || active.has(job.status))return;
  d.pendingPrompt=null;
  if(job.status!=='done' || !job.positive_prompt || pending.signature!==promptDraftSignature(d,key))return;
  showActualPrompt(d,job);
}
function showActualPrompt(d,job){
  if(typeof job.positive_prompt!=='string')return;
  const body=job.optimized_prompt||(job.original_prompt??d.prompt).trim();
  const text=job.positive_prompt;
  const combined=job.prompt||'';
  const start=combined && body && combined.endsWith(body) ? text.indexOf(combined) : -1;
  const position=start<0?-1:start+combined.length-body.length;
  // Keep the editable subject separate from tags/preset text so the next run
  // does not feed those additions through the composer a second time.
  d.prompt=body;
  d.filledPrompt={text,translationSource:text,model:d.model,feature:d.feature,prefix:position<0?'':text.slice(0,position),
    suffix:position<0?'':text.slice(position+body.length)};
}
function setPromptInput(d,value){
  const filled=d.filledPrompt;
  if(!filled){d.prompt=value;return;}
  if(!value){d.filledPrompt=null;d.prompt='';return;}
  const {prefix,suffix}=filled;
  if(value.length>=prefix.length+suffix.length && value.startsWith(prefix) && value.endsWith(suffix)){
    d.prompt=value.slice(prefix.length,value.length-suffix.length);
    d.filledPrompt={...filled,text:value,translationSource:null};
  }else{
    d.filledPrompt=null;d.prompt=value;
  }
}
export function draftFor(key) {
  const workspace=String(state.token||'').slice(0,24);
  if(drafts.get(key)?.workspace===workspace)return drafts.get(key).draft;
  const storageKey='studio.drawing-draft.v1:'+JSON.stringify([workspace,key]);
  const data={width:1024,height:1024,count:1,prompt:'',seed:'',seedMode:'fixed',lora:'',strength:.8,
    denoise:.6,resize:'contain',parameter:'',guidance:'',fields:{},layout:[],refs:[],image:0,
    visionImages:[],visionIntent:'',visionResult:'',characterTags:'',featureTags:'',characterDetailTags:'',loraTags:''};
  if(workspace){
    try{
      const saved=JSON.parse(globalThis.localStorage?.getItem(storageKey)||'null');
      for(const prop of draftFields)if(saved && Object.hasOwn(saved,prop))data[prop]=saved[prop];
    }catch{/* Unavailable storage should not block generation. */}
  }
  const snapshot=()=>Object.fromEntries([...draftFields].map(key=>[key,data[key]]));
  const pendingKey=storageKey+':shared-pending';
  const entry={workspace,data,dirty:new Map(),hydrated:false,revision:null};
  if(workspace&&canShareDraft(key)){
    try{
      const pending=JSON.parse(globalThis.localStorage?.getItem(pendingKey)||'[]');
      for(const [prop,value] of pending)if(draftFields.has(prop)&&!localOnlyFields.has(prop))entry.dirty.set(prop,value);
    }catch{}
    if(entry.dirty.size)scheduleDraft(key,entry);
  }
  const persist=entry.persist=()=>{if(workspace){try{
    globalThis.localStorage?.setItem(storageKey,JSON.stringify(snapshot()));
    if(canShareDraft(key))globalThis.localStorage?.setItem(pendingKey,JSON.stringify([...new Map([
      ...(entry.inFlight||[]),...entry.dirty]) ]));
  }catch{}}};
  let queued=false;
  const draft=new Proxy(data,{set(target,prop,value){
    const changed=target[prop]!==value;
    target[prop]=value;
    if(changed&&draftFields.has(prop)&&!localOnlyFields.has(prop)&&canShareDraft(key)){
      entry.dirty.set(prop,value===undefined?null:value);
      scheduleDraft(key,entry);
    }
    if(workspace && changed && draftFields.has(prop) && !queued){
      queued=true;
      queueMicrotask(()=>{
        queued=false;
        persist();
      });
    }
    return true;
  }});
  entry.draft=draft;
  drafts.set(key,entry);
  return draft;
}
function modelsFor(key) { return state.models.filter(model=>key==='draw'?Boolean(model.filename):model.name!=null&&model.tools[key]?.length); }
function drawFeature(model) {
  return {key:'draw',title:'绘图',fields:[],hint:'描述希望生成的画面、主体、构图和风格',source_allowed:true,
    guidance_allowed:false,single_prompt:true,prompt_required:true,...model.draw};
}
function findModel(models, name) { return models.find(model=>model.name === name); }
const options = names => names.map(name=>[name,name]);
const outputSizes=model=>model?.output_sizes??[[1024,1024],[832,1216],[1216,832]];
const img = (url,alt='') => el('img',{src:url,alt,loading:'lazy'});
export function renderDrawing(key, redraw, {title,compose,llm={optimize:true,reference:true}}={}) {
  const d = draftFor(key);
  const plugin = key==='draw'?null:state.plugins.find(item=>item.key === key);
  const models = modelsFor(key);
  if (d.model === undefined && models.length) {d.model=models[0].name;[d.width,d.height]=outputSizes(models[0])[0];}
  const model = findModel(models,d.model);
  const sizes=outputSizes(model);
  if(model&&!sizes.some(([w,h])=>w===d.width&&h===d.height))[d.width,d.height]=sizes[0];
  const features = key==='draw'?(model?[drawFeature(model)]:[]):model?.tools[key] || [];
  const feature = features.find(f=>f.key===d.feature) || features.find(f=>f.key===plugin?.default) || features[0];
  if (feature) d.feature = feature.key;
  const singlePrompt = Boolean(feature?.single_prompt);
  const fields = singlePrompt ? [] : feature?.fields || [];
  const modelBlock = el('div',{class:'stack'});
  const modelChoice = select([['请选择模型预设','!'],...models.map(m=>[m.name ?? '通用模型',valueKey(m.name)])],
    model ? valueKey(model.name) : '!',v=>{d.model = v === '!' ? '!none' : decodeKey(v); d.role = undefined; [d.width,d.height]=outputSizes(findModel(models,d.model))[0]; d.lora=''; redraw();});
  modelBlock.append(row('模型预设',modelChoice, model ? (model.filename || '未设置全局底模')+' · '+model.profile : '请在当前模型模块的「配置」页添加底模。'));
  if (plugin && features.length > 1) modelBlock.append(row('生成方式',select(features.map(f=>[f.title,f.key]),feature?.key,v=>{d.feature=v;redraw();},{disabled:!features.length})));
  for (const field of fields) modelBlock.append(row(field.title,input(d.fields[field.key],v=>d.fields={...d.fields,[field.key]:v},{placeholder:field.placeholder,maxlength:4000})));
  if(d.filledPrompt && (d.filledPrompt.model!==d.model || d.filledPrompt.feature!==d.feature))d.filledPrompt=null;
  const currentJob=state.jobs.find(item=>item.id===d.job);
  fillCompletedPrompt(d,key,currentJob);
  advanceSeed(d,currentJob);
  const prompt = el('textarea',{id:'drawing-prompt',rows:4,maxlength:8000,placeholder:feature?.hint || plugin?.hint || '例如：窗边的蓝色陶瓷杯，清晨柔光、水彩插画',oninput:e=>{setPromptInput(d,e.target.value);translations.get(e.target).update([]);}});
  prompt.value=d.filledPrompt?.text??d.prompt;
  const translation=translationGroup(['提示词中文译文'],'显示译文',{asButton:true});
  translations.set(prompt,translation);
  translation.update([d.filledPrompt?.translationSource]);
  const promptSwitches=el('div',{class:'prompt-switches'},translation.controls,llm.optimize?renderOptimization(key,model,redraw):null);
  const positiveQuality=model?.positive_quality && !feature?.layout ? hint('预设正向质量词：'+model.positive_quality):null;
  const negativeQuality=model?.negative_quality ? hint('预设负向质量词：'+model.negative_quality):null;
  const promptBlock=el('div',{class:'prompt-cluster'},row('提示词',prompt),promptSwitches,
    translation.outputs[0],positiveQuality,negativeQuality,renderPromptTagFields(d,key,redraw));
  const layout=feature?.layout?el('div',{class:'actions'},button('编辑文字与对象布局',async()=>{try { const editor=await import(plugin.layout_asset); editor.editLayout(d,redraw); } catch(err) { notice('布局编辑器不可用：'+err.message,true); }}),hint(`已设置 ${d.layout.length} 个区域`)):null;
  const canImg2Img = Boolean(feature && feature.source_allowed !== false && (feature.native || feature.native_edit || feature.offers_source || (feature.min_images||0) > 0));
  const source = canImg2Img ? d.source : null;
  const role = model?.role_candidates || [];
  if (feature?.role_lora) {
    if (d.role === undefined) d.role = role.includes(model?.role) ? model.role : '';
    modelBlock.append(row('功能 LoRA',select([['请选择配套 LoRA',''],...options(role)],d.role,v=>d.role=v), '先在当前模块的「配置」页分配给该底模。'));
  }
  const numberField = (title,key,min,max,step=1,disabled=false) => row(title,input(d[key],v=>d[key]=v,{type:'number',min,max,step,disabled}));
  const output=grid(row('出图尺寸',select(model?sizes.map(([w,h])=>[`${w} × ${h}`,`${w}x${h}`]):[['请先选择模型预设','']],
    `${d.width}x${d.height}`,value=>{[d.width,d.height]=value.split('x').map(Number);},{disabled:!model}),
    '可选项由模型预设决定。'),
    numberField('张数','count',1,state.config.generation.max_batch));
  // 1. 原图、参考图与蒙版（仅支持图生图/参考图的模型显示）
  const images=canImg2Img?uploads(d,feature,redraw):null;
  // 2. 采样与种子
  const extra = el('details',{class:'subform',ontoggle:e=>d.extra=e.target.open},el('summary',{},'采样与种子'),el('div',{class:'stack'},
    row('采样策略',select([['按预设策略',''],['模型推荐','recommended'],['精细生成','quality'],['沿用保存参数','saved']],d.parameter,v=>d.parameter=v)),
    plugin?.guidance && feature?.guidance_allowed ? row(plugin.guidance,select([['按采样策略',''],['启用推荐引导','on'],['关闭引导','off']],d.guidance,v=>d.guidance=v)) : null,
    el('div',{class:'seed-row'},row('种子',input(d.seed,v=>{d.seed=v;d.pendingSeed=null;},
      {id:'drawing-seed',inputmode:'numeric',placeholder:'留空自动取种子'})),
      select([['固定','fixed'],['生成后随机','random']],d.seedMode,v=>d.seedMode=v,{'aria-label':'种子模式'})),
    source ? grid(row('尺寸适配',select([['等比留白','contain'],['居中裁切','crop'],['拉伸','stretch']],d.resize,v=>d.resize=v)),
      numberField('重绘幅度','denoise',0,1,.05,Boolean(feature.native))) : null));
  extra.open = Boolean(d.extra);
  // 3. LoRA 与激活词
  const loras = model?.loras || [];
  if(d.lora&&!loras.includes(d.lora))d.lora='';
  const loraTags=el('textarea',{'aria-label':'LoRA 激活词',rows:3,maxlength:4000,
    placeholder:'可手动填写，或从素材提交窗口选择此文字框。',oninput:e=>d.loraTags=e.target.value});
  loraTags.value=d.loraTags||'';
  const loraBox=el('details',{class:'subform lora-tools',ontoggle:e=>d.loraOpen=e.target.open},el('summary',{},'LoRA 与激活词'),
    el('div',{class:'stack'},row('LoRA',select([['不使用 LoRA',''],...options(loras)],d.lora,v=>{d.lora=v;d.loraOpen=true;redraw();})),
      numberField('LoRA 强度','strength',-1,2,.05),row('LoRA 激活词',loraTags),
      !loras.length?hint('此模型预设还没有分配 LoRA，可由维护者在当前模块的「配置」页添加。'):null));
  loraBox.open=d.loraOpen??Boolean(plugin?.lora_open_by_default||d.lora||d.loraTags);
  // 4. 角色搜索与特征标签
  const characters=renderCharacterTools(d,key,redraw);
  // 5. VLM images are independent of direct image inputs and are never sent to the drawing workflow.
  const reference=llm.reference && (!canImg2Img || feature?.declares_vision) ? referencePrompt(d,key,model,feature,fields,redraw):null;
  const blocks={model:modelBlock,prompt:promptBlock,layout,output,images,sampling:extra,lora:loraBox,characters,reference};
  const form = section(title || plugin?.title || '生成设置',el('div',{class:'stack'},
    compose?compose(blocks):Object.values(blocks)));
  const result = section('结果预览'); result.classList.add('result-pane','stack'); result.id='drawing-result';
  result.dataset.key = key;
  const run = button('开始生成',async()=>{
    if (d.sending || !model || !feature) return;
    if(d.optimizing){notice('正在预览优化结果，请稍候。');return;}
    if (![d.width,d.height,d.count].every(Number.isInteger) || d.count<1 || d.count>state.config.generation.max_batch ||
      [d.width,d.height].some(n=>n<64 || n>32768) || (d.seed && (!/^\d{1,15}$/.test(d.seed) || Number(d.seed)>=seedLimit))) {
      notice('请填写有效的宽高、张数与种子。',true); return;
    }
    const payload={prompt:d.prompt,...promptParts(d,key),optimize_prompt:llm.optimize===true&&state.config.ai?.enabled===true&&optimizationEnabled(key,model),model:model.name,width:d.width,height:d.height,count:d.count,seed:d.seed ? Number(d.seed) : randomSeed(),
      denoise:d.denoise,resize_mode:d.resize,follow_source:false,lora:loras.includes(d.lora) ? d.lora : '',lora_strength:d.strength,
      model_options:{feature:feature.key,parameter_mode:d.parameter,...Object.fromEntries(fields.map(f=>[f.key,d.fields[f.key]||'']))}};
    if (![d.prompt,...Object.values(promptParts(d,key))].some(value=>value.trim()) && feature.prompt_required) { notice('请填写提示词或角色标签。',true);prompt.focus();return; }
    if(plugin)payload.model_plugin=key;
    if (plugin?.guidance && feature.guidance_allowed) payload.model_options[plugin.guidance_option]=d.guidance;
    if (plugin?.sizes) payload.model_options.native_size=({2048:'2k',4096:'4k'})[Math.max(d.width,d.height)]||'current';
    if (feature.role_lora) payload.model_options.reference_lora=d.role || '';
    if (feature.layout) payload.model_options.layout=d.layout;
    if (source) Object.assign(payload,{source:source.id,mask:d.mask?.id || '',references:d.refs.map(f=>f.id)});
    const signature=promptDraftSignature(d,key);
    const seedAtSubmit=d.seed;
    d.sending=true; run.disabled=true;
    try { const reply=await api('/api/draw',payload); d.job=reply.id; d.pendingPrompt={id:reply.id,signature}; if(d.seed===seedAtSubmit)d.pendingSeed={id:reply.id,seed:payload.seed}; d.waiting=true; d.image=0; notice('任务已提交 · '+reply.id); }
    catch(err){notice(err.message,true);}
    finally{d.sending=false;updateResult(key);}
  },'primary',!model || !feature);
  run.id='generate'; run.dataset.allowed=Boolean(model && feature);
  const frame=el('div',{id:'preview-content',class:'stack'});
  result.append(frame,run);
  return el('div',{class:'columns'},form,result);
}
// Prefix the real preset names so a global selection can't collide with a user-defined name.
const valueKey = name => name === null ? 'g:' : 'p:'+name;
const decodeKey = value => value==='g:' ? null : value.slice(2);
function uploads(d, f, redraw) {
  const uploader=(text,key,multiple=false) => {
    const control=el('input',{type:'file',accept:'image/png,image/jpeg,image/webp,image/bmp',multiple,onchange:async e=>{
      const files=[...e.target.files], max=Math.max(0,(f.limit||1)-1);
      if (!files.length) return;
      if (multiple && d.refs.length+files.length>max){notice(`最多添加 ${max} 张额外参考图。`,true);e.target.value='';return;}
      await doAction(control,async()=>{
        for(const file of files){const saved=await api('/api/upload',file); const item={...saved,name:file.name};
          if(multiple)d.refs=[...d.refs,item]; else {d[key]=item;if(key==='source')d.mask=null;}}
      }); redraw();
    }});
    return row(text,control);
  };
  const previewRow=(asset,remove)=>el('div',{class:'asset-row'},img('/inputs/'+asset.id,'原图预览'),hint(asset.name || '历史图片'),button('移除',remove,'quiet'));
  const box=el('details',{class:'subform',ontoggle:e=>d.media=e.target.open},el('summary',{},'原图、参考图与蒙版'));
  box.open=d.media ?? Boolean(d.source || f.source_label || f.key!=='draw' && !f.single_prompt);
  const inner=el('div',{class:'stack'},uploader(f.source_label || '选择第 1 张图','source'));
  if(d.source){
    inner.append(previewRow(d.source,()=>{d.source=null;d.mask=null;d.refs=[];redraw();}));
    if((f.limit||1)>1) inner.append(uploader(`额外参考图（最多 ${f.limit-1} 张）`,'refs',true));
    d.refs.forEach((item,index)=>inner.append(previewRow(item,()=>{d.refs=d.refs.filter((_,i)=>i!==index);redraw();})));
    if(d.refs.length>=f.limit) inner.append(hint('当前方式不支持这么多参考图，请移除多余图片。'));
    inner.append(uploader('局部蒙版（可选）','mask'));
    if(d.mask) inner.append(previewRow(d.mask,()=>{d.mask=null;redraw();}));
  }
  box.append(inner);return box;
}
function referencePrompt(d,key,model,feature,fields,redraw) {
  const configured=Boolean(state.config.vlm?.enabled), busy=Boolean(d.visionBusy || d.visionUploading);
  const box=el('details',{class:'subform',ontoggle:e=>d.visionOpen=e.target.open},el('summary',{},'参考图生成提示词'));
  box.open=d.visionOpen ?? Boolean(d.visionImages.length || d.visionResult);
  const inner=el('div',{class:'stack'},hint('这里的图只给 VLM 看，用来写提示词，不作为图生图原图。点击识图后才会发送。'));
  if(feature?.key!=='draw' && model?.tools[key]?.some(tool=>tool.key==='draw'))inner.append(hint('仅用文字绘图时，可切换到常规绘图方式。'));
  const upload=el('input',{type:'file',accept:'image/png,image/jpeg,image/webp,image/bmp',multiple:true,disabled:busy,onchange:async e=>{
    const files=[...e.target.files];
    if(!files.length)return;
    if(d.visionImages.length+files.length>4){notice('识图最多使用 4 张参考图。',true);e.target.value='';return;}
    d.visionUploading=true;upload.disabled=true;
    try{for(const file of files){const saved=await api('/api/upload',file);d.visionImages=[...d.visionImages,{...saved,name:file.name}];}}
    catch(err){notice(err.message,true);}
    finally{d.visionUploading=false;redraw();}
  }});
  inner.append(row('识图参考（最多 4 张）',upload));
  d.visionImages.forEach((asset,index)=>inner.append(el('div',{class:'asset-row'},img('/inputs/'+asset.id,'识图参考预览'),
    hint(asset.name || '参考图片'),button('移除',()=>{d.visionImages=d.visionImages.filter((_,i)=>i!==index);redraw();},'quiet',busy))));
  const intent=el('textarea',{rows:2,maxlength:4000,placeholder:'可选：保留人物服装和构图，改成水彩风格；多张图时说明每张图的用途',
    oninput:e=>d.visionIntent=e.target.value});
  intent.value=d.visionIntent;
  inner.append(row('希望如何参考',intent),hint(configured?'点击识图后，参考图片会发送给你配置的识图服务。':'先到「AI 接入」启用参考图识别，并选择支持图片的模型。'));
  const analyze=button(d.visionBusy?'正在识图…':'识图并生成提示词',async()=>{
    if(d.visionBusy || d.visionUploading || !model || !feature || !d.visionImages.length)return;
    const originalPrompt=d.prompt;
    const payload={model:model.name,intent:d.visionIntent,...promptParts(d,key),images:d.visionImages.map(asset=>asset.id),
      model_options:{feature:feature.key,...Object.fromEntries(fields.map(f=>[f.key,d.fields[f.key]||'']))}};
    if(state.plugins.some(plugin=>plugin.key===key))payload.model_plugin=key;
    d.visionBusy=true;analyze.disabled=true;analyze.textContent='正在识图…';
    try{
      const reply=await api('/api/reference-prompt',payload);
      d.visionResult=reply.prompt;d.visionAppliedResult='';d.visionOriginalPrompt=originalPrompt;d.visionResultModel=model.name;d.visionResultFeature=feature.key;
      notice('提示词已生成，检查后填入绘图提示词。');
    }catch(err){notice(err.message,true);}
    finally{d.visionBusy=false;redraw();}
  },'',!configured || busy || !model || !feature || !d.visionImages.length);
  inner.append(el('div',{class:'actions'},analyze,el('a',{href:'#ai'},'设置识图服务')));
  if(d.visionResult){
    const generated=el('textarea',{rows:5,maxlength:8000,oninput:e=>{
      d.visionResult=e.target.value;apply.disabled=busy || !d.visionResult.trim() || d.visionAppliedResult===d.visionResult;
      apply.textContent=d.visionAppliedResult===d.visionResult?'已填入提示词':d.prompt!==d.visionOriginalPrompt?'追加到当前提示词':'填入提示词';
    }});generated.value=d.visionResult;
    const changed=d.prompt!==d.visionOriginalPrompt;
    const apply=button(d.visionAppliedResult===d.visionResult?'已填入提示词':changed?'追加到当前提示词':'填入提示词',()=>{
      const changedNow=d.prompt!==d.visionOriginalPrompt;
      const prefix=d.visionAppliedResult && d.prompt===d.visionWrittenPrompt?d.visionAppliedPrefix:changedNow?d.prompt.trim():'';
      const next=[prefix,d.visionResult.trim()].filter(Boolean).join('\n');
      if(next.length>8000){notice('合并后的提示词超过 8000 字，请先精简当前提示词或识图结果。',true);return;}
      d.prompt=next;d.filledPrompt=null;
      d.visionAppliedPrefix=prefix;d.visionWrittenPrompt=next;
      d.visionAppliedResult=d.visionResult;
      d.visionOriginalPrompt=d.prompt;
      notice(changedNow?'已追加提示词，保留了你的修改。':'已填入提示词，可以继续调整后开始生成。');redraw();
    },'quiet',busy || !d.visionResult.trim() || d.visionAppliedResult===d.visionResult);
    inner.append(row('生成的提示词（可编辑）',generated),apply);
    if(d.visionResultModel!==model?.name || d.visionResultFeature!==feature?.key)inner.append(hint('这份提示词来自之前选择的底模或生成方式，切换后可重新识图。'));
  }
  box.append(inner);return box;
}
export function updateResult(key) {
  const pane=document.getElementById('drawing-result');
  if (pane?.dataset.key!==key) return;
  const d=draftFor(key), job=state.jobs.find(item=>item.id===d.job);
  if (job) d.waiting=false;
  const previousSeed=d.seed;
  advanceSeed(d,job);
  if(previousSeed!==d.seed){const seed=document.getElementById('drawing-seed');if(seed)seed.value=d.seed;}
  const previousFill=d.filledPrompt;
  fillCompletedPrompt(d,key,job);
  if(d.filledPrompt && d.filledPrompt!==previousFill){
    const field=document.getElementById('drawing-prompt');
    if(field){
      field.value=d.filledPrompt.text;
      translations.get(field)?.update([d.filledPrompt.translationSource]);
    }
  }
  const control=pane.querySelector('#generate');
  control.disabled=control.dataset.allowed!=='true' || d.sending || d.waiting || active.has(job?.status);
  control.textContent=d.sending || d.waiting || active.has(job?.status) ? '任务处理中…' : '开始生成';
  const node=pane.querySelector('#preview-content'), images=job?.images||[], path=images[d.image]||images[0];
  const signature=JSON.stringify([job,d.waiting, path]);
  if (node.dataset.signature===signature) return;
  node.dataset.signature=signature;
  node.replaceChildren(el('div',{class:'preview'+(job?.has_alpha?' checker':'')},path?img(path,'生成结果') : d.waiting?'等待队列…':'生成完成后在这里预览'),
    hint(job ? `${state.statuses[job.status]||job.status}${job.width && job.height ? ` · ${job.width} × ${job.height}` : ''}${job.has_alpha?' · 含透明通道':''}` : '结果会出现在「最近生成」。'));
  if(job?.error || job?.warning)node.append(hint([job.error,job.warning].filter(Boolean).join('；')));
  if(images.length>1)node.append(el('div',{class:'thumbs'},images.map((url,i)=>el('button',{type:'button','aria-label':`第 ${i+1} 张`,'aria-pressed':url===path,onclick:()=>{d.image=i;updateResult(key);}},img(url)))));
  if(path)node.append(el('a',{class:'button',href:path+'?download=1',download:''},'保存这张图片'));
}
