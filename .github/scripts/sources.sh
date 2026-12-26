#!/bin/bash
# sources.sh OUTFILE     the source of everything in the image, with licence texts, in one file. The GPL wants it
# next to the image. Needs no finished build and builds nothing: Buildroot fetches and unpacks every source for the licence texts.
#   feathernas/      this repository at this commit, with all scripts, settings and patches
#   linux/           the official kernel archive (patches: feathernas/kernel/patches)
#   buildroot/       Buildroot itself, and "make legal-info": sources, patches and licences of every package
#   rust-crates/     the crates in the web programs, complete
#   rust/            licences of Rust's standard library
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
# shellcheck source=../../rootfs/versions.sh
. "$repo/rootfs/versions.sh"
: "${WORK:?}" "${VERSION:?}"
bash "$repo/rootfs/build.sh" settings > /tmp/settings.log 2>&1 || { tail -30 /tmp/settings.log; failed "Sources" "Buildroot cannot be made ready"; }
out=$1
top=feathernas-$VERSION-sources
t=$(mktemp -d -p "$WORK")
trap 'rm -rf "${t:?}"' EXIT
d=$t/$top
mkdir -p "$d"/{feathernas,linux,buildroot,rust}

git -c safe.directory="$repo" -C "$repo" archive HEAD | tar -C "$d/feathernas" -xf -
linux=linux-$KERNEL.tar.xz
[ -s "$WORK/$linux" ] || download "https://cdn.kernel.org/pub/linux/kernel/v${KERNEL%%.*}.x/$linux" "$WORK/$linux" "$KERNEL_SHA256"
cp "$WORK/linux-$KERNEL.tar.xz" "$d/linux/"
echo "$KERNEL_SHA256  $d/linux/linux-$KERNEL.tar.xz" | sha256sum -c --quiet

cp "$WORK/buildroot-$BUILDROOT.tar.xz" "$d/buildroot/"
env -u CC -u CFLAGS BR2_DL_DIR="$WORK/dl" FORCE_UNSAFE_CONFIGURE=1 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
	make -C "$WORK/br" legal-info > /tmp/legal-info.log 2>&1 || { tail -30 /tmp/legal-info.log; failed "Sources" "Buildroot's legal-info failed"; }
# The tools that only ran on the build computer (compiler, Python, ...) are not in the image
rm -rf "$WORK/br/legal-info"/host-{sources,licenses}
cp -R "$WORK/br/legal-info" "$d/buildroot/"
unknown=$(awk -F'","' 'NR > 1 && ($3 == "unknown" || $4 == "" || $4 == "not saved") {print $1}' "$d/buildroot/legal-info/manifest.csv" | tr -d '"' | tr '\n' ' ')
[ -z "$unknown" ] || note "Licences" "Buildroot knows no licence text for: $unknown"

bash "$repo/.github/scripts/crates.sh" "$d/rust-crates" || exit
docs=$(rustup run "$RUST" rustc --print sysroot)/share/doc/rust
cp -R "$docs/COPYRIGHT-library.html" "$docs/licenses" "$d/rust/" || failed "Sources" "no licence texts of Rust in $docs"

n=$(find "$d/buildroot/legal-info/sources" -mindepth 1 -maxdepth 1 -type d | wc -l)
tar -C "$t" --sort=name --owner=0 --group=0 --numeric-owner --mode=u+rwX,go+rX,go-w \
	--mtime="$(echo "$VERSION" | cut -d. -f1-3 | tr . -) UTC" -cf "$out" "$top"
passed "Sources" "$(($(stat -c %s "$out") / 1000000)) MB: Linux, $n Buildroot packages, $(find "$d/rust-crates" -mindepth 1 -maxdepth 1 -type d | wc -l) Rust crates, this repository"
