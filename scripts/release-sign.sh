#!/bin/bash
# Signs and publishes a release. For the owner's PC, in Git Bash. The key never leaves this computer.
#
#   scripts/release-sign.sh RELEASE KEYFILE [IMAGE]
#       RELEASE   the tag of the draft that the workflow "Release" made, for example v1.0.0-beta.1
#       KEYFILE   the private key, for example on a USB stick
#       IMAGE     the same release built on this PC (scripts/release-build.sh), with its parts beside it.
#                 Without it, all are built now in WSL "nas-build", which takes about an hour and a half
#   Downloads the draft, compares the image and each part byte for byte with those built here, signs them, uploads the
#   signed files, and publishes after a question. Stops at the first thing that is not right. Which parts a release has
#   (Downloads, Tailscale), its tag says: up to v1.1.0 it is only one
#
#   scripts/release-sign.sh --files FOLDER IMAGE RELEASE VERSION KEYFILE NEWS
#       only makes and checks the signed files in FOLDER. Contacts nobody. Linux only (openssl for Windows
#       cannot read the key from a pipe), so the script itself does this part in WSL. Its parts: PART_KINDS,
#       for example "tailscale-1 torrents-1", else those of this folder
#
# Needs git and gh (signed in) in Git Bash, and WSL "nas-build" (Debian 13).
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
repo=Andre-cmd-rgb/feathernas
stop() { echo "STOPPED: $*" >&2; exit 1; }
usage() { sed -n '4,18s/^# \{0,1\}//p' "$0" >&2; exit 2; }
key() { echo "$FEATHER_SIGNING_KEY"; }
hex() { od -An -v -tx1 | tr -d ' \n'; }

# Reads a signed file back the way the NAS does: the signature of the header, its lines, then the content
read_back() { # KEY SIGNED CONTENT LINE...
	local public=$1 signed=$2 content=$3 name=${2##*/} t line
	shift 3
	t=$(mktemp -d)
	head -c 512 "$signed" | tr -d '\0' > "$t/head"
	sed '/^signature=/d' "$t/head" > "$t/signed"
	sed -n 's/^signature=//p' "$t/head" | sed 's/../\\x&/g' | xargs -0 printf '%b' | head -c 64 > "$t/sig"
	openssl pkeyutl -verify -pubin -inkey "$public" -rawin -in "$t/signed" -sigfile "$t/sig" > /dev/null || stop "the signature of $name is wrong"
	for line in "bytes=$(stat -c %s "$content")" "sha512=$(sha512sum < "$content" | cut -d ' ' -f 1)" "$@"; do
		grep -qxF "$line" "$t/signed" || stop "the signed header of $name has no line $line"
	done
	tail -c +513 "$signed" | cmp - "$content" || stop "$name holds something else"
	rm -rf "${t:?}"
}

# Makes feathernas.img, SHA256SUMS, SHA256SUMS.sig and update.pub.pem in FOLDER, and feathernas-PART.part for each part. Its content
# lies beside the image: feathernas-PART-NAME.tar.xz for feathernas-NAME.uimg. The key is in FEATHER_SIGNING_KEY.
# KEYS: the public keys that the NAS trusts, one per line. KINDS: what parts/PART/kind says, for example "tailscale-1 torrents-1"
sign_files() { # FOLDER IMAGE RELEASE VERSION NEWS KEYS KINDS
	local dir=$1 image=$1/$2 release=$3 version=$4 news=$5 keys=$6 kinds=$7 public sums kind part content name=${2#feathernas-} done=
	[ -s "$image" ] || stop "$image is missing"
	[ "$(head -c 64 "$image" | tail -c 32 | tr -d '\0')" = "feathernas-$version" ] || stop "the image inside is not version $version"
	openssl pkey -in <(key) -pubout -out "$dir/update.pub.pem" 2> /dev/null || stop "that is not a private key in PEM form"
	public=$(openssl pkey -pubin -in "$dir/update.pub.pem" -outform DER | tail -c 32 | hex)
	grep -qx "$public" <<< "$keys" || stop "this key is not in rootfs/update.pub. No NAS would accept the update"
	bash "$here/rootfs/sign.sh" "$image" "$dir/feathernas.img" "$news" "$release" > /dev/null
	read_back "$dir/update.pub.pem" "$dir/feathernas.img" "$image" "FEATHERNAS-IMAGE 1" "version=$version" ${release:+"release=$release"}
	# The same version as the image: a NAS takes no part that is older than its system
	for kind in $kinds; do
		part=${kind%-*} content=$dir/feathernas-${kind%-*}-${name%.uimg}.tar.xz
		[ -s "$content" ] || stop "the part $part is missing"
		bash "$here/rootfs/sign.sh" --part "$kind" "$version" "$content" "$dir/feathernas-$part.part" > /dev/null || stop "the part $part was not signed"
		read_back "$dir/update.pub.pem" "$dir/feathernas-$part.part" "$content" "FEATHERNAS-PART 1 $kind" "version=$version"
		done="$done feathernas-$part.part ($kind),"
	done

	rm -f "$dir/SHA256SUMS" "$dir/SHA256SUMS.sig"
	sums=$(cd "$dir" && sha256sum -- * | sed 's/ \*/  /')
	echo "$sums" > "$dir/SHA256SUMS"
	openssl pkeyutl -sign -rawin -inkey <(key) -in "$dir/SHA256SUMS" -out "$dir/SHA256SUMS.sig"
	echo "signed: feathernas.img,$done ${release:-no release name}, version $version, key ${public:0:16}..."
}

if [ "${1:-}" = --files ]; then
	[ $# = 7 ] || usage
	[ "$(uname -o)" != Msys ] || stop "this part needs Linux, for example WSL"
	FEATHER_SIGNING_KEY=$(cat "$6") && export FEATHER_SIGNING_KEY
	sign_files "$2" "$3" "$4" "$5" "$7" "${EXPECT_PUBLIC:-$(tr -d ' \r' < "$here/rootfs/update.pub")}" "${PART_KINDS-$(cat "$here"/parts/*/kind 2> /dev/null | tr -d ' \r' | tr '\n' ' ')}"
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
# Its parts, as the tag has them. Every one of them has to be in the draft and in the build made here
parts=$(git -C "$here" ls-tree -r --name-only "$commit" parts | sed -n 's|^parts/\([^/]*\)/kind$|\1|p') || stop "git does not say which parts this release has"
kinds=
for part in $parts; do
	kind=$(git -C "$here" show "$commit:parts/$part/kind" | tr -d ' \r\n')
	[[ $kind =~ ^([a-z]+)-[0-9]+$ ]] && [ "${BASH_REMATCH[1]}" = "$part" ] || stop "parts/$part/kind in this release says \"$kind\", which is not its name and a number"
	kinds="$kinds$kind "
done
news=$(git -C "$here" for-each-ref --format='%(contents:subject)' "refs/tags/$release")
[ "$(gh release view "$release" -R $repo --json isDraft --jq .isDraft)" = true ] || stop "$release is not a draft. Published already?"

work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT
mkdir "$work/draft" "$work/own"
image=feathernas-$release.uimg
# Everything that the workflow puts there, see release-draft.sh
want=("$image" "feathernas-$release-sources.tar" report.md sizes.txt packages.json build-info.txt)
# These are made below. If an upload was cut off, some are on GitHub already, perhaps only in part, and SHA256SUMS may be missing
signed=(feathernas.img) made='feathernas\.img|SHA256SUMS\.sig|update\.pub\.pem'
for part in $parts; do
	want+=("feathernas-$part-$release.tar.xz" "feathernas-$part-$release-sources.tar")
	signed+=("feathernas-$part.part") made="$made|feathernas-$part\.part"
done
there() { gh release view "$release" -R $repo --json assets --jq '.assets[] | select(.state == "uploaded") | (.digest | sub("^sha256:"; "")) + "  " + .name'; }
# Has GitHub the same files as the folder here? Without those whose names are $1
same_as_there() {
	there | grep -vE "  (${1:-})\$" | sort > "$work/there"
	(cd "$work/draft" && sha256sum -- * | sed 's/ \*/  /' | sort) > "$work/here"
	diff "$work/here" "$work/there"
}
echo "Downloading the draft ..."
files=()
while read -r _ name; do
	# All that is there gets our signature, so nobody may have put something beside it
	case " ${want[*]} SHA256SUMS " in *" $name "*) files+=(-p "$name") ;; *) stop "the draft has a file that does not belong to this release: $name. Who has put it there?" ;; esac
done < <(there | grep -vE "  ($made)\$")
[ ${#files[@]} -gt 0 ] || stop "the draft has no files"
gh release download "$release" -R $repo -D "$work/draft" "${files[@]}"
same_as_there "$made" || stop "a file of the draft is damaged"
# Without one of them the release would be incomplete, and its sources belong to it
for f in "${want[@]}"; do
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
	echo "Building the same release here, about an hour and a half ..."
	in_wsl bash "$project/scripts/release-build.sh" "$release" "$built" < /dev/null
	own=$work/own/feathernas-$version.uimg
fi
cmp "$own" "$work/draft/$image" || stop "GitHub's image and the one built here are different. Do not publish. Compare the two build-info.txt first: other package versions can be the reason"
same="the image"
for part in $parts; do
	cmp "$(dirname "$own")/feathernas-$part-$version.tar.xz" "$work/draft/feathernas-$part-$release.tar.xz" || stop "GitHub's part $part and the one built here are different, or there is none here. Do not publish"
	same="$same, the part $part"
done
echo "Byte for byte the same on GitHub and here: $same."

# The key goes through a pipe into WSL, not into a file there
for _ in 1 2 3 4; do
	r=0
	in_wsl env EXPECT_PUBLIC="$keys" PART_KINDS="$kinds" bash "$project/scripts/release-sign.sh" --files "$draft" "$image" "$release" "$version" /dev/stdin "$news" < "$key" || r=$?
	[ $r != 0 ] || break
	[ $r != 1 ] || exit 1 # a real reason, it was said above. Anything else is WSL itself
	sleep 5
done
signed+=(SHA256SUMS SHA256SUMS.sig update.pub.pem)
for f in "${signed[@]}"; do [ -s "$work/draft/$f" ] || stop "it was not signed, $f is missing"; done
echo
echo "Release  $release, version $version, commit ${commit:0:12}"
echo "News     $news"
echo "Files    $(cd "$work/draft" && ls | tr '\n' ' ')"
read -r -p "Publish it for every NAS? Type the name of the release: " answer || answer=
[ "$answer" = "$release" ] || stop "nothing was published. The draft is still there"
gh release upload "$release" -R $repo --clobber "${signed[@]/#/$work/draft/}"
# What arrived must be what was signed
same_as_there || stop "GitHub does not have the same files. The draft is not published. Give the same command again"
gh release edit "$release" -R $repo --draft=false --latest
echo "Published: https://github.com/$repo/releases/tag/$release"
