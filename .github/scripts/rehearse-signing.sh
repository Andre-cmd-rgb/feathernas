#!/bin/bash
# rehearse-signing.sh DIR VERSION [PART]     signs a copy of DIR with a throwaway key, the way scripts/release-sign.sh does
# on the owner's PC, and gives the result to the NAS's own checker (feather-tool, built for this computer): the
# one of today, and those of versions that are out there and must still understand a new release
# PART: the part for downloads, if this run has one. Else a small made-up one goes the same way
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
version=$2
# Commit and version. 2026.12.24.x run on the owner's NAS
older="73d6123:2026.12.24.4 9b1d6f2:2026.12.24.7"
tmp=$(mktemp -d)
trap 'rm -rf "${tmp:?}"' EXIT
cd "$repo" || exit
# and the releases before this one, the last three
for tag in $(git -c safe.directory="$repo" -c versionsort.suffix=-beta tag --list 'v[0-9]*' --sort=-version:refname --no-contains HEAD | head -n 3); do older="$older $tag:$tag"; done
mkdir "$tmp/r"
find "$1" -maxdepth 1 -type f -exec cp {} "$tmp/r/" \;
image=feathernas-$version.uimg signed=$tmp/r/feathernas.img
release=v0.0.0-beta.1 # with all parts that a name can have
part=$tmp/r/feathernas-torrents-$version.tar.xz kind=$(cat parts/torrents/kind)
if [ -s "${3:-}" ]; then cp "$3" "$part"; else (mkdir -p "$tmp/p/world" && tar -C "$tmp/p" -cJf "$part" .); fi
if ! grep -q 'release=' rootfs/sign.sh; then
	not_tested "Name of the release in the signed header" "rootfs/sign.sh does not write it yet"
	release=
fi
sign() { bash scripts/release-sign.sh --files "$tmp/r" "$image" "$release" "$version" "$tmp/key" "A 'rehearsal' with \"quotes\""; }
bash rootfs/sign.sh --new-key "$tmp/key" > "$tmp/pub"
EXPECT_PUBLIC=$(cat "$tmp/pub") sign || failed "Signing" "scripts/release-sign.sh failed"
if (sign) > /dev/null 2>&1; then failed "Signing" "a key that does not belong to rootfs/update.pub was accepted"; fi

monocypher "$tmp/mono.tgz"
mkdir "$tmp/mono" && tar -C "$tmp/mono" --strip-components=1 -xf "$tmp/mono.tgz"
m=$tmp/mono/src
head -c 512 "$signed" > "$tmp/head"
# A changed byte must be refused, else the checks prove nothing
cp "$signed" "$tmp/bad"
printf '\377\000' | dd of="$tmp/bad" bs=1 seek=100000 conv=notrunc status=none
accepts() { # SOURCE NAME
	local info
	local more=()
	[ ! -s "${1%/*}/usb.c" ] || more=("${1%/*}/usb.c") # since the copy of USB sticks has a file of its own
	gcc -O1 -std=gnu11 -I"$m" -I"$m/optional" -o "$tmp/tool" "$1" "${more[@]}" "$m/monocypher.c" "$m/optional/monocypher-ed25519.c"
	mapfile -t info < <("$tmp/tool" header "$tmp/pub" "$tmp/head")
	[ "${info[0]:-}" = "$version" ] && [ "${info[1]:-}" = "$(stat -c %s "$tmp/r/$image")" ] || failed "Signing" "\"update check\" of $2 would not accept the header: ${info[*]:-}"
	rm -f "$tmp/unpacked" "$tmp/unpacked-bad"
	[ "$("$tmp/tool" unpack "$tmp/pub" "$signed" "$tmp/unpacked")" = "$version" ] || failed "Signing" "\"update install\" of $2 would not accept the file"
	cmp "$tmp/unpacked" "$tmp/r/$image" || failed "Signing" "$2 unpacks something else than what was tested"
	! "$tmp/tool" unpack "$tmp/pub" "$tmp/bad" "$tmp/unpacked-bad" > /dev/null 2>&1 || failed "Signing" "$2 accepted a changed file"
	[ -z "$release" ] || [ "$2" != "this version" ] || [ "${info[3]:-}" = "$release" ] || failed "Signing" "\"update check\" does not find the name of the release: ${info[*]}"
}
accepts rootfs/package/feather-tools/src/tool.c "this version"
passed "Signing, rehearsed with a throwaway key" "accepted by the NAS's own checker, wrong key and changed file refused"

# The part, as /usr/lib/feather/part does it. "$tmp/tool" is the checker of this version
signed_part=$tmp/r/feathernas-torrents.part
part() { "$tmp/tool" part "$tmp/pub" "$1" "$2" "$tmp/packed" 2> /dev/null; }
[ "$(part "$kind" "$signed_part")" = "$version" ] && cmp "$tmp/packed" "$part" || failed "Signing the part for downloads" "the NAS would not accept it"
cp "$signed_part" "$tmp/bad"
printf '\377\000' | dd of="$tmp/bad" bs=1 seek=$(($(stat -c %s "$tmp/bad") / 2 + 256)) conv=notrunc status=none
for wrong in "$kind $tmp/bad" "torrents-0 $signed_part" "$kind $signed"; do
	! part "${wrong%% *}" "${wrong#* }" > /dev/null || failed "Signing the part for downloads" "the NAS would accept ${wrong##*/} as ${wrong%% *}"
done
! "$tmp/tool" unpack "$tmp/pub" "$signed_part" "$tmp/packed" > /dev/null 2>&1 || failed "Signing the part for downloads" "the NAS would install the part as its system"
grep -q ' feathernas-torrents.part$' "$tmp/r/SHA256SUMS" || failed "Signing the part for downloads" "it is not in SHA256SUMS"
passed "Signing the part for downloads" "$([ -s "${3:-}" ] && echo "the one of this run" || echo "a made-up one, this run has none"): accepted by the NAS's own checker. A changed one, another kind, and image and part for each other are refused"
for o in $older; do
	old() { git -c safe.directory="$repo" show "${o%%:*}:rootfs/package/feather-tools/src/$1" 2> /dev/null; }
	old usb.c > "$tmp/usb.c" || rm -f "$tmp/usb.c" # versions before 1.0 have none
	if old tool.c > "$tmp/old.c" && grep -q '"unpack"' "$tmp/old.c"; then
		accepts "$tmp/old.c" "${o#*:}"
		passed "Update from ${o#*:}" "its checker accepts the signed file"
	else
		not_tested "Update from ${o#*:}" "its source is not in this copy of the history"
	fi
done
