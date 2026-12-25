# shellcheck shell=bash
# For ui_looking.sh and ui_parts.sh, not to be started alone. Needs `t`, a folder that is removed at the end.
# find_browser [BROWSER]     sets `browser`, empty if there is none
# dump PAGE OUT MS [OPTION]...    the page as it is after MS milliseconds of its own time

find_browser() {
	local b
	browser=${1:-}
	for b in chromium chromium-browser google-chrome "/c/Program Files/Google/Chrome/Application/chrome.exe" "/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"; do
		[ -n "$browser" ] || ! command -v "$b" > /dev/null || browser=$b
	done
}

win() { if command -v cygpath > /dev/null; then cygpath -m "$1"; else echo "$1"; fi; }

# As with a mouse. A computer without one would show the page of a phone, with scroll bars of the browser
mouse=--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4

# With a home of its own: Chrome ends at once if it cannot write there, for example because root was there before.
# A browser that does not start is no mistake of the page, so it gets a second try, and then says why
dump() {
	local url out=$2 ms=$3 try
	url=$(win "$1")
	shift 3
	# shellcheck disable=SC2154 # see the head
	mkdir -p "$t/home"
	for try in 1 2; do
		HOME=$t/home "$browser" --headless --disable-gpu --no-first-run --no-sandbox "$mouse" "$@" \
			--virtual-time-budget="$ms" --dump-dom "file:///${url#/}" 2> "$t/says" | tr -d '\r' > "$out"
		[ ! -s "$out" ] || return 0
		echo "The browser did not start, try $try of 2. It says:"
		tail -n 15 "$t/says"
	done
	return 1
}
