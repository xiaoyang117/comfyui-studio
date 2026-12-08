export const state = {models: [], catalog: {}, jobs: [], downloads: [], online: false, bindings: 0, active: 0, access: {admin:false,workspace:true}};
export const isAdmin = () => state.access?.admin === true;
const $ = id => document.getElementById(id);
export {$};
export const option = (text, value) => new Option(text, value);
export const valueOfModel = name => name ?? '';
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value == null) continue;
    if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
    else if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'checked' || key === 'disabled' || key === 'multiple') node[key] = Boolean(value);
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(Infinity).filter(x => x != null && x !== false));
  return node;
}
export const button = (text, action, cls = '', disabled = false) => el('button', {type: 'button', class: cls, onclick: action, disabled}, text);
export const row = (name, field, hint) => el('label', {class: 'field'}, el('span', {}, name), field, hint && el('small', {}, hint));
export const hint = text => el('p', {class: 'hint'}, text);
export const section = (title, ...children) => el('section', {class: 'surface'}, el('h2', {}, title), ...children);
export const grid = (...children) => el('div', {class: 'field-grid'}, ...children);
export function input(value, change, attrs = {}) {
  return el('input', {value: value ?? '', oninput: e => change(e.target.type === 'number' ? e.target.valueAsNumber : e.target.value), ...attrs});
}
export function check(value, change, text) {
  return el('label', {class: 'check'}, el('input', {type:'checkbox', checked:value, onchange:e=>change(e.target.checked)}), text);
}
export function select(pairs, selected, change, attrs = {}) {
  const node = el('select', {onchange: e => change(e.target.value), ...attrs});
  node.append(...pairs.map(([name, key]) => option(name, key)));
  node.value = selected ?? '';
  return node;
}
export function dialog(title, body, actions = []) {
  const box = el('dialog', {}, el('header', {class:'dialog-head'}, el('h2', {}, title), button('关闭', ()=>box.close(), 'quiet')),
    body, el('footer', {class:'actions'}, ...actions));
  box.addEventListener('close', () => box.remove());
  document.body.append(box);
  box.showModal();
  return box;
}
let noticeTimer;
export function notice(text, error = false) {
  const box = $('notice'); box.textContent = text; box.hidden = false;
  box.classList.toggle('error', error);
  clearTimeout(noticeTimer); noticeTimer = setTimeout(() => box.hidden = true, error ? 10000 : 5000);
}
export async function api(path, data, method = data === undefined ? 'GET' : 'POST', options = {}) {
  const headers = {};
  if (method !== 'GET') headers['X-Studio-Session'] = state.token;
  const binary = data instanceof Blob;
  if (data !== undefined && !binary) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {method, headers, credentials:'same-origin', body: binary ? data : data === undefined ? undefined : JSON.stringify(data), ...options});
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(payload.error || '操作未完成，请刷新后重试。'), {status:response.status});
  return payload;
}
export async function doAction(control, task) {
  control.disabled = true;
  try { return await task(); }
  catch (error) { notice(error.message, true); }
  finally { control.disabled = false; }
}
export function tabLinks(links, current) {
  return el('nav', {class: 'tabs', 'aria-label': '页面工具'}, links.map(([label, key]) =>
    el('a', {href: '#'+key, 'aria-current': key === current ? 'page' : null}, label)));
}
