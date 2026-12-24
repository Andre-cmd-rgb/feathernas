#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# sign.sh IMAGE OUTPUT [NOTES] [RELEASE]     makes the update file: 512 byte signed header, then the image
#   RELEASE: the name that people see, for example v1.0.0-beta.1. Versions are still compared by the date in the image
# sign.sh --part KIND VERSION FILE OUTPUT      the same for a part of the system, for example KIND torrents-1
# sign.sh --new-key FILE           makes a key pair; prints the public key for rootfs/update.pub
# The private key (PEM, Ed25519) comes from the environment: FEATHER_SIGNING_KEY. It is never stored.
set -euo pipefail
if [ "$1" = --new-key ]; then
	(umask 077 && openssl genpkey -algorithm ed25519 -out "$2")
	openssl pkey -in "$2" -pubout -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n'
	echo
	exit
fi
first='FEATHERNAS-IMAGE 1' version=
if [ "$1" = --part ]; then
	[[ $2 =~ ^[a-z]+-[0-9]+$ && $3 =~ ^[0-9a-z.-]+$ ]] || { echo "usage: sign.sh --part KIND VERSION FILE OUTPUT" >&2; exit 1; }
	first="FEATHERNAS-PART 1 $2" version=feathernas-$3
	shift 3
fi
image=$1 out=$2 notes=${3:-} release=${4:-}
[[ -z $release || $release =~ ^v[0-9]{1,3}[.][0-9]{1,3}([.][0-9]{1,3}(-beta[.][0-9]{1,2})?)?$ ]] || { echo "$release is not a name like v0.7 or v1.0.0-beta.1" >&2; exit 1; }
: "${FEATHER_SIGNING_KEY:?is not set}"
[ -n "$version" ] || version=$(head -c 64 "$image" | tail -c 32 | tr -d '\0')
case $version in feathernas-*) ;; *) echo "$image is not made by image.sh" >&2; exit 1 ;; esac
notes=$(printf %s "$notes" | LC_ALL=C tr -d '"\\' | LC_ALL=C tr -c ' -~' ' ' | cut -c1-130)
tmp=$(mktemp -d)
trap 'rm -rf "${tmp:?}"' EXIT
printf '%s\nversion=%s\nbytes=%s\nnotes=%s\nsha512=%s\n' "$first" "${version#feathernas-}" "$(stat -c %s "$image")" "$notes" \
	"$(sha512sum "$image" | cut -d' ' -f1)" > "$tmp/head"
# Behind the checksum: versions up to 2026.12.24.7 accept one more line only there
[ -z "$release" ] || echo "release=$release" >> "$tmp/head"
# The key goes through a pipe, not through a file or the command line
openssl pkeyutl -sign -rawin -inkey <(printf '%s\n' "$FEATHER_SIGNING_KEY") -in "$tmp/head" -out "$tmp/sig"
printf 'signature=%s\n' "$(od -An -v -tx1 "$tmp/sig" | tr -d ' \n')" >> "$tmp/head"
[ "$(stat -c %s "$tmp/head")" -le 512 ] || { echo "header too long" >&2; exit 1; }
truncate -s 512 "$tmp/head"
cat "$tmp/head" "$image" > "$out"
echo "$out"
