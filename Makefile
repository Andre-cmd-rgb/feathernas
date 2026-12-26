# SPDX-License-Identifier: GPL-2.0-or-later
# One command for each job. "make" alone lists them. For Debian 13; the packages are in README.md.
# Every step is a script of its own that also works alone. scripts/README.md has their folders and variables.

WORK ?= $(HOME)/.cache/feathernas
# Kernel patches besides "fixes", which every kernel has. Releases have all of these
SERIES ?= crypto dataplane shares vpn writes fast
export WORK

.PHONY: help check image test pictures web rootfs kernel kernel-qemu
# The steps share folders, and each one uses all processors by itself
.NOTPARALLEL:

help:
	@echo 'make check    the quick checks: minutes, no root, no NAS'
	@echo 'make image    the image for the NAS, in $(WORK)/out'
	@echo 'make test     starts an image in the emulator and tests it. One test: make test T=smb'
	@echo 'make pictures pictures of the README again, from made-up data. Needs Chrome or Chromium'
	@echo
	@echo 'Parts of "image": make web, make rootfs, make kernel'
	@echo 'Other patches in the kernel: make image SERIES="crypto dataplane", or SERIES= for none'

check:
	scripts/check.sh $(PARTS)

image: web rootfs kernel
	rootfs/image.sh $(WORK)/linux $(WORK)/kernel marvell/kirkwood-ts219-6282.dtb

test: web kernel-qemu
	KERNEL_SRC=$(WORK)/linux KERNEL_QEMU=$(WORK)/kernel-qemu tests/run.sh $(T)

# TO: another folder, to look at them first
TO ?= docs/images
pictures:
	cd web && cargo build --locked -p featherd
	mkdir -p $(TO)
	web/tests/pictures.py web/target/debug/featherd $(TO) $(BROWSER)

web:
	web/build.sh

rootfs:
	rootfs/build.sh

# The source is unpacked again when a patch, the version or SERIES has changed
empty :=
source := $(WORK)/linux.fixes$(subst $(empty) ,,$(SERIES:%=+%))
$(source): rootfs/versions.sh rootfs/kernel-tree.sh $(wildcard kernel/patches/*/*.patch)
	rm -rf $(WORK)/linux $(WORK)/linux.part $(WORK)/linux.fixes*
	rootfs/kernel-tree.sh $(WORK)/linux $(SERIES)
	touch $@

kernel: $(source)
	OUT=$(WORK)/kernel scripts/build-kernel.sh $(WORK)/linux

kernel-qemu: $(source)
	OUT=$(WORK)/kernel-qemu EXTRA=$(CURDIR)/tests/qemu-extra.config scripts/build-kernel-qemu.sh $(WORK)/linux
