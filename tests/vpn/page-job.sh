#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# On Colab, in its Ubuntu: the seal between page and feather-tool, and WireGuard files and zips in the page
cd "$(dirname "$0")/../.." || exit
export PATH=$PATH:/usr/sbin:/sbin
{ command -v node && command -v sfdisk && command -v gcc; } > /dev/null || { apt-get -qq update; apt-get -qq install -y --no-install-recommends nodejs fdisk gcc libc6-dev; } > "$OUT/apt.log" 2>&1
echo "== seal, and files in the page (node $(node --version))"
mkdir -p /content/keep/vpn && m=/content/keep/vpn/monocypher-4.0.2.tar.gz
[ -s $m ] || curl -sSfo $m https://monocypher.org/download/monocypher-4.0.2.tar.gz
(cd "$(dirname $m)" && grep monocypher "$OLDPWD/rootfs/package/feather-tools/feather-tools.hash" | awk '{print $2 "  " $3}' | sha256sum -c --quiet) || exit 1
python3 tests/test_tool.py "$m" 2>&1 | tail -12
python3 tests/vpn/test_page.py 2>&1 | tail -12
