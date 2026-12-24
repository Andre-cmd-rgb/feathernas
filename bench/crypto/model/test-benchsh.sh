# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
# Runs the NAS benchmark script in the emulator, to test the script. The numbers mean nothing.
. /test/stats.sh
mkdir -p /root/b && cp /test/bench.sh /test/cryptobench.ko /root/b/ && cd /root/b && sh ./bench.sh
echo "exit code $?"
grep . /sys/module/marvell_cesa/parameters/*
stats
