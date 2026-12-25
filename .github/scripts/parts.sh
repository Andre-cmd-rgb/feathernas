#!/bin/bash
# parts.sh key        prints torrents=..., the name for everything that the part "torrents" is made from
# parts.sh get DIR    DIR/torrents.tar.xz, if any run has built it from exactly the same input. Prints have=true or false
# parts.sh build DIR  builds it: a compiler with C++ first, so this takes long
# It is only for the tests here. Nobody signs it, and nobody gets it
# Env: WORK, OUT, BUILD_CONTAINER; for get GH_TOKEN
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
# The version only becomes the date of the files in it, so that the same input gives the same bytes
version=2027.01.01
key() {
	{ git -c safe.directory="$repo" ls-files -s parts rootfs/versions.sh .github/scripts/deps.sh .github/scripts/parts.sh | grep -v '\.md$'
		echo "${BUILD_CONTAINER:-}"; } | sha256sum | cut -c 1-20
}
case ${1:-} in
key) echo "torrents=$(key)" ;;
get)
	mkdir -p "$2"
	t=$(mktemp -d)
	trap 'rm -rf "${t:?}"' EXIT
	if [ "$(python3 .github/scripts/artifacts.py get "part-torrents-$(key)" "$t")" != 0 ] && cp "$t/1/torrents.tar.xz" "$2/"; then echo have=true; else echo have=false; fi
	;;
build)
	mkdir -p "$2"
	export VERSION=$version OUT=${OUT:?}/parts
	bash parts/torrents/build.sh > /tmp/part.log 2>&1 || { tail -n 60 /tmp/part.log; failed "Part torrents" "does not build"; }
	bash parts/torrents/pack.sh "$version" "$OUT"
	cp "$OUT/feathernas-torrents-$version.tar.xz" "$2/torrents.tar.xz"
	passed "Part torrents" "$(stat -c %s "$2/torrents.tar.xz") bytes, built in $((SECONDS / 60)) minutes"
	;;
*) sed -n '2,6s/^# *//p' "$0"; exit 2 ;;
esac
