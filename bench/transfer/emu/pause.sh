#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Flow control of the network driver, on the chip model with a PHY. Needs the QEMU of nic/build-qemu.sh and a kernel
# with the network driver, the PHY driver (MARVELL_PHY, MVMDIO) and ksmbd. No tap device: the pause frames go through a
# socket into the virtual cable.
#   pause.sh [test ...]     default: offer loss storm quiet change away stuck down refuse
# KOUT, QEMU and WORK as for run-emu.sh. KDTB=versatile-phy.dtb from nic/mkdtb.sh. PORT=port here for SMB
# SLOW=3: a slow machine or a kernel with checkers, wait three times as long. KEEP=folder for the files of a failure
# SETUP='command' to run in the machine after each start, REPORT='command' whose output is wanted at the end of a test
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
export WORK=${WORK:-/root/work/dataplane/emu} PORT=${PORT:-10445}
keep=${KEEP:-$WORK/keep} slow=${SLOW:-1} gw=10.0.2.2
tmp=$(mktemp -d); trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$tmp"' EXIT
mkdir -p "$keep"
fail=0 lost_on=0 lost_off=0 took=0 stormpid=
gaveup='no flow control until the link has been away'
bad() { echo "  FAILED: $*"; fail=1; }
say() { echo "== $* ($(date +%T))"; }
# One command at a time, the machine has only one mailbox
g() { flock "$tmp/lock" bash "$here/run-emu.sh" "do" "$*"; }
smb() { # protection, commands
  timeout $((1200 * slow)) smbclient //127.0.0.1/data -p "$PORT" -U test%test -m SMB3_11 --client-protection="$1" -t $((120 * slow)) -c "$2" 2>&1
}

# start MODEL_OPTIONS KERNEL_ARGUMENTS
start() {
  bash "$here/run-emu.sh" stop; rm -f "$WORK/net.sock"
  DTB=${KDTB:?} KARGS="${2:-}" \
    NICARGS="-global mv643xx-eth.phy=on $1 -netdev user,id=u,hostfwd=tcp:127.0.0.1:$PORT-:445 -netdev hubport,id=hu,hubid=0,netdev=u
      -netdev stream,id=s,server=on,addr.type=unix,addr.path=$WORK/net.sock -netdev hubport,id=hs,hubid=0,netdev=s
      -netdev hubport,id=hn,hubid=0 -net nic,model=mv643xx-eth,netdev=hn" \
    bash "$here/run-emu.sh" start || { bad "the machine does not start"; exit 1; }
  [ "$(g 'echo $((6 * 7))')" = 42 ] || { bad "the machine does not answer"; exit 1; }
  g 'dmesg -c > /tmp/boot; dmesg -n 4'
  [ -z "${SETUP:-}" ] || g "$SETUP"
}
# clean [PATTERN]: nothing in the kernel log but what the test expects, and no complaint of the model. A kernel with
# DMA checking has one message about plain Linux: the driver does not ask whether a mapping worked
clean() {
  [ -z "${REPORT:-}" ] || g "$REPORT"
  g 'dmesg -c' > "$tmp/dmesg" || bad "the machine is gone"
  grep -E "BUG|WARNING|KASAN|Oops|Unable to handle|deadlock|recursive|inconsistent|blocked for more than|DMA-API: [a-z0-9]|does not" "$tmp/dmesg" |
    grep -vE "failed to check map error|WARNING: .* check_unmap|${1:-nothing}" > "$tmp/bugs" && { bad "kernel log"; head -20 "$tmp/bugs"; cp "$tmp/dmesg" "$keep/dmesg-$$-$RANDOM"; }
  n=$(grep -ac 'DRIVER BUG' "$WORK/console.log")
  [ "$n" = 0 ] || { bad "the model complains"; grep -a 'DRIVER BUG' "$WORK/console.log" | sort | uniq -c | head -5; }
}
# copy MiB [PROTECTION]: up and down, compares the content, the seconds are in $took
copy() {
  local t=$SECONDS log
  head -c $(($1 << 20)) /dev/urandom > "$tmp/f"; rm -f "$tmp/g"
  log=$(smb "${2:-sign}" "put $tmp/f f") || { bad "upload: $(echo "$log" | tail -1)"; return; }
  log=$(smb "${2:-sign}" "get f $tmp/g") || { bad "download: $(echo "$log" | tail -1)"; return; }
  cmp "$tmp/f" "$tmp/g" || { bad "WRONG DATA after a copy without an error"; cp "$tmp/f" "$keep/want"; cp "$tmp/g" "$keep/got"; }
  took=$((SECONDS - t))
}
fc_enabled() { g 'cat /tmp/boot; dmesg' | grep "link up" | tail -1 | grep -q "flow control enabled"; }
# until_seen COMMAND PATTERN SECONDS: wait until the command in the machine prints that
until_seen() { local i; for i in $(seq $(($3 * slow))); do g "$1" | grep -qE "$2" && return 0; sleep 1; done; return 1; }
xoffs() { g 'ethtool -S eth0' | sed -n 's/.*good_fc_received: //p'; }
# send_pauses SECONDS: pause frames without a break, in the background
send_pauses() {
  python3 -I -c '
import socket, struct, sys, threading, time
s = socket.socket(socket.AF_UNIX); s.connect(sys.argv[1])
# The cable brings all packets of the machine here, too. If nobody takes them, QEMU waits for ever
def drain():
    while s.recv(1 << 16): pass
threading.Thread(target=drain, daemon=True).start()
f = bytes.fromhex("0180c2000001" "020000000001" "8808" "0001" "ffff") + bytes(42)
t = time.time() + float(sys.argv[2])
while time.time() < t:
    s.sendall(struct.pack(">I", len(f)) + f); time.sleep(0.01)
' "$WORK/net.sock" "$1" &
  stormpid=$!
}
# storm SECONDS: the same, and returns when they arrive
storm() {
  local before; before=$(xoffs); send_pauses "$1"
  for _ in $(seq $((20 * slow))); do [ "$(xoffs)" -gt "$before" ] && return; sleep 0.3; done
  bad "no pause frame arrived"
}
calm() { kill "$stormpid" 2> /dev/null; wait "$stormpid" 2> /dev/null; }

t_offer() {
  say "off by default, on and off again with ethtool -A, on from the start with the parameter"
  start "-global mv643xx-eth.lp-pause=on"
  fc_enabled && bad "on after the start"
  g 'ethtool eth0' | grep "Advertised pause" | grep -q "No" || bad "advertised although it is off"
  copy 8
  g 'ethtool -A eth0 rx on'; until_seen 'dmesg | grep "Link is Up" | tail -1' "flow control rx" 15 || bad "not negotiated"
  fc_enabled || bad "not on"; copy 8
  g 'ethtool -A eth0 tx on' > /dev/null 2>&1 && bad "sending pause frames was accepted"
  g 'ethtool -A eth0 rx off'; until_seen 'dmesg | grep "link up" | tail -1' "flow control disabled" 15 || bad "not off again"
  copy 8; clean
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  fc_enabled || bad "parameter ignored"
  g 'ip link set eth0 down; sleep 1; ip link set eth0 up'; until_seen 'dmesg' 'link up' 15 || bad "no link after down and up"
  fc_enabled || bad "lost after down and up"
  copy 8; clean
}

t_loss() {
  say "a receiver with 24 KB that is busy for 2 of 8 ms: lost packets without and with flow control"
  [ "$slow" = 1 ] || { echo "  left out, a slow machine cannot send fast enough to lose anything"; return; }
  start "-global mv643xx-eth.lp-pause=on -global mv643xx-eth.peer-fifo=24576 -global mv643xx-eth.peer-stall-us=2000 -global mv643xx-eth.peer-period-us=8000 -global mv643xx-eth.peer-ns-per-byte=6"
  # Bytes on the wire are paced as at 1 Gb/s, so a burst can be larger than the buffer
  local s a b
  for s in off on; do
    [ $s = on ] && { g 'ethtool -A eth0 rx on'; until_seen 'dmesg | grep "Link is Up" | tail -1' "flow control rx" 15; }
    a=$(g 'awk "/^Tcp:/ {n = \$13; o = \$12} END {print n, o}" /proc/net/snmp'); copy 48
    b=$(g 'awk "/^Tcp:/ {n = \$13; o = \$12} END {print n, o}" /proc/net/snmp')
    # shellcheck disable=SC2086
    set -- $a $b; echo "  flow control $s: $(($3 - $1)) of $(($4 - $2)) segments sent again"; eval "lost_$s=$(($3 - $1))"
  done
  echo "  pause frames: $(xoffs)"
  [ "$lost_off" -gt 50 ] || bad "the model lost nothing, so this says nothing"
  [ "$lost_on" -lt $((lost_off / 20 + 5)) ] || bad "flow control does not help"
  clean
}

t_storm() {
  say "the other side sends pause frames without a break while a file is copied"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  copy 24; echo "  24 MB both ways take $took s without a storm"
  { copy 24; echo "  $took s with one"; } > "$tmp/c" 2>&1 & c=$!
  sleep 1; storm $((60 * slow))
  until_seen dmesg "$gaveup" 20 || bad "not noticed"
  wait $c; cat "$tmp/c"; grep -q FAILED "$tmp/c" && fail=1
  [ "$(g dmesg | grep -c "$gaveup")" = 1 ] || bad "noticed more than once"
  fc_enabled && bad "still obeyed"
  calm; copy 8
  g 'ethtool -r eth0'; until_seen 'dmesg | grep "link up" | tail -1' "flow control enabled" 15 || bad "not obeyed again after the link was away"
  copy 8; clean "DMA does not stop, taking"
}

t_quiet() {
  say "the same while almost nothing is sent, so that the queue never gets full"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  # A connection from the machine to this computer, one after the other
  local ask='timeout 8 bash -c "exec 3<>/dev/tcp/'$gw/$PORT'" 2> /dev/null'
  g "$ask && echo yes" | grep -q yes || { bad "no answer before the storm, so this says nothing"; return; }
  storm $((90 * slow))
  g "s=\$SECONDS; for i in \$(seq $((15 * slow))); do if $ask; then echo \"  answer \$i after \$((SECONDS - s)) s\"; else echo \"  no answer \$i\"; fi; sleep 1; done" > "$tmp/a"
  head -3 "$tmp/a"; tail -1 "$tmp/a"
  tail -1 "$tmp/a" | grep -q "  answer" || bad "still silent"
  [ "$(g dmesg | grep -c "$gaveup")" = 1 ] || bad "not noticed, or more than once"
  copy 8; calm; clean "DMA does not stop, taking"
}

# One client of t_change: copies until told to stop, up and down as separate commands, because smbclient only reports
# the result of the last one. A transfer may end with an error if the link is away for too long. One that ends well has
# to be right
changer() {
  local i=$1 how=$2 n=0 r=0 w=0 log
  while [ -e "$tmp/go" ]; do
    rm -f "$tmp/c$i"
    if log=$(smb "$how" "get c $tmp/c$i") && ! echo "$log" | grep -q "NT_STATUS\|returned"; then
      if cmp "$tmp/c" "$tmp/c$i"; then n=$((n + 1)); else
        w=$((w + 1)); cp "$tmp/c$i" "$keep/got-$i-$w"; cp "$tmp/c" "$keep/want-$i-$w"; echo "$log" > "$keep/log-$i-$w"; fi
    else r=$((r + 1)); echo "    download ended with: $(echo "$log" | grep -m1 'NT_STATUS\|returned' | cut -c1-110)"; fi
    # The server says what it has got, a download could hide an error of the upload
    if log=$(smb "$how" "put $tmp/c w$i") && ! echo "$log" | grep -q "NT_STATUS\|returned"; then
      if [ "$(g "sha256sum < /srv/data/w$i" | cut -c1-64)" = "$(sha256sum < "$tmp/c" | cut -c1-64)" ]; then n=$((n + 1)); else w=$((w + 1)); echo "    upload differs on the server"; fi
    else r=$((r + 1)); echo "    upload ended with: $(echo "$log" | grep -m1 'NT_STATUS\|returned' | cut -c1-110)"; fi
  done
  echo "  client $i ($how): $n transfers right, $r ended with an error, $w WRONG"
}
t_change() {
  say "settings are changed while files are copied, in both directions"
  local x p1 p2
  start "-global mv643xx-eth.lp-pause=on"
  head -c "${CHANGE_BYTES:-60000000}" /dev/urandom > "$tmp/c"
  smb sign "put $tmp/c c" > "$tmp/l" || { bad "the first upload: $(tail -1 "$tmp/l")"; return; }
  touch "$tmp/go"
  changer 1 sign > "$tmp/n1" 2>&1 & p1=$!
  changer 2 off > "$tmp/n2" 2>&1 & p2=$!
  for i in $(seq "${CHANGES:-30}"); do
    case $((i % 6)) in 1 | 4) x='ethtool -A eth0 rx on' ;; 2 | 5) x='ethtool -A eth0 rx off' ;; 3) x='ethtool -G eth0 rx 512' ;; 0) x='ethtool -G eth0 rx 1024' ;; esac
    # Larger, not smaller: the other side would go on sending 1500 bytes
    [ $((i % 9)) = 0 ] && x="$x; ip link set eth0 mtu $((1500 + i % 2 * 100))"
    g "$x" || { bad "the machine is gone at change $i"; break; }
    sleep $(((${PAUSE_BETWEEN:-2} + RANDOM % 5) * slow))
  done
  echo "  $i changes"; rm "$tmp/go"; wait $p1 $p2; cat "$tmp/n1" "$tmp/n2"
  grep -q "[1-9][0-9]* WRONG" "$tmp/n1" "$tmp/n2" && bad "WRONG DATA, see $keep"
  grep -qE " [1-9][0-9]* transfers right" "$tmp/n1" || grep -qE " [1-9][0-9]* transfers right" "$tmp/n2" || bad "no transfer came through, so this says nothing"
  g 'ip link set eth0 mtu 1500'; until_seen 'ethtool eth0' 'Link detected: yes' 15; copy 8; copy 8 off; clean
}

t_away() {
  say "the link goes away for a moment while a file is copied, flow control stays on"
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  { copy 64; echo "  the copy took $took s"; } > "$tmp/c" 2>&1 & c=$!
  for _ in 1 2 3 4 5; do sleep $((3 * slow)); g 'ethtool -r eth0'; done
  wait $c; cat "$tmp/c"; grep -q FAILED "$tmp/c" && fail=1
  until_seen 'dmesg | grep "link up" | tail -1' "flow control enabled" 15 || bad "flow control has switched itself off"
  [ "$(g dmesg | grep -c "$gaveup")" = 0 ] || bad "took a missing link for a pause"
  copy 8; clean
}

t_stuck() {
  say "a DMA that stops only when the link is taken away, and one that never stops"
  start "-global mv643xx-eth.dma-stuck=1"
  copy 8
  g 'ethtool -G eth0 rx 512' > /dev/null; until_seen 'dmesg' "link up" 15 || bad "no link after the change"
  [ "$(g dmesg | grep -c "taking the link away")" = 1 ] || bad "the model was not stuck"
  copy 8; clean "DMA does not stop, taking"
  start "-global mv643xx-eth.dma-stuck=2"
  copy 8
  g 'a=$(cut -d" " -f1 /proc/uptime); ip link set eth0 down; b=$(cut -d" " -f1 /proc/uptime); ip link set eth0 up && echo "came up"; echo "down took $a to $b"; dmesg | grep DMA; echo alive' | tee "$tmp/a"
  grep -q "still does not stop" "$tmp/a" || bad "the model was not stuck"
  grep -q "came up" "$tmp/a" && bad "the port is used again"; grep -q alive "$tmp/a" || bad "hangs"
}

t_down() {
  say "the interface is taken down, and changed, while the other side holds it"
  local job
  start "-global mv643xx-eth.lp-pause=on" "mv643xx_eth.rx_flow_control=1"
  # Twelve senders that never stop, before the pause frames come: on a slow machine the driver would have ended the pause
  # already. They are held if all of them wait and nothing goes out any more
  g "gw=$gw tries=$((100 * slow)); $(cat << 'G'
for s in 1 2 3 4 5 6 7 8 9 10 11 12; do (exec 5> /dev/udp/$gw/9; while printf %01400d 0 >&5; do :; done) > /dev/null 2>&1 & done
out() { awk '/^Udp: [0-9]/ {print $5}' /proc/net/snmp; }
n=0
for i in $(seq $tries); do
  a=$(out); sleep 0.3; n=$(awk 'NR > 1 && $5 !~ /^00000000:/ {n++} END {print n + 0}' /proc/net/udp)
  [ $n -ge 9 ] && [ "$(out)" = "$a" ] && { echo "$n of 12 senders wait, nothing goes out"; break; }
done
a=$(cut -d" " -f1 /proc/uptime); ip link set eth0 down; b=$(cut -d" " -f1 /proc/uptime)
kill $(jobs -p); ip link set eth0 up; echo "down took $a to $b"
G
)" > "$tmp/a" 2>&1 & job=$!
  sleep $((3 * slow)); send_pauses $((60 * slow)); wait $job; cat "$tmp/a"
  grep -q "nothing goes out" "$tmp/a" || bad "the senders were not held, so this says nothing"
  awk -v s="$slow" '/down took/ {ok = $5 - $3 < 2 * s} END {exit !ok}' "$tmp/a" || bad "took too long"
  g 'sleep 1; ethtool -A eth0 rx off; echo changed' | grep -q changed || bad "hangs"
  calm
  until_seen 'dmesg | grep "link up" | tail -1' "flow control disabled" 15 || bad "not off"
  copy 8; clean "DMA does not stop, taking"
}

t_refuse() {
  say "the other side has no flow control: offered, not agreed, nothing breaks"
  start "-global mv643xx-eth.lp-pause=off" "mv643xx_eth.rx_flow_control=1"
  g 'ethtool eth0' | grep "Link partner advertised pause" | grep -q No || bad "the model offers it"
  copy 16; clean
}

# shellcheck disable=SC2068
for t in ${@:-offer loss storm quiet change away stuck down refuse}; do "t_$t"; done
bash "$here/run-emu.sh" stop
rmdir "$keep" 2> /dev/null
[ $fail = 0 ] && echo "PASS" || echo "FAIL"
exit $fail
