#!/bin/bash
# Signs and publishes a release. For the owner's PC, in Git Bash. The key never leaves this computer.
#
#   scripts/release-sign.sh RELEASE KEYFILE [IMAGE]
#       RELEASE   the tag of the draft that the workflow "Release" made, for example v1.0.0-beta.1
#       KEYFILE   the private key, for example on a USB stick
#       IMAGE     the same release built on this PC (scripts/release-build.sh). Without it, it is built now
#                 in WSL "nas-build", which takes about an hour
#   Downloads the draft, compares its image byte for byte with the one built here, signs it, uploads the
#   signed file, and publishes after a question. Stops at the first thing that is not right.
#
#   scripts/release-sign.sh --files FOLDER IMAGE RELEASE VERSION KEYFILE NEWS
#       only makes and checks the signed files in FOLDER. Contacts nobody. Linux only (openssl for Windows
#       cannot read the key from a pipe), so the script itself does this part in WSL
#
# Needs git and gh (signed in) in Git Bash, and WSL "nas-build" (Debian 13).
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
repo=Andre-cmd-rgb/feathernas
stop() { echo "STOPPED: $*" >&2; exit 1; }
usage() { sed -n '4,16s/^# \{0,1\}//p' "$0" >&2; exit 2; }
key() { echo "$FEATHER_SIGNING_KEY"; }
hex() { od -An -v -tx1 | tr -d ' \n'; }

# Makes feathernas.img, SHA256SUMS, SHA256SUMS.sig and update.pub.pem in FOLDER. The key is in FEATHER_SIGNING_KEY.
# KEYS: the public keys that the NAS trusts, one per line
sign_files() { # FOLDER IMAGE RELEASE VERSION NEWS KEYS
	local dir=$1 image=$1/$2 release=$3 version=$4 news=$5 keys=$6 public sums t
	[ -s "$image" ] || stop "$image is missing"
	[ "$(head -c 64 "$image" | tail -c 32 | tr -d '\0')" = "feathernas-$version" ] || stop "the image inside is not version $version"
	openssl pkey -in <(key) -pubout -out "$dir/update.pub.pem" 2> /dev/null || stop "that is not a private key in PEM form"
	public=$(openssl pkey -pubin -in "$dir/update.pub.pem" -outform DER | tail -c 32 | hex)
	grep -qx "$public" <<< "$keys" || stop "this key is not in rootfs/update.pub. No NAS would accept the update"
	bash "$here/rootfs/sign.sh" "$image" "$dir/feathernas.img" "$news" "$release" > /dev/null

	# Read it back the way the NAS does: signature of the header, then the content
	t=$(mktemp -d)
	head -c 512 "$dir/feathernas.img" | tr -d '\0' > "$t/head"
	sed '/^signature=/d' "$t/head" > "$t/signed"
	sed -n 's/^signature=//p' "$t/head" | sed 's/../\\x&/g' | xargs -0 printf '%b' | head -c 64 > "$t/sig"
	openssl pkeyutl -verify -pubin -inkey "$dir/update.pub.pem" -rawin -in "$t/signed" -sigfile "$t/sig" > /dev/null || stop "the signature is wrong"
	has() { grep -qxF "$1" "$t/signed" || stop "the signed header has no line $1"; }
	has "version=$version"
	has "bytes=$(stat -c %s "$image")"
	has "sha512=$(sha512sum < "$image" | cut -d ' ' -f 1)"
	[ -z "$release" ] || has "release=$release"
	tail -c +513 "$dir/feathernas.img" | cmp - "$image" || stop "the signed file holds another image"
	rm -rf "$t"

	rm -f "$dir/SHA256SUMS" "$dir/SHA256SUMS.sig"
	sums=$(cd "$dir" && sha256sum -- * | sed 's/ \*/  /')
	echo "$sums" > "$dir/SHA256SUMS"
	openssl pkeyutl -sign -rawin -inkey <(key) -in "$dir/SHA256SUMS" -out "$dir/SHA256SUMS.sig"
	echo "signed: feathernas.img, ${release:-no release name}, version $version, key ${public:0:16}..."
}

if [ "${1:-}" = --files ]; then
	[ $# = 7 ] || usage
	[ "$(uname -o)" != Msys ] || stop "this part needs Linux, for example WSL"
	FEATHER_SIGNING_KEY=$(cat "$6") && export FEATHER_SIGNING_KEY
	sign_files "$2" "$3" "$4" "$5" "$7" "${EXPECT_PUBLIC:-$(tr -d ' \r' < "$here/rootfs/update.pub")}"
	exit
fi
[ $# = 2 ] || [ $# = 3 ] || usage
release=$1 key=$2 own=${3:-}
[ -s "$key" ] || stop "$key does not exist"
case $(cd "$(dirname "$key")" && pwd)/ in "$here"/*) stop "keep the key outside the project folder" ;; esac

# The tag must have been made on this PC. If it came from GitHub, a stolen account could have put it there
got=$(bash "$here/scripts/release-version.sh" "$release") || stop "only sign what you tagged on this PC yourself"
version=${got##*version=}
there=$(git -C "$here" ls-remote origin "refs/tags/$release" | cut -f 1)
[ "$there" = "$(git -C "$here" rev-parse "refs/tags/$release")" ] || stop "the tag $release on GitHub is missing or is not the one made here"
commit=$(git -C "$here" rev-parse "refs/tags/$release^{commit}")
keys=$(git -C "$here" show "$commit:rootfs/update.pub" | tr -d ' \r')
news=$(git -C "$here" for-each-ref --format='%(contents:subject)' "refs/tags/$release")
[ "$(gh release view "$release" -R $repo --json isDraft --jq .isDraft)" = true ] || stop "$release is not a draft. Published already?"

work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT
mkdir "$work/draft" "$work/own"
image=feathernas-$release.uimg
# These are made below. If an upload was cut off, some are on GitHub already, perhaps only in part, and SHA256SUMS may be missing
made='feathernas\.img|SHA256SUMS\.sig|update\.pub\.pem'
there() { gh release view "$release" -R $repo --json assets --jq '.assets[] | select(.state == "uploaded") | (.digest | sub("^sha256:"; "")) + "  " + .name'; }
# Has GitHub the same files as the folder here? Without those whose names are $1
same_as_there() {
	there | grep -vE "  (${1:-})\$" | sort > "$work/there"
	(cd "$work/draft" && sha256sum -- * | sed 's/ \*/  /' | sort) > "$work/here"
	diff "$work/here" "$work/there"
}
echo "Downloading the draft ..."
files=()
while read -r _ name; do files+=(-p "$name"); done < <(there | grep -vE "  ($made)\$")
[ ${#files[@]} -gt 0 ] || stop "the draft has no files"
gh release download "$release" -R $repo -D "$work/draft" "${files[@]}"
same_as_there "$made" || stop "a file of the draft is damaged"
# Everything that the workflow puts there, see release-draft.sh. Without it the release would be incomplete, and its sources belong to it
for f in "$image" "feathernas-$release-sources.tar" report.md sizes.txt packages.json build-info.txt; do
	[ -s "$work/draft/$f" ] || stop "the draft is incomplete, it has no $f. Was the run Release green? Else delete the draft and see docs/releases.md"
done
[ ! -e "$work/draft/SHA256SUMS" ] || (cd "$work/draft" && grep -vE " [ *]($made)\$" SHA256SUMS | sha256sum -c --quiet -) || stop "a file of the draft is damaged"
for line in "commit +$commit" "release +${release//./[.]}" "version +${version//./[.]}"; do
	grep -qxE "$line" "$work/draft/build-info.txt" || stop "the draft was not built from this tag: build-info.txt has no \"${line/ +/ }\""
done

distro=${FEATHER_WSL:-nas-build}
in_wsl() { MSYS_NO_PATHCONV=1 wsl.exe -d "$distro" -u root -e "$@"; }
# C:\... as WSL sees it. A busy WSL sometimes does not answer at first. Without /dev/null, wsl.exe swallows what is
# typed for the question below
linux() {
	local p
	for _ in 1 2 3 4 5 6; do
		p=$(in_wsl wslpath -a "$(cygpath -w "$1")" < /dev/null 2> /dev/null | tr -d '\r\0') || true
		case $p in /*) echo "$p"; return ;; esac
		sleep 5
	done
	stop "WSL \"$distro\" does not answer"
}
project=$(linux "$here") draft=$(linux "$work/draft") built=$(linux "$work/own")
if [ -z "$own" ]; then
	echo "Building the same release here, about an hour ..."
	in_wsl bash "$project/scripts/release-build.sh" "$release" "$built" < /dev/null
	own=$work/own/feathernas-$version.uimg
fi
cmp "$own" "$work/draft/$image" || stop "GitHub's image and the one built here are different. Do not publish. Compare the two build-info.txt first: other package versions can be the reason"
echo "GitHub's image is byte for byte the one built here."

# The key goes through a pipe into WSL, not into a file there
for _ in 1 2 3 4; do
	r=0
	in_wsl env EXPECT_PUBLIC="$keys" bash "$project/scripts/release-sign.sh" --files "$draft" "$image" "$release" "$version" /dev/stdin "$news" < "$key" || r=$?
	[ $r != 0 ] || break
	[ $r != 1 ] || exit 1 # a real reason, it was said above. Anything else is WSL itself
	sleep 5
done
[ -s "$work/draft/feathernas.img" ] && [ -s "$work/draft/SHA256SUMS.sig" ] || stop "it was not signed"
echo
echo "Release  $release, version $version, commit ${commit:0:12}"
echo "News     $news"
echo "Files    $(cd "$work/draft" && ls | tr '\n' ' ')"
read -r -p "Publish it for every NAS? Type the name of the release: " answer || answer=
[ "$answer" = "$release" ] || stop "nothing was published. The draft is still there"
gh release upload "$release" -R $repo --clobber "$work/draft"/{feathernas.img,SHA256SUMS,SHA256SUMS.sig,update.pub.pem}
# What arrived must be what was signed
same_as_there || stop "GitHub does not have the same files. The draft is not published. Give the same command again"
gh release edit "$release" -R $repo --draft=false --latest
echo "Published: https://github.com/$repo/releases/tag/$release"
