#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Packs the content of the part "torrents": what rootfs/overlay/usr/lib/feather/part unpacks on the NAS. The same input gives the
# same bytes. It is signed elsewhere: rootfs/sign.sh --part "$(cat parts/torrents/kind)" VERSION FILE OUTPUT
#   parts/torrents/pack.sh VERSION FOLDER      makes FOLDER/feathernas-torrents-VERSION.tar.xz
# Env: OUT with transmission-daemon, cacert.pem and ask/ from build.sh. ASK: another folder in place of ask/, for tests
set -euo pipefail
version=$1 folder=$2
SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(date -u -d "$(echo "${version%%-*}" | cut -d. -f1-3 | tr . -)" +%s)}
t=$(mktemp -d)
trap 'rm -rf "${t:?}"' EXIT
# world: all that Transmission ever sees
install -D -m 755 "$OUT/transmission-daemon" "$t/part/world/bin/transmission-daemon"
install -D -m 644 "$OUT/cacert.pem" "$t/part/world/etc/ssl/cert.pem"
cp -R "${ASK:-$OUT/ask}" "$t/part/ask"
chmod -R u=rwX,go=rX "$t/part"
tar -C "$t/part" --sort=name --format=gnu --owner=0 --group=0 --numeric-owner --mtime="@$SOURCE_DATE_EPOCH" -cf "$t/part.tar" .
# BusyBox unpacks it: no filter for ARM code there, and it takes as much memory as the dictionary has
xz -T1 --check=crc32 --lzma2=preset=9e,dict=4MiB,lc=0,lp=2,pb=2 "$t/part.tar"
mkdir -p "$folder"
cp "$t/part.tar.xz" "$folder/feathernas-torrents-$version.tar.xz"
ls -l "$folder/feathernas-torrents-$version.tar.xz"
