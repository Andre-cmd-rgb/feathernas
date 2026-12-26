// Which folder on the NAS: a press goes into it, the button takes the one that is open. For Downloads and for copying from a USB stick,
// so it is a part of both scripts. `start`: [shared folder, folder, ...]. `go` gets the same, and returns what is wrong, or true: then
// the window stays open. `words`: the title, and what the button does
function picker(start, go, [title, take, none] = ['Where should it go?', 'Take', 'Take it']) {
  return dialog(title, shut => {
    let at = [];
    const trail = h('nav', { class: 'path', 'aria-label': 'Where you are' }), list = h('div', { class: 'rows tree' }), ok = submit(none);
    const make = button([pic('plus'), 'New folder'], () => { dialog('New folder', close => {
      const name = field('Name', { maxlength: 200, required: true, autocapitalize: 'words' }, '', v => badName(v.trim()));
      return form(h('div', { class: 'body' }, name), windowFoot(close, submit('Make it')), async () => { const r = await talk('new', at, { name: name.text() }); if (!r.ok) return r.text; close(); show([...at, r.folder || name.text()]); });
    }, TYPE); }, 'quiet');
    const show = async to => {
      at = to;
      const step = (name, n) => [n > 0 && pic('next'), n === to.length ? h('b', { tabindex: -1 }, safe(name)) : h('button', { type: 'button', onclick: () => { show(to.slice(0, n)); trail.lastChild.focus(); } }, safe(name))];
      fill(trail, step('Folders', 0), to.map((p, i) => step(p, i + 1)));
      ok.disabled = make.hidden = !to.length;
      fill(ok, h('span', {}, to.length ? take + ' “' + safe(to.at(-1)) + '”' : none));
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
    show(shares().some(f => f.name === start[0]) ? start : []);
    return form(h('div', { class: 'body' }, trail, list), windowFoot(shut, ok, make), async () => { const bad = await go(at); if (bad === true) return; if (bad) return bad; shut(); });
  });
}
