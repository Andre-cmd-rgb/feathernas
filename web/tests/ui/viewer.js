// The viewer on the page Folders: pictures, videos, texts and Markdown in a window over the page. The NAS is made up. Its own side, the
// right to read and the types, is tested in Rust and in e2e_files.py, and a real picture in ui_real.py
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const T0 = 1798106400, MB = 2 ** 20, bytes = (...b) => new Uint8Array(b), utf8 = t => new TextEncoder().encode(t);
	const files = names => names.map((n, i) => n.endsWith('/') ? ['d', n.slice(0, -1), T0, 0] : ['f', n, T0 - i, n === 'big.png' ? 9e6 : 3e6]);
	const tree = {
		Photos: files(['Trip/', 'a.jpg', 'b.mp4', 'big.png', 'c.txt', 'd.md', 'e.zip', 'f.jpg', 'g.svg', 'h.html']),
		'Photos/Row': files(Array.from({ length: 40 }, (_, i) => 'p' + (i + 1) + '.jpg')),
		'Photos/Single': files(['only.jpg']),
		'Photos/Texts': files(['1.txt', '2.log', '3.csv', '4.txt', '5.txt', '6.ini', '7.md']),
		'Photos/Broken': files(['bad.jpg', 'busy.jpg', 'gone.mp4']),
	};
	const text = { 'c.txt': utf8('Hello\r\nthere'), 'd.md': utf8('# A title\n\nSome **bold** words.'), '1.txt': utf8('é 😀 שלום'), '2.log': bytes(0x63, 0x61, 0x66, 0xe9, 0x20, 0x80), '3.csv': bytes(0xff, 0xfe, 0x61, 0, 0xe4, 0), '4.txt': bytes(), '5.txt': utf8('a' + 'ä'.repeat(MB)), '6.ini': utf8('\ufeffa = <b>1</b>'), '7.md': bytes(0xfe, 0xff, 0, 0x23, 0, 0x20, 0, 0x78) };
	const says = {}, did = [], asks = () => did.filter(d => d.startsWith('see ')).map(d => d.split('name=')[1]).join();
	nas.files = async body => {
		const raw = body.split('&').map(p => p.split('=')), q = k => raw.filter(p => p[0] === k).map(p => decode(p[1])), path = q('path')[0], word = q('do')[0];
		did.push([word, path, ...raw.filter(p => !['do', 'path'].includes(p[0])).map(p => p.join('='))].join(' '));
		if (word === 'list') return [{ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: { dad: 'read', robin: 'write' }, shut: {}, rules: null, unknown: 0 } }, ...(tree[path] || []), { ok: true }];
		if (word === 'see') return [{ ok: true, id: code(q('name')[0]) }];
		if (word === 'get') return [{ ok: true, id: 'abc' }];
		return [{ files: 1, folders: 0, bytes: 1, ok: true }];
	};
	// The script of the viewer, and files. nas.js knows neither of them. `script`: its status, 0 if the NAS does not answer
	let script = 0, loads = 0;
	const others = window.fetch, ranges = [];
	window.fetch = async (url, o) => {
		if (url.startsWith('/viewer-')) {
			loads++;
			if (!script) throw new TypeError('Failed to fetch');
			return { ok: script === 200, status: script, text: async () => 'const VIEWER = ' + JSON.stringify($('#viewer-css').textContent) + ';\n' + $('#viewer-js').textContent };
		}
		if (!url.startsWith('/get/')) return others(url, o);
		const name = decode(url.slice(5)), range = o.headers.Range, [status, why] = says[name] || [], b = text[name] || bytes(1);
		ranges.push(range);
		if (status) return new Response(why + '\n', { status });
		if (!b.length) return new Response(null, { status: 416 });
		const last = Math.min(b.length, +range.split('-')[1] + 1);
		return new Response(b.slice(0, last), { status: 206, headers: { 'Content-Range': `bytes 0-${last - 1}/${b.length}` } });
	};
	// This page is a local file, so nothing behind /get/ can really be loaded. Pictures are painted here, and a video says only what the test tells it to
	const paint = (w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h; c.getContext('2d').fillRect(0, 0, w, h); return c.toDataURL(); };
	const large = paint(3000, 2000), little = paint(60, 40), src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
	Object.defineProperty(HTMLImageElement.prototype, 'src', { ...src, set(v) { src.set.call(this, !v.startsWith('/get/') ? v : /bad|busy/.test(v) ? 'data:image/png;base64,AAAA' : v === '/get/a.jpg' ? large : little); } });
	const { setAttribute, removeAttribute } = Element.prototype, media = HTMLMediaElement.prototype, calls = [];
	Element.prototype.setAttribute = function (k, v) { return setAttribute.call(this, this.tagName === 'VIDEO' && k === 'src' ? 'data-src' : k, v); };
	Element.prototype.removeAttribute = function (k) { if (this.tagName === 'VIDEO' && k === 'src') { calls.push('empty'); k = 'data-src'; } return removeAttribute.call(this, k); };
	media.load = () => { calls.push('load'); };
	media.pause = () => { calls.push('pause'); };
	media.play = async () => { calls.push('play'); };
	// The browser knows the size of the picture now
	const plays = (el, w = 640) => { Object.defineProperty(el, 'videoWidth', { value: w }); el.dispatchEvent(new Event('loadedmetadata')); };
	let link = '';
	HTMLAnchorElement.prototype.click = function () { link = this.getAttribute('href'); };

	const at = name => all('.file[role=option]').find(r => r.querySelector('b').textContent === name), picked = () => [...F.pick].join();
	const press = (name, more = {}) => {
		const r = at(name).getBoundingClientRect(), o = { clientX: r.left + 80, clientY: r.top + r.height / 2, bubbles: true, cancelable: true, detail: 1, ...more };
		at(name).dispatchEvent(new PointerEvent('pointerdown', { ...o, pointerType: more.touch ? 'touch' : 'mouse' }));
		at(name).dispatchEvent(new PointerEvent('pointerup', o));
		at(name).dispatchEvent(new MouseEvent('click', o));
	};
	const words = async name => {
		const r = at(name).getBoundingClientRect();
		at(name).dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'mouse' })); at(name).dispatchEvent(new PointerEvent('pointerup', { bubbles: true }));
		at(name).dispatchEvent(new MouseEvent('contextmenu', { clientX: r.left + 90, clientY: r.top + 9, bubbles: true, cancelable: true }));
		await wait(50);
		return all('.menu button').map(b => [...b.childNodes].find(n => n.nodeType === 3).textContent.trim()).join();
	};
	const open = async name => { press(name); $('#files').focus(); key('Enter'); await wait(300); };
	const next = async (k = 'ArrowRight') => { key(k); await wait(350); };
	const title = () => $('.viewer > div > h2')?.textContent, place = () => $('.viewer nav span')?.textContent, stage = () => $('.stage'), read = () => $('.read')?.innerText;
	const shut = async () => { key('Escape'); await wait(50); };
	const drag = (x, y = 0, more = {}) => { const el = stage().firstChild, o = { bubbles: true, isPrimary: true, pointerType: 'touch', clientX: 200, clientY: 200, ...more }; el.dispatchEvent(new PointerEvent('pointerdown', o)); el.dispatchEvent(new PointerEvent('pointerup', { ...o, clientX: 200 + x, clientY: 200 + y })); return wait(350); };
	await wait(2500);
	await go('folders/Photos'); await wait(200);

	await one('script', async () => {
		press('c.txt'); await wait(700); ok(!loads, 'nobody needs the viewer for the properties of a text');
		await open('c.txt'); ok(!$('dialog') && /NAS does not answer/.test($('#toasts').textContent), 'the script does not come: it says so', $('#toasts').textContent);
		did.length = 0; by('Download', $('#toasts')).click(); await wait(200); ok(did.join() === 'get Photos name=c.txt' && link === '/get/abc', 'and offers the download', [did, link]);
		script = 404; await open('c.txt'); ok(!$('dialog') && /from before an update/.test($('#toasts').textContent), 'after an update the old page says that it is old', $('#toasts').textContent);
		all('#toasts button').forEach(b => b.click()); script = 200; loads = 0; press('a.jpg'); await wait(700);
		ok(loads === (small() ? 0 : 1) && !!viewer === !small(), 'for a selected picture it comes by itself, if there are properties beside the list', loads);
	});
	await one('opening', async () => {
		did.length = 0; link = '';
		for (const n of ['e.zip', 'g.svg', 'h.html']) await open(n);
		ok(!$('dialog') && did.filter(d => d.startsWith('get ')).length === 3 && !asks(), 'other files are downloaded as before, also SVG and HTML', did);
		did.length = 0; await open('a.jpg');
		ok($('.viewer') && title() === 'a.jpg' && place() === '1 of 6' && $('.stage.picture img.here')?.alt === 'a.jpg' && asks() === 'a.jpg', 'Enter opens a picture', [title(), place(), did]);
		ok(document.activeElement === $('.viewer h2') && $('.viewer').getAttribute('aria-labelledby') === $('.viewer h2').id && by('Close') && by('Download') && by('Next file'), 'the window has a name, and so has every button');
		await shut(); ok(!$('dialog') && document.activeElement.id === 'files' && picked() === 'a.jpg', 'Esc closes it, and the list has the focus');
		press('c.txt'); press('c.txt', { detail: 2 }); await wait(300); ok(title() === 'c.txt' && read() === 'Hello\nthere', 'a double click opens a text', read()); await shut();
		ok(/^Open,Download,Rename,Delete/.test(await words('a.jpg')), 'the menu says it too'); key('Escape'); await wait(50);
		ok(/^Download,Rename,Delete/.test(await words('e.zip')), 'and nothing of the kind for a zip'); key('Escape'); await wait(50);
		if (small()) { press('a.jpg', { touch: true }); await wait(300); ok(title() === 'a.jpg', 'one tap is enough on a phone', title()); await shut(); }
	});
	await one('steps', async () => {
		await open('a.jpg'); const before = $('.stage img'); calls.length = did.length = 0;
		ok(by('Previous file').disabled && !by('Next file').disabled, 'there is nothing before the first one');
		await next(); const film = $('.stage video');
		ok(title() === 'b.mp4' && place() === '2 of 6' && film.controls && film.preload === 'metadata' && film.hasAttribute('playsinline') && film.getAttribute('data-src') === '/get/b.mp4', 'then comes a video', title());
		ok(!before.hasAttribute('src') && !before.isConnected, 'nothing of the picture is loaded any more');
		ok($('.wait'), 'as long as the video says nothing, it is loading'); plays(film); ok(!$('.wait'), 'now one can see it');
		key(' '); ok(calls.join() === 'play', 'the space bar plays it', calls); calls.length = 0;
		film.tabIndex = 0; film.focus(); await next(); ok(title() === 'b.mp4', 'the arrows belong to the video while it has the focus'); $('.viewer h2').focus();
		by('Next file').click(); await wait(350);
		ok(title() === 'big.png' && calls.join() === 'pause,empty,load' && !film.hasAttribute('data-src'), 'going on really ends the video', [title(), calls]);
		await next(); await next(); ok(title() === 'd.md' && $('.marked h1')?.textContent === 'A title', 'Markdown has its form', title());
		await next(); ok(title() === 'f.jpg' && place() === '6 of 6' && by('Next file').disabled, 'files that cannot be shown are left out', [title(), place()]); await next(); ok(title() === 'f.jpg', 'and it ends there');
		by('Previous file').focus(); by('Previous file').click(); await wait(350); ok(title() === 'd.md', 'back'); await shut(); ok(picked() === 'd.md' && at('d.md').matches('[data-at]'), 'the row of the last one is selected', picked());
		await open('a.jpg'); did.length = 0; for (let i = 0; i < 4; i++) key('ArrowRight'); await wait(400); ok(title() === 'd.md' && asks() === 'd.md', 'whoever hurries loads only the one where they stop', asks());
		$('.viewer h2').focus(); ok(!key('Tab'), 'Tab goes on as always'); by('Previous file').focus(); document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true, cancelable: true })); ok(document.activeElement === $('.read'), 'and back from the first button to the text at the end', document.activeElement.className);
		ok(key('Tab') && document.activeElement === by('Previous file'), 'from the end to the beginning: the focus stays in the window');
		tree.Photos = tree.Photos.filter(r => r[1] !== 'a.jpg'); await loadFiles(); await next(); ok(place() === '5 of 5', 'a list that was read again counts at the next step', place()); tree.Photos.push(['f', 'a.jpg', T0, 3e6]); await loadFiles();
		await go('folders'); ok(!$('dialog'), 'another page closes it'); await go('folders/Photos'); await wait(200);
	});
	await one('ahead', async () => {
		await go('folders/Photos/Row'); await wait(200); did.length = 0; await open('p1.jpg'); ok(asks() === 'p1.jpg,p2.jpg', 'the next picture is loaded ahead, and only that one', asks());
		did.length = 0; key('ArrowRight'); await wait(60); ok(title() === 'p2.jpg' && $('.stage img.here'), 'so it is there at once'); await wait(200); ok(asks() === 'p3.jpg', 'then the one after it', asks());
		did.length = 0; await next('ArrowLeft'); ok(title() === 'p1.jpg' && asks() === 'p1.jpg', 'the same backwards', asks()); await shut();
	});
	await one('zoom', async () => {
		await go('folders/Photos'); await wait(200); await open('a.jpg'); const img = $('.stage img'), s = stage(), fits = () => img.width <= s.clientWidth && img.height <= s.clientHeight;
		ok(fits() && Math.abs(img.width / img.height - 1.5) < .02, 'the whole picture fits into the window', [img.width, img.height]);
		key('+'); ok(s.matches('.big') && img.width === 3000 && s.scrollLeft > 0, '+ shows it as large as it is, from its middle', [img.width, s.scrollLeft]); const left = s.scrollLeft; key('ArrowRight'); ok(title() === 'a.jpg' && s.scrollLeft > left, 'then the arrows move the picture'); key('-'); ok(!s.matches('.big') && fits(), '- makes it fit again');
		const r = img.getBoundingClientRect(), click = () => img.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: r.left + r.width * .9, clientY: r.top + r.height * .9 }));
		img.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'mouse' })); click(); ok(s.matches('.big') && s.scrollLeft > left && s.scrollTop > 0, 'a click does the same, at the place that was clicked', s.scrollLeft); click(); ok(!s.matches('.big'), 'and back');
		img.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'touch', isPrimary: true })); click(); ok(!s.matches('.big'), 'one tap does nothing'); click(); ok(s.matches('.big'), 'two do'); await drag(-150); ok(title() === 'a.jpg', 'a finger moves the large picture and does not go on'); key('-');
		await drag(-150); ok(title() === 'b.mp4', 'to the left: the next one', title()); await drag(150); ok(title() === 'a.jpg', 'to the right: the one before', title()); await drag(-30); await drag(-60, 200); ok(title() === 'a.jpg', 'not for a short way or a slanted one'); await shut();
	});
	await one('looks', async () => {
		await open('d.md'); await still(); const w = $('.viewer').getBoundingClientRect(), buttons = all('.viewer button, .viewer label').filter(b => b.checkVisibility());
		ok(buttons.length === 5 && buttons.every(inWindow) && inWindow(stage()), 'everything is in the window', buttons.map(b => b.textContent)); ok(stage().clientHeight > innerHeight * .7, 'and most of it is for the file', stage().clientHeight);
		ok(phone ? w.left < 1 && w.width >= innerWidth - 16 && near(w.height, innerHeight) && by('Next file').getBoundingClientRect().top > innerHeight - 80 : w.left > 8 && near(by('Next file').getBoundingClientRect().top, by('Close').getBoundingClientRect().top), 'a phone uses its whole screen, with the arrows below', [w.width, w.height]);
		ok(getComputedStyle(stage()).backgroundColor === 'rgba(0, 0, 0, 0)' && read().includes('Some bold words.'), 'texts have the colours of the page', getComputedStyle(stage()).backgroundColor);
		by('As written').click(); await wait(50); ok(read() === '# A title\n\nSome **bold** words.' && !$('.marked'), 'as it was written', read()); by('As written').click(); await wait(50); ok($('.marked strong')?.textContent === 'bold', 'and back');
		await next(); ok($('.written').hidden, 'only Markdown has this switch'); await shut();
	});
	await one('texts', async () => {
		await go('folders/Photos/Texts'); await wait(200); ranges.length = 0; await open('1.txt'); ok(read() === 'é 😀 שלום' && ranges[0] === 'bytes=0-1048575', 'UTF-8, and never more than 1 MB', [read(), ranges]);
		await next(); ok(read() === 'café €', 'what Windows wrote in the past', read()); await next(); ok(read() === 'aä', 'UTF-16', read()); await next(); ok(/is empty/.test(read()), 'an empty file says so', read());
		await next(); ok(/Only the first 1 MB/.test(read()) && $('.read pre').textContent === 'a' + 'ä'.repeat(MB / 2 - 1), 'a long one says that there is more, and has no broken letter at its end', $('.read pre').textContent.slice(-3));
		await next(); ok($('.read pre').textContent === 'a = <b>1</b>' && !$('.read b'), 'HTML is only text', read()); await next(); ok($('.marked h1')?.textContent === 'x', 'Markdown in UTF-16'); await shut();
	});
	await one('trouble', async () => {
		await go('folders/Photos/Broken'); await wait(200); await open('bad.jpg'); ok(/browser cannot show this picture/.test(stage().innerText) && by('Download', stage()) && !by('Try again') && stage().matches('.text'), 'a picture that the browser does not know: one sentence and the download', stage().innerText);
		did.length = 0; by('Download', stage()).click(); await wait(100); ok(did.join() === 'get Photos/Broken name=bad.jpg', 'which works', did);
		says['busy.jpg'] = [503, 'The NAS is still busy with other files.']; await next(); ok(/still busy/.test(stage().innerText) && by('Try again'), 'the NAS is busy: that is another sentence', stage().innerText); by('Try again').click(); await wait(300); ok(document.activeElement.closest('.viewer') && /still busy/.test(stage().innerText), 'one can try again, and the keys still work');
		await next(); const el = $('.stage video'); plays(el, 0); await wait(50); ok(/browser cannot play this video/.test(stage().innerText) && by('Download', stage()), 'only the sound of a video is not enough', stage().innerText);
		await shut(); await open('gone.mp4'); const film = $('.stage video'); plays(film); Object.defineProperty(film, 'currentTime', { value: 42 }); Object.defineProperty(film, 'paused', { value: false }); await wait(5500); calls.length = did.length = 0; film.dispatchEvent(new Event('error')); await wait(300);
		const again = $('.stage video'); Object.defineProperty(again, 'currentTime', { value: 0, writable: true }); ok(again && again !== film && asks() === 'gone.mp4' && calls.join() === 'pause,empty,load', 'the NAS has restarted: the video gets a new address', [did, calls]); plays(again); ok(again.currentTime === 42 && calls.at(-1) === 'play', 'and goes on where it was', again.currentTime);
		says['gone.mp4'] = [404, 'It is not there any more.']; again.dispatchEvent(new Event('error')); await wait(200); ok(/not there any more/.test(stage().innerText), 'if it is gone, it says so', stage().innerText); await shut();
	});
	await one('side', async () => {
		await go('folders/Photos/Row'); await wait(200); did.length = 0; press('p5.jpg'); await wait(100); ok(!asks(), 'the small preview waits a moment'); await wait(500);
		if (small()) { ok(!$('.glance') && !asks(), 'no properties beside the list, no small preview', asks()); return; }
		const el = $('.side .glance'); ok(el?.matches('.here') && el.getAttribute('aria-label') === 'Open p5.jpg' && asks() === 'p5.jpg', 'then it is there', asks()); drawSide(); ok($('.glance') === el, 'drawn again, it is still the same one');
		did.length = 0; $('#files').focus(); for (let i = 0; i < 6; i++) { key('ArrowDown'); await wait(40); } await wait(600); ok(asks() === 'p11.jpg', 'walking through the list loads only the last one', asks());
		did.length = 0; $('.glance').click(); await wait(300); ok(title() === 'p11.jpg', 'a click opens it'); await shut(); ok(document.activeElement.id === 'files', 'and then the list has the focus');
		await go('folders/Photos'); await wait(200); did.length = 0; press('big.png'); await wait(500); ok(!$('.glance') && !asks(), 'not for a very large file', asks()); press('c.txt'); await wait(500); ok(!$('.glance') && !asks(), 'and not for a text');
	});
	await one('only file', async () => { await go('folders/Photos/Single'); await wait(200); did.length = 0; await words('only.jpg'); by('Download').click(); await wait(100); ok(did.filter(d => d.startsWith('get ')).join() === 'get Photos/Single name=only.jpg', 'the only file of a folder is not sent as a zip', did); });

	// Markdown. What stands at the left has to become what stands at the right
	await one('markdown', async () => {
		if (!viewer) await needViewer();
		const md = t => viewer.markdown(t);
		for (const [name, from, to] of [
			['headings', '# One #\n## Two\nText\n\nThree\n===', '<h1>One</h1><h2>Two</h2><p>Text</p><h1>Three</h1>'],
			['bold and italic', 'a **b *c*** d __e__', '<p>a <strong>b <em>c</em></strong> d <strong>e</strong></p>'],
			['all three at once', '***a***', '<p><strong><em>a</em></strong></p>'],
			['signs that mean themselves', 'snake_case_name, 2 * 3 * 4 and \\*this\\*', '<p>snake_case_name, 2 * 3 * 4 and *this*</p>'],
			['code', '``a ` b`` and `**no**`', '<p><code>a ` b</code> and <code>**no**</code></p>'],
			['a block of code', '```js\n<b>*x*</b>\n\n  y\n```\nz', '<pre>&lt;b&gt;*x*&lt;/b&gt;\n\n  y</pre><p>z</p>'],
			['code by its indent', 'a\n\n    b\n\tc', '<p>a</p><pre>b\nc</pre>'],
			['lists', '- a\n- b\n  - c\n\n1. x\n2. y', '<ul><li>a</li><li>b<ul><li>c</li></ul></li></ul><ol><li>x</li><li>y</li></ol>'],
			['a list with room', '3. a\n\n4. b', '<ol start="3"><li><p>a</p></li><li><p>b</p></li></ol>'],
			['quotes', '> a\nb\n> > c', '<blockquote><p>a\nb</p><blockquote><p>c</p></blockquote></blockquote>'],
			['a line', 'a\n\n* * *\nb', '<p>a</p><hr><p>b</p>'],
			['new lines', 'a  \nb\\\nc\nd', '<p>a<br>b<br>c\nd</p>'],
			['a table', 'Text\n| a | b |\n|:-:|--:|\n| 1 | `2` | 3 \\| 4 |\n| 5', '<p>Text</p><div class="wide"><table><thead><tr><th class="mid">a</th><th class="end">b</th></tr></thead><tbody><tr><td class="mid">1</td><td class="end"><code>2</code> | 3 | 4</td></tr><tr><td class="mid">5</td><td class="end"></td></tr></tbody></table></div>'],
			['the head of a note', '---\ntitle: x\n---\n# a', '<pre>title: x</pre><h1>a</h1>'],
		]) { const got = md(from).innerHTML; ok(got === to, 'Markdown: ' + name, got); }
		const tasks = [...md('- [x] a\n- [ ] b').querySelectorAll('.task input')]; ok(tasks.length === 2 && tasks[0].checked && !tasks[1].checked && tasks.every(t => t.disabled), 'Markdown: things to do');
		const links = [...md('[x](https://example.org/a_(b) "title") https://example.org/c. <http://example.org/d> **https://example.org/e**').querySelectorAll('a')];
		ok(links.map(a => a.getAttribute('href')).join() === 'https://example.org/a_(b),https://example.org/c,http://example.org/d,https://example.org/e' && links.every(a => a.target === '_blank' && a.rel === 'noopener noreferrer'), 'Markdown: links', links.map(a => a.outerHTML));
		for (const t of ['[x](javascript:alert(1))', '[x](JaVaScRiPt:alert(1))', '[x](/etc)', '[x](//example.org)', '[x](data:text/html,x)', '<javascript:alert(1)>', '[x][1]', '<img src=x onerror=alert(1)>', '<script>alert(1)<\/script>', '<a href="x">y</a>']) { const el = md(t); ok(el.textContent === t && el.querySelectorAll('*').length === 1, 'only text: ' + t, el.innerHTML); }
		const inside = md('[a [b](https://example.org/b) https://example.org/c](https://example.org/d)'); ok(!inside.querySelector('a a'), 'no link inside a link', inside.innerHTML);
		const picture = md('![A cat](https://example.org/cat.png) ![](dog.png)'); ok(!picture.querySelector('img, a, [src]') && picture.textContent === 'A cat Picture', 'a picture is only its text', picture.innerHTML);
	});
	await one('hostile', async () => {
		const deep = el => { let n = 0; for (const x of el.querySelectorAll('*')) { let d = 0; for (let p = x; p !== el; p = p.parentNode) d++; n = Math.max(n, d); } return n; };
		const fill = t => t.repeat(Math.ceil(MB / t.length)), bad = ['*', '*a', '*a ', '**a ', '**a *b ', '***a ', '_', '_a ', '_a_ ', '[', '![', '[a](', '[a](b', '[a]', '](', '[a](https://b.c) ', '`', '`a', '``a`', '\\', '>', '> ', '>\n', '> a\n', '- ', '- * ', '-\n', '- a\n', '- a\n\n', '1. ', '1. a\n', '#', '# a\n', '|', '|-', '|a\n|-\n', 'a|b\n-|-\n', '~~~\n', '```a\n', '~', '\n', 'a\n', 'a\n\n', ' ', '    a\n', '\t', '\t- ', '<https://a', 'https://a.b ', 'https://a', '=\n', 'a\n=\n', '---\n', 'a  \n', '\u2028', '\ud83d'].map(t => [JSON.stringify(t), fill(t)]);
		bad.push(['a list in a list in a list', Array.from({ length: 1400 }, (_, i) => ' '.repeat(i) + '- a').join('\n')], ['quotes and points', fill('> - '.repeat(40) + '\n')], ['one long word', fill('https://a.b/' + '('.repeat(5000) + ' ')]);
		const slow = [], large = [];
		for (const [name, t] of bad) { const t0 = Date.now(), el = viewer.markdown(t), ms = Date.now() - t0, n = el.querySelectorAll('*').length; if (ms > 4000) slow.push([name, ms]); if (n > 80000 || (n < 30000 && deep(el) > 60)) large.push([name, n]); }
		ok(!slow.length, '1 MB of signs takes no longer than 1 MB of words', slow); ok(!large.length, 'and number and depth of the parts have an end', large);
		const long = viewer.markdown('a\n\n'.repeat(60000)); ok(long.children.length < 20002 && long.lastChild.tagName === 'PRE' && long.textContent.replace(/\n/g, '').length === 60000, 'what comes after that is there as it was written', long.children.length);
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
