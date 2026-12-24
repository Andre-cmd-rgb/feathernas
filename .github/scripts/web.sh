#!/bin/bash
# web.sh test         unit tests of the web page and its helper on this computer
# web.sh arm [DIR]    the programs for the NAS, with their size limit; everything the image needs goes to DIR
# web.sh together     both ARM programs together in a made-up system (web/tests/e2e.sh). Needs root by sudo,
#                     and the page in a browser (web/tests/ui_*.sh)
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
test)
	# One after the other: tests that start programs disturb each other on a busy computer
	cargo test --locked --workspace -- --test-threads=1 2>&1 | tee /tmp/web-test.log || failed "Web tests" "see the log"
	n=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' /tmp/web-test.log | awk '{s += $1} END {print s + 0}')
	[ "$n" -gt 0 ] || failed "Web tests" "no test was run"
	passed "Web tests" "$n tests"
	;;
arm)
	if [ -s build.sh ]; then
		sh build.sh || failed "Web programs for the NAS" "does not compile"
	else
		cargo build --locked --release --target $target || failed "Web programs for the NAS" "does not compile"
		mkdir -p dist && cp target/$target/release/{featherd,feather-ctl} dist/
	fi
	limit=1500000 sum=0 sizes=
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
	sudo apt-get -qq install -y --no-install-recommends ksmbd-tools qemu-user-static > /tmp/apt.log 2>&1 || { tail -20 /tmp/apt.log; failed "Web programs together" "the test tools cannot be installed"; }
	tools=$(dpkg -L ksmbd-tools | grep -E '/ksmbd\.tools$' | head -n 1) || true
	[ -n "$tools" ] || tools=$(readlink -f "$(command -v ksmbd.adduser)")
	sudo bash tests/e2e.sh "$PWD/dist" "$tools" || failed "Web programs together" "see the log"
	passed "Web programs together" "web/tests/e2e.sh, ARM programs in the emulator for single programs"
	for t in tests/ui_*.sh; do
		[ -s "$t" ] || continue
		bash "$t" 2>&1 | tee /tmp/ui.log || failed "Web page in a browser" "${t##*/}: see the log"
		if why=$(grep -m 1 '^SKIPPED' /tmp/ui.log); then not_tested "Web page in a browser" "${why#SKIPPED: }"; else passed "Web page in a browser" "web/$t"; fi
	done
	;;
*) sed -n '2,5s/^# *//p' "$0"; exit 2 ;;
esac
