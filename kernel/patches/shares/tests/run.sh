#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Boot a kernel and run the tests. Usage: run.sh arm|x86 KERNEL ROOT.img DIR [DTB]
# Env: PORT, TESTS="recycle stress rules rules-stress power older samba race shell" (default: recycle stress), ONLY=part of a test name,
#      SECONDS_STRESS=60, WORKERS=12, SHARE=Files|Small|Xfs, ROUNDS=5 (power cuts), OLDER=a kernel without patches 19 and 20
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
kind=$1 kernel=$2 root=$3 dir=$4 dtb=${5:-}
export PORT=${PORT:-14450}
export SMB_PORT=$PORT
export PYTHONDONTWRITEBYTECODE=1
vm=
start() {
	rm -f "$dir/console.log"
	bash "$here/vm.sh" "$kind" "$kernel" "$root" "$dir" $dtb > "$dir/qemu.log" 2>&1 &
	vm=$!
	for _ in $(seq 600); do
		grep -q "TEST MACHINE READY" "$dir/console.log" 2>/dev/null && return 0
		kill -0 $vm 2>/dev/null || { echo "The emulator ended:"; cat "$dir/qemu.log"; exit 1; }
		sleep 0.5
	done
	echo "The test machine did not start, see $dir/console.log"; exit 1
}
stop() { [ -z "$vm" ] || { kill -9 $vm; wait $vm; vm=; } 2>/dev/null; }
trap stop EXIT
mkdir -p "$dir"
bad=0
start
for t in ${TESTS:-recycle stress}; do
	case $t in
	recycle) python3 "$here/test_recycle.py" ${ONLY:-} || bad=1 ;;
	rules) python3 -u "$here/test_rules.py" ${ONLY:-} || bad=1 ;;
	rules-stress) python3 -u "$here/stress_rules.py" "${SECONDS_STRESS:-60}" || bad=1 ;;
	stress) python3 "$here/stress_recycle.py" "${SECONDS_STRESS:-60}" "${WORKERS:-12}" ${SHARE:-} || bad=1 ;;
	power) for _ in $(seq "${ROUNDS:-5}"); do
			rm -f /tmp/power-cut-$PORT
			python3 "$here/power_cut.py" before & p=$!
			until [ -f /tmp/power-cut-$PORT ] || ! kill -0 $p 2>/dev/null; do sleep 0.2; done
			sleep "$((RANDOM % 10 + 2)).$((RANDOM % 10))"
			stop; wait $p 2>/dev/null
			for d in ext4 small; do e2fsck -fp "$dir/$d.img" > "$dir/fsck.log" 2>&1; [ $? -le 1 ] || { cat "$dir/fsck.log"; bad=1; }; done
			KEEP=1 start
			python3 "$here/power_cut.py" after || bad=1
		done ;;
	older)  # OLDER: a kernel without patches 19 and 20
		new=$kernel
		for step in new old again; do
			python3 "$here/older_version.py" $step || bad=1
			[ $step != again ] || break
			stop
			[ $step = new ] && kernel=${OLDER:?} || kernel=$new
			KEEP=1 start
		done ;;
	samba) bash "$here/samba_tests.sh" "$dir/samba.txt" ;;
	race) python3 "$here/race_parent.py" || bad=1 ;;
	shell) echo "SMB on 127.0.0.1:$PORT, root shell: socat - TCP:127.0.0.1:$((PORT + 1))"; wait $vm ;;
	esac
done
exit $bad
