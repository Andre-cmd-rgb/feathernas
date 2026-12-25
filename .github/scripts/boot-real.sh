#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# boot-real.sh uboot|qts|image     one of the three boot tests with the real start program (U-Boot) of the TS-219P+, as machine code
# Nobody's backup is needed: QNAP still offers its recovery CD of October 2010 for this model. The U-Boot on it is the build that
# the tests know by its checksum (CODE_SHA256 in boot/tests/uboot_emu.py), and QTS 3.3.3 with its shell and BusyBox 1.01 is there too.
# The CD belongs to QNAP: it is loaded from QNAP, used here, and never stored or handed on
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
CD='https://eu1.qnap.com/Storage/tsd/live_cd/live-cd-2010-10-08.(TS-x19P+_Recovery).iso'
CD_SHA256=06980423026ae1d1ce586d1ca418a3a3c376fe74cde2536226b685fca4d1b6ed
FLASH_FILE=tftpboot/F_TS-219P+_20101005-3.3.3.img # 16 MB, a whole flash memory
case ${1:-} in uboot | qts | image) test=$1 ;; *) echo "boot-real.sh uboot|qts|image" >&2; exit 2 ;; esac

sudo apt-get -qq update
sudo apt-get -qq install -y --no-install-recommends busybox-static e2fsprogs gcc libc6-dev p7zip-full python3-unicorn qemu-user-static squashfs-tools > /dev/null
work=$(mktemp -d)
cd "$work"
download "$CD" cd.iso $CD_SHA256
7z x -y -ocd cd.iso casper/filesystem.squashfs > /dev/null
unsquashfs -q -n -no-xattrs -d files cd/casper/filesystem.squashfs "$FLASH_FILE" > /dev/null
flash=files/$FLASH_FILE
[ "$(stat -c %s "$flash")" = 16777216 ] || failed "QNAP's recovery CD" "it has another content than expected"
head -c 524288 "$flash" > uboot.bin
# QTS's first RAM disk, an ext2 file system, starts at 4 MB. Behind it is something else, so gunzip complains at the end
tail -c +4194305 "$flash" | gunzip -c 2> /dev/null > qts.img || true
mkdir qts
sudo debugfs -R "rdump / $work/qts" qts.img > /dev/null 2>&1
[ "$test" != qts ] || sudo chroot qts /bin/sh -c 'busybox 2>&1 | head -n 1' || failed "QTS" "its shell does not start here"

words=
[ "$test" != qts ] || words=quick
# shellcheck disable=SC2024,SC2086 # the log may belong to the user; no word is a possible answer
sudo env FEATHER_UBOOT="$work/uboot.bin" FEATHER_QTS_ROOT="$work/qts" FEATHER_BUSYBOX=/bin/busybox FEATHER_WORK="$work/test" PYTHONDONTWRITEBYTECODE=1 \
	python3 -u "$repo/boot/tests/test_$test.py" $words 2>&1 | tee log || bad=1
grep -q '^SKIPPED\|^note: FEATHER_UBOOT' log && failed "test_$test, real U-Boot" "it was left out"
[ -z "${bad:-}" ] || failed "test_$test, real U-Boot" "the log of this step has the reason"
passed "test_$test, real U-Boot" "$(grep -c '^ok' log) checks, boot/ of $(git -C "$repo" rev-parse --short HEAD)"
