#!/bin/bash
# The whole branch on an ordinary emulator kernel (kernel stacks in vmalloc memory like on the NAS, no checkers), with the crypto
# engine: one file read 1000 times signed through plain pages, and all stress tests. Argument: folder with the emulator (job 99)
set -uo pipefail
cd "$(dirname "$0")"
top=$PWD old=${1:?} out=${OUT:?}
export CCACHE_DIR=/root/.ccache-speed3 JOBS=${THREADS:-2}
P=/sys/module/ksmbd/parameters
say() { echo "== $(date +%T) $*" | tee -a "$out/summary.txt"; }
note() { echo "   $*" | tee -a "$out/summary.txt"; }
# shellcheck disable=SC1090
eval "$(grep '^optional=' .github/scripts/kernel-source.sh)"
say "series: $optional"
WORK=$top/w bash rootfs/kernel-tree.sh "$top/w/linux" $optional > "$out/patches.txt" 2>&1 || { note "FAILED: patches"; tail -5 "$out/patches.txt"; exit 1; }
grep -iE "fuzz|reject" "$out/patches.txt" | head -5
printf 'CONFIG_SRAM=y\nCONFIG_CRYPTO_HW=y\nCONFIG_CRYPTO_DEV_MARVELL_CESA=y\nCONFIG_PERF_EVENTS=y\nCONFIG_VMAP_STACK=y\n' > "$top/w/more.config"
OUT=$top/w/kernel EXTRA="$top/bench/transfer/emu/qemu.config $top/w/more.config" bash scripts/build-kernel-qemu.sh "$top/w/linux" > "$out/build.txt" 2>&1 ||
	{ note "FAILED: build"; grep -E "rror" "$out/build.txt" | head; exit 1; }
grep "NOT APPLIED" "$out/build.txt"; note "$(grep -E '^CONFIG_(VMAP_STACK|PERF_EVENTS|CRYPTO_DEV_MARVELL_CESA)=' "$top/w/kernel/.config" | tr '\n' ' ') $(grep -c COMPILE_TEST=y "$top/w/kernel/.config") times COMPILE_TEST"
bash bench/transfer/emu/nic/mkdtb.sh "$top/w/linux" "$top/w/all.dtb" versatile-all.dts
sed -i 's/security_model=none/security_model=mapped-file/' bench/transfer/emu/run-emu.sh
export WORK=$top/w QEMU=$old/w/qemu-system-arm KOUT=$top/w/kernel DTB=$top/w/all.dtb CPU=feroceon PORT=10461
cp "$old/w/rootfs.img" "$WORK/"; mkdir -p "$WORK/host"
g() { WAIT=${WAIT:-400} bash bench/transfer/emu/run-emu.sh "do" "$*"; }
start() {
	bash bench/transfer/emu/run-emu.sh stop; rm -f "$WORK"/disk?.img
	KARGS="mv643xx_eth.rx_build_skb=1" NICARGS="-nic user,model=mv643xx-eth,hostfwd=tcp:127.0.0.1:$PORT-:445" bash bench/transfer/emu/run-emu.sh start MAXIO=1MB CREDITS=512 2>&1 | tail -1
	[ "$(g 'echo alive')" = alive ] || { note "FAILED: no way to talk"; tail -5 "$WORK/console.log"; exit 1; }
	g "for s in read_pages write_dontcache direct_write_signed; do echo Y > $P/\$s; done; echo 100000000 > $P/sign_check; dmesg -c > /dev/null; grep -H . $P/read_pages /sys/module/mv643xx_eth/parameters/rx_build_skb; grep -A6 mv-cmac-aes /proc/crypto | grep selftest"
}
start
run() { # NAME limit, then stress.sh arguments; variables from outside
	local n=$1 limit=$2; shift 2
	timeout "$limit" bash bench/transfer/emu/stress.sh "$@" > "$out/$n.txt" 2>&1; local r=$?
	note "$n: $(grep -E ' right|complete' "$out/$n.txt" | tr '\n' ' ' | cut -c1-200) $(tail -1 "$out/$n.txt") ($r)"
	[ $r = 0 ] || sed 's/^/      /' "$out/$n.txt" | head -25 | tee -a "$out/summary.txt"
	g "cat $P/read_pages" | grep -q Y || { note "the machine has lost its switches, new start"; start; }
}
say "one file, read again and again, signed, through plain pages"
KEEP=$out/keep MODES=sign ROUNDS=1000 run reread-sign 5400 reread
say "all stress tests"
for t in parallel truncate overwrite cut stall chop full ioerror mirror memory; do MODES="sign off encrypt" KEEP=$out/keep run "$t" 1800 "$t"; done
note "signatures compared with software: $((100000000 - $(g "cat $P/sign_check"))), complaints of the chip model: $(grep -ac 'DRIVER BUG' "$WORK/console.log")"
bash bench/transfer/emu/run-emu.sh stop
say end; cat "$out/summary.txt"
