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
const fill = (el, ...kids) => { el.replaceChildren(); return put(el, null, kids); };
const wide = q => matchMedia(q).matches;

// Signs with a meaning: always with a word next to them, never only a colour
const MARKS = { good: 'M4.5 8.2l2.4 2.4 4.6-5', bad: 'M8 4v5M8 11v1.4', off: 'M5 8h6', warn: 'M8 5.8v4.1M8 11.6v1.3', info: 'M8 7v5M8 3.8v1.4' };
const TONES = { good: 'good', bad: 'bad', off: 'edge', warn: 'warn', info: 'up' };
function icon(kind, size = '1.1rem') {
  const paint = 'fill:var(--' + TONES[kind] + ')';
  const shape = kind === 'warn' ? s('path', { d: 'M8 .9L15.6 15H.4z' }) : s('circle', { cx: 8, cy: 8, r: 8 });
  shape.style.cssText = paint;
  const mark = s('path', { d: MARKS[kind], fill: 'none', 'stroke-width': 1.8 });
  mark.style.stroke = 'var(--card)';
  const el = s('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, shape, mark);
  el.style.width = el.style.height = size;
  return el;
}
const state = (kind, text) => h('span', { class: 'state' }, icon(kind), text);

// Line drawings on a grid of 20
const LINES = {
  home: 'M3 9.2L10 3.3l7 5.9M5 7.8v8.7h10V7.8M8.5 16.5v-4.5h3v4.5',
  disks: 'M4.5 3h11A1.5 1.5 0 0 1 17 4.5v11a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 15.5v-11A1.5 1.5 0 0 1 4.5 3zM3 12h14M13.5 14.5h.01',
  folders: 'M2.5 15V5A1.5 1.5 0 0 1 4 3.5h3.5l2 2.5H16A1.5 1.5 0 0 1 17.5 7.5V15a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 15z',
  people: 'M10 9.5a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3.8 16.5c.4-3 2.7-4.5 6.2-4.5s5.8 1.5 6.2 4.5',
  settings: 'M3 6h7M14 6h3M3 14h3M10 14h7M12 8a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM8 16a2 2 0 1 0 0-4 2 2 0 0 0 0 4z',
  close: 'M5 5l10 10M15 5L5 15',
  next: 'M7.5 4.5l5.5 5.5-5.5 5.5',
  up: 'M4.5 12.5l5.5-5.5 5.5 5.5',
  more: 'M10 4.5h.01M10 10h.01M10 15.5h.01',
  file: 'M5 2.7h6.5L15 6.2v11.1H5zM11.3 2.9v3.5H15',
  bin: 'M4 5.5h12M8 5.5v-2h4v2M5.5 5.5l.8 11h7.4l.8-11M8.5 8.5l.3 5M11.5 8.5l-.3 5',
  down: 'M4.5 7.5l5.5 5.5 5.5-5.5',
  check: 'M4 10.5l4 4 8-9',
  copy: 'M7.5 7.5h9v9h-9zM12.5 7.5v-4h-9v9h4',
  link: 'M8.5 11.5a3 3 0 0 0 4.2 0l2.6-2.6a3 3 0 0 0-4.2-4.2L10 5.8M11.5 8.5a3 3 0 0 0-4.2 0l-2.6 2.6a3 3 0 0 0 4.2 4.2L10 14.2',
  downloads: 'M10 3v9.5M6 8.8l4 4 4-4M3.5 14v1.5A1.5 1.5 0 0 0 5 17h10a1.5 1.5 0 0 0 1.5-1.5V14',
  find: 'M9 15a6 6 0 1 0 0-12 6 6 0 0 0 0 12zM13.3 13.3L17 17',
  shield: 'M10 2.8l6 2.2v4.5c0 3.7-2.5 6.3-6 7.7-3.5-1.4-6-4-6-7.7V5zM7.3 10l2 2 3.5-3.8',
  trend: 'M3 13.5l4.2-4.2 3 3L17 5.5M12.8 5.5H17v4.2',
  both: 'M6.5 8L10 4.5 13.5 8M6.5 12l3.5 3.5 3.5-3.5',
  key: 'M12.5 11a4 4 0 1 0-3.8-2.8L3.5 13.4v3.1h3v-2h2v-2l1.2-1.2a4 4 0 0 0 2.8-.3zM13.5 6.5h.01',
  leave: 'M8 3.5H5A1.5 1.5 0 0 0 3.5 5v10A1.5 1.5 0 0 0 5 16.5h3M13 13.5l3.5-3.5L13 6.5M16.5 10H8',
  colours: 'M10 3.5a6.5 6.5 0 0 0 0 13c1.5 0 1.5-1.2 1-2-.6-1 .2-2 1.3-2H14c1.5 0 2.5-1 2.5-2.5 0-3.7-3-6.5-6.5-6.5zM7 8.5h.01M10 6.5h.01M13 8.5h.01',
  tag: 'M3.5 4.5a1 1 0 0 1 1-1h5.2l7 7-6.2 6.2-7-7zM7 7h.01',
  globe: 'M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM3 10h14M10 3c2 2 2.8 4.5 2.8 7S12 15 10 17c-2-2-2.8-4.5-2.8-7S8 5 10 3z',
  newer: 'M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM10 13.5V7M7.2 9.5L10 6.7l2.8 2.8',
  before: 'M4.2 11.5A6 6 0 1 0 5.5 6L3.5 8M3.5 4v4h4M10 7v3.3l2.3 1.3',
  power: 'M10 3v6.5M6.2 5.6a6 6 0 1 0 7.6 0',
  nas: 'M5 3.5h10a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-11a1 1 0 0 1 1-1zM8 3.5v13M12 3.5v13',
  plus: 'M10 4.5v11M4.5 10h11',
  send: 'M10 16V4.5M5.5 9L10 4.5 14.5 9',
  Video: 'M4.5 4h11A1.5 1.5 0 0 1 17 5.5v9a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5v-9A1.5 1.5 0 0 1 4.5 4zM8.5 7.5v5l4-2.5z',
  Picture: 'M4.5 4h11A1.5 1.5 0 0 1 17 5.5v9a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5v-9A1.5 1.5 0 0 1 4.5 4zM3.5 14l4-4 3.5 3.5 2-2 3.5 3.5M13 8h.01',
  Music: 'M7.5 14.5V5l8-1.5V13M7.5 14.5a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM15.5 13a2 2 0 1 1-4 0 2 2 0 0 1 4 0z',
  read: 'M2.5 10S5 5 10 5s7.5 5 7.5 5-2.5 5-7.5 5-7.5-5-7.5-5zM10 12a2 2 0 1 0 0-4 2 2 0 0 0 0 4z',
  write: 'M4 16l.8-3.2L13 4.6a1.7 1.7 0 0 1 2.4 2.4L7.2 15.2zM11.5 6l2.5 2.5',
  none: 'M7 10h6',
  usb: 'M10 17V3.5M7.5 6L10 3.5 12.5 6M10 13.5l-4-2V9M10 11.5l4-2V7',
};
const pic = (name, cls = '') => s('svg', { class: 'pic ' + cls, viewBox: '0 0 20 20', 'aria-hidden': 'true' }, s('path', { d: LINES[name] }));

const num = (n, d) => n.toLocaleString('en', { maximumFractionDigits: d });
// Disks are sold in units of 1000, but Windows counts free space in units of 1024. Follow both, so
// that the numbers match the label on the disk and the window in Explorer.
function units(b, step, fine) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (b >= step * 0.9995 && i < 4) { b /= step; i++; }
  return num(b, (i > 3 && b < 100) || (fine && i > 1 && b < 10) ? 1 : 0) + '\u00a0' + u[i];
}
const label = b => units(b, 1000);
const space = b => units(b, 1024);
const bytes = b => units(b, 1024, true);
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
// The kernel's guess jumps up and down. Follow it only when it is really different
let guess = 0;
function left(min) {
  if (Math.abs(min - guess) > guess * .06) guess = min;
  const m = guess < 10 ? guess : Math.round(guess / 5) * 5;
  return (m < 55 ? many(Math.max(1, m), 'minute') : many(Math.round(guess / 60), 'hour')) + ' left';
}
const day = t => new Date(t * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' });
// A release has a name, a test version only its number. The number begins with the day it was built
const built = v => { const [y, m, d] = v.split('.'); return 'built ' + day(new Date(y, m - 1, d) / 1000); };
const called = x => x.release ? x.release + ', ' + built(x.version) : 'Test version ' + x.version;
const and = a => a.length < 2 ? a.join('') : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];

const store = {
  now: {},
  get(k) { try { return store.now[k] ?? JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  // A private window keeps nothing
  set(k, v) { store.now[k] = v; try { localStorage.setItem(k, JSON.stringify(v)); } catch { } },
};

// --- Talking to the NAS ----------------------------------------------------------------------------

// answer of /api/hello
let me = {};
let live = null, last = null, conf = null;
class Gone extends Error {}
const SILENT = 'The NAS does not answer. Try again.';

// Somebody has signed in again in another tab: the cookie of the browser is a new one, and the token of this page counts no more
async function renew(used) {
  let now;
  try { now = await (await fetch('/api/hello', { cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout(12000) })).json(); } catch { throw new Gone(); }
  if (me.user && now.user === me.user) me.token = now.token;
  return me.token !== used;
}

async function ask(path, data, again) {
  const used = me.token, o = { cache: 'no-store', credentials: 'same-origin' };
  // A NAS without power or network does not even say no. Nobody should look at old numbers for minutes
  if (!data) o.signal = AbortSignal.timeout(12000);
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
  if (r.status === 403 && used && data && !again && await renew(used)) return ask(path, data, true);
  return j;
}

// One change. `args` are the words of a feather-ctl command, `secrets` are passwords.
async function change(args, ...secrets) {
  try {
    return await ask('do', [...args.map(a => ['a', a]), ...secrets.map(x => ['s', x])]);
  } catch {
    // Who was signed out just now sees the login already, and the NAS does answer. `lost`: it may have done it all the same
    return { ok: false, lost: true, text: me.user ? SILENT : SIGN_IN };
  }
}

// --- Parts: buttons -----------------------------------------------------------------------------------

// One press, one run. If the answer takes a moment, the button shows that it works
async function press(b, go) {
  if (b.busy) return;
  b.busy = true;
  const t = setTimeout(() => b.setAttribute('aria-busy', 'true'), 150);
  try { return await go(b); } finally {
    clearTimeout(t);
    b.busy = false;
    b.removeAttribute('aria-busy');
    b.sync?.();
  }
}
const button = (text, go, cls = '', props) => {
  // Safari does not give a pressed button the focus, so it could not come back later
  const b = h('button', { type: 'button', class: 'btn ' + cls, onclick: () => { b.focus({ preventScroll: true }); press(b, go); }, ...props }, text);
  return b;
};

async function copy(text, near) {
  if (window.isSecureContext) try { await navigator.clipboard.writeText(text); return true; } catch { }
  // The modern way needs HTTPS, this one works everywhere
  const t = h('textarea', { class: 'sr', readonly: true, value: text });
  near.after(t);
  t.select();
  t.setSelectionRange(0, 999);
  const ok = document.execCommand('copy');
  t.remove();
  near.focus();
  return ok;
}
// The same without words, for an address that stands beside it already
function copySign(text, id, name = 'Copy ' + text) {
  let t;
  const b = button(pic('copy'), async () => {
    const ok = await copy(text, b);
    if (!ok) return say('Copying did not work. This was meant: ' + text, 'warn', true);
    speak('Copied');
    b.classList.add('done');
    fill(b, pic('check'));
    clearTimeout(t);
    t = setTimeout(() => { b.classList.remove('done'); fill(b, pic('copy')); }, 1500);
  }, 'sign', { id, 'aria-label': name });
  return b;
}
const addr = text => h('div', { class: 'addr' }, h('code', {}, text), copySign(text));

// --- Parts: messages and progress ----------------------------------------------------------------------

const toasts = h('div', { id: 'toasts', popover: 'manual' }), voice = h('div', { class: 'sr', role: 'status' });
document.body.append(toasts, voice);
let voiced = 0;
function speak(text) {
  voice.textContent = '';
  clearTimeout(voiced);
  // Whoever reads the page later must not find old news at its end
  voiced = setTimeout(() => { voice.textContent = text; voiced = setTimeout(() => { voice.textContent = ''; }, 10000); }, 50);
}
// A short message at the bottom. Good news goes away by itself, the rest stays until it is closed
// `act` is [text, what it does, for how many seconds], for example to undo what was just done. `more` is a small line below
function say(text, kind = 'good', stay = kind !== 'good', act, more) {
  const el = h('div', { class: 'toast' }, icon(kind), h('div', {}, more ? [h('b', {}, text), h('small', {}, more)] : text), act && button(act[0], () => { el.remove(); act[1](); }, 'quiet'), !(more && act) && closer(() => el.remove()));
  const go = () => { el.matches(':hover,:focus-within') ? setTimeout(go, 1000) : el.remove(); };
  // Only one piece of good news at a time, and nothing twice
  [...toasts.children].forEach(t => { if ((!stay && t.classList.contains('brief')) || t.textContent === text) t.remove(); });
  el.classList.toggle('brief', !stay);
  el.classList.toggle('long', !!act && text.length > 55);
  el.classList.toggle('acts', !!act);
  overAll(el);
  speak(more ? text + '. ' + more : text);
  if (!stay) setTimeout(go, act ? (act[2] || 12) * 1000 : 3500);
  return el;
}
// Also visible over a window that is still open
function overAll(el) {
  toasts.append(el);
  if (!toasts.showPopover) return;
  if (toasts.matches(':popover-open')) toasts.hidePopover();
  toasts.showPopover();
}
// The words for a button that is only a sign, and the whole of a name that is cut off: under the mouse after a moment, and at
// once when the keyboard comes there. Screen readers know them already
const hint = h('div', { id: 'hint', popover: 'manual', 'aria-hidden': 'true' });
document.body.append(hint);
let hinted = null, hintAt = 0;
function hintFor(at, wait) {
  const el = at?.closest?.('button, .file b, .file small, code, .cut');
  if (el === hinted) return;
  clearTimeout(hintAt);
  if (hint.matches(':popover-open')) hint.hidePopover();
  hinted = el;
  const text = !el ? '' : el.scrollWidth > el.clientWidth + 1 && !el.matches('button') ? el.textContent : el.textContent.trim() ? '' : el.getAttribute('aria-label');
  if (text) hintAt = setTimeout(() => {
    if (!el.isConnected || !hint.showPopover) return;
    hint.textContent = text;
    hint.showPopover();
    const r = el.getBoundingClientRect(), w = hint.offsetWidth, high = hint.offsetHeight + 6;
    hint.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.left + (el.matches('button') ? (r.width - w) / 2 : 0))) + 'px';
    hint.style.top = (r.top > high + 4 ? r.top - high : r.bottom + 6) + 'px';
  }, wait);
}
addEventListener('pointerover', e => { if (e.pointerType === 'mouse') hintFor(e.target, 500); });
addEventListener('focusin', e => { if (e.target.matches(':focus-visible')) hintFor(e.target, 0); });
for (const over of ['pointerdown', 'keydown', 'scroll', 'focusout', 'blur']) addEventListener(over, () => hintFor(null), true);

const closer = go => button(pic('close'), go, 'quiet round', { 'aria-label': 'Close' });

function meter(what) {
  const i = h('i'), el = h('div', { class: 'meter', role: 'progressbar', 'aria-label': what, 'aria-valuemin': 0, 'aria-valuemax': 100 }, i);
  el.set = p => {
    el.classList.toggle('wait', p == null);
    i.style.width = p == null ? '' : p + '%';
    p == null ? el.removeAttribute('aria-valuenow') : el.setAttribute('aria-valuenow', Math.round(p));
    return el;
  };
  return el;
}
const empty = (kind, title, text, action, small) => h('div', { class: 'card empty' + (small ? '' : ' all') }, pic(kind), h('b', {}, title), text, action && h('div', {}, action));

// --- Parts: fields and forms ------------------------------------------------------------------------------

let ids = 0;
// `wrong` looks at the text and returns what is wrong with it, or nothing
function field(text, props, hint, wrong) {
  const id = 'f' + ++ids;
  const input = h('input', { id, autocapitalize: 'none', spellcheck: 'false', autocomplete: 'off', 'aria-describedby': id + 'h', ...props });
  const note = h('small', { id: id + 'h' }, hint);
  const el = h('div', { class: 'field' }, h('label', { for: id }, text), h('div', { class: 'input' }, input), note);
  el.input = input;
  el.text = () => input.value.trim();
  const mark = bad => {
    note.textContent = bad || hint || '';
    note.className = bad ? 'error' : '';
    bad ? input.setAttribute('aria-invalid', 'true') : input.removeAttribute('aria-invalid');
    return !bad;
  };
  el.check = () => mark(input.value ? wrong?.(input.value) : input.required && 'Fill this in.');
  input.addEventListener('input', () => { if (input.hasAttribute('aria-invalid')) mark(); });
  return el;
}

// `least` is given for a new one. The browser must not cut that off after 64 characters without a word: over the network, the
// whole of it would be wrong then. The NAS counts bytes, and a letter of another alphabet has two or more
function password(text, auto, least) {
  const f = field(text, { type: 'password', autocomplete: auto, maxlength: least ? null : 64, required: true }, least && 'At least ' + least + ' characters',
    v => least && ([...v].length < least ? 'Too short. Use at least ' + least + ' characters.' : new TextEncoder().encode(v).length > 64 && 'Too long. Use at most 64 letters from A to Z.'));
  const eye = button(pic('read'), () => {
    const show = f.input.type === 'password';
    f.input.type = show ? 'text' : 'password';
    eye.setAttribute('aria-pressed', show);
  }, 'sign', { 'aria-pressed': 'false', 'aria-label': 'Show the password' });
  f.input.after(eye);
  return f;
}
// Tells the password manager of the browser whose password it is
const owner = name => h('input', { class: 'sr', name: 'username', autocomplete: 'username', value: name, readonly: true, tabindex: -1, 'aria-hidden': 'true' });
const loginName = v => !/^[a-z][a-z0-9_-]*$/.test(v.trim()) ? 'Use small letters and numbers, and start with a letter.' : RESERVED.includes(v.trim()) && 'That name is reserved.';
// As in common/src/names.rs. Known here, so that nobody walks to the button of the NAS first
const RESERVED = 'root nobody nogroup guest anonymous feather feather-files daemon none'.split(' ');

// Runs `go` once per press of `ok`, after all fields were checked. `go` returns an error text, or nothing
function form(kids, foot, go, cls) {
  const err = h('p', { class: 'error', role: 'alert' });
  const ok = foot.querySelector('[type=submit]');
  const el = h('form', { novalidate: true, class: cls, onsubmit: e => {
    e.preventDefault();
    press(ok, async () => {
      err.textContent = '';
      const bad = [...el.querySelectorAll('.field')].filter(f => f.check && !f.closest('[hidden]') && !f.check());
      if (bad.length) return bad[0].input.focus();
      const text = await go();
      if (text) { fill(err, icon('bad'), h('span', {}, text)); err.scrollIntoView({ block: 'nearest' }); }
    });
  } }, kids, err, foot);
  return el;
}
const submit = (text, cls = 'main') => h('button', { type: 'submit', class: 'btn ' + cls }, text);

function toggle(text, hint, on) {
  const input = h('input', { type: 'checkbox', role: 'switch', checked: on });
  const el = h('label', { class: 'row' }, h('span', {}, h('b', {}, text), h('small', {}, hint)), input);
  el.input = input;
  return el;
}

// Cards to choose from: [value, ...content]
const choices = (name, title, options, value, change) => h('fieldset', { class: 'choices ' + name }, h('legend', { class: 'sr' }, title), options.map(([v, ...kids]) =>
  h('label', { class: 'choice' }, h('input', { type: 'radio', name, id: name + '-' + v, value: v, checked: v === value, onchange: () => change(v) }), kids)));

// A few short words side by side, one of them holds. `options` are [value, text, the same in full]
const segments = (name, title, options, value, change) => h('fieldset', { class: 'segments' }, h('legend', { class: 'sr' }, title), options.map(([v, text, full]) =>
  h('label', {}, h('input', { type: 'radio', name, id: name + '-' + v, value: v, checked: v === value, 'aria-label': full, onchange: () => change(v) }), text)));

// --- Looks. The NAS keeps one for all devices, and the page already comes with it. The colours are at the top of app.css ---

const LOOKS = ['sunset', 'midnight'];
// what was clicked, until the NAS has stored it
let want = '';
function wear(look) {
  const root = document.documentElement;
  if (!look || (want && want !== look) || root.dataset.look === look) return;
  root.dataset.look = look;
  // The bars of a phone's browser around the page
  const card = getComputedStyle(root).getPropertyValue('--card');
  document.querySelectorAll('[name=theme-color]').forEach(m => { m.content = card; });
  document.querySelectorAll('[name=look]').forEach(r => { r.checked = r.value === look; });
}
async function choose(look) {
  const first = !want;
  want = look;
  wear(look);
  if (!first) return;
  let r, sent;
  while (sent !== want) {
    r = await change(['look', sent = want]);
    await refresh();
  }
  want = '';
  wear(r.ok ? sent : conf?.conf.look);
  if (!r.ok) say(r.text, 'warn');
}
// A small picture of each, to click
const looks = () => h('fieldset', { class: 'looks' }, h('legend', { class: 'sr' }, 'Look'), LOOKS.map(look => h('label', { class: 'look' },
  h('input', { type: 'radio', name: 'look', id: 'look-' + look, value: look, checked: look === document.documentElement.dataset.look, onchange: () => { choose(look); } }),
  h('i', {}, s('svg', { class: 'mini', viewBox: '0 0 120 62', 'aria-hidden': 'true', 'data-look': look },
    s('rect', { x: 8, y: 10, width: 44, height: 42, rx: 8 }), s('circle', { cx: 30, cy: 31, r: 12 }), s('circle', { class: 'g', cx: 30, cy: 31, r: 12, 'stroke-dasharray': '48 99', transform: 'rotate(-90 30 31)' }),
    s('rect', { x: 58, y: 10, width: 54, height: 42, rx: 8 }), s('path', { class: 'u', d: 'M66 45l11-3 14 2 13-6' }), s('path', { d: 'M66 38l9-8 8 4 9-15 12 7' }))),
  h('span', {}, look[0].toUpperCase() + look.slice(1)))));

// --- Parts: windows and dropdowns ----------------------------------------------------------------------------

// A window over the page. The browser keeps everything behind it out of reach, focus goes back afterwards
function lift(d, from = document.activeElement) {
  let gone = false, down = false;
  d.shut = () => {
    if (gone) return;
    gone = true;
    if (d.open) d.close();
    d.remove();
    d.answer?.();
    if (from?.hasAttribute('aria-expanded')) from.setAttribute('aria-expanded', 'false');
    // The page may have been drawn again in the meantime
    const to = from?.isConnected ? from : [from?.id, 'files', 'main'].map(i => i && document.getElementById(i)).find(Boolean);
    to?.focus();
    // Safari sometimes needs a moment until the page behind the window can have the focus again
    if (to && document.activeElement !== to) requestAnimationFrame(() => to.focus());
  };
  // The back button of a phone closes it too
  d.addEventListener('close', d.shut);
  d.addEventListener('pointerdown', e => { down = e.target === d; });
  // A press beside the window closes it, unless something was typed
  d.addEventListener('click', e => { if (down && e.target === d && !d.touched) d.shut(); });
  d.addEventListener('input', () => { d.touched = true; });
  d.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); d.shut(); }
    if (e.key !== 'Tab' || d.classList.contains('menu')) return;
    const all = [...d.querySelectorAll('button,input,a,summary')].filter(x => x.tabIndex >= 0 && x.checkVisibility?.() !== false);
    const [a, z] = [all[0], all[all.length - 1]], at = document.activeElement;
    if (e.shiftKey ? at === a || !all.includes(at) : at === z) { e.preventDefault(); (e.shiftKey ? z : a).focus(); }
  });
  document.body.append(d);
  d.showModal();
  return d;
}

// `build` gets a function that closes the window. `first` finds what has the focus at the start
function dialog(title, build, first) {
  const id = 'd' + ++ids;
  const d = h('dialog', { 'aria-labelledby': id });
  const top = h('h2', { id, tabindex: -1 }, title);
  const shut = () => d.shut();
  put(d, null, [h('div', { class: 'head' }, top, closer(shut)), build(shut, d)]);
  lift(d);
  focusFirst(d, first, top);
  snug();
  return d;
}
// On a phone, a field with the focus would bring up the keyboard at once. Where a name is all there is to do, that is right: TYPE
const TYPE = 'form input';
const focusFirst = (d, first, top) => ((first && (first !== 'input' || wide('(hover: hover)')) && d.querySelector(first + ':not(.sr)')) || top).focus();
const windowFoot = (shut, ok, ...more) => h('div', { class: 'foot' }, more, button('Cancel', shut), ok);

// Asks before something that cannot be undone or that interrupts others
const sure = (title, text, yes, go, danger) => dialog(title, shut =>
  form(h('div', { class: 'body' }, [text].flat().filter(Boolean).map(t => t.nodeType ? t : h('p', {}, t))), windowFoot(shut, submit(yes, danger ? 'danger' : 'main')), () => go(shut)), danger ? '.foot .btn' : '[type=submit]');

// Runs changes one after the other: [[words], ...passwords]. Then shows the new state and closes the window
async function apply(shut, done, ...steps) {
  let said = '';
  for (const [args, ...secrets] of steps) {
    const r = await change(args, ...secrets);
    if (!r.ok) { refresh(); return r.text; }
    said = r.text || said;
  }
  await refresh();
  shut();
  // The NAS may add a remark
  said ? say(said, 'info') : say(done);
}

// The dropdown: a button and a list that lies over everything, on phones a sheet from below.
// `options` are [value, text, explanation]
function pick(title, options, value) {
  const text = h('span'), b = h('button', { type: 'button', class: 'input pick', 'aria-haspopup': 'listbox', 'aria-expanded': 'false' }, text, pic('down'));
  const set = v => {
    b.value = v;
    text.textContent = options.find(o => o[0] === v)[1];
    b.setAttribute('aria-label', title + ': ' + text.textContent);
  };
  set(value);
  b.set = set;
  const show = key => {
    let typed = '', stamp = 0;
    const typing = () => Date.now() - stamp < 700;
    const items = options.map(([v, t, more]) => h('div', { role: 'option', tabindex: -1, 'aria-selected': String(v === b.value), onclick: () => take(v),
      onpointermove: e => { if (e.pointerType === 'mouse' && document.activeElement !== e.currentTarget) e.currentTarget.focus({ preventScroll: true }); } },
      pic('check'), h('span', {}, t, more && h('small', {}, more))));
    const find = k => {
      const at = items.indexOf(document.activeElement);
      typed = typing() ? typed + k : k;
      stamp = Date.now();
      // The same letter again goes to the next one that starts with it
      const word = [...typed].every(c => c === typed[0]) ? typed[0] : typed, from = at + (word.length < 2);
      for (let i = 0; i < items.length; i++) {
        const n = (from + i) % items.length;
        if (options[n][1].toLowerCase().startsWith(word)) return items[n].focus();
      }
    };
    const list = h('div', { role: 'listbox', 'aria-label': title, onkeydown: e => {
      const at = items.indexOf(document.activeElement), end = items.length - 1;
      const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, PageUp: 0, End: end, PageDown: end }[e.key];
      if (to != null) items[Math.min(end, Math.max(0, to))].focus();
      // After Tab, the browser goes on from the button
      else if (e.key === 'Tab') return take(options[at][0]);
      else if (e.key === 'Enter' || (e.key === ' ' && !typing())) take(options[at][0]);
      else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) find(e.key.toLowerCase());
      else return;
      e.preventDefault();
    } }, items);
    const d = h('dialog', { class: 'menu', 'aria-label': title }, h('b', {}, title), list);
    const take = v => {
      const old = b.value;
      set(v);
      d.shut();
      if (v !== old) b.dispatchEvent(new Event('input', { bubbles: true }));
    };
    b.setAttribute('aria-expanded', 'true');
    lift(d, b);
    if (wide('(min-width: 700px)')) place(d, b.getBoundingClientRect());
    items[options.findIndex(o => o[0] === b.value)].focus();
    if (key) find(key);
  };
  b.addEventListener('click', () => { b.focus({ preventScroll: true }); show(); });
  b.addEventListener('keydown', e => {
    const letter = e.key.length === 1 && e.key !== ' ' && !e.ctrlKey && !e.metaKey && !e.altKey;
    if (!letter && e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    show(letter && e.key.toLowerCase());
  });
  return b;
}
// A menu: `list` is [text, what it does, key, sign]. `from` has the focus afterwards, `at` is where it opens
function menu(title, list, from, at) {
  const items = list.map(([t, go, key, sign]) => h('button', { type: 'button', role: 'menuitem', tabindex: -1, onclick: () => { d.shut(); go(); }, onpointerenter: e => e.currentTarget.focus() }, sign && pic(sign), t, key && h('small', {}, key)));
  const d = h('dialog', { class: at.about ? 'menu about' : 'menu', 'aria-label': title }, h('b', {}, title), h('div', { role: 'menu', onkeydown: e => {
    const k = items.indexOf(document.activeElement), to = { ArrowDown: k + 1, ArrowUp: k - 1, Home: 0, End: -1 }[e.key];
    // The next press goes on from where the menu was opened
    if (e.key === 'Tab') { e.preventDefault(); return d.shut(); }
    if (to === undefined) return;
    e.preventDefault();
    items.at(to % items.length).focus();
  } }, items));
  lift(d, from);
  if (wide('(min-width: 700px)')) place(d, at);
  items[0].focus();
  return d;
}
// Under the button if there is room, else above, and never over the edge of the window
function place(d, r) {
  const W = document.documentElement.clientWidth, H = innerHeight, gap = 4, edge = 8;
  d.style.minWidth = r.width + 'px';
  const under = H - r.bottom - gap - edge, over = r.top - gap - edge, up = d.offsetHeight > under && over > under;
  d.style.maxHeight = Math.max(120, up ? over : under) + 'px';
  d.style.top = Math.max(edge, up ? r.top - gap - d.offsetHeight : Math.min(r.bottom + gap, H - edge - d.offsetHeight)) + 'px';
  d.style.left = Math.max(edge, r.left + d.offsetWidth > W - edge ? Math.min(r.right, W - edge) - d.offsetWidth : r.left) + 'px';
}
addEventListener('resize', () => document.querySelector('.menu')?.shut());
// Keep sheets above the keyboard of a phone
if (window.visualViewport) visualViewport.addEventListener('resize', () => {
  const keys = innerHeight - visualViewport.height;
  document.documentElement.style.setProperty('--keys', (visualViewport.scale === 1 && keys > 80 ? keys : 0) + 'px');
});

// --- What things mean ----------------------------------------------------------------------------------

const LEVELS = [['none', 'No access', 'Cannot open the folder'], ['read', 'Can open', 'Can look at files and copy them'], ['write', 'Can change', 'Can also add, change and delete files']];
const host = () => conf?.conf?.name || me.name || 'nas';
// The name of the NAS in Tailscale if this page has come through it: then the one at home leads nowhere
const far = () => live?.tailscale?.here;
const windows = share => '\\\\' + (far() || host()) + '\\' + share;
const local = () => far() || host() + '.local';
const mac = path => 'smb://' + local() + '/' + path.split('/').map(code).join('/');
// The address in the way of the device that shows the page
const address = share => (/Win/.test(navigator.userAgent) ? windows : mac)(share);
// The same as one reads it: nas/Photos/2026. Only what is copied has the form that the device wants
const road = names => h('code', {}, [host(), ...names].flatMap((n, i) => [i > 0 && h('i', {}, '/'), safe(n)]));
const copyRoad = (path, id) => copySign(address(path), id, 'Copy the address');
// How one gets there from other devices: to one folder, or to all of them
function ways(f, ip) {
  const way = (t, text, to) => h('section', { class: 'way' }, h('h2', {}, t), h('small', {}, text), addr(f ? to : to.replace(/[\\/]$/, '')));
  const finder = 'In the Finder, choose Go, then Connect to Server.', apps = 'iPhone: in Files, tap the three dots, then Connect to Server. Android: use a file app that can open SMB.';
  return [way('Windows', 'Paste this into the address bar of the Explorer.', windows(f || '')), way('Mac', finder, mac(f || '')), way('iPhone and Android', apps, 'smb://' + (ip || local()))];
}
const shares = () => [...conf?.conf?.shares || []].sort((a, b) => order(a.name, b.name));
const people = () => conf?.conf?.users || [];
const bayName = d => d.bay ? 'Disk ' + d.bay : d.usb ? 'USB disk' : 'External disk';
// For whoever is going to touch it: with what is on its label, as in the messages of the NAS
const onLabel = d => bayName(d) + (d.health?.serial ? ' (serial number ending in ' + d.health.serial.slice(-4) + ')' : '');
// One disk alone is also a RAID 1 array for the kernel, but with a single place
const isMirror = a => a.level === 'raid1' && a.places > 1;
const inside = () => (conf?.disks || []).filter(d => d.bay);
// A power cut during a start can bring up QNAP's system once. It offers to set up the disks, which erases them
const QNAP_PAGE = 'If you ever see a QNAP page, do not set anything up there. Unplug the NAS and plug it in again.';

function whoOpens(f) {
  const can = whoCan(f.access);
  return can === me.user ? 'Only you' : can || 'Nobody yet';
}
function whoCan(access) {
  const can = Object.keys(access).filter(u => access[u] !== 'none');
  return can.length === people().length && can.length > 2 ? 'Everybody' : and(can);
}

// A disk that did not do its work: the mirror goes on without it until somebody decides. The time it happened, or nothing
const gaveUp = d => (conf?.scan?.disks || []).find(x => x.dev === d.dev)?.failed;
// It has files that the disk in use could not store, or maybe newer ones. Nobody shall pull it out, erase it or copy over it
const keeper = d => (conf?.scan?.disks || []).find(x => x.dev === d.dev)?.keep;
// The message about it has the steps. It is also there while that disk is out, or while the NAS looks whether it may be taken back
const KEEP = / still has files that | is back\. Before anything |brought up to date| used without each other, | used later than /;
const kept = () => (live?.alerts || []).find(t => KEEP.test(t) && !live.notes?.includes(t));
function health(d) {
  const i = d.health;
  const inArray = (live?.arrays || []).some(a => a.failed.includes(d.dev));
  if (inArray || gaveUp(d)) return ['bad', 'Stopped working'];
  return {
    good: ['good', 'Healthy'],
    watch: ['warn', 'Has bad spots'],
    bad: ['bad', 'Replace it now'],
  }[i?.health] || ['off', 'Not checked yet'];
}

// All worries, the worst first: [kind, text, page that helps]. The first sentence is the title
function worries() {
  const bad = [], warn = [];
  if (!conf || !live) return [];
  const c = conf.conf || {};
  if (!live.volumes.length) bad.push(['The disks are not available. Nobody can open the folders.', 'disks']);
  for (const a of live.arrays) {
    if (!isMirror(a) || a.working >= a.places) continue;
    if (a.work?.kind === 'recovery') warn.push(['The second disk is being filled. Until then there is only one copy of your files.', 'disks']);
    // The NAS itself says it if a disk has stopped working
    else if (!live.alerts.some(t => STOPPED.test(t)) && !kept() && !inside().some(keeper)) bad.push(['One disk is missing from the mirror. ' + ONE_COPY, 'disks']);
  }
  for (const d of inside()) {
    const [k] = health(d);
    if (k === 'bad' && !gaveUp(d)) bad.push([onLabel(d) + ' is failing. Replace it as soon as you can.', 'disks']);
    if (k === 'warn') warn.push([onLabel(d) + ' has bad spots. Keep a copy of your files somewhere else and plan for a new disk.', 'disks']);
    if (d.health?.temp >= 55) warn.push([bayName(d) + ' is hot. It has ' + d.health.temp + ' °C. Give the NAS more air.', 'disks']);
  }
  live.volumes.forEach(([used, all]) => {
    if (used / all > .9) warn.push(['The disks are nearly full. ' + space(all - used) + ' left.', 'folders']);
  });
  if (!live.fan) warn.push(['The fan does not answer.']);
  if (c.sharing === false) bad.push(['File sharing is not running. Nobody can open the folders.', 'settings']);
  if (c.bad_line) bad.push(['The file-sharing settings have a mistake in line ' + c.bad_line + '. Nobody can open the folders.']);
  if (c.update_state === 'rolled-back') warn.push(['The last update did not start properly, or the NAS was switched off before its first start. The version before is running.', 'settings']);
  const u = noUpdates();
  if (u?.late) warn.push([u.text, 'settings']);
  if (live.tailscale?.worry) warn.push([live.tailscale.worry, 'settings']);
  // Messages of the NAS itself: they turn its light red. Nothing twice, and notes are not worries
  for (const t of live.alerts) {
    if (live.notes?.includes(t) || (/^Disk \d.* failing/.test(t) && bad.some(b => b[0].startsWith(t.slice(0, 6))))) continue;
    bad.push(!STOPPED.test(t) ? [t] : kept() || inside().some(keeper) ? [t, 'disks'] : [t + ' ' + ONE_COPY, 'disks']);
  }
  return [...bad.map(t => ['bad', ...t]), ...warn.map(t => ['warn', ...t])];
}
const STOPPED = /^Disk \d( \([^)]*\))? stopped working on /, ONE_COPY = 'Your files are fine, but there is only one copy of them.';
// Notes are about something that is over. They stay until somebody has read them, on whichever device
const read = new Set();
const notes = () => (live?.notes || []).filter(t => !read.has(t));

// The last try to look for updates did not reach the server. `late`: this has been so for more than two weeks
function noUpdates() {
  const u = conf?.update || {}, now = conf?.now;
  if (u.online !== false) return null;
  // `worked`: the last time it did. 0 is never, and an older system does not say it
  // `none`: somebody has answered, but there was no version. That can also be a router without internet, so it still counts as not reached
  const text = u.none ? 'No published version was found.' + (u.worked ? ' Last time it worked: ' + day(u.worked) + '.' : '') : 'Could not look for updates. ' + (u.worked ? 'Last time it worked: ' + day(u.worked) + '.' : u.worked === 0 ? 'It has never worked so far: the NAS needs internet for this.' : 'The NAS needs internet for this.');
  return { text, late: now - (u.failing || u.worked || conf.conf?.built || now) > 14 * 86400 };
}

const retry = d => sure('Try ' + (d ? bayName(d) : 'the disk') + ' again?', (d ? onLabel(d) : 'It') + ' has failed once. It is safer to replace it.', 'Try again', async shut => {
  const r = await change(['disks', 'retry']);
  if (!r.ok) return r.text;
  await refresh();
  shut();
  say(r.text || 'The disk is in use again.', r.text ? 'info' : 'good');
  poll();
});
const halves = t => { const i = t.indexOf('. '); return i < 0 ? [t.replace(/\.$/, ''), ''] : [t.slice(0, i), t.slice(i + 2)]; };

// Everything that is known ends with the sign-in. Every restart of the NAS ends that as well, and after it the NAS counts from 0
// again, numbers its disks anew and cannot take back any more what was deleted. The page may have been open all the time
function forget() {
  conf = live = last = loads = null;
  known = page = '';
  tick = [];
  flow.length = days.length = 0;
  asked.clear();
  read.clear();
  F.path = null;
  chosen = '';
  wished.clear();
  stopList?.abort();
  job?.el.remove();
  // Other disks may be in the NAS by now. So the setup says again if they have files
  if (draft.erase) draft.erase = 0;
  toasts.querySelectorAll('.acts').forEach(t => t.remove());
}

// --- Frame ------------------------------------------------------------------------------------------------

const PAGES = { home: ['Home', home], disks: ['Disks', disks], folders: ['Folders', folders], downloads: ['Downloads', torrents], people: ['People', persons], settings: ['Settings', settings] };
// A system without downloads says nothing about them, and has no such page
const pages = () => Object.entries(PAGES).filter(([k]) => k !== 'downloads' || conf?.downloads);
let page = '';
// functions that follow the live numbers of the open page
let tick = [];
let timer = 0, quiet = false, known = '';

const main = h('main', { id: 'main', tabindex: -1 });
const bar = h('header', { class: 'rail' });
// How many downloads are loading, in the menu
const loading = h('i', { hidden: true });
const run = () => {
  const n = live?.loading;
  loading.hidden = !n;
  loading.textContent = n || '';
  loading.setAttribute('aria-label', ', ' + n + ' loading');
  tick.forEach(f => f());
  lens?.();
};

const logo = () => s('svg', { class: 'logo', viewBox: '0 0 32 32', 'aria-hidden': 'true' },
  s('path', { d: 'M8 25L20 11M10 22c-1-8 4-15 15-16 0 11-6 17-14 16', fill: 'none', stroke: '#fff', 'stroke-width': 2.3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
const brand = (name, href) => h(href ? 'a' : 'strong', { class: 'brand', href }, logo(), h('span', {}, name), me.demo && h('span', { class: 'tag' }, 'Demo'));
// Whoever is signed in comes first
const folks = () => [...people()].sort((a, b) => (b === me.user) - (a === me.user) || order(a, b));
const face = name => h('span', { class: 'face', 'aria-hidden': 'true' }, [...name][0]);
async function signOut() {
  // Without an answer one is signed out anyway
  try { await ask('logout', {}); } catch { }
  signedOut('');
}
function setTitle(t) { document.title = (t ? t + ' · ' : '') + host(); }
// Properly, so that whoever waits for an answer hears that there is none
const closeAll = () => [...document.querySelectorAll('dialog')].reverse().forEach(d => d.shut());

function show(...kids) {
  closeAll();
  fill(app, kids);
}

function frame() {
  // `#folders/Photos/2026` is a place in the page Folders
  const asked = location.hash.slice(1).split('/')[0], now = pages().some(([k]) => k === asked) ? asked : 'home';
  const fresh = !main.isConnected, moved = fresh || now !== page;
  // The list of files looks after itself, so that it does not lose its place
  if (!moved && now === 'folders') { folders(); return strip(); }
  page = now;
  main.className = '';
  tick = [];
  setTitle(PAGES[page][0]);
  const shown = host() + !!conf?.downloads;
  if (fresh || bar.now !== shown) {
    bar.now = shown;
    const you = h('button', { type: 'button', class: 'you', 'aria-haspopup': 'menu', 'aria-label': me.user + ', menu', onclick: () => {
      you.setAttribute('aria-expanded', 'true');
      menu(me.user, [['Change password', changePassword, '', 'key'], ['Sign out', signOut, '', 'leave']], you, you.getBoundingClientRect());
    } }, face(me.user), h('b', {}, me.user), pic('both'));
    fill(bar, brand(host(), '#home'), h('nav', { 'aria-label': 'Pages' }, pages().map(([k, [t]]) => h('a', { id: 'nav-' + k, href: '#' + k }, pic(k), t, k === 'downloads' && loading))), you);
  }
  bar.querySelectorAll('nav a').forEach(a => a.id === 'nav-' + page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  // Only what is inside the page is drawn again, and the focus stays where it was
  const focus = main.contains(document.activeElement) && document.activeElement.id;
  if (fresh) show(h('div', { class: 'shell' }, bar, main));
  fill(main, PAGES[page][1]());
  if (page === 'folders') drawRows();
  if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
  strip();
  run();
  snug();
  if (!moved) return;
  scrollTo(0, 0);
  if (!fresh && !wide('(prefers-reduced-motion: reduce)')) main.animate({ opacity: [.3, 1] }, 120);
  // What is on the disks may have changed since the NAS last looked
  if (page === 'disks') change(['disks', 'scan']).then(refresh);
}
const head = (title, text, action, sign) => h('div', { class: 'top' }, h('div', {}, sign, h('div', {}, h('h1', {}, title), text && h('p', {}, text))), action);

// Work in progress and its result, on every page
let job = null;
// The open question about folders with rules, and which job has asked it
let asking = null;
function strip() {
  const j = live?.job, on = j?.state === 'run';
  // A yes counts only for the last question, so an older one is closed
  if (asking && asking[0] !== j?.at) { asking[1].shut(); asking = null; }
  // The speed of a disk is shown where it was asked for
  const none = !j || !j.text || (j.name === 'speed' && (!on || page === 'disks')) || (!on && store.get('seen') === j.at);
  if (none || job?.at !== j.at || job.on !== on || !job.el.isConnected) {
    job?.el.remove();
    job = null;
    if (none) return;
    // Folders with rules of their own are not deleted from the recycle bin without a yes. The question waits until somebody has time for it
    // The NAS says which bins it is about: this may be another page than the one that has begun, or the same after a reload
    const { ask, names, bins, question } = j.name === 'bin' && j.result || {}, more = ask && question && bins?.length && ['Delete as well', () => {
      store.set('seen', j.at);
      asking = [j.at, sure('Delete for good?', [ask, names?.length > 5 && nameList(names)], 'Delete', shut => emptyBin(shut, ['bin', 'empty', 'sure', question, ...bins]), true)];
    }] || j.name === 'pick' && j.state === 'done' && taken && ['Open the folder', () => visit(taken)];
    const el = on ? h('div', { class: 'toast work' }, h('div', {}, h('div', { class: 'line' }, h('b', {}, j.text), h('span')), meter(j.text)), j.name === 'pick' && button('Cancel', async () => { const r = await change(['usb', 'stop']); if (!r.ok) say(r.text, 'warn'); }))
      : say(j.text, j.state === 'failed' ? 'bad' : ask ? 'info' : 'good', true, more);
    if (on) { toasts.append(el); speak(j.text); }
    else el.lastChild.addEventListener('click', () => store.set('seen', j.at));
    job = { at: j.at, on, el };
  }
  if (!on) return;
  job.el.querySelector('span').textContent = j.percent == null ? '' : j.percent + ' %';
  job.el.querySelector('.meter').set(j.percent);
}

async function refresh() {
  try { conf = await ask('state'); } catch { return; }
  wear(conf.conf?.look);
  // The page is only drawn again if something is different
  const { now, ...rest } = conf;
  const key = JSON.stringify([rest, live?.volumes.length, live?.arrays.map(({ work, ...a }) => a)]);
  const same = key === known;
  known = key;
  if (me.phase === 'ready' && !same) frame();
}

async function poll() {
  clearTimeout(timer);
  // Nothing runs while nobody looks at the page. But one large file can take longer than an unused login lasts, and the next one needs it
  if ((document.hidden && !up.xhr) || quiet || !me.user) return;
  try {
    const now = await ask('live');
    // After a sleep of this device or a restart of the NAS, the NAS knows what happened in between
    const missed = live && now.ms > live.ms && now.ms - (flow.at(-1)?.at ?? -1e9) < 5000 ? null : await recall();
    if (!me.user) return;
    const old = live;
    last = old && now.ms > old.ms ? old : null;
    live = now;
    if (missed) flow.splice(0, flow.length, ...missed);
    note();
    daily();
    if (page === 'downloads') await askLoads();
    offline(false);
    if (me.phase === 'ready') {
      const over = old?.job?.state === 'run' && live.job?.state !== 'run';
      if (!conf || over || (old && old.rev !== live.rev)) await refresh();
      // What the mirror does changes what the pages say about how safe the files are, and so does a disk that must be kept
      const doing = l => l?.arrays.map(a => a.work?.kind) + l?.alerts.filter(t => KEEP.test(t));
      if (old && doing(old) !== doing(live)) frame();
      if (over && page === 'folders' && (inBin() ? live.job?.name === 'bin' : live.job?.name === 'pick' && !onStick())) loadFiles();
      if (over && live.job?.name === 'update' && live.job.state === 'done' && !me.demo) return leaving('The NAS restarts', 'The update is in place. This page comes back by itself.', true);
      strip();
    }
    run();
  } catch (e) {
    if (!(e instanceof Gone)) throw e;
    if (me.user) offline(true);
  }
  clearTimeout(timer);
  timer = setTimeout(poll, page === 'home' && me.phase === 'ready' ? 1000 : 2000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
addEventListener('resize', () => { run(); snug(); });
// What fits but for its empty end does not scroll: there is nothing to see down there. On phones the pages lie over that end
function snug() {
  const give = (el, box, name, room) => {
    el.style.removeProperty(name);
    const over = box.scrollHeight - box.clientHeight;
    if (over > 0 && over < room - 4) el.style.setProperty(name, room - 1 - over + 'px');
  };
  const el = document.getElementById('app').firstElementChild;
  if (el && !wide('(max-width: 699px)')) give(el, document.documentElement, '--end', 24);
  document.querySelectorAll('dialog .body').forEach(b => { b.style.paddingBottom = ''; give(b, b, 'padding-bottom', parseFloat(getComputedStyle(b).paddingBottom)); });
}
// Not at once: it changes what is watched here
new ResizeObserver(() => requestAnimationFrame(snug)).observe(document.getElementById('app'));
addEventListener('hashchange', () => {
  if (me.phase === 'ready' && me.user) { closeAll(); frame(); (page === 'folders' ? listBox : main).focus({ preventScroll: true }); poll(); }
});

let lost = null;
function offline(on) {
  if (on === !!lost) return;
  document.body.classList.toggle('away', on);
  lost?.remove();
  lost = on ? say('The NAS does not answer. Trying again…', 'bad') : null;
  // A list that did not come because of that
  if (!on && page === 'folders' && (F.wrong || F.wait)) loadFiles();
}

// --- Home ----------------------------------------------------------------------------------------------------

// What the graphs show. The NAS writes it down all the time, also while nobody looks (past.rs). `flow` has the last 10 minutes, and
// goes on with what this page sees. `days` has one point a minute of the last 24 hours, with its highest values in `top`.
// A point is { at, tx: to the PC, rx: to the NAS, in bytes per second, cpu, mem: 0 to 1, chip, d1, d2: °C }. null: not known
const flow = [], days = [];
const KEPT = [['tx', 4096], ['rx', 4096], ['cpu', .001], ['mem', .001], ['chip', 1], ['d1', 1], ['d2', 1]];
async function recall(day) {
  const r = await ask(day ? 'past/day' : 'past'), n = new Uint16Array(Uint8Array.from(atob(r.data), c => c.charCodeAt(0)).buffer);
  const read = i => Object.fromEntries(KEPT.map(([k, by], j) => [k, n[i + j] === 65535 ? null : n[i + j] * by]));
  const size = KEPT.length * (day ? 2 : 1), count = n.length / size;
  return Array.from({ length: count }, (_, i) => ({ at: r.ms - r.age - (count - 1 - i) * r.step, ...read(i * size), top: day && read(i * size + KEPT.length) }));
}
// Only while somebody looks at the 24 hours. The page Disks always shows them
let dayAt = 0;
async function daily() {
  if (!live || !(page === 'disks' || (page === 'home' && range > 600)) || (days.length && Math.abs(live.ms - dayAt) < 60000)) return;
  dayAt = live.ms;
  try { days.splice(0, days.length, ...await recall(true)); } catch (e) { if (!(e instanceof Gone)) throw e; }
  run();
}

const part = (a, b) => b > 0 ? Math.min(1, Math.max(0, a / b)) : 0;
const load = () => last?.cpu && live.cpu[1] > last.cpu[1] ? part(live.cpu[0] - last.cpu[0], live.cpu[1] - last.cpu[1]) : flow.at(-1)?.cpu ?? part(...live.cpu);

function note() {
  const t = last && (live.ms - last.ms) / 1000;
  if (!t || t > 5 || live.ms <= flow.at(-1)?.at) return;
  // A counter that went back means that the NAS has restarted
  const rate = k => last.net && live.net ? Math.max(0, (live.net[k] - last.net[k]) / t) : null;
  // A disk that sleeps is not asked how warm it is
  const warm = bay => { const d = inside().find(d => d.bay === bay); return d && live.sleep?.[d.dev] !== 'asleep' ? d.health?.temp ?? null : null; };
  flow.push({ at: live.ms, tx: rate('tx'), rx: rate('rx'), cpu: live.cpu ? load() : null, mem: live.memory ? part(live.memory[0], live.memory[1]) : null, chip: live.chip, d1: warm(1), d2: warm(2) });
  while (flow[0].at < live.ms - 606000) flow.shift();
}
// Always the same unit, so that the number does not jump
const speed = b => (b < 5e4 ? '0' : b < 9.95e6 ? (b / 1e6).toFixed(1) : num(b / 1e6, 0)) + ' MB/s';

// Colours that run from one into another. CSS cannot make them for a line, so they are here once and take the tokens
const stops = (a, b) => [s('stop', { offset: 0, class: a }), s('stop', { offset: 1, class: b })];
const blend = (id, a, b, down) => s('linearGradient', { id, x1: 0, y1: 0, x2: down ? 0 : 1, y2: 1 }, stops(a, b));
document.body.append(s('svg', { class: 'blends', width: 0, height: 0, 'aria-hidden': 'true' }, blend('arc', 'g2', 'g1'), blend('a1', 'd1', 'off', 1), blend('a2', 'u1', 'off', 1), blend('shell', 'm1', 'm2', 1), blend('rim', 'm3', 'm4')));

// A value as a ring, and what belongs to it. A press opens its curve. `read` returns { text, unit, share, hot, more, lines }: in the
// middle, how far round from 0 to 1, a second part behind it, and two lines beside it. `limit`: from there on it is too much
function ring(k, name, read, curve, limit) {
  const way = (cls, len = 100, from = 0) => s('path', { class: cls, pathLength: 100, d: 'M60 10a50 50 0 1 1-.01 0', 'stroke-dasharray': len + ' 200', 'stroke-dashoffset': -from });
  const show = way('show', 0), gap = way('gap', 0), more = way('rest', 0), n = s('tspan', {}, '–'), unit = s('tspan', { class: 'unit' });
  const arc = s('g', { class: 'arc' }, gap, show);
  // The round ends need room, so each part is a little shorter than it counts
  const drawing = s('svg', { class: 'ring', viewBox: '0 0 120 120', 'aria-hidden': 'true' }, limit ? [way('track', limit * 100 - 3.6), way('track limit', 96.5 - limit * 100, limit * 100 + 1.6)] : way('track'), more, arc, s('text', { x: 60, y: 61 }, n, unit));
  const one = h('small'), two = h('small');
  const el = h('button', { type: 'button', class: 'card vital', id: 'ring-' + k, 'aria-haspopup': 'dialog', onclick: () => { el.focus({ preventScroll: true }); peek(el, name, k, curve); } },
    drawing, h('span', { class: 'says' }, h('b', {}, name), one, two), pic('trend', 'trend'));
  let was;
  tick.push(() => {
    const r = read() || { text: '–', unit: '', share: 0, lines: ['Not available'] }, share = Math.round(Math.min(1, Math.max(0, r.share)) * 100), rest = Math.round((r.more || 0) * 100);
    // It turns only if there is something new to show, and never by itself
    const key = JSON.stringify([r, share, rest]);
    if (key === was) return;
    was = key;
    n.textContent = r.text;
    unit.textContent = r.unit;
    for (const p of [gap, show]) p.setAttribute('stroke-dasharray', share + ' 200');
    // Even an empty arc would show its round ends
    arc.style.visibility = share ? '' : 'hidden';
    more.setAttribute('stroke-dasharray', rest + ' 200');
    more.setAttribute('stroke-dashoffset', -share);
    more.style.visibility = rest ? '' : 'hidden';
    drawing.classList.toggle('hot', !!r.hot);
    [one, two].forEach((to, i) => fill(to, r.more && h('i', { class: i ? 'key rest' : 'key' }), r.lines[i] || ''));
    el.setAttribute('aria-label', name + ': ' + (r.unit ? r.text + (r.unit === '°' ? ' °C' : ' %') : 'not available') + '. Show the curve');
  });
  return el;
}
// The curve of one ring, in a small panel beside it. `lens` draws it, also when the page below is drawn again
let lens = null;
function peek(from, name, k, curve) {
  const box = plot(k, name, [[k, name, curve.say]], curve), span = h('small'), more = h('small');
  const d = h('dialog', { class: 'menu peek', 'aria-label': name }, h('div', { class: 'head' }, h('h2', { tabindex: -1 }, name), segments('range-' + k, 'How far back', RANGES, range, reachBack)), box, span, more);
  lens = () => {
    box.draw();
    const v = box.seen.map(f => f[k]).filter(x => x != null);
    span.textContent = v.length ? reachOf(parseInt(curve.say(Math.min(...v))), curve.say(Math.max(...v))) : 'Nothing is known yet';
    more.textContent = [...document.getElementById(from.id)?.querySelectorAll('.says small') || []].map(x => x.textContent).join(', ').replace(', in ', ' in ');
  };
  from.setAttribute('aria-expanded', 'true');
  lift(d, from);
  d.addEventListener('close', () => { lens = null; document.getElementById(from.id)?.removeAttribute('aria-expanded'); });
  if (wide('(min-width: 700px)')) place(d, from.getBoundingClientRect());
  lens();
  daily();
  d.querySelector('input:checked').focus();
}
// "21 to 23 °C", and just "21 °C" if it was always the same
const reachOf = (low, high) => (parseInt(high) === low ? '' : low + ' to ') + high;
const mb = kb => num(kb / 1024, 0) + ' MB';

// What the mirror is doing, with the time it still needs. Hidden while it rests
function progress(cls) {
  const name = h('b'), part = h('span', { class: 'soft' }), bar = meter('Progress'), text = h('small');
  const el = h('section', { class: cls, hidden: true }, h('div', { class: 'line' }, name, part), bar, text);
  tick.push(() => {
    const w = (live?.arrays || []).find(isMirror)?.work;
    el.hidden = !w;
    if (!w) return;
    // After a power cut, a mirror that is older than its first check does this too, but only for a moment
    const first = w.kind === 'resync' && !conf?.check;
    name.textContent = first ? 'First copy of your disks' : { resync: 'Making both disks equal again', recovery: 'Copying to the second disk', check: 'Comparing the two disks' }[w.kind] || 'The mirror is busy';
    part.textContent = w.done == null ? '' : Math.floor(w.done / 10) + ' %';
    bar.set(w.done == null ? null : w.done / 10);
    text.textContent = (w.done == null ? 'Waiting. ' : w.minutes ? left(w.minutes) + '. ' : '') + (first ? 'After that, one disk can fail.' : w.kind === 'recovery' ? 'Until then there is only one copy.' : 'You can use the NAS meanwhile.');
  });
  return el;
}

// Two seconds of a processor say nothing: the mean of the last ones
const calm = () => { const v = flow.filter(f => f.cpu != null && f.at > live.ms - 13000).map(f => f.cpu); return v.length ? v.reduce((a, b) => a + b) / v.length : load(); };
const whole = v => String(Math.round(v * 100)), cent = v => whole(v) + ' %', degrees = v => Math.round(v) + ' °C';
const above = list => peak => list.find(t => t > peak) || list.at(-1);
// Only for screen readers. Whoever sees the page sees that no warning is there
const CALM = 'Nothing needs your attention';
function home() {
  const top = h('div'), list = h('div', { class: 'alarms', hidden: true });
  let first;
  tick.push(() => {
    const w = worries(), n = w.length;
    for (const t of notes()) w.push(['info', t, 'read']);
    if (conf?.update?.version) w.push(['info', 'An update is ready. ' + called(conf.update), 'settings']);
    const key = JSON.stringify(w);
    if (key === first) return;
    first = key;
    // What helps: another page, or for a note that it was read
    const go = (p, t) => p === 'read' ? button('OK', async () => {
      // Away at once. The NAS deletes it for all devices
      read.add(t);
      run();
      main.focus();
      const r = await change(['note', 'read', t]);
      if (r.ok) return;
      read.delete(t);
      say(r.text, 'warn');
      run();
    }, '', { 'aria-label': 'OK, do not show this again' })
      : p && h('a', { class: 'btn', href: '#' + p }, PAGES[p][0]);
    // Without a warning this is a page like the others. One warning is the title, more get a card each, and so does what is only good to know
    const alone = n === 1 && w.length === 1, sign = n > 0 && icon(w[0][0], '1.5715rem');
    list.hidden = alone || !w.length;
    const [title, text] = alone ? halves(w[0][1]) : [n > 1 ? n + ' things need your attention' : n ? 'One thing needs your attention' : 'Home', ''];
    fill(top, head(title, text, alone && go(w[0][2], w[0][1]), sign), !n && h('p', { class: 'sr' }, CALM));
    fill(list, !list.hidden && w.map(([kind, t, p]) => {
      const [title, text] = halves(t);
      return h('section', { class: 'alarm is-' + kind }, icon(kind, '1.143rem'), h('div', {}, h('b', {}, title), text && h('small', {}, text)), go(p, t));
    }));
  });
  // Nobody has chosen, and nothing was sent for 10 minutes: the day says more
  if (!store.get('range') && flow.length > 200 && flow.every(f => f.tx + f.rx < 3e5)) range = 86400;
  const speeds = [['tx', 'To your PC', 'key'], ['rx', 'To the NAS', 'key up']].map(([k, name, key]) => {
    const n = h('span', {}, '–');
    tick.push(() => { const v = flow.at(-1)?.[k]; n.textContent = v == null ? '–' : speed(v).split(' ')[0]; });
    return h('p', {}, h('span', {}, h('i', { class: key }), name), h('b', { class: 'num' }, n, h('small', {}, 'MB/s')));
  });
  const net = plot('net', 'Network speed', [['tx', 'To your PC', speed], ['rx', 'To the NAS', speed]], { high: p => [4e6, 8e6, 20e6, 40e6, 80e6, 120e6, 200e6, 400e6].find(t => t >= p) || Math.ceil(p / 1e8) * 1e8, tag: v => String(v / 1e6), unit: '' });
  tick.push(net.draw);
  return [top, list, h('div', { class: 'two home' },
    h('section', { class: 'card flow' }, h('div', { class: 'head' }, h('h2', {}, 'Network'), segments('range-net', 'How far back', RANGES, range, reachBack)), h('div', { class: 'speeds' }, speeds), net),
    stored(),
    h('div', { class: 'vitals' },
      ring('cpu', 'Processor', () => {
        if (!live?.cpu) return null;
        const all = flow.filter(f => f.cpu != null).map(f => f.cpu), now = calm();
        return { text: whole(now), unit: '%', share: now, lines: ['Average ' + cent(all.reduce((a, b) => a + b, 0) / (all.length || 1)), 'in 10 minutes'] };
      }, { high: above([.2, .5, .8, 1]), tag: whole, unit: '%', say: cent, mean: 13000 }),
      ring('mem', 'Memory', () => {
        const [used, all, files] = live?.memory || [];
        // What programs do not need keeps files that were read. Without this, memory looks unused
        return all && { text: whole(used / all), unit: '%', share: used / all, more: files && files / all, lines: files ? [mb(used) + ' programs', mb(files) + ' recent files'] : [mb(used) + ' of ' + mb(all)] };
      }, { high: above([.3, .5, .8, 1]), tag: whole, unit: '%', say: cent }),
      ring('chip', 'Temperature', () => {
        if (!live?.chip) return null;
        const d = inside().filter(d => d.health?.temp), fan = !live.fan ? 'Fan does not answer' : live.alerts.some(a => /\bfan\b/i.test(a)) && 'Look at the fan';
        return { text: String(live.chip), unit: '°', share: live.chip / 90, hot: live.chip > 80, lines: fan ? [d.length ? 'Disks ' + and(d.map(x => x.health.temp + '°')) : 'Processor', fan] : d.length ? d.map(x => bayName(x) + ': ' + x.health.temp + '°') : ['Processor'] };
      }, { low: 30, high: p => p > 62 ? 90 : 66, tag: v => String(v), unit: '°', say: degrees }, 80 / 90)),
    h('section', { class: 'card folders' }, h('div', { class: 'head' }, h('h2', {}, 'Folders'), h('a', { class: 'forth', href: '#folders', 'aria-label': 'All folders' }, shares().length > 4 ? 'All ' + shares().length : 'All folders', pic('next'))),
      shares().length ? h('div', { class: 'list first' }, shares().map((f, n) => h('div', { class: 'file' }, pic('folders', 'fold'), h('a', { class: 'go', id: 'folder-' + n, href: hashOf([f.name]) }, h('b', {}, f.name)),
        h('small', { class: 'where' }, road([f.name]), copyRoad(f.name, 'copy-' + n)), h('small', { class: 'who' }, whoOpens(f)))))
        : h('p', {}, h('a', { href: '#folders' }, 'Make your first folder'))))];
}
// How much room there is, with the NAS that keeps it
function stored() {
  const much = h('p', { class: 'num' }), of = h('p', { class: 'soft' }), bar = meter('Used'), how = h('p'), work = progress('copying'), a = live?.arrays.find(isMirror), safe = a && a.working >= a.places && !(a.work?.kind === 'resync' && !conf?.check);
  tick.push(() => {
    how.hidden = !work.hidden;
    const v = live?.volumes || [], used = v.reduce((a, x) => a + x[0], 0), all = v.reduce((a, x) => a + x[1], 0), [n, unit] = space(all - used).split(' ');
    if (much.now === n + unit + all) return;
    much.now = n + unit + all;
    fill(much, all ? n : '–', h('small', {}, all ? unit + ' free' : ''));
    of.textContent = all ? 'of ' + space(all) : '';
    bar.set(all ? used / all * 100 : 0).classList.toggle('hot', used / all > .9);
  });
  put(how, { class: 'safe' + (safe ? ' yes' : '') }, [safe ? pic('shield') : icon(a?.working < a?.places ? 'warn' : 'info', '1.15rem'), h('span', {}, layout(conf?.scan || {}))]);
  return h('section', { class: 'card storage' }, h('div', { class: 'head' }, h('h2', {}, 'Storage'), h('a', { class: 'forth', href: '#disks' }, 'Disks', pic('next'))),
    h('div', { class: 'store' }, much, of), bar, how, work, scene());
}

// Names and values that follow the live numbers. What the NAS does not know is not there
const follow = lines => h('dl', { class: 'props' }, lines.map(([t, get]) => {
  const v = h('dd'), el = h('div', {}, h('dt', {}, t), v);
  tick.push(() => { const now = get(); el.hidden = !now; if (v.textContent !== now) v.textContent = now || ''; });
  return el;
}));
const props = list => h('dl', { class: 'props' }, list.filter(x => x[1]).map(([k, v]) => h('div', {}, h('dt', {}, k), h('dd', {}, v))));
const cable = () => live?.net && (live.net.link === 0 ? 'Not connected' : !live.net.speed ? 'Connected' : live.net.speed >= 1000 ? live.net.speed / 1000 + ' Gbit/s' : live.net.speed + ' Mbit/s');
// The NAS as it stands in the room. Its lights say the same as the real ones: red as soon as there is a message
const redLight = () => (live?.alerts || []).some(t => !live.notes?.includes(t));
// `lights`: before anybody has signed in, nothing is known about the disks. Then the NAS has only these lights, "good" or "off"
function scene(lights) {
  const lamp = (kind, cx, cy, r) => s('circle', { class: 'is-' + kind, cx, cy, r });
  const slot = (bay, x) => {
    const d = inside().find(d => d.bay === bay), kind = !lights && d && health(d)[0];
    return [s('rect', { class: d || lights ? 'slot' : 'slot hollow', x, y: 12, width: 35, height: 126, rx: 5 }),
      ...(d || lights ? [s('path', { class: 'grip', d: `M${x + 9} 22h17M${x + 9} 27h17M${x + 9} 32h17` })] : []), ...(kind ? [lamp(kind + ' halo', x + 17.5, 126, 6), lamp(kind, x + 17.5, 126, 2.6)] : [])];
  };
  const box = s('svg', { class: 'nas', viewBox: '0 0 120 150', 'aria-hidden': 'true' });
  tick.push(() => {
    const now = lights || JSON.stringify([inside().map(d => [d.bay, health(d)[0]]), redLight(), live?.net?.link]);
    if (box.now === now) return;
    box.now = now;
    box.replaceChildren(s('rect', { class: 'case', x: 1, y: 1, width: 118, height: 148, rx: 13 }), ...slot(bays()[0], 36), ...slot(bays()[1], 77),
      lamp(lights || (redLight() ? 'bad' : 'good'), 18.5, 24, 2.3), lamp(lights || (live?.net?.link === 0 ? 'off' : 'good'), 18.5, 34, 2.3),
      s('circle', { class: 'grip copy', cx: 18.5, cy: 105, r: 2.6 }), s('path', { class: 'grip', d: 'M16 78h5v18h-5zM18.5 118.5v3' }), s('circle', { class: 'grip', cx: 18.5, cy: 122, r: 6 }));
  });
  // It stands in a landscape, with the sun or the moon behind the hills
  const hill = (c, d) => s('path', { class: c, d: d + 'V120H0z' });
  return h('div', { class: 'scene' }, s('svg', { class: 'land', viewBox: '0 0 340 120', preserveAspectRatio: 'none', 'aria-hidden': 'true' },
    hill('far', 'M0 52C34 30 66 26 104 46s74 30 122 8 78-32 114-14'), hill('mid', 'M0 82c46-26 88-18 132-2s88 10 124-8 56-14 84-8'), hill('near', 'M0 106c56-14 118-18 176-12s112 6 164-4')), box);
}

// How far back the graphs go, in seconds. All of them the same
const RANGES = [[600, '10 minutes', '10 minutes'], [86400, '24 hours', '24 hours']];
let range = RANGES.find(r => r[0] === store.get('range'))?.[0] || 600;
function reachBack(v) {
  range = v;
  store.set('range', v);
  document.querySelectorAll('.segments input').forEach(r => { r.checked = +r.value === v; });
  run();
  daily();
}

// Lines of the last minutes or of the day, in a box of a fixed height. `lines`: [key in `flow`, name, how to write it]. `low` to `high` is what
// is shown, `high` gets the greatest value. `tag` writes a number at the side. `mean`: each point is the mean of so many ms around it
function plot(id, label, lines, { low = 0, high, tag, unit, mean }) {
  const svg = s('svg', { role: 'img' }), tip = h('div', { class: 'tip', hidden: true }), box = h('div', { id, class: 'plot' }, svg, tip);
  const L = 32, R = 12, T = 8, B = 25;
  let aim = null;
  const around = (list, k) => { let a = 0, b = 0, sum = 0, n = 0; return list.map(f => {
    for (; b < list.length && list[b].at <= f.at + mean; b++) if (list[b][k] != null) { sum += list[b][k]; n++; }
    for (; list[a].at < f.at - mean; a++) if (list[a][k] != null) { sum -= list[a][k]; n--; }
    return { ...f, [k]: n ? sum / n : null };
  }); };
  box.seen = [];
  box.draw = () => {
    const W = box.clientWidth, H = box.clientHeight;
    if (!W) return;
    const day = range > 600, name = RANGES.find(r => r[0] === range)[2], end = day ? live?.ms || 0 : flow.at(-1)?.at || 0;
    // Only what belongs into the box, whatever the clock of the NAS did
    let seen = (day ? days : flow).filter(f => f.at <= end && end - f.at <= range * 1000);
    if (mean && !day) seen = around(seen, lines[0][0]);
    box.seen = seen;
    const most = high(Math.max(low, ...seen.flatMap(f => lines.map(l => (f.top || f)[l[0]] ?? low))));
    const at = ago => L + (W - L - R) * (1 - ago / range), x = f => at((end - f.at) / 1000), y = v => T + (H - T - B) * (1 - (Math.max(low, v) - low) / (most - low)), floor = y(low);
    const go = (points, v) => points.map((f, i) => (i ? 'L' : 'M') + x(f).toFixed(1) + ' ' + y(v(f)).toFixed(1)).join('');
    const drawn = [], lights = [];
    lines.forEach(([k], i) => {
      const c = 's' + (i + 1), runs = seen.reduce((a, f) => { f[k] == null ? a.push([]) : a.at(-1).push(f); return a; }, [[]]).filter(r => r.length > 1);
      // Where something is not known, the line has a hole
      for (const r of runs) {
        const line = go(r, f => f[k]);
        drawn.push(s('path', { class: 'area ' + c, d: line + 'L' + x(r.at(-1)).toFixed(1) + ' ' + floor + 'L' + x(r[0]).toFixed(1) + ' ' + floor + 'Z' }));
        // Up to the highest value of each minute
        if (day) drawn.push(s('path', { class: 'area high ' + c, d: line + go([...r].reverse(), f => f.top[k]).replace('M', 'L') + 'Z' }));
        drawn.push(s('path', { class: c, d: line }));
      }
      // The last point is now: a small light
      const last = seen.at(-1);
      if (last?.[k] != null) lights.push(...[8, 3.5].map(r => s('circle', { class: 'now ' + c + (r > 4 ? ' halo' : ''), cx: x(last), cy: y(last[k]), r })));
    });
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    svg.setAttribute('aria-label', label + ' in the last ' + name);
    // The hours of the clock on this device, where there is room for them
    const clock = new Date(), below = (px, where, t) => s('text', { x: px, y: H - 6, 'text-anchor': where }, t), room = W > 330;
    const times = !day ? room ? [[300, '5 minutes ago']] : [] : [1, 2, 3, 4].map(i => ((clock.getHours() % 6) + clock.getMinutes() / 60 + (i - 1) * 6) * 3600).filter(ago => at(ago) > 115 && at(ago) < W - 60).map(ago => [ago, clockAt(ago)]);
    let mark = [];
    tip.hidden = aim == null || !seen.length;
    if (!tip.hidden) {
      const f = seen.reduce((a, b) => Math.abs(x(b) - aim) < Math.abs(x(a) - aim) ? b : a), ago = Math.round((end - f.at) / 1000);
      mark = [s('line', { class: 'aim', x1: x(f), x2: x(f), y1: T, y2: floor }), ...lines.map(([k], i) => f[k] != null && s('circle', { class: 'now s' + (i + 1), cx: x(f), cy: y(f[k]), r: 4 })).filter(Boolean)];
      const when = day ? clockAt(ago) : ago < 60 ? ago + ' s ago' : Math.floor(ago / 60) + ':' + String(ago % 60).padStart(2, 0) + ' min ago';
      fill(tip, h('div', { class: 'soft' }, when), lines.map(([k, name, say], i) => h('div', {}, h('i', { class: i ? 'key up' : 'key' }), name + ' ', h('b', {}, f[k] == null ? '–' : say(f[k])),
        day && f[k] != null && h('span', { class: 'soft' }, ', up to ' + say(f.top[k])))));
      const w = tip.offsetWidth;
      tip.style.left = Math.max(0, Math.min(W - w, x(f) + 12 + w > W ? x(f) - 12 - w : x(f) + 12)) + 'px';
    }
    svg.replaceChildren(...[1, .5, 0].flatMap(p => { const v = low + (most - low) * p, to = Math.round(y(v)) + .5; return [s('line', { x1: L, x2: W, y1: to, y2: to }), s('text', { class: 'much', x: 0, y: to + 4 }, tag(v) + unit)]; }),
      ...drawn, ...times.map(([ago, t]) => below(at(ago), 'middle', t)), below(L, 'start', name + ' ago'), below(W, 'end', 'now'), ...lights, ...mark);
  };
  const point = e => { aim = e.clientX - box.getBoundingClientRect().left; box.draw(); };
  box.addEventListener('pointermove', point);
  box.addEventListener('pointerdown', point);
  box.addEventListener('pointerleave', () => { aim = null; box.draw(); });
  return box;
}

const clockAt = ago => new Date(Date.now() - ago * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });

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

// Seen from the front, if the NAS knows it. If not, nobody is sent to the wrong side
const sideOf = bay => bay > 2 || !conf?.left ? '' : bay === conf.left ? 'left' : 'right';
const bays = () => conf?.left === 2 ? [2, 1] : [1, 2];
const spots = n => n ? count(n, 'spot') : 'None';
// One disk below the other, as they stand in the NAS from left to right. Beside them, what to do and what belongs to both
function disks() {
  lookAtNew();
  const scan = conf?.scan || {}, all = inside();
  const members = new Set((live?.arrays || []).flatMap(a => a.disks));
  const broken = (live?.arrays || []).find(a => isMirror(a) && a.working < a.places);
  const alone = scan.mode === 'single' && scan.data === 'ok';
  const wanted = (broken || alone) && !broken?.work;
  const free = d => wanted && !members.has(d.dev) && (scan.disks || []).some(x => x.dev === d.dev && x.state !== 'member');
  const keep = kept(), who = keep?.match(/^(Disk \d|The disk with the serial number ending in \w+)/)?.[0] || 'the disk', gone = all.find(d => gaveUp(d) && !keeper(d)), fresh = !/ is back\./.test(keep) && all.find(d => free(d) && !gaveUp(d) && !keeper(d)), missing = wanted && [1, 2].find(b => !all.some(d => d.bay === b));
  const [kind, title, text] = keep ? / is back\./.test(keep) ? ['warn', who + ' is back', 'The NAS looks first whether it can read everything on the other one.'] : / without each other,/.test(keep) ? ['bad', 'Keep both disks', 'Each may have files that the other one does not have.'] : ['bad', 'Keep ' + who.toLowerCase(), 'Some files may be only on it.'] : gone ? ['bad', bayName(gone) + ' stopped working', ONE_COPY]
    : broken && !broken.work ? ['warn', fresh ? bayName(fresh) + ' is not in use' : 'One disk is missing', ONE_COPY] : ['', 'Disks', broken ? 'The second disk is being filled. Until then there is only one copy of your files.' : layout(scan).replace(SAME, '')];
  const vacant = bay => scan.looking ? ['Looking for disks…', 'One can need up to a minute to get going.', meter('Looking').set()]
    : [all.length ? 'No disk ' + bay : 'No disk', alone ? 'Push in a second disk to keep a copy of everything.' : missing ? 'Push in a new disk, at least as large as the other one.' : 'Push one in until it clicks.'];
  const others = all.filter(d => d.bay > 2).map(tray);
  return [head(title, text, null, kind && icon(kind, '1.5715rem')), h('div', { class: 'two' },
    h('div', { class: 'col' }, bays().map(bay => {
      const d = all.find(d => d.bay === bay);
      if (d) return tray(d);
      const [title, text, more] = vacant(bay);
      return h('section', { class: 'card tray vacant' }, h('div', { class: 'name' }, pic('disks'), h('div', { class: 'grow' }, h('h2', {}, title), h('small', { class: 'bay' }, bayAt(bay)))), h('p', { class: 'soft' }, text), more);
    }), others),
    h('div', { class: 'col' }, help(gone, fresh, missing, alone, keep), storage(), mirror(), sticks()))];
}
const bayAt = bay => bay > 2 ? '' : sideOf(bay) ? sideOf(bay) + ' bay' : 'bay ' + bay;
// Files of ours that are not in use now. To erase them is not beside the button that keeps them
const adopt = async d => {
  const r = await change(['disks', 'adopt', d.detail]);
  r.ok ? await poll() : say(r.text, 'bad');
  return r.ok;
};
const hidden = b => h('details', { class: 'slim gap' }, h('summary', {}, 'I do not need my files any more', pic('down')), h('div', { class: 'acts' }, b));
// One step after the other, for somebody who has never done it
function help(gone, fresh, missing, alone, keep) {
  const card = (...kids) => h('section', { class: 'card' }, h('h2', {}, 'What to do now'), kids);
  const at = bay => 'disk ' + bay + (sideOf(bay) && ', at the ' + sideOf(bay));
  const use = () => button('Use this disk', () => { eraser('repair', [fresh.dev]); }, 'main', { id: 'repair' });
  // The NAS knows which files and since when, and its message has the steps. They must be the same ones here, and nothing beside them
  if (keep) {
    // "Disk 1. 2. Shut": the number of a step comes after a full stop
    const list = keep.split(/\. [1-9]\. /).slice(1).map(t => t.replace(/\.?$/, '.'));
    return card(h('p', { class: 'soft' }, keep.split(/ 1\. /)[0]), list.length > 0 && h('ol', { class: 'steps' }, list.map(t => h('li', {}, h('span', {}, t)))), fresh && use());
  }
  const old = fresh && conf.scan.disks.find(d => d.dev === fresh.dev && d.files);
  if (old && old.state === 'unknown') return card(h('p', { class: 'soft' }, bayName(fresh) + ' cannot be read at an important place, and may have files. Restart the NAS first.'),
    hidden(button('Erase this disk', () => { eraser('repair', [fresh.dev]); })));
  if (old) return card(h('p', { class: 'soft' }, bayName(fresh) + ' has files that are not in use. To see them, start the NAS with it alone.'),
    alone && button('Open its files', () => adopt(old), 'main'), hidden(button('Erase this disk', () => { eraser('repair', [fresh.dev]); })));
  if (fresh) return card(h('p', { class: 'soft' }, bayName(fresh) + ' is not in use yet. ' + (alone ? 'It can keep a second copy of everything.' : 'It can take the place of the missing one.')),
    use());
  const other = inside().find(d => d !== gone && d.bay !== missing), size = other ? label(other.bytes) + ' or larger, until it clicks.' : 'Until it clicks.';
  // About 100 MB/s
  const hours = other && Math.max(1, Math.round(other.bytes / 1e8 / 3600));
  const back = [h('b', {}, 'Come back to this page'), h('small', {}, 'It asks you once, then copies everything by itself' + (hours ? ': about ' + many(hours, 'hour') + ', longer while you use it.' : '.'))];
  const steps = list => h('ol', { class: 'steps' }, list.map(kids => h('li', {}, h('span', {}, kids))));
  // The number on the label is the last word: nobody should take out the good one
  const onLabel = d => d?.health?.serial ? 'Look at its label: the serial number ends in ' + d.health.serial.slice(-4) + '. ' : '';
  if (gone) return card(steps([[h('b', {}, 'Pull out ' + at(gone.bay)), h('small', {}, onLabel(gone) + 'The NAS can stay on.' + (other ? ' Your files are safe on disk ' + other.bay + '.' : ''))], [h('b', {}, 'Push in a new disk'), h('small', {}, size)], back]),
    button('Try the old disk again', () => { retry(gone); }, '', { id: 'again' }));
  return missing && !alone && card(steps([[h('b', {}, 'Push in a new ' + at(missing)), h('small', {}, size + ' The NAS can stay on.')], back]));
}
function storage() {
  const rows = h('div');
  tick.push(() => {
    const v = live?.volumes || [], now = JSON.stringify(v);
    if (rows.now === now) return;
    rows.now = now;
    fill(rows, v.map(([used, all], i) => {
      const bar = meter('Storage' + (v.length > 1 ? ' ' + (i + 1) : '')).set(all ? Math.min(100, used / all * 100) : 0);
      bar.classList.toggle('hot', used / all > .9);
      return [h('div', { class: 'head' }, h('h2', {}, v.length > 1 ? 'Storage ' + (i + 1) : 'Storage'), h('span', { class: 'soft' }, space(used).replace(space(all).replace(/^[\d.,]+/, ''), '') + ' of ' + space(all) + ' used')), bar];
    }));
  });
  return (live?.volumes || []).length > 0 && h('section', { class: 'card' }, rows);
}
// When a stick is copied: [what the NAS stores, the choice, what it means, in the Settings: short, or a phone has no room for the title]. The button on the front always works, as the one here
const USB = [['button', 'With the button on the front', 'The button compares every file completely. That takes longer, and finds any difference.', 'By button'], ['plugged', 'Also as soon as it is plugged in', 'By itself. A file with the same size and date as on the NAS counts as copied.', 'By itself']];
const usbNow = () => USB.find(u => u[0] === conf?.conf?.usb) || USB[0];
function sticks() {
  const all = plugged(), last = conf?.usb, self = usbNow()[0] === 'plugged';
  const when = last && new Date(last.at * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' });
  return h('section', { class: 'card' }, h('div', { class: 'head' }, h('h2', {}, all.length > 1 ? 'USB sticks' : 'USB stick')),
    all.length ? h('div', { class: 'rows' }, all.map(([place, name, size]) => h('div', {}, pic('usb'), h('div', { class: 'grow' }, h('b', {}, safe(name)), h('small', { class: 'soft' }, label(size))), button('Open', () => visit([place]), 'small', { id: 'open ' + place, 'aria-label': 'Open ' + safe(name) }))))
      : h('p', { class: 'soft' }, self ? 'Push in a USB stick: what is new on it is copied to the NAS.' : 'Push one in to see here what is on it. The copy button next to it copies all of it.'),
    last && h('p', { class: 'last gap' }, !last.ok && icon('warn', '1rem'), ' ', when + ': ' + last.text),
    all.length > 0 && [h('p', { class: 'soft gap' }, 'As with the button on the front, all of it is copied, and every file compared completely.'), work(button('Copy all to the NAS', async () => { const r = await change(['usb', 'copy']); if (!r.ok) say(r.text, 'warn'); await poll(); }, '', { id: 'usb' }), 'usb')]);
}
// A button that starts a job shows that it works until the job is over
function work(b, name) {
  let was = false;
  b.sync = () => {
    const on = live?.job?.name === name && live.job.state === 'run';
    if (on) b.setAttribute('aria-busy', b.busy = true);
    else if (was) { b.busy = false; b.removeAttribute('aria-busy'); }
    was = on;
  };
  tick.push(b.sync);
  return b;
}

const SAME = 'Both disks hold the same files.';
function layout(scan) {
  if (!live?.volumes.length) return 'The disks are not available.';
  const a = live.arrays.find(x => isMirror(x) || x.level === 'raid0');
  if (a?.work?.kind === 'resync' && !conf?.check) return 'Both disks are being made equal. After that, one disk can fail.';
  if (a && isMirror(a)) return a.working < a.places ? 'A mirror with one disk missing. There is only one copy of your files.' : SAME;
  if (a) return 'Big: both disks work as one. If one fails, everything is lost, so keep a copy somewhere else.';
  if (live.volumes.length > 1 || scan.mode === 'separate') return 'Separate: each disk has its own folders. If one fails, you lose what was on it.';
  return 'One disk. If it fails, you lose what is on it.';
}

function tray(d) {
  const i = d.health || {}, gone = gaveUp(d), kind = health(d)[0];
  const list = [['In use for', i.hours != null && span(i.hours * 3600)], ['Bad spots', i.moved != null && spots(i.moved)], ['Unsure spots', i.waiting ? spots(i.waiting) : null],
    ['Model', i.model || d.model], ['Serial number', i.serial && h('code', {}, i.serial)]];
  const size = h('small'), said = h('small', { role: 'status' }, gone && 'Since ' + day(gone)), warm = h('p', { class: 'num' }), mark = h('span', { class: 'state' });
  const reach = h('small'), curve = spark('d' + d.bay, 'Temperature of ' + bayName(d).toLowerCase(), reach);
  const test = !gone && work(button('Test the speed', async () => {
    const r = await change(['disks', 'speed', d.dev]);
    said.textContent = r.ok ? '' : r.text;
    await poll();
  }, 'small', { id: 'speed-' + d.dev }), 'speed');
  tick.push(() => {
    const asleep = live?.sleep?.[d.dev] === 'asleep', filled = live?.arrays.some(a => a.work?.kind === 'recovery' && a.disks.at(-1) === d.dev);
    size.textContent = label(d.bytes) + (asleep ? ', asleep' : '') + (d.bay < 3 ? ', ' : '');
    const [k, text] = filled && kind !== 'bad' ? ['info', 'Being filled'] : health(d);
    if (mark.now !== text) { mark.now = text; fill(mark, icon(k), text); }
    // A disk that sleeps is not asked how warm it is
    const t = asleep ? null : i.temp;
    if (warm.now !== t) { warm.now = t; fill(warm, t == null ? '–' : t, h('small', {}, '°C')); }
    const r = live?.job?.name === 'speed' && live.job.result;
    if (r?.dev === d.dev) said.textContent = 'Reads ' + Math.round((r.start + r.middle + r.end) / 3) + ' MB/s on average';
  });
  return h('section', { class: 'card tray' + (kind === 'bad' ? ' bad' : ''), 'aria-label': bayName(d) },
    h('div', { class: 'name' }, pic('disks'), h('div', { class: 'grow' }, h('h2', {}, bayName(d)), size, h('small', { class: 'bay' }, bayAt(d.bay))), mark),
    h('div', { class: 'facts' }, props(list), h('div', { class: 'heat' }, h('div', {}, h('small', {}, 'Temperature'), warm), curve, reach)),
    h('div', { class: 'end' }, test, said));
}
// The last 24 hours of one value as a small line. The lowest and the highest go into `reach`. Points of a quarter of an hour, so
// that one degree more or less does not make stairs
function spark(k, name, reach) {
  const svg = s('svg', { role: 'img' }), box = h('div', { class: 'plot' }, svg);
  tick.push(() => {
    const W = box.clientWidth, H = box.clientHeight, end = live?.ms || 0, sums = new Map();
    if (!W) return;
    for (const f of days) if (f[k] != null && f.at <= end) {
      const at = Math.floor(f.at / 9e5), [n, sum] = sums.get(at) || [0, 0];
      sums.set(at, [n + 1, sum + f[k]]);
    }
    const p = [...sums].map(([at, [n, sum]]) => [at, sum / n]), v = p.map(x => x[1]), low = Math.min(...v), high = Math.max(...v);
    const said = p.length ? reachOf(Math.round(low), degrees(high)) : '';
    svg.setAttribute('aria-label', name + (said && ' in the last 24 hours: ' + said));
    reach.textContent = said && said + ' in 24 hours';
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    if (p.length < 2) return svg.replaceChildren();
    // At least 4 degrees from top to bottom, or one more or less would look like a mountain
    const room = Math.max(4, high - low + 1), base = (high + low - room) / 2;
    const last = p.at(-1)[0], x = at => 2 + (W - 9) * (1 - (last - at) / 96), y = v => 5 + (H - 12) * (1 - (v - base) / room);
    // Where it slept, the line has a hole
    const runs = p.reduce((a, q, i) => { i && q[0] - p[i - 1][0] < 3 ? a.at(-1).push(q) : a.push([q]); return a; }, []);
    const go = r => r.map(([at, v], i) => (i ? 'L' : 'M') + x(at).toFixed(1) + ' ' + y(v).toFixed(1)).join('');
    svg.replaceChildren(...runs.flatMap(r => [s('path', { class: 'area s1', d: go(r) + 'L' + x(r.at(-1)[0]).toFixed(1) + ' ' + H + 'L' + x(r[0][0]).toFixed(1) + ' ' + H + 'Z' }), s('path', { class: 's1', d: go(r) })]),
      ...[5.5, 2.5].map(r => s('circle', { class: 'now' + (r > 3 ? ' halo' : ''), cx: x(last), cy: y(v.at(-1)), r })));
  });
  return box;
}

function mirror() {
  if (!live?.arrays.some(isMirror)) return null;
  const { evened, evened_time: at } = conf?.scan || {}, even = evened > 0 && at > 0;
  // By itself on the first Sunday of a month, early in the morning
  const first = (y, m) => { const d = new Date(y, m, 1, 5); d.setDate(1 + (7 - d.getDay()) % 7); return d; };
  const now = new Date(), next = [0, 1].map(i => first(now.getFullYear(), now.getMonth() + i)).find(d => d > now);
  const rest = h('div', {}, props([['Last time', conf?.check ? day(conf.check) : 'Not yet'], ['Next time', next.toLocaleDateString('en-GB', { day: 'numeric', month: 'long' })], ['Result', conf?.check && !even && !redLight() && 'No difference']]), even && h('p', { class: 'soft note' }, 'On ' + day(at) + ' it evened out ' + count(evened, 'place') + '. That is normal.'));
  const check = button('Compare now', async () => {
    const r = await change(['disks', 'check']);
    if (!r.ok) say(r.text, 'warn');
    await poll();
  }, '', { id: 'check' });
  const card = h('section', { class: 'card' }, h('div', { class: 'head' }, h('h2', {}, 'Mirror'), h('small', {}, 'Compared every month')), rest, check, progress('busy'));
  tick.push(() => {
    const m = live.arrays.find(isMirror);
    rest.hidden = check.hidden = !!m?.work;
    card.hidden = !m?.work && !(m?.working >= m?.places);
  });
  return card;
}

// Lists what will be erased and wants a typed word. After the setup it also wants the password
const eraser = (mode, devs, done) => dialog(devs.length > 1 ? 'Erase both disks?' : 'Erase this disk?', (shut, d) => {
  const box = h('div', { class: 'body' }, h('p', {}, 'Looking at the disks…'), meter('Looking').set());
  (async () => {
    const r = await change(['disks', 'plan', mode, ...devs]);
    if (!d.isConnected) return;
    if (!r.ok) return fill(box, h('p', { class: 'error', role: 'alert' }, r.text));
    const plan = JSON.parse(r.text);
    // The helper knows which word it wants: a longer one for disks with files of ours that are not in use
    const word = field('Type ' + plan.word + ' to go on', { required: true, autocapitalize: 'characters' }, '', v => v.trim() !== plan.word && 'Type ' + plan.word + '.');
    const pw = me.phase === 'ready' && password('Your password', 'current-password');
    box.replaceWith(form(h('div', { class: 'body' }, h('div', { class: 'warned' },
      h('b', {}, 'Everything on ' + (plan.disks.length > 1 ? 'these disks' : 'this disk') + ' will be gone for good:'),
      h('ul', {}, plan.disks.map(d => h('li', {}, bayName(d) + ', ' + label(d.bytes) + ': ', h('b', {}, { blank: 'empty', feather: 'data from an earlier featherNAS', unknown: 'may have files, but cannot be read' }[d.state] || (d.detail ? 'has data (' + d.detail + ')' : 'has data')),
        h('br'), h('small', {}, d.model + (d.serial ? ', serial number ' + d.serial : '')))))), word, pw && owner(me.user), pw), windowFoot(shut, submit('Erase', 'danger')), async () => {
      const r = await change(['disks', 'create', plan.token, word.text()], pw ? pw.input.value : '');
      if (!r.ok) return r.text;
      if (done) await done(); else await refresh();
      shut();
      poll();
    }));
    focusFirst(d, 'input', d.querySelector('h2'));
  })();
  return box;
});

// --- Folders and people ---------------------------------------------------------------------------------------------

const words = picks => Object.entries(picks).map(([k, el]) => k + '=' + el.value);
// One dropdown per name, for the access to a folder or of a person
const accessRows = (names, value) => {
  const picks = {};
  return [picks, names.map(n => h('div', { class: 'row' }, h('span', {}, n), picks[n] = pick('Access for ' + n, LEVELS, value(n))))];
};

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
  .replace(/[\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2060-\u2069\ufeff]|[\ud800-\udfff]/gu, '\ufffd');
// The recycle bin of all shared folders is a place of its own beside them. No folder can have this name
const BIN = ':bin';
const order = new Intl.Collator('en', { numeric: true }).compare;

const KINDS = { Picture: 'jpg jpeg jfif png gif webp avif bmp heic heif tif tiff svg raw cr2 nef arw dng', Video: 'mp4 mov avi mkv wmv m4v mpg webm mts', Music: 'mp3 flac wav m4a ogg aac wma',
  Text: 'txt md log csv', PDF: 'pdf', Document: 'doc docx odt rtf', Spreadsheet: 'xls xlsx ods', Presentation: 'ppt pptx odp', Archive: 'zip 7z rar tar gz', Program: 'exe msi apk dmg' };
// What the viewer can show: the same list as `SHOWN` in files.rs
const SEEN = 'jpg jpeg jfif png gif webp avif bmp heic heif mp4 m4v mov webm mkv txt text md markdown log csv tsv json xml yaml yml toml ini cfg conf nfo srt vtt cue m3u'.split(' ');
const ending = r => r[1].match(/[^.]\.([a-z0-9]{1,8})$/i)?.[1].toLowerCase();
const canSee = r => r[0] === 'f' && !inBin() && SEEN.includes(ending(r));
function kindOf(r) {
  if (r[0] === 's') return 'Shared folder';
  if (r[0] === 'u') return 'USB stick';
  if (r[0] === 'b') return 'Recycle bin';
  if (r[0] === 'd') return 'Folder';
  const end = ending(r);
  return Object.keys(KINDS).find(k => KINDS[k].split(' ').includes(end)) || (end ? end.toUpperCase() + ' file' : 'File');
}
const dayOf = (t, more) => new Date(t * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'short', ...more }).replace('Sept', 'Sep');
function when(t) {
  const ago = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(t * 1000).setHours(0, 0, 0, 0)) / 864e5);
  return ago === 0 || ago === 1 ? (ago ? 'Yesterday, ' : 'Today, ') + new Date(t * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : dayOf(t, new Date(t * 1000).getFullYear() === new Date().getFullYear() ? {} : { year: 'numeric' });
}

// Ends as soon as somebody has given up
const until = signal => new Promise((_, no) => { const end = () => no(new DOMException('', 'AbortError')); signal?.aborted ? end() : signal?.addEventListener('abort', end); });
// Asks for something about files. The answer comes in lines while the NAS works: lists go to `each`, the rest is joined
async function talk(word, path, more = {}, each, signal, again) {
  const used = me.token;
  const body = 'do=' + word + (path ? '&path=' + path.map(code).join('/') : '') + Object.entries(more).flatMap(([k, v]) => [v].flat().map(x => '&' + k + '=' + code(String(x)))).join('');
  let end = {};
  try {
    const r = await fetch('/api/files', { method: 'POST', body, headers: { 'X-Feather-Token': me.token }, cache: 'no-store', credentials: 'same-origin', signal });
    if (r.status === 401) { signedOut(); return { ok: false, text: SIGN_IN }; }
    if (r.status === 403 && !again && await Promise.race([renew(used), until(signal)])) return talk(word, path, more, each, signal, true);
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
    return { ...end, ok: false, text: SILENT, lost: true, stopped: e.name === 'AbortError' || !!signal?.aborted };
  }
  return 'ok' in end ? end : { ...end, ok: false, text: SILENT, lost: true };
}
// The NAS takes 128 KB and 4096 names in one request
const parts = names => {
  const all = [];
  let size = 1e9;
  for (const n of names) {
    const more = code(n).length + 6;
    if (size + more > 12e4 || all.at(-1).length > 3999) { all.push([]); size = 0; }
    all.at(-1).push(n);
    size += more;
  }
  return all;
};

// `pick`: the names that are selected. Always a new set, never changed, so one can see whether somebody chose
// something else in the meantime. `at`: the row with the frame. `fresh`: what has just been uploaded
const F = { path: null, rows: [], head: {}, by: [1, 1], pick: new Set(), fresh: new Set(), at: 0, from: 0, H: 40, sizes: new Map() };
const inBin = () => F.path[0] === BIN;
// USB sticks that are plugged in, each part of one for itself: [its name for the NAS, where a shared folder has its own, the name one sees, its
// size]. It changes when a stick is plugged in again. Nothing is read from a stick before somebody opens it, so nobody knows here what it is called
const plugged = () => (conf?.disks || []).filter(d => d.usb && d.bytes).flatMap(d => (d.parts || []).map(([part, size], i, all) => [':usb-' + part + '-' + d.seq, (d.model || 'USB stick') + (all[1] ? ', part ' + (i + 1) : ''), size]));
const onStick = () => !!F.path?.[0]?.startsWith(':usb-');
const titled = path => onStick() ? [plugged().find(u => u[0] === path[0])?.[1] || 'USB stick', ...path.slice(1)] : path;
// The name that is shown. In the recycle bin two things can have the same one, so `r[1]` is the whole place there
const shownAs = r => r[5] ?? r[1];
// Its place in the bin can have another number than the one where it was
const thrown = r => { const p = r[5] || r[1], at = p.lastIndexOf('/'); return [...r.slice(0, 4), null, p.slice(at + 1), p.slice(0, at), people().length > 1 && r[4]]; };
// Only what this person has deleted, and the choice of one, new with each visit
let deleter, byWhom;
const canWrite = () => F.path.length > 0 && F.head.can === 'write';
const picked = () => F.rows.filter(r => F.pick.has(r[1]));
const hashOf = path => '#folders' + path.map(p => '/' + code(p)).join('');
const visit = path => { location.hash = hashOf(path); };
const here = () => titled(F.path).at(-1);

const crumbs = h('nav', { class: 'path', 'aria-label': 'Where you are' }), tools = h('div', { class: 'acts' });
const lands = h('div', { class: 'lands' }), sum = h('div', { class: 'sum' });
const heads = h('div', { class: 'file heads' }), rowsBox = h('div');
const listBox = h('div', { id: 'files', class: 'list', tabindex: 0, role: 'listbox', 'aria-multiselectable': 'true' }, rowsBox);
const noneBox = h('div', { class: 'nothing' });
const side = h('aside', { class: 'side', 'aria-label': 'Properties' });
const filesView = h('div', { class: 'files' }, h('div', { class: 'top' }, crumbs, tools), h('div', { class: 'card split' }, h('section', { class: 'pane' }, heads, listBox, noneBox, lands, sum), side));
const small = () => wide('(max-width: 1199px)');

// The page: only draws again what is different, so that the place in the list stays
function folders() {
  const path = location.hash.slice(1).split('/').slice(1).filter(Boolean).map(decode), was = F.path;
  if (was && path.join('/') === was.join('/')) {
    if (!path.length) shareRows();
    if (onStick() && !plugged().some(u => u[0] === path[0])) {
      stopList?.abort();
      Object.assign(F, { rows: [], pick: new Set(), wait: false, wrong: 'The USB stick is not plugged in any more.' });
    }
    drawFiles();
    // Back from another page: much may have happened since
    if (path.length && !filesView.isConnected) loadFiles();
    return filesView;
  }
  F.path = path;
  // What was deleted last comes first there, whatever is chosen for the other lists
  F.by = inBin() ? [2, -1] : store.get('sort') || [1, 1];
  deleter = '';
  byWhom = pick('Deleted by', [['', 'Everybody'], ...people().map(u => [u, u])], '');
  byWhom.id = 'by';
  byWhom.addEventListener('input', () => { deleter = byWhom.value; loadFiles(); });
  seek.value = '';
  F.pick = new Set();
  F.fresh = new Set();
  F.at = F.from = 0;
  F.head = {};
  F.rows = [];
  listBox.scrollTop = 0;
  // Going up: the folder one comes from is selected
  loadFiles(was && was.length > path.length ? [was[path.length]] : []);
  return filesView;
}
// The name with the frame, if one has moved it or selected something
const framed = () => F.pick.size || F.at ? F.rows[F.at]?.[1] : undefined;
// With many of them one can look for a name
const seek = h('input', { id: 'seek', 'aria-label': 'Find a folder', placeholder: 'Find a folder', autocomplete: 'off', spellcheck: 'false', oninput: () => { F.pick = new Set(); shareRows(); drawFiles(); }, onkeydown: e => {
  if (e.key === 'Escape' && seek.value) { seek.value = ''; seek.dispatchEvent(new Event('input')); }
  if (e.key === 'ArrowDown' || e.key === 'Enter') { e.preventDefault(); listBox.focus(); }
} });
const seekBox = h('div', { class: 'input seek' }, pic('find'), seek), adding = button([pic('plus'), 'Add a folder'], () => { addFolder(); }, 'main', { id: 'add-folder' });
const connect = button([pic('link'), 'How to connect'], () => {
  dialog('How to connect', () => h('div', { class: 'body' }, h('p', { class: 'soft' }, 'Sign in as ' + me.user + ', with the same password as here.'), ways()));
}, 'quiet', { id: 'connect' });
function shareRows() {
  const at = framed(), text = seek.value.trim().toLowerCase();
  F.rows = shares().filter(f => f.name.toLowerCase().includes(text)).map(f => ['s', f.name, 0, 0, f]);
  if (conf.conf.can_bin && shares().some(f => f.bin) && 'recycle bin'.includes(text)) F.rows.push(['b', BIN, 0, 0, null, 'Recycle bin']);
  for (const [place, name, size] of plugged()) if (name.toLowerCase().includes(text)) F.rows.push(['u', place, 0, size, null, name]);
  sortFiles(at);
}

// Answers can arrive late: another folder may be open by then, or something else selected. So all work remembers where it
// began. `still`: nothing has changed since. `again`: reads the list once more, but only if it is this folder that is
// open, and selects `names` only if nobody has chosen something else
const begin = () => {
  const path = F.path, pick = F.pick;
  return { path, bin: !!F.head.bin, still: () => F.path === path && F.pick === pick, again: names => F.path?.join('/') === path.join('/') && loadFiles(names, pick) };
};
let stopList = null;
// Reads the list again. `select`: names that are new, they get selected. But only if nobody has selected something
// else since `was`: a key that is pressed next must mean what the person has chosen
async function loadFiles(select, was = F.pick) {
  if (!F.path) return;
  stopList?.abort();
  const stop = stopList = new AbortController(), path = F.path, got = [];
  const done = () => {
    const names = new Set(got.map(r => r[1])), mine = !select || F.pick !== was, next = (mine ? [...F.pick] : select).filter(n => names.has(n));
    const at = framed();
    F.rows = got;
    // The time belongs to these rows. While the next list is on its way, the old ones can still be deleted, also from an open menu
    got.forEach(r => r.seen = F.head.now || '');
    if (!mine || next.length < F.pick.size) F.pick = new Set(next);
    sortFiles(at);
    if (mine || !next.length) return;
    F.at = F.from = got.findIndex(r => F.pick.has(r[1]));
    toRow(F.at);
  };
  F.wait = true;
  F.wrong = '';
  F.sizes.clear();
  if (!path.length) shareRows(), got.push(...F.rows);
  else {
    drawFiles();
    let next = 0;
    const bin = inBin(), r = await talk(bin ? 'bin' : 'list', bin ? null : path, deleter && { who: deleter }, (all, head) => {
      for (const x of all) if (Array.isArray(x)) got.push(bin ? thrown(x) : x);
      F.head = head;
      // All of it has to be read before one knows which are the newest
      if (bin) return drawFiles();
      // The first part of a large folder is shown while the rest is on its way
      if (!F.rows.length || (F.part && Date.now() > next)) {
        const at = framed();
        F.part = true;
        F.rows = got.slice();
        sortFiles(at);
        drawFiles();
        next = Date.now() + 700;
      }
    }, stop.signal);
    if (r.stopped || F.path !== path) return;
    if (!r.ok) F.wrong = r.text;
    if (F.wrong && got.length) say('This list is not complete. ' + F.wrong, 'bad');
  }
  F.wait = F.part = false;
  done();
  drawFiles();
}
// The frame stays with its name
function sortFiles(at = framed()) {
  const [by, way] = F.by, rank = r => r[0] === 'b' ? 2 : r[0] === 'u' || (r[0] === 'f' && !inBin()) ? 1 : 0;
  F.rows.sort((a, b) => rank(a) - rank(b) || (by > 1 ? way * (a[by] - b[by]) : 0) || (by > 1 ? 1 : way) * order(shownAs(a), shownAs(b)) || order(a[1], b[1]));
  if (at !== undefined) F.at = F.from = Math.max(0, F.rows.findIndex(r => r[1] === at));
}

const fileIcon = r => {
  // Whoever cannot see it hears what it is
  const kind = kindOf(r), p = pic(r[0] === 'f' ? LINES[kind] ? kind : 'file' : { b: 'bin', u: 'usb' }[r[0]] || 'folders');
  if (r[0] === 's' || r[0] === 'd') p.classList.add('fold');
  p.removeAttribute('aria-hidden');
  p.setAttribute('role', 'img');
  p.setAttribute('aria-label', kind);
  p.dataset.kind = kind;
  return p;
};
const freeHere = () => F.path.length && !inBin() ? F.head.free : (live?.volumes || []).reduce((a, [used, whole]) => a + whole - used, 0);
// Who can use something, in one line. A folder without rules of its own has those of the nearest folder above that has some
const ruled = r => r[0] === 'd' && !inBin() && !onStick() && conf?.conf?.can_rules;
const placeOf = from => safe(from ? from.split('/').pop() : F.path[0]);
const whoIn = r => r[0] === 's' ? whoOpens(r[4]) : !ruled(r) ? '' : r[4] ? (whoCan(r[4].access) ? 'Only ' + whoCan(r[4].access) : 'Nobody') : 'Same as ' + placeOf(F.head.rights?.from);
// In the list only what differs: a rule of its own, or who opens a shared folder if there is more than one person
const stickSays = r => 'USB stick, ' + label(r[3]);
const whoSays = r => r[0] === 'u' ? small() && stickSays(r) : inBin() ? safe(r[6]) : r[0] === 's' ? (people().length > 1 || whoIn(r) !== 'Only you') && whoIn(r) : r[4] && whoIn(r);

function drawFiles() {
  const { path, rows, head } = F, top = !path.length, write = canWrite(), bin = inBin();
  const title = top ? 'Folders' : bin ? 'Recycle bin' : safe(here());
  const step = (name, n) => [pic('next'), n === path.length ? h('h1', {}, safe(name)) : h('a', { href: hashOf(path.slice(0, n)) }, safe(name))];
  fill(crumbs, top ? h('h1', {}, 'Folders') : h('a', { href: '#folders' }, 'Folders'), (bin ? [title] : titled(path)).map((p, i) => step(p, i + 1)));
  if (page === 'folders') setTitle(title);
  // Whoever is typing stays there
  const several = shares().length > 12;
  seekBox.hidden = !several;
  if (!top || !adding.isConnected) fill(tools, top ? [seekBox, connect, adding] : bin ? [people().length > 1 && byWhom, !deleter && !!rows.length && button('Empty', emptyAll, 'bad', { id: 'empty' })] : onStick() ? !!rows.length && button([pic('nas'), 'Copy to the NAS'], () => bringIn(picked()), 'main', { id: 'take' }) : write && [button([pic('plus'), 'New folder'], () => { newFolder(); }, '', { id: 'new' }), button([pic('send'), 'Upload'], chooseFiles, 'main', { id: 'upload' })]);
  const now = { 1: ['Z to A', 'A to Z'], 2: ['newest first', 'oldest first'], 3: ['largest first', 'smallest first'] }[F.by[0]][+(F.by[1] > 0)];
  const col = (n, text, cls) => h('button', { type: 'button', class: cls, 'aria-label': 'Sort by ' + text.toLowerCase() + (F.by[0] === n ? '. Now ' + now : ''), onclick: () => {
    F.by = [n, F.by[0] === n ? -F.by[1] : n === 1 ? 1 : -1];
    if (!bin) store.set('sort', F.by);
    listBox.scrollTop = 0;
    if (!F.pick.size) F.at = 0;
    sortFiles();
    drawFiles();
  } }, text, F.by[0] === n && pic(F.by[1] > 0 ? 'up' : 'down'));
  for (const x of [heads, listBox]) x.classList.toggle('thrown', bin);
  heads.classList.toggle('first', top);
  listBox.classList.toggle('first', top);
  for (const x of [heads, listBox]) x.classList.toggle('same', !top && !rows.some(whoSays));
  fill(heads, h('span'), col(1, 'Name'), top ? h('small', { class: 'where' }, 'Address') : [col(2, bin ? 'Deleted' : 'Changed', 'when'), col(3, 'Size', 'size')], h('small', { class: 'who' }, rows.some(whoSays) && (bin ? 'From' : 'Who can use it')), bin && h('small', { class: 'by' }, rows.some(r => r[7]) && 'Deleted by'), h('span', { class: 'dots' }));
  const many = c => rows.filter(r => c.includes(r[0])).length, files = many('f'), dirs = many('sd'), free = freeHere();
  // The empty list stays: it may have the focus while a folder is read
  heads.hidden = !rows.length;
  sum.hidden = !rows.length || F.part;
  fill(sum, h('span', {}, head.all > 1000 ? 'The newest ' + num(rows.length, 0) + ' of ' + num(head.all, 0) : [dirs || top ? count(dirs, 'folder') : '', files ? count(files, 'file') : ''].filter(Boolean).join(', ')), free > 0 && h('span', {}, space(free) + ' free'));
  listBox.setAttribute('aria-label', title);
  fill(noneBox, rows.length ? null : F.wait ? h('p', { class: 'start' }, 'Loading…' + (head.n ? ' ' + num(head.n, 0) : '')) : F.wrong ? [pic(onStick() ? 'usb' : 'folders'), h('b', {}, F.wrong)]
    : top && seek.value ? [pic('find'), h('b', {}, 'No folder with this name')]
    : top ? [pic('folders'), h('b', {}, 'No folders yet'), 'A folder is a place for files that others can open too.']
      : bin ? [pic('bin'), h('b', {}, 'Empty')]
      : [pic('folders'), h('b', {}, 'This folder is empty'), write && (wide('(hover: hover)') ? 'Drop files anywhere on this page.' : '')]);
  drawRows();
  drawSide();
}

// Only the rows that can be seen exist. So a folder with 100,000 files is as quick as one with ten
function drawRows() {
  if (!F.path) return;
  const n = F.rows.length, a = Math.max(0, Math.floor(listBox.scrollTop / F.H) - 6), b = Math.min(n, a + Math.ceil((listBox.clientHeight || 800) / F.H) + 12);
  rowsBox.style.height = n * F.H + 'px';
  rowsBox.style.paddingTop = a * F.H + 'px';
  fill(rowsBox, F.rows.slice(a, b).map((r, i) => h('div', { class: 'file', role: 'option', id: 'file-' + (a + i), 'aria-selected': String(F.pick.has(r[1])), 'aria-posinset': a + i + 1, 'aria-setsize': n, 'data-at': a + i === F.at, 'data-new': F.fresh.has(r[1]) },
    fileIcon(r), h('b', {}, safe(shownAs(r))),
    !F.path.length ? h('small', { class: 'where' }, r[0] === 'u' ? stickSays(r) : r[4] && [road([r[1]]), copyRoad(r[1])]) : [h('small', { class: 'when' }, r[2] ? when(r[2]) : ''), h('small', { class: 'size' }, (r[0] === 'f' || inBin()) && bytes(r[3]))],
    h('small', { class: 'who' }, whoSays(r) && [pic('people'), whoSays(r)]), inBin() && h('small', { class: 'by' }, r[7]),
    h('button', { type: 'button', class: 'btn quiet round dots', tabindex: -1, 'aria-label': 'More for ' + safe(shownAs(r)) }, pic('more')))));
  // With its broken pixels, or the last of many rows would be somewhere else
  const real = rowsBox.firstChild?.getBoundingClientRect().height;
  if (real && real !== F.H) { F.H = real; return drawRows(); }
  F.drawn = a;
  // As much room as the scroll bar takes, or the names would not stand above their columns
  heads.style.marginRight = listBox.offsetWidth - listBox.clientWidth + 'px';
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
  if (how === 'add') F.pick = new Set(F.pick.has(name) ? [...F.pick].filter(x => x !== name) : [...F.pick, name]);
  else if (how === 'to') F.pick = new Set(F.rows.slice(Math.min(F.from, i), Math.max(F.from, i) + 1).map(r => r[1]));
  else F.pick = new Set([name]);
  F.fresh = new Set();
  F.at = i;
  if (how !== 'to') F.from = i;
  toRow(i);
  drawRows();
  drawSide();
}
function selectNone() {
  F.pick = new Set();
  drawRows();
  drawSide();
}
function openRow(r) {
  if (!r) return;
  if (inBin()) return small() && properties([r]);
  if (r[0] === 'f') return canSee(r) ? see(r) : download([r]);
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
  if (finger && !e.target.closest('.dots, .sign')) held = setTimeout(() => { held = -1; rowMenu(rowAt(e), e); }, 500);
});
for (const t of ['pointerup', 'pointercancel', 'pointermove', 'scroll']) listBox.addEventListener(t, e => {
  if (held > 0 && (t !== 'pointermove' || Math.hypot(e.movementX, e.movementY) > 3)) { clearTimeout(held); held = 0; }
});
listBox.addEventListener('click', e => {
  if (held === -1) return void (held = 0);
  if (e.target.closest('.sign')) return;
  const i = rowAt(e), r = F.rows[i];
  if (!r) return selectNone();
  if (e.target.closest('.dots')) return rowMenu(i, e);
  if (finger) {
    if (canSee(r) || (r[0] !== 'f' && !inBin())) return openRow(r);
    select(i);
    return small() && properties([r]);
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
// A held key moves on, but it does things only once
const ONCE = ['Enter', ' ', 'Delete', 'Backspace', 'F2', 'Escape'];
addEventListener('keydown', e => { if (e.repeat && ONCE.includes(e.key) && !e.target.matches?.('input')) { e.preventDefault(); e.stopPropagation(); } }, true);
const listKeys = e => {
  const n = F.rows.length, page = Math.floor(listBox.clientHeight / F.H) - 1, ctrl = e.ctrlKey || e.metaKey;
  const to = { ArrowDown: F.pick.size ? F.at + 1 : F.at, ArrowUp: F.at - 1, Home: 0, End: n - 1, PageDown: F.at + page, PageUp: F.at - page }[e.key];
  // The frame may be on another row than the only one that is selected
  const all = picked(), r = all.length === 1 ? all[0] : all.find(x => x === F.rows[F.at]), i = Math.max(0, Math.min(n - 1, to));
  if (e.altKey && e.key === 'ArrowUp') goUp();
  else if (to !== undefined && ctrl && !e.shiftKey) { F.at = i; toRow(i); drawRows(); }
  else if (to !== undefined) select(i, e.shiftKey ? 'to' : '');
  else if (e.key === 'Enter' && r) openRow(r);
  else if (e.key === 'Backspace') goUp();
  else if (e.key === 'Escape') selectNone();
  else if (e.key === ' ' && Date.now() - lookedAt > 700) select(F.at, ctrl ? 'add' : '');
  else if (ctrl && e.key.toLowerCase() === 'a') { F.pick = new Set(F.rows.map(x => x[1])); drawRows(); drawSide(); }
  else if (e.key === 'F2' && all.length === 1) renameRow(r);
  else if (e.key === 'Delete' && all.length && (canWrite() || inBin() || !F.path.length)) removeRows(all);
  else if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) rowMenu(F.at, document.getElementById('file-' + F.at)?.getBoundingClientRect());
  else if (e.key.length === 1 && !ctrl && !e.altKey) {
    const k = e.key.toLowerCase(), find = (word, from) => {
      looking = word;
      for (let i = 0; i < n; i++) if (shownAs(F.rows[(from + i) % n]).toLowerCase().startsWith(word)) return select((from + i) % n) || true;
    };
    // What was typed quickly belongs together. If nothing begins like that, the last letter counts alone
    if (!(Date.now() - lookedAt < 700 && find(looking + k, F.at))) find(k, F.at + (F.pick.size ? 1 : 0));
    lookedAt = Date.now();
  } else return;
  e.preventDefault();
};
listBox.addEventListener('keydown', listKeys);
// Also after a press beside the list, for example on a button of the properties
addEventListener('keydown', e => {
  if (e.defaultPrevented || page !== 'folders' || listBox.contains(e.target) || !main.isConnected || document.querySelector('dialog') || e.target.matches('input')) return;
  if (!((e.ctrlKey || e.metaKey) && e.key === 'a') && !['ArrowDown', 'ArrowUp', 'Backspace', 'Delete', 'F2', 'Escape'].includes(e.key)) return;
  listBox.focus();
  listKeys(e);
});

// --- What one can do with them ---

// [text, what it does, key]. All of it is for `all`, the rows that were on the screen, whatever is selected later
function deeds(all) {
  const r = all[0], one = all.length === 1, share = one && r[0] === 's', write = canWrite(), take = onStick() && ['Copy to the NAS', () => bringIn(all)];
  if (inBin()) return all.length ? [['Put back', () => putBack(all)], ['Delete', () => removeRows(all), 'Del']] : [];
  if (one && r[0] === 'b') return [['Open', () => openRow(r), 'Enter'], ['Empty', emptyAll]];
  if (!all.length) return write ? [['New folder', newFolder], ['Upload', chooseFiles]] : F.path.length ? take && F.rows.length ? [take] : [] : [['Add a folder', addFolder]];
  if (one && r[0] === 'u') return [['Open', () => openRow(r), 'Enter'], ['Copy to the NAS', () => bringIn(all)], ['Download', () => download(all)]];
  if (!F.path.length) return share ? [['Open', () => openRow(r), 'Enter'], ['Download', () => download(all)], ...(r[4].editable ? [['Who can use it', () => whoWindow(r)], conf.conf.can_bin && ['Recycle bin', () => binWindow(r[4])], ['Rename', () => renameRow(r), 'F2'], ['Remove', () => removeRows(all), 'Del']] : [])].filter(Boolean) : [];
  return [
    one && (r[0] !== 'f' || canSee(r)) && ['Open', () => openRow(r), 'Enter'],
    take,
    ['Download', () => download(all)],
    one && write && ['Rename', () => renameRow(r), 'F2'],
    write && ['Delete', () => removeRows(all), 'Del'],
    one && ruled(r) && ['Who can use it', () => whoWindow(r)],
  ].filter(Boolean);
}
function rowMenu(i, at) {
  if (i < 0) selectNone(); else if (!F.pick.has(F.rows[i][1])) select(i);
  const all = picked(), list = deeds(all);
  if (all.length && small()) list.push(['Properties', () => properties(all)]);
  if (!list.length || !at) return;
  const x = at.clientX ?? at.left + 40, y = at.clientY ?? at.bottom;
  listBox.focus();
  menu(all.length === 1 ? safe(shownAs(all[0])) : all.length ? all.length + ' selected' : 'Folder', list, listBox, { left: x, right: x, top: y, bottom: y, width: 0, about: all.length });
}

function chooseFiles() {
  const at = begin();
  const input = h('input', { type: 'file', multiple: true, class: 'sr', tabindex: -1, 'aria-hidden': 'true', onchange: () => {
    upload([...input.files].map(file => ({ dir: at.path, name: file.name, file })), at);
    input.remove();
  } });
  document.body.append(input);
  input.click();
}

// Names that Windows cannot use. A file with one of them could not be opened there
const badName = v => /[\\/:*?"<>|]/.test(v) ? 'These signs do not work in Windows: \\ / : * ? " < > |' : /[. ]$/.test(v) ? 'A name cannot end with a dot or a space.'
  : /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(v) ? 'Windows keeps this name for itself.' : new TextEncoder().encode(v).length > 240 && 'This name is too long.';
// After a change: news at once, then the new list. `at`: where it began
async function after(r, shut, at, select, text) {
  if (!r.ok) return r.text;
  shut();
  await at.again(select);
  if (text) say(text);
}
const newFolder = (at = begin()) => dialog('New folder', shut => {
  const name = field('Name', { maxlength: 200, required: true, autocapitalize: 'words' }, '', v => badName(v.trim()));
  return form(h('div', { class: 'body' }, name), windowFoot(shut, submit('Make it')), async () => after(await talk('new', at.path, { name: name.text() }), shut, at, [name.text()]));
}, TYPE);

function renameRow(r) {
  const share = r[0] === 's', at = begin();
  if (share ? !r[4].editable : !canWrite()) return;
  const d = dialog('Rename', shut => {
    const name = field('Name', { value: r[1], maxlength: share ? 32 : 200, required: true }, '', v => v !== shown && badName(v.trim())), shown = name.input.value;
    return form(h('div', { class: 'body' }, name), windowFoot(shut, submit('Rename')), async () => {
      const to = name.text();
      if (name.input.value === shown) return shut();
      if (share) return apply(() => { if (at.still()) { F.pick = new Set([to]); drawFiles(); } shut(); }, 'Renamed.', [['share', 'rename', r[1], to]]);
      const done = await talk('name', at.path, { name: r[1], to });
      if (!done.ok || !at.still()) return after(done, shut, at);
      // The next key must not mean the old name while the list is read again
      r[1] = to;
      F.pick = new Set([to]);
      return after(done, shut, begin(), [to]);
    });
  }, TYPE);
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
// Whoever deletes several things sees which ones, with their whole names
const nameList = (all, most = 1000) => h('ul', { class: 'names', tabindex: 0 }, all.slice(0, most).map(n => h('li', {}, safe(n))), all.length > most && h('li', {}, 'and ' + num(all.length - most, 0) + ' more'));
const which = all => all.length > 1 && nameList(all.map(shownAs), 100);
const what = all => all.length === 1 ? safe(shownAs(all[0])) : count(all.length, 'thing');

// Deleting (`del`, and `gone` out of the recycle bin), putting back (`back`) and taking a deletion back (`undo`). Long lists go in several requests, but
// with one `id`, so one Undo is for all of it. The NAS may ask something, and may have to leave some things where they are
async function moving(word, path, names, more, show, signal) {
  const all = { ok: true, undo: '', text: '', stopped: false, lost: false, place: '' };
  // Without a path these are things in the recycle bin
  const key = path ? 'name' : 'thing', back = /back|undo/.test(word);
  let before = 0;
  for (const name of names ? parts(names) : [[]]) {
    const go = extra => talk(word, path, { ...more, [key]: name, ...extra }, (_, now) => show(before + (now.n || 0)), signal);
    let r = await go();
    all.undo = r.undo || all.undo;
    if (r.ask) {
      if (!await really(back ? 'Put it back?' : 'Delete for good?', r.ask)) return { ...all, ok: false, text: back ? 'The rest stays in the recycle bin.' : before ? 'The rest was not deleted.' : 'Nothing was deleted.' };
      r = await go({ sure: 1 });
    }
    before += name.length;
    all.undo = r.undo || all.undo;
    all.place = r.place || all.place;
    if (r.ok) continue;
    all.ok = false;
    all.text ||= r.text || '';
    all.stopped ||= !!r.stopped;
    all.lost ||= !!r.lost;
    // What could not be moved is named, the rest goes on. Everything else is a reason to stop
    if (r.lost || !r.left) break;
  }
  return all;
}
const really = (title, text) => new Promise(done => {
  sure(title, text, 'Yes', shut => { done(true); shut(); }, true).answer = () => done(false);
});

function removeRows(all) {
  const f = all[0]?.[4];
  if (!all.length) return;
  if (!F.path.length) {
    if (all.length > 1 || !f?.editable) return;
    return sure('Remove ' + f.name + '?', ['Nobody will be able to open it any more.', 'Its files stay on the disk. Add a folder named ' + f.path.split('/').pop() + ' to get them back.'], 'Remove', shut =>
      apply(shut, f.name + ' is removed.', [['share', 'remove', f.name]]), true);
  }
  const names = all.map(r => r[1]), at = begin(), { path } = at, out = inBin(), seen = all[0].seen;
  const go = async how => {
    const stop = new AbortController(), b = busy('Deleting', () => stop.abort()), gone = new Set(names), part = F.wait;
    const next = F.rows[F.rows.findLastIndex(r => gone.has(r[1])) + 1];
    // They are gone from the list at once. If something goes wrong, the list is read again.
    // Only the frame goes to the next one: a second press by mistake must not delete that too
    F.rows = F.rows.filter(r => !gone.has(r[1]));
    F.pick = new Set([...F.pick].filter(n => !gone.has(n)));
    F.at = F.from = Math.max(0, next ? F.rows.indexOf(next) : F.rows.length - 1);
    drawFiles();
    // One number for all of it, made here: so it can also be taken back after Cancel
    const id = [...crypto.getRandomValues(new Uint8Array(16))].map(x => x.toString(16).padStart(2, '0')).join('');
    const r = await moving(out ? 'gone' : 'del', out ? null : path, names, how === 'bin' ? { how, id } : out ? { seen } : { how }, n => b.set(null, 'Deleting', n && count(n, 'file')), stop.signal);
    b.end();
    const back = async () => {
      const now = begin(), b = busy('Putting back');
      listBox.focus();
      const r = await moving('undo', null, null, { id }, n => b.set(null, 'Putting back', n && count(n, 'file')));
      b.end();
      r.ok ? say('Everything is back.') : say(r.text || 'Not everything is back.', 'warn', true, (r.undo || r.lost) && ['Try again', back]);
      if (now.path.join('/') === path.join('/')) now.again(names); else at.again();
    };
    const undo = how === 'bin' && (r.undo || r.lost) && ['Undo', back];
    if (r.ok) say(how === 'bin' ? what(all) + ' moved to the recycle bin.' : 'Deleted.', 'good', false, undo);
    else if (r.stopped) say(how === 'bin' ? 'Stopped. Some of it may be in the recycle bin.' : 'Stopped. Some of it may be deleted.', 'info', true, undo);
    else say(r.text, 'bad', true, undo);
    // `part`: the rest of the list was still on its way, and that brings them back
    if (!r.ok || part || path.length === 1 || F.path !== path) at.again();
  };
  if (F.head.bin) return go('bin');
  return void sure('Delete ' + what(all) + ' for good?', [which(all), ...out ? ['This cannot be undone.'] : ['This folder has no recycle bin, so this cannot be undone.', 'You can switch one on in the properties of ' + safe(path[0]) + '.']], 'Delete', shut => { shut(); go('gone'); }, true);
}
async function putBack(all) {
  const at = begin(), b = busy('Putting back');
  const r = await moving('back', null, all.map(x => x[1]), {}, n => b.set(null, 'Putting back', n && count(n, 'file')));
  b.end();
  r.ok ? say(what(all) + (all.length === 1 ? ' is back in ' + safe(r.place || all[0][6]) + '.' : ' are back where they were.')) : say(r.text || 'Not everything is back.', 'warn');
  at.again();
}

async function download(all, path = F.path) {
  // Everything that is selected: the folder itself is a shorter way to say that. One file alone is never a zip
  const some = all.length === 1 || all.length < F.rows.length || !F.rows.includes(all[0]) || !path.length ? all.map(r => r[1]) : [];
  if (parts(some).length > 1) return say('That is too much to choose one by one. Download the whole folder instead.', 'warn');
  const r = path.length ? await talk('get', path, { name: some }) : await talk('get', [all[0][1]]);
  if (!r.ok) return say(r.text, 'bad');
  h('a', { href: '/get/' + r.id, download: true }).click();
}

// Pictures, videos and texts open in a window over the page. It is a script of its own, viewer.js, which comes when somebody opens
// the first one
let viewer = null;
// Asks for a script until it has come, and then never again
const once = go => { let on; return () => on ||= go().then(why => { if (why) on = null; return why; }); };
const needViewer = once(() => bring('/viewer-@MORE@.js', () => viewer));
async function see(r) {
  const { path } = F, why = await needViewer();
  if (why) say(why === 'old' ? 'This page is from before an update. Load it again to look at files.' : SILENT, 'warn', true, ['Download', () => download([r], path)]);
  else if (page === 'folders' && F.path === path && !document.querySelector('dialog')) viewer.open(r);
}
// What somebody has chosen on a USB stick goes into a folder on the NAS. That is a script of its own, stick.js. `taken`: where the last copy went
let takeOff = null, taken = null;
const needStick = once(() => bring('/stick-@MORE@.js', () => takeOff));
async function bringIn(all) {
  const { path } = F, why = await needStick();
  if (why) say(why === 'old' ? 'This page is from before an update. Load it again to copy from the stick.' : SILENT, 'warn');
  else if (page === 'folders' && F.path === path) takeOff(all);
}
// A small preview at the end of the properties, for one picture. Nothing for anything else
let glancing = 0;
function glance(r) {
  clearTimeout(glancing);
  if (viewer) return viewer.glance(r);
  if (r && canSee(r) && kindOf(r) === 'Picture') glancing = setTimeout(async () => {
    // Drawn again only if nobody is at a button there
    if (!await needViewer() && F.path && !side.contains(document.activeElement)) drawSide();
  }, 400);
}

// --- Properties ---

let stopCount = null;
function drawSide() {
  if (!small()) fill(side, about(picked()));
  else if (side.firstChild) { stopCount?.abort(); fill(side, null); }
}
// A tablet that is turned: there must never be a panel for something else than what is selected
// The page People has the open person beside the list, or in a window
let thin = small();
addEventListener('resize', () => {
  if (thin === (thin = small())) return;
  if (F.path) drawSide();
  if (page === 'people' && main.isConnected) frame();
});
const properties = all => dialog(what(all), () => h('div', { class: 'body side' }, about(all, true)));
function about(all, sheet) {
  stopCount?.abort();
  const r = all[0], one = all.length === 1, path = one ? [...F.path, r[1]] : F.path, look = !sheet && glance(one && r);
  const named = (row, name) => !sheet && h('div', { class: 'named' }, fileIcon(row), h('h2', {}, name));
  const where = () => h('div', { class: 'addr' }, road(path), copySign(address(path.join(/Win/.test(navigator.userAgent) ? '\\' : '/')).replace(/[\\/]$/, ''), undefined, 'Copy the address'));
  // The panel is drawn again after every change. With a name, a button gets the focus back
  const id = t => sheet ? {} : { id: 'side ' + t };
  const list = l => h('dl', { class: 'props' }, l.filter(x => x && x[1]).map(([k, v, go]) => h('div', {}, h('dt', {}, k),
    h('dd', {}, go ? h('button', { type: 'button', ...id(k), 'aria-label': k + ': ' + v, onclick: e => { e.currentTarget.focus({ preventScroll: true }); go(); } }, h('span', {}, v), pic('next')) : v))));
  // Nothing is selected: where one is
  if (!all.length) return !F.wrong && !inBin() && [F.path.length ? named(['d', here()], safe(here())) : h('div', { class: 'named' }, pic('nas'), h('h2', {}, host())), !onStick() && where(),
    F.head.can === 'read' && h('small', {}, onStick() ? '“Copy to the NAS” takes what you select, or else everything here. On the stick, nothing is ever changed.' : 'You can look at this folder, but not change it.')];
  const deed = h('div', { class: 'deeds' }, deeds(all).filter(d => !/^(Open|Who|Recycle)/.test(d[0]))
    .map(([t, go]) => button(t, () => { if (sheet) document.querySelector('dialog')?.shut(); go(); }, /^(Del|Rem|Emp)/.test(t) ? 'bad' : '', id(t))));
  if (!one) {
    const files = all.filter(x => x[0] === 'f').length, dirs = all.length - files;
    return [named(r, all.length + ' selected'), deed, list([['Folders', dirs && num(dirs, 0)], ['Files', files && num(files, 0)], ['Size', (!dirs || inBin()) && bytes(all.reduce((a, x) => a + x[3], 0))]])];
  }
  if (r[0] === 'b') return [named(r, shownAs(r)), deed];
  if (r[0] === 'u') return [named(r, safe(shownAs(r))), deed, list([['Kind', kindOf(r)], ['Size', label(r[3])]])];
  const share = r[0] === 's', bin = inBin(), dir = r[0] !== 'f' && !bin, inside = h('span', {}, '…'), size = h('span', {}, dir ? '…' : bytes(r[3]));
  if (dir) measure(path, s => {
    if (!s) return void (inside.textContent = size.textContent = '–');
    inside.textContent = (s.more ? 'More than ' : '') + count(s.files, 'file');
    size.textContent = bytes(s.bytes);
  });
  // The address of a shared folder stands in the list, if that has the room
  return [named(r, safe(shownAs(r))), !bin && !onStick() && (!share || sheet) && where(), deed,
    list([!dir && ['Kind', kindOf(r)], ['Size', size], dir && ['Inside', inside], bin && ['From', safe(r[6])], bin && ['Deleted by', r[7]], !share && r[2] && [bin ? 'Deleted' : 'Changed', dayOf(r[2], { year: 'numeric', hour: '2-digit', minute: '2-digit' })],
      (share ? r[4].editable : ruled(r)) && ['Who can use it', whoIn(r), () => whoWindow(r)],
      share && r[4].editable && conf.conf.can_bin && ['Recycle bin', r[4].bin ? 'Keeps files 30 days' : 'Off', () => binWindow(r[4])]]), look];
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

const whoWindow = r => r[0] === 's' ? shareWho(r[4])
  // A name goes another way there, as text. Half characters would arrive as another name, and that may exist too
  : /[\0-\x1f\x7f]|[\ud800-\udfff]/u.test([...F.path, r[1]].join('/')) ? say('Give this folder a name without strange signs first.', 'warn') : folderWho(r);
// As on the page People: each choice counts at once. So a press beside the window may close it
const shareWho = f => dialog('Who can use ' + f.name + '?', shut => [
  h('div', { class: 'body', oninput: e => e.stopPropagation() }, folks().map(u => h('div', { class: 'row' }, h('span', { class: 'someone' }, face(u), u), cell(f, u))), h('small', {}, 'Less counts at once and ends all copies of that person. More counts from the next time they connect.')),
  h('div', { class: 'foot' }, button('Done', shut, 'main'))]);
// The fields of `now` are explained in web/README.md
function folderWho(r) {
  const now = r[4] || { ...F.head.rights, own: false }, path = [...F.path.slice(1), r[1]].join('/'), above = placeOf(r[4] ? F.head.rights?.from : now.from);
  // Closed above is closed below, whatever the rules here say
  const closed = { ...(F.head.can && Object.fromEntries(Object.entries(F.head.rights.access).filter(e => e[1] === 'none').map(([u]) => [u, F.head.rights.from]))), ...now.shut };
  const at = begin();
  let own = now.own;
  return dialog('Who can use ' + safe(r[1]) + '?', shut => {
    const start = u => (now.own ? now.rules : now.access)[u] || 'none', picks = {}, notes = {}, before = own && people().map(u => u + '=' + start(u)).join();
    const rows = h('div', {}, people().map(u => h('div', { class: 'row' }, h('span', {}, u, notes[u] = u in closed && h('small')), picks[u] = pick('Access for ' + u, LEVELS, start(u)))));
    const mine = toggle('Own rules', 'Else the same as ' + above, own), more = h('small');
    const set = () => {
      for (const u of people()) {
        picks[u].disabled = !own;
        if (!own) picks[u].set((now.own ? F.head.rights.access : now.access)[u] || 'none');
        // What is stored here can be seen, also if it does not count now
        if (notes[u]) notes[u].textContent = 'No access, because ' + placeOf(closed[u]) + ' is closed.' + (own ? ' Here:' : '');
      }
      more.textContent = own ? 'Rules count at once, for everything inside. A copy of this folder gets the rules of its new place.' : '';
    };
    mine.input.addEventListener('change', () => { own = mine.input.checked; set(); });
    set();
    return form(h('div', { class: 'body' }, h('div', { class: 'own' }, mine),
      now.own && now.unknown > 0 && !people().some(u => start(u) !== 'none') && h('p', { class: 'near' }, icon('warn'), h('span', {}, 'Nobody. Choose again who may use it.')), rows, more), windowFoot(shut, submit('Save')), async () => {
      const list = words(picks);
      if (own ? now.own && list.join() === before : !now.own) return shut();
      return after(await change(['folder', own ? 'access' : 'same', at.path[0], path, ...(own ? list : [])]), shut, at, undefined, 'Saved.');
    });
  });
}
async function emptyBin(shut, words) {
  const r = await change(words);
  if (!r.ok) return r.text;
  shut();
  poll();
}
const askEmpty = (words, which, shut) => { sure('Empty the recycle bin?', which + ' will be gone for good.', 'Empty it', close => emptyBin(() => { close(); shut?.(); }, words), true); };
const emptyAll = () => askEmpty(['bin', 'empty'], 'All deleted files');
const binWindow = f => dialog('Recycle bin of ' + f.name, shut => {
  const bin = toggle('Recycle bin', 'Deleted files wait 30 days in the recycle bin.' + (conf.conf.can_rules ? ' Files from folders with rules of their own stay until you empty the bin.' : ''), f.bin);
  return form(h('div', { class: 'body' }, bin, f.bin && button('Empty it now', () => askEmpty(['share', 'empty-bin', f.name], 'The deleted files of ' + f.name, shut))), windowFoot(shut, submit('Save')), () =>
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

// `mine`: the names that this page is sending or has sent, and when that was done
const up = { list: [], xhr: null, stopped: false, mine: new Map() };
addEventListener('beforeunload', e => { if (up.xhr) e.preventDefault(); });

// What to do with a name that is taken. Closing the window means: leave all of it
const askTaken = (item, more, bin) => new Promise(done => {
  const d = dialog('There is already ' + safe(item.name) + (item.dir === F.path ? '' : ' in ' + safe(item.dir.at(-1))), shut => {
    const all = more > 0 && toggle(more > 1 ? 'The same for the other ' + num(more, 0) : 'The same for the other one', more > 1 && 'Everything that is there already');
    const go = (text, how, cls) => button(text, () => { done([how, !!all && all.input.checked]); shut(); }, cls);
    return [h('div', { class: 'body' }, item.again && h('p', {}, 'Somebody has just changed the other one.'), h('p', {}, 'The new one has ' + bytes(item.file.size) + ', changed ' + when(item.file.lastModified / 1000).replace(/^[TY]/, c => c.toLowerCase()) + '.'),
      h('p', { class: 'soft' }, item.folder ? 'The other one is a folder, so it cannot be replaced.' : bin ? 'If you replace it, the old one goes to the recycle bin.' : 'If you replace it, the old one is gone for good. This folder has no recycle bin.'), all),
      h('div', { class: 'foot' }, go('Skip', 'skip'), !item.folder && go('Replace', bin ? 'replace' : 'gone', bin ? '' : 'bad'), go('Keep both', 'both', 'main'))];
  });
  d.answer = () => done(['stop']);
});

// `at`: where it was dropped. By now another folder may be open, with or without a recycle bin
async function upload(items, at = begin()) {
  // The others go on. A whole folder may be the reason
  const why = x => !x.again && [...x.dir.slice(at.path.length), x.name].map(badName).find(Boolean), odd = items.filter(why);
  if (odd.length) {
    say((odd.length === 1 ? safe(odd[0].name) + ' was' : count(odd.length, 'file') + ' were') + ' not uploaded. ' + (odd.length > 1 ? safe(odd[0].name) + ': ' : '') + why(odd[0]), 'warn');
    items = items.filter(x => !why(x));
  }
  if (!items.length) return;
  const dirs = new Map(), began = performance.now();
  for (const x of items) {
    const k = x.dir.join('/');
    if (!dirs.has(k)) dirs.set(k, []);
    dirs.get(k).push(x);
  }
  let how = '', left = 0, free = Infinity;
  const taken = [];
  for (const group of dirs.values()) {
    const old = new Map(), folders = new Set();
    let into;
    for (const name of parts(group.map(x => x.name))) {
      const r = await talk('check', group[0].dir, { name });
      if (!r.ok) return say(me.user ? r.text : 'Nothing was uploaded.', 'bad');
      free = r.free ?? free;
      into ||= r.into;
      r.taken.forEach((n, i) => old.has(n) || old.set(n, r.marks?.[i]));
      r.folders?.forEach(n => folders.add(n));
    }
    for (const x of group) {
      // The folder of the first question. By the second one, another folder can have its name
      x.into ||= into;
      if (old.has(x.name)) { x.folder = folders.has(x.name); x.mark = old.get(x.name); taken.push(x); }
    }
  }
  const need = items.reduce((a, x) => a + x.file.size, 0);
  if (need > free) return say('There is not enough space: ' + space(need) + ' are needed, ' + space(free) + ' are free.', 'bad');
  left = taken.length;
  for (const x of taken) {
    left--;
    if (!how || (how !== 'skip' && how !== 'both' && x.folder)) {
      const [now, same] = await askTaken(x, left, at.bin && !x.again);
      if (now === 'stop') return say(x.again ? 'Nothing more was uploaded.' : 'Nothing was uploaded.', 'info');
      x.how = now;
      if (same) how = now;
    } else x.how = how;
  }
  // Two of them can have the same name for the NAS, also in other capitals, or one is still on its way from before. The question was
  // about another file, so the second must not take the place of the first. After a second question the NAS compares it itself (`mark`),
  // and the first try, which has stored nothing, may have ended in the same moment
  for (const x of items) if (x.how !== 'skip') {
    x.key = [...x.dir, x.name].join('/').toLowerCase();
    if (!x.again && up.mine.get(x.key) >= began) x.how = 'both';
    x.before = up.mine.get(x.key);
    up.mine.set(x.key, Infinity);
    up.list.push(x);
  }
  if (up.xhr || !up.list.length) return;

  let done = 0, n = 0, wrong = '';
  up.stopped = false;
  const start = Date.now(), names = [], fresh = {}, again = [];
  const b = busy('Uploading', () => { up.stopped = true; up.xhr?.abort(); });
  while (up.list.length && !up.stopped && !wrong) {
    const x = up.list.shift(), all = () => done + x.file.size + up.list.reduce((a, y) => a + y.file.size, 0);
    n++;
    const r = await sendFile(x, sent => {
      const whole = all(), at = done + sent, t = (Date.now() - start) / 1000, more = up.list.length;
      b.set(whole ? at / whole * 100 : 100, safe(x.name), [n + more > 1 && n + ' of ' + (n + more), speed(at / t), t > 3 && at && timeLeft(t * (whole - at) / at)].filter(Boolean).join(', '));
    });
    up.mine.set(x.key, performance.now());
    if (r.ok) { done += x.file.size; names.push(r.name); (fresh[x.dir.join('/')] ||= []).push(r.name); }
    // It is not the one any more that the question was about. So there is another question, when the others are done
    else if (r.text.startsWith('Somebody has changed this file')) again.push({ dir: x.dir, name: x.name, file: x.file, into: x.into, again: true });
    else if (!up.stopped) wrong = (r.text.includes(safe(x.name)) ? '' : safe(x.name) + ' was not uploaded. ') + r.text;
  }
  const rest = up.list.length + again.length;
  // They were not sent. But another one with the same name may have been, before
  for (const x of up.list.reverse()) if (up.mine.get(x.key) === Infinity) { if (x.before === undefined) up.mine.delete(x.key); else up.mine.set(x.key, x.before); }
  up.list = [];
  up.xhr = null;
  b.end();
  if (up.stopped) say('Stopped. What was complete is on the NAS.', 'info');
  else if (wrong) say(wrong + (rest ? ' ' + count(rest, 'more file') + (rest > 1 ? ' were' : ' was') + ' not uploaded either.' : ''), 'bad');
  else {
    if (names.length) say(names.length === 1 ? safe(names[0]) + ' is on the NAS.' : count(names.length, 'file') + ' are on the NAS.');
    if (again.length) upload(again, at);
  }
  // Whatever folder is open now: is there something new in it, or below it?
  const open = F.path?.join('/');
  if (!open || !Object.keys(fresh).concat(at.path.join('/')).some(k => (k + '/').startsWith(open + '/'))) return;
  // They are marked, but not selected: who has selected something in the meantime wants to go on with that
  F.fresh = new Set(fresh[open]);
  await loadFiles();
  if (!F.pick.size && F.fresh.size) { toRow(F.rows.findIndex(r => F.fresh.has(r[1]))); drawRows(); }
}
const timeLeft = sec => sec < 60 ? 'less than a minute left' : 'about ' + span(sec) + ' left';
// The only thing here that is not `fetch`: only this way a browser tells how much was sent
const sendFile = (x, tell, again) => new Promise(done => {
  const q = up.xhr = new XMLHttpRequest(), used = me.token;
  q.open('POST', '/api/put');
  q.setRequestHeader('X-Feather-Token', used);
  q.setRequestHeader('X-Feather-File', 'path=' + [...x.dir, x.name].map(code).join('/') + '&how=' + (x.how || 'new') + '&time=' + Math.floor(x.file.lastModified / 1000) + (x.how === 'gone' && x.mark ? '&mark=' + x.mark : '') + (x.into ? '&into=' + x.into : ''));
  q.upload.onprogress = e => tell(e.loaded);
  q.onload = async () => {
    if (q.status === 401) signedOut();
    try {
      if (q.status === 403 && !again) {
        // This request is over, so Cancel ends the waiting. A late answer must not send the file after all, also not when the next upload runs
        let stop = false;
        up.xhr = { abort() { stop = true; done({ ok: false, text: '' }); } };
        if (await renew(used) && !stop) return done(sendFile(x, tell, true));
      }
      done(JSON.parse(q.responseText));
    } catch { done({ ok: false, text: SILENT }); }
  };
  q.onerror = q.onabort = () => done({ ok: false, text: 'The upload of ' + safe(x.name) + ' was cut off.' });
  q.send(x.file);
});

// Files and whole folders that are dropped on the page. `path`: where they go
async function dropped(data, path = F.path) {
  const at = { ...begin(), path, bin: !!(F.path.length ? F.head : shares().find(f => f.name === path[0]))?.bin }, items = [], dirs = [];
  const look = async (entry, dir) => {
    if (entry.isFile) items.push({ dir, name: entry.name, file: await new Promise((r, j) => entry.file(r, j)) });
    else {
      const below = [...dir, entry.name], reader = entry.createReader();
      below.up = dir;
      dirs.push(below);
      // The browser hands them over in portions
      for (let part; (part = await new Promise((r, j) => reader.readEntries(r, j))).length;) for (const e of part) await look(e, below);
    }
  };
  // Both have to be asked for at once, later the browser has forgotten them
  const given = [...data.items].filter(i => i.kind === 'file').map(i => [i.webkitGetAsEntry?.(), i.getAsFile()]);
  try { for (const [e, file] of given) if (e?.isDirectory) await look(e, path); else if (file) items.push({ dir: path, name: file.name, file }); } catch { return say('The browser could not read these files.', 'bad'); }
  // A folder may be there already, perhaps with other capital letters. Then everything goes into that one
  const real = new Map([[path, path]]);
  for (const d of dirs) {
    const up = real.get(d.up), name = d[d.length - 1];
    if (!up || badName(name)) continue;
    const r = await talk('new', up, { name });
    if (!r.ok && !r.folder) {
      const old = await talk('check', up, { name });
      if (!old.folders?.length) { say(safe(name) + ' was not uploaded. ' + r.text, 'bad'); continue; }
    }
    real.set(d, [...up, r.folder || name]);
  }
  const all = items.filter(x => real.has(x.dir) || x.dir.slice(path.length).some(badName)).map(x => ({ ...x, dir: real.get(x.dir) || x.dir }));
  if (!all.length) return at.again();
  upload(all, at);
}
// Where files would go that are let go now: into the folder under the mouse, else into the one that is open, wherever on the page.
// null: nowhere
function landing(e) {
  if (page !== 'folders' || ![...e.dataTransfer.types].includes('Files') || inBin() || document.querySelector('dialog')) return null;
  const r = F.rows[e.target.closest?.('.file[role=option]')?.id.slice(5)];
  if (!r || r[0] === 'f' || r[0] === 'b') return canWrite() ? F.path : null;
  return (r[4]?.access ? r[4].custom || r[4].access[me.user] === 'write' : canWrite()) ? [...F.path, r[1]] : null;
}
// Shows it, as long as something is dragged over the page: the browser says so again and again, and when it stops, that was it
let landEnd = 0, landRow = null;
function land(e) {
  const to = e && landing(e), row = to && to !== F.path ? e.target.closest('.file') : null, text = to ? 'Drop to upload to ' + safe(to.at(-1)) : '';
  clearTimeout(landEnd);
  if (to) landEnd = setTimeout(land, 600);
  if (row !== landRow) { landRow?.classList.remove('into'); row?.classList.add('into'); landRow = row; }
  filesView.classList.toggle('drop', !!to);
  if (lands.textContent !== text) lands.textContent = text;
  return to;
}
// A file that is dropped beside the list must not make the browser leave the page
addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = land(e) ? 'copy' : 'none'; });
addEventListener('drop', e => { e.preventDefault(); const to = land(e); land(); if (to) dropped(e.dataTransfer, to); });
listBox.addEventListener('paste', e => { if (canWrite() && e.clipboardData.files.length) upload([...e.clipboardData.files].map(file => ({ dir: F.path, name: file.name, file }))); });

// --- Downloads ---

// What the NAS said last about them: web/README.md. The page itself is a script of its own, downloads.js, which comes when somebody
// opens it. The rules of this page know what is in it, anything else would not run
let loads = null, downloads = null, second = null;
async function askLoads() {
  const now = await ask('downloads');
  loads = now.state ? now : null;
}
const trust = window.trustedTypes?.createPolicy('second', { createScript: t => t });
// The name of such a script has its content in it (build.rs), so nobody gets one from before an update out of a cache. `there` says
// if it has come. The answer is empty then, or why it did not
async function bring(name, there) {
  let r;
  try { r = await fetch(name); if (r.ok) r.code = await r.text(); } catch { r = null; }
  if (r?.ok) {
    const el = h('script');
    el.text = trust ? trust.createScript(r.code) : r.code;
    document.head.append(el);
  }
  // Not there, or refused by the rules of this page: the NAS has another version by now
  return there() ? '' : !r || r.status >= 500 ? 'gone' : 'old';
}
let missed = '';
const fetchMore = async () => {
  missed = await bring('/downloads-@MORE@.js', () => downloads);
  if (downloads) return run();
  second = null;
  if (page === 'downloads') frame();
};
function torrents() {
  if (downloads && loads) return downloads();
  if (missed === 'old') return [head('Downloads'), empty('downloads', 'This page is from before an update', 'Load it again to see your downloads.', button('Load the page again', () => location.reload(), 'main'))];
  if (missed) return [head('Downloads'), empty('downloads', 'Downloads could not be opened', 'The NAS does not answer. What it is loading goes on without this page.', button('Try again', () => { missed = ''; frame(); }, 'main'))];
  // Both come in their own time
  tick.push(() => { if (downloads && loads) queueMicrotask(frame); });
  second ||= fetchMore();
  return [head('Downloads'), h('section', { class: 'card empty' }, 'Loading…')];
}

// --- People ---

// Everybody in one list, and beside it who is open: the account, and the folders with what this person may do there. A choice counts at once,
// there is nothing to save
let chosen = '';
// "folder/person": what was chosen, until the NAS has stored it
const wished = new Map();
const levelOf = (f, u) => wished.get(f.name + '/' + u) ?? f.access[u] ?? 'none';
let storing = Promise.resolve();
function allow(name, u, level, back) {
  const key = name + '/' + u, was = levelOf(shares().find(x => x.name === name), u);
  wished.set(key, level);
  // One after the other. Each time the whole list of this folder goes, with everything that was chosen by then
  storing = storing.then(async () => {
    const f = shares().find(x => x.name === name), r = f ? await change(['share', 'access', name, ...people().map(p => p + '=' + levelOf(f, p))]) : { text: SILENT };
    if (wished.get(key) === level) wished.delete(key);
    await refresh();
    if (!r.ok) {
      if (page === 'people' && me.user) frame();
      document.getElementById('may ' + u + '/' + name)?.set(was);
      return say(r.text, 'warn');
    }
    const more = LEVELS.findIndex(l => l[0] === level) > LEVELS.findIndex(l => l[0] === was);
    const self = u === me.user, may = { none: ' cannot open ', read: ' can open ', write: ' can change ' }[level];
    // Whoever is in the window of a folder still has the dropdown there
    const undo = !back && page === 'people' && ['Undo', () => {
      allow(name, u, was, true);
      if (page === 'people') frame();
      document.getElementById('may ' + u + '/' + name)?.set(was);
    }, 10];
    if (r.text) return say(r.text, 'info', true, undo);
    say((self ? 'You' : u) + may + name + (level === 'none' ? ' any more' : ''), 'good', false, undo, more ? 'From the next time ' + (self ? 'you connect' : u + ' connects') : 'At once');
  });
}
function cell(f, u) {
  const now = levelOf(f, u), p = pick(u + ', ' + f.name, LEVELS, now);
  p.id = 'may ' + u + '/' + f.name;
  p.addEventListener('input', () => {
    const level = p.value;
    if (!shares().find(x => x.name === f.name)?.custom) return allow(f.name, u, level);
    p.set(now);
    sure('Replace the rules of ' + f.name + '?', 'They were set by hand, and this page cannot show them.', 'Replace', shut => { shut(); p.set(level); allow(f.name, u, level); });
  });
  return p;
}

const editable = () => shares().filter(f => f.editable);
function persons() {
  const all = folks(), names = editable().map(f => f.name);
  if (!all.includes(chosen)) chosen = all[0];
  const opens = u => { const n = editable().filter(f => levelOf(f, u) !== 'none').length; return u === me.user ? 'You' : n ? 'Can open ' + count(n, 'folder') : 'No folders yet'; };
  return [head('People', '', button([pic('plus'), 'Add a person'], () => { addPerson(names); }, 'main', { id: 'add-person' })),
    h('div', { class: 'two people' },
      h('section', { class: 'card' }, h('div', { class: 'rows' }, all.map(u => h('button', { type: 'button', id: 'who ' + u, 'aria-pressed': small() ? undefined : String(u === chosen), onclick: e => {
        e.currentTarget.focus({ preventScroll: true });
        chosen = u;
        frame();
        if (small()) dialog(u, shut => h('div', { class: 'body' }, card(u, shut)));
      } }, face(u), h('span', { class: 'grow' }, h('span', {}, u), h('small', {}, opens(u))), pic('next', 'enter')))),
      h('p', { class: 'soft' }, 'Everybody opens the folders with their own name and password.')),
      !small() && h('section', { class: 'card', 'aria-label': chosen }, card(chosen)))];
}
// One person, beside the list or in a window
function card(u, shut) {
  const self = u === me.user, own = editable();
  const secret = () => { dialog('New password for ' + u, close => {
    const pw = password('Password', 'new-password', 8);
    return form(h('div', { class: 'body' }, owner(u), pw), windowFoot(close, submit('Change')), () => apply(close, 'Password changed.', [['user', 'passwd', u], pw.input.value]));
  }, 'input'); };
  const remove = () => { sure('Remove ' + u + '?', [u + ' will not be able to open any folder any more. No files are deleted.', 'If ' + u + ' is copying something right now, that stops.'], 'Remove', close =>
    apply(() => { close(); shut?.(); }, u + ' is removed.', [['user', 'remove', u]]), true); };
  return [h('div', { class: 'account' }, !shut && face(u), h('div', { class: 'grow' }, !shut && h('h2', {}, u), h('small', {}, self ? 'You. Opens this page and your folders' : 'Opens folders, not this page')),
    h('div', { class: 'acts' }, !self && button('Remove', remove, 'quiet bad', { id: 'remove' }), button('New password', self ? () => { changePassword(); } : secret, '', { id: 'new-password' }))),
  h('h2', { class: 'over' }, 'Folders'),
  own.length ? h('div', { class: 'rows' }, own.map(f => h('div', { 'data-name': f.name }, pic('folders', 'fold'), h('b', { class: 'grow' }, f.name), cell(f, u)))) : h('p', {}, h('a', { href: '#folders' }, 'Make your first folder')),
  // "Cannot open the folder" is only so over the network
  self && own.some(f => levelOf(f, u) === 'none') && h('p', { class: 'soft gap', id: 'owner-looks' }, 'You can look into every folder on this page.')];
}

const addPerson = own => dialog('Add a person', shut => {
  const name = field('Name', { maxlength: 31, required: true }, 'Small letters and numbers', loginName), pw = password('Password', 'new-password', 8);
  const [picks, rows] = accessRows(own, () => 'none');
  return form(h('div', { class: 'body' }, name, pw, own.length > 0 && h('b', { class: 'label' }, 'What can they open?'), rows), windowFoot(shut, submit('Add')), () =>
    apply(shut, name.text() + ' is added.', [['user', 'add', name.text(), ...words(picks)], pw.input.value]));
}, 'input');

// --- Settings ---------------------------------------------------------------------------------------------------------

// A row that opens something: what it is, what is chosen now, and a sign that there is more
const entry = (sign, id, title, text, value, go) => h('button', { type: 'button', id, onclick: e => { e.currentTarget.focus({ preventScroll: true }); go(); } },
  pic(sign), h('span', { class: 'grow' }, h('span', {}, title), text && h('small', {}, text)), value && h('span', { class: 'value' }, value), pic('next', 'enter'));
const line = (sign, title, text, ...buttons) => h('div', {}, sign, h('span', { class: 'grow' }, h('span', {}, title), text && h('small', {}, text)), h('div', { class: 'acts' }, buttons));
const section = (title, ...rows) => h('section', { class: 'part' }, h('h2', {}, title), h('div', { class: 'card rows' }, rows));

function settings() {
  const c = conf?.conf || {}, u = conf?.update || {};
  const old = c.built && conf.now - c.built > 100 * 86400, no = noUpdates();
  const opener = (id, text, go, cls) => button(text, () => { go(); }, cls, { id });
  const on = h('span'), mood = h('p', { class: 'soft' });
  tick.push(() => {
    const n = worries().length;
    on.textContent = live ? 'On for ' + span(live.up) : 'On';
    mood.className = n ? 'soft' : 'sr';
    mood.textContent = n ? (n > 1 ? n + ' things need' : 'One thing needs') + ' your attention' : CALM;
  });
  const reach = entry('link', 'tailscale', 'Tailscale', 'Reach the NAS from anywhere', 'Off', openTailscale);
  tick.push(() => { reach.querySelector('.value').textContent = live?.tailscale?.says || 'Off'; });
  return [head('Settings'), h('div', { class: 'two settings' }, h('div', { class: 'col' },
    section('You',
      line(face(me.user), h('b', {}, me.user), 'Opens this page and your folders', button('Sign out', signOut, '', { id: 'logout' })),
      entry('key', 'passwd', 'Password', '', 'Change', changePassword)),

    section('Look', line(pic('colours'), 'Colours', 'On all your devices, also for signing in. Dark or light comes from the device.', looks())),

    section('Network',
      entry('tag', 'name', 'Name of the NAS', '', host(), changeName),
      c.can_address && entry('globe', 'address', 'Address', c.network ? 'Fixed' : 'Chosen automatically by your router', c.network ? c.network[0].split('/')[0] : me.address, changeAddress),
      c.signing && entry('shield', 'signing', 'Sign copies', 'So that nobody changes files on their way', signingNow()[3], changeSigning),
      c.can_tailscale && reach),

    section('USB sticks',
      entry('usb', 'usb-when', 'Copy a whole stick', 'Only what is new on it', usbNow()[3], changeUsb)),

    section('Updates',
      u.version && line(pic('newer'), h('b', {}, 'New: ' + called(u)), u.notes, opener('install', 'Install', () =>
        sure('Install ' + (u.release || 'version ' + u.version) + '?', ['The NAS downloads the update, checks its signature and restarts by itself.', 'If the new version does not start properly, the NAS goes back to this one.'], 'Install and restart', shut => apply(shut, 'The update begins.', [['updates', 'install']])), 'main')),
      line(pic(u.version ? 'check' : 'newer'), c.version ? called(c) : 'Version unknown', no ? h('span', { class: 'near' }, no.late && icon('warn', '1rem'), h('span', {}, no.text)) : [old && !u.version && 'That is old, look for an update.', u.checked && !u.version && 'Nothing newer on ' + day(u.checked) + '.'].filter(Boolean).join(' '),
        c.can_update && work(button('Look for updates', async () => { const r = await change(['updates', 'check']); if (!r.ok) say(r.text, 'warn'); await poll(); }, '', { id: 'look' }), 'update-check')),
      c.other_version && line(pic('before'), 'Version before', c.other_version, opener('undo', 'Go back', () =>
        sure('Go back to version ' + c.other_version + '?', ['The NAS restarts with that version.', 'Your files and settings stay.'], 'Go back and restart', () => power(['updates', 'undo'], true))))),

    live?.copies && section('Copies of the system', line(pic('check'), copiesNow(), '')),

    section('Power',
      line(pic('power'), on, '',
        opener('restart', 'Restart', () => sure('Restart the NAS?', 'Copies that are running will stop.', 'Restart', () => power(['power', 'restart'], true))),
        opener('off', 'Shut down', () => sure('Shut down the NAS?', ['Copies that are running will stop.', 'To start it again, press the power button on the NAS.'], 'Shut down', () => power(['power', 'off'], false)))),
      c.can_rescue && line(pic('nas'), 'QNAP system', 'Starts the original system one time', opener('rescue', 'Start it', () =>
        sure('Start the QNAP system once?', ['This page and your folders are gone until the next restart. After that, featherNAS starts again.', QNAP_PAGE], 'Start the QNAP system', () => power(['rescue-once'], false)))))),

  h('div', { class: 'col' }, h('section', { class: 'card device' }, h('div', { class: 'who' }, h('h2', {}, host()), mood), follow([
    ['On for', () => live && span(live.up)], ['Network cable', cable], ['Sent', () => live?.net && space(live.net.tx)], ['Received', () => live?.net && space(live.net.rx)],
    ['Temperature', () => live?.chip && live.chip + ' °C'], ['Version', () => c.release || c.version]]), scene())))];
}

// Where the system is, if it lives in the flash memory. What is damaged is among the notes
const copiesNow = () => {
  const good = live.copies.filter(c => c.endsWith(' good')), flash = good.filter(c => /^\d/.test(c)).length, disks = good.length - flash;
  const times = n => ['nowhere', 'once', 'twice'][n] || n + ' times';
  return 'Stored ' + times(good.length) + ': ' + and([flash && times(flash) + ' in the flash memory', disks && (disks > 1 ? 'on both disks' : 'on one disk')].filter(Boolean)) + '.';
};

const changePassword = () => dialog('Change your password', shut => {
  const a = password('Current password', 'current-password'), b = password('New password', 'new-password', 10);
  return form(h('div', { class: 'body' }, owner(me.user), a, b), windowFoot(shut, submit('Change')), () => apply(shut, 'Password changed.', [['admin', 'passwd'], a.input.value, b.input.value]));
}, 'input');

const changeUsb = () => dialog('Copy a USB stick', shut => {
  let when = usbNow()[0];
  return form(h('div', { class: 'body' }, choices('usb-when', 'When a stick is copied', USB.map(([v, title, text]) => [v, h('b', {}, title), h('small', {}, text)]), when, v => { when = v; }),
    h('p', { class: 'soft gap' }, 'The whole stick is copied to the folder “USB copies”. Only you can open it until you give it to others. What was changed or deleted on the stick stays on the NAS. To choose what is copied, open the stick on the page Folders.')),
  windowFoot(shut, submit('Save')), () => apply(shut, '', [['usb', 'when', when]]));
}, 'input:checked');

const SIGNING = [['always', 'Always', 'Nobody in your network can change files on their way, or act as you.', 'Always'],
  ['asked', 'Only if the device asks for it', 'Faster. But somebody who is already in your network could change files on their way, or act as you on the NAS.', 'If asked']];
const signingNow = () => SIGNING.find(x => x[0] === conf?.conf?.signing) || SIGNING[0];
const changeSigning = () => dialog('Sign copies', shut => {
  let which = signingNow()[0];
  const more = h('div', { class: 'gap', id: 'signing-pc' }, h('p', { class: 'soft' }, 'Windows 11 Pro asks for it by itself. To change that on a PC, open the Terminal as administrator and enter this. It counts for every server that this PC opens.'),
    addr('Set-SmbClientConfiguration -RequireSecuritySignature $false'));
  const show = () => { more.hidden = which !== 'asked'; };
  show();
  return form(h('div', { class: 'body' }, choices('signing', 'When copies are signed', SIGNING.map(([v, title, text]) => [v, h('b', {}, title), h('small', {}, text)]), which, v => { which = v; show(); }),
    more, h('p', { class: 'soft gap' }, 'File sharing restarts. Copies that are running stop.')),
  windowFoot(shut, submit('Save')), () => which === signingNow()[0] ? shut() : apply(shut, '', [['signing', which]]));
}, 'input:checked');

// The window for it is a script of its own, tailscale.js. What its row says comes from the NAS, and so does what needs attention
let tailscale = null;
const needTailscale = once(() => bring('/tailscale-@MORE@.js', () => tailscale));
async function openTailscale() {
  const why = await needTailscale();
  if (why) say(why === 'old' ? 'This page is from before an update. Load it again.' : SILENT, 'warn');
  else if (page === 'settings') tailscale();
}

const changeName = () => dialog('Change the name', shut => {
  const f = field('Name of the NAS', { value: host(), maxlength: 15, required: true }, 'The page is at a new address afterwards. Copies that are running stop.');
  return form(h('div', { class: 'body' }, f), windowFoot(shut, submit('Change')), async () => {
    const n = f.text().toLowerCase();
    if (n === host()) return shut();
    const r = await change(['name', n]);
    if (!r.ok) return r.text;
    // Somebody far away does not reach the name at home, and the one of Tailscale changes as well
    moved(far() ? live.tailscale.address : n);
  });
}, 'input');

const changeAddress = () => dialog('Change the address', shut => {
  const n = netFields(conf.conf.network);
  return form(h('div', { class: 'body' }, n), windowFoot(shut, submit('Change')), async () => {
    const r = await change(n.args());
    if (!r.ok) return r.text;
    n.fixed() ? moved(n.ip(), true) : moved(host());
  });
}, 'input:checked');

function netFields(now) {
  const [a, len] = (now ? now[0] : me.address + '/24').split('/');
  const near = a.replace(/\d+$/, '1');
  const four = v => !/^\d{1,3}(\.\d{1,3}){3}$/.test(v.trim()) && 'Four numbers with dots, like 192.168.1.20';
  const ip = field('Address', { value: a, inputmode: 'decimal', required: true }, '', four), mask = field('Length of the network part', { value: len, inputmode: 'numeric', maxlength: 2, required: true }, '24 at almost every home');
  const router = field('Router', { value: now ? now[1].replace(/^-$/, '') : near, inputmode: 'decimal' }, '', four), dns = field('Name server', { value: now ? now[2].replace(/^-$/, '') : near, inputmode: 'decimal' }, 'Usually the router', four);
  const more = h('div', { class: 'pairs', hidden: !now }, ip, mask, router, dns);
  let fixed = !!now;
  const el = h('div', {}, choices('net', 'Address', [['auto', h('b', {}, 'Automatic'), h('small', {}, 'Recommended')], ['fixed', h('b', {}, 'Fixed'), h('small', {}, 'You choose the address')]], now ? 'fixed' : 'auto', v => { fixed = v === 'fixed'; more.hidden = !fixed; }), more);
  el.fixed = () => fixed;
  el.ip = ip.text;
  el.args = () => fixed ? ['network', 'fixed', ip.text() + '/' + mask.text(), router.text() || '-', dns.text() || '-'] : ['network', 'auto'];
  return el;
}

async function power(args, back) {
  const r = await change(args);
  if (!r.ok) return r.text;
  leaving(back ? 'The NAS restarts' : args[0] === 'rescue-once' ? 'The QNAP system starts' : 'The NAS shuts down',
    back ? 'This page comes back by itself.' : args[0] === 'rescue-once' ? 'Do not set anything up there: that would erase your disks. Your router shows its address. featherNAS is back after the next restart.' : 'You can close this page.', back);
}

// A page with only a few words
function door(lights, ...kids) {
  tick = [];
  show(h('main', { class: 'alone' }, h('section', { class: 'card' }, scene(lights), h('div', { class: 'words' }, kids))));
  run();
}
function plain(title, text, ...more) {
  const top = h('h1', { tabindex: -1 }, title);
  door('off', top, text && h('p', {}, text), more);
  top.focus();
}

function leaving(title, text, back) {
  quiet = true;
  setTitle(title);
  plain(title, text, back && h('div', { class: 'gap' }, meter(title).set()));
  if (!back) return;
  let away = false;
  const look = async () => {
    try {
      const r = await fetch('/api/hello', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
      // Whoever was asleep meanwhile did not see it go. But then nobody is signed in any more
      if (r.ok && (away || !(await r.json()).user)) return location.reload();
    } catch { away = true; }
    setTimeout(look, 3000);
  };
  setTimeout(look, 3000);
}

// The NAS has a new name or address
function moved(to, trial) {
  quiet = true;
  const url = 'http://' + (/^[\d.]+$/.test(to) ? to : to + '.local') + '/';
  plain('The NAS has a new address', trial ? 'Open it now and sign in. If nobody does that within two minutes, the NAS goes back to its old address.' : 'It can take a minute until it works.',
    h('div', { class: 'gap' }, h('a', { href: url, class: 'btn main' }, 'Open ' + url)));
}

// --- Signing in --------------------------------------------------------------------------------------------------------

const SIGN_IN = 'You were signed out. Sign in again.';
function signedOut(text = SIGN_IN) {
  if (!me.user) return;
  me = { ...me, user: null, token: null };
  forget();
  offline(false);
  login(text);
}

function login(text) {
  setTitle('Sign in');
  const name = field('Name', { name: 'username', autocomplete: 'username', maxlength: 31, required: true });
  const pw = password('Password', 'current-password');
  const f = form([name, pw], h('div', {}, submit('Sign in')), async () => {
    try {
      const r = await ask('login', { name: name.text(), password: pw.input.value });
      if (!r.ok) {
        pw.input.setAttribute('aria-invalid', 'true');
        pw.input.focus();
        pw.input.select();
        return r.text;
      }
      await start(r);
    } catch { return SILENT; }
  });
  door('good', h('h1', {}, me.name || 'NAS'), h('p', {}, text || 'Sign in to look after your NAS.'), f, me.demo && h('p', {}, h('span', { class: 'tag' }, 'Demo')));
  name.input.focus();
}

// --- First start ----------------------------------------------------------------------------------------------------------

const STEPS = ['You', 'Name', 'Disks', 'First folder', 'Done'];
let step = 0;
// What was typed stays when going back or loading the page again. Never passwords.
const draft = (() => {
  let d = {};
  // What cannot be read starts empty, and what cannot be stored is only kept until the page is loaded again
  try { d = JSON.parse(sessionStorage.getItem('draft')) || {}; } catch { }
  return new Proxy(d, { set(o, k, v) { o[k] = v; try { sessionStorage.setItem('draft', JSON.stringify(o)); } catch { } return true; } });
})();
const keep = (f, k) => { f.input.addEventListener('input', () => { draft[k] = f.input.value; }); return f; };

function wizard(to, first, ...kids) {
  // An answer that comes late must not draw over the sign-in
  if (to > 0 && !me.user) return;
  step = to;
  tick = [];
  setTitle('Setup: ' + STEPS[to]);
  const reach = i => me.user && i > 0 && i < 4 && to < 4 && (i <= to || i <= (draft.reach || 0));
  const body = h('main', { class: 'card step' }, h('div', {}, kids), scene(!me.user && 'good'));
  show(h('div', { class: 'setup' }, brand('featherNAS'),
    h('ol', { class: 'stages', 'aria-label': 'Steps' }, STEPS.map((t, i) => h('li', {}, h('button', { type: 'button', 'aria-current': i === to && 'step', disabled: i !== to && !reach(i), onclick: () => go(i) }, i + 1 + ' ' + t)))), body));
  draft.reach = Math.max(draft.reach || 0, to);
  const top = body.querySelector('h1');
  top.setAttribute('tabindex', -1);
  focusFirst(body, first, top);
  run();
}
const go = i => [stepYou, stepName, stepDisks, stepFolder, stepDone][i]();
const foot = (back, next, action) => h('div', { class: 'foot' }, back != null ? button('Back', () => go(back)) : h('span'), next && (action ? button(next, action, 'main') : submit(next)));
// A step is one form with Back and Next at the bottom
const stepForm = (kids, back, next, go) => form(kids, foot(back, next), go);

function stepYou() {
  const name = keep(field('Name', { value: draft.name || '', name: 'username', autocomplete: 'username', maxlength: 31, required: true }, 'Small letters and numbers', loginName), 'name');
  const pw = password('Password', 'new-password', 10);
  let id = '', code = null, pressed = 'waiting', claiming = false, timer2 = 0, waiting = null;

  // `typed`: the setup code. Without one, the button counts, whatever stands in the field for the code
  const claim = async (typed = '') => {
    // The NAS knows its new owner some seconds before it answers. Whoever asks it then takes themselves for somebody else
    claiming = true;
    let r;
    try { r = await ask('claim', { name: name.text(), password: pw.input.value, id, code: typed }); } finally { claiming = false; }
    if (!r.ok) return r.text;
    clearTimeout(timer2);
    draft.name = name.text();
    draft.may = {};
    await start(r);
  };
  const listen = async () => {
    clearTimeout(timer2);
    if (step !== 0 || me.user) return;
    try {
      const r = claiming ? {} : await ask('button', { id });
      // Somebody else was faster, for example another person at home. Whoever knows the password signs in now
      const now = r.ok === false && !claiming && !me.user && await ask('hello');
      if (now && !claiming && !me.user && step === 0) {
        me = now;
        if (me.phase === 'starting') return start(me);
        if (me.phase !== 'claim') return login('This NAS has an owner now. Sign in.');
      }
      if (r.ok) { id = r.id; pressed = r.button; }
      // Under way already: the answer to that says how it goes on
      const mute = claiming || me.user || !waiting;
      if (!mute && pressed === 'yours') { const t = await claim(); if (t) waiting(t); }
      else if (!mute) waiting(pressed === 'crowded' ? 'Another device has this page open too, or had it open a moment ago. Close it there, wait five minutes and press the button again, or use the setup code.' : '');
    } catch { waiting?.('The NAS does not answer. Wait with the button.'); }
    timer2 = setTimeout(listen, 2000);
  };
  // Say that we are here from the start, so that an early press of the button counts too. Also if the page was further already and the
  // login has been deleted since
  step = 0;
  listen();
  // And say when we go, so that this device does not count as a second one afterwards
  onpagehide = () => { if (id && !me.user) navigator.sendBeacon('/api/button', new URLSearchParams({ id, bye: 1 })); };

  const prove = () => {
    const err = h('p', { class: 'error', role: 'alert' }), withCode = h('div');
    waiting = t => { if (err.textContent !== t) err.textContent = t; };
    const other = button('Use a setup code instead', () => {
      other.remove();
      code = field('Setup code', { maxlength: 24, required: true }, 'On the NAS, run: feather-ctl admin code');
      withCode.append(form(code, h('div', { class: 'acts' }, submit('Go on')), async () => { try { return await claim(code.input.value); } catch { return SILENT; } }));
      code.input.focus();
    }, 'quiet');

    wizard(0, '', h('h1', {}, 'Press the button on the NAS'), h('p', {}, 'This shows that the NAS is yours and not somebody else’s on the network.'),
      me.first_start && h('p', { class: 'note' }, icon('info', '1.25rem'), h('span', {}, 'This NAS runs featherNAS for the first time. If nobody presses the button within 15 minutes, it goes back to QNAP’s system. Nothing is lost then: restart the NAS to try again.')),
      h('div', { class: 'press' }, h('b', {}, 'The copy button on the front, at the USB port'), h('p', { class: 'soft' }, 'Then this goes on by itself.')),
      err, withCode, h('div', { class: 'foot' }, button('Back', () => { waiting = null; code = null; draw(); }), other));
    if (pressed === 'yours') listen();
  };
  const draw = () => wizard(0, 'input', stepForm([h('h1', {}, 'Create your login'), me.lost && warning(me.lost), h('p', {}, 'This person can change everything on the NAS.'), name, pw], null, 'Next', prove));
  draw();
}

function stepName() {
  const c = conf?.conf || {};
  const name = keep(field('Name', { value: draft.host || (c.name === 'feathernas' ? 'nas' : c.name) || 'nas', maxlength: 15, required: true }), 'host');
  const shown = h('small');
  const sync = () => { shown.textContent = 'Later you open it with http://' + (name.text().toLowerCase() || 'nas') + '.local'; };
  name.input.addEventListener('input', sync);
  sync();
  name.append(shown);
  const cable = h('span'), sub = h('small');
  const net = netFields(c.network);
  wizard(1, 'input', stepForm([h('h1', {}, 'Name your NAS'), h('p', {}, 'You open it by this name from any device at home.'), name,
    h('b', { class: 'label gap', 'aria-hidden': 'true' }, 'Look of this page'), looks(),
    h('div', { class: 'row slim fact' }, h('span', {}, h('b', {}, 'Network cable'), sub), cable),
    c.can_address && h('details', { class: 'slim' }, h('summary', {}, 'Advanced', pic('down')), net)], null, 'Next', async () => {
    let r = await change(['name', name.text().toLowerCase()]);
    if (r.ok && c.can_address) r = await change(net.args());
    if (!r.ok) return r.text;
    draft.fixed = net.fixed() ? net.ip() : '';
    await refresh();
    stepDisks();
  }));
  tick.push(() => {
    const n = live?.net, now = n?.link === 0 ? ['bad', 'Not connected'] : ['good', n?.speed ? (n.speed >= 1000 ? 'Connected, 1 Gbit/s' : 'Slow: ' + n.speed + ' Mbit/s') : 'Connected'];
    if (cable.textContent !== now[1]) fill(cable, state(...now));
    sub.textContent = net.fixed() ? 'Fixed address' : 'Address chosen automatically';
  });
  run();
}

const usable = b => b * .983;
const warning = (...text) => h('p', { class: 'note' }, icon('warn', '1.25rem'), h('span', {}, text));

let look = 0;
function stepDisks(looked) {
  const mine = ++look;
  const scan = conf?.scan || {};
  const found = (scan.disks || []).filter(d => d.bay);
  const title = t => h('h1', {}, t);
  const again = () => h('div', { class: 'acts' }, button('Look again', async () => { await change(['disks', 'scan']); await refresh(); stepDisks(true); }));
  const failed = live?.job?.name === 'disks' && live.job.state === 'failed' && store.get('seen') !== live.job.at && live.job;

  if (live?.job?.name === 'disks' && live.job.state === 'run') return working();
  if (scan.data === 'ok' || scan.data === 'degraded') {
    return wizard(2, '.main', title('Your disks are ready'), h('p', {}, layoutName(scan) + (live?.volumes.length ? ' ' + space(live.volumes.reduce((a, v) => a + v[1], 0)) + ' of space.' : '')), foot(1, 'Next', () => stepFolder()));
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
    wizard(2, '', title('Looking at the disks…'), h('p', {}, 'They may have to wake up first.'), h('div', { class: 'gap' }, meter('Looking').set()), foot(1));
    return lookAgain();
  }
  // One disk can take much longer to start than the other. Nothing is offered before the NAS knows what is there
  if (scan.looking) {
    wizard(2, '', title('Looking for disks…'), h('p', {}, (found.length ? 'One disk is ready. ' : '') + 'A disk can need up to a minute to get going.'), h('div', { class: 'gap' }, meter('Looking').set()),
      h('p', { class: 'soft' }, 'If this takes longer than two minutes, pull out the disk that does not start.'), foot(1));
    return setTimeout(lookAgain, 3000);
  }
  if (!found.length) return wizard(2, '', title('No disks found'), h('p', {}, 'Push a disk into the NAS until it clicks, wait a moment and look again.'), again(), foot(1));

  const earlier = found.find(d => d.state === 'feather' && d.detail);
  const dark = found.find(d => d.state === 'unknown');
  const why = [failed && h('p', { class: 'error', role: 'alert' }, failed.text), dark && h('p', { class: 'near' }, icon('warn'), h('span', {}, bayName(dark) + ' cannot be read at an important place, and may have files. Restart the NAS before you erase anything.'))];
  if (earlier && !draft.erase) {
    return wizard(2, '', title('These disks already have your files'), h('p', {}, 'They were used with featherNAS before. You can go on with everything that is on them.'), why,
      h('div', { class: 'acts' }, button('Keep my files', async () => await adopt(earlier) && working(), 'main')),
      hidden(button('Erase them and start over', () => { draft.erase = 1; stepDisks(true); })), foot(1));
  }

  const [a, b] = found, min = b && Math.min(a.bytes, b.bytes);
  const has = m => (scan.modes || []).includes(m);
  const options = (b ? [
    has('mirror') && ['safe', 'Safe', 'Mirror, RAID 1', space(usable(min)), 'Everything is saved twice. One disk can die and you lose nothing.'],
    has('stripe') && ['big', 'Big', 'RAID 0', space(usable(a.bytes + b.bytes)), 'All the space. If one disk dies, you lose everything.'],
    has('separate') && ['separate', 'Separate', 'No RAID', a.bytes === b.bytes ? '2 × ' + space(usable(a.bytes)) : space(usable(a.bytes)) + ' + ' + space(usable(b.bytes)), 'Two independent disks. If one dies, you lose what was on it.'],
  ] : [has('single') && ['single', 'One disk', 'No RAID', space(usable(a.bytes)), 'If it dies, you lose everything on it. You can add a second disk later for safety.']]).filter(Boolean);
  if (!options.length) return wizard(2, '', title('The disks cannot be used yet'), h('p', {}, 'This system has no way to set them up.'), again(), foot(1));

  const same = b && a.bytes === b.bytes;
  const make = [...new Set(found.map(d => /^ST\d/.test(d.model) ? 'Seagate' : /^WD/.test(d.model) ? 'WD' : /^TOSHIBA|^HDW/.test(d.model) ? 'Toshiba' : ''))];
  const what = !b ? 'One ' + label(a.bytes) + ' disk found.' : same ? 'Two ' + label(a.bytes) + (make.length === 1 && make[0] ? ' ' + make[0] : '') + ' disks found.' : 'Two disks found: ' + label(a.bytes) + ' and ' + label(b.bytes) + '.';
  const feel = inside().map(health);
  const well = feel.length && feel.every(x => x[0] === 'good') ? (b ? ' Both are healthy.' : ' It is healthy.') : '';
  const ill = inside().filter(d => ['warn', 'bad'].includes(health(d)[0]));
  const others = (conf?.disks || []).filter(d => !d.bay);
  let mode = options.some(o => o[0] === draft.mode) ? draft.mode : options[0][0];
  const cards = choices('mode', 'How the disks work', options.map(([k, name, tech, size, text], n) =>
    [k, n === 0 && b && h('span', { class: 'pickme' }, 'Recommended'), h('b', {}, name), h('small', {}, tech), h('strong', {}, size), h('small', {}, text)]), mode, v => { draft.mode = mode = v; });
  wizard(2, 'input:checked', stepForm([title(b ? 'How should your 2 disks work?' : 'Use this disk?'), h('p', {}, what + well), cards,
    ill.map(d => warning(bayName(d) + ': ' + health(d)[1].toLowerCase() + '. Better use another one.')),
    warning('Everything on ' + (b ? 'both disks' : 'the disk') + ' will be erased. You type a word first.'),
    others.length > 0 && h('p', { class: 'soft gap' }, 'The ' + (others[0].usb ? 'USB' : 'external') + ' disk is left alone. A loose cable would break an array.'), why],
  1, 'Next', () => { eraser(mode, found.slice(0, 2).map(d => d.dev), async () => { store.set('seen', 0); await poll(); working(); }); }));
}
const layoutName = scan => ({ mirror: 'Safe: both disks hold the same files.', stripe: 'Big: both disks work as one.', separate: 'Separate: each disk works on its own.', single: 'One disk.' }[scan.mode] || '');

function working() {
  const text = h('b', {}, 'Setting up the disks');
  wizard(2, '', h('h1', {}, 'One moment'), h('p', {}, text, '. This takes up to two minutes. Leave the NAS switched on.'), h('div', { class: 'gap' }, meter('Setting up').set()));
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
  // Whoever the NAS knows already has a row: also those who were added here before the folder was refused, or the page was loaded again
  const may = {}, rows = h('div'), added = h('div'), all = h('fieldset', {}, rows, added), extra = [];
  // The folder that got no answer
  let asked;
  // What was chosen for them stays when going back or loading again. If nobody knows it, they get nothing: it must never be more than was chosen
  const known = (u, level = draft.may?.[u] ?? (u === me.user ? 'write' : 'none')) => {
    const store = () => { draft.may = { ...draft.may, [u]: may[u].value }; };
    rows.append(h('div', { class: 'row slim fact' }, h('b', {}, u), may[u] = pick('Access for ' + u, LEVELS, level)));
    may[u].addEventListener('input', store);
    store();
  };
  folks().forEach(u => known(u));
  const more = button('Add another person', () => {
    const n = field('Name', { maxlength: 31, required: true }, 'Small letters and numbers', loginName), p = password('Password', 'new-password', 8), l = pick('Access', LEVELS, 'write');
    const x = { n, p, l };
    extra.push(x);
    x.box = h('div', { class: 'slim person' }, n, p, h('div', { class: 'row' }, l, button('Leave out', () => { extra.splice(extra.indexOf(x), 1); x.box.remove(); more.focus(); }, 'quiet')));
    added.append(x.box);
    n.input.focus();
  });
  all.append(h('div', { class: 'acts' }, more));
  wizard(3, 'input', stepForm([h('h1', {}, 'Make your first folder'), h('p', {}, 'You can add more folders and people later.'), name,
    all], 2, 'Finish', async () => {
    const twice = [...Object.keys(may), ...extra.map(x => x.n.text())].find((n, i, a) => a.indexOf(n) < i);
    if (twice) return twice + ' is there twice. Leave one out.';
    // The NAS needs a moment for each. Nobody is left out or comes in meanwhile, so that those in the list are those that it gets
    all.disabled = true;
    try {
      for (const x of [...extra]) {
        const n = x.n.text();
        let r = await change(['user', 'add', n], x.p.input.value);
        // The answer to the try before got lost, but the NAS had added this person. The password may be another one by now
        if (!r.ok && !r.lost && x.lost === n) {
          await refresh();
          if (people().includes(n)) r = await change(['user', 'passwd', n], x.p.input.value);
        }
        if (r.lost) x.lost = n;
        if (!r.ok) return n + ': ' + r.text;
        extra.splice(extra.indexOf(x), 1);
        x.box.remove();
        known(n, x.l.value);
      }
    } finally { all.disabled = false; }
    await refresh();
    // Added without an answer, and then left out or given another name
    folks().filter(u => !may[u]).forEach(u => known(u, 'none'));
    // Removed meanwhile on another device
    for (const u in may) if (!people().includes(u)) { may[u].closest('.row').remove(); delete may[u]; }
    // If an answer got lost, the folder may be there already
    const n = name.text(), there = asked === n && shares().some(f => f.name === n);
    const r = await change(['share', there ? 'access' : 'add', n, ...words(may)]);
    if (r.lost) asked = n;
    if (!r.ok) return r.text;
    return finish(name.text());
  }));
}

async function finish(folder) {
  const r = await change(['setup', 'finish']);
  if (!r.ok) { if (step === 3) return r.text; return wizard(3, '', h('h1', {}, 'Almost done'), h('p', { class: 'error', role: 'alert' }, r.text), foot(2, 'Try again', () => finish(folder))); }
  draft.done = folder;
  await refresh();
  stepDone();
}

function stepDone() {
  const f = draft.done, ip = draft.fixed || (/^[\d.]+$/.test(me.address) ? me.address : '');
  const byNumber = /^[\d.]+$|^localhost$/.test(location.hostname) && !draft.fixed;
  const to = byNumber ? '/' : 'http://' + (draft.fixed || host() + '.local') + '/';
  wizard(4, '', h('h1', {}, 'Your NAS is ready'), h('p', {}, 'Sign in to the folder as ' + me.user + ', with the password you just chose.'), ways(f, ip),
    warning(QNAP_PAGE),
    draft.fixed && warning('The NAS now changes to ' + draft.fixed + '. Open its home page within two minutes, else it goes back to an automatic address.'),
    h('div', { class: 'foot' }, h('span'), h('a', { class: 'btn main', href: to, onclick: e => {
      try { sessionStorage.removeItem('draft'); } catch { }
      if (to === '/') { e.preventDefault(); me.phase = 'ready'; location.hash = ''; frame(); poll(); }
    } }, 'Open home page')));
}

// --- Start -------------------------------------------------------------------------------------------------------------------

// The version this page has come with
let mine = '';
async function start(answer) {
  try {
    me = answer || await ask('hello');
  } catch {
    plain('The NAS does not answer', 'Trying again…');
    return setTimeout(start, 3000);
  }
  wear(me.look);
  if (me.phase === 'starting') {
    plain('The NAS is starting', 'One moment…');
    return setTimeout(start, 2000);
  }
  if (me.phase === 'claim') return stepYou();
  if (!me.user) return login();
  quiet = false;
  forget();
  try {
    const [a, b, c] = await Promise.all([ask('live'), ask('state'), recall().catch(() => [])]);
    [live, conf] = [a, b];
    flow.splice(0, flow.length, ...c);
  } catch { return setTimeout(start, 2000); }
  // The NAS has come back with another version, for example after an update from another device
  const version = conf?.conf?.version;
  if (mine && version && version !== mine) return location.reload();
  mine ||= version;
  if (me.phase === 'ready') frame();
  // Go on where the last visit stopped. What is already done says where that is
  else if (shares().length) stepFolder();
  else if (['ok', 'degraded'].includes(conf.scan?.data)) stepFolder();
  else if (draft.reach >= 2) stepDisks();
  else stepName();
  poll();
}
start();
