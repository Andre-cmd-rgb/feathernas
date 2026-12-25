// SPDX-License-Identifier: GPL-2.0-or-later
// ask: one question over TLS, for the VPN of the torrents. Called by feather-ctl (web/feather-ctl/src/vpn/ask.rs).
//
//   ask NAME ROOTS
//     stdin    the question, up to its end. The answer goes back on the same socket
//     stdout   the connection to the server. feather-ctl has opened it, in the network where it belongs
//     NAME     must be in the server's certificate
//     ROOTS    PEM file with the only authorities that count
//   Exit: 0 = answered, 3 = that is not NAME (or our clock is wrong), 4 = the connection broke, 2 = wrong call
//
// Certificates and TLS are read by C code, and they come from strangers. So before the first byte of them is read, this program
// becomes a user of its own, and the kernel ends it as soon as it does more than read, write and compute.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/entropy.h>
#include <mbedtls/net_sockets.h>
#include <mbedtls/platform_util.h>
#include <mbedtls/ssl.h>
#include <mbedtls/x509_crt.h>
#include <psa/crypto.h>

#ifndef ASK_UID
#define ASK_UID 903 // user and group feather-vpn, see rootfs/users.txt
#endif
#define LINE 1 // the connection to the server

enum { ANSWERED = 0, CALL = 2, STRANGER = 3, BROKEN = 4 };

static unsigned char question[16384], roots[16384], buf[16384];
static int cut; // the connection itself has failed

static int fail(int code, const char *what, int r)
{
	fprintf(stderr, "ask: %s (-0x%04x)\n", what, (unsigned)-r);
	return code;
}

static int out(void *ctx, const unsigned char *p, size_t n)
{
	(void)ctx;
	ssize_t r = send(LINE, p, n, MSG_NOSIGNAL);
	if (r < 0) cut = 1;
	return r < 0 ? MBEDTLS_ERR_NET_SEND_FAILED : (int)r;
}

static int in(void *ctx, unsigned char *p, size_t n)
{
	(void)ctx;
	ssize_t r = recv(LINE, p, n, 0);
	if (r <= 0) cut = 1;
	return r < 0 ? MBEDTLS_ERR_NET_RECV_FAILED : (int)r;
}

// Reads up to the end, at most size - 1 bytes. -1 = too much, or nothing
static int slurp(int fd, unsigned char *p, int size)
{
	int n = 0;
	for (;;) {
		ssize_t r = read(fd, p + n, size - n);
		if (r < 0) return -1;
		if (!r) break;
		n += r;
		if (n >= size) return -1;
	}
	p[n] = 0;
	return n ? n : -1;
}

// For a new version of mbedTLS: built with -DNAME_THE_CALL, it says which call it was not allowed to make
#ifdef NAME_THE_CALL
#include <signal.h>
#define OTHERWISE SECCOMP_RET_TRAP
static void caught(int n, siginfo_t *i, void *c)
{
	(void)n, (void)c;
	char t[] = "ask: not allowed: system call 000\n";
	for (int p = 32, x = i->si_syscall; x; x /= 10) t[p--] = '0' + x % 10;
	if (write(2, t, sizeof t - 1)) _exit(9);
}
#else
#define OTHERWISE SECCOMP_RET_KILL_PROCESS
#endif

#define ALLOW(name) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_##name, 0, 1), BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)

static int give_up_rights(void)
{
	static struct sock_filter f[] = {
		BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
		ALLOW(read), ALLOW(write), ALLOW(writev), ALLOW(sendto), ALLOW(recvfrom), ALLOW(close), ALLOW(exit), ALLOW(exit_group),
		ALLOW(brk), ALLOW(munmap), ALLOW(mremap), ALLOW(madvise), ALLOW(getrandom), ALLOW(rt_sigprocmask),
		ALLOW(getpid), // mbedTLS looks whether it is a copy of itself, which must not use the same random numbers
#ifdef SYS_mmap2
		ALLOW(mmap2),
#else
		ALLOW(mmap),
#endif
#ifdef SYS_send
		ALLOW(send), ALLOW(recv),
#endif
		// The time, under all the names that it has had
#ifdef SYS_clock_gettime
		ALLOW(clock_gettime),
#endif
#ifdef SYS_clock_gettime32
		ALLOW(clock_gettime32),
#endif
#ifdef SYS_time
		ALLOW(time),
#endif
#ifdef SYS_clock_gettime64
		ALLOW(clock_gettime64),
#endif
#ifdef SYS_gettimeofday
		ALLOW(gettimeofday),
#endif
		BPF_STMT(BPF_RET | BPF_K, OTHERWISE),
	};
	static const struct sock_fprog all = { sizeof f / sizeof *f, f };
	static const struct { int what; rlim_t most; } limits[] = {
		{ RLIMIT_CORE, 0 }, { RLIMIT_FSIZE, 0 }, { RLIMIT_NPROC, 0 }, { RLIMIT_CPU, 120 }, { RLIMIT_AS, 32 << 20 },
	};
	for (unsigned i = 0; i < sizeof limits / sizeof *limits; i++) {
		struct rlimit l = { limits[i].most, limits[i].most };
		if (setrlimit(limits[i].what, &l)) return -1;
	}
	if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) return -1;
#ifdef NAME_THE_CALL
	struct sigaction a = { .sa_sigaction = caught, .sa_flags = SA_SIGINFO };
	sigaction(SIGSYS, &a, NULL);
#endif
	if (!getuid()) {
		if (setgroups(0, NULL) || setgid(ASK_UID) || setuid(ASK_UID) || !setuid(0)) return -1;
	}
	return prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &all, 0, 0);
}

int main(int argc, char **argv)
{
	mbedtls_ssl_context ssl;
	mbedtls_ssl_config conf;
	mbedtls_x509_crt ca;
	mbedtls_entropy_context entropy;
	mbedtls_ctr_drbg_context rng;
	struct timeval patience = { .tv_sec = 30 };
	int r, n, len;

	if (argc != 3) return CALL;
	// Some C libraries read a file about the time zone before the first date. Certificates have dates, and then it is too late for files
	setenv("TZ", "UTC0", 1);
	tzset();
	int fd = open(argv[2], O_RDONLY | O_CLOEXEC);
	if (fd < 0 || (n = slurp(fd, roots, sizeof roots)) < 0) return fail(CALL, argv[2], errno);
	close(fd);
	if (setsockopt(LINE, SOL_SOCKET, SO_RCVTIMEO, &patience, sizeof patience) || setsockopt(LINE, SOL_SOCKET, SO_SNDTIMEO, &patience, sizeof patience))
		return fail(CALL, "no connection", errno);

	mbedtls_ssl_init(&ssl);
	mbedtls_ssl_config_init(&conf);
	mbedtls_x509_crt_init(&ca);
	mbedtls_entropy_init(&entropy);
	mbedtls_ctr_drbg_init(&rng);
	if (psa_crypto_init() != PSA_SUCCESS || (r = mbedtls_ctr_drbg_seed(&rng, mbedtls_entropy_func, &entropy, NULL, 0)))
		return fail(CALL, "random", 0);
	// Our own file, so it may be read before the rights are gone. All of it has to be good
	if ((r = mbedtls_x509_crt_parse(&ca, roots, n + 1))) return fail(CALL, "authorities", r);
	if ((r = mbedtls_ssl_config_defaults(&conf, MBEDTLS_SSL_IS_CLIENT, MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT)))
		return fail(CALL, "settings", r);
	mbedtls_ssl_conf_min_tls_version(&conf, MBEDTLS_SSL_VERSION_TLS1_3);
	mbedtls_ssl_conf_authmode(&conf, MBEDTLS_SSL_VERIFY_REQUIRED);
	mbedtls_ssl_conf_ca_chain(&conf, &ca, NULL);
	mbedtls_ssl_conf_rng(&conf, mbedtls_ctr_drbg_random, &rng);
	if ((r = mbedtls_ssl_setup(&ssl, &conf)) || (r = mbedtls_ssl_set_hostname(&ssl, argv[1]))) return fail(CALL, "settings", r);
	mbedtls_ssl_set_bio(&ssl, NULL, out, in, NULL);

	if (give_up_rights()) return fail(CALL, "cannot give up my rights", errno);
	if ((len = slurp(0, question, sizeof question)) < 0) return fail(CALL, "no question", errno);

	while ((r = mbedtls_ssl_handshake(&ssl)))
		if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) return fail(cut ? BROKEN : STRANGER, "handshake", r);
	// The settings demand it already. Asked once more, because everything depends on it
	if (mbedtls_ssl_get_verify_result(&ssl)) return fail(STRANGER, "certificate", 0);

	for (n = 0; n < len; n += r)
		if ((r = mbedtls_ssl_write(&ssl, question + n, len - n)) <= 0) return fail(BROKEN, "write", r);
	mbedtls_platform_zeroize(question, sizeof question);

	for (;;) {
		r = mbedtls_ssl_read(&ssl, buf, sizeof buf);
		if (r == MBEDTLS_ERR_SSL_WANT_READ || r == MBEDTLS_ERR_SSL_RECEIVED_NEW_SESSION_TICKET) continue;
		// Whether the answer is complete says its own head, which feather-ctl reads
		if (!r || r == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY || r == MBEDTLS_ERR_SSL_CONN_EOF) return ANSWERED;
		if (r < 0) return fail(BROKEN, "read", r);
		for (n = 0; n < r; n += len)
			if ((len = write(0, buf + n, r - n)) <= 0) return BROKEN;
	}
}
