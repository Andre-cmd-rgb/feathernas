#!/bin/sh
# Builds featherd and feather-ctl for the NAS and puts them into web/dist, where rootfs/build.sh
# looks for them. Works on Linux and in Git Bash on Windows. Needs only rustup with
#   rustup target add armv5te-unknown-linux-musleabi
set -eu
cd "$(dirname "$0")"
target=armv5te-unknown-linux-musleabi
here=$(pwd) home=${CARGO_HOME:-$HOME/.cargo}
# On Windows, rustc needs its own spelling of the folders
if command -v cygpath > /dev/null; then here=$(cygpath -w "$here") home=$(cygpath -w "$home"); fi
# No folder names of this computer in the programs: they are nobody's business, and the same source
# gives the same file everywhere. This variable replaces the flags in .cargo/config.toml.
x=$(printf '\037')
export CARGO_ENCODED_RUSTFLAGS="-Clinker-flavor=ld.lld${x}-Clink-self-contained=yes${x}--remap-path-prefix=$home=cargo${x}--remap-path-prefix=$here=web"
cargo build --release --locked --target $target
mkdir -p dist
for f in featherd feather-ctl; do
	cp "target/$target/release/$f" "dist/$f"
	if grep -aqiF "$(basename "$HOME")" "dist/$f"; then echo "WARNING: $f contains the name of your home folder" >&2; fi
done
ls -l dist/featherd dist/feather-ctl
