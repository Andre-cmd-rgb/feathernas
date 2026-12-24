#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build qemu-system-arm with the CESA model wired into the versatilepb machine.
# Usage: build-qemu.sh <unpacked qemu-10.0.x source> <build dir>
# Needs: ninja-build meson libglib2.0-dev libfdt-dev libslirp-dev nettle-dev python3-venv
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$1" && pwd)
out=$2

cp "$here/mv_cesa.c" "$src/hw/misc/mv_cesa.c"
grep -q mv_cesa.c "$src/hw/misc/meson.build" ||
	echo "system_ss.add(when: 'CONFIG_VERSATILE', if_true: files('mv_cesa.c'))" >> "$src/hw/misc/meson.build"
if ! grep -q mv-cesa "$src/hw/arm/versatilepb.c"; then
	python3 - "$src/hw/arm/versatilepb.c" <<'EOF'
import sys
p = sys.argv[1]
s = open(p).read()
mark = "    /* Memory map for Versatile/PB:  */\n"
assert s.count(mark) == 1
s = s.replace(mark, """    /* Not on the real board: Marvell CESA engine and its 2 KB SRAM. */
    dev = qdev_new("mv-cesa");
    qdev_prop_set_uint32(dev, "sram-addr", 0x1a010000);
    qdev_prop_set_uint32(dev, "dram-size", machine->ram_size);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(dev), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 0, 0x1a000000);
    sysbus_mmio_map(SYS_BUS_DEVICE(dev), 1, 0x1a010000);
    sysbus_connect_irq(SYS_BUS_DEVICE(dev), 0, pic[20]);

""" + mark)
open(p, "w").write(s)
EOF
fi
mkdir -p "$out"
cd "$out"
[ -f build.ninja ] || "$src/configure" --target-list=arm-softmmu,arm-linux-user \
	--disable-docs --disable-werror --disable-gtk --disable-sdl --disable-vnc \
	--disable-tools --disable-guest-agent --enable-nettle --disable-gcrypt --enable-slirp --enable-plugins
ninja -j"${JOBS:-4}" qemu-system-arm qemu-arm contrib-plugins
ls -l qemu-system-arm qemu-arm
