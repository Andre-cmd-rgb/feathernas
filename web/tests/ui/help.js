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

// The page once more in a frame, in a window of its own size, with zoom, light or dark. Its pages change without the address, which a
// frame does not have. `run` is for code of the page, `open` goes to a page
async function framed([w, h], { zoom = 1, look = 'sunset', dark = true, out = false } = {}) {
	const f = document.createElement('iframe');
	// WebKit measures inside such a frame in other units than around it. There the page gets the size it has at this zoom, and no zoom
	const scale = /AppleWebKit/.test(navigator.userAgent) && !/Chrome/.test(navigator.userAgent) ? 1 : zoom;
	const css = document.querySelector('style').textContent.replace(/\(prefers-color-scheme: (\w+)\)/g, (_, m) => m === (dark ? 'dark' : 'light') ? '(min-width: 1px)' : '(max-width: 1px)');
	const [its, app] = [0, 1].map(i => document.scripts[i].textContent.replaceAll('location.hash', 'T.hash'));
	f.style = `position: fixed; inset: 0 auto auto 0; width: ${w / zoom}px; height: ${h / zoom}px; zoom: ${scale}; border: 0`;
	f.srcdoc = `<!doctype html><html data-look="${look}"><meta charset="utf-8"><style>${css}</style><div id="app"></div><script>${its}</scr` + `ipt><script>T.hash = ''; T.nas.out = ${out}; T.nas.hello.look = '${look}'; T.nas.state.conf.look = '${look}'; T.nas.hello.demo = true;</scr` + `ipt><script>${app}</scr` + 'ipt>';
	document.body.append(f);
	const W = f.contentWindow;
	for (let i = 0; i < 100 && !W.document.querySelector('form, nav'); i++) await wait(50);
	await wait(150);
	return { W, nas: W.T.nas, run: code => W.eval(code), end: name => { log.push(...W.T.log.map(l => l + ' (' + name + ')')); f.remove(); },
		open: async p => { W.T.hash = '#' + p; W.dispatchEvent(new W.Event('hashchange')); await wait(250); } };
}
