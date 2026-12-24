// A scroll bar is only there if there is something to scroll: on every page, in four windows, each with four sizes of the text (the
// zoom of the browser and of Windows, 125 and 150 % leave broken pixels). And where there is one, it is ours
async function test() {
	await wait(300); document.getElementById('app').hidden = true; nas.away = true;
	// The frames have their own sizes, so once is enough
	if (innerWidth < 1000 || innerWidth > 1700) return ok(true, 'only in one window');
	for (const size of [[1536, 730], [1536, 830], [1920, 950], [2560, 1300]]) await Promise.all([1, 1.1, 1.25, 1.5].map(zoom => look(size, zoom).catch(e => log.push('FAILED   ' + e.stack))));
	await look([390, 844], 1);
	await Promise.all([[700, 800], [800, 800], [1000, 800], [1200, 800], [1280, 800], [1366, 650], [1440, 800], [1536, 830], [2560, 1300], [390, 844]].map(size => whoOpens2(size).catch(e => log.push('FAILED   ' + e.stack))));
}
// Who really can open a folder, in full, also with one person on the NAS. 'guest ok' in the file of the settings opens it for nobody
async function whoOpens2([w, h]) {
	const name = `${w} wide: `, { W, nas, open, end } = await framed([w, h]), D = W.document, conf = nas.state.conf, one = conf.shares[0];
	const words = q => [...D.querySelectorAll(q)].filter(e => e.checkVisibility()), cut = l => l.filter(e => e.scrollWidth > e.clientWidth).map(e => [e.textContent, e.clientWidth, e.scrollWidth]);
	const shares = [{ ...one, name: 'Films', guest: true, access: { robin: 'write' } }, { ...one, name: 'New', access: {} }, { ...one, name: 'Photos', access: { robin: 'write' } }];
	Object.assign(conf, { users: ['robin'], shares }); nas.live.rev += 'g'; await wait(2600);
	for (const [page, q] of [['home', '.folders .who'], ['folders', '#files .who']]) { await open(page); const l = words(q), t = l.map(e => e.textContent).filter(Boolean).join(); ok(t === (page === 'home' ? 'Only you,Nobody yet,Only you' : 'Nobody yet'), name + page + ' says who can open a folder, also with one person', t); ok(!cut(l).length, name + page + ' does not cut it', cut(l)); }
	Object.assign(conf, { users: ['anna', 'dad', 'robin', 'sam'], shares: [{ ...one, guest: true, access: { anna: 'none', dad: 'read', robin: 'write', sam: 'write' } }] }); nas.live.rev += 'h'; await wait(2600);
	for (const [page, q] of [['home', '.folders .who'], ['folders', '#files .who']]) { await open(page); const l = words(q); ok(l[0].textContent === 'dad, robin and sam' && !cut(l).length && !/without a password/.test(D.body.textContent), name + page + ' names the people, and no guests', [l[0].textContent, cut(l)]); }
	if (w >= 700) ok(words('.heads .who')[0]?.textContent === 'Who can use it', name + 'with its heading');
	end(name);
}
async function look([w, h], zoom) {
	const name = `${w} x ${h}, ${zoom * 100} %: `, { W, nas, run, open, end } = await framed([w, h], { zoom, out: true }), D = W.document, bad = [], scrolls = [];
	const seen = page => {
		const box = D.documentElement;
		for (const e of [box, ...D.querySelectorAll('*')]) {
			const s = W.getComputedStyle(e), r = e.getBoundingClientRect();
			if (e !== box && (!r.width || !e.checkVisibility())) continue;
			if (s.overflowY === 'scroll' || s.overflowX === 'scroll') bad.push([page, 'a bar that is always there', e.tagName + '.' + e.className]);
			if (e !== box && !/auto/.test(s.overflowY + s.overflowX)) continue;
			if (e.scrollWidth > e.clientWidth) bad.push([page, 'to the side', e.tagName + '.' + e.className, e.scrollWidth, e.clientWidth]);
			if (e.scrollHeight <= e.clientHeight) continue;
			// Something has to be down there: a part of the page, not only its empty end
			const last = Math.max(...[...e.querySelectorAll('button, a, input, p, small, b, h2, dd, .card, .row, .file')].filter(x => x.checkVisibility() && !x.closest('#toasts, .sr, dialog:not([open]), #hint')).map(x => x.getBoundingClientRect().bottom + (e === box ? W.scrollY : e.scrollTop - r.top)));
			if (last <= e.clientHeight - 4) bad.push([page, 'nothing to scroll to', e.tagName + '.' + e.className, e.scrollHeight, e.clientHeight, Math.round(last)]);
			else if (e === box) scrolls.push(page);
		}
	};
	nas.loads = LOADS(); nas.loads.list.length = 3; nas.live.arrays[0].work = null; seen('sign-in'); nas.out = false; run('start()'); await wait(700);
	const few = ['Photos', 'Films', 'Documents'].map(n => ({ ...nas.state.conf.shares[0], name: n })); nas.state.conf.shares = few; nas.live.rev = 'a'; await wait(1300);
	nas.files = () => [{ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: { dad: 'read', robin: 'write' }, shut: {}, rules: null, unknown: 0 } }, ['d', 'Holidays', 1798106400, 0], ['f', 'beach.jpg', 1798106400, 5e6], { ok: true }];
	for (const p of ['home', 'disks', 'folders', 'folders/Photos', 'downloads', 'people', 'settings']) { await open(p); if (p === 'downloads') await wait(500); seen(p); }
	await open('people'); run("addPerson(['Photos', 'Films', 'Documents'])"); await wait(200); seen('a window'); D.querySelector('dialog .pick')?.click(); await wait(200); seen('a list'); run('closeAll()');
	run("me.phase = 'setup'; stepName()"); await wait(200); seen('setup');
	ok(!bad.length, name + 'no scroll bar without a reason', bad.slice(0, 5));
	// In a narrow window the card of a person is below the table
	ok(!['sign-in', 'folders', 'folders/Photos', w / zoom >= 1200 && 'people'].some(p => scrolls.includes(p)), name + 'short pages do not scroll' + (scrolls.length ? '. These do: ' + scrolls.join(', ') : ''), scrolls);
	if (zoom === 1 && w > 1000) ok(!scrolls.some(p => p !== 'settings'), name + 'only the Settings are longer than that', scrolls);
	// A long list has one, and it is thin and in the colours of the look
	nas.files = () => [{ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: {}, shut: {}, rules: null, unknown: 0 } }, ...Array.from({ length: 200 }, (_, i) => ['f', i + '.jpg', 1798106400, 5]), { ok: true }];
	run("me.phase = 'ready'; frame()"); await open('folders/Films'); const list = D.getElementById('files'), bar = list.offsetWidth - list.clientWidth;
	ok(list.scrollHeight > list.clientHeight && bar < 14, name + 'a long list scrolls, with a thin bar', [list.scrollHeight, list.clientHeight, bar]); ok(D.documentElement.scrollHeight <= D.documentElement.clientHeight, name + 'and the page around it does not');
	const heads = D.querySelector('.heads .size, .heads button:last-child'), cell = D.querySelector('.file[role=option] .size'); if (w > 1000 && heads && cell) ok(Math.abs(heads.getBoundingClientRect().right - cell.getBoundingClientRect().right) < 9, name + 'the columns stand below their names', [heads.getBoundingClientRect().right, cell.getBoundingClientRect().right]);
	end(name);
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
