#!/bin/bash
# The setup step "disks" in a real browser, with the page's own code and a made-up NAS whose second disk
# starts slowly. Nothing is shown and nothing leaves this computer: the page is a local file.
#   tests/ui_looking.sh [BROWSER]     Chrome, Chromium or Edge; found by itself if it is in a usual place
set -eu
cd "$(dirname "$0")/.."
browser=${1:-}
for b in chromium chromium-browser google-chrome "/c/Program Files/Google/Chrome/Application/chrome.exe" "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"; do
	[ -n "$browser" ] || ! command -v "$b" > /dev/null || browser=$b
done
[ -n "$browser" ] || { echo "SKIPPED: no browser"; exit 0; }
t=$(mktemp -d)
trap 'rm -rf "${t:?}"' EXIT
{
	cat << 'X'
<!doctype html><meta charset="utf-8"><div id="app"></div><pre id="log"></pre>
<script>
// The NAS: one disk at first, the second one from the fourth look on
let looks = 0;
const seen = [], sent = [];
const disk = n => ({ dev: 'sd' + 'ab'[n - 1], seq: String(n), bytes: 1e12, model: 'ST31000524AS', serial: 'S' + n, bay: n, state: 'blank', detail: '' });
const answer = (path, body) => {
	if (path === 'hello') return { ok: true, phase: 'setup', name: 'nas', address: '10.0.0.5', user: 'robin', token: 't' };
	if (path === 'do') { const a = new URLSearchParams(body).getAll('a').join(' '); sent.push(a); if (a === 'disks scan') looks++; return { ok: true, text: '' }; }
	if (path === 'live') return { ms: Date.now(), volumes: [], arrays: [], alerts: [], temps: {}, net: { link: 1, speed: 1000 }, rev: '1' };
	const late = looks < 4;
	return { scan: { data: 'none', mode: '', looking: late, modes: late ? ['single'] : ['mirror', 'separate', 'stripe', 'single'], disks: late ? [disk(1)] : [disk(1), disk(2)] },
		disks: [], shares: [], people: [], users: [], network: [], name: 'nas' };
};
window.fetch = async (url, o) => ({ status: 200, json: async () => answer(url.replace('/api/', ''), o?.body) });
try { sessionStorage.setItem('draft', '{"reach":2}'); } catch { /* the test fails below */ }
new MutationObserver(() => {
	const now = [...document.querySelectorAll('main h1, main legend, main .choice b, main p')].map(e => e.textContent).join(' | ');
	if (now && seen.at(-1) !== now) seen.push(now);
	document.getElementById('log').textContent = 'LOOKS ' + looks + '\n' + seen.map(s => 'SCREEN ' + s).join('\n') + '\nEND';
}).observe(document.getElementById('app'), { childList: true, subtree: true });
addEventListener('error', e => { document.title = 'ERROR ' + e.message; });
</script><script>
X
	cat featherd/ui/app.js
	echo '</script>'
} > "$t/page.html"
page=$t/page.html
! command -v cygpath > /dev/null || page=$(cygpath -m "$page")
"$browser" --headless --disable-gpu --no-first-run --no-sandbox --user-data-dir="$(! command -v cygpath > /dev/null && echo "$t/profile" || cygpath -m "$t/profile")" \
	--virtual-time-budget=40000 --dump-dom "file:///${page#/}" 2> /dev/null | tr -d '\r' > "$t/dom"
sed -n '/<pre id="log">/,/^END/p' "$t/dom" | sed 's/<[^>]*>//g' > "$t/log"
grep -o '<title>ERROR[^<]*' "$t/dom" || true
fail() { echo "FAILED: $*"; cat "$t/log"; exit 1; }
grep -q 'SCREEN Looking for disks…' "$t/log" || fail "the page does not say that it is looking"
grep 'One disk is ready' "$t/log" | grep -q 'A disk can need up to a minute' || fail "the wait is not explained"
awk '/SCREEN/ && /How should your 2 disks work/ { two = 1 } /SCREEN/ && /Use this disk\?/ { exit 1 } END { exit !two }' "$t/log" || fail "it offered one disk too early, or never both"
tail -n 2 "$t/log" | grep -q 'Safe | Big | Separate' || fail "not all ways are offered in the end"
[ "$(grep -c 'SCREEN Looking for disks' "$t/log")" = 1 ] || fail "the screen was drawn again without news"
echo "ok   the setup waits for a slow disk, then offers both"
