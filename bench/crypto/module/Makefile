# Built against the kernel output directory: make KDIR=/root/build/ts219p
obj-m := cryptobench.o

KDIR ?= /root/build/ts219p

all:
	$(MAKE) -C $(KDIR) M=$(CURDIR) ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- modules

clean:
	$(MAKE) -C $(KDIR) M=$(CURDIR) ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- clean
