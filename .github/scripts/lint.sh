#!/bin/bash
# The workflows (actionlint), then what needs no compiler, with the shellcheck of .github/tools.env
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
bin=$(mktemp -d)
trap 'rm -rf "${bin:?}"' EXIT
download "https://github.com/koalaman/shellcheck/releases/download/v$SHELLCHECK/shellcheck-v$SHELLCHECK.linux.x86_64.tar.xz" "$bin/sc.txz" "$SHELLCHECK_SHA256"
download "https://github.com/rhysd/actionlint/releases/download/v$ACTIONLINT/actionlint_${ACTIONLINT}_linux_amd64.tar.gz" "$bin/al.tgz" "$ACTIONLINT_SHA256"
tar -C "$bin" --strip-components=1 -xf "$bin/sc.txz" "shellcheck-v$SHELLCHECK/shellcheck"
tar -C "$bin" -xf "$bin/al.tgz" actionlint
PATH=$bin:$PATH
cd "$repo" || exit

# Every action must be named by its full commit, not by a tag that can be moved
loose=$(grep -nE '^\s*(- )?uses:' .github/workflows/*.yml | grep -vE 'uses: (\./|[^@]+@[0-9a-f]{40}( |$))' || true)
[ -z "$loose" ] || failed "Workflows" "not pinned to a commit: $loose"
actionlint || failed "Workflows" "see the log"
passed "Workflows" "actionlint, all actions pinned to a commit"

# Licence lines, links, generated files, shellcheck, pyflakes
sudo apt-get -qq update && sudo apt-get -qq install -y --no-install-recommends pyflakes3 > /dev/null
bash .github/scripts/checks.sh "Files, shell and Python" files shell python

# What only happens once for each release, and has to work then
sudo --preserve-env=GITHUB_STEP_SUMMARY bash .github/scripts/rehearse-release.sh
