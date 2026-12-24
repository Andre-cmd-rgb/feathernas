# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
. /test/stats.sh
stats
echo "--- engine algorithms and their self test result"
awk '/^name/{n=$3; d=""} /^driver/{d=$3} /^priority/{p=$3} /^selftest/{if (d ~ /^mv-|^ghash-arm/) print d, n, p, $3}' /proc/crypto
echo "--- failures"
dmesg | grep -iE "alg: .*(fail|wrong|bad)|WARNING|BUG|DMA-API|stalled|using software|inconsistent|possible" || echo none
