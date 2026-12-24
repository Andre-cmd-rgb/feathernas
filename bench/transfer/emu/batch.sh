#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Can a setting of recv_batch stall a connection? Large requests over a slow, lossy or narrow line, with and without a
# signature. For a machine that is running and has an address of its own (tap device), so that the line can be spoilt.
#   batch.sh ADDRESS TAP 'command that runs its arguments on the server'
# Env: BATCHES="0 65536 ..." LINES="clean loss ..." ROUNDS=random requests each  NS=network namespace of the client
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
addr=$1 tap=$2 remote=$3; fail=0
P=/sys/module/ksmbd/parameters
in_ns() { if [ -n "${NS:-}" ]; then ip netns exec "$NS" "$@"; else "$@"; fi; }
line() { in_ns tc qdisc del dev "$tap" root 2> /dev/null; [ $# = 0 ] || in_ns tc qdisc add dev "$tap" root netem "$@"; }
trap 'line' EXIT
# The client is like Windows: no timestamps
in_ns sysctl -qw net.ipv4.tcp_timestamps=0
for l in ${LINES:-clean delay loss reorder narrow}; do
  win="4096 131072 4194304"
  case $l in
  clean) line ;;
  delay) line delay 3ms 1ms limit 20000 ;;
  loss) line loss 2% limit 20000 ;;                         # what was measured on the way to the PC
  reorder) line delay 1ms reorder 90% 50% limit 20000 ;;
  narrow) line loss 1% limit 20000; win="4096 16384 40000" ;; # a window much smaller than a request and than most batches
  esac
  $remote "echo $win > /proc/sys/net/ipv4/tcp_rmem; echo 3 > /proc/sys/net/ipv4/tcp_fin_timeout" > /dev/null
  # A connection takes its first buffer size from the socket that listens
  $remote "ksmbd.control -s; sleep 1; ksmbd.mountd; sleep 1; dmesg -c > /dev/null" > /dev/null
  for b in ${BATCHES:-0 4096 65536 131072 1048576 4294967295}; do
    $remote "echo $b > $P/recv_batch" > /dev/null
    for sign in "" -S; do
      out=$(in_ns timeout "${LIMIT:-600}" python3 "$here/hostile.py" -H "$addr" -p 445 $sign -n "${ROUNDS:-40}" --slow "${SLOW:-2}" batch 2>&1) && r=ok || r=FAILED
      [ $r = ok ] || fail=1
      printf '%-8s batch %-11s %-7s %-7s %s\n' "$l" "$b" "${sign:+signed}" "$r" "$(echo "$out" | grep -o '[0-9]* requests, .*\|FAIL .*' | head -1)"
    done
  done
done
$remote "dmesg | grep -E 'BUG|WARNING|KASAN|deadlock|hung task|Oops'" && { echo "kernel log is not clean"; fail=1; }
[ $fail = 0 ] && echo PASS || echo FAIL
exit $fail
