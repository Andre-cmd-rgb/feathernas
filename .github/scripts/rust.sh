#!/bin/bash
# The exact Rust version from tools.env, with the target of the NAS. rustup checks what it downloads
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
if ! command -v rustup > /dev/null; then
	init=$(mktemp -d)/rustup-init
	download "https://static.rust-lang.org/rustup/archive/$RUSTUP/x86_64-unknown-linux-gnu/rustup-init" "$init" "$RUSTUP_SHA256"
	chmod +x "$init"
	"$init" -q -y --no-modify-path --profile minimal --default-toolchain none
	rm -f "$init"
	export PATH=${CARGO_HOME:-$HOME/.cargo}/bin:$PATH
	echo "${CARGO_HOME:-$HOME/.cargo}/bin" >> "${GITHUB_PATH:-/dev/null}"
fi
rustup set auto-self-update disable > /dev/null 2>&1 || true
rustup toolchain install "$RUST" --profile minimal --component clippy --target armv5te-unknown-linux-musleabi --no-self-update
echo "RUSTUP_TOOLCHAIN=$RUST" >> "${GITHUB_ENV:-/dev/null}"
rustup run "$RUST" rustc --version
