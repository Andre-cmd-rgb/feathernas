#!/bin/bash
# Build the emulator kernel (QEMU versatilepb, ARMv5). Usage: build-kernel-qemu.sh [source dir]
# Env: OUT=output dir, JOBS=parallel jobs, EXTRA=extra config fragment
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
src=${1:-/root/src/linux-6.18.71}
out=${OUT:-/root/build/qemu}
mkdir -p "$out"
mk() { make -C "$src" O="$out" ARCH=arm CROSS_COMPILE="ccache arm-linux-gnueabi-" "$@"; }
mk -s versatile_defconfig
"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" "$repo/kernel/qemu-armv5.config" ${EXTRA:-} > "$out/merge.log"
mk -s olddefconfig
grep -hE '^CONFIG_' "$repo/kernel/qemu-armv5.config" ${EXTRA:-} | while IFS= read -r l; do grep -qxF "$l" "$out/.config" || echo "NOT APPLIED: $l"; done
[ "${CONFIG_ONLY:-}" ] && exit 0
mk -j"${JOBS:-4}" zImage dtbs modules
ls -l "$out/arch/arm/boot/zImage" "$out/arch/arm/boot/dts/arm/versatile-pb.dtb"
echo "Boot: qemu-system-arm -M versatilepb -cpu arm926 -m 256 -kernel zImage -dtb versatile-pb.dtb -nographic -append 'console=ttyAMA0' -initrd ... -device virtio-blk-pci,... -device virtio-net-pci,..."
