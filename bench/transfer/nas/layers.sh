#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Measure the NAS one layer at a time. Run on the NAS as root, from the directory
# with nasbench and feather_membench.ko.
#
#   layers.sh info               settings that matter for speed
#   layers.sh cache              does the cache maintenance work? Before any copy (kernel module)
#   layers.sh mem                memory, cache maintenance and buffers (kernel module)
#   layers.sh disk [MiB]         every disk and every array, reading only
#   layers.sh file DIR [MiB]     write and read a new file in DIR, removed afterwards
#   layers.sh tcp                wait for Test-Speed.ps1 on the PC
#   layers.sh watch SECONDS      CPU use while something else copies
#   layers.sh switches           the run-time switches of the dataplane patches
#   layers.sh set NAME VALUE     change one, e.g.: layers.sh set direct_write N
#
# One layer after the other: a layer cannot be faster than the one below it.
set -u
here=$(cd "$(dirname "$0")" && pwd)
nb=$here/nasbench
nic=${NIC:-$(ip -o route show default 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1)}
nic=${nic:-eth0}

# name, file, meaning
switches() { cat <<E
splice_read        /sys/module/ksmbd/parameters/splice_read              READ: send page cache pages (unsigned)
splice_private     /sys/module/ksmbd/parameters/splice_private           READ: copy once (signed, encrypted)
direct_write       /sys/module/ksmbd/parameters/direct_write             WRITE: copy once (unsigned)
recv_batch         /sys/module/ksmbd/parameters/recv_batch               WRITE: bytes per wake-up, 0 = off
tx_reclaim_skb     /sys/module/mv643xx_eth/parameters/tx_reclaim_skb     NIC: fewer uncached reads after sending
rx_napi_skb        /sys/module/mv643xx_eth/parameters/rx_napi_skb        NIC: cheaper receive buffers
tso_cached_headers /sys/module/mv643xx_eth/parameters/tso_cached_headers NIC: headers in cached memory (next ifup)
l2_writethrough    /sys/module/cache_feroceon_l2/parameters/writethrough L2 cache mode (boot parameter)
E
}

case ${1:-} in
info)
  uname -a; cat /proc/cmdline
  grep -E "MemTotal|MemFree|Dirty|Writeback:" /proc/meminfo
  "$0" switches
  echo "--- network ($nic)"
  ip -o link show "$nic"; ip route show dev "$nic"
  for o in -k -c -g; do ethtool $o "$nic" 2>/dev/null | grep -E "checksumming:|scatter-gather:|segmentation-offload:|receive-offload:|usecs:|^RX:|^TX:"; done
  sysctl net.ipv4.tcp_rmem net.ipv4.tcp_wmem net.core.netdev_budget 2>/dev/null
  echo "--- disks"
  cat /proc/mdstat
  for q in /sys/block/{sd?,md*}/queue; do [ -d "$q" ] && echo "$(basename "$(dirname "$q")") read_ahead=$(cat "$q/read_ahead_kb") KiB max_request=$(cat "$q/max_sectors_kb") KiB scheduler=$(cat "$q/scheduler" 2>/dev/null || echo none)"; done
  sysctl vm.dirty_ratio vm.dirty_background_ratio vm.dirty_bytes vm.dirty_background_bytes vm.min_free_kbytes ;;
cache)
  insmod "$here/feather_cachetest.ko" 2>/dev/null
  cat /proc/feather_cachetest; rmmod feather_cachetest ;;
mem)
  insmod "$here/feather_membench.ko" 2>/dev/null
  cat /proc/feather_membench; rmmod feather_membench ;;
disk)
  mib=${2:-1024}
  for d in /dev/sd? /dev/md?*; do
    [ -b "$d" ] || continue
    printf '%-10s' "$(basename "$d")"; "$nb" read "$d" -s "$mib"
  done
  set -- /dev/sd?
  if [ $# = 2 ]; then
    echo "both disks at the same time (what a write to the mirror needs):"
    "$nb" read "$1" -s "$mib" & "$nb" read "$2" -s "$mib" & wait
  fi ;;
file)
  dir=${2:?directory}; mib=${3:-2048}; f=$dir/.nasbench-$$
  free=$(df -Pm "$dir" | awk 'NR==2 {print $4}')
  [ "$free" -gt $((mib * 3)) ] || { echo "not enough free space in $dir"; exit 1; }
  "$nb" write "$f" -s "$mib"; "$nb" write "$f" -s "$mib" -c
  # A file to read, through the page cache like the file server does it
  trap 'rm -f "$f"' EXIT
  dd if=/dev/urandom of="$f" bs=1M count=64 status=none
  for _ in $(seq $((mib / 64 - 1))); do head -c 67108864 "$f"; done >> "$f.2" 2>/dev/null; cat "$f.2" >> "$f"; rm -f "$f.2"
  sync; echo 3 > /proc/sys/vm/drop_caches
  "$nb" read "$f" -s "$mib"; echo 3 > /proc/sys/vm/drop_caches; "$nb" read "$f" -s "$mib" -c ;;
tcp) exec "$nb" serve ;;
watch) "$nb" cpu "${2:-10}" ;;
switches) switches | while read -r n f m; do printf '%-20s %-8s %s\n' "$n" "$(cat "$f" 2>/dev/null || echo '-')" "$m"; done ;;
set)
  f=$(switches | awk -v n="${2:-}" '$1 == n {print $2}')
  [ -n "$f" ] && [ -n "${3:-}" ] || { "$0" switches; exit 2; }
  echo "$3" > "$f" && echo "$2 = $(cat "$f")" ;;
*) sed -n "2,16p" "$0"; exit 2 ;;
esac
