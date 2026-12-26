#!/bin/bash
# kernel-source.sh DIR [SERIES...]     the kernel source of the image, made by rootfs/kernel-tree.sh: official
# Linux with the checksum of rootfs/versions.sh, plus kernel/patches/fixes, plus the optional SERIES
# kernel-source.sh DIR all             with every optional series that has patches
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
# shellcheck source=../../rootfs/versions.sh
. "$repo/rootfs/versions.sh"
dir=$1
shift
optional="crypto dataplane shares vpn writes fast" # in the order of kernel/patches/README.md
for set in "$repo"/kernel/patches/*/; do
	set=$(basename "$set")
	case " fixes $optional " in *" $set "*) ;; *) failed "Kernel patches" "the folder $set is new: add it to .github/scripts/kernel-source.sh" ;; esac
done
if [ "${1:-}" = all ]; then
	set --
	for s in $optional; do
		if compgen -G "$repo/kernel/patches/$s/*.patch" > /dev/null; then set -- "$@" "$s"; else note "Kernel patches" "no patches in $s yet"; fi
	done
fi
rm -rf "$dir"
keep=${WORK:-$(mktemp -d)}
WORK=$keep bash "$repo/rootfs/kernel-tree.sh" "$dir" "$@" 2>&1 | tee /tmp/kernel-source.log ||
	failed "Kernel source" "$(tail -n 3 /tmp/kernel-source.log | tr '\n' ' ')"
passed "Kernel source" "Linux $KERNEL, checksum right, $(grep -c '\.patch$' /tmp/kernel-source.log) patches: fixes $*"
