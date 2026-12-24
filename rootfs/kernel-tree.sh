#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# kernel-tree.sh DIR [SERIES...]     an unpacked kernel source with our patches
#   kernel-tree.sh /tmp/linux                      the kernel of versions.sh plus kernel/patches/fixes, which every
#                                                  image needs (without them Windows 11 cannot read files)
#   kernel-tree.sh /tmp/linux crypto dataplane     then also these series, in this order
# Then: scripts/build-kernel.sh DIR, and rootfs/image.sh DIR ...
# The image can tell which series it has: all but "fixes" are in the kernel's version ("uname -r").
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/versions.sh"
dir=$1
shift
WORK=${WORK:-$HOME/.cache/feathernas}
mkdir -p "$WORK"
tarball=$WORK/linux-$KERNEL.tar.xz
[ -s "$tarball" ] || { wget -q -O "$tarball.part" "https://cdn.kernel.org/pub/linux/kernel/v${KERNEL%%.*}.x/${tarball##*/}" && mv "$tarball.part" "$tarball"; }
echo "$KERNEL_SHA256  $tarball" | sha256sum -c --quiet
[ ! -e "$dir" ] || { echo "$dir exists already" >&2; exit 1; }
mkdir -p "$dir.part"
tar -C "$dir.part" --strip-components=1 -xf "$tarball"
for series in fixes "$@"; do
	for p in "$here/../kernel/patches/$series"/*.patch; do
		echo "$series: ${p##*/}"
		patch -d "$dir.part" -p1 -s -N < "$p"
	done
	[ "$series" = fixes ] || printf %s "+$series" >> "$dir.part/localversion-feather"
done
# So that others can see later whether this source is still up to date
(cd "$here/../kernel/patches" && for series in fixes "$@"; do sha256sum "$series"/*.patch; done) > "$dir.part/.feather-patches"
mv "$dir.part" "$dir"
