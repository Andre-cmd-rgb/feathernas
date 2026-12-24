#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Boot the test kernel on the QEMU with the CESA model and run a script in it.
# Usage: run-guest.sh <work dir> <guest script> [extra kernel arguments]
# The work dir holds qemu/build, build-qemu (kernel output) and rootfs/tree.tar.
# Env: FILES="a b" are copied to /test, PORT=host port for SMB, LOG=console log, TIMEOUT=seconds,
#      KOUT=other kernel output directory, QEMU_ARGS=more QEMU options
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
w=$(cd "$1" && pwd); script=$2; shift 2
k=${KOUT:-$w/build-qemu}
src=${SRC:-$w/linux}
log=${LOG:-$w/guest.log}
img=$w/rootfs/disk.img

if [ ! -d "$w/rootfs/tree" ]; then
	mkdir -p "$w/rootfs/tree"
	tar -C "$w/rootfs/tree" -xf "$w/rootfs/tree.tar"
fi
t=$w/rootfs/tree/test
rm -rf "$t"; mkdir -p "$t"
arm-linux-gnueabi-gcc -static -O2 -o "$t/cesamem" "$here/cesamem.c"
cp "$here/guest-init.sh" "$t/init"; chmod +x "$t/init"
cp "$here/guest-stats.sh" "$t/stats.sh"
cp "$script" "$t/run.sh"
for f in ${FILES:-}; do cp -R "$f" "$t/"; done
rm -f "$img"
mke2fs -q -t ext4 -d "$w/rootfs/tree" -L root "$img" "${DISK:-600M}"

cpp -nostdinc -I "$src/arch/arm/boot/dts/arm" -I "$src/scripts/dtc/include-prefixes" -undef -D__DTS__ -x assembler-with-cpp \
	"$here/versatile-pb-cesa.dts" | dtc -q -I dts -O dtb -i "$src/arch/arm/boot/dts/arm" -o "$w/cesa.dtb" -

timeout "${TIMEOUT:-1800}" "$w/qemu/build/qemu-system-arm" -M versatilepb -cpu arm926 -m 256 -nographic -no-reboot \
	-kernel "$k/arch/arm/boot/zImage" -dtb "$w/cesa.dtb" \
	-append "console=ttyAMA0 root=/dev/vda rw init=/test/init panic=-1 $*" \
	-drive if=none,id=d,file="$img",format=raw,cache=unsafe -device virtio-blk-pci,drive=d \
	-netdev user,id=n,hostfwd=tcp:127.0.0.1:"${PORT:-4450}"-:445 -device virtio-net-pci,netdev=n \
	-device virtio-rng-pci ${QEMU_ARGS:-} < /dev/null > "$log" 2>&1 || echo "qemu exit $?"
