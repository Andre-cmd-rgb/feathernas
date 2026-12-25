#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Back to a plain QNAP: markers off, then the backup of the U-Boot settings back into flash.
#   sh uninstall.sh mtd4.bin NEW            shows what would be written
#   sh uninstall.sh mtd4.bin NEW --write    does it
# mtd4.bin is the backup, NEW the block that was installed. Run on the NAS under QTS as admin, also in
# QTS's rescue mode without its disks. Refuses if flash holds neither of the two. Can be repeated.
# The boot area on the disks stays, it is harmless: QTS uses that place as swap again.
case $0 in */*) HERE=${0%/*} ;; *) HERE=. ;; esac
HERE=$(cd "$HERE" && pwd)
. "$HERE/lib.sh"
options "$@"
set -- $ARGS
[ $# = 2 ] || die "usage: sh uninstall.sh mtd4.bin NEW [--write]"
OLD=$1 NEW=$2

now() { flash_get | md5; }
flash_is_ours
env_ok "$OLD" || die "the backup $OLD is damaged"
env_vars "$OLD" | has_line "bootcmd=$STOCK_CMD" || die "$OLD is not a stock block"
old_md5=$(file_md5 "$OLD")
fresh
flash_get > "$T/now"
case $(now) in
"$old_md5") say "flash already holds the backup" ; done=1 ;;
"$(file_md5 "$NEW")") done=0 ;;
*)
	# A block with a bad checksum is what a power cut during a write leaves behind
	if ! env_ok "$T/now"; then
		say "flash holds a damaged block"
	elif env_vars "$T/now" | $BB grep -q '^fn_boot='; then
		say "flash holds our settings, but something has changed them since:"
		env_vars "$NEW" > "$T/a"
		env_vars "$T/now" | while read -r line; do has_line "$line" < "$T/a" || say "  $line"; done
	else
		die "flash holds settings that are neither the backup nor ours. Nothing was changed"
	fi
	done=0
	;;
esac

for d in $INTERNAL; do
	case $(area_place $d) in swap | own) area_is_ours $d || continue ;; *) continue ;; esac
	# With the stock settings the markers do not matter, so a failing disk must not stop this. An installed featherNAS keeps its
	# choice: whoever writes new settings after this has it again
	case $(flag_get $d keep) in FNK?) (pause_disk $d) || say "WARNING: $d could not be switched"; continue ;; esac
	(flag_put $d a off) || say "WARNING: $d could not be switched off"
	(flag_put $d b off) || say "WARNING: $d could not be switched off"
done
[ $done = 0 ] || { say "UNINSTALLED"; exit 0; }

flash_put "$OLD" "backup of the QNAP settings"
[ "$WRITE" = 1 ] || { say "DRY RUN finished"; exit 0; }
[ "$(now)" = "$old_md5" ] || flash_put "$OLD" "backup, second try"
[ "$(now)" = "$old_md5" ] || die "the flash reads back differently. U-Boot starts QTS anyway. Keep this output"
say "FLASH VERIFIED"
say "UNINSTALLED"
