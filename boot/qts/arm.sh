#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# Decide what the next power-on does. Writes one sector per disk, never flash. Run on the NAS under QTS.
#   sh arm.sh show              which markers are set
#   sh arm.sh off   [--write]   always start QTS
#   sh arm.sh probe [--write]   start QTS once more, and let U-Boot change the markers while doing so
#   sh arm.sh result            after that start: which disks U-Boot has really read and written
#   sh arm.sh on    [--write]   try our image a once. Without a confirmation QTS comes back after that
#   sh arm.sh pause [--write]   for an installed featherNAS: QTS once more, then the same versions as before
#
# Why "probe" gives each disk a word of its own (port 1: FN1-, port 0: FN2-): at every start QTS copies one
# half of its swap partition over the other, our markers included. The digit still tells where a word came from.
case $0 in */*) HERE=${0%/*} ;; *) HERE=. ;; esac
HERE=$(cd "$HERE" && pwd)
. "$HERE/lib.sh"
fresh # the copy of md2 goes past the cache of the disks
[ "$1" = show ] && { show_markers; exit 0; }
if [ "$1" = result ]; then
	md2_quiet || die "QTS may still copy its swap mirror (md2), wait until 3 minutes after its start"
	seen=
	for d in $INTERNAL; do
		case $(area_place $d) in swap | own) area_is_ours $d || continue ;; *) continue ;; esac
		w=$(flag_get $d a)
		case "$seen" in *" $w "*) continue ;; esac
		seen="$seen $w "
		case $w in FN1?) p=1 ;; FN2?) p=0 ;; *) say "$d: marker $w, this is not the result of a probe"; continue ;; esac
		case $w in
		*+) say "port $p: U-Boot reads and writes this disk" ;;
		*-) say "port $p: U-Boot did not use this disk" ;;
		esac
	done
	case "$seen" in *FN1*FN2* | *FN2*FN1*) ;; *) say "the other port: not known, QTS has copied over its marker" ;; esac
	exit 0
fi
options "$@"
set -- $ARGS
[ $# = 1 ] || die "usage: sh arm.sh show|off|probe|result|on|pause [--write]"
set -- "$1" $FLAG_WORDS
what=$1
case $1 in off) w=off ;; probe | pause) w= ;; on) w=$2 ;; *) die "what is \"$1\"?" ;; esac
one=$3 two=$5
md2_quiet || die "QTS may still copy its swap mirror (md2), wait until 3 minutes after its start"

# A disk that refuses must not keep the other one from being switched
set_disk() {
	[ $what != pause ] || { pause_disk $1; return; }
	flag_put $1 keep off # nobody has confirmed anything on this NAS yet
	flag_put $1 b off
	if [ -n "$w" ]; then
		flag_put $1 a "$w"
	else
		case $(bays | $BB sed -n "s/ $1\$//p") in 0) flag_put $1 a "$two" ;; *) flag_put $1 a "$one" ;; esac
	fi
}
n=0 bad='' kept=''
for d in $INTERNAL; do
	case $(area_place $d) in swap | own) area_is_ours $d || continue ;; *) continue ;; esac
	case $(flag_get $d keep) in FNK?) kept=1 ;; esac
	if (set_disk $d); then n=$((n + 1)); else bad="$bad $d"; fi
done
[ -n "$n$bad" ] && [ "$n$bad" != 0 ] || die "no disk with our boot area"
say "done on $n disk(s)"
[ "$WRITE" != 1 ] || show_markers
[ $what != pause ] || [ -n "$kept" ] || say "note: the version on the disks does not know the marker \"keep\" yet. Update featherNAS before you write newer settings"
[ -z "$bad" ] || die "could not be switched:$bad. That disk may be failing"
