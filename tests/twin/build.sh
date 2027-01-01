#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds the twin of the emulated NAS: the same system for a PC with 32 bits. See README.md. In the container of image.yml, as root.
#
#   build.sh keys          for the caches: everything that each part is made from
#   build.sh web           the two web programs                            -> $WEB_DIST
#   build.sh toolchain     only the compiler                               -> $WORK/br
#   build.sh system        the root file system, with the web programs     -> $OUT/rootfs.cpio
#   build.sh kernel        its kernel                                      -> $OUT/bzImage
#   build.sh part-keys NAME  the same as "keys", for one part, see parts/
#   build.sh part NAME DIR   that part, for example torrents               -> DIR/NAME.tar.xz
#   build.sh image DIR     both together and what the tests need, like "for-tests" of image.yml
# Env: WORK, OUT, WEB_DIST, KERNEL_SRC, VERSION as in .github/build.env and image.yml
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
scripts=$repo/.github/scripts
rust=i686-unknown-linux-musl
sum() { sha256sum | cut -c 1-20; }
# The lines below that make one part. So a change of the others does not build it again
lines() { sed -n "/^$1)$/,/^\t;;$/p" "$0"; }

# rootfs/ as it is, only for another processor
system() {
	rsync -a --delete "$repo/rootfs/" "$WORK/rootfs-twin/"
	sed -i -f "$here/defconfig.sed" "$WORK/rootfs-twin/configs/feathernas_defconfig"
	! grep -qi '^BR2_arm' "$WORK/rootfs-twin/configs/feathernas_defconfig" || { echo "defconfig.sed does not fit any more" >&2; exit 1; }
	BOOT_DIR=$repo/boot PARTS_DIR=$repo/parts SIZES=no bash "$WORK/rootfs-twin/build.sh" "$@"
}

case ${1:-} in
keys)
	bash "$scripts/buildroot.sh" keys | while IFS='=' read -r name key; do echo "$name=$({ echo "$key"; cat "$here/defconfig.sed"; } | sum)"; done
	echo "kernel=$({ bash "$scripts/kernels.sh" key; lines kernel; cat "$here"/{twin.config,twin-flash.c}; } | sum)"
	echo "web=$({ bash "$scripts/web.sh" key; lines web; } | sum)"
	;;
part-keys)
	echo "part=$({ bash "$scripts/parts.sh" key "$2"; lines part; cat "$here/defconfig.sed"; } | sum)"
	config=$repo/parts/$2/configs/$2_defconfig
	# Only what Buildroot makes has a compiler of its own
	if [ -s "$config" ]; then
		echo "part_compiler=$({ grep '^BUILDROOT' "$repo/rootfs/versions.sh"; grep -hE '^BR2_' "$config" | grep -vE 'BR2_(PACKAGE|TARGET_ROOTFS|GLOBAL_PATCH)_'
			cat "$here/defconfig.sed"; echo "${BUILD_CONTAINER:-}"; } | sum)"
	else echo part_compiler=; fi
	;;
web)
	# Where the source asks for the processor of the NAS, it means "in the NAS and not on somebody's PC"
	rm -rf "$WORK/web-twin"
	cp -a "$repo/web" "$WORK/web-twin"
	cd "$WORK/web-twin"
	grep -rl 'target_arch = "arm"' --include='*.rs' . | xargs sed -i 's/target_arch = "arm"/target_arch = "x86"/g'
	rustup target add $rust
	CARGO_TARGET_I686_UNKNOWN_LINUX_MUSL_LINKER=rust-lld RUSTFLAGS="-Clinker-flavor=ld.lld -Clink-self-contained=yes" \
		cargo build --release --locked --target $rust
	mkdir -p "$WEB_DIST"
	cp -R dist/usr "target/$rust/release/featherd" "target/$rust/release/feather-ctl" "$WEB_DIST/"
	;;
toolchain) system toolchain ;;
system) system ;;
kernel)
	bash "$scripts/kernel-source.sh" "$KERNEL_SRC" all
	cp "$here/twin-flash.c" "$KERNEL_SRC/drivers/mtd/maps/"
	echo 'obj-y += twin-flash.o' >> "$KERNEL_SRC/drivers/mtd/maps/Makefile"
	# The watchdog is a card of the emulator, which knows only the real time. A faster clock needs an earlier end
	dog=$KERNEL_SRC/drivers/watchdog/i6300esb.c
	sed -i 's|^\tval = time << 9;|\tval = (time << 9) / twin_warp;|; s|^static int esb_timer_set_heartbeat|extern unsigned int twin_warp; // twin-flash.c\n&|' "$dog"
	[ "$(grep -c twin_warp "$dog")" = 2 ] || { echo "$dog looks different than expected" >&2; exit 1; }
	built=$WORK/kernel-twin
	mkdir -p "$built" "$OUT"
	settings=("$repo/kernel/qemu-armv5.config" "$repo/tests/qemu-extra.config" "$here/twin.config")
	cat "${settings[@]}" > "$built/.config"
	mk() { make -C "$KERNEL_SRC" O="$built" ARCH=i386 CC="ccache gcc" "$@"; }
	mk -s olddefconfig
	# The last word about each setting counts. What is only for ARM shows up here too
	cat "${settings[@]}" | sed -n 's/^\(CONFIG_[A-Z0-9_]*\)=.*/\1 &/p; s/^# \(CONFIG_[A-Z0-9_]*\) is not set$/\1 &/p' | awk '{n = $1; sub(/^[^ ]* /, ""); last[n] = $0} END {for (n in last) print last[n]}' | sort |
		while IFS= read -r l; do
			case $l in "#"*) l=${l#\# }; ! grep -q "^${l%% *}=" "$built/.config" || echo "NOT APPLIED: # $l" ;; *) grep -qxF "$l" "$built/.config" || echo "NOT APPLIED: $l" ;; esac
		done
	# Without these no start can ever be "ready"
	for s in VIRTIO_NET WIREGUARD SATA_AHCI SMB_SERVER NF_TABLES_IPV4 MD_RAID1 I6300ESB_WDT SERIAL_8250_CONSOLE X86_LOCAL_APIC; do
		grep -q "^CONFIG_$s=y" "$built/.config" || { echo "the kernel would have no $s" >&2; exit 1; }
	done
	mk -s -j"$(nproc)" bzImage
	cp "$built/arch/x86/boot/bzImage" "$OUT/bzImage"
	cp "$built/.config" "$OUT/kernel.config"
	ls -l "$OUT/bzImage" "$built/vmlinux"
	;;
part)
	# parts.sh as it is, only for another processor. Buildroot reads that in a copy, and for Go it is a variable
	copy=$WORK/part-twin
	mkdir -p "$copy" "$3"
	to=$(cd "$3" && pwd)
	rsync -a --delete "$repo/parts" "$repo/rootfs" "$repo/.github" "$copy/"
	sed -i -f "$here/defconfig.sed" "$copy/parts/torrents/configs/torrents_defconfig"
	sed -i "/^BR2_SSP_STRONG=y\$/d" "$copy/parts/torrents/configs/torrents_defconfig" # Buildroot has no such compiler for this processor and musl
	GOARCH=386 bash "$copy/.github/scripts/parts.sh" build "$2" "$to"
	# For the next time without the unpacked sources, like buildroot.sh trim
	[ ! -d "$WORK/br-$2/build" ] || find "$WORK/br-$2/build" -mindepth 2 -maxdepth 2 ! -path '*/buildroot-config/*' ! -name '.stamp_*' ! -name '.files-list*' -exec rm -rf {} +
	;;
image)
	to=$2 key=usr/share/feather/authorized_keys
	mkdir -p "$to" "$WORK/tests"
	# The throwaway key of the tests, as in .github/scripts/image.sh
	ssh-keygen -q -t ed25519 -N '' -C test -f "$WORK/tests/id" <<< y > /dev/null
	x=$(mktemp -d)
	trap 'rm -rf "${x:?}"' EXIT
	install -D -m 644 "$WORK/tests/id.pub" "$x/$key"
	{ cat "$OUT/rootfs.cpio"; (cd "$x" && echo "$key" | cpio -o -H newc -R 0:0 --quiet); } | xz --check=crc32 --x86 --lzma2=preset=6,dict=32MiB > "$x/system"
	# As in the file for the NAS: the kernel, and behind it what goes to the emulator separately. The scripts and the tests know a kernel
	# by a word near its beginning, and by its length next to it. In that of a PC, nobody uses this place
	python3 - "$OUT/bzImage" "$x/system" "$x/both" <<- 'X'
		import struct, sys
		kernel, system = (open(p, "rb").read() for p in sys.argv[1:3])
		assert kernel[0x202:0x206] == b"HdrS", "not a kernel for a PC"
		open(sys.argv[3], "wb").write(kernel[:0x24] + struct.pack("<3I", 0x016F2818, 0, len(kernel)) + kernel[0x30:] + system)
	X
	version=$(sed -n 's/^VERSION=//p' "$WORK/br/target/etc/feather-release")
	python3 "$repo/boot/pc/mkimage.py" make "$x/both" "$to/emulator.uimg" "feathernas-$version"
	size=$(stat -c %s "$to/emulator.uimg") most=$(sed -n 's/^FLASH_COPY_BYTES=//p' "$repo/boot/layout.conf")
	echo "$size bytes: the kernel $(stat -c %s "$OUT/bzImage"), the system $(stat -c %s "$x/system")"
	[ "$size" -le "$most" ] || echo "::warning title=Twin::$size bytes, but a copy in the flash memory holds only $most. Every test with the flash memory will be red"
	install -m 644 "$WORK/tests/id.pub" "$WORK/br/target/$key"
	tar -C "$WORK" -czf "$to/work.tar.gz" tests/id tests/id.pub br/target/etc br/target/root br/target/usr/share/feather
	;;
*) sed -n '4,13s/^# *//p' "$0"; exit 2 ;;
esac
