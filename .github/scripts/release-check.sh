#!/bin/bash
# release-check.sh     may this tag become a release? Prints release= and version= for the next jobs
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
output=${GITHUB_OUTPUT:-/dev/stdout}
# The boxes in docs/releases.md that nobody has ticked yet
open=$(sed -n '/^## Open before the next release/,/^## Make a release/p' docs/releases.md | grep -c '^- \[ \]' || true)
if [ "${GITHUB_REF_TYPE:-tag}" != tag ]; then
	version=$(date -u +%Y.%m.%d)
	printf 'release=\nversion=%s\n' "$version" >> "$output"
	note "Rehearsal" "not started by a tag: version $version is built and tested, and no draft is made"
	[ "$open" = 0 ] || note "Not yet a release" "$open open under \"Open before the next release\" in docs/releases.md"
	exit 0
fi
tag=${GITHUB_REF_NAME:?}
got=$(bash scripts/release-version.sh "$tag" 2>&1) || failed "Tag" "$got"
version=${got##*version=}
# The NAS shows the first line of the text. sign.sh cuts it and replaces what does not fit into its header: better to know that now
news=$(git for-each-ref --format='%(contents:subject)' "refs/tags/$tag")
[ "$(printf %s "$news" | LC_ALL=C tr -dc ' !#-[]-~')" = "$news" ] && [ ${#news} -le 130 ] ||
	failed "News" "the first line of the text of $tag is what the NAS shows. It has ${#news} letters, 130 fit, and only plain ones, without quotes and backslashes: $news"
git merge-base --is-ancestor HEAD origin/main || failed "Tag" "$tag is not on the branch main. Only what was merged there may be released"
latest=$(gh release list --limit 1 --exclude-drafts --exclude-pre-releases --json tagName --jq '.[0].tagName // empty')
if [ -n "$latest" ]; then
	last=$(gh release download "$latest" -p build-info.txt -O - | awk '$1 == "version" {print $2; exit}')
	# A beta comes before the version that it leads to. "sort -V" knows that only with "~" in place of "-"
	[ "$latest" != "$tag" ] && [ "$(printf '%s\n' "$latest" "$tag" | tr - '~' | sort -V | tail -n 1 | tr '~' -)" = "$tag" ] || failed "Tag" "$tag is not higher than the published $latest"
	[ -n "$last" ] && [ "$last" != "$version" ] && [ "$(printf '%s\n' "$last" "$version" | sort -V | tail -n 1)" = "$version" ] ||
		failed "Tag" "version $version inside is not newer than $last of $latest. Is the clock of the PC right?"
fi
grep -q "^## Open before the next release" docs/releases.md || failed "Open points" "docs/releases.md has no part \"Open before the next release\" any more"
[ "$open" = 0 ] || failed "Open points" "$open open under \"Open before the next release\" in docs/releases.md. They have to be done and ticked on main first"
grep -qE "^## ${tag//./[.]}([ ,]|\$)" CHANGELOG.md || failed "Changelog" "CHANGELOG.md has no part \"## $tag\". Give the part \"Next\" this name on main, then tag that commit"
grep -qxE '[0-9a-f]{64}' rootfs/update.pub || failed "Public key" "rootfs/update.pub is missing or not a key, so the image could never be updated. See docs/releases.md"
grep -q RELEASE rootfs/post-build.sh && grep -q 'release=' rootfs/sign.sh || failed "Release names" "rootfs/post-build.sh and rootfs/sign.sh do not know them yet"
echo "$got" >> "$output"
passed "Tag" "$tag, version $version inside"
