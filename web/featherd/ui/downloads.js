// The page Downloads: torrents that the NAS loads by itself. A script of its own, app.js loads it when somebody opens the page. What
// the NAS says about them is in `loads`, asked for every 2 seconds. "Downloads" in web/README.md explains the fields
{
  Object.assign(LINES, {
    in: 'M10 3.5v12M5 10.5l5 5 5-5', pause: 'M7 5v10M13 5v10', play: 'M7 4.5v11l8.5-5.5z',
    again: 'M15.8 8.5A6 6 0 1 0 16 11.5M16.5 4v4.5H12', magnet: 'M4 4h3.5v6a2.5 2.5 0 0 0 5 0V4H16v6a6 6 0 0 1-12 0zM4 7h3.5M12.5 7H16', cable: 'M7 3v4M13 3v4M5 7h10v3a5 5 0 0 1-10 0zM10 15v2.5',
  });
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(SECOND);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];

  // What the NAS says now, also after a change
  const news = async () => { try { await askLoads(); } catch (e) { if (!(e instanceof Gone)) throw e; } run(); };
  const order = async (what, more = {}) => {
    let r;
    try { r = await ask('downloads', { do: what, ...more }); } catch { return { ok: false, text: SILENT }; }
    await news();
    return r;
  };
  // For buttons without a window of their own
  const told = r => { if (r.text) say(r.text, r.ok ? 'info' : 'warn', !r.ok); return r.ok; };
  const just = async (...a) => told(await order(...a));
  const vpn = async (...words) => { const r = await change(['vpn', ...words]); await news(); return told(r); };
  const open = () => loads.network === 'open';
  // "3.1 of 5.0 GB"
  const part = (a, b) => { const [n, unit] = bytes(a).split(' '), all = bytes(b); return (all.endsWith(' ' + unit) ? n : n + ' ' + unit) + ' of ' + all; };
  const rate = b => b > 0 && b < 1e6 ? Math.max(1, Math.round(b / 1000)) + ' KB/s' : speed(b);
  const split = path => path ? path.split('/') : [];
  const last = (share, path) => split(path).pop() || share || '';
  const wrong = (el, text) => fill(el, text && [icon('bad'), h('span', {}, text)]);
  const chooser = (accept, go) => { const i = h('input', { type: 'file', accept, multiple: true, onchange: () => { if (i.files.length) go([...i.files]); } }); i.click(); };

  // --- Which page it is ---

  let making = false, way = 'vpn', drawn = '';
  const turn = on => { making = on; frame(); scrollTo(0, 0); main.focus({ preventScroll: true }); };
  const kind = () => !loads ? '' : loads.state !== 'off' ? 'on' : making ? 'setup' : 'off';
  // Switched off, the page says which way it will be. So another way is another page
  const sight = () => kind() + (kind() === 'off' ? loads.network : '');
  downloads = () => {
    const seen = sight();
    let once = false;
    drawn = kind();
    if (drawn === 'on') making = false;
    tick.push(() => { if (page === 'downloads' && !once && sight() !== seen) { once = true; queueMicrotask(frame); } });
    return { off, setup, on }[drawn]?.() || [];
  };

  // Switched off. Whoever has chosen a way before only switches it on again
  const off = () => {
    const known = loads.network !== 'none', start = scene();
    start.append(pic('in', 'fall'));
    return [head('Downloads'), h('section', { class: 'card intro' }, start, h('h2', {}, known ? 'Downloads are switched off' : 'The NAS can load torrents by itself'),
      h('p', { class: 'soft' }, known ? (open() ? 'Without VPN: others see the address of your home.' : 'They go only through the VPN.') + ' The list and the files are still there.' : 'Give it a magnet link or a .torrent file. Your PC can be off.'),
      h('div', { class: 'acts' }, known && button(open() ? 'Switch on without VPN' : 'Switch on', () => just('on'), open() ? '' : 'main', { id: 'switch-on' }),
        button(known ? 'Another way' : 'Set it up', () => { way = open() ? 'open' : 'vpn'; turn(true); }, known ? '' : 'main', { id: 'set-up' })))];
  };

  // What the way without a VPN means. The same sentence wherever somebody can choose it
  const SEEN = 'Everybody who loads the same thing sees the internet address of your home, and your provider sees that you use torrents.';

  // --- Setting it up: the way torrents go out ---

  const trip = (middle, names) => h('div', { class: 'trip', 'aria-hidden': 'true' }, ['nas', middle, 'people'].map((p, i) => [i > 0 && h('i'), h('div', {}, h('span', {}, pic(p)), names[i])]));
  const goOut = async () => {
    if (told(await change(way === 'open' ? ['vpn', 'way', 'open', 'sure'] : ['vpn', 'way', 'vpn']))) await just('on');
  };
  const STEPS = [['Open the page for WireGuard files at mullvad.net', 'Log in there with your account number. The NAS never sees it.', 'https://mullvad.net/account/wireguard-config'],
    ['Platform: Linux. Then “Generate key”'], ['Choose a country', 'If you can leave city and server at “All”, do that: then the NAS can change the server by itself.'], ['“Download file”, at the bottom'], ['Drop it here, or choose it']];
  const setup = () => {
    const through = way === 'vpn', have = loads.vpn && loads.vpn.state !== 'off';
    const ways = choices('route', 'How should torrents go out?', [
      ['vpn', h('b', {}, 'Through your VPN', h('em', {}, 'Recommended')), h('small', {}, 'Others see an address of the VPN. If the VPN is not there, torrents wait.')],
      ['open', h('b', {}, 'Through your normal network'), h('small', {}, SEEN)],
    ], way, v => { way = v; frame(); main.querySelector('[name=route]:checked').focus(); });
    const next = !through ? h('div', {}, button('Switch on without VPN', goOut, '', { id: 'go' }))
      : have ? h('section', { class: 'card byfile' }, h('h2', {}, 'The NAS has a file for the VPN'), h('p', { class: 'soft' }, 'Torrents wait until the VPN is connected.'), button('Switch on', goOut, 'main', { id: 'go' }))
        : h('section', { class: 'card byfile' }, h('h2', {}, 'Get a file from Mullvad'),
          h('ol', { class: 'steps' }, STEPS.map(([t, more, href]) => h('li', {}, h('div', {}, h('b', {}, t), more && h('small', {}, more)), href && h('a', { class: 'btn', href, target: '_blank', rel: 'noreferrer noopener' }, 'Open mullvad.net')))),
          filePlace(goOut), h('p', { class: 'soft' }, 'This key is only for the NAS, do not use the file on another device as well. It counts as one of your 5 devices.'), h('p', { class: 'soft' }, 'Every other provider: drop its WireGuard file here.'));
    return [head('Set up downloads', 'How should torrents go out?', button('Cancel', () => turn(false), '', { id: 'no-setup' })), h('div', { class: 'two' }, h('div', { class: 'col' }, ways, next), h('div', { class: 'col' },
      h('section', { class: 'card' }, h('h2', {}, 'What the others see'), trip(through ? 'shield' : 'globe', ['Your NAS', through ? 'VPN' : 'Your router', 'Others']),
        h('p', { class: 'soft' }, through ? 'Whoever loads the same torrent sees the address of the VPN, not the one of your home. The VPN provider itself sees your address and could see where you go.' : 'Whoever loads the same torrent sees the address of your home.')),
      h('section', { class: 'card' }, h('h2', {}, 'Good to know'), h('p', { class: 'soft' }, 'A file can still be dangerous, and the web page where you found it has seen you.'),
        through && h('p', { class: 'soft' }, 'This page is not encrypted. The file is sealed before it leaves the browser: that helps against somebody who listens in your Wi-Fi, not against somebody who changes the page.'))))];
  };

  // The place for the file of the VPN. It is read here, sealed, and sent. `done` comes after the NAS has taken it. `take` is the one
  // on the screen, for a file that is dropped somewhere else on the page
  let take = null;
  function filePlace(done) {
    const title = h('b'), text = h('small'), err = h('p', { class: 'error', role: 'alert' }), more = h('div');
    const b = button('Choose a file', () => chooser('.conf,.zip', read), 'main', { id: 'vpn-file' }), box = h('div', { class: 'dash' }, pic('file'), h('div', {}, title, text), b);
    const show = (bad, name) => {
      title.textContent = name || (bad ? 'Drop another file here' : 'Drop the file here');
      text.textContent = 'It ends with .conf or .zip';
      box.classList.toggle('wrong', !!bad);
      wrong(err, bad);
      fill(more);
      b.classList.add('main');
      b.textContent = 'Choose a file';
    };
    const send = async (set, land) => {
      const [t, kept, all] = set.text(land), k = await change(['vpn', 'key']), r = k.ok ? await change(['vpn', 'file'], seal(k.text, t)) : k;
      if (!r.ok) return show(r.text);
      const less = kept < all && `The NAS has kept ${kept} of the ${all} servers, from all over the list. It does not need more.`;
      if (r.text || less) say([r.text, less].filter(Boolean).join(' '), 'info', true);
      await news();
      await done();
    };
    const read = files => press(b, async () => {
      let set;
      try { set = await vpnFiles(files); } catch (e) { return show(e.message); }
      const from = set.countries, sum = from.reduce((a, c) => a + c[2], 0);
      show('', files.length > 1 ? count(files.length, 'file') : files[0].name);
      text.textContent = sum ? count(sum, 'server') + (from.length > 1 ? ' in ' + from.length + ' countries' : '') : 'A WireGuard file';
      if (from.length < 2) return send(set, from[0]?.[0]);
      const land = pick('Country', from.map(([c, name, n]) => [c, name + ', ' + count(n, 'server')]), from[0][0]);
      // Now the country is what comes next
      b.classList.remove('main');
      b.textContent = 'Another file';
      fill(more, h('b', { class: 'label gap', 'aria-hidden': 'true' }, 'Country'), h('div', { class: 'land' }, land, button('Connect', () => send(set, land.value), 'main')));
      land.focus();
    });
    take = files => { if (b.isConnected) read(files); return b.isConnected; };
    show();
    return h('div', {}, box, err, more);
  }

  // --- The list ---

  // One line says how everything is: [colour, sign, what, more, button]
  const state = () => {
    const v = loads.vpn, t = loads.text, to = (p, name) => h('a', { class: 'btn', id: 'line', href: '#' + p }, name), mine = () => button('VPN', vpnWindow, 'quiet', { id: 'line' });
    switch (loads.state) {
      case 'getting': return ['off', 'spin', 'The program is being loaded', 'About 1.2 MB. That takes up to a minute.'];
      case 'failed': return ['bad', 'close', 'The program could not be loaded', t, button('Try again', () => just('on'), '', { id: 'line' })];
      case 'nodisk': return ['bad', 'disks', 'The disks are not available', 'Nothing can be loaded without them.', to('disks', 'Disks')];
      case 'offline': return ['warn', 'cable', 'The NAS has no internet', t || 'Plug it into your router.'];
      case 'full': return ['warn', 'disks', 'Everything pauses: less than 5 GB are free', t || 'It goes on by itself when there is room.', to('folders', 'Folders')];
      case 'waiting': switch (v?.state) {
        // On its way: nothing is wrong, and it takes some seconds
        case 'up': return ['off', 'spin', 'Getting ready', t];
        case 'connecting': return ['off', 'spin', 'Connecting to the VPN', 'Nothing goes out until then.', mine()];
        case 'clock': return ['off', 'before', 'The NAS does not know the right time yet', 'The VPN needs it. Nothing goes out until then.', mine()];
        case 'down': return ['off', 'shield', 'Paused: the VPN is not connected', v.text || t || 'Nothing goes out. It goes on by itself as soon as the VPN is back.', mine()];
        default: return ['off', 'shield', 'There is no file for the VPN', 'Nothing goes out. Drop the file here, or press “VPN”.', mine()];
      }
      default: return open() ? ['open', 'globe', 'Without VPN: others see the address of your home', t, button('Change', leave, 'quiet', { id: 'line' })]
        : ['good', 'shield', v?.address ? 'Private: others see an address ' + (v.country ? 'in ' + v.country : 'of the VPN') : 'Connected through the VPN', t || (v?.address ? '' : 'Which address others see is not known yet.'), mine()];
    }
  };
  const SPEEDS = [['0', 'As fast as possible'], ['5000', '5 MB/s at most'], ['1000', '1 MB/s at most']], BACK = [['0', 'As fast as possible'], ['500', '500 KB/s at most'], ['100', '100 KB/s at most']];
  const AFTER = [['fair', 'Until as much is given back', 'For 3 days at most'], ['long', 'Longer', 'For 30 days at most'], ['none', 'Not at all', 'Others get less, and you may load slower']];
  const labelled = (title, el, hint) => h('div', { class: 'field' }, h('b', { class: 'label', 'aria-hidden': 'true' }, title), el, hint && h('small', {}, hint));
  // A choice that counts at once. What was set another way is there as well
  const setting = (title, name, list) => {
    const now = String(loads.set[name]), p = pick(title, list.some(o => o[0] === now) ? list : [...list, [now, now + ' KB/s at most']], now);
    p.id = 'set-' + name;
    p.addEventListener('input', async () => { if (!await just('set', { [name]: p.value })) p.set(now); });
    return labelled(title, p);
  };
  const folderButton = (title, to, go, hint) => {
    const name = h('span', { class: 'grow' }), b = h('button', { type: 'button', class: 'input to', 'aria-haspopup': 'dialog', onclick: () => { b.focus(); picker(to(), go); } }, pic('folders'), name, pic('next'));
    const el = labelled(title, b, hint);
    el.show = () => { const [share, path] = to(); name.textContent = safe(last(share, path)) || 'Choose a folder'; b.setAttribute('aria-label', title + ': ' + safe([share, path].filter(Boolean).join('/'))); };
    el.show();
    return el;
  };

  // The list is on the disks, so without them nothing works. Without its program the NAS keeps links for later, and can do no more
  const takes = () => loads.state !== 'nodisk', works = () => !['getting', 'failed', 'nodisk'].includes(loads.state);
  const on = () => {
    const plus = button([pic('plus'), 'Add'], () => { add(); }, 'main', { id: 'add' });
    const sub = h('span'), line = h('section', { class: 'vpn', role: 'status' }), list = h('div', { class: 'rows' }), rows = new Map();
    const none = h('div', { class: 'nothing' }, pic('magnet'), h('b', {}, 'Nothing here yet'), h('span'));
    const clear = button('Take the ready ones off the list', () => just('clear'), 'quiet small', { id: 'clear' });
    const all = button('', () => just(all.go ? 'go' : 'pause', { id: 'all' }), 'quiet', { id: 'all' });
    const where = folderButton('Folder', () => [loads.set.share, loads.set.path], async ([share, ...path]) => { const r = await order('set', { share, path: path.join('/') }); return r.ok ? '' : r.text; });
    const pane = h('section', { class: 'loads' }, h('div', { class: 'reel' }, list, none), h('div', { class: 'total' }, sub, h('div', {}, clear, all)));
    const forall = h('section', { class: 'forall', 'aria-label': 'For all downloads' }, where, setting('Speed', 'speed', SPEEDS), setting('Speed to others', 'up', BACK), setting('Share afterwards', 'after', AFTER),
      button('Switch off', () => just('off'), 'quiet', { id: 'switch-off' }));
    // One stop for the Tab key, and then the arrows: 200 downloads would be 510 stops. `here` is that one stop, `side` the button of a row
    let here = null, side = 0;
    const fit = b => b.isConnected && !b.hidden && !b.disabled, stop = b => { if (here !== b) { if (here) here.tabIndex = -1; here = b; if (b) b.tabIndex = 0; } };
    const inRow = (el, at = side) => { const all = [...el.querySelectorAll('button')]; return all.slice(at).concat(all.slice(0, at).reverse()).find(fit); };
    list.addEventListener('focusin', e => { stop(e.target); side = [...e.target.closest('.load').querySelectorAll('button')].indexOf(e.target); });
    list.addEventListener('keydown', e => {
      const all = [...list.children], y = all.indexOf(e.target.closest('.load')), by = { ArrowDown: 1, ArrowUp: -1, PageDown: 10, PageUp: -10, Home: -all.length, End: all.length }[e.key], x = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (y < 0 || !(by || x) || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      if (x) { const mine = [...all[y].querySelectorAll('button')].filter(fit); mine[mine.indexOf(e.target) + x]?.focus(); return; }
      // Not every row has every button. The next one is again at the side where somebody began
      const keep = side;
      inRow(all[Math.min(all.length - 1, Math.max(0, y + by))])?.focus();
      side = keep;
    });
    let was = '';
    tick.push(() => {
      if (kind() !== 'on') return;
      const now = state(), key = JSON.stringify([now.slice(0, 4), loads.network]), l = loads.list, runs = loads.state === 'on', some = (...of) => l.filter(d => of.includes(d.state)).length, busy = some('loading'), next = some('looking', 'waiting');
      plus.hidden = !takes();
      if (key !== was) {
        const had = line.contains(document.activeElement);
        was = key;
        line.className = 'vpn is-' + now[0];
        // As it should be, it is one more fact at the side. Anything else stands above the list, and so does the way without a VPN
        const to = now[0] === 'good' ? forall : pane;
        if (line.parentNode !== to) to.prepend(line);
        const [what, more] = now[0] === 'open' ? now[2].split(/(?=:)/) : [now[2]];
        fill(line, now[1] === 'spin' ? h('i', { class: 'spin' }) : pic(now[1]), h('div', {}, h('b', {}, what, more && h('span', {}, more)), now[3] && h('small', {}, now[3])), now[4]);
        if (had) (document.getElementById('line') || main).focus();
      }
      const words = !takes() ? '' : !runs ? 'What you add waits, and starts by itself.' : (busy ? (busy > 1 ? busy + ' are' : 'One is') + ' loading with ' + rate(loads.down) + (busy > 1 ? ' together' : '') + (next ? ', ' + (next > 1 ? next + ' are' : 'one is') + ' waiting' : '') : '');
      if (sub.textContent !== words) sub.textContent = words;
      // Rows stay the same ones, so that nothing is lost while somebody uses them
      const using = list.contains(document.activeElement), index = [...list.children].findIndex(r => r.contains(here));
      for (const [id, r] of rows) if (!l.some(d => d.id === id)) { rows.delete(id); r.remove(); }
      l.forEach((d, i) => {
        if (!rows.has(d.id)) rows.set(d.id, row(d.id));
        const r = rows.get(d.id);
        if (list.children[i] !== r) list.insertBefore(r, list.children[i] || null);
        r.show(d, runs);
      });
      // The one it was may be gone, or have nothing to do any more. Then it is the one that is there now
      if (!here || !fit(here)) {
        const at = here?.isConnected ? here.closest('.load') : list.children[Math.min(Math.max(0, index), l.length - 1)];
        stop(at && inRow(at) || [...list.querySelectorAll('button')].find(fit) || null);
        if (using) (here || main).focus();
      }
      none.hidden = l.length > 0 || !takes();
      none.lastChild.textContent = takes() ? 'Drop a magnet link or a .torrent file on this page, or press “Add”.' : '';
      clear.hidden = !some('ready');
      const going = some('looking', 'loading', 'waiting', 'checking') > 0;
      all.hidden = !works() || (!going && !some('paused'));
      for (const e of [where.querySelector('button'), document.getElementById('set-after')]) e.disabled = !takes();
      all.go = !going;
      all.textContent = going ? 'Pause all' : 'Go on with all';
      where.show();
    });
    return h('div', { class: 'fills' }, head('Downloads', '', plus), h('div', { class: 'card desk' }, pane, forall));
  };

  // What a row says: [sign, text, its bar is only a memory]
  const SAYS = {
    looking: () => ['find', 'Is looking for somebody who has it', true],
    loading: d => ['in', part(d.have, d.size) + (d.left == null ? '' : ', ' + timeLeft(d.left))],
    waiting: () => ['before', 'Is next in line: 5 are loading already', true],
    paused: d => ['pause', 'You have paused it' + (d.have ? ' at ' + part(d.have, d.size) : ''), true],
    checking: d => ['disks', 'Is compared with what is on the disk: ' + Math.floor(d.percent) + ' %'],
    moving: () => ['folders', 'Goes into its folder'],
    shared: d => ['check', 'Ready. ' + part(d.given || 0, d.size) + ' given back' + (d.until ? ', for ' + span(Math.max(60, d.until - Date.now() / 1000)) + ' at most' : '')],
    ready: d => d.error ? ['disks', d.error] : ['check', 'Ready' + (d.finished ? ', ' + when(d.finished).replace(/^[TY]/, c => c.toLowerCase()) : '')],
    problem: d => ['close', d.error || 'Something is wrong with it.'],
  };
  function row(id) {
    const sign = h('span', { class: 'dir' }), name = h('b'), text = h('small', { class: 'says' }), fast = h('p', { class: 'speed' }), bar = meter(''), folder = h('span');
    let d, was = '';
    const finished = () => ['ready', 'shared'].includes(d.state);
    // The NAS keeps a copy of its own, because the owner has renamed or moved something of it
    const second = () => d.state === 'ready' && !!d.error;
    const stop = button('', () => second() ? free(d) : just(['paused', 'problem'].includes(d.state) ? 'go' : 'pause', { id }), 'sign', { id: 'stop-' + id }), gone = button(pic('bin'), () => { remove(d); }, 'sign', { id: 'gone-' + id });
    const place = button([pic('folders', 'fold'), folder], () => { finished() ? visit([d.share, ...split(d.path)]) : picker([d.share, d.path], async ([share, ...path]) => { const r = await order('folder', { id, share, path: path.join('/') }); return r.ok ? '' : r.text; }); }, '', { id: 'place-' + id });
    const el = h('div', { class: 'load' }, sign, h('div', { class: 'grow' }, name, text), bar, fast, place, h('div', { class: 'near' }, stop, gone));
    for (const b of [stop, gone, place]) b.tabIndex = -1;
    el.show = (now, runs) => {
      d = now;
      // Complete, but it cannot go into its folder: only then another one helps
      const waits = !runs && ['looking', 'loading', 'waiting'].includes(d.state), bad = d.state === 'problem', stuck = bad && d.size > 0 && d.have >= d.size, title = safe(d.name);
      const [p, t, still] = waits ? ['before', 'Waits' + (d.have ? ' at ' + part(d.have, d.size) : ''), true] : (SAYS[d.state] || SAYS.problem)(d);
      // Where it goes is only said if it is another folder than usual
      const other = d.share !== loads.set.share || d.path !== loads.set.path;
      const key = [d.state, d.error, p, title, d.share, d.path, other, stuck, takes(), works()].join('\n');
      if (key !== was) {
        was = key;
        fill(sign, pic(p));
        name.textContent = title;
        bar.setAttribute('aria-label', title);
        el.className = 'load' + (finished() ? ' done' : '') + (still ? ' still' : '') + (bad ? ' trouble' : '');
        const [act, says] = { paused: ['play', 'Go on with '], problem: ['again', 'Try again with '], ready: ['close', 'Delete the second copy of '] }[d.state] || ['pause', 'Pause '];
        stop.hidden = !works() || !second() && !['looking', 'loading', 'waiting', 'paused', 'problem'].includes(d.state);
        fill(stop, pic(act));
        stop.setAttribute('aria-label', says + title);
        gone.setAttribute('aria-label', 'Remove ' + title);
        gone.hidden = !takes();
        place.className = stuck ? 'btn small' : 'place' + (other ? '' : ' usual');
        place.disabled = d.state === 'moving' || (!takes() && !finished());
        folder.textContent = stuck ? 'Choose a folder' : other ? safe(last(d.share, d.path)) : '';
        place.setAttribute('aria-label', stuck ? 'Choose a folder for ' + title : (finished() ? 'Open ' : 'Goes to ') + safe([d.share, d.path].filter(Boolean).join('/')) + (finished() ? '' : '. Change'));
      }
      if (text.textContent !== t) text.textContent = t;
      bar.hidden = finished() || bad;
      bar.set(d.percent || 0);
      const v = d.state === 'loading' && runs ? rate(d.down) : '';
      if (fast.textContent !== v) fill(fast, v && [v.split(' ')[0], h('small', {}, ' ' + v.split(' ')[1])]);
    };
    return el;
  }
  const free = d => dialog('Delete the second copy of ' + safe(d.name) + '?', shut => form(h('div', { class: 'body' },
    h('p', {}, 'The NAS has kept ' + bytes(d.size) + ' for itself, because some of the files are not where they were, or have another name. Look into your folder first: is there all that you want? Then this copy only takes space.')), windowFoot(shut, submit('Delete', 'danger')), async () => {
    const r = await order('free', { id: d.id });
    if (!r.ok) return r.text;
    shut();
  }), '.foot .btn');
  // A half one is always gone. Of a ready one, the files can stay
  const remove = d => {
    let sure = false;
    const ready = ['ready', 'shared'].includes(d.state), files = h('input', { type: 'checkbox', role: 'switch' });
    dialog('Remove ' + safe(d.name) + '?', shut => form(h('div', { class: 'body' }, ready ? [h('p', {}, 'It is taken off this list' + (d.state === 'shared' ? ', and is no longer shared with others.' : '.')),
      h('label', { class: 'row' }, h('span', {}, h('b', {}, 'Its files as well'), h('small', {}, bytes(d.size) + ' go into the recycle bin' + (d.files > 1 ? ', also what you have put into this folder yourself' : ''))), files)]
      : h('p', {}, !d.have ? 'It has not begun yet.' : d.have >= d.size ? 'It is not in its folder. All ' + bytes(d.have) + ' that the NAS has loaded are gone then.' : 'It is not ready yet. The ' + bytes(d.have) + ' that are loaded are gone then.')), windowFoot(shut, submit('Remove', ready || !d.have ? 'main' : 'danger')), async () => {
      const r = await order('remove', { id: d.id, files: ready && !files.checked ? 'no' : 'yes', ...(sure ? { sure: 'yes' } : {}) });
      // It may be the last copy. The same button once more, with another word, is the answer
      if (r.ask) { sure = true; const b = document.querySelector('dialog .foot [type=submit]'); if (b) { b.textContent = 'Remove anyway'; b.className = 'btn danger'; } }
      if (!r.ok) return r.text;
      shut();
      // Its row is gone, so go on at the next one
      if (document.activeElement === main) document.querySelector('.reel [tabindex="0"]')?.focus();
    }), '.foot .btn');
  };

  // --- Adding ---

  const magnet = t => /^magnet:\?/i.test(t.trim()) && t.trim();
  // One after the other, each has its own answer. Returns what is wrong
  const sendAll = async (files, to = []) => {
    const headers = { 'X-Feather-Token': me.token, ...(to[0] && { 'X-Feather-File': 'path=' + [to[0], ...split(to[1])].map(code).join('/') }) };
    let bad = '', remark = '';
    for (const f of files) {
      let r;
      try {
        const q = await fetch('/api/torrent', { method: 'POST', body: f, cache: 'no-store', credentials: 'same-origin', headers });
        r = q.status === 413 ? { text: 'This is too large to be a .torrent file.' } : await q.json();
      } catch { r = { text: SILENT }; }
      if (!r.ok) bad = (files.length > 1 ? safe(f.name) + ': ' : '') + r.text; else remark ||= r.text;
    }
    await news();
    if (!bad && remark) say(remark, 'info', false);
    return bad;
  };
  const addLink = async (link, [share, path] = []) => {
    const r = await order('add', { link, ...(share && { share, path: path || '' }) });
    if (r.ok && r.text) say(r.text, 'info', false);
    return r.ok ? '' : r.text;
  };
  const give = async (files, link) => {
    const all = files.filter(f => /\.torrent$/i.test(f.name)), bad = all.length ? await sendAll(all) : link ? await addLink(link) : 'Only magnet links and .torrent files can be added.';
    if (bad) say(bad, 'warn');
  };
  const add = () => dialog('Add a download', shut => {
    let to = [loads.set.share, loads.set.path];
    const link = field('Magnet link', { inputmode: 'url', maxlength: 20000 }), err = h('p', { class: 'error', role: 'alert' });
    link.querySelector('.input').prepend(pic('magnet'));
    const file = button('Choose a file', () => chooser('.torrent', files => press(file, async () => { const bad = await sendAll(files, to); if (!bad) return shut(); wrong(err, bad); })));
    const where = folderButton('Folder', () => to, ([share, ...path]) => { to = [share, path.join('/')]; where.show(); }, loads.free == null ? '' : bytes(loads.free) + ' free');
    return form(h('div', { class: 'body' }, link, works() && h('div', { class: 'or' }, 'or'), works() && h('div', { class: 'dash' }, pic('file'), h('div', {}, h('b', {}, 'A .torrent file'), h('small', {}, 'Or drop it anywhere on the page')), file), err, where), windowFoot(shut, submit('Add')), async () => {
      const t = magnet(link.text());
      if (!t) { link.input.focus(); return link.text() ? 'A magnet link begins with “magnet:?”.' : 'Paste a magnet link' + (works() ? ', or choose a file.' : '.'); }
      const bad = await addLink(t, to);
      if (bad) return bad;
      shut();
    });
  }, TYPE);

  // Which folder: a press goes into it, the button takes the one that is open. `go` returns what is wrong
  const picker = ([share, path], go) => dialog('Where should it go?', shut => {
    let at = [];
    const trail = h('nav', { class: 'path', 'aria-label': 'Where you are' }), list = h('div', { class: 'rows tree' }), ok = submit('Take it');
    const make = button([pic('plus'), 'New folder'], () => { dialog('New folder', close => {
      const name = field('Name', { maxlength: 200, required: true, autocapitalize: 'words' }, '', v => badName(v.trim()));
      return form(h('div', { class: 'body' }, name), windowFoot(close, submit('Make it')), async () => { const r = await talk('new', at, { name: name.text() }); if (!r.ok) return r.text; close(); show([...at, r.folder || name.text()]); });
    }, TYPE); }, 'quiet');
    const show = async to => {
      at = to;
      const step = (name, n) => [n > 0 && pic('next'), n === to.length ? h('b', { tabindex: -1 }, safe(name)) : h('button', { type: 'button', onclick: () => { show(to.slice(0, n)); trail.lastChild.focus(); } }, safe(name))];
      fill(trail, step('Folders', 0), to.map((p, i) => step(p, i + 1)));
      ok.disabled = make.hidden = !to.length;
      fill(ok, h('span', {}, to.length ? 'Take “' + safe(to.at(-1)) + '”' : 'Take it'));
      let names = shares().filter(f => f.custom || f.access[me.user] === 'write').map(f => f.name), r = { ok: true };
      if (to.length) {
        fill(list, h('p', { class: 'start' }, 'Loading…'));
        names = [];
        r = await talk('list', to, {}, all => { for (const x of all) if (Array.isArray(x) && x[0] === 'd' && x[1] !== BIN) names.push(x[1]); });
        // Somebody was quicker
        if (at !== to) return;
        names.sort(new Intl.Collator('en', { numeric: true }).compare);
      }
      fill(list, names.map(n => h('button', { type: 'button', onclick: () => { show([...to, n]); trail.lastChild.focus(); } }, pic('folders', 'fold'), h('span', { class: 'grow' }, safe(n)), pic('next', 'enter'))),
        !names.length && h('p', { class: 'soft' }, !r.ok ? r.text : to.length ? 'There are no folders in it.' : 'There is no folder that you may change.'));
    };
    show(shares().some(f => f.name === share) ? [share, ...split(path)] : []);
    return form(h('div', { class: 'body' }, trail, list), windowFoot(shut, ok, make), async () => { const bad = await go(at); if (bad) return bad; shut(); });
  });

  // --- The VPN ---

  const clock = t => new Date(t * 1000).toLocaleString('en-GB', { hour: '2-digit', minute: '2-digit', ...(Date.now() / 1000 - t > 72000 && { day: 'numeric', month: 'long' }) });
  const vpnWindow = () => {
    let show;
    const d = dialog('VPN', shut => {
      const has = loads.vpn && loads.vpn.state !== 'off', facts = h('dl', { class: 'facts' }), says = h('p', { class: 'soft' }), many = h('small');
      const next = button('Another server', () => vpn('next'), 'small', { id: 'vpn-next' }), file = h('div', { class: 'dash' }, pic('file'), h('div', {}, h('b', {}, 'Your VPN file'), many), next,
        button('Another file', () => { file.replaceWith(filePlace(() => { say('The NAS has the new file.'); shut(); })); }, 'small'));
      show = () => {
        const v = loads?.vpn || {};
        says.textContent = v.text || (v.state === 'up' ? '' : v.state === 'connecting' ? 'Connecting to the VPN. Nothing goes out until then.' : 'The VPN is not connected. Nothing goes out.');
        const rows = [['Others see', v.address], ['That is in', [v.city, v.country].filter(Boolean).join(', ')], ['Connected since', v.state === 'up' && v.since && clock(v.since)], ['Server', v.server], ['Key at Mullvad', v.provider !== 'other' && v.device]].filter(x => x[1]);
        if (facts.now !== (facts.now = rows.join('\n'))) fill(facts, rows.map(([k, t]) => [h('dt', {}, k), h('dd', {}, t)]));
        next.hidden = !(v.servers > 1);
        many.textContent = v.servers ? count(v.servers, 'server') : '';
      };
      show();
      return [h('div', { class: 'body' }, says, facts, has ? file : filePlace(shut), h('button', { type: 'button', class: 'forth', onclick: () => { shut(); leave(); } }, 'Torrents without VPN', pic('next'))),
        h('div', { class: 'foot' }, has && button('Forget the file', () => { sure('Forget the file?', ['Torrents wait afterwards. They do not go out without the VPN.', 'To go on, you need a file again.'], 'Forget the file', async close => { if (await vpn('forget')) { close(); shut(); } }, true); }, 'quiet bad'),
          has && button('Check now', () => vpn('check')), button('Done', shut, 'main'))];
    });
    // The numbers go on in here as well
    lens = show;
    d.addEventListener('close', () => { lens = null; });
  };
  // The way can only be changed while downloads are off, so they are off for a moment
  const leave = () => {
    const back = open(), go = async close => {
      const r = await order('off'), w = r.ok ? await change(['vpn', 'way', ...(back ? ['vpn'] : ['open', 'sure'])]) : r, again = r.ok ? await order('on') : r;
      if (!w.ok || !again.ok) return (w.ok ? again : w).text;
      close();
    };
    back ? sure('Use the VPN again?', ['Everything stops first. The list without the VPN stays for itself.', 'Torrents wait until the VPN is connected.'], 'Use the VPN', go)
      : sure('Load torrents without the VPN?', [SEEN, 'Everything stops first. The list with the VPN stays for itself, and comes back when you use the VPN again.'], 'Go without VPN', go, true);
  };

  // --- Dropping and pasting, anywhere on the page ---

  const fits = () => page === 'downloads' && loads && ((drawn === 'on' && takes()) || (drawn === 'setup' && way === 'vpn'));
  addEventListener('dragover', e => { if (fits()) e.dataTransfer.dropEffect = 'copy'; });
  addEventListener('drop', e => {
    if (!fits()) return;
    const files = [...e.dataTransfer.files], conf = files.filter(f => /\.(conf|zip)$/i.test(f.name));
    if (conf.length && take?.(conf)) return;
    // There is no file yet, and this is one
    if (conf.length && drawn === 'on' && !open() && (loads.vpn?.state || 'off') === 'off') { vpnWindow(); take(conf); return; }
    if (drawn === 'on') give(files, magnet(e.dataTransfer.getData('text/uri-list') || e.dataTransfer.getData('text/plain')));
  });
  addEventListener('paste', e => {
    if (!fits() || drawn !== 'on' || document.querySelector('dialog') || e.target.matches?.('input')) return;
    const link = magnet(e.clipboardData.getData('text/plain'));
    if (link || e.clipboardData.files.length) give([...e.clipboardData.files], link);
  });
}
