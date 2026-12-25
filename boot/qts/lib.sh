# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=busybox disable=SC2034,SC2046 # variables for the scripts, words split on purpose
# Shared by the scripts that run on the NAS while QTS is up. Not a program of its own.
# Written for QTS's own tools: BusyBox 1.01 and bash 3.2 as /bin/sh. No printf, stat, cmp or head there,
# and its grep knows neither -x nor -F nor -E.
#
# Only flash_put writes to flash, only to mtd4, only a complete block with a good checksum, and it only
# prints what it would do unless WRITE=1. Writing to disks is in area.sh, with the same rules.

FLASH_DEV=/dev/mtdblock4
FLASH_LINE='mtd4: 00040000 00040000 "U-Boot Config"'
STOCK_CMD='uart1 0x68;cp.l 0xf8200000 0x800000 0x80000;cp.l 0xf8400000 0xa00000 0x240000;bootm 0x800000'
STOCK_ARGS='console=ttyS0,115200 root=/dev/ram initrd=0xa00000,0x900000 ramdisk=34816'

# shellcheck source=../common/area.sh
. "$HERE/area.sh" || exit 1
INTERNAL=$(bay_disks)

flash_get() { $BB dd if=$FLASH_DEV bs=$ENV_PART_BYTES count=1 2> /dev/null; } # the settings block to stdout

# --- writing: the only place that touches flash ---------------------------------------------------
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
	set -- $($BB ls -ln $FLASH_DEV)
	[ "$5 $6" = "31, 4" ] || die "$FLASH_DEV is not flash partition 4 (device $5 $6)"
}

env_ok() { # FILE: size and checksum of a settings block
	[ -f "$1" ] && [ "$(bytes "$1")" = "$ENV_PART_BYTES" ] || return 1
	set -- "$1" $($BB dd if="$1" bs=4 count=1 2> /dev/null | $BB hexdump -v -e '1/1 "%02x "')
	[ "$5$4$3$2" = "$($BB dd if="$1" bs=4 skip=1 count=$((ENV_BYTES / 4 - 1)) 2> /dev/null | crc32)" ]
}

env_vars() { # FILE: one variable per line
	$BB dd if="$1" bs=4 skip=1 count=$((ENV_BYTES / 4 - 1)) 2> /dev/null | $BB tr '\000' '\n' | $BB grep .
}

pause_disk() { # DISK: QTS at the next start, and after that the same versions as before. As "boot-ctl rescue"
	local s w bad=
	for s in a b keep; do
		w=$(flag_get "$1" $s)
		case $w in *+) (flag_put "$1" $s "${w%+}-") || bad=1 ;; esac # the next one all the same
	done
	[ -z "$bad" ]
}

env_is_ours() { # FILE BACKUP: is it the backup with a new bootcmd and our own fn_ variables, and nothing else? Sets WHY
	env_vars "$2" | $BB grep -v '^bootcmd=' > "$T/e1"
	env_vars "$1" | $BB grep -v '^bootcmd=' | $BB grep -v '^fn_' > "$T/e2"
	WHY="changes a setting that is not ours"
	[ "$(file_md5 "$T/e1")" = "$(file_md5 "$T/e2")" ] || return 1
	WHY="has an unexpected bootcmd"
	env_vars "$1" | has_line "bootcmd=run fn_boot" || return 1
	WHY="has no way back to QTS"
	env_vars "$1" | has_line "fn_stock=setenv bootargs $STOCK_ARGS;$STOCK_CMD" || return 1
	WHY=
}

# QTS makes its swap mirror md2 anew at every start: first with one disk (88 s after the start on this NAS),
# then it adds the other one and copies the first one's half over it (96 to 106 s). Our area is inside, so
# nobody may write before that is over. Before the copy starts, md2 looks healthy: "[1/1] [U]".
md2_quiet() {
	local d n=0 line
	[ "$($BB cut -d. -f1 /proc/uptime)" -ge 180 ] || return 1
	for d in $INTERNAL; do [ "$(area_place "$d")" != swap ] || n=$((n + 1)); done
	[ $n -gt 0 ] || return 0
	line=$($BB awk '/^md/ { swap = ($1 == "md2") } swap' /proc/mdstat)
	case $line in
	*resync* | *recovery* | *reshape* | *check*) return 1 ;;
	*'[2/2] [UU]'*) return 0 ;;
	esac
	# Without its other half there is nothing to copy. No md2 at all: QTS runs without its disks
	[ $n = 1 ] || [ -z "$line" ]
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
