#!/bin/bash
# The parts of the system that are files of their own, see rootfs/overlay/usr/lib/feather/part. NAME: torrents or tailscale
# parts.sh key NAME        prints NAME=..., the name for everything that this part is made from
# parts.sh get NAME DIR    DIR/NAME.tar.xz, if any run has built it from exactly the same input. Prints have=true or false
# parts.sh compiler NAME DIR   for torrents: its compiler with C++, which takes most of the time, from any run that has built it from exactly the
#                     same input, else built here and put into DIR for the others. Prints name=... and new=true or false. "build" goes on with it.
#                     tailscale needs none: that of Go is fetched
# parts.sh build NAME DIR [VERSION]  builds DIR/NAME.tar.xz, and the compiler before if it is not there. VERSION: of a release.
#                     Without one it is for the tests, which for tailscale need DIR/tailscale-world-* too
# parts.sh sources NAME DIR VERSION  DIR/NAME-sources.tar, source and licences of everything in it. Builds nothing
# Env: WORK, OUT, BUILD_CONTAINER; for get and compiler GH_TOKEN
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
what=${1:-} part=${2:-}
case $what in key | get | compiler | build | sources) ;; *) part= ;; esac
case $part in torrents | tailscale) ;; *) sed -n '2,12s/^# *//p' "$0"; exit 2 ;; esac
files() { git -c safe.directory="$repo" ls-files -s "$@"; }
key() {
	{ files "parts/$part" .github/scripts/parts.sh | grep -vE '\.md$|_test\.go$|/walk\.py$'
		case $part in
		torrents) files rootfs/versions.sh ;;
		tailscale) grep '^CACERT=' parts/torrents/build.sh ;;
		esac
		sed -n '/^kernel=/,/^image=/p' .github/scripts/deps.sh # not those of the tests
		echo "${BUILD_CONTAINER:-}"; } | sha256sum | cut -c 1-20
}
# Like the one of the image, see buildroot.sh: its version, settings that are not about single packages, and what it is built with
compiler() {
	{ grep '^BUILDROOT' rootfs/versions.sh
		grep -hE '^(# )?BR2_' parts/torrents/configs/torrents_defconfig | grep -vE 'BR2_(PACKAGE|TARGET_ROOTFS|GLOBAL_PATCH)_'
		files parts/torrents/patches | grep -E '/(gcc|binutils|musl|linux-headers)/' || true
		echo "${BUILD_CONTAINER:-}"
		debian '^((gcc|g\+\+|cpp|binutils|libc6-dev|libstdc\+\+)|(cmake|make|bison|flex) )'; } | sha256sum | cut -c 1-20
}
# The head and the end of the archive with the sources are the same for both
sources_begin() { # VERSION
	top=feathernas-$part-$1-sources
	t=$(mktemp -d -p "${WORK:?}")
	trap 'rm -rf "${t:?}"' EXIT
	d=$t/$top
	mkdir -p "$d"/{feathernas,certificates}
	git -c safe.directory="$repo" archive HEAD | tar -C "$d/feathernas" -xf -
}
sources_end() { # DIR VERSION WORDS
	cp "$dl/cacert-$(sed -n 's/^CACERT=\([0-9-]*\).*/\1/p' parts/torrents/build.sh).pem" "$d/certificates/" || failed "Sources of the part $part" "the certificates are missing"
	mkdir -p "$1"
	tar -C "$t" --sort=name --owner=0 --group=0 --numeric-owner --mode=u+rwX,go+rX,go-w --mtime="$(echo "$2" | cut -d. -f1-3 | tr . -) UTC" -cf "$1/$part-sources.tar" "$top"
	passed "Sources of the part $part" "$(($(stat -c %s "$1/$part-sources.tar") / 1000000)) MB: $3, this repository"
}
dl=${BR2_DL_DIR:-${WORK:-}/dl}
log=/tmp/part-$part.log
case $what in
key) echo "$part=$(key)" ;;
get)
	mkdir -p "$3"
	t=$(mktemp -d)
	trap 'rm -rf "${t:?}"' EXIT
	if [ "$(python3 .github/scripts/artifacts.py get "part-$part-$(key)" "$t")" != 0 ] && cp "$t/1/"* "$3/" && [ -s "$3/$part.tar.xz" ]; then echo have=true; else echo have=false; fi
	;;
compiler)
	mkdir -p "$3" "${WORK:?}"
	if [ "$part" = tailscale ]; then
		echo name=
		echo new=false
		exit
	fi
	name=compiler-torrents-$(compiler) new=false
	t=$(mktemp -d)
	trap 'rm -rf "${t:?}"' EXIT
	if [ "$(python3 .github/scripts/artifacts.py get "$name" "$t")" = 0 ] || ! tar -C "$t" --zstd -xf "$t/1/compiler.tar.zst" || ! mv "$t/br-torrents" "$WORK/"; then
		new=true
		bash parts/torrents/build.sh toolchain > "$log" 2>&1 || { tail -n 60 "$log" >&2; failed "Compiler of the part torrents" "does not build" >&2; }
		# Without the unpacked sources, like buildroot.sh trim
		find "$WORK/br-torrents/build" -mindepth 2 -maxdepth 2 ! -path '*/buildroot-config/*' ! -name '.stamp_*' ! -name '.files-list*' -exec rm -rf {} +
		tar -C "$WORK" -I 'zstd -3 -T0' -cf "$3/compiler.tar.zst" br-torrents
	fi
	echo "name=$name"
	echo "new=$new"
	;;
build)
	mkdir -p "$3"
	# It becomes the date of the files in it, so that the same input gives the same bytes
	export VERSION=${4:-2027.01.01} OUT=${OUT:?}/parts
	bash "parts/$part/build.sh" > "$log" 2>&1 || { tail -n 60 "$log"; failed "Part $part" "does not build"; }
	bash "parts/$part/pack.sh" "$VERSION" "$OUT"
	cp "$OUT/feathernas-$part-$VERSION.tar.xz" "$3/$part.tar.xz"
	if [ "$part" = tailscale ] && [ -z "${4:-}" ]; then
		bash parts/tailscale/build.sh world > "$log" 2>&1 || { tail -n 60 "$log"; failed "Part $part" "its tailnet for the tests does not build"; }
		cp "$OUT"/tailscale-world-* "$3/"
	fi
	size=$(stat -c %s "$3/$part.tar.xz")
	most=$(sed -n "s/^$part) most=\([0-9]*\).*/\1/p" rootfs/overlay/usr/lib/feather/part)
	[ $((size + 512)) -le "${most:?}" ] || failed "Part $part" "$size bytes, but a NAS takes no more than $most"
	passed "Part $part" "$size bytes, built in $((SECONDS / 60)) minutes"
	;;
sources)
	case $part in
	torrents)
		# shellcheck source=../../rootfs/versions.sh
		. rootfs/versions.sh
		VERSION=$4 bash parts/torrents/build.sh settings > "$log" 2>&1 || { tail -n 30 "$log"; failed "Sources of the part $part" "Buildroot cannot be made ready"; }
		sources_begin "$4"
		mkdir -p "$d"/buildroot/legal-info/{sources,licenses}
		cp "$WORK/buildroot-$BUILDROOT.tar.xz" "$d/buildroot/"
		env -u CC -u CFLAGS BR2_DL_DIR="$dl" FORCE_UNSAFE_CONFIGURE=1 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
			make -C "$WORK/br-torrents" legal-info > "$log" 2>&1 || { tail -n 30 "$log"; failed "Sources of the part $part" "Buildroot's legal-info failed"; }
		from=$WORK/br-torrents/legal-info to=$d/buildroot/legal-info
		cp "$from/manifest.csv" "$from/buildroot.config" "$to/"
		# What is in the program. The rest of the list only helped to build it
		for p in transmission-feather libcurl mbedtls libzlib musl gcc-final; do
			cp -R "$from/sources/$p"-* "$to/sources/" && cp -R "$from/licenses/$p"-* "$to/licenses/" || failed "Sources of the part $part" "source or licence of $p is missing"
		done
		sources_end "$3" "$4" "Transmission, curl, mbedTLS, zlib, musl, GCC's libraries, Buildroot"
		;;
	tailscale)
		bash parts/tailscale/build.sh fetch > "$log" 2>&1 || { tail -n 30 "$log"; failed "Sources of the part $part" "they cannot be fetched"; }
		bash parts/tailscale/build.sh modules > "$log.modules" 2> "$log" || { tail -n 30 "$log"; failed "Sources of the part $part" "nobody knows what is in it"; }
		sources_begin "$4"
		mkdir -p "$d"/{go,modules}
		cp "$dl/go$(sed -n 's/^GO=\([0-9.]*\).*/\1/p' parts/tailscale/build.sh).src.tar.gz" "$d/go/" # with its licence
		n=0
		while read -r name version dir; do
			# The file as it was published, which go.sum knows, and beside it the licence to read
			to=$d/modules/$name@$version from=${dir##*/go-modules/}
			mkdir -p "$to"
			cp "$dl/go-modules/cache/download/${from%@*}/@v/$version.zip" "$to/source.zip" || failed "Sources of the part $part" "the source of $name is missing"
			find "$dir" -maxdepth 1 -type f \( -name 'LICEN[CS]E*' -o -name 'COPYING*' -o -name 'NOTICE*' -o -name 'PATENTS*' \) -exec cp {} "$to/" \;
			compgen -G "$to/LICEN[CS]E*" > /dev/null || compgen -G "$to/COPYING*" > /dev/null || failed "Sources of the part $part" "no licence of $name"
			# parts/tailscale/README.md says which licence it is. So nothing new gets in without a look at it
			grep -qF "| \`$name\` " parts/tailscale/README.md || failed "Sources of the part $part" "$name is not in the list in parts/tailscale/README.md"
			n=$((n + 1))
		done < "$log.modules"
		[ "$n" -gt 5 ] || failed "Sources of the part $part" "only $n modules"
		sources_end "$3" "$4" "Go, Tailscale and $((n - 1)) other modules"
		;;
	esac
	;;
esac
