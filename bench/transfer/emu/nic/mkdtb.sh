#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# mkdtb.sh KERNEL_SOURCE OUTPUT.dtb [versatile-all.dts]
here=$(cd "$(dirname "$0")" && pwd)
cpp -nostdinc -undef -D__DTS__ -x assembler-with-cpp -I "$1/arch/arm/boot/dts/arm" -I "$1/include" -I "$1/scripts/dtc/include-prefixes" -I "$here" "$here/${3:-versatile-feather.dts}" |
  dtc -q -I dts -O dtb -o "$2" -
