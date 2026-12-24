#!/bin/bash
# Build the TS-219P+ kernel. Run inside the build workspace as: scripts/build-kernel.sh [source dir]
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
src=${1:-/root/src/linux-6.18.71}
out=${OUT:-/root/build/ts219p}
mkdir -p "$out"
mk() { make -C "$src" O="$out" ARCH=arm CROSS_COMPILE="ccache arm-linux-gnueabi-" "$@"; }
mk -s mvebu_v5_defconfig
"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" "$repo/kernel/ts219p.config" > "$out/merge.log"
mk -s olddefconfig
# Report every requested option that did not stick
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
