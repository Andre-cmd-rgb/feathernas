#!/bin/bash
# shared.sh get NAME...      unpacks what an earlier run on any branch has built from exactly the same input. NAME = kind and key:
#                            packages-KEY   the finished packages of the system and its compiler
#                            kernels-KEY    the two kernels, finished
#                            web-KEY        the web programs
#                            Prints an output for each kind, true or false. Then nothing of that is built again
# shared.sh put DIR KIND...  packs what this run had to build itself, for the others
# Env: WORK, WEB_DIST. The keys: buildroot.sh keys, kernels.sh key, web.sh key. Never used for a release
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
WORK=${WORK:?build directory}
what=$1
shift
case $what in
get)
	take() { # KIND NAME FOLDER
		local t r=false
		t=$(mktemp -d)
		mkdir -p "$3"
		if [ "$(python3 "$repo/.github/scripts/artifacts.py" get "$2" "$t")" != 0 ]; then
			# Half of an archive is worse than none
			tar -C "$3" --zstd -xf "$t/1/$1.tar.zst" && r=true || failed "What an earlier run has built" "$2 is damaged"
		fi
		rm -rf "$t"
		echo "$1=$r"
	}
	mkdir -p "$WORK"
	said=$(mktemp -d) all=()
	for name; do
		to=$WORK
		[ "${name%%-*}" != web ] || to=$WEB_DIST
		take "${name%%-*}" "$name" "$to" > "$said/${name%%-*}" &
		all+=($!)
	done
	for p in "${all[@]}"; do wait "$p"; done
	cat "$said"/*
	;;
put)
	mkdir -p "$1"
	to=$(cd "$1" && pwd)
	shift
	for kind; do
		case $kind in
		packages) bash "$repo/.github/scripts/buildroot.sh" trim >&2 && tar -C "$WORK" -I 'zstd -3 -T0' -cf "$to/$kind.tar.zst" br tree ;;
		kernels) bash "$repo/.github/scripts/kernels.sh" pack "$to/$kind.tar.zst" ;;
		web) tar -C "$WEB_DIST" -I 'zstd -3' -cf "$to/$kind.tar.zst" . ;;
		esac
	done
	ls -lh "$to"
	;;
*) sed -n '2,9s/^# *//p' "$0"; exit 2 ;;
esac
