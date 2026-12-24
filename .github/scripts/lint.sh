#!/bin/bash
# The workflows (actionlint) and every shell script of the project (shellcheck)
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

mapfile -t files < <(shell_files)
shellcheck -S error "${files[@]}" || failed "Shell scripts" "shellcheck found errors, see the log"
shellcheck -S warning .github/scripts/*.sh || failed "Shell scripts" "warnings in .github/scripts"
warnings=$(shellcheck -S warning -f gcc "${files[@]}" || true)
if [ -n "$warnings" ]; then
	echo "Warnings, for information (they do not stop the run):"
	echo "$warnings"
fi
passed "Shell scripts" "${#files[@]} files without errors, $(grep -c . <<< "$warnings" || true) warnings in the log"
