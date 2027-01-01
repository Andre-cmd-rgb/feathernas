// What is on a USB stick: its row beside the shared folders, its files, and copying from it into a folder. The NAS is made up here. What
// it does with a real stick is tested in tests/tests.py, and each kind of name in tests/test_tool.py
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const T0 = 1798106400, PLACE = ':usb-sdc1-9', NAME = 'DataTraveler 3.0', HASH = '#folders/%3Ausb-sdc1-9';
	const stick = { dev: 'sdc', seq: '9', bytes: 6.4e10, model: NAME, bay: null, usb: true, health: null, parts: [['sdc1', 6.4e10]] }, inner = nas.state.disks;
	const news = async disks => { if (disks) nas.state.disks = [...inner, ...disks]; nas.live.rev += 's'; await wait(2600); };
	const tree = { [PLACE]: [['d', 'DCIM', T0, 0], ['f', 'Tickets.pdf', T0, 2e5], ['f', 'notes.txt', T0, 300]], [PLACE + '/DCIM']: [['f', 'a.jpg', T0, 3e6]], Photos: [['d', '2026', T0, 0], ['f', 'x.jpg', T0, 5]], 'Photos/2026': [] };
	const did = [];
	let there = [], folders = [], says = { ok: true }, jobs = 100;
	const answer = body => {
		const raw = body.split('&').map(p => p.split('=')), path = decode(raw.find(p => p[0] === 'path')?.[1] || ''), word = raw[0][1];
		did.push([word, path, ...raw.slice(2).map(p => p[0] + '=' + decode(p[1]))].join(' '));
		if (word === 'list') return [path[0] === ':' ? { can: 'read', bin: false, free: null, rights: null } : { can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: {}, shut: {}, rules: null, unknown: 0 } }, ...(tree[path] || []), { ok: true }];
		if (word === 'check') return [{ ok: true, taken: there, folders, marks: [], into: '', free: 5e11 }];
		if (word === 'pick') { if (says.ok) nas.live.job = { at: ++jobs, name: 'pick', state: 'run', text: 'Copying from HOLIDAYS', percent: 40 }; return [says]; }
		if (word === 'count') return [{ files: 1, folders: 0, bytes: 3e6, ok: true }];
		return [{ ok: true, id: 'abc' }];
	};
	nas.files = answer;
	const names = () => all('.file[role=option] b').map(b => b.textContent).join(), row = name => all('.file[role=option]').find(r => r.querySelector('b').textContent === name);
	const mark = (...list) => { selectNone(); list.forEach(n => select(F.rows.findIndex(r => shownAs(r) === n), 'add')); };
	const title = () => all('dialog h2').pop()?.textContent, asked = word => did.filter(d => d.startsWith(word + ' ')), said = () => $('#toasts').textContent;
	// Presses the button of the page, and waits for the window
	const take = async () => { did.length = 0; $('#take').click(); await wait(300); await still(); }, press = async (text, t = 300) => { by(text).click(); await wait(t); };
	const over = async (state, text) => { nas.live.job = { ...nas.live.job, state, text, percent: null }; await wait(2600); };
	nas.live.arrays[0].work = null;
	await wait(2500);

	await one('arrives', async () => {
		await go('folders'); await wait(100); ok(names() === 'Photos,Recycle bin', 'without a stick, only the folders', names());
		did.length = 0; await news([stick]); ok(names() === 'Photos,' + NAME + ',Recycle bin' && !did.length, 'a stick that is plugged in is there by itself, and nothing has looked into it', [names(), did]);
		ok(/USB stick, 64\sGB/.test(row(NAME).innerText) && row(NAME).querySelector('[role=img]').getAttribute('aria-label') === 'USB stick', 'one sees and hears that it is a stick', row(NAME).innerText);
		mark(NAME); await wait(600); ok(!did.length, 'also not when somebody selects it', did); if (!small()) ok(/USB stick/.test($('.side').innerText) && !$('.side .addr') && !/Who can|Remove|Rename/.test($('.side').innerText), 'its properties: no address, and nothing that a stick cannot do', $('.side').innerText);
		ok(deeds(F.rows.filter(r => r[1] === PLACE)).map(d => d[0]).join() === 'Open,Copy to the NAS,Download', 'what one can do with it'); key('Delete'); key('F2'); await wait(50); ok(!$('dialog'), 'it cannot be removed or renamed');
	});
	await one('inside', async () => {
		listBox.focus(); key('Enter'); await wait(300);
		ok(location.hash === HASH && $('h1').textContent === NAME && names() === 'DCIM,notes.txt,Tickets.pdf' && document.title.startsWith(NAME), 'Enter opens it, under its own name', [location.hash, $('h1').textContent, names()]);
		ok($('#take') && !$('#upload') && !$('#new'), 'there is one button, and none to change something'); if (!small()) ok(!$('.side .addr') && /Copy to the NAS/.test($('.side').innerText), 'beside it, what the button does', $('.side').innerText);
		mark('notes.txt'); ok(deeds(picked()).map(d => d[0]).join() === 'Open,Copy to the NAS,Download', 'a text can be looked at, copied and downloaded', deeds(picked()).map(d => d[0])); did.length = 0; key('Delete'); key('F2'); await wait(50); ok(!$('dialog') && !did.length, 'not deleted or renamed');
		mark('DCIM'); ok(deeds(picked()).map(d => d[0]).join() === 'Open,Copy to the NAS,Download', 'the same for a folder'); await go('folders/%3Ausb-sdc1-9/DCIM'); await wait(200); ok(names() === 'a.jpg' && $('.path a[href="' + HASH + '"]')?.textContent === NAME, 'the way back has its name too', $('.path').textContent); await go(HASH.slice(1)); await wait(200);
	});
	await one('silent', async () => {
		nas.stick = 0; await take(); ok(!$('dialog') && /does not answer/.test(said()), 'without an answer for the script it says so', said()); nas.stick = 404; await take(); ok(!$('dialog') && /before an update/.test(said()), 'or that the page is too old', said());
		nas.stick = 200; all('#toasts .toast').forEach(t => t.remove());
	});
	await one('copy', async () => {
		mark('DCIM', 'notes.txt'); await take(); ok(title() === 'Copy 2 things to the NAS' && all('dialog .tree button').map(b => b.textContent).join() === 'Photos' && $('dialog [type=submit]').disabled, 'where should it go: only what one may change, and not yet into nothing', [title(), $('dialog')?.innerText]);
		ok(inWindow($('dialog')) && $('dialog').scrollWidth <= $('dialog').clientWidth, 'the window fits'); await press('Photos'); ok(by('Copy to “Photos”') && by('New folder'), 'a press goes into a folder'); await press('2026'); ok(!asked('pick').length, 'nothing has begun');
		await press('New folder', 100); type($('dialog:last-of-type input'), 'Italy'); await press('Make it'); ok(asked('new').join() === 'new Photos/2026 name=Italy' && by('Copy to “Italy”'), 'a new folder can be made there', did); await press('2026'); did.length = 0;
		await press('Copy to “2026”', 500); ok(asked('check').join() === 'check Photos/2026 name=DCIM name=notes.txt' && asked('pick').join() === 'pick ' + PLACE + ' name=DCIM name=notes.txt into=Photos/2026 how=both' && !$('dialog'), 'what is marked is copied there', did);
		ok(/Copying from HOLIDAYS\s*40\s%/.test(said()) && by('Cancel', $('#toasts')), 'one sees how far it is', said()); sent.length = 0; by('Cancel', $('#toasts')).click(); await wait(200); ok(sent.join() === 'usb stop', 'and can end it', sent);
		await over('done', 'Copied from HOLIDAYS to 2026: 12 files.'); ok(/12 files\./.test(said()) && !by('Cancel', $('#toasts')), 'the end is said', said()); by('Open the folder', $('#toasts')).click(); await wait(300); ok(location.hash === '#folders/Photos/2026', 'and it leads to the files', location.hash);
	});
	await one('a list that is open', async () => {
		nas.live.job = { ...nas.live.job, state: 'run' }; await wait(2600); did.length = 0; tree['Photos/2026'] = [['f', 'new.jpg', T0, 5]]; await over('done', 'Copied.'); ok(names() === 'new.jpg', 'the open folder shows what has come', [names(), did]); all('#toasts .toast').forEach(t => t.remove());
	});
	await one('taken', async () => {
		await go(HASH.slice(1)); await wait(300); there = ['notes.txt']; mark('notes.txt'); await take(); ok(title() === 'Copy notes.txt to the NAS' && by('Copy to “2026”'), 'the next one begins where the last one went', [title(), $('dialog').innerText]);
		await press('Copy to “2026”'); ok(title() === 'notes.txt is there already' && all('dialog').length === 2 && !/Folders/.test(all('dialog').pop().innerText), 'a name that is taken is a question', title()); key('Escape'); await wait(100); ok(all('dialog').length === 1 && !asked('pick').length, 'without an answer nothing is copied, and one can choose another folder', did);
		await press('Copy to “2026”'); await press('Skip'); ok(asked('pick').join() === 'pick ' + PLACE + ' name=notes.txt into=Photos/2026 how=skip' && !$('dialog'), 'the answer goes with it', asked('pick')); await over('failed', 'The USB stick was pulled out.'); ok(/pulled out/.test(said()) && !by('Open the folder', $('#toasts')), 'what went wrong stays there', said());
		there = ['DCIM', 'notes.txt']; folders = ['DCIM']; mark('DCIM', 'notes.txt'); await take(); await press('Copy to “2026”'); await still(); ok(title() === '2 of these names are there already' && /Folders with the same name become one/.test($('dialog:last-of-type').innerText) && inWindow($('dialog:last-of-type')), 'for folders it says what happens', $('dialog:last-of-type').innerText);
		await press('Keep both'); ok(/how=both$/.test(asked('pick')[0]), 'or both stay', asked('pick')); await over('done', 'Copied.'); there = folders = [];
	});
	await one('everything', async () => {
		selectNone(); await take(); ok(title() === 'Copy everything on ' + NAME + ' to the NAS', 'without a mark it is everything', title()); await press('Copy to “2026”', 500);
		ok(asked('pick').join() === 'pick ' + PLACE + ' into=Photos/2026 how=both' && asked('check').join() === 'check Photos/2026 name=DCIM name=Tickets.pdf name=notes.txt', 'and all names are looked up before', did); await over('done', 'Copied.');
		mark('DCIM', 'notes.txt', 'Tickets.pdf'); await take(); ok(/everything/.test(title()), 'to mark all of them is the same', title()); key('Escape'); await wait(100);
		await go('folders'); await wait(100); mark(NAME); did.length = 0; deeds(picked()).find(d => d[0] === 'Copy to the NAS')[1](); await wait(300); ok(title() === 'Copy ' + NAME + ' to the NAS', 'also without opening it', title()); await press('Copy to “2026”', 500); ok(asked('pick').join() === 'pick ' + PLACE + ' into=Photos/2026 how=both', 'the whole stick', did); await over('done', 'Copied.');
	});
	await one('refused', async () => {
		await go(HASH.slice(1)); await wait(300); says = { ok: false, text: 'The NAS is busy.' }; mark('DCIM'); await take(); await press('Copy to “2026”'); ok(/The NAS is busy\./.test($('dialog .error').textContent), 'what the NAS says against it stands in the window', $('dialog').innerText); key('Escape'); await wait(100); says = { ok: true };
	});
	await one('pulled out', async () => {
		await news([]); ok(!names() && /not plugged in any more/.test($('.nothing').textContent) && !$('#take'), 'pulled out: the list says it by itself', $('.nothing').textContent); await go('folders'); await wait(100); ok(names() === 'Photos,Recycle bin', 'and its row is gone', names());
	});
	await one('disks', async () => {
		const two = { ...stick, dev: 'sdd', seq: '12', model: '', parts: [['sdd1', 1e9], ['sdd2', 3e10]] }, empty = { ...stick, dev: 'sde', seq: '3', bytes: 0, parts: [['sde', 0]] };
		await go('disks'); await news([stick, two, empty]); const card = () => $('#usb')?.closest('.card'), lines = () => [...card().querySelectorAll('.rows > *')].map(e => e.innerText.replace(/\s+/g, ' ').trim()).join('|');
		ok(lines() === NAME + ' 64 GB Open|USB stick, part 1 1 GB Open|USB stick, part 2 30 GB Open', 'each part of each stick, and no empty reader', lines()); ok([...card().querySelectorAll('.rows button')].every(b => inWindow(b) || b.getBoundingClientRect().right <= innerWidth), 'the buttons are in the window');
		sent.length = 0; await press('Copy all to the NAS'); ok(sent.join() === 'usb copy', 'all of it, like the button on the front', sent); by('Open USB stick, part 2').click(); await wait(300); ok(location.hash === '#folders/%3Ausb-sdd2-12' && $('h1').textContent === 'USB stick, part 2', 'and it can be opened from there', location.hash); await news([]);
	});
	// The frames have their own sizes, so once is enough
	if (innerWidth > 1000 && innerWidth < 1700) await Promise.all([[320, true], [390, false], [768, true], [1280, false]].map(async ([w, dark]) => {
		const f = await framed([w, 800], { dark, look: dark ? 'sunset' : LOOKS.at(-1) }), { W, open } = f, name = w + ' wide' + (dark ? ', dark: ' : ': '), $$ = q => W.document.querySelector(q);
		try {
			W.document.body.append(...['stick', 'stick-css'].map(id => W.document.importNode(document.getElementById(id), true)));
			f.nas.files = answer; f.nas.state.disks = [...inner, stick]; f.nas.live.rev = 'usb'; await wait(2600);
			const fits = what => { const e = W.document.documentElement; ok(e.scrollWidth <= e.clientWidth, name + what + ' does not stick out', [e.scrollWidth, e.clientWidth]); }, inside = el => { const r = el.getBoundingClientRect(); return r.left > -1 && r.right < w + 1 && r.width > 0 && r.bottom < 801; };
			await open('disks'); fits('the page Disks'); ok($$('[aria-label="Open ' + NAME + '"]') && $$('#usb'), name + 'both buttons');
			await open('folders'); fits('the list'); const line = [...W.document.querySelectorAll('.file[role=option]')].find(r => r.querySelector('b').textContent === NAME); ok(/USB stick, 64\sGB/.test(line.innerText) && line.scrollWidth <= line.clientWidth, name + 'its row', line.innerText);
			await open(HASH.slice(1)); fits('the stick'); ok(inside($$('#take')), name + 'the button is there'); $$('#take').click(); await wait(500); await still(W); const d = $$('dialog'); ok(d && inside(d) && d.scrollWidth <= d.clientWidth && inside(d.querySelector('[type=submit]')), name + 'the window for the folder fits', d?.innerText);
		} catch (e) { log.push('FAILED   ' + name + e.stack); }
		f.end(name);
	}));
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
