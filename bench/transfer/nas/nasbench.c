// SPDX-License-Identifier: GPL-2.0-or-later
/* nasbench - measure one layer of the NAS at a time, with the CPU time it takes.
 *
 *   nasbench read  PATH [-s MiB] [-b KiB] [-c]     sequential read (O_DIRECT, -c: through the page cache)
 *   nasbench write FILE [-s MiB] [-b KiB] [-c]     sequential write of a new file, removed afterwards
 *   nasbench serve [-p port]                       TCP source and sink for Test-Speed.ps1
 *   nasbench net ADDRESS [-p port] [-s MiB] [-r]      Linux client for serve, -r: receive
 *   nasbench cpu SECONDS                           only watch CPU, interrupts and packets
 *
 * write never overwrites anything: it refuses devices and files that exist.
 * MB/s means 1000000 bytes per second. Build: see build.sh.
 */
#define _GNU_SOURCE
#define _FILE_OFFSET_BITS 64
#define _TIME_BITS 64
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static void die(const char *what) { fprintf(stderr, "nasbench: %s: %s\n", what, strerror(errno)); exit(1); }

static double now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec / 1e9;
}

/* ---- what the machine did between two points ---- */
struct snap { double t; unsigned long long cpu[8], irq, ctxt, rxp, txp; };

static void snap(struct snap *s)
{
	char line[4096], name[64];
	unsigned long long v[16];
	FILE *f;

	memset(s, 0, sizeof *s);
	s->t = now();
	if ((f = fopen("/proc/stat", "r"))) {
		while (fgets(line, sizeof line, f)) {
			if (!strncmp(line, "cpu ", 4))
				sscanf(line + 4, "%llu %llu %llu %llu %llu %llu %llu %llu", s->cpu, s->cpu + 1,
				       s->cpu + 2, s->cpu + 3, s->cpu + 4, s->cpu + 5, s->cpu + 6, s->cpu + 7);
			else if (!strncmp(line, "intr ", 5)) sscanf(line + 5, "%llu", &s->irq);
			else if (!strncmp(line, "ctxt ", 5)) sscanf(line + 5, "%llu", &s->ctxt);
		}
		fclose(f);
	}
	if ((f = fopen("/proc/net/dev", "r"))) {
		while (fgets(line, sizeof line, f)) {
			char *c = strchr(line, ':');
			if (!c || sscanf(line, " %63[^:]", name) != 1 || !strcmp(name, "lo")) continue;
			if (sscanf(c + 1, "%llu %llu %llu %llu %llu %llu %llu %llu %llu %llu", v, v + 1, v + 2,
				   v + 3, v + 4, v + 5, v + 6, v + 7, v + 8, v + 9) == 10) { s->rxp += v[1]; s->txp += v[9]; }
		}
		fclose(f);
	}
}

static void report(char *out, size_t n, const char *what, double bytes, const struct snap *a, const struct snap *b)
{
	double d[8], sum = 0, t = b->t - a->t;
	for (int i = 0; i < 8; i++) sum += d[i] = b->cpu[i] - a->cpu[i];
	if (sum <= 0) sum = 1;
	int k = snprintf(out, n, "%-22s", what);
	if (bytes > 0) k += snprintf(out + k, n - k, " %7.1f MB/s", bytes / 1e6 / t);
	/* waiting for the disk is idle time, the CPU could do something else */
	snprintf(out + k, n - k, "  CPU idle %3.0f%% (user %.0f sys %.0f irq %.0f softirq %.0f)  %6.0f irq/s %6.0f switches/s %6.0f+%.0f packets/s  %.1f s\n",
		 100 * (d[3] + d[4]) / sum, 100 * (d[0] + d[1]) / sum, 100 * d[2] / sum, 100 * d[5] / sum, 100 * d[6] / sum,
		 (b->irq - a->irq) / t, (b->ctxt - a->ctxt) / t, (b->rxp - a->rxp) / t, (b->txp - a->txp) / t, t);
}

static void *buffer(size_t n)
{
	void *p;
	if (posix_memalign(&p, 4096, n)) die("memory");
	uint32_t x = 2463534242u;	/* not compressible, not constant */
	for (size_t i = 0; i < n / 4; i++) { x ^= x << 13; x ^= x >> 17; x ^= x << 5; ((uint32_t *)p)[i] = x; }
	return p;
}

static int do_read(const char *path, long long size, size_t bs, int cached)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC | (cached ? 0 : O_DIRECT));
	if (fd < 0) die(path);
	if (cached) posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
	char *buf = buffer(bs), line[400];
	long long done = 0;
	struct snap a, b;
	snap(&a);
	while (done < size) {
		ssize_t r = read(fd, buf, bs);
		if (r < 0) die(path);
		if (!r) break;
		done += r;
	}
	snap(&b);
	report(line, sizeof line, cached ? "read, page cache" : "read, direct", done, &a, &b);
	fputs(line, stdout);
	return 0;
}

static const char *cleanup;
static void on_signal(int s) { (void)s; if (cleanup) unlink(cleanup); _exit(130); }

static int do_write(const char *path, long long size, size_t bs, int cached)
{
	struct stat st;
	if (!stat(path, &st)) { fprintf(stderr, "nasbench: %s exists, not touching it\n", path); return 1; }
	int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | (cached ? 0 : O_DIRECT), 0600);
	if (fd < 0) die(path);
	cleanup = path;
	signal(SIGINT, on_signal); signal(SIGTERM, on_signal);
	char *buf = buffer(bs), line[400];
	long long done = 0;
	struct snap a, b, c;
	snap(&a);
	while (done < size) {
		ssize_t r = write(fd, buf, bs);
		if (r <= 0) { int e = errno; unlink(path); errno = e; die(path); }
		done += r;
	}
	snap(&b);
	if (fsync(fd)) { int e = errno; unlink(path); errno = e; die("fsync"); }
	snap(&c);
	unlink(path); cleanup = NULL;
	report(line, sizeof line, cached ? "write, page cache" : "write, direct", done, &a, &b); fputs(line, stdout);
	report(line, sizeof line, "  with fsync", done, &a, &c); fputs(line, stdout);
	return 0;
}

/* Request: "S bytes rate\n" (server sends) or "R bytes rate\n" (server receives),
 * rate in bytes per second, 0 = as fast as possible. A receiving client can set
 * its own pace, but only the sender can keep the first burst small. */
static void pace(double t0, long long done, long long rate)
{
	if (rate <= 0) return;
	double ahead = (double)done / rate - (now() - t0);
	if (ahead > 0.002) usleep(ahead * 1e6);
}

static long long pump(int fd, int sending, long long bytes, long long rate, char *buf, size_t bs)
{
	long long done = 0;
	double t0 = now();
	if (rate > 0 && bs > 65536) bs = 65536;
	while (done < bytes) {
		size_t n = bytes - done < (long long)bs ? (size_t)(bytes - done) : bs;
		ssize_t r = sending ? send(fd, buf, n, MSG_NOSIGNAL) : recv(fd, buf, n, 0);
		if (r <= 0) break;
		done += r;
		pace(t0, done, rate);
	}
	return done;
}

static _Noreturn void do_serve(const char *port)
{
	struct sockaddr_in6 sa = { .sin6_family = AF_INET6, .sin6_port = htons(atoi(port)) };
	int s = socket(AF_INET6, SOCK_STREAM | SOCK_CLOEXEC, 0), one = 1, zero = 0;
	if (s < 0) {	/* no IPv6 */
		struct sockaddr_in s4 = { .sin_family = AF_INET, .sin_port = htons(atoi(port)) };
		if ((s = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0)) < 0) die("socket");
		setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
		if (bind(s, (void *)&s4, sizeof s4)) die("bind");
	} else {
		setsockopt(s, IPPROTO_IPV6, IPV6_V6ONLY, &zero, sizeof zero);
		setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
		if (bind(s, (void *)&sa, sizeof sa)) die("bind");
	}
	if (listen(s, 4)) die("listen");
	char *buf = buffer(262144);
	printf("waiting on port %s, stop with Ctrl-C\n", port); fflush(stdout);
	for (;;) {
		char req[80] = "", line[400], dir = 0;
		long long bytes = 0, rate = 0, done;
		size_t k = 0;
		struct snap a, b;
		int c = accept(s, NULL, NULL);
		if (c < 0) continue;
		setsockopt(c, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
		struct timeval tv = { .tv_sec = 20 };
		setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv); setsockopt(c, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
		while (k < sizeof req - 1 && recv(c, req + k, 1, 0) == 1 && req[k] != '\n') k++;
		if (sscanf(req, "%c %lld %lld", &dir, &bytes, &rate) < 2 || (dir != 'S' && dir != 'R') || bytes < 0) { close(c); continue; }
		snap(&a);
		done = pump(c, dir == 'S', bytes, dir == 'S' ? rate : 0, buf, 262144);
		if (dir == 'S') { shutdown(c, SHUT_WR); recv(c, req, 1, 0); }	/* until the client has it all */
		snap(&b);
		report(line, sizeof line, dir == 'S' ? "NAS sends" : "NAS receives", done, &a, &b);
		fputs(line, stdout); fflush(stdout);
		if (dir == 'R') send(c, line, strlen(line), MSG_NOSIGNAL);
		close(c);
	}
}

static int do_net(const char *host, const char *port, long long size, int receive)
{
	struct sockaddr_in sa = { .sin_family = AF_INET, .sin_port = htons(atoi(port)) };
	char *buf = buffer(262144), line[400];
	struct snap a, b;
	if (inet_pton(AF_INET, host, &sa.sin_addr) != 1) { fprintf(stderr, "nasbench: %s is not an IPv4 address\n", host); return 1; }
	int s = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
	if (s < 0 || connect(s, (void *)&sa, sizeof sa)) die(host);
	int n = snprintf(line, sizeof line, "%c %lld 0\n", receive ? 'S' : 'R', size);
	if (send(s, line, n, 0) != n) die("send");
	snap(&a);
	long long done = pump(s, !receive, size, 0, buf, 262144);
	if (!receive) { ssize_t r = recv(s, line, sizeof line - 1, 0); line[r > 0 ? r : 0] = 0; printf("server: %s", line); }
	snap(&b);
	report(line, sizeof line, receive ? "client receives" : "client sends", done, &a, &b); fputs(line, stdout);
	return done != size;
}

int main(int argc, char **argv)
{
	long long size = 1024; long bs = 1024; int cached = 0, receive = 0, o;
	const char *port = "5201";
	if (argc < 2) goto usage;
	const char *mode = argv[1];
	while ((o = getopt(argc - 1, argv + 1, "s:b:p:cr")) != -1) switch (o) {
	case 's': size = atoll(optarg); break;
	case 'b': bs = atol(optarg); break;
	case 'p': port = optarg; break;
	case 'c': cached = 1; break;
	case 'r': receive = 1; break;
	default: goto usage;
	}
	const char *arg = argc > optind + 1 ? argv[optind + 1] : NULL;
	if (size <= 0 || bs < 4 || bs % 4 || bs > 65536) goto usage;
	size <<= 20;
	if (!strcmp(mode, "serve")) do_serve(port);
	if (!arg) goto usage;
	if (!strcmp(mode, "read")) return do_read(arg, size, bs * 1024, cached);
	if (!strcmp(mode, "write")) return do_write(arg, size, bs * 1024, cached);
	if (!strcmp(mode, "net")) return do_net(arg, port, size, receive);
	if (!strcmp(mode, "cpu")) {
		struct snap a, b; char line[400];
		snap(&a); sleep(atoi(arg) > 0 ? atoi(arg) : 1); snap(&b);
		report(line, sizeof line, "machine", 0, &a, &b); fputs(line, stdout);
		return 0;
	}
usage:
	fputs("nasbench read|write|serve|net|cpu, see the top of nasbench.c\n", stderr);
	return 2;
}
