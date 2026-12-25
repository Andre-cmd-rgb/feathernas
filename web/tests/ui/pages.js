// The frame, Settings and Disks: what they say in each state of the NAS, and that the keyboard gets everywhere
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const main = () => $('main').innerText, tray = side => all('.tray').find(t => t.querySelector('.lever').textContent.trim() === side), says = side => tray(side).innerText, lamp = e => e.className.split('is-')[1];
	const news = async (change = {}) => { Object.assign(nas.state, change); nas.live.rev += 'p'; await wait(2600); };
	const facts = root => Object.fromEntries([...root.querySelectorAll('dt')].filter(e => e.checkVisibility()).map(e => [e.textContent, e.nextSibling.textContent.replace(/\s/g, ' ')]));
	nas.state.left = 1; nas.live.arrays[0].work = null; Object.assign(nas.live.net, { rx: 5e9, tx: 9e9 }); nas.state.check = 1796097600;
	nas.ms = 9e7; nas.day = Array.from({ length: 1440 }, (_, i) => { const p = [0, 0, 0, 0, 50, 24 + (i > 700), i > 300 && i < 600 ? null : 22]; return [p, p]; }).flat();
	await wait(300); await start(); await wait(300);

	await one('frame', async () => {
		const you = $('.you'); you.focus(); you.click(); await wait(50); const items = () => all('.menu [role=menuitem]').map(e => e.textContent); ok(items().join() === 'Change password,Sign out' && document.activeElement.textContent === 'Change password', 'the menu of the person', items());
		key('ArrowDown'); ok(document.activeElement.textContent === 'Sign out', 'arrows move in it'); key('Escape'); await wait(80); ok(!$('.menu') && document.activeElement === you && !you.hasAttribute('aria-expanded'), 'Escape closes it and the keyboard is where it was', document.activeElement.className);
		you.click(); await wait(50); by('Change password').click(); await wait(80); ok(/Change your password/.test($('dialog')?.textContent), 'and it does what it says'); key('Escape'); await wait(80);
		ok(all('nav a').filter(a => a.getAttribute('aria-current')).map(a => a.textContent).join() === 'Home', 'one page is marked in the menu');
	});
	await one('settings', async () => {
		await go('settings'); const parts = all('.part > h2').map(e => e.textContent).join(); ok(parts === 'You,Look,Network,Updates,Power', 'the parts', parts);
		for (const [id, title] of [['passwd', 'Change your password'], ['name', 'Change the name'], ['address', 'Change the address']]) { $('#' + id).focus(); $('#' + id).click(); await wait(80); const was = $('dialog')?.textContent; key('Escape'); await wait(80); ok(was?.startsWith(title) && document.activeElement.id === id, 'the whole row opens: ' + title, [was?.slice(0, 40), document.activeElement.id]); }
		await wait(1200); const f = facts($('.device')); ok(phone || (f['Network cable'] === '1 Gbit/s' && f.Sent === '8 GB' && f.Temperature === '50 °C'), 'what is known about the NAS', f); ok(!/fine/.test($('.who').innerText) && $('.who .sr').textContent === 'Nothing needs your attention', 'nothing is said about it when nothing is wrong'); ok(all('.nas .slot:not(.hollow)').length === 2 && !$('.nas .is-bad'), 'the picture has both disks and no red light');
	});
	await one('copies', async () => {
		const says = async copies => { nas.live.copies = copies; await news(); await go('home'); await go('settings'); return by('Copies of the system')?.closest('.part').innerText.replace(/\s+/g, ' ') || all('.part').map(e => e.innerText).find(t => /Copies of the system/.test(t))?.replace(/\s+/g, ' ') || ''; };
		let t = await says(['1 good', '2 good', 'sda good', 'sdb good']); ok(/Stored 4 times: twice in the flash memory and on both disks\./.test(t), 'the system is stored four times', t);
		t = await says(['1 good', '2 damaged', 'sda good']); ok(/Stored twice: once in the flash memory and on one disk\./.test(t), 'only good ones count', t);
		t = await says(undefined); ok(t === '', 'nothing about it without the flash memory', t);
	});
	await one('disks', async () => {
		await go('disks'); await wait(1300); ok($('h1').textContent === 'Disks' && !$('.top p')?.textContent && !$('.tray.bad'), 'all is well, and nobody makes a speech about it', $('.top').innerText); ok(/Disk 1/.test(says('Left')) && /Healthy/.test(says('Left')) && /Disk 2/.test(says('Right')), 'disk 1 is the left one', [says('Left'), says('Right')]);
		ok(all('.tray .lamp, .lamps .lamp').every(e => lamp(e) === 'good') && all('.lamps .lamp').length === 2, 'all lights are green'); const f = facts(tray('Left')); ok(f['Bad spots'] === 'None' && f.Model, 'the facts', f);
		ok(/24 to 25 °C/.test(tray('Left').querySelector('svg[role=img]').getAttribute('aria-label')) && tray('Left').querySelectorAll('.plot path.s1:not(.area)').length === 1, 'a line for the last day', tray('Left').querySelector('svg[role=img]').getAttribute('aria-label')); ok(/24 to 25 °C in 24 hours/.test(says('Left')), 'and between what', says('Left')); ok(tray('Right').querySelectorAll('.plot path.s1:not(.area)').length === 2, 'with a hole where the disk slept');
		const m = facts(by('Compare now').closest('.card')); ok(m['Last time'] === '1 December 2026' && m['Next time'] && m.Result === 'No difference', 'the mirror', m); ok(/186 of 838\sGB used/.test(main()), 'and how full it is', main().slice(-300));
	});
	// The server says which bay a disk is in, whatever its name
	await one('bays', async () => { const [a, b] = nas.state.disks; [a.bay, b.bay] = [2, 1]; await news(); ok(/Disk 2/.test(says('Right')) && $('#speed-sda').closest('.tray') === tray('Right') && $('#speed-sdb').closest('.tray') === tray('Left'), 'the bay counts, not the name of the disk'); [a.bay, b.bay] = [1, 2]; await news({ left: 2 }); ok(/Disk 2/.test(says('Left')) && /Disk 1/.test(says('Right')) && all('.tray h2').map(e => e.textContent).join() === 'Disk 2,Disk 1', 'and the NAS says which bay is the left one');
		await news({ left: null }); ok(!/\b(left|right)\b/i.test(main()) && /Bay 1/.test(main()), 'and if it does not know, nobody hears left or right', main()); await news({ left: 1 }); });
	await one('asleep', async () => { nas.live.sleep = { sda: 'asleep' }; await wait(2300); ok(/asleep/.test(says('Left')) && /–\s*°C/.test(says('Left')) && !/–\s*°C/.test(says('Right')), 'a disk that sleeps has no temperature', says('Left')); nas.live.sleep = {}; });
	await one('red light', async () => { nas.live.alerts = ['The fan is slower than it should be. Clean it.']; await wait(2300); ok(lamp(all('.lamps .lamp')[0]) === 'bad', 'the light of the NAS is red with it'); nas.live.alerts = []; nas.live.net.link = 0; await wait(2300); ok(lamp(all('.lamps .lamp')[0]) === 'good' && lamp(all('.lamps .lamp')[1]) === 'off', 'without a cable the second one is off'); nas.live.net.link = 1; });
	await one('missing', async () => {
		const both = nas.state.disks; Object.assign(nas.live.arrays[0], { working: 1, disks: ['sda'] }); await news({ disks: [both[0]] }); ok($('h1').textContent === 'One disk is missing' && /No disk 2/.test(says('Right')) && /Push in a new disk 2, at the right/.test(main()), 'a bay that is empty', main());
		nas.state.scan.disks[1].state = 'blank'; await news({ disks: both }); ok($('h1').textContent === 'Disk 2 is new' && by('Use this disk').matches('.main'), 'a new disk is offered', main().slice(0, 200));
		nas.live.arrays[0].disks = ['sda', 'sdb']; nas.live.arrays[0].work = { kind: 'recovery', done: 430, minutes: 118 }; await news(); ok(/Being filled/.test(says('Right')) && /43 %/.test(main()) && /only one copy/.test(main()) && !by('Use this disk') && !/Pull out/.test(main()), 'while it is filled nobody has to do anything', main());
		nas.state.scan.disks[1].state = 'member'; Object.assign(nas.live.arrays[0], { working: 2, work: null }); await news();
	});
	await one('people', async () => {
		const conf0 = nas.state.conf, share = (name, access, more) => ({ ...conf0.shares[0], name, access, ...more }), field = (u, f) => document.getElementById('may ' + u + '/' + f), at = () => document.activeElement.getAttribute('aria-label');
		const set = async (users, shares) => { conf0.users = users; conf0.shares = shares; await news(); };
		nas.says = a => { const [w, x, name, ...all] = a.match(/^share access (\S+) (.*)$/) ? ['share', 'access', a.split(' ')[2], ...a.split(' ').slice(3)] : []; if (w) conf0.shares.find(s => s.name === name).access = Object.fromEntries(all.map(p => p.split('='))); return { ok: true, text: '' }; };
		await go('people'); await set(['dad', 'robin'], [share('Photos', { dad: 'read', robin: 'write' }), share('Films', { robin: 'write' })]);
		ok(all('thead button').map(b => b.textContent.slice(1)).join() === 'robin,dad', 'whoever is signed in stands first', all('thead button').map(b => b.textContent)); ok(field('dad', 'Photos').value === 'read' && field('dad', 'Films').value === 'none', 'the table shows who may do what');
		const change2 = async (u, f, name) => { sent.length = 0; field(u, f).focus(); field(u, f).click(); await wait(60); [...all('[role=option]')].find(o => o.textContent.startsWith(name)).click(); await wait(400); };
		await change2('dad', 'Films', 'Can open'); ok(sent.join() === 'share access Films robin=write dad=read' || sent.join() === 'share access Films dad=read robin=write', 'a choice counts at once', sent); ok(/dad can open Films\s*From the next time dad connects/.test($('#toasts').innerText) && by('Undo', $('#toasts')), 'and says so', $('#toasts').textContent); ok(document.activeElement === field('dad', 'Films'), 'the keyboard stays there', document.activeElement.id);
		sent.length = 0; by('Undo', $('#toasts')).click(); await wait(400); ok(/dad=none/.test(sent.join()) && field('dad', 'Films').value === 'none' && !by('Undo', $('#toasts')), 'Undo takes it back, and is not offered again', [sent, field('dad', 'Films').value]);
		nas.slow = 300; field('dad', 'Films').click(); await wait(60); key('End'); key('Enter'); field('dad', 'Photos').click(); await wait(60); key('Home'); key('Enter'); await wait(2600); nas.slow = 0; ok(field('dad', 'Films').value === 'write' && field('dad', 'Photos').value === 'none' && conf0.shares[1].access.dad === 'write' && conf0.shares[0].access.dad === 'none', 'two quick choices both count', conf0.shares.map(s => s.access));
		const says0 = nas.says; nas.says = () => ({ ok: false, text: 'The NAS could not store that.' }); await change2('dad', 'Photos', 'Can change'); ok(field('dad', 'Photos').value === 'none' && /could not store/.test($('#toasts').textContent), 'what cannot be stored goes back', field('dad', 'Photos').value); nas.says = says0; all('#toasts button[aria-label=Close]').forEach(b => b.click());
		// One stop for the Tab key, then the arrows
		ok(all('tbody button').filter(b => b.tabIndex === 0).length === 1, 'the table is one stop'); field('robin', 'Films').focus(); key('ArrowDown'); ok(/^robin, Photos/.test(at()), 'down, and the folders are in order', at()); key('ArrowRight'); ok(/^dad, Photos/.test(at()), 'right', at()); key('ArrowRight'); key('Home'); key('ArrowUp'); key('ArrowUp'); ok(/^robin, Films/.test(at()) && !$('.menu'), 'and not over the edge', at());
		all('thead button')[1].click(); await wait(100); const person = phone ? $('dialog') : $('.side'); ok(/dad/.test(person.textContent) && /New password/.test(person.textContent) && /Remove/.test(person.textContent), 'the card of a person', person.textContent); if (phone) { key('Escape'); await wait(80); }
		await set(['dad', 'robin'], [share('Photos', { robin: 'write' }, { custom: true })]); await change2('dad', 'Photos', 'Can open'); ok(!sent.length && /set by hand/.test($('dialog')?.textContent), 'rules that were set by hand are not replaced without a question', sent); by('Replace').click(); await wait(400); ok(sent.length === 1 && field('dad', 'Photos').value === 'read', 'and then they are', sent);
		await set(['a', 'b', 'c', 'dad', 'robin'], [share('Photos', { dad: 'read', robin: 'write' })]); ok(all('tbody .may').length === 5 && field('dad', 'Photos').matches('.read') && /dad, Photos: Can open/.test(field('dad', 'Photos').getAttribute('aria-label')) && all('.keys span').length === 3, 'many people get signs, and what they mean');
		await set(['robin'], [share('Photos', { robin: 'write' }), share('Films', { robin: 'write' })]); ok(!$('table') && all('.rows .pick').length === 2 && /What you can open/.test(main()) && all('main button').filter(b => /Add a person/.test(b.textContent)).length === 1, 'one person gets a list, and one button to add another'); await set(['robin'], []); ok(/Make your first folder/.test(main()), 'and without folders the way to the first one', main());
		nas.says = () => ({ ok: true, text: '' }); await set(['dad', 'robin'], [share('Photos', { dad: 'read', robin: 'write' })]);
	});
	// The light under the mouse must not lie over the words, and the whole line can be pressed
	await one('panel', async () => {
		if (innerWidth < 1200) return;
		nas.state.conf.shares[0].editable = true; await go('folders'); await news(); selectNone(); select(0); await wait(200); const lines = all('.side .props > div').filter(e => e.querySelector('button'));
		const wrong = lines.filter(e => { const r = e.querySelector('dt').getBoundingClientRect(), b = e.querySelector('button'); return getComputedStyle(b, '::before').zIndex !== '-1' || getComputedStyle(e).isolation !== 'isolate' || document.elementFromPoint(r.left + 9, r.top + r.height / 2) !== b; });
		ok(lines.length && !wrong.length, 'what lights up is behind the words, and a press on the name counts', [lines.length, wrong.map(e => e.textContent)]);
	});
	await one('folders', async () => {
		await go('folders'); await wait(200); ok(all('.file[role=option]').length === 1 && /robin/.test($('.file .who:not(.heads *)').textContent) === /robin/.test(whoOpens(nas.state.conf.shares[0])), 'the shared folders are a list'); $('#connect').click(); await wait(50); ok(/Windows/.test($('dialog').textContent) && /smb:\/\/nas\.local/.test($('dialog').textContent) && (phone || /1 folder/.test($('.sum').textContent)), 'and a button says how to get there', $('dialog').textContent); $('dialog').shut();
		nas.files = () => [{ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: {}, shut: {}, rules: null, unknown: 0 } }, ['d', 'Old', 1798106400, 0], ['f', 'a.jpg', 1798106400, 5], ['f', 'b.mp4', 1798106400, 5], { ok: true }]; await go('folders/Photos'); await wait(300);
		const pane = $('.pane').getBoundingClientRect(), last = all('.file[role=option]').at(-1).getBoundingClientRect(); ok(phone || (innerHeight - pane.bottom < 45 && /1 folder, 2 files/.test($('.sum').textContent) && !/Drag|Drop/.test($('.pane').innerText)), 'the card fills the window, and nothing stands below the files', [pane.bottom, last.bottom, $('.sum').textContent]); ok(all('.file [aria-label=Video], .file [aria-label=Picture]').length === 2, 'films and pictures have signs of their own');
	});
	await one('usb', async () => { await go('disks'); const was = nas.state.disks; await news({ disks: [...was, { dev: 'sdc', seq: '9', bytes: 3.2e10, model: 'Stick', bay: null, usb: true, health: null }] }); sent.length = 0; by('Copy to the NAS').click(); await wait(300); ok(sent.includes('usb copy') && /USB: Stick/.test(main()), 'a stick can be copied from here as well', sent); await news({ disks: was }); });
	await one('no disks', async () => { const was = [nas.state.disks, nas.live.arrays, nas.live.volumes]; nas.live.arrays = nas.live.volumes = []; await news({ disks: [] }); ok(all('.tray.vacant').length === 2 && /not available/.test($('.top').innerText) && !log.some(l => /FAILED {3}error/.test(l)), 'without any disk', main()); [nas.live.arrays, nas.live.volumes] = was.slice(1); await news({ disks: was[0] }); });
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
