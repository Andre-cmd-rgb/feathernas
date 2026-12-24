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
// Files: a test puts a function here that gets the request and returns the lines of the answer
nas.files = () => [{ ok: false, text: 'There are no files in this test.' }];
// The answer comes in pieces that end in the middle of a line, as from a real network
nas.lines = lines => {
	const b = new TextEncoder().encode(lines.map(l => (typeof l === 'string' ? l : JSON.stringify(l)) + '\n').join(''));
	const size = Math.max(7, Math.ceil(b.length / 9));
	let i = 0;
	return new Response(new ReadableStream({ pull(c) { if (i >= b.length) return c.close(); c.enqueue(b.slice(i, i += size)); } }));
};
let ms = 1000;
window.fetch = async (url, o) => {
	const path = url.replace('/api/', '');
	asked.push(path);
	if (nas.slow) await new Promise(r => setTimeout(r, nas.slow));
	const copy = x => JSON.parse(JSON.stringify(x));
	if (path === 'files') return nas.lines(await nas.files(o.body, o.signal));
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
