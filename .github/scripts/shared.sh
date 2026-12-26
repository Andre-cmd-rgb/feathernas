#!/bin/bash
# shared.sh get NAME...      unpacks what an earlier run on any branch has built from exactly the same input. NAME = kind and key:
#                            packages-KEY   the finished packages of the system and its compiler
#                            toolchain-KEY  only the compiler, for a run that has to build the packages
#                            kernels-KEY    the two kernels, finished
#                            web-KEY        the web programs
#                            ccache-WORK    compiled files of the kernels of the same work, only for ccache
#                            Prints an output for each kind, true or false. Then nothing of that is built again
# shared.sh put DIR KIND...  packs what this run had to build itself, for the others
# Env: WORK, WEB_DIST, CCACHE_DIR. The keys: buildroot.sh keys, kernels.sh key, web.sh key. A release uses them as well: its image and its part
# have to be equal byte for byte to what the owner has built from the sources alone, or scripts/release-sign.sh signs nothing
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
WORK=${WORK:?build directory}
what=$1
shift
case $what in
get)
	take() { # KIND NAME FOLDER
		local t part r=false
		t=$(mktemp -d)
		mkdir -p "$3"
		if [ "$(python3 "$repo/.github/scripts/artifacts.py" get "$2" "$t")" != 0 ]; then
			# First into a folder of its own: half of an archive is worse than none
			part=$(mktemp -d -p "$3")
			if tar -C "$part" --zstd -xf "$t/1/$1.tar.zst"; then
				find "$part" -mindepth 1 -maxdepth 1 -exec mv -t "$3" {} +
				r=true
			else
				echo "::warning title=What an earlier run has built::$2 cannot be unpacked, so it is built again" >&2
			fi
			rm -rf "$part"
		fi
		rm -rf "$t"
		echo "$1=$r"
	}
	mkdir -p "$WORK"
	said=$(mktemp -d) all=()
	for name; do
		to=$WORK
		case ${name%%-*} in web) to=$WEB_DIST ;; ccache) to=$CCACHE_DIR ;; esac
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
		packages)
			# With the two downloads that a build with finished packages can still need
			bash "$repo/.github/scripts/buildroot.sh" trim >&2
			(cd "$WORK" && tar -I 'zstd -3 -T0' -cf "$to/$kind.tar.zst" br tree dl/feather-tools buildroot-*.tar.xz)
			;;
		toolchain) tar -C "$WORK" -I 'zstd -3 -T0' -cf "$to/$kind.tar.zst" br ;; # trimmed by the step before
		kernels) bash "$repo/.github/scripts/kernels.sh" pack "$to/$kind.tar.zst" ;;
		web) tar -C "$WEB_DIST" -I 'zstd -3' -cf "$to/$kind.tar.zst" . ;;
		ccache) tar -C "$CCACHE_DIR" -I 'zstd -1 -T0' -cf "$to/$kind.tar.zst" . ;;
		esac
	done
	ls -lh "$to"
	;;
*) sed -n '2,12s/^# *//p' "$0"; exit 2 ;;
esac
