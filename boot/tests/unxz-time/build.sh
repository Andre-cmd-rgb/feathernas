#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# build.sh KERNEL_SOURCE OUTPUT      a static program for the NAS (also runs under QTS's 3.4.6 kernel)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
cp "$1"/lib/xz/*.[ch] "$1"/include/linux/xz.h "$t"
cp "$here"/*.[ch] "$t"
${CROSS_COMPILE:-arm-linux-gnueabi-}gcc -static -O2 -march=armv5te -marm -std=gnu11 -Wno-attributes -I"$t" -o "$2" \
	"$t"/unxz-time.c "$t"/xz_crc32.c "$t"/xz_dec_stream.c "$t"/xz_dec_lzma2.c "$t"/xz_dec_bcj.c
