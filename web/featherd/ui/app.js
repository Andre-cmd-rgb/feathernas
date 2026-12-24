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
const TONES = { good: 'good', bad: 'bad', off: 'edge', warn: 'warn', info: 'down' };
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
  down: 'M4.5 7.5l5.5 5.5 5.5-5.5',
  check: 'M4 10.5l4 4 8-9',
  copy: 'M7.5 7.5h9v9h-9zM12.5 7.5v-4h-9v9h4',
};
const pic = name => s('svg', { class: 'pic', viewBox: '0 0 20 20', 'aria-hidden': 'true' }, s('path', { d: LINES[name] }));

const num = (n, d) => n.toLocaleString('en', { maximumFractionDigits: d });
// Disks are sold in units of 1000, but Windows counts free space in units of 1024. Follow both, so
// that the numbers match the label on the disk and the window in Explorer.
function units(b, step) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (b >= step * 0.9995 && i < 4) { b /= step; i++; }
  return num(b, i > 3 && b < 100 ? 1 : 0) + '\u00a0' + u[i];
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
  set(k, v) { store.now[k] = v; try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private window */ } },
};

// --- Talking to the NAS ----------------------------------------------------------------------------

let me = {};       // answer of /api/hello
let live = null, last = null, conf = null;
class Gone extends Error {}
const SILENT = 'The NAS does not answer. Try again.';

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
    return { ok: false, text: SILENT };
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
  if (window.isSecureContext) try { await navigator.clipboard.writeText(text); return true; } catch { /* the old way */ }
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
// An address in a field, with a button that copies it
function copyable(text, what) {
  const input = h('input', { readonly: true, value: text, 'aria-label': what, onfocus: e => e.target.select() });
  let t;
  const b = button('Copy', async () => {
    const ok = await copy(text, b);
    if (!ok) input.focus();
    b.textContent = ok ? 'Copied' : 'Ctrl+C';
    speak(ok ? 'Copied' : 'Press Ctrl+C');
    clearTimeout(t);
    t = setTimeout(() => { b.textContent = 'Copy'; }, 2000);
  }, 'quiet', { 'aria-label': 'Copy ' + what });
  return h('div', { class: 'input' }, input, b);
}
// The same in a row: the address itself is the button
function copyCode(text, what, id) {
  let t;
  const b = button([h('code', {}, text), pic('copy')], async () => {
    const ok = await copy(text, b);
    if (!ok) return say('Copying did not work. The address is ' + text, 'warn', true);
    speak('Copied');
    b.classList.add('done');
    b.lastChild.replaceWith(pic('check'));
    clearTimeout(t);
    t = setTimeout(() => { b.classList.remove('done'); b.lastChild.replaceWith(pic('copy')); }, 1500);
  }, 'quiet copy', { id, 'aria-label': 'Copy ' + what });
  return b;
}

// --- Parts: messages and progress ----------------------------------------------------------------------

const toasts = h('div', { id: 'toasts', popover: 'manual' }), voice = h('div', { class: 'sr', role: 'status' });
document.body.append(toasts, voice);
function speak(text) {
  voice.textContent = '';
  setTimeout(() => { voice.textContent = text; }, 50);
}
// A short message at the bottom. Good news goes away by itself, the rest stays until it is closed
function say(text, kind = 'good', stay = kind !== 'good') {
  const el = h('div', { class: 'toast' }, icon(kind), h('div', {}, text), closer(() => el.remove()));
  const go = () => { el.matches(':hover') ? setTimeout(go, 1000) : el.remove(); };
  // Only one piece of good news at a time, and nothing twice
  [...toasts.children].forEach(t => { if ((!stay && t.classList.contains('brief')) || t.textContent === text) t.remove(); });
  el.classList.toggle('brief', !stay);
  toasts.append(el);
  // Also visible over a window that is still open
  if (toasts.showPopover) {
    if (toasts.matches(':popover-open')) toasts.hidePopover();
    toasts.showPopover();
  }
  speak(text);
  if (!stay) setTimeout(go, 3500);
  return el;
}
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

function password(text, auto, least) {
  const f = field(text, { type: 'password', autocomplete: auto, maxlength: 64, required: true }, least && 'At least ' + least + ' characters',
    v => v.length < (least || 0) && 'Too short. Use at least ' + least + ' characters.');
  const eye = button('Show', () => {
    const show = f.input.type === 'password';
    f.input.type = show ? 'text' : 'password';
    eye.setAttribute('aria-pressed', show);
    eye.textContent = show ? 'Hide' : 'Show';
  }, 'quiet', { 'aria-pressed': 'false', 'aria-label': 'Show the password' });
  f.input.after(eye);
  return f;
}
// Tells the password manager of the browser whose password it is
const owner = name => h('input', { class: 'sr', name: 'username', autocomplete: 'username', value: name, readonly: true, tabindex: -1, 'aria-hidden': 'true' });
const loginName = v => !/^[a-z][a-z0-9_-]*$/.test(v.trim()) && 'Use small letters and numbers, and start with a letter.';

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
      if (text) { err.textContent = text; err.scrollIntoView({ block: 'nearest' }); }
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
const choices = (name, title, options, value, change) => h('fieldset', { class: 'choices' }, h('legend', { class: 'sr' }, title), options.map(([v, ...kids]) =>
  h('label', { class: 'choice' }, h('input', { type: 'radio', name, value: v, checked: v === value, onchange: () => change(v) }), kids)));

// --- Parts: windows and dropdowns ----------------------------------------------------------------------------

// A window over the page. The browser keeps everything behind it out of reach, focus goes back afterwards
function lift(d, from = document.activeElement) {
  let gone = false, down = false;
  d.shut = () => {
    if (gone) return;
    gone = true;
    if (d.open) d.close();
    d.remove();
    if (from?.hasAttribute('aria-expanded')) from.setAttribute('aria-expanded', 'false');
    // The page may have been drawn again in the meantime
    const to = from?.isConnected ? from : document.getElementById(from?.id) || document.getElementById('main');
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
  return d;
}
// On a phone, a field with the focus would bring up the keyboard at once
const focusFirst = (d, first, top) => ((first && (first !== 'input' || wide('(hover: hover)')) && d.querySelector(first + ':not(.sr)')) || top).focus();
const windowFoot = (shut, ok, ...more) => h('div', { class: 'foot' }, more, button('Cancel', shut), ok);

// Asks before something that cannot be undone or that interrupts others
const sure = (title, text, yes, go, danger) => dialog(title, shut =>
  form(h('div', { class: 'body' }, [text].flat().map(t => h('p', {}, t))), windowFoot(shut, submit(yes, danger ? 'danger' : 'main')), () => go(shut)), danger ? '.foot .btn' : '[type=submit]');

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
    if (wide('(min-width: 700px)')) place(d, b);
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
// Under the button if there is room, else above, and never over the edge of the window
function place(d, b) {
  const r = b.getBoundingClientRect(), W = document.documentElement.clientWidth, H = innerHeight, gap = 4, edge = 8;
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
const windows = share => '\\\\' + host() + '\\' + share;
const mac = share => 'smb://' + host() + '.local/' + encodeURIComponent(share);
// The address in the way of the device that shows the page
const address = share => (/Win/.test(navigator.userAgent) ? windows : mac)(share);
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

// A disk that did not do its work: the mirror goes on without it until somebody decides. The time it happened, or nothing
const gaveUp = d => (conf?.scan?.disks || []).find(x => x.dev === d.dev)?.failed;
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
const facts = d => [label(d.bytes), d.health?.temp && d.health.temp + ' °C', live?.sleep?.[d.dev] === 'asleep' && 'asleep'].filter(Boolean).join(', ');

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
    else if (!live.alerts.some(t => STOPPED.test(t))) bad.push(['One disk is missing from the mirror. ' + ONE_COPY, 'disks']);
  }
  for (const d of inside()) {
    const [k] = health(d);
    if (k === 'bad' && !gaveUp(d)) bad.push([bayName(d) + ' is failing. Replace it as soon as you can.', 'disks']);
    if (k === 'warn') warn.push([bayName(d) + ' has bad spots. Keep a copy of your files somewhere else and plan for a new disk.', 'disks']);
    if (d.health?.temp >= 55) warn.push([bayName(d) + ' is hot. It has ' + d.health.temp + ' °C. Give the NAS more air.', 'disks']);
  }
  live.volumes.forEach(([used, all]) => {
    if (used / all > .9) warn.push(['The disks are nearly full. ' + space(all - used) + ' left.', 'folders']);
  });
  if (!live.fan) warn.push(['The fan does not answer.']);
  if (c.sharing === false) bad.push(['File sharing is not running. Nobody can open the folders.', 'settings']);
  if (c.bad_line) bad.push(['The file-sharing settings have a mistake in line ' + c.bad_line + '. Nobody can open the folders.']);
  if (c.update_state === 'rolled-back') warn.push(['The last update did not start properly. The NAS went back to the version before.', 'settings']);
  const u = noUpdates();
  if (u?.late) warn.push([u.text, 'settings']);
  // Messages of the NAS itself: they turn its light red. Nothing twice, and notes are not worries
  for (const t of live.alerts) {
    if (live.notes?.includes(t) || (/^Disk \d.* failing/.test(t) && bad.some(b => b[0].startsWith(t.slice(0, 6))))) continue;
    bad.push(STOPPED.test(t) ? [t + ' ' + ONE_COPY, 'retry'] : [t]);
  }
  return [...bad.map(t => ['bad', ...t]), ...warn.map(t => ['warn', ...t])];
}
const STOPPED = /^Disk \d stopped working on /, ONE_COPY = 'Your files are fine, but there is only one copy of them.';
// Notes are about something that is over. They stay until somebody has read them, on whichever device
const read = new Set();
const notes = () => (live?.notes || []).filter(t => !read.has(t));

// The last try to look for updates did not reach the server. `late`: this has been so for more than two weeks
function noUpdates() {
  const u = conf?.update || {}, now = conf?.now;
  if (u.online !== false) return null;
  // `worked`: the last time it did. 0 is never, and an older system does not say it
  const text = 'Could not look for updates. ' + (u.worked ? 'Last time it worked: ' + day(u.worked) + '.' : u.worked === 0 ? 'It has never worked so far: the NAS needs internet for this.' : 'The NAS needs internet for this.');
  return { text, late: now - (u.failing || u.worked || conf.conf?.built || now) > 14 * 86400 };
}

const retry = d => sure('Try ' + (d ? bayName(d) : 'the disk') + ' again?', 'It has failed once. It is safer to replace it.', 'Try again', async shut => {
  const r = await change(['disks', 'retry']);
  if (!r.ok) return r.text;
  await refresh();
  shut();
  say(r.text || 'The disk is in use again.', r.text ? 'info' : 'good');
  poll();
});
const halves = t => { const i = t.indexOf('. '); return i < 0 ? [t.replace(/\.$/, ''), ''] : [t.slice(0, i), t.slice(i + 2)]; };

// --- Frame ------------------------------------------------------------------------------------------------

const PAGES = { home: ['Home', home], disks: ['Disks', disks], folders: ['Folders', folders], people: ['People', persons], settings: ['Settings', settings] };
let page = '';
let tick = [];      // functions that follow the live numbers of the open page
let timer = 0, quiet = false, known = '';

const main = h('main', { id: 'main', tabindex: -1 });
const bar = h('header', { class: 'bar' });
const run = () => tick.forEach(f => f());

function brand(name) {
  const box = s('rect', { width: 32, height: 32, rx: 8 }), pen = s('path', { d: 'M8 25L20 11M10 22c-1-8 4-15 15-16 0 11-6 17-14 16', fill: 'none', 'stroke-width': 2.4, 'stroke-linecap': 'round' });
  box.style.fill = 'var(--main)';
  pen.style.stroke = 'var(--on-main)';
  const logo = s('svg', { viewBox: '0 0 32 32', 'aria-hidden': 'true' }, box, pen);
  logo.style.width = logo.style.height = '1.75rem';
  return h('strong', { class: 'brand' }, logo, name, me.demo && h('span', { class: 'tag' }, 'Demo'));
}
function setTitle(t) { document.title = (t ? t + ' · ' : '') + host(); }
const closeAll = () => document.querySelectorAll('dialog').forEach(d => d.remove());

function show(...kids) {
  closeAll();
  fill(app, kids);
}

function frame() {
  const now = Object.hasOwn(PAGES, location.hash.slice(1)) ? location.hash.slice(1) : 'home';
  const fresh = !main.isConnected, moved = fresh || now !== page;
  page = now;
  tick = [];
  setTitle(PAGES[page][0]);
  if (fresh || bar.host !== host()) {
    bar.host = host();
    fill(bar, brand(host()), h('nav', { 'aria-label': 'Pages' }, Object.entries(PAGES).map(([k, [t]]) => h('a', { id: 'nav-' + k, href: '#' + k }, pic(k), t))));
  }
  bar.querySelectorAll('nav a').forEach(a => a.id === 'nav-' + page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  // Only what is inside the page is drawn again, and the focus stays where it was
  const focus = main.contains(document.activeElement) && document.activeElement.id;
  fill(main, PAGES[page][1]());
  if (fresh) show(h('div', { class: 'shell' }, bar, main));
  if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
  strip();
  run();
  if (!moved) return;
  scrollTo(0, 0);
  if (!fresh && !wide('(prefers-reduced-motion: reduce)')) main.animate({ opacity: [.3, 1] }, 120);
  // What is on the disks may have changed since the NAS last looked
  if (page === 'disks') change(['disks', 'scan']).then(refresh);
}
const head = (title, text, action, sign) => h('div', { class: 'top' }, h('div', {}, sign, h('div', {}, h('h1', {}, title), text && h('p', {}, text))), action);

// Work in progress and its result, on every page
let job = null;
function strip() {
  const j = live?.job, on = j?.state === 'run';
  // The speed of a disk is shown where it was asked for
  const none = !j || !j.text || (j.name === 'speed' && (!on || page === 'disks')) || (!on && store.get('seen') === j.at);
  if (none || job?.at !== j.at || job.on !== on || !job.el.isConnected) {
    job?.el.remove();
    job = null;
    if (none) return;
    const el = on ? h('div', { class: 'toast work' }, h('div', {}, h('div', { class: 'line' }, h('b', {}, j.text), h('span')), meter(j.text)))
      : say(j.text, j.state === 'failed' ? 'bad' : 'good', true);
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
  // The page is only drawn again if something is different
  const { now, ...rest } = conf;
  const key = JSON.stringify([rest, live?.volumes.length, live?.arrays.map(({ work, ...a }) => a)]);
  const same = key === known;
  known = key;
  if (me.phase === 'ready' && !same) frame();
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
      const over = old?.job?.state === 'run' && live.job?.state !== 'run';
      if (!conf || over || (old && old.rev !== live.rev)) await refresh();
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
addEventListener('resize', run);
addEventListener('hashchange', () => {
  if (me.phase === 'ready' && me.user) { closeAll(); frame(); main.focus(); poll(); }
});

let lost = null;
function offline(on) {
  if (on === !!lost) return;
  document.body.classList.toggle('away', on);
  lost?.remove();
  lost = on ? say('The NAS does not answer. Trying again…', 'bad') : null;
}

// --- Home ----------------------------------------------------------------------------------------------------

const POINTS = 61;
const flow = [];   // one entry per second: { at, tx: to the PC, rx: to the NAS } in bytes per second

function note() {
  if (!last?.net || !live.net) return;
  const t = (live.ms - last.ms) / 1000;
  // A counter that went back means that the NAS has restarted
  const rate = k => Math.max(0, (live.net[k] - last.net[k]) / t);
  flow.push({ at: live.ms, tx: rate('tx'), rx: rate('rx') });
  while (flow.length && flow[0].at < live.ms - 66000) flow.shift();
}
// Always the same unit, so that the number does not jump
const speed = b => (b < 5e4 ? '0' : b < 9.95e6 ? (b / 1e6).toFixed(1) : num(b / 1e6, 0)) + ' MB/s';

// `read` returns { share, text, hot, more: [share, text] }
function ring(name, read) {
  const C = 2 * Math.PI * 52;
  const arc = cls => s('circle', { class: 'arc ' + cls, cx: 60, cy: 60, r: 52 });
  const a = arc(''), b = arc('more'), t = s('text', { x: 60, y: 61 }, '–');
  const text = h('small'), extra = h('small');
  const drawing = s('svg', { viewBox: '0 0 120 120', role: 'img' }, s('circle', { cx: 60, cy: 60, r: 52 }), b, a, t);
  const el = h('div', { class: 'ring' }, drawing, h('b', {}, name), text, extra);
  const set = (c, from, share) => {
    c.setAttribute('stroke-dasharray', C * share + ' ' + C);
    c.setAttribute('stroke-dashoffset', -C * from);
    // Even an empty arc would show its round ends
    c.style.visibility = share < .005 ? 'hidden' : '';
  };
  const words = (into, key, now) => {
    if (into.now === now) return;
    into.now = now;
    fill(into, key && h('i', { class: 'key ' + key }), now);
  };
  tick.push(() => {
    const r = read(), p = r && Math.round(r.share * 100) + '%', more = r?.more;
    t.textContent = p || '–';
    set(a, 0, r ? r.share : 0);
    set(b, more ? r.share : 0, more ? more[0] : 0);
    words(text, more && 'one', r ? r.text : 'Not available');
    words(extra, 'more', more ? more[1] : '');
    extra.hidden = !more;
    el.classList.toggle('hot', !!r?.hot);
    drawing.setAttribute('aria-label', name + ': ' + (p || 'not available'));
  });
  return el;
}
const mb = kb => num(kb / 1024, 0) + '\u00a0MB';

// What the mirror is doing, with the time it still needs. Hidden while it rests
function progress(cls) {
  const name = h('b'), time = h('span'), bar = meter('Progress'), text = h('small');
  const el = h('section', { class: cls, hidden: true }, h('div', { class: 'line' }, name, time), bar, text);
  tick.push(() => {
    const w = (live?.arrays || []).find(isMirror)?.work;
    el.hidden = !w;
    if (!w) return;
    name.textContent = {
      // After a power cut, a mirror that is older than its first check does this too, but only for a moment
      resync: conf?.check ? 'Making both disks equal again' : 'Copying your disks for the first time',
      recovery: 'Copying everything to the second disk', check: 'Comparing the two disks',
    }[w.kind] || 'The mirror is busy';
    time.textContent = w.minutes ? left(w.minutes) : w.done == null ? 'Waiting' : '';
    bar.set(w.done == null ? null : w.done / 10);
    text.textContent = (w.done == null ? '' : Math.floor(w.done / 10) + ' % done. ') + 'You can use the NAS meanwhile.';
  });
  return el;
}

function home() {
  const top = h('div'), list = h('section', { class: 'card work', hidden: true });
  // Many folders would make Home long, they have their own page
  const few = shares().length > 6 ? 5 : undefined;
  let first;
  tick.push(() => {
    const w = worries(), n = w.length;
    for (const t of notes()) w.push(['info', t, 'read']);
    if (conf?.update?.version) w.push(['info', 'An update is ready. ' + called(conf.update), 'settings']);
    const key = JSON.stringify(w), up = 'The NAS has been on for ' + span(live?.up || 0) + '.';
    if (key + up === first) return;
    first = key + up;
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
      : p === 'retry' ? button('Try again', () => { retry(inside().find(gaveUp)); }, '', { id: 'retry' })
        : p && h('a', { class: 'btn quiet go', href: '#' + p }, PAGES[p][0], pic('next'));
    const sign = icon(n ? w[0][0] : 'good', '1.7rem'), fine = 'Everything is fine';
    // One thing is said at the top, more get a list
    list.hidden = w.length < 2;
    const [title, text] = !list.hidden ? [n > 1 ? n + ' things need your attention' : n ? 'One thing needs your attention' : fine, up] : n ? halves(w[0][1]) : [fine, w[0]?.[1] || up];
    fill(top, head(title, text, list.hidden && w[0] && go(w[0][2], w[0][1]), sign));
    fill(list, !list.hidden && w.map(([kind, t, p]) => {
      const [title, text] = halves(t);
      return h('div', { class: 'row' }, h('div', { class: 'worry' }, icon(kind, '1.25rem'), h('div', {}, h('b', {}, title), text && h('small', {}, text))), go(p, t));
    }));
  });
  return [top, list, progress('card work'),
    h('div', { class: 'cols' },
      h('div', { class: 'stack' },
        h('section', { class: 'card rings', 'aria-label': 'Now' },
          ring('Storage', () => {
            const v = live?.volumes || [];
            if (!v.length) return null;
            const used = v.reduce((a, x) => a + x[0], 0), all = v.reduce((a, x) => a + x[1], 0);
            return { share: used / all, text: space(used) + ' of ' + space(all), hot: used / all > .9 };
          }),
          ring('Processor', () => {
            if (!live?.cpu) return null;
            const d = last?.cpu ? live.cpu[1] - last.cpu[1] : 0;
            const p = d > 0 ? (live.cpu[0] - last.cpu[0]) / d : live.cpu[0] / live.cpu[1];
            return { share: Math.min(1, Math.max(0, p)), text: live.chip ? live.chip + ' °C' : 'On for ' + span(live.up) };
          }),
          ring('Memory', () => {
            const [used, all, files] = live?.memory || [];
            if (!all) return null;
            // What programs do not need keeps files that were read. Without this, memory looks unused
            return files ? { share: used / all, text: mb(used) + ' programs', more: [files / all, mb(files) + ' speeds up files'] } : { share: used / all, text: mb(used) + ' of ' + mb(all) };
          })),
        graph()),
      h('div', { class: 'stack' },
        h('section', { class: 'card' }, h('h2', {}, 'Disks'), inside().map(d => {
          const small = h('small');
          tick.push(() => { small.textContent = facts(d); });
          return h('div', { class: 'row' }, h('span', {}, bayName(d), small), state(...health(d)));
        }), !inside().length && h('p', { class: 'soft' }, 'No disks found.')),
        h('section', { class: 'card last' }, h('h2', {}, 'Folders'), shares().slice(0, few).map((f, n) => h('div', { class: 'row' },
          h('span', {}, f.name, h('small', {}, whoOpens(f))), copyCode(address(f.name), 'the address of ' + f.name, 'copy-' + n))),
          few && h('div', { class: 'row' }, h('span', { class: 'soft' }, many(shares().length - few, 'more folder')), h('a', { class: 'btn quiet go', href: '#folders' }, 'All folders', pic('next'))),
          !shares().length && h('p', {}, h('a', { href: '#folders' }, 'Make your first folder')))))];
}

function graph() {
  const svg = s('svg', { role: 'img', 'aria-label': 'Network speed in the last minute' });
  const tip = h('div', { id: 'tip', hidden: true });
  const box = h('div', { id: 'net' }, svg, tip);
  const tx = h('b', {}, '–'), rx = h('b', {}, '–');
  const L = 30, R = 2, T = 8, B = 22;
  let aim = null;
  const draw = () => {
    const W = box.clientWidth, H = box.clientHeight;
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
      s('path', { class: c, d: line(k) })] : [];
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    let mark = [];
    tip.hidden = aim == null || !seen.length;
    if (!tip.hidden) {
      const f = seen.reduce((a, b) => Math.abs(x(b) - aim) < Math.abs(x(a) - aim) ? b : a);
      mark = s('line', { class: 'aim', x1: x(f), x2: x(f), y1: T, y2: y(0) });
      fill(tip, h('div', { class: 'soft' }, Math.round((end - f.at) / 1000) + ' s ago'), h('div', {}, h('i', { class: 'key' }), 'To your PC ', h('b', {}, speed(f.tx))), h('div', {}, h('i', { class: 'key up' }), 'To the NAS ', h('b', {}, speed(f.rx))));
      const w = tip.offsetWidth;
      tip.style.left = (x(f) + 12 + w > W ? Math.max(0, x(f) - 12 - w) : x(f) + 12) + 'px';
    }
    svg.replaceChildren(
      // More lines when there is more room
      ...(H > 350 ? [0, .25, .5, .75, 1] : [0, .5, 1]).map(p => p * top).flatMap(v => [s('line', { x1: L, x2: W - R, y1: y(v * 1e6), y2: y(v * 1e6) }), s('text', { x: L - 8, y: y(v * 1e6) + 4, 'text-anchor': 'end' }, String(v))]),
      ...both('tx', 's1'), ...both('rx', 's2'),
      s('text', { x: L, y: H - 3 }, '1 minute ago'), ...(W > 900 ? [s('text', { x: (L + W - R) / 2, y: H - 3, 'text-anchor': 'middle' }, '30 s ago')] : []), s('text', { x: W - R, y: H - 3, 'text-anchor': 'end' }, 'now, MB/s'), ...[mark].flat());
  };
  const point = e => { aim = e.clientX - box.getBoundingClientRect().left; draw(); };
  box.addEventListener('pointermove', point);
  box.addEventListener('pointerdown', point);
  box.addEventListener('pointerleave', () => { aim = null; draw(); });
  tick.push(draw);
  return h('section', { class: 'card last netcard' }, h('div', { class: 'line' }, h('h2', {}, 'Network'),
    h('div', { class: 'legend' }, h('span', {}, h('i', { class: 'key' }), 'To your PC ', tx), h('span', {}, h('i', { class: 'key up' }), 'To the NAS ', rx))), box);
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
  const wanted = (broken || alone) && !broken?.work;
  const free = d => wanted && !members.has(d.dev) && (scan.disks || []).some(x => x.dev === d.dev && x.state !== 'member');
  const bays = inside().map(d => d.bay);
  const sticks = (conf?.disks || []).filter(d => d.usb);

  return [head('Disks', layout(scan)), h('div', { class: 'grid wide' },
    inside().map(d => oneDisk(d, free(d) && 'Not in use. ' + (alone ? 'It can keep a second copy of everything.' : 'It can take the place of the missing disk.'))),
    scan.looking ? empty('disks', 'Looking for disks…', 'One can need up to a minute to get going.')
      : !bays.length ? empty('disks', 'No disks found', 'Push a disk into the NAS until it clicks.')
        : wanted && [1, 2].filter(b => !bays.includes(b)).map(b => empty('disks', 'No disk ' + b, alone ? 'Push in a second disk to keep a copy of everything.' : 'Push in a new disk, at least as large as the other one.', null, 1)),
    mirror(),
    sticks.map(d => h('section', { class: 'card all' }, h('div', { class: 'row fold' }, h('span', {}, h('b', {}, 'USB: ' + (d.model || 'disk')), h('small', {}, label(d.bytes) + '. The button on the front of the NAS does the same.')),
      work(button('Copy to the NAS', async () => { const r = await change(['usb', 'copy']); if (!r.ok) say(r.text, 'warn'); await poll(); }, '', { id: 'usb' }), 'usb')))))];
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

function layout(scan) {
  if (!live?.volumes.length) return 'The disks are not available.';
  const a = live.arrays.find(x => isMirror(x) || x.level === 'raid0');
  if (a && isMirror(a)) return a.working < a.places ? 'A mirror with one disk missing. There is only one copy of your files.' : 'Safe: both disks hold the same files. One can fail and you lose nothing.';
  if (a) return 'Big: both disks work as one. If one fails, everything is lost, so keep a copy somewhere else.';
  if (live.volumes.length > 1 || scan.mode === 'separate') return 'Separate: each disk has its own folders. If one fails, you lose what was on it.';
  return 'One disk. If it fails, you lose what is on it.';
}

const opened = {};
function oneDisk(d, free) {
  const i = d.health || {}, gone = gaveUp(d);
  const list = [
    ['In use for', i.hours != null && span(i.hours * 3600) + ' (' + num(i.hours, 0) + ' hours)'],
    ['Bad spots', i.moved != null && (i.moved ? many(i.moved, 'sector') + ' replaced by spare ones' : 'none')],
    ['Unsure spots', i.waiting ? many(i.waiting, 'sector') : null],
    ['Model', i.model || d.model], ['Serial number', i.serial],
  ].filter(x => x[1]);
  const small = h('small'), said = h('p', { class: 'said', role: 'status' });
  const test = work(button('Test the speed', async () => {
    const r = await change(['disks', 'speed', d.dev]);
    said.textContent = r.ok ? '' : r.text;
    await poll();
  }, '', { id: 'speed-' + d.dev }), 'speed');
  tick.push(() => {
    small.textContent = facts(d);
    const r = live?.job?.name === 'speed' && live.job.result;
    if (r?.dev !== d.dev) return;
    const avg = Math.round((r.start + r.middle + r.end) / 3);
    said.textContent = 'Reads ' + avg + ' MB/s on average: ' + r.start + ' at the start, ' + r.end + ' at the end. '
      + (r.end >= 112 ? 'That is faster than the network cable.' : 'The network cable can carry about 112 MB/s.');
  });
  return h('section', { class: 'card' },
    h('div', { class: 'row' }, h('div', {}, h('h2', {}, bayName(d)), small), state(...health(d))),
    (free || gone) && h('div', { class: 'row fold' }, h('span', {}, gone ? 'It stopped working on ' + day(gone) + '. The mirror goes on without it. Replace it, or try it again.' : free),
      h('div', { class: 'acts' }, gone && button('Try again', () => { retry(d); }, '', { id: 'again' }), free && button('Use this disk', () => { eraser('repair', [d.dev]); }, gone ? '' : 'main', { id: 'repair' }))),
    h('details', { ontoggle: e => { opened[d.dev] = e.target.open; }, open: opened[d.dev] ?? wide('(min-width: 700px)') },
      h('summary', { id: 'more-' + d.dev }, 'Details', pic('down')), h('dl', {}, list.map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])), test, said));
}

function mirror() {
  if (!live?.arrays.some(isMirror)) return null;
  const text = h('small');
  const check = button('Compare now', async () => {
    const r = await change(['disks', 'check']);
    if (!r.ok) say(r.text, 'warn');
    await poll();
  }, '', { id: 'check' });
  const rest = h('div', { class: 'row fold' }, h('div', {}, h('h2', {}, 'Mirror'), text), check);
  const el = h('section', { class: 'card all' }, rest, progress(''));
  tick.push(() => {
    const m = live.arrays.find(isMirror);
    rest.hidden = !!m?.work;
    el.hidden = !m?.work && !(m?.working >= m?.places);
    text.textContent = (conf?.check ? 'Last compared on ' + day(conf.check) + '. ' : '') + 'The two disks are compared every month by themselves.';
  });
  return el;
}

// Lists what will be erased and wants a typed word. After the setup it also wants the password
const eraser = (mode, devs, done) => dialog(devs.length > 1 ? 'Erase both disks?' : 'Erase this disk?', (shut, d) => {
  const box = h('div', { class: 'body' }, h('p', {}, 'Looking at the disks…'), meter('Looking').set());
  (async () => {
    const r = await change(['disks', 'plan', mode, ...devs]);
    if (!d.isConnected) return;
    if (!r.ok) return fill(box, h('p', { class: 'error', role: 'alert' }, r.text));
    const plan = JSON.parse(r.text);
    const word = field('Type ERASE to go on', { maxlength: 5, required: true, autocapitalize: 'characters' }, '', v => v.trim() !== 'ERASE' && 'Type the word ERASE in capital letters.');
    const pw = me.phase === 'ready' && password('Your password', 'current-password');
    box.replaceWith(form(h('div', { class: 'body' }, h('div', { class: 'warned' },
      h('b', {}, 'Everything on ' + (plan.disks.length > 1 ? 'these disks' : 'this disk') + ' will be gone for good:'),
      h('ul', {}, plan.disks.map(d => h('li', {}, bayName(d) + ', ' + label(d.bytes) + ': ', h('b', {}, { blank: 'empty', feather: 'data from an earlier featherNAS' }[d.state] || (d.detail ? 'has data (' + d.detail + ')' : 'has data')),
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

function folders() {
  const none = !shares().length;
  const add = () => button('Add a folder', () => { addFolder(); }, 'main', { id: 'add-folder' });
  return [head('Folders', 'You find them in Windows under ' + windows('').slice(0, -1) + ' and on a Mac in the Finder.', !none && add()),
    h('div', { class: 'grid' }, none ? empty('folders', 'No folders yet', 'A folder is a place for files that others can open too.', add()) : shares().map((f, n) =>
      h('section', { class: 'card' }, h('div', { class: 'row' }, h('div', {}, h('h2', {}, f.name), h('small', {}, whoOpens(f))),
        f.editable ? button('Change', () => { editFolder(f); }, '', { id: 'folder-' + n, 'aria-label': 'Change ' + f.name }) : h('small', {}, 'Set up by hand')),
      h('div', { class: 'at' }, copyCode(address(f.name), 'the address of ' + f.name, 'copy-' + n)))))];
}

const addFolder = () => dialog('Add a folder', shut => {
  const name = field('Name', { maxlength: 32, required: true, autocapitalize: 'words' });
  const [picks, rows] = accessRows(people(), u => u === me.user ? 'write' : 'none');
  const where = (live?.volumes || []).length > 1 && pick('Disk', [['', 'Disk 1'], ['on=2', 'Disk 2']], '');
  return form(h('div', { class: 'body' }, name, where && h('div', { class: 'field' }, h('b', { class: 'label' }, 'On which disk?'), where),
    h('b', { class: 'label' }, 'Who can open it?'), rows), windowFoot(shut, submit('Add')), () =>
    apply(shut, name.text() + ' is ready.', [['share', 'add', name.text(), ...(where && where.value ? ['on=2'] : []), ...words(picks)]]));
}, 'input');

const editFolder = f => dialog(f.name, (shut, d) => {
  const name = field('Name', { value: f.name, maxlength: 32, required: true, autocapitalize: 'words' });
  const [picks, rows] = accessRows(people(), u => f.access[u] || 'none');
  const file = f.path.split('/').pop(), before = words(picks).join();
  const bin = conf.conf.can_bin && toggle('Recycle bin', 'Deleted files wait 30 days in the folder “Recycle bin”.', f.bin);
  const gone = () => { sure('Empty the recycle bin?', 'The deleted files of ' + f.name + ' will be gone for good.', 'Empty it', async close => {
    const r = await change(['share', 'empty-bin', f.name]);
    if (!r.ok) return r.text;
    close();
    if (!d.touched) shut();
    poll();
  }, true); };
  const remove = () => { sure('Remove ' + f.name + '?', ['Nobody will be able to open it any more.', 'Its files stay on the disk. Add a folder named ' + file + ' to get them back.'], 'Remove', close =>
    apply(() => { close(); shut(); }, f.name + ' is removed.', [['share', 'remove', f.name]]), true); };
  return form(h('div', { class: 'body' },
    f.custom && h('p', { class: 'soft' }, 'This folder has rules that were set by hand. Saving here replaces them.'),
    h('b', { class: 'label' }, 'Who can open it?'), rows, !people().length && h('p', { class: 'soft' }, 'Add people first.'), name,
    file !== f.name && h('small', {}, 'On the disk it is called ' + file + '.'),
    bin && h('section', {}, bin, f.bin && button('Empty it now', gone)),
    h('section', {}, h('b', { class: 'label' }, 'Address'), copyable(windows(f.name), 'the address for Windows'), copyable(mac(f.name), 'the address for Mac and phones'))),
  windowFoot(shut, submit('Save'), button('Remove', remove, 'quiet bad')), async () => {
    const to = name.text(), steps = [];
    if (to !== f.name) {
      const r = await change(['share', 'rename', f.name, to]);
      if (!r.ok) return r.text;
      f.name = to;
    }
    if (f.custom || words(picks).join() !== before) steps.push([['share', 'access', to, ...words(picks)]]);
    if (bin && bin.input.checked !== f.bin) steps.push([['share', 'bin', to, bin.input.checked ? 'on' : 'off']]);
    return apply(shut, 'Saved.', ...steps);
  });
});

function persons() {
  const own = shares().filter(f => f.editable).map(f => f.name);
  const level = (u, f) => shares().find(x => x.name === f)?.access[u] || 'none';
  return [head('People', 'Each person opens the folders with their own name and password.', button('Add a person', () => { addPerson(own); }, 'main', { id: 'add-person' })),
    h('div', { class: 'grid' }, people().map(u => {
      const can = own.filter(f => level(u, f) !== 'none');
      return h('section', { class: 'card' }, h('div', { class: 'row' }, h('div', {}, h('h2', {}, u, u === me.user && ' (you)'), h('small', {}, can.length ? 'Can open ' + and(can) : 'Cannot open any folder')),
        button('Change', () => { editPerson(u, own, level); }, '', { id: 'person-' + u, 'aria-label': 'Change ' + u })));
    }))];
}

const addPerson = own => dialog('Add a person', shut => {
  const name = field('Name', { maxlength: 31, required: true }, 'Small letters and numbers', loginName), pw = password('Password', 'new-password', 8);
  const [picks, rows] = accessRows(own, () => 'none');
  return form(h('div', { class: 'body' }, name, pw, own.length > 0 && h('b', { class: 'label' }, 'What can they open?'), rows), windowFoot(shut, submit('Add')), () =>
    apply(shut, name.text() + ' is added.', [['user', 'add', name.text(), ...words(picks)], pw.input.value]));
}, 'input');

const editPerson = (u, own, level) => dialog(u, shut => {
  const self = u === me.user;
  const [picks, rows] = accessRows(own, f => level(u, f));
  const secret = () => { dialog('New password for ' + u, close => {
    const pw = password('Password', 'new-password', 8);
    return form(h('div', { class: 'body' }, owner(u), pw), windowFoot(close, submit('Change')), () => apply(close, 'Password changed.', [['user', 'passwd', u], pw.input.value]));
  }, 'input'); };
  const remove = () => { sure('Remove ' + u + '?', [u + ' will not be able to open any folder any more.', 'No files are deleted.'], 'Remove', close =>
    apply(() => { close(); shut(); }, u + ' is removed.', [['user', 'remove', u]]), true); };
  return form(h('div', { class: 'body' }, h('b', { class: 'label' }, own.length ? 'What can ' + u + ' open?' : 'There are no folders yet.'), rows,
    own.length > 0 && h('small', {}, 'Counts from the next time ' + (self ? 'you connect.' : u + ' connects.')),
    h('section', {}, self ? h('small', {}, 'Your password is under Settings.') : button('New password', secret))),
  windowFoot(shut, submit('Save'), !self && button('Remove', remove, 'quiet bad')), () => apply(shut, 'Saved.', [['user', 'access', u, ...words(picks)]]));
});

// --- Settings ---------------------------------------------------------------------------------------------------------

function settings() {
  const c = conf?.conf || {}, u = conf?.update || {};
  const old = c.built && conf.now - c.built > 100 * 86400, no = noUpdates();
  const line = (title, text, ...buttons) => h('div', { class: 'row fold' }, h('span', {}, h('span', {}, title), text && h('small', {}, text)), h('div', { class: 'acts' }, buttons));
  const box = (title, ...lines) => h('section', { class: 'card' }, h('h2', {}, title), lines);
  const opener = (id, text, go, cls) => button(text, () => { go(); }, cls, { id });
  return [head('Settings'), h('div', { class: 'grid wide four' },
    box('Your login', line(me.user, 'Opens this page and your folders',
      opener('passwd', 'Change password', changePassword),
      button('Sign out', async () => { try { await ask('logout', {}); } catch { /* signed out anyway */ } signedOut(''); }, '', { id: 'logout' }))),

    box('Network',
      line('Name', host(), opener('name', 'Change name', changeName)),
      c.can_address && line('Address', c.network ? c.network[0].split('/')[0] + ', fixed' : me.address + ', chosen automatically', opener('address', 'Change address', changeAddress))),

    box('Updates',
      u.version ? line(h('b', {}, 'New: ' + called(u)), u.notes, opener('install', 'Install', () =>
        sure('Install ' + (u.release || 'version ' + u.version) + '?', ['The NAS downloads the update, checks its signature and restarts by itself.', 'If the new version does not start properly, the NAS goes back to this one.'], 'Install and restart', shut => apply(shut, 'The update begins.', [['updates', 'install']])), 'main')) : null,
      line(c.version ? called(c) : 'Version unknown', no ? h('span', { class: 'near' }, no.late && icon('warn', '1rem'), h('span', {}, no.text)) : [old && 'That is old, look for an update.', u.checked && !u.version && 'Nothing newer on ' + day(u.checked) + '.'].filter(Boolean).join(' '),
        c.can_update && work(button('Look for updates', async () => { const r = await change(['updates', 'check']); if (!r.ok) say(r.text, 'warn'); await poll(); }, '', { id: 'look' }), 'update-check')),
      c.other_version && line('Version before', c.other_version, opener('undo', 'Go back', () =>
        sure('Go back to version ' + c.other_version + '?', ['The NAS restarts with that version.', 'Your files and settings stay.'], 'Go back and restart', () => power(['updates', 'undo'], true))))),

    box('Power',
      line('On', live && 'For ' + span(live.up),
        opener('restart', 'Restart', () => sure('Restart the NAS?', 'Copies that are running will stop.', 'Restart', () => power(['power', 'restart'], true))),
        opener('off', 'Shut down', () => sure('Shut down the NAS?', ['Copies that are running will stop.', 'To start it again, press the power button on the NAS.'], 'Shut down', () => power(['power', 'off'], false)))),
      c.can_rescue && line('QNAP system', 'Starts the original system one time', opener('rescue', 'Start it', () =>
        sure('Start the QNAP system once?', ['This page and your folders are gone until the next restart. After that, featherNAS starts again.', QNAP_PAGE], 'Start the QNAP system', () => power(['rescue-once'], false))))))];
}

const changePassword = () => dialog('Change your password', shut => {
  const a = password('Current password', 'current-password'), b = password('New password', 'new-password', 10);
  return form(h('div', { class: 'body' }, owner(me.user), a, b), windowFoot(shut, submit('Change')), () => apply(shut, 'Password changed.', [['admin', 'passwd'], a.input.value, b.input.value]));
}, 'input');

const changeName = () => dialog('Change the name', shut => {
  const f = field('Name of the NAS', { value: host(), maxlength: 15, required: true }, 'The page is at a new address afterwards. Copies that are running stop.');
  return form(h('div', { class: 'body' }, f), windowFoot(shut, submit('Change')), async () => {
    const n = f.text().toLowerCase();
    if (n === host()) return shut();
    const r = await change(['name', n]);
    if (!r.ok) return r.text;
    moved(n);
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
  const more = h('div', { class: 'two', hidden: !now }, ip, mask, router, dns);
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
function plain(title, text, ...more) {
  const top = h('h1', { tabindex: -1 }, title);
  show(h('main', { class: 'alone' }, h('div', { class: 'card' }, top, text && h('p', {}, text), more)));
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
  plain('The NAS has a new address', trial ? 'Open it now and sign in. If nobody does that within two minutes, the NAS goes back to its old address.' : 'It can take a minute until it works.',
    h('div', { class: 'gap' }, h('a', { href: url, class: 'btn main' }, 'Open ' + url)));
}

// --- Signing in --------------------------------------------------------------------------------------------------------

function signedOut(text = 'You were signed out. Sign in again.') {
  if (!me.user) return;
  me = { ...me, user: null, token: null };
  conf = live = last = null;
  offline(false);
  job?.el.remove();
  login(text);
}

function login(text) {
  setTitle('Sign in');
  const name = field('Name', { name: 'username', autocomplete: 'username', maxlength: 31, required: true });
  const pw = password('Password', 'current-password');
  const f = form([name, pw], h('div', {}, submit('Sign in')), async () => {
    try {
      const r = await ask('login', { name: name.text(), password: pw.input.value });
      if (!r.ok) return r.text;
      await start(r);
    } catch { return SILENT; }
  });
  show(h('main', { class: 'alone' }, h('div', { class: 'card' }, h('h1', {}, brand(me.name || 'NAS')), h('p', {}, text || 'Sign in to look after your NAS.'), f)));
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

function wizard(to, first, ...kids) {
  step = to;
  tick = [];
  setTitle('Setup: ' + STEPS[to]);
  const reach = i => me.user && i > 0 && i < 4 && to < 4 && (i <= to || i <= (draft.reach || 0));
  const body = h('main', { class: 'card step' }, kids);
  show(h('div', { class: 'setup' }, brand('featherNAS'),
    h('ol', { class: 'steps', 'aria-label': 'Steps' }, STEPS.map((t, i) => h('li', {}, h('button', { type: 'button', 'aria-current': i === to && 'step', disabled: i !== to && !reach(i), onclick: () => go(i) }, i + 1 + ' ' + t)))), body));
  draft.reach = Math.max(draft.reach || 0, to);
  const top = body.querySelector('h1');
  top.setAttribute('tabindex', -1);
  focusFirst(body, first, top);
}
const go = i => [stepYou, stepName, stepDisks, stepFolder, stepDone][i]();
const foot = (back, next, action) => h('div', { class: 'foot' }, back != null ? button('Back', () => go(back)) : h('span'), next && (action ? button(next, action, 'main') : submit(next)));
// A step is one form with Back and Next at the bottom
const stepForm = (kids, back, next, go) => form(kids, foot(back, next), go);

function stepYou() {
  const name = keep(field('Name', { value: draft.name || '', name: 'username', autocomplete: 'username', maxlength: 31, required: true }, 'Small letters and numbers', loginName), 'name');
  const pw = password('Password', 'new-password', 10);
  let id = '', code = null, pressed = 'waiting', sent = false, timer2 = 0, waiting = null;

  const claim = async () => {
    const r = await ask('claim', { name: name.text(), password: pw.input.value, id, code: code ? code.input.value : '' });
    if (!r.ok) return r.text;
    clearTimeout(timer2);
    draft.name = name.text();
    await start(r);
  };
  const listen = async () => {
    clearTimeout(timer2);
    if (step !== 0 || me.user) return;
    try {
      const r = await ask('button', { id });
      if (r.ok) { id = r.id; pressed = r.button; }
      if (waiting && pressed === 'yours' && !sent) { sent = true; const t = await claim(); if (t) { sent = false; waiting(t); } }
      else if (waiting) waiting(pressed === 'crowded' ? 'Another device has this page open too, or had it open a moment ago. Close it there, wait five minutes and press the button again, or use the setup code.' : '');
    } catch { waiting?.('The NAS does not answer. Wait with the button.'); }
    timer2 = setTimeout(listen, 2000);
  };
  // Say that we are here from the start, so that an early press of the button counts too
  listen();
  // And say when we go, so that this device does not count as a second one afterwards
  onpagehide = () => { if (id && !me.user) navigator.sendBeacon('/api/button', new URLSearchParams({ id, bye: 1 })); };

  const prove = () => {
    const err = h('p', { class: 'error', role: 'alert' }), withCode = h('div');
    waiting = t => { if (err.textContent !== t) err.textContent = t; };
    const other = button('Use a setup code instead', () => {
      other.remove();
      code = field('Setup code', { maxlength: 24, required: true }, 'On the NAS, run: feather-ctl admin code');
      withCode.append(form(code, h('div', { class: 'acts' }, submit('Go on')), async () => { try { return await claim(); } catch { return SILENT; } }));
      code.input.focus();
    }, 'quiet');
    const box = [[2, 2, 60, 80, 6], [20, 10, 16, 64, 2], [40, 10, 16, 64, 2]].map(([x, y, width, height, rx]) => s('rect', { x, y, width, height, rx, class: 'box' }));
    wizard(0, '', h('h1', {}, 'Press the button on the NAS'), h('p', {}, 'This shows that the NAS is yours and not somebody else’s on the network.'),
      me.first_start && h('p', { class: 'note' }, icon('info', '1.25rem'), h('span', {}, 'This NAS runs featherNAS for the first time. If nobody presses the button within 15 minutes, it goes back to QNAP’s system. Nothing is lost then: restart the NAS to try again.')),
      h('div', { class: 'press' }, s('svg', { width: 64, height: 84, viewBox: '0 0 64 84', 'aria-hidden': 'true' }, box, s('circle', { cx: 11, cy: 62, r: 5, class: 'dot' })),
        h('div', {}, h('b', {}, 'The copy button on the front, at the USB port'), h('p', { class: 'soft' }, 'Then this goes on by itself.'))),
      err, withCode, h('div', { class: 'foot' }, button('Back', () => { waiting = null; code = null; draw(); }), other));
    if (pressed === 'yours') listen();
  };
  const draw = () => wizard(0, 'input', stepForm([h('h1', {}, 'Create your login'), h('p', {}, 'This person can change everything on the NAS.'), name, pw], null, 'Next', prove));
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
  const why = failed && h('p', { class: 'error', role: 'alert' }, failed.text);
  if (earlier && !draft.erase) {
    return wizard(2, '', title('These disks already have your files'), h('p', {}, 'They were used with featherNAS before. You can go on with everything that is on them.'), why,
      h('div', { class: 'acts' }, button('Keep my files', async () => {
        const r = await change(['disks', 'adopt', earlier.detail]);
        if (!r.ok) return say(r.text, 'bad');
        await poll();
        working();
      }, 'main'), button('Erase them and start over', () => { draft.erase = 1; stepDisks(true); })), foot(1));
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
    warning('Everything on ' + (b ? 'both disks' : 'the disk') + ' will be erased. You type ', h('b', {}, 'ERASE'), ' first.'),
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
  const own = pick('Access for ' + me.user, LEVELS, 'write');
  const added = h('div'), extra = [];
  const more = button('Add another person', () => {
    const n = field('Name', { maxlength: 31, required: true }, 'Small letters and numbers', loginName), p = password('Password', 'new-password', 8), l = pick('Access', LEVELS, 'write');
    const x = { n, p, l };
    extra.push(x);
    const box = h('div', { class: 'slim person' }, n, p, h('div', { class: 'row' }, l, button('Leave out', () => { extra.splice(extra.indexOf(x), 1); box.remove(); more.focus(); }, 'quiet')));
    added.append(box);
    n.input.focus();
  });
  wizard(3, 'input', stepForm([h('h1', {}, 'Make your first folder'), h('p', {}, 'You can add more folders and people later.'), name,
    h('div', { class: 'row slim fact' }, h('b', {}, me.user), own), added, h('div', { class: 'acts' }, more)], 2, 'Finish', async () => {
    const who = [me.user + '=' + own.value];
    for (const x of [...extra]) {
      const n = x.n.text();
      if (!people().includes(n)) {
        const r = await change(['user', 'add', n], x.p.input.value);
        if (!r.ok) return n + ': ' + r.text;
        await refresh();
      }
      who.push(n + '=' + x.l.value);
    }
    const r = await change(['share', 'add', name.text(), ...who.filter(w => people().includes(w.split('=')[0]))]);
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
  const way = (t, text, ...rest) => h('section', { class: 'way' }, h('h2', {}, t), h('small', {}, text), rest);
  wizard(4, '', h('h1', {}, 'Your NAS is ready'), h('p', {}, 'Sign in to the folder as ' + me.user + ', with the password you just chose.'),
    way('Windows', 'Paste this into the address bar of the Explorer.', copyable(windows(f), 'the address for Windows')),
    way('Mac', 'In the Finder, choose Go, then Connect to Server.', copyable(mac(f), 'the address for Mac')),
    way('iPhone and Android', 'iPhone: in Files, tap the three dots, then Connect to Server. Android: use a file app that can open SMB.', copyable('smb://' + (ip || host() + '.local'), 'the address for phones')),
    warning(QNAP_PAGE),
    draft.fixed && warning('The NAS now changes to ' + draft.fixed + '. Open its home page within two minutes, else it goes back to an automatic address.'),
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
    plain('The NAS does not answer', 'Trying again…');
    return setTimeout(start, 3000);
  }
  if (me.phase === 'starting') {
    plain('The NAS is starting', 'One moment…');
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
