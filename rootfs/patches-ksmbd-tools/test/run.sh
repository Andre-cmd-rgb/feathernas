#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Is anybody refused while ksmbd.mountd reads its files again, and is its memory in order meanwhile? With reload.c, on the PC.
#   run.sh ksmbd-tools-3.5.7.tar.gz [NUMBER, for example 0005]      without the patches from this number on
# Env: SECONDS_EACH=20, SANITIZERS="address thread"
# Needs on Debian or Ubuntu: gcc patch pkg-config libglib2.0-dev libnl-genl-3-dev
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
tar -C "$dir" --strip-components=1 -xzf "$1"
for p in "$here"/../*.patch; do
	if [ -z "${2:-}" ] || [[ ${p##*/} < "$2" ]]; then patch -d "$dir" -p1 -s < "$p"; fi
done
cd "$dir"
./configure --disable-krb5 --with-rundir=/run --sysconfdir=/etc > configure.log 2>&1 || { tail configure.log; exit 1; }
read -ra flags <<< "$(pkg-config --cflags --libs glib-2.0 libnl-genl-3.0)"
# Several workers write the flags and the counter of wrong passwords of the same account or share without a lock. That is so in the
# original, only numbers are concerned, and no memory
printf 'race_top:%s\n' usm_handle_logout_request tcm_handle_tree_connect __handle_login_request test_user_flag test_share_flag clear_share_flag \
	shm_handle_share_config_request > old-races
r=0
for s in ${SANITIZERS:-address thread}; do
	more=
	[ "$s" != address ] || more=,undefined
	# The program has a main() of its own, and stands in for mountd/ipc.c
	gcc -g -O1 -w "-fsanitize=$s$more" -DHAVE_CONFIG_H -D_GNU_SOURCE -DSYSCONFDIR='"/etc"' -DRUNSTATEDIR='"/run"' -Dmain=tools_main -I. -Iinclude -Iadduser -Iaddshare \
		-c tools/*.c tools/management/{session,share,tree_conn,user}.c mountd/{mountd,rpc,rpc_lsarpc,rpc_samr,rpc_srvsvc,rpc_wkssvc,smbacl,worker}.c \
		adduser/*.c addshare/*.c control/*.c "${flags[@]}"
	gcc -g -O1 -Wall "-fsanitize=$s$more" -DHAVE_CONFIG_H -D_GNU_SOURCE -I. -Iinclude "$here/reload.c" ./*.o -o reload "${flags[@]}" -lpthread
	mkdir -p files
	echo "== $s sanitizer"
	TSAN_OPTIONS=suppressions=old-races ./reload files "${SECONDS_EACH:-20}" 2> report.txt || r=1
	grep -E "SUMMARY|runtime error" report.txt | sort | uniq -c || true
	[ ! -s report.txt ] || head -n "${LINES_SHOWN:-40}" report.txt
	rm -f ./*.o
done
exit $r
