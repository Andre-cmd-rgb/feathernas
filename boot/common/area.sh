# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=busybox disable=SC2034,SC2046 # variables for the reader of this file, words split on purpose
# The boot area on the disks: used by the scripts under QTS and by boot-ctl in our own system.
# Works with BusyBox 1.01 and bash 3.2 (QTS) as well as with a current BusyBox.
#
# Only disk_put writes to a disk: only to the disks named in INTERNAL, only inside the boot area, and it
# only prints what it would do unless WRITE=1. Nothing in this file knows about flash.
#
# The caller sets HERE (the directory with layout.conf).

BB=/bin/busybox
WRITE=0
PATH=/bin:/sbin:/usr/bin:/usr/sbin
export PATH

# shellcheck source=../layout.conf
. "$HERE/layout.conf" || exit 1

# In our own system /run/feather belongs to root, while every account may write to /tmp. QTS has only /tmp
T=/tmp/feather.$$
[ ! -d /run/feather ] || T=/run/feather/boot.$$
umask 077
$BB mkdir "$T" || exit 1
trap '$BB rm -rf "$T"' 0
trap 'exit 1' 1 2 15

die() { echo "STOPPED: $*" >&2; exit 1; }
say() { echo "$*"; }

# --- reading ------------------------------------------------------------------------------------
hex() { $BB hexdump -v -e '1/1 "%02x"'; }
md5() { $BB md5sum | $BB cut -d' ' -f1; }
bytes() { set -- $($BB ls -ln "$1"); echo "$5"; }

# CRC-32 of stdin as 8 hex digits, high byte first. gzip stores it at the end of its output.
crc32() {
	set -- $($BB gzip -c | $BB tail -c 8 | $BB hexdump -v -e '1/1 "%02x "')
	echo "$4$3$2$1"
}

# Is this exact line in stdin?
has_line() { $BB awk -v s="$1" '$0 == s { found = 1 } END { exit !found }'; }

# Reads must come from the device, not from memory. This is for QTS. boot-ctl has its own, for single disks
fresh() { $BB sync; $BB sync; echo 3 > /proc/sys/vm/drop_caches; }

disk_get() { # DISK START COUNT: sectors of the boot area to stdout
	$BB dd if="/dev/$1" bs=512 skip=$((AREA_LBA + $2)) count="$3" 2> /dev/null
}

file_md5() { $BB md5sum "$1" | $BB cut -d' ' -f1; }

# --- the flash memory, only for reading. Not under QTS, which has other partitions and lib.sh ---
mtd() { $BB sed -n "s/^mtd\([0-9]*\): .*\"$1\"\$/\1/p" /proc/mtd 2> /dev/null; } # name -> number
env_text() { # FILE: one variable in each line, or nothing if the checksum is wrong
	set -- "$1" $($BB dd if="$1" bs=4 count=1 2> /dev/null | $BB hexdump -v -e '1/1 "%02x "')
	[ "$5$4$3$2" = "$($BB dd if="$1" bs=4 skip=1 count=$((ENV_BYTES / 4 - 1)) 2> /dev/null | crc32)" ] || return 1
	$BB dd if="$1" bs=4 skip=1 count=$((ENV_BYTES / 4 - 1)) 2> /dev/null | $BB tr '\000' '\n' | $BB sed '/^$/,$d'
}

# --- writing: the only place that touches a disk --------------------------------------------------
same_disk() { :; } # DISK: is it still the one that we have looked at? boot-ctl has its own, QTS cannot tell
disk_put() { # DISK START COUNT FILE WHAT [SKIP]: without the first SKIP sectors of FILE
	local skip=${6:-0}
	case " $INTERNAL " in *" $1 "*) ;; *) die "disk_put: $1 is not a built-in disk" ;; esac
	[ "$2" -ge 0 ] && [ "$3" -gt 0 ] && [ $(($2 + $3)) -le "$AREA_SECTORS" ] || die "disk_put: $2+$3 is outside the boot area"
	[ -b "/dev/$1" ] && [ -f "$4" ] || die "disk_put: /dev/$1 or $4 is missing"
	[ "$(bytes "$4")" -le $((($3 + skip) * 512)) ] || die "disk_put: $4 is larger than $3 sectors"
	same_disk "$1" || die "disk_put: $1 was taken out, or it is another disk now"
	if [ "$WRITE" != 1 ]; then
		say "would write  /dev/$1  sector $((AREA_LBA + $2)) to $((AREA_LBA + $2 + $3 - 1))  $5"
		return 0
	fi
	say "writing      /dev/$1  sector $((AREA_LBA + $2)) to $((AREA_LBA + $2 + $3 - 1))  $5"
	$BB dd if="$4" of="/dev/$1" bs=512 skip="$skip" seek=$((AREA_LBA + $2)) count="$3" conv=notrunc 2> /dev/null || die "writing /dev/$1 failed"
}

# A legacy uImage for this board, padded with zeros to whole sectors, with our load address
image_ok() { # FILE. Sets IMG_SECTORS, or WHY
	WHY="not found"
	[ -f "$1" ] || return 1
	local n h size full rest
	n=$(bytes "$1")
	WHY="size $n is not a multiple of 512, or larger than a slot"
	[ $((n % 512)) = 0 ] && [ "$n" -gt 512 ] && [ $((n / 512)) -le "$SLOT_SECTORS" ] || return 1
	h=$($BB dd if="$1" bs=64 count=1 2> /dev/null | hex)
	WHY="this is not a uImage"
	[ "$(echo "$h" | $BB cut -c1-8)" = 27051956 ] || return 1
	WHY="load address or entry point is not $IMAGE_LOAD (0x02000000)"
	[ $((0x$(echo "$h" | $BB cut -c33-40))) = "$IMAGE_LOAD" ] && [ $((0x$(echo "$h" | $BB cut -c41-48))) = "$IMAGE_LOAD" ] || return 1
	WHY="not an uncompressed ARM Linux kernel image"
	[ "$(echo "$h" | $BB cut -c57-64)" = 05020200 ] || return 1
	WHY="the header checksum is wrong"
	{ $BB dd if="$1" bs=4 count=1; $BB dd if=/dev/zero bs=4 count=1; $BB dd if="$1" bs=8 skip=1 count=7; } 2> /dev/null > "$T/head"
	[ "$(crc32 < "$T/head")" = "$(echo "$h" | $BB cut -c9-16)" ] || return 1
	size=$((0x$(echo "$h" | $BB cut -c25-32)))
	WHY="the file does not have the size that its header says"
	[ $((size + 64)) -le "$n" ] && [ $((size + 64 + 511)) -ge "$n" ] || return 1
	WHY="the data checksum is wrong"
	full=$((size / 64)) rest=$((size % 64))
	{
		$BB dd if="$1" bs=64 skip=1 count=$full
		[ $rest = 0 ] || $BB dd if="$1" bs=1 skip=$((64 + full * 64)) count=$rest
	} 2> /dev/null > "$T/data"
	[ "$(crc32 < "$T/data")" = "$(echo "$h" | $BB cut -c49-56)" ] || return 1
	$BB rm -f "$T/data"
	IMG_SECTORS=$((n / 512)) WHY=
}

# --- disks --------------------------------------------------------------------------------------
# Disk names say nothing: on this board QTS calls port 0 "sdb", and eSATA and USB disks get names too. The
# two bays are the two ports of the sata_mv controller. The kernel numbers its hosts in port order, and
# U-Boot's "ide device" is the port number: both use the registers at f1082000 for 0 and f1084000 for 1.
mv_hosts() {
	local h
	for h in /sys/class/scsi_host/host*; do
		[ "$($BB cat "$h/proc_name" 2> /dev/null)" = sata_mv ] && echo "${h##*/host}"
	done | $BB sort -n
}
bays() { # one line "PORT DISK" for every disk in a bay
	local d h x n hosts
	hosts=$(mv_hosts)
	# On this board no sata_mv means no bays. Anything else could take an eSATA disk for one
	[ -n "$hosts" ] || ! $BB grep -qi 'kirkwood\|88f6282\|feroceon' /proc/cpuinfo || return 0
	n=0
	for d in /sys/block/sd*; do
		if [ -z "$hosts" ]; then
			# Not this board at all (emulator): every ATA disk that is not on USB
			case $($BB ls -l "$d") in */usb*) continue ;; esac
			case $($BB cat "$d/device/vendor" 2> /dev/null) in ATA*) echo "$n ${d##*/}"; n=$((n + 1)) ;; esac
			continue
		fi
		# "device" points to .../HOST:0:0:0. What comes before that differs between kernels
		h=$($BB ls -l "$d/device" 2> /dev/null | $BB sed -n 's|.*/\([0-9]*\):[0-9]*:[0-9]*:[0-9]*$|\1|p')
		n=0
		for x in $hosts; do
			[ "$x" = "$h" ] && echo "$n ${d##*/}"
			n=$((n + 1))
		done
	done | $BB sort -n
}
bay_disks() { bays | $BB cut -d' ' -f2 | $BB tr '\n' ' '; }

part() { $BB cat "/sys/block/$1/$1$2/$3" 2> /dev/null; } # DISK NUMBER start|size

# Where may the boot area go on this disk? "swap" = unused end of QNAP's swap partition,
# "own" = partition 1 of our layout. Anything else: hands off.
area_place() { # DISK
	[ -b "/dev/$1" ] || { echo missing; return; }
	[ "$($BB cat "/sys/block/$1/queue/logical_block_size" 2> /dev/null)" = 512 ] || { echo unknown; return; }
	if [ "$(part "$1" 1 start)" = "$AREA_LBA" ] && [ "$(part "$1" 1 size)" = "$AREA_SECTORS" ]; then
		echo own
	elif [ "$(part "$1" 2 start)" = 1060296 ] && [ "$(part "$1" 2 size)" = 1060284 ]; then
		echo swap
	else
		echo unknown
	fi
}

area_is_ours() { # DISK: is there already a boot area of ours?
	[ "$(disk_get "$1" "$HEAD" 1 | $BB tr '\000' '\n' | $BB sed -n 1p)" = "$AREA_MAGIC" ]
}

flag_file() { # WORD: makes a marker sector, prints its file name. "off" = zeros
	if [ "$1" = off ]; then
		$BB dd if=/dev/zero of="$T/flag" bs=512 count=1 2> /dev/null
	else
		$BB awk 'BEGIN { for (i = 0; i < 128; i++) printf "%s", "'"$1"'" }' > "$T/flag"
	fi
	[ "$(bytes "$T/flag")" = 512 ] || die "cannot make a marker"
	echo "$T/flag"
}

flag_at() { case $1 in a) echo "$FLAG_a" ;; b) echo "$FLAG_b" ;; keep) echo "$FLAG_keep" ;; esac; }

flag_get() { # DISK a|b|keep: one of FLAG_WORDS or KEEP_WORDS, off, damaged
	local at w
	at=$(flag_at "$2")
	disk_get "$1" "$at" 1 > "$T/sector"
	w=$($BB dd if="$T/sector" bs=4 count=1 2> /dev/null | $BB tr -d '\000')
	case " $FLAG_WORDS $KEEP_WORDS " in *" $w "*) ;; *) w=off ;; esac
	[ "$(file_md5 "$(flag_file "$w")")" = "$(file_md5 "$T/sector")" ] || w=damaged
	echo "$w"
}

flag_put() { # DISK a|b|keep WORD, written and read back
	local at
	at=$(flag_at "$2")
	disk_put "$1" "$at" 1 "$(flag_file "$3")" "marker $2: $3"
	[ "$WRITE" = 1 ] || return 0
	fresh "$1"
	[ "$(flag_get "$1" "$2")" = "$3" ] || die "the marker on $1 did not stick. This disk may be failing"
}

show_markers() {
	local d
	bays | $BB sed 's/^\([0-9]*\) \(.*\)/\2 is "ide device \1" in U-Boot/'
	for d in $INTERNAL; do
		case $(area_place $d) in
		missing) say "$d: no disk" ;;
		unknown) say "$d: unknown partitions, not touched" ;;
		*) if area_is_ours $d; then say "$d: image a $(flag_get $d a), image b $(flag_get $d b), keep $(flag_get $d keep)"; else say "$d: no boot area yet"; fi ;;
		esac
	done
}

