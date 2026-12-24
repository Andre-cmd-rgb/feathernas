#!/bin/bash
# Build the tools for the NAS in the nas-build distro. Usage: build.sh [output dir] [kernel build dir]
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-/root/work/dataplane/build/bench} kdir=${2:-/root/build/ts219p}
mkdir -p "$out/kmod"
arm-linux-gnueabi-gcc -O2 -static -Wall -Wextra -o "$out/nasbench" "$here/nas/nasbench.c"
arm-linux-gnueabi-strip "$out/nasbench"
cp "$here/nas/layers.sh" "$out/"
cp "$here"/kmod/feather_*.c "$here/kmod/Makefile" "$out/kmod/"
make -s -C "$kdir" M="$out/kmod" ARCH=arm CROSS_COMPILE="ccache arm-linux-gnueabi-" modules
cp "$out"/kmod/feather_*.ko "$out/"
ls -l "$out"
