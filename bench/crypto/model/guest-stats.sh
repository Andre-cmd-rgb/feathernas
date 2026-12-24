# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
# What the model counted. Any violation is a failure.
stats() {
	echo "model: violations=$(/test/cesamem 0xff00) ops=$(/test/cesamem 0xff04) descs=$(/test/cesamem 0xff08)" \
	     "in=$(/test/cesamem 0xff0c) out=$(/test/cesamem 0xff10) irqs=$(/test/cesamem 0xff14)"
}
