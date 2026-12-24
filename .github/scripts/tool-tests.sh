#!/bin/bash
# feather-tool (partitions, signatures, USB copy), built for this computer with all checks of the compiler
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
if [ ! -s "$repo/tests/test_tool.py" ]; then
	not_tested "feather-tool" "tests/test_tool.py does not exist yet"
	exit 0
fi
tar=$(mktemp -d)/monocypher.tar.gz
monocypher "$tar"
python3 "$repo/tests/test_tool.py" "$tar" || failed "feather-tool" "see the log"
passed "feather-tool" "tests/test_tool.py"
