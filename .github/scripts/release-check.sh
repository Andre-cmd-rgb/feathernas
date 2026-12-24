#!/bin/bash
# release-check.sh     may this tag become a release? Prints release= and version= for the next jobs
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
output=${GITHUB_OUTPUT:-/dev/stdout}
if [ "${GITHUB_REF_TYPE:-tag}" != tag ]; then
	version=$(date -u +%Y.%m.%d)
	printf 'release=\nversion=%s\n' "$version" >> "$output"
	note "Rehearsal" "not started by a tag: version $version is built and tested, and no draft is made"
	exit 0
fi
tag=${GITHUB_REF_NAME:?}
got=$(bash scripts/release-version.sh "$tag" 2>&1) || failed "Tag" "$got"
version=${got##*version=}
git merge-base --is-ancestor HEAD origin/main || failed "Tag" "$tag is not on the branch main. Only what was merged there may be released"
latest=$(gh release list --limit 1 --exclude-drafts --exclude-pre-releases --json tagName --jq '.[0].tagName // empty')
if [ -n "$latest" ]; then
	last=$(gh release download "$latest" -p build-info.txt -O - | awk '$1 == "version" {print $2; exit}')
	[ "$(printf '%s\n' "$latest" "$tag" | sort -V | tail -n 1)" = "$tag" ] || failed "Tag" "$tag is not higher than the published $latest"
	[ -n "$last" ] && [ "$last" != "$version" ] && [ "$(printf '%s\n' "$last" "$version" | sort -V | tail -n 1)" = "$version" ] ||
		failed "Tag" "version $version inside is not newer than $last of $latest. Is the clock of the PC right?"
fi
grep -qxE '[0-9a-f]{64}' rootfs/update.pub || failed "Public key" "rootfs/update.pub is missing or not a key, so the image could never be updated. See docs/releases.md"
grep -q RELEASE rootfs/post-build.sh && grep -q 'release=' rootfs/sign.sh || failed "Release names" "rootfs/post-build.sh and rootfs/sign.sh do not know them yet"
echo "$got" >> "$output"
passed "Tag" "$tag, version $version inside"
