#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# sizes.sh TARGET_DIR ROOTFS_CPIO: size of each component, unpacked and compressed as in the image
set -euo pipefail
cd "$1"
arch='--check=crc32 --arm --lzma2=preset=9e,lc=0,lp=2,pb=2'
printf '%-46s %10s %10s\n' component unpacked 'xz alone'
row() { # name files...
	local name=$1; shift
	local files=() f
	for f; do [ -e "$f" ] && files+=("$f"); done
	[ ${#files[@]} -gt 0 ] || return 0
	printf '%-46s %10d %10d\n' "$name" "$(tar -c --exclude=.keep "${files[@]}" 2> /dev/null | tar -t -v | awk '{s += $3} END{print s + 0}')" \
		"$(tar -c "${files[@]}" 2> /dev/null | xz $arch -c | wc -c)"
}
shopt -s nullglob globstar
row 'musl C library' lib/libc.so
row 'BusyBox (init, supervision, shell, DHCP, NTP)' bin/busybox
row 'ksmbd-tools (with glib, libnl)' usr/libexec/ksmbd.tools
row 'mdadm' sbin/mdadm usr/sbin/mdadm
row 'e2fsprogs (mke2fs, e2fsck)' usr/sbin/{mke2fs,e2fsck,tune2fs,resize2fs,fsck} sbin/{mke2fs,e2fsck,tune2fs,resize2fs} **/lib{ext2fs,com_err,e2p,ss,blkid,uuid}.so.*
row 'nftables (firewall)' usr/sbin/nft **/lib{nftables,nftnl,mnl,gmp}.so.*
row 'dropbear (SSH)' usr/sbin/dropbear **/libz.so.*
row 'discovery (wsdd2, mdnsd)' usr/sbin/{wsdd2,mdnsd}
row 'board, SMART, partition, signature tools' usr/lib/feather/feather-{board,tool}
row 'web page (featherd)' usr/bin/featherd
row 'web helper (feather-ctl)' usr/lib/feather/feather-ctl
row 'kernel modules' lib/modules
echo
printf '%-46s %10d %10d\n' 'whole root file system' "$(du -sb --apparent-size . | cut -f1)" "$(xz -T1 --check=crc32 --arm --lzma2=preset=9e,dict=16MiB,lc=0,lp=2,pb=2 -c "$2" | wc -c)"
echo
echo 'Other files over 8 KB:'
find . -type f -size +8k -printf '%s %p\n' | sort -rn | head -40
