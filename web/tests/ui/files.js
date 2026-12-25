// The page Folders: a list of files with a made-up NAS. What it sends is what counts here. The other side is tested in Rust
async function test() {
	const T0 = 1798106400; // today, by the clock of this test's NAS
	const tree = {
		Photos: [['d', '2026', T0, 0], ['d', 'Private', T0 - 9e6, 0, { own: true, from: 'Private', access: { dad: 'none', robin: 'write' }, shut: {}, rules: { dad: 'none', robin: 'write' }, unknown: 0 }], ['f', 'b.jpg', T0, 3e6], ['f', 'a10.jpg', T0 - 4e7, 2e9], ['f', 'a9.jpg', T0 - 9e7, 5]],
		'Photos/2026': [['f', 'one.txt', T0, 1]],
		'Photos/2026/odd': ['["f","<b>bold</b>",1,1]', '["f","two\\nlines",1,1]', '["f","x\\u202egpj.exe",1,1]', '["f","caf\\udce9",1,1]', '["d","\\udcff\\udcc3",1,0]', '["f","ä 😀 %41~#?&=+",1,1]'],
		Large: Array.from({ length: 100000 }, (_, i) => `["f","IMG_${i}.jpg",${T0 - i},${i * 7919 % 100003}]`),
	};
	// What was deleted: the place where it was, when that happened, and its size
	let thrown = [['f', 'Photos/2026/old.txt', T0 - 60, 5], ['d', 'Large/Trip', T0 - 4000, 7e6, 'dad'], ['f', 'Large/old.txt', 0, 3e9, 'robin']], many = 0;
	const did = [], rights = {};
	nas.state.conf.can_rules = true;
	let gone = null, can = 'write', bin = true, taken = [], stopped = 0, slow = 0, clockOf = '1234-5';
	nas.state.conf.shares = [nas.state.conf.shares[0], { ...nas.state.conf.shares[0], name: 'Large', path: '/srv/data/Large', bin: false }];
	nas.live.rev = 'more';
	nas.files = async (body, signal) => {
		// As the server reads it: bytes, not text
		const raw = body.split('&').map(p => p.split('=')), q = k => raw.filter(p => p[0] === k).map(p => decode(p[1]));
		const path = q('path')[0], word = q('do')[0];
		did.push([word, path, ...raw.filter(p => !['do', 'path'].includes(p[0])).map(p => p.join('='))].filter(x => x !== undefined).join(' '));
		if (word === 'list' && slow) await wait(slow);
		if (word === 'list') return [{ can, bin, free: 5e11, rights: rights[path] || { own: false, from: '', access: { dad: 'read', robin: 'write' }, shut: {}, rules: null, unknown: 0 } }, ...(tree[path] || []), tree[path] ? { ok: true } : { ok: false, text: 'It is not there any more.' }];
		if (word === 'count') {
			await wait(300);
			if (signal?.aborted) { stopped++; throw new DOMException('', 'AbortError'); }
			return [{ files: 3, folders: 0, bytes: 10 }, { files: 312, folders: 2, bytes: 4e9, ok: true }];
		}
		if (word === 'bin') return [{ n: 1 }, ...(slow ? [slow] : []), ...thrown.filter(r => !q('who')[0] || r[4] === q('who')[0]), { all: many || thrown.length, now: clockOf }, { ok: true }];
		if (word === 'gone' || word === 'back') { const all = new Set(q('thing')); if (all.has('Large/Trip') && word === 'gone' && !q('sure').length) return [{ ok: false, ask: 'Trip has rules of its own. Delete it for good as well?', left: ['Trip'] }]; thrown = thrown.filter(r => !all.has(r[1])); return [{ n: 1 }, { ok: true }]; }
		if (word === 'check') return [{ ok: true, taken, free: 5e11 }];
		if (word === 'get') return [{ ok: true, id: 'abc' }];
		if (word === 'del') { const all = new Set(q('name')); gone = tree[path]; tree[path] = gone.filter(r => !all.has(r[1])); }
		if (word === 'undo' && gone) tree.Photos = gone;
		if (word === 'del') return [{ n: 1 }, { undo: 'u1', ok: true }];
		return [{ ok: true }];
	};
	const names = () => all('.file[role=option] b').map(b => b.textContent);
	const at = name => all('.file[role=option]').find(r => r.querySelector('b').textContent === name);
	const press = (name, more = {}) => {
		const r = at(name).getBoundingClientRect(), o = { clientX: r.left + 80, clientY: r.top + r.height / 2, bubbles: true, cancelable: true, detail: 1, ...more };
		at(name).dispatchEvent(new PointerEvent('pointerdown', { ...o, pointerType: more.touch ? 'touch' : 'mouse' }));
		at(name).dispatchEvent(new PointerEvent('pointerup', o));
		at(name).dispatchEvent(new MouseEvent('click', o));
	};
	const menu = async (name, act) => {
		const r = at(name).getBoundingClientRect();
		at(name).dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'mouse' })); at(name).dispatchEvent(new PointerEvent('pointerup', { bubbles: true }));
		at(name).dispatchEvent(new MouseEvent('contextmenu', { clientX: r.left + 90, clientY: r.top + 9, bubbles: true, cancelable: true }));
		if (act) { by(act).click(); await wait(100); }
	};
	const picked = () => [...F.pick].join();
	const small = innerWidth < 1000;
	await wait(2500);

	// Names travel as bytes
	const odd = ['ä 😀', 'a/b'.replace('/', '%'), '\udcff', 'caf\udce9 1998', '\udced\udcb2\udc80', '~#?&=+ "\'', '\n\t', '%41'];
	ok(odd.every(n => decode(code(n)) === n), 'every name comes back as it was', odd.filter(n => decode(code(n)) !== n));
	ok(code('caf\udce9') === 'caf%e9' && code('é') === '%C3%A9' && decode('%e9%C3%A9') === '\udce9é', 'a strange byte stays a byte');
	ok(safe('a\n‮b\udcff‏') === 'a␊�b��' && safe('😀 שלום') === '😀 שלום', 'and is shown as what it is', safe('a\n‮b\udcff‏'));

	// The first level reads nothing from the disks
	await go('folders'); await wait(100);
	ok(names().join() === 'Large,Photos,Recycle bin' && !did.length, 'the shared folders and one recycle bin beside them, without asking the disks', [names(), did]);
	key('ArrowDown'); key('ArrowDown'); ok(picked() === 'Photos', 'arrows'); key('Enter'); await wait(300);
	ok(location.hash === '#folders/Photos' && $('h1').textContent === 'Photos' && document.activeElement === $('#files'), 'Enter opens, the keyboard stays in the list');
	ok(names().join() === '2026,Private,a9.jpg,a10.jpg,b.jpg', 'folders first, numbers in their order', names());
	if (!small) ok(!/Same as/.test($('.list').textContent) && /Only robin/.test(at('Private').textContent), 'who can use a folder');
	if (!phone) {
		$('[aria-label^="Sort by size"]').click(); ok(names().slice(2, 5).join() === 'a10.jpg,b.jpg,a9.jpg', 'a press on a column sorts, the largest first', names());
		$('[aria-label^="Sort by size"]').click(); ok(names().slice(2, 5).join() === 'a9.jpg,b.jpg,a10.jpg', 'and the other way round'); $('[aria-label^="Sort by name"]').click();
	}

	// Selecting
	press('2026'); press('a10.jpg', { shiftKey: true }); ok(picked() === '2026,Private,a9.jpg,a10.jpg', 'Shift selects up to here', picked());
	press('Private', { ctrlKey: true }); ok(picked() === '2026,a9.jpg,a10.jpg', 'Ctrl takes one out', picked());
	press('b.jpg'); ok(picked() === 'b.jpg' && at('b.jpg').getAttribute('aria-selected') === 'true', 'a press selects only one');
	for (const c of 'a1') key(c); ok(picked() === 'a10.jpg', 'typing finds', picked());

	// Counting only for what is selected
	did.length = 0;
	press('2026'); await wait(120); press('Private'); await wait(900);
	const counts = did.filter(d => d.startsWith('count'));
	if (!small) ok(counts.join() === 'count Photos/Private' && /312 files/.test($('.side').innerText), 'only what stays selected is counted', counts);
	press('2026'); await wait(350); press('b.jpg'); await wait(400);
	if (!small) ok(stopped === 1, 'and counting stops when something else is selected', stopped);

	// Deeds
	did.length = 0;
	await menu('b.jpg'); key('Escape'); await wait(50); ok(picked() === 'b.jpg' && !$('.menu'), 'Escape closes the menu and keeps what is selected', picked());
	await menu('b.jpg', 'Rename');
	ok($('dialog input').value === 'b.jpg', 'rename'); type($('dialog input'), 'c?.jpg'); by('Rename').click(); await wait(50);
	ok(!did.length && $('[aria-invalid=true]'), 'a name that Windows cannot use is refused');
	type($('dialog input'), 'b & c.jpg'); by('Rename').click(); await wait(200);
	ok(did[0] === 'name Photos name=b.jpg to=b%20%26%20c.jpg', 'the new name is sent', did);
	did.length = 0; $('#files').focus(); press('a9.jpg'); press('a10.jpg', { ctrlKey: true }); key('Delete'); await wait(50);
	ok(!at('a9.jpg') && !$('dialog'), 'with a recycle bin, things are gone from the list at once'); await wait(150);
	ok(/^del Photos how=bin id=[0-9a-f]{32} name=a9.jpg name=a10.jpg$/.test(did[0]) && /2 things moved to the recycle bin/.test($('#toasts').textContent), 'moved to the bin', [did, $('#toasts').textContent]);
	by('Undo').click(); await wait(200); ok(did.some(d => d === 'undo ' + did[0].split(' ')[3]), 'and Undo, with the same number', did);
	bin = false; did.length = 0; F.path = null; folders(); await wait(200); press('b.jpg'); key('Delete'); await wait(100);
	ok($('dialog') && !did.some(d => d.startsWith('del')) && document.activeElement.textContent === 'Cancel', 'without a bin it asks first, with Cancel at hand'); key('Escape'); bin = true;
	F.path = null; folders(); await wait(200);
	let link = '';
	HTMLAnchorElement.prototype.click = function () { link = this.getAttribute('href'); };
	// Pictures, videos and texts are shown in the page: tests/ui/viewer.js
	tree.Photos.push(['f', 'c.zip', T0, 9]); await loadFiles(); await wait(100);
	did.length = 0; press('c.zip'); press('c.zip', { detail: 2 }); await wait(200); ok(did[0] === 'get Photos name=c.zip' && link === '/get/abc', 'a double click downloads what the page cannot show', [did, link]);
	tree.Photos.pop(); await loadFiles(); await wait(100); press('b.jpg');
	did.length = 0; $('#files').focus(); document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', ctrlKey: true, bubbles: true, cancelable: true })); await menu('b.jpg', 'Download'); await wait(100); ok(did.at(-1) === 'get Photos', 'everything is the folder itself', did);

	// One recycle bin for all shared folders
	await go('folders'); await wait(100); press('Recycle bin'); key('Delete'); key('F2'); await wait(50); ok(!$('dialog') && at('Recycle bin'), 'the recycle bin itself cannot be deleted or renamed');
	await menu('Recycle bin'); ok(all('.menu button').map(b => b.textContent.trim()).filter(t => t !== 'Properties').join() === 'OpenEnter,Empty', 'what one can do with it', all('.menu button').map(b => b.textContent)); key('Escape'); await wait(50);
	did.length = 0; key('Enter'); await wait(200);
	ok($('h1').textContent === 'Recycle bin' && names().join() === 'old.txt,Trip,old.txt' && did.join() === 'bin', 'one list for all of them, the newest first', [names(), did]);
	if (!small) ok(all('.file[role=option]').map(x => x.querySelector('.who').textContent).join() === 'Photos/2026,Large,Large' && /Deleted/.test($('.heads').textContent) && /From/.test($('.heads').textContent) && !$('.files .same'), 'from which folder, and when', $('.heads').textContent);
	if (!phone) ok(all('.file[role=option] .by').map(x => x.textContent).join() === ',dad,robin' && /Deleted by/.test($('.heads').textContent), 'and who it was, if that is known', all('.file[role=option] .by').map(x => x.textContent));
	ok(all('.file[role=option] .when')[2].textContent === '', 'no day is better than a wrong one');
	did.length = 0; $('#by').click(); await wait(50); all('.menu [role=option]').find(o => o.textContent === 'dad').click(); await wait(200);
	ok(did.join() === 'bin who=dad' && names().join() === 'Trip' && !$('#empty'), 'only what one person has deleted. Emptying would delete more than that, so it is not offered', [did, names()]);
	$('#by').click(); await wait(50); all('.menu [role=option]')[0].click(); await wait(200); ok(names().length === 3 && $('#empty'), 'and all of it again');
	ok(!$('#upload') && !$('#new') && $('#empty') && at('Trip').querySelector('.size').textContent === bytes(7e6), 'also a folder has a size, and nothing can be put in');
	if (!phone) { $('[aria-label^="Sort by name"]').click(); ok(names().join() === 'old.txt,old.txt,Trip', 'sorted by name'); $('[aria-label^="Sort by size"]').click(); ok(names().join() === 'old.txt,Trip,old.txt' && F.rows[0][1] === 'Large/old.txt', 'and by size'); $('[aria-label^="Sort by deleted"]').click(); $('[aria-label^="Sort by deleted"]').getAttribute('aria-label').includes('newest') || $('[aria-label^="Sort by deleted"]').click(); ok(JSON.stringify(store.get('sort')) === '[1,1]', 'the other lists stay as they were sorted', store.get('sort')); }
	press('old.txt'); await wait(50); ok(picked() === 'Photos/2026/old.txt' && all('[aria-selected=true]').length === 1, 'two with one name are two things', picked());
	if (!small) ok(/FromPhotos\/2026/.test($('.side').textContent) && !/Deleted by/.test($('.side').textContent) && !/Download|Rename/.test($('.side').textContent), 'its properties', $('.side').textContent);
	did.length = 0; press('old.txt', { detail: 2 }); key('F2'); await wait(100); ok(!did.length, 'nothing in there is opened or renamed', did); all('dialog').forEach(d => d.shut?.()); await wait(50);
	press('old.txt'); await menu('old.txt', 'Put back'); await wait(200); ok(did[0] === 'back thing=Photos%2F2026%2Fold.txt' && names().join() === 'Trip,old.txt' && /old\.txt is back in Photos\/2026\./.test($('#toasts').textContent), 'put back by its whole place', [did, names()]);
	did.length = 0; press('Trip'); press('old.txt', { ctrlKey: true }); key('Delete'); await wait(50); ok(/Delete 2 things for good/.test($('dialog').textContent) && /Trip/.test($('dialog').textContent) && document.activeElement.textContent === 'Cancel' && !did.length, 'for good only after a question', $('dialog').textContent);
	by('Delete').click(); await wait(200); ok(/Trip has rules of its own/.test($('dialog').textContent), 'and a second one for a folder with rules'); by('Yes').click(); await wait(300);
	ok(did[1] === 'gone seen=1234-5 thing=Large%2FTrip thing=Large%2Fold.txt sure=1' && !names().length && /Empty/.test($('.nothing').textContent) && !$('#empty'), 'then it is empty, and there is nothing to empty', [did, $('.nothing').textContent]);
	// From a folder that is called `Own (2)` in the bin only: the page says where it really was
	thrown = [['f', 'Photos/Own (2)/a.txt', T0, 5, null, 'Photos/Own/a.txt'], ['d', 'Large/Trip (2)', T0 - 9, 5, 'dad', 'Large/Trip']]; await loadFiles(); await wait(50);
	ok(names().join() === 'a.txt,Trip' && F.rows[0][6] === 'Photos/Own' && F.rows[1][6] === 'Large', 'its real place and name', F.rows);
	did.length = 0; press('a.txt'); await menu('a.txt', 'Put back'); await wait(200); ok(did[0] === 'back thing=Photos%2FOwn%20(2)%2Fa.txt' && /a\.txt is back in Photos\/Own\./.test($('#toasts').textContent), 'it is found by its place in the bin, and the page names the one where it is now', [did[0], $('#toasts').textContent]);
	// The list is read again after each deletion, and the old rows can still be deleted meanwhile: with their own time, not with none
	thrown = [['f', 'Large/one', T0, 5], ['f', 'Large/two', T0, 5], ['f', 'Large/three', T0, 5]]; clockOf = '1000-5'; await loadFiles(); did.length = 0; slow = 600; clockOf = '2000-5'; const reads = loadFiles(); await wait(100);
	press('two'); key('Delete'); await wait(50); by('Delete').click(); await wait(50); ok(did.some(d => d === 'gone seen=1000-5 thing=Large%2Ftwo'), 'an old row goes with the time of its own list', did); await reads; slow = 0; await wait(900); clockOf = '1234-5';
	// The new list comes while the menu of an old row is open
	thrown = [['f', 'Large/one', T0, 5]]; clockOf = '3000-5'; await loadFiles(); await menu('one'); clockOf = '4000-5'; did.length = 0; await loadFiles(); by('Delete')?.click(); await wait(100); if ($('dialog')) { by('Delete').click(); await wait(100); ok(did.some(d => d === 'gone seen=3000-5 thing=Large%2Fone'), 'an old menu goes with the time of its own list', did); } else ok(!did.some(d => d.startsWith('gone')), 'the menu is gone'); all('dialog').forEach(d => d.shut?.()); key('Escape'); clockOf = '1234-5'; await wait(100);
	thrown = Array.from({ length: 1000 }, (_, i) => ['f', 'Photos/x/' + i + '.jpg', T0 - i, 5]); many = 100000; await loadFiles(); await wait(100);
	if (!phone) ok(/The newest 1,000 of 100,000/.test($('.sum').textContent), 'of very many only the newest', $('.sum').textContent);
	sent.length = 0; by('Empty').click(); await wait(50); ok(/All deleted files will be gone for good/.test($('dialog').textContent), 'emptying asks'); by('Empty it').click(); await wait(200); ok(sent.join() === 'bin empty' && !$('dialog'), 'all of them', sent); many = 0;
	await go('folders/Photos'); await wait(200);

	// Own rules
	sent.length = 0; press('2026'); await menu('2026', 'Who can use it');
	const [dad] = all('dialog .pick'); ok(all('dialog .pick').every(p => p.disabled) && dad.value === 'read' && /Else the same as Photos/.test($('dialog').textContent), 'without own rules one sees those from above');
	$('dialog [role=switch]').click(); ok(!dad.disabled && dad.value === 'read' && /count at once/.test($('dialog').textContent), 'own rules begin with what counts now'); dad.click(); await wait(50); key('Home'); key('Enter'); by('Save').click(); await wait(200);
	ok(sent.join() === 'folder access Photos 2026 dad=none robin=write', 'and are sent as a whole', sent);
	sent.length = 0; press('Private'); await menu('Private', 'Who can use it'); by('Save').click(); await wait(100); ok(!sent.length && !$('dialog'), 'nothing is sent if nothing was changed', sent);
	await menu('Private', 'Who can use it'); $('dialog [role=switch]').click(); ok(all('dialog .pick')[0].value === 'read', 'switched off, one sees what will count then'); by('Save').click(); await wait(200);
	ok(sent.join() === 'folder same Photos Private', 'the same as above again', sent);
	rights['Photos/2026'] = { own: true, from: '2026', access: { dad: 'none', robin: 'write' }, shut: {}, rules: { dad: 'none', robin: 'write' }, unknown: 0 };
	tree['Photos/2026'].unshift(['d', 'For dad', T0, 0, { own: true, from: '2026/For dad', access: { dad: 'none', robin: 'write' }, shut: { dad: '2026' }, rules: { dad: 'write', robin: 'write' }, unknown: 0 }], ['d', 'Old', T0, 0, { own: true, from: '2026/Old', access: { dad: 'none', robin: 'none' }, shut: {}, rules: { dad: 'none', robin: 'none' }, unknown: 2 }], ['d', 'Plain', T0, 0]);
	sent.length = 0; await go('folders/Photos/2026'); await wait(200);
	if (!small) { press('Plain'); await wait(50); ok(/Same as 2026/.test($('.side').textContent) && !/Same/.test(at('Plain').textContent) && /Nobody/.test(at('Old').textContent), 'the panel says whose rules count, the list only what is different', [$('.side').textContent, at('Old').textContent]); }
	press('For dad'); await menu('For dad', 'Who can use it');
	ok(/No access, because 2026 is closed\. Here:Can change/.test($('dialog').textContent), 'closed above is closed below. The window says why, and what is stored here', $('dialog').textContent);
	all('dialog .pick')[1].set('read'); by('Save').click(); await wait(200); ok(sent.join() === 'folder access Photos 2026/For dad dad=write robin=read', 'what is stored for dad stays', sent);
	press('Old'); await menu('Old', 'Who can use it'); ok(/Nobody\. Choose again who may use it/.test($('dialog').textContent), 'rules for people who are gone'); key('Escape'); await wait(50);
	press('Plain'); await menu('Plain', 'Who can use it'); ok(/No access, because 2026 is closed\.No access/.test($('dialog').textContent), 'also without rules of its own', $('dialog').textContent); key('Escape'); await wait(50);
	nas.state.conf.can_rules = false; nas.live.rev += 'x'; await wait(2500); press('Plain'); await menu('Plain'); ok(!by('Who can use it') && !/Same as/.test($('.side').textContent), 'a system without such rules does not offer them'); key('Escape');
	nas.state.conf.can_rules = true; nas.live.rev += 'x'; await wait(2500); await go('folders/Photos'); await wait(200);

	// Uploads
	const sends = [];
	window.XMLHttpRequest = class { upload = {}; h = {}; open(m, u) { this.u = u; } setRequestHeader(k, v) { this.h[k] = v; } abort() { this.gone = true; this.onabort(); }
		send(f) { sends.push([this.u, this.h['X-Feather-File'], this.h['X-Feather-Token'], f.size].join(' ')); setTimeout(() => { if (this.gone) return; this.upload.onprogress({ loaded: f.size / 2 }); setTimeout(() => { if (this.gone) return; this.responseText = JSON.stringify({ ok: true, name: 'n' }); this.onload(); }, 600); }, 10); } };
	const file = (name, size) => ({ dir: F.path, name, file: new File([new Uint8Array(size)], name, { lastModified: 1798000000000 }) });
	taken = ['b.jpg'];
	upload([file('new & é.txt', 10), file('b.jpg', 20)]); await wait(100);
	ok($('dialog') && /already b\.jpg/.test($('dialog').textContent) && !sends.length, 'a name that is taken is asked about before anything is sent');
	by('Keep both').click(); await wait(700);
	ok(/50 %|%/.test($('#toasts').textContent) && /of 2/.test($('#toasts').textContent), 'progress', $('#toasts').textContent); await wait(1500);
	ok(sends.join('|') === '/api/put path=Photos/new%20%26%20%C3%A9.txt&how=new&time=1798000000 t 10|/api/put path=Photos/b.jpg&how=both&time=1798000000 t 20', 'one after the other, with the time of the file', sends);
	taken = []; sends.length = 0; upload([file('x', 5), file('y', 5)]); await wait(550); by('Cancel').click(); await wait(200);
	ok(sends.length === 1 && /Stopped/.test($('#toasts').textContent), 'Cancel stops the rest as well', sends); all('#toasts button').forEach(b => b.click());

	// Dropped files. Safari can say that a file is one and then not read it that way
	sends.length = 0; dropped({ items: [{ kind: 'string' }, { kind: 'file', webkitGetAsEntry: () => ({ isFile: true, file: (_, j) => j() }), getAsFile: () => new File(['abc'], 'dropped.txt', { lastModified: 1798000000000 }) }] }); await wait(1000);
	ok(sends.join() === '/api/put path=Photos/dropped.txt&how=new&time=1798000000 t 3', 'a dropped file is taken as it is', sends);
	// They can be let go anywhere on the page, or on a folder in the list. It only shows while something is dragged
	const data = () => { const d = new DataTransfer(); d.items.add(new File(['abc'], 'moved.txt', { lastModified: 1798000000000 })); return d; }, over = (el, what = 'dragover') => { const e = new DragEvent(what, { dataTransfer: data(), bubbles: true, cancelable: true }); el.dispatchEvent(e); return e; }, words = () => $('.lands').textContent;
	ok(!words() && !$('.files.drop') && !/Drag|Drop/.test($('.pane').innerText), 'no box that says where to drop'); over($('.top')); ok(words() === 'Drop to upload to Photos' && $('.files.drop') && $('.lands').checkVisibility(), 'anywhere on the page: the list takes it', words()); over(at('2026').querySelector('b')); ok(words() === 'Drop to upload to 2026' && at('2026').matches('.into') && all('.into').length === 1, 'a folder in the list lights up', words()); over(at('b.jpg')); ok(words() === 'Drop to upload to Photos' && !$('.into'), 'a file does not', words());
	await wait(900); ok(!words() && !$('.files.drop'), 'when the mouse has left the window it is gone'); sends.length = 0; over(at('2026').querySelector('b')); over(at('2026').querySelector('b'), 'drop'); await wait(1000); ok(sends.join() === '/api/put path=Photos/2026/moved.txt&how=new&time=1798000000 t 3' && !$('.into') && !words(), 'and the folder gets it', sends); sends.length = 0; over($('.side') || $('.top'), 'drop'); await wait(1000); ok(sends.join() === '/api/put path=Photos/moved.txt&how=new&time=1798000000 t 3', 'let go beside the list, it goes into the folder that is open', sends);
	await go('folders'); await wait(200); sends.length = 0; over($('.top')); ok(!words(), 'in the first list only a folder takes something'); over($('.top'), 'drop'); await wait(300); ok(!sends.length, 'and nothing gets lost anywhere', sends); over(at('Photos').querySelector('b')); ok(words() === 'Drop to upload to Photos', 'the shared folder', words()); over(at('Photos').querySelector('b'), 'drop'); await wait(1000); ok(sends.join() === '/api/put path=Photos/moved.txt&how=new&time=1798000000 t 3', 'gets it too', sends); all('#toasts button').forEach(b => b.click()); await go('folders/Photos'); await wait(300);

	// A list that is read again while somebody goes on
	press('b.jpg'); slow = 400; loadFiles(['a9.jpg']); await wait(100); press('2026'); await wait(600);
	ok(picked() === '2026', 'what is selected while the list is on its way stays selected', picked()); loadFiles(['a9.jpg']); await wait(600); ok(picked() === 'a9.jpg', 'else what is new gets selected', picked()); slow = 0, clockOf = '1234-5';

	// Only looking
	can = 'read'; await go('folders'); await go('folders/Photos/2026'); await wait(200);
	ok(!$('#upload') && !$('#new'), 'without the right to change there are no buttons for it'); press('one.txt'); key('Delete'); await wait(50); ok(at('one.txt') && !$('dialog'), 'and Del does nothing'); can = 'write';

	// Strange names are only text
	await go('folders/Photos/2026/odd'); await wait(200);
	ok(names().length === 6 && names().includes('<b>bold</b>') && !$('.list b b') && names().includes('two␊lines') && names().includes('x�gpj.exe'), 'strange names are only text', names());
	press('caf�'); did.length = 0; key('Enter'); await wait(100); ok(did[0] === 'get Photos/2026/odd name=caf%e9', 'and the right file is asked for', did);
	press('��'); key('Enter'); await wait(200); ok(did.includes('list Photos/2026/odd/\udcff\udcc3'), 'also as a folder', did);

	// 100,000 files
	const t0 = performance.now(); await go('folders/Large'); for (let i = 0; i < 100 && F.wait; i++) await wait(100);
	ok(F.rows.length === 100000 && all('*').length < 900, 'a folder with 100,000 files: only what one can see is on the page', [F.rows.length, all('*').length]);
	key('End'); await wait(100); ok(names().includes('IMG_99999.jpg') && inWindow(at('IMG_99999.jpg')), 'End goes to the last one'); key('Home'); await wait(100); ok(names()[0] === 'IMG_0.jpg', 'Home to the first one');
	F.pick = new Set(F.rows.map(r => r[1])); const t1 = Date.now(); await loadFiles(); ok(F.pick.size === 100000 && Date.now() - t1 < 3000, 'read again with everything selected', Date.now() - t1);
	const t2 = Date.now(); key('Delete'); ok(!F.rows.length && Date.now() - t2 < 3000, 'and everything deleted, without a long wait', Date.now() - t2); await wait(500);
	key('Backspace'); await wait(100); ok(location.hash === '#folders' && picked() === 'Large', 'Backspace goes up, and the folder one comes from is selected', [location.hash, picked()]);
	if (phone) { press('Photos', { touch: true }); await wait(300); ok($('h1').textContent === 'Photos', 'one tap opens a folder on a phone'); await menu('b.jpg', 'Properties'); ok($('dialog') && /Picture/.test($('dialog').textContent), 'and its menu has the properties of a file'); key('Escape'); }
	const W = document.documentElement, printed = $('#log').hidden; $('#log').hidden = true; ok(W.scrollWidth <= W.clientWidth && W.scrollHeight <= innerHeight + 1, 'the list scrolls, the page does not', [W.scrollWidth, W.scrollHeight, innerHeight]); $('#log').hidden = printed;
	await go('folders/Gone'); await wait(200); ok(/not there any more/.test($('main').innerText), 'a folder that is gone says so');
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
