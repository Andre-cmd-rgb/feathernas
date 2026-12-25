#!/bin/bash
# older.sh keys NAME          for the steps after it: key= for the cache of its system, how=build or how=release, and image=,
#                             everything that the finished DIR/NAME.uimg is made from and with
# older.sh get NAME DIR IMAGE that file from an earlier run, on any branch. Prints have=true or have=false
# older.sh system NAME DIR    its root file system, as it was: DIR/rootfs.cpio, DIR/feather-release
# older.sh emulator NAME DIR  links that into a kernel for the emulator: DIR/NAME.uimg, for the update tests
#   NAME four      2026.12.24.4, the oldest version that is still on a NAS. Same kernel as the new image
#        before    what people have now: the last published release, its own file. As long as there is none: 2026.12.24.7,
#                  which was made by hand. With a kernel without the optional patches, so that the two differ in that too
# Env: "keys" and "get" ask GitHub and need GH_TOKEN and GITHUB_REPOSITORY. It also prints release=, and the other two
#      commands want that as LAST_RELEASE, so that all three mean the same version
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'
name=${2:-} dir=${3:-} release=
case $name in
four) commit=73d6123931ffd79af5d82c90701ba2ec872a9670 version=2026.12.24.4 series=${KERNEL_SERIES:-} ;;
before) commit=bc1776b755d0e81b8873cf7c8116c8a627492aea version=2026.12.24.7 series= ;;
*) sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac

# The name of the last published release. Drafts, and tags whose release never came, do not count: no NAS has them
last_release() {
	local answer code
	answer=$(mktemp)
	code=$(curl -sS --retry 5 --retry-all-errors --connect-timeout 20 -o "$answer" -w '%{http_code}' -H 'Accept: application/vnd.github+json' \
		${GH_TOKEN:+-H "Authorization: Bearer $GH_TOKEN"} "${GITHUB_API_URL:-https://api.github.com}/repos/${GITHUB_REPOSITORY:?}/releases/latest")
	case $code in
	200) python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["tag_name"])' "$answer" ;;
	404) ;;
	*) echo "GitHub answers $code" >&2; return 1 ;;
	esac
}
if [ "$name" = before ]; then
	if [ "$1" = keys ]; then release=$(last_release) || failed "Version before" "GitHub does not say which release is the last one"; else release=${LAST_RELEASE:-}; fi
	[[ $release =~ ^(v[0-9]+(\.[0-9]+){1,2}(-beta\.[0-9]+)?)?$ ]] || failed "Version before" "a release with a strange name: $release"
fi

# Its files, checked with the keys that every NAS knows
published() {
	local t base=https://github.com/$GITHUB_REPOSITORY/releases/download/$release key good=
	t=$(mktemp -d)
	for f in "feathernas-$release.uimg" SHA256SUMS SHA256SUMS.sig; do
		curl --proto '=https' -sSfL --retry 5 --retry-all-errors --connect-timeout 20 -o "$t/$f" "$base/$f" || failed "Version before" "$release has no $f"
	done
	while read -r key; do
		# The head of an Ed25519 key in DER form, then its 32 bytes
		python3 -c 'import sys; sys.stdout.buffer.write(bytes.fromhex("302a300506032b6570032100" + sys.argv[1]))' "$key" > "$t/pub"
		! openssl pkeyutl -verify -pubin -keyform DER -inkey "$t/pub" -rawin -in "$t/SHA256SUMS" -sigfile "$t/SHA256SUMS.sig" > /dev/null 2>&1 || good=1
	done < <(grep -xE '[0-9a-f]{64}' "$repo/rootfs/update.pub")
	[ "$good" ] || failed "Version before" "the signature of $release does not fit a key in rootfs/update.pub"
	(cd "$t" && grep -E "^[0-9a-f]{64} [ *]feathernas-$release\.uimg\$" SHA256SUMS | sha256sum -c --quiet -) || failed "Version before" "the image of $release is damaged"
	python3 "$repo/.github/scripts/system-of.py" "$t/feathernas-$release.uimg" "$1/rootfs.cpio" "$1/feather-release" || failed "Version before" "there is no system in the image of $release"
	rm -r "$t"
}

case $1 in
keys)
	echo "release=$release"
	if [ -n "$release" ]; then echo "key=$release"; echo "how=release"; else echo "key=${commit:0:12}"; echo "how=build"; fi
	# The emulator's kernel only has the patches of $series
	patches="kernel/patches/fixes"
	for s in $series; do if [ "$s" = all ]; then patches=kernel/patches; else patches="$patches kernel/patches/$s"; fi; done
	# shellcheck disable=SC2086 # a list
	from=$(git -C "$repo" ls-files -s kernel/qemu-armv5.config $patches scripts/build-kernel-qemu.sh tests/qemu-extra.config boot/pc/mkimage.py \
		rootfs/{versions,kernel-tree,image}.sh .github/build.env .github/scripts/{deps,image,kernel-source,older}.sh .github/scripts/system-of.py rootfs/update.pub | grep -vE '\.md$|/tests/')
	with=$(bash "$repo/.github/scripts/deps.sh" image versions)
	[ -n "$with" ] || failed "Older version" "apt does not say which compiler there is"
	echo "image=$(echo "$name $commit $release $series ${BUILD_CONTAINER:-} $from $with" | sha256sum | cut -c 1-20)"
	;;
get)
	mkdir -p "$dir"
	t=$(mktemp -d) have=false
	if [ "$(python3 "$repo/.github/scripts/artifacts.py" get "older-$name-$4" "$t")" = 1 ] && [ -s "$t/1/$name.uimg" ]; then mv "$t/1/$name.uimg" "$dir/" && have=true; fi
	echo "have=$have"
	;;
system)
	mkdir -p "$dir"
	if [ -n "$release" ]; then published "$dir"; exit 0; fi
	git -C "$repo" cat-file -e "$commit^{commit}" 2> /dev/null || { not_tested "Update from $version" "commit ${commit:0:12} is not in the history"; exit 0; }
	tree=/root/older
	git -C "$repo" worktree add -f --detach "$tree" "$commit" > /dev/null 2>&1
	# Its own sources and build scripts, driven by today's steps
	rm -rf "$tree/.github" && cp -R "$repo/.github" "$tree/"
	export VERSION=$version
	bash "$tree/.github/scripts/web.sh" arm "$WEB_DIST"
	bash "$tree/.github/scripts/image.sh" system
	cp "$OUT/rootfs.cpio" "$WORK/br/target/etc/feather-release" "$dir/"
	;;
emulator)
	[ -s "$dir/rootfs.cpio" ] || exit 0 # said above
	# shellcheck disable=SC2086 # a list
	bash "$repo/.github/scripts/kernel-source.sh" "$KERNEL_SRC" $series
	bash "$repo/.github/scripts/image.sh" emulator-kernel
	w=$WORK/older
	mkdir -p "$w/br/target/etc" "$w/out"
	cp "$dir/feather-release" "$w/br/target/etc/"
	cp "$dir/rootfs.cpio" "$w/out/"
	WORK=$w OUT=$w/out bash "$repo/rootfs/image.sh" "$KERNEL_SRC" "$KERNEL_QEMU" arm/versatile-pb.dtb "$dir/$name.uimg" || failed "Older version" "the emulator image does not build"
	passed "Older version for the update tests" "$(sed -n 's/^VERSION=//p' "$dir/feather-release")${release:+, published as $release}, $(stat -c %s "$dir/$name.uimg") bytes"
	;;
esac
