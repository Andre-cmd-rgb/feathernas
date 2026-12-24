#!/bin/bash
# Copy files of awkward sizes to an SMB share and back and compare SHA-256 sums.
# Needs smbclient. Works against the emulator and against the real NAS (from a Linux PC).
#
#   integrity.sh -s //HOST/share -U user%password [-p port] [-m "off sign encrypt"] [-d smb dialect]
#                [-r 'command that runs its arguments on the server'] [-R directory of the share there] [-q]
#
# With -r and -R every file is also hashed on the server, after dropping its page
# cache, so an error on the way in cannot be hidden by the same error on the way out.
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail
share= user= port=445 modes="off sign encrypt" dialect=SMB3_11 remote= rdir= quick=
while getopts s:U:p:m:d:r:R:q o; do case $o in
  s) share=$OPTARG ;; U) user=$OPTARG ;; p) port=$OPTARG ;; m) modes=$OPTARG ;; d) dialect=$OPTARG ;;
  r) remote=$OPTARG ;; R) rdir=$OPTARG ;; q) quick=1 ;; *) sed -n '2,11p' "$0"; exit 2 ;; esac; done
[ -n "$share" ] || { sed -n '2,11p' "$0"; exit 2; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
dir=integrity-$$; fail=0; n=0

smb() { smbclient "$share" -t "${TIMEOUT:-300}" -p "$port" -U "$user" -m "$dialect" --client-protection="$1" -c "$2" 2>&1; }

K=1024 M=1048576
sizes=(0 1 7 8 4095 4096 4097 65535 65536 65537 $((128*K+1)) $((M-1)) $M $((M+1)) $((2*M+4095)) $((8*M+3)))
[ -n "$quick" ] || sizes+=($((16*M+65535)) $((33*M+1)) $((64*M)))

mkdir "$tmp/in" "$tmp/out"
for s in "${sizes[@]}"; do head -c "$s" /dev/urandom > "$tmp/in/f$s"; done
# Holes: data only at the start, across a 64 KiB border, and in the last byte
truncate -s $((5*M+123)) "$tmp/in/sparse"
printf start | dd of="$tmp/in/sparse" conv=notrunc status=none
head -c 9000 /dev/urandom | dd of="$tmp/in/sparse" bs=1 seek=$((3*M+60000)) conv=notrunc status=none
printf x | dd of="$tmp/in/sparse" bs=1 seek=$((5*M+122)) conv=notrunc status=none
# A pattern in which every 8 bytes are unique, to see shifted or repeated blocks
python3 -I -c "import struct,sys
sys.stdout.buffer.write(b''.join(struct.pack('<Q',i) for i in range($((3*M/8+5)))))" > "$tmp/in/counter" 2>/dev/null || rm -f "$tmp/in/counter"
(cd "$tmp/in" && sha256sum * | sort -k2) > "$tmp/want"

smb off "mkdir $dir" | grep -v '^$'
for mode in $modes; do
  d=$dir/$mode; cmds="mkdir $d; cd $d; lcd $tmp/in; prompt off; mput *"
  out=$(smb "$mode" "$cmds"); rc=$?
  [ $rc = 0 ] || { echo "$mode: upload failed ($rc)"; echo "$out" | tail -5; fail=1; continue; }
  if [ -n "$remote" ]; then
    $remote "sync; echo 3 > /proc/sys/vm/drop_caches; cd $rdir/$d && sha256sum * | sort -k2" > "$tmp/server" 2>&1
    diff "$tmp/want" "$tmp/server" > "$tmp/diff" || { echo "$mode: WRONG DATA ON THE SERVER"; cat "$tmp/diff"; fail=1; }
  fi
  # Twice: the first pass can come from the disk, the second one from the page cache
  for pass in 1 2; do
    rm -rf "$tmp/out"; mkdir "$tmp/out"
    out=$(smb "$mode" "cd $d; lcd $tmp/out; prompt off; mget *"); rc=$?
    (cd "$tmp/out" && sha256sum * 2>/dev/null | sort -k2) > "$tmp/got"
    if [ $rc != 0 ] || ! diff "$tmp/want" "$tmp/got" > "$tmp/diff"; then
      echo "$mode: WRONG DATA AFTER DOWNLOAD $pass (smbclient: $rc)"; cat "$tmp/diff"; echo "$out" | tail -3; fail=1
    fi
  done
  n=$((n + $(wc -l < "$tmp/want")))
  # Overwrite in place with other content of the same size, then with a shorter file
  tac "$tmp/in/f$((M+1))" > "$tmp/rev"; head -c 70001 /dev/urandom > "$tmp/short"
  smb "$mode" "cd $d; put $tmp/rev f$((M+1)); put $tmp/short f$M; get f$((M+1)) $tmp/rev.out; get f$M $tmp/short.out" > /dev/null
  cmp "$tmp/rev" "$tmp/rev.out" && cmp "$tmp/short" "$tmp/short.out" || { echo "$mode: WRONG DATA AFTER OVERWRITING"; fail=1; }
  [ $fail = 0 ] && echo "$mode: ok"
done
smb off "recurse on; deltree $dir" > /dev/null
[ $fail = 0 ] && echo "PASS: $n files copied both ways, all hashes equal" || echo "FAIL"
exit $fail
