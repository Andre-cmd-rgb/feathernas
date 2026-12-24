#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# PID 1 of the test guest. Runs /test/run.sh and powers off.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev 2>/dev/null
mount -t tmpfs tmp /tmp
mount -t tmpfs run /run
mount -t debugfs debug /sys/kernel/debug 2>/dev/null
ip link set lo up
echo "=== guest up: $(uname -r)"
/bin/sh /test/run.sh
echo "=== guest done"
sync
echo b > /proc/sysrq-trigger
while :; do :; done
