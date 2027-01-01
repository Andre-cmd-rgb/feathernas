// SPDX-License-Identifier: GPL-2.0-or-later
// feather-tool copy STATUS TO FROM IDENTITY HOW NAME [FROM IDENTITY HOW NAME]...
// feather-tool parts DISK SYS      is there a disk in SYS (/sys/block/sdc) for every partition in the table of DISK? Exit 0: yes, or no table
// feather-tool idle DISK NUMBER   is partition NUMBER, which cannot be read, one that systems make for themselves, or empty? Exit 0: yes
// feather-tool unclean DEVICE     was this file system not closed properly? Exit 0: it was, 1: it was not, 2: and it is not to be copied
// feather-tool unused DEVICE      has nobody opened the file system on it? Exit 0: nobody
// feather-tool pick STATUS STOP LIST DATA FROM NAME HOW   copies what somebody has chosen on a stick, see the end of this file
//
// Brings what is new or changed on USB sticks to the NAS. FROM is where a file system is mounted, for reading only. Each one
// has a folder of its own in TO, found by its IDENTITY (an attribute of that folder, so people may rename it). A new one gets
// the NAME of the stick. In there:
//
//   Files/                              each file as it was on the stick the last time
//   Older versions/2026-12-25 15.04.05/ what was replaced by that copy, with the same folders around it
//
// HOW is "new" or "all", see the fourth rule. FROM "-" stands for a part of the stick that cannot be read; NAME says which. STATUS is a JSON file for the page.
//
// The rules:
// - Nothing that is on the NAS is deleted or written over. What has changed on the stick is moved to "Older versions" first.
//   What is gone from the stick stays in Files: people empty the card of a camera after copying it.
// - No hard links between dated folders: all names of such a file are one file, so whoever changes it in one folder changes it
//   in all, and a second name stays open for somebody who is shut out later (kernel/patches/shares/rules.md).
// - A file gets its name only when all of it is on the disks, was read back from there and is the same. Until then it has no
//   name at all (O_TMPFILE): after a power cut the file system throws it away by itself.
// - Same size and same time: not copied again. With "all", or if the time is one that a clock shows that was never set, such files are
//   compared. Same size, other time: always compared.
// - No link is ever followed, on neither side. Links and devices on the stick are skipped.
// - What does not fit, with some space left free, is not begun.
// - "Done" has to be proven, because people empty a card after it. FAT does not report a folder that cannot be read: the folder only
//   looks shorter. So the stick is counted again after each round of copying. It is done when that found nothing more to copy, saw
//   no less than any round before, the disk refused nothing meanwhile, and the kernel found nothing wrong with the file system since
//   it was opened, see proven() and hear().
//   In any doubt the message says what may be missing, and not to empty the stick yet.

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <limits.h>
#include <linux/capability.h>
#include <linux/openat2.h>
#include <locale.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>
#include <wchar.h>
#include <wctype.h>

#ifndef FILES_UID
#define FILES_UID 1000 // user and group feather-files, see users.txt
#endif
#define OWNER_GID 1001 // group feather-owner: may do everything in folders with rules of their own
#ifndef IDENTITY
#define IDENTITY "trusted.feather-usb" // only root sees it, and the file server never shows it
#endif
#ifndef FOLDERS
#define FOLDERS false // true: a folder is as good as a stick. Only for tests/test_tool.py
#endif
#define RULES "system.posix_acl_access"
#define FILES "Files"
#define OLDER "Older versions"
#define NEW ".new stick"      // for a moment

#define DEPTH 64           // folders in folders. A damaged file system can have a folder that is inside itself
#define ENTRIES 5000000    // for the same reason
#ifndef PATIENCE
#define PATIENCE 1800      // seconds in which not a single file could be read: the stick is dying, each try may take a minute
#endif
#define ROUNDS 3           // of copying, until all of it was there in one of them
#define CHUNK (1 << 20)
#define SLOTS 8            // chunks in memory, until they were read back
#define BATCH 128          // small files at once
#define YEAR_2000 946684800
#define PER_FILE 4096      // what a file costs besides its content, for the progress bar and the free space

enum { MOST = 32 }; // file systems that are open at once

// WHAT IS KEPT WHERE. Everything that was ever wrong with "done" was something of one stick, one round or one mount in the wrong place.
// So: what belongs to one file system is in struct stick, what belongs to one round is in usb.round, and only the rest is in usb.

// One file system. From the start of the program, just after it was opened, to the end. Nothing of it touches another one
struct stick {
	const char *from, *id, *name;
	bool all;                  // compare everything
	int in, files, home;       // on the stick; its folder Files and the one around it. -1: not there (yet)
	dev_t dev;
	char block[64];            // exists as long as the stick is plugged in. Empty: not known
	char part[32], disk[32];   // sdc1 and sdc, as the kernel calls them in its log
	bool usb;                  // a real one, not a folder of a test
	int raw, log;              // the partition itself, and the log of the kernel. -1: not known
	long seq;                  // the number of the disk. Another card in the reader has another one

	// Only ever set by proven(): all of it is on the NAS, and there is nothing that speaks against it. Taken away again if the stick is
	// not there at the end. Without this mark on every file system, nobody says "done"
	bool proven;

	// Why not. Once set, these stay to the end
	const char *ended;         // no point in going on with this one: the sentence for the page, with %s for its name
	const char *unclean;       // the same, but it is copied
	time_t wasted;             // seconds in which it did not even give the names of its files
	bool heard;                // the word of "usb-copy" in the log, just before this file system was opened
	bool damaged, hidden;      // the kernel, about the file system since then: it is damaged, or messages may be missing
	unsigned long long when[10]; // of the last ones, in microseconds
	unsigned lines;            // of them

	// From the start of a round of copying to the end of the count after it. The first count stands alone
	long errors;               // how many commands the disk had refused before. -1: it does not say
	bool disk_said;            // the kernel, about the disk
	unsigned failed;           // what could not be copied
	char names[600];           // the first five of them

	// From one count to the next
	unsigned same, skipped, entries;
	bool complained;           // the disk or the kernel
	bool sum;                  // the numbers fit: what is not on the NAS has a name
	unsigned most;             // entries that were ever seen in a count or a round of copying. Never gets less
};

// A small file that is written but was not read back yet. Until the next flush(), at the end of a round at the latest
struct small { int fd, dir; char *name, *path; struct timespec time; size_t at, len; bool changed; };

static struct stick *sticks;
static int count; // of them

static struct {
	// The whole program
	const char *status;
	time_t began;              // the clock may be set meanwhile, and then a time in the future would be none any more
	int out;                   // the folder TO
	unsigned files, changed;   // that are new on the NAS, or in another version
	unsigned long long bytes, total, maybe; // for the bar, and whether it fits. From the first counts
	unsigned long long more;   // files and folders that will be new on the NAS
	bool stop;                 // the NAS itself has a problem: nothing goes on
	char error[600];           // which one
	time_t shown;
	char message[8192];

	// Until the next flush()
	struct small small[BATCH];
	int waiting;
	size_t used;

	// One round with one file system. all_of() begins it with zeros
	struct round {
		struct stick *now;
		bool counting;         // or copying
		bool first;            // counting: before anything was compared
		unsigned entries;      // files and folders on the stick
		unsigned left;         // counting: what is not on the NAS, or cannot be read
		unsigned same, skipped; // counting
		unsigned inside;       // counting: looks the same, but its size and time prove nothing. The round before must have looked inside
		unsigned looked;       // copying: files of that kind that were compared, or are new
		unsigned unsure;       // copying: files of that kind that could not be read. They have a name in the message
		time_t bad_since;      // copying: nothing could be read since then, by the clock that nobody sets. 0: the last file was good
		int older;             // copying: this copy's folder in Older versions, -1: not needed yet
		bool top;              // "pick": this goes into the shared folder itself
	} round;

	// Only for "pick"
	struct {
		bool on;
		int status;            // the file for the page, open since before the rights of root went away
		const char *stop;      // as soon as this file is there, nobody wants the rest any more
		bool both;             // a name that is taken: the new one gets a number. Else it is left out
		bool stopped, all;     // all: the source is the stick itself, not a folder on it
		bool top;              // the target is the shared folder itself
		size_t above;          // bytes of the path from the shared folder to the target
		bool moved;            // a folder that was being filled is not where it was any more
		unsigned folders, there, renamed;
	} pick;
} usb = { .out = -1 };

// Not in there: what has a value at the start is in the file of the program, and that is always in RAM
static uint8_t buf[SLOTS * CHUNK], back[CHUNK], sector[4096] __attribute__((aligned(4096)));

// --- What the page hears ---

// Appends at most `most` bytes of a name from a stick: valid UTF-8, nothing that could upset JSON
static size_t clean(char *to, size_t n, size_t size, const char *name, size_t most)
{
	mbstate_t st = { 0 };
	wchar_t w;
	size_t end = n + most;
	for (size_t left = strlen(name); left && n < end && n + 8 < size;) {
		size_t len = mbrtowc(&w, name, left, &st);
		if (len == 0 || len > left) { // not UTF-8
			memset(&st, 0, sizeof st);
			to[n++] = '?';
			len = 1;
		} else if (w < ' ' || (w >= 127 && w < 160) || w == '"' || w == '\\')
			to[n++] = '?';
		else {
			memcpy(to + n, name, len);
			n += len;
		}
		name += len;
		left -= len;
	}
	to[n] = 0;
	return n;
}

static void hear(struct stick *s);
static time_t seconds(void);

// The kernel's log has room for 512 KB, and others write into it too: each login over SSH takes 400 bytes. So it is read once a second,
// for every stick, whatever is being done: also while thousands of files are only counted. What nobody has read in time is a doubt
static void keep_up(void)
{
	static time_t last;
	time_t now = seconds();
	if (now == last) return;
	last = now;
	for (int i = 0; i < count; i++) hear(&sticks[i]);
}

static void tell(const char *state);

static void status(const char *state)
{
	if (usb.pick.on) return tell(state);
	char path[160], label[200] = "";
	time_t t = time(NULL);
	keep_up();
	unsigned failed = 0, same = 0, skipped = 0;
	if (!strcmp(state, "copying") && t == usb.shown) return;
	usb.shown = t;
	for (int i = 0; i < count; i++) {
		struct stick *s = &sticks[i];
		size_t n = strlen(label);
		failed += s->failed;
		same += s->same;
		skipped += s->skipped;
		if (!s->most || n + 60 > sizeof label) continue; // nothing on it
		n += snprintf(label + n, sizeof label - n, "%s", n ? ", " : "");
		clean(label, n, sizeof label, s->name[0] ? s->name : "USB stick", 40);
	}
	// The last count has met the new ones as well
	same -= same < usb.files + usb.changed ? same : usb.files + usb.changed;
	snprintf(path, sizeof path, "%s.new", usb.status);
	FILE *f = fopen(path, "we");
	if (!f) return;
	fprintf(f, "{\"state\":\"%s\",\"stick\":\"%s\",\"files\":%u,\"changed\":%u,\"same\":%u,\"skipped\":%u,\"failed\":%u,\"bytes\":%llu,\"total\":%llu,\"message\":\"%s\"}\n",
		state, label, usb.files, usb.changed, same, skipped, failed, usb.bytes, usb.total, usb.message);
	if (fclose(f) == 0) rename(path, usb.status);
}

// The NAS has a problem: nothing goes on
static void stop(const char *what)
{
	int e = errno;
	if (usb.stop) return;
	usb.stop = true;
	if (e == EROFS) snprintf(usb.error, sizeof usb.error, "The disks of the NAS can only be read right now, so nothing more was copied.");
	else if (e == ENOSPC || e == EDQUOT) snprintf(usb.error, sizeof usb.error, "The NAS is full. What was copied so far is complete. Make room, then %s.", usb.pick.on ? "copy the rest" : "plug the stick in again");
	else snprintf(usb.error, sizeof usb.error, "%s: %s.", what, strerror(e));
}

// --- What the disk and the kernel say about the stick, whatever its file system hides ---

static int open_part(const struct stick *s)
{
	char path[48];
	snprintf(path, sizeof path, "/dev/%s", s->part);
	return open(path, O_RDONLY | O_CLOEXEC);
}

static long number(const struct stick *s, const char *file, int base) // from /sys. -1: there is none
{
	char path[120], text[32];
	snprintf(path, sizeof path, "%s/%s", s->block, file);
	FILE *f = s->block[0] ? fopen(path, "re") : NULL;
	bool ok = f && fgets(text, sizeof text, f);
	if (f) fclose(f);
	return ok ? strtol(text, NULL, base) : -1;
}

// Seen from the disk itself or from one of its partitions
static long refused(const struct stick *s) { long n = number(s, "../device/ioerr_cnt", 16); return n < 0 ? number(s, "device/ioerr_cnt", 16) : n; }
static long disk_number(const struct stick *s) { long n = number(s, "../diskseq", 10); return n < 0 ? number(s, "diskseq", 10) : n; }

static void know(struct stick *s)
{
	char path[PATH_MAX], real[PATH_MAX], *p;
	s->raw = s->log = s->errors = s->seq = -1;
	if (!s->block[0] || !realpath(s->block, real)) return;
	snprintf(s->part, sizeof s->part, "%s", strrchr(real, '/') + 1);
	snprintf(path, sizeof path, "%s/partition", real);
	if (access(path, F_OK) == 0 && (p = strrchr(real, '/'))) *p = 0;
	snprintf(s->disk, sizeof s->disk, "%s", strrchr(real, '/') + 1);
	snprintf(path, sizeof path, "%s/device/ioerr_cnt", real);
	if (FOLDERS || access(path, F_OK) < 0) return; // a folder of a test lies on the disk of that computer, which is no stick
	s->usb = true;
	snprintf(path, sizeof path, "/dev/%s", s->part);
	s->raw = open(path, O_RDONLY | O_DIRECT | O_CLOEXEC);
	s->log = open("/dev/kmsg", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	s->seq = disk_number(s);
}

// Is it still plugged in, and the same card in the reader? Only the disk itself knows: it has to read something, not the memory
static bool there(const struct stick *s)
{
	if (!s->block[0]) return true;
	return number(s, "size", 10) > 0 && (s->seq < 0 || disk_number(s) == s->seq) && (s->raw < 0 || pread(s->raw, sector, sizeof sector, 0) > 0);
}

// What the kernel has written into its log since the last time. ext4 tells of damage once, and then keeps quiet for as long as the file system
// is open, whatever it leaves out. So that stays true for all rounds. Only what the disk itself could not do begins again with each round:
// maybe it can the next time. "usb-copy" writes a line before each try to open the file system: what is older belongs to something else
static void hear(struct stick *s)
{
	char line[8192], file_system[40], disk[40], opened[48], beyond[40];
	snprintf(file_system, sizeof file_system, "%s)", s->part); // "FAT-fs (sdc1): error, ", "EXT4-fs error (device sdc1): "
	snprintf(disk, sizeof disk, "dev %s,", s->disk);           // "I/O error, dev sdc, sector "
	snprintf(opened, sizeof opened, "usb: opening %s\n", s->part);
	snprintf(beyond, sizeof beyond, "%s: rw=", s->part); // "attempt to access beyond end of device", and in the same message "sdc1: rw=0, sector="
	int lost = 0;
	while (s->log >= 0) {
		ssize_t n = read(s->log, line, sizeof line - 1);
		// Some of it was lost before we could read it, or (EINVAL, not with this buffer) a line is too long. The next one can be read
		if (n < 0 && (errno == EPIPE || errno == EINVAL) && lost++ < 1000) {
			s->hidden = true;
			continue;
		}
		if (n <= 0) break;
		line[n] = 0;
		// "3,1234,56789,-;text": the first number is below 8 if it is from the kernel itself. Up to 4: a warning or worse
		int level = atoi(line);
		char *time = strchr(line, ','), *text = strchr(line, ';');
		if (!time || !(time = strchr(time + 1, ',')) || !text) continue;
		if (level >= 8) {
			if (!strncmp(text + 1, opened, strlen(opened))) {
				s->heard = true;
				s->damaged = s->hidden = s->disk_said = false;
				s->lines = 0;
			}
			continue;
		}
		// The file system is longer than its partition. For the kernel that is only a piece of information, and NTFS and exFAT show a folder that
		// goes over the end as a shorter one
		if (strstr(text, "beyond end of device") && strstr(text, beyond)) s->damaged = true;
		if (level > 4) continue;
		if (strstr(text, disk)) s->disk_said = true;
		// The number of free clusters is wrong on many cards, and nobody needs it
		if (!strstr(text, file_system) || strstr(text, "FSINFO")) continue;
		// FAT tries a block again each time, so this is about the disk. All others are about the file system
		if (strstr(text, "bread(block") || strstr(text, "FAT read failed")) s->disk_said = true;
		else s->damaged = true;
		// After 10 in 5 seconds the kernel leaves out the rest
		unsigned long long now = strtoull(time + 1, NULL, 10), *slot = &s->when[s->lines++ % 10];
		if (s->lines > 9 && now - s->when[s->lines % 10] < 5500000) s->hidden = true;
		*slot = now;
	}
}

static void listen(struct stick *s) // before the first count, and before each round of copying. Not before the count after it
{
	hear(s); // what was before does not count
	s->errors = refused(s);
	s->disk_said = false;
}

static bool lasting(const struct stick *s) { return s->usb && (s->damaged || s->hidden || !s->heard); } // no further round helps

static bool complained(struct stick *s)
{
	hear(s);
	return refused(s) != s->errors || s->disk_said || lasting(s);
}

static time_t seconds(void) // by the clock that nobody sets
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec;
}

static void end(struct stick *s, const char *why) { if (!s->ended) s->ended = why; }

static void hopeless(void)
{
	end(usb.round.now, "%s can hardly be read any more, so its copy has ended early. What was copied so far is complete. Save the rest with another computer.");
}

static void pulled_out(struct stick *s)
{
	s->proven = false;
	if (usb.pick.on) return end(s, "%s was pulled out too early. What was copied so far is complete.");
	end(s, "%s was pulled out too early. What was copied so far is complete. Plug it in again, and the rest follows.");
}

static bool over(void) { return usb.stop || usb.round.now->ended; }

// One file or folder on the stick cannot be read: remember the first names, go on. Unless the stick is not there any more
static void failed_as(const char *name, const char *why)
{
	struct stick *s = usb.round.now;
	if (over()) return;
	if (!there(s)) return pulled_out(s);
	if (usb.round.counting) return (void)usb.round.left++;
	if (!usb.round.bad_since) usb.round.bad_since = seconds();
	if (seconds() - usb.round.bad_since > PATIENCE) hopeless();
	if (s->failed++ >= 5) return;
	size_t len = strlen(s->names);
	len += snprintf(s->names + len, sizeof s->names - len, "%s", len ? ", " : "");
	len = clean(s->names, len, sizeof s->names, name, 60);
	snprintf(s->names + len, sizeof s->names - len, "%s", why);
}

static void failed(const char *name) { failed_as(name, ""); }

// NTFS: a file can be there with its name, size and time, while its content is somewhere else. Windows marks it (a "reparse point"), and the
// kernel knows only some of these marks. For the others it gives zeros, and they would look like a good copy.
// NULL: the content is on the stick. Otherwise what stands behind its name in the message
static const char *elsewhere(int in, const struct stat *st)
{
	enum { SPARSE = 0x200, REPARSE = 0x400, OFFLINE = 0x1000, ENCRYPTED = 0x4000, ON_OPEN = 0x40000, ON_READ = 0x400000 };
	static const char cloud[] = " (is only in the cloud, not on the stick)";
	uint32_t is;
	uint8_t x;
	if (fgetxattr(in, "system.ntfs_attrib", &is, sizeof is) != sizeof is || !(is & (REPARSE | ENCRYPTED))) return NULL;
	if (S_ISDIR(st->st_mode)) return is & REPARSE && is & (OFFLINE | ON_OPEN | ON_READ) ? cloud : NULL; // it may have more files than it shows
	// Compressed by the system, deduplicated, or encrypted for one account
	if (st->st_size && pread(in, &x, 1, 0) < 0 && errno == EOPNOTSUPP) return " (only Windows can read it)";
	// One that was fetched keeps its mark, but then it has all of its blocks. A small one lies in the record of the file itself, where the kernel
	// counts whole blocks only, so less than one block may be missing. One with holes is never there
	unsigned long long have = (unsigned long long)st->st_blocks * 512, size = st->st_size;
	bool holes = have < size && (is & SPARSE || size - have >= 512);
	// Windows itself says that it is not here. It may have its blocks, but nobody has written the content into them
	return is & REPARSE && (holes || is & (OFFLINE | ON_OPEN | ON_READ)) ? cloud : NULL;
}

// --- Space on the NAS ---

static unsigned long long room(void) // what a copy may use
{
	struct statvfs v;
	if (fstatvfs(usb.out, &v) < 0) return stop("The NAS has a problem"), 0;
	unsigned long long keep = (unsigned long long)v.f_blocks * v.f_frsize / 50, free = (unsigned long long)v.f_bavail * v.f_frsize; // 2 %, at most 4 GB
	if (keep > 4ull << 30) keep = 4ull << 30;
	return free > keep ? free - keep : 0;
}

static bool space(void)
{
	if (usb.stop) return false;
	if (room()) return true;
	errno = ENOSPC;
	return stop(""), false;
}

// --- Folders on the NAS ---

static int open_dir(int at, const char *name) { return openat(at, name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC); }

// Opens it and makes it before that if it is not there. Only a new one gets an owner: people may have given an old one rules of its own
static int make_dir(int at, const char *name)
{
	int fd = open_dir(at, name);
	if (fd >= 0 || errno != ENOENT) return fd;
	if (mkdirat(at, name, 0700) < 0 || (fd = open_dir(at, name)) < 0) return -1;
	if (fchown(fd, FILES_UID, FILES_UID) == 0 && fchmod(fd, 02770) == 0) return fd;
	close(fd);
	return -1;
}

// A folder in Older versions is open for the same people as the one that its files come from
static int make_like(int at, const char *name, int like)
{
	struct stat st;
	char rules[4096];
	int fd = open_dir(at, name);
	if (fd >= 0 || errno != ENOENT) return fd;
	if (fstat(like, &st) < 0) return -1;
	ssize_t n = fgetxattr(like, RULES, rules, sizeof rules);
	if (n < 0 && errno != ENODATA && errno != EOPNOTSUPP) return -1;
	if (mkdirat(at, name, 0700) < 0 || (fd = open_dir(at, name)) < 0) return -1;
	if ((n > 0 && fsetxattr(fd, RULES, rules, n, 0) < 0) || fchown(fd, st.st_uid, st.st_gid) < 0 || fchmod(fd, st.st_mode & 07777) < 0) {
		close(fd);
		return -1;
	}
	return fd;
}

static bool numbered(int at, char *name, size_t size, const char *wanted) // "KINGSTON 2" if there is a KINGSTON. For Windows, "Kingston" is the same
{
	for (int i = 1; i < 1000; i++) {
		bool taken = false;
		struct dirent *e;
		if (i == 1) snprintf(name, size, "%s", wanted);
		else snprintf(name, size, "%s %d", wanted, i);
		int fd = open_dir(at, ".");
		DIR *dir = fd < 0 ? NULL : fdopendir(fd);
		if (!dir) return false;
		while ((e = readdir(dir))) taken |= !strcasecmp(e->d_name, name);
		closedir(dir);
		if (!taken) return true;
	}
	errno = EEXIST;
	return false;
}

// The folder of a stick, by its identity. Two file systems that look the same and are plugged in together are still two:
// `taken` are those that this copy uses already
static int home_of(const char *id, const struct stick *taken, int count)
{
	struct dirent *e;
	int fd = open_dir(usb.out, "."), found = -1;
	DIR *dir = fd < 0 ? NULL : fdopendir(fd);
	if (!dir) return stop("The folder for the copies cannot be opened"), -1;
	while (found < 0 && (e = readdir(dir))) {
		char has[256];
		struct stat a, b;
		if (e->d_name[0] == '.' || (found = open_dir(usb.out, e->d_name)) < 0) continue;
		ssize_t n = fgetxattr(found, IDENTITY, has, sizeof has);
		bool ours = n == (ssize_t)strlen(id) && !memcmp(has, id, n) && fstat(found, &a) == 0;
		for (int i = 0; ours && i < count; i++)
			if (taken[i].home >= 0 && fstat(taken[i].home, &b) == 0 && a.st_ino == b.st_ino && a.st_dev == b.st_dev) ours = false;
		if (ours) break;
		close(found);
		found = -1;
	}
	closedir(dir);
	return found;
}

static bool make_home(struct stick *s)
{
	char want[80], name[100];
	if (s->home < 0) {
		// What Windows does not allow in a name, and no dots or spaces at its end
		size_t n = clean(want, 0, sizeof want, s->name, 48);
		for (char *p = want; *p; p++) if (strchr("<>:\"/|?*", *p)) *p = '_';
		while (n && (want[n - 1] == ' ' || want[n - 1] == '.')) want[--n] = 0;
		if (!n || want[0] == '.' || want[0] == ' ') strcpy(want, "USB stick");
		// It gets its name when it has its mark. Without that, a power cut in between would leave a folder that nobody knows
		if (!numbered(usb.out, name, sizeof name, want) || (s->home = make_dir(usb.out, NEW)) < 0) return stop("The folder for the stick cannot be made"), false;
		if (fsetxattr(s->home, IDENTITY, s->id, strlen(s->id), 0) < 0 || renameat2(usb.out, NEW, usb.out, name, RENAME_NOREPLACE) < 0) return stop("The folder for the stick cannot be marked"), false;
	}
	if (s->files < 0 && (s->files = make_dir(s->home, FILES)) < 0) return stop("The folder for the stick cannot be made"), false;
	return true;
}

// --- Older versions ---

// Moves what has this name in Files to the folder of this copy. `path` is where it is, "Holidays/2026/", empty at the top
static bool put_aside(int dir, const char *name, const char *path)
{
	struct stick *s = usb.round.now;
	bool ok = false;
	if (usb.round.older < 0) {
		char date[32], unique[48];
		time_t t = time(NULL);
		strftime(date, sizeof date, "%Y-%m-%d %H.%M.%S", localtime(&t));
		int all = make_dir(s->home, OLDER);
		if (all >= 0 && numbered(all, unique, sizeof unique, date)) usb.round.older = make_like(all, unique, s->files);
		if (all >= 0) close(all);
	}
	int to = usb.round.older < 0 ? -1 : dup(usb.round.older), from = dup(s->files);
	char *parts = strdup(path), *rest = parts;
	for (char *p; parts && to >= 0 && from >= 0 && (p = strsep(&rest, "/"));) {
		if (!*p) continue;
		int f = open_dir(from, p), t = f < 0 ? -1 : make_like(to, p, f);
		close(from);
		close(to);
		from = f;
		to = t;
	}
	if (parts && to >= 0 && from >= 0) ok = renameat2(dir, name, to, name, RENAME_NOREPLACE) == 0;
	int e = errno;
	free(parts);
	if (to >= 0) close(to);
	if (from >= 0) close(from);
	errno = e;
	if (ok || e == ENOENT) return true; // somebody has just deleted it
	if (e == EEXIST) failed(name); // a damaged file system can have a name twice
	else stop("The older version of a file cannot be kept");
	return false;
}

// --- Files ---

static bool all_zero(const uint8_t *p, size_t n) { return !n || (!p[0] && !memcmp(p, p + 1, n - 1)); }

// Everything or nothing: less than the file system has promised is damage. False: the stick cannot be read
static bool read_all(int fd, uint8_t *p, size_t n, off_t at)
{
	while (n) {
		ssize_t r = pread(fd, p, n, at);
		if (r < 0 && errno == EINTR) continue;
		if (r <= 0) return false;
		p += r;
		at += r;
		n -= r;
	}
	return true;
}

static bool write_all(int fd, const uint8_t *p, size_t n, off_t at)
{
	if (all_zero(p, n)) return true; // stays a hole
	while (n) {
		ssize_t r = pwrite(fd, p, n, at);
		if (r < 0 && errno == EINTR) continue;
		if (r <= 0) return stop("The NAS cannot store a file"), false;
		p += r;
		at += r;
		n -= r;
	}
	return true;
}

// Waits until this part is on the disks, forgets it in memory, reads it from the disks and compares
static bool same_on_disk(int fd, const uint8_t *p, size_t n, off_t at)
{
	if (!n) return true;
	if (sync_file_range(fd, at, n, SYNC_FILE_RANGE_WAIT_BEFORE | SYNC_FILE_RANGE_WRITE | SYNC_FILE_RANGE_WAIT_AFTER) < 0) return stop("The NAS cannot store a file"), false;
	posix_fadvise(fd, at, n, POSIX_FADV_DONTNEED);
	errno = EIO;
	if (!read_all(fd, back, n, at)) return stop("The NAS cannot read what it has just stored"), false;
	if (!memcmp(p, back, n)) return true;
	if (!usb.stop) snprintf(usb.error, sizeof usb.error, "What the NAS has stored is not the same as on the stick, so the copy has ended. The memory or a disk of the NAS may be failing.");
	return usb.stop = true, false;
}

// A new file without a name, in the folder where it will get one
static int new_file(int dir)
{
	int fd = openat(dir, ".", O_TMPFILE | O_RDWR | O_CLOEXEC, usb.pick.on ? 0664 : 0600);
	if (fd < 0) stop("The NAS cannot store a file");
	return fd;
}

// The time as the ext4 of the NAS can store it: from 1901 to 2446. An empty field on NTFS is the year 1601
static struct timespec as_kept(struct timespec t)
{
	const long long first = -2147483648ll, last = 15032385535ll;
	if (t.tv_sec <= first) return (struct timespec){ .tv_sec = first };
	if ((long long)t.tv_sec >= last) return (struct timespec){ .tv_sec = last };
	return t;
}

static bool same_moment(struct timespec a, struct timespec b) { return a.tv_sec == b.tv_sec && a.tv_nsec == b.tv_nsec; }

// Is this what a clock shows that was never set? They begin on 1 January of some year. In any time zone
static bool no_clock(time_t t)
{
	if (t < YEAR_2000 || t > usb.began) return true;
	for (int hours = -12; hours <= 14; hours += 13) {
		time_t there = t + hours * 3600;
		struct tm d;
		if (gmtime_r(&there, &d) && d.tm_mon == 0 && d.tm_mday <= 2) return true;
	}
	return false;
}

// Do size and time prove nothing for such a file?
static bool must_look(const struct timespec *time) { return usb.round.now->all || no_clock(time->tv_sec); }

static bool finish(int fd, off_t size, const struct timespec *time)
{
	struct timespec times[2] = { as_kept(*time), as_kept(*time) };
	// Something that was picked has its owner already, and its rules from the folder that it is in
	bool ours = usb.pick.on || (fchown(fd, FILES_UID, FILES_UID) == 0 && fchmod(fd, 0660) == 0);
	if (ours && ftruncate(fd, size) == 0 && futimens(fd, times) == 0) return true;
	return stop("The NAS cannot store a file"), false;
}

static void name_picked(int fd, int dir, const char *name);

// The file is complete: now it gets its name, and what had that name before moves away
static void name_it(int fd, int dir, const char *name, const char *path, const struct timespec *time, bool changed)
{
	char proc[40];
	if (usb.pick.on) return name_picked(fd, dir, name);
	if (usb.stop || (changed && !put_aside(dir, name, path))) return;
	snprintf(proc, sizeof proc, "/proc/self/fd/%d", fd);
	if (linkat(AT_FDCWD, proc, dir, name, AT_SYMLINK_FOLLOW) == 0) {
		if (changed) usb.changed++;
		else usb.files++;
		usb.round.looked += must_look(time);
	} else if (errno == EINVAL || errno == ENAMETOOLONG || errno == EILSEQ || errno == EEXIST || errno == ENOENT) failed(name); // a problem of this name only
	else stop("The NAS cannot store a file");
}

static void flush(void)
{
	for (int i = 0; i < usb.waiting && !usb.stop; i++) sync_file_range(usb.small[i].fd, 0, 0, SYNC_FILE_RANGE_WRITE); // all at once
	for (int i = 0; i < usb.waiting && !usb.stop; i++) {
		struct small *s = &usb.small[i];
		if (same_on_disk(s->fd, buf + s->at, s->len, 0)) finish(s->fd, s->len, &s->time);
	}
	// The journal is in order: with the last one, all before it are safe as well
	if (usb.waiting && !usb.stop && fsync(usb.small[usb.waiting - 1].fd) < 0) stop("The NAS cannot store a file");
	for (int i = 0; i < usb.waiting; i++) {
		struct small *s = &usb.small[i];
		name_it(s->fd, s->dir, s->name, s->path, &s->time, s->changed);
		close(s->fd);
		close(s->dir);
		free(s->name);
		free(s->path);
	}
	if (usb.waiting) space(); // without anything new, a full NAS is no reason to complain
	usb.waiting = 0;
	usb.used = 0;
}

static void copy_small(int in, int dir, const char *name, const char *path, const struct stat *st, bool changed)
{
	size_t len = st->st_size;
	if (usb.waiting == BATCH || usb.used + len > sizeof buf) flush();
	if (over()) return;
	struct small *s = &usb.small[usb.waiting];
	*s = (struct small){ .fd = -1, .dir = -1, .time = st->st_mtim, .at = usb.used, .len = len, .changed = changed };
	if (!read_all(in, buf + usb.used, len, 0)) return failed(name);
	usb.round.bad_since = 0;
	s->dir = fcntl(dir, F_DUPFD_CLOEXEC, 0);
	s->name = strdup(name);
	s->path = strdup(path);
	if (s->dir >= 0 && s->name && s->path && (s->fd = new_file(dir)) >= 0 && write_all(s->fd, buf + s->at, len, 0) &&
	    (ftruncate(s->fd, len) == 0 || (stop("The NAS cannot store a file"), false))) {
		usb.waiting++;
		usb.used += len;
		usb.bytes += len;
		return;
	}
	stop("The NAS cannot store a file");
	if (s->fd >= 0) close(s->fd);
	if (s->dir >= 0) close(s->dir);
	free(s->name);
	free(s->path);
}

static void copy_large(int in, int dir, const char *name, const char *path, const struct stat *st, bool changed)
{
	struct { off_t at; size_t len; } slot[SLOTS] = { 0 };
	bool readable = true;
	unsigned n = 0;
	flush(); // needs all of the memory
	if (over()) return;
	int out = new_file(dir);
	if (out < 0) return;
	if (ftruncate(out, st->st_size) < 0) {
		if (errno == EFBIG) failed(name);
		else stop("The NAS cannot store a file");
		return (void)close(out);
	}
	for (off_t at = 0; at < st->st_size && !usb.stop && readable; n++) {
		unsigned i = n % SLOTS;
		uint8_t *p = buf + i * (size_t)CHUNK;
		if (!same_on_disk(out, p, slot[i].len, slot[i].at)) break; // what was here before
		slot[i].len = 0;
		// Over the holes: the size of a prepared file can be many TB
		off_t data = lseek(in, at, SEEK_DATA);
		if (data < 0 && errno == ENXIO) break;
		if (data > at) at = data / CHUNK * CHUNK;
		size_t len = st->st_size - at < CHUNK ? st->st_size - at : CHUNK;
		if (!(readable = read_all(in, p, len, at)) || !write_all(out, p, len, at)) break;
		sync_file_range(out, at, len, SYNC_FILE_RANGE_WRITE); // steadily, so that the RAM is not filled
		slot[i].at = at;
		slot[i].len = len;
		at += len;
		usb.bytes += len;
		usb.round.bad_since = 0;
		if (n % 16 == 0) space();
		status("copying");
	}
	for (int i = 0; i < SLOTS && readable && !usb.stop; i++) same_on_disk(out, buf + i * (size_t)CHUNK, slot[i].len, slot[i].at);
	if (!readable) failed(name);
	else if (!usb.stop && finish(out, st->st_size, &st->st_mtim)) {
		if (fsync(out) < 0) stop("The NAS cannot store a file");
		name_it(out, dir, name, path, &st->st_mtim, changed);
	}
	close(out);
}

// Same size, but another time: is it the same? Somebody has only copied it to the stick again, or a clock was changed.
// 1 yes, 0 no, -1 the stick cannot be read
static int compare(int in, int out, off_t size)
{
	uint8_t *a = buf, *b = back;
	for (off_t at = 0; at < size; at += CHUNK) {
		size_t len = size - at < CHUNK ? size - at : CHUNK;
		if (!read_all(in, a, len, at)) return -1;
		usb.round.bad_since = 0;
		if (!read_all(out, b, len, at) || memcmp(a, b, len)) return 0;
		status("copying");
	}
	return 1;
}

static void one_file(int from, int to, const char *name, const char *path, const struct stat *st)
{
	struct stat old;
	struct round *r = &usb.round;
	bool there = to >= 0 && fstatat(to, name, &old, AT_SYMLINK_NOFOLLOW) == 0, like = there && S_ISREG(old.st_mode) && old.st_size == st->st_size;
	if (to >= 0 && !there && errno != ENOENT) {
		if (errno == ENAMETOOLONG || errno == EINVAL || errno == EILSEQ) return failed(name);
		// The round of copying comes here as well, and says what is wrong with the NAS
		if (r->counting) r->left++;
		else stop("The NAS has a problem with its files");
		return;
	}
	bool same_time = like && same_moment(old.st_mtim, as_kept(st->st_mtim)), look = must_look(&st->st_mtim);
	if (r->counting && same_time && !(look && r->first)) {
		r->same++;
		r->inside += look; // proven() asks whether the round before has met each of them
		return;
	}
	if (r->counting) {
		r->left++;
		if (!r->first) return;
		// Holes need no space. Whether a file of the same size has changed is only known later
		unsigned long long much = (unsigned long long)st->st_blocks * 512 < (unsigned long long)st->st_size ? (unsigned long long)st->st_blocks * 512 : (unsigned long long)st->st_size;
		usb.total += much + PER_FILE;
		if (like) usb.maybe += much + PER_FILE;
		else usb.more++;
		return;
	}
	if (same_time && !look) return;
	int in = openat(from, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
	if (in < 0) {
		r->unsure += same_time;
		return failed(name);
	}
	const char *why = elsewhere(in, st);
	if (why) { // what the NAS has under this name stays
		close(in);
		r->unsure += same_time;
		return failed_as(name, why);
	}
	usb.bytes += PER_FILE;
	if (like) {
		int out = openat(to, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
		flush(); // needs its memory
		struct stat before, after;
		int same = out < 0 || fstat(out, &before) < 0 ? 0 : compare(in, out, st->st_size);
		// Somebody has written into the one on the NAS meanwhile: then it is another one, and is kept as such
		if (same > 0 && (fstat(out, &after) < 0 || !same_moment(before.st_mtim, after.st_mtim) || !same_moment(before.st_ctim, after.st_ctim))) same = 0;
		if (same > 0) {
			struct timespec times[2] = { as_kept(st->st_mtim), as_kept(st->st_mtim) };
			if (!same_time && futimens(out, times) < 0) stop("The NAS cannot store a file");
			usb.bytes += st->st_size;
			r->looked += look;
		}
		if (out >= 0) close(out);
		if (same < 0) {
			r->unsure += same_time;
			failed(name);
		}
		if (same) return (void)close(in);
	}
	if (st->st_size <= CHUNK) copy_small(in, to, name, path, st, there);
	else copy_large(in, to, name, path, st, there);
	close(in);
	status("copying");
}

// What Windows and macOS keep for themselves at the top of a stick
static bool private(int top, const char *name)
{
	static const char *const all[] = { "System Volume Information", "$RECYCLE.BIN", ".Spotlight-V100", ".fseventsd", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100" };
	for (size_t i = 0; i < sizeof all / sizeof *all; i++) if (!strcasecmp(name, all[i])) return true;
	if (strcmp(name, "lost+found")) return false;
	// Every ext4 has this one. After a repair, files are in it
	struct dirent *e;
	int fd = open_dir(top, name), found = 0;
	DIR *dir = fd < 0 ? NULL : fdopendir(fd);
	if (!dir) return false;
	while ((errno = 0, e = readdir(dir))) found += strcmp(e->d_name, ".") && strcmp(e->d_name, "..");
	if (errno) found++;
	closedir(dir);
	return !found;
}

// Closes `from`. `to` is -1 while counting, if the folder is not there. `path`: "Holidays/2026/", empty at the top
static void one_dir(int from, int to, const char *name, char *path, int depth)
{
	DIR *dir = fdopendir(from);
	struct dirent *e;
	size_t len = strlen(path);
	if (!dir) {
		close(from);
		return failed(name);
	}
	for (time_t since; !over() && (since = seconds(), errno = 0, e = readdir(dir));) {
		struct stat st, old;
		const char *n = e->d_name;
		keep_up();
		bool known = fstatat(from, n, &st, AT_SYMLINK_NOFOLLOW) == 0;
		// FAT goes through the whole folder for each name, and tries a bad place in it again each time. That can take seconds
		if (seconds() - since > 1 && (usb.round.now->wasted += seconds() - since) > PATIENCE) hopeless();
		if (!strcmp(n, ".") || !strcmp(n, "..") || (!depth && private(from, n))) continue;
		if (++usb.round.entries > ENTRIES) end(usb.round.now, "%s has too many files, or its file system is damaged, so it was not copied. Look at it with a PC."); // in the first count
		else if (strchr(n, '/') || !known) failed(n);
		else if (S_ISREG(st.st_mode)) one_file(from, to, n, path, &st);
		else if (!S_ISDIR(st.st_mode) || st.st_dev != usb.round.now->dev) usb.round.skipped++;
		else {
			int in = depth < DEPTH ? open_dir(from, n) : -1, out = -1;
			if (in < 0 || len + strlen(n) + 2 > DEPTH * 260) {
				if (in >= 0) close(in);
				failed(n);
				continue;
			}
			const char *why = elsewhere(in, &st);
			if (why) failed_as(n, why); // and what it does show is copied
			if (usb.round.counting) {
				if (to >= 0) out = open_dir(to, n);
				if (out < 0) usb.round.left++;
				if (out < 0 && usb.round.first) usb.total += PER_FILE, usb.more++;
			} else {
				// A file has become a folder
				bool any = fstatat(to, n, &old, AT_SYMLINK_NOFOLLOW) == 0, there = any && S_ISDIR(old.st_mode);
				bool ok = !any || there || put_aside(to, n, path);
				if (ok && (out = make_dir(to, n)) >= 0 && !there) usb.bytes += PER_FILE; // as it was counted
				if (ok && out < 0) {
					if (errno == ENAMETOOLONG || errno == EINVAL || errno == EILSEQ) failed(n);
					else stop("A folder cannot be made on the NAS");
				}
				if (out < 0) {
					close(in);
					continue;
				}
			}
			sprintf(path + len, "%s/", n);
			one_dir(in, out, n, path, depth + 1);
			path[len] = 0;
			if (out >= 0) close(out);
		}
	}
	if (!over() && errno) failed(name);
	closedir(dir);
}

enum kind { FIRST, COPY, CHECK };

static void all_of(struct stick *s, enum kind kind)
{
	static char path[DEPTH * 260];
	usb.round = (struct round){ .now = s, .counting = kind != COPY, .first = kind == FIRST, .older = -1 };
	// The count after a round of copying belongs to it: what went wrong while copying counts as well
	if (kind != CHECK) listen(s);
	else status("checking");
	if (kind == COPY) {
		s->failed = 0; // it comes there again
		s->names[0] = 0;
	}
	int in = openat(s->in, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	path[0] = 0;
	if (in < 0) failed("everything");
	else one_dir(in, s->files, "everything", path, 0);
	flush();
	if (usb.round.older >= 0) close(usb.round.older);
	if (usb.round.entries > s->most) s->most = usb.round.entries;
}

// Without all of them, nobody would hear that the stick cannot be read, or that it is not there. An empty folder in RAM, where it should
// have been opened, would look like an empty stick
static bool witnesses(const struct stick *s) { return FOLDERS || (s->usb && s->raw >= 0 && s->log >= 0 && s->seq >= 0 && s->errors >= 0); }

// Counts what is on the stick, and what of that is not on the NAS. The only place that sets s->proven.
// Is the sum right? Then everything that is not on the NAS has a name in the message, and only another try can change that
static bool proven(struct stick *s, enum kind kind)
{
	unsigned looked = usb.round.looked, unsure = usb.round.unsure; // of the round of copying before
	if (kind == FIRST) looked = unsure = 0;
	all_of(s, kind);
	if (over()) return false;
	if (!there(s)) return pulled_out(s), false;
	s->same = usb.round.same;
	s->skipped = usb.round.skipped;
	s->entries = usb.round.entries;
	s->complained = complained(s);
	s->sum = usb.round.entries == s->most && usb.round.left + unsure == s->failed && usb.round.inside == looked + unsure;
	s->proven = witnesses(s) && s->sum && !s->failed && !s->complained && !s->unclean && !s->ended && !usb.stop;
	return s->sum;
}

// Copies until it is proven that nothing is missing, or until there is no use in another round
static void copy_stick(struct stick *s)
{
	if (!make_home(s)) return;
	for (int i = 0; i < ROUNDS; i++) {
		unsigned entries = s->entries;
		bool before = s->complained, sum;
		all_of(s, COPY);
		if (over()) return;
		sum = proven(s, CHECK);
		if (s->proven || over()) return;
		// Everything is there, and the rest has a name. Then only a disk that has just begun to complain gets another chance
		if (sum && s->entries == entries && (lasting(s) || before || !s->complained)) return;
	}
}

// --- Was it closed properly? ---
// What a computer had not finished when the stick was pulled out:
//   ext4   the newest changes are only in the journal, and so is the news which blocks belong to something else now. Without it, files are
//          missing or old, or have the content of others. We must not write to the stick, so we cannot apply it: not copied (2)
//   NTFS   names and sizes may be only in $LogFile. The kernel does not apply it when it may only read: files may be missing (1)
//   FAT, exFAT   have no journal. Every file that has a name is read, but what was being written may have no name yet, be empty or
//          end too early, and only a repair finds the rest: files may be missing or incomplete (1)

static uint32_t le16(const uint8_t *p) { return p[0] | p[1] << 8; }
static uint32_t le32(const uint8_t *p) { return le16(p) | le16(p + 2) << 16; }

static bool ntfs_record(int fd, off_t at, uint8_t *rec, size_t size)
{
	if (!read_all(fd, rec, size, at) || memcmp(rec, "FILE", 4)) return false;
	unsigned list = le16(rec + 4), count = le16(rec + 6); // the last two bytes of each 512 are kept elsewhere
	if (list + count * 2 > size || (count - 1) * 512 > size) return false;
	for (unsigned i = 1; i < count; i++) memcpy(rec + i * 512 - 2, rec + list + i * 2, 2);
	return true;
}

static const uint8_t *ntfs_attribute(const uint8_t *rec, size_t size, uint32_t type)
{
	for (size_t at = le16(rec + 20); at + 64 <= size && le32(rec + at) != 0xffffffff;) {
		uint32_t len = le32(rec + at + 4);
		if (len < 24 || len > size - at) return NULL; // not "at + len": that can be too large for 32 bits
		if (le32(rec + at) == type) return rec + at;
		at += len;
	}
	return NULL;
}

static int ntfs_unclean(int fd, const uint8_t *boot)
{
	uint8_t rec[4096], page[64];
	uint64_t cluster = le16(boot + 11) * (uint64_t)(boot[13] > 128 ? 1u << (256 - boot[13]) : boot[13]);
	int8_t per = boot[64];
	uint64_t size = per > 0 ? per * cluster : per > -31 ? 1ull << -per : 0, mft = (le32(boot + 48) | (uint64_t)le32(boot + 52) << 32) * cluster;
	if (!cluster || size < 512 || size > sizeof rec) return 1;
	// $Volume
	if (!ntfs_record(fd, mft + 3 * size, rec, size)) return 1;
	const uint8_t *a = ntfs_attribute(rec, size, 0x70);
	if (!a || a + le16(a + 20) + 12 > rec + size || (le16(a + le16(a + 20) + 10) & 1)) return 1;
	// $LogFile, and where its first piece is
	if (!ntfs_record(fd, mft + 2 * size, rec, size) || !(a = ntfs_attribute(rec, size, 0x80)) || !a[8]) return 1;
	const uint8_t *run = a + le16(a + 32);
	if (run + 16 > rec + size || !(run[0] & 15) || (run[0] >> 4) - 1u > 7) return 1;
	uint64_t log = 0, newest = 0;
	for (int i = run[0] >> 4; i--;) log = log << 8 | run[1 + (run[0] & 15) + i];
	int open = 0;
	for (int i = 0; i < 2; i++) { // two pages in turn, the newer one counts. Empty: nothing to do
		if (!read_all(fd, page, sizeof page, log * cluster + i * 4096)) return 1;
		uint8_t area[16];
		if (memcmp(page, "RSTR", 4)) continue;
		if (!read_all(fd, area, sizeof area, log * cluster + i * 4096 + le16(page + 24))) return 1;
		uint64_t lsn = le32(area) | (uint64_t)le32(area + 4) << 32;
		if (lsn < newest) continue;
		newest = lsn;
		open = le16(area + 12) != 0xffff && !(le16(area + 14) & 2);
	}
	return open;
}

static int unclean(int fd)
{
	uint8_t b[512], super[128], second[4];
	if (!read_all(fd, b, sizeof b, 0)) return 1;
	if (!memcmp(b + 3, "NTFS    ", 8)) return ntfs_unclean(fd, b);
	if (!memcmp(b + 3, "EXFAT   ", 8)) return le16(b + 106) >> 1 & 1;
	if (read_all(fd, super, sizeof super, 1024) && le16(super + 56) == 0xef53) {
		if (le32(super + 96) & 4) return 2;       // needs_recovery
		return (le16(super + 58) & 3) != 1;       // ext2 has no journal, only "closed properly" and "has errors"
	}
	bool wide = !memcmp(b + 82, "FAT32", 5);
	if (!wide && memcmp(b + 54, "FAT16", 5)) return 0; // FAT12 has no such mark
	if (b[wide ? 65 : 37] & 1) return 1;
	// Windows clears one bit in the second entry of the table. If the others are not as they have to be, this is no such mark
	if (!read_all(fd, second, wide ? 4 : 2, le16(b + 14) * (off_t)le16(b + 11) + (wide ? 4 : 2))) return 1;
	uint32_t have = wide ? le32(second) & 0x0bfffff8 : le16(second) & 0xbff8;
	return have == (wide ? 0x03fffff8u : 0x3ff8u);
}

// The kernel gives a partition to one file system only. So this does not work as long as one is open, also if its place is gone already
int usb_unused(const char *device)
{
	return open(device, O_RDONLY | O_EXCL | O_CLOEXEC) < 0;
}

int usb_unclean(const char *device)
{
	int fd = open(device, O_RDONLY | O_CLOEXEC);
	return fd < 0 ? 1 : unclean(fd);
}

// --- Partitions that are not there ---
// The kernel makes a disk of its own for each partition, and leaves out those it does not find. Nobody hears of them then: the partitions inside
// another one are a chain, and what is behind a damaged link is gone. So everything that a table names has to be in /sys, by the rules of the kernel

static unsigned long long le64(const uint8_t *p) { return le32(p) | (unsigned long long)le32(p + 4) << 32; }

static bool has(const char *sys, unsigned n, const char *file, unsigned long long want)
{
	char path[200], text[32];
	const char *disk = strrchr(sys, '/');
	snprintf(path, sizeof path, "%s/%s%u/%s", sys, disk ? disk + 1 : sys, n, file);
	FILE *f = fopen(path, "re");
	bool ok = f && fgets(text, sizeof text, f) && strtoull(text, NULL, 10) == want;
	if (f) fclose(f);
	return ok;
}

// In pieces of 512 bytes. The kernel cuts what goes over the end of the disk (`all`), as some cameras write such tables
static bool is_there(const char *sys, unsigned long long all, unsigned n, unsigned long long start, unsigned long long size)
{
	if (start >= all) return false;
	return has(sys, n, "start", start) && has(sys, n, "size", size < all - start ? size : all - start);
}

// One wrong bit in the start of a partition can put it where another one is. Then that one is there twice, and nobody would miss the first.
// `outer`: it has others inside, and those do not count
static bool has_its_own_place(unsigned long long from, unsigned long long much, bool outer, bool inner)
{
	static struct { unsigned long long from, to; bool outer, inner; } known[300]; // more than the kernel makes
	static unsigned count;
	for (unsigned i = 0; i < count; i++) {
		if ((outer && known[i].inner) || (inner && known[i].outer)) continue;
		if (from < known[i].to && known[i].from < from + much) return false;
	}
	if (count == sizeof known / sizeof *known) return false;
	known[count].from = from;
	known[count].to = from + much;
	known[count].outer = outer;
	known[count++].inner = inner;
	return true;
}

static bool with_others_inside(const uint8_t *entry) { return entry[4] == 0x05 || entry[4] == 0x0f || entry[4] == 0x85; }

static bool a_file_system(const uint8_t *b) // FAT, exFAT or NTFS, by their first sector
{
	return !memcmp(b + 3, "NTFS    ", 8) || !memcmp(b + 3, "EXFAT   ", 8) || !memcmp(b + 82, "FAT32", 5) || !memcmp(b + 54, "FAT1", 4);
}

// The kernel leaves out an entry whose size is 0. If that is all that is 0, it was a partition: one wrong bit is enough if its size was a power of two
static bool lost_its_size(const uint8_t *entry) { return !le32(entry + 12) && (entry[4] || le32(entry + 8)); }

// The number of the next one is in *next
static bool chain(int fd, const char *sys, unsigned long long all, unsigned long long first, unsigned long long size, unsigned sector, unsigned *next)
{
	enum { LINKS = 256 }; // as many partitions as the kernel makes
	unsigned long long seen[LINKS], at = first, room = size;
	uint8_t b[512];
	for (int n = 0; n < LINKS; n++) {
		for (int i = 0; i < n; i++) if (seen[i] == at) return false;
		seen[n] = at;
		if (!read_all(fd, b, sizeof b, at * 512) || le16(b + 510) != 0xaa55) return false;
		// One wrong bit in a link leads to a partition itself, and one in the main table makes "with others inside" out of FAT or NTFS. The first
		// sector of a file system ends in the same way, and has no table
		if (a_file_system(b)) return false;
		const uint8_t *link = NULL;
		bool any = false;
		for (int i = 0; i < 4; i++) {
			const uint8_t *e = b + 446 + i * 16;
			unsigned long long from = le32(e + 8) * (unsigned long long)sector, much = le32(e + 12) * (unsigned long long)sector;
			if (i < 2 && lost_its_size(e)) return false;
			if (!much) continue;
			if (with_others_inside(e)) {
				if (!link) link = e;
				continue;
			}
			// The last two should be empty, and are garbage on some disks
			if (i >= 2 && (from + much > room || at + from + much > first + size)) continue;
			if (!is_there(sys, all, (*next)++, at + from, much) || !has_its_own_place(at + from, much, false, true)) return false;
			any = true;
		}
		if (!any && (n || (!link && !all_zero(b, 446)))) return false; // only the first one may be empty, and then it is that completely
		if (!link) return true;
		at = first + le32(link + 8) * (unsigned long long)sector;
		room = le32(link + 12) * (unsigned long long)sector;
	}
	return false;
}

static uint32_t crc32(const uint8_t *p, size_t n)
{
	uint32_t c = ~0u;
	while (n--) {
		c ^= *p++;
		for (int i = 0; i < 8; i++) c = c >> 1 ^ (c & 1 ? 0xedb88320 : 0);
	}
	return ~c;
}

// The first copy has to be good. The kernel does not look at the second one without it, so nothing would be there anyway
static bool gpt(int fd, const char *sys, unsigned long long all, unsigned sector)
{
	uint8_t h[512];
	if (!read_all(fd, h, sizeof h, sector) || memcmp(h, "EFI PART", 8)) return false;
	uint32_t length = le32(h + 12), sum = le32(h + 16), entries = le32(h + 80), size = le32(h + 84);
	memset(h + 16, 0, 4);
	if (length < 92 || length > sizeof h || crc32(h, length) != sum) return false;
	if (size < 128 || size > 4096 || !entries || entries > sizeof buf / size) return false;
	if (!read_all(fd, buf, entries * (size_t)size, le64(h + 72) * sector) || crc32(buf, entries * (size_t)size) != le32(h + 88)) return false;
	for (uint32_t i = 0; i < entries; i++) {
		const uint8_t *e = buf + i * (size_t)size;
		if (all_zero(e, 16)) continue;
		unsigned long long from = le64(e + 32), to = le64(e + 40);
		if (to < from || !is_there(sys, all, i + 1, from * (sector / 512), (to - from + 1) * (sector / 512))) return false;
	}
	return true;
}

int usb_parts(const char *disk, const char *sys)
{
	uint8_t b[512];
	int fd = open(disk, O_RDONLY | O_CLOEXEC), sector = 512;
	unsigned next = 5;
	if (fd < 0 || !read_all(fd, b, sizeof b, 0)) return 1;
	ioctl(fd, BLKSSZGET, &sector);
	off_t end = lseek(fd, 0, SEEK_END);
	unsigned long long all = end < 0 ? 0 : end / 512;
	// No table: the disk as a whole is a file system, or it cannot be read and is named for that
	if (le16(b + 510) != 0xaa55) return 0;
	for (int i = 0; i < 4; i++) if (b[446 + i * 16] & 0x7f) return 0; // the first sector of FAT or NTFS
	for (int i = 0; i < 4; i++) if (b[446 + i * 16 + 4] == 0xee) return !gpt(fd, sys, all, sector);
	for (int i = 0; i < 4; i++) {
		const uint8_t *e = b + 446 + i * 16;
		unsigned long long from = le32(e + 8) * (unsigned long long)(sector / 512), much = le32(e + 12) * (unsigned long long)(sector / 512);
		if (lost_its_size(e) && !a_file_system(b)) return 1; // what is there without a table is only a part of its program
		if (!much) continue;
		if (!has_its_own_place(from, much, with_others_inside(e), false)) return 1;
		// Of one with others inside, the kernel only shows the beginning
		if (!(with_others_inside(e) ? has(sys, i + 1, "start", from) && chain(fd, sys, all, from, much, sector / 512, &next) : is_there(sys, all, i + 1, from, much))) return 1;
	}
	return 0;
}

// --- Partitions that cannot be read ---

static bool of_a_system(int fd, unsigned number)
{
	static const uint8_t kinds[] = { 0x05, 0x0f, 0x85, 0x82, 0xef, 0xab, 0x41 }; // with partitions inside, swap, EFI, Apple boot, PowerPC boot
	static const uint8_t guids[][16] = { // as they lie on the disk
		{ 0x16, 0xe3, 0xc9, 0xe3, 0x5c, 0x0b, 0xb8, 0x4d, 0x81, 0x7d, 0xf9, 0x2d, 0xf0, 0x02, 0x15, 0xae }, // Microsoft reserved
		{ 0xa4, 0xbb, 0x94, 0xde, 0xd1, 0x06, 0x40, 0x4d, 0xa1, 0x6a, 0xbf, 0xd5, 0x01, 0x79, 0xd6, 0xac }, // Windows recovery
		{ 0xaa, 0xc8, 0x08, 0x58, 0x8f, 0x7e, 0xe0, 0x42, 0x85, 0xd2, 0xe1, 0xe9, 0x04, 0x34, 0xcf, 0xb3 }, // Windows, about its dynamic disks
		{ 0x48, 0x61, 0x68, 0x21, 0x49, 0x64, 0x6f, 0x6e, 0x74, 0x4e, 0x65, 0x65, 0x64, 0x45, 0x46, 0x49 }, // BIOS boot
		{ 0x28, 0x73, 0x2a, 0xc1, 0x1f, 0xf8, 0xd2, 0x11, 0xba, 0x4b, 0x00, 0xa0, 0xc9, 0x3e, 0xc9, 0x3b }, // EFI
		{ 0x74, 0x6f, 0x6f, 0x42, 0x00, 0x00, 0xaa, 0x11, 0xaa, 0x11, 0x00, 0x30, 0x65, 0x43, 0xec, 0xac }, // Apple boot
		{ 0x38, 0x2d, 0x1a, 0x9e, 0x12, 0xc6, 0x16, 0x43, 0xaa, 0x26, 0x8b, 0x49, 0x52, 0x1e, 0x5a, 0x8b }, // PowerPC boot
		{ 0x6d, 0xfd, 0x57, 0x06, 0xab, 0xa4, 0xc4, 0x43, 0x84, 0xe5, 0x09, 0x33, 0xc8, 0x4b, 0x4f, 0x4f }, // swap
	};
	uint8_t b[512], e[16];
	int sector = 512;
	if (!number || !read_all(fd, b, sizeof b, 0) || le16(b + 510) != 0xaa55) return false;
	if (b[446 + 4] == 0xee) {
		ioctl(fd, BLKSSZGET, &sector);
		if (!read_all(fd, b, 92, sector) || memcmp(b, "EFI PART", 8)) return false;
		unsigned size = le32(b + 84);
		if (number > le32(b + 80) || size < 128 || size > 4096) return false;
		if (!read_all(fd, e, sizeof e, (off_t)le32(b + 72) * sector + (number - 1) * (off_t)size)) return false;
		for (size_t i = 0; i < sizeof guids / sizeof *guids; i++) if (!memcmp(e, guids[i], 16)) return true;
		return false;
	}
	if (number > 4) return false; // one inside another: nobody makes those for a system
	return memchr(kinds, b[446 + (number - 1) * 16 + 4], sizeof kinds);
}

static bool all_empty(int fd) // up to 256 MB
{
	for (off_t at = 0; at < 256 << 20; at += CHUNK) {
		ssize_t n = pread(fd, buf, CHUNK, at);
		if (n < 0) return false;
		if (n == 0) return true;
		if (!all_zero(buf, n)) return false;
	}
	return false;
}

int usb_idle(const char *disk, const char *number)
{
	char part[64];
	unsigned n = strtoul(number, NULL, 10);
	int fd = open(disk, O_RDONLY | O_CLOEXEC), of = -1;
	if (fd < 0) return 1;
	if (of_a_system(fd, n)) return 0;
	snprintf(part, sizeof part, n ? "%s%u" : "%s", disk, n);
	of = open(part, O_RDONLY | O_CLOEXEC);
	return of < 0 || !all_empty(of);
}

static const char *size_of(unsigned long long n, char *text, size_t size)
{
	if (n < 1000000000) snprintf(text, size, "%llu MB", n / 1000000 + 1);
	else snprintf(text, size, "%.1f GB", n / 1e9);
	return text;
}

static int open_target(const char *to) // may be a folder in a folder
{
	int at = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	char *copy = strdup(to), *rest = copy;
	for (char *p; copy && at >= 0 && (p = strsep(&rest, "/"));) {
		if (!*p) continue;
		int next = make_dir(at, p);
		int e = errno;
		close(at);
		errno = e;
		at = next;
	}
	free(copy);
	return at;
}

static void add(const char *format, ...) // a sentence to the message. There is always room for the last one
{
	size_t n = strlen(usb.message), size = sizeof usb.message - 64;
	va_list ap;
	if (n + 2 >= size) return;
	if (n) usb.message[n++] = ' ';
	va_start(ap, format);
	vsnprintf(usb.message + n, size - n, format, ap);
	va_end(ap);
}

static void open_stick(struct stick *s)
{
	struct stat st;
	if (!strcmp(s->from, "-") && !strcmp(s->id, "parts")) return end(s, "A part of %s cannot be found, so files on it may be missing on the NAS.");
	if (!strcmp(s->from, "-") || (s->in = open(s->from, O_RDONLY | O_DIRECTORY | O_CLOEXEC)) < 0 || fstat(s->in, &st) < 0)
		return end(s, "%s cannot be read, so nothing was copied from it.");
	s->dev = st.st_dev;
	snprintf(s->block, sizeof s->block, "/sys/dev/block/%u:%u", major(st.st_dev), minor(st.st_dev));
	if (access(s->block, F_OK) < 0) s->block[0] = 0;
	know(s);
	if (s->usb) {
		int fd = open_part(s), bad = fd < 0 ? 1 : unclean(fd);
		if (fd >= 0) close(fd);
		if (bad == 1) s->unclean = "%s was not removed safely from the computer, so files may be missing or incomplete. Plug it into the computer once more, eject it there, and then plug it in here again.";
		if (bad == 2) return end(s, "%s was not removed safely from the computer, so it was not copied: the newest files are not where they belong yet. Plug it into the computer once more, eject it there, and then plug it in here again.");
	}
}

// Is what was copied still in the folder for the copies? Somebody may have deleted it on the page, and this program goes on in the recycle bin,
// where all of it is gone some day. It may have another name
static bool still_at_home(const struct stick *s, const char *to)
{
	struct stat home, files, st;
	if (s->home < 0 || s->files < 0) return true; // nothing on the stick
	if (fstat(s->home, &home) < 0 || fstat(s->files, &files) < 0) return false;
	int now = open(to, O_RDONLY | O_DIRECTORY | O_CLOEXEC), fd = now < 0 ? -1 : dup(now);
	DIR *dir = fd < 0 ? NULL : fdopendir(fd);
	bool found = false;
	for (struct dirent *e; dir && !found && (e = readdir(dir));)
		found = strcmp(e->d_name, ".") && strcmp(e->d_name, "..") && fstatat(now, e->d_name, &st, AT_SYMLINK_NOFOLLOW) == 0 && st.st_ino == home.st_ino && st.st_dev == home.st_dev;
	if (dir) closedir(dir);
	else if (fd >= 0) close(fd);
	if (now >= 0) close(now);
	return found && fstatat(s->home, FILES, &st, AT_SYMLINK_NOFOLLOW) == 0 && st.st_ino == files.st_ino;
}

int usb_copy(int argc, char **argv)
{
	char a[32], b[32], name[60];
	int all = (argc - 2) / 4;
	usb.status = argv[0];
	usb.began = time(NULL);
	setlocale(LC_CTYPE, "C.UTF-8");
	umask(022); // the status file is for root alone to write; files and folders get their mode explicitly
	setpriority(PRIO_PROCESS, 0, 10); // whoever works with the NAS meanwhile comes first
	sticks = calloc(all, sizeof *sticks);
	if (!sticks) return 1; // there is no status then, and that is not "done" either
	usb.out = open_target(argv[1]);
	if (usb.out < 0) stop("The folder for the copies cannot be made");
	for (; count < all; count++) {
		struct stick *s = &sticks[count];
		char **arg = argv + 2 + count * 4;
		*s = (struct stick){ .from = arg[0], .id = arg[1], .all = strcmp(arg[2], "new"), .name = arg[3], .in = -1, .files = -1, .home = -1, .raw = -1, .log = -1 };
		if (count >= MOST) end(s, "%s was not copied, because this is too much at once. Plug it in alone.");
		else if (!usb.stop) {
			open_stick(s);
			if (!s->ended && (s->home = home_of(s->id, sticks, count)) >= 0) s->files = open_dir(s->home, FILES);
		}
	}
	status("counting");
	for (int i = 0; i < count && !usb.stop; i++)
		if (!sticks[i].ended) proven(&sticks[i], FIRST);
	unsigned long long need = usb.total - usb.maybe, have = usb.stop ? 0 : room();
	if (!usb.stop && need > have) {
		usb.stop = true;
		snprintf(usb.error, sizeof usb.error, "The NAS has not enough space: %s would be new, and there is room for %s. Nothing was copied. Make room, then plug the stick in again.",
			size_of(need, a, sizeof a), size_of(have, b, sizeof b));
	}
	// The file system of the NAS is made for large files: one for each 256 KB
	struct statvfs v;
	if (!usb.stop && fstatvfs(usb.out, &v) == 0 && v.f_files && usb.more + v.f_files / 50 > v.f_favail) {
		usb.stop = true;
		snprintf(usb.error, sizeof usb.error, "The NAS cannot hold so many more files: %llu would be new. Nothing was copied. Delete some, or pack those on the stick into an archive.", usb.more);
	}
	for (int i = 0; i < count && !usb.stop; i++)
		if (!sticks[i].proven && !sticks[i].ended) copy_stick(&sticks[i]);
	// Only now is everything really on the disks, also the names
	if (usb.out >= 0 && !usb.stop && syncfs(usb.out) < 0) stop("The NAS cannot store the files");

	bool done = count > 0 && !usb.stop;
	if (usb.stop) add("%s", usb.error);
	for (int i = 0; i < count; i++) {
		struct stick *s = &sticks[i];
		if (!s->ended && !there(s)) pulled_out(s); // also those that were ready long ago
		if (!s->ended && !usb.stop && !still_at_home(s, argv[1])) s->proven = false, end(s, "The folder of %s was moved to the recycle bin while it was copied, or to another place. Plug the stick in again, and it is copied once more.");
		if (s->proven) continue;
		done = false;
		clean(name, 0, sizeof name, s->name[0] ? s->name : "The USB stick", 50);
		if (s->ended) add(s->ended, name);
		if (s->unclean) add(s->unclean, name);
		if (s->failed) {
			add("Could not be copied from %s: %s", name, s->names);
			if (s->failed > 5) add("and %u more", s->failed - 5);
			strcat(usb.message, "."); // add() has left room
		}
		// For whoever has to find out why
		fprintf(stderr, "usb: %s is not proven: damaged %d, lines lost %d, opening heard %d, disk %d, refused %ld to %ld, entries %u of %u, sum %d, failed %u\n",
			s->part[0] ? s->part : name, s->damaged, s->hidden, s->heard, s->disk_said, s->errors, refused(s), s->entries, s->most, s->sum, s->failed);
		if (!usb.stop && !s->ended && (s->complained || !s->sum || !(s->unclean || s->failed)))
			add("Not everything on %s could be read and compared, so files may be missing on the NAS.", name);
	}
	if (!done) strcat(usb.message, " Do not empty the stick yet.");
	status(done ? "done" : usb.stop ? "failed" : "doubt");
	fprintf(stderr, "usb: %u new, %u changed, %llu bytes. %s\n", usb.files, usb.changed, usb.bytes, usb.message);
	return !done;
}

// --- What somebody has chosen on a stick ---
// feather-tool pick STATUS STOP LIST DATA FROM NAME HOW
//
// Copies some files and folders from the stick that is mounted at FROM into a folder that somebody has chosen on the page. LIST is a file with
// texts, each one ends with a zero byte: the shared folder below DATA, the folder in it, the folder on the stick (both may be empty), and
// then the names of what is to be copied from there. Without names it is everything. HOW is "skip" or "both", for files whose name is taken.
//
// The same as with the whole stick: only files that were read back from the disks get a name, nothing is written over, links are left out, the
// same space stays free. Different:
// - A folder that is there already gets what is in the new one. A file whose name is taken is left out, or gets a number.
// - It does not have the rights of root while it works, but those of the file helper: new things belong to feather-files and get the rules of
//   the folder that they are in. The one right that is left lets it read what belongs to other accounts on the stick.
// - It is one round, and proves nothing. So it never says that the stick can be emptied.

// A folder below another one. No link and no ".." leads anywhere, not even to another place in it
static int below(int at, const char *path)
{
	for (const char *p = path; *path;) {
		size_t len = strcspn(p, "/");
		if (!len || (len < 3 && !strncmp(p, "..", len))) return errno = EXDEV, -1;
		if (!p[len]) break;
		p += len + 1;
	}
	struct open_how how = { .flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC, .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV };
	return syscall(SYS_openat2, at, *path ? path : ".", &how, sizeof how);
}

static void tell(const char *state)
{
	static char text[sizeof usb.message + 700];
	char name[200];
	struct stick *s = sticks;
	if (!strcmp(state, "counting") || !strcmp(state, "copying")) {
		time_t now = seconds();
		if (now == usb.shown) return;
		usb.shown = now;
		keep_up();
		if (!usb.stop && access(usb.pick.stop, F_OK) == 0) usb.stop = usb.pick.stopped = true;
	}
	clean(name, 0, sizeof name, s->name[0] ? s->name : "the USB stick", 60);
	int n = snprintf(text, sizeof text, "{\"state\":\"%s\",\"stick\":\"%s\",\"files\":%u,\"folders\":%u,\"there\":%u,\"renamed\":%u,\"skipped\":%u,\"failed\":%u,\"bytes\":%llu,\"total\":%llu,\"message\":\"%s\"}\n",
		state, name, usb.files, usb.pick.folders, usb.pick.there, usb.pick.renamed, s->skipped, s->failed, usb.bytes, usb.total, usb.message);
	// Not a new file each time: only root could make one there. Whoever reads half of it sees that, and looks again
	if (pwrite(usb.pick.status, text, n, 0) != n || ftruncate(usb.pick.status, n) < 0) return;
}

// The names in the folder of the NAS that is being filled, as numbers, in small letters: for Windows, "a.jpg" and "A.JPG" are the same.
// The lowest bits say what it is
enum { OURS = 1, FOLDER = 2, TAKEN = 4 };
struct taken { uint64_t *slot; size_t size, used; };

static uint64_t folded(const char *name)
{
	mbstate_t st = { 0 };
	wchar_t w;
	uint64_t h = 0xcbf29ce484222325;
	for (size_t left = strlen(name); left;) {
		size_t len = mbrtowc(&w, name, left, &st);
		uint32_t c;
		if (len == 0 || len > left) { // not UTF-8
			memset(&st, 0, sizeof st);
			c = 0x200000 + (uint8_t)*name;
			len = 1;
		} else c = towlower(w);
		h = (h ^ c) * 0x100000001b3;
		name += len;
		left -= len;
	}
	return (h ^ h >> 29) << 3 | TAKEN;
}

static uint64_t *slot_of(const struct taken *t, uint64_t key) // where it is, or where it would be
{
	size_t i = (key >> 3) % t->size;
	while (t->slot[i] && (t->slot[i] | OURS | FOLDER) != (key | OURS | FOLDER)) i = (i + 1) % t->size;
	return &t->slot[i];
}

static int is_taken(const struct taken *t, const char *name) { return t->size ? *slot_of(t, folded(name)) & (OURS | FOLDER | TAKEN) : 0; }

static void take(struct taken *t, const char *name, int what)
{
	if (t->used * 2 >= t->size) {
		struct taken more = { .size = t->size ? t->size * 2 : 256, .used = t->used };
		more.slot = calloc(more.size, sizeof *more.slot);
		if (!more.slot) return stop("The NAS has too little memory for so many files");
		for (size_t i = 0; i < t->size; i++) if (t->slot[i]) *slot_of(&more, t->slot[i]) = t->slot[i];
		free(t->slot);
		*t = more;
	}
	uint64_t *at = slot_of(t, folded(name));
	if (*at) return;
	*at = folded(name) | what;
	t->used++;
}

static void read_names(struct taken *t, int folder)
{
	struct dirent *e;
	int fd = open_dir(folder, ".");
	DIR *dir = fd < 0 ? NULL : fdopendir(fd);
	if (!dir) return stop("The NAS has a problem with its files");
	while (!usb.stop && (errno = 0, e = readdir(dir))) {
		struct stat st;
		if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
		bool is_dir = e->d_type == DT_DIR || (e->d_type == DT_UNKNOWN && fstatat(folder, e->d_name, &st, AT_SYMLINK_NOFOLLOW) == 0 && S_ISDIR(st.st_mode));
		take(t, e->d_name, is_dir ? FOLDER : 0);
	}
	if (!usb.stop && errno) stop("The NAS has a problem with its files");
	closedir(dir);
}

// Characters that nobody sees, and that make no difference for whoever compares names like the file server and Windows ("Default_Ignorable_Code_Point" of Unicode)
static bool unseen(uint32_t c)
{
	static const uint32_t all[][2] = {
		{ 0xad, 0xad }, { 0x34f, 0x34f }, { 0x61c, 0x61c }, { 0x115f, 0x1160 }, { 0x17b4, 0x17b5 }, { 0x180b, 0x180f }, { 0x200b, 0x200f }, { 0x202a, 0x202e }, { 0x2060, 0x206f },
		{ 0x3164, 0x3164 }, { 0xfe00, 0xfe0f }, { 0xfeff, 0xfeff }, { 0xffa0, 0xffa0 }, { 0xfff0, 0xfff8 }, { 0x1bca0, 0x1bca3 }, { 0x1d173, 0x1d17a }, { 0xe0000, 0xe0fff },
	};
	for (size_t i = 0; i < sizeof all / sizeof *all; i++) if (c >= all[i][0] && c <= all[i][1]) return true;
	return false;
}

// Is it this name (in small letters, ASCII), however somebody writes it?
static bool reads_as(const char *name, const char *want)
{
	mbstate_t st = { 0 };
	wchar_t w;
	for (size_t left = strlen(name); left;) {
		size_t len = mbrtowc(&w, name, left, &st);
		if (len == 0 || len > left) return false; // not UTF-8
		name += len;
		left -= len;
		if (unseen(w)) continue;
		if ((w == 0xfb05 || w == 0xfb06) && !strncmp(want, "st", 2)) want += 2; // "st" as one character
		else if ((w == 0x17f ? 's' : towlower(w)) == (wint_t)(uint8_t)*want && *want) want++; // 0x17f: a long s
		else return false;
	}
	return !*want;
}

// In the shared folder itself, these are not what they would look like: the page hides both, and one of them is emptied some day. So nothing from
// a stick gets such a name there, and nothing is put into one that is there. web/featherd/src/nas_files.rs (any_closed) relies on that
static bool reserved(const char *name) { return usb.round.top && (reads_as(name, "recycle bin") || reads_as(name, "lost+found")); }

// "name (2).ext", never longer than 255 bytes. The same as numbered() of the file helper and recycle_lookup() of the kernel
static void with_number(char to[256], const char *name, unsigned n, bool folder)
{
	char number[16];
	size_t len = strlen(name), digits = snprintf(number, sizeof number, " (%u)", n);
	const char *dot = folder ? NULL : strrchr(name, '.');
	if (!dot || dot == name || name + len - dot > 16) dot = name + len;
	size_t whole = dot - name, stem = whole, ending = len - whole;
	if (stem + digits + ending > 255) stem = 255 - digits - ending;
	while (stem > 1 && stem < whole && ((uint8_t)name[stem] & 0xc0) == 0x80) stem--; // never cuts a character in two
	memcpy(to, name, stem);
	memcpy(to + stem, number, digits);
	memcpy(to + stem + digits, dot, ending + 1);
}

// The name that it gets on the NAS. False: there is none
static bool free_name(char to[256], struct taken *t, const char *name, bool folder)
{
	if (strlen(name) > 255) return false;
	for (unsigned n = 1; n < 10000 && !usb.stop; n++) {
		if (n == 1) strcpy(to, name);
		else with_number(to, name, n, folder);
		if (reserved(to) || is_taken(t, to)) continue;
		take(t, to, OURS | (folder ? FOLDER : 0));
		usb.pick.renamed += n > 1;
		return !usb.stop;
	}
	return false;
}

// It had a free name when it was read. If somebody else was quicker, it gets a number, whatever HOW says: it is on the NAS already, only without a name
static void name_picked(int fd, int dir, const char *name)
{
	char proc[40], to[256];
	snprintf(proc, sizeof proc, "/proc/self/fd/%d", fd);
	for (unsigned n = 1; n < 10000 && !usb.stop; n++) {
		if (n == 1) snprintf(to, sizeof to, "%s", name);
		else with_number(to, name, n, false);
		if (linkat(AT_FDCWD, proc, dir, to, AT_SYMLINK_FOLLOW) == 0) {
			usb.files++;
			usb.pick.renamed += n > 1;
			return;
		}
		if (errno == EEXIST) continue;
		if (errno == EINVAL || errno == ENAMETOOLONG || errno == EILSEQ) return failed(name);
		if (errno == ENOENT) return stop("The folder on the NAS was deleted meanwhile, so nothing more was copied");
		return stop("The NAS cannot store a file");
	}
	failed(name);
}

static void pick_dir(int from, int to, const char *name, char *path, int depth);

// FAT, exFAT and NTFS have names with 255 characters, the NAS with 255 bytes. In Chinese or Japanese that is a third of it
static void no_name(const char *name) { failed_as(name, strlen(name) > 255 ? " (the name is too long)" : ""); }

static void pick_file(int from, int to, struct taken *t, const char *name, const char *path, const struct stat *st)
{
	char as[256];
	int is = reserved(name) ? 0 : is_taken(t, name);
	if (is && !(is & OURS) && !usb.pick.both) {
		if (usb.round.counting) return;
		if (is & FOLDER) return failed_as(name, " (there is a folder with that name)");
		usb.pick.there++;
		return;
	}
	if (usb.round.counting) {
		unsigned long long blocks = (unsigned long long)st->st_blocks * 512, size = st->st_size; // holes need no space
		usb.total += (blocks < size ? blocks : size) + PER_FILE;
		usb.more++;
		return;
	}
	int in = openat(from, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
	if (in < 0) return failed(name);
	const char *why = elsewhere(in, st);
	if (why) failed_as(name, why);
	else if (!free_name(as, t, name, false)) no_name(name);
	else {
		usb.bytes += PER_FILE;
		if (st->st_size <= CHUNK) copy_small(in, to, as, path, st, false);
		else copy_large(in, to, as, path, st, false);
	}
	close(in);
	status("copying");
}

static void pick_folder(int from, int to, struct taken *t, const char *name, char *path, const struct stat *st, int depth)
{
	size_t len = strlen(path);
	char as[256] = "";
	struct stat old, now;
	int in = depth < DEPTH ? open_dir(from, name) : -1, out = -1, is = reserved(name) ? 0 : is_taken(t, name);
	if (in < 0) return failed(name);
	// The page cannot open what lies deeper than this
	if (usb.pick.above + len + strlen(name) + 2 > 3900) {
		close(in);
		return failed_as(name, " (too many folders inside each other)");
	}
	const char *why = elsewhere(in, st);
	if (why) failed_as(name, why); // and what it does show is copied
	// Only if it is written in the same way. One in other letters may have rules that nobody has looked at
	if (is && !(is & OURS) && fstatat(to, name, &old, AT_SYMLINK_NOFOLLOW) == 0 && S_ISDIR(old.st_mode)) {
		if ((out = open_dir(to, name)) < 0) stop("A folder on the NAS cannot be opened");
	} else if (is && !(is & (OURS | FOLDER)) && !usb.pick.both) failed_as(name, " (there is a file with that name)");
	else if (usb.round.counting) {
		usb.total += PER_FILE;
		usb.more++;
	} else if (!free_name(as, t, name, true)) no_name(name);
	else {
		if ((mkdirat(to, as, 0775) < 0 && errno != EEXIST) || (out = open_dir(to, as)) < 0) {
			if (errno == ENAMETOOLONG || errno == EINVAL || errno == EILSEQ) failed(name);
			else stop("A folder cannot be made on the NAS");
		} else usb.pick.folders++;
		usb.bytes += PER_FILE;
	}
	if (over() || (out < 0 && (!usb.round.counting || (is && !(is & (OURS | FOLDER)) && !usb.pick.both)))) return (void)close(in);
	sprintf(path + len, "%s/", name);
	pick_dir(in, out, name, path, depth + 1);
	path[len] = 0;
	if (out < 0) return;
	// Somebody may have deleted or moved it meanwhile. Then all of it went on into the recycle bin, or wherever it is now
	if (!usb.round.counting && (fstat(out, &old) < 0 || fstatat(to, *as ? as : name, &now, AT_SYMLINK_NOFOLLOW) < 0 || now.st_ino != old.st_ino || now.st_dev != old.st_dev)) usb.pick.moved = true;
	close(out);
}

static void pick_one(int from, int to, struct taken *t, const char *name, char *path, int depth)
{
	struct stat st;
	time_t since = seconds();
	bool known = fstatat(from, name, &st, AT_SYMLINK_NOFOLLOW) == 0, first = !depth;
	if (seconds() - since > 1 && (usb.round.now->wasted += seconds() - since) > PATIENCE) hopeless();
	if (first && usb.pick.all && private(from, name)) return;
	usb.round.top = first && usb.pick.top;
	if (++usb.round.entries > ENTRIES) end(usb.round.now, "%s has too many files, or its file system is damaged, so nothing was copied. Look at it with a PC.");
	else if (strchr(name, '/') || !strcmp(name, ".") || !strcmp(name, "..") || !known) failed(name);
	else if (S_ISREG(st.st_mode)) pick_file(from, to, t, name, path, &st);
	else if (S_ISDIR(st.st_mode) && st.st_dev == usb.round.now->dev) pick_folder(from, to, t, name, path, &st, depth);
	else usb.round.skipped++;
	status(usb.round.counting ? "counting" : "copying");
}

// Closes `from`. `to` is -1 while counting, if the folder is not there yet
static void pick_dir(int from, int to, const char *name, char *path, int depth)
{
	struct taken t = { 0 };
	struct dirent *e;
	DIR *dir = fdopendir(from);
	if (!dir) {
		close(from);
		return failed(name);
	}
	if (to >= 0) read_names(&t, to);
	while (!over() && (errno = 0, e = readdir(dir)))
		if (strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) pick_one(from, to, &t, e->d_name, path, depth);
	if (!over() && errno) failed(name);
	closedir(dir);
	free(t.slot);
}

// `names` ends with an empty text. Without any, it is everything in this folder
static void all_picked(struct stick *s, int from, const char *names, bool counting)
{
	static char path[4096];
	usb.round = (struct round){ .now = s, .counting = counting, .older = -1 };
	path[0] = 0;
	if (!*names) {
		int fd = open_dir(from, ".");
		if (fd < 0) failed("everything");
		else pick_dir(fd, usb.out, "everything", path, 0);
	} else {
		struct taken t = { 0 };
		read_names(&t, usb.out);
		for (const char *n = names; *n && !over(); n += strlen(n) + 1) pick_one(from, usb.out, &t, n, path, 0);
		free(t.slot);
	}
	flush();
	s->skipped = usb.round.skipped;
}

// From here on it is the user feather-files, like the file helper, and may still read everything
static bool no_longer_root(void)
{
	gid_t more = OWNER_GID;
	struct __user_cap_header_struct head = { .version = _LINUX_CAPABILITY_VERSION_3 };
	struct __user_cap_data_struct can[2] = { { .effective = 1u << CAP_DAC_READ_SEARCH, .permitted = 1u << CAP_DAC_READ_SEARCH } };
	prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
	if (getuid() || !FILES_UID) return true; // tests/test_tool.py
	return prctl(PR_SET_KEEPCAPS, 1, 0, 0, 0) == 0 && setgroups(1, &more) == 0 && setresgid(FILES_UID, FILES_UID, FILES_UID) == 0 &&
		setresuid(FILES_UID, FILES_UID, FILES_UID) == 0 && syscall(SYS_capset, &head, can) == 0 && setuid(0) < 0;
}

// The next text of the list. An empty one behind the last
static const char *next_text(const char **at)
{
	const char *t = *at;
	*at += strlen(t) + 1;
	return t;
}

int usb_pick(char **argv)
{
	static char list[1 << 20]; // its last bytes stay zero
	char a[32], b[32], name[80], target[4400];
	struct stat now, then = { 0 };
	int from = -1, data = -1, fd = open(argv[2], O_RDONLY | O_CLOEXEC);
	ssize_t length = fd < 0 ? -1 : read(fd, list, sizeof list - 8);
	const char *at = list, *share = next_text(&at), *into = next_text(&at), *source = next_text(&at);
	if (fd >= 0) close(fd);
	usb.pick.on = true;
	usb.pick.stop = argv[1];
	usb.pick.both = !strcmp(argv[6], "both");
	usb.pick.all = !*source;
	usb.pick.top = !*into;
	usb.pick.above = strlen(into);
	usb.pick.status = open(argv[0], O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
	usb.began = time(NULL);
	setlocale(LC_CTYPE, "C.UTF-8");
	umask(0); // files and folders get the mode that they are made with, or the rules of the folder around them
	setpriority(PRIO_PROCESS, 0, 10);
	sticks = calloc(1, sizeof *sticks);
	if (!sticks || usb.pick.status < 0 || length <= 0) return 1;
	struct stick *s = sticks;
	*s = (struct stick){ .from = argv[4], .id = "", .name = argv[5], .in = -1, .files = -1, .home = -1, .raw = -1, .log = -1 };
	open_stick(s); // needs root: the log of the kernel, and the partition itself
	count = 1;
	usb.round.now = s;
	if (snprintf(target, sizeof target, "%s%s%s", share, *into ? "/" : "", into) >= (int)sizeof target) return 1;
	if (!no_longer_root()) stop("The NAS cannot give away the rights of root");
	else if ((data = open(argv[3], O_RDONLY | O_DIRECTORY | O_CLOEXEC)) < 0 || (usb.out = below(data, target)) < 0 || fstat(usb.out, &then) < 0) {
		usb.stop = true;
		snprintf(usb.error, sizeof usb.error, "The folder on the NAS is not there any more, so nothing was copied.");
	}
	if (!over() && (from = below(s->in, source)) < 0) end(s, there(s) ? "This folder on %s cannot be opened, so nothing was copied." : "%s was pulled out, so nothing was copied.");
	listen(s);
	status("counting");
	if (!over()) all_picked(s, from, at, true);
	if (!over() && !there(s)) pulled_out(s);
	unsigned long long have = over() ? 0 : room();
	if (!over() && usb.total > have) {
		usb.stop = true;
		snprintf(usb.error, sizeof usb.error, "The NAS has not enough space: %s would be new, and there is room for %s. Nothing was copied.",
			size_of(usb.total, a, sizeof a), size_of(have, b, sizeof b));
	}
	struct statvfs v;
	if (!over() && fstatvfs(usb.out, &v) == 0 && v.f_files && usb.more + v.f_files / 50 > v.f_favail) {
		usb.stop = true;
		snprintf(usb.error, sizeof usb.error, "The NAS cannot hold so many more files: %llu would be new. Nothing was copied. Delete some, or pack those on the stick into an archive.", usb.more);
	}
	if (!over()) all_picked(s, from, at, false);
	// Also after an early end: what is complete stays, and this is said below
	if (usb.out >= 0 && syncfs(usb.out) < 0) stop("The NAS cannot store the files");
	if (!s->ended && !there(s)) pulled_out(s);

	bool good = !usb.stop && !s->ended, doubt = false;
	clean(name, 0, sizeof name, s->name[0] ? s->name : "The USB stick", 60);
	if (usb.error[0]) add("%s", usb.error);
	if (s->ended) add(s->ended, name);
	if (s->unclean) doubt = true, add(s->unclean, name);
	if (s->failed) {
		doubt = true;
		add("Could not be copied: %s", s->names);
		if (s->failed > 5) add("and %u more", s->failed - 5);
		strcat(usb.message, "."); // add() has left room
	}
	if (!s->ended && complained(s)) {
		doubt = true;
		if (s->damaged || s->disk_said || refused(s) != s->errors) add("%s has bad places or a damaged file system, so something may be missing.", name);
		else add("Some messages of the system were lost while %s was read, so nobody can say whether something is missing.", name); // the kernel's log was full
	}
	fd = data < 0 ? -1 : below(data, target);
	if (usb.files + usb.pick.folders && (fd < 0 || fstat(fd, &now) < 0 || now.st_ino != then.st_ino || now.st_dev != then.st_dev)) {
		doubt = true;
		add("The folder on the NAS was moved or deleted meanwhile. What was copied is in it.");
	} else if (usb.pick.moved && !usb.error[0]) {
		doubt = true;
		add("A folder on the NAS was moved or deleted while it was filled. What was copied is in it.");
	}
	status(usb.pick.stopped && !usb.error[0] ? "stopped" : !good ? "failed" : doubt ? "doubt" : "done");
	fprintf(stderr, "usb: picked: %u files, %u folders, %llu bytes. %s\n", usb.files, usb.pick.folders, usb.bytes, usb.message);
	return !good || doubt;
}
