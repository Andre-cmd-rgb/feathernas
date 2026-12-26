// SPDX-License-Identifier: GPL-2.0-or-later
/* Goes into QEMU with LD_PRELOAD, for tests that mostly wait. While the processor of the emulated NAS has nothing to do, its clock runs faster, as
 * many times as the test says. While it computes, the clock runs as always: in each of its seconds the NAS gets as much done as without this.
 *
 * QEMU makes every timer of the machine from CLOCK_MONOTONIC, and its processor sleeps in pthread_cond_wait(). So this is all that has to change.
 * $FEATHER_CLOCK_FILE has two numbers of 64 bits: how many times, written by the test, and how many nanoseconds the clock is ahead by now. With the
 * second one a test measures in the time of the NAS, see Nas.now() in emu.py */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define SECOND 1000000000ull

static struct { _Atomic uint64_t times, ahead; } *file;
static int (*gettime)(clockid_t, struct timespec *);
static int (*cond_wait)(pthread_cond_t *, pthread_mutex_t *);
static int (*cond_timedwait)(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
static int (*pollts)(struct pollfd *, nfds_t, const struct timespec *, const sigset_t *);
static atomic_flag lock = ATOMIC_FLAG_INIT;
static uint64_t last, ahead, times = 1;
static int idle;

enum { SAME = -1, WORKS, SLEEPS };

static void *real(const char *name)
{
	/* Of the conditions there is a version from before 2003 as well, which dlsym() may give out */
	void *f = dlvsym(RTLD_NEXT, name, "GLIBC_2.3.2");

	f = f ? f : dlsym(RTLD_NEXT, name);
	if (!f)
		abort();
	return f;
}

/* The clock of the NAS now. From now on its processor works or sleeps */
static uint64_t now(int state)
{
	struct timespec t;
	uint64_t n;

	while (atomic_flag_test_and_set_explicit(&lock, memory_order_acquire))
		;
	gettime(CLOCK_MONOTONIC, &t);
	n = t.tv_sec * SECOND + t.tv_nsec;
	if (n > last) {
		ahead += (n - last) * (times - 1);
		last = n;
	}
	if (state != SAME)
		idle = state;
	n = atomic_load(&file->times);
	times = idle && n > 1 ? n : 1;
	atomic_store(&file->ahead, ahead);
	n = last + ahead;
	atomic_flag_clear_explicit(&lock, memory_order_release);
	return n;
}

__attribute__((constructor)) static void begin(void)
{
	const char *name = getenv("FEATHER_CLOCK_FILE");
	struct timespec t;
	int fd = name ? open(name, O_RDWR | O_CLOEXEC) : -1;
	void *p = fd < 0 ? MAP_FAILED : mmap(NULL, 16, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);

	gettime = real("clock_gettime");
	cond_wait = real("pthread_cond_wait");
	cond_timedwait = real("pthread_cond_timedwait");
	pollts = real("ppoll");
	unsetenv("LD_PRELOAD");
	if (p == MAP_FAILED)
		abort();
	gettime(CLOCK_MONOTONIC, &t);
	last = t.tv_sec * SECOND + t.tv_nsec;
	file = p;
}

int clock_gettime(clockid_t clock, struct timespec *t)
{
	uint64_t n;

	if (!file) /* other libraries begin before this one */
		return syscall(SYS_clock_gettime, clock, t);
	if (clock != CLOCK_MONOTONIC)
		return gettime(clock, t);
	n = now(SAME);
	t->tv_sec = n / SECOND;
	t->tv_nsec = n % SECOND;
	return 0;
}

int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m)
{
	static __thread char name[16];
	int r;

	if (!file)
		return real("pthread_cond_wait") ? ((int (*)(pthread_cond_t *, pthread_mutex_t *))real("pthread_cond_wait"))(c, m) : 0;
	if (!name[0])
		prctl(PR_GET_NAME, name);
	if (!strstr(name, "CPU")) /* "CPU 0/TCG", with debug-threads=on */
		return cond_wait(c, m);
	now(SLEEPS);
	r = cond_wait(c, m);
	now(WORKS);
	return r;
}

/* The kernel wakes us by its own clock. A time of day is no time of this clock */
int pthread_cond_timedwait(pthread_cond_t *c, pthread_mutex_t *m, const struct timespec *until)
{
	struct timespec t = *until;
	uint64_t n = t.tv_sec * SECOND + t.tv_nsec, before;

	if (file && t.tv_sec < 1000000000) {
		before = atomic_load(&file->ahead);
		n = n > before ? n - before : 0;
		t.tv_sec = n / SECOND;
		t.tv_nsec = n % SECOND;
	}
	return (file ? cond_timedwait : (int (*)(pthread_cond_t *, pthread_mutex_t *, const struct timespec *))real("pthread_cond_timedwait"))(c, m, &t);
}

/* The next timer of the NAS may be due that much earlier. If it is not, QEMU looks again how long that is, and waits once more */
int ppoll(struct pollfd *fds, nfds_t n, const struct timespec *wait, const sigset_t *mask)
{
	struct timespec t;
	uint64_t many = file ? atomic_load(&file->times) : 1, w;

	if (wait && many > 1) {
		w = (wait->tv_sec * SECOND + wait->tv_nsec) / many;
		t.tv_sec = w / SECOND;
		t.tv_nsec = w % SECOND;
		wait = &t;
	}
	return (file ? pollts : (int (*)(struct pollfd *, nfds_t, const struct timespec *, const sigset_t *))real("ppoll"))(fds, n, wait, mask);
}

/* The same, as Debian's compiler flags call it */
int __ppoll_chk(struct pollfd *fds, nfds_t n, const struct timespec *wait, const sigset_t *mask, size_t size)
{
	(void)size;
	return ppoll(fds, n, wait, mask);
}
