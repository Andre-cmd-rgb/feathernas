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
		const b = shown(W, '.file[role=option] b'), room = b[0].clientWidth; ok(b.length === 3 && room >= 189, name + 'the names of files have room', room); if (w >= 744) ok(!b.some(cut), name + 'and similar ones can be told apart', b.map(e => [e.clientWidth, e.scrollWidth]));
		nas.files = () => [head(), ['d', 'For dad', T0, 0, own], ...similar(3), { ok: true }]; await open('folders'); await open('folders/Photos'); await wait(200);
		const with2 = shown(W, '.file[role=option] b')[0].clientWidth; ok(with2 >= (w < 900 ? 160 : 200), name + 'also if a folder has rules of its own', with2); const who = shown(W, '.file[role=option] .who')[0]; ok(/dad/.test(who.textContent) && who.getBoundingClientRect().width > 15, name + 'and that can be seen', who.textContent);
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
	await one('delete', async () => {
		nas.files = () => [head({ bin: false }), ...similar(3), ['f', 'x'.repeat(200) + ' the end.jpg', T0, 5], { ok: true }]; await go('folders/Photos'); await wait(300);
		F.pick = new Set(F.rows.map(r => r[1])); removeRows(picked()); await wait(100); await still(); const l = all('dialog .names li').map(e => e.textContent); ok(l.length === 4 && l.includes('2026-08-14 Holiday 0002.jpg') && l.some(t => t.endsWith('the end.jpg')) && !all('dialog .names li').some(cut) && inWindow($('dialog')), 'the question before deleting names every file, in full', [l, all('dialog .names li').map(e => [e.scrollWidth, e.clientWidth]), $('dialog').getBoundingClientRect(), innerWidth, innerHeight]); key('Escape'); await wait(50);
		removeRows(F.rows.filter(r => r[1].endsWith('the end.jpg'))); await wait(100); await still(); ok(/the end\.jpg for good/.test($('dialog h2').textContent) && !cut($('dialog h2')) && inWindow($('dialog')), 'also a very long name', [$('dialog h2').textContent, $('dialog h2').scrollWidth, $('dialog h2').clientWidth]); key('Escape');
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
