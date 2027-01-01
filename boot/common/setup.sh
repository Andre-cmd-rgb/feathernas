# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=busybox disable=SC2034,SC2046 # variables for the reader of this file, words split on purpose
# The installation in the flash memory and the way back, for flash-ctl. Needs area.sh and flash.sh.
#
# One step for each call, and only with --write. Which step is next is read from the chip, so it goes on after a power cut. In
# "setup" of $KEPT there is only what the chip cannot say: the last step, and in which run of the system it was done.
#   save   the whole flash memory goes to both disks                                          QTS can still start
#   test   one block that nobody uses is written with its own content: can this kernel do it?       "
#   env    U-Boot's settings for two copies. They change nothing as long as nothing of ours is there    "
#   copy2  the end of the flash, then copy 2. From here on QTS cannot start
#   wrong  copy 1 with one wrong byte: U-Boot has to notice it and start copy 2
#   right  the wrong block again, and one trial of copy 1
# After that "installed" is there. If a disk has to start the NAS one day because both copies are damaged, there is one step more:
#   repair copy 2 again, from the disk. The start after that writes copy 1 by itself
ENV="U-Boot Config"
BOOT=$($BB cat /proc/sys/kernel/random/boot_id 2> /dev/null)
QTS_ARGS="console=ttyS0,115200 root=/dev/ram initrd=0xa00000,0x900000 ramdisk=34816"

# --- what U-Boot reads ---
env_make() { # OLD NEW: as pc/mkflash.py does it. Nothing but bootcmd, autostart and our own names may ever change: with a wrong
	# value and a right checksum U-Boot can crash before it looks at the reset button
	local n sum
	env_text "$1" > "$T/vars" || { WHY="its checksum is wrong"; return 1; }
	WHY="these are not the settings that our installation has made for a TS-219P+"
	has_line "bootcmd=run fn_boot" < "$T/vars" && has_line "bootargs=$QTS_ARGS" < "$T/vars" && has_line "MALLOC_len=1" < "$T/vars" || return 1
	{ $BB grep -v '^fn_\|^fg_\|^autostart=' "$T/vars"; $BB cat "$HERE/uboot-flash.txt"; } | $BB tr '\n' '\000' > "$T/new"
	n=$(bytes "$T/new")
	WHY="$n bytes of settings are too many"
	# U-Boot keeps what the settings set while they run in the same 4092 bytes. That is 173 bytes, see tests/test_flash.py
	[ "$n" -gt 2000 ] && [ "$n" -lt 3800 ] || return 1
	{ $BB cat "$T/new"; $BB dd if=/dev/zero bs="$ENV_BYTES" count=1 2> /dev/null; } | $BB dd of="$T/body" bs=$((ENV_BYTES - 4)) count=1 iflag=fullblock 2> /dev/null
	sum=$(crc32 < "$T/body" | $BB sed 's/\(..\)\(..\)\(..\)\(..\)/\\x\4\\x\3\\x\2\\x\1/')
	# shellcheck disable=SC2059 # the four bytes are the format
	{ printf "$sum"; $BB cat "$T/body"; $BB dd if=/dev/zero bs=$((FLASH_BLOCK - ENV_BYTES)) count=1 2> /dev/null | $BB tr '\000' '\377'; } > "$2"
	WHY="the new block is not right"
	[ "$(bytes "$2")" = "$FLASH_BLOCK" ] && env_text "$2" > "$T/again" && [ "$($BB tr '\000' '\n' < "$T/new" | md5)" = "$(file_md5 "$T/again")" ] || return 1
	WHY=
}
env_two() { # are the settings for two copies there, as this version makes them?
	flash_get "$ENV" 0 1 > "$T/env"
	env_make "$T/env" "$T/env.new" && [ "$(file_md5 "$T/env")" = "$(file_md5 "$T/env.new")" ]
}

# The header of the boot ROM: 32 bytes with a sum of their own, then U-Boot, whose last word is the sum of all words before. As the ROM checks it
uboot_ok() {
	local size from
	set -- $($BB dd if="/dev/mtd$(mtd U-Boot)" bs=32 count=1 2> /dev/null | $BB hexdump -v -e '1/1 "%u "')
	[ $# = 32 ] && [ "$1" = 90 ] || return 1
	size=$(($5 + $6 * 256 + $7 * 65536 + $8 * 16777216)) from=$((${13} + ${14} * 256 + ${15} * 65536 + ${16} * 16777216))
	[ "$(echo "$*" | $BB awk '{ for (i = 1; i < 32; i++) s += $i; print s % 256 }')" = "${32}" ] || return 1
	[ $((from % 512 + size % 4)) = 0 ] && [ "$size" -gt 100000 ] && [ $((from + size)) -le 524288 ] || return 1
	$BB dd if="/dev/mtd$(mtd U-Boot)" bs=512 skip=$((from / 512)) 2> /dev/null | $BB head -c "$size" | $BB hexdump -v -e '1/4 "%u\n"' |
		$BB awk 'NR > 1 { s += last; if (s >= 4294967296) s -= 4294967296 } { last = $1 } END { exit !(NR > 1 && s == last) }'
}

chip_ok() { # is it the chip that all of this is made for, with the places of layout.conf?
	local p id
	set -- U-Boot 524288 "$ENV" 262144 "NAS Config" 1310720 copy1 "$FLASH_COPY_BYTES" copy2 "$FLASH_COPY_BYTES" settings $((2 * FLASH_BLOCK)) choice "$FLASH_BLOCK" head "$FLASH_BLOCK"
	while [ $# -gt 0 ]; do
		p=/sys/class/mtd/mtd$(mtd "$1")
		[ "$($BB cat "$p/size" 2> /dev/null) $($BB cat "$p/erasesize" 2> /dev/null)" = "$2 $FLASH_BLOCK" ] || { WHY="there is no place \"$1\" with $2 bytes"; return 1; }
		shift 2
	done
	id=$($BB cat "/sys/class/mtd/mtd$(mtd copy1)"/device/spi-nor/jedec_id 2> /dev/null)
	WHY="it is not an M25P128: $id"
	case $id in '' | 202018*) WHY=; return 0 ;; esac
	return 1
}
chip_read() { # all of it, in the order of its places
	local p
	for p in U-Boot "$ENV" "NAS Config" copy1 copy2 settings choice head; do $BB dd if="/dev/mtd$(mtd "$p")" bs="$FLASH_BLOCK" 2> /dev/null; done
}

# --- may we? ---
asked() { # TEXT, after a command: ok or not
	if [ $? = 0 ]; then echo "ok    $1"; else echo "NO    $1${WHY:+: $WHY}"; REFUSED=1; fi
	WHY=
}
version_here() { # the running version, checked: $T/img, and its id in ME
	if [ -n "$FROM_FLASH" ]; then own_copy && $BB cp "$T/copy$RUN" "$T/img"; else $BB sh "$HERE/boot-ctl" image "$T/img"; fi || return 1
	ME=$($BB dd if="$T/img" bs=64 count=1 2> /dev/null | md5)
	# In the flash memory a version is known by its name, see own_copy. Under another one no start from there would ever be confirmed
	[ "$($BB dd if="$T/img" bs=32 skip=1 count=1 2> /dev/null | $BB tr -cd 'a-zA-Z0-9.-')" = "feathernas-$VERSION" ] || { ME= WHY="the name \"$VERSION\" is longer than 20 characters, or has others than letters, digits, dots and lines"; return 1; }
}
proven() { # three days without a restart by itself. Noted at the first step, because the steps themselves need restarts
	case $($BB cat /run/feather/last-end 2> /dev/null) in crash | hang | disks) [ "$($BB cut -d. -f1 /proc/uptime)" -ge 259200 ]; return ;; esac
	[ "$(kept proven)" = "$ME" ] || [ "$($BB cut -d. -f1 /proc/uptime)" -ge 259200 ]
}
disks_armed() { # HOW-MANY: this many disks can start this very version
	[ "$($BB sh "$HERE/boot-ctl" armed 2> /dev/null | $BB grep -c " $ME\$")" -ge "$1" ]
}
quiet() { # the light may be red only because this system has not been started from the flash memory
	[ -e /run/feather/healthy ] && [ -z "$($BB ls /run/feather/alerts 2> /dev/null | $BB grep -vx -e flash -e one-copy)" ]
}
check() {
	REFUSED= WHY= STEP=unknown
	chip_ok; asked "the flash memory is the one that we know"
	[ -z "$REFUSED" ] || return 1 # nothing below makes sense then
	uboot_ok; asked "U-Boot's checksum is right"
	# Else a start from there without disks would look like a new NAS
	$BB grep -q FLASH_MAGIC "$HERE/settings" 2> /dev/null; asked "this version can keep its settings in the flash memory"
	flash_get "$ENV" 0 1 > "$T/env"
	env_make "$T/env" "$T/env.new"; asked "U-Boot's settings are ours"
	version_here; asked "the running version is complete"
	[ -n "$ME" ] && [ "$(bytes "$T/img")" -le "$FLASH_COPY_BYTES" ]; asked "it fits into the flash memory twice"
	if flash_ours && [ -z "$FROM_FLASH" ]; then # a disk had to start. Every day like this is worse, and maybe there is only one disk left
		[ -n "$ME" ] && disks_armed 1; asked "a disk can start this version"
	else
		[ -n "$ME" ] && disks_armed 2; asked "both disks can start this version"
		[ -n "$ME" ] && proven; asked "it has run for 3 days without a restart by itself"
	fi
	quiet; asked "the page has no warning, and this start is confirmed"
	step
	[ -z "$REFUSED" ]
}

# --- the steps ---
step() { # sets STEP, and SAYS for the person
	local last at
	last=$(kept setup)
	at=${last#* } last=${last%% *}
	STEP= SAYS=
	if ! flash_ours; then
		$BB sh "$HERE/boot-ctl" saved list > "$T/where" 2> /dev/null
		if [ "$($BB grep -vc ' other$' "$T/where")" -lt 2 ]; then STEP=save SAYS="save the flash memory on both disks"
		elif env_two; then
			if [ "$last:$at" = "env:$BOOT" ]; then SAYS="Restart now. It has to start as before. Then let it run for some days, and call this again."
			else STEP=copy2 SAYS="write our settings and copy 2. FROM HERE ON QNAP'S SYSTEM CANNOT START"; fi
		elif [ "$last" = test ]; then STEP=env SAYS="write U-Boot's settings for two copies"
		else STEP=test SAYS="write one block that nobody uses with its own content"; fi
	elif [ -z "$FROM_FLASH" ] && { [ -n "$(kept installed)" ] || [ -z "$last" ]; }; then # no "last": the settings were forgotten or lost since
		if [ "$last:$at" = "repair:$BOOT" ] && [ "$(copy_state 2)" = good ]; then SAYS="Restart now. It has to start from the flash memory, copy 2. Ten minutes later copy 1 is written again by itself."
		elif [ "$(copy_state 1) $(copy_state 2)" = "good good" ]; then SAYS="Both copies are complete, but they did not start. Restart once. If a disk starts again, ask for help."
		else STEP=repair SAYS="write copy 2 again, from the disk"; fi
	elif [ -z "$FROM_FLASH" ]; then
		if [ "$(copy_state 2)" != good ]; then STEP=copy2 SAYS="write copy 2 again, it is not complete"
		elif [ "$last:$at" = "copy2:$BOOT" ]; then SAYS="Restart now. It has to start from the flash memory, copy 2."
		else STEP=copy2 SAYS="write copy 2 again: U-Boot did not start it, or it did not get well. Find out why first"; fi
	elif [ "$RUN" = 2 ]; then
		case $last in
		wrong) if [ "$at" = "$BOOT" ]; then SAYS="Restart now. Copy 1 has a wrong byte, so copy 2 has to start by itself."
			else STEP=right SAYS="write copy 1 right. The next start tries it"; fi ;;
		right) if [ "$at" = "$BOOT" ]; then SAYS="Restart now. It has to start from copy 1."
			else STEP=right SAYS="write copy 1 right again: it did not start, or did not get well. Find out why first"; fi ;;
		copy2) STEP=wrong SAYS="write copy 1 with one wrong byte on purpose. The next start has to notice it" ;;
		repair) SAYS="Copy 2 runs. Copy 1 is written again by itself, ten minutes after the start." ;;
		*) if [ "$(copy_state 1)" = good ]; then SAYS="Complete: copy 2 is the running one."
			else SAYS="Copy 2 runs, but copy 1 is not complete. It is written again by itself, ten minutes after the start."; fi ;;
		esac
	else SAYS="Complete. Now switch the NAS off, take the disks out, and see that it starts without them."; fi
	if [ -n "$STEP" ]; then echo "next: $SAYS ($STEP)"; else echo "$SAYS"; fi
	! last_exit || farewell
	if [ "$STEP" = save ]; then strangers; fi
	if [ "$STEP" = save ] || last_exit; then doubts; fi
}
strangers() {
	local d
	for d in $($BB sed -n 's/ other$//p' "$T/where"); do
		echo "
READ THIS FIRST. The saved flash memory of ANOTHER NAS lies on the disk $d. This step replaces it with the one of this NAS.
It may be the only way back to QNAP's system for that other NAS. If you still need it, take it to your PC first. On the PC:
ssh root@ADDRESS-OF-THIS-NAS $HERE/boot-ctl saved from $d > other-nas-$d.bin"
	done
}
doubts() { # for step and back
	$BB grep -q ' own$' "$T/where" || ! $BB grep -q ' unknown$' "$T/where" || echo "
READ THIS FIRST. Nobody can tell whether the saved flash memory on this disk is from this NAS: $($BB sed -n 's/ unknown$//p' "$T/where" | $BB tr '\n' ' ')
U-Boot's settings in this NAS have no address of the network port, and QNAP's settings are not the same any more. It counts as the one of
this NAS. If the disk was in another NAS before, that is wrong, and only the backup on your PC brings QNAP's system back."
}
last_exit() { [ "$STEP" = copy2 ] && ! flash_ours; } # is it the step that takes QNAP's system away?
farewell() {
	echo "
READ THIS FIRST. This step takes QNAP's system away.
- It only comes back with the copy of the flash memory from before: with \"flash-ctl back\" as long as featherNAS runs, or with the
  reset button, a PC, and the backup on that PC.
- featherNAS then lies in the flash memory twice, and on both disks. Any one of these is enough to start.
- If BOTH copies in the flash memory are damaged AND NO DISK with featherNAS is in the NAS, NOTHING STARTS ANY MORE. Not
  featherNAS and not QNAP's system. Your files are still on the disks. Then only the reset button helps, and nobody has tried
  it on a TS-219P+ yet. So keep the disks in the NAS, and keep the backup on your PC.
- Taking the disks out does not bring QNAP's system back any more.
If you want that: flash-ctl install --write --qnap-ends"
}
did() { keep setup "$1 $BOOT"; store; }

install() { # [--qnap-ends]
	check || [ -z "$STEP" ] || die "nothing was written"
	[ -n "$STEP" ] || return 0
	if last_exit; then
		[ "$WRITE" != 1 ] || [ "$1" = --qnap-ends ] || die "nothing was written. This step needs one word more, see above"
		[ "$WRITE" = 1 ] || { echo "Nothing was written."; return 0; }
	else
		[ -z "$1" ] || die "nothing was written. \"$1\" is only for the step that takes QNAP's system away"
		[ "$WRITE" = 1 ] || { echo "Nothing was written. This step: flash-ctl install --write"; return 0; }
	fi
	keep proven "$ME"
	SETUP=1
	"step_$STEP" || die "this step has failed ($STEP). Do not switch the NAS off, and find out why"
	step
}
step_save() {
	local p
	[ -z "$FROM_FLASH" ] || return 1
	$BB rm -f "$T/img" # 16 MB come now, and /run has 64 for everybody
	# A disk may have it already. After "env" only that one is from before. Until then the chip is surer than one that may be from another NAS
	p=$($BB sh "$HERE/boot-ctl" saved get "$T/chip" 2> /dev/null)
	if [ "${p#* }" = own ]; then :
	elif ! env_two; then
		chip_read > "$T/chip"
		[ "$(bytes "$T/chip")" = $((SAVED_SECTORS * 512)) ] && chip_read | $BB cmp -s - "$T/chip" || { echo "the flash memory reads differently each time" >&2; return 1; }
	elif [ -z "$p" ]; then
		echo "this is not the flash memory of before any more" >&2
		return 1
	fi
	$BB sh "$HERE/boot-ctl" saved put "$T/chip"
}
step_test() { # the last 256 KB of QNAP's kernel partition: behind the end of the kernel, where only the rest of an older one is
	local at
	flash_get copy1 7 1 > "$T/same"
	flash_get copy1 7 1 | $BB cmp -s - "$T/same" || return 1
	at=$($BB cut -d. -f1 /proc/uptime)
	flash_put copy1 7 "$T/same" "the same content as before" || return 1
	echo "written and read back in $(($($BB cut -d. -f1 /proc/uptime) - at)) s. A whole copy has about 23 such blocks"
	did "test"
}
step_env() {
	flash_get "$ENV" 0 1 > "$T/env"
	env_make "$T/env" "$T/env.new" || return 1
	did env
	flash_put "$ENV" 0 "$T/env.new" "U-Boot's settings for two copies" && return
	echo "U-Boot's settings read back differently. The old ones are written again" >&2
	flash_put "$ENV" 0 "$T/env" "U-Boot's settings of before" && echo "they are back" >&2
	return 1
}
# After the head was written or taken away: a "save" that began before that still works with the old list of places. The next one has the new list
saves_ended() {
	[ ! -e /run/feather/settings.lock ] || $BB flock /run/feather/settings.lock $BB true
}
step_copy2() {
	: > "$T/none"
	did copy2
	if ! flash_ours; then
		flash_put settings 0 "$T/none" "place for our settings" && flash_put settings 1 "$T/none" "place for our settings" && flash_put choice 0 "$T/none" "copy 1 is the first choice" || return 1
		echo "$FLASH_MAGIC" > "$T/magic"
		flash_put head 0 "$T/magic" "our system is installed here" && flash_ours || return 1
	fi
	# Without them the first start would look for its settings on the disks only
	saves_ended
	$BB rm -f /run/feather/settings.sum
	"$HERE/settings" save || return 1
	# They are in one of the two blocks. Which one is next depends on their number
	{ flash_get settings 0 1; echo; flash_get settings 1 1; } | $BB grep -q '^FEATHER1 [0-9]' || { echo "our settings are not in the flash memory" >&2; return 1; }
	copy_write 2 "$T/img" && [ "$(copy_state 2)" = good ]
}
step_repair() {
	# Before the first write: after a power cut right behind the last one, copy 2 starts, and has to know that copy 1 is its business
	keep repaired "" # or it does not write copy 1 if that was done for this version before
	keep installed yes # not there any more if the settings were lost
	did repair
	copy_write 2 "$T/img" && [ "$(copy_state 2)" = good ]
}
step_wrong() {
	own_copy && was_well "$ME" || return 1
	copy_write 1 "$T/img" wrong && [ "$(copy_state 1)" = damaged ] || return 1
	choose 1 && did wrong
}
step_right() {
	# Only what is wrong, normally one block
	local i=$((($(bytes "$T/img") - 1) / FLASH_BLOCK))
	while [ $i -ge 0 ]; do
		{ $BB dd if="$T/img" bs="$FLASH_BLOCK" skip=$i count=1 2> /dev/null; $BB dd if=/dev/zero bs="$FLASH_BLOCK" count=1 2> /dev/null | $BB tr '\000' '\377'; } |
			$BB dd of="$T/piece" bs="$FLASH_BLOCK" count=1 iflag=fullblock 2> /dev/null
		flash_get copy1 $i 1 | $BB cmp -s - "$T/piece" || flash_put copy1 $i "$T/piece" "piece $i, right" || return 1
		i=$((i - 1))
	done
	[ "$(copy_state 1)" = good ] || return 1
	did right
	SETUP=
	try 1
}

# --- the way back ---
back() { # the saved flash memory, from its end to its start, U-Boot's settings last. Only blocks that differ, so it goes on after a power cut
	local p i n=0 at
	chip_ok || die "$WHY"
	$BB sh "$HERE/boot-ctl" armed > "$T/armed" 2> /dev/null
	[ -s "$T/armed" ] || die "no disk can start our system. Without one, a power cut now would leave nothing that starts"
	$BB sh "$HERE/boot-ctl" saved get "$T/chip" > "$T/where" || die "the flash memory of this NAS, as it was before, is on none of the disks"
	doubts
	$BB dd if="/dev/mtd$(mtd U-Boot)" bs="$FLASH_BLOCK" 2> /dev/null > "$T/uboot"
	$BB dd if="$T/chip" bs="$FLASH_BLOCK" count=2 2> /dev/null | $BB cmp -s - "$T/uboot" || die "it is from another NAS, or U-Boot has changed"
	SETUP=1
	set -- head "$FLASH_HEAD" choice "$FLASH_CHOICE" settings "$FLASH_SETTINGS" copy2 "$FLASH_COPY2" copy1 "$FLASH_COPY1" "$ENV" 524288
	$BB dd if="$T/chip" of="$T/piece" bs="$FLASH_BLOCK" skip=2 count=1 2> /dev/null
	env_text "$T/piece" > "$T/vars" && has_line "MALLOC_len=1" < "$T/vars" || die "U-Boot's settings of before are damaged"
	while [ $# -gt 0 ]; do
		p=$1 at=$(($2 / FLASH_BLOCK))
		shift 2
		i=$(($($BB cat "/sys/class/mtd/mtd$(mtd "$p")/size") / FLASH_BLOCK - 1))
		while [ $i -ge 0 ]; do
			$BB dd if="$T/chip" of="$T/piece" bs="$FLASH_BLOCK" skip=$((at + i)) count=1 2> /dev/null
			if ! flash_get "$p" $i 1 | $BB cmp -s - "$T/piece"; then
				flash_put "$p" $i "$T/piece" "as before" || flash_put "$p" $i "$T/piece" "as before, once more" || die "this block cannot be written. The disk still starts our system. Call this again"
				n=$((n + 1))
			fi
			i=$((i - 1))
		done
		[ "$p" != head ] || saves_ended
	done
	if [ "$WRITE" != 1 ]; then echo "Nothing was written. This does it: flash-ctl back --write"; return 0; fi
	chip_read | $BB cmp -s - "$T/chip" || echo "WARNING: some places of the flash memory differ from before, outside of those that our system has used" >&2
	$BB rm -f $KEPT
	CHANGED=1
	mark_set none
	echo "$n blocks written. The flash memory is as it was before the installation. The next start is from a disk"
}
