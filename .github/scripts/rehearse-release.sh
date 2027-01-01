#!/bin/bash
# rehearse-release.sh     release-draft.sh, scripts/release-build.sh and scripts/release-sign.sh from their first line to the last, with a made-up
# repository, GitHub, WSL and key, and with steps of the build that only write a few bytes. Then what the installation guide says to get it. For a release with two parts, for one like v1.1.0
# with only Downloads and the parts.sh of that time, and for one without any. Then with everything that can be wrong in a draft: nothing may be
# published, and for the right reason. Seconds, as root, leaves nothing behind. Whether a NAS takes the signed files: rehearse-signing.sh
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
if [ "${1:-}" != inside ]; then
	[ "$(id -u)" = 0 ] || { echo "rehearse-release.sh needs root, because release-build.sh does" >&2; exit 2; }
	case $repo/ in /root/*) not_tested "Release, rehearsed" "the repository is below /root, and the rehearsal needs a /root of its own"; exit ;; esac
	# release-build.sh works in /root. Here that is a folder in the memory, which only this script and its children see
	exec unshare -m --propagation private bash -c 'mount -t tmpfs none /root && exec bash "$0" inside' "$0"
fi
tmp=$(mktemp -d)
trap 'rm -rf "${tmp:?}"' EXIT
export HOME=$tmp/home GH=$tmp/github GITHUB_REPOSITORY=somebody/feathernas GITHUB_STEP_SUMMARY=/dev/null FAULT=
# Never the file that the caller has chosen: some take /dev/null, and as root git would put a file in its place
export GIT_CONFIG_GLOBAL=$HOME/.gitconfig GIT_CONFIG_NOSYSTEM=1
mkdir -p "$HOME" "$tmp/bin"
git config --global user.name Test && git config --global user.email test@example.org && git config --global init.defaultBranch main
git config --global advice.detachedHead false && git config --global tag.gpgSign false

# --- What the owner's PC has: gh, WSL and the names of its folders ---
cat > "$tmp/bin/gh" <<'X'
#!/bin/bash
# GitHub, as far as our scripts use it: one release, with its files in $GH/files. FAULT: what goes wrong on the way
set -e
what=$2 query='' to='' names=()
shift 3
while [ $# -gt 0 ]; do
	case $1 in
	--jq) query=$2 && shift ;;
	--notes-file) cp "$2" "$GH/notes" && shift ;;
	-D) to=$2 && shift ;;
	-p) names+=("$2") && shift ;;
	-R | --json | --title) shift ;;
	--draft=false) echo false > "$GH/draft" ;;
	--*) ;;
	*) names+=("$1") ;;
	esac
	shift
done
case $what:$query in
create:) cp "${names[@]}" "$GH/files/" && echo true > "$GH/draft" ;;
view:) [ -e "$GH/draft" ] ;;
view:.isDraft) cat "$GH/draft" ;;
view:*length) find "$GH/files" -type f | wc -l ;;
view:*digest*) cd "$GH/files" && sha256sum -- * ;;
download:)
	for f in "${names[@]}"; do cp "$GH/files/$f" "$to/"; done
	[ "$FAULT" != download ] || echo x >> "$to/${names[0]}"
	;;
upload:)
	for f in "${names[@]}"; do
		cp "$f" "$GH/files/"
		# After the first file, or before the last one
		[ "$FAULT" != offline ] && { [ "$FAULT" != late ] || [ "$f" != "${names[-2]}" ]; } || { echo "the internet is gone" >&2; exit 1; }
	done
	[ "$FAULT" != upload ] || echo x >> "$GH/files/${names[1]##*/}"
	;;
edit:) ;;
*) echo "gh $what $query is not known here" >&2; exit 1 ;;
esac
X
printf '#!/bin/bash\n[ "$1 $3 $5" = "-d -u -e" ] && shift 5 && exec "$@"\n' > "$tmp/bin/wsl.exe"
printf '#!/bin/bash\necho "${!#}"\n' | tee "$tmp/bin/cygpath" > "$tmp/bin/wslpath"
cat > "$tmp/bin/wget" <<'X'
#!/bin/bash
# -O FILE ADDRESS: the newest release, or the one with this name. Nobody sees a draft
at=${3#https://github.com/Andre-cmd-rgb/feathernas/releases/} f=${3##*/}
case $at in "latest/download/$f" | "download/$(cat "$GH/name")/$f") [ "$(cat "$GH/draft")" = false ] && [ -e "$GH/files/$f" ] && exec cp "$GH/files/$f" "$2" ;; esac
: > "$2"
echo "ERROR 404: Not Found." >&2
exit 8
X
chmod +x "$tmp/bin"/*
export PATH=$tmp/bin:$PATH

# --- The repository: three releases, each with the steps of its time ---
pc=$tmp/pc
git init -q --bare "$tmp/origin"
git clone -q "$tmp/origin" "$pc" 2> /dev/null
mkdir -p "$pc/scripts" "$pc/rootfs" "$pc/.github/scripts"
bash "$repo/rootfs/sign.sh" --new-key "$tmp/key" > "$pc/rootfs/update.pub"
bash "$repo/rootfs/sign.sh" --new-key "$tmp/foreign" > /dev/null
cp "$repo"/scripts/release-*.sh "$pc/scripts/"
cp "$repo/rootfs/sign.sh" "$pc/rootfs/"
cp "$repo"/.github/{build,tools}.env "$pc/.github/"
cp "$repo"/.github/scripts/{lib,release-draft}.sh "$pc/.github/scripts/"
step() { { printf '#!/bin/bash\nset -eu\n'; cat; } > "$pc/.github/scripts/$1.sh"; }
for s in rust web buildroot kernel-source kernel; do step $s < /dev/null; done
step deps <<< 'mkdir -p "$OUT"'
step image <<< '[ "$1" != board ] || { printf "%032d%-32s" 0 "feathernas-$VERSION" | tr " " "\0"; echo "$RELEASE $KERNEL_SERIES"; } > "$OUT/feathernas-$VERSION.uimg"'
step build-info <<< 'printf "release    %s\nversion    %s\ncommit     %s\n" "$RELEASE" "$VERSION" "$GITHUB_SHA"'
release() { # NAME
	git -C "$pc" add -A && git -C "$pc" commit -q -m "$1"
	GIT_COMMITTER_DATE="2026-12-2${1:3:1}T12:34:00Z" git -C "$pc" tag -a "$1" -m "What is new in $1"
	git -C "$pc" push -q origin HEAD "$1" 2> /dev/null
}
release v0.9.0
mkdir -p "$pc/parts/torrents" "$pc/parts/tailscale"
echo torrents-1 > "$pc/parts/torrents/kind"
step parts <<< '[ "$1" = build ] && [ $# = 3 ] && mkdir -p "$2" && echo "the only part $3" > "$2/torrents.tar.xz"'
release v1.1.0
echo tailscale-1 > "$pc/parts/tailscale/kind"
step parts <<< '[ "$1" = build ] && [ $# = 4 ] && [ -s "parts/$2/kind" ] && mkdir -p "$3" && echo "the part $2 $4" > "$3/$2.tar.xz"'
release v1.2.0
# The owner signs with the newest scripts, also an older release
declare -A has=([v0.9.0]='' [v1.1.0]=torrents [v1.2.0]='tailscale torrents')

# --- What the workflow "Release" does ---
draft() { # RELEASE
	local from=$tmp/from-$1 t p version
	rm -rf "$GH"
	[ ! -d "$tmp/draft-$1" ] || { cp -R "$tmp/draft-$1" "$GH"; return; }
	version=$(bash "$pc/scripts/release-version.sh" "$1" | sed -n 's/^version=//p')
	rm -rf "$tmp/tagged"
	mkdir -p "$GH/files" "$from"
	echo "$1" > "$GH/name"
	git clone -q --branch "$1" "$tmp/origin" "$tmp/tagged" 2> /dev/null
	bash "$pc/scripts/release-build.sh" "$1" "$from" > /dev/null
	cp -R "$from" "$tmp/own-$1" # what the owner builds is the same
	for p in ${has[$1]}; do mv "$from/feathernas-$p-$version.tar.xz" "$from/$p.tar.xz" && echo "sources of $p" > "$from/$p-sources.tar"; done
	echo sources > "$from/feathernas-$version-sources.tar"
	for t in report.md sizes.txt packages.json; do echo "$t" > "$from/$t"; done
	bash "$tmp/tagged/.github/scripts/release-draft.sh" "$from" "$1" "$version" > /dev/null
	cp -R "$GH" "$tmp/draft-$1"
}
sign() { # RELEASE [KEY [ANSWER]]: with an image that is there already
	bash "$pc/scripts/release-sign.sh" "$1" "$tmp/${2:-key}" "$tmp/own-$1"/feathernas-20*.uimg <<< "${3:-$1}" > "$tmp/said" 2>&1
}
files() { (cd "$GH/files" && ls | tr '\n' ' '); }
wrong() { failed "Release, rehearsed" "$*. It said: $(tail -n 3 "$tmp/said" | tr '\n' ' ')"; }

# Step 3 of docs/install.md, letter by letter, on a PC that still has what the tries before have left there
git config --global url."$tmp/origin".insteadOf https://github.com/Andre-cmd-rgb/feathernas.git
sed -n '/^R= IMAGE=$/,/^```$/p' "$repo/docs/install.md" | sed '$d' > "$tmp/guide"
[ "$(wc -l < "$tmp/guide")" -gt 10 ] || failed "Release, rehearsed" "step 3 of docs/install.md is not where it was"
mkdir "$tmp/reader"
guide() { HOME=$tmp/reader bash <(sed "1s/^R= /R=${1:-} /" "$tmp/guide") > "$tmp/said" 2>&1; tail -n 1 "$tmp/said"; }

for r in v0.9.0 v1.1.0 v1.2.0; do
	draft "$r"
	[ "$(guide)" = "The image: none, something above has failed" ] || wrong "the guide has found $r before it was published"
	before=$(files)
	# The whole way, with a build in "WSL"
	bash "$pc/scripts/release-sign.sh" "$r" "$tmp/key" <<< "$r" > "$tmp/said" 2>&1 || wrong "$r was not published"
	[ "$(cat "$GH/draft")" = false ] || wrong "$r is still a draft"
	want="$before feathernas.img SHA256SUMS.sig update.pub.pem"
	for p in ${has[$r]}; do
		want="$want feathernas-$p.part"
		[ "$(head -n 1 "$GH/files/feathernas-$p.part")" = "FEATHERNAS-PART 1 $p-1" ] || wrong "$r: feathernas-$p.part is another kind"
		case $(tail -c +513 "$GH/files/feathernas-$p.part" | tr -d '\0') in
		*"the $([ "$r" = v1.1.0 ] && echo only part || echo "part $p")"*) ;;
		*) wrong "$r: feathernas-$p.part has the wrong content" ;;
		esac
		grep -q "feathernas-$p.part" "$GH/notes" || wrong "$r: its page does not say what feathernas-$p.part is"
	done
	[ "$(files | xargs -n 1 | sort)" = "$(xargs -n 1 <<< "$want" | sort)" ] || wrong "$r has the files $(files)"
	(cd "$GH/files" && sha256sum -c --quiet SHA256SUMS && [ "$(wc -l < SHA256SUMS)" = $(($(wc -w <<< "$want") - 2)) ]) || wrong "$r: SHA256SUMS is wrong"
	for name in '' "$r"; do
		[ "$(guide "$name")" = "The image: $tmp/reader/feathernas-release/feathernas-$r.uimg" ] && cmp -s "$tmp/reader/feathernas-release/feathernas-$r.uimg" "$GH/files/feathernas-$r.uimg" &&
			[ "$(git -C "$tmp/reader/feathernas" describe --tags --exact-match)" = "$r" ] || wrong "the guide does not get $r with R=$name"
	done
	[ "$(guide v0.0.1)" = "The image: none, something above has failed" ] || wrong "the guide has found a release that is not there"
	echo x >> "$GH/files/SHA256SUMS"
	[ "$(guide)" = "The image: none, something above has failed" ] || wrong "the guide takes $r with a damaged list"
	passed "Release, rehearsed" "$r with ${has[$r]:-no part}: built, compared, signed and published, $(wc -w <<< "$want") files"
done

# --- Somebody else, or an accident, changes the draft ---
in=$tmp/github/files n=0
again() { (cd "$in" && rm SHA256SUMS && sums=$(sha256sum -- *) && echo "$sums" > SHA256SUMS); } # whoever can change a file can change the list too
refused() { # RELEASE WORDS COMMAND...: after COMMAND it has to stop, and these words have to be in the reason
	local r=$1 words=$2 had
	shift 2
	draft "$r"
	(cd "$in" && eval "$*")
	had=$(cd "$in" && sha256sum -- *)
	! sign "$r" "${KEY:-key}" "${ANSWER:-$r}" || wrong "$r was published, although: $*"
	[ "$(cat "$GH/draft")" = true ] || wrong "$r is no draft any more, although: $*"
	grep -qF "$words" "$tmp/said" || wrong "$r, $*: the reason is not \"$words\""
	[ "$FAULT" ] || [ "$had" = "$(cd "$in" && sha256sum -- *)" ] || wrong "$r, $*: something was uploaded"
	n=$((n + 1))
}
for r in v0.9.0 v1.1.0 v1.2.0; do
	own=$tmp/own-$r
	refused $r "a file of the draft is damaged" "echo x >> feathernas-$r.uimg"
	refused $r "GitHub's image and the one built here are different" "echo x >> feathernas-$r.uimg; again"
	refused $r "it has no feathernas-$r-sources.tar" "rm feathernas-$r-sources.tar; again"
	refused $r "does not belong to this release: setup.exe" "echo x > setup.exe; again"
	refused $r "build-info.txt has no" "sed -i 's/^commit .*/commit     0123/' build-info.txt; again"
	KEY=foreign refused $r "this key is not in rootfs/update.pub" true
	ANSWER=yes refused $r "nothing was published" true
	FAULT=download refused $r "a file of the draft is damaged" true
	FAULT=upload refused $r "GitHub does not have the same files" true
	for cut in offline late; do
		FAULT=$cut refused $r "the internet is gone" true
		# The same command once more
		sign $r || wrong "$r was not published after an upload that was cut off ($cut)"
		[ "$(cat "$GH/draft")" = false ] && (cd "$in" && sha256sum -c --quiet SHA256SUMS) || wrong "$r was not published as a whole after an upload that was cut off ($cut)"
	done
	for p in ${has[$r]}; do
		refused $r "a file of the draft is damaged" "echo x >> feathernas-$p-$r.tar.xz"
		refused $r "GitHub's part $p and the one built here are different" "echo x >> feathernas-$p-$r.tar.xz; again"
		refused $r "it has no feathernas-$p-$r.tar.xz" "rm feathernas-$p-$r.tar.xz; again"
		refused $r "it has no feathernas-$p-$r-sources.tar" "rm feathernas-$p-$r-sources.tar; again"
		mv "$own"/feathernas-$p-*.tar.xz "$tmp/aside"
		refused $r "GitHub's part $p and the one built here are different, or there is none here" true
		mv "$tmp/aside" "$own/feathernas-$p-$(cd "$own" && basename feathernas-20*.uimg .uimg | cut -d - -f 2).tar.xz"
	done
done
refused v0.9.0 "does not belong to this release: feathernas-torrents-v0.9.0.tar.xz" "echo x > feathernas-torrents-v0.9.0.tar.xz; again"
refused v1.1.0 "does not belong to this release: feathernas-tailscale.part" "echo x > feathernas-tailscale.part; again"
refused v1.2.0 "GitHub's part tailscale and the one built here are different" "mv feathernas-torrents-v1.2.0.tar.xz x; mv feathernas-tailscale-v1.2.0.tar.xz feathernas-torrents-v1.2.0.tar.xz; mv x feathernas-tailscale-v1.2.0.tar.xz; again"
passed "Release, rehearsed with faults" "$n drafts that were damaged, exchanged, incomplete or cut off, a wrong key and a wrong answer: nothing was published, and a second try after a cut works"
