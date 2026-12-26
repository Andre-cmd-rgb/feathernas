#!/bin/bash
# kernels.sh key        cache key: everything that the two kernels are made from and with
# kernels.sh start      builds the kernel of the NAS and the one of the emulator in the background, while the system is built
# kernels.sh wait       waits for them, and shows what they said
# kernels.sh pack FILE  both as they are, so that rootfs/image.sh can put a system into them without compiling anything
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
here=$repo/.github/scripts log=/tmp/kernels
case $1 in
key)
	echo "kernels=$({ git -c safe.directory="$repo" -C "$repo" ls-files -s kernel scripts/build-kernel.sh scripts/build-kernel-qemu.sh boot/pc/mkimage.py tests/qemu-extra.config \
		rootfs/versions.sh rootfs/kernel-tree.sh .github/build.env .github/scripts/{kernel,kernel-source,kernels}.sh | grep -vE '\.md$|/tests/'
		sed -n '/^emulator-kernel)/,/;;/p' "$here/image.sh" # the rest of it has nothing to do with them. The packages of deps.sh are below, with their versions
		echo "${BUILD_CONTAINER:-} ${KERNEL_SERIES:-}"
		debian; } | sha256sum | cut -c 1-20)"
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
pack)
	[ "$KERNEL_SRC" = "$WORK/${KERNEL_SRC##*/}" ] && [ "$KERNEL_BUILD" = "$WORK/${KERNEL_BUILD##*/}" ] && [ "$KERNEL_QEMU" = "$WORK/${KERNEL_QEMU##*/}" ] || failed "Kernels" "their folders are not directly in $WORK"
	# Of the source only what make, Kconfig and the scripts read themselves, and what the build has used: the .cmd files have the
	# names. That is a tenth. tar keeps the times, so make finds everything finished. If a file were missing here, make
	# would stop or compile again, never leave something out. Some names in them lead through a link to a folder. tar cannot
	# unpack those, so realpath makes them the real ones, and all links go along
	list=$(mktemp)
	(
		cd "$KERNEL_SRC"
		find . -type l
		find . -type f ! -name '*.[chS]' ! -name '*.dts*' ! -name '*.rst' ! -name '*.txt' ! -name '*.yaml' ! -name '*.json' ! -name '*.rs' ! -name '*.svg'
		find include scripts usr init certs arch/arm -type f ! -name '*.dts*'
		find "$KERNEL_BUILD" "$KERNEL_QEMU" -name '.*.cmd' -exec cat {} + | grep -oE "$KERNEL_SRC/[^ )\\:;\"']+" | sort -u | xargs realpath -mq --relative-to=. | while IFS= read -r f; do [ ! -f "$f" ] || echo "$f"; done
	) | sed 's|^\./||' | sort -u | sed "s|^|${KERNEL_SRC##*/}/|" > "$list"
	tar -C "$WORK" -I 'zstd -3 -T0' -cf "$2" --files-from="$list" "${KERNEL_BUILD##*/}" "${KERNEL_QEMU##*/}"
	echo "$(wc -l < "$list") files of the source, $(($(stat -c %s "$2") / 1000000)) MB" >&2
	rm "$list"
	;;
*) sed -n '2,5s/^# *//p' "$0"; exit 2 ;;
esac
