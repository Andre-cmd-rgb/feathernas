// SPDX-License-Identifier: GPL-2.0-or-later
// Stands in for /bin/busybox in the test chroot. Everything goes to the real one, except:
//  - "dd of=/dev/sd? or /dev/mtdblock4" is counted and logged, and can lose power at any point
//  - "swapoff" edits the fake /proc/swaps
//  - "sync" and "blockdev" are only logged, in /ctl/flush: "number of writes so far, name, disk". "all" = every disk
//  - whatever has to do with the disk named in /ctl/silent takes 100 s and fails, as with a disk that answers nothing
//  - /ctl/unreadable "DEV SECTOR": "dd" gets everything in front of this sector, and then an error
// Files in /ctl: cut "N MODE" (power fails at write N. Mode "late": it is done, but everything before it that was still in the
// cache of a disk is lost), fault "N" (the next N flash writes flip a bit),
// rot N (disk write N stores a wrong bit), n (write counter), log, off (power is off: nothing works any more)
#define _GNU_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

static char buf[64 << 20];

static long num(const char *f, long d)
{
	FILE *p = fopen(f, "r");
	if (p) { if (fscanf(p, "%ld", &d) != 1) {} fclose(p); }
	return d;
}

static void setnum(const char *f, long v)
{
	FILE *p = fopen(f, "w");
	if (p) { fprintf(p, "%ld\n", v); fclose(p); }
}

struct undo { char dev[32]; long long at; long len; }; // what a write has replaced, as long as it may still be lost
static char old[64 << 20];

static void undo_name(char *f, long n) { sprintf(f, "/ctl/undo.%06ld", n); }

static void undo_save(long n, const char *dev, int fd, long long at, long len)
{
	struct undo u = { "", at, len };
	char f[40];
	undo_name(f, n);
	strncpy(u.dev, dev, sizeof u.dev - 1);
	FILE *p = fopen(f, "w");
	if (!p || pread(fd, old, len, at) != len) _exit(98);
	fwrite(&u, sizeof u, 1, p);
	fwrite(old, len, 1, p);
	fclose(p);
}

static void undo(const char *flushed) // flushed: this disk (0: all) has stored everything. "": power is off, all is lost
{
	char f[40];
	struct undo u;
	for (long n = num("/ctl/n", 0); n > 0; n--) {
		undo_name(f, n);
		FILE *p = fopen(f, "r");
		if (!p) continue;
		int ok = fread(&u, sizeof u, 1, p) == 1 && fread(old, u.len, 1, p) == 1;
		fclose(p);
		if (ok && flushed && !*flushed) {
			int fd = open(u.dev, O_WRONLY);
			if (pwrite(fd, old, u.len, u.at) != u.len) _exit(98);
			close(fd);
		}
		if (!flushed || !*flushed || !strcmp(flushed, u.dev)) unlink(f);
	}
}

static void power_off(void)
{
	setnum("/ctl/off", 1);
	kill(getppid(), SIGKILL);
	_exit(99);
}

int main(int argc, char **argv)
{
	if (access("/ctl/off", F_OK) == 0) { kill(getppid(), SIGKILL); _exit(99); }
	if (argc > 1 && !strcmp(argv[1], "swapoff")) {
		FILE *p = fopen("/proc/swaps", "w");
		fputs("Filename\t\t\t\tType\t\tSize\tUsed\tPriority\n", p);
		fclose(p);
		return 0;
	}
	char silent[16] = "-";
	FILE *s = fopen("/ctl/silent", "r");
	if (s) { if (fscanf(s, "%15s", silent) != 1) {} fclose(s); }
	int sync = argc > 1 && !strcmp(argv[1], "sync");
	if (sync || (argc > 3 && !strcmp(argv[1], "blockdev") && !strcmp(argv[2], "--flushbufs"))) {
		// The real ones would flush the whole PC, and everybody here reads the same cache
		const char *dev = argc > 2 ? argv[argc - 1] : 0;
		if (*silent != '-' && (!dev || !strcmp(dev, silent))) { sleep(100); return 1; }
		if (sync) undo(dev);
		if ((s = fopen("/ctl/flush", "a"))) { fprintf(s, "%ld %s %s\n", num("/ctl/n", 0), argv[1], dev ? dev : "all"); fclose(s); }
		return 0;
	}
	if (argc > 3 && !strcmp(argv[1], "flock")) return flock(atoi(argv[3]), LOCK_EX | LOCK_NB) != 0; // not in Debian's static one
	if (argc > 2 && !strcmp(argv[1], "uname") && !strcmp(argv[2], "-r")) { puts("3.4.6"); return 0; }
	if (argc > 3 && !strcmp(argv[1], "ls") && !strcmp(argv[3], "/dev/mtdblock4")) { // a loop device here
		printf("brw-------    1 0        0         31,   %d Dec 24 00:00 /dev/mtdblock4\n", access("/ctl/otherdev", F_OK) ? 4 : 2);
		return 0;
	}
	for (int i = 1; i < argc; i++) // qemu-arm-static answers /proc/cpuinfo itself
		if (!strcmp(argv[i], "/proc/cpuinfo")) argv[i] = "/proc/cpuinfo.nas";
	const char *in = 0, *out = 0;
	long bs = 512, seek = 0, skip = 0, count = -1;
	if (argc > 1 && !strcmp(argv[1], "dd"))
		for (int i = 2; i < argc; i++) {
			if (!strncmp(argv[i], "if=", 3)) in = argv[i] + 3;
			if (!strncmp(argv[i], "of=", 3)) out = argv[i] + 3;
			if (!strncmp(argv[i], "bs=", 3)) bs = atol(argv[i] + 3);
			if (!strncmp(argv[i], "seek=", 5)) seek = atol(argv[i] + 5);
			if (!strncmp(argv[i], "skip=", 5)) skip = atol(argv[i] + 5);
			if (!strncmp(argv[i], "count=", 6)) count = atol(argv[i] + 6);
		}
	if ((in && !strcmp(in, silent)) || (out && !strcmp(out, silent))) { sleep(100); return 1; }
	char worn[16] = "";
	long long sector = 0, from = (long long)skip * bs;
	if ((s = fopen("/ctl/unreadable", "r"))) { if (fscanf(s, "%15s %lld", worn, &sector) != 2) *worn = 0; fclose(s); }
	if (in && !strcmp(in, worn) && sector * 512 >= from && (count < 0 || sector * 512 < from + (long long)count * bs)) {
		int fi = open(in, O_RDONLY), fo = out ? open(out, O_WRONLY | O_CREAT | O_TRUNC, 0600) : 1;
		long len = (sector * 512 - from) / bs * bs;
		if ((out && !strncmp(out, "/dev/", 5)) || len > (long)sizeof buf || pread(fi, buf, len, from) != len || write(fo, buf, len) != len) _exit(98);
		fprintf(stderr, "dd: %s: Input/output error\n", in);
		return 1;
	}
	int flash = out && !strncmp(out, "/dev/mtd", 8);
	if (!out || (!flash && strncmp(out, "/dev/sd", 7))) {
		if (strstr(argv[0], "busybox")) argv[0] = "busybox"; // else: started under the name of a tool
		execv("/bin/busybox.real", argv);
		_exit(127);
	}
	int fi = open(in, O_RDONLY), fo = open(out, (flash ? O_WRONLY : O_RDWR) | O_CLOEXEC);
	if (fi < 0 || fo < 0 || (skip && lseek(fi, skip * bs, SEEK_SET) < 0)) return 1;
	long want = count < 0 ? (long)sizeof buf : count * bs, len = 0, r;
	while (len < want && (r = read(fi, buf + len, want - len)) > 0) len += r;
	long n = num("/ctl/n", 0) + 1, at = 0;
	char mode[32] = "";
	setnum("/ctl/n", n);
	FILE *p = fopen("/ctl/log", "a");
	fprintf(p, "%ld %s %lld %ld\n", n, out, (long long)seek * bs, len);
	fclose(p);
	if ((p = fopen("/ctl/cut", "r"))) { if (fscanf(p, "%ld %31s", &at, mode) != 2) at = 0; fclose(p); }
	long done = len;
	if (at == n) {
		if (!strcmp(mode, "none")) done = 0;
		else if (!strcmp(mode, "half")) done = len / 1024 * 512;
		else if (!strcmp(mode, "all")) done = len;
		else done = atol(mode); // so many bytes
		if (flash && strcmp(mode, "none")) memset(buf + done, 0xff, len - done), done = len; // erased, rest not programmed
	}
	long flips = flash ? num("/ctl/fault", 0) : 0;
	if (flips > 0) { buf[777] ^= 4; setnum("/ctl/fault", flips - 1); }
	if (!flash && num("/ctl/rot", 0) == n) buf[len / 2] ^= 4;
	if (!strcmp(mode, "late")) {
		if (at == n) undo(""), done = len;
		else undo_save(n, out, fo, (long long)seek * bs, len);
	}
	if (pwrite(fo, buf, done, (off_t)seek * bs) != done) return 1;
	if (at == n) power_off();
	return 0;
}
