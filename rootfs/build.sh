#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds the root file system of featherNAS. Runs unattended and without root.
#
#   rootfs/build.sh            makes $OUT/rootfs.cpio, rootfs.cpio.xz, sizes.txt and packages.json
#
#   WORK       build directory, kept between runs (default ~/.cache/feathernas)
#   OUT        results (default $WORK/out)
#   VERSION    of the image (default: today, 2026.12.24)
#   RELEASE    name that people see, for example v0.7 (default: none)
#   JOBS       parallel jobs (default: all processors)
#   KERNEL_OUT kernel build directory, only if the kernel has modules that must be on board
#   UPDATE_URL where the NAS looks for new images (default: none. It can be set later on the
#              NAS: "url = http://..." in /etc/feather/update.conf)
#   UPDATE_KEY public keys for updates, 64 hex digits each, one per line (default: rootfs/update.pub)
#   FEATHER_SSH_KEY public key (its text, or a file outside the repo) that may log in as root.
#              Default: none. Leave it out for images that are published
#
# Needs on Debian or Ubuntu: build-essential bc bison cmake cpio file flex git libssl-dev python3 rsync
# unzip wget xz-utils
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/versions.sh"
export WORK=${WORK:-$HOME/.cache/feathernas}
export OUT=${OUT:-$WORK/out}
export VERSION=${VERSION:-$(date -u +%Y.%m.%d)}
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(date -u -d "$(echo "${VERSION%%-*}" | cut -d. -f1-3 | tr . -)" +%s)}
export KERNEL KERNEL_OUT=${KERNEL_OUT:-} UPDATE_URL=${UPDATE_URL:-} UPDATE_KEY=${UPDATE_KEY:-} BUILDROOT
export FEATHER_SSH_KEY=${FEATHER_SSH_KEY:-} RELEASE=${RELEASE:-}
export WEB_DIST=${WEB_DIST:-$here/../web/dist} BOOT_DIR=${BOOT_DIR:-$here/../boot} PARTS_DIR=${PARTS_DIR:-$here/../parts}
mkdir -p "$WORK" "$OUT"

br=$WORK/buildroot-$BUILDROOT
if [ ! -d "$br" ]; then
	tarball=$WORK/buildroot-$BUILDROOT.tar.xz
	[ -s "$tarball" ] || { wget -q -O "$tarball.part" "https://buildroot.org/downloads/${tarball##*/}" && mv "$tarball.part" "$tarball"; }
	echo "$BUILDROOT_SHA256  $tarball" | sha256sum -c --quiet
	mkdir -p "$br.part" && tar -C "$br.part" --strip-components=1 -xf "$tarball" && mv "$br.part" "$br"
fi

# A copy with proper permissions: on a Windows drive every file looks executable
tree=$WORK/tree
rsync -a --delete --exclude old --chmod=D755,F644 "$here/" "$tree/"
grep -rlE '^#!' "$tree/overlay" "$tree/post-build.sh" 2> /dev/null | xargs -r chmod 755

export BR2_DL_DIR=${BR2_DL_DIR:-$WORK/dl}
[ "$(id -u)" -ne 0 ] || export FORCE_UNSAFE_CONFIGURE=1
mk() { env -u CC -u CFLAGS PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin make -C "$br" O="$WORK/br" BR2_EXTERNAL="$tree" BR2_JLEVEL="${JOBS:-$(nproc)}" "$@"; }
mk -s feathernas_defconfig
missing=$(grep -E '^(BR2_|# BR2_.* is not set)' "$tree/configs/feathernas_defconfig" | while IFS= read -r l; do grep -qxF "$l" "$WORK/br/.config" || echo "$l"; done)
[ -z "$missing" ] || { echo "not applied: $missing" >&2; exit 1; }
[ "${1:-}" != toolchain ] || { mk toolchain; exit; }
ls "$WORK"/br/build/toolchain-buildroot/.stamp_installed > /dev/null 2>&1 || echo "The first build makes the compiler as well. That takes much longer than all the rest."
# These are local or configured by files that Buildroot does not watch. Not in the first build: there is nothing to
# throw away yet, and this step would build the compiler without a word
if ls "$WORK"/br/build/busybox-*/.stamp_built > /dev/null 2>&1; then
	mk feather-tools-dirclean dropbear-dirclean busybox-reconfigure > "$WORK/reconfigure.log" 2>&1 || { tail -30 "$WORK/reconfigure.log"; exit 1; }
fi
mk

cp "$WORK/br/images/rootfs.cpio" "$OUT/rootfs.cpio"
xz -T1 --check=crc32 --arm --lzma2=preset=9e,dict=16MiB,lc=0,lp=2,pb=2 -c "$OUT/rootfs.cpio" > "$OUT/rootfs.cpio.xz"
mk -s show-info > "$OUT/packages.json"
"$here/sizes.sh" "$WORK/br/target" "$OUT/rootfs.cpio.xz" > "$OUT/sizes.txt"
cat "$OUT/sizes.txt"
