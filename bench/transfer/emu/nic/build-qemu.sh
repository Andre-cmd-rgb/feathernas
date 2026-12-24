#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build a QEMU for versatilepb with the mv643xx-eth test model and a "feroceon" CPU.
# Usage: build-qemu.sh SOURCE_DIR BUILD_DIR   (SOURCE_DIR: unpacked QEMU 10.0 tarball)
# The machine gets the device when started with: -nic ...,model=mv643xx-eth
# With CRYPTO=1 it also gets the crypto engine of bench/crypto/model. Its device tree is versatile-all.dts
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src=$1 out=$2
cp "$here/mv643xx_eth.c" "$src/hw/net/mv643xx_eth.c"
grep -q mv643xx_eth "$src/hw/net/meson.build" ||
  echo "system_ss.add(files('mv643xx_eth.c'))" >> "$src/hw/net/meson.build"
python3 -I - "$src" <<'P'
import sys
src = sys.argv[1]
f = src + '/hw/arm/versatilepb.c'
t = open(f).read()
if 'mv643xx' not in t:
    old = '    pci_init_nic_devices(pci_bus, "rtl8139");\n'
    assert t.count(old) == 1
    t = t.replace(old, '''    if (qemu_find_nic_info("mv643xx-eth", false, NULL)) {
        DeviceState *mv = qdev_new("mv643xx-eth");

        qemu_configure_nic_device(mv, false, NULL);
        sysbus_realize_and_unref(SYS_BUS_DEVICE(mv), &error_fatal);
        sysbus_mmio_map(SYS_BUS_DEVICE(mv), 0, 0x10200000);
        sysbus_connect_irq(SYS_BUS_DEVICE(mv), 0, pic[18]);
    }
''' + old)
    open(f, 'w').write(t)
f = src + '/target/arm/tcg/cpu32.c'
t = open(f).read()
if 'feroceon' not in t:
    old = 'static void arm946_initfn(Object *obj)\n'
    assert t.count(old) == 1
    # Marvell 88FR131: same instruction set, its cp15 c15 operations do nothing here
    t = t.replace(old, '''static void feroceon_initfn(Object *obj)
{
    ARMCPU *cpu = ARM_CPU(obj);

    arm926_initfn(obj);
    cpu->dtb_compatible = "marvell,feroceon";
    cpu->midr = 0x56251311;
    cpu->ctr = 0x1d152152;
}

''' + old)
    old = '    { .name = "arm926",      .initfn = arm926_initfn },\n'
    assert t.count(old) == 1
    t = t.replace(old, old + '    { .name = "feroceon",    .initfn = feroceon_initfn },\n')
    open(f, 'w').write(t)
P
if [ -n "${CRYPTO:-}" ]; then
  # The other script changes the source before it configures. Do only that part of it
  m=$(cd "$here/../../../crypto/model" && pwd)
  bash <(sed "s|^here=.*|here='$m'|; /^mkdir -p/,\$d" "$m/build-qemu.sh") "$src" "$out"
fi
mkdir -p "$out"; cd "$out"
[ -f build.ninja ] || "$src/configure" --target-list=arm-softmmu --enable-slirp --enable-virtfs --enable-plugins ${CRYPTO:+--enable-nettle --disable-gcrypt} \
  --disable-docs --disable-tools --disable-werror --disable-guest-agent > configure.log
ninja -j"${JOBS:-4}" qemu-system-arm
