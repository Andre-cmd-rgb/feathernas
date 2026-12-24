# SPDX-License-Identifier: GPL-2.0-or-later
# make KDIR=/path/to/kernel/build ARCH=arm CROSS_COMPILE=arm-linux-gnueabi-
obj-m := feather_membench.o feather_cachetest.o
KDIR ?= $(HOME)/.cache/feathernas/kernel
all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) MO=$(or $(O),$(CURDIR)) modules
clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) clean
