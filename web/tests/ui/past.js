// The graphs are never empty: what the NAS has written down is there with the first picture, and nothing is missing after a sleep
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const paths = (id, cls = ':not(.area)') => all(`#${id} path${cls}`).map(p => p.getAttribute('d'));
	const points = d => d.replace('Z', '').split(/[ML]/).slice(1).map(x => x.trim().split(' ').map(Number));
	const line = (id = 'net', n = 0) => points(paths(id)[n] || ''), box = () => $('#net').clientWidth;
	// From one end to the other, without a hole. The numbers have 32 pixels beside it
	const full = l => { const step = (box() - 44) / (l.length - 1); return l.length > 2 && l[0][0] >= 32 && l[0][0] < 36 + step && l.at(-1)[0] > box() - 14 - step && l.every(([x], i) => !i || (x > l[i - 1][0] && x - l[i - 1][0] < Math.max(6, 3 * step))); };
	const top = id => Math.max(...all(`#${id} .much`).map(t => parseFloat(t.textContent)));
	// A ring opens its curve
	const curve = async k => { $('#ring-' + k).focus(); $('#ring-' + k).click(); await wait(150); }, shut = async () => { key('Escape'); await wait(80); };
	const choose = (id, name) => by(name, $('#' + id).closest('.card')).click();
	store.set('range', 600);
	// 300 times 2 seconds: 82 MB/s to the PC, 20 % busy
	const steady = (n, tx) => Array.from({ length: n }, () => [tx, 2000, 200, 250, 55, 34, null]);
	nas.ms = 9e7; nas.short = steady(300, 20000);
	// A day: quiet, with short copies 5 hours ago, and one hour in which the processor was not known
	const copied = i => Math.abs(i - 1140) < 5;
	nas.day = Array.from({ length: 1440 }, (_, i) => { const mean = [copied(i) ? 900 : 10, 5, i > 200 && i < 260 ? null : 100, 250, 50, 30, 31]; return [mean, mean.map((x, k) => k === 0 && copied(i) ? 27000 : x)]; }).flat();
	await wait(300); await start(); await wait(100);

	await one('first', async () => {
		ok(line().length >= 295 && full(line()), 'the last 10 minutes are there at once', [line().length, line()[0], line().at(-1)]); ok(top('net') === 120, 'with its own scale', top('net'));
		await wait(2600); ok(full(line()), 'and go on without a hole', line().map(p => Math.round(p[0])).join());
	});
	await one('10 minutes', async () => {
		choose('net', '10 minutes'); await wait(60); ok(/10 minutes ago/.test($('#net').textContent) && /in the last 10 minutes/.test($('#net svg').getAttribute('aria-label')), 'and it says so', $('#net').textContent);
		await curve('cpu'); ok(line('cpu').length >= 295 && $('#range-cpu-600').checked, 'all graphs go equally far back', line('cpu').length); await shut(); ok(store.get('range') === 600, 'the choice stays in this browser');
	});
	await one('24 hours', async () => {
		const before = asked.length; choose('net', '24 hours'); await wait(300); ok(asked.slice(before).filter(p => p === 'past/day').length === 1, 'the day is asked for once', asked.slice(before));
		ok(line().length >= 1438 && full(line()), 'a whole day', [line().length, line()[0], line().at(-1)]); ok(top('net') === 120, 'a short copy counts with its highest speed', top('net'));
		const high = points(paths('net', '.high')[0]), peak = Math.min(...high.map(p => p[1])), mean = Math.min(...line().map(p => p[1])); ok(peak < mean - 20, 'and can be seen above the mean', [peak, mean]);
		ok(/^\d\d:00$/.test(all('#net text[text-anchor=middle]')[0]?.textContent), 'the hours of the clock', all('#net text').map(t => t.textContent)); await curve('cpu'); ok(paths('cpu').length === 2 && $('#range-cpu-86400').checked, 'nothing is drawn where nothing is known', paths('cpu').length); await shut();
		const r = $('#net').getBoundingClientRect(); $('#net').dispatchEvent(new PointerEvent('pointermove', { clientX: r.left + 32 + (r.width - 44) * 1141 / 1440 })); ok(/\d\d:\d\d/.test($('#net .tip').textContent) && /up to 111 MB\/s/.test($('#net .tip').textContent), 'the mouse tells the time, the mean and the highest', $('#net .tip').textContent);
		$('#net').dispatchEvent(new PointerEvent('pointerleave')); await wait(2500); ok(asked.slice(before).filter(p => p === 'past/day').length === 1, 'not again before a minute is over'); nas.ms += 7e4; await wait(2500); ok(asked.slice(before).filter(p => p === 'past/day').length === 2, 'then once more', asked.slice(before));
		choose('net', '10 minutes');
	});
	await one('rings', async () => {
		const ring = k => $('#ring-' + k), dash = (k, cls) => parseFloat($(`#ring-${k} ${cls}`).getAttribute('stroke-dasharray')), of = k => ring(k).getAttribute('aria-label'), news = () => wait(2300);
		await news(); ok(of('chip') === 'Temperature: 50 °C. Show the curve' && /^Memory: 13 %/.test(of('mem')) && /^Processor: \d+ %/.test(of('cpu')), 'a screen reader hears the values', ['chip', 'mem', 'cpu'].map(of)); ok(dash('chip', '.show') === 56 && dash('mem', '.show') === 13 && dash('mem', '.rest') === 79 && !$('.ring.hot'), 'the arcs are as long as the values', [dash('chip', '.show'), dash('mem', '.show'), dash('mem', '.rest')]);
		// It turns when there is something new to show, and never by itself
		const arc = $('#ring-chip .show'); let turns = 0; const long = getComputedStyle(arc).transitionDuration; ok(matchMedia('(prefers-reduced-motion: reduce)').matches ? long === '0s' : /^0?\.45s/.test(long), 'it turns within 450 ms, or at once for somebody who wants less motion', long); const watch = new MutationObserver(l => { turns += l.length; }); watch.observe(arc, { attributes: true });
		await wait(3000); ok(!turns, 'it stands still while nothing changes', turns); nas.live.chip = 85; await news(); ok(turns > 0 && dash('chip', '.show') === 94 && $('#ring-chip .ring').matches('.hot') && /^rgb/.test(getComputedStyle($('#ring-chip .show')).stroke), 'too hot is orange', [dash('chip', '.show'), getComputedStyle($('#ring-chip .show')).stroke]); watch.disconnect(); nas.live.chip = 50; await news();
		await curve('chip'); const d = $('dialog.peek'), text = () => d.innerText.replace(/\s+/g, ' '); ok(inWindow(d) && line('chip').length > 200 && /5\d to 5\d °C|50 to 85 °C/.test(text()), 'a press opens the curve, with the lowest and the highest', text()); ok(ring('chip').getAttribute('aria-expanded') === 'true' && document.activeElement.id === 'range-chip-600', 'the keyboard is in it', document.activeElement.id); ok(phone === /Disk 1: 30°, Disk 2: 30°/.test(text()), 'on a phone it also says what stands beside the ring elsewhere', text());
		const was = $('.vital'); nas.live.rev += 'q'; nas.state.conf.name = 'attic'; await news(); ok($('.vital') !== was && d.isConnected && paths('chip').length === 1, 'it stays open while the page below is drawn again'); $('#range-chip-86400').click(); await wait(300); ok(line('chip').length > 1400 && /24 hours ago/.test(d.textContent) && store.get('range') === 86400, 'and has the 24 hours too', line('chip').length); $('#range-chip-600').click();
		await shut(); ok(!$('dialog') && document.activeElement.id === 'ring-chip' && !ring('chip').hasAttribute('aria-expanded'), 'Escape goes back to the ring', document.activeElement.id); nas.live.memory = null; await news(); ok(of('mem') === 'Memory: not available. Show the curve' && getComputedStyle($('#ring-mem .arc')).visibility === 'hidden', 'and what is not known is not 0', of('mem')); nas.live.memory = [63488, 507904, 399000];
	});
	// Nobody has chosen yet, and nothing was sent for 10 minutes: the day says more
	await one('idle', async () => {
		const before = nas.short; store.set('range', null); range = 600; nas.short = steady(300, 0).map(p => [0, 0, ...p.slice(2)]); await start(); await wait(300); ok($('#range-net-86400').checked && line().length >= 1438, 'it begins with the 24 hours', line().length);
		range = 600; nas.short = before; await start(); await wait(300); ok($('#range-net-600').checked, 'and with the 10 minutes when something was going on'); store.set('range', 600);
	});
	// The lid was closed for an hour
	await one('sleep', async () => {
		await wait(1500); nas.ms += 36e5; nas.short = steady(300, 10000); await wait(2600);
		const now = line(); ok(full(now) && now.length >= 295, 'after a sleep, the NAS tells what happened meanwhile', [now.length, now.map(p => Math.round(p[0])).join()]); ok(new Set(now.slice(0, 20).map(p => Math.round(p[1]))).size === 1, 'and nothing old is left', now.slice(0, 20));
	});
	await one('sign-in', async () => {
		nas.out = true; await wait(2600); ok($('input[type=password]'), 'signed out'); const [name, secret] = all('input'); type(name, 'robin'); type(secret, 'pass-word');
		const place = () => by('Sign in').getBoundingClientRect().top, was = place(); nas.wrong = true; by('Sign in').click(); await wait(300); ok(/password is wrong/.test($('.alone .error').textContent) && near(place(), was) && document.activeElement === secret && secret.selectionEnd === 9, 'a wrong password says so, nothing moves, and one can type again', [$('.alone .error').textContent, was, place(), document.activeElement.type]);
		nas.wrong = false; by('Sign in').click(); await wait(500);
		const l = line(); ok(full(l) && l.length >= 295, 'after signing in again, the graph is full at once', [l.length, box(), l[0], l.at(-1), Math.max(...l.slice(1).map((p, i) => p[0] - l[i][0])), Math.min(...l.slice(1).map((p, i) => p[0] - l[i][0]))]);
	});
	await one('restart', async () => {
		nas.short = []; nas.day = []; nas.restart(300); await wait(2600); const [name, secret] = all('input'); type(name, 'robin'); type(secret, 'pass-word'); by('Sign in').click(); await wait(2600);
		ok(line().length >= 1 && line().length < 8, 'after a restart of the NAS it begins again', line().length); choose('net', '24 hours'); await wait(300); ok(!paths('net').length && !log.some(l => /error/.test(l)), 'a day that has just begun is no mistake'); choose('net', '10 minutes');
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
