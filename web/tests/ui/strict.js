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
	await one('dates', () => windows([744, 1280], async ({ W, nas, open }, name) => {
		const t = new Date(); t.setDate(t.getDate() - 1); t.setHours(20, 48); nas.files = () => [head(), ['f', 'a.jpg', t / 1000, 5e6], { ok: true }]; await open('folders/Photos'); await wait(200);
		// Fonts differ: 109 pixels are the widest of those that were tried
		const e = shown(W, '.file[role=option] .when')[0]; ok(/^Yesterday, 20:48$/.test(e.textContent) && e.clientWidth >= 109, name + 'Yesterday, with the time, fits', [e.textContent, e.clientWidth]);
	}));
	await one('scale', () => windows([700, 744, 820, 900, 1024, 1200, 1280, 1366], async ({ W, nas, open }, name) => {
		nas.ms = 9e7; nas.day = Array.from({ length: 1440 }, (_, i) => { const p = [0, 0, 0, 0, 50, 21 + (i > 700), 22]; return [p, p]; }).flat(); await open('disks'); await wait(2300);
		const near = shown(W, '.scale > p').flatMap(p => { const r = [...p.children].filter(e => e.textContent).map(e => { const x = W.document.createRange(); x.selectNodeContents(e); return [...x.getClientRects()]; }); return r.flatMap((a, i) => r.slice(i + 1).flatMap(b => a.flatMap(p => b.filter(q => p.top < q.bottom - 2 && q.top < p.bottom - 2 && p.left < q.right + 7 && q.left < p.right + 7).map(q => [p.left, p.right, q.left, q.right]))).concat(a.length > 1 ? ['two lines'] : [])); });
		ok(shown(W, '.scale > p').length === 2 && /21 to 22/.test(shown(W, '.scale')[0].textContent) && !near.length, name + 'the numbers below the temperature do not touch', near);
	}));
	await one('guest', () => windows([360, 375, 390], async ({ W, nas, open }, name) => {
		nas.state.conf.shares[0].guest = true; nas.live.rev += 'g'; await wait(2300); await open('home'); const e = shown(W, '.folders .who')[0]; ok(e.textContent === 'Everybody, without a password' && !cut(e), name + 'who can open a folder is not cut off', [e.clientWidth, e.scrollWidth]);
		ok(W.document.documentElement.scrollWidth <= W.innerWidth, name + 'and nothing is wider than the window');
	}));
	const family = (nas, n, users) => { const s = nas.state.conf.shares[0]; Object.assign(nas.state.conf, { users, shares: Array.from({ length: n }, (_, i) => ({ ...s, name: 'Rechnungen und Versicherungen ' + (i + 10), access: { robin: 'write' } })) }); nas.live.rev += 'f'; };
	const many = ['anna', 'dad', 'grandma', 'maximilian-alexander-the-great1', 'robin', 'sam', 'tv'];
	await one('people', () => windows([360, 744, 1280], async ({ W, nas, open }, name) => {
		family(nas, 40, many); await wait(2300); await open('people'); const D = W.document, box = D.querySelector('.table'), at = q => D.querySelector(q).getBoundingClientRect();
		ok(!shown(W, 'tbody b').some(e => cut(e) || e.scrollHeight > e.clientHeight + 1), name + 'folders that begin with the same words can be told apart');
		box.scrollTop = 9999; box.scrollLeft = 9999; await wait(100); const last = D.querySelector('tbody tr:last-child'), b = box.getBoundingClientRect(), h = at('thead tr:first-child th:last-child');
		ok(box.scrollTop > 200 && Math.abs(h.top - b.top) < 2 && Math.abs(last.querySelector('th').getBoundingClientRect().left - b.left) < 2, name + 'at the last folder one still sees whose column it is', [box.scrollTop, h.top, b.top]);
		const p = last.querySelector('td:last-child button').getBoundingClientRect(), over = D.elementFromPoint(p.left + 5, p.top + 5); ok(p.bottom <= b.bottom + 1 && (over?.closest('td') || W.innerWidth < 700), name + 'and can press there', [p.bottom, b.bottom]);
		ok(D.documentElement.scrollWidth <= D.documentElement.clientWidth, name + 'nothing is wider than the window');
	}));
	await one('three people', () => windows([700, 744, 800, 820, 1280], async ({ W, nas, open }, name) => {
		family(nas, 3, ['dad', 'robin', 'sam']); await wait(2300); await open('people'); const e = W.document.querySelector('.table'); ok(e.scrollWidth <= e.clientWidth, name + 'three people fit', [e.scrollWidth, e.clientWidth]);
	}));
	await one('many folders', () => windows([700, 744, 900, 1280], async ({ W, nas, open }, name) => {
		family(nas, 40, many); await wait(2300); await open('folders'); const l = shown(W, '.files > .top h1, .files > .top .seek, .files > .top button').map(e => e.getBoundingClientRect()), mid = l.map(r => (r.top + r.bottom) / 2); ok(l.length === 4 && Math.max(...mid) - Math.min(...mid) < 3 && l[0].height < 30 && l.every(r => r.right <= W.innerWidth), name + 'the title and the buttons are one line', mid);
	}));
	await one('settings', () => windows([320, 360, 390, 430], async ({ W, nas, open }, name) => {
		nas.state.conf.release = 'v0.9.0'; nas.state.conf.other_version = '2026.11.30'; nas.state.update = { checked: 1798000000 }; nas.live.rev += 's'; await wait(2300); await open('settings');
		// A word that is broken needs more lines than there are words
		const bad = shown(W, '.part .grow > *').filter(e => { const x = W.document.createRange(), words = e.textContent.split(/[ -]/).length; x.selectNodeContents(e); return new Set([...x.getClientRects()].map(r => Math.round(r.top))).size > Math.max(1, Math.ceil(words * .7)); }).map(e => e.textContent); ok(!bad.length, name + 'no word is broken into pieces', bad);
		ok(shown(W, '.part button').every(b => b.getBoundingClientRect().right <= W.innerWidth), name + 'and every button is on the screen');
	}));
	await one('old and new', async () => {
		nas.state.conf.built = 1000; nas.state.update = { version: '2027.1.3.1', release: 'v0.9.1', notes: 'x', checked: 1 }; nas.live.rev += 'o'; await wait(2300); await go('settings'); ok(/New: v0\.9\.1/.test($('main').textContent) && !/look for an update/.test($('main').textContent), 'nobody is told to look for an update that is there already'); nas.state.update = {}; nas.live.rev += 'o'; await wait(2300); ok(/look for an update/.test($('main').textContent), 'but else one is');
	});
	await one('turned', async () => {
		const real = matchMedia; let width = 1180; window.matchMedia = q => { const [, k, n] = q.match(/(min|max)-width: (\d+)px/) || []; return k ? { matches: k === 'max' ? width <= +n : width >= +n } : real(q); }; const turn = w => { width = w; dispatchEvent(new Event('resize')); };
		turn(1000); family(nas, 3, ['dad', 'robin', 'sam']); await wait(2300); await go('people'); ok(!$('.people > .side') && $('table:not(.signs)'), 'a tablet has a table'); turn(1280); await wait(50); ok($('.people > .side'), 'turned, it has the card of a person beside it'); turn(744); await wait(50); ok($('table.signs') && !$('.people > .side'), 'and turned back, signs'); window.matchMedia = real; dispatchEvent(new Event('resize'));
	});
	await one('delete', async () => {
		nas.files = () => [head({ bin: false }), ...similar(3), ['f', 'x'.repeat(200) + ' the end.jpg', T0, 5], { ok: true }]; await go('folders/Photos'); await wait(300);
		F.pick = new Set(F.rows.map(r => r[1])); removeRows(picked()); await wait(100); await still(); const l = all('dialog .names li').map(e => e.textContent); ok(l.length === 4 && l.includes('2026-08-14 Holiday 0002.jpg') && l.some(t => t.endsWith('the end.jpg')) && !all('dialog .names li').some(cut) && inWindow($('dialog')), 'the question before deleting names every file, in full', [l, all('dialog .names li').map(e => [e.scrollWidth, e.clientWidth]), $('dialog').getBoundingClientRect(), innerWidth, innerHeight]); key('Escape'); await wait(50);
		removeRows(F.rows.filter(r => r[1].endsWith('the end.jpg'))); await wait(100); await still(); ok(/the end\.jpg for good/.test($('dialog h2').textContent) && !cut($('dialog h2')) && inWindow($('dialog')), 'also a very long name', [$('dialog h2').textContent, $('dialog h2').scrollWidth, $('dialog h2').clientWidth]); key('Escape');
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
