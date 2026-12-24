#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Make the root disk of the test machine. Usage: mkimage.sh armel|amd64 OUT.img
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
arch=$1 out=$2
tree=$(mktemp -d)
trap 'rm -rf "$tree"' EXIT
mmdebstrap --arch="$arch" --variant=minbase \
	--include=ksmbd-tools,socat,iproute2,procps,acl,attr,e2fsprogs trixie "$tree/root.tar"
mkdir "$tree/root"
tar -C "$tree/root" -xf "$tree/root.tar"
rm "$tree/root.tar"
install -m 0755 "$here/guest-init" "$tree/root/test-init"
cat >> "$tree/root/etc/passwd" <<-END
	files:x:990:990::/nonexistent:/bin/sh
	anna:x:1001:1001::/nonexistent:/bin/sh
	marc:x:1002:1002::/nonexistent:/bin/sh
END
cat >> "$tree/root/etc/group" <<-END
	files:x:990:
	anna:x:1001:
	marc:x:1002:
	family:x:1100:anna,marc
END
rm -f "$out"
mkfs.ext4 -q -d "$tree/root" "$out" 700M
