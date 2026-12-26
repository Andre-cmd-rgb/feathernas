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
# image.sh proof PLAN DIR         for a release: which earlier runs have tested this very image, but for its version?
# image.sh report PLAN LOGS REPORT RESULTS     one report of all. PROOF: the folder of "proof"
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
	[ "${TEST_KEY:-}" ] && cp "$TEST_KEY" "$WORK/tests/id.pub" || ssh-keygen -q -t ed25519 -N '' -C test -f "$WORK/tests/id" <<< y > /dev/null
	x=$(mktemp -d) key=usr/share/feather/authorized_keys
	install -D -m 644 "$WORK/tests/id.pub" "$x/$key"
	touch -d "@$(sed -n 's/^BUILT=//p' "$WORK/br/target/etc/feather-release")" "$x/$key" # the same key gives the same bytes, see "proof"
	{ cat "$OUT/rootfs.cpio"; (cd "$x" && echo "$key" | cpio -o -H newc -R 0:0 --reproducible --quiet); } > "$OUT/test/rootfs.cpio"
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
	tar -C "$WORK" -czf "$to/work.tar.gz" tests/id tests/id.pub br/target/etc br/target/root br/target/usr/share/feather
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
proof)
	# For a release, on a computer of its own: is its image the one that has passed in an earlier run, but for the version? This commit is built
	# again with the version and the test key of that run. That has to give the images of that run for the emulator and for the NAS, byte for byte. Then it is built
	# with the version of the release, and in the whole system only the file with the version may be different. The report compares that image
	# with the one that is offered. Needs what the earlier runs have built: whatever is missing, there is no proof, and every test runs
	plan=$2 to=$3 runs=() version=$VERSION release=${RELEASE:-} t=$(mktemp -d)
	mkdir -p "$to"
	built() { # VERSION RELEASE KEY
		export GITHUB_STEP_SUMMARY=/dev/null SIZES=no KERNELS_READY=1 VERSION=$1 RELEASE=$2 TEST_KEY=$3
		bash "$0" system && bash "$0" emulator && bash "$0" board
	}
	while read -r run; do
		{ python3 .github/scripts/artifacts.py from "$run" for-tests "$t/$run" && python3 .github/scripts/artifacts.py from "$run" built "$t/$run/built" &&
			tar -C "$t/$run" -xzf "$t/$run/work.tar.gz"; } || { note "Proof" "run $run has no image any more"; continue; }
		about() { sed -n "s/^$1=//p" "$t/$run/br/target/etc/feather-release"; }
		v=$(about VERSION)
		(built "$v" "$(about RELEASE)" "$t/$run/tests/id.pub") > /tmp/proof.log 2>&1 < /dev/null || { tail -n 30 /tmp/proof.log; note "Proof" "this commit cannot be built like in run $run"; continue; }
		cmp "$OUT/test/emulator.uimg" "$t/$run/emulator.uimg" && cmp "$OUT/feathernas-$v.uimg" "$t/$run/built/feathernas-$v.uimg" || { note "Proof" "run $run had another image"; continue; }
		cp "$OUT/rootfs.cpio" "$t/$run/rootfs.cpio"
		runs+=("$run")
	done < <(python3 .github/scripts/emulator-tests.py before "$plan")
	if [ ${#runs[@]} -gt 0 ]; then
		(built "$version" "$release" "") > /tmp/proof.log 2>&1 || { tail -n 30 /tmp/proof.log; failed "Proof" "the image of the release does not build"; }
		for run in "${runs[@]}"; do
			other=$(python3 .github/scripts/system-of.py differ "$t/$run/rootfs.cpio" "$OUT/rootfs.cpio")
			[ "$other" = etc/feather-release ] || failed "Proof" "the version changes more than its own file: $other"
		done
		sha256sum < "$OUT/feathernas-$version.uimg" | cut -d ' ' -f 1 > "$to/image"
		printf '%s\n' "${runs[@]}" > "$to/runs"
		passed "Proof" "this commit gives byte for byte the images that have passed in run ${runs[*]}. With the version of the release only etc/feather-release is different"
	fi
	python3 .github/scripts/emulator-tests.py proven "$plan" "$to"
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
*) sed -n '2,13s/^# *//p' "$0"; exit 2 ;;
esac
