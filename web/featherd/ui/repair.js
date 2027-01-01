// What to do with a disk that is missing, new or dead: the card at the top of the right side on the page Disks. A script of its own, because on
// most days nobody needs it. app.js loads it, and calls `repair`
{
  const retry = d => sure('Try ' + (d ? bayName(d) : 'the disk') + ' again?', (d ? onLabel(d) : 'It') + ' has failed once. It is safer to replace it.', 'Try again', async shut => {
    const r = await change(['disks', 'retry']);
    if (!r.ok) return r.text;
    await refresh();
    shut();
    say(r.text || 'The disk is in use again.', r.text ? 'info' : 'good');
    poll();
  });

  // One step after the other, for somebody who has never done it
  repair = (gone, fresh, missing, alone, keep, lost) => {
    const card = (...kids) => h('section', { class: 'card' }, h('h2', {}, 'What to do now'), kids);
    const at = bay => 'disk ' + bay + (sideOf(bay) && ', at the ' + sideOf(bay));
    const use = () => button('Use this disk', () => { eraser('repair', [fresh.dev]); }, 'main', { id: 'repair' });
    // The NAS knows which files and since when, and its message has the steps. They must be the same ones here, and nothing beside them
    if (keep) {
      // "Disk 1. 2. Shut": the number of a step comes after a full stop
      const list = keep.split(/\. [1-9]\. /).slice(1).map(t => t.replace(/\.?$/, '.'));
      return card(h('p', { class: 'soft' }, keep.split(/ 1\. /)[0]), list.length > 0 && h('ol', { class: 'steps' }, list.map(t => h('li', {}, h('span', {}, t)))), fresh && use());
    }
    // Nothing can be opened, and the NAS would take the disks in the two bays as new ones: both of "Big" are needed and one is dead, or there is a new one in
    // the place of the only one. Most often a disk is only loose, so that comes first
    const ways = conf.scan.data === 'failed' && !live.volumes.length && !conf.scan.looking ? conf.scan.modes : [], bare = inside().filter(d => d.bay < 3 && !keeper(d)).map(d => d.dev);
    // Or a disk from before that was put in again: nothing of it is lost
    const before = ways.length > 0 && inside().find(d => conf.scan.disks.some(x => x.dev === d.dev && x.other));
    if (conf.scan.data === 'failed') return ways.length > 0 && card(before ? [h('p', { class: 'soft' }, bayName(before) + ' has files from before, and they are not in use. The NAS can open them. Nothing is erased.'), h('div', { class: 'acts' }, button('Open its files', () => adopt(conf.scan.disks.find(x => x.dev === before.dev)), 'main'))] : h('p', { class: 'soft' }, 'Push ' + (inside().filter(d => d.bay < 3).length > 1 ? 'both disks' : 'the disks') + ' in until they click, and restart the NAS. If that does not help, a disk may be dead, and what was on it is lost. Then you can begin again with the disks that are in the NAS now. Your folders come back empty, for the same people.'),
      hidden([['mirror', 'safe', 'Set up as Safe'], ['stripe', 'big', 'Set up as Big'], ['separate', 'separate', 'Set up as Separate'], ['single', 'single', 'Set up this disk']]
        .filter(([m]) => ways.includes(m) && (m === 'single') === (bare.length === 1)).map(([, mode, text]) => button(text, () => { eraser(mode, bare); }))));
    const old = fresh && conf.scan.disks.find(d => d.dev === fresh.dev && d.files);
    if (old && old.state === 'unknown') return card(h('p', { class: 'soft' }, bayName(fresh) + ' cannot be read at an important place, and may have files. Restart the NAS first.'),
      hidden(button('Erase this disk', () => { eraser('repair', [fresh.dev]); })));
    if (old) return card(h('p', { class: 'soft' }, bayName(fresh) + ' has files that are not in use. To see them, start the NAS with it alone.'),
      alone && button('Open its files', () => adopt(old), 'main'), hidden(button('Erase this disk', () => { eraser('repair', [fresh.dev]); })));
    if (fresh) return card(h('p', { class: 'soft' }, bayName(fresh) + ' is not in use yet. ' + (lost ? 'It can take the place of the old one. What was only on that one does not come back.' : alone ? 'It can keep a second copy of everything.' : 'It can take the place of the missing one.')),
      use());
    const steps = list => h('ol', { class: 'steps' }, list.map(kids => h('li', {}, h('span', {}, kids))));
    // Two separate disks need nothing from each other, so the new one can have any size
    if (lost) return card(steps([[h('b', {}, 'Try ' + at(lost) + ', once more'), h('small', {}, 'Shut the NAS down, push it in firmly and start the NAS again.')],
      [h('b', {}, 'If that does not help, put a new disk in its place'), h('small', {}, 'Its size does not matter, and the NAS can stay on. Leave the other disk where it is.')],
      [h('b', {}, 'Come back to this page'), h('small', {}, 'It offers to use the new disk then. What was only on the old one is gone.')]]));
    const other = inside().find(d => d !== gone && d.bay !== missing), size = other ? label(other.bytes) + ' or larger, until it clicks.' : 'Until it clicks.';
    // About 100 MB/s
    const hours = other && Math.max(1, Math.round(other.bytes / 1e8 / 3600));
    const back = [h('b', {}, 'Come back to this page'), h('small', {}, 'It asks you once, then copies everything by itself' + (hours ? ': about ' + many(hours, 'hour') + ', longer while you use it.' : '.'))];
    // The number on the label is the last word: nobody should take out the good one
    const onLabel = d => d?.health?.serial ? 'Look at its label: the serial number ends in ' + d.health.serial.slice(-4) + '. ' : '';
    if (gone) return card(steps([[h('b', {}, 'Pull out ' + at(gone.bay)), h('small', {}, onLabel(gone) + 'The NAS can stay on.' + (other ? ' Your files are safe on disk ' + other.bay + '.' : ''))], [h('b', {}, 'Push in a new disk'), h('small', {}, size)], back]),
      button('Try the old disk again', () => { retry(gone); }, '', { id: 'again' }));
    return missing && !alone && card(steps([[h('b', {}, 'Push in a new ' + at(missing)), h('small', {}, size + ' The NAS can stay on.')], back]));
  };
}
