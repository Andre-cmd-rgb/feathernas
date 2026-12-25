#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# boot-model.sh     boot-ctl and the QTS scripts, as root on loop devices, with the imitation of U-Boot from boot/tests/uboot_model.py.
# About 15 minutes. The real U-Boot is a private file, so its tests cannot run on GitHub
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
sudo apt-get -qq update
sudo apt-get -qq install -y --no-install-recommends busybox-static gcc libc6-dev > /dev/null
work=$(mktemp -d)
run() { # NAME ARGUMENTS
	# shellcheck disable=SC2024 # the log may belong to the user
	sudo env FEATHER_WORK="$work/$1" PYTHONDONTWRITEBYTECODE=1 python3 "$repo/boot/tests/$1.py" "${@:2}" > "$work/$1.log" 2>&1
}
run test_qts quick native & qts=$!
run test_image model & image=$!
bad=
for t in "test_qts $qts" "test_image $image"; do
	log=$work/${t% *}.log
	wait "${t#* }" && passed "${t% *}, imitation of U-Boot" "$(grep -c '^ok' "$log") checks" || bad="$bad ${t% *}"
	grep -v '^ok' "$log" || true
done
[ -z "$bad" ] || failed "Boot, imitation of U-Boot" "failed:$bad. The log of this step has the reason"
