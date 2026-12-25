#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# The leak test on a new and empty computer: installs, builds and runs. As root on Ubuntu 24.04 or Debian 13 (QEMU 7.2 or newer).
#   machine.sh test [TIMES] [CASE...]      the leak test
#   machine.sh broken [TIMES] [CASE...]    the counter-check
# It needs the image of a run of the workflow Image as tests/vpn/local/base.image (emulator.uimg from its artifact for-tests). If it is not
# there, `gh` fetches it, which has to be signed in or have GH_TOKEN. Env: BASE the number of the run, LABS as for run.sh, JOBS
# The logs are in ./leak-logs. The last lines say what has passed.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd) repo=$(cd "$(dirname "$0")/../.." && pwd)
what=${1:-} times=${2:-1}
case $what in test | broken) ;; *) sed -n '3,9s/^# *//p' "$0"; exit 2 ;; esac
shift $(($# < 2 ? $# : 2))
logs=$PWD/leak-logs
mkdir -p "$logs/failed" "$here/local"
step() { echo "$(date +%T) $*"; }

if [ ! -s "$here/local/base.image" ]; then
	new=$(mktemp -d)
	gh run download "${BASE:-51765478924}" -R andre-cmd-rgb/feathernas -n for-tests -D "$new"
	mv "$new/emulator.uimg" "$here/local/base.image"
fi
step "packages"
bash "$repo/.github/scripts/deps.sh" image
bash "$repo/.github/scripts/deps.sh" test
apt-get -qq install -y --no-install-recommends libc6-dev-armel-cross debian-archive-keyring mmdebstrap qemu-system-x86 > "$logs/packages.log" 2>&1 ||
	{ tail -n 20 "$logs/packages.log"; exit 1; }
[[ $(qemu-system-arm -M none -netdev help) = *stream* ]] || { echo "This QEMU is too old: it needs 7.2 or newer" >&2; exit 1; }
export PATH=${CARGO_HOME:-$HOME/.cargo}/bin:$PATH
bash "$repo/.github/scripts/rust.sh" > "$logs/rust.log" 2>&1 || { tail -n 20 "$logs/rust.log"; exit 1; }
# shellcheck source=../../.github/tools.env
. "$repo/.github/tools.env"
export RUSTUP_TOOLCHAIN=$RUST
threads=$(nproc) memory=$(($(awk '/^MemAvailable/ { print $2 }' /proc/meminfo) / 3200000))
labs=$((threads / 2 < memory ? threads / 2 : memory))
export LABS=${LABS:-$((labs > 0 ? labs : 1))}

for s in service build; do
	step "$s"
	bash "$here/run.sh" $s > "$logs/$s.log" 2>&1 || { tail -n 40 "$logs/$s.log"; exit 1; }
done
bad=0
for i in $(seq "$times"); do
	step "$what, $i of $times, $LABS labs"
	bash "$here/run.sh" "$what" "$@" > "$logs/$what$i.log" 2>&1 || bad=1
	grep -E "^(FAILED|ALL)" "$logs/$what$i.log" | cut -c1-600 || true
	# What there is about a case that has failed: console, QEMU, its events
	for f in "${WORK:-$HOME/.cache/feathernas/vpn}"/{run,broken}/failed; do [ ! -d "$f" ] || cp -R "$f/." "$logs/failed/"; done
done
echo "$(git -C "$repo" rev-parse --short HEAD 2> /dev/null || echo "?"), $what:"
grep -HE "^(FAILED:|ALL)" "$logs/$what"[0-9]*.log | cut -c1-200 | sed "s,^$logs/,,"
exit $bad
