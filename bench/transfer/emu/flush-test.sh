#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Check feroceon_range_flush_kern_dcache_area(), the assembly function behind
# flush_kernel_vmap_range() on the NAS: run its own instructions in user mode, with
# every cache operation replaced by a line in a log, for many addresses and sizes.
#   flush-test.sh KERNEL_SOURCE
# Each line of the buffer has to be processed, none outside of it, and no range may
# cross a page border: in the vmalloc area the next page is somewhere else in memory.
set -euo pipefail
src=${1:?kernel source}
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
{
  echo '.arch armv5te; .syntax unified; .equ PAGE_SZ, 4096; .equ CACHE_DLINESIZE, 32; .equ PSR_I_BIT, 0x80'
  echo '.global flush; .type flush, %function; flush: push {r4, r5, lr}; ldr r4, =log_pos; ldr r5, [r4]; bl 9f; str r5, [r4]; pop {r4, r5, pc}'
  echo '9:'
  sed -n '/^SYM_TYPED_FUNC_START(feroceon_range_flush_kern_dcache_area)/,/^SYM_FUNC_END/p' "$src/arch/arm/mm/proc-feroceon.S" |
    sed -E '/^SYM_/d; s/ret[[:space:]]+lr/bx lr/; s/mcr[[:space:]]+p15, 5, (r[0-9]+|ip), c15, c15, [01]/str \1, [r5], #4/; s/mcr[[:space:]]+p15, 0, .*/nop/; s/ms[r][[:space:]]+cpsr_c, .*/nop/'
} > "$t/f.S"
grep -c 'str .*\[r5\]' "$t/f.S" | grep -qx 2 || { echo "the function looks different now, adapt this test"; exit 1; }
cat > "$t/t.c" <<'E'
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
unsigned log_buf[1 << 16], *log_pos;
void flush(unsigned addr, unsigned size);
int main(void)
{
	static const unsigned sizes[] = { 1, 31, 32, 33, 4000, 4064, 4065, 4095, 4096, 4097, 8191, 8192, 8193, 65536, 65537,
					  1048576, 1048577, 1048576 + 116 };
	unsigned n = 0, bad = 0, cross = 0, base = 0xd1230000;
	for (unsigned k = 0; k < 40000; k++) {
		unsigned addr = base + (k < 9000 ? (k / 18) % 128 * 32 + k % 7 * 5 % 32 : rand() % 16384);
		unsigned size = k < 9000 ? sizes[k % 18] : 1 + rand() % 40000;
		unsigned next = addr & ~31u, end = addr + size, miss = 0;
		log_pos = log_buf;
		flush(addr, size);
		for (unsigned *p = log_buf; p < log_pos; p += 2) {
			if (p[0] & 31 || p[1] < p[0]) miss = 1;
			if ((p[0] ^ p[1]) >> 12) cross++;
			if (p[0] != next) miss = 1;		/* a gap, or lines done twice */
			next = (p[1] & ~31u) + 32;
		}
		if (next != ((end + 31) & ~31u)) miss = 1;
		if (miss && bad++ < 5) printf("addr %x size %u: %u ranges, processed up to %x\n", addr, size, (unsigned)(log_pos - log_buf) / 2, next);
		n++;
	}
	log_pos = log_buf; flush(base, 0);
	if (log_buf[1] < log_buf[0]) { printf("size 0: range from %x to %x\n", log_buf[0], log_buf[1]); bad++; }
	printf("%u buffers: %u not processed exactly, %u ranges across a page border\n", n, bad, cross);
	return bad || cross;
}
E
arm-linux-gnueabi-gcc -static -O1 -march=armv5te -marm -o "$t/t" "$t/t.c" "$t/f.S"
qemu-arm-static "$t/t" 2>/dev/null || { rc=$?; [ $rc = 1 ] && echo FAIL; exit $rc; }
echo PASS
