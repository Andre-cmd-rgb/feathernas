#!/bin/bash
# web.sh key          prints web=..., everything that the programs for the NAS are made from and with
# web.sh arm [DIR]    the programs for the NAS, with their size limit; everything the image needs goes to DIR
# web.sh together     both ARM programs together in a made-up system (web/tests/e2e.sh). Needs root by sudo,
#                     and the first steps of the setup in Chrome (web/tests/ui_looking.sh). The rest: browsers.py
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
what=$1 dist=${2:-}
if [ ! -s "$repo/web/Cargo.toml" ]; then
	not_tested "Web page" "web/ does not exist yet"
	exit 0
fi
cd "$repo/web" || exit
target=armv5te-unknown-linux-musleabi
case $what in
key)
	echo "web=$({ git -c safe.directory="$repo" -C "$repo" ls-files -s web .github/scripts/web.sh .github/scripts/rust.sh .github/tools.env | grep -vE '	web/tests/|\.md$'
		echo "${BUILD_CONTAINER:-}"
		debian; } | sha256sum | cut -c 1-20)"
	;;
arm)
	if [ -s build.sh ]; then
		sh build.sh || failed "Web programs for the NAS" "does not compile"
	else
		cargo build --locked --release --target $target || failed "Web programs for the NAS" "does not compile"
		mkdir -p dist && cp target/$target/release/{featherd,feather-ctl} dist/
	fi
	limit=2400000 sum=0 sizes=
	for p in featherd feather-ctl; do
		[ -s "dist/$p" ] || failed "Web programs for the NAS" "$p was not built"
		case $(head -c 20 "dist/$p" | od -An -tx1 | tr -d ' \n') in
		7f454c4601*2800) ;;
		*) failed "Web programs for the NAS" "$p is not a 32 bit ARM program" ;;
		esac
		size=$(stat -c %s "dist/$p")
		sum=$((sum + size)) sizes="$sizes$p $size, "
	done
	[ $sum -le $limit ] || failed "Web programs for the NAS" "${sizes}together $sum bytes, the limit is $limit"
	passed "Web programs for the NAS" "${sizes}together $sum of at most $limit bytes"
	[ -z "$dist" ] || { mkdir -p "$dist" && cp -R dist/. "$dist/"; }
	;;
together)
	if [ ! -s tests/e2e.sh ]; then
		not_tested "Web programs together" "web/tests/e2e.sh does not exist yet"
		exit 0
	fi
	# Only the program for the accounts is wanted, not a running file server
	printf '#!/bin/sh\nexit 101\n' | sudo tee /usr/sbin/policy-rc.d > /dev/null && sudo chmod 755 /usr/sbin/policy-rc.d
	sudo apt-get -qq update
	# shellcheck disable=SC2024 # the log is ours
	sudo apt-get -qq install -y --no-install-recommends ksmbd-tools nftables > /tmp/apt.log 2>&1 || { tail -20 /tmp/apt.log; failed "Web programs together" "the test tools cannot be installed"; }
	tools=$(dpkg -L ksmbd-tools | grep -E '/ksmbd\.tools$' | head -n 1) || true
	[ -n "$tools" ] || tools=$(readlink -f "$(command -v ksmbd.adduser)")
	t=$(mktemp -d)
	trap 'rm -rf "${t:?}"' EXIT
	download "https://snapshot.debian.org/archive/debian/$QEMU_USER_DAY/pool/main/q/qemu/qemu-user_${QEMU_USER}_amd64.deb" "$t/qemu.deb" "$QEMU_USER_SHA256"
	dpkg-deb --fsys-tarfile "$t/qemu.deb" | tar -C "$t" -xf - ./usr/bin/qemu-arm
	sudo install "$t/usr/bin/qemu-arm" /usr/local/bin/qemu-arm-static
	download "https://storage.googleapis.com/chrome-for-testing-public/$CHROME/linux64/chrome-headless-shell-linux64.zip" "$t/chrome.zip" "$CHROME_SHA256"
	unzip -q "$t/chrome.zip" -d "$t"
	chrome=$t/chrome-headless-shell-linux64/chrome-headless-shell
	sudo BROWSER="$chrome" bash tests/e2e.sh "$PWD/dist" "$tools" 2>&1 | tee /tmp/e2e.log || failed "Web programs together" "see the log"
	passed "Web programs together" "web/tests/e2e.sh, ARM programs in the emulator for single programs"
	while read -r why; do not_tested "Web programs together" "${why#NOT TESTED: }"; done < <(grep '^NOT TESTED' /tmp/e2e.log)
	# Some tests of the file helper need root, for other owners and a disk that is full
	test=$(cargo test --locked --no-run -p feather-ctl 2>&1 | sed -n 's/.*Executable.*(\(.*\))$/\1/p')
	sudo "$test" files 2>&1 | tee /tmp/helper.log || failed "File helper as root" "see the log"
	! grep -q '^SKIPPED' /tmp/helper.log || failed "File helper as root" "$(grep -m 1 '^SKIPPED' /tmp/helper.log)"
	passed "File helper as root" "attacks, recycle bin, full disk"
	# The service for Tailscale with a made-up program in a network of its own. It has to be root for that, and it says so if something is missing
	cargo build --locked -p feather-ctl
	sudo python3 ../tests/test_tailscale.py target/debug/feather-ctl 2>&1 | tee /tmp/tailscale.log || failed "Tailscale service" "$(tail -n 1 /tmp/tailscale.log)"
	! grep -q '^SKIPPED' /tmp/tailscale.log || failed "Tailscale service" "$(grep -m 1 '^SKIPPED' /tmp/tailscale.log)"
	passed "Tailscale service" "tests/test_tailscale.py: sandbox, ports, signing in and out, ends in many ways"
	for ui in tests/ui_*.sh; do
		[ -s "$ui" ] && [ "$ui" != tests/ui_parts.sh ] || continue # that one: browsers.py
		bash "$ui" "$chrome" 2>&1 | tee /tmp/ui.log || failed "Web page in a browser" "${ui##*/}: see the log"
		if why=$(grep -m 1 '^SKIPPED' /tmp/ui.log); then not_tested "Web page in a browser" "${why#SKIPPED: }"; else passed "Web page in a browser" "web/$ui, Chrome $CHROME"; fi
	done
	;;
*) sed -n '2,5s/^# *//p' "$0"; exit 2 ;;
esac
