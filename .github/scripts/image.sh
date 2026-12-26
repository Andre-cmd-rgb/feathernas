#!/bin/bash
# image.sh system                the root file system (rootfs/build.sh), with the web programs from $WEB_DIST.
#                               SIZES=no: without sizes.txt, "both" makes it then
# image.sh board                 the image for the NAS, with its size limit
# image.sh emulator              the same system with the emulator's kernel
# image.sh emulator-kernel       only that kernel
# image.sh pack DIR              what the test jobs need
# image.sh both                  both images at the same time
# image.sh prepare DIR TO       the NAS that most tests begin with, for all computers of a run
# image.sh test PLAN JOB DIR OUT [PREPARED]    the tests of one computer (emulator-tests.py)
# image.sh report PLAN LOGS REPORT RESULTS     one report of all
# Env: WORK, OUT, VERSION as for rootfs/build.sh; KERNEL_SRC, KERNEL_BUILD, KERNEL_QEMU for the images
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
case $1 in
system)
	for p in featherd feather-ctl; do
		[ -s "${WEB_DIST:-}/$p" ] || not_tested "Web page in the image" "$p was not built, the image has no $p"
	done
	bash rootfs/build.sh || failed "Root file system" "does not build"
	[ ! -e "$WORK/br/target/usr/share/feather/authorized_keys" ] || failed "Root file system" "somebody's SSH key is in the image"
	passed "Root file system" "$(stat -c %s "$OUT/rootfs.cpio") bytes"
	;;
board)
	image=$OUT/feathernas-$VERSION.uimg
	bash rootfs/image.sh "$KERNEL_SRC" "$KERNEL_BUILD" marvell/kirkwood-ts219-6282.dtb "$image" || failed "Image for the NAS" "does not build"
	size=$(stat -c %s "$image")
	slot=$(($(sed -n 's/^SLOT_SECTORS=//p' boot/layout.conf) * 512))
	[ "$size" -le "$slot" ] || failed "Image for the NAS" "$size bytes, but a slot holds only $slot"
	copy=$(sed -n 's/^FLASH_COPY_BYTES=//p' boot/layout.conf)
	[ "$size" -le "$copy" ] || failed "Image for the NAS" "$size bytes, but the flash memory holds two copies of at most $copy"
	# What the emulator tests is this very system
	python3 .github/scripts/system-of.py "$image" "$OUT/inside.cpio" && cmp "$OUT/inside.cpio" "$OUT/rootfs.cpio" || failed "Image for the NAS" "there is another system in it than the one that was built"
	rm "$OUT/inside.cpio"
	passed "Image for the NAS" "$size bytes, a copy in the flash memory holds $copy"
	[ "$size" -le 6500000 ] || note "Size" "$size bytes is over the 6,500,000 that it should stay below. Above $copy it does not fit into the flash memory twice"
	;;
emulator-kernel)
	extra=tests/qemu-extra.config
	[ -s $extra ] || extra=
	OUT=$KERNEL_QEMU EXTRA=${extra:+$repo/$extra} JOBS=$(nproc) bash scripts/build-kernel-qemu.sh "$KERNEL_SRC" || failed "Emulator kernel" "does not build"
	;;
emulator)
	# The tests log in with a throwaway key. It is put behind the finished system as a second archive, so
	# everything else is byte for byte what goes on the NAS
	mkdir -p "$WORK/tests" "$OUT/test"
	ssh-keygen -q -t ed25519 -N '' -C test -f "$WORK/tests/id" <<< y > /dev/null
	x=$(mktemp -d) key=usr/share/feather/authorized_keys
	install -D -m 644 "$WORK/tests/id.pub" "$x/$key"
	{ cat "$OUT/rootfs.cpio"; (cd "$x" && echo "$key" | cpio -o -H newc -R 0:0 --quiet); } > "$OUT/test/rootfs.cpio"
	rm -rf "$x"
	export OUT=$OUT/test
	[ "${KERNELS_READY:-}" ] || bash "$0" emulator-kernel
	bash rootfs/image.sh "$KERNEL_SRC" "$KERNEL_QEMU" arm/versatile-pb.dtb "$OUT/emulator.uimg" || failed "Emulator image" "does not build"
	passed "Image for the emulator" "$(stat -c %s "$OUT/emulator.uimg") bytes"
	;;
both)
	r=0
	bash "$0" emulator > /tmp/emulator-image.log 2>&1 &
	emulator=$!
	[ -s "$OUT/sizes.txt" ] || bash rootfs/build.sh sizes > /dev/null &
	sizes=$!
	bash "$0" board || r=1
	wait $emulator || r=1
	wait $sizes || r=1
	cat /tmp/emulator-image.log
	exit $r
	;;
pack)
	# What the test jobs need: the image, its throwaway key, and the parts of the unpacked system that a test reads
	to=$2
	mkdir -p "$to"
	cp "$OUT/test/emulator.uimg" "$to/"
	# One of the tests looks at the unpacked system
	install -m 644 "$WORK/tests/id.pub" "$WORK/br/target/usr/share/feather/authorized_keys"
	gcc -O2 -Wall -Wextra -Werror -shared -fPIC -o "$WORK/tests/clock.so" tests/clock.c
	tar -C "$WORK" -czf "$to/work.tar.gz" tests/id tests/id.pub tests/clock.so br/target/etc br/target/root br/target/usr/share/feather
	;;
prepare)
	from=$(cd "$2" && pwd) to=$3 t=$SECONDS
	mkdir -p "$WORK" "$to"
	tar -C "$WORK" -xzf "$from/work.tar.gz"
	python3 .github/scripts/emulator-tests.py prepare "$from/emulator.uimg" "$WORK/tests" "$WORK/prepared" || failed "Prepared NAS" "see the log"
	# The memory and the disks are mostly empty
	tar -C "$WORK/prepared" -S -I 'zstd -1 -T0' -cf "$to/prepared.tar.zst" .
	passed "Prepared NAS" "$((SECONDS - t)) s, $(($(stat -c %s "$to/prepared.tar.zst") / 1000000)) MB"
	;;
test)
	plan=$2 job=$3 from=$(cd "$4" && pwd) to=$5
	tar -C "$WORK" -xzf "$from/work.tar.gz"
	if [ -s "${6:-}/prepared.tar.zst" ]; then
		export PREPARED=$WORK/prepared
		mkdir -p "$PREPARED"
		tar -C "$PREPARED" -S --zstd -xf "$6/prepared.tar.zst"
	fi
	python3 .github/scripts/emulator-tests.py run "$plan" "$job" "$from/emulator.uimg" "$WORK/tests" "$to" || failed "Emulator tests, computer $job" "see the log"
	;;
report)
	plan=$2 from=$3 to=$4 results=$5 r=0
	mkdir -p "$(dirname "$results")"
	image=$(basename "$(dirname "$to")"/*.uimg)
	IMAGE_NAME=$image python3 .github/scripts/emulator-tests.py report "$plan" "$from" "$to" "$results" || r=$?
	result=$(grep -m 1 '^Result' "$to" 2> /dev/null) || result="no report"
	[ ! -s "$to" ] || { cat "$to" >> "$summary"; say ""; }
	grep -oE '^\| [^|]* \| \*\*not tested\*\*[^|]*' "$to" | while IFS='|' read -r _ title why; do not_tested "Emulator:$title" "${why//\*/}"; done || true
	[ $r = 0 ] || failed "Emulator tests" "$result"
	passed "Emulator tests" "$result"
	;;
*) sed -n '2,12s/^# *//p' "$0"; exit 2 ;;
esac
