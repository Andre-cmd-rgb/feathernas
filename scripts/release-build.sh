#!/bin/bash
# release-build.sh RELEASE OUT [FOLDER]     builds the image of a release the way GitHub does: the same steps in
# the same folders, everything from the sources. Two such builds must be equal byte for byte.
#   RELEASE   a tag such as v1.0.0-beta.1. Or VERSION=COMMIT to build anything else: "2026.12.24=HEAD"
#   OUT       gets feathernas-VERSION.uimg, feathernas-PART-VERSION.tar.xz for each of its parts, and build-info.txt
#   FOLDER    where to build, needs about 25 GB; emptied first (default /root/feathernas-release)
# Debian 13, as root. On the owner's PC: WSL "nas-build". Installs missing packages with apt. Takes about an hour and a half.
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
if [ "${1:-}" != inside ]; then
	[ $# -ge 2 ] || { sed -n '2,7s/^# *//p' "$0" >&2; exit 2; }
	mkdir -p "$2" /root/feathernas
	# Folder names end up in some programs. So the build sees the same names here as on GitHub, by a mount
	# that only this script and its children see
	exec unshare -m --propagation private "$0" inside "$1" "$(cd "$2" && pwd)" "$(realpath -m "${3:-/root/feathernas-release}")"
fi
{ # read as a whole, so that nobody can change this file under a running build
out=$3 folder=$4
here=$(cd "$(dirname "$0")/.." && pwd)
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'
case $2 in
*=*) version=${2%%=*} commit=${2#*=} RELEASE= ;;
*)
	got=$(bash "$here/scripts/release-version.sh" "$2")
	version=${got##*version=} commit=refs/tags/$2 RELEASE=$2
	;;
esac
export RELEASE
commit=$(git -C "$here" rev-parse --verify "$commit^{commit}")
case $folder in /root/?*) ;; *) echo "FOLDER must be below /root" >&2; exit 2 ;; esac
rm -rf "${folder:?}"
mkdir -p "$folder"
mount --bind "$folder" /root/feathernas

export WORK=/root/feathernas
export REPO=$WORK/repo
git clone -q --no-checkout "$here" "$REPO"
git -C "$REPO" checkout -q --detach "$commit"
cd "$REPO"
# shellcheck source=../.github/build.env
set -a && . .github/build.env && set +a
. .github/tools.env
export VERSION=$version GITHUB_SHA=$commit CACHES="none, built from the sources"
export CARGO_HOME=$WORK/cargo RUSTUP_HOME=$WORK/rustup CCACHE_DISABLE=1 RUSTUP_TOOLCHAIN=$RUST
export PATH=$CARGO_HOME/bin:$PATH
s=.github/scripts
bash $s/deps.sh image
bash $s/rust.sh
bash $s/web.sh arm "$WEB_DIST"
bash $s/buildroot.sh toolchain
bash $s/image.sh system
bash $s/kernel-source.sh "$KERNEL_SRC" "$KERNEL_SERIES"
bash $s/kernel.sh config "$KERNEL_SRC"
bash $s/kernel.sh build "$KERNEL_SRC"
bash $s/image.sh board
bash $s/build-info.sh > "$OUT/build-info.txt"
for kind in parts/*/kind; do
	[ -s "$kind" ] || continue # the oldest releases have no parts
	part=${kind%/kind} part=${part#parts/}
	# Up to v1.1.0 there was only one, and the parts.sh of that time takes no name
	name=("$part")
	[ -s parts/tailscale/kind ] || name=()
	bash $s/parts.sh build "${name[@]}" "$OUT/part" "$VERSION"
	cp "$OUT/part/$part.tar.xz" "$out/feathernas-$part-$VERSION.tar.xz"
done
cp "$OUT/feathernas-$VERSION.uimg" "$OUT/build-info.txt" "$out/"
(cd "$out" && sha256sum feathernas-*"$VERSION".*)
exit
}
