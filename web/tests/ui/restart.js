// The page stays open while the NAS restarts, for minutes or for a whole night. After that the NAS counts from 0 again, has
// forgotten who was signed in, and numbers its disks anew. Nothing on the page may still go by what was before
async function test() {
	const one = async (name, go) => { try { await go(); } catch (e) { log.push('FAILED   ' + name + ': ' + e.stack); } };
	const signIn = async () => {
		for (let i = 0; i < 60 && !$('input[type=password]'); i++) await wait(100);
		const [name, secret] = all('input'); type(name, 'robin'); type(secret, 'pass-word'); by('Sign in').click(); await wait(300);
	};
	const said = () => $('#toasts').textContent, main = () => $('#main')?.innerText || '';
	// The lines of the graph as points. All of them have to be in the box, from the left to the right
	const lines = () => all('#net path:not(.area)').map(p => p.getAttribute('d').split(/[ML]/).slice(1).map(x => x.trim().split(' ').map(Number)));
	const straight = () => { const W = $('#net').clientWidth, H = $('#net').clientHeight; return lines().every(l => l.every(([x, y], i) => x >= 0 && x <= W - 11 && y >= 0 && y <= H && (!i || x > l[i - 1][0]))); };
	const points = () => lines()[0]?.length || 0;
	const top = () => Math.max(...all('#net .much').map(t => parseFloat(t.textContent)));

	// It has been on for two hours, and something large is copied
	nas.ms = 72e5;
	nas.each = () => { nas.live.net.tx += 1e8; nas.live.net.rx += 2e6; };
	nas.live.net.tx = 5e12;
	await wait(6500);
	await one('graph', async () => {
		ok(points() >= 4 && straight() && top() >= 80, 'the graph shows what is copied', [points(), top()]);
		nas.each = () => { nas.live.net.tx += 1e6; nas.live.net.rx += 1e6; };
		nas.restart(2500); await wait(2200); ok(/does not answer/.test(said()) && document.body.classList.contains('away'), 'the page says that the NAS does not answer');
		await signIn(); await wait(4500);
		ok(/^Home/.test(main()) && !document.querySelector('.alarm') && !document.body.classList.contains('away') && !/does not answer/.test(said()), 'signed in again, everything is as usual', main().slice(0, 80));
		ok(straight(), 'no line leaves the box after a restart', lines().map(l => l.map(p => p.map(Math.round).join())));
		ok(points() >= 2 && points() <= 8, 'the graph begins again with the NAS', points()); ok(top() < 80, 'and so does its scale', top());
	});
	// The same without a new sign-in: only the clock of the NAS went back
	await one('clock', async () => {
		nas.ms = 72e5; await wait(3200); nas.ms = 0; nas.live.net.tx = nas.live.net.rx = 0; await wait(3200); ok(straight() && points() >= 1 && points() <= 5, 'also if only its clock begins again', [points(), lines()]);
		const f = flow.slice(); flow.push({ at: live.ms + 9e5, tx: 3e8, rx: 0 }); flow.unshift(flow.pop()); run(); ok(straight() && top() < 80, 'a point from the future is not drawn, and does not change the scale', top()); flow.splice(0, flow.length, ...f);
	});
	// The kernel numbers the disks from the beginning. So a new one can have the number of one that was there before
	await one('disks', async () => {
		const extra = seq => ({ ...disk(2), dev: 'sdc', seq, bay: 2, health: null }); nas.state.disks.push(extra('7')); nas.live.rev += 'd'; await go('disks'); await wait(2500);
		nas.state.disks.pop(); nas.restart(300); await signIn(); await go('disks'); await wait(2500); sent.length = 0;
		nas.state.disks.push(extra('7')); nas.live.rev += 'e'; await wait(2500); ok(sent.includes('disks scan'), 'a new disk is looked at, whatever its number', sent); nas.state.disks.pop();
	});
	await one('notes', async () => {
		nas.live.notes = ['File sharing had stopped answering. It was started again.']; nas.live.alerts = nas.live.notes; await go('home'); await wait(1500); by('OK, do not show this again').click(); await wait(200); ok(!/stopped answering/.test(main()), 'a note that was read is gone');
		nas.restart(300); await signIn(); await wait(1500); ok(/stopped answering/.test(main()), 'the same again after a restart is something new', main().slice(0, 120)); nas.live.notes = nas.live.alerts = [];
	});
	await one('files', async () => {
		let rows = ['a.jpg', 'b.jpg'], undone = 0;
		nas.files = body => {
			const q = new URLSearchParams(body), word = q.get('do');
			if (word === 'list') return [{ can: 'write', bin: true, free: 5e11, rights: { own: false, from: '', access: { dad: 'read', robin: 'write' }, shut: {}, rules: null, unknown: 0 } }, ...rows.map(n => ['f', n, 1798106400, 5]), { ok: true }];
			if (word === 'del') { rows = rows.filter(n => !q.getAll('name').includes(n)); return [{ ok: true, undo: q.get('id') }]; }
			if (word === 'undo') { undone++; return [{ ok: false, text: 'It is too late to undo this.' }]; }
			return [{ ok: true, files: 1, folders: 0, bytes: 1 }];
		};
		const names = () => all('.file[role=option] b').map(b => b.textContent).join();
		await go('folders/Photos'); await wait(300); ok(names() === 'a.jpg,b.jpg', 'a list of files', names()); $('#files').focus(); key('ArrowDown'); key('Delete'); await wait(200); ok(by('Undo'), 'Undo is offered');
		rows = ['c.jpg']; nas.restart(300); await wait(2600); ok(!by('Undo') && $('input[type=password]'), 'after a restart the NAS has forgotten it, so nobody offers it', said());
		ok(!/Photos/.test(document.title), 'the sign-in has a title of its own', document.title); dispatchEvent(new Event('resize')); await signIn(); await wait(300); ok(names() === 'c.jpg' && location.hash === '#folders/Photos', 'the same folder again, read anew', names());
		// While it deletes: no Undo that cannot work, and nothing over the sign-in
		nas.slow = 700; $('#files').focus(); key('ArrowDown'); key('Delete'); await wait(100); nas.out = true; await wait(3000); nas.slow = 0; ok($('input[type=password]') && !by('Undo') && !/Photos/.test(document.title), 'also in the middle of it', [document.title, said()]); await signIn();
		// Only a moment without an answer: the list comes back by itself
		all('#toasts button[aria-label=Close]').forEach(b => b.click()); nas.away = true; await go('folders'); await go('folders/Photos'); await wait(2500); ok(/does not answer/.test(main()), 'a list that did not come says so'); nas.away = false; await wait(4500); ok(names() === rows.join() && !/does not answer/.test(main()), 'and comes by itself when the NAS is back', [names(), main().slice(0, 90)]);
	});
	await one('windows', async () => {
		await go('people'); by('Add a person').click(); await wait(100); ok($('dialog'), 'a window is open'); nas.restart(300); await wait(2600); ok(!$('dialog') && $('input[type=password]'), 'a window does not stay over the sign-in'); await signIn(); await wait(300); ok(/^People/.test(main()) && !$('dialog'), 'and one is back on the same page', main().slice(0, 40));
	});
	// In the setup, while it waits for a slow disk
	await one('setup', async () => {
		nas.hello.phase = 'setup'; nas.state.conf.ready = false; nas.state.conf.shares = []; nas.state.scan = { data: 'none', mode: '', looking: true, modes: ['single'], disks: [{ ...disk(1), state: 'blank' }] };
		draft.reach = 2; draft.erase = 1; location.hash = ''; await start(); await wait(1000); ok(/Looking for disks/.test($('h1').textContent), 'the setup waits for a disk', $('h1').textContent);
		nas.restart(200); await wait(7500); ok($('input[type=password]'), 'after a restart nothing is drawn over the sign-in', $('h1').textContent); if ($('input[type=password]')) await signIn(); await wait(700);
		ok(/Looking for disks/.test($('h1')?.textContent), 'and the setup goes on where it was', $('h1')?.textContent); ok(!draft.erase, 'but asks again before it leaves out disks that have files');
	});
}
test().catch(e => log.push('FAILED   ' + e.stack)).finally(() => { $('#log').textContent = '\n' + log.join('\n') + '\nEND'; });
}
