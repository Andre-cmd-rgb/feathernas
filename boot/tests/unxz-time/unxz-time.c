// SPDX-License-Identifier: GPL-2.0-or-later
/* How long does this processor need to unpack a kernel image? Uses the kernel's own XZ code in the same
 * one-shot mode as the start of a zImage. The chip's watchdog leaves 21 s for this and the first steps of
 * the kernel. Reads one file, writes nothing.   usage: unxz-time IMAGE
 */
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include "xz_config.h"

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }

int main(int argc, char **argv)
{
	static const uint8_t magic[6] = { 0xFD, '7', 'z', 'X', 'Z', 0 };
	struct stat st;
	int fd = argc == 2 ? open(argv[1], O_RDONLY) : -1;
	if (fd < 0 || fstat(fd, &st)) { fprintf(stderr, "usage: unxz-time IMAGE\n"); return 2; }
	size_t n = st.st_size, max = 64 << 20, i;
	uint8_t *in = malloc(n), *out = malloc(max), *copy = malloc(n);
	if (!in || !out || !copy || read(fd, in, n) != (ssize_t)n) { fprintf(stderr, "not enough memory\n"); return 1; }
	memset(out, 1, max);
	xz_crc32_init();
	for (i = 0; i + 6 < n; i++) {
		if (memcmp(in + i, magic, 6)) continue;
		struct xz_buf b = { .in = in + i, .in_size = n - i, .out = out, .out_size = max };
		struct xz_dec *s = xz_dec_init(XZ_SINGLE, 0);
		double t = now();
		enum xz_ret r = xz_dec_run(s, &b);
		t = now() - t;
		xz_dec_end(s);
		if (r != XZ_STREAM_END) continue;
		printf("unpacked %zu to %zu bytes in %.2f s\n", b.in_pos, b.out_pos, t);
		t = now(); memcpy(copy, in, n); xz_crc32(copy, n, 0);
		printf("one copy and one checksum of the image: %.2f s\n", now() - t);
		return 0;
	}
	fprintf(stderr, "no XZ data in there\n");
	return 1;
}
