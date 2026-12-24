#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Build the x86 test kernel with several CPUs' worth of debugging. Usage: OUT=dir build-x86.sh SOURCE
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=$1 out=$OUT
mkdir -p "$out"
mk() { make -C "$src" O="$out" ARCH=x86_64 CC="ccache gcc" "$@"; }
mk -s x86_64_defconfig kvm_guest.config
"$src/scripts/kconfig/merge_config.sh" -m -O "$out" "$out/.config" "$here/debug-x86.config" > "$out/merge.log"
mk -s olddefconfig
grep -E '^CONFIG_.*=[ym]$' "$here/debug-x86.config" | while read -r l; do grep -qxF "$l" "$out/.config" || echo "NOT APPLIED: $l"; done
mk -s -j"${JOBS:-4}" bzImage
ls -l "$out/arch/x86/boot/bzImage"
