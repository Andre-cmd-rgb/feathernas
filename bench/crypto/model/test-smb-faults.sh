# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=bash disable=SC2154 # $d comes from test-smb.sh
# Sourced by test-smb.sh with EXTRA_TESTS=test-smb-faults.sh: the engine breaks in the middle
# of signed transfers. Nothing may fail or arrive wrong.
# An engine that has failed is not used again until the next boot, so FAULTS picks one per run:
#   stall  it signals completion too early once, then it stalls (the default)
#   die    it stalls and cannot be stopped
#   wrong  a bit of every result is wrong
poke() {
	: > "$d/poke"
	smb -c "put $d/poke poke-$1-$2" > /dev/null
	for _ in $(seq 1 30); do [ "$(grep -c "=== poked $1 = $2" "$LOG")" -ge "$3" ] && break; sleep 1; done
}
inject() { # mode, operations to let pass, count of this poke so far
	poke 0xff24 "$2" "$3"
	poke 0xff20 "$1" "$3"
}
case ${FAULTS:-stall} in
stall)
	inject 3 700 1
	roundtrip "engine stops early but signals completion" -m SMB3_11
	inject 1 300 1
	roundtrip "engine stalls" -m SMB3_11
	;;
die)
	inject 2 500 1
	roundtrip "engine stalls and cannot be stopped" -m SMB3_11
	;;
wrong)
	inject 5 0 1
	roundtrip "engine computes wrong signatures" -m SMB3_11
	;;
esac
roundtrip "after that, without the engine" -m SMB3_11
