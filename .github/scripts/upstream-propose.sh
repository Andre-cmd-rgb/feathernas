#!/bin/bash
# upstream-propose.sh DIR     puts what upstream.py found on the branch upstream/update, starts the tests
# there and opens a pull request, or updates the open one. Needs GH_TOKEN. Never touches another branch
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
dir=$1 branch=upstream/update base=${GITHUB_REF_NAME:?}
bot='github-actions[bot]'
cd "$repo" || exit
title=$(head -n 1 "$dir/title")

git config user.name "$bot"
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
gh auth setup-git
if git fetch -q origin "$branch" 2> /dev/null; then
	who=$(git log -1 --format=%an FETCH_HEAD)
	[ "$who" = "$bot" ] || { note "Upstream" "the last commit on $branch is by $who, so it is left alone"; exit 0; }
	old=$(git rev-parse FETCH_HEAD)
else
	old=
fi
git checkout -q -B "$branch"
git apply --index "$dir/upstream.patch"
# Only the files that hold versions and checksums may change, whatever the patch looks like
build=parts/tailscale/build.sh
bad=$(git diff --cached --name-status HEAD | grep -vE "^M	(rootfs/versions\.sh|rootfs/package/[a-z0-9-]+/[a-z0-9-]+\.(mk|hash)|\.github/tools\.env|$build|parts/tailscale/go\.(mod|sum))\$" || true)
[ -z "$bad" ] || failed "Upstream" "the patch touches other files: $bad"
# That one is a program. Only the version of Go and its checksums may be different in it
without_go() { git show "$1:$build" | sed -E 's/\b(GO|GO_SHA256|GO_SRC_SHA256)=[0-9a-f.]+/\1=/'; }
[ "$(without_go HEAD)" = "$(without_go '')" ] || failed "Upstream" "the patch changes more in $build than Go"
git commit -q -m "$title"
if [ -n "$old" ] && git diff --quiet "$old" HEAD; then
	note "Upstream" "nothing changed since the last pull request, no new tests"
else
	git push -q --force-with-lease="$branch:$old" origin "HEAD:refs/heads/$branch"
	gh workflow run ci.yml --ref "$branch"
	gh workflow run image.yml --ref "$branch"
	passed "Upstream" "$title: branch pushed, CI and Image started on it"
fi

number=$(gh pr list --head "$branch" --base "$base" --state open --json number --jq '.[0].number // empty')
if [ -n "$number" ]; then
	gh pr edit "$number" --title "$title" --body-file "$dir/body.md"
elif ! gh pr create --head "$branch" --base "$base" --title "$title" --body-file "$dir/body.md"; then
	failed "Pull request" "GitHub did not let the workflow open it. Allow it once under Settings, Actions, General, \"Allow GitHub Actions to create and approve pull requests\". Until then open it by hand: $GITHUB_SERVER_URL/$GITHUB_REPOSITORY/compare/$base...$branch"
fi
