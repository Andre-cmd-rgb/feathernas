#!/bin/bash
# Start, stop and command the emulated machine.
#   run-emu.sh start [NAME=value ...]   variables for guest-init (SIGNING, ENCRYPTION, FS, MAXIO, MTU ...)
#   run-emu.sh do 'shell command'       run something in the guest and print its output
#   run-emu.sh log | stop | wipe        console log, power off, forget the data disks
# Env: WORK=folder for everything (default ~/.cache/feathernas/transfer), KOUT=kernel output dir (default $WORK/kernel), MEM=MB, QEMU=binary, NICARGS=network device, KARGS=more kernel arguments
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=${WORK:-$HOME/.cache/feathernas/transfer}
kout=${KOUT:-$work/kernel}
qemu=${QEMU:-qemu-system-arm}
host=$work/host
port=${PORT:-10445}
case ${1:-} in
start)
  shift
  mkdir -p "$host"; rm -f "$host"/{cmd,out,rc,ready,env}
  for v in "$@"; do printf '%s=%q\n' "${v%%=*}" "${v#*=}" >> "$host/env"; done
  touch "$host/env"
  for d in b c; do [ -f "$work/disk$d.img" ] || truncate -s "${DISK:-3G}" "$work/disk$d.img"; done
  dtb=${DTB:-$kout/arch/arm/boot/dts/arm/versatile-pb.dtb}
  nohup setsid "$qemu" -M versatilepb -cpu "${CPU:-arm926}" -m "${MEM:-256}" -nographic \
    -kernel "$kout/arch/arm/boot/zImage" -dtb "$dtb" \
    -append "console=ttyAMA0 root=/dev/vda rw init=/sbin/guest-init panic=10 oops=panic ${KARGS:-}" \
    -drive file="$work/rootfs.img",if=none,id=r,format=raw,cache=unsafe -device virtio-blk-pci,drive=r \
    -drive file="$work/diskb.img",if=none,id=b,format=raw,cache=unsafe -device virtio-blk-pci,drive=b \
    -drive file="$work/diskc.img",if=none,id=c,format=raw,cache=unsafe${SLOWC:+,throttling.bps-write=$SLOWC} -device virtio-blk-pci,drive=c \
    -virtfs local,path="$host",mount_tag=host,security_model=none \
    ${NICARGS:--netdev user,id=n,hostfwd=tcp:127.0.0.1:$port-:445 -device virtio-net-pci,netdev=n} \
    -no-reboot -pidfile "$work/qemu.pid" > "$work/console.log" 2>&1 < /dev/null &
  for _ in $(seq 600); do
    [ -f "$host/ready" ] && { grep -a "GUEST READY" "$work/console.log" || true; exit 0; }
    grep -aqE "Kernel panic|Unable to mount root|qemu.*:.*(error|failed|Could not)" "$work/console.log" && break
    sleep 0.5
  done
  echo "guest did not come up"; tail -40 "$work/console.log"; exit 1 ;;
do)
  shift; rm -f "$host/out" "$host/rc"; echo "$*" > "$host/cmd.tmp"; mv "$host/cmd.tmp" "$host/cmd"
  for _ in $(seq $((${WAIT:-600} * 5))); do
    [ -f "$host/out" ] && { cat "$host/out"; exit "$(cat "$host/rc")"; }
    kill -0 "$(cat "$work/qemu.pid" 2>/dev/null)" 2>/dev/null || { echo "guest is gone"; tail -40 "$work/console.log"; exit 1; }
    sleep 0.2
  done; echo "no answer from the guest"; exit 1 ;;
log) cat "$work/console.log" ;;
stop) [ -f "$work/qemu.pid" ] && kill "$(cat "$work/qemu.pid")" 2>/dev/null || true; sleep 1; rm -f "$work/qemu.pid" ;;
wipe) rm -f "$work"/disk?.img ;;
*) sed -n '2,7p' "$0"; exit 1 ;;
esac
