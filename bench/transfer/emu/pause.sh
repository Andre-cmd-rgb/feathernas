#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Flow control of the network driver, on the chip model with a PHY. Needs root, the QEMU of nic/build-qemu.sh and
# a kernel with the network driver, the PHY driver (MARVELL_PHY, MVMDIO) and ksmbd.
#   pause.sh [test ...]     default: offer loss storm quiet change away stuck down refuse
# KOUT, QEMU and WORK as for run-emu.sh. KDTB=versatile-phy.dtb from nic/mkdtb.sh
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=${WORK:-/root/work/dataplane/emu}
tmp=$(mktemp -d); trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$tmp"' EXIT
fail=0 lost_on=0 lost_off=0
bad() { echo "  FAILED: $*"; fail=1; }
say() { echo "== $*"; }
g() { bash "$here/run-emu.sh" "do" "$*"; }

ip link show fe0 > /dev/null 2>&1 || { ip tuntap add dev fe0 mode tap; ip addr add 10.77.0.1/24 dev fe0; }
ip link set fe0 up

# start MODEL_OPTIONS KERNEL_ARGUMENTS
start() {
  bash "$here/run-emu.sh" stop
  DTB=${KDTB:?} KARGS="${2:-}" \
    NICARGS="-global mv643xx-eth.phy=on $1 -nic tap,ifname=fe0,script=no,downscript=no,model=mv643xx-eth" \
    bash "$here/run-emu.sh" start ADDR=10.77.0.2/24 GW=10.77.0.1 || exit 1
  g 'dmesg -c > /tmp/boot; dmesg -n 4'
}
# clean [PATTERN]: nothing in the kernel log but what the test expects, and no complaint of the model
clean() {
  g 'dmesg -c' > "$tmp/dmesg" || bad "the machine is gone"
  grep -E "BUG|WARNING|KASAN|Oops|Unable to handle|deadlock|hung task|does not" "$tmp/dmesg" | grep -vE "${1:-nothing}" > "$tmp/bugs" && { bad "kernel log"; head -20 "$tmp/bugs"; }
  n=$(grep -ac 'DRIVER BUG' "$work/console.log")
  [ "$n" = 0 ] || { bad "the model complains"; grep -a 'DRIVER BUG' "$work/console.log" | sort | uniq -c | head -5; }
}
# copy MiB: up and down, seconds and hashes
copy() {
  head -c $(($1 << 20)) /dev/urandom > "$tmp/f"
  timeout "${LIMIT:-200}" smbclient //10.77.0.2/data -U test%test -m SMB3_11 --client-protection=sign -t 120 \
    -c "put $tmp/f f; get f $tmp/g" > "$tmp/log" 2>&1
  cmp -s "$tmp/f" "$tmp/g" || bad "copy: $(tail -1 "$tmp/log")"
  rm -f "$tmp/g"
}
adv() { g 'ethtool eth0 | grep -iE "pause|Speed|detected"; ethtool -a eth0 | grep -E "RX|TX|Auto"; dmesg | grep -iE "link up|Link is Up" | tail -2'; }
# pause frames for SECONDS, QUANTA each
storm() { python3 -I - "$1" "${2:-65535}" <<'P'
import socket, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW); s.bind(("fe0", 0))
f = bytes.fromhex("0180c2000001" "020000000001" "8808" "0001") + int(sys.argv[2]).to_bytes(2, "big") + bytes(42)
t = time.time() + float(sys.argv[1])
while time.time() < t:
    s.send(f); time.sleep(0.01)
P
}

t_offer() {
  say "off by default, on and off again with ethtool -A, on from the start with the parameter"
  start "-global mv643xx-eth.lp-pause=on"
  adv > "$tmp/a"; g 'grep "link up" /tmp/boot' >> "$tmp/a"; grep -q "flow control disabled" "$tmp/a" || bad "not off after the start: $(cat "$tmp/a")"
  g 'ethtool eth0 | grep -A9 "Advertised pause" | head -1' | grep -q "No" || bad "advertised although it is off"
  copy 8
  g 'ethtool -A eth0 rx on; sleep 3'
  adv | tee "$tmp/a"; grep -q "flow control enabled" "$tmp/a" || bad "not on"; grep -q "flow control rx" "$tmp/a" || bad "not negotiated"
  copy 8
  g 'ethtool -A eth0 tx on' > /dev/null 2>&1 && bad "sending pause frames was accepted"
  g 'ethtool -A eth0 rx off; sleep 3'; adv > "$tmp/a"; grep -q "flow control disabled" "$tmp/a" || bad "not off again"
  copy 8; clean
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  g 'grep "link up" /tmp/boot' | grep -q "flow control enabled" || bad "parameter ignored"
  g 'ip link set eth0 down; sleep 1; ip link set eth0 up; sleep 3'; g 'dmesg | grep "link up"' | grep -q "flow control enabled" || bad "lost after down and up"
  copy 8; clean
}

t_loss() {
  say "a receiver with 24 KB that is busy for 2 of 8 ms: lost packets without and with flow control"
  start "-global mv643xx-eth.lp-pause=on -global mv643xx-eth.peer-fifo=24576 -global mv643xx-eth.peer-stall-us=2000 -global mv643xx-eth.peer-period-us=8000 -global mv643xx-eth.peer-ns-per-byte=6"
  # Bytes on the wire are paced as at 1 Gb/s, so a burst can be larger than the buffer
  for s in off on; do
    [ $s = on ] && g 'ethtool -A eth0 rx on; sleep 3'
    a=$(g 'awk "/^Tcp:/ {n = \$13; o = \$12} END {print n, o}" /proc/net/snmp'); copy 48
    b=$(g 'awk "/^Tcp:/ {n = \$13; o = \$12} END {print n, o}" /proc/net/snmp')
    set -- $a $b; echo "  flow control $s: $(($3 - $1)) of $(($4 - $2)) segments sent again"; eval "lost_$s=$(($3 - $1))"
  done
  g 'ethtool -S eth0 | grep fc_received'
  [ "$lost_off" -gt 50 ] || bad "the model lost nothing, so this says nothing"
  [ "$lost_on" -lt $((lost_off / 20 + 5)) ] || bad "flow control does not help"
  clean
}

t_storm() {
  say "the other side sends pause frames for 20 seconds, without a break"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  # A copy that is running gets through it, with a queue that is full. The answers have to arrive before that
  (sleep 1; storm 20) & p=$!
  t=$(date +%s); LIMIT=60 copy 24; t=$(($(date +%s) - t))
  echo "  a copy of 24 MB that had started before took $t s"; [ $t -lt 40 ] || bad "held up for too long"
  g 'dmesg | grep -iE "timeout|no flow control"' | tee "$tmp/a"; [ "$(grep -c "no flow control" "$tmp/a")" = 1 ] || bad "not noticed"
  wait $p; copy 8
  g 'dmesg | grep "link up" | tail -1' | grep -q "flow control disabled" || bad "still obeyed"
  g 'ethtool -r eth0; sleep 4; dmesg | grep "link up" | tail -1' | grep -q "flow control enabled" || bad "not obeyed again after the link was away"
  copy 8; clean "DMA does not stop, taking"
}

t_quiet() {
  say "the same while almost nothing is sent, so that the queue never gets full"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  storm 25 & p=$!
  sleep 1; ping -c 12 -i 1 -W 8 10.77.0.2 | tail -2 | tee "$tmp/a"
  # Two to four seconds until it is noticed, then the port is reset and negotiates
  grep -qE "([4-9]|1[0-2]) received" "$tmp/a" || bad "silent for too long"
  g 'dmesg | grep -iE "timeout|no flow control"' | tee "$tmp/a"; [ "$(grep -c "no flow control" "$tmp/a")" = 1 ] || bad "not noticed"
  copy 8; wait $p; clean "DMA does not stop, taking"
}

t_change() {
  say "settings are changed while files are copied, in both directions"
  start "-global mv643xx-eth.lp-pause=on"
  # Copies go on all the time. One can break if the link is away for too long, but no file may be wrong
  head -c 60000000 /dev/urandom > "$tmp/c"
  smbclient //10.77.0.2/data -U test%test -m SMB3_11 --client-protection=sign -t 120 -c "put $tmp/c c" > /dev/null 2>&1
  touch "$tmp/go"
  for i in 1 2; do ( n=0 r=0 how=sign; [ $i = 1 ] || how=off; while [ -e "$tmp/go" ]; do
      smbclient //10.77.0.2/data -U test%test -m SMB3_11 --client-protection=$how -t 120 -c "get c $tmp/c$i; put $tmp/c w$i" > "$tmp/l$i" 2>&1 && { n=$((n + 1)); cmp -s "$tmp/c" "$tmp/c$i" || echo "wrong data"; } || r=$((r + 1))
    done; echo "client $i: $n copies each way right, $r broken off" ) > "$tmp/n$i" & done
  g 'i=0; while [ $i -lt '"${CHANGES:-30}"' ]; do i=$((i + 1)); case $((i % 6)) in 1|4) ethtool -A eth0 rx on ;; 2|5) ethtool -A eth0 rx off ;; 3) ethtool -G eth0 rx 512 ;; 0) ethtool -G eth0 rx 1024 ;; esac; [ $((i % 9)) = 0 ] && ip link set eth0 mtu $((1400 + i % 2 * 100)); sleep $((2 + RANDOM % 4)).$((RANDOM % 10)); done; ip link set eth0 mtu 1500; echo "$i changes"' || bad "the machine is gone"
  sleep 5; rm "$tmp/go"; wait %1 %2 2> /dev/null; wait; cat "$tmp/n1" "$tmp/n2"; grep -q "wrong data" "$tmp"/n? && bad "wrong data"
  copy 8; clean
}

t_away() {
  say "the link goes away for a moment while a file is copied, flow control stays on"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  (sleep 1; for _ in 1 2 3 4 5; do g 'ethtool -r eth0'; sleep 5; done) & p=$!
  copy 64; wait $p; sleep 4
  g 'dmesg | grep -iE "no flow control|link up" | tail -1' | tee "$tmp/a"; grep -q "flow control enabled" "$tmp/a" || bad "flow control has switched itself off"
  [ "$(g 'dmesg | grep -c "no flow control"; true')" = 0 ] || bad "took a missing link for a pause"
  copy 8; clean
}

t_stuck() {
  say "a DMA that stops only when the link is taken away, and one that never stops"
  start "-global mv643xx-eth.dma-stuck=1"
  copy 8
  [ "$(g 'ethtool -G eth0 rx 512 > /dev/null; sleep 3; dmesg | grep -c "taking the link away"; true')" = 1 ] || bad "the model was not stuck"
  copy 8; clean "DMA does not stop, taking"
  start "-global mv643xx-eth.dma-stuck=2"
  copy 8
  g 'a=$(cut -d" " -f1 /proc/uptime); ip link set eth0 down; b=$(cut -d" " -f1 /proc/uptime); ip link set eth0 up && echo "came up"; echo "down took $a to $b"; dmesg | grep DMA; echo alive' | tee "$tmp/a"
  grep -q "still does not stop" "$tmp/a" || bad "the model was not stuck"
  grep -q "came up" "$tmp/a" && bad "the port is used again"; grep -q alive "$tmp/a" || bad "hangs"
}

t_down() {
  say "the interface is taken down, and changed, while the other side holds it"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  storm 12 & p=$!
  sleep 0.5
  # The answer has to get out of the machine by the shared folder, not by the network
  g '(ping -c 300 -i 0.002 -s 1400 -W 1 10.77.0.1 > /dev/null 2>&1 &); sleep 1; a=$(cut -d" " -f1 /proc/uptime); ip link set eth0 down; b=$(cut -d" " -f1 /proc/uptime); ip link set eth0 up; echo "down took $a to $b"' | tee "$tmp/a"
  awk '/down took/ {exit !($5 - $3 < 2)}' "$tmp/a" || bad "took too long"
  g 'sleep 1; ethtool -A eth0 rx off; sleep 3; echo changed' | grep -q changed || bad "hangs"
  wait $p; copy 8; clean "DMA does not stop, taking"
}

t_refuse() {
  say "the other side has no flow control: offered, not agreed, nothing breaks"
  start "-global mv643xx-eth.lp-pause=off" "mv643xx_eth.rx_flow_control=1"
  adv; copy 16; clean
}

# shellcheck disable=SC2068
for t in ${@:-offer loss storm quiet change away stuck down refuse}; do "t_$t"; done
bash "$here/run-emu.sh" stop
grep -a "other side lost" "$work/console.log"
[ $fail = 0 ] && echo "PASS" || echo "FAIL"
exit $fail
