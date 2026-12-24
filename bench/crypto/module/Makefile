# SPDX-License-Identifier: GPL-2.0-or-later
# The module has to be built against the kernel that runs on the NAS: make KDIR=<its build folder>
obj-m := cryptobench.o

KDIR ?= $(HOME)/.cache/feathernas/kernel

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- clean
