#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# End to end: smbclient with mandatory signing against ksmbd in the guest.
# Usage: test-smb.sh <work dir> [extra kernel arguments]
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
w=$(cd "$1" && pwd); shift
export PORT=${PORT:-4450} LOG=${LOG:-$w/smb.log}
d=$(mktemp -d)
bad=0
smb() {
	smbclient "//127.0.0.1/share" -p "$PORT" -U tester%secret --client-protection=sign -t 300 "$@" 2>&1 |
		grep -vE "^(putting|getting) file|^Can't load"
	return "${PIPESTATUS[0]}"
}
ok() { if [ "$1" = 0 ]; then echo "ok    $2 (${SECONDS}s)"; else echo "FAIL  $2 (${SECONDS}s)"; bad=1; fi; }

rm -f "$LOG"
bash "$here/run-guest.sh" "$w" "$here/test-smb-guest.sh" "$@" &
for _ in $(seq 1 600); do grep -q "=== ksmbd ready" "$LOG" 2>/dev/null && break; sleep 1; done
grep -q "=== ksmbd ready" "$LOG" || { echo "guest did not come up"; tail -20 "$LOG"; exit 1; }

head -c 3000 /dev/urandom > "$d/small"
head -c 70001 /dev/urandom > "$d/odd"
head -c $((${MB:-24} * 1048576 + 13)) /dev/urandom > "$d/big"

roundtrip() { # name, smbclient options...
	local n=$1; shift
	rm -f "$d"/back.*
	smb "$@" -c "put $d/small small; put $d/odd odd; put $d/big big; get small $d/back.small; get odd $d/back.odd; get big $d/back.big; ls; del small; del odd; del big"  > "$d/out"; local rc=$?
	for f in small odd big; do cmp -s "$d/$f" "$d/back.$f" || rc=1; done
	ok $rc "$n"
	[ $rc = 0 ] || cat "$d/out"
}
for p in ${DIALECTS-SMB2_10 SMB3_00 SMB3_02 SMB3_11}; do
	roundtrip "$p, signing required" -m $p
done
for a in ${ALGOS-AES-128-CMAC AES-128-GMAC HMAC-SHA256}; do
	roundtrip "SMB3_11 with $a only" -m SMB3_11 --option="client smb3 signing algorithms=$a"
done
# Two clients at once, so that requests queue up for the engine
one_client() {
	smb -m SMB3_11 -c "put $d/big b$1; get b$1 $d/back.b$1; del b$1" > "$d/out.$1" && cmp "$d/big" "$d/back.b$1" >> "$d/out.$1" 2>&1
}
one_client 1 & p1=$!
one_client 2 & p2=$!
wait $p1; r1=$?
wait $p2; r2=$?
ok $((r1 + r2)) "two clients in parallel"
[ $((r1 + r2)) = 0 ] || cat "$d/out.1" "$d/out.2"
# shellcheck source=test-smb-faults.sh
[ -n "${EXTRA_TESTS:-}" ] && . "$EXTRA_TESTS"
echo x > "$d/stop"; smb -c "put $d/stop stop" > /dev/null
wait
grep -E "^model:|=== poked" "$LOG"
sed -n '/--- kernel messages/,/=== guest done/p' "$LOG"
grep -c VIOLATION "$LOG" | sed 's/^/model violations printed: /'
rm -rf "$d"
exit $bad
