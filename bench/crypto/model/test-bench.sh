# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
# The benchmark module in the emulator: only the comparison with software means anything here.
. /test/stats.sh
p=/sys/module/marvell_cesa/parameters/cmac_min_len
echo 0 > $p
stats
insmod /test/cryptobench.ko verify=${VERIFY:-1500} ms=200 && rmmod cryptobench
stats
echo "--- log"
dmesg | grep -iE "cryptobench|cesa|cmac|WARNING|BUG|DMA-API|INFO:|possible" | grep -v "deferred probe"
