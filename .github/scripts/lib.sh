#!/bin/bash
# Sourced by the other scripts here. Every part ends in exactly one of: passed, FAILED, not tested.
# "Not tested" is never green text only: it is a warning on the run's page and a line in its summary.
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck source=../tools.env
. "$repo/.github/tools.env"
summary=${GITHUB_STEP_SUMMARY:-/dev/null}

say() { printf '%s\n' "$*" >> "$summary"; }
passed() { echo "PASSED: $1${2:+ ($2)}"; say "- ✅ **$1**${2:+: $2}"; }
not_tested() { echo "::warning title=Not tested: $1::$2"; echo "NOT TESTED: $1 ($2)"; say "- ⚠️ **$1: not tested.** $2"; }
failed() { echo "::error title=$1::$2"; say "- ❌ **$1**: $2"; exit 1; }
note() { echo "$1: $2"; say "- ℹ️ $1: $2"; }

# download URL FILE SHA256
download() {
	[ -n "${3:-}" ] || failed "Download" "no checksum given for $1"
	curl --proto '=https' --tlsv1.2 -sSfL --retry 5 --retry-all-errors --connect-timeout 20 -o "$2" "$1"
	echo "$3  $2" | sha256sum -c --quiet - || { rm -f "$2"; failed "Download" "$1 does not have the expected SHA-256"; }
}

# parts: what a NAS loads by itself when somebody switches it on, one name per line. The only list of them: each folder in parts/ with a file "kind"
parts() { local f; for f in "$repo"/parts/*/kind; do [ ! -s "$f" ] || { f=${f%/kind}; echo "${f##*/}"; }; done; }

# monocypher FILE: the version that the image uses, with the checksum from its package
monocypher() {
	local sum name
	read -r _ sum name < <(grep -E '^sha256 +[0-9a-f]{64} +monocypher-' "$repo/rootfs/package/feather-tools/feather-tools.hash")
	download "https://monocypher.org/download/$name" "$1" "$sum"
}

# debian [PATTERN]: name and exact version of the Debian packages here, for keys. A compiler can be another one tomorrow without
# any change of ours
debian() { dpkg-query -W -f '${Package} ${Version}\n' | grep -E "${1:-.}"; }
