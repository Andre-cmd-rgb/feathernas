# SPDX-License-Identifier: GPL-2.0-or-later
# The only difference between the system of the NAS and that of its twin: the processor. For rootfs/configs/feathernas_defconfig
s/^BR2_arm=y$/BR2_i386=y/
s/^BR2_arm926t=y$/BR2_x86_i686=y/
/^BR2_ARM_SOFT_FLOAT=y$/d
