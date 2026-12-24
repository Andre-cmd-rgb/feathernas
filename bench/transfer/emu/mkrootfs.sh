#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build the Debian armel test root for the emulator. Usage: mkrootfs.sh [work dir]
# Result: rootfs.img (ext4). The data disks are created by run-emu.sh.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=${1:-${WORK:-$HOME/.cache/feathernas/transfer}}
mkdir -p "$work"
if [ ! -f "$work/rootfs.tar" ]; then
  mmdebstrap --architectures=armel --variant=minbase \
    --include=ksmbd-tools,dmsetup,mdadm,iproute2,procps,e2fsprogs,xfsprogs,ethtool,kmod,util-linux \
    trixie "$work/rootfs.tar" http://deb.debian.org/debian
fi
rm -rf "$work/root"; mkdir "$work/root"
tar -C "$work/root" -xf "$work/rootfs.tar"
install -m 755 "$here/guest-init" "$work/root/sbin/guest-init"
rm -f "$work/rootfs.img"
truncate -s 1200M "$work/rootfs.img"
mkfs.ext4 -q -d "$work/root" "$work/rootfs.img"
rm -rf "$work/root"
ls -l "$work/rootfs.img"
