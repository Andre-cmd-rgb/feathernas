// The window for Tailscale. A script of its own: app.js loads it when somebody opens it for the first time. What the NAS says is in
// `live.tailscale` (src/tailscale.rs), and it says it every two seconds, so the window goes on by itself
{
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(TAILSCALE);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];

  const now = () => live?.tailscale || { on: false };
  // In a new tab, which hears nothing about this page
  const out = (text, href, cls = '', id) => h('a', { class: 'btn ' + cls, id, href, target: '_blank', rel: 'noopener noreferrer' }, text);
  const consoleOf = t => !t.server && out('Open the admin console', 'https://login.tailscale.com/admin/machines', '', 'tail-console');
  const place = (title, text, to, id) => h('section', { class: 'way' }, h('h2', {}, title), text && h('small', {}, text), h('div', { class: 'addr' }, h('code', {}, to), copySign(to, id)));
  const SOON = 'The link comes in a moment.';
  const soft = (...text) => h('p', { class: 'soft' }, text);
  const acts = (...all) => h('div', { class: 'acts' }, all);
  const signIn = (t, ...more) => /^https?:/.test(t.url) && [acts(out('Open the link and sign in', t.url, 'main', 'tail-link'), more),
    place('Or on your phone', 'Copy the link, or type it there.', t.url, 'tail-copy'),
    soft('Whoever opens it first can take the NAS into their own network. So do not give it to anybody.')];

  const pause = ms => new Promise(done => { setTimeout(done, ms); });
  const answers = async () => { try { return (await fetch('/api/hello', { cache: 'no-store', signal: AbortSignal.timeout(3000) })).ok; } catch { return false; } };
  // Done when nothing has answered twice in a row, or when `over` says that nobody needs to know any more
  const cut = async over => {
    for (let n = 0; n < 2; n = await answers() ? 0 : n + 1) {
      await pause(2000);
      if (over()) break;
    }
    return { ok: true };
  };

  // After that the page at home is the only one. Whoever reads this through Tailscale has to know it before
  const stop = (word, title, text, yes, shut) => {
    const t = now(), home = 'http://' + (t.home || host() + '.local') + '/';
    sure(title, [...text, t.here && warning('You are connected through Tailscale right now. This page ends here, and so do copies that are running. At home it is at ' + home + '. Only there can you switch it on again.')], yes, async close => {
      // The answer may never come, because its way is gone by then. Nothing else shall wait for the NAS meanwhile
      quiet = !!t.here;
      let r;
      const answer = change(['tailscale', word]);
      r = await (t.here ? Promise.race([answer, cut(() => r)]) : answer);
      if (t.here && (r.ok || (r.lost && !(await answers()))))
        return plain('Tailscale is off', 'This connection has ended. At home, the page is at this address. Sign in there.', h('div', { class: 'gap' }, h('a', { href: home, class: 'btn main' }, 'Open ' + home)));
      if (quiet) { quiet = false; poll(); }
      if (!r.ok) return r.text || SILENT;
      await poll();
      close();
      shut();
      say(r.text || 'Tailscale is off.', r.text ? 'info' : 'good');
    }, true);
  };

  tailscale = () => {
    if (document.querySelector('dialog')) return;
    // What was asked for and when: until the NAS says more, the window says that it is under way
    let asked = '', since = 0;
    const d = dialog('Tailscale', shut => {
      const says = h('p', { role: 'status' }), rest = h('div'), err = h('p', { class: 'error', role: 'alert' }), body = h('div', { class: 'body tail' }, says, rest, err), foot = h('div', { class: 'foot' });
      const ask = word => async () => {
        err.textContent = '';
        const r = await change(['tailscale', word]);
        if (!r.ok) return fill(err, icon('bad'), h('span', {}, r.text));
        [asked, since] = [word, Date.now()];
        draw();
        await poll();
      };
      const act = (word, text, cls, id) => button(text, ask(word), cls, { id });
      const off = () => button('Switch off', () => stop('off', 'Switch off Tailscale?', ['Nobody reaches the NAS from outside any more. At home, everything stays as it is.', 'When you switch it on again, it is the same device, and nobody has to sign in.'], 'Switch off', shut), '', { id: 'tail-off' });
      const leave = () => button('Sign out', () => stop('out', 'Sign out of Tailscale?', ['The NAS leaves your Tailscale network, and Tailscale is switched off.', 'To use it again, you sign in again. Its address may be another one then.'], 'Sign out', shut), 'quiet bad', { id: 'tail-out' });
      const close = (text = 'Close', cls = '') => button(text, shut, cls, { id: 'tail-close' });
      const wait = text => [text && soft(text), meter('Tailscale').set()];

      // [what it says, what is below, buttons]
      const VIEWS = {
        off: () => ['', [h('p', {}, 'Reach this page and your folders from anywhere, as if you were at home. You need an account at Tailscale, and its app on your devices.'),
          soft('Tailscale’s server sees which devices you have and their addresses, never your files. featherNAS is not made by Tailscale.')], [button('Cancel', shut, '', { id: 'tail-close' }), act('on', 'Switch on', 'main', 'tail-on')]],
        loading: t => ['Tailscale is being loaded', wait(t.text || 'The NAS gets the program for it from the internet. That can take some minutes.'), [off(), close()]],
        waiting: t => ['Tailscale is waiting', wait(t.text || 'It goes on by itself.'), [off(), close()]],
        starting: t => ['Tailscale is starting', wait(t.text), [off(), close()]],
        login: t => ['Open the link and sign in', signIn(t, act('login', 'New link', 'quiet', 'tail-renew')) || wait(SOON), [off(), close()]],
        approval: t => ['Allow the NAS in your network', [h('p', {}, 'In your Tailscale network, somebody has to allow each new device. That is done in the admin console, at “Machines”. Then this goes on by itself.'), acts(consoleOf(t))], [leave(), off(), close()]],
        connected: t => {
          const to = t.name || t.address, link = signIn(t);
          return [state('good', 'Connected'), [
            t.text && warning(t.text),
            !t.online && warning('Tailscale’s server does not answer at the moment. What is connected already goes on.'),
            link && [h('p', {}, 'Sign in once more, and the NAS gets a new key.'), link],
            place('This page', 'In the browser of each device that has the app of Tailscale.', 'http://' + to + '/', 'tail-page'),
            place('Windows', 'Paste this into the address bar of the Explorer.', '\\\\' + to + '\\', 'tail-windows'),
            place('Mac and phone', 'Mac: in the Finder, choose Go, then Connect to Server. iPhone: the same in Files, behind the three dots.', 'smb://' + to + '/', 'tail-smb'),
            props([['Account', t.account], ['Address', t.address], ['Server', t.server], ['Key', t.expires ? 'Ends on ' + day(t.expires) : 'Does not end']]),
            t.expires > 0 && !link && [t.worry ? warning(t.worry) : soft('Renew the key before it ends, or nobody reaches the NAS from outside after that.'),
              !t.server && soft('You can also switch off key expiry for this device in the admin console of Tailscale. Then the key never ends.'),
              asked === 'login' ? wait(SOON) : acts(act('login', 'Renew', '', 'tail-renew'), consoleOf(t))]],
          [leave(), off(), close('Done', 'main')]];
        },
        expired: t => [state('bad', 'The key has ended'), [h('p', {}, 'Nobody reaches the NAS through Tailscale until you sign in again.'), signIn(t) || (asked === 'login' ? wait(SOON) : acts(act('login', 'Renew', 'main', 'tail-renew')))], [leave(), off(), close()]],
        failed: t => [state('bad', 'Tailscale does not work'), h('p', {}, t.text), [leave(), off(), close()]],
      };
      let was = '';
      const draw = () => {
        const t = now();
        // The link is there, or the key is a new one. Or nothing has come of it
        if (t.url || Date.now() - since > (asked === 'on' ? 15000 : 40000) || (asked === 'on' && t.on)) asked = '';
        const view = t.on ? VIEWS[t.state] ? t.state : 'failed' : asked === 'on' ? 'starting' : 'off', key = JSON.stringify([view, asked, t]);
        if (key === was) return;
        was = key;
        const at = document.activeElement, had = body.contains(at) || foot.contains(at), [title, below, buttons] = VIEWS[view](t);
        // Heard only if it is another one
        if (says.now !== (says.now = title.textContent ?? title)) fill(says, title.nodeType ? title : title && h('b', { class: 'state' }, title));
        says.hidden = !title;
        fill(rest, below);
        fill(foot, buttons);
        // Who was at a button that is gone begins at the top again
        if (had) (document.getElementById(at.id) || body.previousSibling.firstChild).focus();
      };
      draw();
      lens = draw;
      return [body, foot];
    });
    // Not with the event `close`: it comes with the next picture that the browser draws, and by then this window can be open again
    d.answer = () => { lens = null; };
  };
}
