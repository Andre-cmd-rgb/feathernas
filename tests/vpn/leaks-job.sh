#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# On Colab, in Debian 13: puts today's VPN code into an emulator image and runs the leak test
#   leaks-job.sh kernel | image | test [CASE...] | test cost | test world      one after the other, each keeps its results in $W
#   leaks-job.sh go [CASE...]                                               image, a look at the second computer, then the tests
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
W=/root/vpn-lab; mkdir -p $W/part
export CCACHE_DIR=$W/ccache JOBS=${THREADS:-2}
base=$W/base.cpio # a finished system of featherNAS without the VPN
what=$1; shift
case $what in
go)
	bash "$0" image && bash "$0" test world && exec bash "$0" test "$@"
	exit 1
	;;
kernel)
	export WORK=$W
	[ -e $W/linux/.feather-patches ] || bash rootfs/kernel-tree.sh $W/linux crypto dataplane shares vpn > "$OUT/tree.log" 2>&1 || { tail -20 "$OUT/tree.log"; exit 1; }
	OUT=$W/kq EXTRA="tests/qemu-extra.config tests/vpn/kernel.config" bash scripts/build-kernel-qemu.sh $W/linux > "$OUT/kq.log" 2>&1 || { tail -30 "$OUT/kq.log"; exit 1; }
	grep "NOT APPLIED" "$OUT/kq.log" || true
	grep -E '_NS=|_NS is|WIREGUARD|CHACHA|POLY1305' $W/kq/.config
	;;
image)
	[ -e /usr/arm-linux-gnueabi/include/stdio.h ] || { apt-get -qq update; apt-get -qq install -y --no-install-recommends libc6-dev-armel-cross; } > "$OUT/apt-arm.log" 2>&1 || tail "$OUT/apt-arm.log"
	d=/root/vpn/dist
	[ -s $d/feather-ctl ] || { echo "no programs in $d: first check-job.sh arm"; exit 1; }
	x=$W/x; rm -rf $x; mkdir -p $x $W/sys/br/target/etc $W/sys/out
	(cd $x && cpio -idm --quiet < $base)
	cp rootfs/overlay/etc/nftables.conf $x/etc/nftables.conf
	mkdir -p $x/etc/sv/vpn; install -m 755 rootfs/overlay/etc/sv/vpn/run $x/etc/sv/vpn/run
	install -m 755 $d/feather-ctl $x/usr/lib/feather/feather-ctl; install -m 755 $d/featherd $x/usr/bin/featherd
	m=$W/monocypher; [ -d $m ] || { mkdir $m; tar -C $m --strip-components=1 -xf "$(ls /root/*/dl/feather-tools/monocypher-*.tar.gz | head -1)"; }
	arm-linux-gnueabi-gcc -march=armv5te -Os -static -s -ffunction-sections -fdata-sections -Wl,--gc-sections -std=gnu11 -Wno-format-truncation -I$m/src -I$m/src/optional \
		-o $x/usr/lib/feather/feather-tool rootfs/package/feather-tools/src/tool.c $m/src/monocypher.c $m/src/optional/monocypher-ed25519.c
	arm-linux-gnueabi-gcc -march=armv5te -Os -static -s -Wall -o $x/usr/bin/inroom tests/vpn/inroom.c
	for u in "feather-torrents 902" "feather-vpn 903"; do
		set -- $u; grep -q "^$1:" $x/etc/passwd || { echo "$1:x:$2:$2::/:/bin/false" >> $x/etc/passwd; echo "$1:x:$2:" >> $x/etc/group; }
	done
	(cd $x && find . | cpio -o -H newc -R 0:0 --quiet) > $W/sys/out/rootfs.cpio
	cp $x/etc/feather-release $W/sys/br/target/etc/
	WORK=$W/sys OUT=$W/sys/out bash rootfs/image.sh $W/linux $W/kq arm/versatile-pb.dtb $W/emulator.uimg > "$OUT/link.log" 2>&1 || { tail -20 "$OUT/link.log"; exit 1; }
	arm-linux-gnueabi-gcc -march=armv5te -O1 -static -s -Wall -o $W/part/escape tests/vpn/escape.c
	cp /root/vpn/part/* $W/part/ 2> /dev/null || true
	ls -l $W/emulator.uimg $W/part
	;;
test)
	command -v qemu-system-x86_64 > /dev/null || apt-get -qq install -y --no-install-recommends qemu-system-x86 > "$OUT/apt.log" 2>&1 || { apt-get -qq update; apt-get -qq install -y --no-install-recommends qemu-system-x86 > "$OUT/apt.log" 2>&1; }
	# Today's world.py on top of the finished archive: the kernel unpacks one after the other, and the last one counts
	l=$W/world; mkdir -p $l $W/top; ln -sfn /root/vpn/world/vmlinuz $l/vmlinuz; ln -sfn /root/vpn/world/tls $l/tls
	install -m 755 tests/vpn/world.py $W/top/world.py
	{ cat /root/vpn/world/world.cpio; (cd $W/top && echo ./world.py | cpio -o -H newc -R 0:0 --quiet); } > $l/world.cpio
	if [ "${1:-}" = world ]; then python3 tests/vpn/try_world.py $W/world $W/try; exit; fi
	r=0
	if [ "${1:-}" = cost ]; then python3 tests/vpn/cost.py $W/emulator.uimg $W/world $W/part $W/cost; exit; fi
	python3 tests/vpn/leaks.py $W/emulator.uimg $W/world $W/part $W/run "$@" || r=$?
	mkdir -p "$OUT/run"; cp $W/run/escape-*.txt $W/run/world.log "$OUT/run/" 2> /dev/null || true
	for f in $W/run/nas/run*/console.log; do [ -e "$f" ] && cp "$f" "$OUT/run/$(basename "$(dirname "$f")").log"; done
	[ $r = 0 ] || xz -T1 -c "$(ls -t $W/run/cable*.pcap | head -1)" > "$OUT/run/last.pcap.xz"
	exit $r
	;;
esac
