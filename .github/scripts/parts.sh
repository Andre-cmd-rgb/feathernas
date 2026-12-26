#!/bin/bash
# parts.sh key        prints torrents=..., the name for everything that the part "torrents" is made from
# parts.sh get DIR    DIR/torrents.tar.xz, if any run has built it from exactly the same input. Prints have=true or false
# parts.sh compiler DIR   its compiler with C++, which takes most of the time: from any run that has built it from exactly the same input, else built
#                     here and put into DIR for the others. Prints name=... and new=true or false. "build" goes on with it
# parts.sh build DIR [VERSION]  builds DIR/torrents.tar.xz, and the compiler before if it is not there. VERSION: of a release.
#                     Without one it is for the tests
# parts.sh sources DIR VERSION  DIR/torrents-sources.tar, source and licences of everything in it. Builds nothing
# Env: WORK, OUT, BUILD_CONTAINER; for get and compiler GH_TOKEN
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
key() {
	{ git -c safe.directory="$repo" ls-files -s parts rootfs/versions.sh .github/scripts/parts.sh | grep -v '\.md$'
		sed -n '/^kernel=/,/^image=/p' .github/scripts/deps.sh # not those of the tests
		echo "${BUILD_CONTAINER:-}"; } | sha256sum | cut -c 1-20
}
# Like the one of the image, see buildroot.sh: its version, settings that are not about single packages, and what it is built with
compiler() {
	{ grep '^BUILDROOT' rootfs/versions.sh
		grep -hE '^(# )?BR2_' parts/torrents/configs/torrents_defconfig | grep -vE 'BR2_(PACKAGE|TARGET_ROOTFS|GLOBAL_PATCH)_'
		git -c safe.directory="$repo" ls-files -s parts/torrents/patches | grep -E '/(gcc|binutils|musl|linux-headers)/' || true
		echo "${BUILD_CONTAINER:-}"
		debian '^((gcc|g\+\+|cpp|binutils|libc6-dev|libstdc\+\+)|(cmake|make|bison|flex) )'; } | sha256sum | cut -c 1-20
}
case ${1:-} in
key) echo "torrents=$(key)" ;;
get)
	mkdir -p "$2"
	t=$(mktemp -d)
	trap 'rm -rf "${t:?}"' EXIT
	if [ "$(python3 .github/scripts/artifacts.py get "part-torrents-$(key)" "$t")" != 0 ] && cp "$t/1/torrents.tar.xz" "$2/"; then echo have=true; else echo have=false; fi
	;;
compiler)
	mkdir -p "$2" "${WORK:?}"
	name=compiler-torrents-$(compiler) new=false
	t=$(mktemp -d)
	trap 'rm -rf "${t:?}"' EXIT
	if [ "$(python3 .github/scripts/artifacts.py get "$name" "$t")" = 0 ] || ! tar -C "$t" --zstd -xf "$t/1/compiler.tar.zst" || ! mv "$t/br-torrents" "$WORK/"; then
		new=true
		bash parts/torrents/build.sh toolchain > /tmp/part.log 2>&1 || { tail -n 60 /tmp/part.log >&2; failed "Compiler of the part torrents" "does not build" >&2; }
		# Without the unpacked sources, like buildroot.sh trim
		find "$WORK/br-torrents/build" -mindepth 2 -maxdepth 2 ! -path '*/buildroot-config/*' ! -name '.stamp_*' ! -name '.files-list*' -exec rm -rf {} +
		tar -C "$WORK" -I 'zstd -3 -T0' -cf "$2/compiler.tar.zst" br-torrents
	fi
	echo "name=$name"
	echo "new=$new"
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
	VERSION=$3 bash parts/torrents/build.sh settings > /tmp/part-legal.log 2>&1 || { tail -n 30 /tmp/part-legal.log; failed "Sources of the part" "Buildroot cannot be made ready"; }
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
*) sed -n '2,9s/^# *//p' "$0"; exit 2 ;;
esac
