#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Copy over the emulated Marvell NIC with large frames, through a tap device and a
# real Linux TCP stack on the other side. Needs root, the QEMU from nic/build-qemu.sh.
#   jumbo.sh [MTU] [split]    split: receive large frames, send normal ones with TSO
set -uo pipefail
cd "$(dirname "$0")/.."
mtu=${1:-7800} split=${2:-}
work=${WORK:-$HOME/.cache/feathernas/transfer}
ip link show fe0 > /dev/null 2>&1 || { ip tuntap add dev fe0 mode tap; ip addr add 10.77.0.1/24 dev fe0; }
ip link set fe0 mtu 9000 up
bash emu/run-emu.sh stop
NICARGS="-nic tap,ifname=fe0,script=no,downscript=no,model=mv643xx-eth" \
  bash emu/run-emu.sh start ADDR=10.77.0.2/24 GW=10.77.0.1 MTU="$mtu" || exit 1
g() { bash emu/run-emu.sh do "$*"; }
[ -n "$split" ] && g "ip route change 10.77.0.0/24 dev eth0 src 10.77.0.2 mtu 1500 advmss $((mtu - 40))"
g 'dmesg -c > /dev/null; ip route show dev eth0; ip -s link show eth0 | tail -4'
for s in ${SWITCHES:-N Y}; do
  g "for p in tx_reclaim_skb rx_napi_skb; do echo $s > /sys/module/mv643xx_eth/parameters/\$p; done 2>/dev/null"
  timeout 280 bash integrity.sh -s //10.77.0.2/data -U test%test -m "${MODES:-off sign}" -q -r "bash emu/run-emu.sh do" -R /srv/data || fail=1
done
g 'ip -s link show eth0 | tail -4; ethtool -S eth0 | grep -v ": 0"; dmesg | grep -E "WARNING|checksum|BUG|page allocation" | sort | uniq -c | head; grep -E "MemFree|MemAvail" /proc/meminfo'
echo "frames the model complained about: $(grep -ac 'DRIVER BUG' "$work/console.log")"
grep -a 'DRIVER BUG' "$work/console.log" | cut -d: -f3 | sort | uniq -c | head -5
exit ${fail:-0}
