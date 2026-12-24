#!/bin/bash
# The page in a real browser. Its own code and style run against a made-up NAS (tests/ui/nas.js), in a wide window,
# as on a phone and on a large screen. Nothing is shown and nothing leaves this computer: the page is a local file.
#   tests/ui_parts.sh [BROWSER]     Chrome, Chromium or Edge; found by itself if it is in a usual place
#   TEST=files tests/ui_parts.sh    only one of the tests in tests/ui: parts (buttons, windows, Home ...), files (Folders), careful (nothing may get lost there)
#   PAGE=FILE TEST=files tests/ui_parts.sh     only writes the test page. Open it in any browser, the result is at the bottom
set -eu
cd "$(dirname "$0")/.."
browser=${1:-} PAGE=${PAGE:-}
for b in chromium chromium-browser google-chrome "/c/Program Files/Google/Chrome/Application/chrome.exe" "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"; do
	[ -n "$browser" ] || ! command -v "$b" > /dev/null || browser=$b
done
[ -n "$browser$PAGE" ] || { echo "SKIPPED: no browser"; exit 0; }
page() { # test, style of the result
	echo '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>'
	cat featherd/ui/app.css
	echo "</style><div id=\"app\"></div><pre id=\"log\" $2></pre><script>"
	cat tests/ui/nas.js
	echo '</script><script>'
	cat featherd/ui/app.js
	echo '</script><script>'
	cat tests/ui/help.js "tests/ui/$1.js"
	echo '</script>'
}
[ -z "$PAGE" ] || { page "${TEST:-parts}" 'style="margin:8rem 1rem"' > "$PAGE"; exit 0; }
t=$(mktemp -d)
trap 'rm -rf "${t:?}"' EXIT
win() { if command -v cygpath > /dev/null; then cygpath -m "$1"; else echo "$1"; fi; }
bad=0
for test in ${TEST:-parts files careful}; do
	page "$test" hidden > "$t/$test.html"
	url=$(win "$t/$test.html")
	for size in 1280,800 500,740 2560,1440; do
		"$browser" --headless --disable-gpu --no-first-run --no-sandbox --user-data-dir="$(win "$t/profile-$size")" --window-size=$size \
			--virtual-time-budget=180000 --dump-dom "file:///${url#/}" 2> /dev/null | tr -d '\r' > "$t/dom"
		sed -n '/<pre id="log"/,/^END/p' "$t/dom" | sed 's/<[^>]*>//g' > "$t/log"
		echo "--- $test, window of ${size/,/ x }"
		grep -E '^(ok|FAILED|    at) ' "$t/log" || true
		grep -q "^END" "$t/log" || echo "FAILED   the test did not come to its end"
		if grep -q '^FAILED' "$t/log" || ! grep -q '^END' "$t/log"; then bad=1; fi
	done
done
[ $bad = 0 ] && echo "all parts work" || { echo "FAILED"; exit 1; }
