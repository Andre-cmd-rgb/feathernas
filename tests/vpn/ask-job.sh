#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# On Colab, in Debian 13: the program `ask` against good and bad servers on this computer, then built for the NAS with the compiler of
# the torrents part, if that machine has it
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive
dpkg -s libmbedtls-dev > /dev/null 2>&1 || { apt-get -qq update; apt-get -qq install -y --no-install-recommends libmbedtls-dev openssl > "$OUT/apt.log" 2>&1 || tail "$OUT/apt.log"; }
w=/root/vpn-ask; mkdir -p $w
flags="-Wall -Wextra -Wno-missing-field-initializers -std=gnu11 parts/torrents/ask/ask.c -static"
libs="-lmbedtls -lmbedx509 -lmbedcrypto"
echo "== ask, on this computer"
# shellcheck disable=SC2086
gcc -g -O1 -DNAME_THE_CALL -o $w/ask-names $flags $libs && gcc -g -O1 -o $w/ask $flags $libs || exit 1
python3 parts/torrents/ask/test_ask.py $w/ask || { echo "== once more, with the name of the call"; python3 parts/torrents/ask/test_ask.py $w/ask-names 2>&1 | tail -3; }
echo "== ask, for the NAS"
for br in /root/torrents/br-torrents*; do
	[ -d "$br/host/bin" ] || continue
	cc=$(ls "$br"/host/bin/arm-buildroot-linux-musleabi-gcc)
	# shellcheck disable=SC2086
	$cc -Os -ffunction-sections -fdata-sections -o "$OUT/ask" $flags -Wl,--gc-sections -s $libs && ls -l "$OUT/ask" && echo "packed: $(xz --lzma2=preset=9e,lc=0,lp=2,pb=2 -k -c "$OUT/ask" | wc -c)"
	break
done
