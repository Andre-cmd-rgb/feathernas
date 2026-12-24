# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
# What the crypto self tests cost at boot. Run with QEMU_ARGS="-icount shift=0,sleep=off", then the
# guest's clock counts instructions, one nanosecond each: exact, but not the time on a real CPU.
# Compare with the kernel argument cryptomgr.notests=1.
. /test/stats.sh
echo "clock when this script starts: $(cut -d' ' -f1 /proc/uptime) s"
# Asking for an algorithm waits until its test is over
while grep -q "^selftest.*unknown" /proc/crypto; do sleep 0.1; done
echo "all tests finished:            $(cut -d' ' -f1 /proc/uptime) s"
echo "CPU time of the test threads and everything else in the kernel (user nice system idle iowait irq softirq, 10 ms):"
head -1 /proc/stat
echo "engine algorithms:"
awk '/^name/{n=$3} /^driver/{d=$3} /^selftest/{if (d ~ /^mv-/) print "  " d, n, $3}' /proc/crypto
dmesg | grep -E "alg: |marvell-cesa|Run /|self-tests" | head -20
stats
