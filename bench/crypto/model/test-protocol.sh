#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# What ksmbd accepts and how it signs: test-signing.py against the guest.
# Usage: test-protocol.sh <work dir> [extra kernel arguments]
# Env: TESTS="required optional encrypted" or "flood", see test-signing.py
#      Without an engine: add initcall_blacklist=marvell_cesa_init. With one that is broken from the
#      start: QEMU_ARGS="-global mv-cesa.fault=5".
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
w=$(cd "$1" && pwd); shift
export PORT=${PORT:-4450} LOG=${LOG:-$w/protocol.log}
d=$(mktemp -d)

rm -f "$LOG"
bash "$here/run-guest.sh" "$w" "$here/test-smb-guest.sh" feather.signing=auto feather.encryption=auto "$@" &
for _ in $(seq 1 600); do grep -q "=== ksmbd ready" "$LOG" 2>/dev/null && break; sleep 1; done
grep -q "=== ksmbd ready" "$LOG" || { echo "guest did not come up"; tail -20 "$LOG"; exit 1; }

# shellcheck disable=SC2086
python3 "$here/test-signing.py" "$PORT" ${TESTS:-required optional encrypted}; rc=$?
echo x > "$d/stop"
timeout 60 smbclient //127.0.0.1/share -p "$PORT" -U tester%secret -m SMB3_11 -c "put $d/stop stop" > /dev/null ||
	{ echo "FAIL  the server does not answer any more"; rc=1; sleep "${HUNG_WAIT:-0}"; pkill -P $! 2>/dev/null; }
wait
grep -E "^model:" "$LOG" | tail -1
sed -n '/--- kernel messages/,/=== guest done/p' "$LOG"
grep -E "blocked for more|Call trace|WARNING|BUG" "$LOG" | sort | uniq -c
rm -rf "$d"
exit $rc
