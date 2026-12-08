import {el, button, select, dialog} from '/assets/workbench-api.js';

const REPO = 'https://github.com/Atom-kkk/AI-Pose-Resource-Library';
const REVISION = '48834c10faa71c0a04e0b9ebd0f3be116b453969';
const STORE = 'extension.pose_library.favorites.v1';
const PAGE_SIZE = 12;
const SYSTEMS = ['full_single', 'upper80v2', 'full_sexy', 'pair60'];
const ANGLES = ['front', 'diag', 'side', 'high', 'low'];
const format = n => n.toLocaleString('zh-CN');
const text = s => s.normalize('NFKC').toLowerCase().trim();
const link = (label, href, cls) => el('a', {href, class:cls, target:'_blank', rel:'noopener noreferrer'}, label);
const kicker = value => el('span', {class:'pl-kicker'}, value);

function catalog(rows) {
  const groups = new Map(), systems = new Map(), angles = new Map();
  for (const row of rows) {
    const [, system, code, angle] = row.id.match(/^(full_single|upper80v2|full_sexy|pair60)_(P\d{3})_(front|diag|side|high|low)$/) || [];
    if (!system || code !== row.姿势编号) throw new Error('索引条目无效');
    const key = `${system}_${code}`;
    systems.set(system, row.体系);
    angles.set(angle, row.角度);
    if (!groups.has(key)) groups.set(key, {key, system, code, family:row.体系, category:row.分类, name:row.姿势名称, views:[]});
    groups.get(key).views.push({id:row.id, angle, label:row.角度,
      search:text([row.id.replaceAll('_',' '), row.检索, row.体系, code, row.分类, row.姿势名称, row.角度].join(' '))});
  }
  const entries = [...groups.values()].sort((a, b) => SYSTEMS.indexOf(a.system) - SYSTEMS.indexOf(b.system) || a.code.localeCompare(b.code));
  for (const item of entries) item.views.sort((a, b) => ANGLES.indexOf(a.angle) - ANGLES.indexOf(b.angle));
  return {entries, systems, angles};
}

function favorites() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE) || '[]');
    return new Set(Array.isArray(saved) ? saved.filter(key => typeof key === 'string') : []);
  } catch { return new Set(); }
}

function reference(ctx, media, view, fullSize) {
  const original = media.img.has(view.id) && (fullSize || !media.thumbs.has(view.id));
  if (!original && !media.thumbs.has(view.id)) return null;
  const name = `${view.id}.${original ? 'png' : 'jpg'}`;
  return {name, original, url:ctx.assetUrl(`offline/${original ? 'img' : 'thumbs'}/${name}`)};
}

function photo(view, file, card = false) {
  const fallback = el('span', {}, file ? '图片未能读取' : '无本地图片');
  const image = file && el('img', {src:file.url, alt:card ? '' : `${view.label}${file.original ? '原图' : '缩略图'}`,
    decoding:'async', loading:card ? 'lazy' : 'eager', onerror:() => { image.hidden = true; fallback.hidden = false; }});
  fallback.hidden = Boolean(image);
  return el(card ? 'span' : 'div', {class:'pl-photo'}, image, fallback);
}

function detail(ctx, media, item, initial, isSaved, toggleSaved, restore) {
  let view = initial, busy = false, file = null;
  const preview = el('div', {class:'pl-preview'});
  const picker = el('div', {class:'pl-angles', role:'group', 'aria-label':'查看角度'});
  const note = el('p', {class:'pl-message', role:'status'});
  const label = el('p', {class:'pl-meta', 'aria-live':'polite'});
  const prompt = el('textarea', {rows:'2', readonly:'', 'aria-label':'姿势描述'});
  const github = link('在 GitHub 查看缩略图 ↗', REPO, 'button');
  const star = button('', () => { toggleSaved(); markSaved(); });
  const markSaved = () => {
    const saved = isSaved();
    star.textContent = saved ? '已收藏' : '收藏姿势';
    star.setAttribute('aria-pressed', String(saved));
  };
  const canDraft = ctx.getState().shared_workspace;
  async function send(make) {
    if (busy) return;
    busy = true;
    syncControls();
    note.textContent = '准备素材…';
    try {
      const material = await make();
      if (!box.open || ctx.signal.aborted) return;
      const saved = await ctx.drafts.send(material);
      if (box.open) note.textContent = saved ? '已写入模型草稿，未提交生成。' : '已取消，未写入草稿。';
    } catch (error) {
      if (box.open && !ctx.signal.aborted) note.textContent = error.message || '未能写入草稿，请重试。';
    } finally {
      busy = false;
      if (box.open) syncControls();
    }
  }
  const sendImage = button('将当前角度图片放入草稿', () => {
    const selected = file;
    if (!selected) return;
    void send(async () => {
      const response = await fetch(selected.url, {signal:ctx.signal});
      if (!response.ok) throw new Error('本地图片未能读取，未上传。');
      const type = selected.original ? 'image/png' : 'image/jpeg';
      const blob = await response.blob();
      if (blob.type !== type || !blob.size || blob.size > 20 * 1024 * 1024) throw new Error('图片格式不正确或超过 20 MB，未上传。');
      return new File([blob], selected.name, {type});
    });
  }, 'pl-primary');
  const sendText = button('将描述放入草稿', () => send(() => prompt.value));
  const copy = button('复制描述', async () => {
    try { await navigator.clipboard.writeText(prompt.value); note.textContent = '已复制姿势描述。'; }
    catch { prompt.focus(); prompt.select(); note.textContent = '已选中描述，请使用系统复制。'; }
  });
  const angleButtons = item.views.map(angle => button(angle.label, () => show(angle)));
  picker.append(...angleButtons);
  function syncControls() {
    sendImage.disabled = busy || !file;
    sendText.disabled = busy;
    for (const control of angleButtons) control.disabled = busy;
  }
  function show(selected, moveFocus = false) {
    if (busy) return;
    view = selected;
    file = reference(ctx, media, view, true);
    const index = item.views.indexOf(view);
    angleButtons.forEach((control, i) => control.setAttribute('aria-pressed', String(i === index)));
    if (moveFocus) angleButtons[index].focus();
    label.textContent = `${view.id} · ${file ? (file.original ? '本地原图' : '本地缩略图') : '无本地图片'}`;
    preview.replaceChildren(photo(view, file));
    prompt.value = `${item.name}，${view.label}视角`;
    github.href = `${REPO}/blob/${REVISION}/thumbs/${view.id}.jpg`;
    note.textContent = '';
    syncControls();
  }
  const box = dialog(item.name, el('div', {class:'pl-detail'},
    el('p', {class:'pl-meta'}, `${item.family} / ${item.category} / ${item.code}`),
    picker, label, preview,
    el('div', {class:'pl-actions'}, star, github, canDraft && sendImage),
    el('label', {class:'pl-field'}, el('span', {}, '可复制的姿势描述'), prompt),
    el('div', {class:'pl-actions'}, copy, canDraft && sendText),
    canDraft && el('p', {class:'pl-help'}, '选好位置后才写入草稿。共享工作台的上传图片可能被其他访问者看到。'), note));
  box.classList.add('pl-dialog');
  box.setAttribute('aria-label', `${item.code} 姿势详情`);
  show(initial);
  markSaved();
  box.addEventListener('keydown', event => {
    if (busy || !['ArrowLeft','ArrowRight'].includes(event.key) || event.target === prompt) return;
    event.preventDefault();
    const delta = event.key === 'ArrowLeft' ? -1 : 1;
    show(item.views[(item.views.indexOf(view) + delta + item.views.length) % item.views.length], true);
  });
  const abort = () => box.close();
  ctx.signal.addEventListener('abort', abort, {once:true});
  box.addEventListener('close', () => {
    ctx.signal.removeEventListener('abort', abort);
    if (!ctx.signal.aborted) restore();
  }, {once:true});
}

export async function mount(root, ctx) {
  const admin = ctx.getState().access.admin === true;
  const status = el('p', {class:'hint', role:'status'}, '正在读取姿势索引…');
  root.append(el('link', {rel:'stylesheet', href:ctx.assetUrl('poses.css')}), status);
  const local = admin ? ctx.call('local-media').catch(() => null) : Promise.resolve(null);
  let data, indexed;
  try {
    const response = await fetch(ctx.assetUrl('pose-zh.json'), {signal:ctx.signal});
    if (!response.ok) throw new Error('目录不可用');
    data = await response.json();
    indexed = catalog(data);
  } catch {
    if (!ctx.signal.aborted) status.replaceChildren('姿势索引未能读取。 ', button('重新加载', () => {
      root.replaceChildren(); void mount(root, ctx);
    }));
    return;
  }
  const localMedia = await local;
  if (ctx.signal.aborted) return;
  status.remove();
  const media = {thumbs:new Set(localMedia?.thumbs), img:new Set(localMedia?.img)};
  const {entries, systems, angles} = indexed;
  const known = new Set(entries.map(item => item.key));
  const saved = new Set([...favorites()].filter(key => known.has(key)));
  let page = 0, onlySaved = false, system = '';

  const query = el('input', {type:'search', 'aria-label':'搜索姿势', placeholder:'搜索：站姿、俯视或 P001', oninput:reset});
  const systemBar = el('div', {class:'pl-systems', role:'group', 'aria-label':'姿势体系'});
  const systemButtons = [['全部体系',''], ...SYSTEMS.filter(key => systems.has(key)).map(key => [systems.get(key), key])].map(([label, key]) => {
    const control = button(label, () => { system = key; updateCategories(); reset(); });
    return [control, key];
  });
  systemBar.append(...systemButtons.map(([control]) => control));
  const category = select([], '', reset, {'aria-label':'动作分类'});
  const angle = select([['全部视角',''], ...ANGLES.filter(key => angles.has(key)).map(key => [angles.get(key),key])], '', reset,
    {'aria-label':'视角筛选'});
  const fav = button('', () => { onlySaved = !onlySaved; reset(); });
  const clear = button('清空筛选', () => {
    query.value = ''; system = ''; onlySaved = false; angle.value = ''; category.value = ''; updateCategories(); reset();
  });
  const grid = el('div', {class:'pl-grid', 'aria-label':'姿势结果'});
  const count = el('span', {role:'status'});
  const pager = el('nav', {class:'pl-pager', 'aria-label':'姿势分页'});
  const prev = button('上一页', () => switchPage(-1));
  const next = button('下一页', () => switchPage(1));
  const pageLabel = el('span', {'aria-live':'polite'});
  pager.append(prev, pageLabel, next);

  function updateCategories() {
    const selected = category.value;
    const values = [...new Set(entries.filter(item => !system || item.system === system).map(item => item.category))];
    values.sort((a,b) => a.localeCompare(b, 'zh-CN'));
    category.replaceChildren(new Option('全部分类',''), ...values.map(name => new Option(name, name)));
    category.value = values.includes(selected) ? selected : '';
  }
  function reset() { page = 0; render(); }
  function switchPage(delta) {
    page += delta;
    render();
    (grid.querySelector('button') || query).focus();
  }
  function render() {
    const terms = text(query.value).split(/\s+/).filter(Boolean);
    const results = [];
    for (const item of entries) {
      if ((system && item.system !== system) || (category.value && item.category !== category.value) || (onlySaved && !saved.has(item.key))) continue;
      const initial = item.views.find(view => (!angle.value || view.angle === angle.value) && terms.every(term => view.search.includes(term)));
      if (initial) results.push({item, initial});
    }
    const pages = Math.max(1, Math.ceil(results.length / PAGE_SIZE));
    page = Math.max(0, Math.min(page, pages - 1));
    fav.textContent = `收藏夹 (${saved.size})`;
    fav.setAttribute('aria-pressed', String(onlySaved));
    for (const [control, key] of systemButtons) control.setAttribute('aria-pressed', String(system === key));
    count.textContent = `找到 ${format(results.length)} / ${format(entries.length)} 组姿势`;
    const cards = results.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE).map(({item, initial}) => {
      const card = el('button', {type:'button', class:'pl-card', 'data-pose':item.key,
        'aria-label':`${item.code} ${item.name} · ${item.family}`, onclick:() => detail(ctx, media, item, initial,
          () => saved.has(item.key), () => {
            if (saved.has(item.key)) saved.delete(item.key); else saved.add(item.key);
            try { localStorage.setItem(STORE, JSON.stringify([...saved])); } catch { /* use the in-memory list */ }
            render();
          }, () => (grid.querySelector(`[data-pose="${item.key}"]`) || fav).focus())},
        el('span', {class:'pl-figure'}, el('span', {class:'pl-card-meta'}, el('span', {},item.code), el('span', {},initial.label)),
          photo(initial, reference(ctx, media, initial, false), true)),
        el('span', {class:'pl-caption'}, el('strong', {}, item.name),
          el('span', {class:'pl-meta'}, `${item.category} · ${item.views.length} 个视角`),
          saved.has(item.key) && el('span', {class:'pl-saved', title:'已收藏', 'aria-label':'已收藏'}, '★')));
      return card;
    });
    grid.replaceChildren(...(cards.length ? cards : [el('div', {class:'pl-empty'}, el('strong', {},'没有匹配的姿势'),
      el('p', {}, onlySaved ? '试试放宽筛选，或到目录收藏一组姿势。' : '试试简化关键词或更换分类、视角。'))]));
    prev.disabled = page <= 0;
    next.disabled = page >= pages - 1;
    pageLabel.textContent = `第 ${page + 1} / ${pages} 页`;
    pager.hidden = pages <= 1;
  }

  let gallery = '共享访问 · 仅文字索引';
  if (admin) gallery = localMedia ? `本地缩略图 ${format(media.thumbs.size)} 张${media.img.size ? ` · 原图 ${format(media.img.size)} 张` : ''}` : '本地图清单未能读取';
  root.append(el('div', {class:'pl'},
    el('header', {class:'pl-head'}, el('div', {}, kicker('ATELIER / POSE ATLAS'), el('h2', {},'姿势索引'),
      el('p', {}, '在同一姿态的不同角度间切换，找构图、动作或绘图参考。')),
      el('div', {class:'pl-edition'}, kicker('COLLECTION'),el('strong', {},format(entries.length)),el('span', {},`${format(data.length)} 个视角条目`))),
    el('div', {class:'pl-tools'}, el('div', {class:'pl-query'}, query, fav), systemBar,
      el('div', {class:'pl-filter'}, category, angle, clear)),
    el('div', {class:'pl-results'}, count, el('span', {},gallery)), grid, pager,
    el('details', {class:'pl-source'}, el('summary', {},'素材来源与使用说明'),
      el('p', {},'原图库：ギア（POSE Atlas）。中文索引和本地图来自 Atom-kkk 的 GitHub 整理版。本地图不随插件安装包分发。'),
      link('查看 GitHub 来源与说明 ↗', `${REPO}/tree/${REVISION}`))));
  updateCategories();
  render();
}
