#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Put our image into the boot area of the disks. Run on the NAS under QTS as admin.
#   sh write-boot-area.sh IMAGE mtd4.bin            shows what would be written
#   sh write-boot-area.sh IMAGE mtd4.bin --write    does it
# Does not touch flash, QTS, or any file on the disks. Afterwards nothing starts from it yet: the
# markers are off. Swap stays off until the next restart of QTS. Can be repeated after a power cut.
case $0 in */*) HERE=${0%/*} ;; *) HERE=. ;; esac
HERE=$(cd "$HERE" && pwd)
. "$HERE/lib.sh"
options "$@"
set -- $ARGS
[ $# = 2 ] || die "usage: sh write-boot-area.sh IMAGE mtd4.bin [--write]"
IMAGE=$1

image_ok "$IMAGE" || die "$IMAGE: $WHY"
say "image: $IMAGE, $IMG_SECTORS sectors, md5 $(file_md5 "$IMAGE"), checksums good"

# On the second run the settings in flash may already be ours, then only the disk part has to fit
flash_get > "$T/now"
if env_vars "$T/now" | $BB grep -q '^fn_boot='; then
	say "U-Boot settings are already ours, skipping the preflight for them"
else
	sh "$HERE/preflight.sh" "$2" > "$T/pre" || { $BB cat "$T/pre"; die "preflight failed"; }
	say "preflight passed"
fi

md2_quiet || die "QTS may still copy its swap mirror (md2), wait until 3 minutes after its start"

DISKS=
for d in $INTERNAL; do
	case $(area_place $d) in swap | own) DISKS="$DISKS $d" ;; esac
done
[ -n "$DISKS" ] || die "no usable disk"

if $BB grep -q '^/dev/md2 ' /proc/swaps; then
	if [ "$WRITE" = 1 ]; then
		say "switching off QTS swap (md2)"
		$BB swapoff /dev/md2 || die "cannot switch off swap"
		$BB grep -q '^/dev/md2 ' /proc/swaps && die "swap is still on"
	else
		say "would switch off QTS swap (md2)"
	fi
fi

$BB dd if=/dev/zero of="$T/zero" bs=512 count=$SLOT_a 2> /dev/null
{ echo "$AREA_MAGIC"; } > "$T/headtext"
{ echo "confirmed=0"; echo "fails=0"; } > "$T/info"
$BB dd if=/dev/zero of="$T/head1" bs=512 count=1 2> /dev/null && $BB dd if="$T/headtext" of="$T/head1" conv=notrunc 2> /dev/null
$BB dd if=/dev/zero of="$T/info1" bs=512 count=1 2> /dev/null && $BB dd if="$T/info" of="$T/info1" conv=notrunc 2> /dev/null

# An older version in b keeps "boot-ctl spare" from storing its second copy there. So b is emptied in the end, but only if every
# disk says that a was the last one that worked. In doubt b stays, also when this runs again after a power cut
CLEAR= KEEP=
for d in $DISKS; do
	area_is_ours $d || continue
	case "$(flag_get $d a) $(flag_get $d b) $(disk_get $d $INFO_a 1 | $BB tr '\000\n' '  ')" in
	FN1?" off confirmed=1 fails=0 "* | FN1?" FN2"?" confirmed=1 fails=0 "*) CLEAR="$CLEAR $d" ;;
	*) KEEP=1 ;;
	esac
done
if [ -n "$KEEP" ]; then
	CLEAR=
	for d in $DISKS; do
		[ "$(disk_get $d $SLOT_b 1 | $BB dd bs=4 count=1 2> /dev/null | hex)" != 27051956 ] || { say "image b stays, it may be the last one that has worked"; break; }
	done
fi
clear_b() { for d in $CLEAR; do disk_put $d $SLOT_b 1 "$(flag_file off)" "zeros: image b is gone"; done; }

for d in $DISKS; do
	if area_is_ours $d; then
		# keep saved settings, but make sure nothing can start while the image is being replaced
		flag_put $d a off
		flag_put $d b off
		flag_put $d keep off
	else
		disk_put $d 0 $SLOT_a "$T/zero" "zeros: clears markers and settings"
	fi
	disk_put $d $SLOT_a "$IMG_SECTORS" "$IMAGE" "image a"
	disk_put $d $INFO_a 1 "$T/info1" "note: image a is not confirmed yet"
	disk_put $d $INFO_b 1 "$T/info1" "note: image b is not confirmed yet"
	disk_put $d $HEAD 1 "$T/head1" "name of the area"
done
[ "$WRITE" = 1 ] || { clear_b; say "DRY RUN finished"; exit 0; }

fresh
want=$(file_md5 "$IMAGE")
for d in $DISKS; do
	[ "$(disk_get $d $SLOT_a "$IMG_SECTORS" | md5)" = "$want" ] || die "$d: the image reads back differently. Do NOT go on"
	area_is_ours $d || die "$d: the name of the area did not stick. Do NOT go on"
	[ "$(flag_get $d a) $(flag_get $d b) $(flag_get $d keep)" = "off off off" ] || die "$d: the markers are not off. Do NOT go on"
done
clear_b
fresh
for d in $CLEAR; do
	[ "$(disk_get $d $SLOT_b 1 | md5)" = "$(file_md5 "$(flag_file off)")" ] || die "$d: image b is still there. Do NOT go on"
done
say "BOOT AREA VERIFIED on:$DISKS"
