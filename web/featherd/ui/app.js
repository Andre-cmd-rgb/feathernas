'use strict';
// The page builds everything with h() and text nodes. There is no innerHTML anywhere, and the
// browser enforces that (Trusted Types), so a strange name can never become code.

// --- Small helpers ------------------------------------------------------------------------------

const app = document.getElementById('app');

function put(el, props, kids) {
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value' || k === 'checked') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat(9).filter(k => k != null && k !== false));
  return el;
}
const h = (tag, props, ...kids) => put(document.createElement(tag), props, kids);
const s = (tag, props, ...kids) => put(document.createElementNS('http://www.w3.org/2000/svg', tag), props, kids);

function icon(kind, size = 16) {
  const mark = {
    good: s('path', { d: 'M4.5 8.2l2.4 2.4 4.6-5', class: 'k2', 'stroke-width': 1.8 }),
    bad: s('path', { d: 'M8 4v5M8 11v1.4', class: 'k2', 'stroke-width': 1.8 }),
    off: s('path', { d: 'M5 8h6', class: 'k2', 'stroke-width': 1.8 }),
    warn: s('path', { d: 'M8 5.8v4.1M8 11.6v1.3', class: 'k2', 'stroke-width': 1.6 }),
  }[kind];
  const shape = kind === 'warn' ? s('path', { d: 'M8 .9L15.6 15H.4z', class: 'warn' }) : s('circle', { cx: 8, cy: 8, r: 8, class: kind });
  return s('svg', { width: size, height: size, viewBox: '0 0 16 16', 'aria-hidden': 'true' }, shape, mark);
}
const state = (kind, text) => h('span', { class: 'state' }, icon(kind), text);

const num = (n, d) => n.toLocaleString('en', { maximumFractionDigits: d });
// Disks are sold in units of 1000, but Windows counts free space in units of 1024. Follow both, so
// that the numbers match the label on the disk and the window in Explorer.
function units(b, step) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (b >= step * 0.9995 && i < 4) { b /= step; i++; }
  return num(b, i > 3 && b < 100 ? 1 : 0) + ' ' + u[i];
}
const label = b => units(b, 1000);
const space = b => units(b, 1024);
const many = (n, one, more) => n + ' ' + (n === 1 ? one : more || one + 's');
function span(sec) {
  const m = sec / 60, hr = m / 60, d = hr / 24;
  if (hr < 1) return many(Math.max(1, Math.round(m)), 'minute');
  if (d < 2) return many(Math.round(hr), 'hour');
  if (d < 60) return many(Math.round(d), 'day');
  const months = Math.round(d / 30.44), y = Math.floor(months / 12);
  if (!y) return many(months, 'month');
  return many(y, 'year') + (months % 12 ? ', ' + many(months % 12, 'month') : '');
}
const day = t => new Date(t * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' });
const and = a => a.length < 2 ? a.join('') : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];

const store = {
  get(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private window */ } },
};

// --- Talking to the NAS ----------------------------------------------------------------------------

let me = {};       // answer of /api/hello
let live = null, last = null, conf = null;
class Gone extends Error {}

async function ask(path, data) {
  const o = { cache: 'no-store', credentials: 'same-origin' };
  if (data) {
    o.method = 'POST';
    o.body = new URLSearchParams(data);
    if (me.token) o.headers = { 'X-Feather-Token': me.token };
  }
  let r, j;
  try {
    r = await fetch('/api/' + path, o);
    j = await r.json();
  } catch {
    throw new Gone();
  }
  if (r.status === 401) { signedOut(); throw new Gone(); }
  return j;
}

// One change. `args` are the words of a feather-ctl command, `secrets` are passwords.
async function change(args, ...secrets) {
  try {
    return await ask('do', [...args.map(a => ['a', a]), ...secrets.map(x => ['s', x])]);
  } catch {
    return { ok: false, text: 'The NAS does not answer. Try again.' };
  }
}

// --- Forms --------------------------------------------------------------------------------------------

const alertLine = () => h('p', { class: 'error', role: 'alert' });

function announce(text) {
  const el = document.getElementById('say');
  if (el) { el.textContent = ''; setTimeout(() => { el.textContent = text; }, 50); }
}

function field(text, props, hint) {
  const input = h('input', { autocapitalize: 'none', spellcheck: 'false', autocomplete: 'off', ...props });
  const el = h('label', { class: 'field' }, h('span', {}, text), input, hint && h('small', {}, hint));
  el.input = input;
  return el;
}

function password(text, auto, hint) {
  const f = field(text, { type: 'password', autocomplete: auto, maxlength: 64, required: true }, hint);
  const eye = h('button', { type: 'button', class: 'btn', 'aria-pressed': 'false', onclick() {
    const show = f.input.type === 'password';
    f.input.type = show ? 'text' : 'password';
    eye.setAttribute('aria-pressed', show);
    eye.textContent = show ? 'Hide' : 'Show';
  } }, 'Show');
  const wrap = h('span', { class: 'with' });
  f.input.replaceWith(wrap);
  wrap.append(f.input, eye);
  return f;
}

// A form that runs `go` once per press. `go` returns an error text, or nothing.
function form(kids, submit, go, cancel, danger) {
  const err = alertLine();
  const ok = h('button', { class: 'btn ' + (danger ? 'danger' : 'main') }, submit);
  const f = h('form', { onsubmit: async e => {
    e.preventDefault();
    if (ok.disabled) return;
    ok.disabled = true;
    err.textContent = '';
    const text = await go();
    ok.disabled = false;
    if (text) err.textContent = text;
  } }, kids, err, h('div', { class: 'acts' }, ok, cancel && h('button', { type: 'button', class: 'btn', onclick: cancel }, 'Cancel')));
  f.ok = ok;
  return f;
}

// Opens a panel under a row. Only one is open at a time, Escape closes it.
let panel = null;
function toggle(button, item, build) {
  const again = panel && panel.button === button;
  closePanel();
  if (again) return;
  const box = h('div', { class: 'box', role: 'group', 'aria-label': button.dataset.label || button.textContent });
  panel = { button, box };
  put(box, {}, [build(closePanel)]);
  box.addEventListener('keydown', e => { if (e.key === 'Escape') closePanel(); });
  item.append(box);
  button.setAttribute('aria-expanded', 'true');
  (box.querySelector('input:not([type=radio]),select,button') || box).focus();
}
function closePanel(focus = true) {
  if (!panel) return;
  const { button, box } = panel;
  panel = null;
  box.remove();
  button.setAttribute('aria-expanded', 'false');
  if (focus) button.focus();
  if (stale) refresh();
}
const opener = (id, text, item, build, cls = 'btn small', label) =>
  h('button', { id, type: 'button', class: cls, 'aria-expanded': 'false', 'aria-label': label, 'data-label': label,
    onclick: e => toggle(e.currentTarget, item(), build) }, text);

// Asks before something that cannot be undone or that interrupts others.
function sure(text, yes, go, danger = true) {
  return close => {
    if (danger) panel.box.classList.add('danger');
    return form(h('p', {}, text), yes, go, close, danger);
  };
}

// Runs a change, then shows the new state. The NAS may add a remark.
async function apply(args, secrets = [], done = 'Saved.') {
  const r = await change(args, ...secrets);
  if (!r.ok) return r.text;
  notice = r.text || '';
  const from = panel?.button.id;
  panel = null;
  await refresh();
  if (from) document.getElementById(from)?.focus();
  announce(r.text || done);
}
let notice = '';

function copyable(text, what) {
  const input = h('input', { readonly: true, value: text, 'aria-label': what, onfocus: e => e.target.select() });
  const b = h('button', { type: 'button', class: 'btn', onclick() {
    // The modern way needs HTTPS, this one works everywhere
    input.focus();
    input.select();
    const ok = document.execCommand('copy');
    b.textContent = ok ? 'Copied' : 'Press Ctrl+C';
    setTimeout(() => { b.textContent = 'Copy'; }, 2000);
  } }, 'Copy');
  return h('span', { class: 'with' }, input, b);
}

// --- What things mean ----------------------------------------------------------------------------------

const LEVELS = [['none', 'No access'], ['read', 'Can open'], ['write', 'Can open and change']];
const levels = (value, name) => {
  const el = h('select', { 'aria-label': name }, LEVELS.map(([v, t]) => h('option', { value: v }, t)));
  el.value = value;
  return el;
};
const host = () => conf?.conf?.name || me.name || 'nas';
const windows = share => '\\\\' + host() + '\\' + share;
const mac = share => 'smb://' + host() + '.local/' + encodeURIComponent(share);
const shares = () => conf?.conf?.shares || [];
const people = () => conf?.conf?.users || [];
const bayName = d => d.bay ? 'Disk ' + d.bay : d.usb ? 'USB disk' : 'External disk';
// One disk alone is also a RAID 1 array for the kernel, but with a single place
const isMirror = a => a.level === 'raid1' && a.places > 1;
const inside = () => (conf?.disks || []).filter(d => d.bay);
// A power cut during a start can bring up QNAP's system once. It offers to set up the disks, which erases them
const QNAP_PAGE = 'If you ever see a QNAP page, do not set anything up there. Unplug the NAS and plug it in again.';

function whoOpens(f) {
  if (f.guest) return 'Everybody, without a password';
  const can = Object.keys(f.access).filter(u => f.access[u] !== 'none');
  if (!can.length) return 'Nobody yet';
  return can.length === people().length && can.length > 2 ? 'Everybody' : and(can);
}

function health(d) {
  const i = d.health;
  const inArray = (live?.arrays || []).some(a => a.failed.includes(d.dev));
  if (inArray) return ['bad', 'Failed'];
  return {
    good: ['good', 'Healthy'],
    watch: ['warn', 'Has bad spots'],
    bad: ['bad', 'Replace it now'],
  }[i?.health] || ['off', 'Not checked yet'];
}

// All worries, the worst first: [kind, text]
function worries() {
  const bad = [], warn = [];
  if (!conf || !live) return [];
  const c = conf.conf || {};
  if (!live.volumes.length) bad.push('The disks are not available, so nobody can open the folders.');
  for (const a of live.arrays) {
    if (!isMirror(a) || a.working >= a.places) continue;
    const w = a.work;
    if (w && w.kind === 'recovery') warn.push('The new disk is being filled. Until then there is only one copy of your files.');
    else bad.push('One disk is missing from the mirror. Your files are fine, but there is only one copy of them.');
  }
  for (const d of inside()) {
    const [k] = health(d);
    if (k === 'bad') bad.push(bayName(d) + ' is failing. Replace it as soon as you can.');
    if (k === 'warn') warn.push(bayName(d) + ' has bad spots. Keep a copy of your files somewhere else and plan for a new disk.');
    if (d.health?.temp >= 55) warn.push(bayName(d) + ' is hot: ' + d.health.temp + ' °C. Give the NAS more air.');
  }
  live.volumes.forEach(([used, all]) => {
    if (used / all > .9) warn.push('The disks are nearly full. ' + space(all - used) + ' left.');
  });
  if (!live.fan) warn.push('The fan does not answer.');
  if (c.sharing === false) bad.push('File sharing is not running.');
  if (c.bad_line) bad.push('The file-sharing settings have a mistake in line ' + c.bad_line + '. Nobody can open the folders.');
  if (c.update_state === 'rolled-back') warn.push('The last update did not start properly, so the NAS went back to the version before.');
  for (const t of live.alerts) if (![...bad, ...warn].includes(t)) warn.push(t);
  return [...bad.map(t => ['bad', t]), ...warn.map(t => ['warn', t])];
}

// --- Frame ------------------------------------------------------------------------------------------------

const PAGES = { home: ['Home', home], disks: ['Disks', disks], folders: ['Folders', folders], people: ['People', persons], settings: ['Settings', settings] };
let page = 'home';
let tick = [];      // functions that follow the live numbers of the open page
let timer = 0, stale = false, quiet = false;

const demo = () => me.demo && h('span', { class: 'tag' }, 'Demo data');
function setTitle(t) { document.title = (t ? t + ' · ' : '') + host(); }

function show(...kids) {
  app.replaceChildren(h('div', { id: 'say', class: 'sr', role: 'status' }), ...kids);
}

function frame() {
  const now = Object.hasOwn(PAGES, location.hash.slice(1)) ? location.hash.slice(1) : 'home';
  const moved = now !== page;
  page = now;
  const focus = document.activeElement?.id;
  panel = null;
  stale = false;
  tick = [];
  setTitle(PAGES[page][0]);
  const main = h('main', { id: 'main', tabindex: -1 }, PAGES[page][1]());
  show(h('div', { class: 'screen' },
    h('header', { class: 'bar' }, h('strong', {}, host(), demo()),
      h('nav', { 'aria-label': 'Pages' }, Object.entries(PAGES).map(([k, [t]]) =>
        h('a', { id: 'nav-' + k, href: '#' + k, 'aria-current': k === page && 'page' }, t)))),
    h('div', { id: 'strip' }),
    notice && h('div', { class: 'strip' }, h('div', {}, notice), h('button', { class: 'btn small', onclick: e => { notice = ''; e.target.parentNode.remove(); } }, 'OK')),
    main));
  if (moved) { notice = ''; scrollTo(0, 0); }
  // What is on the disks may have changed since the NAS last looked
  if (moved && page === 'disks') change(['disks', 'scan']).then(refresh);
  if (focus) document.getElementById(focus)?.focus();
  strip();
  tick.forEach(f => f());
}

// Work in progress and its result, on every page
function strip() {
  const el = document.getElementById('strip'), j = live?.job;
  if (!el) return;
  const run = j?.state === 'run';
  const quietJob = !run && (!j?.text || j.name === 'speed' || store.get('seen') === j.at);
  if (!j || quietJob) return el.replaceChildren();
  const key = [j.state, j.text, j.percent].join();
  if (el.dataset.key === key && el.firstChild) return;
  el.dataset.key = key;
  el.replaceChildren(h('div', { class: 'strip' + (j.state === 'failed' ? ' bad' : ''), role: run ? null : 'status' },
    h('div', {}, h('b', {}, j.text), run && j.percent != null && [' ', j.percent, ' %', meter(j.percent, j.text)]),
    !run && h('button', { class: 'btn small', onclick() { store.set('seen', j.at); el.replaceChildren(); } }, 'OK')));
}

function meter(percent, what) {
  const i = h('i');
  i.style.width = percent + '%';
  return h('div', { class: 'meter', role: 'progressbar', 'aria-label': what, 'aria-valuenow': Math.round(percent), 'aria-valuemin': 0, 'aria-valuemax': 100 }, i);
}

async function refresh() {
  try { conf = await ask('state'); } catch { return; }
  if (panel) { stale = true; return; }
  if (me.phase === 'ready') frame();
}

async function poll() {
  clearTimeout(timer);
  // Nothing runs while nobody looks at the page
  if (document.hidden || quiet || !me.user) return;
  try {
    const now = await ask('live');
    const old = live;
    last = old && now.ms > old.ms ? old : null;
    live = now;
    note();
    offline(false);
    if (me.phase === 'ready') {
      if (!conf || (old && old.rev !== live.rev)) await refresh();
      else if (old?.job?.state === 'run' && live.job?.state !== 'run') await refresh();
      strip();
      if (old?.job?.state === 'run' && live.job?.name === 'update' && live.job.state === 'done' && !me.demo) return leaving('The NAS restarts', 'The update is in place. This page comes back by itself.', true);
    }
    tick.forEach(f => f());
  } catch (e) {
    if (!(e instanceof Gone)) throw e;
    if (me.user) offline(true);
  }
  clearTimeout(timer);
  timer = setTimeout(poll, page === 'home' && me.phase === 'ready' ? 1000 : 2000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
addEventListener('hashchange', () => {
  if (me.phase === 'ready' && me.user) { frame(); document.getElementById('main')?.focus(); poll(); }
});

function offline(on) {
  let el = document.getElementById('offline');
  if (!on) return el?.remove();
  if (el) return;
  el = h('div', { id: 'offline', class: 'strip bad', role: 'alert' }, h('div', {}, h('b', {}, 'The NAS does not answer.'), ' Trying again…'));
  app.querySelector('.screen')?.prepend(el);
}

// --- Home ----------------------------------------------------------------------------------------------------

const POINTS = 61;
const flow = [];   // one entry per second: [to the PC, to the NAS] in bytes per second

function note() {
  if (!last?.net || !live.net) return;
  const t = (live.ms - last.ms) / 1000;
  // A counter that went back means that the NAS has restarted
  const rate = k => Math.max(0, (live.net[k] - last.net[k]) / t);
  flow.push({ at: live.ms, tx: rate('tx'), rx: rate('rx') });
  while (flow.length && flow[0].at < live.ms - 66000) flow.shift();
}
const speed = b => (b >= 1e6 ? num(b / 1e6, b < 1e7 ? 1 : 0) + ' MB/s' : num(b / 1e3, 0) + ' KB/s');

function home() {
  const verdict = h('div', { class: 'verdict' }), more = h('ul', { class: 'more' });
  const C = 2 * Math.PI * 52;
  const ring = (name, read) => {
    const v = s('circle', { class: 'v', cx: 60, cy: 60, r: 52, fill: 'none', 'stroke-width': 9, 'stroke-dasharray': '0 ' + C });
    const t = s('text', { x: 60, y: 61 }, '–'), sub = h('small', {}, ' ');
    const pic = s('svg', { viewBox: '0 0 120 120', role: 'img' }, s('circle', { class: 't', cx: 60, cy: 60, r: 52, fill: 'none', 'stroke-width': 9 }), v, t);
    const el = h('div', { class: 'ring' }, pic, h('b', {}, name), sub);
    tick.push(() => {
      const r = read();
      const p = r ? Math.round(r[0] * 100) : null;
      t.textContent = r ? p + '%' : '–';
      v.setAttribute('stroke-dasharray', (r ? Math.max(C * r[0], .1) : 0) + ' ' + C);
      v.style.visibility = p ? '' : 'hidden';
      sub.textContent = r ? r[1] : 'Not available';
      el.classList.toggle('warn', !!r && !!r[2]);
      pic.setAttribute('aria-label', name + ': ' + (r ? p + ' percent used' : 'not available'));
    });
    return el;
  };
  let first = '';
  tick.push(() => {
    const w = worries();
    const key = JSON.stringify(w);
    if (key === first) return;
    first = key;
    verdict.replaceChildren(icon(w.length ? w[0][0] : 'good', 24), h('h1', {}, w.length ? w[0][1] : 'Everything is fine'));
    more.replaceChildren(...w.slice(1).map(x => h('li', {}, x[1])));
  });
  const u = conf?.update;
  return [
    verdict, more,
    u?.version && h('p', { class: 'more' }, 'An update is ready. ', h('a', { href: '#settings' }, 'See Settings')),
    h('div', { class: 'rings' },
      ring('Storage', () => {
        const v = live?.volumes || [];
        if (!v.length) return null;
        const used = v.reduce((a, x) => a + x[0], 0), all = v.reduce((a, x) => a + x[1], 0);
        return [used / all, space(used) + ' of ' + space(all), used / all > .9];
      }),
      ring('Processor', () => {
        if (!live?.cpu) return null;
        const d = last?.cpu ? live.cpu[1] - last.cpu[1] : 0;
        const p = d > 0 ? (live.cpu[0] - last.cpu[0]) / d : live.cpu[0] / live.cpu[1];
        return [Math.min(1, Math.max(0, p)), live.chip ? live.chip + ' °C' : 'On for ' + span(live.up)];
      }),
      ring('Memory', () => live?.memory && [live.memory[0] / live.memory[1], num(live.memory[0] / 1024, 0) + ' of ' + num(live.memory[1] / 1024, 0) + ' MB'])),
    graph(),
    h('div', { class: 'two' },
      h('section', {}, h('h2', {}, 'Disks'), inside().map(d => h('div', { class: 'row' },
        h('span', {}, bayName(d), h('small', {}, [label(d.bytes), d.health?.temp && d.health.temp + ' °C', live?.sleep?.[d.dev] === 'asleep' && 'asleep'].filter(Boolean).join(', '))),
        state(...health(d)))),
        !inside().length && h('p', { class: 'soft' }, 'No disks found.')),
      h('section', { class: 'flat' }, h('h2', {}, 'Folders'), shares().map(f => h('div', { class: 'row' },
        h('span', {}, f.name, h('small', {}, whoOpens(f))), h('code', { class: 'soft' }, windows(f.name)))),
        !shares().length && h('p', { class: 'soft' }, h('a', { href: '#folders' }, 'Make your first folder'))))];
}

function graph() {
  const svg = s('svg', { role: 'img', 'aria-label': 'Network speed over the last minute' });
  const tip = h('div', { id: 'tip', hidden: true });
  const box = h('div', { id: 'net' }, svg, tip);
  const tx = h('b', {}, '–'), rx = h('b', {}, '–');
  const L = 34, R = 6, T = 10, B = 18, H = 150;
  let aim = null;
  const draw = () => {
    const W = box.clientWidth;
    if (!W) return;
    const now = flow[flow.length - 1];
    if (now) { tx.textContent = speed(now.tx); rx.textContent = speed(now.rx); }
    const peak = Math.max(4e6, ...flow.map(f => Math.max(f.tx, f.rx))) / 1e6;
    const top = [4, 8, 20, 40, 80, 120, 200, 400].find(t => t >= peak) || Math.ceil(peak / 100) * 100;
    const end = now ? now.at : 0;
    const x = f => L + (W - L - R) * (1 - (end - f.at) / 1000 / (POINTS - 1));
    const y = v => T + (H - T - B) * (1 - v / 1e6 / top);
    const seen = flow.filter(f => end - f.at <= (POINTS - 1) * 1000);
    const line = k => seen.map((f, i) => (i ? 'L' : 'M') + x(f).toFixed(1) + ' ' + y(f[k]).toFixed(1)).join('');
    const both = (k, c) => seen.length > 1 ? [
      s('path', { class: 'area ' + c, d: line(k) + 'L' + x(seen[seen.length - 1]).toFixed(1) + ' ' + y(0) + 'L' + x(seen[0]).toFixed(1) + ' ' + y(0) + 'Z' }),
      s('path', { class: 'line ' + c, d: line(k), fill: 'none' })] : [];
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    let mark = [];
    if (aim != null && seen.length) {
      const f = seen.reduce((a, b) => Math.abs(x(b) - aim) < Math.abs(x(a) - aim) ? b : a);
      mark = s('line', { class: 'aim', x1: x(f), x2: x(f), y1: T, y2: y(0) });
      tip.replaceChildren(h('div', {}, Math.round((end - f.at) / 1000) + ' s ago'), h('div', {}, 'To your PC ', h('b', {}, speed(f.tx))), h('div', {}, 'To the NAS ', h('b', {}, speed(f.rx))));
      tip.hidden = false;
      tip.style.left = Math.min(W - tip.offsetWidth, Math.max(0, x(f) + 10)) + 'px';
    } else tip.hidden = true;
    svg.replaceChildren(
      ...[0, top / 2, top].flatMap(v => [s('line', { class: 'grid', x1: L, x2: W - R, y1: y(v * 1e6), y2: y(v * 1e6) }), s('text', { x: L - 8, y: y(v * 1e6) + 4, 'text-anchor': 'end' }, String(v))]),
      ...both('tx', 's1'), ...both('rx', 's2'),
      s('text', { x: L, y: H - 1 }, '1 min ago'), s('text', { x: W - R, y: H - 1, 'text-anchor': 'end' }, 'now, MB/s'), ...[mark].flat());
  };
  box.addEventListener('pointermove', e => { aim = e.clientX - box.getBoundingClientRect().left; draw(); });
  box.addEventListener('pointerleave', () => { aim = null; draw(); });
  tick.push(draw);
  onresize = draw;
  return [h('div', { class: 'nethead' }, h('h2', {}, 'Network, last minute'),
    h('div', { class: 'legend' }, h('span', {}, h('i', { class: 'down' }), 'To your PC ', tx), h('span', {}, h('i', { class: 'up' }), 'To the NAS ', rx))), box];
}

// --- Disks ------------------------------------------------------------------------------------------------------

// A disk that was plugged in after the NAS last looked: find out what is on it
const asked = new Set();
function lookAtNew() {
  const known = conf?.scan?.disks || [];
  const fresh = inside().filter(d => !asked.has(d.seq) && !known.some(x => x.dev === d.dev && x.seq === d.seq));
  if (!fresh.length) return;
  fresh.forEach(d => asked.add(d.seq));
  change(['disks', 'scan']).then(refresh);
}

function disks() {
  lookAtNew();
  const scan = conf?.scan || {};
  const members = new Set((live?.arrays || []).flatMap(a => a.disks));
  const broken = (live?.arrays || []).find(a => isMirror(a) && a.working < a.places);
  const alone = scan.mode === 'single' && scan.data === 'ok';
  const free = inside().filter(d => !members.has(d.dev) && (scan.disks || []).some(x => x.dev === d.dev && x.state !== 'member'));
  const sticks = (conf?.disks || []).filter(d => d.usb);

  return [h('h1', {}, 'Disks'), h('p', {}, layout(scan)),
    scan.looking && h('p', { class: 'soft' }, 'Looking for disks… One can need up to a minute to get going.'),
    h('section', {}, inside().map(d => oneDisk(d))),
    (broken || alone) && !(broken?.work) && free.map(d => {
      const item = h('div', { class: 'item' });
      item.append(h('div', { class: 'row' }, h('span', {}, h('b', {}, bayName(d) + ' is not in use'),
        h('small', {}, alone ? 'It can keep a second copy of everything.' : 'It can take the place of the missing disk.')),
        opener('repair', 'Use this disk', () => item, close => { panel.box.classList.add('danger'); return eraser('repair', [d.dev], close); })));
      return h('section', {}, item);
    }),
    mirror(),
    sticks.map(d => h('section', {}, h('div', { class: 'row' }, h('span', {}, h('b', {}, 'USB: ' + (d.model || 'disk')), h('small', {}, label(d.bytes) + '. The button on the front of the NAS does the same.')),
      h('button', { id: 'usb', class: 'btn small', onclick: async e => { e.target.disabled = true; const r = await change(['usb', 'copy']); if (!r.ok) { notice = r.text; frame(); } poll(); } }, 'Copy to the NAS'))))];
}

function layout(scan) {
  if (!live?.volumes.length) return 'The disks are not available.';
  const a = live.arrays.find(x => isMirror(x) || x.level === 'raid0');
  if (a && isMirror(a)) return a.working < a.places ? 'A mirror with one disk missing. There is only one copy of your files.' : 'Safe: both disks hold the same files. One can fail and you lose nothing.';
  if (a) return 'Big: both disks work as one. If one fails, everything is lost, so keep a copy somewhere else.';
  if (live.volumes.length > 1 || scan.mode === 'separate') return 'Separate: each disk has its own folders. If one fails, you lose what was on it.';
  return 'One disk. If it fails, you lose what is on it.';
}

function oneDisk(d) {
  const i = d.health || {};
  const item = h('div', { class: 'item' });
  const list = [
    ['Model', i.model || d.model], ['Serial number', i.serial], ['Size', label(d.bytes)],
    ['Temperature', i.temp && i.temp + ' °C'],
    ['In use for', i.hours != null && span(i.hours * 3600) + ' (' + num(i.hours, 0) + ' hours)'],
    ['Bad spots', i.moved != null && (i.moved ? many(i.moved, 'sector') + ' replaced by spare ones' : 'none')],
    ['Unsure spots', i.waiting ? many(i.waiting, 'sector') : null],
    ['Right now', { awake: 'Running', asleep: 'Asleep' }[live?.sleep?.[d.dev]]],
  ].filter(x => x[1]);
  const result = h('p', { role: 'status' });
  const test = h('button', { id: 'speed-' + d.dev, class: 'btn small', async onclick() {
    test.disabled = true;
    const r = await change(['disks', 'speed', d.dev]);
    if (!r.ok) { result.textContent = r.text; test.disabled = false; }
    poll();
  } }, 'Test the speed');
  tick.push(() => {
    const j = live?.job;
    if (j?.name !== 'speed') return;
    test.disabled = j.state === 'run';
    const r = j.result;
    if (r?.dev !== d.dev) return;
    const avg = Math.round((r.start + r.middle + r.end) / 3);
    result.textContent = 'Reads ' + avg + ' MB/s on average: ' + r.start + ' at the start, ' + r.end + ' at the end. '
      + (r.end >= 112 ? 'That is faster than the network cable.' : 'The network cable can carry about 112 MB/s.');
  });
  item.append(h('div', { class: 'row' }, h('span', {}, h('b', {}, bayName(d)), h('small', {}, [label(d.bytes), i.temp && i.temp + ' °C'].filter(Boolean).join(', '))), state(...health(d))),
    h('details', { ontoggle: e => { opened[d.dev] = e.target.open; }, open: opened[d.dev] },
      h('summary', {}, 'Details'), h('dl', {}, list.map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])),
      h('div', { class: 'acts' }, test), result));
  return item;
}
const opened = {};

function mirror() {
  const a = live?.arrays.find(isMirror);
  if (!a) return null;
  const text = h('p', { class: 'soft' }), bar = h('div');
  const button = h('button', { id: 'check', class: 'btn small', async onclick() {
    button.disabled = true;
    const r = await change(['disks', 'check']);
    if (!r.ok) text.textContent = r.text;
    poll();
  } }, 'Check now');
  tick.push(() => {
    const m = live.arrays.find(x => x.name === a.name);
    const w = m?.work;
    button.hidden = !!w || !m || m.working < m.places;
    const names = { resync: 'Making the two disks equal. You can use the NAS meanwhile.', recovery: 'Filling the new disk. You can use the NAS meanwhile.', check: 'Comparing the two disks.' };
    text.textContent = w ? names[w.kind] || 'The mirror is busy.'
      : m && m.working < m.places ? 'One disk is missing.'
        : conf?.check ? 'Last compared on ' + day(conf.check) + '. This happens every month by itself.' : 'The two disks are compared every month by themselves.';
    bar.replaceChildren(...(w?.done != null ? [meter(w.done / 10, 'Progress'), h('small', {}, num(w.done / 10, 1) + ' %' + (w.minutes ? ', about ' + span(w.minutes * 60) + ' left' : ''))] : []));
  });
  return h('section', {}, h('div', { class: 'row plainrow' }, h('h2', {}, 'Mirror'), button), text, bar);
}

// Lists what will be erased and wants a typed word. After setup it also wants the password.
function eraser(mode, devs, close, done) {
  const box = h('div', {}, h('p', {}, 'Looking at the disks…'));
  (async () => {
    const r = await change(['disks', 'plan', mode, ...devs]);
    if (!r.ok) return box.replaceChildren(h('p', { class: 'error', role: 'alert' }, r.text), h('div', { class: 'acts' }, h('button', { type: 'button', class: 'btn', onclick: close }, 'Back')));
    const plan = JSON.parse(r.text);
    const word = field('Type ERASE to go on', { maxlength: 5, required: true, autocapitalize: 'characters' });
    const pw = me.phase === 'ready' && password('Your password', 'current-password');
    box.replaceChildren(form([
      h('p', {}, h('b', {}, 'Everything on ' + (plan.disks.length > 1 ? 'these disks' : 'this disk') + ' will be erased for good:')),
      h('ul', { class: 'gap' }, plan.disks.map(d => h('li', {}, bayName(d) + ', ' + label(d.bytes) + ', ' + d.model + (d.serial ? ', serial number ' + d.serial : '') + ': ',
        h('b', {}, { blank: 'empty', feather: 'data from an earlier featherNAS' }[d.state] || (d.detail ? 'has data (' + d.detail + ')' : 'has data'))))),
      h('div', { class: 'gap' }, word, pw)], 'Erase', async () => {
      const r = await change(['disks', 'create', plan.token, word.input.value.trim()], pw ? pw.input.value : '');
      if (!r.ok) return r.text;
      if (done) done(); else { panel = null; await refresh(); }
      poll();
    }, close, true));
    word.input.focus();
  })();
  return box;
}

// --- Folders -------------------------------------------------------------------------------------------------------

const access = selects => Object.entries(selects).map(([k, el]) => k + '=' + el.value);
const accessRows = (names, value) => {
  const selects = {};
  const rows = names.map(n => h('div', { class: 'row' }, h('span', {}, n), selects[n] = levels(value(n), 'Access for ' + n)));
  return [selects, rows];
};

function folders() {
  const top = h('div', { class: 'item' });
  const two = (live?.volumes || []).length > 1;
  top.append(h('div', { class: 'row' }, h('span', {}, h('small', {}, 'Folders appear in Windows under ' + windows('').slice(0, -1) + ' and in the Mac Finder.')),
    opener('add-folder', 'Add a folder', () => top, close => {
      const name = field('Name', { maxlength: 32, required: true, autocapitalize: 'words' });
      const [sel, rows] = accessRows(people(), u => u === me.user ? 'write' : 'none');
      const where = two && h('label', { class: 'field' }, h('span', {}, 'On'), h('select', {}, h('option', { value: '' }, 'Disk 1'), h('option', { value: 'on=2' }, 'Disk 2')));
      return form([name, where, h('b', {}, 'Who can open it?'), rows], 'Add', () =>
        apply(['share', 'add', name.input.value.trim(), ...(where && where.lastChild.value ? ['on=2'] : []), ...access(sel)]), close);
    }, 'btn main small')));
  return [h('h1', {}, 'Folders'), h('p', {}, 'Each folder has its own list of people who can open it.'),
    h('section', {}, top, shares().map((f, n) => {
      const item = h('div', { class: 'item' });
      item.append(h('div', { class: 'row' }, h('span', {}, h('b', {}, f.name), h('small', {}, whoOpens(f))),
        f.editable ? opener('folder-' + n, 'Change', () => item, close => editFolder(f, close), 'btn small', 'Change ' + f.name) : h('small', {}, 'Set up by hand')));
      return item;
    })),
    !shares().length && h('p', { class: 'gap soft' }, 'There are no folders yet.')];
}

function editFolder(f, close) {
  const name = field('Name', { value: f.name, maxlength: 32, required: true, autocapitalize: 'words' });
  const [sel, rows] = accessRows(people(), u => f.access[u] || 'none');
  const file = f.path.split('/').pop();
  const more = h('div');
  const err = alertLine();
  const bin = h('input', { type: 'checkbox', checked: f.bin, async onchange() {
    err.textContent = '';
    const r = await change(['share', 'bin', f.name, bin.checked ? 'on' : 'off']);
    if (!r.ok) { bin.checked = !bin.checked; err.textContent = r.text; } else { f.bin = bin.checked; empty.hidden = !f.bin; announce('Saved.'); stale = true; }
  } });
  const empty = h('button', { type: 'button', class: 'btn small', hidden: !f.bin, async onclick() {
    const r = await change(['share', 'empty-bin', f.name]);
    if (!r.ok) err.textContent = r.text; else { close(); poll(); }
  } }, 'Empty it now');
  return [
    f.custom && h('p', { class: 'soft' }, 'This folder has rules that were set by hand. Saving here replaces them.'),
    form([name, file !== f.name && h('p', { class: 'soft' }, 'On the disk it is called ' + file + '.'), h('b', {}, 'Who can open it?'), rows,
      !people().length && h('p', { class: 'soft' }, 'Add people first.')], 'Save', async () => {
      const to = name.input.value.trim();
      if (to !== f.name) {
        const r = await change(['share', 'rename', f.name, to]);
        if (!r.ok) return r.text;
        f.name = to;
      }
      return apply(['share', 'access', to, ...access(sel)]);
    }, close),
    h('div', { class: 'gap' }, h('b', {}, 'Address'), h('div', { class: 'field' }, copyable(windows(f.name), 'Address for Windows')), h('div', { class: 'field' }, copyable(mac(f.name), 'Address for Mac and phones'))),
    conf.conf.can_bin && h('div', {}, h('label', { class: 'tick' }, bin, h('span', {}, 'Recycle bin', h('small', {}, h('br'), 'Deleted files wait 30 days in the folder “Recycle bin”.'))), empty),
    err, more, h('div', { class: 'acts' }, h('button', { type: 'button', class: 'btn small', onclick() {
      more.replaceChildren(h('div', { class: 'box danger' }, form(h('p', {}, 'Nobody will be able to open ', h('b', {}, f.name), ' any more. Its files stay on the disk: add a folder named ' + file + ' to get them back.'), 'Remove the folder',
        () => apply(['share', 'remove', f.name], [], 'Removed.'), close, true)));
      more.querySelector('button').focus();
    } }, 'Remove this folder'))];
}

// --- People ----------------------------------------------------------------------------------------------------------

function persons() {
  const own = shares().filter(f => f.editable).map(f => f.name);
  const level = (u, f) => shares().find(x => x.name === f)?.access[u] || 'none';
  const top = h('div', { class: 'item' });
  top.append(h('div', { class: 'row' }, h('span', {}, h('small', {}, 'Each person signs in to the folders with their own name and password.')),
    opener('add-person', 'Add a person', () => top, close => {
      const name = field('Name', { maxlength: 31, required: true }, 'Small letters and numbers');
      const pw = password('Password', 'new-password', 'At least 8 characters');
      const [sel, rows] = accessRows(own, () => 'none');
      return form([name, pw, own.length > 0 && h('b', {}, 'What can they open?'), rows], 'Add', () =>
        apply(['user', 'add', name.input.value.trim(), ...access(sel)], [pw.input.value], 'Added.'), close);
    }, 'btn main small')));
  return [h('h1', {}, 'People'), h('p', {}, 'Choose which folders each person can open.'),
    h('section', {}, top, people().map(u => {
      const item = h('div', { class: 'item' });
      const can = own.filter(f => level(u, f) !== 'none');
      item.append(h('div', { class: 'row' },
        h('span', {}, h('b', {}, u), u === me.user && ' (you)', h('small', {}, can.length ? 'Can open ' + and(can) : 'Cannot open any folder')),
        opener('person-' + u, 'Change', () => item, close => editPerson(u, own, level, close), 'btn small', 'Change ' + u)));
      return item;
    }))];
}

function editPerson(u, own, level, close) {
  const [sel, rows] = accessRows(own, f => level(u, f));
  const more = h('div');
  const buttons = h('div', { class: 'acts' }, u === me.user ? h('small', {}, 'Your password is under Settings.') : [
    h('button', { type: 'button', class: 'btn small', onclick() {
      const pw = password('New password for ' + u, 'new-password', 'At least 8 characters');
      more.replaceChildren(h('div', { class: 'gap' }, form(pw, 'Change the password', () => apply(['user', 'passwd', u], [pw.input.value], 'Password changed.'), close)));
      pw.input.focus();
    } }, 'New password'),
    h('button', { type: 'button', class: 'btn small', onclick() {
      more.replaceChildren(h('div', { class: 'box danger' }, form(h('p', {}, h('b', {}, u), ' will not be able to open any folder any more. No files are deleted.'), 'Remove ' + u,
        () => apply(['user', 'remove', u], [], 'Removed.'), close, true)));
      more.querySelector('button').focus();
    } }, 'Remove')]);
  return [
    own.length ? form([h('b', {}, 'What can ' + u + ' open?'), rows], 'Save', () => apply(['user', 'access', u, ...access(sel)]), close) : h('p', {}, 'There are no folders yet.'),
    h('div', { class: 'gap' }, buttons), more,
    h('p', { class: 'gap soft' }, 'Changes count from the next time ' + (u === me.user ? 'you connect.' : u + ' connects.'))];
}

// --- Settings ---------------------------------------------------------------------------------------------------------

function line(title, text, ...buttons) {
  const item = h('div', { class: 'item' });
  item.append(h('div', { class: 'row' }, h('span', {}, title, text && h('small', {}, text)), h('span', { class: 'with' }, buttons.map(b => typeof b === 'function' ? b(() => item) : b))));
  return item;
}

function settings() {
  const c = conf?.conf || {}, u = conf?.update || {};
  const age = c.built ? (conf.now - c.built) : null;
  const old = age > 100 * 86400;
  return [h('h1', {}, 'Settings'), h('p', {}, live ? 'The NAS has been on for ' + span(live.up) + '.' : ''),
    h('section', {}, h('h2', {}, 'Your login'),
      line(me.user, 'Opens this page and your folders',
        item => opener('passwd', 'Change password', item, close => {
          const a = password('Current password', 'current-password'), b = password('New password', 'new-password', 'At least 10 characters');
          return form([a, b], 'Change', async () => {
            if (b.input.value.length < 10) return 'Use a password with at least 10 characters.';
            return apply(['admin', 'passwd'], [a.input.value, b.input.value], 'Password changed.');
          }, close);
        }),
        h('button', { class: 'btn small', async onclick() { try { await ask('logout', {}); } catch { /* signed out anyway */ } signedOut(''); } }, 'Sign out'))),

    h('section', {}, h('h2', {}, 'Network'),
      line('Name', host(), item => opener('name', 'Change', item, close => {
        const f = field('Name of the NAS', { value: host(), maxlength: 15, required: true }, 'Afterwards the page is at the new address. Copies that are running stop.');
        return form(f, 'Change', async () => {
          const n = f.input.value.trim().toLowerCase();
          const r = await change(['name', n]);
          if (!r.ok) return r.text;
          moved(n);
        }, close);
      })),
      c.can_address && line('Address', c.network ? c.network[0].split('/')[0] + ', fixed' : me.address + ', chosen automatically', item => opener('address', 'Change', item, close => {
        const n = netFields(c.network);
        return form(n, 'Change', async () => {
          const r = await change(n.args());
          if (!r.ok) return r.text;
          n.fixed() ? moved(n.ip(), true) : moved(host());
        }, close);
      }))),

    h('section', {}, h('h2', {}, 'Updates'),
      line(c.version ? 'Version ' + c.version : 'Version unknown', [age != null && 'Made ' + span(Math.max(age, 3600)) + ' ago.', old && 'That is old, look for an update.', u.checked && !u.version && 'Nothing newer on ' + day(u.checked) + '.'].filter(Boolean).join(' '),
        c.can_update && h('button', { id: 'look', class: 'btn small', async onclick(e) { e.target.disabled = true; const r = await change(['updates', 'check']); if (!r.ok) { notice = r.text; frame(); } poll(); } }, 'Look for updates')),
      u.version ? line(h('b', {}, 'Version ' + u.version + ' is ready'), u.notes, item => opener('install', 'Install', item,
        sure('The NAS downloads the update, checks its signature and restarts by itself. If the new version does not start properly, the NAS goes back to this one.', 'Install and restart', () => apply(['updates', 'install']), false), 'btn main small')) : null,
      c.other_version && line('Version before', c.other_version, item => opener('undo', 'Go back', item, sure('The NAS restarts with version ' + c.other_version + '. Your files and settings stay.', 'Go back and restart', () => power(['updates', 'undo'], true), false)))),

    h('section', {}, h('h2', {}, 'Power'),
      line('Restart', null, item => opener('restart', 'Restart', item, sure('Copies that are running will stop.', 'Restart now', () => power(['power', 'restart'], true), false))),
      line('Shut down', null, item => opener('off', 'Shut down', item, sure('To start it again, press the power button on the NAS.', 'Shut down now', () => power(['power', 'off'], false), false))),
      c.can_rescue && line('QNAP system', 'Starts the original system one time. ' + QNAP_PAGE, item => opener('rescue', 'Start it', item, sure('The NAS restarts into the original QNAP system. This page and your folders are gone until the next restart. After that, featherNAS starts again.', 'Start the QNAP system', () => power(['rescue-once'], false), false))))];
}

function netFields(now) {
  const auto = h('input', { type: 'radio', name: 'net', checked: !now }), fix = h('input', { type: 'radio', name: 'net', checked: !!now });
  const [a, len] = (now ? now[0] : me.address + '/24').split('/');
  const guess = a.replace(/\d+$/, '1');
  const ip = field('Address', { value: a, inputmode: 'decimal' }), mask = field('Length of the network part', { value: len, inputmode: 'numeric', maxlength: 2 }, '24 at almost every home');
  const router = field('Router', { value: now ? now[1].replace(/^-$/, '') : guess, inputmode: 'decimal' }), dns = field('Name server', { value: now ? now[2].replace(/^-$/, '') : guess, inputmode: 'decimal' }, 'Usually the router');
  const more = h('div', {}, ip, mask, router, dns);
  const sync = () => { more.hidden = auto.checked; };
  auto.onchange = fix.onchange = sync;
  sync();
  const el = h('div', {}, h('label', { class: 'tick' }, auto, 'Automatic (recommended)'), h('label', { class: 'tick' }, fix, 'Fixed address'), more);
  const v = f => f.input.value.trim();
  el.fixed = () => fix.checked;
  el.ip = () => v(ip);
  el.args = () => fix.checked ? ['network', 'fixed', v(ip) + '/' + v(mask), v(router) || '-', v(dns) || '-'] : ['network', 'auto'];
  return el;
}

async function power(args, back) {
  const r = await change(args);
  if (!r.ok) return r.text;
  leaving(back ? 'The NAS restarts' : args[0] === 'rescue-once' ? 'The QNAP system starts' : 'The NAS shuts down',
    back ? 'This page comes back by itself.' : args[0] === 'rescue-once' ? 'Do not set anything up there: that would erase your disks. Your router shows its address. featherNAS is back after the next restart.' : 'You can close this page.', back);
}

function leaving(title, text, back) {
  quiet = true;
  setTitle(title);
  show(h('main', { class: 'screen narrow' }, h('h1', { tabindex: -1, id: 'top' }, title), h('p', {}, text)));
  document.getElementById('top').focus();
  if (!back) return;
  let away = false;
  const look = async () => {
    try {
      const r = await fetch('/api/hello', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
      if (r.ok && away) return location.reload();
    } catch { away = true; }
    setTimeout(look, 3000);
  };
  setTimeout(look, 3000);
}

// The NAS has a new name or address
function moved(to, trial) {
  quiet = true;
  const url = 'http://' + (/^[\d.]+$/.test(to) ? to : to + '.local') + '/';
  show(h('main', { class: 'screen narrow' }, h('h1', { tabindex: -1, id: 'top' }, 'The NAS has a new address'),
    h('p', {}, trial ? 'Open it now and sign in. If nobody does that within two minutes, the NAS goes back to its old address.' : 'It can take a minute until it works.'),
    h('p', {}, h('a', { href: url }, url))));
  document.getElementById('top').focus();
}

// --- Signing in --------------------------------------------------------------------------------------------------------

function signedOut(text = 'You were signed out. Sign in again.') {
  if (!me.user) return;
  me = { ...me, user: null, token: null };
  conf = live = last = null;
  login(text);
}

function login(text) {
  setTitle('Sign in');
  const name = field('Name', { name: 'username', autocomplete: 'username', maxlength: 31, required: true });
  const pw = password('Password', 'current-password');
  const f = form([name, pw], 'Sign in', async () => {
    try {
      const r = await ask('login', { name: name.input.value.trim(), password: pw.input.value });
      if (!r.ok) return r.text;
      start(r);
    } catch { return 'The NAS does not answer. Try again.'; }
  });
  show(h('main', { class: 'screen narrow' }, h('h1', {}, me.name || 'NAS', demo()), h('p', {}, text || 'Sign in to look after your NAS.'), f));
  name.input.focus();
}

// --- First start ----------------------------------------------------------------------------------------------------------

const STEPS = ['You', 'Name', 'Disks', 'First folder', 'Done'];
let step = 0;
// What was typed stays when going back or loading the page again. Never passwords.
const draft = (() => {
  let d = {};
  try { d = JSON.parse(sessionStorage.getItem('draft')) || {}; } catch { /* start empty */ }
  return new Proxy(d, { set(o, k, v) { o[k] = v; try { sessionStorage.setItem('draft', JSON.stringify(o)); } catch { /* only kept until reload */ } return true; } });
})();
const keep = (f, k) => { f.input.addEventListener('input', () => { draft[k] = f.input.value; }); return f; };

function wizard(to, ...kids) {
  step = to;
  tick = [];
  setTitle('Setup: ' + STEPS[to]);
  const reach = i => me.user && i > 0 && i < 4 && to < 4 && (i <= to || i <= (draft.reach || 0));
  show(h('div', { class: 'screen' }, demo() && h('p', { class: 'bar' }, demo()),
    h('ol', { class: 'steps', 'aria-label': 'Steps' }, STEPS.map((t, i) => h('li', {}, h('button', { type: 'button', 'aria-current': i === to && 'step', disabled: i !== to && !reach(i), onclick: () => go(i) }, i + 1 + ' ' + t)))),
    h('main', { class: 'step' }, kids)));
  draft.reach = Math.max(draft.reach || 0, to);
  document.querySelector('main h1')?.setAttribute('tabindex', -1);
  document.querySelector('main h1')?.focus();
}
const go = i => [stepYou, stepName, stepDisks, stepFolder, stepDone][i]();
const foot = (back, next, action) => h('div', { class: 'foot' }, back != null ? h('button', { type: 'button', class: 'btn', onclick: () => go(back) }, 'Back') : h('span'), next && h('button', { type: action ? 'button' : 'submit', class: 'btn main', onclick: action }, next));
// A step is one form with Back and Next at the bottom
function stepForm(kids, back, next, go) {
  const err = alertLine();
  const bar = foot(back, next);
  const f = h('form', { class: 'step', onsubmit: async e => {
    e.preventDefault();
    if (bar.lastChild.disabled) return;
    bar.lastChild.disabled = true;
    err.textContent = '';
    const t = await go();
    bar.lastChild.disabled = false;
    if (t) err.textContent = t;
  } }, kids, err, bar);
  return f;
}

function stepYou() {
  const name = keep(field('Name', { value: draft.name || '', name: 'username', autocomplete: 'username', maxlength: 31, required: true }, 'Small letters and numbers'), 'name');
  const pw = password('Password', 'new-password', 'At least 10 characters');
  let id = '', code = null, button = 'waiting', sent = false, timer2 = 0, waiting = null;

  const claim = async () => {
    const r = await ask('claim', { name: name.input.value.trim(), password: pw.input.value, id, code: code ? code.input.value : '' });
    if (!r.ok) return r.text;
    clearTimeout(timer2);
    draft.name = name.input.value.trim();
    start(r);
  };
  const listen = async () => {
    clearTimeout(timer2);
    if (step !== 0 || me.user) return;
    try {
      const r = await ask('button', { id });
      if (r.ok) { id = r.id; button = r.button; }
      if (waiting && button === 'yours' && !sent) { sent = true; const t = await claim(); if (t) { sent = false; waiting(t); } }
      else if (waiting) waiting(button === 'crowded' ? 'Another device has this page open too, or had it open a moment ago. Close it there, wait five minutes and press the button again, or use the setup code.' : '');
    } catch { waiting?.('The NAS does not answer. Wait with the button.'); }
    timer2 = setTimeout(listen, 2000);
  };
  // Say that we are here from the start, so that an early press of the button counts too
  listen();
  // And say when we go, so that this device does not count as a second one afterwards
  onpagehide = () => { if (id && !me.user) navigator.sendBeacon('/api/button', new URLSearchParams({ id, bye: 1 })); };

  const prove = () => {
    const err = alertLine();
    waiting = t => { if (err.textContent !== t) err.textContent = t; };
    const withCode = h('div');
    const box = h('div', { class: 'step' }, h('h1', { tabindex: -1 }, 'Press the button on the NAS'),
      h('p', {}, 'This shows that the NAS is yours and not somebody else’s on the network.'),
      h('div', { class: 'press' }, s('svg', { width: 64, height: 84, viewBox: '0 0 64 84', 'aria-hidden': 'true' },
        s('rect', { x: 2, y: 2, width: 60, height: 80, rx: 6, fill: 'none', stroke: 'var(--edge)', 'stroke-width': 2 }),
        s('rect', { x: 20, y: 10, width: 16, height: 64, rx: 2, fill: 'var(--fill)', stroke: 'var(--edge)' }), s('rect', { x: 40, y: 10, width: 16, height: 64, rx: 2, fill: 'var(--fill)', stroke: 'var(--edge)' }),
        s('circle', { cx: 11, cy: 62, r: 5, fill: 'var(--main)' })),
      h('div', {}, h('b', {}, 'The copy button on the front, at the USB port'), h('br'), h('span', { class: 'soft' }, 'Then this goes on by itself.'))),
      err, withCode,
      h('div', { class: 'foot' }, h('button', { type: 'button', class: 'btn', onclick() { waiting = null; draw(); } }, 'Back'),
        h('button', { type: 'button', class: 'link', onclick(e) {
          e.target.remove();
          code = field('Setup code', { maxlength: 24, required: true }, 'On the NAS, run: feather-ctl admin code');
          withCode.append(form(code, 'Go on', async () => { try { return await claim(); } catch { return 'The NAS does not answer. Try again.'; } }));
          code.input.focus();
        } }, 'Use a setup code instead')));
    document.querySelector('main').replaceChildren(box);
    box.querySelector('h1').focus();
    if (button === 'yours') listen();
  };
  const draw = () => wizard(0, stepForm([h('h1', {}, 'Create your login'), h('p', {}, 'This person can change everything on the NAS.'), name, pw], null, 'Next', async () => {
    if (!/^[a-z][a-z0-9_-]*$/.test(name.input.value.trim())) return 'Use small letters a to z, numbers, - and _ in the name, and start with a letter.';
    if (pw.input.value.length < 10) return 'Use a password with at least 10 characters.';
    prove();
  }));
  draw();
}

function stepName() {
  const c = conf?.conf || {};
  const name = keep(field('Name', { value: draft.host || (c.name === 'feathernas' ? 'nas' : c.name) || 'nas', maxlength: 15, required: true }), 'host');
  const shown = h('p', { class: 'soft' });
  const sync = () => { shown.textContent = 'Later you open it with http://' + (name.input.value.trim().toLowerCase() || 'nas') + '.local'; };
  name.input.addEventListener('input', sync);
  sync();
  const cable = h('span'), sub = h('small');
  const net = netFields(c.network);
  wizard(1, stepForm([h('h1', {}, 'Name your NAS'), h('p', {}, 'You open it by this name from any device at home.'), name, shown,
    h('div', { class: 'row slim' }, h('span', {}, 'Network cable', sub), cable),
    c.can_address && h('details', {}, h('summary', {}, 'Advanced'), net)], null, 'Next', async () => {
    let r = await change(['name', name.input.value.trim().toLowerCase()]);
    if (r.ok && c.can_address) r = await change(net.args());
    if (!r.ok) return r.text;
    draft.fixed = net.fixed() ? net.ip() : '';
    await refresh();
    stepDisks();
  }));
  tick.push(() => {
    const n = live?.net;
    cable.replaceChildren(n?.link === 0 ? state('bad', 'Not connected') : state('good', n?.speed ? (n.speed >= 1000 ? 'Connected, 1 Gbit/s' : 'Slow: ' + n.speed + ' Mbit/s') : 'Connected'));
    sub.textContent = net.fixed() ? 'Fixed address' : 'Address chosen automatically';
  });
  tick[tick.length - 1]();
}

const usable = b => b * .983;

let look = 0;
function stepDisks(looked) {
  const mine = ++look;
  const scan = conf?.scan || {};
  const found = (scan.disks || []).filter(d => d.bay);
  const title = t => h('h1', {}, t);
  const again = h('button', { type: 'button', class: 'btn', async onclick() { again.disabled = true; await change(['disks', 'scan']); await refresh(); stepDisks(true); } }, 'Look again');
  const failed = live?.job?.name === 'disks' && live.job.state === 'failed' && store.get('seen') !== live.job.at && live.job;

  if (live?.job?.name === 'disks' && live.job.state === 'run') return working();
  if (scan.data === 'ok' || scan.data === 'degraded') {
    return wizard(2, title('Your disks are ready'), h('p', {}, layoutName(scan) + (live?.volumes.length ? ' ' + space(live.volumes.reduce((a, v) => a + v[1], 0)) + ' of space.' : '')), foot(1, 'Next', () => stepFolder()));
  }
  // Each time this step opens: the NAS may have looked before a disk was there
  const lookAgain = async () => {
    if (step !== 2 || mine !== look) return;
    await change(['disks', 'scan']);
    await refresh();
    if (step !== 2 || mine !== look) return;
    const now = conf?.scan || {};
    // Draw again only when there is something new to say
    if (looked && now.looking && (now.disks || []).filter(d => d.bay).length === found.length) setTimeout(lookAgain, 3000);
    else stepDisks(true);
  };
  if (!looked) {
    wizard(2, title('Looking at the disks…'), h('p', {}, 'They may have to wake up first.'), foot(1));
    return lookAgain();
  }
  // One disk can take much longer to start than the other. Nothing is offered before the NAS knows what is there
  if (scan.looking) {
    wizard(2, title('Looking for disks…'), h('p', {}, (found.length ? 'One disk is ready. ' : '') + 'A disk can need up to a minute to get going.'),
      h('p', { class: 'soft' }, 'If this takes longer than two minutes, pull out the disk that does not start.'), foot(1));
    return setTimeout(lookAgain, 3000);
  }
  if (!found.length) return wizard(2, title('No disks found'), h('p', {}, 'Push a disk into the NAS until it clicks, wait a moment and look again.'), h('div', {}, again), foot(1));

  const earlier = found.find(d => d.state === 'feather' && d.detail);
  const why = failed && h('p', { class: 'error', role: 'alert' }, failed.text);
  if (earlier && !draft.erase) {
    return wizard(2, title('These disks already have your files'), h('p', {}, 'They were used with featherNAS before. You can go on with everything that is on them.'), why,
      h('div', { class: 'acts' }, h('button', { type: 'button', class: 'btn main', async onclick(e) {
        e.target.disabled = true;
        const r = await change(['disks', 'adopt', earlier.detail]);
        if (!r.ok) { e.target.disabled = false; return announce(r.text); }
        await poll();
        working();
      } }, 'Keep my files'), h('button', { type: 'button', class: 'btn', onclick() { draft.erase = 1; stepDisks(true); } }, 'Erase them and start over')), foot(1));
  }

  const [a, b] = found, min = b && Math.min(a.bytes, b.bytes);
  const has = m => (scan.modes || []).includes(m);
  const options = (b ? [
    has('mirror') && ['safe', 'Safe', 'Mirror, RAID 1', space(usable(min)), 'Everything is saved twice. One disk can die and you lose nothing.'],
    has('stripe') && ['big', 'Big', 'RAID 0', space(usable(a.bytes + b.bytes)), 'All the space. If one disk dies, you lose everything.'],
    has('separate') && ['separate', 'Separate', 'No RAID', a.bytes === b.bytes ? '2 × ' + space(usable(a.bytes)) : space(usable(a.bytes)) + ' + ' + space(usable(b.bytes)), 'Two independent disks. If one dies, you lose what was on it.'],
  ] : [has('single') && ['single', 'One disk', 'No RAID', space(usable(a.bytes)), 'If it dies, you lose everything on it. You can add a second disk later for safety.']]).filter(Boolean);
  if (!options.length) return wizard(2, title('The disks cannot be used yet'), h('p', {}, 'This system has no way to set them up.'), h('div', {}, again), foot(1));

  const same = b && a.bytes === b.bytes;
  const brand = [...new Set(found.map(d => /^ST\d/.test(d.model) ? 'Seagate' : /^WD/.test(d.model) ? 'WD' : /^TOSHIBA|^HDW/.test(d.model) ? 'Toshiba' : ''))];
  const what = !b ? 'One ' + label(a.bytes) + ' disk found.' : same ? 'Two ' + label(a.bytes) + (brand.length === 1 && brand[0] ? ' ' + brand[0] : '') + ' disks found.' : 'Two disks found: ' + label(a.bytes) + ' and ' + label(b.bytes) + '.';
  const feel = inside().map(health);
  const well = feel.length && feel.every(x => x[0] === 'good') ? (b ? ' Both are healthy.' : ' It is healthy.') : '';
  const ill = inside().filter(d => ['warn', 'bad'].includes(health(d)[0]));
  const others = (conf?.disks || []).filter(d => !d.bay);
  const mode = options.some(o => o[0] === draft.mode) ? draft.mode : options[0][0];
  const choices = h('fieldset', { class: 'choices' }, h('legend', { class: 'sr' }, 'How the disks work'), options.map(([k, name, tech, size, text], n) =>
    h('label', { class: 'choice' }, h('input', { type: 'radio', name: 'mode', value: k, checked: k === mode, onchange: () => { draft.mode = k; } }),
      n === 0 && b && h('span', { class: 'pick' }, 'Recommended'), h('b', {}, name), h('small', {}, tech), h('strong', {}, size), h('small', {}, text))));
  wizard(2, stepForm([title(b ? 'How should your 2 disks work?' : 'Use this disk?'), h('p', {}, what + well), choices,
    ill.map(d => h('p', { class: 'note' }, icon('warn', 18), h('span', {}, bayName(d) + ': ' + health(d)[1].toLowerCase() + '. Better use another one.'))),
    h('p', { class: 'note' }, icon('warn', 18), h('span', {}, 'Everything on ' + (b ? 'both disks' : 'the disk') + ' will be erased. You type ', h('b', {}, 'ERASE'), ' first.')),
    others.length > 0 && h('p', { class: 'soft gap' }, 'The ' + (others[0].usb ? 'USB' : 'external') + ' disk is left alone. A loose cable would break an array.'), why],
  1, 'Next', async () => {
    const m = choices.querySelector('input:checked').value;
    draft.mode = m;
    wizard(2, title('Erase and set up'), h('div', { class: 'box danger' }, eraser(m, found.slice(0, 2).map(d => d.dev), () => stepDisks(true), async () => { store.set('seen', 0); await poll(); working(); })));
  }));
}
const layoutName = scan => ({ mirror: 'Safe: both disks hold the same files.', stripe: 'Big: both disks work as one.', separate: 'Separate: each disk works on its own.', single: 'One disk.' }[scan.mode] || '');

function working() {
  const text = h('b', {}, 'Setting up the disks');
  wizard(2, h('h1', {}, 'One moment'), h('p', {}, text, '. This takes up to two minutes. Leave the NAS switched on.'), h('div', { class: 'meter wait', role: 'progressbar', 'aria-label': 'Setting up' }, h('i')));
  let done = false;
  tick.push(async () => {
    const j = live?.job;
    if (done || !j || j.name !== 'disks') return;
    if (j.state === 'run') { text.textContent = j.text; return; }
    done = true;
    await refresh();
    if (step !== 2) return;
    j.state === 'done' ? stepFolder() : stepDisks(true);
  });
}

function stepFolder() {
  if (shares().length) return finish(shares()[0].name);
  const name = keep(field('Folder name', { value: draft.folder ?? 'Photos', maxlength: 32, required: true, autocapitalize: 'words' }), 'folder');
  const own = levels('write', 'Access for ' + me.user);
  const added = h('div'), extra = [];
  const more = h('button', { type: 'button', class: 'link', onclick() {
    const n = field('Name', { maxlength: 31, required: true }, 'Small letters and numbers'), p = password('Password', 'new-password', 'At least 8 characters'), l = levels('write', 'Access');
    const x = { n, p, l };
    extra.push(x);
    const box = h('div', { class: 'box' }, n, p, h('label', { class: 'field' }, h('span', {}, 'Access'), l), h('button', { type: 'button', class: 'btn small', onclick() { extra.splice(extra.indexOf(x), 1); box.remove(); more.focus(); } }, 'Leave out'));
    added.append(box);
    n.input.focus();
  } }, 'Add another person');
  wizard(3, stepForm([h('h1', {}, 'Make your first folder'), h('p', {}, 'You can add more folders and people later.'), name,
    h('div', { class: 'row slim' }, h('span', {}, me.user), own), added, h('div', {}, more)], 2, 'Finish', async () => {
    const who = [me.user + '=' + own.value];
    for (const x of [...extra]) {
      const n = x.n.input.value.trim();
      if (!people().includes(n)) {
        const r = await change(['user', 'add', n], x.p.input.value);
        if (!r.ok) return n + ': ' + r.text;
        await refresh();
      }
      who.push(n + '=' + x.l.value);
    }
    const r = await change(['share', 'add', name.input.value.trim(), ...who.filter(w => people().includes(w.split('=')[0]))]);
    if (!r.ok) return r.text;
    return finish(name.input.value.trim());
  }));
}

async function finish(folder) {
  const r = await change(['setup', 'finish']);
  if (!r.ok) { if (step === 3) return r.text; return wizard(3, h('h1', {}, 'Almost done'), h('p', { class: 'error', role: 'alert' }, r.text), foot(2, 'Try again', () => finish(folder))); }
  draft.done = folder;
  await refresh();
  stepDone();
}

function stepDone() {
  const f = draft.done, ip = draft.fixed || (/^[\d.]+$/.test(me.address) ? me.address : '');
  const byNumber = /^[\d.]+$|^localhost$/.test(location.hostname) && !draft.fixed;
  const to = byNumber ? '/' : 'http://' + (draft.fixed || host() + '.local') + '/';
  const way = (t, text, ...rest) => h('section', {}, h('h2', {}, t), h('p', { class: 'soft' }, text), h('div', { class: 'field' }, rest));
  wizard(4, h('h1', {}, 'Your NAS is ready'), h('p', {}, 'Sign in to the folder as ' + me.user + ', with the password you just chose.'),
    h('div', {}, way('Windows', 'Paste this into the address bar of the Explorer.', copyable(windows(f), 'Address for Windows')),
      way('Mac', 'In the Finder, choose Go, then Connect to Server.', copyable(mac(f), 'Address for Mac')),
      way('iPhone and Android', 'iPhone: in Files, tap the three dots, then Connect to Server. Android: use a file app that can open SMB.', copyable('smb://' + (ip || host() + '.local'), 'Address for phones'))),
    h('p', { class: 'note' }, icon('warn', 18), h('span', {}, QNAP_PAGE)),
    draft.fixed && h('p', { class: 'note' }, icon('warn', 18), h('span', {}, 'The NAS now changes to ' + draft.fixed + '. Open its home page within two minutes, else it goes back to an automatic address.')),
    h('div', { class: 'foot' }, h('span'), h('a', { class: 'btn main', href: to, onclick: e => {
      try { sessionStorage.removeItem('draft'); } catch { /* nothing kept */ }
      if (to === '/') { e.preventDefault(); me.phase = 'ready'; location.hash = ''; frame(); poll(); }
    } }, 'Open home page')));
}

// --- Start -------------------------------------------------------------------------------------------------------------------

async function start(answer) {
  try {
    me = answer || await ask('hello');
  } catch {
    show(h('main', { class: 'screen narrow' }, h('h1', {}, 'The NAS does not answer'), h('p', {}, 'Trying again…')));
    return setTimeout(start, 3000);
  }
  if (me.phase === 'starting') {
    show(h('main', { class: 'screen narrow' }, h('h1', {}, 'The NAS is starting'), h('p', {}, 'One moment…')));
    return setTimeout(start, 2000);
  }
  if (me.phase === 'claim') return stepYou();
  if (!me.user) return login();
  quiet = false;
  live = last = conf = null;
  try { [live, conf] = await Promise.all([ask('live'), ask('state')]); } catch { return setTimeout(start, 2000); }
  if (me.phase === 'ready') frame();
  // Go on where the last visit stopped. What is already done says where that is
  else if (shares().length) stepFolder();
  else if (['ok', 'degraded'].includes(conf.scan?.data)) stepFolder();
  else if (draft.reach >= 2) stepDisks();
  else stepName();
  poll();
}
start();
