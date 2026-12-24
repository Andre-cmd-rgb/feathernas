#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# On Colab, in its Ubuntu (nas-colab run -u): compiles and tests the Rust side of the VPN and the C tool
#   check-job.sh [arm]     arm: also the programs for the NAS, into $OUT
set -uo pipefail
here=$PWD
export CARGO_HOME=/content/keep/vpn/cargo RUSTUP_HOME=/content/keep/vpn/rustup CARGO_BUILD_JOBS=${THREADS:-2} CARGO_TARGET_DIR=/content/keep/vpn/target
mkdir -p "$CARGO_HOME" "$RUSTUP_HOME"
# shellcheck source=../../.github/tools.env
. .github/tools.env
export PATH=$CARGO_HOME/bin:$PATH
if [ ! -x "$CARGO_HOME/bin/rustup" ]; then
	curl -sSfo /tmp/rustup-init "https://static.rust-lang.org/rustup/archive/$RUSTUP/x86_64-unknown-linux-gnu/rustup-init"
	echo "$RUSTUP_SHA256  /tmp/rustup-init" | sha256sum -c --quiet || exit 1
	chmod +x /tmp/rustup-init && /tmp/rustup-init -q -y --no-modify-path --profile minimal --default-toolchain none
fi
rustup toolchain install "$RUST" --profile minimal -c clippy --target armv5te-unknown-linux-musleabi --no-self-update > "$OUT/rustup.log" 2>&1 || { tail "$OUT/rustup.log"; exit 1; }
export RUSTUP_TOOLCHAIN=$RUST
cd "$here/web" || exit
echo "== clippy"; cargo clippy --locked --workspace --all-targets 2>&1 | grep -vE '^ *(Compiling|Checking|Downloading|Downloaded)' | head -150
echo "== test"; cargo test --locked --workspace --no-fail-fast 2>&1 | grep -vE '^ *(Compiling|Running|Doc-tests)|^test .* ok$|^$' | head -120
bash "$here/tests/vpn/page-job.sh"
if [ "${1:-}" = arm ]; then
	echo "== arm"; CARGO_TARGET_DIR=$here/web/target sh build.sh 2>&1 | tail -2; mkdir -p "$OUT/dist"; cp dist/featherd dist/feather-ctl "$OUT/dist/"
	# Where the bytes are: the same program with its names
	CARGO_PROFILE_RELEASE_STRIP=false cargo build --release --locked --target armv5te-unknown-linux-musleabi -p feather-ctl > "$OUT/names.log" 2>&1
	nm -SC "$CARGO_TARGET_DIR/armv5te-unknown-linux-musleabi/release/feather-ctl" > "$OUT/symbols.txt" 2> /dev/null; python3 "$here/tests/vpn/sizes.py" "$OUT/symbols.txt"
fi
