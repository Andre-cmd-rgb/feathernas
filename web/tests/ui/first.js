// The first setup and the people, with everything that somebody at home gets wrong. A NAS that keeps accounts and folders like the real one
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const wrong = () => all('.error').map(e => e.innerText).filter(Boolean).join(' / ');
	const h1 = () => ($('dialog h2') || $('h1')).textContent, clear = () => all('#toasts .toast').forEach(t => t.remove());
	const input = (label, n = -1) => all('.field').filter(f => f.querySelector('label').textContent === label).at(n).querySelector('input');
	const conf = nas.state.conf, claims = [];
	let button = 'waiting', owned = false;
	const made = {};   // name: password
	nas.says = a => {
		const [, what, name, ...rest] = a.split(' '), secret = sent.at(-1).split(' | ')[1];
		if (a.startsWith('user add')) {
			if (conf.users.includes(name)) return { ok: false, text: 'There is already a person with that name.' };
			conf.users.push(name); made[name] = secret;
		}
		if (a.startsWith('user passwd')) made[name] = secret;
		if (a.startsWith('share add') && name === 'con') return { ok: false, text: 'That name is reserved. Choose another folder name.' };
		if (a.startsWith('share add') && conf.shares.some(f => f.name === name)) return { ok: false, text: 'There is already a folder with that name.' };
		if (a.startsWith('share access')) conf.shares.find(f => f.name === name).access = Object.fromEntries(rest.map(x => x.split('=')));
		if (/^share (add|access)/.test(a) && rest.some(x => !conf.users.includes(x.split('=')[0]))) return { ok: false, text: 'Somebody does not exist any more.' };
		if (a.startsWith('share add')) conf.shares.push({ name, editable: true, access: Object.fromEntries(rest.map(x => x.split('='))) });
		return { ok: true, text: '' };
	};
	const real = window.fetch;
	window.fetch = async (url, o) => {
		const json = j => ({ status: 200, ok: true, json: async () => j });
		if (url === '/api/button') return owned ? json({ ok: false, text: 'This NAS already has an owner. Sign in.' }) : json({ ok: true, id: 'me', button });
		// An answer that is slow says what was so when it was asked
		if (url === '/api/hello' && nas.claiming) { const then = { ...nas.hello }; await wait(nas.slow); return json(then); }
		if (url !== '/api/claim') {
			const a = await real(url, o);
			// The NAS has done it, but nobody hears of it
			if (nas.lose && url === '/api/do') { const j = await a.json(); if (sent.at(-1).startsWith(nas.lose)) { nas.lose = ''; throw new TypeError('Failed to fetch'); } return json(j); }
			return a;
		}
		const f = Object.fromEntries(new URLSearchParams(o.body));
		claims.push(f);
		if (nas.lose === 'claim') { nas.lose = ''; throw new TypeError('Failed to fetch'); }
		if (nas.lose === 'answer') { nas.lose = ''; owned = true; Object.assign(nas.hello, { phase: 'setup' }); throw new TypeError('Failed to fetch'); }
		// As the real one: the owner is known at once, and the answer comes when the settings are stored
		if (nas.claiming) { owned = true; Object.assign(nas.hello, { phase: 'setup' }); await wait(nas.claiming); Object.assign(nas.hello, { user: 'robin', token: 't' }); return json({ ...nas.hello }); }
		if (f.code) return json({ ok: false, text: 'That setup code is not right.' });
		Object.assign(nas.hello, { phase: 'setup', user: 'robin', token: 't' });
		return json({ ...nas.hello });
	};
	// A page has this step only once. Here the one before has to stop listening first
	const first = async () => { step = 9; await wait(2100); Object.assign(nas.hello, { phase: 'claim', user: null, token: null }); Object.assign(conf, { ready: false, shares: [], users: ['robin'] }); nas.state.scan.data = 'none'; button = 'waiting'; owned = false; claims.length = 0; draft.reach = 0; await start(); await wait(100); };
	const login = async (name, secret) => { type(input('Name'), name); type(input('Password'), secret); by('Next').click(); await wait(100); };

	await one('names', async () => {
		await first();
		for (const n of ['', 'Robin', '1a', 'ro bin', 'röbin', 'root', 'guest', 'feather-files']) {
			await login(n, 'long-enough');
			ok(h1() === 'Create your login' && wrong(), 'the name "' + n + '" is refused before anybody walks to the NAS', [h1(), wrong()]);
		}
		await login('robin', 'пароль-пароль-пароль-пароль-пароль-'); ok(/Too long/.test(wrong()), 'a password that the NAS cannot store is refused here', wrong());
		const long = 'x'.repeat(80), pw = input('Password'); ok(!pw.hasAttribute('maxlength'), 'the browser cuts nothing off without a word');
		await login('robin', long); ok(/Too long/.test(wrong()) && input('Password').value === long, 'a very long one as well', wrong());
		await login('robin', '😀😀😀😀😀'); ok(/Too short/.test(wrong()), 'five signs are not ten', wrong());
	});
	await one('button', async () => {
		await first(); await login('robin', 'long-enough'); ok(h1() === 'Press the button on the NAS', 'then the button', h1());
		by('Use a setup code instead').click(); ok(/log in by SSH\. Run there: feather-ctl admin code/.test($('main').innerText), 'where the setup code is from, and for whom', $('main').innerText); type(input('Setup code'), 'abcd-efgh-jkmn-pqrs'); by('Go on').click(); await wait(200); ok(/not right/.test(wrong()), 'a wrong setup code', wrong());
		button = 'yours'; await wait(2600); ok(h1() === 'Name your NAS' && claims.at(-1).code === '', 'the button counts, whatever stands in the field for the code', [h1(), claims]);
	});
	await one('lost claim', async () => {
		await first(); await login('robin', 'long-enough'); nas.lose = 'claim'; button = 'yours'; await wait(5200);
		ok(h1() === 'Name your NAS' && claims.length === 2, 'a claim that got lost is tried again', [h1(), claims.length, wrong()]);
		await first(); await login('robin', 'long-enough'); nas.lose = 'answer'; button = 'yours'; await wait(5200);
		ok(/has an owner now\. Sign in/.test($('main').innerText) && by('Sign in'), 'if only the answer got lost, the page says what to do', $('main').innerText);
	});
	await one('slow claim', async () => {
		// Also if a question was on its way already when the claim began, or its answer comes after that of the claim
		for (const [takes, before, slow] of [[4700, 0, 0], [1950, 0, 300], [700, 1850, 400]]) {
			await first(); await login('robin', 'long-enough'); by('Use a setup code instead').click(); type(input('Setup code'), 'abcd-efgh-jkmn-pqrs');
			await wait(before); nas.claiming = takes; nas.slow = slow; let strange = 0;
			by('Go on').click(); for (let i = 0; i < (takes + 1500) / 50; i++) { await wait(50); strange += /has an owner now/.test($('main').innerText); }
			nas.claiming = nas.slow = 0; ok(!strange && h1() === 'Name your NAS', 'whoever has just become the owner is not told that somebody else was faster (' + takes + ' ms)', [strange, h1()]);
		}
	});
	await one('two', async () => {
		await first(); await login('robin', 'long-enough'); owned = true; Object.assign(nas.hello, { phase: 'setup' }); await wait(2600);
		ok(/This NAS has an owner now/.test($('main').innerText) && by('Sign in'), 'somebody else was faster: the page says so and asks for the login', $('main').innerText);
	});

	await one('folder', async () => {
		Object.assign(nas.hello, { phase: 'setup', user: 'robin', token: 't' }); Object.assign(conf, { ready: false, shares: [], users: ['robin'] }); nas.state.scan.data = 'ok';
		await start(); await wait(200); ok(h1() === 'Make your first folder', 'the first folder', h1());
		const person = async (n, p) => { by('Add another person').click(); type(input('Name'), n); type(input('Password'), p); await wait(20); };
		const finish = async () => { by('Finish').click(); await wait(250); };
		await person('robin', 'robins-second'); await finish(); ok(/robin is there twice/.test(wrong()) && !made.robin, 'the owner a second time', wrong());
		type(input('Name'), 'anna'); await person('anna', 'annas-second'); await finish(); ok(/anna is there twice/.test(wrong()) && !made.anna, 'the same person twice', wrong());
		by('Leave out').click(); await wait(20); type(input('Password'), 'annas-password'); type(input('Folder name'), 'con'); await finish();
		ok(/reserved/.test(wrong()) && made.anna === 'annas-password', 'a folder that is refused', [wrong(), made]);
		// A password that is typed now would change nothing. So there is no field for it any more
		ok(!all('.person').length && by('Access for anna: Can change') && by('Access for robin: Can change'), 'who is added already stands in the list', $('main').innerText);
		by('Back').click(); await wait(100); by('Next').click(); await wait(100); ok(by('Access for anna: Can change'), 'also after going back', $('main').innerText);
		await start(); await wait(200); ok(by('Access for anna: Can change'), 'and after the page was loaded again', $('main').innerText);
		// Pressed while the NAS still works: this one is being added, the next one must not vanish for it
		await person('carl', 'carls-password'); await person('dora', 'doras-password'); type(input('Folder name'), 'con'); nas.slow = 300; by('Finish').click(); await wait(100);
		all('.person button').find(b => b.textContent === 'Leave out').click(); by('Add another person').click(); await wait(2500); nas.slow = 0;
		ok(made.carl && made.dora && !all('.person').length && by('Access for carl: Can change') && by('Access for dora: Can change'), 'Leave out while the NAS adds people loses nobody', [made, $('main').innerText]);
		// Never more than was chosen
		await person('kid', 'kids-password'); all('.person .pick').at(-1).set('none'); await finish(); ok(by('Access for kid: No access'), 'somebody without access, and a folder that is refused', $('main').innerText);
		by('Back').click(); await wait(100); by('Next').click(); await wait(100); ok(by('Access for kid: No access') && by('Access for anna: Can change'), 'No access stays after going back', $('main').innerText);
		await start(); await wait(200); ok(by('Access for kid: No access') && by('Access for anna: Can change'), 'and after the page was loaded again', $('main').innerText);
		by('Access for carl: Can change').click(); await wait(50); all('[role=option]').find(x => /Can open/.test(x.textContent)).click(); await wait(50); await start(); await wait(200); ok(by('Access for carl: Can open'), 'also what was chosen in the list', $('main').innerText);
		const before = draft.may; draft.may = {}; await start(); await wait(200); ok(by('Access for robin: Can change') && by('Access for kid: No access') && by('Access for anna: No access'), 'if nobody knows what was chosen, only the owner gets something', $('main').innerText); draft.may = before; await start(); await wait(200);
		// The answer of the NAS gets lost
		await person('emil', 'emils-first'); nas.lose = 'user add emil'; type(input('Folder name'), 'con'); await finish(); ok(/does not answer/.test(wrong()) && all('.person').length === 1, 'no answer to a new person', wrong());
		type(input('Password'), 'emils-second'); await finish(); ok(made.emil === 'emils-second' && by('Access for emil: Can change') && /reserved/.test(wrong()), 'the next Finish goes on, with the password that is there now', [made.emil, wrong()]);
		await person('fritz', 'fritz-password'); nas.lose = 'user add fritz'; await finish(); by('Leave out').click(); await finish(); ok(by('Access for fritz: No access'), 'who is left out after a lost answer is in the list, without access', $('main').innerText);
		await person('ben', 'bens-password'); type(input('Folder name'), 'Family');
		// The owner has made it on another device, with other rights
		conf.shares.push({ name: 'Family', editable: true, access: { robin: 'write', ben: 'none' } }); await finish(); await finish();
		ok(/already a folder/.test(wrong()) && JSON.stringify(conf.shares[0].access) === '{"robin":"write","ben":"none"}' && h1() === 'Make your first folder', 'a folder that somebody else has made keeps its rights, however often Finish is pressed', [conf.shares, wrong(), h1()]); conf.shares.pop();
		conf.users = conf.users.filter(u => u !== 'dora'); nas.lose = 'share add Family'; await finish();
		ok(/does not answer/.test(wrong()) && !by('Access for dora: Can change') && by('Access for ben: Can change'), 'who was removed on another device leaves the list', [wrong(), $('main').innerText]);
		await finish();
		ok(JSON.stringify(conf.shares[0]?.access) === '{"robin":"write","anna":"write","carl":"read","kid":"none","emil":"write","fritz":"none","ben":"write"}' && h1() === 'Your NAS is ready', 'all of them get the folder', [conf.shares, h1(), wrong()]);
	});

	// The settings are lost, and the files are still there: nobody should think that they have to begin with a new folder
	await one('kept', async () => {
		const disks = nas.state.scan.disks; conf.shares = []; draft.may = {}; draft.folder = undefined; Object.assign(nas.state.scan, { data: 'none', disks: [{ ...disks[0], state: 'feather', detail: '0123abcd:4567cdef:89ab0123:cdef4567', files: true }] });
		await start(); await wait(200); by('Keep my files').click(); await wait(300); nas.live.job = { name: 'disks', state: 'done', text: '' }; nas.state.scan.data = 'ok'; await wait(2500);
		ok(h1() === 'Share your folders again' && /exactly the name that it had/.test($('main').innerText) && input('Folder name').value === '', 'who keeps the files is asked for the folders that were there', [h1(), $('main').innerText]);
		await start(); await wait(200); ok(h1() === 'Share your folders again', 'also after the page was loaded again', h1());
		nas.state.scan.data = 'none'; await start(); await wait(200); nas.state.scan.data = 'ok'; await start(); await wait(200);
		ok(h1() === 'Make your first folder' && input('Folder name').value === 'Photos', 'but not if other disks were set up after all', h1());
		nas.state.scan.disks = disks; nas.live.job = null; conf.shares = [{ name: 'Family', editable: true, access: { robin: 'write', anna: 'write', carl: 'read' } }];
	});

	await one('people', async () => {
		Object.assign(nas.hello, { phase: 'ready' }); conf.ready = true; draft.reach = 0; await start(); await go('people'); await wait(300);
		// In a small window the card of a person is a window, and opens anew to show what is new
		const looks = async () => { if (innerWidth < 1200) { if ($('dialog')) { key('Escape'); await wait(80); } document.getElementById('who robin').click(); await wait(80); } return !!$('#owner-looks')?.checkVisibility(); };
		ok(!await looks(), 'the owner has access to all folders: nothing is said about it');
		conf.shares[0].access.anna = 'none'; nas.live.rev += 'a'; await wait(2500); ok(!await looks(), 'nor if somebody else has none');
		conf.shares[0].access.robin = 'none'; nas.live.rev += 'b'; await wait(2500); ok(await looks() && /look into every folder/.test($('#owner-looks').innerText), 'the owner without access can still look, and the page says so');
		conf.shares[0].access.robin = 'read'; nas.live.rev += 'c'; await wait(2500); ok(!await looks(), 'and it goes away again');
		if ($('dialog')) { key('Escape'); await wait(80); } by('Add a person').click(); await wait(100); type(input('Name'), 'clara'); type(input('Password'), 'y'.repeat(70)); by('Add').click(); await wait(200);
		ok(/Too long/.test(wrong()) && !made.clara, 'a password from a password manager that is too long', wrong()); key('Escape'); await wait(50);
		// The session has ended, and nobody has noticed yet
		clear(); nas.out = true; allow('Family', 'anna', 'read'); await wait(400);
		ok($('input[type=password]') && !/does not answer/.test($('#toasts').textContent), 'a choice after the session has ended does not say that the NAS is silent', $('#toasts').textContent);
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
