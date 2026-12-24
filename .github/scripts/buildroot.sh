#!/bin/bash
# buildroot.sh keys         prints toolchain=... and packages=... for the caches
# buildroot.sh toolchain    builds only the compiler
# buildroot.sh restored     after a cache came back: removes what is no longer in rootfs/overlay
# buildroot.sh trim         deletes the unpacked sources of finished packages (about 90 % of the size)
# Buildroot does not notice changed settings by itself, so a cache is only used for exactly the same input.
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
WORK=${WORK:?build directory}
cd "$repo" || exit
case $1 in
keys)
	# The compiler depends on the Buildroot version, on settings that are not about single packages and on
	# patches for its own parts
	toolchain=$({ grep '^BUILDROOT' rootfs/versions.sh
		grep -hE '^(# )?BR2_' rootfs/configs/* | grep -vE 'BR2_(PACKAGE|ROOTFS|TARGET_GENERIC|TARGET_ENABLE_ROOT|TARGET_ROOTFS|GLOBAL_PATCH)_'
		git -c safe.directory="$repo" ls-files -s rootfs | grep -E '	rootfs/patches/(gcc|binutils|musl|linux-headers)' || true
		echo "${BUILD_CONTAINER:-}"; } | sha256sum | cut -c 1-20)
	packages=$({ echo "$toolchain"
		git -c safe.directory="$repo" ls-files -s rootfs | grep -vE '	rootfs/(overlay/|old/|package/feather-tools/src/|.*\.md$|(image|sign|sizes)\.sh$|update\.pub$)'; } | sha256sum | cut -c 1-20)
	echo "toolchain=$toolchain"
	echo "packages=$packages"
	;;
toolchain)
	bash rootfs/build.sh toolchain
	;;
restored)
	old=$WORK/tree/overlay
	[ -d "$old" ] || exit 0
	(cd "$old" && find . -type f -o -type l) | while IFS= read -r f; do
		[ -e "rootfs/overlay/$f" ] || [ -L "rootfs/overlay/$f" ] || { rm -fv "$WORK/br/target/$f"; }
	done
	;;
trim)
	for d in "$WORK"/br/build/*/; do
		# These two are built again every time (rootfs/build.sh)
		case ${d%/} in */busybox-* | */feather-tools-* | */buildroot-config) continue ;; esac
		# The .stamp files say that a package is finished
		find "$d" -mindepth 1 -maxdepth 1 ! -name '.stamp_*' ! -name '.files-list*' -exec rm -rf {} +
	done
	du -sh "$WORK/br"
	;;
*) sed -n '2,6s/^# *//p' "$0"; exit 2 ;;
esac
