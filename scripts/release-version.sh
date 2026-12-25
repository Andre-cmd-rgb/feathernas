#!/bin/bash
# release-version.sh TAG     what a release is called, and which version it has. Prints two lines:
#   release=v1.0.0-beta.1        the tag, the name that people see. Without "-beta." for a finished version
#   version=2026.12.24.1432      when the tag was made, date and time in UTC: what a NAS compares. So a later
#                                release is always newer, also than the images 2026.12.24.x made by hand
# GitHub and the owner's PC both ask this script, so they build the same bytes.
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
stop() { echo "$*" >&2; exit 1; }
[ $# = 1 ] || { sed -n '2,6s/^# *//p' "$0" >&2; exit 2; }
tag=$1
cd "$(dirname "$0")/.."
[[ $tag =~ ^v(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})(-beta\.[1-9][0-9]?)?)?)$ ]] || stop "the tag $tag is not like v1.0.0 or v1.0.0-beta.1"
[ "$(git cat-file -t "refs/tags/$tag" 2> /dev/null)" = tag ] || stop "there is no tag $tag with a text. Make it with: git tag -a $tag -m \"What is new\""
when=$(git for-each-ref --format='%(taggerdate:raw)' "refs/tags/$tag" | cut -d ' ' -f 1)
clock=$((10#$(date -u -d "@$when" +%H%M))) # no zeros in front: the NAS's "sort -V" takes 0905 for less than 7
[ $clock -ge 100 ] || stop "the tag was made between 0:00 and 1:00 UTC, which would look older than a version like $(date -u -d "@$when" +%Y.%m.%d).61. Make it again later"
echo "release=$tag"
echo "version=$(date -u -d "@$when" +%Y.%m.%d).$clock"
