import {state,api,isAdmin,el,button,grid,row,input,check,select,hint,section,notice,doAction} from './ui.js';
const pair = values => values.map(v=>[v,v]);
const drafts = new Map(), revisions = new Map();
const secret = new Set(['api_key','bed_token']);
function getDraft(key,source){
  if(!drafts.has(key)){drafts.set(key,structuredClone(source));revisions.set(key,{settings_version:state.settings_version,civitai_revision:state.bindings});}
  return drafts.get(key);
}
function choice(key, value, setter, values, empty='沿用默认', attrs={}){
  const choices=[...values];
  if(value && !choices.some(item=>item[1]===value))choices.unshift([value,value]);
  return field(key,value,setter,[...(empty==null?[]:[[empty,'']]),...choices],attrs);
}
function field(key,value,setter,options,attrs={}){
  const label=attrs.label || state.schema[key]?.name || key;
  if(options)return row(label,select(options,value,setter,{'aria-label':label}));
  if(typeof value==='boolean')return check(value,setter,label);
  if(Array.isArray(value))return row(label,input(value.join(', '),v=>setter(v.split(/[,，\s]+/).filter(Boolean))), '用逗号分隔多个值。');
  const n=typeof value==='number';
  const control=input(value,setter,{type:secret.has(key)?'password':n?'number':'text',step:n?'any':null,
    autocomplete:secret.has(key)?'new-password':null, placeholder: secret.has(key)?'留空保留已保存的密钥':null,...attrs.input});
  attrs.capture?.(key,control,setter);
  return row(label,control);
}
export async function saveChanges(changes,revision){
  const reply=await api('/api/settings',{changes,...revision});
  state.config=reply.config;state.settings_version=reply.settings_version;state.models=reply.models;
  notice(reply.message);return reply;
}
function drop(key){drafts.delete(key);revisions.delete(key);}
function saveButton(key, makeChanges, redraw){return el('div',{class:'actions'},button('保存配置',e=>doAction(e.currentTarget,async()=>{
  await saveChanges(makeChanges(),revisions.get(key));drop(key);redraw();
}),'primary'),button('恢复已保存配置',()=>{drop(key);redraw();},'quiet'));}
const part = (key,value)=>({[key]:value});
const aiProviders=[['Gemini','gemini'],['Claude','anthropic'],['OpenAI','openai'],['DeepSeek','deepseek'],
  ['通义千问 / 百炼','qwen'],['Ollama（本机）','ollama'],['自定义兼容接口','compatible']];
function modelFields(draft,setValue){
  const cat=state.catalog;
  const file=[choice('clip',draft.clip,v=>setValue('clip',v),pair(cat.clips||[]),'沿用默认',{label:'文本编码器文件'}),
    choice('vae',draft.vae,v=>setValue('vae',v),pair(cat.vaes||[]),'沿用默认',{label:'VAE 文件'})];
  return [...file,
    choice('model_family',draft.model_family,x=>setValue('model_family',x),[['自动识别','auto'],...Object.entries(state.families).map(([k,text])=>[text,k])],'沿用默认',{label:'模型适配类型'}),
    choice('model_parameters',draft.model_parameters,x=>setValue('model_parameters',x),[['推荐','recommended'],['精细','quality'],['沿用保存参数','saved']],'沿用默认',{label:'采样策略'}),
    choice('clip_type',draft.clip_type,x=>setValue('clip_type',x),pair(cat.clip_types||[]),'沿用默认',{label:'编码器类型'}),
    choice('weight_dtype',draft.weight_dtype,x=>setValue('weight_dtype',x),pair(cat.weight_dtypes||[]),'沿用默认',{label:'模型精度'}),
    choice('img2img_backend',draft.img2img_backend,x=>setValue('img2img_backend',x),pair(state.backends),'沿用默认',{label:'图生图工作流'}),
    choice('sampler',draft.sampler,x=>setValue('sampler',x),pair(cat.samplers||[]),'沿用默认',{label:'采样器'}),
    choice('scheduler',draft.scheduler,x=>setValue('scheduler',x),pair(cat.schedulers||[]),'沿用默认',{label:'调度器'}),
    choice('reference_lora',draft.reference_lora,x=>setValue('reference_lora',x),pair(cat.loras||[]),'无',{label:'配套功能 LoRA'}),
    field('steps',draft.steps??0,x=>setValue('steps',x),null,{label:'采样步数'}),
    field('cfg',draft.cfg??0,x=>setValue('cfg',x),null,{label:'CFG'})];
}
function editGeneration(redraw){
  const key='generation', current=state.config.generation.comfy_url;
  const d=getDraft(key,{comfy_url:current});
  return el('div',{class:'stack'},section('ComfyUI 连接',grid(
    field('comfy_url',d.comfy_url,v=>d.comfy_url=v,null,{label:'ComfyUI 地址'})),
    hint('底模、尺寸、采样和可用 LoRA 到对应模型的「配置」修改。')),saveButton(key,
    ()=>part(key,d.comfy_url===current?{}:{comfy_url:d.comfy_url.trim()}),redraw));
}
const standardSizes=()=>[[1024,1024],[832,1216],[1216,832]];
function outputSizeFields(preset,redraw){
  const sizes=preset.output_sizes??(preset.width!=null||preset.height!=null?[[preset.width??1024,preset.height??1024]]:standardSizes());
  const change=action=>{preset.output_sizes=sizes;action();};
  return el('details',{class:'subform',open:''},el('summary',{},'可选出图尺寸'),el('div',{class:'stack'},
    hint('这里设置生成页可选的宽 × 高。第一项为默认尺寸。'),
    sizes.map((size,i)=>el('div',{class:'stack'},grid(...['宽度','高度'].map((label,axis)=>
      row(`尺寸 ${i+1} ${label}`,input(size[axis],v=>change(()=>size[axis]=v),{type:'number',min:64,max:32768,step:1})))),
      button(`移除尺寸 ${i+1}`,()=>{change(()=>sizes.splice(i,1));redraw();},'quiet',sizes.length<2))),
    button('添加尺寸',()=>{change(()=>sizes.push([1024,1024]));redraw();},'quiet',sizes.length>=24)));
}
const modulePresetIndices=new Map();
export function renderModelConfig(module,redraw){
  if(!isAdmin())return section('仅本机可配置',hint('请在工作台所在电脑上配置模型。'));
  const key='model-config:'+module.key, gen=state.config.generation;
  const owned=state.models.filter(model=>model.module===module.key).map(model=>model.name);
  const d=getDraft(key,{items:gen.model_presets.filter(preset=>owned.includes(preset.name)),rules:{}});
  const {items,rules}=d, index=Math.min(modulePresetIndices.get(key)||0,Math.max(0,items.length-1)), current=items[index];
  const set=(k,v)=>current[k]=v;
  const changeIndex=i=>{modulePresetIndices.set(key,i);redraw();};
  const otherFiles=new Set(state.models.filter(model=>model.module&&model.module!==module.key).map(model=>model.filename));
  const candidates=[...new Set([...items.map(item=>item.unet),...(state.catalog.unets||[]).filter(file=>!otherFiles.has(file))])];
  const modelFile=row('底模文件',select([['选择底模文件',''],...pair(candidates)],current?.unet||'',file=>{
    if(!file){redraw();return;}
    const match=items.findIndex(item=>item.unet===file);
    if(match>=0){changeIndex(match);return;}
    const used=new Set([...gen.model_presets,...items].map(item=>item.name.toLowerCase()));
    const base=file.split(/[\\/]/).at(-1).replace(/\.[^.]+$/,'')||module.title;
    let name=base, number=2;
    while(used.has(name.toLowerCase()))name=`${base} (${number++})`;
    items.push({name,unet:file,model_family:'auto',steps:0,cfg:0,output_sizes:standardSizes()});
    changeIndex(items.length-1);
  },{'aria-label':'底模文件'}));
  const variants=items.flatMap((item,i)=>item.unet===current?.unet?[[item.name,String(i)]]:[]);
  const controls=current?el('div',{class:'actions'},button('匹配配套文件和推荐参数',e=>doAction(e.currentTarget,async()=>{
    const reply=await api('/api/recommend',current);Object.assign(current,reply.values);
    notice(reply.missing.length?reply.missing.join('；'):'已填好推荐配置，请检查后保存');redraw();
  })),button('移除此配置',()=>{items.splice(index,1);changeIndex(Math.max(0,index-1));},'danger')):null;
  const profile=state.models.find(model=>model.module===module.key && model.filename===current?.unet);
  const builtIn=profile?.default_prompt_guide||module.default_prompt_guide||'';
  const editor=current?el('textarea',{rows:5,maxlength:3000,oninput:e=>set('llm_prompt_guide',e.target.value)}):null;
  if(editor)editor.value=Object.hasOwn(current,'llm_prompt_guide')?(current.llm_prompt_guide||builtIn):
    (state.config.ai?.prompt_guides?.[current.unet]||builtIn);
  const editorBox=editor?section('LLM 提示词写法',el('div',{class:'stack'},row('当前写法',editor),
    el('div',{class:'actions'},button('恢复内置写法',()=>{set('llm_prompt_guide','');redraw();},'quiet')),
    hint('只配置此模型的写法。接口、模型 ID 和密钥由框架提供。'))):null;
  const loraBox=current?.unet?moduleLoras(current.unet,rules,gen.lora_compatibility):null;
  const actions=el('div',{class:'actions'},button('保存配置',e=>doAction(e.currentTarget,async()=>{
    const files=new Set(items.map(item=>item.unet));
    const changed=Object.fromEntries(Object.entries(rules).filter(([file])=>files.has(file)));
    await saveChanges({generation:{model_presets:items,...(Object.keys(changed).length?{lora_compatibility:changed}:{})}},
      {...revisions.get(key),model_module:module.key});
    drop(key);redraw();
  }),'primary'),button('恢复已保存配置',()=>{drop(key);redraw();},'quiet'));
  return el('div',{class:'stack'},section(module.title+' · 模型配置',el('div',{class:'stack'},
    grid(modelFile,...(current?modelFields(current,set):[])),
    variants.length>1?row('同一文件的配置',select(variants,String(index),v=>changeIndex(Number(v)))):null,
    current?grid(field('civitai_base_model',current.civitai_base_model||'',v=>set('civitai_base_model',v),null,{label:'C 站底模系列',input:{list:'preset-families'}}),
    field('positive_quality',current.positive_quality||'',v=>set('positive_quality',v),null,{label:'正向质量词'}),
    field('negative_quality',current.negative_quality||'',v=>set('negative_quality',v),null,{label:'负向质量词'})):
      hint('选择底模文件后即可配置编码器和其他参数。'),controls,
    current?outputSizeFields(current,redraw):null,el('datalist',{id:'preset-families'},state.bases.map(v=>el('option',{value:v}))))),
    loraBox,editorBox,actions);
}
function moduleLoras(filename,rules,original){
  const selected=new Set(rules[filename]||original?.[filename]||[]);
  const names=[...new Set([...selected,...(state.catalog.loras||[])])];
  const rows=names.map(name=>check(selected.has(name),checked=>{
    if(checked)selected.add(name);else selected.delete(name);
    rules[filename]=[...selected];
  },name));
  const search=input('',value=>{
    const q=value.trim().toLowerCase();
    rows.forEach((control,i)=>control.hidden=!names[i].toLowerCase().includes(q));
  },{type:'search',placeholder:'按文件名筛选','aria-label':'筛选可用 LoRA'});
  return section('可用 LoRA',el('div',{class:'stack'},names.length?search:hint('未读取到 LoRA，可先点「刷新模型」。'),
    el('div',{class:'model-lora-checklist'},rows)));
}
const sections={
  ai:{title:'AI 提示词服务',fields:{enabled:['启用 AI 提示词服务'],provider:['服务',aiProviders],
    base_url:['接口地址'],model:['模型 ID'],api_key:['API Key']}}
};
function visionSettings(d,redraw,connectionField){
  const fields=[check(d.enabled,v=>d.enabled=v,'启用参考图识别'),
    check(d.use_ai,v=>{d.use_ai=v;redraw();},'沿用上方 AI 服务的连接与密钥')];
  if(!d.use_ai)fields.push(field('provider',d.provider,v=>{d.provider=v;redraw();},aiProviders,{label:'识图服务'}),
    connectionField('base_url',d.base_url,v=>d.base_url=v,null,{label:'识图接口地址'}),connectionField('api_key',d.api_key,v=>d.api_key=v,null,{label:'识图 API Key'}));
  fields.push(connectionField('model',d.model,v=>d.model=v,null,{label:'识图模型 ID',input:{placeholder:d.use_ai?'留空沿用上方 AI 模型，或填写单独的视觉模型':'填写支持图片输入的模型名称'}}));
  return section('参考图识别（VLM）',grid(...fields),hint('在绘图页上传参考图并点击识图，生成符合所选底模写法的提示词。'),
    hint('请选用支持图片的模型；上传图片只在点击识图后发送给该服务。'));
}
function translationSettings(d,redraw,connectionField){
  if(!d)return null;
  const fields=[check(d.enabled,v=>d.enabled=v,'启用中文翻译服务')];
  if('use_ai' in d)fields.push(check(d.use_ai,v=>{d.use_ai=v;redraw();},'沿用上方 AI 服务'));
  if(d.use_ai){
    fields.push(connectionField('inherited_model',d.inherited_model,v=>d.inherited_model=v,null,
      {label:'翻译模型 ID',input:{placeholder:'留空沿用上方模型，也可填写轻量模型 ID'}}));
  }else{
    fields.push(field('provider',d.provider,v=>d.provider=v,aiProviders,{label:'翻译服务商'}),
      connectionField('base_url',d.base_url,v=>d.base_url=v,null,{label:'翻译接口地址',input:{placeholder:'留空使用服务商默认地址'}}),
      connectionField('model',d.model,v=>d.model=v,null,{label:'翻译模型 ID',input:{placeholder:'填写服务商支持的轻量文本模型 ID'}}),
      connectionField('api_key',d.api_key,v=>d.api_key=v,null,{label:'翻译 API Key'}));
  }
  return section('中文翻译服务',grid(...fields),hint(d.use_ai?'复用上方 AI 服务的接口和密钥，不影响提示词优化开关。':'用于生图提示词和 LoRA 详情的中文译文。'));
}
function configure(key,redraw){
  const d=getDraft(key,state.config[key]), sectionInfo=sections[key];
  const initial=state.config[key];
  const controls=new Map();
  const syncConnection=()=>{for(const {control,setter} of controls.values())setter(control.value.trim());};
  const captureFor=group=>(k,control,setter)=>{
    if(!['base_url','model','inherited_model','api_key'].includes(k))return;
    controls.set(group+'.'+k,{control,setter});
  };
  const connectionField=group=>(k,value,setter,options,attrs)=>field(k,value,setter,options,{...attrs,capture:captureFor(group)});
  const fields=Object.entries(sectionInfo.fields).filter(([k])=>k in d).map(([k,[label,options]])=>
    (key==='ai'?connectionField('ai'):field)(k,d[k],v=>{d[k]=v;if(key==='ai' && k==='provider'){syncConnection();redraw();}},options,{label}));
  let vision=null,vlm=null,translation=null;
  if(key==='ai'){
    vlm=getDraft('vlm',state.config.vlm);
    vision=visionSettings(vlm,()=>{syncConnection();redraw();},connectionField('vlm'));
    if(state.config.translation)translation=getDraft('translation',state.config.translation);
  }
  const probe=key==='ai'?el('div',{class:'actions'},button('测试连接',e=>doAction(e.currentTarget,async()=>{
    const control=e.currentTarget;
    control.textContent='测试中…';
    try{notice((await api('/api/ai/probe',{})).message);}
    finally{control.textContent='测试连接';}
  }),'quiet'),hint('使用已保存的配置。不出图。')):null;
  function makeChanges(){
    syncConnection();
    const groups=[['ai','AI 提示词服务',key==='ai'?d:null],['vlm','参考图识别',vlm],['translation','中文翻译服务',translation]];
    for(const [name,label,service] of groups){
      if(!service?.enabled)continue;
      const inherited=name!=='ai'&&service.use_ai;
      const modelField=name==='translation'&&inherited?'inherited_model':'model';
      const connection=inherited?d:service;
      if(connection.provider==='compatible'&&!connection.base_url?.trim()){
        controls.get((inherited?'ai':name)+'.base_url')?.control.focus();
        throw new Error(`${label}：${inherited?'请填写上方 AI 服务的接口地址':'请填写接口地址'}`);
      }
      if(!service[modelField]?.trim()&&(!inherited||!d.model?.trim())){
        controls.get(name+'.'+modelField)?.control.focus();
        throw new Error(`${label}：请填写模型 ID`);
      }
    }
    return {...part(key,Object.fromEntries(Object.entries(d).filter(([k,v])=>JSON.stringify(v)!==JSON.stringify(initial[k])))),
      ...(vlm?part('vlm',vlm):{}),...(translation?part('translation',translation):{})};
  }
  return el('div',{class:'stack'},section(sectionInfo.title,grid(...fields),probe),vision,translationSettings(translation,()=>{syncConnection();redraw();},connectionField('translation')),
    saveButton(key,makeChanges,()=>{if(key==='ai'){drop('vlm');drop('translation');}redraw();}));
}

export function renderSettings(key,redraw){
  if(!isAdmin())return section('配置由维护者管理',hint('请在服务器本机打开工作台管理模型、连接和密钥。'));
  if(key==='generation')return editGeneration(redraw);
  return sections[key]?configure(key,redraw):section('页面不存在',hint('请从工作台导航选择页面。'));
}
