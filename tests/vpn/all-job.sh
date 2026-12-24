#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# On Colab, in its Ubuntu (nas-colab run -u): everything for the leak test on a machine that has nothing of it yet, then the test
#   all-job.sh [CASE...]
set -uo pipefail
deb=${DEBIAN:-/content/deb13} here=${PWD#"${DEBIAN:-/content/deb13}"} out=${OUT#"${DEBIAN:-/content/deb13}"}
in_deb() { chroot "$deb" env -i HOME=/root LANG=C.UTF-8 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin OUT="$out" THREADS="${THREADS:-2}" bash -c 'cd "$1" && shift && exec bash tests/vpn/leaks-job.sh "$@"' x "$here" "$@"; }
bash tests/vpn/lab-job.sh > "$OUT/lab.log" 2>&1 || { tail -30 "$OUT/lab.log"; exit 1; }
grep -E '^test result|vpn.*FAILED|dist/|vmlinuz|world.cpio' "$OUT/lab.log"
[ -s "$deb/root/vpn-lab/kq/arch/arm/boot/zImage" ] || { echo "== kernel $(date +%T)"; in_deb kernel || exit 1; }
echo "== test $(date +%T)"
in_deb go "$@"
