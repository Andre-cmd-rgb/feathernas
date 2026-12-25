# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=busybox disable=SC2034 # variables for the reader of this file
# Our system in the flash memory: two copies, and which one is the first choice. Used by boot-ctl. Needs area.sh.
# Written here like everything about the disks: only flash_put writes, only whole erase blocks, only in the partitions copy1, copy2
# and choice, and it prints what it would do unless WRITE=1. The head, U-Boot's settings and the place for ours only with SETUP=1, for
# the installation and the way back (common/setup.sh). U-Boot itself and QNAP's settings never: the kernel refuses that as well.
#
# The chip erases 256 KB at once, and a power cut can leave any mixture in such a block. So whatever matters has a block of its own, and
# the first block of a copy, with its header, is erased first and written last: in between there is no system at that place.

mtd() { $BB sed -n "s/^mtd\([0-9]*\): .*\"$1\"\$/\1/p" /proc/mtd 2> /dev/null; } # name -> number
SETUP=

flash_get() { # PART FIRST-BLOCK COUNT: from the chip itself, not from memory (mtd, not mtdblock)
	$BB dd if="/dev/mtd$(mtd "$1")" bs="$FLASH_BLOCK" skip="$2" count="$3" 2> /dev/null
}

flash_ours() { # is our system installed there? Before that, QNAP's files are in all these places
	[ -n "$(mtd head)" ] || return 1
	case $($BB dd if="/dev/mtd$(mtd head)" bs=64 count=1 2> /dev/null | $BB sed -n 1p) in "$FLASH_MAGIC"*) ;; *) return 1 ;; esac
}

flash_put() { # PART BLOCK FILE WHAT: erases one block, writes FILE (at most one block, the rest stays erased) and compares it with the chip
	local n
	case $1:$SETUP in copy1:* | copy2:* | choice:* | settings:1 | head:1 | "U-Boot Config:1") ;; *) die "flash_put: never $1" ;; esac
	n=$(mtd "$1")
	[ -n "$n" ] || die "flash_put: there is no partition $1"
	[ "$2" -ge 0 ] && [ "$2" -lt $(($($BB cat "/sys/class/mtd/mtd$n/size") / FLASH_BLOCK)) ] || die "flash_put: $1 has no block $2"
	[ "$($BB cat "/sys/class/mtd/mtd$n/erasesize")" = "$FLASH_BLOCK" ] || die "flash_put: this is another chip"
	[ -f "$3" ] && [ "$(bytes "$3")" -le "$FLASH_BLOCK" ] || die "flash_put: $3 is missing or too large"
	if [ "$WRITE" != 1 ]; then
		say "would write  flash $1, block $2  $4"
		return 0
	fi
	[ "$SETUP" = 1 ] || flash_ours || die "flash_put: our system is not installed in the flash memory"
	# A shorter file is filled up with what an erased chip has
	{ $BB cat "$3"; $BB dd if=/dev/zero bs="$FLASH_BLOCK" count=1 2> /dev/null | $BB tr '\000' '\377'; } | $BB dd of="$T/fblock" bs="$FLASH_BLOCK" count=1 iflag=fullblock 2> /dev/null
	[ "$(bytes "$T/fblock")" = "$FLASH_BLOCK" ] || die "flash_put: no memory"
	$BB dd if="$T/fblock" of="/dev/mtdblock$n" bs="$FLASH_BLOCK" seek="$2" conv=notrunc,fsync 2> /dev/null
	[ "$(flash_get "$1" "$2" 1 | md5)" = "$(file_md5 "$T/fblock")" ] || { echo "flash $1, block $2 reads back differently" >&2; return 1; }
}

# --- which copy first ---
choice() { # 1 or 2
	[ "$($BB dd if="/dev/mtd$(mtd choice)" bs=16 count=1 2> /dev/null | $BB tr -d '\000')" = "$CHOICE_2$CHOICE_2$CHOICE_2$CHOICE_2" ] && echo 2 || echo 1
}
choose() { # 1|2. A power cut in the middle leaves "copy 1 first": so both must be good before this
	[ "$(choice)" != "$1" ] || return 0
	: > "$T/choice"
	[ "$1" = 1 ] || echo "$CHOICE_2$CHOICE_2$CHOICE_2$CHOICE_2" | $BB dd of="$T/choice" bs=16 count=1 2> /dev/null
	flash_put choice 0 "$T/choice" "copy $1 is the first choice"
}

# --- the copies ---
copy_head() { $BB dd if="/dev/mtd$(mtd "copy$1")" bs=64 count=1 2> /dev/null; }
copy_name() { copy_head "$1" | $BB dd bs=32 skip=1 count=1 2> /dev/null | $BB tr -cd 'a-zA-Z0-9.-'; }
copy_state() { # good, empty (no system there) or damaged. Reads all of it, which takes some seconds. A good one is in $T/copyN then
	local size
	copy_head "$1" > "$T/chead"
	[ "$($BB dd if="$T/chead" bs=4 count=1 2> /dev/null | hex)" = 27051956 ] || { echo empty; return; }
	size=$((0x$($BB dd if="$T/chead" bs=4 skip=3 count=1 2> /dev/null | hex) + 64))
	[ "$size" -gt 64 ] && [ "$size" -le "$FLASH_COPY_BYTES" ] || { echo damaged; return; }
	flash_get "copy$1" 0 $(((size + FLASH_BLOCK - 1) / FLASH_BLOCK)) | $BB dd of="$T/copy$1" bs=512 count=$(((size + 511) / 512)) iflag=fullblock 2> /dev/null
	if image_ok "$T/copy$1"; then echo good; else $BB rm -f "$T/copy$1"; echo damaged; fi
}

copy_write() { # 1|2 FILE [wrong]. The caller has checked that nobody needs this copy. "wrong": one byte in piece 1 is, on purpose
	local n i blocks
	image_ok "$2" || die "$2: $WHY"
	n=$(bytes "$2")
	[ "$n" -le "$FLASH_COPY_BYTES" ] || die "$2: $n bytes, only $FLASH_COPY_BYTES fit into the flash memory"
	blocks=$(((n + FLASH_BLOCK - 1) / FLASH_BLOCK))
	: > "$T/none"
	flash_put "copy$1" 0 "$T/none" "no system here from now on" || return 1
	i=$((blocks - 1))
	while [ $i -ge 0 ]; do
		$BB dd if="$2" of="$T/piece" bs="$FLASH_BLOCK" skip=$i count=1 2> /dev/null
		[ "$i:${3:-}" != 1:wrong ] || one_wrong "$T/piece"
		flash_put "copy$1" $i "$T/piece" "$(copy_text $i $blocks)" || { echo "copy $1 could not be written, it is not used" >&2; return 1; }
		i=$((i - 1))
	done
}
one_wrong() { # FILE: the byte at 1000 is another one
	local b
	b=$($BB dd if="$1" bs=1 skip=1000 count=1 2> /dev/null | hex)
	printf "\\x$([ "$b" = 5a ] && echo a5 || echo 5a)" | $BB dd of="$1" bs=1 seek=1000 conv=notrunc 2> /dev/null
}
copy_text() { [ "$1" = 0 ] && echo "the first piece, which makes it a system" || echo "piece $1 of $(($2 - 1))"; }

# --- the mark in the memory: what U-Boot has started, and what we want from it ---
mark_words() { # -> none, first, second, trial or bad
	local i w='' got
	for i in 0 4 8 12; do
		got=$($BB devmem $((MARK_RAM + i)) 32 2> /dev/null) || { echo none; return; }
		w="$w ${got#0x}"
	done
	set -- $w
	[ "$1$2$3" = "$2$3$4" ] || { echo none; return; }
	i=0
	for w in $MARK_WORDS; do
		i=$((i + 1))
		[ "$(le_hex "$w")" != "$1" ] || { set -- first second trial; eval "echo \$$i"; return; }
	done
	echo none
}
le_hex() { # 4 letters -> the number that U-Boot and devmem see
	echo "$1" | $BB dd bs=4 count=1 2> /dev/null | $BB hexdump -v -e '1/1 "%02X "' | { read -r a b c d; echo "$d$c$b$a"; }
}
mark_set() { # none|trial
	local v=0 i
	[ "$1" != trial ] || v=$(le_hex "${MARK_WORDS##* }")
	if [ "$WRITE" != 1 ]; then say "would leave the word \"$1\" in the memory for U-Boot"; return 0; fi
	for i in 0 4 8 12; do $BB devmem $((MARK_RAM + i)) 32 "0x$v" || return 1; done
	[ "$(mark_words)" = "$1" ]
}
