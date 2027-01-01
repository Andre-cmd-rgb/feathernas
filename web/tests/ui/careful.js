// What must not happen in the page Folders: that something else is deleted, stored or said than what one sees.
// Every case here went wrong once (review of 24 December 2026). The NAS is made up, the page is the real one
async function test() {
	const T0 = 1798106400, f = n => ['f', n, T0, 1e6];
	const did = [], later = {};
	let tree, bin, cut, answer, slow, rights;
	const again = async (path = 'Photos') => {
		tree = { Photos: [['d', '2026', T0, 0], f('a.jpg'), f('b.jpg'), f('c.jpg'), f('d.jpg'), f('e.jpg')], 'Photos/Recycle bin': [f('old.txt')], 'Photos/2026': [f('in.jpg')] };
		bin = true; cut = 0; slow = 0; answer = {}; rights = {};
		all('dialog').forEach(d => d.shut?.()); all('#toasts button[aria-label=Close]').forEach(b => b.click());
		await go('home'); await go('folders'); await go('folders/' + path); await wait(150); did.length = sent.length = 0; $('#files')?.focus();
	};
	nas.state.conf.can_rules = true;
	nas.live.rev = 'rules';
	nas.files = async (body, signal) => {
		const raw = body.split('&').map(p => p.split('=')), q = k => raw.filter(p => p[0] === k).map(p => decode(p[1]));
		const word = q('do')[0], path = q('path')[0], names = q('name'), things = q('thing'), id = q('id')[0];
		if (word !== 'list' && word !== 'count') did.push({ word, path, names, things, id, how: q('how')[0], sure: q('sure')[0], size: body.length });
		if (slow) await wait(slow);
		if (signal?.aborted) throw new DOMException('', 'AbortError');
		const say = answer[word]?.shift();
		if (say) return [say];
		if (word === 'list') return [{ can: 'write', bin, free: 5e11, rights: { own: false, from: '', access: { dad: 'none', robin: 'write' }, shut: {}, rules: null, unknown: 0, ...rights } },
			...(cut ? tree[path].slice(0, cut) : tree[path] || []), cut ? { ok: false, text: 'The disk does not answer.' } : { ok: true }];
		if (word === 'count') return [{ files: 1, folders: 0, bytes: 1, ok: true }];
		if (word === 'check') return [{ ok: true, free: 5e11, taken: names.filter(n => tree[path].some(r => r[1] === n)), folders: names.filter(n => tree[path].some(r => r[1] === n && r[0] === 'd')) }];
		if (word === 'del') { const x = new Set(names); later[id] = [path, [...(later[id]?.[1] || []), ...tree[path].filter(r => x.has(r[1]))]]; tree[path] = tree[path].filter(r => !x.has(r[1])); return [{ ok: true, undo: id }]; }
		if (word === 'name') { tree[path].find(r => r[1] === names[0])[1] = q('to')[0]; return [{ ok: true }]; }
		if (word === 'new') { const old = tree[path].find(r => r[0] === 'd' && r[1].toLowerCase() === names[0].toLowerCase()); if (old) return [{ ok: false, text: 'There is already something with that name.', folder: old[1] }]; tree[path].push(['d', names[0], T0, 0]); tree[path + '/' + names[0]] = []; return [{ ok: true }]; }
		if (word === 'undo') { tree[later[id][0]].push(...later[id][1]); return [{ ok: true }]; }
		return [{ ok: true }];
	};
	let arrives = 60;
	const puts = [];
	window.XMLHttpRequest = class { upload = {}; open() {} setRequestHeader(k, v) { if (k === 'X-Feather-File') this.file = v; } abort() { this.gone = true; this.onabort(); }
		send() { puts.push(this.file); setTimeout(() => this.upload.onprogress({ loaded: 1 })); setTimeout(() => { if (this.gone) return; const p = this.file.match(/^path=([^&]*)/)[1].split('/').map(decode), name = p.pop(), list = tree[p.join('/')]; if (!list.some(r => r[1] === name)) list.push(f(name)); this.responseText = JSON.stringify({ ok: true, name }); this.onload(); }, arrives); } };
	const file = (name, dir = F.path) => ({ dir, name, file: new File(['abc'], name, { lastModified: 1798000000000 }) });
	const at = name => all('.file[role=option]').find(r => r.querySelector('b').textContent === name);
	const press = (name, more = {}) => {
		const r = at(name).getBoundingClientRect(), o = { clientX: r.left + 80, clientY: r.top + r.height / 2, bubbles: true, cancelable: true, detail: 1, ...more };
		at(name).dispatchEvent(new PointerEvent('pointerdown', { ...o, pointerType: 'mouse' })); at(name).dispatchEvent(new PointerEvent('pointerup', o)); at(name).dispatchEvent(new MouseEvent('click', o));
	};
	const menu = name => { const r = at(name).getBoundingClientRect(); at(name).dispatchEvent(new MouseEvent('contextmenu', { clientX: r.left + 90, clientY: r.top + 9, bubbles: true, cancelable: true })); };
	const picked = () => [...F.pick].join(), said = () => $('#toasts').textContent, dels = () => did.filter(d => d.word === 'del').map(d => d.names.join()).join(' | ');
	const key2 = (k, more) => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true, ...more }));
	// One case after the other, also if one of them breaks
	const one = async (name, go) => { try { await again(); await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e); } };
	await wait(2500);

	await one('1 upload', async () => {
		upload([file('new1.jpg'), file('new2.jpg'), file('new3.jpg')]); await wait(100); press('b.jpg'); await wait(600);
		ok(at('new3.jpg') && picked() === 'b.jpg', '1: an upload that ends does not change what is selected', picked()); key('Delete'); await wait(100);
		ok(dels() === 'b.jpg', '1: Del deletes what was selected', dels());
	});
	await one('1 before', async () => {
		press('b.jpg'); upload([file('new1.jpg')]); await wait(500); ok(picked() === 'b.jpg', '1: also if it was selected before the upload', picked());
		F.pick = new Set(); upload([file('new2.jpg')]); await wait(500); ok(at('new2.jpg') && !picked(), '1: nothing selected stays nothing selected', picked()); key('Delete'); await wait(100); ok(!dels(), '1: and Del does nothing then', dels());
	});
	await one('1 menu', async () => {
		upload([file('new1.jpg'), file('new2.jpg')]); await wait(20); menu('b.jpg'); await wait(700); ok(/^b\.jpg/.test($('.menu').textContent), '1: the menu stays open'); by('Delete').click(); await wait(100);
		ok(dels() === 'b.jpg', '1: a menu acts on what its title says', dels());
	});
	await one('1 menu, other selection', async () => {
		menu('b.jpg'); await wait(50); const go = by('Delete'); F.pick = new Set(['c.jpg']); go.click(); await wait(100); ok(dels() === 'b.jpg', '1: whatever is selected by then', dels());
	});
	await one('1 question', async () => {
		bin = false; await go('folders'); await go('folders/Photos'); await wait(100); press('b.jpg'); key('Delete'); await wait(50); ok(/Delete b\.jpg for good/.test($('dialog')?.textContent), 'without a recycle bin there is a question');
		F.pick = new Set(['c.jpg']); by('Delete').click(); await wait(100); ok(dels() === 'b.jpg', '1: a question is about what it names', dels());
	});
	await one('1 tablet', async () => {
		const real = matchMedia; let width = 1180;
		window.matchMedia = q => /max-width: 1199px/.test(q) ? { matches: width < 1200 } : real(q);
		const turn = w => { width = w; dispatchEvent(new Event('resize')); };
		turn(1280); press('a.jpg'); const panel = () => $('.side')?.textContent || ''; ok(/a\.jpg/.test(panel()), 'the panel shows what is selected', panel());
		turn(820); press('b.jpg'); turn(1280); await wait(50); ok(/b\.jpg/.test(panel()) && !/a\.jpg/.test(panel()), '1: a tablet that was turned shows the right file', panel());
		[...$('.side').querySelectorAll('button')].find(b => b.textContent === 'Delete').click(); await wait(100); ok(dels() === 'b.jpg', '1: and deletes that one', dels()); window.matchMedia = real; dispatchEvent(new Event('resize'));
	});
	await one('2 no bin', async () => {
		bin = false; await go('folders'); await go('folders/Photos'); await wait(100); upload([file('a.jpg')]); await wait(100);
		ok(/gone for good/.test($('dialog').textContent) && !by('Replace').classList.contains('main'), '2: without a recycle bin the question says that the old one is gone for good', $('dialog').textContent); by('Skip').click();
	});
	await one('2 folder', async () => {
		upload([file('a.jpg'), file('2026')]); await wait(100); $('dialog [role=switch]').click(); by('Replace').click(); await wait(100);
		ok(/There is already 2026/.test($('dialog')?.textContent) && /is a folder/.test($('dialog').textContent) && !by('Replace'), '2: a file never replaces a folder, also not with the answer for all', $('dialog')?.textContent); by('Skip').click(); await wait(300);
		ok(puts.at(-1).startsWith('path=Photos/a.jpg&how=replace') && !puts.some(p => /2026&/.test(p)), '2: and it is not sent', puts.slice(-2));
	});
	await one('4 one Undo', async () => {
		tree.Photos = Array.from({ length: 2500 }, (_, i) => f('a rather long name, as cameras and phones like to make them, number ' + i + '.jpg')); await go('folders'); await go('folders/Photos'); await wait(200);
		key2('a', { ctrlKey: true }); key('Delete'); await wait(400); const d = did.filter(x => x.word === 'del');
		ok(d.length > 1 && new Set(d.map(x => x.id)).size === 1 && /^[0-9a-f]{32}$/.test(d[0].id) && d.every(x => x.size < 131072), '4: 2500 files are one deletion', [d.length, d[0]?.id]);
		by('Undo').click(); await wait(400); ok(did.filter(x => x.word === 'undo').map(x => x.id).join() === d[0].id && tree.Photos.length === 2500 && /Everything is back/.test(said()), '4: with one Undo for all of it', [did.filter(x => x.word === 'undo').length, tree.Photos.length, said()]);
	});
	await one('4 undo that fails', async () => {
		press('a.jpg'); key('Delete'); await wait(100); answer.undo = [{ ok: false, undo: did[0].id, left: ['a.jpg'], text: '1 thing could not be put back. a.jpg: The disk is full.' }]; by('Undo').click(); await wait(200);
		ok(/could not be put back/.test(said()) && !/Everything is back/.test(said()), '4: an Undo that did not work says so', said()); by('Try again').click(); await wait(200); ok(/Everything is back/.test(said()) && tree.Photos.some(r => r[1] === 'a.jpg'), '4: and can be tried again', said());
	});
	await one('4 Cancel', async () => {
		slow = 700; press('a.jpg'); key('Delete'); await wait(500); by('Cancel').click(); await wait(400); slow = 0; ok(/Stopped/.test(said()) && by('Undo'), '4: after Cancel there is an Undo too', said());
		answer.undo = [{ ok: true }]; by('Undo').click(); await wait(200); ok(did.find(d => d.word === 'undo')?.id === did.find(d => d.word === 'del').id, '4: for the same deletion', did);
	});
	await one('4 some stay', async () => {
		answer.del = [{ ok: false, undo: '0123456789abcdef0123456789abcdef', left: ['b.jpg'], text: '1 thing could not be deleted. b.jpg: It is open.' }]; press('a.jpg'); press('b.jpg', { ctrlKey: true }); key('Delete'); await wait(200);
		ok(/could not be deleted/.test(said()) && by('Undo') && at('b.jpg'), '4: what could not be deleted is named and still there', said());
	});
	await one('A question of the NAS', async () => {
		answer.del = [{ ok: false, ask: 'The folder 2026 has rules of its own. Delete it for good?' }]; press('2026'); key('Delete'); await wait(200); ok(/has rules of its own/.test($('dialog')?.textContent), 'a question of the NAS is shown', said()); by('Yes').click(); await wait(200);
		ok(did.map(d => d.word + d.sure).join() === 'delundefined,del1' && !tree.Photos.some(r => r[1] === '2026'), 'yes sends the same again with sure=1', did);
		await again(); answer.del = [{ ok: false, ask: 'Really?' }]; press('2026'); key('Delete'); await wait(200); by('Cancel').click(); await wait(200); ok(did.length === 1 && at('2026') && /Nothing was deleted/.test(said()), 'no leaves everything', [did.length, said()]);
	});
	await one('5 held key', async () => {
		press('b.jpg'); for (let i = 0; i < 5; i++) { key2('Delete', { repeat: i > 0 }); await wait(25); } await wait(100); ok(dels() === 'b.jpg', '5: Del held down deletes once', dels());
		key('Delete'); await wait(100); ok(dels() === 'b.jpg' && !picked(), '5: a second press by mistake deletes nothing more', dels()); key('ArrowDown'); ok(picked() === 'c.jpg', '5: the frame is on the next file', picked());
	});
	await one('7 the bin was switched off', async () => {
		answer.del = [{ ok: false, text: 'This folder has no recycle bin.' }]; press('b.jpg'); bin = false; key('Delete'); await wait(200); ok(did[0].how === 'bin' && at('b.jpg') && /no recycle bin/.test(said()) && !by('Undo'), '7: if the bin is gone, nothing is deleted, and one sees it', said());
		press('b.jpg'); key('Delete'); await wait(50); ok(/for good/.test($('dialog')?.textContent), '7: the next time there is a question');
	});
	await one('9 back button', async () => {
		puts.length = 0; upload([file('a.jpg'), file('other.jpg')]); await wait(100); ok($('dialog'), 'a name that is taken is asked about'); await go('home'); await wait(200); ok(/Nothing was uploaded/.test(said()) && !puts.length, '9: leaving the page says that nothing was uploaded', said());
	});
	await one('9 very many files', async () => {
		const x = file('x').file, dir = F.path; let bad = ''; arrives = 1e6;
		upload(Array.from({ length: 200000 }, (_, i) => ({ dir, name: 'n' + i, file: x }))).catch(e => { bad = String(e); });
		for (let i = 0; i < 150 && !bad && !/of 200000/.test(said()); i++) await wait(200); // a slow computer needs more than 4 s
		ok(!bad && /1 of 200000/.test(said()), '9: 200,000 files are not too many', [bad, said()]); by('Cancel')?.click(); await wait(300); arrives = 60;
	});
	await one('10 half characters', async () => {
		tree.Photos.push('["d","caf\\udce9",1798106400,0]'); await go('folders'); await go('folders/Photos'); await wait(200);
		menu('caf�'); await wait(50); by('Who can use it').click(); await wait(100); if ($('dialog')) { $('dialog [role=switch]').click(); by('Save').click(); await wait(200); }
		ok(!sent.length && /without strange signs/.test(said()), '10: rules never go to a folder with a similar name', [sent, said()]);
	});
	await one('11 what is stored', async () => {
		tree.Photos.push(['d', 'For dad', T0, 0, { own: true, from: 'For dad', access: { dad: 'none', robin: 'write' }, shut: { dad: '' }, rules: { dad: 'write', robin: 'write' }, unknown: 0 }]); await go('folders'); await go('folders/Photos'); await wait(200);
		menu('For dad'); await wait(50); by('Who can use it').click(); await wait(100); const text = $('dialog').textContent;
		ok(/No access, because Photos is closed\. Here:/.test(text) && all('dialog .pick').map(p => p.value).join() === 'write,write', '11: one sees what is stored, not only what counts now', text);
	});
	// There are no guests. A folder that says so by hand opens for nobody without a login, and one sees who really can
	await one('12 guests', async () => {
		rights = { guest: true }; await go('folders'); await go('folders/Photos'); await wait(200); menu('2026'); await wait(50); by('Who can use it').click(); await wait(100);
		ok(!/without a password/.test($('dialog').textContent) && [...$('dialog').querySelectorAll('.pick')].filter(p => p.checkVisibility()).map(p => p.value).join() === 'none,write', '12: a folder for guests shows the people who can open it', $('dialog').textContent);
	});
	await one('17 half a list', async () => {
		cut = 3; await go('folders'); await go('folders/Photos'); await wait(200); ok(/This list is not complete/.test(said()) && all('.file[role=option]').length === 3, '17: a list that was cut off says so', said());
	});
	await one('18 long lists', async () => {
		const long = n => Array.from({ length: n }, (_, i) => f('VID_20261224_130511_HDR_' + i + '.jpg')); answer.bin = [long(5000).map(r => JSON.stringify(['f', 'Photos/' + r[1], T0, 1])).join('\n') + '\n{"all":5000,"ok":true}']; await go('folders/:bin'); await wait(200); key2('a', { ctrlKey: true }); await wait(50); did.length = 0;
		deeds(picked2())[0][1](); await wait(400); const b = did.filter(d => d.word === 'back'); ok(b.length > 1 && b.every(d => d.size < 131072 && d.things.length <= 4096) && b.reduce((a, d) => a + d.things.length, 0) === 5000, '18: long lists go in several requests', b.map(d => [d.size, d.things.length]));
		tree.Photos = long(4000).concat([f('one more')]); await go('folders/Photos'); await wait(200); did.length = 0; download(F.rows.slice(0, 4000)); await wait(100); ok(!did.length && /too much/.test(said()), '18: and a download that is too long is not sent', [did[0]?.size, said()]);
	});
	await one('19 names', async () => {
		puts.length = 0; upload([file('What?.txt'), file('a:b.txt'), file('good.txt'), file('end. ')]); await wait(500); ok(puts.length === 1 && /good/.test(puts[0]) && /3 files were not uploaded/.test(said()), '19: names that Windows cannot use are not uploaded, and one hears it', [puts, said()]);
		by('New folder').click(); await wait(50); for (const n of ['CON', 'aux', 'nul.txt', 'end.']) { type($('dialog input'), n); by('Make it').click(); await wait(50); } ok(!did.some(d => d.word === 'new'), '19: nor can one make them here', did.map(d => d.names)); type($('dialog input'), 'console'); by('Make it').click(); await wait(100); ok(did.some(d => d.word === 'new' && d.names[0] === 'console'), 'others are fine');
	});
	await one('24 capitals', async () => {
		bin = false; await go('folders'); await go('folders/Photos'); await wait(100); puts.length = 0; upload([file('new.jpg'), file('NEW.JPG'), file('a.jpg'), file('A.jpg')]); await wait(100); by('Replace').click(); await wait(700);
		const how = n => puts.find(p => p.includes('/' + n + '&'))?.match(/how=(\w+)/)?.[1]; ok([how('new.jpg'), how('NEW.JPG'), how('a.jpg'), how('A.jpg')].join() === 'new,both,gone,both', '24: two files whose names only differ in capitals never replace each other', puts);
	});
	await one('24 two drops', async () => {
		bin = false; await go('folders'); await go('folders/Photos'); await wait(100); puts.length = 0; arrives = 400; upload([file('b.jpg'), file('a.jpg')]); await wait(100); $('dialog [role=switch]').click(); by('Replace').click(); await wait(100);
		upload([file('a.jpg')]); await wait(100); by('Replace').click(); await wait(1800); arrives = 60; const how = () => puts.map(p => p.match(/([^/]+)&how=(\w+)/).slice(1).join(' ')).join();
		ok(how() === 'b.jpg gone,a.jpg gone,a.jpg both', '24: a second a.jpg does not replace the one that is still on its way', puts);
		puts.length = 0; upload([file('a.jpg')]); await wait(100); by('Replace').click(); await wait(400); ok(how() === 'a.jpg gone', '24: later it does, if one wants that', puts);
		puts.length = 0; arrives = 300; upload([file('a.jpg'), file('z.jpg'), file('A.jpg')]); await wait(100); by('Replace').click(); await wait(100); upload([file('a.jpg')]); await wait(350); up.stopped = true; up.xhr.abort(); await wait(100);
		all('dialog button').find(b => b.textContent === 'Replace')?.click(); await wait(500); arrives = 60; ok(how() === 'a.jpg gone,z.jpg new,a.jpg both', '24: also if the upload with the first one was cancelled later', puts);
	});
	await one('23 keys', async () => {
		press('a.jpg'); press('b.jpg', { ctrlKey: true }); press('b.jpg', { ctrlKey: true }); ok(picked() === 'a.jpg', 'taken in and out again', picked()); key('F2'); await wait(50); ok($('dialog input')?.value === 'a.jpg', '23: F2 renames the one that is selected', $('dialog input')?.value); key('Escape');
		press('a.jpg'); $('#files').focus(); key2('ArrowDown', { ctrlKey: true }); key2('ArrowDown', { ctrlKey: true }); key2(' ', { ctrlKey: true }); ok(picked() === 'a.jpg,c.jpg', '23: with Ctrl, keys can select two files that are not neighbours', picked());
		ok(at('2026').querySelector('[role=img]')?.getAttribute('aria-label') === 'Folder' && /Picture/.test(at('a.jpg').querySelector('[role=img]')?.getAttribute('aria-label')) && $('[aria-label^="Sort by name. Now A to Z"]'), '23: a screen reader hears what a row is and how the list is sorted');
	});
	// The second look at the same day. An answer that arrives late must not touch what is open by then
	const late = async go2 => { slow = 400; go2(); await wait(50); slow = 0; await go('folders/Photos/2026'); await wait(150); };
	await one('S1 rename', async () => {
		tree['Photos/2026'].push(f('b2.jpg')); press('b.jpg'); key('F2'); await wait(50); type($('dialog input'), 'b2.jpg'); await late(() => by('Rename').click()); press('in.jpg'); await wait(600);
		ok(picked() === 'in.jpg' && F.path.join('/') === 'Photos/2026', 'S1: a late answer to Rename changes nothing in another folder', picked()); key('Delete'); await wait(100); ok(dels() === 'in.jpg', 'S1: Del deletes what was selected', dels());
	});
	await one('S1 new folder', async () => {
		tree['Photos/2026'].push(['d', 'Same', T0, 0]); by('New folder').click(); await wait(50); type($('dialog input'), 'Same'); await late(() => by('Make it').click()); press('in.jpg'); await wait(600); ok(picked() === 'in.jpg', 'S1: nor does New folder', picked());
	});
	await one('S1 undo, put back', async () => {
		tree['Photos/2026'].push(f('b.jpg')); press('b.jpg'); key('Delete'); await wait(100); await late(() => by('Undo').click()); press('in.jpg'); await wait(600); ok(picked() === 'in.jpg' && /Everything is back/.test(said()), 'S1: nor Undo', [picked(), said()]);
		press('in.jpg'); key('Delete'); await wait(100); by('Undo').click(); press('b.jpg'); await wait(300); ok(picked() === 'b.jpg', 'S1: nor in the same folder, if something else was selected meanwhile', picked());
	});
	await one('S1 shared folder', async () => {
		await go('folders'); press('Photos'); key('F2'); await wait(50); type($('dialog input'), 'in.jpg'); nas.slow = 300; by('Rename').click(); await wait(20); await go('folders/Photos/2026'); await wait(1500); nas.slow = 0; ok(!picked(), 'S1: nor the new name of a shared folder', picked());
	});
	await one('S1 another page', async () => {
		press('b.jpg'); key('F2'); await wait(50); type($('dialog input'), 'b3.jpg'); slow = 300; by('Rename').click(); await wait(20); await go('disks'); await wait(800); slow = 0; ok(/^Disks/.test(document.title), 'S1: nor the title of another page', document.title); tree.Photos.push(f('later.jpg')); await go('folders/Photos'); await wait(200); ok(at('later.jpg'), 'S1: and the list is read again when one comes back');
	});
	await one('S1 two uploads', async () => {
		arrives = 500; upload([file('one.jpg')]); await wait(50); await go('folders/Photos/2026'); await wait(50); upload([file('two.jpg')]); await wait(1500); arrives = 60; ok(at('two.jpg'), 'S1: a second upload into another folder shows up there', all('.file b').map(b => b.textContent));
	});
	await one('S2 the promise', async () => {
		nas.state.conf.shares = [...nas.state.conf.shares, { ...nas.state.conf.shares[0], name: 'Docs', path: '/srv/data/Docs', bin: false }]; nas.live.rev += 'x'; await wait(2500); tree.Docs = [f('x.txt')]; tree['Docs/Trip'] = []; bin = false; await go('folders/Docs'); await wait(200);
		const entry = { isDirectory: true, name: 'Trip', createReader: () => ({ readEntries: done => done([]) }) }; slow = 300; dropped({ items: [{ kind: 'file', webkitGetAsEntry: () => entry, getAsFile: () => null }, { kind: 'file', webkitGetAsEntry: () => null, getAsFile: () => file('x.txt').file }] }); await wait(50); bin = true; await go('folders/Photos'); await wait(1500); slow = 0;
		ok(/already x\.txt in Docs/.test($('dialog')?.textContent) && /gone for good/.test($('dialog').textContent), 'S2: the question is about the folder it was dropped on', $('dialog')?.textContent); puts.length = 0; by('Replace').click(); await wait(300); ok(/^path=Docs\/x\.txt&how=gone/.test(puts[0]), 'S2: and what was promised is what is sent', puts);
		await go('folders/Photos'); await wait(100); puts.length = 0; upload([file('a.jpg')]); await wait(100); ok(/goes to the recycle bin/.test($('dialog').textContent), 'S2: with a recycle bin it says so'); by('Replace').click(); await wait(300); ok(/how=replace/.test(puts[0]), 'S2: and sends that', puts);
		nas.state.conf.shares.pop(); nas.live.rev += 'x'; await wait(2500);
	});
	await one('S3 HOUSE and House', async () => {
		tree.Photos.push(['d', 'House', T0, 0]); tree['Photos/House'] = [['d', 'Old', T0, 0]]; tree['Photos/House/Old'] = [f('plan.jpg')]; puts.length = 0;
		const dir = (name, kids) => ({ isDirectory: true, name, createReader: () => { let n = 0; return { readEntries: done => done(n++ ? [] : kids) }; } }), leaf = name => ({ isFile: true, name, file: done => done(file(name).file) });
		dropped({ items: [{ kind: 'file', webkitGetAsEntry: () => dir('HOUSE', [leaf('new.jpg'), dir('OLD', [leaf('deep.jpg')]), dir('What?', [dir('sub', [leaf('lost.jpg')])])]), getAsFile: () => null }] }); await wait(900);
		ok(puts.map(p => p.split('&')[0]).join() === 'path=Photos/House/new.jpg,path=Photos/House/Old/deep.jpg', 'S3: a folder that is there in other letters gets what is dropped', puts); ok(/lost\.jpg was not uploaded/.test(said()), 'S3: what is in a folder with a bad name is not forgotten without a word', said());
		tree.Photos.push(f('Trip')); puts.length = 0; all('#toasts button[aria-label=Close]').forEach(b => b.click()); answer.new = [{ ok: false, text: 'There is already something with that name.' }]; dropped({ items: [{ kind: 'file', webkitGetAsEntry: () => dir('Trip', [leaf('x.jpg')]), getAsFile: () => null }] }); await wait(400); ok(!puts.length && /Trip was not uploaded\. There is already/.test(said()), 'S3: and a file in the way is named', said());
	});
	await one('S4 Cancel, then again', async () => {
		press('a.jpg'); key('Delete'); await wait(100); answer.undo = [{ ok: false, ask: 'Other people can use that place. Put it back all the same?', undo: did[0].id, left: ['a.jpg'] }]; by('Undo').click(); await wait(200); by('Cancel').click(); await wait(200); ok(/stays in the recycle bin/.test(said()) && by('Try again'), 'S4: after No one can still change one’s mind', said()); by('Try again').click(); await wait(200); ok(/Everything is back/.test(said()), 'S4: and it works', said());
	});
	await one('Mac and phone', async () => {
		Object.defineProperty(navigator, 'userAgent', { value: 'Macintosh', configurable: true }); tree['Photos/2026'].push('["f","caf\\udce9 1.txt",1798106400,5]', ['d', 'a b', T0, 0]); await go('folders/Photos/2026'); await wait(200); press('a b'); await wait(50); const text = () => $('.side .addr code').textContent, real = copy, copied = async () => { let got; copy = async t => { got = t; }; $('.side .addr button').click(); await wait(50); copy = real; return got; };
		if (innerWidth >= 1000) { const c = await copied(); ok(text() === 'nas/Photos/2026/a b' && c === 'smb://nas.local/Photos/2026/a%20b', 'the address of a folder is easy to read, and copied as a Mac wants it', [text(), c]); press('caf� 1.txt'); await wait(50); const e = await copied(); ok(/caf%e9%201\.txt$/.test(e), 'also if its name is not UTF-8', e); } delete navigator.userAgent;
	});
	await one('deleted while the rest of the list is on its way', async () => {
		const real = nas.files; let n = 0; tree['Photos/2026'] = ['a.jpg', 'b.jpg', 'c.jpg'].map(f); nas.files = async (body, signal) => { const l = await real(body, signal); return /^do=list/.test(body) && !n++ ? [...l.slice(0, 3), 1500, ...l.slice(3)] : l; };
		await go('folders/Photos/2026'); await wait(500); ok(at('a.jpg') && F.part, 'the first part is there'); press('a.jpg'); key('Delete'); await wait(2500); nas.files = real;
		ok(dels() === 'a.jpg' && !F.wait && !at('a.jpg') && at('b.jpg') && at('c.jpg'), 'what was deleted does not come back with the rest of the list', [dels(), all('.file b').map(b => b.textContent)]);
	});
	await one('Cancel stays where it is', async () => {
		arrives = 6000; $('#toasts').style.maxWidth = '19rem'; const real = Date.now, spot = () => { const r = by('Cancel').getBoundingClientRect(); return [r.left, r.top].map(Math.round).join(); };
		upload([file('a film with a name that is longer than the message is wide, from the holidays.mp4'), ...Array.from({ length: 40 }, (_, i) => file('x' + i))]); await wait(900); $('.toast.work').getAnimations().forEach(a => a.finish()); const first = spot();
		up.xhr.upload.onprogress({ loaded: 1 }); await wait(20); const a = spot(); Date.now = () => real() + 9000; up.xhr.upload.onprogress({ loaded: 2 }); await wait(20); Date.now = real;
		ok(/left/.test($('.toast.work small').textContent) && a === first && spot() === a, 'the button does not move when the text gets longer', [first, a, spot(), $('.toast.work small').textContent]); by('Cancel').click(); await wait(100); arrives = 60; $('#toasts').style.maxWidth = '';
	});
	await one('Emptying the recycle bin', async () => {
		await go('folders'); press('Photos'); await wait(50); menu('Photos'); await wait(50); by('Recycle bin').click(); await wait(50); ok(/Files from folders with rules of their own stay until you empty the bin\./.test($('dialog').textContent), 'the window says what waits longer');
		by('Empty it now').click(); await wait(50); by('Empty it').click(); await wait(200); ok(sent.join() === 'share empty-bin Photos' && !$('dialog'), 'the bin of one folder', sent); sent.length = 0;
		press('Recycle bin'); await wait(50); menu('Recycle bin'); await wait(50); by('Empty').click(); await wait(50); by('Empty it').click(); await wait(200); ok(sent.join() === 'bin empty' && !$('dialog'), 'the first time only what has no rules', sent);
		nas.live.job = { name: 'bin', state: 'run', at: 77, text: 'Emptying the recycle bin' }; await go('folders/:bin'); await wait(2500); answer.bin = ['["d","Photos/Secret",' + T0 + ',0]\n{"all":1,"ok":true}'];
		nas.live.job = { name: 'bin', state: 'done', at: 77, text: '1 file deleted from the recycle bin. Secret has rules of its own and is still there.', result: { ask: 'Secret has rules of its own for who can use it. Delete it for good as well?', bins: ['Films', 'Our photos'], question: '17' } }; await wait(2500);
		ok(/Secret has rules of its own and is still there/.test(said()) && !$('dialog') && all('.file b').map(b => b.textContent).join() === 'Secret', 'what is left is named, and the list is new', [said(), all('.file b').map(b => b.textContent)]);
		sent.length = 0; by('Delete as well').click(); await wait(50); ok(/Delete it for good as well\?/.test($('dialog').textContent) && document.activeElement.textContent === 'Cancel' && !sent.length, 'only a yes deletes it too'); by('Delete').click(); await wait(200); ok(sent.join() === 'bin empty sure 17 Films Our photos', 'and that is what is sent', sent);
		// The same question on a page that has not begun it: after a reload, in a second tab, in another browser. It is about one folder there
		const job = nas.live.job; nas.live.job = null; await wait(2500); sent.length = 0; store.set('seen', 0); nas.live.job = { ...job, at: 78, result: { ...job.result, bins: ['Films'] } }; await wait(2500);
		ok(by('Delete as well'), 'the NAS asks each page'); by('Delete as well').click(); await wait(50); by('Delete').click(); await wait(200); ok(sent.join() === 'bin empty sure 17 Films', 'and a yes there is for the same folder, never for all', sent);
		// Another page asks again while the window is open: only the last question counts, so this one closes and there is a new button
		nas.live.job = null; await wait(2500); store.set('seen', 0); nas.live.job = { ...job, at: 81 }; await wait(2500); by('Delete as well').click(); await wait(50); ok($('dialog'), 'the question is open'); await wait(2500); ok($('dialog'), 'and stays, as long as it is the last one');
		sent.length = 0; nas.live.job = { ...job, at: 82, result: { ...job.result, question: '18' } }; await wait(2500); ok(!$('dialog') && !sent.length, 'an old question is closed, and nothing is sent'); by('Delete as well').click(); await wait(50); by('Delete').click(); await wait(200); ok(sent.join() === 'bin empty sure 18 Films Our photos', 'the new one has its own number', sent);
		nas.live.job = null; await wait(2500); store.set('seen', 0); nas.live.job = { ...job, at: 83, result: { ...job.result, names: ['One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven'] } }; await wait(2500); by('Delete as well').click(); await wait(50); ok(all('dialog .names li').map(x => x.textContent).join() === 'One,Two,Three,Four,Five,Six,Seven', 'all of them can be read before the yes', $('dialog').textContent); by('Cancel').click(); await wait(50);
		for (const bins of [undefined, []]) { nas.live.job = null; await wait(2500); store.set('seen', 0); nas.live.job = { ...job, at: bins ? 80 : 79, result: { ask: job.result.ask, bins } }; await wait(2500); ok(/is still there/.test(said()) && !by('Delete as well'), 'a question that does not say for which folder has no button'); }
		nas.live.job = null; await wait(2500);
	});
	function picked2() { return F.rows.filter(r => F.pick.has(r[1])); }
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
