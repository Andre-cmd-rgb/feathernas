// The window for Tailscale in the Settings, its row there and what Home says about it. The NAS is made up here. What it does is tested in
// featherd/src/tailscale.rs (what may be shown) and featherd/src/auth.rs (who is let in)
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const LINK = 'https://login.tailscale.com/a/1de0de0de0de0', NAME = 'nas.tail1234.ts.net', CONSOLE = 'https://login.tailscale.com/admin/machines';
	const OFF = { on: false, state: '', text: '', url: '', name: '', account: '', expires: 0, online: false, server: '', says: 'Off', worry: '', here: '', home: '', address: '' };
	const ON = { ...OFF, on: true, state: 'connected', address: '100.100.1.2', name: NAME, account: 'you@example.com', expires: 1813662000, online: true, says: 'Connected' };
	const LOGIN = { ...OFF, on: true, state: 'login', url: LINK, says: 'Sign in' };
	const is = async (t, n = nas) => { n.live.tailscale = t; await (n === nas ? poll() : wait(2600)); await wait(30); };
	const d = () => all('dialog').pop(), text = () => d()?.innerText.replace(/\s+/g, ' ') || '', said = () => $('#toasts').textContent, foot = () => [...d().querySelectorAll('.foot .btn')].map(b => b.textContent).join();
	const row = () => $('#tailscale')?.querySelector('.value').textContent, open = async () => { $('#tailscale').click(); await wait(200); await still(); }, press = async (t, ms = 200) => { by(t).click(); await wait(ms); };
	const shown = () => [...d().querySelectorAll('.addr code')].map(c => c.textContent).join(' '), swept = () => all('#toasts .toast').forEach(t => t.remove());
	nas.live.arrays[0].work = null;
	await wait(2500);

	await one('the row', async () => {
		await go('settings'); ok(!$('#tailscale'), 'a system without it has no row');
		nas.state.conf.can_tailscale = true; nas.live.rev = 't1'; await poll(); await wait(50); ok(row() === 'Off', 'it is off, also if the NAS says nothing about it', row());
		for (const says of ['Loading', 'Sign in', 'Connected', 'Needs attention', 'Off']) { await is({ ...ON, says }); ok(row() === says, 'the row: ' + says, row()); }
		await is(OFF);
	});
	await one('silent', async () => {
		ok(!asked.includes('tailscale'), 'nobody has loaded its script yet');
		nas.tailscale = 0; await open(); ok(!d() && /does not answer/.test(said()), 'without an answer for the script it says so', said()); nas.tailscale = 404; await open(); ok(!d() && /before an update/.test(said()), 'or that the page is too old', said());
		nas.tailscale = 200; swept();
	});
	await one('off', async () => {
		await open(); ok(d().querySelector('h2').textContent === 'Tailscale' && /from anywhere/.test(text()) && foot() === 'Cancel,Switch on', 'off: what it is for, and a button', text());
		ok(/sees which devices you have and their addresses, never your files/.test(text()) && /not made by Tailscale/.test(text()), 'and who sees what');
		ok(!/Tailscale is off|Connected/.test(text()) && !d().querySelector('[role=status]').checkVisibility(), 'nothing empty above it'); ok(inWindow(d()) && d().scrollWidth <= d().clientWidth, 'the window fits');
		key('Escape'); $('#tailscale').click(); await wait(300); ok(lens, 'closed and opened again at once: it still goes on by itself'); key('Escape'); await wait(50); ok(!d() && document.activeElement === $('#tailscale'), 'Escape closes it, and the row has the focus again', document.activeElement.id); ok(!lens, 'and nothing of it goes on'); await poll(); ok(!d(), 'and it stays closed');
		await open(); sent.length = 0; nas.says = () => ({ ok: false, text: 'The disks are not ready yet.' }); await press('Switch on'); ok(d().querySelector('.error').textContent === 'The disks are not ready yet.' && foot() === 'Cancel,Switch on', 'what the NAS says against it', text());
		nas.says = () => ({ ok: true, text: '' }); await press('Switch on'); ok(sent.join() === 'tailscale on,tailscale on' && /Tailscale is starting/.test(text()) && !d().querySelector('.error').textContent && foot() === 'Switch off,Close', 'switched on: it begins at once', [sent, text()]);
	});
	await one('on the way', async () => {
		for (const [state, title, more] of [['loading', 'Tailscale is being loaded', /from the internet/], ['waiting', 'Tailscale is waiting', /goes on by itself/], ['starting', 'Tailscale is starting', /./]]) {
			await is({ ...OFF, on: true, state, says: 'Loading' }); ok(d().querySelector('[role=status]').textContent === title && more.test(text()) && d().querySelector('[role=progressbar]') && foot() === 'Switch off,Close' && d().contains(document.activeElement), state + ' by itself, and the focus stays inside', text());
		}
		await is({ ...OFF, on: true, state: 'waiting', text: 'Tailscale waits for the disks.', says: 'Loading' }); ok(/waits for the disks\./.test(text()), 'what the NAS says about it is there'); await is({ ...LOGIN, url: '' }); ok(/comes in a moment/.test(text()) && !d().querySelector('a'), 'there is no link yet');
	});
	await one('the link', async () => {
		await is(LOGIN); const a = by('Open the link and sign in');
		ok(a.href === LINK && a.target === '_blank' && a.relList.contains('noopener') && a.relList.contains('noreferrer'), 'the link opens a new tab, which hears nothing about this one', a.outerHTML); ok(shown() === LINK && by('Copy ' + LINK), 'and one can copy it, for the phone', shown());
		const code = d().querySelector('.addr code'); ok(code.scrollWidth <= code.clientWidth + 1 && getComputedStyle(code).whiteSpace === 'normal', 'all of it can be read'); ok(/So do not give it to anybody/.test(text()), 'what somebody else could do with it');
		a.focus(); await is({ ...LOGIN }); ok(a.isConnected && document.activeElement === a, 'nothing is drawn again while nothing has changed'); await is({ ...LOGIN, url: LINK + '9' }); ok(!a.isConnected && by('Open the link and sign in').href === LINK + '9' && document.activeElement === by('Open the link and sign in'), 'another link takes its place, and the focus stays', document.activeElement.outerHTML.slice(0, 80));
		sent.length = 0; await press('New link'); ok(sent.join() === 'tailscale login', 'one can ask for a new one', sent);
		// The NAS has looked at it already. Here it is only the last thing in between
		for (const url of ['javascript:alert(1)', 'data:text/html,x', '//evil.example']) { await is({ ...LOGIN, url }); ok(!d().querySelector('a'), 'no button for ' + url); }
		$('#tail-close').focus(); await is({ ...OFF, on: true, state: 'approval', says: 'Needs attention' }); ok(/has to allow each new device/.test(text()) && by('Open the admin console').href === CONSOLE && foot() === 'Sign out,Switch off,Close', 'somebody has to allow it', text()); ok(document.activeElement === $('#tail-close'), 'the focus stays at its button', document.activeElement.outerHTML.slice(0, 80));
		by('Open the admin console').focus(); await is({ ...OFF, on: true, state: 'approval', server: 'https://vpn.example.com', says: 'Needs attention' }); ok(!d().querySelector('a') && document.activeElement === d().querySelector('h2'), 'another server has no such page. The focus goes to the top, not out of the window', document.activeElement.outerHTML.slice(0, 80));
	});
	await one('connected', async () => {
		await is(ON); ok(shown() === 'http://' + NAME + '/ \\\\' + NAME + '\\ smb://' + NAME + '/' && all('dialog .way h2').map(h => h.textContent).join() === 'This page,Windows,Mac and phone', 'connected: where everything is', shown());
		ok(/Account you@example\.com Address 100\.100\.1\.2 Key Ends on \d+ June 2027/.test(text()) && /admin console/.test(text()) && foot() === 'Sign out,Switch off,Done', 'whose it is, and how long', text()); ok(inWindow(d()) && d().scrollWidth <= d().clientWidth && inWindow(by('Done')), 'the window fits');
		await is({ ...ON, name: '' }); ok(shown() === 'http://100.100.1.2/ \\\\100.100.1.2\\ smb://100.100.1.2/', 'without a name it is the number', shown()); await is({ ...ON, account: '<b>x</b>' }); ok(/Account <b>x<\/b>/.test(text()), 'the account is only text', text());
		await is({ ...ON, expires: 0 }); ok(/Key Does not end/.test(text()) && !by('Renew'), 'a key that never ends', text()); await is({ ...ON, online: false }); ok(/server does not answer/.test(text()), 'the server is away', text()); await is({ ...ON, server: 'https://vpn.example.com' }); ok(/Server https:\/\/vpn\.example\.com/.test(text()) && !by('Open the admin console') && !/switch off key expiry/.test(text()), 'another server than Tailscale’s own', text());
	});
	await one('the key', async () => {
		const worry = 'The key of the NAS for Tailscale ends in 5 days. Renew it, or nobody reaches the NAS from outside after that.', soon = { ...ON, worry, says: 'Needs attention' };
		await is(soon); ok(text().includes(worry), 'it ends soon', text()); sent.length = 0; await press('Renew'); ok(sent.join() === 'tailscale login' && /comes in a moment/.test(text()) && !by('Renew'), 'a new key needs a link', text());
		await is({ ...soon, url: LINK }); ok(by('Open the link and sign in').href === LINK && shown().startsWith(LINK), 'there it is, and the addresses stay', shown()); await is(ON); ok(!d().querySelector('a[href="' + LINK + '"]') && !text().includes(worry) && by('Renew'), 'done', text());
		await is({ ...ON, state: 'expired', online: false, worry: 'The key of the NAS for Tailscale has ended.', says: 'Needs attention' }); ok(/The key has ended/.test(text()) && !shown() && foot() === 'Sign out,Switch off,Close', 'it has ended', text()); sent.length = 0; await press('Renew'); ok(sent.join() === 'tailscale login', 'and can be renewed', sent);
		await is({ ...ON, state: 'expired', url: LINK, says: 'Needs attention' }); ok(by('Open the link and sign in').href === LINK, 'with a link as well');
	});
	await one('failed', async () => {
		const t = 'The NAS could not load its program from the internet. It tries again in 10 minutes.', worry = 'Tailscale does not work. ' + t;
		await is({ ...OFF, on: true, state: 'failed', text: t, worry, says: 'Needs attention' }); ok(text().includes('Tailscale does not work ' + t) && foot() === 'Sign out,Switch off,Close', 'what does not work, in the words of the NAS', text()); await press('Close'); ok(!d(), 'closed');
		await go('home'); await wait(100); const top = () => $('main').innerText.replace(/\s+/g, ' '); ok(top().includes(t), 'Home says it too', top().slice(0, 200)); by('Settings', $('main')).click(); await wait(200); ok(location.hash === '#settings', 'and leads there', location.hash);
		await go('home'); await is(ON); ok(!/Tailscale/.test(top()), 'nothing to worry about, nothing to say', top().slice(0, 200)); await go('settings');
	});
	await one('switch off', async () => {
		await open(); sent.length = 0; await press('Switch off'); ok(all('dialog').length === 2 && /Switch off Tailscale\?/.test(text()) && /same device/.test(text()) && !/right now/.test(text()) && !sent.length, 'it asks first', text()); key('Escape'); await wait(50); ok(all('dialog').length === 1 && !sent.length, 'and can be left');
		nas.says = () => ({ ok: false, text: 'The NAS is busy.' }); await press('Switch off'); await press('Switch off'); ok(/The NAS is busy\./.test(text()) && all('dialog').length === 2, 'what the NAS says against it', text()); nas.says = () => { nas.live.tailscale = OFF; return { ok: true, text: '' }; };
		await press('Switch off', 400); ok(!d() && row() === 'Off' && /Tailscale is off/.test(said()) && sent.join() === 'tailscale off,tailscale off', 'off', [sent, row(), said()]); swept();
		await is(ON); await open(); sent.length = 0; await press('Sign out'); ok(/leaves your Tailscale network/.test(text()), 'to sign out is another thing', text()); await press('Sign out', 400); ok(!d() && sent.join() === 'tailscale out' && row() === 'Off', 'signed out', sent);
		nas.says = () => ({ ok: true, text: '' }); await open(); by('Switch on').focus(); ok(foot() === 'Cancel,Switch on', 'and it can begin again', foot()); key('Escape'); await wait(50);
	});
	// The frames have their own sizes, so once is enough
	if (innerWidth > 1000 && innerWidth < 1700) {
		const frame = async (size, how) => { const f = await framed(size, how); f.W.document.body.append(...['tailscale-js', 'tailscale-css'].map(id => f.W.document.importNode(document.getElementById(id), true))); f.nas.state.conf.can_tailscale = true; f.nas.live.rev = 'tail'; return f; };
		const FAR = { ...ON, here: NAME, home: '192.168.1.20' };
		// Somebody who has come through it. The answer comes, or is lost with the connection, or the NAS answers and says no
		await Promise.all([['answered', f => ({ ok: true, text: '' })], ['lost', f => { f.nas.away = true; throw new TypeError('Failed to fetch'); }], ['silent', f => { f.nas.silent = true; return new Promise(() => {}); }], ['refused', () => ({ ok: false, text: 'The NAS is busy.' })]].map(async ([name, says]) => {
			const f = await frame([1000, 800]), { W } = f, $$ = q => [...W.document.querySelectorAll(q)], last = () => $$('dialog').pop();
			try {
				await is(FAR, f.nas); await f.open('settings'); ok(f.run("windows('Photos') + ' ' + mac('Photos')") === '\\\\' + NAME + '\\Photos smb://' + NAME + '/Photos', name + ': the addresses of folders work from there', f.run("windows('Photos') + ' ' + mac('Photos')"));
				$$('#tailscale')[0].click(); await wait(300); W.document.getElementById('tail-off').click(); await wait(200); ok(/connected through Tailscale right now/.test(last().innerText) && last().innerText.includes('http://192.168.1.20/'), name + ': it says before that this page ends, and where it is at home', last().innerText);
				f.nas.says = () => says(f); last().querySelector('[type=submit]').click(); await wait(name === 'silent' ? 14000 : name === 'lost' ? 3000 : 600); const page = W.document.body.innerText;
				if (name === 'refused') { ok(/The NAS is busy/.test(last()?.innerText), name + ': nothing has ended', page); const n = W.T.asked.length; await wait(2600); ok(W.T.asked.length > n, name + ': and the page goes on'); }
				else { ok(!last() && /Tailscale is off/.test(page) && $$('a[href="http://192.168.1.20/"]').length === 1, name + ': then it leads to the one at home', page); const n = W.T.asked.length; await wait(2600); ok(W.T.asked.length === n, name + ': and asks for nothing any more', W.T.asked.slice(n)); }
			} catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); }
			f.end(name);
		}));
		await Promise.all([[320, true], [390, false], [768, true], [1280, false]].map(async ([w, dark]) => {
			const f = await frame([w, 800], { dark, look: dark ? 'sunset' : LOOKS.at(-1) }), { W, open } = f, name = w + ' wide' + (dark ? ', dark: ' : ': '), $$ = q => W.document.querySelector(q);
			try {
				await is(OFF, f.nas); await open('settings'); $$('#tailscale').click(); await wait(400);
				const inside = el => { const r = el.getBoundingClientRect(); return r.left > -1 && r.right < w + 1 && r.width > 0 && r.bottom < 801; };
				for (const [what, t] of [['off', OFF], ['loading', { ...OFF, on: true, state: 'loading' }], ['the link', LOGIN], ['approval', { ...LOGIN, url: '', state: 'approval' }], ['connected', { ...ON, name: 'a-rather-long-name-for-a-nas.tail1234.ts.net', account: 'somebody.with.a.long.name@example.com' }], ['soon', { ...ON, url: LINK + 'f'.repeat(60), worry: 'The key ends in 5 days.' }], ['expired', { ...ON, state: 'expired' }], ['failed', { ...OFF, on: true, state: 'failed', text: 'The NAS has no internet.' }]]) {
					await is(t, f.nas); await still(W); const d = $$('dialog'), body = d.querySelector('.body'), buttons = [...d.querySelectorAll('.foot .btn')];
					ok(inside(d) && d.scrollWidth <= d.clientWidth && body.scrollWidth <= body.clientWidth && buttons.every(inside), name + what + ' fits', [d.scrollWidth, d.clientWidth, body.scrollWidth, body.clientWidth, buttons.map(b => b.getBoundingClientRect().right)]);
					const loose = [...d.querySelectorAll('button,a')].filter(b => !(b.getAttribute('aria-label') || b.textContent).trim()); ok(!loose.length && d.getAttribute('aria-labelledby'), name + what + ': everything has a name', loose.map(b => b.outerHTML));
				}
			} catch (e) { log.push('FAILED   ' + name + e.stack); }
			f.end(name);
		}));
	}
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
