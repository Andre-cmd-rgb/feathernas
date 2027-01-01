{
// The NAS. `nas` is what it says, `sent` is what it was told. In a block, so that no name meets one of the page
const sent = [], asked = [], log = [];
window.T = { sent, asked, log };
const disk = n => ({ dev: 'sd' + 'ab'[n - 1], seq: String(n), bytes: 1e12, model: 'ST1000VX000', bay: n, usb: false, health: { health: 'good', hours: 100, temp: 30, moved: 0, waiting: 0 } });
const nas = {
	slow: 0, says: () => ({ ok: true, text: '' }),
	hello: { ok: true, phase: 'ready', first_start: false, name: 'nas', look: 'sunset', address: '10.0.0.5', user: 'robin', token: 't' },
	live: { up: 9e5, cpu: [10, 100], memory: [63488, 507904, 399000], net: { rx: 0, tx: 0, link: 1, speed: 1000 }, volumes: [[2e11, 9e11]], chip: 50, fan: true,
		arrays: [{ name: 'md0', level: 'raid1', places: 2, working: 2, failed: [], disks: ['sda', 'sdb'], work: { kind: 'resync', done: 315, minutes: 122 } }],
		sleep: {}, alerts: [], job: null, rev: '1' },
	state: { now: 1798110000, check: null, trial: false, update: {}, disks: [disk(1), disk(2)],
		scan: { data: 'ok', mode: 'mirror', modes: [], looking: false, disks: [{ ...disk(1), state: 'member' }, { ...disk(2), state: 'member' }] },
		conf: { owner: 'robin', ready: true, name: 'nas', look: 'sunset', usb: 'button', signing: 'always', network: null, sharing: true, can_rescue: true, can_update: true, can_bin: true, can_address: true, users: ['dad', 'robin'], version: '2026.12.24.7', release: '', built: 1798000000,
			shares: [{ name: 'Photos', path: '/srv/data/Photos', editable: true, custom: false, bin: true, access: { dad: 'read', robin: 'write' } }] } },
};
T.nas = nas;
// Files: a test puts a function here that gets the request and returns the lines of the answer
nas.files = () => [{ ok: false, text: 'There are no files in this test.' }];
// The answer comes in pieces that end in the middle of a line, as from a real network. A number among the lines: so many ms without anything.
// What the page has broken off does not come any more
nas.lines = (lines, signal) => {
	const text = l => (typeof l === 'string' ? l : JSON.stringify(l)) + '\n', pause = lines.findIndex(l => typeof l === 'number');
	const pieces = all => { const b = new TextEncoder().encode(all.map(text).join('')), size = Math.max(7, Math.ceil(b.length / 9)); return Array.from({ length: Math.ceil(b.length / size) }, (_, i) => b.slice(i * size, (i + 1) * size)); };
	const all = pause < 0 ? pieces(lines) : [...pieces(lines.slice(0, pause)), lines[pause], ...pieces(lines.slice(pause + 1))];
	return new Response(new ReadableStream({ start(c) { signal?.addEventListener('abort', () => c.error(signal.reason)); }, async pull(c) {
		if (typeof all[0] === 'number') await new Promise(done => setTimeout(done, all.shift()));
		if (!all.length) return c.close();
		c.enqueue(all.shift());
	} }));
};
// What it has written down for the graphs: lists of [tx, rx, cpu, mem, chip, d1, d2] as in past.rs, the newest last. null: not known.
// In `day`, every second one has the highest values
nas.short = nas.day = [];
T.past = (points, step) => {
	const n = new Uint16Array(points.flat().map(x => x ?? 65535));
	return { ms: nas.ms, step, age: 0, data: btoa(String.fromCharCode(...new Uint8Array(n.buffer))) };
};
// `ms`: how long it has been on. `away`: it does not answer. `out`: nobody is signed in. `each`: before every answer to "live"
Object.assign(nas, { ms: 1000, away: false, out: false, each() {} });
// As a real one does it: everything that counts begins at 0 again, also the numbers of the disks, and nobody is signed in
nas.restart = async time => {
	nas.away = true;
	await new Promise(r => setTimeout(r, time));
	Object.assign(nas, { ms: 0, away: false, out: true });
	Object.assign(nas.live, { up: 40, cpu: [1, 10], job: null, rev: nas.live.rev + 'r', net: { ...nas.live.net, rx: 0, tx: 0 } });
};
// Downloads as in web/README.md: a test puts the answer here. null: a system without them. `load`: what was asked for, returns the answer
nas.loads = null;
nas.second = nas.stick = nas.tailscale = nas.repair = 200;
nas.load = () => ({ ok: true, text: '' });
window.fetch = async (url, o) => {
	// `second`: the status of its script, 0 if the NAS does not answer
	if (url.startsWith('/downloads-') && nas.second !== 200) { asked.push('second'); if (!nas.second) throw new TypeError('Failed to fetch'); return { ok: false, status: nas.second, text: async () => '' }; }
	if (url.startsWith('/downloads-')) return { ok: true, status: 200, text: async () => 'const SECOND = ' + JSON.stringify(document.getElementById('second-css').textContent) + ';\n' + document.getElementById('second').textContent };
	// What copies from a USB stick, the window for Tailscale, and the steps for a broken disk. `stick`, `tailscale`, `repair`: the status of the script, 0 if the NAS does not answer
	for (const [name, css, js] of [['stick', 'stick-css', 'stick'], ['tailscale', 'tailscale-css', 'tailscale-js'], ['repair', '', 'repair-js']]) if (url.startsWith('/' + name + '-')) {
		asked.push(name);
		if (!nas[name]) throw new TypeError('Failed to fetch');
		return { ok: nas[name] === 200, status: nas[name], text: async () => 'const ' + name.toUpperCase() + ' = ' + JSON.stringify(document.getElementById(css)?.textContent || '') + ';\n' + document.getElementById(js).textContent };
	}
	const path = url.replace('/api/', '');
	asked.push(path);
	if (nas.slow) await new Promise(r => setTimeout(r, nas.slow));
	if (nas.away) throw new TypeError('Failed to fetch');
	// A NAS without power says nothing at all, not even that
	if (nas.silent) await new Promise((_, no) => { o?.signal?.addEventListener('abort', () => no(o.signal.reason)); });
	const copy = x => JSON.parse(JSON.stringify(x));
	if (nas.out && !['hello', 'button', 'login'].includes(path)) return { status: 401, ok: false, json: async () => ({ ok: false, text: 'Sign in first.' }) };
	// Somebody has signed in again in another tab: this page has a cookie that counts, and an old token
	if (nas.newer && ['do', 'files', 'logout'].includes(path) && o.headers?.['X-Feather-Token'] !== nas.hello.token) return { status: 403, ok: false, json: async () => ({ ok: false, text: 'This page is out of date. Load it again.' }) };
	if (path === 'torrent') return { status: 200, ok: true, json: async () => nas.load({ do: 'file', name: o.body.name, to: o.headers['X-Feather-File'] }) };
	if (path === 'files') return nas.lines(await nas.files(o.body, o.signal), o.signal);
	return { status: 200, ok: true, json: async () => {
		if (path === 'login' && nas.wrong) return { ok: false, text: 'Name or password is wrong.' };
		if (path === 'login') nas.out = false;
		if (path === 'hello' || path === 'login') return { ...copy(nas.hello), ...(nas.out && { user: null, token: null }) };
		if (path === 'button') return { ok: true, id: 'me', button: 'waiting' };
		if (path.startsWith('past')) return T.past(path === 'past/day' ? nas.day : nas.short, path === 'past/day' ? 60000 : 2000);
		if (path === 'live') { nas.ms += 1000; nas.each(); return { ms: nas.ms, ...copy(nas.live) }; }
		if (path === 'downloads') return !nas.loads ? { ok: false, text: 'There is nothing here.' } : o.body ? nas.load(Object.fromEntries(o.body)) : copy(nas.loads);
		if (path === 'state') return { ...copy(nas.state), downloads: !!nas.loads, now: nas.state.now + nas.ms };
		const f = new URLSearchParams(o.body), a = f.getAll('a').join(' ');
		sent.push([a, ...f.getAll('s')].join(' | '));
		return nas.says(a);
	} };
};
addEventListener('error', e => log.push('FAILED   error: ' + e.message));
addEventListener('unhandledrejection', e => log.push('FAILED   error: ' + e.reason?.stack));
}
