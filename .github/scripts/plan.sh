#!/bin/bash
# plan.sh OUT     what this run of image.yml has to do: OUT/plan.json (see emulator-tests.py) and outputs for the jobs.
#                 Also ends older runs of the same work: whose commit is already in this one, on a try/ branch
#                 (those of the same pull request are ended by "concurrency" in image.yml)
# Env: GH_TOKEN with "actions: write", CLEAN=true for a release, LONG_APART=true if this run may start another one,
# COMMIT = the newest one of the branch, also if a pull request is tested as a merge
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
out=$1
mkdir -p "$out"
cd "$repo" || exit
branch=${GITHUB_HEAD_REF:-${GITHUB_REF_NAME:-}} # a pull request: its branch, perhaps that of a fork

# Only the same work: the same name but for a number at its end, such as try/v14 and try/v15, and the older commit is contained in
# this one. Other people wait for their own runs, also if this branch was made on top of theirs
if [[ $branch == try/* ]] && [ "${GITHUB_EVENT_NAME:-}" = push ]; then
	work() { sed 's/[0-9]*$//' <<< "$1"; }
	gh run list --limit 40 --json databaseId,headBranch,headSha,status,event,workflowName \
		--jq '.[] | select(.status != "completed" and .event == "push" and (.headBranch | startswith("try/"))) | "\(.databaseId) \(.headSha) \(.headBranch) \(.workflowName)"' |
		while read -r id sha of what; do
			[ "$of" != "$branch" ] && [ "$(work "$of")" = "$(work "$branch")" ] || continue
			[ "$sha" != "$GITHUB_SHA" ] && git merge-base --is-ancestor "$sha" HEAD 2> /dev/null || continue
			gh run cancel "$id" && note "Older run ended" "$what of $of, ${sha:0:7}: this commit contains it"
		done || true
fi

EVERYTHING=''
if [ "${CLEAN:-}" = true ]; then EVERYTHING=release
elif [ "${GITHUB_REF:-}" = refs/heads/main ]; then EVERYTHING="this is main"
elif [ "${GITHUB_EVENT_NAME:-}" = workflow_dispatch ]; then EVERYTHING="started by hand"
elif [[ $(git log -1 --format=%B "${COMMIT:-HEAD}") == *"[all tests]"* ]]; then EVERYTHING="the commit asks for it"; fi
export EVERYTHING
tmp=$(mktemp -d)
# With many branches at work the results of this one may be older than the newest. On main they are those of the merged pull request
from=("$branch")
[ "${GITHUB_REF:-}" != refs/heads/main ] || mapfile -t from < <(gh api "repos/$GITHUB_REPOSITORY/commits/$GITHUB_SHA/pulls" --jq '.[].head.ref' || true)
[ "$EVERYTHING" = release ] || python3 .github/scripts/artifacts.py get results "$tmp" 12 "${from[@]}" > /dev/null
wrong=$(python3 .github/scripts/emulator-tests.py check) || echo "::warning title=Table of the tests::They need a place in .github/scripts/emulator-tests.py. Until then a new test runs after every change: ${wrong//$'\n'/, }"
RED_BEFORE=$(python3 .github/scripts/status.py before "$branch")
LONG_RUNNING=$(python3 .github/scripts/status.py running)
export RED_BEFORE LONG_RUNNING
# shellcheck disable=SC2046 # names without spaces
python3 .github/scripts/emulator-tests.py plan "$out/plan.json" $(find "$tmp" -name results.json) | tee "$tmp/said"
note "Emulator tests${EVERYTHING:+, all of them ($EVERYTHING)}" "$(head -n 1 "$tmp/said")"
python3 .github/scripts/pages.py plan
