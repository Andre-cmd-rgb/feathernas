#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# What did a copy cost the NAS? Needs nothing but the image, so it can be copied to /run and started there.
#   percopy.sh start        note once a second what the processor and the network do, in /run/percopy.log
#   percopy.sh sum [TEXT]   one line for the copies since the last "sum" or "start". Call it when a copy has ended
#   percopy.sh switches     the speed switches that are on. After a start: none, and sign_check is 64 and counts down
#   percopy.sh off          all of them off, and the notes end. rx_frame_size counts from the next time that the network port starts
# "free" is the part of the processor that had nothing to do, waiting for a disk counts as free. "work" is busy time for each GB
# (1 GB = 1000 MB, 1 MB = 1000000 bytes on the wire). "slowest" is the slowest 5 seconds between the first and the last second of the copy
log=${LOG:-/run/percopy.log} if=${NIC:-eth0}
K=/sys/module/ksmbd/parameters N=/sys/module/mv643xx_eth/parameters
bools="$K/read_pages $K/write_dontcache $K/direct_write_signed $K/verify_early $N/rx_build_skb"
numbers="$K/recv_batch $K/send_window $K/send_rate $K/sign_check $N/rx_frame_size"
case ${1:-} in
start)
	[ ! -s "$log.pid" ] || kill "$(cat "$log.pid")" 2> /dev/null
	: > "$log"
	# shellcheck disable=SC2016 # for awk
	setsid awk -v s="/sys/class/net/$if/statistics/" 'function one(f,  l) { getline l < f; close(f); return l }
		BEGIN { while (1) {
			split(one("/proc/uptime"), u, " "); split(one("/proc/stat"), c, " ")
			while ((getline l < "/proc/meminfo") > 0) if (l ~ /^Dirty:/) { split(l, d, " "); break }
			close("/proc/meminfo"); n = 0
			while ((getline l < "/proc/net/snmp") > 0) if (l ~ /^Tcp:/ && n++) split(l, t, " ")
			close("/proc/net/snmp")
			print u[1], c[5] + c[6], c[2] + c[3] + c[4], c[7] + c[8], one(s "rx_bytes"), one(s "tx_bytes"), d[2], t[13], one(s "rx_missed_errors") + one(s "rx_dropped"); fflush()
			system("sleep 1") } }' >> "$log" 2> /dev/null < /dev/null &
	echo $! > "$log.pid" ;;
sum)
	shift
	awk -v text="$*" '{ T[NR] = $1; I[NR] = $2; S[NR] = $3; Q[NR] = $4; R[NR] = $5; X[NR] = $6; D[NR] = $7; E[NR] = $8; L[NR] = $9 }
		function mb(i, j) { return ((R[j] - R[i]) + (X[j] - X[i])) / 1000000 }
		END {
			for (i = 2; i <= NR; i++) if (mb(i - 1, i) / (T[i] - T[i - 1]) > 5) { if (!a) a = i - 1; b = i }
			if (!a) { print text ": no copy"; exit }
			t = T[b] - T[a]; all = (I[b] - I[a]) + (S[b] - S[a]) + (Q[b] - Q[a]); low = 1e9
			for (i = a + 5; i <= b; i++) { v = mb(i - 5, i) / (T[i] - T[i - 5]); if (v < low) low = v }
			for (i = a; i <= b; i++) if (D[i] > dirty) dirty = D[i]
			free = 100 * (I[b] - I[a]) / all
			printf "%s: %s %d MB in %d s, %.1f MB/s (slowest %s), free %d%%, system %d%%, interrupts %d%%, work %.1f s/GB, dirty %d MB, sent again %d, lost %d\n", text,
				(R[b] - R[a] > X[b] - X[a] ? "to the NAS" : "from the NAS"), mb(a, b), t, mb(a, b) / t, low < 1e9 ? sprintf("%.1f", low) : "-", free,
				100 * (S[b] - S[a]) / all, 100 * (Q[b] - Q[a]) / all, t * (100 - free) / 100 / mb(a, b) * 1000, dirty / 1000, E[b] - E[a], L[b] - L[a]
		}' "$log"
	tail -n 1 "$log" > "$log.new"; cat "$log.new" > "$log" ;;
switches)
	for f in $bools; do [ ! -e "$f" ] || [ "$(cat "$f")" = N ] || echo "${f##*/} is on"; done
	for f in $numbers; do [ ! -e "$f" ] || [ "$(cat "$f")" = 0 ] || echo "${f##*/} is $(cat "$f")"; done ;;
off)
	for f in $bools; do [ ! -e "$f" ] || echo N > "$f"; done
	for f in $numbers; do [ ! -e "$f" ] || echo 0 > "$f"; done
	[ ! -s "$log.pid" ] || kill "$(cat "$log.pid")" 2> /dev/null
	rm -f "$log.pid" ;;
*) sed -n '4,8p' "$0"; exit 2 ;;
esac
