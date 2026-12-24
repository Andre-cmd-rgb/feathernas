#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# shellcheck disable=SC2054 # the commas belong to QEMU
# Start the test machine. Usage: vm.sh arm|x86 KERNEL ROOT.img DIR [DTB]
# DIR gets the data disks and the console log. Ports: SMB on 127.0.0.1:$PORT, root shell on PORT+1.
# KEEP=1 keeps the data disks of the last run.
set -euo pipefail
kind=$1 kernel=$2 root=$3 dir=$4 dtb=${5:-}
port=${PORT:-14450}
mkdir -p "$dir"
if [ -z "${KEEP:-}" ] || [ ! -f "$dir/ext4.img" ]; then
	rm -f "$dir"/*.img
	truncate -s 2G "$dir/ext4.img"; mkfs.ext4 -q "$dir/ext4.img"
	# No room kept for root, small blocks: easy to fill up completely
	truncate -s 16M "$dir/small.img"; mkfs.ext4 -q -b 1024 -m 0 "$dir/small.img"
	truncate -s 320M "$dir/xfs.img"; mkfs.xfs -q "$dir/xfs.img"
	truncate -s 64M "$dir/vfat.img"; mkfs.vfat "$dir/vfat.img" > /dev/null
fi
disks=(-drive "if=none,id=d0,format=raw,snapshot=on,file=$root" -device virtio-blk-pci,drive=d0)
n=1
for d in ext4 small xfs vfat; do
	disks+=(-drive "if=none,id=d$n,format=raw,cache=${CACHE:-writeback},file=$dir/$d.img" -device "virtio-blk-pci,drive=d$n")
	n=$((n + 1))
done
net=(-netdev "user,id=n0,restrict=on,hostfwd=tcp:127.0.0.1:$port-:445,hostfwd=tcp:127.0.0.1:$((port + 1))-:9999"
	-device virtio-net-pci,netdev=n0 -device virtio-rng-pci)
common=(-pidfile "$dir/pid" -nographic -no-reboot -monitor "unix:$dir/monitor,server,nowait" -serial "file:$dir/console.log")
append="root=/dev/vda rw init=/test-init net.ifnames=0 loglevel=7 hung_task_panic=0"
case $kind in
arm) exec qemu-system-arm -M versatilepb -cpu arm926 -m 256 -kernel "$kernel" ${dtb:+-dtb "$dtb"} \
	-append "console=ttyAMA0 $append" "${disks[@]}" "${net[@]}" "${common[@]}" ;;
x86) exec qemu-system-x86_64 -accel kvm -cpu host -smp "${CPUS:-6}" -m "${MEM:-1536}" -kernel "$kernel" \
	-append "console=ttyS0 $append" "${disks[@]}" "${net[@]}" "${common[@]}" ;;
esac
