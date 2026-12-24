{
const { nas, sent, asked, log } = T;
const disk = n => nas.state.scan.disks[n - 1];
const wait = t => new Promise(r => setTimeout(r, t));
const $ = q => document.querySelector(q), all = q => [...document.querySelectorAll(q)];
const ok = (yes, what, more) => log.push((yes ? 'ok       ' : 'FAILED   ') + what + (yes || more === undefined ? '' : ': ' + JSON.stringify(more)));
const by = (text, root = all('dialog').pop() || document) => [...root.querySelectorAll('button,a,label')].find(b => (b.getAttribute('aria-label') || (b.matches('[role=menuitem]') ? b.firstChild : b).textContent).trim() === text);
const key = k => { const e = new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }); document.activeElement.dispatchEvent(e); return e.defaultPrevented; };
const type = (el, text) => { el.focus(); el.value = text; el.dispatchEvent(new Event('input', { bubbles: true })); };
const go = async p => { location.hash = p; await wait(100); };
const near = (a, b) => Math.abs(a - b) < 1;
const inWindow = el => { const r = el.getBoundingClientRect(); return r.left > -1 && r.top > -1 && r.right < innerWidth + 1 && r.bottom < innerHeight + 1; };
const phone = innerWidth < 700;
