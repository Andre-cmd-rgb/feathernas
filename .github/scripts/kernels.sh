#!/bin/bash
# kernels.sh key        cache key of the compiled files: everything that the two kernels are made from
# kernels.sh start      builds the kernel of the NAS and the one of the emulator in the background, while the system is built
# kernels.sh wait       waits for them, and shows what they said
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
here=$repo/.github/scripts log=/tmp/kernels
case $1 in
key)
	echo "kernels=$({ git -c safe.directory="$repo" -C "$repo" ls-files -s kernel scripts/build-kernel.sh scripts/build-kernel-qemu.sh rootfs/versions.sh rootfs/kernel-tree.sh tests/qemu-extra.config .github/scripts/deps.sh | grep -vE '\.md$|/tests/'
		echo "${BUILD_CONTAINER:-} ${KERNEL_SERIES:-}"; } | sha256sum | cut -c 1-20)"
	;;
start)
	rm -f $log.*
	GITHUB_STEP_SUMMARY=$log.summary nohup bash -c '
		trap ": > '$log'.stopped" EXIT
		set -e
		{ bash "$0/kernel-source.sh" "$KERNEL_SRC" "$KERNEL_SERIES"; bash "$0/kernel.sh" config "$KERNEL_SRC"; bash "$0/kernel.sh" build "$KERNEL_SRC"; } > '$log'.nas 2>&1
		bash "$0/image.sh" emulator-kernel > '$log'.emulator 2>&1
		: > '$log'.done
	' "$here" > /dev/null 2>&1 < /dev/null &
	;;
wait)
	r=0 t=$SECONDS
	# A file says it, not the process: one that has ended in a container stays there as a zombie
	until [ -e $log.stopped ] || [ $((SECONDS - t)) -gt 2400 ]; do sleep 1; done
	for f in nas emulator; do echo "::group::$f"; cat "$log.$f" 2> /dev/null || r=1; echo "::endgroup::"; done
	cat $log.summary >> "$summary" 2> /dev/null || true
	[ $r = 0 ] && [ -e $log.done ] && [ -s "$KERNEL_BUILD/uImage" ] && [ -s "$KERNEL_QEMU/arch/arm/boot/zImage" ] || failed "Kernels" "see the log"
	echo KERNELS_READY=1 >> "${GITHUB_ENV:-/dev/null}"
	ccache -s
	;;
*) sed -n '2,4s/^# *//p' "$0"; exit 2 ;;
esac
