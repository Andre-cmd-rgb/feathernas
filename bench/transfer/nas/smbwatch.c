// SPDX-License-Identifier: GPL-2.0-or-later
/* smbwatch - why is a copy not faster? One line per interval while something copies.
 *
 *   smbwatch [-i MILLISECONDS] [-n LINES] [-d eth0]     default: 500 ms, until Ctrl+C
 *   smbwatch pause [on|off] [-d eth0]                   flow control: show it, or let the other side pause us
 *   smbwatch stats [-d eth0]                            packets that did not arrive or were not wanted, since the start
 *   smbwatch ring [PACKETS] [-d eth0]                   show or change the number of receive buffers (link goes down)
 *
 * in, out     MB/s on the network (1 MB = 1000000 bytes), disk: MB/s written + read by all sd* together
 * sys si idl  percent of the CPU: kernel, softirq, idle (waiting for a disk counts as idle)
 * dirty       MB in memory that still have to go to the disks
 * resent      segments sent again, "rto" timeouts, "tlp" probes at the end of a burst, "dsack" were not needed
 * drop        packets the network chip had no room for
 * xoff        pause frames that arrived (also counted while they are not obeyed)
 * tcp         of the busiest connection to port 445: round trip in ms, segments that may be on the way, KB on the
 *             way out, KB in the receive queue, KB that the client may still send
 * waiting     what the threads of ksmbd sleep in, idle ones left out
 *
 * pause and ring refuse to change anything while files are copied. With a kernel before dataplane/0021 (first version of
 * the flow control patches, or plain Linux), a change in that moment crashes the NAS.
 *
 * Needs root. Static program without libraries, see build.sh.
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <linux/ethtool.h>
#include <linux/if.h>
#include <linux/inet_diag.h>
#include <linux/netlink.h>
#include <linux/rtnetlink.h>
#include <linux/sock_diag.h>
#include <linux/sockios.h>
#include <linux/tcp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

typedef unsigned long long u64;
static const char *dev = "eth0";
static int ctl;

static double now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec / 1e9;
}

struct snap {
	double t;
	u64 cpu[8], rx, tx, dr, dw, dirty;
	u64 resent, rto, tlp, dsack, drop, xoff;
};

/* The driver counts bytes with 32 bits, so they start again at 0 every 4 GB */
static double since(u64 a, u64 b) { return b < a && a < 1ull << 32 ? b + (1ull << 32) - a : b - a; }

static int ethtool(void *cmd)
{
	struct ifreq r;
	memset(&r, 0, sizeof r);
	snprintf(r.ifr_name, sizeof r.ifr_name, "%s", dev);
	r.ifr_data = cmd;
	return ioctl(ctl, SIOCETHTOOL, &r);
}

/* "Name: a b c" and in the next line with that name the values */
static u64 snmp(const char *text, const char *group, const char *field)
{
	const char *names = strstr(text, group), *values = names ? strstr(names + 1, group) : NULL;
	size_t n = strlen(field);

	if (!values) return 0;
	while (names && *names && *names != '\n') {
		names = strchr(names, ' '); values = strchr(values, ' ');
		if (!names || !values) return 0;
		names++; values++;
		if (!strncmp(names, field, n) && (names[n] == ' ' || names[n] == '\n')) return strtoull(values, NULL, 10);
	}
	return 0;
}

static char *slurp(const char *path, char *buf, size_t size)
{
	FILE *f = fopen(path, "r");
	size_t n = f ? fread(buf, 1, size - 1, f) : 0;
	if (f) fclose(f);
	buf[n] = 0;
	return buf;
}

static void nic(struct snap *s)
{
	static struct ethtool_gstrings *names;
	static struct ethtool_stats *st;

	if (!names) {
		struct { struct ethtool_sset_info i; uint32_t n; } q = { .i = { .cmd = ETHTOOL_GSSET_INFO, .sset_mask = 1 << ETH_SS_STATS } };
		if (ethtool(&q) || !q.i.sset_mask || q.n > 1000) return;
		names = calloc(1, sizeof *names + q.n * ETH_GSTRING_LEN);
		st = calloc(1, sizeof *st + q.n * 8);
		if (!names || !st) exit(1);
		names->cmd = ETHTOOL_GSTRINGS; names->string_set = ETH_SS_STATS; names->len = q.n;
		if (ethtool(names)) names->len = 0;
	}
	st->cmd = ETHTOOL_GSTATS; st->n_stats = names->len;
	if (ethtool(st)) return;
	for (unsigned i = 0; i < names->len; i++) {
		const char *n = (char *)names->data + i * ETH_GSTRING_LEN;
		if (!strcmp(n, "good_fc_received")) s->xoff = st->data[i];
		if (!strcmp(n, "rx_discard") || !strcmp(n, "rx_overrun")) s->drop += st->data[i];
	}
}

static void snap(struct snap *s)
{
	static char buf[65536];
	char *p, *l;

	memset(s, 0, sizeof *s);
	s->t = now();
	sscanf(slurp("/proc/stat", buf, sizeof buf), "cpu %llu %llu %llu %llu %llu %llu %llu %llu", s->cpu, s->cpu + 1,
	       s->cpu + 2, s->cpu + 3, s->cpu + 4, s->cpu + 5, s->cpu + 6, s->cpu + 7);
	slurp("/proc/net/dev", buf, sizeof buf);
	for (l = buf; (p = strchr(l, ':')); l = strchr(p, '\n') ? strchr(p, '\n') + 1 : p + strlen(p)) {
		u64 v[9];
		while (*l == ' ' || *l == '\n') l++;
		if ((size_t)(p - l) == strlen(dev) && !strncmp(l, dev, p - l) &&
		    sscanf(p + 1, "%llu %llu %llu %llu %llu %llu %llu %llu %llu", v, v + 1, v + 2, v + 3, v + 4, v + 5, v + 6, v + 7, v + 8) == 9)
			s->rx = v[0], s->tx = v[8];
	}
	slurp("/proc/diskstats", buf, sizeof buf);
	for (l = strtok_r(buf, "\n", &p); l; l = strtok_r(NULL, "\n", &p)) {
		char name[32]; u64 r, w;
		if (sscanf(l, " %*u %*u %31s %*u %*u %llu %*u %*u %*u %llu", name, &r, &w) == 3 &&
		    ((name[0] == 's' && !name[3]) || (name[0] == 'v' && !name[3]))) s->dr += r * 512, s->dw += w * 512;
	}
	slurp("/proc/vmstat", buf, sizeof buf);
	for (const char **n = (const char *[]){ "nr_dirty ", "nr_writeback ", NULL }; *n; n++)
		if ((p = strstr(buf, *n))) s->dirty += strtoull(p + strlen(*n), NULL, 10) * sysconf(_SC_PAGESIZE);
	slurp("/proc/net/snmp", buf, sizeof buf);
	s->resent = snmp(buf, "Tcp:", "RetransSegs");
	slurp("/proc/net/netstat", buf, sizeof buf);
	s->rto = snmp(buf, "TcpExt:", "TCPTimeouts");
	s->tlp = snmp(buf, "TcpExt:", "TCPLossProbes");
	s->dsack = snmp(buf, "TcpExt:", "TCPDSACKRecv");
	nic(s);
}

/* The connection to port 445 that has moved the most data since the last call */
static void tcp(char *out, size_t size)
{
	static int nl = -1;
	static struct { uint32_t cookie[2]; u64 bytes; } old[64], cur[64];
	struct { struct nlmsghdr h; struct inet_diag_req_v2 r; } q = {
		.h = { .nlmsg_len = sizeof q, .nlmsg_type = SOCK_DIAG_BY_FAMILY, .nlmsg_flags = NLM_F_REQUEST | NLM_F_DUMP },
		.r = { .sdiag_protocol = IPPROTO_TCP, .idiag_ext = 1 << (INET_DIAG_INFO - 1), .idiag_states = 1 << 1 },
	};
	static char buf[32768] __attribute__((aligned(8)));
	u64 best = 0;
	int n = 0;

	*out = 0;
	if (nl < 0 && (nl = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_SOCK_DIAG)) < 0) return;
	memset(cur, 0, sizeof cur);
	for (int f = 0; f < 2; f++) {
		q.r.sdiag_family = f ? AF_INET6 : AF_INET;
		if (send(nl, &q, sizeof q, 0) < 0) return;
		for (int done = 0; !done;) {
			ssize_t len = recv(nl, buf, sizeof buf, 0);
			if (len <= 0) break;
			for (struct nlmsghdr *h = (void *)buf; NLMSG_OK(h, (size_t)len); h = NLMSG_NEXT(h, len)) {
				if (h->nlmsg_type == NLMSG_DONE || h->nlmsg_type == NLMSG_ERROR) { done = 1; break; }
				struct inet_diag_msg *m = NLMSG_DATA(h);
				if (ntohs(m->id.idiag_sport) != 445 || n == 64) continue;
				struct tcp_info i;
				memset(&i, 0, sizeof i);
				struct rtattr *a = (void *)(m + 1);
				for (int l = h->nlmsg_len - NLMSG_LENGTH(sizeof *m); RTA_OK(a, l); a = RTA_NEXT(a, l))
					if (a->rta_type == INET_DIAG_INFO) memcpy(&i, RTA_DATA(a), (size_t)RTA_PAYLOAD(a) < sizeof i ? (size_t)RTA_PAYLOAD(a) : sizeof i);
				u64 b = i.tcpi_bytes_acked + i.tcpi_bytes_received, before = 0;
				for (int k = 0; k < 64; k++) if (!memcmp(old[k].cookie, m->id.idiag_cookie, 8)) before = old[k].bytes;
				memcpy(cur[n].cookie, m->id.idiag_cookie, 8); cur[n++].bytes = b;
				if (b - before < best) continue;
				best = b - before;
				snprintf(out, size, "rtt %.1f cwnd %u out %u inq %u win %u", i.tcpi_rtt / 1e3, i.tcpi_snd_cwnd,
					 i.tcpi_unacked * i.tcpi_snd_mss / 1024, m->idiag_rqueue / 1024, i.tcpi_rcv_wnd / 1024);
			}
		}
	}
	memcpy(old, cur, sizeof old);
}

/* What the threads of ksmbd wait for */
static void waiting(char *out, size_t size)
{
	struct { char fn[48]; int n; } w[16];
	int cnt = 0;
	struct dirent *e;
	DIR *d = opendir("/proc");

	*out = 0;
	while (d && (e = readdir(d))) {
		char path[300], comm[200], fn[128];
		if (!isdigit((unsigned char)*e->d_name)) continue;
		snprintf(path, sizeof path, "/proc/%s/comm", e->d_name); slurp(path, comm, sizeof comm);
		if (!strstr(comm, "ksmbd") || strstr(comm, "mountd")) continue;
		snprintf(path, sizeof path, "/proc/%s/wchan", e->d_name); slurp(path, fn, 48);
		if (!strcmp(fn, "0")) strcpy(fn, "running");
		if (!*fn || !strcmp(fn, "worker_thread") || !strcmp(fn, "rescuer_thread") || !strcmp(fn, "inet_csk_accept")) continue;
		int k = 0;
		while (k < cnt && strcmp(w[k].fn, fn)) k++;
		if (k == 16) continue;
		if (k == cnt) { snprintf(w[k].fn, sizeof w[k].fn, "%s", fn); w[k].n = 0; cnt++; }
		w[k].n++;
	}
	if (d) closedir(d);
	for (int k = 0, len = 0; k < cnt && len < (int)size - 60; k++) len += snprintf(out + len, size - len, "%s*%d ", w[k].fn, w[k].n);
}

static u64 number(const char *name)
{
	char path[200], buf[64];
	snprintf(path, sizeof path, "/sys/class/net/%s/statistics/%s", dev, name);
	return strtoull(slurp(path, buf, sizeof buf), NULL, 10);
}

/* Which of the lost packets cost speed? */
static int stats(void)
{
	static char buf[65536];
	static const char *const chip[] = { "rx_discard", "rx_overrun", "bad_frames_received", "bad_crc_event", "mac_receive_error",
		"oversize_received", "undersize_received", "fragments_received", "internal_mac_transmit_err", "good_fc_received", "bad_fc_received" };
	static const char *const tcp[] = { "TCPRcvQDrop", "TCPBacklogDrop", "TCPOFODrop", "PruneCalled", "RcvPruned", "TCPRcvCollapsed", "TCPZeroWindowDrop" };
	u64 err = number("rx_errors"), all = number("rx_dropped");

	printf("%llu packets received\n", number("rx_packets"));
	printf("%llu damaged, or cut off because the chip had no time (rx_errors). These cost speed\n", err);
	/* The driver counts a damaged packet in both */
	printf("%llu of a protocol that nobody here listens to (rx_dropped without them). These cost nothing\n", all > err ? all - err : 0);
	struct ethtool_sset_info *i = calloc(1, sizeof *i + 4);
	if (!i) return 1;
	i->cmd = ETHTOOL_GSSET_INFO; i->sset_mask = 1 << ETH_SS_STATS;
	if (!ethtool(i) && i->sset_mask) {
		unsigned n = i->data[0];
		struct ethtool_gstrings *s = calloc(1, sizeof *s + n * ETH_GSTRING_LEN);
		struct ethtool_stats *v = calloc(1, sizeof *v + n * 8);
		if (!s || !v) return 1;
		s->cmd = ETHTOOL_GSTRINGS; s->string_set = ETH_SS_STATS; s->len = n; v->cmd = ETHTOOL_GSTATS; v->n_stats = n;
		if (!ethtool(s) && !ethtool(v))
			for (unsigned k = 0; k < n; k++)
				for (unsigned c = 0; c < sizeof chip / sizeof *chip; c++)
					if (!strcmp((char *)s->data + k * ETH_GSTRING_LEN, chip[c]) && v->data[k])
						printf("  chip: %s %llu\n", chip[c], (u64)v->data[k]);
	}
	slurp("/proc/net/netstat", buf, sizeof buf);
	for (unsigned c = 0; c < sizeof tcp / sizeof *tcp; c++)
		if (snmp(buf, "TcpExt:", tcp[c])) printf("  TCP threw away or squeezed: %s %llu\n", tcp[c], snmp(buf, "TcpExt:", tcp[c]));
	return 0;
}

/* Wait for the link after a change that takes it down */
static void link_back(void)
{
	puts("the link goes down for some seconds now");
	for (int i = 0; i < 20; i++) {
		struct ethtool_value v = { .cmd = ETHTOOL_GLINK };
		sleep(1);
		if (!ethtool(&v) && v.data && i > 1) break;
	}
}

/* More than 100 KB/s, in one second? */
static int busy(void)
{
	struct snap a, b;

	snap(&a); sleep(1); snap(&b);
	double s = (since(a.rx, b.rx) + since(a.tx, b.tx)) / (b.t - a.t) / 1e3;
	if (s <= 100) return 0;
	fprintf(stderr, "%.0f KB/s are going over the network. Not while something is copied, try again later\n", s);
	return 1;
}

static int ring(const char *set)
{
	struct ethtool_ringparam r = { .cmd = ETHTOOL_GRINGPARAM };

	if (ethtool(&r)) { perror(dev); return 1; }
	if (set) {
		if (busy()) return 3;
		r.cmd = ETHTOOL_SRINGPARAM; r.rx_pending = atoi(set);
		if (r.rx_pending < 64 || r.rx_pending > r.rx_max_pending) { fprintf(stderr, "64 to %u\n", r.rx_max_pending); return 2; }
		if (ethtool(&r)) { perror("cannot change it"); return 1; }
		link_back();
		r.cmd = ETHTOOL_GRINGPARAM; ethtool(&r);
	}
	printf("%s: %u receive buffers (up to %u), %u for sending\n", dev, r.rx_pending, r.rx_max_pending, r.tx_pending);
	return 0;
}

static int flow(const char *set)
{
	struct ethtool_pauseparam p = { .cmd = ETHTOOL_GPAUSEPARAM };
	struct { struct ethtool_link_settings s; uint32_t m[3 * 127]; } l;
	struct snap s;

	if (ethtool(&p)) { perror(dev); return 1; }
	if (set) {
		if (busy()) return 3;
		p.cmd = ETHTOOL_SPAUSEPARAM; p.autoneg = 1; p.tx_pause = 0; p.rx_pause = !strcmp(set, "on");
		if (ethtool(&p)) { perror("cannot change it"); return 1; }
		link_back();
	}
	memset(&l, 0, sizeof l); l.s.cmd = ETHTOOL_GLINKSETTINGS;
	if (!ethtool(&l) && l.s.link_mode_masks_nwords < 0) {
		int n = l.s.link_mode_masks_nwords = -l.s.link_mode_masks_nwords;
		l.s.cmd = ETHTOOL_GLINKSETTINGS;
		if (!ethtool(&l))
			printf("%s: %u Mb/s, the other side can%s pause us\n", dev, l.s.speed,
			       (l.m[2 * n] >> ETHTOOL_LINK_MODE_Pause_BIT) & 1 || (l.m[2 * n] >> ETHTOOL_LINK_MODE_Asym_Pause_BIT) & 1 ? "" : "not");
	}
	memset(&s, 0, sizeof s); nic(&s);
	printf("obeying pause frames: %s. Received so far: %llu\n", p.rx_pause ? "on" : "off", s.xoff);
	return 0;
}

int main(int argc, char **argv)
{
	int ms = 500, lines = -1, o;
	struct snap a, b;
	char t[256], w[512];

	ctl = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	while ((o = getopt(argc, argv, "i:n:d:")) != -1) switch (o) {
	case 'i': ms = atoi(optarg); break;
	case 'n': lines = atoi(optarg); break;
	case 'd': dev = optarg; break;
	default: fputs("see the top of smbwatch.c\n", stderr); return 2;
	}
	if (optind < argc && !strcmp(argv[optind], "pause")) return flow(argv[optind + 1]);
	if (optind < argc && !strcmp(argv[optind], "stats")) return stats();
	if (optind < argc && !strcmp(argv[optind], "ring")) return ring(argv[optind + 1]);
	if (ms < 100) ms = 100;
	tcp(t, sizeof t); snap(&a);
	for (int n = 0; lines < 0 || n < lines; n++) {
		if (n % 20 == 0) puts("    in   out |  disk w+r | sys  si idl | dirty | resent rto tlp dsack drop xoff | tcp / waiting");
		usleep(ms * 1000);
		waiting(w, sizeof w); snap(&b); tcp(t, sizeof t);
		double s = b.t - a.t, sum = 0, c[8];
		for (int i = 0; i < 8; i++) sum += c[i] = b.cpu[i] - a.cpu[i];
		if (sum <= 0) sum = 1;
		printf("%6.1f %5.1f | %5.1f+%-4.1f | %3.0f %3.0f %3.0f | %5.0f | %6llu %3llu %3llu %5llu %4llu %4llu | %s | %s\n",
		       since(a.rx, b.rx) / s / 1e6, since(a.tx, b.tx) / s / 1e6, (b.dw - a.dw) / s / 1e6, (b.dr - a.dr) / s / 1e6,
		       100 * (c[0] + c[1] + c[2] + c[5]) / sum, 100 * c[6] / sum, 100 * (c[3] + c[4]) / sum, b.dirty / 1e6,
		       b.resent - a.resent, b.rto - a.rto, b.tlp - a.tlp, b.dsack - a.dsack, b.drop - a.drop, b.xoff - a.xoff, t, w);
		fflush(stdout);
		a = b;
	}
	return 0;
}
