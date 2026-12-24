#!/bin/sh
# Collect everything that goes to the NAS in one directory. Runs on the PC, writes only there.
#   bundle.sh IMAGE mtd4.bin OUTDIR
# mtd4.bin: YOUR backup of the U-Boot settings. OUTDIR must not exist and must not be inside the repo: the
# result holds your unit's own settings. Copy it with
#   tar -C OUTDIR -cf - . | ssh admin@NAS 'mkdir -p /tmp/f && tar -C /tmp/f -xf -'
# /tmp on the NAS is RAM: after a restart of QTS the bundle has to be copied again.
# SPDX-License-Identifier: GPL-2.0-or-later
set -eu
[ $# = 3 ] || { sed -n '2,7s/^# *//p' "$0" >&2; exit 2; }
here=$(cd "$(dirname "$0")/.." && pwd)
image=$1 old=$2 out=$3
python3 "$here/pc/mkimage.py" check "$image"
mkdir "$out"
out=$(cd "$out" && pwd)
case $out/ in "${here%/*}"/*) rmdir "$out"; echo "REFUSED: $out is inside the repo" >&2; exit 1 ;; esac
cp "$here"/qts/*.sh "$here/common/area.sh" "$here/layout.conf" "$out"
cp "$image" "$out/image"
cp "$old" "$out/mtd4.bin"
python3 "$here/pc/mkenv.py" make "$out/mtd4.bin" "$out/new.bin"
python3 "$here/pc/mkenv.py" check "$out/new.bin" "$out/mtd4.bin"
(cd "$out" && md5sum -- * > MD5SUMS.new && mv MD5SUMS.new MD5SUMS)
echo "ready: $out"
