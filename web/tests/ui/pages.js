// The frame, Settings and Disks: what they say in each state of the NAS, and that the keyboard gets everywhere
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const main = () => $('main').innerText, tray = side => all('.tray').find(t => t.querySelector('.lever').textContent.trim() === side), says = side => tray(side).innerText, lamp = e => e.className.split('is-')[1];
	const news = async (change = {}) => { Object.assign(nas.state, change); nas.live.rev += 'p'; await wait(2600); };
	const facts = root => Object.fromEntries([...root.querySelectorAll('dt')].filter(e => e.checkVisibility()).map(e => [e.textContent, e.nextSibling.textContent]));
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
		await wait(1200); const f = facts($('.device')); ok(phone || (f['Network cable'] === '1 Gbit/s' && f.Sent === '8 GB' && f.Temperature === '50 °C'), 'what is known about the NAS', f); ok(/Everything is fine/.test($('.who').innerText), 'and how it feels'); ok(all('.nas .slot:not(.hollow)').length === 2 && !$('.nas .is-bad'), 'the picture has both disks and no red light');
	});
	await one('disks', async () => {
		await go('disks'); await wait(1300); ok($('h1').textContent === 'Disks' && /^Both disks hold the same files/.test($('.top p').textContent), 'all is well', $('.top').innerText); ok(/Disk 1/.test(says('Left')) && /Healthy/.test(says('Left')) && /Disk 2/.test(says('Right')), 'disk 1 is the left one', [says('Left'), says('Right')]);
		ok(all('.tray .lamp, .lamps .lamp').every(e => lamp(e) === 'good') && all('.lamps .lamp').length === 2, 'all lights are green'); const f = facts(tray('Left')); ok(f['Bad spots'] === 'None' && f.Model, 'the facts', f);
		ok(/24 to 25 °C/.test(tray('Left').querySelector('svg[role=img]').getAttribute('aria-label')) && tray('Left').querySelectorAll('.plot path.s1:not(.area)').length === 1, 'a line for the last day', tray('Left').querySelector('svg[role=img]').getAttribute('aria-label')); ok(tray('Right').querySelectorAll('.plot path.s1:not(.area)').length === 2, 'with a hole where the disk slept');
		const m = facts(by('Compare now').closest('.card')); ok(m['Last time'] === '1 December 2026' && m['Next time'] && m.Result === 'No difference', 'the mirror', m); ok(/186 GB of 838 GB used/.test(main()), 'and how full it is', main().slice(-300));
	});
	// The server says which bay a disk is in, whatever its name
	await one('bays', async () => { const [a, b] = nas.state.disks; [a.bay, b.bay] = [2, 1]; await news(); ok(/Disk 2/.test(says('Right')) && $('#speed-sda').closest('.tray') === tray('Right') && $('#speed-sdb').closest('.tray') === tray('Left'), 'the bay counts, not the name of the disk'); [a.bay, b.bay] = [1, 2]; await news({ left: 2 }); ok(/Disk 2/.test(says('Left')) && /Disk 1/.test(says('Right')) && all('.tray h2').map(e => e.textContent).join() === 'Disk 2,Disk 1', 'and the NAS says which bay is the left one');
		await news({ left: null }); ok(!/\b(left|right)\b/i.test(main()) && /Bay 1/.test(main()), 'and if it does not know, nobody hears left or right', main()); await news({ left: 1 }); });
	await one('asleep', async () => { nas.live.sleep = { sda: 'asleep' }; await wait(2300); ok(/asleep/.test(says('Left')) && /–\s*°C/.test(says('Left')) && !/–\s*°C/.test(says('Right')), 'a disk that sleeps has no temperature', says('Left')); nas.live.sleep = {}; });
	await one('red light', async () => { nas.live.alerts = ['The fan is slower than it should be. Clean it.']; await wait(2300); ok(lamp(all('.lamps .lamp')[0]) === 'bad', 'the light of the NAS is red with it'); nas.live.alerts = []; nas.live.net.link = 0; await wait(2300); ok(lamp(all('.lamps .lamp')[0]) === 'good' && lamp(all('.lamps .lamp')[1]) === 'off', 'without a cable the second one is off'); nas.live.net.link = 1; });
	await one('missing', async () => {
		const both = nas.state.disks; Object.assign(nas.live.arrays[0], { working: 1, disks: ['sda'] }); await news({ disks: [both[0]] }); ok($('h1').textContent === 'One disk is missing' && /No disk 2/.test(says('Right')) && /Push in a new disk 2, at the right/.test(main()), 'a bay that is empty', main());
		nas.state.scan.disks[1].state = 'blank'; await news({ disks: both }); ok($('h1').textContent === 'Disk 2 is new' && by('Use this disk').matches('.main'), 'a new disk is offered', main().slice(0, 200));
		nas.live.arrays[0].disks = ['sda', 'sdb']; nas.live.arrays[0].work = { kind: 'recovery', done: 430, minutes: 118 }; await news(); ok(/Being filled/.test(says('Right')) && /43 % done/.test(main()) && !by('Use this disk') && !/Pull out/.test(main()), 'while it is filled nobody has to do anything', main());
		nas.state.scan.disks[1].state = 'member'; Object.assign(nas.live.arrays[0], { working: 2, work: null }); await news();
	});
	await one('usb', async () => { const was = nas.state.disks; await news({ disks: [...was, { dev: 'sdc', seq: '9', bytes: 3.2e10, model: 'Stick', bay: null, usb: true, health: null }] }); sent.length = 0; by('Copy to the NAS').click(); await wait(300); ok(sent.includes('usb copy') && /USB: Stick/.test(main()), 'a stick can be copied from here as well', sent); await news({ disks: was }); });
	await one('no disks', async () => { const was = [nas.state.disks, nas.live.arrays, nas.live.volumes]; nas.live.arrays = nas.live.volumes = []; await news({ disks: [] }); ok(all('.tray.vacant').length === 2 && /not available/.test($('.top').innerText) && !log.some(l => /FAILED {3}error/.test(l)), 'without any disk', main()); [nas.live.arrays, nas.live.volumes] = was.slice(1); await news({ disks: was[0] }); });
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
