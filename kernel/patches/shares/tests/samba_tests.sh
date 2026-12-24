#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Samba's own SMB2 tests, one line per result, to compare two kernels. Usage: samba_tests.sh OUT.txt
# Many of them fail with every ksmbd 6.18, so only the difference counts:
#   diff <(sort before.txt) <(sort after.txt)
# compound.interim2 fails now and then with every kernel: interim1 leaves a folder open that interim2 wants to
# make again, and sometimes the server is not yet done with the old connection (NAME_COLLISION).
out=$1 port=${SMB_PORT:-14450}
: > "$out"
: > "$out.log" # everything, with the reasons
for s in delete-on-close-perms rename streams create lease oplock dirlease compound connect session \
	sharemode setinfo dir getinfo read rw lock compound_async credits; do
	printf '%s\nexit\n' "cd /srv/ext4/Torture && find . -mindepth 1 -maxdepth 1 ! -name 'Recycle bin' -exec rm -rf {} +" |
		timeout 20 socat - "TCP:127.0.0.1:$((port + 1))" > /dev/null
	timeout 240 smbtorture //127.0.0.1/Torture -p "$port" -U anna%secret-anna \
		--option="client min protocol=SMB3" "smb2.$s" 2>&1 | tee -a "$out.log" |
		grep -aE "^(success|failure|error|skip)" | sed "s/ \[.*//; s/^/smb2.$s /" >> "$out"
done
cut -d' ' -f2 "$out" | sort | uniq -c
