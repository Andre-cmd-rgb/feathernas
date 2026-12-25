// SPDX-License-Identifier: GPL-2.0-or-later
// feather-tool copy STATUS TO FROM IDENTITY NAME [FROM IDENTITY NAME]...
//
// Brings what is new or changed on USB sticks to the NAS. FROM is where a file system is mounted, for reading only. Each one
// has a folder of its own in TO, found by its IDENTITY (an attribute of that folder, so people may rename it). A new one gets
// the NAME of the stick. In there:
//
//   Files/                              each file as it was on the stick the last time
//   Older versions/2026-12-25 15.04.05/ what was replaced by that copy, with the same folders around it
//
// FROM "-" stands for a part of the stick that cannot be read; NAME says which. STATUS is a JSON file for the page.
//
// The rules:
// - Nothing that is on the NAS is deleted or written over. What has changed on the stick is moved to "Older versions" first.
//   What is gone from the stick stays in Files: people empty the card of a camera after copying it.
// - No hard links between dated folders: all names of such a file are one file, so whoever changes it in one folder changes it
//   in all, and a second name stays open for somebody who is shut out later (kernel/patches/shares/rules.md).
// - A file gets its name only when all of it is on the disks, was read back from there and is the same. Until then it has no
//   name at all (O_TMPFILE): after a power cut the file system throws it away by itself.
// - Same size and same time: not copied again. Same size, other time: compared.
// - No link is ever followed, on neither side. Links and devices on the stick are skipped.
// - What does not fit, with some space left free, is not begun.

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <locale.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/sysmacros.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>
#include <wchar.h>

#ifndef FILES_UID
#define FILES_UID 1000 // user and group feather-files, see users.txt
#endif
#ifndef IDENTITY
#define IDENTITY "trusted.feather-usb" // only root sees it, and the file server never shows it
#endif
#define RULES "system.posix_acl_access"
#define FILES "Files"
#define OLDER "Older versions"

#define DEPTH 64           // folders in folders. A damaged file system can have a folder that is inside itself
#define ENTRIES 5000000    // for the same reason
#ifndef PATIENCE
#define PATIENCE 1800      // seconds in which not a single file could be read: the stick is dying, each try may take a minute
#endif
#define CHUNK (1 << 20)
#define SLOTS 8            // chunks in memory, until they were read back
#define BATCH 128          // small files at once
#define PER_FILE 4096      // what a file costs besides its content, for the progress bar and the free space

struct stick {
	const char *from, *id, *name;
	int in, files, home;       // on the stick; its folder Files and the one around it. -1: not there (yet)
	dev_t dev;
	char block[64];            // exists as long as the stick is plugged in. Empty: not known
};

// A small file that is written but was not read back yet
struct small { int fd, dir; char *name, *path; struct timespec time; size_t at, len; bool changed; };

static struct {
	const char *status;
	unsigned long long total, bytes, maybe;
	unsigned files, changed, same, skipped, failed, entries;
	unsigned long long more;   // files and folders that will be new on the NAS
	time_t bad_since;          // nothing could be read since then, by the clock that nobody sets. 0: the last file was good
	bool counting;             // the first round only counts
	bool stop, gone;           // no point in going on: at all, with this stick
	int out;                   // the folder TO
	int older;                 // this copy's folder in Older versions, -1: not needed yet
	struct stick *now;
	time_t shown;
	char names[400], error[600], label[200];
	struct small small[BATCH];
	int waiting;
	size_t used;
} usb = { .out = -1, .older = -1 };

// Not in there: what has a value at the start is in the file of the program, and that is always in RAM
static uint8_t buf[SLOTS * CHUNK], back[CHUNK];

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

static void status(const char *state)
{
	char path[160];
	time_t t = time(NULL);
	if (!strcmp(state, "copying") && t == usb.shown) return;
	usb.shown = t;
	snprintf(path, sizeof path, "%s.new", usb.status);
	FILE *f = fopen(path, "we");
	if (!f) return;
	fprintf(f, "{\"state\":\"%s\",\"stick\":\"%s\",\"files\":%u,\"changed\":%u,\"same\":%u,\"skipped\":%u,\"failed\":%u,\"bytes\":%llu,\"total\":%llu,\"message\":\"%s\"}\n",
		state, usb.label, usb.files, usb.changed, usb.same, usb.skipped, usb.failed, usb.bytes, usb.total, usb.error);
	if (fclose(f) == 0) rename(path, usb.status);
}

// The NAS has a problem: nothing goes on
static void stop(const char *what)
{
	int e = errno;
	if (usb.stop) return;
	usb.stop = true;
	if (e == EROFS) snprintf(usb.error, sizeof usb.error, "The disks of the NAS can only be read right now, so the stick was not copied.");
	else if (e == ENOSPC || e == EDQUOT) snprintf(usb.error, sizeof usb.error, "The NAS is full. What was copied so far is complete. Make room, then plug the stick in again.");
	else snprintf(usb.error, sizeof usb.error, "%s: %s.", what, strerror(e));
}

// One file or folder on the stick cannot be read: remember the first names, go on. Unless the stick is not there any more
static void failed(const char *name)
{
	char path[80];
	int n = 0;
	if (usb.counting || usb.stop || usb.gone) return; // the second round comes there as well
	if (usb.now && usb.now->block[0]) {
		snprintf(path, sizeof path, "%s/size", usb.now->block);
		FILE *f = fopen(path, "re");
		if (!f || fscanf(f, "%d", &n) != 1 || !n) {
			usb.gone = true;
			if (!usb.error[0]) snprintf(usb.error, sizeof usb.error, "The stick was pulled out too early. What was copied so far is complete. Plug it in again, and the rest follows.");
		}
		if (f) fclose(f);
		if (usb.gone) return;
	}
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	if (!usb.bad_since) usb.bad_since = t.tv_sec;
	if (t.tv_sec - usb.bad_since > PATIENCE) {
		usb.gone = true;
		if (!usb.error[0]) snprintf(usb.error, sizeof usb.error, "The stick can hardly be read any more, so the copy has ended early. What was copied so far is complete. Save the rest with another computer.");
	}
	if (usb.failed++ >= 5) return;
	size_t len = strlen(usb.names);
	len += snprintf(usb.names + len, sizeof usb.names - len, "%s", len ? ", " : "");
	clean(usb.names, len, sizeof usb.names, name, 60);
}

static bool over(void) { return usb.stop || usb.gone; }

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
		if (!numbered(usb.out, name, sizeof name, want) || (s->home = make_dir(usb.out, name)) < 0) return stop("The folder for the stick cannot be made"), false;
		if (fsetxattr(s->home, IDENTITY, s->id, strlen(s->id), 0) < 0) return stop("The folder for the stick cannot be marked"), false;
	}
	if (s->files < 0 && (s->files = make_dir(s->home, FILES)) < 0) return stop("The folder for the stick cannot be made"), false;
	return true;
}

// --- Older versions ---

// Moves what has this name in Files to the folder of this copy. `path` is where it is, "Holidays/2026/", empty at the top
static bool put_aside(int dir, const char *name, const char *path)
{
	struct stick *s = usb.now;
	bool ok = false;
	if (usb.older < 0) {
		char date[32], unique[48];
		time_t t = time(NULL);
		strftime(date, sizeof date, "%Y-%m-%d %H.%M.%S", localtime(&t));
		int all = make_dir(s->home, OLDER);
		if (all >= 0 && numbered(all, unique, sizeof unique, date)) usb.older = make_like(all, unique, s->files);
		if (all >= 0) close(all);
	}
	int to = usb.older < 0 ? -1 : dup(usb.older), from = dup(s->files);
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
	int fd = openat(dir, ".", O_TMPFILE | O_RDWR | O_CLOEXEC, 0600);
	if (fd < 0) stop("The NAS cannot store a file");
	return fd;
}

static bool finish(int fd, off_t size, const struct timespec *time)
{
	struct timespec times[2] = { *time, *time };
	if (ftruncate(fd, size) == 0 && fchown(fd, FILES_UID, FILES_UID) == 0 && fchmod(fd, 0660) == 0 && futimens(fd, times) == 0) return true;
	return stop("The NAS cannot store a file"), false;
}

// The file is complete: now it gets its name, and what had that name before moves away
static void name_it(int fd, int dir, const char *name, const char *path, bool changed)
{
	char proc[40];
	if (usb.stop || (changed && !put_aside(dir, name, path))) return;
	snprintf(proc, sizeof proc, "/proc/self/fd/%d", fd);
	if (linkat(AT_FDCWD, proc, dir, name, AT_SYMLINK_FOLLOW) == 0) {
		if (changed) usb.changed++;
		else usb.files++;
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
		name_it(s->fd, s->dir, s->name, s->path, s->changed);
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
	usb.bad_since = 0;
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
		usb.bad_since = 0;
		if (n % 16 == 0) space();
		status("copying");
	}
	for (int i = 0; i < SLOTS && readable && !usb.stop; i++) same_on_disk(out, buf + i * (size_t)CHUNK, slot[i].len, slot[i].at);
	if (!readable) failed(name);
	else if (!usb.stop && finish(out, st->st_size, &st->st_mtim)) {
		if (fsync(out) < 0) stop("The NAS cannot store a file");
		name_it(out, dir, name, path, changed);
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
		if (!read_all(out, b, len, at) || memcmp(a, b, len)) return 0;
		status("copying");
	}
	return 1;
}

static void one_file(int from, int to, const char *name, const char *path, const struct stat *st)
{
	struct stat old;
	bool there = to >= 0 && fstatat(to, name, &old, AT_SYMLINK_NOFOLLOW) == 0, like = there && S_ISREG(old.st_mode) && old.st_size == st->st_size;
	if (to >= 0 && !there && errno != ENOENT) {
		if (errno == ENAMETOOLONG || errno == EINVAL || errno == EILSEQ) return failed(name);
		if (!usb.counting) stop("The NAS has a problem with its files");
		return;
	}
	if (like && old.st_mtim.tv_sec == st->st_mtim.tv_sec && old.st_mtim.tv_nsec == st->st_mtim.tv_nsec) {
		if (!usb.counting) usb.same++;
		return;
	}
	if (usb.counting) {
		// Holes need no space. Whether a file of the same size has changed is only known later
		unsigned long long much = (unsigned long long)st->st_blocks * 512 < (unsigned long long)st->st_size ? (unsigned long long)st->st_blocks * 512 : (unsigned long long)st->st_size;
		usb.total += much + PER_FILE;
		usb.more++;
		if (like) usb.maybe += much + PER_FILE;
		return;
	}
	int in = openat(from, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
	if (in < 0) return failed(name);
	usb.bytes += PER_FILE;
	if (like) {
		int out = openat(to, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
		flush(); // needs its memory
		int r = out < 0 ? 0 : compare(in, out, st->st_size);
		if (r > 0) {
			struct timespec times[2] = { st->st_mtim, st->st_mtim };
			if (futimens(out, times) < 0) stop("The NAS cannot store a file");
			usb.bytes += st->st_size;
			usb.same++;
		}
		if (out >= 0) close(out);
		if (r < 0) failed(name);
		if (r) return (void)close(in);
	}
	if (st->st_size <= CHUNK) copy_small(in, to, name, path, st, there);
	else copy_large(in, to, name, path, st, there);
	close(in);
	status("copying");
}

// What Windows and macOS keep for themselves at the top of a stick
static bool private(const char *name)
{
	static const char *const all[] = { "System Volume Information", "$RECYCLE.BIN", "lost+found", ".Spotlight-V100", ".fseventsd", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100" };
	for (size_t i = 0; i < sizeof all / sizeof *all; i++) if (!strcasecmp(name, all[i])) return true;
	return false;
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
	while (!over() && (errno = 0, e = readdir(dir))) {
		struct stat st, old;
		const char *n = e->d_name;
		if (!strcmp(n, ".") || !strcmp(n, "..") || (!depth && private(n))) continue;
		if (++usb.entries > ENTRIES) {
			usb.stop = true; // while counting, so nothing was copied yet
			snprintf(usb.error, sizeof usb.error, "The stick has too many files, or its file system is damaged. Look at it with a PC.");
		} else if (strchr(n, '/') || fstatat(from, n, &st, AT_SYMLINK_NOFOLLOW) < 0) failed(n);
		else if (S_ISREG(st.st_mode)) one_file(from, to, n, path, &st);
		else if (!S_ISDIR(st.st_mode) || st.st_dev != usb.now->dev) usb.skipped += !usb.counting;
		else {
			int in = depth < DEPTH ? open_dir(from, n) : -1, out = -1;
			if (in < 0 || len + strlen(n) + 2 > DEPTH * 260) {
				if (in >= 0) close(in);
				failed(n);
				continue;
			}
			if (usb.counting) {
				if (to >= 0) out = open_dir(to, n);
				if (out < 0) usb.total += PER_FILE, usb.more++;
			} else {
				// A file has become a folder
				bool ok = fstatat(to, n, &old, AT_SYMLINK_NOFOLLOW) < 0 || S_ISDIR(old.st_mode) || put_aside(to, n, path);
				if (ok && (out = make_dir(to, n)) < 0) {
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

static void all_of(struct stick *s, bool counting)
{
	static char path[DEPTH * 260];
	usb.now = s;
	usb.counting = counting;
	usb.gone = false;
	usb.entries = 0;
	usb.bad_since = 0;
	int in = openat(s->in, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	path[0] = 0;
	if (in < 0) failed("everything");
	else one_dir(in, s->files, "the whole stick", path, 0);
	flush();
	if (usb.older >= 0) close(usb.older);
	usb.older = -1;
}

static bool anything(const struct stick *s) // an empty partition needs no folder
{
	struct dirent *e;
	bool found = false;
	int fd = openat(s->in, ".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	DIR *dir = fd < 0 ? NULL : fdopendir(fd);
	if (!dir) return true;
	while (!found && (errno = 0, e = readdir(dir))) found = strcmp(e->d_name, ".") && strcmp(e->d_name, "..") && !private(e->d_name);
	if (errno) found = true;
	closedir(dir);
	return found;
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

int usb_copy(int argc, char **argv)
{
	enum { MOST = 32 };
	static struct stick sticks[MOST];
	int count = 0;
	char a[32], b[32];
	usb.status = argv[0];
	setlocale(LC_CTYPE, "C.UTF-8");
	umask(022); // the status file is for root alone to write; files and folders get their mode explicitly
	setpriority(PRIO_PROCESS, 0, 10); // whoever works with the NAS meanwhile comes first
	usb.out = open_target(argv[1]);
	if (usb.out < 0) stop("The folder for the copies cannot be made");
	for (int i = 2; i + 2 < argc && count < MOST && !usb.stop; i += 3) {
		struct stick *s = &sticks[count];
		struct stat st;
		*s = (struct stick){ .from = argv[i], .id = argv[i + 1], .name = argv[i + 2], .in = -1, .files = -1, .home = -1 };
		usb.now = NULL;
		if (!strcmp(s->from, "-")) {
			failed(s->name);
			continue;
		}
		if ((s->in = open(s->from, O_RDONLY | O_DIRECTORY | O_CLOEXEC)) < 0 || fstat(s->in, &st) < 0) {
			failed(s->name);
			continue;
		}
		s->dev = st.st_dev;
		snprintf(s->block, sizeof s->block, "/sys/dev/block/%u:%u", major(st.st_dev), minor(st.st_dev));
		if (access(s->block, F_OK) < 0) s->block[0] = 0;
		if (!anything(s)) {
			close(s->in);
			continue;
		}
		size_t n = strlen(usb.label);
		if (n + 60 < sizeof usb.label) {
			n += snprintf(usb.label + n, sizeof usb.label - n, "%s", n ? ", " : "");
			clean(usb.label, n, sizeof usb.label, s->name[0] ? s->name : "USB stick", 40);
		}
		s->home = home_of(s->id, sticks, count);
		if (s->home >= 0) s->files = open_dir(s->home, FILES);
		count++;
	}
	status("counting");
	for (int i = 0; i < count && !usb.stop; i++) all_of(&sticks[i], true);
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
		if (make_home(&sticks[i])) all_of(&sticks[i], false);
	// Only now is everything really on the disks, also the names
	if (usb.out >= 0 && !usb.stop && syncfs(usb.out) < 0) stop("The NAS cannot store the files");
	bool early = usb.error[0];
	if (usb.failed) {
		size_t n = strlen(usb.error);
		n += snprintf(usb.error + n, sizeof usb.error - n, "%sCould not be copied: %s", n ? " " : "", usb.names);
		if (n < sizeof usb.error && usb.failed > 5) n += snprintf(usb.error + n, sizeof usb.error - n, " and %u more", usb.failed - 5);
		if (n < sizeof usb.error) snprintf(usb.error + n, sizeof usb.error - n, ".");
	}
	status(early ? "failed" : "done");
	fprintf(stderr, "usb: %u new, %u changed, %u as before, %llu bytes, %u failed. %s\n", usb.files, usb.changed, usb.same, usb.bytes, usb.failed, usb.error);
	return early || usb.failed;
}
