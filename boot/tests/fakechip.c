// SPDX-License-Identifier: GPL-2.0-or-later
// Stands in for "dd" to and from a flash chip, and for "devmem", in test_copies.py. The folder is in $FEATHER_T:
//   chip      16 MB, the whole flash memory
//   memory    16 bytes, the place for the mark
//   parts     lines "NUMBER OFFSET SIZE", the partitions
//   ctl       "WRITES CUT HOW MARK BAD": writes so far, the power fails at write number CUT in the way HOW, address of the mark, and the
//             offset of a block that does not take what is written (-1: none)
//   log       the offset of every block that was written
// Only whole blocks of 256 KB can be written, and they are erased before, as the chip does it.
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define BLOCK (1 << 18)
static unsigned char old[BLOCK], new[BLOCK];

static FILE *in(const char *name, const char *mode)
{
	char p[500];
	snprintf(p, sizeof p, "%s/%s", getenv("FEATHER_T"), name);
	FILE *f = fopen(p, mode);
	if (!f) { perror(p); exit(98); }
	return f;
}

static void wrong(const char *what) { fprintf(stderr, "fakechip: %s\n", what); exit(97); }

int main(int argc, char **argv)
{
	long n, cut, bad;
	int how;
	unsigned long mark;
	FILE *f = in("ctl", "r");
	if (fscanf(f, "%ld %ld %d %lu %ld", &n, &cut, &how, &mark, &bad) != 5) wrong("ctl");
	fclose(f);
	if (argc < 2) return 2;
	if (!strcmp(argv[1], "devmem")) {
		unsigned long at = strtoul(argv[2], 0, 0) - mark;
		unsigned v;
		if (at >= 16) wrong("outside the place for the mark");
		f = in("memory", "r+");
		fseek(f, at, SEEK_SET);
		if (argc > 4) { v = strtoul(argv[4], 0, 0); fwrite(&v, 4, 1, f); }
		else { if (fread(&v, 4, 1, f) != 1) return 1; printf("0x%08X\n", v); }
		fclose(f);
		return 0;
	}
	const char *from = 0, *to = 0;
	long bs = 512, skip = 0, seek = 0, count = -1, num, off, size;
	for (int i = 2; i < argc; i++) {
		if (!strncmp(argv[i], "if=", 3)) from = argv[i] + 3;
		if (!strncmp(argv[i], "of=", 3)) to = argv[i] + 3;
		if (!strncmp(argv[i], "bs=", 3)) bs = atol(argv[i] + 3);
		if (!strncmp(argv[i], "skip=", 5)) skip = atol(argv[i] + 5);
		if (!strncmp(argv[i], "seek=", 5)) seek = atol(argv[i] + 5);
		if (!strncmp(argv[i], "count=", 6)) count = atol(argv[i] + 6);
	}
	const char *dev = strstr(to ? to : from, "/dev/mtd") + 8;
	int cached = !strncmp(dev, "block", 5);
	long want = atol(dev + (cached ? 5 : 0));
	f = in("parts", "r");
	do if (fscanf(f, "%ld %ld %ld", &num, &off, &size) != 3) wrong("no such partition"); while (num != want);
	fclose(f);
	if (!to) {
		if (cached) wrong("read from the memory instead of the chip");
		if (count < 0) count = (size + bs - 1) / bs;
		f = in("chip", "r");
		fseek(f, off + skip * bs, SEEK_SET);
		for (long left = count * bs < size - skip * bs ? count * bs : size - skip * bs; left > 0;) {
			size_t r = fread(old, 1, left < BLOCK ? left : BLOCK, f);
			if (!r) break;
			if (fwrite(old, 1, r, stdout) != r) return 1; // the reader has enough
			left -= r;
		}
		return 0;
	}
	int fd = open(from, O_RDONLY);
	if (!cached || bs != BLOCK || read(fd, new, BLOCK) != BLOCK || read(fd, old, 1) != 0) wrong("only whole blocks can be written");
	if (seek < 0 || (seek + 1) * bs > size) wrong("outside the partition");
	off += seek * bs;
	f = in("ctl", "w");
	fprintf(f, "%ld %ld %d %lu %ld\n", ++n, cut, how, mark, bad);
	fclose(f);
	f = in("log", "a");
	fprintf(f, "%ld\n", off);
	fclose(f);
	f = in("chip", "r+");
	fseek(f, off, SEEK_SET);
	if (fread(old, 1, BLOCK, f) != BLOCK) wrong("chip");
	srand(n + off);
	long k = (1 + rand() % (BLOCK / 256 - 1)) * 256;
	if (off == bad) memset(new + 8000, 0, 200);
	if (n == cut) switch (how) {
	case 0: memcpy(new, old, BLOCK); break;                                 // nothing has happened yet
	case 1: memset(new, 0, BLOCK); break;                                   // erasing: the chip first makes everything 0
	case 2: for (long i = 0; i < BLOCK; i++) new[i] = rand(); break;        // erasing: anything
	case 3: memcpy(new, old, BLOCK); memset(new, 0xff, k); break;           // erased up to here
	case 4: memset(new, 0xff, BLOCK); break;                                // erased
	case 5: memset(new + k, 0xff, BLOCK - k); for (int i = 0; i < 28; i++) new[k + i] = rand(); break; // half written
	}
	fseek(f, off, SEEK_SET);
	fwrite(new, 1, BLOCK, f);
	fclose(f);
	if (n == cut) kill(0, SIGKILL);
	return 0;
}
