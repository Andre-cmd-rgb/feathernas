#!/bin/bash
# rehearse-signing.sh DIR VERSION     signs a copy of DIR with a throwaway key, the way scripts/release-sign.sh does
# on the owner's PC, and gives the result to the NAS's own checker (feather-tool, built for this computer)
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
version=$2
tmp=$(mktemp -d)
trap 'rm -rf "${tmp:?}"' EXIT
mkdir "$tmp/r"
find "$1" -maxdepth 1 -type f -exec cp {} "$tmp/r/" \;
image=$tmp/r/feathernas-$version.uimg
bash "$repo/rootfs/sign.sh" --new-key "$tmp/key" > "$tmp/pub"
EXPECT_PUBLIC=$(cat "$tmp/pub") bash "$repo/scripts/release-sign.sh" --files "$tmp/r" "$version" "$tmp/key" "A 'rehearsal' with \"quotes\"" ||
	failed "Signing" "scripts/release-sign.sh failed"
if bash "$repo/scripts/release-sign.sh" --files "$tmp/r" "$version" "$tmp/key" "x" > /dev/null 2>&1; then failed "Signing" "a key that does not belong to rootfs/update.pub was accepted"; fi

pkg=$repo/rootfs/package/feather-tools
monocypher "$tmp/mono.tgz"
mkdir "$tmp/mono" && tar -C "$tmp/mono" --strip-components=1 -xf "$tmp/mono.tgz"
m=$tmp/mono/src
gcc -O1 -std=gnu11 -I"$m" -I"$m/optional" -o "$tmp/tool" "$pkg/src/tool.c" "$m/monocypher.c" "$m/optional/monocypher-ed25519.c"
signed=$tmp/r/feathernas.img
head -c 512 "$signed" > "$tmp/head"
mapfile -t info < <("$tmp/tool" header "$tmp/pub" "$tmp/head")
[ "${info[0]:-}" = "$version" ] && [ "${info[1]:-}" = "$(stat -c %s "$image")" ] || failed "Signing" "\"update check\" would not accept the header: ${info[*]:-}"
[ "$("$tmp/tool" unpack "$tmp/pub" "$signed" "$tmp/unpacked")" = "$version" ] || failed "Signing" "\"update install\" would not accept the file"
cmp "$tmp/unpacked" "$image" || failed "Signing" "the image inside is not the one that was tested"
# A single changed byte must be refused, else the checks above prove nothing
cp "$signed" "$tmp/bad"
printf '\377\000' | dd of="$tmp/bad" bs=1 seek=100000 conv=notrunc status=none
! "$tmp/tool" unpack "$tmp/pub" "$tmp/bad" "$tmp/unpacked-bad" > /dev/null 2>&1 || failed "Signing" "a changed file was accepted"
(cd "$tmp/r" && sha256sum -c --quiet SHA256SUMS && openssl pkeyutl -verify -pubin -inkey update.pub.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig > /dev/null)
passed "Signing, rehearsed with a throwaway key" "accepted by the NAS's own checker, wrong key and changed file refused"
