// The viewer: a window over the page Folders for pictures, videos, texts and Markdown. A script of its own, app.js loads it when
// somebody opens the first one. The NAS only sends the file as it is (`do=see` in web/README.md), all the work is done here
{
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(VIEWER);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];

  // So much of a text is shown, and so large may a picture be for the small preview
  const MOST = 2 ** 20, SMALL = 8 * MOST;
  // Everything else that canSee() lets through is text
  const sort = r => ({ Picture: 'picture', Video: 'video' })[kindOf(r)] || 'text';
  const marked = r => /^(md|markdown)$/.test(ending(r));
  const same = (a, b) => a[1] === b[1] && a[2] === b[2] && a[3] === b[3];

  // Gets an address for a file. Answers with what is wrong, or with nothing. `again`: another try can help
  const ticket = async (path, it) => {
    const a = await talk('see', path, { name: it.r[1] }, null, it.stop.signal);
    it.src = '/get/' + a.id;
    return a.ok ? null : { text: a.text, again: true };
  };
  // What the NAS says instead of a file is a line of text. Without a session it is the same as for every other address
  const refused = async a => ({ text: a.status === 503 || !a.headers.get('Content-Type')?.includes('json') ? (await a.text()).trim() : SIGN_IN, again: true });
  // A picture or a video does not say why it failed. The first byte of the file tells if it was the NAS, or the browser: `cannot`
  const why = async (it, cannot) => {
    try {
      const a = await fetch(it.src, { headers: { Range: 'bytes=0-0' }, cache: 'no-store', signal: it.stop.signal });
      // 416: the file is empty, so it has no first byte
      return a.ok || a.status === 416 ? { text: cannot } : await refused(a);
    } catch { return { text: SILENT, again: true }; }
  };
  // Ends what a picture or a video loads. To take it out of the page is not enough: the browser would go on and keep the NAS busy
  const drop = el => {
    if (!el) return;
    el.pause?.();
    el.removeAttribute('src');
    el.load?.();
  };
  // Two bytes at the beginning tell of UTF-16. Otherwise it is UTF-8, if all of it fits, or what Windows wrote in the past. `cut`: the
  // last letter may not be complete
  const letters = (bytes, cut) => {
    const as = (name, how) => new TextDecoder(name, how).decode(bytes, { stream: cut });
    if (bytes[0] === 0xff && bytes[1] === 0xfe) return as('utf-16le');
    if (bytes[0] === 0xfe && bytes[1] === 0xff) return as('utf-16be');
    try { return as('utf-8', { fatal: true }); } catch { return as('windows-1252'); }
  };

  // --- The window ---

  const open = r => {
    const path = F.path, id = 'd' + ++ids;
    let rows = F.rows, list = rows.filter(canSee), at = list.findIndex(x => x[1] === r[1]);
    // It may have been deleted while this script was on its way
    if (at < 0) { list = [r]; at = 0; }
    // `now`: the file on the stage. `ahead`: the next picture, loaded before anybody asks for it, only ever one. `way`: 1 or -1, where
    // one is going. Each of them is { r, stop, end }, and nothing of it is loaded any more after end()
    let now = null, ahead = null, way = 1, timer = 0;

    const save = () => download([list[at]], path);
    const title = h('h2', { id, class: 'cut', tabindex: -1 }), place = h('span'), told = h('span', { class: 'sr', role: 'status' });
    const back = button(pic('next'), () => step(-1), 'quiet round', { 'aria-label': 'Previous file' });
    const next = button(pic('next'), () => step(1), 'quiet round', { 'aria-label': 'Next file' });
    const nav = h('nav', { 'aria-label': 'Files in this folder' }, back, place, next);
    const raw = h('input', { type: 'checkbox', role: 'switch', onchange: () => { d.touched = false; if (now?.text !== undefined) words(); } });
    const written = h('label', { class: 'written' }, 'As written', raw);
    const stage = h('div', { class: 'stage' });
    const d = h('dialog', { class: 'viewer', 'aria-labelledby': id },
      // It gets the focus when somebody clicks on a place that does nothing, so that the keys still arrive here
      h('div', { tabindex: -1 }, title, nav,
        h('div', { class: 'acts' }, written, button([pic('downloads'), h('span', {}, 'Download')], save, '', { 'aria-label': 'Download' }), closer(() => d.shut())),
        stage, told));

    const put = (...kids) => {
      if (stage.contains(document.activeElement)) title.focus();
      fill(stage, kids);
    };
    const loading = () => h('p', { class: 'wait' }, 'Loading…');
    const loaded = () => stage.querySelector('.wait')?.remove();
    // One sentence instead of the file
    const fault = bad => {
      drop(now.el);
      stage.className = 'stage text';
      put(h('div', { class: 'empty', role: 'alert' }, pic(LINES[kindOf(now.r)] ? kindOf(now.r) : 'file'), h('b', {}, bad.text),
        h('div', { class: 'acts' }, bad.again && button('Try again', () => show()), button('Download', save, 'main'))));
    };

    // Pictures begin to load here, so that this works for the next one too
    const start = r => {
      const it = { r, stop: new AbortController() };
      it.end = () => { it.stop.abort(); drop(it.el); };
      if (sort(r) === 'picture') it.done = new Promise(end => {
        it.el = h('img', { alt: safe(r[1]), draggable: 'false', onload: () => end(null), onerror: async () => end(await why(it, 'Your browser cannot show this picture.')) });
        ticket(path, it).then(bad => { if (bad || it.stop.signal.aborted) end(bad); else it.el.src = it.src; });
      });
      return it;
    };
    const draw = {
      async picture(it) {
        // It can be seen while it comes
        stage.append(it.el);
        const bad = await it.done;
        if (it !== now) return;
        if (bad) return fault(bad);
        loaded();
        it.el.classList.add('here');
        stage.classList.toggle('more', it.el.naturalWidth > it.el.width + 1);
        const then = list[at + way];
        if (then && sort(then) === 'picture') ahead = start(then);
      },
      // `from` and `going`: where it was, and if it was playing
      async video(it, from = 0, going = false) {
        const bad = await ticket(path, it), cannot = 'Your browser cannot play this video.', began = Date.now();
        if (it !== now) return;
        if (bad) return fault(bad);
        let good = false;
        const el = it.el = h('video', { controls: true, playsinline: true, preload: 'metadata', 'aria-label': safe(it.r[1]), src: it.src,
          onloadedmetadata: () => {
            if (it !== now) return;
            // Only the sound can be played
            if (!el.videoWidth) return fault({ text: cannot });
            good = true;
            loaded();
            if (from) el.currentTime = from;
            if (going) el.play().catch(() => {});
          },
          onerror: async () => {
            const { currentTime, paused } = el, bad = await why(it, cannot);
            if (it !== now || it.el !== el) return;
            // It was fine until now, so the NAS has restarted or forgotten the address. With a new one it goes on where it was
            if (!good || Date.now() - began < 5000) return fault(bad);
            drop(el);
            put(loading());
            draw.video(it, currentTime, !paused);
          } });
        stage.append(el);
      },
      async text(it) {
        let bad = await ticket(path, it), bytes = new Uint8Array(), all = 0;
        if (!bad) try {
          const a = await fetch(it.src, { headers: { Range: 'bytes=0-' + (MOST - 1) }, cache: 'no-store', signal: it.stop.signal });
          if (a.ok) {
            bytes = new Uint8Array(await a.arrayBuffer());
            all = +a.headers.get('Content-Range')?.split('/')[1] || bytes.length;
          // An empty file has no part that one could ask for
          } else if (a.status !== 416) bad = await refused(a);
        } catch { bad = { text: SILENT, again: true }; }
        if (it !== now) return;
        if (bad) return fault(bad);
        it.cut = all > bytes.length;
        it.text = letters(bytes, it.cut).replace(/\r\n?/g, '\n');
        words();
      },
    };
    const words = () => {
      const { text, cut, r } = now;
      put(h('div', { class: 'read', tabindex: 0, role: 'region', 'aria-labelledby': id },
        cut && h('p', { class: 'soft' }, 'Only the first 1 MB is shown. Download the file to see all of it.'),
        !text ? h('p', { class: 'soft' }, 'This file is empty.') : marked(r) && !raw.checked ? markdown(text) : h('pre', {}, text)));
    };

    const show = quick => {
      const r = list[at], what = sort(r), ready = ahead && same(ahead.r, r) ? ahead : null;
      clearTimeout(timer);
      now?.end();
      if (!ready) ahead?.end();
      now = ready;
      ahead = null;
      title.textContent = safe(r[1]);
      place.textContent = num(at + 1, 0) + ' of ' + num(list.length, 0);
      if (quick) told.textContent = title.textContent + ', ' + place.textContent;
      // A button that is switched off loses the focus, and then no key would arrive here any more
      for (const [b, to] of [[back, at - 1], [next, at + 1]]) {
        if (!list[to] && document.activeElement === b) title.focus();
        b.disabled = !list[to];
      }
      if (!marked(r) && document.activeElement === raw) title.focus();
      written.hidden = !marked(r);
      nav.hidden = list.length < 2;
      stage.className = 'stage ' + what;
      put(loading());
      const go = () => { now ||= start(r); draw[what](now); };
      // Whoever holds an arrow key passes many files. Only the one where they stop is loaded
      if (quick && !ready) timer = setTimeout(go, 150); else go();
    };
    const step = n => {
      // The list may have been read again since then. If this file is gone by now, the old list is still good for going on
      if (rows !== F.rows && F.path === path) {
        rows = F.rows;
        const fresh = rows.filter(canSee), i = fresh.findIndex(x => x[1] === list[at][1]);
        if (i >= 0) { list = fresh; at = i; }
      }
      if (!list[at + n]) return;
      way = n;
      at += n;
      show(true);
    };

    // --- Keys, mouse and fingers ---

    const big = () => stage.classList.contains('big');
    // A large picture fits into the window, or each of its points is as large as it is. `x` and `y`, from 0 to 1: this place of it stays in sight
    const zoom = (on, x = .5, y = .5) => {
      const el = stage.querySelector('img.here');
      if (!el || on === big() || (on && el.naturalWidth <= el.width + 1)) return;
      stage.classList.toggle('big', on);
      stage.scrollTo(x * el.width - stage.clientWidth / 2, y * el.height - stage.clientHeight / 2);
    };
    const tab = e => {
      // The one in lift() does not know videos and texts
      e.stopImmediatePropagation();
      const all = [...d.querySelectorAll('button,input,a,video,[tabindex="0"]')].filter(x => !x.disabled && x.checkVisibility?.() !== false), here = all.indexOf(document.activeElement);
      // A video has buttons of its own in it. The browser goes through them
      if (e.target.tagName === 'VIDEO' || (e.shiftKey ? here > 0 : here < all.length - 1)) return;
      e.preventDefault();
      all.at(e.shiftKey ? -1 : 0).focus();
    };
    d.addEventListener('keydown', e => {
      const { key, target: { tagName } } = e;
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (key === 'Tab') return tab(e);
      // A video that has the focus knows the same keys
      if (tagName === 'VIDEO') return;
      const box = big() ? stage : stage.querySelector('.read'), page = box && box.clientHeight * .9, side = { ArrowLeft: -1, ArrowRight: 1 }[key];
      const move = { ArrowUp: -60, ArrowDown: 60, PageUp: -page, PageDown: page, Home: -1e9, End: 1e9 }[key];
      if (side) big() ? stage.scrollBy(side * 60, 0) : step(side);
      else if (box && move) box.scrollBy(0, move);
      else if (key === '+' || key === '=' || key === '-') zoom(key !== '-');
      else if (key === ' ' && now?.el?.play && !/BUTTON|INPUT/.test(tagName)) now.el.paused ? now.el.play().catch(() => {}) : now.el.pause();
      else return;
      e.preventDefault();
    });
    let finger = false, tapped = -1e9, from = null;
    stage.addEventListener('click', e => {
      if (e.target.tagName !== 'IMG') return;
      // A finger has to tap twice. Once is often a mistake
      if (finger && e.timeStamp - tapped > 350) { tapped = e.timeStamp; return; }
      tapped = -1e9;
      const box = e.target.getBoundingClientRect();
      zoom(!big(), (e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height);
    });
    // To the side goes to the next one. Not in a picture that is larger than the window, not with two fingers, and not at the bottom of a
    // video, where one looks for another place in it
    stage.addEventListener('pointerdown', e => {
      finger = e.pointerType !== 'mouse';
      const free = finger && e.isPrimary && !big() && !(visualViewport?.scale > 1.01) && !(e.target.tagName === 'VIDEO' && e.offsetY > e.target.clientHeight - 90);
      from = free ? [e.clientX, e.clientY] : null;
    });
    stage.addEventListener('pointercancel', () => { from = null; });
    stage.addEventListener('pointerup', e => {
      if (!from) return;
      const x = e.clientX - from[0], y = e.clientY - from[1];
      from = null;
      if (Math.abs(x) > 50 && Math.abs(x) > 2 * Math.abs(y)) step(x < 0 ? 1 : -1);
    });

    d.answer = () => {
      clearTimeout(timer);
      now?.end();
      ahead?.end();
      now = ahead = null;
      // The row of the file that was seen last. The focus goes to the list by itself
      const i = F.path === path ? F.rows.findIndex(x => x[1] === list[at][1]) : -1;
      if (i >= 0) select(i);
    };
    lift(d, listBox);
    show();
    title.focus();
  };

  // --- The small preview beside the list ---

  // The properties are drawn again after every change. For the same picture they get the same element back, so nothing is loaded twice
  let mini = { key: '' };
  const glance = r => {
    const key = r && canSee(r) && sort(r) === 'picture' && r[3] > 0 && r[3] < SMALL ? [...F.path, ...r.slice(1, 4)].join('/') : '';
    if (key === mini.key) return mini.el;
    clearTimeout(mini.timer);
    mini.stop?.abort();
    drop(mini.img);
    mini = { key };
    if (!key) return;
    const path = F.path, stop = new AbortController(), it = mini = { key, r, stop };
    it.img = h('img', { alt: '', onload: () => it.el.classList.add('here'), onerror: () => { it.el.hidden = true; } });
    it.el = h('button', { type: 'button', class: 'glance', id: 'side glance', 'aria-label': 'Open ' + safe(r[1]), onclick: () => see(r) }, it.img);
    // Whoever walks through the list passes many
    it.timer = setTimeout(async () => {
      // Nobody can see it now. The next time it is asked for, it begins again
      if (!it.el.isConnected || document.querySelector('dialog')) return void (mini = { key: '' });
      const bad = await ticket(path, it);
      if (it !== mini) return;
      if (bad) it.el.hidden = true; else it.img.src = it.src;
    }, 300);
    return it.el;
  };

  // --- Markdown ---

  // Small and safe. Everything is made with h(), HTML stays the text that it is, and only http and https can be followed. A file can be
  // made to hurt, so a megabyte of "*" or ">" must not take longer than a normal one: nothing here goes back over the text again and
  // again, and depth and number of elements have an end. What comes after that is shown as it was written
  const DEEP = 8, MANY = 20000, OPEN = 20;
  const blank = l => !l.trim();
  const lead = l => { let n = 0; while (l[n] === ' ') n++; return n; };
  const TITLE = /^ {0,3}(#{1,6})(?:[ \t]+([^]*))?$/, QUOTE = /^ {0,3}>/, ITEM = /^( {0,3})([-*+]|\d{1,9}[.)])(?= |$)/, UNDER = /^ {0,3}(=+|-{2,}) *$/;
  const fence = l => { const m = /^ {0,3}(`{3,}|~{3,})([^]*)$/.exec(l); return m && !(m[1][0] === '`' && m[2].includes('`')) ? m : null; };
  const rule = l => /^ {0,3}[-*_]/.test(l) && /^(-{3,}|\*{3,}|_{3,})$/.test(l.replace(/[ \t]+/g, ''));
  // Does this line end the paragraph before it? A number only if it is the first: a sentence can have "2027." at the start of a line
  const starts = l => {
    if (lead(l) > 3) return false;
    const m = ITEM.exec(l);
    return !!fence(l) || TITLE.test(l) || QUOTE.test(l) || rule(l) || (!!m && !blank(l.slice(m[0].length)) && !(parseInt(m[2], 10) !== 1 && /\d/.test(m[2])));
  };
  // The cells of a line in a table. "\|" is not the end of one
  const cells = l => {
    const all = [], t = l.trim();
    let from = t[0] === '|' ? 1 : 0;
    for (let i = from; i < t.length; i++) {
      if (t[i] === '\\') i++;
      else if (t[i] === '|') { all.push(t.slice(from, i).trim()); from = i + 1; }
    }
    if (from < t.length) all.push(t.slice(from).trim());
    return all;
  };
  // A table begins with two lines: the names of the columns, and ":---", ":---:" or "---:" for the side of each. Returns the sides
  const table = (l, below) => {
    if (below === undefined || !l.includes('|') || !below.includes('-') || !/^[ \t:|-]+$/.test(below)) return null;
    const all = cells(below).map(c => /^(:?)-+(:?)$/.exec(c));
    if (!all.length || all.length > 50 || !all.every(Boolean) || cells(l).length !== all.length) return null;
    return all.map(m => m[2] ? m[1] ? 'mid' : 'end' : null);
  };
  // Backslash, code, stars, lines, brackets, the end of a line, and addresses
  const SIGNS = /\\[^]|`+|\*+|_+|!?\[|\]|\r|<?https?:\/\/[^\s<>[\]`"]+/g, SIGN = /[!-/:-@[-`{-~]/, LETTER = /[\p{L}\p{N}]/u;
  const web = t => {
    try { const u = new URL(t); return t.length < 2000 && /^https?:$/.test(u.protocol) ? u.href : ''; } catch { return ''; }
  };
  // The dot after an address belongs to the sentence
  const bare = u => {
    const pair = u.includes('(');
    let n = u.length;
    while (n && (".,;:!?'*_~".includes(u[n - 1]) || (u[n - 1] === ')' && !pair))) n--;
    return u.slice(0, n);
  };
  // What stands in the round brackets after "[text]", and where they end
  const target = (t, from) => {
    if (t[from] !== '(') return null;
    for (let i = from, deep = 0; i < t.length && i < from + 2000 && !'[\n\r'.includes(t[i]); i++) {
      if (t[i] === '(') deep++;
      if (t[i] === ')' && !--deep) return { url: /^<?([^\s>]*)/.exec(t.slice(from + 1, i).trim())[1], end: i + 1 };
    }
    return null;
  };
  // One after the other, because a function does not take any number of them at once. Texts side by side become one
  const add = (el, kids) => {
    let text = '';
    for (const k of kids) {
      if (typeof k === 'string') { text += k; continue; }
      if (text) el.append(text);
      text = '';
      el.append(k);
    }
    if (text) el.append(text);
    return el;
  };

  const markdown = text => {
    let made = 0;
    const make = (tag, props, kids = []) => { made++; return add(h(tag, props), kids); };
    const link = (url, kids, props) => make('a', { href: url, target: '_blank', rel: 'noopener noreferrer', ...props }, kids);

    // The text of one paragraph, once from left to right. `out` is what is done, `open` the signs in it that may still find their other half
    const inline = text => {
      const out = [], open = [], ticks = new Map(), signs = new RegExp(SIGNS);
      // Where the backticks are, by how many stand together: code ends at the next ones of the same number
      for (const m of text.matchAll(/`+/g)) {
        if (!ticks.has(m[0].length)) ticks.set(m[0].length, { at: [], next: 0 });
        ticks.get(m[0].length).at.push(m.index);
      }
      const begin = o => {
        if (open.length >= OPEN) open.shift();
        open.push({ ...o, at: out.length });
      };
      // Everything after this open sign, and the sign itself is gone
      const close = k => {
        const kids = out.splice(open[k].at + 1);
        out.pop();
        open.length = k;
        return kids;
      };
      let from = 0, m;
      while (made < MANY && (m = signs.exec(text))) {
        const all = m[0], c = all[0], end = m.index + all.length;
        if (m.index > from) out.push(text.slice(from, m.index));
        from = end;
        if (c === '\\') out.push(SIGN.test(all[1]) ? all[1] : all);
        else if (c === '\r') out.push(make('br'));
        else if (c === '`') {
          const t = ticks.get(all.length);
          while (t?.at[t.next] <= m.index) t.next++;
          const last = t?.at[t.next];
          if (last === undefined) { out.push(all); continue; }
          let code = text.slice(end, last).replace(/[\r\n]/g, ' ');
          if (code.startsWith(' ') && code.endsWith(' ') && !blank(code)) code = code.slice(1, -1);
          out.push(make('code', null, [code]));
          signs.lastIndex = from = last + all.length;
        } else if (c === '*' || c === '_') {
          // "_" inside a word is a part of a name. More than three together are only decoration
          const before = text[m.index - 1] ?? ' ', after = text[end] ?? ' ', word = x => c === '_' && LETTER.test(x);
          const ends = !blank(before) && !word(after), begins = !blank(after) && !word(before);
          let n = all.length;
          while (ends && n && n < 4) {
            // The nearest one of the same size, else the nearest smaller one: "**a *b***" ends two with three stars
            let k = open.findLastIndex(o => o.c === c && o.n === n);
            if (k < 0) k = open.findLastIndex(o => o.c === c && o.n < n);
            if (k < 0) break;
            const size = open[k].n, kids = close(k);
            n -= size;
            out.push(size === 1 ? make('em', null, kids) : make('strong', null, size === 2 ? kids : [make('em', null, kids)]));
          }
          if (n && n < 4 && begins) begin({ c, n });
          if (n) out.push(c.repeat(n));
        } else if (c === '[' || c === '!') {
          begin({ c: '[', image: c === '!' });
          out.push(all);
        } else if (c === ']') {
          const k = open.findLastIndex(o => o.c === '[');
          const to = k >= 0 ? target(text, end) : null, image = open[k]?.image, url = to && web(to.url);
          if (!to || !(image || url)) {
            // Not a link, or one to somewhere else. All of it stays as it is written
            if (k >= 0) open.splice(k, 1);
            out.push(all);
            continue;
          }
          const kids = close(k);
          if (image) out.push(make('span', { class: 'image' }, [pic('Picture'), ...(kids.length ? kids : ['Picture'])]));
          else {
            const a = link(url, kids.length ? kids : [url], { title: url });
            // No link inside another one
            a.querySelectorAll('a').forEach(x => x.replaceWith(...x.childNodes));
            for (let i = open.length; i--;) if (open[i].c === '[' && !open[i].image) open.splice(i, 1);
            out.push(a);
          }
          signs.lastIndex = from = to.end;
        } else {
          // An address as it is, or one in "<" and ">"
          const angle = c === '<' ? 1 : 0, closed = angle && text[end] === '>' ? 1 : 0, whole = all.slice(angle), url = closed ? whole : bare(whole), good = web(url);
          if (angle && !(closed && good)) out.push('<');
          out.push(good ? link(good, [url]) : url);
          if (closed && !good) out.push('>');
          signs.lastIndex = from = m.index + angle + url.length + closed;
        }
      }
      if (from < text.length) out.push(text.slice(from));
      return out;
    };

    // `tight`: the points of a list without empty lines between them have no paragraphs in them
    const blocks = (lines, deep, tight) => {
      const out = [];
      let i = 0, m;
      while (i < lines.length) {
        const l = lines[i];
        if (blank(l)) { i++; continue; }
        if (made >= MANY) { out.push(make('pre', null, [lines.slice(i).join('\n')])); break; }
        if (lead(l) > 3) {
          const code = [];
          while (i < lines.length && (lead(lines[i]) > 3 || blank(lines[i]))) code.push(lines[i++].slice(4));
          out.push(make('pre', null, [code.join('\n').trimEnd()]));
        } else if ((m = fence(l))) {
          const pad = lead(l), size = m[1].length, last = m[1][0] === '`' ? /^ {0,3}`+ *$/ : /^ {0,3}~+ *$/, code = [];
          for (i++; i < lines.length && !(last.test(lines[i]) && lines[i].trim().length >= size); i++) code.push(lines[i].slice(Math.min(pad, lead(lines[i]))));
          i++;
          out.push(make('pre', null, [code.join('\n')]));
        } else if ((m = TITLE.exec(l))) {
          // The signs at its end are only decoration
          const t = (m[2] || '').trimEnd();
          let n = t.length;
          while (n && t[n - 1] === '#') n--;
          out.push(make('h' + m[1].length, null, inline(!n || t[n - 1] === ' ' ? t.slice(0, n).trimEnd() : t)));
          i++;
        } else if (rule(l)) {
          out.push(make('hr'));
          i++;
        } else if (QUOTE.test(l) && deep < DEEP) {
          const inner = [];
          while (i < lines.length && (QUOTE.test(lines[i]) || (!blank(lines[i]) && !blank(inner.at(-1)) && !starts(lines[i])))) inner.push(lines[i++].replace(/^ {0,3}> ?/, ''));
          out.push(make('blockquote', null, blocks(inner, deep + 1)));
        } else if ((m = ITEM.exec(l)) && deep < DEEP) {
          const kind = m[2].at(-1), first = parseInt(m[2], 10), items = [];
          let loose = false, gap = 0;
          while (i < lines.length && made < MANY && !rule(lines[i]) && (m = ITEM.exec(lines[i])) && m[2].at(-1) === kind) {
            made++;
            const rest = lines[i++].slice(m[0].length), pad = blank(rest) || lead(rest) > 4 ? 1 : lead(rest), room = m[0].length + pad, inner = [rest.slice(pad)];
            for (; i < lines.length; i++) {
              const x = lines[i];
              if (blank(x)) inner.push('');
              else if (lead(x) >= room) inner.push(x.slice(room));
              // The rest of a paragraph does not have to stand below its beginning
              else if (inner.at(-1) && !ITEM.test(x) && !starts(x)) inner.push(x);
              else break;
            }
            if (gap) loose = true;
            for (gap = 0; inner.length > 1 && !inner.at(-1); gap++) inner.pop();
            if (inner.indexOf('', 1) > 0) loose = true;
            const box = /^\[([ xX])\] /.exec(inner[0]);
            if (box) inner[0] = inner[0].slice(4);
            items.push([inner, box]);
          }
          const list = make(/\d/.test(l.trim()[0]) ? 'ol' : 'ul', first > 1 || first === 0 ? { start: first } : null);
          for (const [inner, box] of items) {
            const mark = box ? [h('input', { type: 'checkbox', disabled: true, checked: box[1] !== ' ', 'aria-label': 'Done' })] : [];
            list.append(add(h('li', { class: box && 'task' }), [...mark, ...blocks(inner, deep + 1, !loose)]));
          }
          out.push(list);
        } else if ((m = table(l, lines[i + 1]))) {
          const sides = m, line = (tag, l) => {
            const c = cells(l);
            // A cell too many goes to the last one, so that nothing is missing
            return make('tr', null, sides.map((side, k) => make(tag, { class: side }, inline(k === sides.length - 1 ? c.slice(k).join(' | ') : c[k] || ''))));
          };
          const top = line('th', l), body = [];
          for (i += 2; i < lines.length && made < MANY && !blank(lines[i]) && !starts(lines[i]); i++) body.push(line('td', lines[i]));
          out.push(h('div', { class: 'wide' }, make('table', null, [make('thead', null, [top]), make('tbody', null, body)])));
        } else {
          const text = [];
          let under;
          do text.push(lines[i++]); while (i < lines.length && !blank(lines[i]) && !(under = UNDER.exec(lines[i])) && !starts(lines[i]) && !table(lines[i], lines[i + 1]));
          if (under) i++;
          // Two spaces or a backslash at the end of a line: the next one really begins on a new line. "\r" stands for that, texts have none any more
          const kids = inline(text.map((x, k) => {
            const t = x.trim();
            if (k === text.length - 1) return t;
            return x.endsWith('  ') ? t + '\r' : t.endsWith('\\') ? t.slice(0, -1) + '\r' : t + '\n';
          }).join(''));
          if (under) out.push(make(under[1][0] === '=' ? 'h1' : 'h2', null, kids));
          else if (tight) for (const k of kids) out.push(k);
          else out.push(make('p', null, kids));
        }
      }
      return out;
    };

    let lines = text.split('\n').map(l => l[0] > ' ' ? l : l.replace(/^[ \t]+/, x => x.replaceAll('\t', '    ')));
    // Some programs for notes begin a file with a few lines about it between two "---"
    const about = lines[0] === '---' && !blank(lines[1] || '') ? lines.indexOf('---', 1) : -1, all = h('div', { class: 'marked' });
    if (about > 1 && about < 50) {
      all.append(make('pre', null, [lines.slice(1, about).join('\n')]));
      lines = lines.slice(about + 1);
    }
    return add(all, blocks(lines, 0));
  };

  viewer = { open, glance, markdown };
}
