#!/bin/sh
# Decide what the next power-on does. Writes one sector per disk, never flash. Run on the NAS under QTS.
#   sh arm.sh show              which markers are set
#   sh arm.sh off   [--write]   always start QTS
#   sh arm.sh probe [--write]   start QTS once more, and let U-Boot turn the marker into "on" while doing so.
#                               Afterwards "show" tells which disks U-Boot can really read and write.
#   sh arm.sh on    [--write]   try our image a once. Without a confirmation QTS comes back after that
case $0 in */*) HERE=${0%/*} ;; *) HERE=. ;; esac
HERE=$(cd "$HERE" && pwd)
. "$HERE/lib.sh"
[ "$1" = show ] && { show_markers; exit 0; }
options "$@"
set -- $ARGS
[ $# = 1 ] || die "usage: sh arm.sh show|off|probe|on [--write]"
set -- "$1" $FLAG_WORDS
case $1 in off) w=off ;; probe) w=$3 ;; on) w=$2 ;; *) die "what is \"$1\"?" ;; esac

n=0
for d in sda sdb; do
	case $(area_place $d) in swap | own) area_is_ours $d || continue ;; *) continue ;; esac
	flag_put $d b off
	flag_put $d a "$w"
	n=$((n + 1))
done
[ $n -gt 0 ] || die "no disk with our boot area"
say "done on $n disk(s)"
[ "$WRITE" != 1 ] || show_markers
