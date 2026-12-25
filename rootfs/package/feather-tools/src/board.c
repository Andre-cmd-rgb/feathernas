// SPDX-License-Identifier: GPL-2.0-or-later
// feather-board: fan, status light, buttons, buzzer, disk sleep and watchdog for the QNAP TS-219P+.
//
// A small controller (PIC) on the second serial port runs the fan, the lights, the buzzer and the
// power button. The command bytes come from qcontrol's qnap-pic.h (Martin Michlmayr, Ian Campbell).
//
//   feather-board run             the daemon
//   feather-board pic NAME...     send commands and exit (used at start and as fail-safe)
//
// Safe failure: the PIC keeps the last fan speed it was told. /init sets "high" before anything
// else, the supervisor sets "high" again whenever this daemon stops for any reason, and the daemon
// itself chooses "high" when it has no temperature to go by.
//
// It also feeds the chip's watchdog, but only while new programs can still be started. A box that
// is stuck therefore resets itself.
//
// THE RULE FOR THIS FILE: the loop in run() never waits for a disk. It reads only files in RAM (/run, /etc) and
// files in /sys that the kernel answers at once. A disk that does not answer can hold up whoever asks it for minutes,
// also whoever reads /proc/mdstat or /sys/block/*/queue/*, because the kernel holds a lock meanwhile. Then nobody
// would feed the watchdog, and one dying disk of a mirror would reset the whole NAS. So everything that talks to
// a disk is a program of its own, and nobody waits for it.

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/watchdog.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#define RUN_DIR "/run/feather"
#define TICK 5                 // seconds between checks
#define REPEAT 60              // re-send fan and light state this often
#define PIC_TEMP_MAX_AGE 900   // the PIC's temperature is stale after this
#define SMART_EVERY 1800
#define RECENT_IO 600          // a disk used this recently is certainly awake
#define DISKS_SETTLED 45       // no disk is expected any more after this
#define BOOT_GRACE 600         // not healthy after this long: show a fault
#define WATCHDOG_TIMEOUT 20    // the chip can do 21 s at most
#define CANARY_EVERY 60        // try to start a program this often...
#define CANARY_PATIENCE 300    // ...and let the box reset when that failed for so long
#define MAX_DISKS 8
#define MAX_INPUTS 8

static const struct { const char *name; unsigned char code; } commands[] = {
	{ "fan-stop", 0x30 }, { "fan-silence", 0x31 }, { "fan-low", 0x32 },
	{ "fan-medium", 0x33 }, { "fan-high", 0x34 }, { "fan-full", 0x35 },
	{ "switch-off", 0x41 }, // the whole NAS and at once, like the kernel at the end of "poweroff". "power-off" is only the lamp
	{ "autopower-on", 0x48 }, { "autopower-off", 0x49 },
	{ "power-off", 0x4b }, { "power-2hz", 0x4c }, { "power-on", 0x4d }, { "power-1hz", 0x4e },
	{ "beep-short", 0x50 }, { "beep-long", 0x51 },
	{ "status-red-2hz", 0x54 }, { "status-green-2hz", 0x55 }, { "status-green", 0x56 },
	{ "status-red", 0x57 }, { "status-both-2hz", 0x58 }, { "status-off", 0x59 },
	{ "status-green-1hz", 0x5a }, { "status-red-1hz", 0x5b }, { "status-both-1hz", 0x5c },
	{ "usb-on", 0x60 }, { "usb-8hz", 0x61 }, { "usb-off", 0x62 },
	{ "watchdog-off", 0x67 },
	{ "wol-on", 0xf2 }, { "wol-off", 0xf3 }, { "eup-off", 0xf4 }, { "eup-on", 0xf5 },
};

enum { PIC_POWER_BUTTON = 0x40, PIC_FAN1_ERROR = 0x73, PIC_FAN1_NORMAL = 0x74 };

enum fan { SILENCE, LOW, MEDIUM, HIGH, FULL };
static const char *const fan_names[] = { "silence", "low", "medium", "high", "full" };

// Going up a level at up[], back down below down[]
struct curve { int up[4], down[4]; };
static const struct curve curve_board = { { 35, 40, 50, 65 }, { 32, 35, 45, 55 } }; // qcontrol's
static const struct curve curve_cpu = { { 60, 68, 76, 85 }, { 55, 63, 71, 80 } };
static const struct curve curve_disk = { { 40, 44, 48, 53 }, { 37, 41, 45, 50 } };

struct disk {
	char name[32];
	unsigned long long ios;
	time_t changed;
	bool seen, asleep, tried; // tried: was told to sleep and has not been used since
	pid_t sleeper;            // the program that tells it
};

static struct { char port[64]; int spindown_min; bool beep; } conf = { "", 20, true };
static int pic = -1, watchdog = -1;
static volatile sig_atomic_t stop;
static int temp_board = -1, temp_cpu = -1, temp_disk = -1, fan_errors;
static time_t temp_board_at, canary_ok;
static pid_t canary, smart;
static struct disk disks[MAX_DISKS];

static void say(const char *fmt, ...)
{
	char line[256]; // one write per message, or the kernel log splits it
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(line, sizeof line - 1, fmt, ap);
	va_end(ap);
	strcat(line, "\n");
	if (write(2, line, strlen(line)) < 0) return;
}

static time_t now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_BOOTTIME, &t);
	return t.tv_sec;
}

static ssize_t read_file(const char *path, char *buf, size_t size)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	ssize_t n = -1, r;
	if (fd >= 0) {
		for (n = 0; (size_t)n < size - 1 && (r = read(fd, buf + n, size - 1 - n)) > 0; n += r)
			;
		close(fd);
	}
	buf[n > 0 ? n : 0] = 0;
	return n;
}

static bool exists(const char *path) { return access(path, F_OK) == 0; }

static bool later(struct timespec a, struct timespec b)
{
	return a.tv_sec > b.tv_sec || (a.tv_sec == b.tv_sec && a.tv_nsec > b.tv_nsec);
}

// Is there an alert, and when was the newest one written? Whoever writes one changes the file only when the words are new
static bool look_at_alerts(struct timespec *newest)
{
	DIR *dir = opendir(RUN_DIR "/alerts");
	struct dirent *e;
	struct stat st;
	bool any = false;
	while (dir && (e = readdir(dir))) {
		if (e->d_name[0] == '.' || fstatat(dirfd(dir), e->d_name, &st, 0)) continue;
		any = true;
		if (later(st.st_mtim, *newest)) *newest = st.st_mtim;
	}
	if (dir) closedir(dir);
	return any;
}

static void load_config(void)
{
	char line[256], *v;
	FILE *f = fopen("/etc/feather/board.conf", "re");
	while (f && fgets(line, sizeof line, f)) {
		line[strcspn(line, "#\r\n")] = 0;
		if (!(v = strchr(line, '=')))
			continue;
		*v++ = 0;
		if (!strcmp(line, "spindown_minutes")) conf.spindown_min = atoi(v);
		else if (!strcmp(line, "beep")) conf.beep = strcmp(v, "no") != 0;
	}
	if (f) fclose(f);
	// The emulator has the controller on another port and says so on the kernel command line
	char cmdline[2048];
	if (read_file("/proc/cmdline", cmdline, sizeof cmdline) > 0 && (v = strstr(cmdline, "feather.pic=")))
		snprintf(conf.port, sizeof conf.port, "%.*s", (int)strcspn(v + 12, " \n"), v + 12);
	if (!conf.port[0])
		strcpy(conf.port, "/dev/ttyS1");
}

static int open_pic(void)
{
	struct termios t = { .c_iflag = IGNBRK, .c_cflag = CS8 | CLOCAL | CREAD };
	t.c_cc[VMIN] = 1;
	cfsetispeed(&t, B19200);
	cfsetospeed(&t, B19200);
	pic = open(conf.port, O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
	if (pic < 0 || tcsetattr(pic, TCSANOW, &t) < 0) {
		say("cannot use %s: %s", conf.port, strerror(errno));
		return -1;
	}
	return 0;
}

static bool send_pic(const char *name)
{
	for (size_t i = 0; i < sizeof commands / sizeof *commands; i++)
		if (!strcmp(commands[i].name, name)) {
			if (write(pic, &commands[i].code, 1) == 1)
				return true;
			say("write to %s failed: %s", conf.port, strerror(errno));
			return false;
		}
	say("unknown command %s", name);
	return false;
}

static void beep(const char *name) { if (conf.beep) send_pic(name); }

static pid_t spawn(const char *const argv[])
{
	pid_t p = fork();
	if (p == 0) {
		execv(argv[0], (char *const *)argv);
		_exit(127);
	}
	if (p < 0) say("fork: %s", strerror(errno));
	return p > 0 ? p : 0;
}

// Tells the scripts what changed: "disks" (one came or went), "usb" (a stick has come) or "link" (cable plugged in)
static void event(const char *what)
{
	spawn((const char *const[]){ "/usr/lib/feather/event", what, NULL });
}

// --- Watchdog ---

static void open_watchdog(void)
{
	int t = WATCHDOG_TIMEOUT;
	watchdog = open("/dev/watchdog0", O_WRONLY | O_CLOEXEC);
	if (watchdog < 0 || ioctl(watchdog, WDIOC_SETTIMEOUT, &t) < 0) say("watchdog: %s", strerror(errno));
	canary_ok = now();
}

static void feed_watchdog(void)
{
	static time_t next;
	if (now() >= next) {
		next = now() + CANARY_EVERY;
		if (!canary) canary = spawn((const char *const[]){ "/bin/true", NULL });
	}
	if (watchdog < 0) return;
	if (now() - canary_ok < CANARY_PATIENCE) ioctl(watchdog, WDIOC_KEEPALIVE, 0);
	else say("no program can be started any more, waiting for the reset");
}

static void collect_children(void)
{
	int status;
	for (pid_t p; (p = waitpid(-1, &status, WNOHANG)) > 0;)
		if (p == canary) {
			canary = 0;
			if (status == 0) canary_ok = now();
		} else if (p == smart)
			smart = 0;
		else
			for (int i = 0; i < MAX_DISKS; i++)
				if (p == disks[i].sleeper) {
					disks[i].sleeper = 0;
					disks[i].asleep = status == 0;
					if (disks[i].asleep) say("%s idle for %d minutes, put to sleep", disks[i].name, conf.spindown_min);
				}
}

// --- Messages from the controller ---

static void pic_message(unsigned char c)
{
	static bool powering_off;
	int t = c >= 0x80 && c <= 0xc6 ? c - 0x80 : c == 0x38 ? 75 : c == 0x39 ? 80 : -1;
	if (t >= 0) {
		temp_board = t;
		temp_board_at = now();
	} else if (c == PIC_POWER_BUTTON) {
		if (powering_off) return;
		powering_off = true;
		say("power button pressed, shutting down");
		beep("beep-short");
		spawn((const char *const[]){ "/sbin/poweroff", NULL });
	} else if (c == PIC_FAN1_ERROR) {
		// Single reports are known to be false alarms
		if (++fan_errors == 3) {
			say("the fan is not turning");
			beep("beep-long");
		}
	} else if (c == PIC_FAN1_NORMAL) {
		if (fan_errors >= 3) say("the fan is turning again");
		fan_errors = 0;
	}
}

// --- Buttons on the case ---
// copy: proves that a person is here (first setup), later copies the USB sticks. reset: does nothing.
// A script of the owner replaces either

static int open_inputs(struct pollfd *fds, int max)
{
	int n = 0;
	for (int i = 0; i < 16 && n < max; i++) {
		char path[32];
		unsigned char keys[KEY_MAX / 8 + 1] = { 0 };
		snprintf(path, sizeof path, "/dev/input/event%d", i);
		int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
		if (fd < 0) continue;
		ioctl(fd, EVIOCGBIT(EV_KEY, sizeof keys), keys);
		if ((keys[KEY_COPY / 8] >> KEY_COPY % 8 & 1) || (keys[KEY_RESTART / 8] >> KEY_RESTART % 8 & 1))
			fds[n++] = (struct pollfd){ .fd = fd, .events = POLLIN };
		else
			close(fd);
	}
	return n;
}

static void read_input(struct pollfd *p)
{
	struct input_event e;
	ssize_t r;
	while ((r = read(p->fd, &e, sizeof e)) == sizeof e) {
		const char *name = e.code == KEY_COPY ? "copy" : e.code == KEY_RESTART ? "reset" : NULL;
		if (e.type != EV_KEY || e.value != 1 || !name) continue;
		char path[64];
		snprintf(path, sizeof path, "/etc/feather/buttons/%s", name);
		if (access(path, X_OK) && e.code == KEY_COPY) strcpy(path, "/usr/lib/feather/button-copy");
		bool run = access(path, X_OK) == 0;
		if (run) beep("beep-short"); // noticed
		say("%s button pressed%s", name, run ? "" : ", nothing to do");
		if (run) spawn((const char *const[]){ path, NULL });
	}
	if (r < 0 && errno != EAGAIN && errno != EINTR) {
		close(p->fd);
		p->fd = -1;
	}
}

// --- Fan ---

static int step(const struct curve *c, int level, int temp)
{
	while (level < FULL && temp > c->up[level]) level++;
	while (level > SILENCE && temp < c->down[level - 1]) level--;
	return level;
}

static void read_temps(void)
{
	char buf[64];
	struct stat st;
	if (temp_board >= 0 && now() - temp_board_at > PIC_TEMP_MAX_AGE) {
		say("no temperature from the controller for %d minutes", PIC_TEMP_MAX_AGE / 60);
		temp_board = -1;
	}
	temp_cpu = read_file("/sys/class/thermal/thermal_zone0/temp", buf, sizeof buf) > 0 ? atoi(buf) / 1000 : -1;
	if (temp_cpu <= 0 || temp_cpu > 150) temp_cpu = -1;
	// Written by "feather-tool smart": the hottest disk. An old value says nothing about now
	temp_disk = -1;
	if (stat(RUN_DIR "/disk-temp", &st) == 0 && time(NULL) - st.st_mtime < 2 * SMART_EVERY &&
	    read_file(RUN_DIR "/disk-temp", buf, sizeof buf) > 0)
		temp_disk = atoi(buf);
}

static int choose_fan(void)
{
	static int board = SILENCE, cpu = SILENCE, disk = SILENCE;
	int level = SILENCE;
	if (temp_board >= 0) level = board = step(&curve_board, board, temp_board);
	if (temp_cpu >= 0 && (cpu = step(&curve_cpu, cpu, temp_cpu)) > level) level = cpu;
	if (temp_disk > 0 && (disk = step(&curve_disk, disk, temp_disk)) > level) level = disk;
	if (temp_board < 0 && temp_cpu < 0) level = level > HIGH ? level : HIGH; // blind: play safe
	else if (temp_board < 0 && level < MEDIUM) level = MEDIUM;
	if (fan_errors >= 3) level = FULL; // a stuck fan may restart with full power
	return level;
}

// --- Status light ---

static const char *choose_light(void)
{
	static bool was_degraded, was_healthy, was_waiting;
	static struct timespec old_alert;
	struct timespec newest = {0};
	bool alerts = look_at_alerts(&newest);
	if (later(newest, old_alert)) beep("beep-long"); // once for each new one
	old_alert = newest;
	bool degraded = false, rebuilding = false;
	DIR *dir = opendir("/sys/block");
	struct dirent *e;
	while (dir && (e = readdir(dir))) {
		char path[300], buf[32];
		if (strncmp(e->d_name, "md", 2)) continue;
		snprintf(path, sizeof path, "/sys/block/%s/md/degraded", e->d_name); // how many disks are missing
		if (read_file(path, buf, sizeof buf) > 0 && atoi(buf) > 0) degraded = true;
		snprintf(path, sizeof path, "/sys/block/%s/md/sync_action", e->d_name);
		if (read_file(path, buf, sizeof buf) > 0 && !strncmp(buf, "recover", 7)) rebuilding = true;
	}
	if (dir) closedir(dir);
	bool healthy = exists(RUN_DIR "/healthy");
	if (degraded && !was_degraded) {
		say("the mirror is missing a disk");
		beep("beep-long");
	} else if (!degraded && was_degraded)
		say("the mirror is complete again");
	// The very first start waits for a person at the NAS who has its page open
	bool waiting = !healthy && exists(RUN_DIR "/first-start") && !exists(RUN_DIR "/confirmed");
	if ((healthy && !was_healthy) || (waiting && !was_waiting)) beep("beep-short");
	was_degraded = degraded;
	was_healthy = healthy;
	was_waiting = waiting;
	if (fan_errors >= 3) return "status-red-2hz";
	if (alerts || (!healthy && now() > BOOT_GRACE && !exists(RUN_DIR "/first-start"))) return "status-red";
	if (degraded) return rebuilding ? "status-both-1hz" : "status-red-1hz";
	return healthy ? "status-green" : waiting ? "status-green-1hz" : "status-green-2hz";
}

// --- Disk sleep ---
// Done here and not with the disks' own timers (hdparm -S), because some disks ignore those and
// because every SMART query would restart them.

static struct disk *find_disk(const char *name, bool *added)
{
	struct disk *free_slot = NULL;
	for (int i = 0; i < MAX_DISKS; i++) {
		if (!strcmp(disks[i].name, name)) return &disks[i];
		if (!disks[i].name[0] && !free_slot) free_slot = &disks[i];
	}
	if (free_slot) {
		snprintf(free_slot->name, sizeof free_slot->name, "%s", name);
		free_slot->changed = now();
		*added = true;
	}
	return free_slot;
}

static void sleep_disk(struct disk *d)
{
	d->tried = true; // try again only after the disk was used again
	d->sleeper = spawn((const char *const[]){ "/usr/lib/feather/feather-tool", "sleep", d->name, NULL });
}

static bool check_disks(void) // true when a disk was used recently
{
	static bool settled;
	bool recent = false, changed = false;
	DIR *dir = opendir("/sys/block");
	struct dirent *e;
	for (int i = 0; i < MAX_DISKS; i++) disks[i].seen = false;
	while (dir && (e = readdir(dir))) {
		char path[300], buf[256];
		if (strncmp(e->d_name, "sd", 2) || strlen(e->d_name) > 8) continue;
		snprintf(path, sizeof path, "/sys/block/%s/device/vendor", e->d_name);
		if (read_file(path, buf, sizeof buf) < 3 || strncmp(buf, "ATA", 3)) continue; // USB
		snprintf(path, sizeof path, "/sys/block/%s/stat", e->d_name);
		unsigned long long r = 0, w = 0;
		if (read_file(path, buf, sizeof buf) < 1 || sscanf(buf, "%llu %*u %*u %*u %llu", &r, &w) != 2) continue;
		struct disk *d = find_disk(e->d_name, &changed);
		if (!d) continue;
		d->seen = true;
		if (r + w != d->ios) {
			if (d->asleep) say("%s woke up", d->name);
			d->ios = r + w;
			d->changed = now();
			d->asleep = d->tried = false;
		}
		time_t idle = now() - d->changed;
		if (idle < RECENT_IO) recent = true;
		// Not a dying disk with files that somebody still has to copy: it may never start again. md1: the second one of two separate disks
		bool dying = exists(RUN_DIR "/only-read-md0") || exists(RUN_DIR "/only-read-md1");
		if (!d->tried && !d->sleeper && conf.spindown_min > 0 && idle >= conf.spindown_min * 60 && !dying) sleep_disk(d);
	}
	if (dir) closedir(dir);
	for (int i = 0; i < MAX_DISKS; i++)
		if (!disks[i].seen && disks[i].name[0]) {
			memset(&disks[i], 0, sizeof disks[i]);
			changed = true;
		}
	if (!settled && now() >= DISKS_SETTLED) settled = changed = true; // "looking for disks" ends
	if (changed) event("disks");
	return recent;
}

static void check_usb(void)
{
	// The highest number of a USB disk. The kernel gives a new one to each disk that comes, and to a card reader with each card. Whether there
	// is something in it is only known when somebody opens it: "usb-sticks" does that
	static unsigned long long was;
	unsigned long long newest = 0;
	DIR *dir = opendir("/sys/block");
	struct dirent *e;
	while (dir && (e = readdir(dir))) {
		char path[300], buf[512];
		if (strncmp(e->d_name, "sd", 2)) continue;
		snprintf(path, sizeof path, "/sys/block/%s", e->d_name);
		ssize_t n = readlink(path, buf, sizeof buf - 1);
		if (n < 0 || (buf[n] = 0, !strstr(buf, "/usb"))) continue;
		snprintf(path, sizeof path, "/sys/block/%s/diskseq", e->d_name);
		unsigned long long seq = read_file(path, buf, sizeof buf) > 0 ? strtoull(buf, NULL, 10) : 0;
		if (seq > newest) newest = seq;
	}
	if (dir) closedir(dir);
	if (newest > was) {
		was = newest;
		event("usb");
	}
}

static void check_link(void)
{
	// How often the cable has come in. So it is also noticed when it was out for less than a TICK, for example in another PC now
	static int was = -1;
	char buf[16];
	int times = read_file("/sys/class/net/eth0/carrier_up_count", buf, sizeof buf) > 0 ? atoi(buf) : 0;
	if (was >= 0 && times > was) event("link");
	was = times;
}

// --- State for the web page ---

static void write_state(int fan, const char *light)
{
	static char last[1024];
	char out[1024];
	int n = snprintf(out, sizeof out,
		"{\"temp_board\":%d,\"temp_cpu\":%d,\"temp_disk\":%d,\"fan\":\"%s\",\"fan_ok\":%s,\"light\":\"%s\",\"disks\":{",
		temp_board, temp_cpu, temp_disk, fan_names[fan], fan_errors < 3 ? "true" : "false", light);
	bool first = true;
	for (int i = 0; i < MAX_DISKS; i++) {
		if (!disks[i].name[0]) continue;
		n += snprintf(out + n, sizeof out - n, "%s\"%s\":\"%s\"", first ? "" : ",", disks[i].name, disks[i].asleep ? "asleep" : "awake");
		first = false;
	}
	snprintf(out + n, sizeof out - n, "}}\n");
	if (!strcmp(out, last)) return;
	strcpy(last, out);
	FILE *f = fopen(RUN_DIR "/board.json.new", "we");
	if (!f) return;
	fputs(out, f);
	fchmod(fileno(f), 0644);
	if (fclose(f) == 0) rename(RUN_DIR "/board.json.new", RUN_DIR "/board.json");
}

static void on_signal(int s) { (void)s; stop = 1; }

static int run(void)
{
	struct pollfd fds[1 + MAX_INPUTS];
	struct sigaction sa = { .sa_handler = on_signal };
	int fan = -1;
	const char *light = "";
	time_t next = 0, repeat = 0, next_smart = 0;

	mlockall(MCL_CURRENT | MCL_FUTURE);
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);
	open_watchdog();
	if (open_pic() < 0) return 1;
	send_pic("watchdog-off"); // the PIC has a timer of its own that would cut the power
	send_pic("power-on");
	send_pic("usb-off");
	fds[0] = (struct pollfd){ .fd = pic, .events = POLLIN };
	int nfds = 1 + open_inputs(fds + 1, MAX_INPUTS);
	say("started on %s, %d button device(s), disks sleep after %d minutes", conf.port, nfds - 1, conf.spindown_min);

	while (!stop) {
		int r = poll(fds, nfds, TICK * 1000);
		if (r > 0) {
			if (fds[0].revents & (POLLERR | POLLNVAL | POLLHUP)) {
				say("lost %s", conf.port);
				return 1; // started again by the supervisor, with the fan on high
			}
			if (fds[0].revents & POLLIN) {
				unsigned char buf[64];
				ssize_t n = read(pic, buf, sizeof buf);
				for (ssize_t i = 0; i < n; i++) pic_message(buf[i]);
			}
			for (int i = 1; i < nfds; i++)
				if (fds[i].revents) read_input(&fds[i]);
		}
		collect_children();
		if (now() < next) continue;
		next = now() + TICK;

		feed_watchdog();
		bool resend = now() >= repeat;
		if (resend) repeat = now() + REPEAT;
		read_temps();
		int want = choose_fan();
		if (want != fan)
			say("fan %s (board %d, cpu %d, disk %d degrees)", fan_names[want], temp_board, temp_cpu, temp_disk);
		if (want != fan || resend) {
			char cmd[16];
			snprintf(cmd, sizeof cmd, "fan-%s", fan_names[want]);
			if (!send_pic(cmd)) return 1;
			fan = want;
		}
		const char *l = choose_light();
		if (strcmp(l, light) || resend) send_pic(l);
		light = l;
		if (check_disks() && now() >= next_smart && !smart) {
			next_smart = now() + SMART_EVERY;
			smart = spawn((const char *const[]){ "/usr/lib/feather/feather-tool", "smart", NULL });
		}
		check_usb();
		check_link();
		write_state(fan, light);
	}
	// The watchdog is closed without the "V" that would switch it off: whoever comes next has 20 s
	send_pic("power-1hz");
	tcdrain(pic);
	return 0;
}

int main(int argc, char **argv)
{
	load_config();
	if (argc == 2 && !strcmp(argv[1], "run")) return run();
	if (argc >= 3 && !strcmp(argv[1], "pic")) {
		int bad = 0;
		if (open_pic() < 0) return 1;
		for (int i = 2; i < argc; i++) bad |= !send_pic(argv[i]);
		tcdrain(pic);
		return bad;
	}
	fprintf(stderr, "usage: feather-board run | pic COMMAND...\ncommands:");
	for (size_t i = 0; i < sizeof commands / sizeof *commands; i++) fprintf(stderr, " %s", commands[i].name);
	fputc('\n', stderr);
	return 2;
}
