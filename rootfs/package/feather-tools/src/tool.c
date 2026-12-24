// SPDX-License-Identifier: GPL-2.0-or-later
// feather-tool: small jobs that would otherwise need megabytes of other programs.
//
//   feather-tool id DISK                       model, serial number and size as JSON fields
//   feather-tool sleep DISK                    stops the motor of a hard disk. Exit 0 = it sleeps
//   feather-tool smart                         writes /run/feather/smart.json for all ATA disks
//   feather-tool partition DISK S1 N1 S2 N2    writes a partition table (sectors): boot area, data
//   feather-tool verify KEYFILE IMAGE          checks an update; prints its version
//   feather-tool header KEYFILE HEAD           the same for the first 512 bytes: version, size, notes,
//                                              name of the release (empty = none), one per line
//   feather-tool unpack KEYFILE IMAGE OUT      checks an update and writes the part that is started to a
//                                              new file OUT. What is checked is what was written
//   feather-tool part KEYFILE KIND FILE [OUT]  the same two for a part of the system, such as KIND torrents-1
//   feather-tool copy FROM TO STATUS           copies a USB stick into a new folder
//   feather-tool seal-key                      a key for one secret from the web page: "PRIVATE PUBLIC"
//   feather-tool unseal                        reads "PRIVATE SEALED" and prints what the page has sealed
//
// KEYFILE holds public keys, one per line, 64 hex digits each. A signature from any of them is good.
//
// The SMART part uses the field names of "smartctl --json" so that either can feed the web page.

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fs.h>
#include <linux/hdreg.h>
#include <locale.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <time.h>
#include <unistd.h>
#include <wchar.h>
#include "monocypher-ed25519.h"

#define RUN_DIR "/run/feather"
#define SECTOR 512
#ifndef FILES_UID
#define FILES_UID 1000 // user and group feather-files, see users.txt
#endif

static int die(const char *what)
{
	fprintf(stderr, "%s: %s\n", what, errno ? strerror(errno) : "failed");
	return 1;
}

static uint32_t le16(const uint8_t *p) { return p[0] | p[1] << 8; }
static uint32_t le32(const uint8_t *p) { return le16(p) | le16(p + 2) << 16; }
static void put16(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; }
static void put32(uint8_t *p, uint32_t v) { put16(p, v); put16(p + 2, v >> 16); }
static void put64(uint8_t *p, uint64_t v) { put32(p, v); put32(p + 4, v >> 32); }

// --- ATA ---

struct ident { char model[41], serial[21]; };

// ATA strings have their bytes swapped. Anything that could upset JSON becomes a space
static void ata_string(char *out, const uint8_t *in, int len)
{
	int a = 0, n;
	for (int i = 0; i < len; i++) {
		char c = in[i ^ 1];
		out[i] = c >= ' ' && c <= '~' && c != '"' && c != '\\' ? c : ' ';
	}
	for (n = len; n && out[n - 1] == ' ';) n--;
	while (a < n && out[a] == ' ') a++;
	memmove(out, out + a, n - a);
	out[n - a] = 0;
}

static bool ata_read(int fd, uint8_t cmd, uint8_t feature, uint8_t *data)
{
	uint8_t b[4 + SECTOR] = { cmd, cmd == 0xb0 ? 0 : 1, feature, 1 };
	if (ioctl(fd, HDIO_DRIVE_CMD, b) < 0) return false;
	memcpy(data, b + 4, SECTOR);
	return true;
}

static bool identify(int fd, struct ident *id)
{
	uint8_t d[SECTOR];
	if (!ata_read(fd, 0xec, 0, d)) return false;
	ata_string(id->serial, d + 20, 20);
	ata_string(id->model, d + 54, 40);
	return true;
}

static int open_disk(const char *name)
{
	char path[64];
	snprintf(path, sizeof path, "/dev/%s", name);
	return open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
}

static uint64_t disk_bytes(int fd)
{
	uint64_t n = 0;
	struct stat st;
	if (ioctl(fd, BLKGETSIZE64, &n) == 0) return n;
	return fstat(fd, &st) == 0 && S_ISREG(st.st_mode) ? st.st_size : 0; // a file, in tests
}

static int cmd_id(const char *name)
{
	struct ident id = { "", "" };
	int fd = open_disk(name);
	if (fd < 0) return die(name);
	identify(fd, &id);
	printf("\"name\":\"%s\",\"model\":\"%s\",\"serial\":\"%s\",\"bytes\":%llu", name, id.model, id.serial,
	       (unsigned long long)disk_bytes(fd));
	return 0;
}

static bool sleeps(int fd)
{
	uint8_t b[4] = { 0xe5 }; // CHECK POWER MODE does not wake a disk. 0 = standby
	return ioctl(fd, HDIO_DRIVE_CMD, b) == 0 && b[2] == 0;
}

// A program of its own, because a disk that does not answer holds it up. See the rule in board.c
static int cmd_sleep(const char *name)
{
	char path[64], turning = 0;
	uint8_t standby[4] = { 0xe0 }; // STANDBY IMMEDIATE
	alarm(120);
	snprintf(path, sizeof path, "/sys/block/%.16s/queue/rotational", name);
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0 || read(fd, &turning, 1) != 1) return die(name);
	close(fd);
	if (turning != '1') return 1; // no motor
	fd = open_disk(name);
	if (fd < 0 || ioctl(fd, HDIO_DRIVE_CMD, standby) < 0) {
		fprintf(stderr, "%s will not sleep: %s\n", name, strerror(errno));
		return 1;
	}
	return 0;
}

// Keeps the last answer of a disk (text) or gives it back
static char *memo(const char *name, const char *text)
{
	static char old[16384];
	char path[64];
	snprintf(path, sizeof path, RUN_DIR "/smart-%s", name);
	int fd = open(path, text ? O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC : O_RDONLY | O_CLOEXEC, 0644);
	ssize_t n = fd < 0 ? -1 : text ? write(fd, text, strlen(text)) : read(fd, old, sizeof old - 1);
	if (fd >= 0) close(fd);
	old[text || n < 0 ? 0 : n] = 0;
	return old;
}

// One disk as JSON. Returns the temperature, or -1
static int smart_disk(FILE *out, const char *name)
{
	struct ident id;
	uint8_t data[SECTOR], limits[SECTOR] = { 0 };
	int temp = -1, fd = open_disk(name);
	long long hours = -1;
	if (fd < 0) return -1;
	if (!identify(fd, &id)) {
		close(fd);
		return -1;
	}
	fprintf(out, "{\"device\":{\"name\":\"/dev/%s\"},\"model_name\":\"%s\",\"serial_number\":\"%s\",\"user_capacity\":{\"bytes\":%llu}",
		name, id.model, id.serial, (unsigned long long)disk_bytes(fd));

	// RETURN STATUS: the disk swaps two bytes of the answer when it expects to fail
	uint8_t task[7] = { 0xb0, 0xda, 0, 0, 0x4f, 0xc2, 0 };
	char alert[64];
	snprintf(alert, sizeof alert, RUN_DIR "/alerts/smart-%s", name);
	if (ioctl(fd, HDIO_DRIVE_TASK, task) == 0) {
		bool failing = task[4] == 0xf4 && task[5] == 0x2c;
		fprintf(out, ",\"smart_status\":{\"passed\":%s}", failing ? "false" : "true");
		if (failing) {
			FILE *a = fopen(alert, "we");
			if (a) {
				// "Disk 1", as the page calls it
				char say[64] = "", what[80];
				snprintf(what, sizeof what, "/usr/lib/feather/disk-name %.16s", name);
				FILE *p = popen(what, "re");
				if (!p || !fgets(say, sizeof say, p)) snprintf(say, sizeof say, "Disk %.16s", name);
				if (p) pclose(p);
				say[strcspn(say, "\n")] = 0;
				fprintf(a, "%s reports that it is failing. Replace it soon.\n", say);
				fclose(a);
			}
		} else
			unlink(alert);
	}
	if (ata_read(fd, 0xb0, 0xd0, data)) {
		bool first = true;
		ata_read(fd, 0xb0, 0xd1, limits);
		fprintf(out, ",\"ata_smart_attributes\":{\"table\":[");
		for (int i = 0; i < 30; i++) {
			const uint8_t *a = data + 2 + i * 12;
			int thresh = 0;
			if (!a[0]) continue;
			for (int j = 0; j < 30; j++)
				if (limits[2 + j * 12] == a[0]) thresh = limits[3 + j * 12];
			uint64_t raw = le32(a + 5) | (uint64_t)le16(a + 9) << 32;
			if (a[0] == 9) hours = raw & 0xffffffff; // some disks keep minutes in the upper bytes
			if (a[0] == 194 || (a[0] == 190 && temp < 0)) temp = raw & 0xff; // min and max sit above it
			fprintf(out, "%s{\"id\":%d,\"value\":%d,\"worst\":%d,\"thresh\":%d,\"raw\":{\"value\":%llu}}", first ? "" : ",",
				a[0], a[3], a[4], thresh, (unsigned long long)raw);
			first = false;
		}
		fprintf(out, "]}");
	}
	if (temp < 1 || temp > 90) temp = -1;
	if (temp > 0) fprintf(out, ",\"temperature\":{\"current\":%d}", temp);
	if (hours >= 0) fprintf(out, ",\"power_on_time\":{\"hours\":%lld}", hours);
	fprintf(out, "}");
	close(fd);
	return temp;
}

static int by_name(const void *a, const void *b) { return strcmp(a, b); }

static int cmd_smart(void)
{
	char names[16][16];
	int n = 0, hottest = -1, good = 0;
	DIR *dir = opendir("/sys/block");
	struct dirent *e;
	while (dir && (e = readdir(dir)) && n < 16) {
		char path[300], vendor[4] = "";
		if (strncmp(e->d_name, "sd", 2) || strlen(e->d_name) > 8) continue;
		snprintf(path, sizeof path, "/sys/block/%s/device/vendor", e->d_name);
		int fd = open(path, O_RDONLY | O_CLOEXEC);
		if (fd < 0) continue;
		if (read(fd, vendor, 3) == 3 && !strcmp(vendor, "ATA")) snprintf(names[n++], 16, "%.8s", e->d_name);
		close(fd);
	}
	if (dir) closedir(dir);
	qsort(names, n, sizeof *names, by_name);

	char part[64]; // two of these may run at the same time
	snprintf(part, sizeof part, RUN_DIR "/smart.json.%d", (int)getpid());
	FILE *out = fopen(part, "we");
	if (!out) return die(RUN_DIR);
	fprintf(out, "{\"updated\":%lld,\"disks\":[", (long long)time(NULL));
	for (int i = 0; i < n; i++) {
		char *text = NULL;
		size_t len = 0;
		FILE *one = open_memstream(&text, &len);
		if (!one) return die("memory");
		int fd = open_disk(names[i]), t = -1;
		bool asleep = fd >= 0 && sleeps(fd);
		if (fd >= 0) close(fd);
		if (!asleep) t = smart_disk(one, names[i]);
		fclose(one);
		const char *say = text;
		if (len) memo(names[i], text);
		else if (asleep) say = memo(names[i], NULL); // SMART would wake it: its last values are good enough
		if (*say) fprintf(out, "%s%s", good++ ? "," : "", say); // no text: no answer from this disk
		free(text);
		if (t > hottest) hottest = t;
	}
	fprintf(out, "]}\n");
	if (fclose(out) || rename(part, RUN_DIR "/smart.json")) return die(RUN_DIR "/smart.json");
	if (hottest > 0 && (out = fopen(RUN_DIR "/disk-temp", "we"))) {
		fprintf(out, "%d\n", hottest);
		fclose(out);
	}
	return 0;
}

// --- Partition table ---

static uint32_t crc32(const uint8_t *p, size_t n)
{
	uint32_t c = ~0u;
	while (n--) {
		c ^= *p++;
		for (int k = 0; k < 8; k++) c = c >> 1 ^ (c & 1 ? 0xedb88320u : 0);
	}
	return ~c;
}

static bool write_at(int fd, uint64_t sector, const void *p, size_t n)
{
	return pwrite(fd, p, n, sector * SECTOR) == (ssize_t)n;
}

static void mbr_entry(uint8_t *e, bool active, uint8_t type, uint32_t start, uint32_t count)
{
	static const uint8_t no_cylinders[3] = { 0xfe, 0xff, 0xff }; // "use the sector numbers"
	e[0] = active ? 0x80 : 0;
	memcpy(e + 1, no_cylinders, 3);
	e[4] = type;
	memcpy(e + 5, no_cylinders, 3);
	put32(e + 8, start);
	put32(e + 12, count);
}

static bool random_bytes(void *p, size_t n)
{
	int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
	bool ok = fd >= 0 && read(fd, p, n) == (ssize_t)n;
	if (fd >= 0) close(fd);
	return ok;
}

// MBR, because old boot loaders read nothing else. GPT only for disks that need it (over 2 TB)
static int cmd_partition(char **a)
{
	static const uint8_t linux_fs[16] = { 0xaf, 0x3d, 0xc6, 0x0f, 0x83, 0x84, 0x72, 0x47, 0x8e, 0x79, 0x3d, 0x69, 0xd8, 0x47, 0x7d, 0xe4 };
	static const uint8_t linux_raid[16] = { 0x0f, 0x88, 0x9d, 0xa1, 0xfc, 0x05, 0x3b, 0x4d, 0xa0, 0x06, 0x74, 0x3f, 0x0f, 0x84, 0x91, 0x1e };
	static uint8_t mbr[SECTOR], head[SECTOR], table[128 * 128], zero[34 * SECTOR], guid[3][16];
	uint64_t v[4];
	uint32_t disk_id;
	int fd = open(a[0], O_RDWR | O_EXCL | O_CLOEXEC); // O_EXCL: refuses a disk that is in use
	if (fd < 0) return die(a[0]);
	uint64_t size = disk_bytes(fd) / SECTOR;
	for (int i = 0; i < 4; i++) v[i] = strtoull(a[1 + i], NULL, 10);
	uint64_t s1 = v[0], n1 = v[1], s2 = v[2], n2 = v[3];
	errno = 0;
	if (s1 < 34 || !n1 || s2 < s1 + n1 || !n2 || s2 + n2 > size - 34 || size < 2048) return die("impossible partition sizes");
	if (!random_bytes(guid, sizeof guid) || !random_bytes(&disk_id, 4)) return die("/dev/urandom");
	for (int i = 0; i < 3; i++) {
		guid[i][7] = (guid[i][7] & 0x0f) | 0x40;
		guid[i][8] = (guid[i][8] & 0x3f) | 0x80;
	}
	mbr[510] = 0x55;
	mbr[511] = 0xaa;

	// Whatever table was there before must not come back
	if (!write_at(fd, 1, zero, 33 * SECTOR) || !write_at(fd, size - 34, zero, 34 * SECTOR)) return die(a[0]);
	if (s2 + n2 <= UINT32_MAX) {
		put32(mbr + 440, disk_id);
		mbr_entry(mbr + 446, true, 0xda, s1, n1);
		mbr_entry(mbr + 462, false, 0xda, s2, n2); // "no file system", so that nothing tries to mount it
	} else {
		mbr_entry(mbr + 446, false, 0xee, 1, size - 1 > UINT32_MAX ? UINT32_MAX : size - 1);
		for (int i = 0; i < 2; i++) {
			uint8_t *e = table + i * 128;
			const char *name = i ? "feather-data" : "feather-boot";
			memcpy(e, i ? linux_raid : linux_fs, 16);
			memcpy(e + 16, guid[i], 16);
			put64(e + 32, i ? s2 : s1);
			put64(e + 40, (i ? s2 + n2 : s1 + n1) - 1);
			for (int k = 0; name[k]; k++) e[56 + 2 * k] = name[k];
		}
		for (int second = 0; second < 2; second++) {
			memset(head, 0, sizeof head);
			memcpy(head, "EFI PART\0\0\1", 12);
			put32(head + 12, 92);
			put64(head + 24, second ? size - 1 : 1);
			put64(head + 32, second ? 1 : size - 1);
			put64(head + 40, 34);
			put64(head + 48, size - 34);
			memcpy(head + 56, guid[2], 16);
			put64(head + 72, second ? size - 33 : 2);
			put32(head + 80, 128);
			put32(head + 84, 128);
			put32(head + 88, crc32(table, sizeof table));
			put32(head + 16, crc32(head, 92));
			if (!write_at(fd, second ? size - 33 : 2, table, sizeof table) || !write_at(fd, second ? size - 1 : 1, head, SECTOR))
				return die(a[0]);
		}
	}
	if (!write_at(fd, 0, mbr, SECTOR) || fsync(fd)) return die(a[0]);
	for (int i = 0; ioctl(fd, BLKRRPART) < 0; i++) {
		if (errno == ENOTTY) return 0; // a file, in tests
		if (errno != EBUSY || i == 10) return die("reading the new table");
		usleep(300000);
	}
	return 0;
}

// --- Updates ---
// An update file starts with a 512 byte block of text, filled up with zeros:
//   FEATHERNAS-IMAGE 1\nversion=...\nbytes=...\nnotes=...\nsha512=<128 hex>\nsignature=<128 hex>\n
// The Ed25519 signature covers everything in front of the word "signature".

//
// A part of the system begins with "FEATHERNAS-PART 1 KIND" instead, so neither can ever be taken for the other.
static const char *first_line = "FEATHERNAS-IMAGE 1"; // what is expected

struct update { int fd; char head[SECTOR + 1]; char *version, *notes, *release; long bytes; uint8_t hash[64], sig[64]; size_t signed_len; };

static bool hex(const char *in, uint8_t *out, int n)
{
	static const char digits[] = "0123456789abcdef";
	for (int i = 0; i < 2 * n; i++) {
		const char *d = in[i] ? strchr(digits, in[i]) : NULL;
		if (!d) return false;
		out[i / 2] = i & 1 ? out[i / 2] | (d - digits) : (d - digits) << 4;
	}
	return true;
}

static const char *open_update(struct update *u, const char *path, bool only_head)
{
	static const char wrong[] = "this is not a featherNAS update", damaged[] = "the update file is damaged";
	size_t first = strlen(first_line);
	char *bytes, *notes, *sum, *sig, *end;
	struct stat st;
	u->fd = open(path, O_RDONLY | O_CLOEXEC);
	if (u->fd < 0 || fstat(u->fd, &st) < 0) return strerror(errno);
	if (read(u->fd, u->head, SECTOR) != SECTOR) return wrong;
	u->head[SECTOR] = 0;
	if (strncmp(u->head, first_line, first) || strncmp(u->head + first, "\nversion=", 9))
		return strncmp(u->head, "FEATHERNAS-PART ", 16) ? wrong : "this is another part";
	if (!(bytes = strstr(u->head, "\nbytes=")) ||
	    !(notes = strstr(bytes, "\nnotes=")) || !(sum = strstr(notes, "\nsha512=")) || !(sig = strstr(sum, "\nsignature=")))
		return wrong;
	u->signed_len = sig + 1 - u->head;
	u->version = u->head + first + 9;
	u->bytes = strtol(bytes + 7, &end, 10);
	u->notes = notes + 7;
	for (char *p = u->notes; p < sum; p++)
		if (*p < ' ' || *p > '~' || *p == '"' || *p == '\\') return damaged; // goes into JSON as it is
	if (end != notes || !hex(sum + 8, u->hash, 64) || !hex(sig + 11, u->sig, 64)) return damaged;
	char *rest = sig + 11 + 128;
	if (*rest++ != 10) return damaged; // line end
	while (rest < u->head + SECTOR)
		if (*rest++) return damaged; // nothing unsigned may hide behind the signature
	// Between checksum and signature there may be the name of the release, v1.0.0 or v1.0.0-beta.1, and nothing else
	u->release = sum + 8 + 128;
	if (u->release != sig) {
		if (strncmp(u->release, "\nrelease=v", 10)) return damaged;
		u->release += 9;
		end = u->release + 1 + strspn(u->release + 1, "0123456789.");
		if (!strncmp(end, "-beta.", 6)) end += 6 + strspn(end + 6, "0123456789");
		if (end != sig || sig - u->release > 20) return damaged;
	}
	if (u->version + strspn(u->version, "0123456789abcdefghijklmnopqrstuvwxyz.-") != bytes) return damaged;
	if (u->bytes < 1 || st.st_size != (only_head ? SECTOR : SECTOR + u->bytes)) return "the update file is incomplete";
	return NULL;
}

static int refuse(const char *why)
{
	fprintf(stderr, "%s\n", why);
	return 1;
}

// 1 = signed by one of the keys, 0 = by none of them, -1 = there is no key
static int signed_by_us(const struct update *u, const char *keyfile)
{
	char line[256];
	uint8_t key[32];
	int found = -1;
	FILE *f = fopen(keyfile, "re");
	while (f && fgets(line, sizeof line, f)) {
		line[strcspn(line, "\r\n")] = 0;
		if (strlen(line) != 64 || !hex(line, key, 32)) continue;
		if (!crypto_ed25519_check(u->sig, key, (const uint8_t *)u->head, u->signed_len)) found = 1;
		else if (found < 0) found = 0;
	}
	if (f) fclose(f);
	return found;
}

static int cmd_verify(const char *keyfile, const char *path, bool only_head, const char *to)
{
	static uint8_t buf[65536];
	struct update u;
	uint8_t hash[64];
	crypto_sha512_ctx c;
	const char *err = open_update(&u, path, only_head);
	if (err) return refuse(err);
	int ours = signed_by_us(&u, keyfile);
	if (ours < 0) return refuse("this system has no key for updates");
	if (!ours) return refuse("the signature is wrong: this update does not come from the makers of this system");
	if (only_head) {
		printf("%.*s\n%ld\n%.*s\n%.*s\n", (int)strcspn(u.version, "\n"), u.version, u.bytes, (int)strcspn(u.notes, "\n"), u.notes,
			(int)strcspn(u.release, "\n"), u.release);
		return 0;
	}
	int out = -1;
	if (to && (out = open(to, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600)) < 0) return die(to);
	crypto_sha512_init(&c);
	for (long left = u.bytes; left > 0;) {
		ssize_t n = read(u.fd, buf, left > (long)sizeof buf ? (long)sizeof buf : left);
		if (n <= 0 || (to && write(out, buf, n) != n)) {
			if (to) unlink(to);
			return die(n <= 0 ? path : to);
		}
		crypto_sha512_update(&c, buf, n);
		left -= n;
	}
	crypto_sha512_final(&c, hash);
	if (memcmp(hash, u.hash, 64)) {
		if (to) unlink(to);
		return refuse("the update file is damaged");
	}
	printf("%.*s\n", (int)strcspn(u.version, "\n"), u.version);
	return 0;
}

// --- Secrets from the web page ---
// The page is not encrypted. So that nobody who listens can read a secret, the page seals it for a key that the NAS has just
// made and uses once: public key of the page (32 bytes), Poly1305 (16), then the text in ChaCha20. The key for both comes
// from X25519 and HChaCha20, as in crypto_box of NaCl. No nonce is needed, because every page makes its own key as well.
// The other half is web/featherd/ui/seal.js.

static void print_hex(const uint8_t *p, int n)
{
	while (n--) printf("%02x", *p++);
}

static int cmd_seal_key(void)
{
	uint8_t private[32], public[32];
	if (!random_bytes(private, 32)) return die("random");
	crypto_x25519_public_key(public, private);
	print_hex(private, 32);
	putchar(' ');
	print_hex(public, 32);
	putchar(10);
	crypto_wipe(private, 32);
	return 0;
}

// base64 for addresses of web pages, without filling signs. Returns the length, 0 = damaged
static size_t base64(const char *in, uint8_t *out)
{
	static const char signs[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
	uint32_t bits = 0;
	size_t have = 0, n = 0;
	for (; *in; in++) {
		const char *s = strchr(signs, *in);
		if (!s) return 0;
		bits = bits << 6 | (s - signs);
		if ((have += 6) >= 8) out[n++] = bits >> (have -= 8);
	}
	return bits & ((1u << have) - 1) ? 0 : n;
}

static int cmd_unseal(void)
{
	static char in[8192];
	static uint8_t box[sizeof in], text[sizeof in];
	static const uint8_t zero[32];
	uint8_t private[32], shared[32], key[32], both[64];
	size_t n = fread(in, 1, sizeof in - 1, stdin);
	while (n && in[n - 1] == 10) in[--n] = 0;
	int bad = 1;
	size_t len = n > 65 && in[64] == ' ' && hex(in, private, 32) ? base64(in + 65, box) : 0;
	if (len > 48) {
		len -= 48;
		memcpy(both, box, 32);
		crypto_x25519_public_key(both + 32, private);
		crypto_x25519(shared, private, box);
		crypto_chacha20_h(key, shared, zero);
		// All zero: somebody has sent a key that gives the same result with every other
		if (crypto_verify32(shared, zero) && !crypto_aead_unlock(text, box + 32, key, zero, both, 64, box + 48, len))
			bad = fwrite(text, 1, len, stdout) != len;
		crypto_wipe(text, sizeof text);
	}
	crypto_wipe(in, sizeof in);
	crypto_wipe(private, 32);
	crypto_wipe(shared, 32);
	crypto_wipe(key, 32);
	return bad ? refuse("this cannot be opened") : 0;
}

// --- USB stick to NAS ---
// Only files and folders. Links and devices on the stick are skipped, and no link is ever followed,
// so a prepared stick cannot reach anything else. The target is always a new folder. A file that cannot be
// read is counted and named, the copy goes on. Empty blocks stay empty (sparse files), and some space on
// the NAS is always left free.

static struct {
	const char *status;
	unsigned long long total, bytes;
	unsigned files, skipped, failed;
	bool stop;             // the NAS has a problem: no point in going on
	int out;               // somewhere on the NAS, to ask for its free space
	time_t shown;
	dev_t dev;
	char error[400];
	uint8_t buf[256 * 1024];
} usb;

static void usb_status(const char *state)
{
	char path[128];
	time_t t = time(NULL);
	if (!strcmp(state, "copying") && t == usb.shown) return;
	usb.shown = t;
	snprintf(path, sizeof path, "%s.new", usb.status);
	FILE *f = fopen(path, "we");
	if (!f) return;
	fprintf(f, "{\"state\":\"%s\",\"files\":%u,\"skipped\":%u,\"failed\":%u,\"bytes\":%llu,\"total\":%llu,\"message\":\"%s\"}\n", state,
		usb.files, usb.skipped, usb.failed, usb.bytes, usb.total, usb.error);
	if (fclose(f) == 0) rename(path, usb.status);
}

// The NAS or the whole stick has a problem: stop
static void usb_stop(const char *what)
{
	if (!usb.stop) snprintf(usb.error, sizeof usb.error, "%s: %s.", what, strerror(errno));
	usb.stop = true;
}

// One file or folder on the stick cannot be read: remember the first names, go on
static void usb_failed(const char *name)
{
	size_t n = strlen(usb.error), left;
	mbstate_t st = { 0 };
	wchar_t w;
	if (usb.failed++ >= 5) return;
	n += snprintf(usb.error + n, sizeof usb.error - n, "%s", n ? ", " : "Could not be read: ");
	size_t end = n + 60; // names may be long
	for (left = strlen(name); left && n < end && n + 8 < sizeof usb.error;) {
		size_t len = mbrtowc(&w, name, left, &st);
		if (len == 0 || len > left) { // not UTF-8
			memset(&st, 0, sizeof st);
			usb.error[n++] = '?';
			len = 1;
		} else if (len == 1 && ((unsigned char)*name < ' ' || *name == 127 || *name == '"' || *name == '\\'))
			usb.error[n++] = '?';
		else {
			memcpy(usb.error + n, name, len);
			n += len;
		}
		name += len;
		left -= len;
	}
	usb.error[n] = 0;
}

static bool usb_space(void)
{
	struct statvfs v;
	if (fstatvfs(usb.out, &v) < 0) return usb_stop("The NAS has a problem"), false;
	unsigned long long keep = (unsigned long long)v.f_blocks * v.f_frsize / 50; // 2 %, at most 4 GB
	if (keep > 4ull << 30) keep = 4ull << 30;
	if ((unsigned long long)v.f_bavail * v.f_frsize > keep) return true;
	if (!usb.stop) snprintf(usb.error, sizeof usb.error, "The NAS is nearly full. What was copied so far is in the new folder.");
	usb.stop = true;
	return false;
}

static bool all_zero(const uint8_t *p, size_t n) { return !n || (!p[0] && !memcmp(p, p + 1, n - 1)); }

static void usb_file(int from, int to, const char *name, const struct stat *st)
{
	int in = openat(from, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
	if (in < 0) return usb_failed(name);
	if (!usb_space()) return (void)close(in);
	int out = openat(to, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
	if (out < 0) {
		// A name that the NAS cannot store is a problem of this file only
		if (errno == EINVAL || errno == ENAMETOOLONG || errno == EEXIST || errno == EILSEQ) usb_failed(name);
		else usb_stop("The NAS cannot store a file");
		return (void)close(in);
	}
	ssize_t n;
	off_t done = 0, flushed = 0;
	bool readable = true;
	while (!usb.stop && (n = read(in, usb.buf, sizeof usb.buf)) != 0) {
		if (n < 0) {
			readable = false;
			break;
		}
		if (!all_zero(usb.buf, n) && pwrite(out, usb.buf, n, done) != n) usb_stop("The NAS cannot store a file");
		done += n;
		usb.bytes += n;
		if (done - flushed >= 16 << 20) { // write steadily, do not fill the RAM
			sync_file_range(out, flushed, done - flushed, SYNC_FILE_RANGE_WRITE);
			flushed = done;
			usb_space();
		}
		usb_status("copying");
	}
	struct timespec times[2] = { st->st_mtim, st->st_mtim };
	if (ftruncate(out, done) < 0 || fchown(out, FILES_UID, FILES_UID) < 0 || fchmod(out, 0660) < 0) usb_stop("The NAS cannot store a file");
	futimens(out, times);
	close(in);
	if (close(out) < 0) usb_stop("The NAS cannot store a file");
	if (!readable) {
		unlinkat(to, name, 0); // half a file would look like a good one
		usb_failed(name);
	} else if (!usb.stop)
		usb.files++;
}

static void usb_dir(int from, int to, const char *name, int depth)
{
	DIR *dir = fdopendir(from);
	struct dirent *e;
	if (!dir) {
		close(from);
		return usb_failed(name);
	}
	while (!usb.stop && (errno = 0, e = readdir(dir))) {
		struct stat st;
		if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..") || !strcmp(e->d_name, "System Volume Information") ||
		    !strcmp(e->d_name, "$RECYCLE.BIN") || !strcmp(e->d_name, "lost+found"))
			continue;
		if (fstatat(from, e->d_name, &st, AT_SYMLINK_NOFOLLOW) < 0) usb_failed(e->d_name);
		else if (S_ISREG(st.st_mode)) usb_file(from, to, e->d_name, &st);
		else if (S_ISDIR(st.st_mode) && st.st_dev == usb.dev && depth < 64) {
			int in = openat(from, e->d_name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC), out = -1;
			if (in < 0) usb_failed(e->d_name);
			else if (mkdirat(to, e->d_name, 0700) < 0 || (out = openat(to, e->d_name, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)) < 0) {
				close(in);
				usb_stop("A folder cannot be created on the NAS");
			} else {
				usb_dir(in, out, e->d_name, depth + 1);
				if (fchown(out, FILES_UID, FILES_UID) < 0 || fchmod(out, 02770) < 0) usb_stop("The NAS cannot store a folder");
				close(out);
			}
		} else
			usb.skipped++;
	}
	if (!usb.stop && errno) usb_failed(name);
	closedir(dir);
}

static bool make_target(char *path)
{
	// Folders on the way may exist, the last one must be new
	for (char *p = path + 1; (p = strchr(p, '/')); p++) {
		*p = 0;
		if (mkdir(path, 0700) == 0 && (chown(path, FILES_UID, FILES_UID) < 0 || chmod(path, 02770) < 0)) return false;
		*p = '/';
	}
	return mkdir(path, 0700) == 0 && chown(path, FILES_UID, FILES_UID) == 0 && chmod(path, 02770) == 0;
}

static int cmd_copy(const char *from, char *to, const char *status)
{
	struct statvfs a;
	struct stat st;
	usb.status = status;
	setlocale(LC_CTYPE, "C.UTF-8");
	umask(022); // the status file is for root alone to write; files and folders get their mode explicitly
	int in = open(from, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	if (in < 0 || fstat(in, &st) < 0 || fstatvfs(in, &a) < 0) usb_stop("The stick cannot be read");
	else if (!make_target(to) || (usb.out = open(to, O_RDONLY | O_DIRECTORY | O_CLOEXEC)) < 0) usb_stop("The new folder cannot be created");
	else {
		usb.dev = st.st_dev;
		usb.total = (unsigned long long)(a.f_blocks - a.f_bfree) * a.f_frsize; // only for the progress bar
		usb_dir(in, usb.out, "the whole stick", 0);
		// Only now is everything really on the disks
		if (syncfs(usb.out) < 0) usb_stop("The NAS cannot store the files");
	}
	if (usb.failed && !usb.stop) {
		size_t n = strlen(usb.error);
		if (usb.failed > 5) n += snprintf(usb.error + n, sizeof usb.error - n, " and %u more", usb.failed - 5);
		snprintf(usb.error + n, sizeof usb.error - n, ".");
	}
	usb_status(usb.stop ? "failed" : "done");
	fprintf(stderr, "usb: %u files, %llu bytes, %u not readable %s\n", usb.files, usb.bytes, usb.failed, usb.error);
	return usb.stop || usb.failed;
}

int main(int argc, char **argv)
{
	const char *c = argc > 1 ? argv[1] : "";
	if (argc == 3 && !strcmp(c, "id")) return cmd_id(argv[2]);
	if (argc == 3 && !strcmp(c, "sleep")) return cmd_sleep(argv[2]);
	if (argc == 2 && !strcmp(c, "smart")) return cmd_smart();
	if (argc == 7 && !strcmp(c, "partition")) return cmd_partition(argv + 2);
	if (argc == 4 && !strcmp(c, "verify")) return cmd_verify(argv[2], argv[3], false, NULL);
	if (argc == 4 && !strcmp(c, "header")) return cmd_verify(argv[2], argv[3], true, NULL);
	if (argc == 2 && !strcmp(c, "seal-key")) return cmd_seal_key();
	if (argc == 2 && !strcmp(c, "unseal")) return cmd_unseal();
	if (argc == 5 && !strcmp(c, "copy")) return cmd_copy(argv[2], argv[3], argv[4]);
	if (argc == 5 && !strcmp(c, "unpack")) return cmd_verify(argv[2], argv[3], false, argv[4]);
	if ((argc == 5 || argc == 6) && !strcmp(c, "part")) {
		static char line[64];
		snprintf(line, sizeof line, "FEATHERNAS-PART 1 %s", argv[3]);
		first_line = line;
		return cmd_verify(argv[2], argv[4], false, argc == 6 ? argv[5] : NULL);
	}
	fprintf(stderr, "usage: feather-tool id DISK | sleep DISK | smart | partition DISK S1 N1 S2 N2 | verify KEY FILE | header KEY FILE | unpack KEY FILE OUT | part KEY KIND FILE [OUT] | copy FROM TO STATUS\n");
	return 2;
}
