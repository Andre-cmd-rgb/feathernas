#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds everything for the leak test and runs it. On Ubuntu 24.04 or Debian 13, as root (only the step world needs that).
#   run.sh programs | kernel | world | image     each needs what stands before it
#   run.sh service                               Transmission and the program for questions, once, before everything else
#   run.sh build                                 all four, the independent ones at the same time
#   run.sh look                                  only the second computer: is everybody there?
#   run.sh test [CASE...]                        the leak test, see leaks.py
#   run.sh broken [CASE...]                      the counter-check: takes the protection of each case away, and the case has to fail
#   run.sh cost                                  see cost.py
# Env: WORK    default ~/.cache/feathernas/vpn
#      LOCAL   what this branch cannot make itself, default tests/vpn/local: base.image (emulator.uimg from the artifact for-tests of
#              the workflow Image). run.sh service puts transmission-daemon, ask and cacert.pem there, about 30 minutes with 4 processors
#      LABS    how many pairs of computers run side by side (2). Each needs two processors and 3 GB
# Packages: .github/scripts/deps.sh test and image, libc6-dev-armel-cross debian-archive-keyring mmdebstrap qemu-system-x86, and rustup
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd) here=$repo/tests/vpn
W=${WORK:-$HOME/.cache/feathernas/vpn} LOCAL=${LOCAL:-$here/local}
unset WORK OUT
export JOBS=${JOBS:-$(nproc)} CCACHE_DIR=${CCACHE_DIR:-$W/ccache}
mkdir -p "$W/part" "$W/log"
cc() { arm-linux-gnueabi-gcc -march=armv5te -Os -static -s -Wall "$@"; }

programs() {
	(
		cd "$repo/web"
		sh build.sh
		cp dist/feather-ctl dist/featherd "$W/part/"
		# The same without its looks into the room and at the processes: what is left if the test makes a hole. Never in an image
		rm -rf "$W/blind" && mkdir -p "$W/blind"
		cp -R Cargo.toml Cargo.lock .cargo build.sh common feather-ctl featherd "$W/blind/"
		patch -s -d "$W/blind" -p2 < "$here/blind.patch"
		CARGO_TARGET_DIR=$W/blind-target cargo build --manifest-path "$W/blind/Cargo.toml" --config "$repo/web/.cargo/config.toml" --release --locked --target armv5te-unknown-linux-musleabi -p feather-ctl
		cp "$W/blind-target/armv5te-unknown-linux-musleabi/release/feather-ctl" "$W/part/feather-ctl-blind"
	)
	cc -O1 -o "$W/part/escape" "$here/escape.c"
	cc -o "$W/part/inroom" "$here/inroom.c"
	install -m 755 "$LOCAL/transmission-daemon" "$LOCAL/ask" "$W/part/"
	[ -s "$W/part/sign.key" ] || bash "$repo/rootfs/sign.sh" --new-key "$W/part/sign.key" > "$W/part/sign.pub"
}

# The part "torrents" as it is for everybody, but its program for questions believes the certificates of this test. So after world
part() {
	mkdir -p "$W/ask" && cp "$W/world/tls/ca.pem" "$W/ask/roots.crt" && install -m 755 "$LOCAL/ask" "$W/ask/ask"
	OUT=$LOCAL ASK=$W/ask bash "$repo/parts/torrents/pack.sh" 2027.01.01 "$W/pack"
	cp "$W/pack/feathernas-torrents-2027.01.01.tar.xz" "$W/part/torrents.tar.xz"
}

# all: as on the NAS. plain: without kernel/patches/vpn. ipv6: with IPv6. The last two are for comparison
kernel() {
	src=$W/linux p=$repo/kernel/patches/vpn
	[ -e "$src/.feather-patches" ] || WORK=$W bash "$repo/rootfs/kernel-tree.sh" "$src" crypto dataplane shares vpn
	build() { OUT=$1 EXTRA="$repo/tests/qemu-extra.config $here/kernel.config ${2:-}" bash "$repo/scripts/build-kernel-qemu.sh" "$src"; }
	build "$W/kernel"
	[ "${1:-}" = more ] || return 0
	[ -d "$W/kernel-plain" ] || cp -a "$W/kernel" "$W/kernel-plain"
	cat "$p"/*.patch | patch -d "$src" -p1 -s -R
	r=0; build "$W/kernel-plain" || r=1
	cat "$p"/*.patch | patch -d "$src" -p1 -s
	[ $r = 0 ]
	echo "CONFIG_IPV6=y" > "$W/ipv6.config"
	[ -d "$W/kernel-ipv6" ] || cp -a "$W/kernel" "$W/kernel-ipv6"
	build "$W/kernel-ipv6" "$W/ipv6.config"
}

service() {
	mkdir -p "$LOCAL"
	WORK=$W OUT=$W/service bash "$repo/parts/torrents/build.sh"
	install -m 755 "$W/service/transmission-daemon" "$W/service/ask/ask" "$W/service/cacert.pem" "$LOCAL/"
}

world() { bash "$here/world-image.sh" "$W/world"; }

# A finished system of featherNAS, with today's VPN in it. Once the VPN is in the image itself, the image is enough
image() {
	x=$W/x kinds=all
	[ "${1:-}" != more ] || kinds="all plain ipv6"
	rm -rf "$x" && mkdir -p "$x" "$W/sys/br/target/etc" "$W/sys/out"
	python3 -I "$here/rootfs_of.py" "$LOCAL/base.image" "$W/base.cpio"
	(cd "$x" && cpio -idm --quiet < "$W/base.cpio")
	cp -R "$repo/rootfs/overlay/." "$x/"
	grep -rlE "^#!" "$repo/rootfs/overlay" | sed "s,^$repo/rootfs/overlay,$x," | xargs chmod 755
	cat "$W/part/sign.pub" > "$x/etc/feather-update.pub"
	install -m 755 "$W/part/feather-ctl" "$x/usr/lib/feather/feather-ctl"
	install -m 755 "$W/part/featherd" "$W/part/inroom" "$x/usr/bin/"
	for u in feather-torrents:902 feather-vpn:903; do
		grep -q "^${u%:*}:" "$x/etc/passwd" && continue
		echo "${u%:*}:x:${u#*:}:${u#*:}::/:/bin/false" >> "$x/etc/passwd"
		echo "${u%:*}:x:${u#*:}:" >> "$x/etc/group"
	done
	(cd "$x" && find . | LC_ALL=C sort | cpio -o -H newc -R 0:0 --quiet) > "$W/sys/out/rootfs.cpio"
	cp "$x/etc/feather-release" "$W/sys/br/target/etc/"
	for k in $kinds; do
		from=$W/kernel-$k to=$W/$k.uimg
		[ "$k" != all ] || from=$W/kernel to=$W/emulator.uimg
		[ -d "$from" ] || continue
		WORK=$W/sys OUT=$W/sys/out bash "$repo/rootfs/image.sh" "$W/linux" "$from" arm/versatile-pb.dtb "$to"
	done
}

# The archive has a copy of world.py
fresh() { [ "$W/world/world.cpio" -nt "$here/world.py" ] && [ "$W/world/world.cpio" -nt "$here/world-image.sh" ] || world > "$W/log/world.log" 2>&1; [ "$W/part/torrents.tar.xz" -nt "$W/world/tls/ca.pem" ] || part > "$W/log/part.log" 2>&1; }

what=${1:-}
[ $# = 0 ] || shift
case $what in
programs | kernel | world | service | part | image) "$what" "$@" ;;
build)
	for s in programs "kernel more" world; do
		# shellcheck disable=SC2086 # two words
		(bash "$0" $s > "$W/log/${s%% *}.log" 2>&1 || { echo "$s FAILED:"; tail -n 20 "$W/log/${s%% *}.log"; exit 1; }) &
	done
	for _ in 1 2 3; do wait -n; done
	bash "$0" image more
	;;
look) fresh; python3 "$here/try_world.py" "$W/world" "$W/look" ;;
test) fresh; python3 "$here/leaks.py" "$W/emulator.uimg" "$W/world" "$W/part" "$W/run" "$@" ;;
broken) fresh; BROKEN=1 python3 "$here/leaks.py" "$W/emulator.uimg" "$W/world" "$W/part" "$W/broken" "$@" ;;
cost) fresh; python3 "$here/cost.py" "$W/emulator.uimg" "$W/plain.uimg" "$W/world" "$W/part" "$W/cost" ;;
*) sed -n '3,18s/^# *//p' "$0"; exit 2 ;;
esac
