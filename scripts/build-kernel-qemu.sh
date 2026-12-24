#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds the kernel for the emulator: QEMU's versatilepb, an ARMv5 machine like the NAS, but slower than any speed test
# could use. Settings: kernel/qemu-armv5.config.
#   build-kernel-qemu.sh [SOURCE]     a tree made by rootfs/kernel-tree.sh (default $WORK/linux)
# Env: OUT           build directory (default $WORK/kernel-qemu)
#      EXTRA         more files with settings, for example tests/qemu-extra.config
#      JOBS          parallel jobs (default: all processors)
#      CONFIG_ONLY=1 stop after the settings
# Prints "NOT APPLIED" for every wanted setting that did not make it into the result.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
WORK=${WORK:-$HOME/.cache/feathernas}
src=${1:-$WORK/linux}
out=${OUT:-$WORK/kernel-qemu}
mkdir -p "$out"
mk() { make -C "$src" O="$out" ARCH=arm CROSS_COMPILE="ccache arm-linux-gnueabi-" "$@"; }
mk -s versatile_defconfig
"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" "$repo/kernel/qemu-armv5.config" ${EXTRA:-} > "$out/merge.log"
mk -s olddefconfig
grep -hE '^CONFIG_' "$repo/kernel/qemu-armv5.config" ${EXTRA:-} | while IFS= read -r l; do grep -qxF "$l" "$out/.config" || echo "NOT APPLIED: $l"; done
[ "${CONFIG_ONLY:-}" ] && exit 0
mk -j"${JOBS:-$(nproc)}" zImage dtbs modules
ls -l "$out/arch/arm/boot/zImage" "$out/arch/arm/boot/dts/arm/versatile-pb.dtb"
