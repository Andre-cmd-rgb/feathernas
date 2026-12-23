# Shared by the scripts that run on the NAS while QTS is up. Not a program of its own.
# Written for QTS's own tools: BusyBox 1.01 and bash 3.2 as /bin/sh. No printf, stat, cmp or head there,
# and its grep knows neither -x nor -F nor -E.
#
# Rules kept in this file and nowhere else:
#  - only disk_put writes to a disk, only to sda or sdb, only inside the boot area
#  - only flash_put writes to flash, only to mtd4, only a complete block with a good checksum
#  - both only print what they would do unless WRITE=1

BB=/bin/busybox
FLASH_DEV=/dev/mtdblock4
FLASH_LINE='mtd4: 00040000 00040000 "U-Boot Config"'
STOCK_CMD='uart1 0x68;cp.l 0xf8200000 0x800000 0x80000;cp.l 0xf8400000 0xa00000 0x240000;bootm 0x800000'
STOCK_ARGS='console=ttyS0,115200 root=/dev/ram initrd=0xa00000,0x900000 ramdisk=34816'
WRITE=0
PATH=/bin:/sbin:/usr/bin:/usr/sbin
export PATH

. "$HERE/layout.conf" || exit 1

T=/tmp/feather.$$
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

# Reads must come from the device, not from memory
fresh() { $BB sync; $BB sync; echo 3 > /proc/sys/vm/drop_caches; }

disk_get() { # DISK START COUNT: sectors of the boot area to stdout
	$BB dd if="/dev/$1" bs=512 skip=$((AREA_LBA + $2)) count="$3" 2> /dev/null
}

file_md5() { $BB md5sum "$1" | $BB cut -d' ' -f1; }

# --- writing: the only two places ---------------------------------------------------------------
disk_put() { # DISK START COUNT FILE WHAT
	case $1 in sda | sdb) ;; *) die "disk_put: $1 is not an internal disk" ;; esac
	[ "$2" -ge 0 ] && [ "$3" -gt 0 ] && [ $(($2 + $3)) -le "$AREA_SECTORS" ] || die "disk_put: $2+$3 is outside the boot area"
	[ -b "/dev/$1" ] && [ -f "$4" ] || die "disk_put: /dev/$1 or $4 is missing"
	[ "$(bytes "$4")" -le $(($3 * 512)) ] || die "disk_put: $4 is larger than $3 sectors"
	if [ "$WRITE" != 1 ]; then
		say "would write  /dev/$1  sector $((AREA_LBA + $2)) to $((AREA_LBA + $2 + $3 - 1))  $5"
		return 0
	fi
	say "writing      /dev/$1  sector $((AREA_LBA + $2)) to $((AREA_LBA + $2 + $3 - 1))  $5"
	$BB dd if="$4" of="/dev/$1" bs=512 seek=$((AREA_LBA + $2)) count="$3" conv=notrunc 2> /dev/null || die "writing /dev/$1 failed"
}

flash_put() { # FILE WHAT
	flash_is_ours
	env_ok "$1" || die "flash_put: $1 is not a complete settings block with a good checksum"
	if [ "$WRITE" != 1 ]; then
		say "would write  $FLASH_DEV  (flash, $ENV_PART_BYTES bytes, md5 $(file_md5 "$1"))  $2"
		return 0
	fi
	say "writing      $FLASH_DEV  (flash, $ENV_PART_BYTES bytes, md5 $(file_md5 "$1"))  $2"
	$BB dd if="$1" of=/dev/mtdblock4 bs=262144 count=1 conv=notrunc 2> /dev/null
	fresh
}

# --- checks -------------------------------------------------------------------------------------
# mtd4 must be the U-Boot settings, and every other partition where we know it
flash_is_ours() {
	$BB cat > "$T/mtd" <<- 'END'
		dev:    size   erasesize  name
		mtd0: 00080000 00040000 "U-Boot"
		mtd1: 00200000 00040000 "Kernel"
		mtd2: 00900000 00040000 "RootFS1"
		mtd3: 00300000 00040000 "RootFS2"
		mtd4: 00040000 00040000 "U-Boot Config"
		mtd5: 00140000 00040000 "NAS Config"
	END
	[ "$($BB cat /proc/mtd)" = "$($BB cat "$T/mtd")" ] || die "/proc/mtd is not the table of a TS-219P+"
	[ "$($BB sed -n 6p /proc/mtd)" = "$FLASH_LINE" ] || die "mtd4 is not the U-Boot settings"
	[ -b $FLASH_DEV ] || die "$FLASH_DEV is missing"
}

env_ok() { # FILE: size and checksum of a settings block
	[ -f "$1" ] && [ "$(bytes "$1")" = "$ENV_PART_BYTES" ] || return 1
	set -- "$1" $($BB dd if="$1" bs=4 count=1 2> /dev/null | $BB hexdump -v -e '1/1 "%02x "')
	[ "$5$4$3$2" = "$($BB dd if="$1" bs=4 skip=1 count=$((ENV_BYTES / 4 - 1)) 2> /dev/null | crc32)" ]
}

env_vars() { # FILE: one variable per line
	$BB dd if="$1" bs=4 skip=1 count=$((ENV_BYTES / 4 - 1)) 2> /dev/null | $BB tr '\000' '\n' | $BB grep .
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

flag_get() { # DISK a|b: FN1+ FN1- FN2+ FN2- off damaged
	local at w
	[ "$2" = a ] && at=$FLAG_a || at=$FLAG_b
	disk_get "$1" "$at" 1 > "$T/sector"
	for w in $FLAG_WORDS off; do
		[ "$(file_md5 "$(flag_file "$w")")" = "$(file_md5 "$T/sector")" ] && { echo "$w"; return; }
	done
	echo damaged
}

flag_put() { # DISK a|b WORD, written and read back
	local at
	[ "$2" = a ] && at=$FLAG_a || at=$FLAG_b
	disk_put "$1" "$at" 1 "$(flag_file "$3")" "marker of image $2: $3"
	[ "$WRITE" = 1 ] || return 0
	fresh
	[ "$(flag_get "$1" "$2")" = "$3" ] || die "the marker on $1 did not stick. This disk may be failing"
}

show_markers() {
	local d
	for d in sda sdb; do
		case $(area_place $d) in
		missing) say "$d: no disk" ;;
		unknown) say "$d: unknown partitions, not touched" ;;
		*) if area_is_ours $d; then say "$d: image a $(flag_get $d a), image b $(flag_get $d b)"; else say "$d: no boot area yet"; fi ;;
		esac
	done
}

options() { # reads --write out of the arguments; the rest stays in ARGS
	ARGS=
	local a
	for a in "$@"; do
		case $a in
		--write) WRITE=1 ;;
		--dry-run) WRITE=0 ;;
		-*) die "unknown option $a" ;;
		*) ARGS="$ARGS $a" ;;
		esac
	done
	[ "$WRITE" = 1 ] || say "DRY RUN: nothing is written. Add --write to do it."
}
