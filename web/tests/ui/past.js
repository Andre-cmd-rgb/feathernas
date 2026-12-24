// The graphs are never empty: what the NAS has written down is there with the first picture, and nothing is missing after a sleep
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const paths = (id, cls = ':not(.area)') => all(`#${id} path${cls}`).map(p => p.getAttribute('d'));
	const points = d => d.replace('Z', '').split(/[ML]/).slice(1).map(x => x.trim().split(' ').map(Number));
	const line = (id = 'net', n = 0) => points(paths(id)[n] || ''), box = () => $('#net').clientWidth;
	// From one end to the other, without a hole
	const full = l => { const step = (box() - 32) / (l.length - 1); return l.length > 2 && l[0][0] < 34 + step && l.at(-1)[0] > box() - 4 - step && l.every(([x], i) => !i || (x > l[i - 1][0] && x - l[i - 1][0] < Math.max(6, 3 * step))); };
	const top = id => Math.max(...all(`#${id} text[text-anchor=end]`).map(t => +t.textContent || 0));
	const choose = (id, name) => by(name, $('#' + id).closest('.card')).click();
	// 300 times 2 seconds: 82 MB/s to the PC, 20 % busy
	const steady = (n, tx) => Array.from({ length: n }, () => [tx, 2000, 200, 250, 55, 34, null]);
	nas.ms = 9e7; nas.short = steady(300, 20000);
	// A day: quiet, with short copies 5 hours ago, and one hour in which the processor was not known
	const copied = i => Math.abs(i - 1140) < 5;
	nas.day = Array.from({ length: 1440 }, (_, i) => { const mean = [copied(i) ? 900 : 10, 5, i > 200 && i < 260 ? null : 100, 250, 50, 30, 31]; return [mean, mean.map((x, k) => k === 0 && copied(i) ? 27000 : x)]; }).flat();
	await wait(300); await start(); await wait(100);

	await one('first', async () => {
		ok(line().length >= 28 && full(line()), 'the last minute is there at once', [line().length, line()[0], line().at(-1)]); ok(top('net') === 120, 'with its own scale', top('net'));
		await wait(2600); ok(full(line()), 'and goes on without a hole', line().map(p => Math.round(p[0])).join());
	});
	await one('10 minutes', async () => {
		choose('net', '10 min'); await wait(60); ok(line().length >= 295 && full(line()), 'ten minutes', [line().length, line()[0], line().at(-1)]); ok(/10 minutes ago/.test($('#net').textContent) && /in the last 10 minutes/.test($('#net svg').getAttribute('aria-label')), 'and it says so', $('#net').textContent);
		ok(phone || (line('load').length >= 295 && $('#range-load-600').checked), 'all graphs go equally far back'); ok(store.get('range') === 600, 'the choice stays in this browser');
	});
	await one('24 hours', async () => {
		const before = asked.length; choose('net', '24 h'); await wait(300); ok(asked.slice(before).filter(p => p === 'past/day').length === 1, 'the day is asked for once', asked.slice(before));
		ok(line().length >= 1438 && full(line()), 'a whole day', [line().length, line()[0], line().at(-1)]); ok(top('net') === 120, 'a short copy counts with its highest speed', top('net'));
		const high = points(paths('net', '.high')[0]), peak = Math.min(...high.map(p => p[1])), mean = Math.min(...line().map(p => p[1])); ok(peak < mean - 20, 'and can be seen above the mean', [peak, mean]);
		ok(/^\d\d:00$/.test(all('#net text[text-anchor=middle]')[0]?.textContent), 'the hours of the clock', all('#net text').map(t => t.textContent)); ok(phone || paths('load').length === 3, 'nothing is drawn where nothing is known', paths('load').length);
		const r = $('#net').getBoundingClientRect(); $('#net').dispatchEvent(new PointerEvent('pointermove', { clientX: r.left + 30 + (r.width - 32) * 1140 / 1440 })); ok(/\d\d:\d\d/.test($('#net .tip').textContent) && /up to 111 MB\/s/.test($('#net .tip').textContent), 'the mouse tells the time, the mean and the highest', $('#net .tip').textContent);
		$('#net').dispatchEvent(new PointerEvent('pointerleave')); await wait(2500); ok(asked.slice(before).filter(p => p === 'past/day').length === 1, 'not again before a minute is over'); nas.ms += 7e4; await wait(2500); ok(asked.slice(before).filter(p => p === 'past/day').length === 2, 'then once more', asked.slice(before));
		choose('net', '1 min');
	});
	// The lid was closed for an hour
	await one('sleep', async () => {
		await wait(1500); nas.ms += 36e5; nas.short = steady(300, 10000); await wait(2600);
		const now = line(); ok(full(now) && now.length >= 28, 'after a sleep, the NAS tells what happened meanwhile', [now.length, now.map(p => Math.round(p[0])).join()]); ok(new Set(now.slice(0, 20).map(p => Math.round(p[1]))).size === 1, 'and nothing old is left', now.slice(0, 20));
	});
	await one('sign-in', async () => {
		nas.out = true; await wait(2600); ok($('input[type=password]'), 'signed out'); const [name, secret] = all('input'); type(name, 'robin'); type(secret, 'pass-word'); by('Sign in').click(); await wait(500);
		ok(full(line()) && line().length >= 28, 'after signing in again, the graph is full at once', line().length);
	});
	await one('restart', async () => {
		nas.short = []; nas.day = []; nas.restart(300); await wait(2600); const [name, secret] = all('input'); type(name, 'robin'); type(secret, 'pass-word'); by('Sign in').click(); await wait(2600);
		ok(line().length >= 1 && line().length < 8, 'after a restart of the NAS it begins again', line().length); choose('net', '24 h'); await wait(300); ok(!paths('net').length && !log.some(l => /error/.test(l)), 'a day that has just begun is no mistake'); choose('net', '1 min');
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
