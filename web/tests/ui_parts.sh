#!/bin/bash
# The page in a real browser. Its own code and style run against a made-up NAS (tests/ui/nas.js), in a wide window,
# as on a phone and on a large screen. Nothing is shown and nothing leaves this computer: the page is a local file.
#   tests/ui_parts.sh [BROWSER]     Chrome, Chromium or Edge; found by itself if it is in a usual place
#   TEST=files tests/ui_parts.sh    only one of the tests in tests/ui: parts (buttons, windows, Home ...), files (Folders), careful (nothing may get lost there), restart (of the NAS, while the page is open), looks (both, dark and light, in four windows), past (what the graphs show), bars (no scroll bar without a reason), pages (the frame, Settings, Disks), strict (small tablets and phones, long names, People with many folders), silent (the NAS does not answer, two tabs, uploads that stop), first (the first setup, people), downloads, viewer (pictures, videos and texts of Folders), stick (what is on a USB stick, and copying from it), tailscale (its window in the Settings, also for somebody who has come through it)
#   PAGE=FILE TEST=files tests/ui_parts.sh     only writes the test page. Open it in any browser, the result is at the bottom
set -eu
cd "$(dirname "$0")/.."
# shellcheck source=ui/browser.sh
. tests/ui/browser.sh
PAGE=${PAGE:-}
find_browser "${1:-}"
[ -n "$browser$PAGE" ] || { echo "SKIPPED: no browser"; exit 0; }
page() { # test, style of the result
	echo '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>'
	sed -E "s#/geist-@FONT@.woff2#data:font/woff2;base64,$(base64 -w0 featherd/ui/fonts/geist.woff2)#; s#/mono-@FONT@.woff2#data:font/woff2;base64,$(base64 -w0 featherd/ui/fonts/mono.woff2)#" featherd/ui/app.css
	echo "</style><div id=\"app\"></div><pre id=\"log\" $2></pre><script>"
	cat tests/ui/nas.js
	echo '</script><script>'
	cat featherd/ui/app.js
	# The script of the page Downloads, which comes later. nas.js hands it out
	echo '</script><style type="text/plain" id="second-css">'
	cat featherd/ui/downloads.css featherd/ui/picker.css
	echo '</style><script type="text/plain" id="second">'
	for f in seal vpnfile picker downloads; do [ ! -e "featherd/ui/$f.js" ] || cat "featherd/ui/$f.js"; done
	# What copies from a USB stick, handed out by nas.js as well
	echo '</script><style type="text/plain" id="stick-css">'
	cat featherd/ui/picker.css
	echo '</style><script type="text/plain" id="stick">'
	cat featherd/ui/picker.js featherd/ui/stick.js
	# The window for Tailscale as well
	echo '</script><style type="text/plain" id="tailscale-css">'
	cat featherd/ui/tailscale.css
	echo '</style><script type="text/plain" id="tailscale-js">'
	cat featherd/ui/tailscale.js
	# And the steps for a broken disk
	echo '</script><script type="text/plain" id="repair-js">'
	cat featherd/ui/repair.js
	# And the viewer of the page Folders. tests/ui/viewer.js hands it out
	echo '</script><style type="text/plain" id="viewer-css">'
	cat featherd/ui/viewer.css
	echo '</style><script type="text/plain" id="viewer-js">'
	cat featherd/ui/viewer.js
	echo '</script><script>'
	cat tests/ui/help.js "tests/ui/$1.js"
	echo '</script>'
}
[ -z "$PAGE" ] || { page "${TEST:-parts}" 'style="margin:8rem 1rem"' > "$PAGE"; exit 0; }
t=$(mktemp -d)
trap 'rm -rf "${t:?}"' EXIT
bad=0
# Newer browsers count a frame that nobody sees as part of the window. The page has to have the size that is written here
echo '<pre id="o"></pre><script>o.textContent = "frame " + (1280 - innerWidth) + " " + (800 - innerHeight) + " end"</script>' > "$t/frame.html"
dump "$t/frame.html" "$t/dom" 1000 --user-data-dir="$(win "$t/profile-frame")" --window-size=1280,800 || { echo "FAILED: the browser does not start"; exit 1; }
read -r _ across down _ < <(grep -o 'frame [0-9]* [0-9]* end' "$t/dom")
for test in ${TEST:-parts files careful restart looks past bars pages strict silent first downloads viewer stick tailscale}; do
	page "$test" hidden > "$t/$test.html"
	for size in 1280,800 500,740 2560,1440; do
		dump "$t/$test.html" "$t/dom" 180000 --user-data-dir="$(win "$t/profile-$size")" --window-size="$((${size%,*} + across)),$((${size#*,} + down))" || { echo "FAILED: the browser does not start"; exit 1; }
		sed -n '/<pre id="log"/,/^END/p' "$t/dom" | sed 's/<[^>]*>//g' > "$t/log"
		echo "--- $test, window of ${size/,/ x }"
		grep -E '^(ok|FAILED|    at) ' "$t/log" || true
		grep -q "^END" "$t/log" || echo "FAILED   the test did not come to its end"
		if grep -q '^FAILED' "$t/log" || ! grep -q '^END' "$t/log"; then bad=1; fi
	done
done
[ $bad = 0 ] && echo "all parts work" || { echo "FAILED"; exit 1; }
