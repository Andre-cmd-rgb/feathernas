// What a strict tester has found who had never seen the page (December 2026): small tablets and phones, long names, and what the page
// says when something goes wrong. Every case here was wrong once
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const T0 = 1798106400, head = (more = {}) => ({ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: { robin: 'write' }, shut: {}, rules: null, unknown: 0 }, ...more });
	const own = { own: true, from: 'x', access: { dad: 'read', robin: 'write' }, shut: {}, rules: {}, unknown: 0 };
	const cut = e => e.scrollWidth > e.clientWidth, shown = (W, q) => [...W.document.querySelectorAll(q)].filter(e => e.checkVisibility());
	const similar = n => Array.from({ length: n }, (_, i) => ['f', '2026-08-14 Holiday 000' + i + '.jpg', T0, 5e6]);
	nas.live.arrays[0].work = null;
	await wait(500);

	// The frames have their own sizes, so once is enough
	const windows = async (sizes, go) => { if (innerWidth > 1000 && innerWidth < 1700) await Promise.all(sizes.map(async size => { const f = await framed([size, 800]), name = size + ' wide: '; try { await go(f, name, size); } catch (e) { log.push('FAILED   ' + name + e.stack); } f.end(name); })); };
	await one('names', () => windows([700, 744, 768, 820, 1024], async ({ W, nas, open, run }, name, w) => {
		nas.state.conf.can_rules = true; nas.live.rev += 'r'; await wait(2300);
		nas.files = () => [head(), ...similar(3), { ok: true }]; await open('folders/Photos'); await wait(200);
		const b = shown(W, '.file[role=option] b'), room = b[0].clientWidth; ok(b.length === 3 && room >= 189, name + 'the names of files have room', room); const line = () => { const r = shown(W, '.file[role=option]').at(-1), m = [...r.children].filter(e => e.checkVisibility()).map(e => e.getBoundingClientRect()).map(x => (x.top + x.bottom) / 2); return m.length > 3 && Math.max(...m) - Math.min(...m) < 3 && !cut(r); }; ok(line(), name + 'and a row is one line'); if (w >= 744) ok(!b.some(cut), name + 'and similar ones can be told apart', b.map(e => [e.clientWidth, e.scrollWidth]));
		nas.files = () => [head(), ['d', 'For dad', T0, 0, own], ...similar(3), { ok: true }]; await open('folders'); await open('folders/Photos'); await wait(200);
		const with2 = shown(W, '.file[role=option] b')[0].clientWidth; ok(with2 >= (w < 900 ? 160 : 200), name + 'also if a folder has rules of its own', with2); ok(line(), name + 'and a row is still one line'); const who = shown(W, '.file[role=option] .who')[0]; ok(/dad/.test(who.textContent) && who.getBoundingClientRect().width > 15, name + 'and that can be seen', who.textContent);
		run('rowMenu(1, { clientX: 300, clientY: 200 })'); await wait(100); const title = shown(W, '.menu > b')[0]; ok(title && title.textContent === '2026-08-14 Holiday 0000.jpg' && !cut(title), name + 'the menu says the whole name of what it is about', title?.textContent);
	}));
	// With and without a folder that has rules of its own: the list has other columns then
	const apart = (W, r) => { const l = [...r.children].filter(e => e.checkVisibility()).map(e => { const x = W.document.createRange(); x.selectNodeContents(e); const q = e.matches('svg, button') ? e.getBoundingClientRect() : x.getBoundingClientRect(), b = e.getBoundingClientRect(); return { left: Math.max(q.left, b.left), right: Math.min(q.right, b.right), top: q.top, bottom: q.bottom, is: e.className.baseVal ?? (e.className || e.tagName) }; }).filter(q => q.right > q.left); return l.flatMap((a, i) => l.slice(i + 1).filter(b => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 2 && b.top < a.bottom - 2).map(b => a.is + ' on ' + b.is)); };
	await one('names on a phone', () => windows([320, 390, 430, 600, 744, 820], async ({ W, nas, open }, name, w) => {
		nas.state.conf.can_rules = true; nas.live.rev += 'n'; await wait(2300); const t = new Date(); t.setDate(t.getDate() - 1); t.setHours(20, 48);
		for (const [what, more] of [['without', []], ['with', [['d', 'For dad', T0, 0, own]]]]) {
			nas.files = () => [head(), ...more, ['d', 'Holidays', t / 1000, 0], ...similar(2), ['f', 'x'.repeat(90) + '.mp4', t / 1000, 999e6], { ok: true }]; await open('folders'); await open('folders/Photos'); await wait(250);
			const rows = shown(W, '.file[role=option]'), room = Math.min(...rows.map(r => r.querySelector('b').clientWidth)), at = `${name}${what} rules of its own in the folder, `, list = W.document.getElementById('files'); ok(rows.length === 4 + more.length && list.matches('.same') === !more.length && room >= (w < 700 ? w - 170 : 150), at + 'a name has room', room);
			const bad = rows.flatMap(r => apart(W, r)); ok(!bad.length, at + 'no column lies on another', bad); if (w < 700) ok(rows.every(r => r.scrollWidth <= r.clientWidth && r.querySelector('.when').getBoundingClientRect().top > r.querySelector('b').getBoundingClientRect().top + 9), at + 'the date is below the name');
		}
	}));
	// At the same time, they do not need the keyboard
	await Promise.all([
		one('dates', () => windows([744, 1280], async ({ W, nas, open }, name) => {
			const t = new Date(); t.setDate(t.getDate() - 1); t.setHours(20, 48); nas.files = () => [head(), ['f', 'a.jpg', t / 1000, 5e6], { ok: true }]; await open('folders/Photos'); await wait(200);
			// Fonts differ: 109 pixels are the widest of those that were tried
			const e = shown(W, '.file[role=option] .when')[0]; ok(/^Yesterday, 20:48$/.test(e.textContent) && e.clientWidth >= 109, name + 'Yesterday, with the time, fits', [e.textContent, e.clientWidth]);
		})),
		one('scale', () => windows([700, 744, 820, 900, 1024, 1200, 1280, 1366], async ({ W, nas, open }, name) => {
			nas.ms = 9e7; nas.day = Array.from({ length: 1440 }, (_, i) => { const p = [0, 0, 0, 0, 50, 21 + (i > 700), 22]; return [p, p]; }).flat(); await open('disks'); await wait(2300);
			const near = shown(W, '.scale > p').flatMap(p => { const r = [...p.children].filter(e => e.textContent).map(e => { const x = W.document.createRange(); x.selectNodeContents(e); return [...x.getClientRects()]; }); return r.flatMap((a, i) => r.slice(i + 1).flatMap(b => a.flatMap(p => b.filter(q => p.top < q.bottom - 2 && q.top < p.bottom - 2 && p.left < q.right + 7 && q.left < p.right + 7).map(q => [p.left, p.right, q.left, q.right]))).concat(a.length > 1 ? ['two lines'] : [])); });
			ok(shown(W, '.scale > p').length === 2 && /21 to 22/.test(shown(W, '.scale')[0].textContent) && !near.length, name + 'the numbers below the temperature do not touch', near);
		})),
	]);
	await one('always the same', async () => {
		nas.ms = 9e7; nas.day = Array.from({ length: 1440 }, () => [0, 0, 0, 0, 50, 31, 31]).flatMap(p => [p, p]); days.length = 0; dayAt = 0; await go('disks'); await wait(2500); const t = $('.scale').textContent; ok(/31 °C in 24 hours/.test(t) && !/31 to 31/.test(t), 'a temperature that was always the same is one number', t);
	});
	const family = (nas, n, users) => { const s = nas.state.conf.shares[0]; Object.assign(nas.state.conf, { users, shares: Array.from({ length: n }, (_, i) => ({ ...s, name: 'Rechnungen und Versicherungen ' + (i + 10), access: { robin: 'write' } })) }); nas.live.rev += 'f'; };
	const many = ['anna', 'dad', 'grandma', 'maximilian-alexander-the-great1', 'robin', 'sam', 'tv'];
	await one('people', () => windows([360, 744, 1280], async ({ W, nas, open }, name) => {
		family(nas, 40, many); await wait(2300); await open('people'); const D = W.document, box = D.querySelector('.table'), at = q => D.querySelector(q).getBoundingClientRect();
		// Not by scrollHeight: Firefox counts the edges of the letters beyond a low line there, and nothing is hidden by that
		const hides = shown(W, 'tbody b').map(e => { const x = D.createRange(), row = e.closest('th').getBoundingClientRect(); x.selectNodeContents(e); return [e.scrollWidth - e.clientWidth, ...[...x.getClientRects()].flatMap(r => [row.top - r.top, r.bottom - row.bottom, r.right - row.right]).map(Math.round)]; }).filter(([wide, ...out]) => wide > 0 || out.length < 3 || out.some(n => n > 0));
		ok(!hides.length, name + 'folders that begin with the same words can be told apart', hides.slice(0, 2));
		box.scrollTop = 9999; box.scrollLeft = 9999; await wait(100); const last = D.querySelector('tbody tr:last-child'), b = box.getBoundingClientRect(), h = at('thead tr:first-child th:last-child');
		ok(box.scrollTop > 200 && Math.abs(h.top - b.top) < 2 && Math.abs(last.querySelector('th').getBoundingClientRect().left - b.left) < 2, name + 'at the last folder one still sees whose column it is', [box.scrollTop, h.top, b.top]);
		const p = last.querySelector('td:last-child button').getBoundingClientRect(), over = D.elementFromPoint(p.left + 5, p.top + 5); ok(p.bottom <= b.bottom + 1 && (over?.closest('td') || W.innerWidth < 700), name + 'and can press there', [p.bottom, b.bottom]);
		ok(D.documentElement.scrollWidth <= D.documentElement.clientWidth, name + 'nothing is wider than the window');
	}));
	await one('people, the place', () => windows([390, 744, 1280], async ({ W, nas, open }, name) => {
		family(nas, 40, many); await wait(2300); await open('people'); ok(W.document.documentElement.scrollHeight <= W.document.documentElement.clientHeight, name + 'only the table scrolls, not the page around it', [W.document.documentElement.scrollHeight, W.document.documentElement.clientHeight]); const D = W.document, box = () => D.querySelector('.table'), row = n => [...D.querySelectorAll('tbody tr')].find(r => r.querySelector('b').textContent === n), y = n => Math.round(row(n).getBoundingClientRect().top - box().getBoundingClientRect().top), last = 'Rechnungen und Versicherungen 49', near = 'Rechnungen und Versicherungen 47';
		nas.says = a => { const [w, x] = a.split(' '); if (w === 'share' && x === 'access') { const f = nas.state.conf.shares.find(s => a.startsWith('share access ' + s.name + ' ')); f.access = Object.fromEntries(a.slice(('share access ' + f.name + ' ').length).split(' ').map(p => p.split('='))); } return { ok: true, text: '' }; };
		box().scrollTop = 9999; box().scrollLeft = 9999; await wait(100); const [top, left, at] = [box().scrollTop, box().scrollLeft, y(last)], old = box();
		row(last).querySelector('td:last-child button').click(); await wait(150); const now = () => [box().scrollTop, box().scrollLeft].join(), was0 = [top, left].join(), one = now(); D.querySelector('.menu').shut(); await wait(150); ok(old === box() && one === was0 && now() === was0, name + 'opening and closing the choices moves nothing', [was0, one, now()]);
		row(last).querySelector('td:last-child button').click(); await wait(150); [...D.querySelectorAll('[role=option]')].find(o => o.textContent.startsWith('Can open')).click(); await wait(700);
		ok(old !== box() && top > 200 && Math.abs(box().scrollTop - top) < 2 && box().scrollLeft === left && Math.abs(y(last) - at) < 2 && nas.state.conf.shares.at(-1).access.tv === 'read', name + 'after a choice in the last folder the table stays where it was', [box().scrollTop, top, box().scrollLeft, left]);
		box().scrollTop = top - 60; await wait(50); const before = [y(near), box().scrollLeft], was = box(); nas.state.conf.shares.unshift({ ...nas.state.conf.shares[0], name: 'Another one' }); nas.live.rev += 'e'; await wait(2600);
		ok(was !== box() && row('Another one') && Math.abs(y(near) - before[0]) < 2 && box().scrollLeft === before[1], name + 'a folder that somebody adds elsewhere does not push another one under the finger', [y(near), box().scrollLeft, before]);
		ok(W.getComputedStyle(box()).overscrollBehaviorY === 'auto', name + 'and where the table has nothing to scroll, the page does');
	}));
	await one('people, one more', () => windows([390, 744, 1280], async ({ W, nas, open }, name) => {
		// robin is signed in and stands first. What is measured is the button of somebody for one folder: [left, top]
		const base = ['ben', 'carl', 'dad', 'emma', 'finn', 'greta', 'hugo', 'robin'], D = W.document, box = () => D.querySelector('.table'), x = (u, f = 14) => { const b = D.getElementById('may ' + u + '/Rechnungen und Versicherungen ' + f)?.getBoundingClientRect(); return b && [Math.round(b.left), Math.round(b.top)]; };
		const near = (a, b) => !!a && !!b && Math.abs(a[0] - b[0]) < 3 && Math.abs(a[1] - b[1]) < 3, users = async list => { nas.state.conf.users = list; nas.live.rev += 'p'; await wait(2600); };
		family(nas, 25, base); await wait(2300); await open('people');
		let was = x('dad'); nas.state.conf.shares.unshift({ ...nas.state.conf.shares[0], name: 'Another one' }); nas.live.rev += 'f'; await wait(2600); ok(D.querySelector('tbody b').textContent === 'Another one' && near(x('dad'), was), name + 'also at the top of the table a new first folder pushes nothing under the finger', [was, x('dad')]);
		was = x('ben'); const left = box().scrollLeft; await users(['anna', ...base]); ok(left === 0 && x('anna') && near(x('ben'), was), name + 'at the left edge a new person pushes nobody there', [left, was, x('ben'), box().scrollLeft]);
		// Now anna is just outside. Without her there is one column less at the left
		was = x('carl'); await users(base); ok(!x('anna') && near(x('carl'), was), name + 'nor does it when that person is removed', [was, x('carl')]);
		box().scrollLeft = 120; await wait(100); was = x('emma'); await users(['anna', ...base]); ok(near(x('emma'), was), name + 'nor somewhere in the middle', [was, x('emma')]);
		const hidden = box().getBoundingClientRect().left + D.querySelector('thead th').offsetWidth, seen = base.filter(u => u !== 'robin' && D.getElementById('may ' + u + '/Rechnungen und Versicherungen 14').closest('td').getBoundingClientRect().right > hidden + 1), gone = seen[0], next = seen[1];
		was = x(next); await users(['anna', ...base.filter(u => u !== gone)]); ok(!x(gone) && near(x(next), was), name + 'and if the first one that can be seen is removed, the next one stays', [gone, next, was, x(next)]);
		box().scrollTop = 150; await wait(100); const under = box().getBoundingClientRect().top + D.querySelector('thead').offsetHeight, rows = [...D.querySelectorAll('tbody tr')].filter(r => r.getBoundingClientRect().bottom > under + 1), y = n => Math.round([...D.querySelectorAll('tbody tr')].find(r => r.dataset.name === n)?.getBoundingClientRect().top), [first, second] = rows.map(r => r.dataset.name), at = y(second);
		nas.state.conf.shares = nas.state.conf.shares.filter(f => f.name !== first); nas.live.rev += 'g'; await wait(2600); ok(Number.isNaN(y(first)) && Math.abs(y(second) - at) < 3, name + 'the same with a folder', [first, second, at, y(second)]);
	}));
	await one('people, few folders', () => windows([320, 390], async ({ W, nas, open }, name) => { family(nas, 2, many); await wait(2300); await open('people'); const e = W.document.querySelector('.table'), t = e.firstChild; ok(e.clientHeight - t.offsetHeight < 3, name + 'two folders need only their own room', [e.clientHeight, t.offsetHeight]); }));
	// One after the other: only one frame has the keyboard
	for (const size of [390, 744, 1280]) await one('people, the arrows', () => windows([size], async ({ W, nas, open }, name) => {
		family(nas, 40, ['anna', 'ben', 'carl', 'dad', 'emma', 'finn', 'greta', 'hugo', 'ida', 'robin']); await wait(2300); await open('people'); const D = W.document, bad = []; D.querySelector('tbody button').focus();
		for (const [k, n] of [['ArrowDown', 39], ['ArrowRight', 9], ['ArrowUp', 39], ['ArrowLeft', 9], ['ArrowRight', 9], ['ArrowDown', 20], ['ArrowLeft', 9]]) for (let i = 0; i < n; i++) {
			D.activeElement.dispatchEvent(new W.KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true })); await wait(1); const e = D.activeElement, r = e.getBoundingClientRect(), b = D.querySelector('.table').getBoundingClientRect(), side = e.closest('tr').querySelector('th').getBoundingClientRect(), up = D.querySelector('thead th').getBoundingClientRect();
			if (r.left < side.right - 1 || r.top < up.bottom - 1 || r.right > b.right + 1 || r.bottom > b.bottom + 1) bad.push([k, e.id, r.left - side.right, r.top - up.bottom, b.right - r.right, b.bottom - r.bottom].map(x => +x ? Math.round(x) : x));
		}
		ok(!bad.length, name + 'with the arrow keys one always sees all of the button', [bad.length, ...bad.slice(0, 3)]);
	}));
	// At the same time, they do not need the keyboard
	await Promise.all([
		one('three people', () => windows([700, 744, 800, 820, 1280], async ({ W, nas, open }, name) => {
			family(nas, 3, ['dad', 'robin', 'sam']); await wait(2300); await open('people'); const e = W.document.querySelector('.table'); ok(e.scrollWidth <= e.clientWidth, name + 'three people fit', [e.scrollWidth, e.clientWidth]);
		})),
		one('many folders', () => windows([700, 744, 900, 1280], async ({ W, nas, open }, name) => {
			family(nas, 40, many); await wait(2300); await open('folders'); const l = shown(W, '.files > .top h1, .files > .top .seek, .files > .top button').map(e => e.getBoundingClientRect()), mid = l.map(r => (r.top + r.bottom) / 2); ok(l.length === 4 && Math.max(...mid) - Math.min(...mid) < 3 && l[0].height < 30 && l.every(r => r.right <= W.innerWidth), name + 'the title and the buttons are one line', mid);
		})),
		one('settings', () => windows([320, 360, 390, 430], async ({ W, nas, open }, name) => {
			nas.state.conf.release = 'v0.9.0'; nas.state.conf.other_version = '2026.11.30'; nas.state.update = { checked: 1798000000 }; nas.live.rev += 's'; await wait(2300); await open('settings');
			// A word that is broken needs more lines than there are words
			const bad = shown(W, '.part .grow > *').filter(e => { const x = W.document.createRange(), words = e.textContent.split(/[ -]/).length; x.selectNodeContents(e); return new Set([...x.getClientRects()].map(r => Math.round(r.top))).size > Math.max(1, Math.ceil(words * .7)); }).map(e => e.textContent); ok(!bad.length, name + 'no word is broken into pieces', bad);
			ok(shown(W, '.part button').every(b => b.getBoundingClientRect().right <= W.innerWidth), name + 'and every button is on the screen');
		})),
	]);
	await one('old and new', async () => {
		nas.state.conf.built = 1000; nas.state.update = { version: '2027.1.3.1', release: 'v0.9.1', notes: 'x', checked: 1 }; nas.live.rev += 'o'; await wait(2300); await go('settings'); ok(/New: v0\.9\.1/.test($('main').textContent) && !/look for an update/.test($('main').textContent), 'nobody is told to look for an update that is there already'); nas.state.update = {}; nas.live.rev += 'o'; await wait(2300); ok(/look for an update/.test($('main').textContent), 'but else one is');
	});
	await one('turned', async () => {
		const real = matchMedia; let width = 1180; window.matchMedia = q => { const [, k, n] = q.match(/(min|max)-width: (\d+)px/) || []; return k ? { matches: k === 'max' ? width <= +n : width >= +n } : real(q); }; const turn = w => { width = w; dispatchEvent(new Event('resize')); };
		turn(1000); family(nas, 3, ['dad', 'robin', 'sam']); await wait(2300); await go('people'); ok(!$('.people > .side') && $('table:not(.signs)'), 'a tablet has a table'); turn(1280); await wait(50); ok($('.people > .side'), 'turned, it has the card of a person beside it'); turn(744); await wait(50); ok($('table.signs') && !$('.people > .side'), 'and turned back, signs'); window.matchMedia = real; dispatchEvent(new Event('resize'));
	});
	await one('another month', async () => {
		askTaken({ name: 'a.jpg', dir: ['Photos'], file: new File(['x'], 'a.jpg', { lastModified: new Date(2024, 0, 18).getTime() }) }, 0, true); await wait(50); ok(/changed 18 Jan 2024/.test($('dialog').textContent), 'months have a capital letter', $('dialog').textContent); key('Escape'); await wait(50);
	});
	await one('a menu, the place', () => windows([390, 744, 1280], async ({ W, nas, open, run }, name) => {
		nas.files = () => [head(), ...Array.from({ length: 200 }, (_, i) => ['f', 'IMG_' + (i + 1000) + '.jpg', T0, 5e6]), { ok: true }]; await open('folders/Photos'); await wait(300); const l = W.document.getElementById('files'); l.scrollTop = 99999; await wait(150); const top = l.scrollTop, at = [];
		run('rowMenu(198, { clientX: 200, clientY: 300 })'); await wait(150); at.push(l.scrollTop); run('closeAll()'); await wait(150); at.push(l.scrollTop); run('newFolder()'); await wait(150); at.push(l.scrollTop); run('closeAll()'); await wait(150); at.push(l.scrollTop); ok(top > 1000 && at.every(x => Math.abs(x - top) < 2), name + 'nor does a menu or a window move the files behind it', [top, at]);
	}));
	await one('Tab in a menu', async () => {
		await go('settings'); const you = $('.you'); you.focus(); you.click(); await wait(50); const kept = key('Tab'); await wait(50); ok(kept && !$('.menu') && document.activeElement === you, 'Tab closes a menu, and the keyboard is not lost', document.activeElement.tagName);
	});
	// Two boxes that lie over each other, or a word that is broken into pieces
	const over = (a, b) => { const r = a.getBoundingClientRect(), q = b.getBoundingClientRect(); return r.left < q.right - 1 && q.left < r.right - 1 && r.top < q.bottom - 1 && q.top < r.bottom - 1; };
	const lines = e => { const x = e.ownerDocument.createRange(); x.selectNodeContents(e); return new Set([...x.getClientRects()].map(r => Math.round(r.top))).size; }, words = (W, e) => { const x = W.document.createRange(); x.selectNodeContents(e); return { getBoundingClientRect: () => x.getBoundingClientRect() }; };
	await one('the narrowest phones', () => windows([320, 344], async ({ W, open, run }, name) => {
		const D = W.document; await wait(300); const h = D.querySelector('.flow h2'); ok(!over(words(W, h), D.querySelector('.flow .segments')) && lines(h) === 1, name + 'Network does not run into the choice beside it'); ok(!shown(W, '.vital b').some(cut), name + 'the names of the rings are whole', shown(W, '.vital b').map(e => [e.clientWidth, e.scrollWidth]));
		run("document.querySelector('#ring-chip').click()"); await wait(200); ok(lines(D.querySelector('.peek h2')) === 1, name + 'nor is the name of a curve broken into pieces', lines(D.querySelector('.peek h2'))); run('closeAll()');
		await open('folders'); const b = ['connect', 'add-folder'].map(i => D.getElementById(i).getBoundingClientRect()); ok(Math.abs(b[0].top - b[1].top) < 2 && b[1].right <= W.innerWidth, name + 'the buttons in Folders stand side by side', b.map(r => r.top));
		run("say('Films moved to the recycle bin.', 'good', true, ['Undo', () => 0])"); await wait(200); const t = D.querySelector('.toast.acts > div'); ok(lines(t) <= 2, name + 'a message with a button has room for its words', lines(t));
		run("me.phase = 'setup'; stepName()"); await wait(200); const sub = D.querySelector('.fact small'); ok(sub.textContent === 'Address chosen automatically' && lines(sub) <= 2, name + 'no word about the address is broken into pieces', lines(sub)); const top = shown(W, '.stages li').map(e => e.getBoundingClientRect().top); ok(top.length === 5 && new Set(top).size === 1 && D.documentElement.scrollWidth <= W.innerWidth, name + 'the five steps of the setup are one line', top);
	}));
	await one('thumb', () => windows([320, 390], async ({ W }, name) => { const y = W.document.querySelector('.you').getBoundingClientRect(), d = W.document.documentElement; ok(y.width >= 44 && y.height >= 44 && y.right <= W.innerWidth && d.scrollWidth <= d.clientWidth, name + 'the menu of the person can be hit with a thumb', [y.width, y.height, y.right]); }));
	// Only one frame has the keyboard, so nothing else runs beside it
	await one('frame of the choices', () => windows([1280], async ({ W, nas, open }, name) => { family(nas, 3, ['dad', 'robin', 'sam']); await wait(2300); await open('people'); const b = W.document.querySelector('tbody button'); W.focus(); b.focus(); b.dispatchEvent(new W.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true })); const e = W.document.activeElement, c = W.getComputedStyle(e); ok(e !== b && e.matches('tbody button:focus-visible') && c.outlineStyle === 'solid' && parseFloat(c.outlineWidth) >= 2 && parseFloat(c.outlineOffset) <= -parseFloat(c.outlineWidth), name + 'the frame around a choice is inside it, so nothing covers it', [e.id, c.outline, c.outlineOffset]); }));
	await one('steps', () => windows([350, 360, 390], async ({ W, run }, name) => { run("me.phase = 'setup'; stepName()"); await wait(200); const top = shown(W, '.stages li').map(e => e.getBoundingClientRect().top); ok(top.length === 5 && new Set(top).size === 1 && W.document.documentElement.scrollWidth <= W.innerWidth, name + 'the five steps of the setup are one line', top); }));
	await one('delete', async () => {
		nas.files = () => [head({ bin: false }), ...similar(3), ['f', 'x'.repeat(200) + ' the end.jpg', T0, 5], { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(300);
		F.pick = new Set(F.rows.map(r => r[1])); removeRows(picked()); await wait(100); await still(); const l = all('dialog .names li').map(e => e.textContent); const ul = $('dialog .names').getBoundingClientRect(), p = $('dialog .names + p').getBoundingClientRect(); ok(p.top - ul.bottom >= 6, 'the sentence below the names is not a part of the list', p.top - ul.bottom); ok(l.length === 4 && l.includes('2026-08-14 Holiday 0002.jpg') && l.some(t => t.endsWith('the end.jpg')) && !all('dialog .names li').some(cut) && inWindow($('dialog')), 'the question before deleting names every file, in full', [l, all('dialog .names li').map(e => [e.scrollWidth, e.clientWidth]), $('dialog').getBoundingClientRect(), innerWidth, innerHeight]); key('Escape'); await wait(50);
		removeRows(F.rows.filter(r => r[1].endsWith('the end.jpg'))); await wait(100); await still(); ok(/the end\.jpg for good/.test($('dialog h2').textContent) && !cut($('dialog h2')) && inWindow($('dialog')), 'also a very long name', [$('dialog h2').textContent, $('dialog h2').scrollWidth, $('dialog h2').clientWidth]); key('Escape');
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
