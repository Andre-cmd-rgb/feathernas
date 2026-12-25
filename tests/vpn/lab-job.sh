#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# On Colab, in its Ubuntu: Rust checks, programs for the NAS, and the second computer of the leak test. Leaves everything in the Debian
# there, in /root/vpn and /root/vpn-lab, for leaks-job.sh
set -uo pipefail
v=/content/deb13/root/vpn w=/content/deb13/root/vpn-lab
mkdir -p $v/part $w
bash tests/vpn/check-job.sh arm || exit 1
rm -rf $v/dist; cp -r "$OUT/dist" $v/dist
xz -dc tests/vpn/local/transmission-daemon.xz > $v/part/transmission-daemon && chmod 755 $v/part/transmission-daemon
xz -dc tests/vpn/local/ask.xz > $v/part/ask && chmod 755 $v/part/ask
python3 tests/vpn/local/rootfs_of.py tests/vpn/local/base.image $w/base.cpio && ls -l $w/base.cpio
echo "== world"
{ command -v mmdebstrap && command -v cpio && command -v depmod; } > /dev/null || apt-get -qq install -y --no-install-recommends mmdebstrap cpio kmod > "$OUT/apt.log" 2>&1 || tail "$OUT/apt.log"
bash tests/vpn/world-image.sh $v/world > "$OUT/world.log" 2>&1 || { tail -15 "$OUT/world.log"; exit 1; }
tail -2 "$OUT/world.log"
du -sh $v $w; df -h /content | tail -1
