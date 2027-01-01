// The frame, Settings and Disks: what they say in each state of the NAS, and that the keyboard gets everywhere
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const main = () => $('main').innerText, tray = side => all('.tray').find(t => t.querySelector('.bay').textContent === side.toLowerCase() + ' bay'), says = side => tray(side).innerText;
	const news = async (change = {}) => { Object.assign(nas.state, change); nas.live.rev += 'p'; await wait(2600); };
	const facts = root => Object.fromEntries([...root.querySelectorAll('dt')].filter(e => e.checkVisibility()).map(e => [e.textContent, e.nextSibling.textContent.replace(/\s/g, ' ')]));
	nas.state.left = 1; nas.live.arrays[0].work = null; Object.assign(nas.live.net, { rx: 5e9, tx: 9e9 }); nas.state.check = 1796097600;
	nas.ms = 9e7; nas.day = Array.from({ length: 1440 }, (_, i) => { const p = [0, 0, 0, 0, 50, 24 + (i > 700), i > 300 && i < 600 ? null : 22]; return [p, p]; }).flat();
	await wait(300); await start(); await wait(300);

	await one('frame', async () => {
		const you = $('.you'); you.focus(); you.click(); await wait(50); const items = () => all('.menu [role=menuitem]').map(e => e.textContent); ok(items().join() === 'Change password,Sign out' && document.activeElement.textContent === 'Change password', 'the menu of the person', items());
		key('ArrowDown'); ok(document.activeElement.textContent === 'Sign out', 'arrows move in it'); key('Escape'); await wait(80); ok(!$('.menu') && document.activeElement === you && you.getAttribute('aria-expanded') !== 'true', 'Escape closes it and the keyboard is where it was', document.activeElement.className);
		you.click(); await wait(50); by('Change password').click(); await wait(80); ok(/Change your password/.test($('dialog')?.textContent), 'and it does what it says'); key('Escape'); await wait(80);
		ok(all('nav a').filter(a => a.getAttribute('aria-current')).map(a => a.textContent).join() === 'Home', 'one page is marked in the menu');
	});
	await one('settings', async () => {
		await go('settings'); const parts = all('.part > h2').map(e => e.textContent).join(); ok(parts === 'You,Look,Network,USB sticks,Updates,Power', 'the parts', parts);
		for (const [id, title] of [['passwd', 'Change your password'], ['name', 'Change the name'], ['address', 'Change the address'], ['signing', 'Sign copies'], ['usb-when', 'Copy a USB stick']]) { $('#' + id).focus(); $('#' + id).click(); await wait(80); const was = $('dialog')?.textContent; key('Escape'); await wait(80); ok(was?.startsWith(title) && document.activeElement.id === id, 'the whole row opens: ' + title, [was?.slice(0, 40), document.activeElement.id]); }
		await wait(1200); const f = facts($('.device')); ok(phone || (f['Network cable'] === '1 Gbit/s' && f.Sent === '8 GB' && f.Temperature === '50 °C'), 'what is known about the NAS', f); ok(!/fine/.test($('.who').innerText) && $('.who .sr').textContent === 'Nothing needs your attention', 'nothing is said about it when nothing is wrong'); ok(all('.nas .slot:not(.hollow)').length === 2 && !$('.nas .is-bad'), 'the picture has both disks and no red light');
	});
	await one('signing', async () => {
		const says = nas.says; nas.says = a => { if (a.startsWith('signing ')) nas.state.conf.signing = a.slice(8); return { ok: true, text: '' }; };
		const open = async () => { $('#signing').click(); await wait(100); $('dialog').getAnimations().forEach(a => a.finish()); };
		await go('settings'); ok(/Always/.test($('#signing').textContent), 'all copies are signed', $('#signing').textContent);
		await open(); ok(all('dialog [name=signing]').length === 2 && $('#signing-always').checked && !$('#signing-pc').checkVisibility(), 'two choices, and nothing about PCs yet'); sent.length = 0; by('Save').click(); await wait(200); ok(!sent.length && !$('dialog'), 'the same again does not interrupt anybody', sent);
		await open(); $('#signing-asked').click(); ok(/act as you on the NAS/.test($('dialog').textContent) && $('#signing-pc').checkVisibility() && /RequireSecuritySignature \$false/.test($('#signing-pc').textContent) && $('#signing-pc code').scrollWidth <= $('#signing-pc code').clientWidth + 1, 'what it means, and the whole command for the PC', $('#signing-pc').textContent);
		by('Save').click(); await wait(400); ok(sent.join() === 'signing asked' && !$('dialog') && /If asked/.test($('#signing').textContent), 'the choice is stored', [sent, $('#signing').textContent]);
		await open(); $('#signing-always').click(); by('Save').click(); await wait(400); ok(sent.at(-1) === 'signing always' && /Always/.test($('#signing').textContent), 'and back', sent); nas.says = says;
		delete nas.state.conf.signing; await news(); await go('home'); await go('settings'); ok(!$('#signing'), 'a NAS that does not know it does not show it'); nas.state.conf.signing = 'always'; await news();
	});
	await one('copies', async () => {
		const says = async copies => { nas.live.copies = copies; await news(); await go('home'); await go('settings'); return by('Copies of the system')?.closest('.part').innerText.replace(/\s+/g, ' ') || all('.part').map(e => e.innerText).find(t => /Copies of the system/.test(t))?.replace(/\s+/g, ' ') || ''; };
		let t = await says(['1 good', '2 good', 'sda good', 'sdb good']); ok(/Stored 4 times: twice in the flash memory and on both disks\./.test(t), 'the system is stored four times', t);
		t = await says(['1 good', '2 damaged', 'sda good']); ok(/Stored twice: once in the flash memory and on one disk\./.test(t), 'only good ones count', t);
		t = await says(undefined); ok(t === '', 'nothing about it without the flash memory', t);
	});
	await one('disks', async () => {
		await go('disks'); await wait(1300); ok($('h1').textContent === 'Disks' && !$('.top p')?.textContent && !$('.tray.bad'), 'all is well, and nobody makes a speech about it', $('.top').innerText); ok(/Disk 1/.test(says('Left')) && /Healthy/.test(says('Left')) && /Disk 2/.test(says('Right')), 'disk 1 is the left one', [says('Left'), says('Right')]);
		ok(!$('main .nas') && all('.tray .state svg').length === 2, 'no second drawing of the NAS, one sign for each disk'); const f = facts(tray('Left')); ok(f['Bad spots'] === 'None' && f.Model, 'the facts', f);
		ok(/24 to 25 °C/.test(tray('Left').querySelector('.plot svg').getAttribute('aria-label')) && tray('Left').querySelectorAll('.plot path.s1:not(.area)').length === 1, 'a line for the last day', tray('Left').querySelector('.plot svg').getAttribute('aria-label')); ok(/24 to 25 °C in 24 hours/.test(says('Left')), 'and between what', says('Left')); ok(tray('Right').querySelectorAll('.plot path.s1:not(.area)').length === 2, 'with a hole where the disk slept');
		const m = facts(by('Compare now').closest('.card')); ok(m['Last time'] === '1 December 2026' && m['Next time'] && m.Result === 'No difference', 'the mirror', m); ok(/186 of 838\sGB used/.test(main()), 'and how full it is', main().slice(-300));
	});
	// The server says which bay a disk is in, whatever its name
	await one('bays', async () => { const [a, b] = nas.state.disks; [a.bay, b.bay] = [2, 1]; await news(); ok(/Disk 2/.test(says('Right')) && $('#speed-sda').closest('.tray') === tray('Right') && $('#speed-sdb').closest('.tray') === tray('Left'), 'the bay counts, not the name of the disk'); [a.bay, b.bay] = [1, 2]; await news({ left: 2 }); ok(/Disk 2/.test(says('Left')) && /Disk 1/.test(says('Right')) && all('.tray h2').map(e => e.textContent).join() === 'Disk 2,Disk 1', 'and the NAS says which bay is the left one');
		await news({ left: null }); ok(!/\b(left|right)\b/i.test(main()) && /\bbay 1\b/.test(main()), 'and if it does not know, nobody hears left or right', main()); await news({ left: 1 }); });
	await one('asleep', async () => { nas.live.sleep = { sda: 'asleep' }; await wait(2300); ok(/asleep/.test(says('Left')) && /–\s*°C/.test(says('Left')) && !/–\s*°C/.test(says('Right')), 'a disk that sleeps has no temperature', says('Left')); nas.live.sleep = {}; });
	await one('red light', async () => { await go('home'); const red = () => all('.nas .is-bad').length, off = () => all('.nas .is-off').length; ok(!red() && !off(), 'the drawing on Home has no red light'); nas.live.alerts = ['The data disks cannot be started.']; await news(); ok(red() === 1, 'the light of the NAS is red with it', red()); nas.live.alerts = []; nas.live.fan = false; await news(); ok(red() === 1 && $('h1').textContent === 'The fan does not turn' && /Shut the NAS down/.test($('.top').innerText), 'also if the fan does not turn, and it says what to do', $('.top').innerText); nas.live.fan = true; nas.live.net.link = 0; await news(); ok(!red() && off() === 1, 'without a cable the second one is off', [red(), off()]); nas.live.net.link = 1; await news(); await go('disks'); await wait(300); });
	await one('no sharing', async () => { await go('home'); nas.state.conf.sharing = false; await news(); ok(/Restart the NAS/.test($('.top').innerText) && $('.top a.btn')?.hash === '#settings', 'without file sharing it says what to do, and leads there', $('.top').innerText); delete nas.state.conf.sharing; await news(); await go('disks'); await wait(300); });
	await one('a restart', async () => {
		nas.state.update = { version: '202701010000', checked: 1798110000, notes: '' }; nas.state.conf.other_version = '202611010000'; await news(); await go('settings'); await wait(300);
		for (const b of ['Install', 'Go back', 'Restart']) { by(b).click(); await wait(150); ok(/Copies that are running will stop/.test($('dialog')?.innerText), b + ' says that copies stop', $('dialog')?.innerText); key('Escape'); await wait(100); }
		nas.state.update = {}; delete nas.state.conf.other_version; await news(); await go('disks'); await wait(300);
	});
	await one('missing', async () => {
		const both = nas.state.disks; Object.assign(nas.live.arrays[0], { working: 1, disks: ['sda'] }); await news({ disks: [both[0]] }); ok($('h1').textContent === 'One disk is missing' && /No disk 2/.test(says('Right')) && /Push in a new disk 2, at the right/.test(main()), 'a bay that is empty', main());
		nas.state.scan.disks[1].state = 'blank'; await news({ disks: both }); ok($('h1').textContent === 'Disk 2 is not in use' && by('Use this disk').matches('.main'), 'a new disk is offered', main().slice(0, 200));
		nas.live.arrays[0].disks = ['sda', 'sdb']; nas.live.arrays[0].work = { kind: 'recovery', done: 430, minutes: 118 }; await news(); ok(/Being filled/.test(says('Right')) && /43 %/.test(main()) && /only one copy/.test(main()) && !by('Use this disk') && !/Pull out/.test(main()), 'while it is filled nobody has to do anything', main());
		nas.state.scan.disks[1].state = 'member'; Object.assign(nas.live.arrays[0], { working: 2, work: null }); await news();
	});
	// Two separate disks, and one of them is dead: it must be clear which one, what still works, and that a new one can take its place
	await one('separate', async () => {
		const { disks: both, scan, conf } = nas.state, disk = n => both[n - 1], array = nas.live.arrays, was = conf.shares, says = nas.says, out = (n, more = {}) => ({ data: 'half', mode: 'separate', modes: [], looking: false, gone: n === 1 ? '/srv/data/' : '/srv/data2/', disks: [{ ...disk(3 - n), state: 'member' }], ...more });
		conf.shares = [{ ...was[0] }, { ...was[0], name: 'Music', path: '/srv/data2/Music' }];
		nas.says = a => ({ ok: true, text: a.startsWith('disks plan') ? JSON.stringify({ token: 'T', word: 'ERASE', disks: [disk(+(a.at(-1) === 'b') + 1)] }) : '' });
		for (const n of [1, 2]) {
			nas.live.arrays = [{ name: 'md' + (2 - n), level: 'raid1', places: 1, working: 1, failed: [], disks: [disk(3 - n).dev], work: null }];
			nas.state.scan = out(n); await news({ disks: [disk(3 - n)] }); await go('disks'); await wait(300);
			ok($('h1').textContent === `Disk ${n} is missing or does not work` && new RegExp(`Try disk ${n}, at the ${n === 1 ? 'left' : 'right'}, once more`).test(main()) && /Leave the other disk where it is/.test(main()) && all('.steps li').length === 3, `without disk ${n} it says what to do`, main());
			ok(!/only one copy|mirror|at least as large/i.test(main()) && !by('Use this disk'), 'and nothing about a mirror', main());
			await go('folders'); await wait(200); const line = name => all('.file[role=option]').find(r => r.querySelector('b').textContent === name).innerText, [dead, works] = n === 1 ? ['Photos', 'Music'] : ['Music', 'Photos'];
			ok(/Its disk is missing/.test(line(dead)) && !/missing/.test(line(works)), 'the folders on it are marked, the others are not', [line(dead), line(works)]);
			// It is there, but it does not answer: the same steps. Then a new one, and one with files of its own
			await news({ disks: [disk(1), disk(2)] }); await go('disks'); await wait(300); ok($('h1').textContent === `Disk ${n} is missing or does not work` && all('.steps li').length === 3 && !by('Use this disk'), 'the same if it is there and silent', main());
			nas.state.scan = out(n, { disks: [{ ...disk(n), state: 'blank' }, { ...disk(3 - n), state: 'member' }] }); await news(); await wait(300);
			ok($('h1').textContent === `Disk ${n} is not in use` && /does not come back/.test(main()) && by('Use this disk').matches('.main'), 'a new one can take its place', main());
			sent.length = 0; by('Use this disk').click(); await wait(200); ok(sent.join() === `disks plan repair ${disk(n).dev}`, 'and only that one is erased', sent); ok(/Erase this disk/.test($('dialog').textContent) && $('dialog').textContent.includes('Disk ' + n) && !$('dialog').textContent.includes('Disk ' + (3 - n)), 'and it says which one', $('dialog').textContent); closeAll(); await wait(50);
			nas.state.scan.disks[0] = { ...disk(n), state: 'feather', detail: 'x', files: true }; await news(); await wait(300); ok(/has files that are not in use/.test(main()) && !by('Use this disk'), 'not one with files, as if it were free', main());
		}
		conf.shares = was; nas.says = says; nas.live.arrays = array; nas.state.scan = scan; await news({ disks: both }); await go('disks'); await wait(300);
	});
	// It is there and its array runs, but nothing on it can be opened ("disks" has tried to repair it). Only its message knows the steps
	await one('damaged', async () => {
		const { scan } = nas.state, array = nas.live.arrays, both = nas.state.disks, [first, second] = both, volumes = nas.live.volumes, says = nas.says;
		nas.live.arrays = both.map((d, i) => ({ ...array[0], name: 'md' + i, places: 1, working: 1, disks: [d.dev], work: null }));
		nas.state.scan = { data: 'half', mode: 'separate', modes: [], looking: false, gone: '/srv/data2/', disks: both.map(d => ({ ...d, state: 'member' })) };
		nas.live.alerts = ['Disk 2 is there, but it is damaged or cannot be read at an important place, so nothing on it can be opened. Shut the NAS down, wait a minute and start it again. If this message comes back, do not erase this disk: a program for data recovery may still find your files. Leave the other disk in the NAS, it goes on alone.'];
		await news(); await go('disks'); await wait(300);
		ok($('h1').textContent === 'Keep disk 2' && /What to do now[^]*Shut the NAS down, wait a minute/.test(main()) && !by('Use this disk'), 'one of two separate disks is damaged: the page does not look as if all was well', main());
		// A mirror, and only the disk that had failed is there: that is not "your files are fine", and no step can be wrong
		nas.live.arrays = []; nas.live.alerts = ['Only Disk 2 is there, and it had stopped working before. Put the other disk in again, it has the newer files. If you do not have it any more, restart the NAS to use Disk 2.'];
		nas.live.volumes = [];
		nas.state.scan = { data: 'failed', mode: 'mirror', modes: [], looking: false, disks: [{ ...second, state: 'feather', detail: 'x', failed: 1798000000 }] };
		await news({ disks: [second] }); await wait(300); ok(!/files are fine/.test(main()) && /not available/.test($('.top').innerText), 'nothing is open, so the files are not "fine"', main());
		// One of the two has to be kept: what the NAS offers is for the other one
		nas.says = a => ({ ok: true, text: a.startsWith('disks plan') ? JSON.stringify({ token: 'T', word: 'ERASE', disks: [second] }) : '' });
		nas.live.alerts = []; nas.state.scan = { data: 'failed', mode: 'mirror', modes: ['single'], looking: false, disks: [{ ...first, state: 'feather', detail: 'x', keep: true }, { ...second, state: 'blank' }] };
		sent.length = 0; await news({ disks: both }); await wait(300); $('details summary').click(); await wait(100); by('Set up this disk')?.click(); await wait(200); ok(sent.join() === 'disks plan single sdb', 'what the NAS offers has a button, and not for the disk to keep', [sent, main()]); closeAll(); await wait(50);
		nas.says = says; nas.live.alerts = []; nas.live.arrays = array; nas.live.volumes = volumes; nas.state.scan = scan; await news({ disks: both }); await wait(300);
	});
	// Nothing can be opened: a dead disk of "Big", or a new one in the place of the only one. From here the owner could not go on
	await one('new disks', async () => {
		const { disks: both, scan } = nas.state, array = nas.live.arrays, volumes = nas.live.volumes, says = nas.says; nas.live.arrays = nas.live.volumes = [];
		nas.says = a => ({ ok: true, text: a.startsWith('disks plan') ? JSON.stringify({ token: 'T', word: 'ERASE MY FILES', disks: both }) : '' });
		const state = (modes, disks) => ({ data: 'failed', mode: 'stripe', modes, looking: false, disks: disks.map(d => ({ ...d, state: 'feather', detail: 'x', files: true })) });
		nas.state.scan = state([], both); await news({ disks: both }); await go('disks'); await wait(300); ok(!/What to do now/.test(main()), 'not if the NAS would not take them', main());
		// The same when the script of the steps has just been loaded. `its`: the test has it already
		const its = repair, box = h('div'); repair = null; box.append(steps(null, null, false, false, '', false)); repair = its; await wait(100); ok(box.textContent === '', 'nothing to do is not a word', box.textContent);
		nas.state.scan = state(['mirror', 'separate', 'stripe', 'single'], both); await news(); await wait(300); ok(/Push both disks in until they click, and restart the NAS\./.test(main()) && /folders come back empty, for the same people/.test(main()) && !by('Set up as Safe').checkVisibility(), 'first what costs nothing, and the rest is behind a press', main());
		$('details summary').click(); await wait(100); const names = all('details button').map(b => b.textContent).join(); ok(names === 'Set up as Safe,Set up as Big,Set up as Separate', 'the three ways for two disks', names);
		sent.length = 0; by('Set up as Big').click(); await wait(300); ok(sent.join() === 'disks plan big sda sdb' && /Erase both disks/.test($('dialog').textContent) && /ERASE MY FILES/.test($('dialog').textContent), 'both are erased, and only after the longer word', [sent, $('dialog')?.textContent]);
		const [word, , pw] = all('dialog input'); type(word, 'ERASE'); type(pw, 'secret secret'); sent.length = 0; by('Erase').click(); await wait(200); ok(!sent.length && $('dialog'), 'one word is not enough', sent);
		type(word, 'ERASE MY FILES'); by('Erase').click(); await wait(500); ok(sent.join() === 'disks create T ERASE MY FILES | secret secret' && !$('dialog'), 'then it begins', [sent, $('dialog')?.innerText]);
		nas.state.scan = state(['single'], [both[1]]); await news({ disks: [both[1]] }); await wait(300); $('details summary').click(); await wait(100); sent.length = 0; by('Set up this disk').click(); await wait(300); ok(all('details button').length === 1 && sent.join() === 'disks plan single sdb', 'one disk is set up alone', sent); closeAll();
		// An old disk that a new one had replaced, alone in the NAS: its files are not lost
		nas.state.scan = state(['single'], [both[0]]); nas.state.scan.disks[0].other = true; await news({ disks: [both[0]] }); await wait(300); ok(!/what was on it is lost/.test(main()) && by('Open its files')?.matches('.main'), 'a disk with files from before is opened, not called lost', main());
		sent.length = 0; by('Open its files')?.click(); await wait(200); ok(sent.join() === 'disks adopt x', 'by one press', sent);
		nas.says = says; nas.live.arrays = array; nas.live.volumes = volumes; nas.state.scan = scan; await news({ disks: both }); await wait(300);
	});
	await one('people', async () => {
		const conf0 = nas.state.conf, share = (name, access, more) => ({ ...conf0.shares[0], name, access, ...more }), field = (u, f) => document.getElementById('may ' + u + '/' + f);
		const set = async (users, shares) => { conf0.users = users; conf0.shares = shares; await news(); };
		// Where the window is small, the card of a person is a window of its own
		const thin = innerWidth < 1200, shut = async () => { while ($('dialog')) { key('Escape'); await wait(80); } }, open = async u => { await shut(); const b = document.getElementById('who ' + u); b.focus(); b.click(); await wait(100); }, card = () => thin ? $('dialog') : all('.people > .card')[1], row = u => document.getElementById('who ' + u);
		nas.says = a => { const [w, x, name, ...all] = a.match(/^share access (\S+) (.*)$/) ? ['share', 'access', a.split(' ')[2], ...a.split(' ').slice(3)] : []; if (w) conf0.shares.find(s => s.name === name).access = Object.fromEntries(all.map(p => p.split('='))); return { ok: true, text: '' }; };
		await go('people'); await set(['dad', 'robin'], [share('Photos', { dad: 'read', robin: 'write' }), share('Films', { robin: 'write' })]);
		ok(all('.people [id^="who "]').map(b => b.id.slice(4)).join() === 'robin,dad' && /You/.test(row('robin').textContent) && /Can open 1 folder$/.test(row('dad').textContent), 'a list of people: whoever is signed in stands first, and what the others can open', all('.people [id^="who "]').map(b => b.textContent));
		if (!thin) ok(row('robin').getAttribute('aria-pressed') === 'true' && field('robin', 'Photos') && !field('dad', 'Photos'), 'beside it, who is open: at first oneself');
		await open('robin'); ok(/Opens this page and your folders/.test(card().textContent) && by('New password', card()) && !by('Remove', card()), 'nobody can remove themselves', card().textContent);
		await open('dad'); ok(/dad/.test(card().textContent) && by('New password', card()) && by('Remove', card()) && !field('robin', 'Photos') && (thin || row('dad').getAttribute('aria-pressed') === 'true' && document.activeElement === row('dad')), 'a press opens somebody else', [card().textContent, document.activeElement.id]);
		ok(field('dad', 'Photos').value === 'read' && field('dad', 'Films').value === 'none', 'with the folders, and what this person may do there');
		const change2 = async (u, f, name) => { sent.length = 0; field(u, f).focus(); field(u, f).click(); await wait(60); [...all('[role=option]')].find(o => o.textContent.startsWith(name)).click(); await wait(400); };
		await change2('dad', 'Films', 'Can open'); ok(sent.join() === 'share access Films robin=write dad=read' || sent.join() === 'share access Films dad=read robin=write', 'a choice counts at once', sent); ok(/dad can open Films\s*From the next time dad connects/.test($('#toasts').innerText) && by('Undo', $('#toasts')), 'and says so', $('#toasts').textContent); ok(document.activeElement === field('dad', 'Films') && /Can open 2 folders/.test(row('dad').textContent), 'the keyboard stays there, and the list knows it', [document.activeElement.id, row('dad').textContent]);
		sent.length = 0; by('Undo', $('#toasts')).click(); await wait(400); ok(/dad=none/.test(sent.join()) && field('dad', 'Films').value === 'none' && !by('Undo', $('#toasts')), 'Undo takes it back, and is not offered again', [sent, field('dad', 'Films').value]);
		nas.slow = 300; field('dad', 'Films').click(); await wait(60); key('End'); key('Enter'); field('dad', 'Photos').click(); await wait(60); key('Home'); key('Enter'); await wait(2600); nas.slow = 0; ok(field('dad', 'Films').value === 'write' && field('dad', 'Photos').value === 'none' && conf0.shares[1].access.dad === 'write' && conf0.shares[0].access.dad === 'none', 'two quick choices both count', conf0.shares.map(s => s.access));
		const says0 = nas.says; nas.says = () => ({ ok: false, text: 'The NAS could not store that.' }); await change2('dad', 'Photos', 'Can change'); ok(field('dad', 'Photos').value === 'none' && /could not store/.test($('#toasts').textContent), 'what cannot be stored goes back', field('dad', 'Photos').value); nas.says = says0; all('#toasts button[aria-label=Close]').forEach(b => b.click());
		await set(['dad', 'robin'], [share('Photos', { robin: 'write' }, { custom: true })]); await open('dad'); await change2('dad', 'Photos', 'Can open'); ok(!sent.length && /set by hand/.test(all('dialog').at(-1)?.textContent), 'rules that were set by hand are not replaced without a question', sent); by('Replace').click(); await wait(400); ok(sent.length === 1 && field('dad', 'Photos').value === 'read', 'and then they are', sent);
		sent.length = 0; by('Remove', card()).click(); await wait(80); ok(/Remove dad\?/.test(all('dialog').at(-1).textContent), 'nobody is removed without a question'); by('Remove').click(); await wait(400); ok(sent.join() === 'user remove dad' && !$('dialog'), 'and then every window is closed', [sent, all('dialog').length]);
		await set(['robin'], [share('Photos', { robin: 'write' })]); ok(all('.people [id^="who "]').length === 1 && (thin || field('robin', 'Photos')) && all('main button').filter(b => /Add a person/.test(b.textContent)).length === 1, 'if the open person is gone, one is back at oneself'); await set(['robin'], []); await open('robin'); ok(/Make your first folder/.test(card().textContent), 'and without folders the way to the first one', card().textContent); await shut();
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
	await one('usb', async () => { await go('disks'); const was = nas.state.disks; await news({ disks: [...was, { dev: 'sdc', seq: '9', bytes: 3.2e10, model: 'Stick', bay: null, usb: true, health: null, parts: [['sdc1', 3.2e10]] }] }); sent.length = 0; by('Copy all to the NAS').click(); await wait(300); ok(sent.includes('usb copy') && /USB stick\s+Stick\s+32\sGB\s+Open/.test(main()), 'a stick can be copied from here as well', [sent, main().slice(-300)]);
		await news({ disks: was }); ok(/Push one in to see here what is on it\. The copy button next to it copies all of it\./.test(main()) && !$('.last'), 'without a stick, how it works, and nothing about copies that never were', main().slice(-300));
		await news({ usb: { at: 1798110000, ok: true, text: 'Copied from KINGSTON: 12 files new, 3 changed.' } }); ok(/24 December.*: Copied from KINGSTON: 12 files new, 3 changed\./.test($('.last').textContent) && !$('.last svg'), 'one line about the last copy', $('.last')?.textContent);
		const bad = 'The stick was pulled out too early. What was copied so far is complete. Plug it in again, and the rest follows.'; await news({ usb: { at: 1798110000, ok: false, text: bad } }); ok($('.last').textContent.includes(bad) && $('.last svg') && $('.last').getBoundingClientRect().right <= innerWidth, 'or what failed and what to do', $('.last')?.textContent); await news({ usb: null });
		const says = nas.says; nas.says = a => { if (a.startsWith('usb when ')) nas.state.conf.usb = a.slice(9); return { ok: true, text: '' }; }; await go('settings'); ok(/By button/.test($('#usb-when').textContent), 'the standard');
		sent.length = 0; $('#usb-when').click(); await wait(100); $('dialog').getAnimations().forEach(a => a.finish()); ok(all('dialog [name=usb-when]').length === 2 && /compares every file completely/.test($('dialog').textContent) && $('dialog :checked').value === 'button' && /Only you can open it/.test($('dialog').textContent) && inWindow($('dialog')) && all('dialog .choice').every(c => c.getBoundingClientRect().right <= innerWidth), 'two choices, what they mean, and who can open the copies', [innerWidth, innerHeight, $('dialog')?.getBoundingClientRect(), $('dialog :checked')?.value]);
		$('#usb-when-plugged').click(); by('Save').click(); await wait(400); ok(sent.join() === 'usb when plugged' && !$('dialog') && /By itself/.test($('#usb-when').textContent), 'a choice is stored', sent);
		nas.state.conf.usb = 'plugged'; await news(); await go('disks'); ok(/Push in a USB stick: what is new/.test(main()), 'then the page of the disks says that it goes by itself'); nas.state.conf.usb = 'button'; nas.says = says; await news();
		// strict.js sees the standard. The other choice needs its room on a narrow phone as well
		const f = await framed([320, 740]); f.nas.state.conf.usb = 'plugged'; f.nas.live.rev = 'usb'; await wait(2600); await f.open('settings');
		const broken = [...f.W.document.querySelectorAll('#usb-when .grow > *')].filter(e => { const x = f.W.document.createRange(); x.selectNodeContents(e); return new Set([...x.getClientRects()].map(r => Math.round(r.top))).size > 3; }).map(e => e.textContent);
		ok(/By itself/.test(f.W.document.querySelector('#usb-when')?.textContent) && !broken.length, '320 wide: whole words beside the choice', broken); f.end('320 wide'); });
	await one('no disks', async () => { const was = [nas.state.disks, nas.live.arrays, nas.live.volumes]; nas.live.arrays = nas.live.volumes = []; await news({ disks: [] }); ok(all('.tray.vacant').length === 2 && /not available/.test($('.top').innerText) && !log.some(l => /FAILED {3}error/.test(l)), 'without any disk', main()); [nas.live.arrays, nas.live.volumes] = was.slice(1); await news({ disks: was[0] }); });
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
