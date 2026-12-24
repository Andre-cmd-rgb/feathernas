#!/bin/bash
# crates.sh FOLDER     the source of all Rust crates of the web programs, complete, in FOLDER. Each must have its licence
#                      text with it. CI looks at that after every push, so a release does not stop at it after 40 minutes
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
to=$1
(cd "$repo/web" && cargo vendor --locked --quiet "$to" > /dev/null) || failed "Licences of the crates" "cargo vendor does not work"
none='' n=0
for c in "$to"/*/; do
	n=$((n + 1))
	compgen -G "$c"'[Ll][Ii][Cc][Ee][Nn]*' > /dev/null || compgen -G "$c"'[Cc][Oo][Pp][Yy][Ii][Nn][Gg]*' > /dev/null || none+=" $(basename "$c")"
done
[ "$n" -gt 0 ] || failed "Licences of the crates" "there are no crates"
[ -z "$none" ] || failed "Licences of the crates" "no licence text in:$none"
passed "Licences of the crates" "$n crates, each with its text"
