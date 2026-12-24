#!/bin/bash
# release-check.sh     may this tag become a release? Prints version= for the next jobs
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
output=${GITHUB_OUTPUT:-/dev/stdout}
if [ "${GITHUB_REF_TYPE:-tag}" != tag ]; then
	version=$(date -u +%Y.%m.%d)
	echo "version=$version" >> "$output"
	note "Rehearsal" "not started by a version tag: version $version is built and tested, and no draft is made"
	exit 0
fi
tag=${GITHUB_REF_NAME:?}
version=${tag#v}
[[ $version =~ ^20[0-9]{2}\.[0-9]{2}\.[0-9]{2}([.][0-9]+)?$ ]] || failed "Version" "the tag $tag is not like v2026.12.24 or v2026.12.24.1"
date -d "${version:0:4}-${version:5:2}-${version:8:2}" > /dev/null 2>&1 || failed "Version" "$version is not a date"
git merge-base --is-ancestor HEAD origin/main || failed "Tag" "$tag is not on the branch main. Only what was merged there may be released"
latest=$(gh release list --limit 1 --exclude-drafts --exclude-pre-releases --json tagName --jq '.[0].tagName // empty')
if [ -n "$latest" ] && [ "$(printf '%s\n' "${latest#v}" "$version" | sort -V | tail -n 1)" != "$version" ]; then
	failed "Version" "$version is not newer than the published ${latest#v}. The NAS would not take it"
fi
grep -qxE '[0-9a-f]{64}' rootfs/update.pub || failed "Public key" "rootfs/update.pub is missing or not a key, so the image could never be updated. See docs/releases.md"
echo "version=$version" >> "$output"
passed "Tag" "version $version"
