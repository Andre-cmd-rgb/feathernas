#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Makes boot/boot-ctl and boot/flash-ctl, the files that go into the image, out of image/*.in and common/*.sh, and uboot-flash.txt. Run it after
# changing any of them; the tests check that it was done.
#   join.sh [NAME [OUTPUT]]
set -eu
cd "$(dirname "$0")/.."
[ $# -gt 0 ] || python3 pc/mkflash.py names > uboot-flash.txt # tests/test_pc.py compares it
for name in ${1:-boot-ctl flash-ctl}; do
	out=${2:-$name}
	awk -v name="$name" '
		NR == 2 { print "# MADE BY boot/pc/join.sh FROM image/" name ".in AND common/. DO NOT EDIT" }
		/^# shellcheck / { next } # for the sources only
		/^\. "\$HERE\/[a-z]*\.sh"/ { split($0, part, "[/\"]"); file = "common/" part[3]; while ((getline line < file) > 0) if (line !~ /^# shellcheck /) print line; next }
		{ print }
	' "image/$name.in" > "$out"
	chmod 755 "$out"
done
