#!/bin/bash
# kernel.sh config|build SOURCE     checks the settings of the NAS's kernel, or builds it
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
what=$1 src=$2
export OUT=${KERNEL_BUILD:?where to build}
case $what in
config)
	CONFIG_ONLY=1 bash "$repo/scripts/build-kernel.sh" "$src" 2>&1 | tee /tmp/kernel-config.log
	missing=$(grep -E '^NOT APPLIED: CONFIG_[A-Z0-9_]*=[^n]' /tmp/kernel-config.log || true)
	extra=$(grep -E '^NOT APPLIED: (# |CONFIG_[A-Z0-9_]*=n)' /tmp/kernel-config.log || true)
	[ -z "$missing" ] || failed "Kernel settings" "wanted but not in the result: $(tr '\n' ' ' <<< "${missing//NOT APPLIED: /}")"
	[ -z "$extra" ] || note "Kernel settings" "should be off but another option needs them: $(tr '\n' ' ' <<< "${extra//NOT APPLIED: /}")"
	passed "Kernel settings" "every wanted option is in"
	;;
build)
	bash "$repo/scripts/build-kernel.sh" "$src" 2>&1 | tee /tmp/kernel-build.log ||
		failed "Kernel" "does not build: $(grep -E ' error: |\*\*\* |not found$|undefined reference|^Error' /tmp/kernel-build.log | head -n 4 | tr '\n' ' ')"
	passed "Kernel for the NAS" "$(cat "$OUT/include/config/kernel.release"), $(stat -c %s "$OUT/uImage") bytes without the system in it"
	;;
esac
