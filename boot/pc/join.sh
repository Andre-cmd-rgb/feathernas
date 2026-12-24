#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Makes boot/boot-ctl, the single file that goes into the image, out of image/boot-ctl.in and
# common/area.sh. Run it after changing either; the tests check that it was done.
#   join.sh [OUTPUT]
set -eu
cd "$(dirname "$0")/.."
out=${1:-boot-ctl}
awk '
	NR == 2 { print "# MADE BY boot/pc/join.sh FROM image/boot-ctl.in AND common/area.sh. DO NOT EDIT" }
	/^# shellcheck / { next } # for the sources only
	/^\. "\$HERE\/area.sh"/ { while ((getline line < "common/area.sh") > 0) if (line !~ /^# shellcheck /) print line; next }
	{ print }
' image/boot-ctl.in > "$out"
chmod 755 "$out"
