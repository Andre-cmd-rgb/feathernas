#!/bin/bash
# deps.sh kernel|image|test     Debian packages for a job that runs in the Debian 13 container
# deps.sh LIST versions         only says which ones would be installed now, with their exact versions, for a key
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"
kernel="bc bison build-essential ca-certificates ccache cpio curl flex gcc-arm-linux-gnueabi git kmod lz4
	libelf-dev libssl-dev patch python3 rsync wget xz-utils zstd"
# As in the head of rootfs/build.sh. With cmake here, Buildroot does not build its own (17 minutes)
image="$kernel cmake file openssh-client openssl unzip"
# As in the head of tests/run.sh. ipxe-qemu: the emulated network card needs its file. busybox: for tests/test_settings.py. gcc: for tests/clock.c
test="busybox ca-certificates curl dosfstools e2fsprogs exfatprogs fdisk gcc ipxe-qemu libc6-dev mdadm mtools ntfs-3g openssh-client openssl
	python3 python3-impacket qemu-system-arm smbclient zstd"
case ${1:-} in kernel) list=$kernel ;; image) list=$image ;; test) list=$test ;; *) echo "deps.sh kernel|image|test" >&2; exit 2 ;; esac
export DEBIAN_FRONTEND=noninteractive
# Usually the step before the checkout has asked for the lists already
[ -n "$(find /var/lib/apt/lists -maxdepth 0 -mmin -30)" ] && compgen -G '/var/lib/apt/lists/*Packages*' > /dev/null || apt-get -qq update
if [ "${2:-}" = versions ]; then
	# shellcheck disable=SC2086 # a list
	apt-get -s install --no-install-recommends $list | sed -n 's/^Inst \([^ ]*\) .*(\([^ ]*\) .*/\1 \2/p' | LC_ALL=C sort
	exit
fi
# shellcheck disable=SC2086 # a list
apt-get -qq install -y --no-install-recommends $list > /tmp/apt.log 2>&1 || { tail -30 /tmp/apt.log; exit 1; }
