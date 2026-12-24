#!/bin/bash
# The parts of the page in a real browser: dropdown, windows, fields, messages, progress and numbers. The
# page's own code and style run against a made-up NAS, once in a wide window and once as on a phone.
# Nothing is shown and nothing leaves this computer: the page is a local file.
#   tests/ui_parts.sh [BROWSER]     Chrome, Chromium or Edge; found by itself if it is in a usual place
#   PAGE=FILE tests/ui_parts.sh     only writes the test page. Open it in any browser, the result is at the bottom
set -eu
cd "$(dirname "$0")/.."
browser=${1:-} PAGE=${PAGE:-}
for b in chromium chromium-browser google-chrome "/c/Program Files/Google/Chrome/Application/chrome.exe" "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"; do
	[ -n "$browser" ] || ! command -v "$b" > /dev/null || browser=$b
done
[ -n "$browser$PAGE" ] || { echo "SKIPPED: no browser"; exit 0; }
t=$(mktemp -d)
trap 'rm -rf "${t:?}"' EXIT
{
	echo '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>'
	cat featherd/ui/app.css
	echo '</style><div id="app"></div><pre id="log" hidden></pre><script>'
	cat << 'X'
{
// The NAS. `nas` is what it says, `sent` is what it was told. In a block, so that no name meets one of the page
const sent = [], asked = [], log = [];
window.T = { sent, asked, log };
const disk = n => ({ dev: 'sd' + 'ab'[n - 1], seq: String(n), bytes: 1e12, model: 'ST1000VX000', bay: n, usb: false, health: { health: 'good', hours: 100, temp: 30, moved: 0, waiting: 0 } });
const nas = {
	slow: 0, says: () => ({ ok: true, text: '' }),
	hello: { ok: true, phase: 'ready', first_start: false, name: 'nas', address: '10.0.0.5', user: 'robin', token: 't' },
	live: { up: 9e5, cpu: [10, 100], memory: [63488, 507904, 399000], net: { rx: 0, tx: 0, link: 1, speed: 1000 }, volumes: [[2e11, 9e11]], chip: 50, fan: true,
		arrays: [{ name: 'md0', level: 'raid1', places: 2, working: 2, failed: [], disks: ['sda', 'sdb'], work: { kind: 'resync', done: 315, minutes: 122 } }],
		sleep: {}, alerts: [], job: null, rev: '1' },
	state: { now: 1798110000, check: null, trial: false, update: {}, disks: [disk(1), disk(2)],
		scan: { data: 'ok', mode: 'mirror', modes: [], looking: false, disks: [{ ...disk(1), state: 'member' }, { ...disk(2), state: 'member' }] },
		conf: { owner: 'robin', ready: true, name: 'nas', network: null, sharing: true, can_rescue: true, can_update: true, can_bin: true, can_address: true, users: ['dad', 'robin'], version: '2026.12.24.7', release: '', built: 1798000000,
			shares: [{ name: 'Photos', path: '/srv/data/Photos', editable: true, custom: false, guest: false, bin: true, access: { dad: 'read', robin: 'write' } }] } },
};
T.nas = nas;
let ms = 1000;
window.fetch = async (url, o) => {
	const path = url.replace('/api/', '');
	asked.push(path);
	if (nas.slow) await new Promise(r => setTimeout(r, nas.slow));
	const copy = x => JSON.parse(JSON.stringify(x));
	return { status: 200, ok: true, json: async () => {
		if (path === 'hello') return copy(nas.hello);
		if (path === 'button') return { ok: true, id: 'me', button: 'waiting' };
		if (path === 'live') { ms += 1000; return { ms, ...copy(nas.live) }; }
		if (path === 'state') return { ...copy(nas.state), now: nas.state.now + ms };
		const f = new URLSearchParams(o.body), a = f.getAll('a').join(' ');
		sent.push([a, ...f.getAll('s')].join(' | '));
		return nas.says(a);
	} };
};
addEventListener('error', e => log.push('FAILED   error: ' + e.message));
addEventListener('unhandledrejection', e => log.push('FAILED   error: ' + e.reason?.stack));
}
</script><script>
X
	cat featherd/ui/app.js
	cat << 'X'
</script><script>
{
const { nas, sent, asked, log } = T;
const disk = n => nas.state.scan.disks[n - 1];
const wait = t => new Promise(r => setTimeout(r, t));
const $ = q => document.querySelector(q), all = q => [...document.querySelectorAll(q)];
const ok = (yes, what, more) => log.push((yes ? 'ok       ' : 'FAILED   ') + what + (yes || more === undefined ? '' : ': ' + JSON.stringify(more)));
const by = (text, root = all('dialog').pop() || document) => [...root.querySelectorAll('button,a,label')].find(b => (b.getAttribute('aria-label') || b.textContent).trim() === text);
const key = k => { const e = new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }); document.activeElement.dispatchEvent(e); return e.defaultPrevented; };
const type = (el, text) => { el.focus(); el.value = text; el.dispatchEvent(new Event('input', { bubbles: true })); };
const go = async p => { location.hash = p; await wait(100); };
const near = (a, b) => Math.abs(a - b) < 1;
const inWindow = el => { const r = el.getBoundingClientRect(); return r.left > -1 && r.top > -1 && r.right < innerWidth + 1 && r.bottom < innerHeight + 1; };
const phone = innerWidth < 700;

async function test() {
	await wait(500);
	// Home: numbers and progress
	const rings = all('.ring').map(r => r.innerText.replace(/\s+/g, ' '));
	ok(rings[2].includes('62 MB programs') && rings[2].includes('390 MB speeds up files'), 'memory shows programs and files', rings[2]);
	ok(/Copying your disks for the first time/.test($('main').innerText) && /2 hours left/.test($('main').innerText) && /31 % done\. You can use the NAS meanwhile/.test($('main').innerText), 'the first copy is shown with the time it needs');
	ok($('h1').textContent === 'Everything is fine', 'and nothing is wrong');
	const node = $('.ring'), before = asked.length;
	await wait(5000);
	ok($('.ring') === node, 'the page is not drawn again while only numbers change');
	ok(asked.slice(before).every(p => p === 'live') && asked.length - before <= 6, 'one small request per second', asked.slice(before));
	nas.live.memory = [63488, 507904];
	nas.live.arrays[0].work = null;
	await wait(1500);
	ok(/62\sMB of 496\sMB/.test(all('.ring')[2].innerText), 'memory also works without the third number');
	ok(!/first time/.test($('main').innerText), 'the progress goes away when the copy is done');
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
	const okFor = text => all('main button').find(b => /^OK/.test(b.getAttribute('aria-label')) && (all('.worry').length < 2 || b.closest('.row').innerText.includes(text)));
	await say([], [crash]);
	ok($('h1').textContent === 'Everything is fine' && $('main').innerText.split(crash).length === 2 && !$('main svg path[d="M8 .9L15.6 15H.4z"]'), 'a restart that is over is a calm note, shown once', $('.top').innerText);
	await say(['The fan is slow. Clean it.'], [crash, power]);
	ok($('h1').textContent === 'One thing needs your attention' && all('.worry').length === 3, 'notes do not count as worries', $('h1').textContent);
	sent.length = 0; nas.slow = 300; okFor('crashed').click(); await wait(100);
	ok(all('.worry').length === 2 && document.activeElement === $('main'), 'OK puts a note away at once');
	await wait(500); nas.slow = 0;
	ok(sent.join() === 'note read ' + crash, 'and the NAS gets exactly this text', sent);
	nas.says = () => ({ ok: false, text: 'It did not work.' });
	await say([], [power]); okFor('').click(); await wait(300);
	ok($('main').innerText.includes('lost its power') && /It did not work/.test($('#toasts').textContent), 'it comes back if the NAS could not delete it');
	nas.says = () => ({ ok: true, text: '' }); all('#toasts button').forEach(b => b.click());
	okFor('').click(); await say([], []);
	ok($('h1').textContent === 'Everything is fine' && /has been on for/.test($('main').innerText), 'and then nothing is left');

	await say(['The disks do not accept anything new. Files that were saved in the last minutes may be missing. Copy what is important to another computer, then restart the NAS.', 'Another one.'], []);
	ok(all('.worry').every(w => w.getBoundingClientRect().right <= innerWidth), 'a long message stays on the screen');
	await say([], []);

	// A disk that has stopped working
	nas.live.arrays[0].working = 1; nas.live.arrays[0].disks = ['sda']; nas.state.scan.disks[1].failed = 1798100000; nas.live.rev = '3a';
	await say(['Disk 2 stopped working on 24 December. Replace it, or try it again.'], []); await wait(1000);
	ok($('h1').textContent === 'Disk 2 stopped working on 24 December' && /only one copy/.test($('.top').innerText), 'one message for a disk that failed, not two', $('.top').innerText);
	sent.length = 0; by('Try again').click(); await wait(50);
	ok(!sent.length && /It has failed once\. It is safer to replace it\./.test($('dialog').textContent), 'trying it again warns first');
	key('Escape'); await go('disks'); await wait(300);
	ok(/Stopped working/.test($('main').innerText) && by('Try again'), 'the disk says so too, with the same button');
	by('Try again').click(); await wait(50); by('Try again').click(); await wait(300);
	ok(sent.filter(s => s !== 'disks scan').join() === 'disks retry' && !$('dialog'), 'and it is tried', sent);
	nas.live.arrays[0].working = 2; nas.live.arrays[0].disks = ['sda', 'sdb']; nas.state.scan.disks[1].failed = null; nas.live.rev = '3b'; await say([], []); await wait(1500);

	// Looking for updates without internet
	const looked = async update => { nas.state.update = { version: '', checked: nas.state.now, ...update }; nas.live.rev += 'u'; await wait(2500); return $('main').innerText; };
	await go('settings');
	ok(/Nothing newer on 24 December 2026/.test(await looked({ online: true })), 'nothing newer');
	const day1 = await looked({ online: false, worked: nas.state.now - 5 * 86400 });
	ok(/Could not look for updates\. Last time it worked: 19 December 2026/.test(day1) && !/Nothing newer/.test(day1), 'without internet it does not say that nothing is newer', day1);
	ok(/It has never worked so far: the NAS needs internet for this/.test(await looked({ online: false, worked: 0 })), 'never so far');
	await go('home');
	ok($('h1').textContent === 'Everything is fine', 'no worry in the first two weeks');
	await looked({ online: false, worked: nas.state.now - 15 * 86400 });
	ok($('h1').textContent === 'Could not look for updates' && $('main svg path[d="M8 .9L15.6 15H.4z"]'), 'a warning after that', $('h1').textContent);
	await looked({});

	// Window and dropdown
	await go('folders');
	by('Change Photos').focus();
	by('Change Photos').click();
	await wait(300);
	const d = $('dialog');
	ok(d && d.matches(':modal') && d.contains(document.activeElement) && $('#' + d.getAttribute('aria-labelledby')).textContent === 'Photos', 'a window opens, has a name and the focus');
	ok(!all('select,input[type=checkbox]:not([role=switch]),[title]').length, 'nothing of the browser’s own');
	const buttons = [...d.querySelectorAll('button')], last = buttons.at(-1), first = buttons[0];
	last.focus(); ok(key('Tab') && document.activeElement === first, 'Tab goes round inside the window');
	document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true }));
	ok(document.activeElement === last, 'and back');
	const dad = by('Access for dad: Can open'), top = d.getBoundingClientRect().top;
	dad.focus(); key('ArrowDown'); await wait(300);
	const menu = $('.menu'), at = () => document.activeElement.querySelector('span')?.firstChild.textContent;
	ok(dad.getAttribute('aria-expanded') === 'true' && document.activeElement.getAttribute('role') === 'option' && document.activeElement.getAttribute('aria-selected') === 'true' && at() === 'Can open', 'the dropdown opens at the present choice');
	ok(getComputedStyle(menu, '::backdrop').backgroundColor.endsWith(', 0)') === !phone, 'on a big screen it does not darken what is behind it');
	ok(inWindow(menu) && near(d.getBoundingClientRect().top, top), 'inside the window of the browser, and nothing else moves');
	ok(phone === near(menu.getBoundingClientRect().bottom, innerHeight), phone ? 'as a sheet from below' : 'under its button');
	key('ArrowDown'); key('ArrowDown'); const end = at(); key('Home'); const home = at(); key('End'); key('ArrowUp');
	ok(end === 'Can change' && home === 'No access' && at() === 'Can open', 'arrows, Home and End', [end, home, at()]);
	for (const c of 'can c') key(c);
	const typed = at(); await wait(800); key('N');
	ok(typed === 'Can change' && at() === 'No access', 'typing finds', [typed, at()]);
	key('Escape'); await wait(50);
	ok(!$('.menu') && $('dialog') && document.activeElement === dad && dad.value === 'read' && dad.getAttribute('aria-expanded') === 'false', 'Escape closes only the list and changes nothing');
	key('Enter'); dad.click(); await wait(50); key('End'); key('Enter'); await wait(50);
	ok(dad.value === 'write' && dad.getAttribute('aria-label') === 'Access for dad: Can change', 'Enter chooses');
	d.dispatchEvent(new PointerEvent('pointerdown')); d.dispatchEvent(new MouseEvent('click'));
	ok($('dialog'), 'a press beside the window does not lose changes');

	// Saving: only what changed, once, and it says so
	type(d.querySelector('input'), 'Pictures');
	d.querySelector('[role=switch]').click();
	nas.slow = 400; sent.length = 0;
	by('Save').click(); by('Save').click(); await wait(250);
	ok(by('Save')?.getAttribute('aria-busy') === 'true', 'a slow answer shows on the button');
	nas.state.conf.shares[0].name = 'Pictures';
	await wait(2500); nas.slow = 0;
	ok(sent.join('; ') === 'share rename Photos Pictures; share access Pictures dad=write robin=write; share bin Pictures off', 'saving sends each change once', sent);
	ok(!$('dialog') && /Saved/.test($('#toasts').textContent) && document.activeElement === by('Change Pictures'), 'the window closes, a message comes, the focus is back');
	await wait(4500);
	ok(!$('#toasts').textContent, 'the message goes away');

	// Questions before anything that cannot be undone
	sent.length = 0;
	by('Change Pictures').click(); await wait(50); by('Empty it now').click(); await wait(50);
	ok(all('dialog').length === 2 && !sent.length && document.activeElement.textContent === 'Cancel', 'emptying the recycle bin asks first');
	nas.says = () => ({ ok: false, text: 'The disk is asleep.' });
	by('Empty it').click(); await wait(100);
	ok(all('dialog').length === 2 && /The disk is asleep/.test(all('dialog').pop().textContent), 'a mistake stays in the window');
	key('Escape'); key('Escape'); await wait(50);
	ok(!$('dialog'), 'Escape closes one window after the other');
	nas.says = a => a.startsWith('disks plan') ? { ok: true, text: JSON.stringify({ token: 'T1', disks: [{ ...disk(2), state: 'foreign', detail: 'ntfs' }] }) } : { ok: true, text: '' };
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
	nas.state.conf.release = 'v0.7'; nas.state.update = { version: '2027.01.03', release: 'v0.8', notes: 'New kernel' }; nas.live.rev = '5'; await wait(2500);
	ok(/v0\.7, built 24 December 2026/.test($('main').innerText) && /New: v0\.8, built 3 January 2027/.test($('main').innerText), 'releases are shown with name and day', $('main').innerText);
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
		await Promise.all($('.menu').getAnimations().map(a => a.finished));
		if (!inWindow($('.menu')) || $('.menu').getBoundingClientRect().height < 100) cut.push(css);
		key('Escape'); p.remove();
	}
	ok(!cut.length, 'a dropdown is never cut off', cut);
	const photos = nas.state.conf.shares[0];
	nas.state.conf.shares = [{ ...photos, name: 'Documents' }]; nas.live.rev = '5b'; await go('home'); await wait(1500);
	ok(phone || $('.copy code').scrollWidth <= $('.copy code').clientWidth, 'a normal address is shown in full');
	nas.state.conf.users[0] = 'maximilian-alexander-the-great1';
	nas.state.conf.shares = Array.from({ length: 8 }, (_, i) => ({ ...photos, name: 'Holiday pictures from Norway ' + i, access: { 'maximilian-alexander-the-great1': 'read', robin: 'write' } }));
	nas.live.rev = '6'; await wait(2500);
	const W = document.documentElement, out = [];
	for (const p of Object.keys(PAGES)) { await go(p); if (W.scrollWidth > W.clientWidth || all('main *').some(e => e.getBoundingClientRect().right > W.clientWidth + 1 && e.checkVisibility())) out.push(p); }
	ok(!out.length, 'no page is wider than the window, also with long names', out);
	await go('home');
	ok(all('.copy').length === 5 && /3 more folders/.test($('main').innerText) && all('.copy').every(b => b.closest('.row').getBoundingClientRect().height < 200), 'many folders and long names keep Home short', all('.copy').map(b => b.closest('.row').getBoundingClientRect().height));

	nas.state.conf.shares = [photos]; nas.live.rev = '7'; await go('people'); await wait(2500);
	ok(phone || W.scrollHeight <= innerHeight, 'a short page does not scroll', [W.scrollHeight, innerHeight]);
	// A large screen is used
	if (innerWidth >= 1700) {
		await go('home');
		const net = $('.netcard').getBoundingClientRect(), page = $('main').getBoundingClientRect();
		ok(innerHeight - net.bottom < 60 && W.scrollHeight <= innerHeight && innerWidth - net.right < 60 && net.height > 300, 'Home fills a large screen and does not scroll', [innerWidth, innerHeight, net.right, net.bottom, net.height, W.scrollHeight]);
		ok(all('main p, main small').every(e => e.getBoundingClientRect().width < 1000) && page.width > innerWidth * .8, 'and no line of text gets too long');
	}

	// The setup: the very first start of a NAS says how long there is for the button, any other one does not
	for (const first of [true, false]) {
		Object.assign(nas.hello, { phase: 'claim', first_start: first, user: null, token: null });
		await start(); await wait(100);
		const [name, secret] = all('input');
		type(name, 'robin'); type(secret, 'long-enough'); by('Next').click(); await wait(100);
		const said = $('main').innerText;
		ok($('h1').textContent === 'Press the button on the NAS' && first === /for the first time\. If nobody presses the button within 15 minutes, it goes back to QNAP’s system\. Nothing is lost then: restart the NAS to try again\./.test(said), first ? 'the very first start says how long there is' : 'a later start does not', said);
		ok(W.scrollWidth <= W.clientWidth, 'and it fits');
	}
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
</script>
X
} > "$t/page.html"
[ -z "$PAGE" ] || { sed 's/<pre id="log" hidden>/<pre id="log" style="margin:8rem 1rem">/' "$t/page.html" > "$PAGE"; exit 0; }
win() { if command -v cygpath > /dev/null; then cygpath -m "$1"; else echo "$1"; fi; }
page=$(win "$t/page.html")
bad=0
for size in 1280,800 500,740 2560,1440; do
	"$browser" --headless --disable-gpu --no-first-run --no-sandbox --user-data-dir="$(win "$t/profile-$size")" --window-size=$size \
		--virtual-time-budget=180000 --dump-dom "file:///${page#/}" 2> /dev/null | tr -d '\r' > "$t/dom"
	sed -n '/<pre id="log"/,/^END/p' "$t/dom" | sed 's/<[^>]*>//g' > "$t/log"
	echo "--- window of ${size/,/ x }"
	grep -E '^(ok|FAILED|    at) ' "$t/log" || true
	grep -q "^END" "$t/log" || echo "FAILED   the test did not come to its end"
	if grep -q '^FAILED' "$t/log" || ! grep -q '^END' "$t/log"; then bad=1; fi
done
[ $bad = 0 ] && echo "all parts work" || { echo "FAILED"; exit 1; }
