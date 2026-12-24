#!/bin/bash
# build-info.sh     what this image was built from and with, so that it can be built again
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
# shellcheck source=../../rootfs/versions.sh
. "$repo/rootfs/versions.sh"
series=fixes
[ ! -s "${KERNEL_SRC:-}/localversion-feather" ] || series="$series $(tr '+\n' '  ' < "$KERNEL_SRC/localversion-feather" | xargs)"
cat <<T
release    ${RELEASE:-none}
version    ${VERSION:-}
commit     ${GITHUB_SHA:-$(git -c safe.directory="$repo" -C "$repo" rev-parse HEAD)}
kernel     Linux $KERNEL, patches: $series
buildroot  $BUILDROOT
rust       $RUST
caches     ${CACHES:-not known}

Kernel patches:
$(cd "$repo/kernel/patches" && for s in $series; do sha256sum "$s"/*.patch; done)

Debian packages on the build computer:
$(dpkg-query -W -f '${Package} ${Version}\n')
T
