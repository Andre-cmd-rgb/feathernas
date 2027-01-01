// What the page says when the NAS goes silent, somebody signs in again in another tab, an upload stops in the middle, or somebody gives
// up. As in strict.js, every case was wrong once
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const T0 = 1798106400, head = (more = {}) => ({ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: { robin: 'write' }, shut: {}, rules: null, unknown: 0 }, ...more });
	const similar = n => Array.from({ length: n }, (_, i) => ['f', '2026-08-14 Holiday 000' + i + '.jpg', T0, 5e6]);
	// Goes on as soon as it is so, at the latest after so many seconds
	const until = async (yes, seconds) => { for (let i = 0; i < seconds * 5 && !yes(); i++) await wait(200); };
	nas.live.arrays[0].work = null;
	await wait(500);
	// The frames have their own sizes, so once is enough
	const windows = async (sizes, go) => { if (innerWidth > 1000 && innerWidth < 1700) await Promise.all(sizes.map(async size => { const f = await framed([size, 800]), name = size + ' wide: '; try { await go(f, name, size); } catch (e) { log.push('FAILED   ' + name + e.stack); } f.end(name); })); };
	const said = () => $('#toasts').textContent, clear = () => all('#toasts .toast').forEach(t => t.remove());

	await one('silent', async () => {
		await go('home'); clear(); nas.silent = true; await until(() => /does not answer/.test(said()), 21); ok(/does not answer/.test(said()), 'a NAS that says nothing at all is noticed, and no old numbers are shown as if it was there', said()); nas.silent = false; await until(() => !/does not answer/.test(said()), 20); ok(!/does not answer/.test(said()), 'and when it is back, the page goes on', said());
	});
	await one('a folder that did not come', async () => {
		nas.files = () => [head(), ...similar(2), { ok: true }]; const real = nas.files; nas.files = (_, signal) => new Promise((_, no) => signal.addEventListener('abort', () => no(new DOMException('', 'AbortError')))); await go('folders'); await go('folders/Photos'); nas.away = true; await wait(3000); nas.files = real; nas.away = false; await wait(3000); ok(all('.file[role=option]').length === 2, 'a folder that was being read when the NAS went away is read again', $('main').innerText);
	});
	await one('another tab', async () => {
		nas.newer = true; nas.hello.token = 'other'; sent.length = 0; clear(); await go('folders/Photos'); nas.files = () => [head(), ...similar(2), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(400); ok(all('.file[role=option]').length === 2, 'after signing in again in another tab, this one still shows folders', $('main').innerText);
		nas.hello.token = 'third'; const r = await change(['look', 'sunset']); ok(r.ok && sent.join() === 'look sunset', 'and can change things', [r, sent]); nas.newer = false;
	});
	await one('no answer about the token', async () => {
		await go('home'); clear(); nas.newer = true; nas.hello.token = 'fifth'; const real = window.fetch; window.fetch = (u, o) => u === '/api/hello' ? new Promise((_, no) => o.signal?.addEventListener('abort', () => no(o.signal.reason))) : real(u, o);
		let r, sentBy; change(['look', 'sunset']).then(x => { r = x; }); upload([{ dir: ['Photos'], name: 'a.jpg', file: new File(['x'], 'a.jpg') }], { path: ['Photos'], bin: true }).then(() => { sentBy = said(); }); await until(() => r && sentBy != null, 16); window.fetch = real;
		ok(r?.ok === false && /does not answer/.test(r.text) && /does not answer/.test(sentBy), 'if the NAS goes silent just then, a change and an upload say so', [r, sentBy]); await change(['look', 'sunset']); nas.newer = false; clear();
	});
	await one('asleep while it restarts', () => windows([1000], async ({ W, nas, run }, name) => {
		const was = W.document, app = was.querySelector('#app'); run("leaving('The NAS restarts', '', true)"); await wait(4000); ok(W.document.contains(app) && /restarts/.test(app.textContent), name + 'as long as it is still there, the page waits');
		let again = false; W.addEventListener('pagehide', () => { again = true; }); nas.out = true; await until(() => again, 8); ok(again, name + 'a phone that has slept while the NAS restarted comes back by itself');
	}));
	await one('uploads that fail', async () => {
		nas.files = body => /do=check/.test(body) ? [{ ok: true, free: 5e11, taken: [], folders: [] }] : [head(), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(200);
		const real = window.XMLHttpRequest, answers = []; window.XMLHttpRequest = class { upload = {}; open() {} setRequestHeader() {} abort() {} send() { setTimeout(() => { const [status, a] = answers.shift(); nas.out = status === 401; Object.assign(this, { status, responseText: JSON.stringify(a) }); this.onload(); }, 50); } };
		const files = n => Array.from({ length: n }, (_, i) => ({ dir: F.path, name: 'film' + i + '.mp4', file: new File(['x'], 'film' + i + '.mp4') })), no = [400, { ok: false, text: 'The disk refuses.' }], yes = i => [200, { ok: true, name: 'film' + i + '.mp4' }];
		clear(); answers.push(yes(0), no); await upload(files(3)); await wait(100); ok(/film1\.mp4/.test(said()) && /The disk refuses/.test(said()) && /film2\.mp4|1 more file was not/.test(said()) && !/1 file were/.test(said()), 'an upload that fails says which file it was, and how many more are missing', said());
		clear(); answers.push(no); await upload(files(1)); await wait(100); ok(/film0\.mp4/.test(said()) && !/more/.test(said()), 'also with one file', said());
		clear(); answers.push(yes(0), [401, { ok: false, text: 'Sign in first.' }]); await upload(files(4)); await wait(300); ok($('input[type=password]') && /film1\.mp4/.test(said()) && /2 more files/.test(said()), 'a login that has ended in the middle of it: the sign-in comes, and what is missing stays on the screen', [document.body.innerText]);
		window.XMLHttpRequest = real; nas.out = false; await start(); await wait(300);
	});
	await one('a tab that nobody looks at', async () => {
		nas.files = body => /do=check/.test(body) ? [{ ok: true, free: 5e11, taken: [], folders: [] }] : [head(), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(200); clear(); const real = window.XMLHttpRequest; let end;
		window.XMLHttpRequest = class { upload = {}; open() {} setRequestHeader() {} abort() {} send() { end = () => { Object.assign(this, { status: 200, responseText: '{"ok":true,"name":"film.mp4"}' }); this.onload(); }; } };
		const lives = async () => { const n = asked.filter(x => x === 'live').length; await wait(7000); return asked.filter(x => x === 'live').length - n; }, hide = yes => { Object.defineProperty(document, 'hidden', { get: () => yes, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); };
		upload([{ dir: F.path, name: 'film.mp4', file: new File(['x'], 'film.mp4') }]); await until(() => end, 5); hide(true); await wait(500); let n = await lives(); ok(n > 1, 'a long upload in a tab that nobody looks at keeps the login, which ends after an hour without use', n);
		end(); await wait(300); const done = /film\.mp4 is on the NAS/.test(said()); await wait(2500); n = await lives(); ok(done && !n, 'and nothing is asked there any more when it is done', [done, n]); hide(false); delete document.hidden; window.XMLHttpRequest = real;
	});
	await one('cancel', async () => {
		nas.files = body => /do=check/.test(body) ? [{ ok: true, free: 5e11, taken: [], folders: [] }] : [head(), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(200); clear(); const real = window.XMLHttpRequest, tokens = [];
		window.XMLHttpRequest = class { upload = {}; open() {} setRequestHeader(k, v) { if (k === 'X-Feather-Token') this.token = v; } abort() {} send() { tokens.push(this.token); setTimeout(() => { const good = this.token === nas.hello.token; this.status = good ? 200 : 403; this.responseText = JSON.stringify(good ? { ok: true, name: 'a.mp4' } : { ok: false, text: 'This page is out of date.' }); this.onload(); }, 50); } };
		nas.hello.token = 'fourth'; nas.slow = 1500; upload([{ dir: F.path, name: 'a.mp4', file: new File(['x'], 'a.mp4') }]).catch(() => {}); await wait(2300); const b = by('Cancel', $('#toasts')); b?.click(); await wait(2500); nas.slow = 0; await wait(1700);
		ok(b && tokens.length === 1 && /Stopped/.test(said()), 'Cancel counts, also while the page asks for a new token', [!!b, tokens, said()]); window.XMLHttpRequest = real; await change(['look', 'sunset']);
	});
	await one('power cut', async () => {
		nas.files = () => [head(), ...similar(2), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(200); clear(); const real = window.XMLHttpRequest;
		window.XMLHttpRequest = class { upload = {}; open() {} setRequestHeader() {} abort() {} send() { setTimeout(() => this.onerror(), 900); } }; nas.away = true; upload([{ dir: F.path, name: 'a.mp4', file: new File(['x'], 'a.mp4') }]).catch(() => {}); await wait(5000); nas.away = false; nas.silent = true; await wait(16000); ok(/Trying again/.test(said()), 'without power the page says so', said());
		await nas.restart(100); nas.silent = false; await until(() => $('input[type=password]'), 20); await wait(300); ok($('input[type=password]') && !/Trying again/.test(said()) && !document.body.matches('.away'), 'after it the sign-in does not say that the NAS does not answer', [said(), document.body.className]); window.XMLHttpRequest = real; nas.out = false; await start(); await wait(300);
	});
	await one('cancel, no answer', async () => {
		nas.files = body => /do=check/.test(body) ? [{ ok: true, free: 5e11, taken: [], folders: [] }] : [head(), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(200); clear(); const real = window.XMLHttpRequest, fetch0 = window.fetch, names = []; let answer;
		window.XMLHttpRequest = class { upload = {}; open() {} setRequestHeader(k, v) { if (k === 'X-Feather-Token') this.token = v; if (k === 'X-Feather-File') this.file = v; } abort() {} send() { setTimeout(() => { const good = this.token === nas.hello.token; if (good) names.push(this.file.match(/(\w+)\.mp4/)[1]); this.status = good ? 200 : 403; this.responseText = JSON.stringify(good ? { ok: true, name: 'x' } : { ok: false, text: 'This page is out of date.' }); this.onload(); }, 50); } };
		const send = n => upload([{ dir: F.path, name: n + '.mp4', file: new File(['x'], n + '.mp4') }]).catch(() => {}); nas.hello.token = 'sixth'; window.fetch = (u, o) => u === '/api/hello' && !answer ? new Promise(done => { answer = () => done(fetch0(u, o)); }) : fetch0(u, o);
		send('first'); await until(() => answer && by('Cancel', $('#toasts')), 5); by('Cancel', $('#toasts')).click(); await wait(300); ok(/Stopped/.test(said()) && !$('.toast.work'), 'Cancel ends an upload at once that waits for a new token', said());
		await change(['look', 'sunset']); send('second'); answer(); await wait(1500); ok(names.join() === 'second', 'and a late answer does not send that file after all, also not beside the next upload', names); window.XMLHttpRequest = real; window.fetch = fetch0;
	});
	await one('given up, no answer', async () => {
		// The first question for the new token gets no answer, the ones after it do
		const fetch0 = window.fetch; let n = 0; const token = t => { n = 0; nas.newer = true; nas.hello.token = t; }; window.fetch = (u, o) => u === '/api/hello' && !n++ ? new Promise((_, no) => o.signal.addEventListener('abort', () => no(o.signal.reason))) : fetch0(u, o);
		const rows = () => all('.file[role=option] b').map(b => b.textContent).join(), del = []; nas.files = body => /do=del/.test(body) ? (del.push(body), [{ ok: true, undo: 'x' }]) : [head(), ...similar(3), { ok: true }]; await go('folders'); await go('folders/Photos'); await wait(200); const was = rows();
		token('seventh'); loadFiles(); await until(() => n, 3); await wait(300); loadFiles(); await until(() => n > 1 && !F.wait, 3); await wait(200); ok(was.length > 9 && rows() === was, 'the newer list is there', rows());
		clear(); token('eighth'); removeRows([F.rows[0]]); await until(() => n && by('Cancel', $('#toasts')), 5); const b = by('Cancel', $('#toasts')); b?.click(); await wait(300); ok(b && /Stopped/.test(said()) && !/does not answer/.test(said()) && !$('.toast.work'), 'Cancel ends a deletion at once that waits for a new token', said());
		// Now both questions run out
		let bad = ''; for (let i = 0; i < 65; i++) { await wait(200); bad ||= F.wrong; } ok(rows() === was && !bad, 'a list that was given up never replaces the newer one', [rows(), bad]); ok(!del.length, 'and nothing is deleted after all', del); window.fetch = fetch0; nas.newer = false; clear();
	});
	await one('voice', async () => { say('Something new'); await wait(300); const v = $('[role=status].sr'); ok(v.textContent === 'Something new', 'a screen reader hears a message', v.textContent); await wait(11000); ok(!v.textContent, 'and does not find it at the end of the page later', v.textContent); });
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
