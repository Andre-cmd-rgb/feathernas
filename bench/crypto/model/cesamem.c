// SPDX-License-Identifier: GPL-2.0-or-later
/* Read or write registers of the CESA model: cesamem <offset> [value] */
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

int main(int argc, char **argv)
{
	int fd = open("/dev/mem", O_RDWR | O_SYNC);
	volatile uint32_t *regs;
	unsigned long off;

	if (argc < 2 || fd < 0)
		return 1;
	regs = mmap(NULL, 0x10000, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0x1a000000);
	if (regs == MAP_FAILED)
		return 1;
	off = strtoul(argv[1], NULL, 0);
	if (argc > 2)
		regs[off / 4] = strtoul(argv[2], NULL, 0);
	else
		printf("%u\n", regs[off / 4]);
	return 0;
}
