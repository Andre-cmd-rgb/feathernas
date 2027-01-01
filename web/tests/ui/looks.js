// The looks of the page. First choosing one, in the Settings and in the setup. Then every page in both of them, dark and
// light, in four windows: can all text be read, and does nothing stick out? For that the page runs again in frames
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const root = document.documentElement, worn = () => root.dataset.look, marked = () => $('[name=look]:checked')?.value, click = look => { $('#look-' + look).focus(); $('#look-' + look).click(); };
	const stores = a => { if (a.startsWith('look ')) nas.hello.look = nas.state.conf.look = a.slice(5); return { ok: true, text: '' }; };
	const bar = document.createElement('meta'); bar.name = 'theme-color'; document.head.append(bar);
	const seen = []; new MutationObserver(() => seen.push(worn())).observe(root, { attributeFilter: ['data-look'] });
	await wait(500);

	await one('settings', async () => {
		ok(worn() === 'sunset', 'the look that the NAS says', worn());
		nas.says = stores; await go('settings'); ok(all('[name=look]').length === 2 && marked() === 'sunset', 'the Settings show both, and which one is worn', marked());
		const pictures = all('.mini').map(p => getComputedStyle(p).backgroundColor); ok(pictures[0] !== pictures[1], 'each picture has its own colours');
		nas.slow = 200; click('midnight'); ok(worn() === 'midnight', 'the page changes at once'); nas.slow = 0; await wait(900);
		ok(sent.at(-1) === 'look midnight' && worn() === 'midnight' && marked() === 'midnight', 'and the NAS keeps it', [sent.at(-1), worn(), marked()]); ok(document.activeElement.id === 'look-midnight', 'the keyboard stays where it was', document.activeElement.id);
		ok(bar.content === getComputedStyle(root).getPropertyValue('--card'), 'a phone colours its own bars like the page', bar.content);
		nas.says = () => ({ ok: false, text: 'The NAS could not store that.' }); click('sunset'); await wait(300); ok(worn() === 'midnight' && marked() === 'midnight' && /could not store/.test($('#toasts').textContent), 'what cannot be stored goes back and says so', [worn(), marked()]);
		// Three clicks before the first answer, and in between the page asks for everything again
		nas.says = stores; nas.slow = 400; seen.length = 0; click('sunset'); click('midnight'); nas.live.rev += 'l'; await wait(100); click('sunset'); await wait(3500); nas.slow = 0;
		ok(sent.at(-1) === 'look sunset' && worn() === 'sunset' && marked() === 'sunset', 'after quick clicks the last one counts', [sent.slice(-3), worn(), marked()]); ok(new Set(seen).size < 3 && seen.lastIndexOf('midnight') <= 1, 'and no other look flashes up', seen);
		nas.hello.look = nas.state.conf.look = 'midnight'; nas.live.rev += 'm'; await wait(2600); ok(worn() === 'midnight' && marked() === 'midnight', 'a choice from another device arrives by itself', [worn(), marked()]);
	});
	await one('signing in', async () => {
		nas.out = true; await wait(2600); ok($('input[type=password]') && worn() === 'midnight', 'the sign-in has the same look', worn());
		nas.hello.look = 'sunset'; await start(); ok(worn() === 'sunset', 'also when somebody has changed it since', worn()); nas.out = false;
	});
	await one('setup', async () => {
		nas.hello.phase = 'setup'; Object.assign(nas.state.conf, { ready: false, shares: [], look: 'sunset' }); nas.state.scan = { data: 'none', mode: '', looking: true, modes: [], disks: [] };
		draft.reach = 0; await start(); await wait(300); ok(/Name your NAS/.test($('h1').textContent) && marked() === 'sunset', 'the setup asks for it, and one is already chosen', [$('h1').textContent, marked()]);
		ok(document.activeElement.type !== 'radio', 'the name comes first'); sent.length = 0; click('midnight'); await wait(300); ok(sent.join() === 'look midnight' && worn() === 'midnight', 'a click is enough', sent);
		by('Next').click(); await wait(500); ok(/Looking for disks/.test($('h1').textContent) && worn() === 'midnight', 'and it goes on as before', $('h1').textContent); by('Back').click(); await wait(200); ok(marked() === 'midnight', 'going back shows what was chosen', marked());
	});
	document.getElementById('app').hidden = true; nas.away = true;
	// The frames have their own sizes, so once is enough
	if (innerWidth > 1000 && innerWidth < 1700) for (const look of LOOKS) for (const dark of [true, false]) await one(look, () => Promise.all([[360, 740], [1280, 800], [1920, 1080], [2560, 1300]].map(size => pages(look, dark, size))));
}

// One look in one window
async function pages(look, dark, [w, h]) {
	const name = `${look}, ${dark ? 'dark' : 'light'}, ${w} wide: `, wide = [], weak = [], { W, nas: n, run, open, end: close } = await framed([w, h], { look, dark, out: true });
	let texts = 0, least = 21;
	const look2 = async page => {
		await still(W);
		const D = W.document, over = D.documentElement.scrollWidth - D.documentElement.clientWidth;
		if (over > 0) wide.push([page, over, [...D.querySelectorAll('#app *')].filter(e => e.getBoundingClientRect().right > D.documentElement.clientWidth + 1).slice(0, 3).map(e => e.tagName + '.' + e.className)]);
		for (const [text, k, colours] of contrasts(W)) { texts++; least = Math.min(least, k); if (k < 4.5) weak.push([page, text.slice(0, 40), +k.toFixed(2), ...colours]); }
	};
	const until = async q => { for (let i = 0; i < 100 && !W.document.querySelector(q); i++) await wait(50); await wait(150); };
	await look2('sign-in');
	ok(!W.document.querySelector('nav') && W.document.documentElement.dataset.look === look, name + 'signing in');
	const rows = ['Holidays', 'Letters from the insurance about the car'].map(x => ['d', x, 1798106400, 0]).concat([['f', 'beach.jpg', 1798106400, 5e6], ['f', 'A film with a rather long name that somebody has made.mp4', 1798106400, 5e9]]);
	n.files = () => [{ can: 'write', bin: true, free: 5e11, rights: { own: true, from: '', access: { dad: 'read', robin: 'write' }, shut: {}, rules: null, unknown: 0 } }, ...rows, { ok: true }];
	Object.assign(n.live, { volumes: [[8.6e11, 9e11]], job: { name: 'usb', state: 'run', percent: 40, text: 'Copying the USB stick', at: 5 } }); n.live.arrays[0].work = null; n.out = false;
	n.loads = LOADS(); n.live.loading = 4; run('start()'); await until('nav'); await wait(1200); await look2('home at work'); n.live.job = null; await wait(1200);
	const tall = () => W.document.documentElement.scrollHeight;
	n.live.volumes = [[2e11, 9e11]]; n.live.rev = 'a'; await wait(1200); await look2('home');
	if (w > 1000) ok(tall() <= h, name + 'Home fits', [tall(), h]);
	const cut = [...W.document.querySelectorAll('.says *, .num, .store p, .speeds span')].filter(e => e.checkVisibility() && e.scrollWidth > e.clientWidth + 1 && W.getComputedStyle(e).display !== 'inline').map(e => e.textContent); ok(!cut.length, name + 'nothing beside a number is cut off', cut);
	W.document.querySelector('#ring-mem').click(); await wait(200); await look2('a curve'); ok(W.document.querySelector('.peek').getBoundingClientRect().bottom <= h + 1, name + 'the curve of a ring is on the screen'); run('closeAll()');

	// Four things that need attention, and one to know
	const note = 'The NAS restarted by itself on 24 December at 11:23, because the system had crashed.';
	n.state.disks.push({ dev: 'sdc', seq: '9', bytes: 6.4e10, model: 'DataTraveler 3.0', bay: null, usb: true, health: null, parts: [['sdc1', 3.2e10], ['sdc2', 3.2e10]] });
	Object.assign(n.live, { volumes: [[8.6e11, 9e11]], fan: false, chip: 85, alerts: ['The fan is slower than it should be. Clean it.', note], notes: [note], rev: 'b' }); n.live.arrays[0].working = 1; await wait(1300); await look2('home with warnings');
	ok(/^4 things/.test(W.document.querySelector('h1').textContent), name + 'four warnings', W.document.querySelector('h1').textContent);
	for (const p of ['disks', 'folders', 'people', 'settings']) { await open(p); await look2(p); }
	await open('downloads'); await until('.load'); await look2('downloads'); n.loads.state = 'waiting'; n.loads.vpn.state = 'down'; await wait(2300); await look2('downloads that wait'); n.loads.network = 'open'; n.loads.state = 'offline'; await wait(2300); await look2('downloads without internet');
	W.document.getElementById('add').click(); await wait(200); await look2('a new download'); W.document.querySelector('dialog .input.to').click(); await wait(300); await look2('where it goes'); run('closeAll()'); n.loads.state = 'off'; n.loads.network = 'none'; await until('#set-up'); await look2('downloads are off'); W.document.getElementById('set-up').click(); await until('.route'); await look2('downloads, setting up'); n.loads = null;
	await open('folders/Photos'); W.document.getElementById('files').dispatchEvent(new W.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true })); await wait(300); await look2('files');
	ok(W.document.querySelector('.file[aria-selected=true]'), name + 'a file is selected', W.document.getElementById('files').innerText.slice(0, 200));
	await open('folders/%3Ausb-sdc2-9'); await wait(300); await look2('a USB stick'); ok(/DataTraveler 3\.0, part 2/.test(W.document.querySelector('h1').textContent), name + 'a USB stick', W.document.querySelector('h1').textContent);
	await open('people'); run("addPerson(['Photos']); say('The NAS could not store that.', 'bad')"); await wait(300); await look2('a window'); W.document.querySelector('dialog .pick')?.click(); await wait(200); await look2('a list'); run('closeAll()');
	// The buttons of a window side by side, also on a phone: the longer one gets more room
	n.state.update = { version: '202701010000', notes: '' }; n.state.conf.other_version = '202611010000'; n.live.rev = 'b2'; await wait(2300); await open('settings');
	for (const id of ['install', 'undo', 'restart', 'off']) { W.document.getElementById(id).click(); await wait(200); const cut = [...W.document.querySelectorAll('dialog .foot .btn')].filter(b => b.scrollWidth > b.clientWidth); ok(W.document.querySelector('dialog .foot') && !cut.length, name + 'all words of the buttons can be read: ' + id, cut.map(b => b.textContent)); run('closeAll()'); }
	n.state.update = {}; delete n.state.conf.other_version;
	await open('settings'); run('changePassword()'); await wait(200); W.document.querySelector('dialog .main').click(); await wait(200); ok(W.document.querySelector('dialog .error:not(:empty)'), name + 'a mistake is shown'); await look2('a mistake'); run('closeAll()');
	W.document.body.append(...['tailscale-js', 'tailscale-css'].map(id => W.document.importNode(document.getElementById(id), true)));
	const far = { on: true, state: 'connected', text: '', url: 'https://login.tailscale.com/a/1', name: 'nas.tail1234.ts.net', address: '100.100.1.2', account: 'you@example.com', expires: 1, online: false, server: '', says: 'Needs attention', worry: 'The key ends in 5 days.', here: '', home: '' };
	n.state.conf.can_tailscale = true; n.live.tailscale = { on: false }; n.live.rev = 'c'; await until('#tailscale'); await wait(2300); W.document.getElementById('tailscale').click(); await until('#tail-on'); await look2('Tailscale is off');
	for (const t of [{ ...far, state: 'login' }, far, { ...far, url: '' }, { ...far, state: 'expired', url: '' }, { ...far, state: 'failed', url: '', text: 'There is no internet.' }]) { n.live.tailscale = t; await wait(2300); await look2('Tailscale: ' + t.state); } ok(/There is no internet/.test(W.document.querySelector('dialog').innerText), name + 'the window for Tailscale'); run('closeAll()');
	run("me.phase = 'setup'; stepName()"); await wait(200); await look2('setup');
	ok(!wide.length, name + 'nothing is wider than the window', wide); ok(!weak.length && texts > 150, name + `all text can be read (${texts} texts, the weakest ${least.toFixed(1)} to 1)`, weak.slice(0, 6));
	close(name);
}

const mixed = new Map();
// [text, contrast, [colour, background]] of all text that is shown. A background of several colours counts with its worst one
function contrasts(W) {
	// Whatever way a colour is written: paint it and look
	const pen = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', { willReadFrequently: true });
	const rgba = c => { if (!mixed.has(c)) { pen.clearRect(0, 0, 1, 1); pen.fillStyle = c; pen.fillRect(0, 0, 1, 1); const d = pen.getImageData(0, 0, 1, 1).data; mixed.set(c, [d[0], d[1], d[2], d[3] / 255]); } return mixed.get(c); };
	const colours = s => (s.match(/(rgba?|color|oklab|oklch|lab|lch)\([^()]*\)/g) || []).map(rgba);
	const blend = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
	const light = c => { const p = i => { const v = c[i] / 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }; return .2126 * p(0) + .7152 * p(1) + .0722 * p(2); };
	const known = new Map();
	const behind = e => {
		if (!e) return [[255, 255, 255, 1]];
		if (known.has(e)) return known.get(e);
		const s = W.getComputedStyle(e), [c] = colours(s.backgroundColor), plain = c[3] === 1 ? [c] : behind(e.matches('dialog') ? null : e.parentElement).map(b => blend(c, b));
		const all = plain.concat(colours(s.backgroundImage).flatMap(g => plain.map(b => blend(g, b))));
		known.set(e, all);
		return all;
	};
	const out = [], walk = W.document.createTreeWalker(W.document.body, 4);
	const add = (e, text) => {
		const s = W.getComputedStyle(e), box = e.getBoundingClientRect();
		if (!text.trim() || !box.width || !box.height || s.visibility === 'hidden' || e.closest('script, style, .sr, [aria-busy=true]') || !e.checkVisibility()) return;
		let [c] = colours(e.closest('svg') ? s.fill : s.color), dim = 1;
		for (let p = e; p; p = p.parentElement) dim *= W.getComputedStyle(p).opacity;
		if (!dim) return;
		c = [...c.slice(0, 3), c[3] * dim];
		const worst = behind(e).map(b => { const [x, y] = [light(blend(c, b)), light(b)]; return [(Math.max(x, y) + .05) / (Math.min(x, y) + .05), b]; }).sort((a, b) => a[0] - b[0])[0];
		out.push([text.trim(), worst[0], [c.map(x => Math.round(x)).join(), worst[1].map(Math.round).join()]]);
	};
	while (walk.nextNode()) add(walk.currentNode.parentElement, walk.currentNode.data);
	W.document.querySelectorAll('input:not([type=radio], [type=checkbox])').forEach(e => add(e, e.value));
	return out;
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
