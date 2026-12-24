#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds the kernel for the TS-219P+ with the settings of kernel/ts219p.config.
#   build-kernel.sh [SOURCE]     a tree made by rootfs/kernel-tree.sh (default $WORK/linux)
# Env: OUT           build directory (default $WORK/kernel)
#      JOBS          parallel jobs (default: all processors)
#      CONFIG_ONLY=1 stop after the settings
# Prints "NOT APPLIED" for every wanted setting that did not make it into the result.
# $OUT/uImage is the kernel alone, to see that it builds. rootfs/image.sh puts the system into it.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
WORK=${WORK:-$HOME/.cache/feathernas}
src=${1:-$WORK/linux}
out=${OUT:-$WORK/kernel}
mkdir -p "$out"
mk() { make -C "$src" O="$out" ARCH=arm CROSS_COMPILE="ccache arm-linux-gnueabi-" "$@"; }
mk -s mvebu_v5_defconfig
"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" "$repo/kernel/ts219p.config" > "$out/merge.log"
mk -s olddefconfig
while IFS= read -r l; do
	case $l in
	CONFIG_*=n) s=${l%%=*}; grep -q "^$s=" "$out/.config" && echo "NOT APPLIED: $l" ;;
	CONFIG_*) grep -qxF "$l" "$out/.config" || echo "NOT APPLIED: $l (now: $(grep -E "^(# )?${l%%=*}[ =]" "$out/.config" || echo absent))" ;;
	"# CONFIG_"*" is not set") s=${l#\# }; s=${s%% *}; grep -q "^$s=" "$out/.config" && echo "NOT APPLIED: $l" ;;
	esac
done < "$repo/kernel/ts219p.config" || true
[ "${CONFIG_ONLY:-}" ] && exit 0
mk -j"${JOBS:-$(nproc)}" zImage modules marvell/kirkwood-ts219-6282.dtb
cat "$out/arch/arm/boot/zImage" "$out/arch/arm/boot/dts/marvell/kirkwood-ts219-6282.dtb" > "$out/zImage-dtb"
python3 "$repo/boot/pc/mkimage.py" make "$out/zImage-dtb" "$out/uImage" "featherNAS $(cat "$out/include/config/kernel.release")"
python3 "$repo/boot/pc/mkimage.py" check "$out/uImage"
ls -l "$out/uImage" "$out/vmlinux"
