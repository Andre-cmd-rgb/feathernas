#!/bin/bash
# Sourced by the other scripts here. Every part ends in exactly one of: passed, FAILED, not tested.
# "Not tested" is never green text only: it is a warning on the run's page and a line in its summary.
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

# Tracked files that are shell scripts. rootfs/old is the abandoned Debian version
shell_files() {
	local f line
	git -c safe.directory="$repo" -C "$repo" ls-files | grep -v '^rootfs/old/' | while IFS= read -r f; do
		IFS= read -r line < <(tr -d '\0' < "$repo/$f") || true
		case $line in '#!'*sh | '#!'*'sh '*) echo "$f" ;; esac
	done
}

# monocypher FILE: the version that the image uses, with the checksum from its package
monocypher() {
	local sum name
	read -r _ sum name < <(grep -E '^sha256 +[0-9a-f]{64} +monocypher-' "$repo/rootfs/package/feather-tools/feather-tools.hash")
	download "https://monocypher.org/download/$name" "$1" "$sum"
}
