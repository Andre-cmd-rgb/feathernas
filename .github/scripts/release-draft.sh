#!/bin/bash
# release-draft.sh DIR VERSION     a draft on GitHub, which only the owner can see. Needs GH_TOKEN
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
dir=$1 version=$2 tag=v$2
cd "$repo" || exit
tmp=$(mktemp -d)
for f in "feathernas-$version.uimg" "feathernas-$version-sources.tar" report.md sizes.txt packages.json build-info.txt; do
	[ -s "$dir/$f" ] || failed "Draft" "$f is missing"
	mv "$dir/$f" "$tmp/"
done
(cd "$tmp" && sums=$(sha256sum -- *) && echo "$sums" > SHA256SUMS)
text=$(mktemp)
{
	git for-each-ref --format='%(contents)' "refs/tags/$tag" | sed '/^-----BEGIN PGP SIGNATURE-----/,$d'
	cat <<-T

		| File | For |
		|---|---|
		| \`feathernas.img\` | the update, signed. The NAS finds it by itself |
		| \`feathernas-$version.uimg\` | the same system without signature, for a first installation |
		| \`feathernas-$version-sources.tar\` | source and licences of everything in it |
		| \`report.md\` | results of the emulator tests. No numbers in it are from a real NAS |
		| \`SHA256SUMS\`, \`SHA256SUMS.sig\`, \`update.pub.pem\` | to check the files by hand, see docs/releases.md |
		| \`build-info.txt\`, \`packages.json\`, \`sizes.txt\` | what is inside and what it was built with |
	T
} > "$text"
if gh release view "$tag" > /dev/null 2>&1; then failed "Draft" "there is a release $tag already"; fi
gh release create "$tag" --verify-tag --draft --title "featherNAS $version" --notes-file "$text" "$tmp"/*
have=$(gh release view "$tag" --json assets --jq '[.assets[] | select(.state == "uploaded")] | length')
want=$(find "$tmp" -type f | wc -l)
[ "$have" = "$want" ] || failed "Draft" "only $have of $want files arrived"
passed "Draft" "$tag is ready. It is not signed and nobody else can see it. Next, on the owner's PC: scripts/release-sign.sh $version KEYFILE"
