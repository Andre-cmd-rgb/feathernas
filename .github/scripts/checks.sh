#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# checks.sh TITLE PART...     parts of scripts/check.sh, the same ones that "make check" runs on any computer, with the
# result on the page of the run
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
title=$1
shift
log=$(mktemp)
bash "$repo/scripts/check.sh" "$@" 2>&1 | tee "$log" || failed "$title" "$(sed -n 's/^FAILED: //p' "$log" | head -n 4 | tr '\n' ' ')"
while IFS= read -r l; do not_tested "${l%%, *}" "${l#*, }"; done < <(sed -n 's/^NOT TESTED: //p' "$log")
passed "$title" "scripts/check.sh $*"
