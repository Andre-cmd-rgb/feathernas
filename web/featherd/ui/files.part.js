// --- Folders: a list like in the Explorer ---------------------------------------------------------------------

// Names are bytes. One that is no UTF-8 comes from the NAS as \udc80 to \udcff and goes back as %80 to %ff, so that
// every file can be opened, however strange its name is
const code = s => s.split(/([\uDC80-\uDCFF])/u).map((x, i) => i % 2 ? '%' + (x.charCodeAt(0) - 0xDC00).toString(16) : encodeURIComponent(x)).join('');
const decode = t => t.replace(/(%[\da-f]{2})+/gi, all => {
  let o = '';
  for (let b = all.match(/%../g); b.length;) {
    let c = null, n = 4;
    while (c == null && n) try { c = decodeURIComponent(b.slice(0, n).join('')); } catch { n--; }
    o += c ?? String.fromCharCode(0xDC00 + parseInt(b[0].slice(1), 16));
    b = b.slice(n || 1);
  }
  return o;
});
// How a name is shown: control characters as visible signs, and nothing that turns the direction of writing
const safe = s => s.replace(/[\0-\x1f]/g, c => String.fromCharCode(0x2400 + c.charCodeAt(0)))
  .replace(/[\x7f-\x9f؜​‎‏ -‮⁠-⁩﻿]|[\ud800-\udfff]/gu, '�');
const BIN = 'Recycle bin';
const order = new Intl.Collator('en', { numeric: true }).compare;

const KINDS = { Picture: 'jpg jpeg png gif webp heic tif tiff bmp svg raw cr2 nef arw dng', Video: 'mp4 mov avi mkv wmv m4v mpg webm mts', Music: 'mp3 flac wav m4a ogg aac wma',
  Text: 'txt md log csv', PDF: 'pdf', Document: 'doc docx odt rtf', Spreadsheet: 'xls xlsx ods', Presentation: 'ppt pptx odp', Archive: 'zip 7z rar tar gz', Program: 'exe msi apk dmg' };
function kindOf(r) {
  if (r[0] === 's') return 'Shared folder';
  if (r[0] === 'd') return isBin(r) ? 'Deleted files' : 'Folder';
  const end = r[1].match(/[^.]\.([a-z0-9]{1,8})$/i)?.[1].toLowerCase();
  return Object.keys(KINDS).find(k => KINDS[k].split(' ').includes(end)) || (end ? end.toUpperCase() + ' file' : 'File');
}
const dayOf = (t, more) => new Date(t * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'short', ...more });
function when(t) {
  const ago = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(t * 1000).setHours(0, 0, 0, 0)) / 864e5);
  return ago === 0 ? 'Today' : ago === 1 ? 'Yesterday' : dayOf(t, new Date(t * 1000).getFullYear() === new Date().getFullYear() ? {} : { year: 'numeric' });
}

// Asks for something about files. The answer comes in lines while the NAS works: lists go to `each`, the rest is joined
async function talk(word, path, more = {}, each, signal) {
  const body = 'do=' + word + (path ? '&path=' + path.map(code).join('/') : '') + Object.entries(more).flatMap(([k, v]) => [v].flat().map(x => '&' + k + '=' + code(String(x)))).join('');
  let end = {};
  try {
    const r = await fetch('/api/files', { method: 'POST', body, headers: { 'X-Feather-Token': me.token }, cache: 'no-store', credentials: 'same-origin', signal });
    if (r.status === 401) { signedOut(); throw new Gone(); }
    const from = r.body.pipeThrough(new TextDecoderStream()).getReader();
    let rest = '';
    for (;;) {
      const { done, value } = await from.read();
      const lines = (rest + (value || '')).split('\n');
      rest = done ? '' : lines.pop();
      const all = lines.filter(Boolean).map(x => JSON.parse(x));
      for (const x of all) if (!Array.isArray(x)) end = { ...end, ...x };
      if (all.length) each?.(all, end);
      if (done) break;
    }
  } catch (e) {
    if (e.name === 'AbortError') return { ok: false, stopped: true };
    return { ok: false, text: SILENT };
  }
  return 'ok' in end ? end : { ok: false, text: SILENT };
}

const F = { path: null, rows: [], head: {}, by: store.get('sort') || [1, 1], pick: new Set(), at: 0, from: 0, H: 40, sizes: new Map() };
const isBin = r => r[0] === 'd' && r[1] === BIN && F.path.length === 1;
const inBin = () => F.path[1] === BIN;
const canWrite = () => F.path.length > 0 && F.head.can === 'write';
const picked = () => F.rows.filter(r => F.pick.has(r[1]));
const hashOf = path => '#folders' + path.map(p => '/' + code(p)).join('');
const visit = path => { location.hash = hashOf(path); };
const here = () => F.path[F.path.length - 1];

const crumbs = h('nav', { class: 'path', 'aria-label': 'Where you are' }), tools = h('div', { class: 'acts' });
const heads = h('div', { class: 'file heads' }), rowsBox = h('div', { class: 'rows' });
const listBox = h('div', { id: 'files', class: 'list', tabindex: 0, role: 'listbox', 'aria-multiselectable': 'true' }, rowsBox);
const note = h('div', { class: 'none' });
const side = h('aside', { class: 'card side', 'aria-label': 'Properties' });
const filesView = h('div', { class: 'files' }, h('div', { class: 'top' }, crumbs, tools), h('div', { class: 'panes' }, h('section', { class: 'card pane' }, heads, listBox, note), side));
const small = () => wide('(max-width: 999px)');

// The page: only draws again what is different, so that the place in the list stays
function folders() {
  const path = location.hash.slice(1).split('/').slice(1).filter(Boolean).map(decode), was = F.path;
  if (was && path.join('/') === was.join('/')) {
    if (!path.length) shareRows();
    drawFiles();
    return filesView;
  }
  F.path = path;
  F.pick.clear();
  F.at = F.from = 0;
  F.head = {};
  F.rows = [];
  listBox.scrollTop = 0;
  // Going up: the folder one comes from is selected
  loadFiles(was && was.length > path.length ? [was[path.length]] : []);
  return filesView;
}
function shareRows() {
  F.rows = shares().map(f => ['s', f.name, 0, 0, f]);
  sortFiles();
}

let stopList = null;
async function loadFiles(select = [...F.pick]) {
  stopList?.abort();
  const stop = stopList = new AbortController(), path = F.path, got = [];
  const done = () => {
    F.rows = got;
    sortFiles();
    F.pick = new Set(select.filter(n => got.some(r => r[1] === n)));
    if (F.pick.size) { F.at = F.from = got.findIndex(r => F.pick.has(r[1])); toRow(F.at); }
  };
  F.wait = true;
  F.wrong = '';
  F.sizes.clear();
  if (!path.length) shareRows(), got.push(...F.rows);
  else {
    drawFiles();
    let next = 0;
    const r = await talk('list', path, {}, (all, head) => {
      for (const x of all) if (Array.isArray(x)) got.push(x);
      F.head = head;
      // The first part of a large folder is shown while the rest is on its way
      if (!F.rows.length || (F.part && Date.now() > next)) {
        F.part = true;
        F.rows = got.slice();
        sortFiles();
        drawFiles();
        next = Date.now() + 700;
      }
    }, stop.signal);
    if (r.stopped || F.path !== path) return;
    if (!r.ok) F.wrong = r.text;
  }
  F.wait = F.part = false;
  done();
  drawFiles();
}
function sortFiles() {
  const [by, way] = F.by, rank = r => r[0] === 'f' ? 1 : isBin(r) ? 2 : 0, at = F.rows[F.at]?.[1];
  F.rows.sort((a, b) => rank(a) - rank(b) || (by > 1 ? way * (a[by] - b[by]) : 0) || (by > 1 ? 1 : way) * order(a[1], b[1]));
  if (at !== undefined) F.at = F.from = Math.max(0, F.rows.findIndex(r => r[1] === at));
}

const fileIcon = r => {
  const p = pic(r[0] === 'f' ? 'file' : isBin(r) ? 'bin' : 'folders');
  if (r[0] !== 'f' && !isBin(r)) p.classList.add('fold');
  return p;
};
const whoIn = r => r[0] === 's' ? whoOpens(r[4]) : r[0] === 'f' || isBin(r) || inBin() ? '' : r[4] ? 'Only ' + (whoCan(r[4]) || 'nobody') : 'Same as ' + safe(here());

function drawFiles() {
  const { path, rows, head } = F, top = !path.length, write = canWrite(), bin = inBin();
  const step = (name, n) => [h('span', { 'aria-hidden': 'true' }, '›'), n === path.length ? h('h1', {}, safe(name)) : h('a', { href: hashOf(path.slice(0, n)) }, safe(name))];
  fill(crumbs, top ? h('h1', {}, 'Folders') : h('a', { href: '#folders' }, 'Folders'), path.map((p, i) => step(p, i + 1)));
  setTitle(top ? 'Folders' : safe(here()));
  fill(tools, top ? button('Add a folder', () => { addFolder(); }, 'main', { id: 'add-folder' })
    : write && !bin && [button('New folder', () => { newFolder(); }, '', { id: 'new' }), button('Upload', chooseFiles, 'main', { id: 'upload' })]);
  const col = (n, text, cls) => h('button', { type: 'button', class: cls, 'aria-label': 'Sort by ' + text.toLowerCase(), onclick: () => {
    F.by = [n, F.by[0] === n ? -F.by[1] : n === 1 ? 1 : -1];
    store.set('sort', F.by);
    sortFiles();
    drawFiles();
  } }, text, F.by[0] === n && pic(F.by[1] > 0 ? 'up' : 'down'));
  heads.classList.toggle('first', top);
  listBox.classList.toggle('first', top);
  fill(heads, h('span'), col(1, 'Name'), h('span', { class: 'who' }, 'Who'), !top && [col(2, 'Changed', 'when'), col(3, 'Size', 'size')], h('span', { class: 'dots' }));
  listBox.setAttribute('aria-label', top ? 'Shared folders' : 'Files in ' + safe(here()));
  fill(note, rows.length ? null : F.wait ? h('p', { class: 'start' }, 'Loading…') : F.wrong ? [pic('folders'), h('b', {}, F.wrong)]
    : top ? [pic('folders'), h('b', {}, 'No folders yet'), 'A folder is a place for files that others can open too.']
      : [pic('folders'), h('b', {}, bin ? 'Nothing was deleted' : 'This folder is empty'), write && !bin && (wide('(hover: hover)') ? 'Drag files here to upload them.' : '')]);
  drawRows();
  drawSide();
}

// Only the rows that can be seen exist. So a folder with 100,000 files is as quick as one with ten
function drawRows() {
  const n = F.rows.length, a = Math.max(0, Math.floor(listBox.scrollTop / F.H) - 6), b = Math.min(n, a + Math.ceil((listBox.clientHeight || 800) / F.H) + 12);
  rowsBox.style.height = n * F.H + 'px';
  rowsBox.style.paddingTop = a * F.H + 'px';
  fill(rowsBox, F.rows.slice(a, b).map((r, i) => h('div', { class: 'file', role: 'option', id: 'file-' + (a + i), 'aria-selected': String(F.pick.has(r[1])), 'aria-posinset': a + i + 1, 'aria-setsize': n, 'data-at': a + i === F.at },
    fileIcon(r), h('b', {}, safe(r[1])), h('small', { class: 'who' }, whoIn(r)), r[0] !== 's' && [h('small', { class: 'when' }, when(r[2])), h('small', { class: 'size' }, r[0] === 'f' && space(r[3]))],
    h('button', { type: 'button', class: 'btn quiet round dots', tabindex: -1, 'aria-label': 'More for ' + safe(r[1]) }, pic('more')))));
  const real = rowsBox.firstChild?.offsetHeight;
  if (real && real !== F.H) { F.H = real; return drawRows(); }
  F.drawn = a;
  if (F.rows[F.at]) listBox.setAttribute('aria-activedescendant', 'file-' + F.at); else listBox.removeAttribute('aria-activedescendant');
}
function toRow(i) {
  const y = i * F.H, t = listBox.scrollTop, v = listBox.clientHeight;
  if (y < t) listBox.scrollTop = y;
  else if (y + F.H > t + v) listBox.scrollTop = y + F.H - v;
}

// --- Selecting and opening ---

// `how`: only this one, one more or less, or everything from the last one to here
function select(i, how) {
  if (!F.rows[i]) return;
  const name = F.rows[i][1];
  if (how === 'add') F.pick.has(name) ? F.pick.delete(name) : F.pick.add(name);
  else if (how === 'to') F.pick = new Set(F.rows.slice(Math.min(F.from, i), Math.max(F.from, i) + 1).map(r => r[1]));
  else F.pick = new Set([name]);
  F.at = i;
  if (how !== 'to') F.from = i;
  toRow(i);
  drawRows();
  drawSide();
}
function openRow(r) {
  if (!r) return;
  if (r[0] === 'f') return download([r]);
  visit([...F.path, r[1]]);
}
const goUp = () => { if (F.path.length) visit(F.path.slice(0, -1)); };

const rowAt = e => {
  const i = Math.floor((e.clientY - rowsBox.getBoundingClientRect().top) / F.H);
  return F.rows[i] ? i : -1;
};
let finger = false, held = 0;
listBox.addEventListener('pointerdown', e => {
  finger = e.pointerType !== 'mouse';
  clearTimeout(held);
  // A long press is the right click of a phone
  if (finger && !e.target.closest('.dots')) held = setTimeout(() => { held = -1; rowMenu(rowAt(e), e); }, 500);
});
for (const t of ['pointerup', 'pointercancel', 'pointermove', 'scroll']) listBox.addEventListener(t, e => {
  if (held > 0 && (t !== 'pointermove' || Math.hypot(e.movementX, e.movementY) > 3)) { clearTimeout(held); held = 0; }
});
listBox.addEventListener('click', e => {
  if (held === -1) return void (held = 0);
  const i = rowAt(e), r = F.rows[i];
  if (!r) { F.pick.clear(); drawRows(); return drawSide(); }
  if (e.target.closest('.dots')) return rowMenu(i, e);
  if (finger) {
    if (r[0] !== 'f') return openRow(r);
    select(i);
    return small() && properties();
  }
  select(i, e.ctrlKey || e.metaKey ? 'add' : e.shiftKey ? 'to' : '');
  // The second click of a double click
  if (e.detail === 2) openRow(r);
});
listBox.addEventListener('contextmenu', e => {
  e.preventDefault();
  if (!finger) rowMenu(rowAt(e), e);
});
listBox.addEventListener('scroll', () => {
  if (Math.abs(Math.floor(listBox.scrollTop / F.H) - 6 - F.drawn) > 3 || F.drawn === 0) requestAnimationFrame(drawRows);
});
let looking = '', lookedAt = 0;
listBox.addEventListener('keydown', e => {
  const n = F.rows.length, page = Math.floor(listBox.clientHeight / F.H) - 1, ctrl = e.ctrlKey || e.metaKey;
  const to = { ArrowDown: F.pick.size ? F.at + 1 : F.at, ArrowUp: F.at - 1, Home: 0, End: n - 1, PageDown: F.at + page, PageUp: F.at - page }[e.key];
  const r = F.rows[F.at], change = canWrite() && F.pick.size > 0;
  if (e.altKey && e.key === 'ArrowUp') goUp();
  else if (to !== undefined) select(Math.max(0, Math.min(n - 1, to)), e.shiftKey ? 'to' : '');
  else if (e.key === 'Enter' && F.pick.size) openRow(r);
  else if (e.key === 'Backspace') goUp();
  else if (e.key === 'Escape') { F.pick.clear(); drawRows(); drawSide(); }
  else if (e.key === ' ' && Date.now() - lookedAt > 700) select(F.at, ctrl ? 'add' : '');
  else if (ctrl && e.key.toLowerCase() === 'a') { F.pick = new Set(F.rows.map(x => x[1])); drawRows(); drawSide(); }
  else if (e.key === 'F2' && F.pick.size === 1) renameRow(r);
  else if (e.key === 'Delete' && (change || !F.path.length) && F.pick.size) removeRows();
  else if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) rowMenu(F.at, document.getElementById('file-' + F.at)?.getBoundingClientRect());
  else if (e.key.length === 1 && !ctrl && !e.altKey) {
    looking = (Date.now() - lookedAt < 700 ? looking : '') + e.key.toLowerCase();
    lookedAt = Date.now();
    const from = looking.length < 2 ? F.at + 1 : F.at;
    for (let i = 0; i < n; i++) if (F.rows[(from + i) % n][1].toLowerCase().startsWith(looking)) { select((from + i) % n); break; }
  } else return;
  e.preventDefault();
});

// --- What one can do with them ---

// [text, what it does, key]
function deeds() {
  const all = picked(), r = all[0], one = all.length === 1, share = one && r[0] === 's', write = canWrite(), bin = all.some(isBin);
  if (!all.length) return write && !inBin() ? [['New folder', newFolder], ['Upload', chooseFiles]] : F.path.length ? [] : [['Add a folder', addFolder]];
  if (!F.path.length) return share ? [['Open', () => openRow(r), 'Enter'], ['Download', () => download(all)], ...(r[4].editable ? [['Who can use it', () => whoWindow(r)], conf.conf.can_bin && ['Recycle bin', () => binWindow(r[4])], ['Rename', () => renameRow(r), 'F2'], ['Remove', removeRows, 'Del']] : [])].filter(Boolean) : [];
  return [
    one && r[0] !== 'f' && ['Open', () => openRow(r), 'Enter'],
    ['Download', () => download(all)],
    write && inBin() && ['Put back', () => putBack(all)],
    one && write && !bin && !inBin() && ['Rename', () => renameRow(r), 'F2'],
    write && !bin && ['Delete', removeRows, 'Del'],
    one && r[0] === 'd' && !bin && !inBin() && ['Who can use it', () => whoWindow(r)],
  ].filter(Boolean);
}
function rowMenu(i, at) {
  if (i < 0) { F.pick.clear(); drawRows(); drawSide(); } else if (!F.pick.has(F.rows[i][1])) select(i);
  const list = deeds(), all = picked();
  if (all.length && small()) list.push(['Properties', properties]);
  if (!list.length || !at) return;
  const x = at.clientX ?? at.left + 40, y = at.clientY ?? at.bottom;
  const items = list.map(([t, go, key]) => h('button', { type: 'button', role: 'menuitem', tabindex: -1, onclick: () => { d.shut(); go(); }, onpointerenter: e => e.currentTarget.focus() }, t, key && h('small', {}, key)));
  const title = all.length === 1 ? safe(all[0][1]) : all.length ? all.length + ' selected' : 'Folder';
  const d = h('dialog', { class: 'menu', 'aria-label': title }, h('b', {}, title), h('div', { role: 'menu', onkeydown: e => {
    const k = items.indexOf(document.activeElement), to = { ArrowDown: k + 1, ArrowUp: k - 1, Home: 0, End: -1 }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    items.at(to % items.length).focus();
  } }, items));
  listBox.focus();
  lift(d, listBox);
  if (wide('(min-width: 700px)')) place(d, { left: x, right: x, top: y, bottom: y, width: 0 });
  items[0].focus();
}

function chooseFiles() {
  const input = h('input', { type: 'file', multiple: true, class: 'sr', tabindex: -1, 'aria-hidden': 'true', onchange: () => {
    upload([...input.files].map(file => ({ dir: F.path, name: file.name, file })));
    input.remove();
  } });
  document.body.append(input);
  input.click();
}

// Signs that Windows cannot use in a name. A file with one of them could not be opened there
const goodName = v => /[\\/:*?"<>|]/.test(v) ? 'These signs do not work in Windows: \\ / : * ? " < > |' : /[. ]$/.test(v.trim()) ? 'A name cannot end with a dot.' : new TextEncoder().encode(v).length > 240 && 'This name is too long.';
// After a change: news at once, then the new list
async function after(r, shut, text, select) {
  if (!r.ok) return r.text;
  shut?.();
  await loadFiles(select);
  if (text) say(text);
}
const newFolder = () => dialog('New folder', shut => {
  const name = field('Name', { maxlength: 200, required: true, autocapitalize: 'words' }, '', goodName);
  return form(h('div', { class: 'body' }, name), windowFoot(shut, submit('Make it')), async () => after(await talk('new', F.path, { name: name.text() }), shut, '', [name.text()]));
}, 'input');

function renameRow(r) {
  const share = r[0] === 's';
  if (share ? !r[4].editable : isBin(r) || inBin() || !canWrite()) return;
  const d = dialog('Rename', shut => {
    const name = field('Name', { value: r[1], maxlength: share ? 32 : 200, required: true }, '', v => v !== shown && goodName(v)), shown = name.input.value;
    return form(h('div', { class: 'body' }, name), windowFoot(shut, submit('Rename')), async () => {
      const to = name.text();
      if (name.input.value === shown) return shut();
      if (share) return apply(() => { F.pick = new Set([to]); shut(); }, 'Renamed.', [['share', 'rename', r[1], to]]);
      return after(await talk('name', F.path, { name: r[1], to }), shut, '', [to]);
    });
  }, 'input');
  // The end of the name stays unless one wants to change it
  const input = d.querySelector('input'), dot = r[0] === 'f' ? input.value.lastIndexOf('.') : -1;
  if (document.activeElement === input) input.setSelectionRange(0, dot > 0 ? dot : 999);
}

// Work that can take a while: a message with a bar and a way to stop it
function busy(text, stop) {
  const name = h('b', {}, text), much = h('span'), bar = meter(text).set(), more = h('small');
  const el = h('div', { class: 'toast work' }, h('div', {}, h('div', { class: 'line' }, name, much), bar, more), stop && button('Cancel', stop));
  const t = setTimeout(() => overAll(el), 400);
  return { set(p, words, rest) { name.textContent = words || text; much.textContent = p == null ? '' : Math.floor(p) + ' %'; bar.set(p); more.textContent = rest || ''; }, end() { clearTimeout(t); el.remove(); } };
}
const count = (n, one) => num(n, 0) + ' ' + (n === 1 ? one : one + 's');
const what = all => all.length === 1 ? safe(all[0][1]) : count(all.length, 'thing');

function removeRows() {
  const all = picked().filter(r => !isBin(r)), f = all[0]?.[4];
  if (!all.length) return;
  if (!F.path.length) {
    if (all.length > 1 || !f.editable) return;
    return sure('Remove ' + f.name + '?', ['Nobody will be able to open it any more.', 'Its files stay on the disk. Add a folder named ' + f.path.split('/').pop() + ' to get them back.'], 'Remove', shut =>
      apply(shut, f.name + ' is removed.', [['share', 'remove', f.name]]), true);
  }
  const names = all.map(r => r[1]), path = F.path;
  const go = async how => {
    const stop = new AbortController(), b = busy('Deleting', () => stop.abort()), next = F.rows[Math.max(...all.map(r => F.rows.indexOf(r))) + 1]?.[1];
    // They are gone from the list at once. If something goes wrong, the list is read again
    F.rows = F.rows.filter(r => !F.pick.has(r[1]));
    F.pick = new Set(next === undefined ? [] : [next]);
    F.at = F.from = Math.max(0, F.rows.findIndex(r => r[1] === next));
    drawFiles();
    const undo = [];
    let r = { ok: true };
    for (let i = 0; i < names.length && r.ok; i += 1000) {
      r = await talk('del', path, { how, name: names.slice(i, i + 1000) }, (_, now) => b.set(null, 'Deleting', now.n && count(now.n, 'file')), stop.signal);
      if (r.undo) undo.push(r.undo);
    }
    b.end();
    if (!r.ok && !r.stopped) say(r.text, 'bad');
    else say(how === 'bin' ? what(all) + (r.ok ? ' moved to the recycle bin.' : ': stopped.') : 'Deleted.', 'good', false, undo.length && ['Undo', async () => {
      for (const id of undo.reverse()) r = await talk('undo', null, { id });
      say(r.ok ? 'Everything is back.' : r.text, r.ok ? 'good' : 'warn');
      if (F.path.join('/') === path.join('/')) loadFiles(names);
    }]);
    if (F.path === path && (!r.ok || F.path.length === 1)) loadFiles();
  };
  if (F.head.bin && !inBin()) return go('bin');
  return void sure('Delete ' + what(all) + ' for good?', inBin() ? 'This cannot be undone.' : ['This folder has no recycle bin, so this cannot be undone.', 'You can switch one on in the properties of ' + safe(path[0]) + '.'], 'Delete', shut => { shut(); go('gone'); }, true);
}
async function putBack(all) {
  const r = await talk('back', F.path, { name: all.map(x => x[1]) });
  say(r.ok ? what(all) + (all.length === 1 ? ' is' : ' are') + ' back where it was.' : r.text, r.ok ? 'good' : 'bad');
  loadFiles([]);
}

async function download(all) {
  // Everything that is selected: the folder itself is a shorter way to say that
  const some = all.length < F.rows.length || !F.path.length ? all.map(r => r[1]) : [];
  if (some.length > 4000) return say('That is too much to choose one by one. Download the whole folder instead.', 'warn');
  const r = F.path.length ? await talk('get', F.path, { name: some }) : await talk('get', [all[0][1]]);
  if (!r.ok) return say(r.text, 'bad');
  h('a', { href: '/get/' + r.id, download: true }).click();
}

// --- Properties ---

let stopCount = null;
function drawSide() {
  if (!small()) fill(side, facts());
}
function properties() {
  const all = picked();
  dialog(all.length === 1 ? safe(all[0][1]) : what(all), () => h('div', { class: 'body side' }, facts(true)));
}
function facts(sheet) {
  stopCount?.abort();
  const all = picked(), r = all[0], one = all.length === 1, top = !F.path.length;
  const big = (row, name, kind) => [fileIcon(row), !sheet && h('h2', {}, name), h('small', {}, kind)];
  const list = l => h('dl', {}, l.filter(x => x && x[1]).map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
  if (!all.length) {
    const n = F.rows.filter(x => x[0] !== 'f').length, files = F.rows.length - n;
    const free = top ? (live?.volumes || []).reduce((a, [used, whole]) => a + whole - used, 0) : F.head.free;
    if (F.wrong) return null;
    return [big(['d', ''], top ? 'Shared folders' : safe(here()), top ? count(n, 'folder') : 'Folder'), list([!top && ['Folders', num(n, 0)], !top && ['Files', num(files, 0)], ['Free', free && space(free)]]),
      top ? n > 0 && h('small', {}, 'In Windows you find them under ' + windows('').slice(0, -1) + ', on a Mac in the Finder.') : F.head.can === 'read' && h('small', {}, 'You can look at this folder, but not change it.')];
  }
  const buttons = deeds().filter(d => ['Download', 'Rename', 'Delete', 'Remove', 'Put back'].includes(d[0]))
    .map(([t, go], i) => button(t, () => { if (sheet) document.querySelector('dialog')?.shut(); go(); }, i ? (t === 'Delete' || t === 'Remove' ? 'bad' : '') : 'main'));
  if (!one) return [big(r, all.length + ' selected', ''), list([['Files', space(all.reduce((a, x) => a + x[3], 0))]]), h('div', { class: 'deeds' }, buttons)];

  const share = r[0] === 's', dir = r[0] !== 'f', path = [...F.path, r[1]], inside = h('span', {}, '…'), size = h('span', {}, dir ? '…' : space(r[3]));
  if (dir) measure(path, s => {
    if (!s) return void (inside.textContent = size.textContent = '–');
    inside.textContent = (s.more ? 'More than ' : '') + count(s.files, 'file');
    size.textContent = space(s.bytes);
  });
  const link = (text, words, go) => h('button', { type: 'button', class: 'link', onclick: go }, h('span', {}, text, h('small', {}, words)), pic('next'));
  return [big(r, safe(r[1]), kindOf(r)),
    list([['Size', size], dir && ['Inside', inside], !share && ['Changed', dayOf(r[2], { year: 'numeric', hour: '2-digit', minute: '2-digit' })]]),
    copyCode(address(path.join(/Win/.test(navigator.userAgent) ? '\\' : '/')), 'the address of ' + safe(r[1])),
    dir && !isBin(r) && !inBin() && (!share || r[4].editable) && link('Who can use it', whoIn(r), () => whoWindow(r)),
    share && r[4].editable && conf.conf.can_bin && link('Recycle bin', r[4].bin ? 'Keeps deleted files for 30 days' : 'Off', () => binWindow(r[4])),
    h('div', { class: 'deeds' }, buttons)];
}
// What is inside is counted only for what is selected, and no longer than it is selected
function measure(path, show) {
  const key = path.join('/');
  if (F.sizes.has(key)) return show(F.sizes.get(key));
  const stop = stopCount = new AbortController();
  setTimeout(async () => {
    if (stop.signal.aborted) return;
    const r = await talk('count', path, {}, (_, now) => show(now), stop.signal);
    if (r.stopped) return;
    if (r.ok) F.sizes.set(key, r);
    show(r.ok && r);
  }, 250);
}

// --- Who can use it ---

function whoWindow(r) {
  const share = r[0] === 's', f = r[4], from = share ? f.access : F.head.who, path = [...F.path, r[1]];
  let own = share || !!r[4];
  const now = u => (own ? (share ? f.access : r[4]) : from)?.[u] || 'none';
  return dialog('Who can use ' + safe(r[1]) + '?', shut => {
    const [picks, rows] = accessRows(people(), now), before = words(picks).join();
    const set = () => { for (const [u, p] of Object.entries(picks)) { p.disabled = !own; p.set((own && r[4] && !share ? r[4] : from)[u] || 'none'); } };
    const mine = !share && toggle('Own rules', 'Else the same as ' + safe(here()), own);
    if (mine) { mine.input.addEventListener('change', () => { own = mine.input.checked; set(); }); set(); }
    return form(h('div', { class: 'body' }, mine && h('div', { class: 'own' }, mine), share && f.custom && h('p', { class: 'soft' }, 'This folder has rules that were set by hand. Saving here replaces them.'), rows,
      h('small', {}, 'Counts from the next time somebody connects.')), windowFoot(shut, submit('Save')), async () => {
      if (share) return apply(shut, 'Saved.', ...(f.custom || words(picks).join() !== before ? [[['share', 'access', f.name, ...words(picks)]]] : []));
      return after(await talk('rules', path, { own: own ? 1 : 0, who: own ? words(picks) : [] }), shut, 'Saved.');
    });
  });
}
const binWindow = f => dialog('Recycle bin of ' + f.name, shut => {
  const bin = toggle('Recycle bin', 'Deleted files wait 30 days in the folder “Recycle bin”.', f.bin);
  const gone = () => { sure('Empty the recycle bin?', 'The deleted files of ' + f.name + ' will be gone for good.', 'Empty it', async close => {
    const r = await change(['share', 'empty-bin', f.name]);
    if (!r.ok) return r.text;
    close();
    shut();
    poll();
  }, true); };
  return form(h('div', { class: 'body' }, bin, f.bin && button('Empty it now', gone)), windowFoot(shut, submit('Save')), () =>
    apply(shut, 'Saved.', ...(bin.input.checked !== f.bin ? [[['share', 'bin', f.name, bin.input.checked ? 'on' : 'off']]] : [])));
});

const addFolder = () => dialog('Add a folder', shut => {
  const name = field('Name', { maxlength: 32, required: true, autocapitalize: 'words' });
  const [picks, rows] = accessRows(people(), u => u === me.user ? 'write' : 'none');
  const where = (live?.volumes || []).length > 1 && pick('Disk', [['', 'Disk 1'], ['on=2', 'Disk 2']], '');
  return form(h('div', { class: 'body' }, name, where && h('div', { class: 'field' }, h('b', { class: 'label' }, 'On which disk?'), where),
    h('b', { class: 'label' }, 'Who can use it?'), rows), windowFoot(shut, submit('Add')), () =>
    apply(shut, name.text() + ' is ready.', [['share', 'add', name.text(), ...(where && where.value ? ['on=2'] : []), ...words(picks)]]));
}, 'input');

// --- Uploading ---

const up = { list: [], xhr: null };
addEventListener('beforeunload', e => { if (up.xhr) e.preventDefault(); });

// What to do with a name that is taken. Closing the window means: leave all of it
const askTaken = (item, more) => new Promise(done => {
  let same = false;
  const d = dialog('There is already ' + safe(item.name), shut => {
    const all = more > 0 && toggle('The same for the other ' + more, 'Everything that is there already');
    const go = (text, how, cls) => button(text, () => { same = !!all && all.input.checked; done([how, same]); shut(); }, cls);
    return [h('div', { class: 'body' }, h('p', {}, 'The new one has ' + space(item.file.size) + ', changed ' + when(item.file.lastModified / 1000).toLowerCase() + '.'), all),
      h('div', { class: 'foot' }, go('Skip', 'skip'), go('Keep both', 'both'), go('Replace', 'replace', 'main'))];
  });
  d.addEventListener('close', () => done(['stop']));
});

async function upload(items) {
  if (!items.length) return;
  const path = F.path, dirs = new Map();
  for (const x of items) dirs.set(x.dir.join('/'), [...(dirs.get(x.dir.join('/')) || []), x]);
  let how = '', left = 0, free = Infinity;
  const taken = [];
  for (const group of dirs.values()) {
    for (let i = 0; i < group.length; i += 1000) {
      const part = group.slice(i, i + 1000), r = await talk('check', group[0].dir, { name: part.map(x => x.name) });
      if (!r.ok) return say(r.text, 'bad');
      free = r.free ?? free;
      taken.push(...part.filter(x => r.taken.includes(x.name)));
    }
  }
  const need = items.reduce((a, x) => a + x.file.size, 0);
  if (need > free) return say('There is not enough space: ' + space(need) + ' are needed, ' + space(free) + ' are free.', 'bad');
  left = taken.length;
  for (const x of taken) {
    left--;
    if (!how) {
      const [now, same] = await askTaken(x, left);
      if (now === 'stop') return;
      x.how = now;
      if (same) how = now;
    } else x.how = how;
  }
  up.list.push(...items.filter(x => x.how !== 'skip'));
  if (up.xhr || !up.list.length) return;

  let done = 0, n = 0, stopped = false, wrong = '';
  const start = Date.now(), names = [];
  const b = busy('Uploading', () => { stopped = true; up.xhr?.abort(); });
  while (up.list.length && !stopped && !wrong) {
    const x = up.list.shift(), all = () => done + x.file.size + up.list.reduce((a, y) => a + y.file.size, 0);
    n++;
    const r = await sendFile(x, sent => {
      const whole = all(), at = done + sent, t = (Date.now() - start) / 1000, more = up.list.length;
      b.set(whole ? at / whole * 100 : 100, safe(x.name), [n + more > 1 && n + ' of ' + (n + more), speed(at / t), t > 3 && at && left_(t * (whole - at) / at)].filter(Boolean).join(', '));
    });
    if (r.ok) { done += x.file.size; if (x.dir === path) names.push(r.name); } else if (!stopped) wrong = r.text;
  }
  const rest = up.list.length;
  up.list = [];
  up.xhr = null;
  b.end();
  if (stopped) say('Stopped. What was complete is on the NAS.', 'info');
  else if (wrong) say(wrong + (rest ? ' ' + count(rest, 'file') + ' were not uploaded.' : ''), 'bad');
  else say(names.length === 1 ? safe(names[0]) + ' is on the NAS.' : count(n, 'file') + ' are on the NAS.');
  if (F.path === path) loadFiles(names.length ? names.slice(0, 500) : undefined);
}
const left_ = sec => sec < 60 ? 'less than a minute left' : 'about ' + span(sec) + ' left';
// The only thing here that is not `fetch`: only this way a browser tells how much was sent
const sendFile = (x, tell) => new Promise(done => {
  const q = up.xhr = new XMLHttpRequest();
  q.open('POST', '/api/put');
  q.setRequestHeader('X-Feather-Token', me.token);
  q.setRequestHeader('X-Feather-File', 'path=' + [...x.dir, x.name].map(code).join('/') + '&how=' + (x.how || 'new') + '&time=' + Math.floor(x.file.lastModified / 1000));
  q.upload.onprogress = e => tell(e.loaded);
  q.onload = () => { try { done(JSON.parse(q.responseText)); } catch { done({ ok: false, text: SILENT }); } };
  q.onerror = q.onabort = () => done({ ok: false, text: 'The upload of ' + safe(x.name) + ' was cut off.' });
  q.send(x.file);
});

// Files and whole folders that are dropped on the page
async function dropped(data) {
  const path = F.path, items = [], dirs = [];
  const look = async (entry, dir) => {
    if (entry.isFile) items.push({ dir, name: entry.name, file: await new Promise((r, j) => entry.file(r, j)) });
    else {
      const below = [...dir, entry.name], reader = entry.createReader();
      dirs.push(below);
      // The browser hands them over in portions
      for (let part; (part = await new Promise((r, j) => reader.readEntries(r, j))).length;) for (const e of part) await look(e, below);
    }
  };
  const entries = [...data.items].map(i => i.webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.length) return upload([...data.files].map(file => ({ dir: path, name: file.name, file })));
  try { for (const e of entries) await look(e, path); } catch { return say('The browser could not read these files.', 'bad'); }
  for (const d of dirs) await talk('new', d.slice(0, -1), { name: d[d.length - 1] });
  if (dirs.length && !items.length) return loadFiles();
  upload(items);
}
let over = 0;
const mayDrop = e => page === 'folders' && [...e.dataTransfer.types].includes('Files') && canWrite() && !inBin() && !document.querySelector('dialog');
const drag = on => { over = Math.max(0, over + on); filesView.classList.toggle('drop', over > 0); };
// A file that is dropped beside the list must not make the browser leave the page
addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = mayDrop(e) ? 'copy' : 'none'; });
addEventListener('dragenter', e => { if (mayDrop(e)) drag(1); });
addEventListener('dragleave', e => { if (mayDrop(e)) drag(-1); });
addEventListener('drop', e => { e.preventDefault(); const ok = mayDrop(e); drag(-9); if (ok) dropped(e.dataTransfer); });
listBox.addEventListener('paste', e => { if (canWrite() && !inBin() && e.clipboardData.files.length) upload([...e.clipboardData.files].map(file => ({ dir: F.path, name: file.name, file }))); });
