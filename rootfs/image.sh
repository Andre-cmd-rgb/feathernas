#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# image.sh KERNEL_SOURCE KERNEL_BUILD_DIR DTB_TARGET [OUTPUT]
# Links the root file system into a kernel that has been configured (and usually built) in
# KERNEL_BUILD_DIR, and makes one bootable uImage. The build directory is copied first and not changed.
#   DTB_TARGET   marvell/kirkwood-ts219-6282.dtb for the NAS, arm/versatile-pb.dtb for the emulator
# Env: WORK, OUT, VERSION as for build.sh; CROSS_COMPILE (default "ccache arm-linux-gnueabi-"), JOBS
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=$1 built=$2 dtb=$3
WORK=${WORK:-$HOME/.cache/feathernas} OUT=${OUT:-$WORK/out}
version=$(sed -n 's/^VERSION=//p' "$WORK/br/target/etc/feather-release")
image=${4:-$OUT/feathernas-$version.uimg}
kdir=$WORK/kernel-$(basename "$dtb" .dtb)
mkdir -p "$kdir"
rsync -a --delete --exclude "/usr/initramfs*" "$built/" "$kdir/"
SOURCE_DATE_EPOCH=$(sed -n 's/^BUILT=//p' "$WORK/br/target/etc/feather-release")
export SOURCE_DATE_EPOCH KBUILD_BUILD_TIMESTAMP="@$SOURCE_DATE_EPOCH" KBUILD_BUILD_USER=feathernas KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1
mk() { make -s -C "$src" O="$kdir" ARCH=arm CROSS_COMPILE="${CROSS_COMPILE:-ccache arm-linux-gnueabi-}" "$@"; }
# The kernel image is compressed as a whole, so the root file system goes in uncompressed
"$src/scripts/config" --file "$kdir/.config" --enable BLK_DEV_INITRD --set-str INITRAMFS_SOURCE "$OUT/rootfs.cpio" \
	--enable INITRAMFS_COMPRESSION_NONE --disable KERNEL_LZ4 --disable KERNEL_GZIP --disable KERNEL_LZO --enable KERNEL_XZ
mk olddefconfig
grep -q '^CONFIG_KERNEL_XZ=y' "$kdir/.config"
mk -j"${JOBS:-$(nproc)}" zImage "$dtb"
cat "$kdir/arch/arm/boot/zImage" "$kdir/arch/arm/boot/dts/$dtb" > "$kdir/zImage-dtb"
python3 "$here/../boot/pc/mkimage.py" make "$kdir/zImage-dtb" "$image" "feathernas-$version"
