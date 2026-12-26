#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Stress the emulated NAS in ways a file server has to survive. The machine must
# be running (run-emu.sh start). Usage: stress.sh [test ...], default: all
#   parallel truncate overwrite cut stall chop full ioerror mirror memory
# Rule: a transfer may fail with an error, but must never deliver wrong data
# without one, and the kernel log has to stay clean.
# SLOW=8: a kernel with checkers, wait eight times as long. smbclient drops a request that takes too long, but not the
# connection. The late answer then breaks the next copy with INVALID_NETWORK_RESPONSE, which looks like a fault here
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
port=${PORT:-10445}; modes=${MODES:-off sign encrypt}
tmp=$(mktemp -d); trap 'kill $(jobs -p) 2>/dev/null; rm -rf "$tmp"' EXIT
fail=0; M=1048576; keep=${KEEP:-/tmp/stress-keep} hostdir=${WORK:-$HOME/.cache/feathernas/transfer}/host
# One command at a time, the machine has only one mailbox
g() { flock "$tmp/lock" bash "$here/run-emu.sh" "do" "$*"; }
smb() { local mode=$1 p=$2; shift 2; timeout $((${LIMIT:-300} * ${SLOW:-1})) smbclient //127.0.0.1/data -p "$p" -U test%test -m SMB3_11 --client-protection="$mode" -t $((120 * ${SLOW:-1})) -c "$*" 2>&1; }
sum() { sha256sum "$1" 2>/dev/null | cut -c1-64; }
bad() { echo "  FAILED: $*"; fail=1; }
# On ports next to that of the machine, so that tests of several machines at the same time do not meet
cutport=$((port + 1000)) stallport=$((port + 2000)) chopport=$((port + 3000))
proxy() { python3 -I "$here/stallproxy.py" "$1" "$port" "$2" "$3" & proxypid=$!; sleep 0.5; kill -0 $proxypid 2> /dev/null || bad "no proxy on port $1, so this says nothing"; }
clean() {
  # QEMU's network without a tap device (libslirp, also 4.9.8) aborts if its buffer towards the machine is full, the client hangs up,
  # and only then the server answers. Every test after that fails, and none of it says anything about the server
  if ! g 'dmesg -c' > "$tmp/dmesg" && grep -q "guest is gone" "$tmp/dmesg"; then
    bad "the machine is gone: $(grep -aE "Assertion|Kernel panic" "$tmp/dmesg" | tail -1)"; [ ! -s "$tmp/dmesg" ] || tail -20 "$tmp/dmesg"; echo FAIL; exit 1
  fi
  if grep -E "BUG|WARNING|KASAN|Oops|Internal error|Unable to handle|possible .* (deadlock|recursion)|DMA-API|blocked for more than|refcount|Out of memory|use-after|list_(add|del) corruption" "$tmp/dmesg" > "$tmp/bugs"; then
    bad "kernel log"; head -40 "$tmp/bugs"; cp "$tmp/dmesg" /tmp/stress-dmesg.$$; echo "  full log: /tmp/stress-dmesg.$$"
  fi
}
say() { echo "== $*"; }

# What is wrong with the download $2, wanted $1, and is the file $3 on the server wrong, too? $4 is a name for this copy,
# the others are files that could have been mixed up with it
wrong_copy() {
  local want=$1 got=$2 file=$3 name=$4 h; shift 4; h=$(sum "$want")
  mkdir -p "$keep"; cp "$want" "$keep/$name-sent"; [ ! -e "$got" ] || cp "$got" "$keep/$name-got"
  echo "  the download:"
  if [ -e "$got" ]; then python3 -I "$here/wherewrong.py" "$got" "$want" "$@"; else echo "    there is none"; fi
  # Kept under another name, so that it can be read again after the next start of the machine
  g "cd /srv/data; mv $file bad-$name; s=\$(sha256sum < bad-$name); sync; echo 3 > /proc/sys/vm/drop_caches; d=\$(sha256sum < bad-$name); o=\$(dd if=bad-$name bs=1M iflag=direct 2> /dev/null | sha256sum); cp bad-$name /host/; echo \$s \$d \$o" > "$tmp/$name.server"
  # shellcheck disable=SC2046
  set -- "$h" "$want" $(tr -d ' -' < /dev/null; sed 's/ - */ /g; s/ -$//' "$tmp/$name.server") -- "$@"
  echo "  on the server, sent $h:"
  echo "    from the page cache $([ "$3" = "$h" ] && echo right || echo "WRONG $3"), after drop_caches $([ "$4" = "$h" ] && echo right || echo "WRONG $4"), past the cache $([ "$5" = "$h" ] && echo right || echo "WRONG $5")"
  cp "$hostdir/bad-$name" "$keep/$name-server" && rm -f "$hostdir/bad-$name"
  [ "$(sum "$keep/$name-server")" = "$h" ] || { shift 6; python3 -I "$here/wherewrong.py" "$keep/$name-server" "$want" "$@"; }
}
# One client of t_parallel. A copy may end with an error, but one without an error has to be right. smbclient says nothing
# if a download ends too early, so the content decides, not its messages. Every round has new content
par_client() {
  local i=$1 m=$2 r rc err o
  for r in $(seq "${ROUNDS:-3}"); do
    [ ! -e "$tmp/p$i" ] || mv "$tmp/p$i" "$tmp/old$i"
    head -c $((i * 5 * M + i * 1234)) /dev/urandom > "$tmp/p$i"; rm -f "$tmp/r$i"
    smb "$m" "$port" "put $tmp/p$i par$i; get par$i $tmp/r$i" > "$tmp/log$i"; rc=$?
    { echo "$(date +%T) client $i ($m) round $r, exit code $rc"; cat "$tmp/log$i"; echo; } >> "$tmp/all"
    cmp -s "$tmp/p$i" "$tmp/r$i" && { echo right >> "$tmp/ok"; continue; }
    err=$(grep -vE "^(putting|getting) file" "$tmp/log$i" | grep -v '^ *$' | tr '\n' ';' | cut -c1-300)
    if [ $rc != 0 ] && [ -n "$err" ]; then echo "  client $i ($m) round $r ended with an error: $err"; echo "$err" >> "$tmp/errors"; continue; fi
    { echo "client $i ($m) round $r: WRONG WITHOUT AN ERROR, smbclient returned $rc"; sed 's/^/    /' "$tmp/log$i"
      o=(); for x in "$tmp"/old? "$tmp"/p?; do [ "$x" = "$tmp/p$i" ] || o+=("$x"); done
      wrong_copy "$tmp/p$i" "$tmp/r$i" "par$i" "$i-$r-$(date +%H%M%S)" "${o[@]}"; } >> "$tmp/perr" 2>&1
  done
}
t_parallel() {
  say "four clients at the same time, both ways, while the page cache is dropped"
  rm -f "$tmp"/{perr,ok,errors,all,old?,p?}
  g '(for i in $(seq 60); do echo 3 > /proc/sys/vm/drop_caches; sync; sleep 0.5; done) > /dev/null 2>&1 &'
  for i in 1 2 3 4; do
    # shellcheck disable=SC2086
    set -- $modes; local m; eval "m=\${$(( (i - 1) % $# + 1 ))}"
    par_client "$i" "$m" & pids[$i]=$!
  done; wait "${pids[@]}"
  [ -z "${KEEP:-}" ] || { mkdir -p "$keep"; cat "$tmp/all" >> "$keep/smbclient.log"; }
  echo "  $(cat "$tmp/ok" 2> /dev/null | wc -l) copies right, $(cat "$tmp/errors" 2> /dev/null | wc -l) ended with an error"
  [ -s "$tmp/ok" ] || bad "not one copy came through"
  # A normal machine has no reason for errors. One with SLOW can be too late: smbclient waits 20 seconds for a sign-in, whatever
  # -t says, and then reports a timeout in "session setup", "tree connect" or "Protocol negotiation"
  [ "${SLOW:-1}" != 1 ] || [ ! -s "$tmp/errors" ] || bad "errors on a machine that is not slow"
  [ ! -s "$tmp/perr" ] || bad "$(cat "$tmp/perr")"; g 'rm -f /srv/data/par?'; clean
}

# Not part of the default. Only downloads, by one client, while the pages of the file are thrown away all the time.
# MORE='command' runs in the machine meanwhile
t_reread() {
  local m n=0 e=0 w=0 rc size=${SIZE:-12}
  head -c $((size * M + 777)) /dev/urandom > "$tmp/one"
  for m in $modes; do
    say "one client ($m) loads one file of $size MB ${ROUNDS:-1000} times while the page cache is dropped"
    smb "$m" "$port" "put $tmp/one one" > "$tmp/log" || { bad "the upload: $(tail -1 "$tmp/log")"; return; }
    n=0 e=0 w=0
    g "touch /tmp/go; (while [ -e /tmp/go ]; do echo 3 > /proc/sys/vm/drop_caches; sleep 0.0\$((RANDOM % 10)); done) > /dev/null 2>&1 & ${MORE:-true}"
    for r in $(seq "${ROUNDS:-1000}"); do
      rm -f "$tmp/two"; smb "$m" "$port" "get one $tmp/two" > "$tmp/log"; rc=$?
      if cmp -s "$tmp/one" "$tmp/two"; then n=$((n + 1)); continue; fi
      if [ $rc != 0 ]; then e=$((e + 1)); echo "  $r ended with an error: $(tail -1 "$tmp/log")"; continue; fi
      w=$((w + 1)); { echo "round $r: WRONG WITHOUT AN ERROR"; sed 's/^/    /' "$tmp/log"; wrong_copy "$tmp/one" "$tmp/two" one "one-$m-$r"; } 2>&1
      g "cp /srv/data/bad-one-$m-$r /srv/data/one"; [ $w -lt 10 ] || break
    done
    g 'rm -f /tmp/go'; echo "  $m: $n right, $e ended with an error, $w WRONG"; [ $w = 0 ] || bad "wrong data"
    [ $n != 0 ] || bad "not one download came through"
  done
  g 'rm -f /srv/data/one'; clean
}

t_truncate() {
  say "a file is truncated and extended again while it is being read"
  # Every 8 bytes hold their own offset. Truncated parts may come back as zeros,
  # anything else at a wrong place is an error
  python3 -I -c "import struct,sys
sys.stdout.buffer.write(b''.join(struct.pack('<Q',i+1) for i in range(3*1024*1024)))" > "$tmp/trunc"
  for m in $modes; do
    smb off "$port" "put $tmp/trunc trunc" > /dev/null
    g '(for i in $(seq 400); do [ -e /srv/data/trunc ] || break; truncate -s $((RANDOM * 700)) /srv/data/trunc; truncate -s 25165824 /srv/data/trunc; sleep 0.0$((RANDOM % 9)); done) > /dev/null 2>&1 &'
    for r in 1 2 3; do
      rm -f "$tmp/tr"; smb "$m" "$port" "get trunc $tmp/tr" > "$tmp/trlog"
      grep -qE "INVALID_SIGNATURE|ACCESS_DENIED|DECRYPT" "$tmp/trlog" && bad "$m: $(tail -1 "$tmp/trlog")"
      [ -f "$tmp/tr" ] && python3 -I - "$tmp/tr" <<'P' || bad "$m: foreign data in a truncated file"
import array, sys
d = open(sys.argv[1], 'rb').read()
a = array.array('Q', d[:len(d) // 8 * 8])
sys.exit(any(v and v != i + 1 for i, v in enumerate(a)))
P
    done
  done; g 'sleep 3; rm -f /srv/data/trunc'; clean
}

t_overwrite() {
  say "a file is overwritten on the server while it is being read"
  head -c $((20 * M)) /dev/zero | tr '\0' 'A' > "$tmp/ow"
  for m in $modes; do
    smb off "$port" "put $tmp/ow ow" > /dev/null
    g '(for i in $(seq 12); do for c in B C A; do head -c 20971520 /dev/zero | tr "\0" $c | dd of=/srv/data/ow bs=1M conv=notrunc status=none; done; done) > /dev/null 2>&1 &'
    for r in 1 2 3; do
      rm -f "$tmp/owr"; out=$(smb "$m" "$port" "get ow $tmp/owr")
      # With a signature or encryption a changed page would break the connection
      [ "$(stat -c %s "$tmp/owr" 2>/dev/null)" = $((20 * M)) ] || bad "$m: $(echo "$out" | tail -1)"
      [ "$(tr -d ABC < "$tmp/owr" | wc -c)" = 0 ] || bad "$m: bytes that never were in the file"
    done
  done; g 'sleep 5; rm -f /srv/data/ow'; clean
}

t_cut() {
  local rc
  say "the connection breaks in the middle of an upload, 12 times"
  head -c $((24 * M)) /dev/urandom > "$tmp/cut"
  for m in $modes; do for n in 70000 1048700 3000001 9437300; do
    proxy "$cutport" cut $n; smb "$m" "$cutport" "put $tmp/cut cut" > /dev/null; kill $proxypid; wait $proxypid 2>/dev/null
  done; done
  # The server must still work, and must not keep the memory. It first works off what it has got from the clients that are gone, and
  # on a kernel with checkers that can take longer than the 20 seconds that smbclient waits for a sign-in. That is an error in the
  # sign-in and no fault, so with SLOW there are three tries
  for r in 1 2 3; do
    smb off "$port" "put $tmp/cut cut; get cut $tmp/cutr" > "$tmp/log"; rc=$?
    [ "${SLOW:-1}" != 1 ] && grep -qE "(session setup|tree connect) failed: NT_STATUS_IO_TIMEOUT|negotiation .*timed out" "$tmp/log" || break
    echo "  try $r: too late for a sign-in"
  done
  if ! cmp -s "$tmp/cut" "$tmp/cutr"; then
    bad "the copy afterwards, smbclient returned $rc: $(grep -v '^ *$' "$tmp/log" | tr '\n' ';' | cut -c1-300)"
    wrong_copy "$tmp/cut" "$tmp/cutr" cut "cut-$(date +%H%M%S)"
  fi
  g 'rm -f /srv/data/cut; sync; echo 3 > /proc/sys/vm/drop_caches; sleep 2; grep -E "MemFree|Slab" /proc/meminfo'; clean
}

t_stall() {
  say "a client that stops reading for eight seconds, longer than the send timeout of ksmbd"
  head -c $((12 * M)) /dev/urandom > "$tmp/stall"; smb off "$port" "put $tmp/stall stall" > /dev/null
  proxy "$stallport" stall 8
  for m in $modes; do
    rm -f "$tmp/st"; out=$(smb "$m" "$stallport" "get stall $tmp/st")
    if [ "$(sum "$tmp/stall")" = "$(sum "$tmp/st")" ]; then echo "  $m: complete"
    elif echo "$out" | grep -q NT_STATUS; then echo "  $m: ended with an error: $(echo "$out" | grep -o 'NT_STATUS[A-Z_]*' | head -1)"
    else bad "$m: wrong data without an error: $(echo "$out" | tail -1)"; fi
  done
  kill $proxypid; g 'rm -f /srv/data/stall'; clean
}

t_chop() {
  say "an upload in tiny TCP segments"
  head -c $((2 * M + 77)) /dev/urandom > "$tmp/chop"; proxy "$chopport" chop 100
  smb off "$chopport" "put $tmp/chop chop; get chop $tmp/chopr" > /dev/null
  [ "$(sum "$tmp/chop")" = "$(sum "$tmp/chopr")" ] || bad "wrong data"
  kill $proxypid; g 'rm -f /srv/data/chop'; clean
}

t_full() {
  say "the disk is full"
  g 'tune2fs -m 0 /dev/md0 > /dev/null; fallocate -l $(( ($(df --output=avail -B1 /srv/data | tail -1)) - 12000000 )) /srv/data/ballast'
  head -c $((40 * M)) /dev/urandom > "$tmp/full"
  for m in $modes; do
    out=$(smb "$m" "$port" "put $tmp/full full"); echo "$out" | grep -q "DISK_FULL" && echo "  $m: DISK_FULL as expected" || bad "$m: $(echo "$out" | tail -2)"
    g 'rm -f /srv/data/full'
  done
  g 'rm -f /srv/data/ballast'; clean
}

t_ioerror() {
  say "unreadable sectors in the middle of a file"
  g 'export DM_DISABLE_UDEV=1; cd /tmp && truncate -s 60M /srv/data/.lo && L=$(losetup -f --show /srv/data/.lo) && S=$(blockdev --getsz $L) &&
     echo "0 $S linear $L 0" | dmsetup create bad && mkfs.ext4 -q -b 4096 /dev/mapper/bad && mkdir -p /srv/data/bad && mount /dev/mapper/bad /srv/data/bad &&
     head -c 20971520 /dev/urandom > /srv/data/bad/f && sync && sha256sum /srv/data/bad/f && B=$(filefrag -v /srv/data/bad/f | tr -d ":." | awk "\$1 ~ /^[0-9]+\$/ && \$2 <= 1300 {b = \$4 + 1300 - \$2} END {print b}") &&
     X=$(( B * 8 )) && cp /srv/data/bad/f /srv/data/good && umount /srv/data/bad && dmsetup remove bad &&
     printf "0 $X linear $L 0\n$X 16 error\n$((X + 16)) $((S - X - 16)) linear $L $((X + 16))\n" | dmsetup create bad && mount /dev/mapper/bad /srv/data/bad' > "$tmp/io" || { bad "setup: $(cat "$tmp/io")"; return; }
  smb off "$port" "get good $tmp/good" > /dev/null
  for m in $modes; do
    rm -f "$tmp/io.r"; out=$(smb "$m" "$port" "get bad/f $tmp/io.r")
    if ! echo "$out" | grep -q NT_STATUS; then bad "$m: no error reported: $(echo "$out" | tail -1)"
    elif [ -f "$tmp/io.r" ] && ! cmp -n "$(stat -c %s "$tmp/io.r")" "$tmp/io.r" "$tmp/good" > /dev/null 2>&1 && ! python3 -I - "$tmp/io.r" "$tmp/good" <<'P'
import sys
# smbclient writes chunks as they arrive, so ranges that failed can be holes
a, b = open(sys.argv[1], 'rb').read(), open(sys.argv[2], 'rb').read()
sys.exit(any(a[i:i+4096] != b[i:i+4096] and a[i:i+4096].strip(b'\0') for i in range(0, len(a), 4096)))
P
    then bad "$m: wrong data next to the bad sectors"
    else echo "  $m: $(echo "$out" | grep -o 'NT_STATUS[A-Z_]*' | head -1)"; fi
  done
  g 'export DM_DISABLE_UDEV=1; umount /srv/data/bad; dmsetup remove bad; losetup -D; rm -rf /srv/data/.lo /srv/data/good /srv/data/bad' ; clean
}

# Sectors that differ between the two halves. RAID1 can have some in blocks that
# were overwritten while they were written out and then freed, so start from zero.
mismatches() { g 'sync; mdadm --wait /dev/md0; echo '"$1"' > /sys/block/md0/md/sync_action; sleep 1; while [ "$(cat /sys/block/md0/md/sync_action)" != idle ]; do sleep 0.3; done; cat /sys/block/md0/md/mismatch_cnt' | tail -1; }

t_mirror() {
  say "a disk drops out of the mirror during an upload and comes back during a download"
  head -c $((60 * M + 5)) /dev/urandom > "$tmp/mir"
  mismatches repair > /dev/null; echo "  different sectors before: $(mismatches check)"
  g '(sleep 1; mdadm /dev/md0 --fail /dev/vdc --remove /dev/vdc) > /dev/null 2>&1 &'
  smb off "$port" "put $tmp/mir mir" > /dev/null
  g '(sleep 1; mdadm /dev/md0 --re-add /dev/vdc || mdadm /dev/md0 --add /dev/vdc) > /dev/null 2>&1 &'
  smb off "$port" "get mir $tmp/mirr" > /dev/null
  [ "$(sum "$tmp/mir")" = "$(sum "$tmp/mirr")" ] || bad "wrong data"
  sleep 2; n=$(mismatches check); echo "  different sectors after the resync: $n"; [ "$n" = 0 ] || bad "the halves of the mirror differ"
  # Read the file from each half alone
  for d in vdb vdc; do
    [ "$(g 'mdadm /dev/md0 --fail /dev/'$d' --remove /dev/'$d' > /dev/null 2>&1; echo 3 > /proc/sys/vm/drop_caches; sha256sum < /srv/data/mir; mdadm /dev/md0 --re-add /dev/'$d' > /dev/null 2>&1; sleep 1; mdadm --wait /dev/md0' | cut -c1-64 | tail -1)" = "$(sum "$tmp/mir")" ] || bad "wrong data without $d"
  done
  g 'cat /proc/mdstat | sed -n 2,3p; rm -f /srv/data/mir'; clean
}

t_memory() {
  say "almost no free memory"
  head -c $((40 * M + 99)) /dev/urandom > "$tmp/mem"
  g 'mount -t tmpfs -o size=90% hog /mnt; F=$(awk "/MemAvailable/ {print int(\$2/1024) - 24}" /proc/meminfo); head -c ${F}M /dev/zero > /mnt/x; grep MemAvailable /proc/meminfo'
  for m in $modes; do
    out=$(smb "$m" "$port" "put $tmp/mem mem; get mem $tmp/memr")
    if [ "$(sum "$tmp/mem")" = "$(sum "$tmp/memr")" ]; then echo "  $m: complete"
    elif echo "$out" | grep -q NT_STATUS; then echo "  $m: ended with an error: $(echo "$out" | grep -o 'NT_STATUS[A-Z_]*' | head -1)"
    else bad "$m: wrong data without an error"; fi
    rm -f "$tmp/memr"
  done
  g 'umount /mnt; rm -f /srv/data/mem'; clean
}

g 'dmesg -c > /dev/null; dmesg -n 4'
# The words of the default are meant to be split
# shellcheck disable=SC2068
for t in ${@:-parallel truncate overwrite cut stall chop full ioerror mirror memory}; do "t_$t"; done
[ $fail = 0 ] && echo "PASS" || echo "FAIL"
exit $fail
