#!/bin/bash
# release-draft.sh DIR RELEASE VERSION     a draft on GitHub, which only the owner can see. Needs GH_TOKEN
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
dir=$1 release=$2 version=$3
cd "$repo" || exit
tmp=$(mktemp -d)
# Inside, everything has the version. The files carry the name that people see
mv "$dir/feathernas-$version.uimg" "$tmp/feathernas-$release.uimg"
mv "$dir/feathernas-$version-sources.tar" "$tmp/feathernas-$release-sources.tar"
for p in $(parts); do
	for f in "$p.tar.xz" "$p-sources.tar"; do [ -s "$dir/$f" ] || failed "Draft" "$f is missing"; done
	mv "$dir/$p.tar.xz" "$tmp/feathernas-$p-$release.tar.xz"
	mv "$dir/$p-sources.tar" "$tmp/feathernas-$p-$release-sources.tar"
done
for f in report.md sizes.txt packages.json build-info.txt; do
	[ -s "$dir/$f" ] || failed "Draft" "$f is missing"
	mv "$dir/$f" "$tmp/"
done
(cd "$tmp" && sums=$(sha256sum -- *) && echo "$sums" > SHA256SUMS)
day=$(echo "$version" | cut -d . -f 1-3 | tr . -)
text=$(mktemp)
{
	git for-each-ref --format='%(contents)' "refs/tags/$release" | sed '/^-----BEGIN [A-Z ]*SIGNATURE-----/,$d'
	cat <<-T

		Built $(LC_ALL=C date -u -d "$day" '+%-d %B %Y'), version $version. [All changes](https://github.com/${GITHUB_REPOSITORY:?}/blob/$release/CHANGELOG.md).

		| File | For |
		|---|---|
		| \`feathernas.img\` | the update, signed. The NAS finds it by itself |
		| \`feathernas-$release.uimg\` | the same system without signature, for a first [installation](https://github.com/$GITHUB_REPOSITORY/blob/$release/docs/install.md) |
		| \`feathernas-$release-sources.tar\` | source and licences of everything in it |
	T
	for p in $(parts); do
		case $p in torrents) what=Downloads ;; *) what=${p^} ;; esac # what people call it
		cat <<-T
			| \`feathernas-$p.part\` | the program for $what, signed. The NAS loads it when somebody switches $what on |
			| \`feathernas-$p-$release.tar.xz\`, \`feathernas-$p-$release-sources.tar\` | the same without signature, and source and licences of everything in it |
		T
	done
	cat <<-T
		| \`report.md\` | results of the emulator tests. No numbers in it are from a real NAS |
		| \`SHA256SUMS\`, \`SHA256SUMS.sig\`, \`update.pub.pem\` | to [check the files](https://github.com/$GITHUB_REPOSITORY/blob/$release/docs/releases.md#what-a-release-contains) by hand |
		| \`build-info.txt\`, \`packages.json\`, \`sizes.txt\` | what is inside and what it was built with |
	T
} > "$text"
if gh release view "$release" > /dev/null 2>&1; then failed "Draft" "there is a release $release already"; fi
gh release create "$release" --verify-tag --draft --title "featherNAS $release" --notes-file "$text" "$tmp"/*
have=$(gh release view "$release" --json assets --jq '[.assets[] | select(.state == "uploaded")] | length')
want=$(find "$tmp" -type f | wc -l)
[ "$have" = "$want" ] || failed "Draft" "only $have of $want files arrived"
passed "Draft" "$release is ready. It is not signed and nobody else can see it. Next, on the owner's PC: scripts/release-sign.sh $release KEYFILE"
