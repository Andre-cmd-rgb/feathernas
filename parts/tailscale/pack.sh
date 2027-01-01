#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Packs the content of the part "tailscale", as parts/torrents/pack.sh does it for the other one. The same input gives the same bytes.
#   parts/tailscale/pack.sh VERSION FOLDER     makes FOLDER/feathernas-tailscale-VERSION.tar.xz
# Env: OUT with tailscale and cacert.pem from build.sh
set -euo pipefail
version=$1 folder=$2
SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(date -u -d "$(echo "${version%%-*}" | cut -d. -f1-3 | tr . -)" +%s)}
t=$(mktemp -d)
trap 'rm -rf "${t:?}"' EXIT
# world: all that the program ever sees
world=$t/part/world
install -D -m 755 "$OUT/tailscale" "$world/bin/tailscale"
install -D -m 644 "$OUT/cacert.pem" "$world/etc/ssl/cert.pem"
# The supervisor lays the name servers of the NAS over it
: > "$world/etc/resolv.conf"
# There is no /proc, but a library wants to know where the program is, and gives up without an answer
mkdir -p "$world/proc/self"
ln -s /bin/tailscale "$world/proc/self/exe"
chmod -R u=rwX,go=rX "$t/part"
tar -C "$t/part" --sort=name --format=gnu --owner=0 --group=0 --numeric-owner --mtime="@$SOURCE_DATE_EPOCH" -cf "$t/part.tar" .
# BusyBox unpacks it: no filter for ARM code there, and it takes as much memory as the dictionary has
xz -T1 --check=crc32 --lzma2=preset=9e,dict=4MiB,lc=0,lp=2,pb=2 "$t/part.tar"
mkdir -p "$folder"
cp "$t/part.tar.xz" "$folder/feathernas-tailscale-$version.tar.xz"
ls -l "$folder/feathernas-tailscale-$version.tar.xz"
