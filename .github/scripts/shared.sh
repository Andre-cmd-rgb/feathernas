#!/bin/bash
# shared.sh get PACKAGES KERNELS HAVE    unpacks what another branch has built from exactly the same input: the finished
#                                        packages (not if HAVE is true) and the compiled files of the kernels. Prints outputs
# shared.sh put DIR                      packs what this run had to build itself, for the others
# Env: WORK, CCACHE_DIR; for put PACKAGES and KERNELS, "true" = was there already
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
WORK=${WORK:?build directory}
case $1 in
get)
	take() { # NAME FILE TARGET
		local t r=1
		t=$(mktemp -d)
		[ "$(python3 "$repo/.github/scripts/artifacts.py" get "$1" "$t")" = 0 ] || { mkdir -p "$3" && tar -C "$3" --zstd -xf "$t/1/$2" && r=0; }
		rm -rf "$t"
		return $r
	}
	packages=${4:-}
	[ "$packages" = true ] || ! take "$2" packages.tar.zst "$WORK" || packages=true
	kernels=false
	! take "$3" kernels.tar.zst "$CCACHE_DIR" || kernels=true
	echo "packages=${packages:-false}"
	echo "kernels=$kernels"
	;;
put)
	mkdir -p "$2"
	to=$(cd "$2" && pwd) packages=false kernels=false
	if [ "${PACKAGES:-}" != true ]; then
		bash "$repo/.github/scripts/buildroot.sh" trim >&2
		# With the two downloads that a build with finished packages can still need
		(cd "$WORK" && tar -I 'zstd -3 -T0' -cf "$to/packages.tar.zst" br tree dl/feather-tools buildroot-*.tar.xz) && packages=true
	fi
	if [ "${KERNELS:-}" != true ]; then tar -C "$CCACHE_DIR" -I 'zstd -1 -T0' -cf "$to/kernels.tar.zst" . && kernels=true; fi
	ls -lh "$to" >&2
	echo "packages=$packages"
	echo "kernels=$kernels"
	;;
*) sed -n '2,5s/^# *//p' "$0"; exit 2 ;;
esac
