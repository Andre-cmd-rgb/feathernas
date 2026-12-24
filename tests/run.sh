#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# One command for everything: builds the image for the emulator and tests it. Without root.
#
#   tests/run.sh                 build what is missing, run all tests, write $OUT/report.md
#   tests/run.sh smb degraded    only these tests (function names in tests.py)
#
# Env: WORK, OUT, JOBS, VERSION as for rootfs/build.sh
#      KERNEL_SRC   patched kernel source (default $WORK/linux)
#      KERNEL_QEMU  build directory of the emulator kernel (default $WORK/kernel-qemu)
#      SKIP_BUILD=1 use the image from last time
#
# Needs on Debian or Ubuntu, besides what build.sh needs: qemu-system-arm smbclient openssh-client
# openssl ccache gcc-arm-linux-gnueabi e2fsprogs mdadm fdisk dosfstools mtools exfatprogs ntfs-3g
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export PATH=$PATH:/usr/sbin:/sbin
export WORK=${WORK:-$HOME/.cache/feathernas}
export OUT=${OUT:-$WORK/out}
KERNEL_SRC=${KERNEL_SRC:-$WORK/linux} KERNEL_QEMU=${KERNEL_QEMU:-$WORK/kernel-qemu}
image=$OUT/emulator.uimg
if [ -z "${SKIP_BUILD:-}" ]; then
	# A throwaway key that only the tests have. So this image is never the one to publish
	mkdir -p "$WORK/tests"
	[ -s "$WORK/tests/id" ] || ssh-keygen -q -t ed25519 -N '' -C test -f "$WORK/tests/id"
	export FEATHER_SSH_KEY=$WORK/tests/id.pub
	"$here/../rootfs/build.sh"
	[ -s "$KERNEL_QEMU/arch/arm/boot/zImage" ] || OUT=$KERNEL_QEMU EXTRA=$here/qemu-extra.config "$here/../scripts/build-kernel-qemu.sh" "$KERNEL_SRC"
	"$here/../rootfs/image.sh" "$KERNEL_SRC" "$KERNEL_QEMU" arm/versatile-pb.dtb "$image"
fi
only=$(IFS='|'; echo "$*")
exec python3 "$here/tests.py" "$image" --work "$WORK/tests" --report "$OUT/report.md" --only "$only"
