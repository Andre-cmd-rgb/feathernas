#!/bin/bash
# Signs and publishes a release. For the owner's PC, in Git Bash. The key never leaves this computer.
#
#   scripts/release-sign.sh VERSION KEYFILE [IMAGE]
#       VERSION   of the draft that the workflow "Release" made, for example 2026.12.24.5
#       KEYFILE   the private key, for example on a USB stick
#       IMAGE     the same version built on this PC (scripts/release-build.sh). Without it, it is built now
#                 in WSL "nas-build", which takes about an hour
#   Downloads the draft, compares its image byte for byte with the one built here, signs it, uploads the
#   signed file, and publishes after a question. Stops at the first thing that is not right.
#
#   scripts/release-sign.sh --files FOLDER VERSION KEYFILE NEWS
#       only makes and checks the signed files in FOLDER. Contacts nobody. Linux only (openssl for Windows
#       cannot read the key from a pipe), so the script itself does this part in WSL
#
# Needs git and gh (signed in) in Git Bash, and WSL "nas-build" (Debian 13).
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
repo=Andre-cmd-rgb/feathernas
stop() { echo "STOPPED: $*" >&2; exit 1; }
usage() { sed -n '4,16s/^# \{0,1\}//p' "$0" >&2; exit 2; }
key() { echo "$FEATHER_SIGNING_KEY"; }
hex() { od -An -v -tx1 | tr -d ' \n'; }

# Makes feathernas.img, SHA256SUMS, SHA256SUMS.sig and update.pub.pem in FOLDER
sign_files() { # FOLDER VERSION NOTES PUBLIC (keys the NAS trusts, one per line), the key is in FEATHER_SIGNING_KEY
	local dir=$1 version=$2 notes=$3 want=$4 image=$1/feathernas-$2.uimg public size sums t
	[ -s "$image" ] || stop "$image is missing"
	[ "$(head -c 64 "$image" | tail -c 32 | tr -d '\0')" = "feathernas-$version" ] || stop "the image inside is not version $version"
	openssl pkey -in <(key) -pubout -out "$dir/update.pub.pem" 2> /dev/null || stop "that is not a private key in PEM form"
	public=$(openssl pkey -pubin -in "$dir/update.pub.pem" -outform DER | tail -c 32 | hex)
	grep -qx "$public" <<< "$want" || stop "this key is not in rootfs/update.pub. No NAS would accept the update"
	bash "$here/rootfs/sign.sh" "$image" "$dir/feathernas.img" "$notes" > /dev/null

	# Read it back the way the NAS does: signature of the header, then the content
	t=$(mktemp -d)
	head -c 512 "$dir/feathernas.img" | tr -d '\0' > "$t/head"
	sed '/^signature=/d' "$t/head" > "$t/signed"
	sed -n 's/^signature=//p' "$t/head" | sed 's/../\\x&/g' | xargs -0 printf '%b' | head -c 64 > "$t/sig"
	openssl pkeyutl -verify -pubin -inkey "$dir/update.pub.pem" -rawin -in "$t/signed" -sigfile "$t/sig" > /dev/null || stop "the signature is wrong"
	size=$(stat -c %s "$image")
	grep -qx "version=$version" "$t/signed" && grep -qx "bytes=$size" "$t/signed" || stop "the signed header is wrong"
	tail -c +513 "$dir/feathernas.img" | cmp - "$image" || stop "the signed file holds another image"
	grep -qx "sha512=$(sha512sum < "$image" | cut -d ' ' -f 1)" "$t/signed" || stop "the checksum in the header is wrong"
	rm -rf "$t"

	rm -f "$dir/SHA256SUMS" "$dir/SHA256SUMS.sig"
	sums=$(cd "$dir" && sha256sum -- * | sed 's/ \*/  /')
	echo "$sums" > "$dir/SHA256SUMS"
	openssl pkeyutl -sign -rawin -inkey <(key) -in "$dir/SHA256SUMS" -out "$dir/SHA256SUMS.sig"
	echo "signed: feathernas.img, version $version, key ${public:0:16}..."
}

if [ "${1:-}" = --files ]; then
	[ $# = 5 ] || usage
	[ "$(uname -o)" != Msys ] || stop "this part needs Linux, for example WSL"
	FEATHER_SIGNING_KEY=$(cat "$4") && export FEATHER_SIGNING_KEY
	sign_files "$2" "$3" "$5" "${EXPECT_PUBLIC:-$(tr -d ' \r' < "$here/rootfs/update.pub")}"
	exit
fi
[ $# = 2 ] || [ $# = 3 ] || usage
version=$1 key=$2 own=${3:-} tag=v$1
[[ $version =~ ^20[0-9]{2}\.[0-9]{2}\.[0-9]{2}([.][0-9]+)?$ ]] || stop "$version is not like 2026.12.24 or 2026.12.24.1"
[ -s "$key" ] || stop "$key does not exist"
case $(cd "$(dirname "$key")" && pwd)/ in "$here"/*) stop "keep the key outside the project folder" ;; esac

# The tag must have been made on this PC. If it came from GitHub, a stolen account could have put it there
commit=$(git -C "$here" rev-parse -q --verify "refs/tags/$tag^{commit}") || stop "there is no tag $tag on this PC. Only sign what you tagged here yourself"
there=$(git -C "$here" ls-remote origin "refs/tags/$tag" | cut -f 1)
[ "$there" = "$(git -C "$here" rev-parse "refs/tags/$tag")" ] || stop "the tag $tag on GitHub is missing or is not the one made here"
public=$(git -C "$here" show "$commit:rootfs/update.pub" | tr -d ' \r')
notes=$(git -C "$here" for-each-ref --format='%(contents:subject)' "refs/tags/$tag")
[ "$(gh release view "$tag" -R $repo --json isDraft --jq .isDraft)" = true ] || stop "$tag is not a draft. Published already?"

work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT
mkdir "$work/draft" "$work/own"
echo "Downloading the draft ..."
gh release download "$tag" -R $repo -D "$work/draft"
(cd "$work/draft" && sha256sum -c --quiet SHA256SUMS) || stop "a file of the draft is damaged"
grep -qE "^commit +$commit$" "$work/draft/build-info.txt" || stop "the draft was built from another commit than $tag"

distro=${FEATHER_WSL:-nas-build}
in_wsl() { MSYS_NO_PATHCONV=1 wsl.exe -d "$distro" -u root -e "$@"; }
# C:\... as WSL sees it. Without /dev/null, wsl.exe swallows what is typed for the question below
linux() { in_wsl wslpath -a "$(cygpath -w "$1")" < /dev/null | tr -d '\r'; }
if [ -z "$own" ]; then
	echo "Building the same version here, about an hour ..."
	in_wsl bash "$(linux "$here")/scripts/release-build.sh" "$version" "$(linux "$work/own")" < /dev/null
	own=$work/own/feathernas-$version.uimg
fi
cmp "$own" "$work/draft/feathernas-$version.uimg" || stop "GitHub's image and the one built here are different. Do not publish. Compare the two build-info.txt first: other package versions can be the reason"
echo "GitHub's image is byte for byte the one built here."

# The key goes through a pipe into WSL, not into a file there
in_wsl env EXPECT_PUBLIC="$public" bash "$(linux "$here")/scripts/release-sign.sh" --files "$(linux "$work/draft")" "$version" /dev/stdin "$notes" < "$key"
echo
echo "Version  $version, commit ${commit:0:12}"
echo "News     $notes"
echo "Files    $(cd "$work/draft" && ls | tr '\n' ' ')"
read -r -p "Publish it for every NAS? Type the version: " answer || answer=
[ "$answer" = "$version" ] || stop "nothing was published. The draft is still there"
gh release upload "$tag" -R $repo --clobber "$work/draft"/{feathernas.img,SHA256SUMS,SHA256SUMS.sig,update.pub.pem}
# What arrived must be what was signed
gh release view "$tag" -R $repo --json assets --jq '.assets[] | (.digest | sub("^sha256:"; "")) + "  " + .name' | sort > "$work/there"
(cd "$work/draft" && sha256sum -- * | sed 's/ \*/  /' | sort) > "$work/here"
diff "$work/here" "$work/there" || stop "GitHub does not have the same files. The draft is not published"
gh release edit "$tag" -R $repo --draft=false --latest
echo "Published: https://github.com/$repo/releases/tag/$tag"
