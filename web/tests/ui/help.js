{
const { nas, sent, asked, log } = T;
const disk = n => nas.state.scan.disks[n - 1];
const wait = t => new Promise(r => setTimeout(r, t));
const $ = q => document.querySelector(q), all = q => [...document.querySelectorAll(q)];
const ok = (yes, what, more) => log.push((yes ? 'ok       ' : 'FAILED   ') + what + (yes || more === undefined ? '' : ': ' + JSON.stringify(more)));
const by = (text, root = all('dialog').pop() || document) => [...root.querySelectorAll('button,a,label')].find(b => (b.getAttribute('aria-label') || (b.matches('[role=menuitem]') ? [...b.childNodes].find(n => n.nodeType === 3) : b).textContent).trim() === text);
const key = k => { const e = new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }); document.activeElement.dispatchEvent(e); return e.defaultPrevented; };
const type = (el, text) => { el.focus(); el.value = text; el.dispatchEvent(new Event('input', { bubbles: true })); };
const go = async p => { location.hash = p; await wait(100); };
const near = (a, b) => Math.abs(a - b) < 1;
const inWindow = el => { const r = el.getBoundingClientRect(); return r.left > -1 && r.top > -1 && r.right < innerWidth + 1 && r.bottom < innerHeight + 1; };
const phone = innerWidth < 700;
// What is still fading in would be measured in a colour and at a place that nobody sees for long. So every movement goes to its end, only what turns
// for ever does not. To wait is not enough: with Chromium's artificial clock hardly anything moves
async function still(W = window) {
	for (const a of W.document.getAnimations()) if (a.effect.getComputedTiming().endTime !== Infinity) a.finish();
	await wait(0);
}

// Made-up downloads, one in each state
const LOADS = () => {
	const one = (n, name, state, more) => ({ id: String(n).padStart(40, '0'), name, state, percent: 0, size: 5e9, have: 0, down: 0, up: 0, left: null, partners: 0, given: 0, files: 1, share: 'Photos', path: '', place: null, added: 1798143000, finished: null, until: null, error: '', ...more });
	return { state: 'on', text: '', network: 'vpn', vpn: { state: 'up', text: '', country: 'Switzerland', city: 'Zurich', address: '203.0.113.70', servers: 14, server: 'ch-zrh-wg-001', device: 'Happy Seal', provider: 'mullvad', since: 1798100000 }, down: 14e6, up: 2e5, free: 4e11,
		set: { share: 'Photos', path: '', speed: 0, up: 500, after: 'fair' }, list: [one(1, 'Big Buck Bunny', 'loading', { percent: 62.4, have: 3.1e9, down: 11e6, left: 183 }), one(2, 'A name <b>that</b> somebody has made rather long, longer than any row on this page can be, with all its words', 'loading', { percent: 18, have: 9e8, down: 3e6, left: 5000, path: '2026/Holidays' }),
			one(3, 'Sintel', 'looking', { size: 0 }), one(4, 'Next', 'waiting'), one(5, 'All of Bach', 'paused', { percent: 41, have: 2e9 }), one(6, 'Tears of Steel', 'checking', { percent: 40 }), one(7, 'Cosmos', 'moving', { percent: 100, have: 5e9 }),
			one(8, 'Maps', 'problem', { percent: 100, have: 5e9, error: 'It is complete, but cannot go into its folder. Choose another one.' }), one(9, 'Debian', 'shared', { percent: 100, have: 5e9, given: 1.4e9, until: Date.now() / 1000 + 2.4 * 86400, place: 'Debian' }), one(10, 'LibreOffice', 'ready', { percent: 100, have: 5e9, finished: 1798100000, place: 'LibreOffice' })] };
};

// The page once more in a frame, in a window of its own size, with zoom, light or dark. Its pages change without the address, which a
// frame does not have. `run` is for code of the page, `open` goes to a page
async function framed([w, h], { zoom = 1, look = 'sunset', dark = true, out = false } = {}) {
	const f = document.createElement('iframe');
	// WebKit measures inside such a frame in other units than around it. There the page gets the size it has at this zoom, and no zoom
	const scale = /AppleWebKit/.test(navigator.userAgent) && !/Chrome/.test(navigator.userAgent) ? 1 : zoom;
	const css = document.querySelector('style').textContent.replace(/\(prefers-color-scheme: (\w+)\)/g, (_, m) => m === (dark ? 'dark' : 'light') ? '(min-width: 1px)' : '(max-width: 1px)');
	// Those in the body: the script of Downloads is in the head, as soon as somebody has opened that page
	const [its, app] = [0, 1].map(i => document.body.querySelectorAll('script')[i].textContent.replaceAll('location.hash', 'T.hash'));
	f.style = `position: fixed; inset: 0 auto auto 0; width: ${w / zoom}px; height: ${h / zoom}px; zoom: ${scale}; border: 0`;
	f.srcdoc = `<!doctype html><html data-look="${look}"><meta charset="utf-8"><style>${css}</style><div id="app"></div><script>${its}</scr` + `ipt><script>T.hash = ''; T.nas.out = ${out}; T.nas.hello.look = '${look}'; T.nas.state.conf.look = '${look}'; T.nas.hello.demo = true;</scr` + `ipt><script>${app}</scr` + 'ipt>' + ['second-css', 'second', 'repair-js'].map(i => document.getElementById(i).outerHTML).join('');
	document.body.append(f);
	const W = f.contentWindow;
	for (let i = 0; i < 100 && !W.document.querySelector('form, nav'); i++) await wait(50);
	await wait(150);
	return { W, nas: W.T.nas, run: code => W.eval(code), end: name => { log.push(...W.T.log.map(l => l + ' (' + name + ')')); f.remove(); },
		open: async p => { W.T.hash = '#' + p; W.dispatchEvent(new W.Event('hashchange')); await wait(250); } };
}
