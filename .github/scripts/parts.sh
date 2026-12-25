#!/bin/bash
# parts.sh key        prints torrents=..., the name for everything that the part "torrents" is made from
# parts.sh get DIR    DIR/torrents.tar.xz, if any run has built it from exactly the same input. Prints have=true or false
# parts.sh build DIR [VERSION]  builds DIR/torrents.tar.xz: a compiler with C++ first, so this takes long. VERSION: of a release.
#                     Without one it is for the tests
# parts.sh sources DIR VERSION  after "build": DIR/torrents-sources.tar, source and licences of everything in it
# Env: WORK, OUT, BUILD_CONTAINER; for get GH_TOKEN
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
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
	# It becomes the date of the files in it, so that the same input gives the same bytes
	export VERSION=${3:-2027.01.01} OUT=${OUT:?}/parts
	bash parts/torrents/build.sh > /tmp/part.log 2>&1 || { tail -n 60 /tmp/part.log; failed "Part torrents" "does not build"; }
	bash parts/torrents/pack.sh "$VERSION" "$OUT"
	cp "$OUT/feathernas-torrents-$VERSION.tar.xz" "$2/torrents.tar.xz"
	size=$(stat -c %s "$2/torrents.tar.xz")
	most=$(sed -n 's/^torrents) most=\([0-9]*\).*/\1/p' rootfs/overlay/usr/lib/feather/part)
	[ $((size + 512)) -le "${most:?}" ] || failed "Part torrents" "$size bytes, but a NAS takes no more than $most"
	passed "Part torrents" "$size bytes, built in $((SECONDS / 60)) minutes"
	;;
sources)
	# shellcheck source=../../rootfs/versions.sh
	. rootfs/versions.sh
	top=feathernas-torrents-$3-sources dl=${BR2_DL_DIR:-${WORK:?}/dl}
	t=$(mktemp -d -p "$WORK")
	trap 'rm -rf "${t:?}"' EXIT
	d=$t/$top
	mkdir -p "$d"/{feathernas,certificates,buildroot/legal-info/{sources,licenses}}
	git -c safe.directory="$repo" archive HEAD | tar -C "$d/feathernas" -xf -
	cp "$WORK/buildroot-$BUILDROOT.tar.xz" "$d/buildroot/"
	env -u CC -u CFLAGS BR2_DL_DIR="$dl" FORCE_UNSAFE_CONFIGURE=1 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
		make -C "$WORK/br-torrents" legal-info > /tmp/part-legal.log 2>&1 || { tail -n 30 /tmp/part-legal.log; failed "Sources of the part" "Buildroot's legal-info failed"; }
	from=$WORK/br-torrents/legal-info to=$d/buildroot/legal-info
	cp "$from/manifest.csv" "$from/buildroot.config" "$to/"
	# What is in the program. The rest of the list only helped to build it
	for p in transmission-feather libcurl mbedtls libzlib musl gcc-final; do
		cp -R "$from/sources/$p"-* "$to/sources/" && cp -R "$from/licenses/$p"-* "$to/licenses/" || failed "Sources of the part" "source or licence of $p is missing"
	done
	cp "$dl/cacert-$(sed -n 's/^CACERT=\([0-9-]*\).*/\1/p' parts/torrents/build.sh).pem" "$d/certificates/" || failed "Sources of the part" "the certificates are missing"
	mkdir -p "$2"
	tar -C "$t" --sort=name --owner=0 --group=0 --numeric-owner --mode=u+rwX,go+rX,go-w --mtime="$(echo "$3" | cut -d. -f1-3 | tr . -) UTC" -cf "$2/torrents-sources.tar" "$top"
	passed "Sources of the part" "$(($(stat -c %s "$2/torrents-sources.tar") / 1000000)) MB: Transmission, curl, mbedTLS, zlib, musl, GCC's libraries, Buildroot, this repository"
	;;
*) sed -n '2,7s/^# *//p' "$0"; exit 2 ;;
esac
