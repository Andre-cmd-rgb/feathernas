#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# The one flash write: replace the U-Boot settings (mtd4). Run on the NAS under QTS as admin.
#   sh write-uboot-env.sh NEW mtd4.bin            checks everything and shows what would be written
#   sh write-uboot-env.sh NEW mtd4.bin --write    does it
# NEW comes from boot/pc/mkenv.py, mtd4.bin is the backup it was made from. Keep both on the PC as well.
# Refuses unless flash holds exactly the backup, or another version of our settings that was made from it. Reads back, and puts back
# what was there if anything differs.
# A power cut during the write is safe: U-Boot then finds a bad checksum and starts QTS by itself. After
# that, uninstall.sh puts the backup back, and this script can run again.
case $0 in */*) HERE=${0%/*} ;; *) HERE=. ;; esac
HERE=$(cd "$HERE" && pwd)
. "$HERE/lib.sh"
options "$@"
set -- $ARGS
[ $# = 2 ] || die "usage: sh write-uboot-env.sh NEW mtd4.bin [--write]"
NEW=$1 OLD=$2

now() { flash_get | md5; }
new_md5=$(file_md5 "$NEW") old_md5=$(file_md5 "$OLD")

flash_is_ours
env_ok "$OLD" || die "the backup $OLD is damaged"
env_ok "$NEW" || die "$NEW is damaged"
[ "$new_md5" != "$old_md5" ] || die "both files are the same"
fresh
if [ "$(now)" = "$new_md5" ]; then
	say "The new settings are already in flash. Nothing to do."
	exit 0
fi

flash_get > "$T/now"
env_ok "$T/now" || die "flash holds a damaged block, probably a write that was cut off. Put the backup back first:
  sh uninstall.sh $OLD $NEW --write"

sh "$HERE/preflight.sh" "$OLD" > "$T/pre" || { $BB cat "$T/pre"; die "preflight failed"; }
# If the write goes wrong, what is there now comes back
now_md5=$(file_md5 "$T/now")
if [ "$now_md5" = "$old_md5" ]; then say "preflight passed, flash holds exactly the backup"
else say "preflight passed, flash holds our settings, another version of them"; fi

env_is_ours "$NEW" "$OLD" || die "$NEW $WHY"
say "new settings: every stock variable unchanged, way back to QTS present"

# The first start with new settings must end in QTS, so no image may be armed yet
# On a NAS where a version of ours was confirmed (marker "keep"), "probe" would switch off the second one. The flash alone does not
# tell: it may hold the backup again, while the disks were out
n=0 how=probe
[ "$now_md5" = "$old_md5" ] || how=pause
for d in $INTERNAL; do
	case $(area_place $d) in swap | own) case $(flag_get $d keep) in FNK?) how=pause ;; esac ;; esac
done
for d in $INTERNAL; do
	case $(area_place $d) in swap | own) area_is_ours $d || continue ;; *) continue ;; esac
	n=$((n + 1))
	case "$(flag_get $d a) $(flag_get $d b) $(flag_get $d keep)" in
	*+*) die "$d: an image is armed. Run \"sh arm.sh $how --write\" first" ;;
	*damaged*) die "$d: a marker is damaged" ;;
	esac
done
[ $n -gt 0 ] || die "no boot area on any disk. Run write-boot-area.sh first"

flash_put "$NEW" "new U-Boot settings"
[ "$WRITE" = 1 ] || { say "DRY RUN finished"; exit 0; }

if [ "$(now)" = "$new_md5" ] && flash_get > "$T/back" && env_ok "$T/back"; then
	say "FLASH VERIFIED. The backup is $OLD (md5 $old_md5), keep it."
	exit 0
fi

say "The flash reads back differently. Putting back what was there."
for i in 1 2 3; do
	flash_put "$T/now" "what was there, try $i"
	if [ "$(now)" = "$now_md5" ]; then
		say "ROLLED BACK: the flash is as it was before."
		exit 2
	fi
done
say "ROLLBACK FAILED. The NAS still runs, and with a damaged block U-Boot starts QTS by itself."
say "Do not repeat this by hand. Keep the output and ask first."
exit 3
