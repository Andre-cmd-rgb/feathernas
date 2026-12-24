#!/bin/bash
# The boot area tools and U-Boot scripts. Their full tests need two private files of the owner (the
# U-Boot dump of the NAS and QNAP's firmware), which are never uploaded. Here: what runs without them.
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
cd "$repo" || exit
if ! compgen -G 'boot/tests/test_*.py' > /dev/null; then
	not_tested "Boot tests" "boot/tests does not exist yet"
	exit 0
fi
python3 -m compileall -q boot || failed "Boot tests" "a Python file does not compile"
log=$(mktemp)
bad='' ran=0
for t in boot/tests/test_*.py; do
	echo "== $t"
	state=ok
	python3 "$t" > "$log" 2>&1 || state=failed
	cat "$log"
	if [ $state = failed ]; then bad="$bad ${t##*/}"
	elif why=$(grep -m 1 '^SKIPPED' "$log"); then not_tested "Boot: ${t##*/}" "${why#SKIPPED: }"
	else passed "Boot: ${t##*/}"; ran=$((ran + 1)); fi
done
[ -z "$bad" ] || failed "Boot tests" "failed:$bad"
[ $ran -gt 0 ] || note "Boot tests" "none of them can run here; the lead runs them on the owner's PC before a release"
