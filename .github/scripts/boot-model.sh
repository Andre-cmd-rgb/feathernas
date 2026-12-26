#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# boot-model.sh     boot-ctl and the QTS scripts, as root on loop devices, with the imitation of U-Boot from boot/tests/uboot_model.py.
# The real U-Boot is a private file, so its tests cannot run on GitHub
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
sudo apt-get -qq update
sudo apt-get -qq install -y --no-install-recommends busybox-static gcc libc6-dev > /dev/null
work=$(mktemp -d)
declare -A all
run() { # NAME TEST ARGUMENTS
	# shellcheck disable=SC2024 # the log may belong to the user
	sudo env FEATHER_WORK="$work/$1" PYTHONDONTWRITEBYTECODE=1 python3 "$repo/boot/tests/$2.py" "${@:3}" > "$work/$1.log" 2>&1 &
	all[$1]=$!
}
run test_qts test_qts quick native
sections=$(sudo python3 "$repo/boot/tests/test_image.py" model sections)
[ "$(wc -w <<< "$sections")" -ge 5 ] || failed "Boot, imitation of U-Boot" "test_image.py does not say what its sections are: $sections"
for s in $sections; do run "test_image-$s" test_image model "$s"; done
bad=
for t in "${!all[@]}"; do
	log=$work/$t.log
	if wait "${all[$t]}" && grep -qx "all passed" "$log"; then passed "$t, imitation of U-Boot" "$(grep -c '^ok' "$log") checks"; else bad="$bad $t"; fi
	grep -v '^ok' "$log" || true
done
[ -z "$bad" ] || failed "Boot, imitation of U-Boot" "failed:$bad. The log of this step has the reason"
