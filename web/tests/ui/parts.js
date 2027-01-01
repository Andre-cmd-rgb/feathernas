async function test() {
	await wait(500);
	// Home: numbers and progress
	const memory = () => $('#ring-mem').textContent.replace(/\s+/g, ' ');
	ok(memory().includes('62 MB programs') && memory().includes('390 MB recent files'), 'memory shows programs and files', memory());
	const copying = () => $('.storage').innerText.replace(/\s+/g, ' ');
	ok(/First copy of your disks 31 % 2 hours left\. After that, one disk can fail\./.test(copying()) && !$('.safe').checkVisibility(), 'the first copy is shown with the time it needs', copying());
	// Nothing is wrong: no sign, no card, and no praise either. A screen reader hears it
	const calm = () => $('h1').textContent === 'Home' && !$('.top svg') && !all('.alarm:not(.is-info)').length && $('main p.sr')?.textContent === 'Nothing needs your attention';
	ok(calm() && !all('.alarm').length && !/fine|has been on/i.test($('main').innerText), 'and nothing is wrong, so nothing is said', $('main').innerText.slice(0, 200));
	const node = $('.ring'), before = asked.length;
	await wait(5000);
	ok($('.ring') === node, 'the page is not drawn again while only numbers change');
	ok(asked.slice(before).every(p => p === 'live') && asked.length - before <= 6, 'one small request per second', asked.slice(before));
	nas.live.memory = [63488, 507904];
	nas.live.arrays[0].work = null;
	await wait(1500);
	ok(memory().includes('62 MB of 496 MB'), 'memory also works without the third number', memory());
	ok(!/First copy/.test(copying()) && /Both disks hold the same files/.test(copying()), 'the progress goes away when the copy is done', copying());
	nas.live.arrays[0].working = 1;
	nas.live.arrays[0].disks = ['sda'];
	nas.live.alerts = ['The fan is slow. Clean it.'];
	nas.live.rev = '2';
	await wait(1500);
	ok($('h1').textContent === '2 things need your attention' && /One disk is missing from the mirror/.test($('main').innerText), 'worries get a list', $('h1').textContent);
	Object.assign(nas.live, { alerts: [], rev: '3' });
	Object.assign(nas.live.arrays[0], { working: 2, disks: ['sda', 'sdb'] });
	await wait(1500);

	// Notes about something that is over
	const crash = 'The NAS restarted by itself on 24 December at 11:23, because the system had crashed.', power = 'The NAS had lost its power or was switched off hard. It started again on 25 December at 08:01.';
	const say = (alerts, notes) => { Object.assign(nas.live, { alerts: [...alerts, ...notes], notes }); return wait(1500); };
	const okFor = text => all('main button').find(b => /^OK/.test(b.getAttribute('aria-label')) && (!b.closest('.alarm') || b.closest('.alarm').innerText.includes(text)));
	await say([], [crash]);
	ok(calm() && all('.alarm.is-info').length === 1 && $('main').innerText.split(crash.slice(0, -1)).length === 2 && !$('main svg path[d="M8 .9L15.6 15H.4z"]'), 'a restart that is over is a calm note, shown once', $('.top').innerText);
	await say(['The fan is slow. Clean it.'], [crash, power]);
	ok($('h1').textContent === 'One thing needs your attention' && all('.alarm').length === 3 && all('.alarm.is-info').length === 2, 'notes do not count as worries', $('h1').textContent);
	sent.length = 0; nas.slow = 300; okFor('crashed').click(); await wait(100);
	ok(all('.alarm').length === 2 && document.activeElement === $('main'), 'OK puts a note away at once');
	await wait(500); nas.slow = 0;
	ok(sent.join() === 'note read ' + crash, 'and the NAS gets exactly this text', sent);
	nas.says = () => ({ ok: false, text: 'It did not work.' });
	await say([], [power]); okFor('').click(); await wait(300);
	ok($('main').innerText.includes('lost its power') && /It did not work/.test($('#toasts').textContent), 'it comes back if the NAS could not delete it');
	nas.says = () => ({ ok: true, text: '' }); all('#toasts button').forEach(b => b.click());
	okFor('').click(); await say([], []);
	ok(calm() && !all('.alarm').length, 'and then nothing is left');

	await say(['The disks do not accept anything new. Files that were saved in the last minutes may be missing. Copy what is important to another computer, then restart the NAS.', 'Another one.'], []);
	ok(all('.alarm, .alarm *').length > 5 && all('.alarm, .alarm *').every(w => w.getBoundingClientRect().right <= innerWidth), 'a long message stays on the screen');
	await say([], []);

	// A disk that has stopped working
	nas.live.arrays[0].working = 1; nas.live.arrays[0].disks = ['sda']; nas.state.scan.disks[1].failed = 1798100000; nas.live.rev = '3a';
	await say(['Disk 2 (serial number ending in 1A2B) stopped working on 24 December. Replace it, or try it again.'], []); await wait(1000);
	ok($('h1').textContent === 'Disk 2 (serial number ending in 1A2B) stopped working on 24 December' && /only one copy/.test($('.top').innerText), 'one message for a disk that failed, not two', $('.top').innerText);
	// Home leads to the steps. To try it again is the second best, so it is offered only there
	sent.length = 0; ok(!by('Try again') && $('.top a.btn')?.textContent === 'Disks', 'Home leads to the page that says what to do', $('.top').innerText); // The steps are a script of their own. Without an answer for it, the page says so, and the next time it asks again
	nas.repair = 0; $('.top a.btn').click(); await wait(300);
	ok(/What to do now/.test($('main').innerText) && /does not answer/.test($('main').innerText) && by('Load the page again') && !by('Try the old disk again'), 'without an answer for the script of the steps it says so', $('main').innerText.slice(0, 600));
	nas.repair = 404; await go('home'); await go('disks'); await wait(300); ok(/before an update/.test($('main').innerText) && by('Load the page again'), 'and if the NAS has another version by now', $('main').innerText.slice(0, 600));
	nas.repair = 200; await go('home'); await go('disks'); await wait(300);
	by('Try the old disk again').click(); await wait(50);
	ok(!sent.includes('disks retry') && /has failed once\. It is safer to replace it\./.test($('dialog').textContent), 'trying it again warns first');
	key('Escape'); await wait(100);
	ok(/Stopped working/.test($('main').innerText) && /Pull out disk 2/.test($('main').innerText), 'the page of the disks says so too, and what to do', $('main').innerText.slice(0, 300));
	by('Try the old disk again').click(); await wait(50); by('Try again').click(); await wait(300);
	ok(sent.filter(s => s !== 'disks scan').join() === 'disks retry' && !$('dialog'), 'and it is tried', sent);
	nas.live.arrays[0].working = 2; nas.live.arrays[0].disks = ['sda', 'sdb']; nas.state.scan.disks[1].failed = null; nas.live.rev = '3b'; await say([], []); await wait(1500);

	// The same while the page Disks is open: first the mirror goes on without it, and the list of what is on the disks comes a moment later
	const bay2 = () => all('.tray').find(t => t.textContent.includes('Stopped working'));
	ok(/^#disks/.test(location.hash) && !bay2() && !/What to do now/.test($('main').innerText), 'both disks work', $('main').innerText.slice(0, 300));
	nas.live.arrays[0].working = 1; nas.live.arrays[0].failed = ['sdb']; nas.live.rev = '3c'; await wait(2500);
	ok(bay2(), 'a disk that md has just thrown out is red', $('main').innerText.slice(0, 300));
	nas.live.arrays[0].failed = []; nas.live.arrays[0].disks = ['sda']; nas.live.rev = '3d'; nas.state.scan.disks[1].failed = 1798100000; await wait(2500);
	ok(bay2() && /What to do now/.test($('main').innerText) && /Pull out disk 2/.test($('main').innerText), 'and then the open page says what to do', $('main').innerText.slice(0, 300));
	// It has files that the other one could not store. Then nobody shall pull it out, and there is only one list of steps: the one of the message
	const kept = 'Disk 2 (serial number ending in 1A2B) still has files that Disk 1 (serial number ending in 3C4D), the disk in use, could not store. So it is not taken back by itself. 1. Copy the files that were saved after 24 December at 11:40 to another computer: they are only on Disk 1. 2. Shut the NAS down, take Disk 1 out and start it again. Then it uses Disk 2. 3. Put a new disk in the place of Disk 1. Do not erase Disk 2.';
	for (const failed of [1798100000, null]) {
		Object.assign(nas.state.scan.disks[1], { failed, keep: true, state: 'feather' }); nas.live.rev += 'k';
		await say([kept, ...(failed ? ['Disk 2 (serial number ending in 1A2B) stopped working on 24 December. Do not erase it and do not throw it away: some files are only on it.'] : [])], []); await wait(1500);
		const there = $('main').innerText, what = failed ? 'a disk to keep that has failed' : 'a disk to keep that was only loose';
		ok(/^Keep disk 2$/.test($('h1').textContent) && all('.steps li').length === 3 && /^Shut the NAS down, take Disk 1 out .* uses Disk 2\.$/.test(all('.steps li')[1].innerText.trim()), what + ' has the steps of the message', there.slice(0, 500));
		ok(!/Pull out disk|are safe on|is not in use|not in use yet|only one copy/i.test(there) && !by('Use this disk') && !by('Try the old disk again'), what + ': nothing says the opposite', there.slice(0, 500));
		await go('home'); await wait(300);
		ok(!/files are fine/.test($('main').innerText), what + ': Home does not say that the files are fine', $('main').innerText.slice(0, 400));
		await go('disks'); await wait(300);
	}
	// Somebody has taken it out, or the NAS still looks whether it may be taken back: also then nothing says the opposite
	const both = [nas.state.disks, nas.state.scan.disks];
	for (const [text, title, steps] of [['The disk with the serial number ending in 1A2B still has files that are nowhere else. It was last used on 24 December at 11:40. Do not erase it and do not throw it away. 1. Copy the files that were saved after that time to another computer. 2. Shut the NAS down and start it once with only that disk in it. 3. Copy the files from there.', /^Keep the disk with the serial number ending in 1a2b$/i, 3],
		// md has ended the copying: first the short message of "watch", then the one with the steps, also after restarts and while it is out
		['The second disk could not be brought up to date, because some places on the disk in use cannot be read. Keep both disks, and do not erase either of them. Copy all files to another computer now. What cannot be copied may still be on the other disk: a program for data recovery can find it there.', /^Keep the disk$/, -1],
		['Disk 2 (serial number ending in 1A2B) was being brought up to date, and that has ended too early: some places on Disk 1 (serial number ending in 3C4D), the disk in use, do not work, or the power failed just then. What belongs there may only be on Disk 2, as it was on 24 December at 11:40. So it is not used and not erased. 1. Copy all files to another computer now, and write down which ones cannot be copied. 2. Put a new disk in the place of Disk 2. 3. Do not erase Disk 2 if a file could not be copied: a program for data recovery may still find it there.', /^Keep disk 2$/, -3],
		['The disk with the serial number ending in 1A2B may still have files that are nowhere else. It was being brought up to date, and that has ended too early: some places on the other disk do not work, or the power failed just then. Do not erase it and do not throw it away. 1. Copy all files to another computer now, and write down which ones cannot be copied. 2. Put a new disk in the free place.', /^Keep the disk with the serial number ending in 1a2b$/i, 2],
		// Two that were used without each other: the page must not say that the files are fine, or that a disk is missing
		['Disk 2 (serial number ending in 1A2B) and Disk 1 (serial number ending in 3C4D) were used without each other, so each may have files that the other one does not have. Do not erase either of them. The NAS cannot tell which one was used last. It uses Disk 1 now. 1. To see the files on Disk 2, shut the NAS down, take Disk 1 out and start it again. 2. Copy what you need to another computer. 3. Shut the NAS down, put Disk 1 back, and a new disk in the place of Disk 2.', /^Keep both disks$/, -3],
		['Disk 2 (serial number ending in 1A2B) was used later than Disk 1 (serial number ending in 3C4D), the disk in use, and may have newer files. Do not erase it. Restart the NAS, then it uses Disk 2.', /^Keep disk 2$/, 0],
		['Disk 2 (serial number ending in 1A2B) is back. Before anything is copied to it, the NAS looks whether everything on Disk 1 (serial number ending in 3C4D) can be read. That can take some hours. Leave both disks in the NAS.', /^Disk 2 is back$/, 0]]) {
		if (steps > 0) { nas.state.disks = both[0].slice(0, 1); nas.state.scan.disks = both[1].slice(0, 1); } else [nas.state.disks, nas.state.scan.disks] = both;
		nas.live.rev += 'o'; await say([text], []); await wait(1500);
		const there = $('main').innerText;
		ok(title.test($('h1').textContent) && all('.steps li').length === (steps === -1 ? 0 : Math.abs(steps)) && there.includes(text.split(' 1. ')[0]) && !/Pull out disk|are safe on|is not in use|not in use yet|only one copy|disk is missing/i.test(there) && !by('Use this disk'), 'and also: ' + text.slice(0, 60), there.slice(0, 600));
		await go('home'); await wait(300); ok(!/files are fine|add it again/.test($('main').innerText), 'and Home: ' + text.slice(0, 60), $('main').innerText.slice(0, 400)); await go('disks'); await wait(300);
	}
	// The disk to keep is out, and an empty one is in its place: the steps ask for it, so it can also be used
	[nas.state.disks, nas.state.scan.disks] = both; Object.assign(nas.state.scan.disks[1], { keep: false, state: 'blank' }); nas.live.rev += 'n';
	await say(['The disk with the serial number ending in 5E6F may still have files that are nowhere else. It was being brought up to date, and that has ended too early: some places on the other disk do not work, or the power failed just then. Do not erase it and do not throw it away. 1. Copy all files to another computer now, and write down which ones cannot be copied. 2. Put a new disk in the free place.'], []); await wait(1500);
	ok(all('.steps li').length === 2 && by('Use this disk') && !/files are fine/.test($('main').innerText), 'a new disk can be used while another one has to be kept', $('main').innerText.slice(0, 600));
	Object.assign(nas.state.scan.disks[1], { keep: true, state: 'feather' }); nas.live.rev += 'n'; await wait(2500);
	ok(!by('Use this disk'), 'but not the one to keep', $('main').innerText.slice(0, 600));
	Object.assign(nas.state.scan.disks[1], { keep: false, state: 'member' }); await say([], []);
	nas.live.arrays[0].working = 2; nas.live.arrays[0].disks = ['sda', 'sdb']; nas.state.scan.disks[1].failed = null; nas.live.rev = '3e'; await wait(2500);
	ok(!bay2(), 'and it is over when the disk is back');

	// Looking for updates without internet
	const looked = async update => { nas.state.update = { version: '', checked: nas.state.now, ...update }; nas.live.rev += 'u'; await wait(2500); return $('main').innerText; };
	await go('settings');
	ok(/Nothing newer on 24 December 2026/.test(await looked({ online: true })), 'nothing newer');
	const day1 = await looked({ online: false, worked: nas.state.now - 5 * 86400 });
	ok(/Could not look for updates\. Last time it worked: 19 December 2026/.test(day1) && !/Nothing newer/.test(day1), 'without internet it does not say that nothing is newer', day1);
	ok(/It has never worked so far: the NAS needs internet for this/.test(await looked({ online: false, worked: 0 })), 'never so far');
	const none = await looked({ online: false, none: true, worked: nas.state.now - 5 * 86400 });
	ok(/No published version was found\. Last time it worked: 19 December 2026/.test(none) && !/Nothing newer|internet/.test(none), 'an answer without a version', none);
	await go('home');
	ok(calm(), 'no worry in the first two weeks', $('h1').textContent);
	await looked({ online: false, worked: nas.state.now - 15 * 86400 });
	ok($('h1').textContent === 'Could not look for updates' && $('main svg path[d="M8 .9L15.6 15H.4z"]'), 'a warning after that', $('h1').textContent);
	await looked({ online: false, none: true, worked: nas.state.now - 15 * 86400 });
	ok($('h1').textContent === 'No published version was found' && $('main svg path[d="M8 .9L15.6 15H.4z"]'), 'also without a version', $('h1').textContent);
	await looked({});

	// Window and dropdown
	await go('folders');
	const row = (name, act) => {
		const e = all('.file[role=option]').find(r => r.querySelector('b').textContent === name), r = e.getBoundingClientRect();
		e.dispatchEvent(new MouseEvent('contextmenu', { clientX: r.left + 90, clientY: r.top + 9, bubbles: true, cancelable: true }));
		by(act).click();
		return wait(300);
	};
	await row('Photos', 'Who can use it');
	const d = $('dialog');
	ok(d && d.matches(':modal') && d.contains(document.activeElement) && $('#' + d.getAttribute('aria-labelledby')).textContent === 'Who can use Photos?', 'a window opens, has a name and the focus');
	ok(!all('select,input[type=checkbox]:not([role=switch]),[title]').length, 'nothing of the browser’s own');
	const buttons = [...d.querySelectorAll('button')], last = buttons.at(-1), first = buttons[0];
	last.focus(); ok(key('Tab') && document.activeElement === first, 'Tab goes round inside the window');
	document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }));
	ok(document.activeElement === last, 'and back');
	// A slow computer may still be moving things after a fixed time
	await still(); const dad = by('dad, Photos: Can open'), top = d.getBoundingClientRect().top;
	dad.focus(); key('ArrowDown'); await wait(300); await still();
	const menu = $('.menu'), at = () => document.activeElement.querySelector('span')?.firstChild.textContent;
	ok(dad.getAttribute('aria-expanded') === 'true' && document.activeElement.getAttribute('role') === 'option' && document.activeElement.getAttribute('aria-selected') === 'true' && at() === 'Can open', 'the dropdown opens at the present choice');
	ok(getComputedStyle(menu, '::backdrop').backgroundColor.endsWith(', 0)') === !phone, 'on a big screen it does not darken what is behind it');
	ok(inWindow(menu) && near(d.getBoundingClientRect().top, top), 'inside the window of the browser, and nothing else moves');
	const sheet = menu.getBoundingClientRect(); ok(phone ? innerHeight - sheet.bottom < 12 && sheet.width > innerWidth - 48 : near(sheet.top, dad.getBoundingClientRect().bottom + 4) || near(sheet.bottom, dad.getBoundingClientRect().top - 4), phone ? 'as a sheet from below' : 'at its button', [sheet.top, sheet.bottom, innerHeight]);
	key('ArrowDown'); key('ArrowDown'); const end = at(); key('Home'); const home = at(); key('End'); key('ArrowUp');
	ok(end === 'Can change' && home === 'No access' && at() === 'Can open', 'arrows, Home and End', [end, home, at()]);
	for (const c of 'can c') key(c);
	const typed = at(); await wait(800); key('N');
	ok(typed === 'Can change' && at() === 'No access', 'typing finds', [typed, at()]);
	key('Escape'); await wait(50);
	ok(!$('.menu') && $('dialog') && document.activeElement === dad && dad.value === 'read' && dad.getAttribute('aria-expanded') === 'false', 'Escape closes only the list and changes nothing');
	sent.length = 0; key('Enter'); dad.click(); await wait(50); key('End'); key('Enter'); await wait(50);
	ok(dad.value === 'write' && dad.getAttribute('aria-label') === 'dad, Photos: Can change', 'Enter chooses');
	await wait(300); ok(sent.join('; ') === 'share access Photos dad=write robin=write' && /dad can change Photos/.test($('#toasts').textContent) && !by('Undo', $('#toasts')) && $('dialog') === d, 'it counts at once, and the window stays', [sent, $('#toasts').textContent]);
	nas.says = () => ({ ok: false, text: 'The NAS could not store that.' }); dad.click(); await wait(50); key('Home'); key('Enter'); await wait(400); ok(/could not store/.test($('#toasts').textContent) && dad.value === levelOf(shares()[0], 'dad'), 'what cannot be stored goes back', dad.value); nas.says = () => ({ ok: true, text: '' }); all('#toasts button').forEach(b => b.click());
	d.dispatchEvent(new PointerEvent('pointerdown')); d.dispatchEvent(new MouseEvent('click')); ok(!$('dialog'), 'a press beside the window closes it, nothing is open there');
	nas.state.conf.shares[0].custom = true; nas.live.rev += 'h'; await wait(2500); sent.length = 0; await row('Photos', 'Who can use it'); by('dad, Photos: Can open').click(); await wait(50); key('End'); key('Enter'); await wait(50); ok(!sent.length && /set by hand/.test(all('dialog').pop().textContent), 'rules that were set by hand are not replaced without a question', sent); key('Escape'); await wait(50); by('Done').click(); await wait(50); ok(!sent.length && !$('dialog') && document.activeElement === $('#files'), 'Done closes the window, the focus is back in the list', document.activeElement.id); nas.state.conf.shares[0].custom = false; nas.live.rev += 'h'; await wait(2500);

	// Saving: once, and it says so
	await row('Photos', 'Recycle bin'); $('dialog [role=switch]').click(); nas.slow = 400; sent.length = 0;
	const w = $('dialog'); w.dispatchEvent(new PointerEvent('pointerdown')); w.dispatchEvent(new MouseEvent('click')); ok($('dialog') === w, 'a press beside a window does not lose changes');
	by('Save').click(); by('Save').click(); await wait(250);
	ok(by('Save')?.getAttribute('aria-busy') === 'true', 'a slow answer shows on the button');
	await wait(1500); nas.slow = 0;
	ok(sent.join('; ') === 'share bin Photos off', 'saving sends a change once', sent);
	ok(!$('dialog') && /Saved/.test($('#toasts').textContent) && document.activeElement === $('#files'), 'the window closes, a message comes, the focus is back in the list');
	await wait(4500);
	ok(!$('#toasts').textContent, 'the message goes away');
	sent.length = 0;
	await row('Photos', 'Rename'); type($('dialog input'), 'Pictures'); nas.state.conf.shares[0].name = 'Pictures'; by('Rename').click(); await wait(300);
	await row('Pictures', 'Recycle bin'); $('dialog [role=switch]').click(); by('Save').click(); await wait(300);
	ok(sent.join('; ') === 'share rename Photos Pictures; share bin Pictures off', 'another name, and the bin off', sent);

	// Questions before anything that cannot be undone
	sent.length = 0;
	await go('folders'); await wait(50); (r => { for (const t of ['pointerdown', 'pointerup']) r.dispatchEvent(new PointerEvent(t, { bubbles: true, pointerType: 'mouse' })); r.dispatchEvent(new MouseEvent('contextmenu', { clientX: r.getBoundingClientRect().left + 90, clientY: r.getBoundingClientRect().top + 9, bubbles: true, cancelable: true })); })(all('.file[role=option]').find(r => /^Recycle bin/.test(r.querySelector('b').textContent))); await wait(50); by('Empty').click(); await wait(50);
	ok(all('dialog').length === 1 && !sent.length && document.activeElement.textContent === 'Cancel', 'emptying the recycle bin asks first');
	nas.says = () => ({ ok: false, text: 'The disk is asleep.' });
	by('Empty it').click(); await wait(100);
	ok(all('dialog').length === 1 && /The disk is asleep/.test(all('dialog').pop().textContent), 'a mistake stays in the window');
	key('Escape'); key('Escape'); await wait(50);
	await row('Pictures', 'Remove');
	ok(/files stay on the disk/.test($('dialog').textContent) && document.activeElement.textContent === 'Cancel' && !sent.some(s => /remove/.test(s)), 'removing a shared folder asks and says that its files stay');
	key('Escape'); await wait(50);
	ok(!$('dialog'), 'Escape closes one window after the other');
	nas.says = a => a.startsWith('disks plan') ? { ok: true, text: JSON.stringify({ token: 'T1', word: 'ERASE', disks: [{ ...disk(2), state: 'foreign', detail: 'ntfs' }] }) } : { ok: true, text: '' };
	// What the monthly comparison has evened out is no fault
	const work = nas.live.arrays[0].work; nas.live.arrays[0].work = null; nas.live.rev = '3b'; await go('disks'); await wait(2500);
	ok(/compared every month/i.test($('main').innerText) && !/evened out/.test($('main').innerText), 'nothing evened out, nothing said');
	Object.assign(nas.state.scan, { evened: 19, evened_time: 1798974000 }); nas.live.rev = '3c'; await wait(2500);
	ok(/On 3 January 2027 it evened out 19 places\. That is normal\./.test($('main').innerText), 'one calm line about it', $('main').innerText); nas.state.scan.evened = 0; nas.live.arrays[0].work = work;
	nas.live.arrays[0].working = 1; nas.live.arrays[0].disks = ['sda'];
	nas.state.scan.disks[1].state = 'foreign'; nas.live.rev = '4';
	await go('disks'); await wait(2500);
	by('Use this disk').click(); await wait(200); sent.length = 0;
	ok(/has data \(ntfs\)/.test($('dialog').textContent), 'erasing shows what is on the disk');
	const [word, secret] = $('dialog').querySelectorAll('input:not(.sr)');
	by('Erase').click(); await wait(50); type(word, 'erase'); type(secret, 'pass-word'); by('Erase').click(); await wait(50);
	ok(!sent.length && word.getAttribute('aria-invalid') === 'true' && document.activeElement === word, 'erasing wants the typed word', sent);
	type(word, 'ERASE'); by('Erase').click(); await wait(200);
	ok(sent.join() === 'disks create T1 ERASE | pass-word', 'and then the password', sent);
	await go('settings');
	ok(/Test version 2026\.12\.24\.7/.test($('main').innerText), 'a version without a name is a test version');
	nas.state.conf.release = 'v0.9.0'; nas.state.update = { version: '2027.01.03', release: 'v0.9.1', notes: 'New kernel' }; nas.live.rev = '5'; await wait(2500);
	ok(/v0.9.0, built 24 December 2026/.test($('main').innerText) && /New: v0.9.1, built 3 January 2027/.test($('main').innerText), 'releases are shown with name and day', $('main').innerText);
	by('Start it').click(); await wait(50);
	ok(/do not set anything up there/.test($('dialog').textContent), 'the QNAP system comes with a warning');
	await go('home');
	ok(!$('dialog'), 'another page closes the window');

	// A dropdown at every edge of the window
	const cut = [];
	for (const css of ['left:0;top:0', 'right:0;top:0', 'left:0;bottom:0', 'right:0;bottom:0', 'left:45%;top:50%']) {
		const p = pick('Edge', [...LEVELS, ...LEVELS.map(l => [l[0] + 2, l[1], l[2]]), ...LEVELS.map(l => [l[0] + 3, l[1], l[2]])], 'read');
		p.style.cssText = 'position:fixed;width:9rem;' + css;
		document.body.append(p);
		p.click(); await wait(50);
		await still();
		if (!inWindow($('.menu')) || $('.menu').getBoundingClientRect().height < 100) cut.push(css);
		key('Escape'); p.remove();
	}
	ok(!cut.length, 'a dropdown is never cut off', cut);
	const photos = nas.state.conf.shares[0];
	nas.state.conf.shares = [{ ...photos, name: 'Documents' }]; nas.live.rev = '5b'; await go('home'); await wait(1500);
	// Also with a wider font. It is the same one for every device, only what the button copies differs
	const cutOff = () => all('.where code').filter(c => c.scrollWidth > c.clientWidth).map(c => [c.textContent, c.clientWidth, c.scrollWidth]);
	for (const who of ['Windows NT 10.0', 'Macintosh']) for (const more of ['0', '1px']) {
		Object.defineProperty(navigator, 'userAgent', { value: who, configurable: true }); await go('people'); await go('folders'); selectNone(); select(0); await wait(200); all('.where code').forEach(c => { c.style.letterSpacing = more; });
		ok(phone || (all('.where code').length === 1 && $('.where code').textContent === 'nas/Documents' && !$('.side .addr') && !cutOff().length), 'a normal address is shown in full: ' + who + ', letters ' + more + ' wider', cutOff());
	}
	delete navigator.userAgent; await go('people'); await go('home'); await wait(200);
	nas.state.conf.users[0] = 'maximilian-alexander-the-great1';
	nas.state.conf.shares = Array.from({ length: 8 }, (_, i) => ({ ...photos, name: 'Holiday pictures from Norway ' + i, access: { 'maximilian-alexander-the-great1': 'read', robin: 'write' } }));
	nas.live.rev = '6'; await wait(2500);
	const W = document.documentElement, out = [];
	for (const p of Object.keys(PAGES)) { await go(p); if (W.scrollWidth > W.clientWidth || all('main *').some(e => e.getBoundingClientRect().right > W.clientWidth + 1 && e.checkVisibility())) out.push(p); }
	ok(!out.length, 'no page is wider than the window, also with long names', out);
	await go('home');
	const rows = all('.folders .file').filter(r => r.checkVisibility()); ok(rows.length === (innerWidth < 1200 ? 4 : 8) && /All 8/.test($('.folders .head').textContent) && rows.every(r => r.getBoundingClientRect().height < 80 && r.querySelector('.sign').getBoundingClientRect().right <= innerWidth) && (phone || W.scrollHeight <= innerHeight), 'many folders and long names keep Home short', [W.scrollHeight, ...rows.map(r => r.getBoundingClientRect().height)]);
	await go('folders'); ok($('#seek').checkVisibility() === false && $('#connect').checkVisibility(), 'eight folders need no search, and a button says how to get there'); if (phone) ok(W.scrollHeight <= innerHeight && $('#files').scrollHeight <= $('#files').clientHeight + 1, 'on a phone they fit', [W.scrollHeight, $('#files').scrollHeight, $('#files').clientHeight]);
	nas.state.conf.shares = Array.from({ length: 30 }, (_, i) => ({ ...photos, name: 'Folder ' + i, access: { robin: 'write' } })); nas.live.rev = '6b'; await wait(2500);
	const field = $('.seek').getBoundingClientRect(); ok(field.left > 0 && field.width > 150 && field.right < $('#add-folder').getBoundingClientRect().left && inWindow($('#add-folder')), 'the search stands beside the button', [field.left, field.right]);
	type($('#seek'), ' OLDER 2'); await wait(50); ok(F.rows.length === 11 && document.activeElement === $('#seek'), 'thirty do', F.rows.length); nas.live.rev = '6c'; nas.state.conf.shares[0].bin = false; await wait(2500); ok(document.activeElement === $('#seek') && F.rows.length === 11, 'it stays while the page is drawn again');
	type($('#seek'), 'nothing'); ok(/No folder with this name/.test($('.nothing').textContent), 'and says when there is none'); key('Escape'); ok(!$('#seek').value && F.rows.length === 31, 'Escape shows all again'); key('ArrowDown'); ok(document.activeElement.id === 'files', 'and the arrow goes into the list', document.activeElement.id);

	nas.state.conf.shares = [photos]; nas.live.rev = '7'; await go('people'); await wait(2500);
	ok(phone || W.scrollHeight <= innerHeight, 'a short page does not scroll', [W.scrollHeight, innerHeight]);
	// Nothing grows with the window: the graph is small on every screen, and a large one has more room for the list
	await go('home'); const rem = parseFloat(getComputedStyle(W).fontSize), plot = $('#net').clientHeight, whole = $('main').getBoundingClientRect(), left = $('.rail').getBoundingClientRect().left;
	ok(plot > 9 * rem && plot < 13 * rem && near($('.ring').getBoundingClientRect().height, 5.1 * rem), 'the graph and the rings have their size on every screen', [plot / rem, $('.ring').getBoundingClientRect().height / rem]);
	if (innerWidth >= 1700) ok($('.vitals').getBoundingClientRect().top === $('.flow').getBoundingClientRect().top, 'on a large screen the rings stand beside the graph', [whole.width / rem, left]);
	// Every page is one surface down to the lower edge, and the menu stays where it is
	if (!phone) {
		const menu = [], short = []; for (const p of Object.keys(PAGES)) { await go(p); menu.push($('.rail').getBoundingClientRect().left); const r = $('.two, .split').getBoundingClientRect(); if (innerWidth - r.right > 45 || innerHeight - r.bottom > 45) short.push([p, r.right, r.bottom]); } ok(!short.length, 'every page fills the window', short); ok(new Set(menu).size === 1 && menu[0] < 2 * rem, 'the menu is at the left edge on every page', menu);
		nas.files = () => [{ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: {}, shut: {}, rules: null, unknown: 0 } }, ['d', 'Old', 1798106400, 0], ['f', 'a.jpg', 1798106400, 5], { ok: true }];
		for (const p of ['folders', 'folders/Photos']) { await go(p); await wait(300); const card = $('.pane').getBoundingClientRect(), end = $('.files').getBoundingClientRect().right, row = $('.file[role=option]'), size = row.querySelector('.size') || row.querySelector('.who'); ok(innerWidth - end < 45 && innerHeight - card.bottom < 45 && W.scrollHeight <= innerHeight, p + ' fills the window and does not scroll', [innerWidth - end, innerHeight - card.bottom, W.scrollHeight]); ok(size.getBoundingClientRect().left - row.querySelector('b').getBoundingClientRect().left < 80 * rem, p + ': what belongs together stands together', size.getBoundingClientRect().left); }
	}

	// The setup: the very first start of a NAS says how long there is for the button, any other one does not
	for (const first of [true, false]) {
		Object.assign(nas.hello, { phase: 'claim', first_start: first, user: null, token: null });
		await start(); await wait(100);
		const [name, secret] = all('input');
		const high = $('.step').offsetHeight; type(name, 'robin'); type(secret, 'long-enough'); by('Next').click(); await wait(100);
		const said = $('main').innerText;
		ok($('h1').textContent === 'Press the button on the NAS' && first === /for the first time\. If nobody presses the button within 15 minutes, it goes back to QNAP’s system\. Nothing is lost then: restart the NAS to try again\./.test(said), first ? 'the very first start says how long there is' : 'a later start does not', said);
		ok(W.scrollWidth <= W.clientWidth && (phone || $('.step').offsetHeight === high) && $('.nas .copy').checkVisibility(), 'it fits, stays as high as before, and shows which button', [high, $('.step').offsetHeight]);
	}
	// The settings are lost, the files are not. This must not look like a new NAS
	const id = '0123abcd:4567cdef:89ab0123:cdef4567', old = n => ({ ...disk(n), state: 'feather', detail: id, files: true });
	Object.assign(nas.hello, { phase: 'claim', first_start: false, lost: 'The settings of this NAS cannot be read. Your files are still on the disks, and nothing is erased.', user: null, token: null });
	await start(); await wait(100);
	ok(/settings of this NAS cannot be read\. Your files are still on the disks, and nothing is erased\./.test($('main').innerText), 'lost settings: the page says that the files are still there', $('main').innerText);
	ok(W.scrollWidth <= W.clientWidth, 'and it fits');
	Object.assign(nas.hello, { phase: 'setup', user: 'robin', token: 't' }); Object.assign(nas.state.conf, { ready: false, shares: [] });
	nas.state.scan = { data: 'none', mode: '', looking: false, modes: ['mirror'], disks: [old(1), old(2)] };
	nas.says = a => a.startsWith('disks plan') ? { ok: true, text: JSON.stringify({ token: 'T2', word: 'ERASE MY FILES', disks: [old(1), old(2)] }) } : { ok: true, text: '' };
	draft.erase = ''; draft.reach = 2; await start(); await wait(300); stepDisks(true); await wait(200);
	const erase = by('Erase them and start over');
	ok($('h1').textContent === 'These disks already have your files' && by('Keep my files') && !/Erase/.test($('main').innerText), 'and offers to keep them. Erasing is not in sight', $('main').innerText);
	$('main summary').click(); await wait(100); erase.click(); await wait(200); by('Next').click(); await wait(300);
	ok(/Type ERASE MY FILES/.test($('dialog[open]')?.innerText), 'who wants it all the same has to type more than one word', $('dialog[open]')?.innerText);
	$('dialog[open]').close();
	// A disk with files of its own beside the one in use: never "not in use yet", and no second copy is offered
	Object.assign(nas.hello, { phase: 'ready', lost: '' }); Object.assign(nas.state.conf, { ready: true });
	nas.live.arrays = []; nas.state.scan = { data: 'ok', mode: 'single', looking: false, modes: [], disks: [{ ...disk(1), state: 'member', detail: '' }, old(2)] };
	const sent2 = []; nas.says = a => { sent2.push(a); return { ok: true, text: '' }; };
	await start(); await go('disks'); await wait(300);
	ok(/has files that are not in use/.test($('main').innerText) && !/not in use yet|second copy/.test($('main').innerText) && !by('Use this disk'), 'a disk with files of its own is not called free', $('main').innerText);
	by('Open its files').click(); await wait(200);
	ok(sent2.some(a => a.startsWith('disks adopt ' + id)), 'its files can be opened', sent2);
	// One that cannot be read at an important place may have files, too. It cannot be opened, and is not called free
	const dark = n => ({ ...disk(n), state: 'unknown', detail: 'cannot be read', files: true });
	nas.state.scan.disks[1] = dark(2); await start(); await go('disks'); await wait(300);
	ok(/Disk 2 cannot be read at an important place, and may have files\. Restart the NAS first/.test($('main').innerText) && !/not in use yet|second copy/.test($('main').innerText) && !by('Use this disk') && !by('Open its files'), 'a disk that cannot be read is not called free', $('main').innerText);
	Object.assign(nas.hello, { phase: 'setup' }); Object.assign(nas.state.conf, { ready: false, shares: [] });
	nas.state.scan = { data: 'none', mode: '', looking: false, modes: ['mirror'], disks: [old(1), dark(2)] };
	draft.erase = ''; draft.reach = 2; await start(); await wait(300); stepDisks(true); await wait(200);
	ok(by('Keep my files') && /Disk 2 cannot be read at an important place, and may have files/.test($('main').innerText) && W.scrollWidth <= W.clientWidth, 'nor in the setup', $('main').innerText);
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
