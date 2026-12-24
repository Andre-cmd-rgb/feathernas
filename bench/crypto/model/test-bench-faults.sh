# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
# The comparison with software while the engine breaks, with up to eight messages queued.
# The engine is given up when it stalls, so there is only one stall per boot. Kernel argument
# feather.fault=2 for one that cannot even be stopped.
. /test/stats.sh
last=1
for a in $(cat /proc/cmdline); do case $a in feather.fault=*) last=${a#*=} ;; esac; done
echo 0 > /sys/module/marvell_cesa/parameters/cmac_min_len
for f in "3 5000" "$last 2000" "0 0"; do
	set -- $f
	/test/cesamem 0xff24 $2
	[ $1 = 0 ] || /test/cesamem 0xff20 $1
	echo "=== fault $1 after $2 operations"
	insmod /test/cryptobench.ko verify=600 measure=0 && rmmod cryptobench
	stats
done
dmesg | grep -iE "cryptobench|stalled|using it|WARNING|BUG|DMA-API|INFO:|possible|hung" | grep -v "deferred probe"
