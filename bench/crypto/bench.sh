#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Measure what SMB signing can use on the real TS-219P+. Run as root on the NAS, with
# cryptobench.ko (bench/crypto/module) next to this script and nothing else going on.
#
#   ./bench.sh            check the engine against software, then measure everything
#   ./bench.sh verify     only the check (about a minute)
#   ./bench.sh crossover  only small messages, to set marvell_cesa.cmac_min_len
#   ./bench.sh engine     only the engine, with messages of 1 MB that lie in memory like real ones (half a minute)
#
# The report goes to stdout and to crypto-bench-<date>.txt. Nothing is written to a disk
# apart from that file, and all parameters are put back at the end.
set -u
cd "$(dirname "$0")" || exit 1
mode=${1:-all}
ko=./cryptobench.ko
par=/sys/module/marvell_cesa/parameters
out=crypto-bench-$(date +%Y%m%d-%H%M%S).txt
fail=0

[ "$(id -u)" = 0 ] || { echo "needs root"; exit 1; }
[ -f "$ko" ] || { echo "$ko is missing, see README.md"; exit 1; }
if ! grep -q "mv-cmac-aes" /proc/crypto; then
	echo "This kernel has no engine cmac(aes): the patches are missing, or the self test at boot failed:"
	dmesg | grep -iE "cesa|cmac" | tail -5
fi

get() { cat "$par/$1" 2>/dev/null; }
put() { [ -e "$par/$1" ] && echo "$2" > "$par/$1"; }
old_min=$(get cmac_min_len)
old_ord=$(get tdma_outstanding_reads)
restore() { [ -n "$old_min" ] && put cmac_min_len "$old_min"; [ -n "$old_ord" ] && put tdma_outstanding_reads "$old_ord"; }
trap restore EXIT INT TERM

engine_irqs() { awk '/crypto/ {n += $2} END {print n + 0}' /proc/interrupts; }

# run <title> <module parameters>
run() {
	title=$1; shift
	echo
	echo "== $title"
	mark="cryptobench-$$-$(date +%s)-$title"
	echo "$mark" > /dev/kmsg
	irqs=$(engine_irqs)
	if insmod "$ko" "$@"; then rmmod cryptobench; else fail=1; echo "FAILED"; fi
	dmesg | awk -v m="$mark" 'index($0, m) {p = 1; next} p' |
		grep -E "cryptobench:|marvell-cesa|cmac|BUG|WARNING" | sed 's/^\[[^]]*\] //; s/^cryptobench: //'
	echo "engine interrupts: $(($(engine_irqs) - irqs))"
}

report() {
	echo "featherNAS crypto benchmark, $(date)"
	uname -a
	grep -m1 -iE "model|processor" /proc/cpuinfo
	echo "BogoMIPS and hardware: $(awk -F: '/BogoMIPS|Hardware/ {printf "%s;", $2}' /proc/cpuinfo)"
	echo "load before: $(cat /proc/loadavg)"
	echo "cmac(aes) implementations: $(awk '/^name/ {n = $3} /^driver/ && n == "cmac(aes)" {printf "%s ", $3}' /proc/crypto)"

	if [ "$mode" = engine ]; then
		# tdma_outstanding_reads stays as it is
		put cmac_min_len 0
		run "messages of 1 MB (outstanding reads: ${old_ord:-not there})" verify=300 layouts=1
		return
	fi

	ord=0
	if [ "$mode" != crossover ]; then
		# Every message through the engine, whatever its size
		put cmac_min_len 0
		put tdma_outstanding_reads N
		run "engine against software" verify=3000 measure=0
		if [ $fail != 0 ]; then
			echo "The engine gives WRONG results. Do not use it: add marvell_cesa.cmac_min_len=4294967295"
			echo "to the kernel command line."
			return
		fi
		if [ -n "$old_ord" ]; then
			put tdma_outstanding_reads Y
			run "engine against software, outstanding reads on" verify=3000 measure=0
			put tdma_outstanding_reads N
			if [ $fail = 0 ]; then
				ord=1
			else
				echo "Outstanding reads do NOT work on this chip, leave them off."
				fail=0; old_ord=N
			fi
		fi
	fi
	[ "$mode" = verify ] && return

	put cmac_min_len 0
	if [ "$mode" != crossover ]; then
		# In this order: software AES-CMAC, SHA-256, GMAC, engine AES-CBC, engine AES-CMAC
		run "measurements" verify=0
		if [ $ord = 1 ]; then
			put tdma_outstanding_reads Y
			run "measurements, outstanding reads on (compare the engine lines)" verify=0
			put tdma_outstanding_reads N
		fi
	fi
	run "small messages: where does the engine start to pay off" verify=0 sizes_only_cmac=1
	echo
	echo "Set marvell_cesa.cmac_min_len to the size from which the engine needs less CPU time per KB (default 512)."
}

report 2>&1 | tee "$out"
echo
echo "Report: $(pwd)/$out"
grep -q "WRONG\|^FAILED" "$out" && exit 1
exit 0
