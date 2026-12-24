#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build the tools for the NAS, on Debian 13 like the kernel. Usage: build.sh [output dir] [kernel build dir]
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-$HOME/.cache/feathernas/transfer/nas} kdir=${2:-$HOME/.cache/feathernas/kernel}
mkdir -p "$out/kmod"
arm-linux-gnueabi-gcc -O2 -static -Wall -Wextra -o "$out/nasbench" "$here/nas/nasbench.c"
arm-linux-gnueabi-gcc -O2 -static -Wall -Wextra -o "$out/smbwatch" "$here/nas/smbwatch.c"
arm-linux-gnueabi-strip "$out/nasbench" "$out/smbwatch"
cp "$here/nas/layers.sh" "$out/"
cp "$here"/kmod/feather_*.c "$here/kmod/Makefile" "$out/kmod/"
make -s -C "$kdir" M="$out/kmod" ARCH=arm CROSS_COMPILE="ccache arm-linux-gnueabi-" modules
cp "$out"/kmod/feather_*.ko "$out/"
ls -l "$out"
