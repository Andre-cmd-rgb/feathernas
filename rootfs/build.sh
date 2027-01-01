#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds the root file system of featherNAS. Runs unattended and without root.
#
#   rootfs/build.sh            makes $OUT/rootfs.cpio, sizes.txt and packages.json
#   rootfs/build.sh sizes      only sizes.txt again
#   rootfs/build.sh settings   builds nothing, only makes $WORK/br ready, for "make legal-info"
#
#   WORK       build directory, kept between runs (default ~/.cache/feathernas)
#   OUT        results (default $WORK/out)
#   VERSION    of the image (default: today, 2026.12.24)
#   RELEASE    name that people see, for example v1.0.0-beta.1 (default: none)
#   JOBS       parallel jobs (default: all processors)
#   SIZES=no   without sizes.txt, which takes 10 s
#   KERNEL_OUT kernel build directory, only if the kernel has modules that must be on board
#   UPDATE_URL where the NAS looks for new images (default: none. It can be set later on the
#              NAS: "url = http://..." in /etc/feather/update.conf)
#   UPDATE_KEY public keys for updates, 64 hex digits each, one per line (default: rootfs/update.pub)
#   FEATHER_SSH_KEY public key (its text, or a file outside the repo) that may log in as root.
#              Default: none. Leave it out for images that are published
#
# Needs on Debian or Ubuntu: build-essential bc bison cmake cpio file flex git libssl-dev python3 rsync
# unzip wget xz-utils
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
. "$here/versions.sh"
export WORK=${WORK:-$HOME/.cache/feathernas}
export OUT=${OUT:-$WORK/out}
export VERSION=${VERSION:-$(date -u +%Y.%m.%d)}
[[ $VERSION =~ ^[a-zA-Z0-9.-]{1,20}$ ]] || { echo "VERSION \"$VERSION\" needs 1 to 20 letters, digits, dots and lines: more do not fit into the image" >&2; exit 1; }
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(date -u -d "$(echo "${VERSION%%-*}" | cut -d. -f1-3 | tr . -)" +%s)}
export KERNEL KERNEL_OUT=${KERNEL_OUT:-} UPDATE_URL=${UPDATE_URL:-} UPDATE_KEY=${UPDATE_KEY:-} BUILDROOT
export FEATHER_SSH_KEY=${FEATHER_SSH_KEY:-} RELEASE=${RELEASE:-}
export WEB_DIST=${WEB_DIST:-$here/../web/dist} BOOT_DIR=${BOOT_DIR:-$here/../boot} PARTS_DIR=${PARTS_DIR:-$here/../parts}
mkdir -p "$WORK" "$OUT"

sizes() { "$here/sizes.sh" "$WORK/br/target" "$OUT/rootfs.cpio" > "$OUT/sizes.txt" && cat "$OUT/sizes.txt"; }
[ "${1:-}" != sizes ] || { sizes; exit; }

br=$WORK/buildroot-$BUILDROOT
if [ ! -d "$br" ]; then
	tarball=$WORK/buildroot-$BUILDROOT.tar.xz
	[ -s "$tarball" ] || { wget -q -O "$tarball.part" "https://buildroot.org/downloads/${tarball##*/}" && mv "$tarball.part" "$tarball"; }
	echo "$BUILDROOT_SHA256  $tarball" | sha256sum -c --quiet
	mkdir -p "$br.part" && tar -C "$br.part" --strip-components=1 -xf "$tarball" && mv "$br.part" "$br"
fi

# A copy with proper permissions: on a Windows drive every file looks executable. A file that is the same stays untouched, also its
# time. Otherwise Buildroot takes busybox.config for a new one
tree=$WORK/tree
rsync -rlpgoD --checksum --delete --exclude old --chmod=D755,F644 "$here/" "$tree/"
grep -rlE '^#!' "$tree/overlay" "$tree/post-build.sh" 2> /dev/null | xargs -r chmod 755

# In one step, so that no half of it is left if somebody ends this
away() { rm -rf "$WORK/br.old" && mv "$WORK/br" "$WORK/br.old" && rm -rf "$WORK/br.old"; }
if [ -e "$WORK/br/target/etc/feather-release" ] && [ ! -d "$WORK/br/installed" ]; then
	echo "$WORK/br is from an older version of this script. Everything is built again."
	away
fi
# The packages that are made from files here, see made_from below. A patch for any other one can change more than that package:
# others may have parts of it in them. So then everything is built again, also the compiler, unless that package was not built yet
others=$WORK/br/other-patches ours="busybox dropbear mdadm mdnsd ksmbd-tools-feather wsdd2 feather-tools"
other_patches() { (cd "$tree/patches" && find . -type f | grep -vE "^\./(${ours// /|})/" | LC_ALL=C sort | xargs -r -d '\n' sha256sum) || true; }
for p in $(diff <(other_patches) <(cat "$others" 2> /dev/null) | sed -n 's|^[<>] [0-9a-f]*  \./\([^/]*\)/.*|\1|p' | sort -u); do
	compgen -G "$WORK/br/build/$p-*" > /dev/null || compgen -G "$WORK/br/build/host-$p-*" > /dev/null || continue
	echo "A patch for $p has changed. Everything is built again."
	away
	break
done
export BR2_DL_DIR=${BR2_DL_DIR:-$WORK/dl}
[ "$(id -u)" -ne 0 ] || export FORCE_UNSAFE_CONFIGURE=1
# SIZES: the build of gcc has a variable with this name too
mk() { env -u CC -u CFLAGS -u SIZES PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin make -C "$br" O="$WORK/br" BR2_EXTERNAL="$tree" BR2_JLEVEL="${JOBS:-$(nproc)}" "$@"; }
mk -s feathernas_defconfig
missing=$(grep -E '^(BR2_|# BR2_.* is not set)' "$tree/configs/feathernas_defconfig" | while IFS= read -r l; do grep -qxF "$l" "$WORK/br/.config" || echo "$l"; done)
[ -z "$missing" ] || { echo "not applied: $missing" >&2; exit 1; }
other_patches > "$others" # before anything is built, so it is also right after a build that fails
[ "${1:-}" != settings ] || exit 0
[ "${1:-}" != toolchain ] || { mk toolchain; exit; }
ls "$WORK"/br/build/toolchain-buildroot/.stamp_installed > /dev/null 2>&1 || echo "The first build makes the compiler as well. That takes much longer than all the rest."

# Packages that are made from files here. Buildroot does not watch those files, so each package has a list of them with their
# checksums, and is built again if one has changed
made_from() {
	local from
	case $1 in
	busybox) from=busybox.config ;;
	dropbear) from=dropbear-options.h ;;
	mdadm | mdnsd) from= ;;
	ksmbd-tools-feather) from="package/ksmbd-tools-feather patches-ksmbd-tools" ;;
	*) from=package/$1 ;;
	esac
	[ ! -d "$tree/patches/$1" ] || from="$from patches/$1"
	[ "$from" ] || from=versions.sh # without a file, find would take all
	cat "$WORK/br/.config"
	# shellcheck disable=SC2086 # a list
	(cd "$tree" && find $from -type f ! -path '*/test/*' ! -path '*/tests/*' -print0 | LC_ALL=C sort -z | xargs -0 sha256sum)
}
stamps=$WORK/br/made-from new=$WORK/made-from again=
rm -rf "$new" && mkdir "$new"
for p in $ours; do
	made_from "$p" > "$new/$p"
	cmp -s "$new/$p" "$stamps/$p" || again="$again $p"
done
# What the packages have installed, before anything here adds or removes a file. Every build begins with a copy of that, so
# it makes no difference what an earlier build has done
installed=$WORK/br/installed
start_from() { rm -rf "$2.part" "$2" && cp -a "$1" "$2.part" && mv "$2.part" "$2"; }
if [ -n "$again" ] || [ ! -d "$installed" ]; then
	rm -rf "$stamps"
	[ ! -d "$installed" ] || start_from "$installed" "$WORK/br/target"
	# What only these packages have installed goes first, also after a first build that has failed: the new one may no longer
	# have all of it. Lines: package,./file
	if [ -d "$WORK/br/build" ] && [ -d "$WORK/br/target" ]; then
		find "$WORK/br/build" -mindepth 2 -maxdepth 2 -name .files-list.txt -exec cat {} + |
			awk -F, -v again="$again " '{f = substr($0, length($1) + 2); all[f]; if (!index(again, " " $1 " ")) keep[f]} END {for (f in all) if (!(f in keep)) print f}' |
			(cd "$WORK/br/target" && xargs -r -d '\n' rm -f --)
	fi
	[ ! -d "$installed" ] || start_from "$WORK/br/target" "$installed" # now: the lists are gone if the build fails
	for p in $again; do
		# Also one that has not been finished: its source has the patches of that time
		! ls -d "$WORK/br/build/$p"-[0-9]* > /dev/null 2>&1 || { echo "$p has changed"; mk "$p-dirclean"; }
	done
	mk host-finalize # all packages, and nothing after them
	start_from "$WORK/br/target" "$installed"
	mv "$new" "$stamps"
fi
start_from "$installed" "$WORK/br/target"
mk

cp "$WORK/br/images/rootfs.cpio" "$OUT/rootfs.cpio"
mk -s show-info > "$OUT/packages.json"
if [ "${SIZES:-}" = no ]; then rm -f "$OUT/sizes.txt"; else sizes; fi
