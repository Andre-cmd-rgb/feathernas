#!/bin/bash
# older.sh key              cache key of the oldest version that still runs on a NAS
# older.sh system DIR       builds its system from the history, as it was: DIR/rootfs.cpio, DIR/feather-release
# older.sh emulator DIR     links that system into the emulator's kernel: DIR/older.uimg, for the update tests
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'
# Runs on the owner's NAS since 24 Dec 2026. Change both together
commit=73d6123931ffd79af5d82c90701ba2ec872a9670 version=2026.12.24.4
tree=/root/older
case $1 in
key) echo "older=${commit:0:12}" ;;
system)
	mkdir -p "$2"
	git -C "$repo" cat-file -e "$commit^{commit}" 2> /dev/null || { not_tested "Update from $version" "commit ${commit:0:12} is not in the history"; exit 0; }
	git -C "$repo" worktree add -f --detach "$tree" "$commit" > /dev/null 2>&1
	# Its own sources and build scripts, driven by today's steps
	rm -rf "$tree/.github" && cp -R "$repo/.github" "$tree/"
	export VERSION=$version
	bash "$tree/.github/scripts/web.sh" arm "$WEB_DIST"
	bash "$tree/.github/scripts/image.sh" system
	cp "$OUT/rootfs.cpio" "$WORK/br/target/etc/feather-release" "$2/"
	;;
emulator)
	[ -s "$2/rootfs.cpio" ] || exit 0 # said above
	w=$WORK/older
	mkdir -p "$w/br/target/etc" "$w/out"
	cp "$2/feather-release" "$w/br/target/etc/"
	cp "$2/rootfs.cpio" "$w/out/"
	WORK=$w OUT=$w/out bash "$repo/rootfs/image.sh" "$KERNEL_SRC" "$KERNEL_QEMU" arm/versatile-pb.dtb "$2/older.uimg" || failed "Older version" "the emulator image does not build"
	passed "Older version for the update tests" "$version, $(stat -c %s "$2/older.uimg") bytes"
	;;
*) sed -n '2,4s/^# *//p' "$0"; exit 2 ;;
esac
