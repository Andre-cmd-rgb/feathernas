#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds transmission-daemon for the part "torrents": one static program. Without root.
#   parts/torrents/build.sh [mbedtls|openssl] [Os|O2] [pie]     makes $OUT/transmission-daemon, and $OUT/ask/ for the VPN
#   (with mbedtls only)
#   parts/torrents/build.sh toolchain       only the compiler
#   parts/torrents/build.sh settings        builds nothing, only makes $WORK/br-torrents ready, for "make legal-info", and fetches the certificates
# Env: VERSION, WORK, OUT, JOBS, BR2_DL_DIR as for rootfs/build.sh. It has a compiler of its own, because the one of the image has no C++
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../../rootfs/versions.sh
. "$here/../../rootfs/versions.sh"
CACERT=2026-12-03 CACERT_SHA256=e356a5219f234da64b8589947e3a6f1ed9fc0906358c8d354d804bf3c0ff2f12 # change both together
only=
case ${1:-} in toolchain | settings) only=$1 && shift ;; esac
tls=${1:-mbedtls} speed=${2:-Os} pie=${3:-}
export WORK=${WORK:-$HOME/.cache/feathernas}
export OUT=${OUT:-$WORK/out}
export BR2_DL_DIR=${BR2_DL_DIR:-$WORK/dl}
export VERSION=${VERSION:-$(date -u +%Y.%m.%d)}
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(date -u -d "$(echo "${VERSION%%-*}" | cut -d. -f1-3 | tr . -)" +%s)}
mkdir -p "$WORK" "$OUT"
br=$WORK/buildroot-$BUILDROOT
if [ ! -d "$br" ]; then
	tarball=$WORK/buildroot-$BUILDROOT.tar.xz
	[ -s "$tarball" ] || wget -q -O "$tarball" "https://buildroot.org/downloads/buildroot-$BUILDROOT.tar.xz"
	echo "$BUILDROOT_SHA256  $tarball" | sha256sum -c --quiet
	tar -C "$WORK" -xJf "$tarball"
fi
tree=$WORK/tree-torrents
rsync -a --delete --chmod=D755,F644 "$here/" "$tree/"
cat "$here/configs/torrents_defconfig" "$here/configs/tls-$tls" ${pie:+"$here/configs/pie"} > "$tree/configs/torrents_defconfig"
[ "$speed" != O2 ] || sed -i 's/^BR2_OPTIMIZE_S=y/BR2_OPTIMIZE_2=y/' "$tree/configs/torrents_defconfig"
[ "$(id -u)" -ne 0 ] || export FORCE_UNSAFE_CONFIGURE=1
o=$WORK/br-torrents${pie:+-pie} # a compiler of its own
mk() { env -u CC -u CFLAGS PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin make -C "$br" O="$o" BR2_EXTERNAL="$tree" BR2_JLEVEL="${JOBS:-$(nproc)}" "$@"; }
mk -s torrents_defconfig
missing=$(grep -E '^(BR2_|# BR2_.* is not set)' "$tree/configs/torrents_defconfig" | while IFS= read -r l; do grep -qxF "$l" "$o/.config" || echo "$l"; done)
[ -z "$missing" ] || { echo "not applied: $missing" >&2; exit 1; }
[ "$only" != toolchain ] || { mk toolchain; exit; }
# The authorities that sign certificates, as Mozilla knows them. For trackers with https
pem=$BR2_DL_DIR/cacert-$CACERT.pem
mkdir -p "$BR2_DL_DIR"
[ -s "$pem" ] || wget -q -O "$pem" "https://curl.se/ca/cacert-$CACERT.pem"
echo "$CACERT_SHA256  $pem" | sha256sum -c --quiet
[ "$only" != settings ] || exit 0
# Buildroot does not notice such changes
now="$tls $speed $(cat "$tree"/package/*/* "$tree"/patches/*/* "$tree"/ask/* | sha256sum | cut -c1-12)"
if [ -d "$o/build" ] && [ "$(cat "$o/.made" 2> /dev/null || true)" != "$now" ]; then
	for p in mbedtls libopenssl zlib libcurl transmission-feather feather-ask; do mk -s $p-dirclean; done
fi
echo "$now" > "$o/.made"
echo "$tls" > "$o/.tls"
mk
grep -v "^#" "$pem" > "$OUT/cacert.pem"
cp "$o/target/usr/bin/transmission-daemon" "$OUT/transmission-daemon"
if [ "$tls" = mbedtls ]; then
	install -D -m 755 "$o/target/usr/bin/ask" "$OUT/ask/ask"
	install -D -m 644 "$here/ask/roots.crt" "$OUT/ask/roots.crt"
fi
mk -s show-info > "$OUT/packages.json" # names, versions and licences, for the archive with the sources
