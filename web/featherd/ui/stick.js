// Copies what somebody has chosen on a USB stick into a folder on the NAS. A script of its own: app.js loads it when somebody wants that for the
// first time. The NAS does the work (`do=pick` in web/README.md), also when this page is closed
{
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(STICK);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];

  // What to do with names that are taken: "skip", "both", or nothing if somebody has closed the window
  const askNames = (names, folders) => new Promise(done => {
    dialog(names.length === 1 ? safe(names[0]) + ' is there already' : num(names.length, 0) + ' of these names are there already', shut => {
      const go = (text, how, cls) => button(text, () => { done(how); shut(); }, cls);
      return [h('div', { class: 'body' }, names.length > 1 && nameList(names, 100), h('p', {}, (folders ? 'Folders with the same name become one. ' : '') + 'A file that is on the NAS is never replaced.'),
        h('p', { class: 'soft' }, '“Skip” leaves out files whose name is taken. “Keep both” gives the new ones a number.')),
        h('div', { class: 'foot' }, button('Cancel', shut), go('Skip', 'skip'), go('Keep both', 'both', 'main'))];
    }).answer = () => done('');
  });

  // `chosen`: rows of the list. Without a choice it is everything in the open folder, and then the NAS gets no names
  takeOff = chosen => {
    const { path } = F, from = path.length ? path : [chosen[0][1]], every = !path.length || !chosen.length || (!F.wait && chosen.length === F.rows.length);
    const title = 'Copy ' + (!path.length ? safe(chosen[0][5]) : every ? 'everything ' + (path[1] ? 'in ' : 'on ') + safe(here()) : what(chosen)) + ' to the NAS';
    const names = every ? [] : chosen.map(r => r[1]);
    if (parts(names).length > 1) return say('That is too much to choose one by one. Copy the whole folder instead.', 'warn');
    picker(taken || [], async to => {
      let all = names, folders = false;
      const there = [];
      if (!all.length) {
        all = [];
        const r = await talk('list', from, {}, rows => { for (const x of rows) if (Array.isArray(x)) all.push(x[1]); });
        if (!r.ok) return r.text;
        if (!all.length) return 'There is nothing on it.';
      }
      for (const name of parts(all)) {
        const r = await talk('check', to, { name });
        if (!r.ok) return r.text;
        there.push(...r.taken);
        folders ||= r.folders?.length > 0;
      }
      // If one of them comes in the meantime, both stay
      const how = there.length ? await askNames(there, folders) : 'both';
      if (!how) return true;
      const r = await talk('pick', from, { name: names, into: to.join('/'), how });
      if (!r.ok) return r.text;
      taken = to;
      await poll();
    }, [title, 'Copy to', 'Copy']);
  };
}
