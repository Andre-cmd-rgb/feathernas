#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# The quick checks: minutes, without a NAS, without root, and nothing is left behind.
#   check.sh             all of them ("make check")
#   check.sh PART...     only these:
#      files    every program names its licence, boot/boot-ctl fits its sources, the documents name only what exists
#      shell    shellcheck finds nothing to warn about
#      python   pyflakes finds no mistakes, and the judge of the leak test misses nothing
#      boot     boot/tests, as far as they need no files from a NAS of your own
#      tool     the C programs of the image: compiler warnings, tests/test_tool.py
#      halves   the decisions about the two halves of a mirror, in every order of events (tests/test_halves.py)
#      system   scripts of the image on files, with power cuts: tests/test_settings.py
#      web      the tests of the web page and its helper
# What cannot run here gives a line "NOT TESTED: ..." with the reason. That is no failure, but the end repeats it.
# Packages on Debian 13: shellcheck pyflakes3 gcc fdisk dosfstools busybox curl, and Rust for "web".
set -uo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo" || exit
WORK=${WORK:-$HOME/.cache/feathernas}
export PYTHONDONTWRITEBYTECODE=1 # pyflakes and the tests leave no __pycache__
failed='' missing=''
bad() { echo "FAILED: $*"; failed="$failed $part"; }
not_tested() { echo "NOT TESTED: $*"; missing="$missing
  $*"; }
tracked() { git -c safe.directory="$repo" ls-files -- "$@"; }
first_line() { IFS= read -r line < "$1" 2> /dev/null; printf '%s\n' "$line"; }

shell_files() {
	local f
	tracked | while IFS= read -r f; do
		case $f in
		boot/boot-ctl | boot/flash-ctl) ;; # made from files that are checked
		*.sh) echo "$f" ;;
		*.png | *.patch) ;;
		*) case $(first_line "$f") in '#!'*sh | '#!'*'sh '*) echo "$f" ;; esac ;;
		esac
	done
}

check_files() {
	local f none t
	t=$(mktemp)
	# web/ says it once for everything, in web/Cargo.toml
	none=$({ shell_files; tracked '*.py' '*.c' '*.h' '*.S' '*.dts' '*.ps1' '*.mk' '*Makefile'; } | grep -v '^web/' | sort -u |
		while IFS= read -r f; do grep -q 'SPDX-License-Identifier: ' "$f" || echo "$f"; done)
	[ -z "$none" ] || bad "no SPDX line in" $none
	for f in boot-ctl flash-ctl; do
		sh boot/pc/join.sh $f "$t" && cmp -s "$t" boot/$f || bad "boot/$f is not what its sources give. Run boot/pc/join.sh"
	done
	rm -f "$t"
	python3 scripts/check-links.py || bad "links"
}

check_shell() {
	command -v shellcheck > /dev/null || { not_tested "shell scripts, shellcheck is missing"; return; }
	# These two are not there yet: their warnings are shown, only errors count
	local later='^(bench/transfer|web)/'
	shell_files | grep -vE "$later" | xargs shellcheck -S warning || bad "shellcheck"
	shell_files | grep -E "$later" | xargs shellcheck -S warning -f gcc || true
	shell_files | grep -E "$later" | xargs shellcheck -S error || bad "shellcheck"
}

check_python() {
	python3 -m pyflakes --version > /dev/null 2>&1 || { not_tested "Python programs, pyflakes is missing"; return; }
	local out
	out=$(tracked '*.py' | xargs python3 -m pyflakes 2>&1 | grep -v 'import \*\|from star imports')
	[ -z "$out" ] || { echo "$out"; bad "pyflakes"; }
	python3 tests/vpn/test_wire.py || bad "tests/vpn/test_wire.py"
}

check_boot() {
	local t log why all=()
	log=$(mktemp -d)
	# Side by side: each has a folder of its own, and the slowest two take most of the time
	for t in boot/tests/test_*.py; do
		python3 "$t" > "$log/${t##*/}" 2>&1 &
		all+=("$! $t")
	done
	for t in "${all[@]}"; do
		echo "-- ${t#* }"
		wait "${t%% *}" || bad "${t#* }"
		tail -n 20 "$log/${t##*/}"
		! why=$(grep -m 1 '^SKIPPED' "$log/${t##*/}") || not_tested "${t##*/}, ${why#SKIPPED: }"
	done
	rm -rf "$log"
}

# The library for the signatures, the same file that Buildroot uses
monocypher() {
	local sum name file
	read -r _ sum name < <(grep '^sha256' rootfs/package/feather-tools/feather-tools.hash)
	file=$WORK/dl/feather-tools/$name
	[ -s "$file" ] || { mkdir -p "${file%/*}" && curl -fsSL -o "$file.part" "https://monocypher.org/download/$name" && mv "$file.part" "$file"; } || return
	echo "$sum  $file" | sha256sum -c --quiet >&2 && echo "$file"
}

check_tool() {
	local tar log why
	command -v gcc sfdisk > /dev/null || { not_tested "C programs, gcc or sfdisk is missing"; return; }
	gcc -fsyntax-only -Wall -Wextra -Wno-format-truncation -Werror -std=gnu11 rootfs/package/feather-tools/src/board.c || bad "board.c"
	tar=$(monocypher) || { not_tested "tests/test_tool.py, Monocypher cannot be downloaded or has a wrong checksum"; return; }
	log=$(mktemp)
	python3 tests/test_tool.py "$tar" 2>&1 | tee "$log" || bad "tests/test_tool.py"
	while IFS= read -r why; do not_tested "test_tool.py, $why"; done < <(sed -n 's/^SKIPPED: //p' "$log")
	rm -f "$log"
}

check_halves() { # STEPS=5: more orders of events, some minutes
	command -v busybox > /dev/null || { not_tested "tests/test_halves.py, BusyBox is missing"; return; }
	python3 tests/test_halves.py ${STEPS:-} || bad "tests/test_halves.py"
}

check_system() {
	command -v busybox > /dev/null || { not_tested "tests/test_settings.py, busybox is missing"; return; }
	python3 tests/test_settings.py || bad "tests/test_settings.py"
}

check_web() {
	command -v cargo > /dev/null || { not_tested "web page and helper, Rust is missing"; return; }
	local log
	log=$(mktemp)
	# One after the other: tests that start programs disturb each other on a busy computer
	(cd web && cargo test --locked --workspace -- --test-threads=1) 2>&1 | tee "$log" || bad "cargo test"
	grep -q '^test result: ok. [1-9]' "$log" || bad "cargo test has run no test"
	rm -f "$log"
	# Only what web/clippy.toml refuses
	if (cd web && cargo clippy --version) > /dev/null 2>&1; then
		(cd web && cargo clippy --locked --workspace --all-targets -- -A clippy::all -D clippy::disallowed_methods) || bad "cargo clippy"
	else
		not_tested "calls that web/clippy.toml refuses, clippy is missing"
	fi
	if command -v node > /dev/null; then python3 tests/vpn/test_page.py || bad "tests/vpn/test_page.py"; else not_tested "VPN files in the page, node is missing"; fi
}

[ $# -gt 0 ] || set -- files shell python boot tool halves system web
for part; do
	case $part in
	files | shell | python | boot | tool | halves | system | web) echo "== $part"; "check_$part" ;;
	*) sed -n '3,16s/^# \{0,1\}//p' "$0" >&2; exit 2 ;;
	esac
done
echo
[ -z "$missing" ] || echo "Not tested:$missing"
[ -z "$failed" ] || { echo "FAILED:$failed"; exit 1; }
echo "No failures in: $*"
