#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=busybox
# Is this NAS exactly what the installer was made for? Only reads. Run on the NAS under QTS as admin.
#   sh preflight.sh mtd4.bin          mtd4.bin = your backup of the U-Boot settings
# Ends with "PREFLIGHT PASSED" and code 0, or lists every problem and ends with code 1.
case $0 in */*) HERE=${0%/*} ;; *) HERE=. ;; esac
HERE=$(cd "$HERE" && pwd)
. "$HERE/lib.sh"
BACKUP=$1
[ $# = 1 ] || die "usage: sh preflight.sh mtd4.bin"

bad=0
ok() { say "ok    $*"; }
no() { say "NO    $*"; bad=$((bad + 1)); }
want() { # TEXT GOT EXPECTED
	if [ "$2" = "$3" ]; then ok "$1: $2"; else no "$1: is \"$2\", expected \"$3\""; fi
}

# --- did the bundle arrive complete?
if [ -f "$HERE/MD5SUMS" ]; then
	while read -r sum f; do
		f=${f#\*}
		[ "$(file_md5 "$HERE/$f" 2> /dev/null)" = "$sum" ] || no "$f is damaged or missing, copy the bundle again"
	done < "$HERE/MD5SUMS"
	[ $bad = 0 ] && ok "all files of the bundle are intact"
else
	say "note  no MD5SUMS, the files were not checked"
fi

# --- the machine and QTS
want "user id" "$($BB id -u)" 0
want "kernel" "$($BB uname -r)" 3.4.6
$BB grep -q 88F6282 /proc/cpuinfo && ok "processor: 88F6282" || no "processor is not an 88F6282"
want "platform" "$($BB cat /etc/default_config/BOOT.conf 2> /dev/null)" TS-NASARM
m=$(/sbin/getcfg System Model 2> /dev/null)
case $m in TS-219*) ok "model: $m" ;; *) no "model is \"$m\"" ;; esac
v=$(/sbin/getcfg System Version 2> /dev/null)
case $v in 4.1.3*) ok "QTS: $v" ;; *) no "QTS is \"$v\", this was only checked for 4.1.3" ;; esac
tools=" $($BB 2>&1 | $BB tr ',\n\t' '   ') "
for t in dd md5sum gzip tail hexdump awk sed tr cut grep sync swapoff id uname; do
	case $tools in *" $t "*) ;; *) no "BusyBox has no $t" ;; esac
done
[ "$(echo -n 123456789 | crc32)" = cbf43926 ] && ok "checksum tool works" || no "the checksum tool gives a wrong result"

# --- flash
if (flash_is_ours) 2> "$T/why"; then ok "flash table is the one of a TS-219P+"; else no "$($BB cat "$T/why")"; fi
w=$($BB cat /sys/class/mtd/mtd4/flags 2> /dev/null)
case $w in 0x*[4-7c-f]??) ok "QTS may write mtd4 (flags $w)" ;; *) no "mtd4 looks write-protected (flags \"$w\")" ;; esac
flash_get > "$T/now"
if env_ok "$T/now"; then ok "U-Boot settings in flash have a good checksum"; else no "U-Boot settings in flash are damaged"; fi
if env_ok "$BACKUP"; then ok "backup file has a good checksum"; else no "backup file $BACKUP is missing or damaged"; fi
if env_is_ours "$T/now" "$BACKUP" 2> /dev/null; then
	ok "flash content = our settings, made from this backup"
else
	want "flash content = backup" "$(file_md5 "$T/now")" "$(file_md5 "$BACKUP" 2> /dev/null)"
	env_vars "$T/now" > "$T/vars"
	has_line "bootcmd=$STOCK_CMD" < "$T/vars" && ok "bootcmd is the stock one" || no "bootcmd is not the stock one"
fi
env_vars "$T/now" | has_line "bootargs=$STOCK_ARGS" && ok "bootargs are the stock ones" || no "bootargs are not the stock ones"

# QTS has a script that repairs bootcmd at every start. We rely on it looking only for cp.b and cp.l
f=/etc/init.d/check_bootcmd.sh
if [ ! -f $f ]; then
	ok "QTS has no check_bootcmd.sh"
elif [ -z "$($BB grep '"x$cmd" ==* ' $f | $BB grep -v 'xcp\.[bl]"')" ] && $BB grep -q '"x$cmd" ==* "xcp' $f; then
	ok "QTS's check_bootcmd.sh only reacts to cp.b and cp.l"
else
	no "QTS's check_bootcmd.sh is a version nobody has looked at yet"
fi

# --- disks
found=0
for d in $INTERNAL; do
	p=$(area_place $d)
	case $p in
	missing) say "      $d: no disk" ;;
	unknown) no "$d: partitions are neither QNAP's 1 TB layout nor ours" ;;
	swap | own)
		found=$((found + 1))
		s=$($BB cat /sys/block/$d/size)
		[ "$s" -gt $((AREA_LBA + AREA_SECTORS)) ] && ok "$d: place for the boot area ($p)" || no "$d is too small"
		n=$($BB dd if=/dev/$d bs=65536 skip=$((AREA_LBA / 128)) count=$((AREA_SECTORS / 128)) 2> /dev/null | $BB wc -c)
		[ "$((n))" = $((AREA_SECTORS * 512)) ] || no "$d: the boot area cannot be read completely"
		;;
	esac
done
[ $found -gt 0 ] || no "no usable disk"
md2_quiet && ok "the swap mirror (md2) is quiet" || no "QTS may still copy its swap mirror (md2), wait until 3 minutes after its start"
$BB awk '/resync|recovery|reshape|check/ { found = 1 } END { exit !found }' /proc/mdstat && say "note  another mirror is busy, writing will be slow"
u=$($BB awk '/md2/ { print $4 }' /proc/swaps)
free=$($BB awk '/^(MemFree|Cached):/ { n += $2 } END { print n + 0 }' /proc/meminfo)
if [ "${u:-0}" -lt $((free / 2)) ]; then ok "swap can be switched off (${u:-0} KB used, $free KB free)"; else no "too much swap in use (${u} KB), restart QTS first"; fi
x=$($BB grep -v '^Filename' /proc/swaps | $BB grep -v '^/dev/md2 ')
[ -z "$x" ] && ok "no other swap" || no "unknown swap: $x"

say ""
if [ $bad = 0 ]; then say "PREFLIGHT PASSED"; else say "PREFLIGHT FAILED: $bad problem(s). Nothing was changed."; exit 1; fi
