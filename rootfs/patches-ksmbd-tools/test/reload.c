// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Is anybody refused while ksmbd.mountd reads its files again? See run.sh. This stands in for the kernel (mountd/ipc.c): it asks the
 * real workers for accounts, shares and connections all the time, and meanwhile the files are read again and again.
 *   reload FOLDER SECONDS      FOLDER: for the two files, empty
 */
#include <errno.h>
#include <grp.h>
#include <pthread.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <glib.h>
#include <linux/ksmbd_server.h>
#include "config_parser.h"
#include "ipc.h"
#include "management/share.h"
#include "management/user.h"
#include "tools.h"
#include "worker.h"

int set_tool_main(char *name);

static char *pwddb, *smbconf;
static gint reads, waiting, asked, refused, let_in;
static gint answered[4096]; // connection number % 4096 -> its number + 1
static gint gone; // "gone" is not in the file any more, and that was read

// --- What the image has in /etc: each time somebody has another number of groups ---
struct passwd *getpwnam(const char *name)
{
	static __thread struct passwd p;

	p = (struct passwd){ .pw_name = (char *)name, .pw_uid = 65534, .pw_gid = 65534 };
	return &p;
}

int getgrouplist(const char *user, gid_t group, gid_t *groups, int *n)
{
	int want = 2 + g_atomic_int_get(&reads) % 7 * 40, have = *n, i;

	(void)user;
	*n = want;
	for (i = 0; i < want && i < have; i++)
		groups[i] = i ? 1500000000 + i : group;
	return have < want ? -1 : want;
}

// --- Locks and threads as glib has them, but in a way that the thread sanitizer understands ---
static pthread_rwlock_t *lock_of(GRWLock *l)
{
	pthread_rwlock_t *p = g_atomic_pointer_get(&l->p), *new;

	if (p)
		return p;
	new = malloc(sizeof(*new));
	pthread_rwlock_init(new, NULL);
	if (g_atomic_pointer_compare_and_exchange(&l->p, NULL, new))
		return new;
	free(new);
	return g_atomic_pointer_get(&l->p);
}

void g_rw_lock_init(GRWLock *l) { l->p = NULL; }
void g_rw_lock_reader_lock(GRWLock *l) { pthread_rwlock_rdlock(lock_of(l)); }
void g_rw_lock_reader_unlock(GRWLock *l) { pthread_rwlock_unlock(lock_of(l)); }
void g_rw_lock_writer_lock(GRWLock *l) { pthread_rwlock_wrlock(lock_of(l)); }
void g_rw_lock_writer_unlock(GRWLock *l) { pthread_rwlock_unlock(lock_of(l)); }

void g_rw_lock_clear(GRWLock *l)
{
	pthread_rwlock_destroy(lock_of(l));
	free(l->p);
}

static pthread_mutex_t queue_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t queue_more = PTHREAD_COND_INITIALIZER;
static void *queue[4096];
static unsigned int queue_in, queue_out, workers;
static int queue_over;
static pthread_t worker[16];
static GFunc work;

static void *worker_main(void *unused)
{
	(void)unused;
	pthread_mutex_lock(&queue_lock);
	for (;;) {
		void *todo;

		while (queue_in == queue_out && !queue_over)
			pthread_cond_wait(&queue_more, &queue_lock);
		if (queue_in == queue_out)
			break;
		todo = queue[queue_out++ % 4096];
		pthread_mutex_unlock(&queue_lock);
		work(todo, NULL);
		pthread_mutex_lock(&queue_lock);
	}
	pthread_mutex_unlock(&queue_lock);
	return NULL;
}

GThreadPool *g_thread_pool_new(GFunc f, gpointer data, gint max, gboolean exclusive, GError **error)
{
	static GThreadPool pool;

	(void)data, (void)exclusive, (void)error;
	work = f;
	while (workers < (unsigned int)max)
		pthread_create(&worker[workers++], NULL, worker_main, NULL);
	return &pool;
}

gboolean g_thread_pool_push(GThreadPool *pool, gpointer data, GError **error)
{
	(void)pool, (void)error;
	pthread_mutex_lock(&queue_lock);
	if (queue_in - queue_out == 4096)
		abort();
	queue[queue_in++ % 4096] = data;
	pthread_cond_signal(&queue_more);
	pthread_mutex_unlock(&queue_lock);
	return TRUE;
}

void g_thread_pool_free(GThreadPool *pool, gboolean now, gboolean wait)
{
	(void)pool, (void)now, (void)wait;
	pthread_mutex_lock(&queue_lock);
	queue_over = 1;
	pthread_cond_broadcast(&queue_more);
	pthread_mutex_unlock(&queue_lock);
	while (workers)
		pthread_join(worker[--workers], NULL);
}

// --- The kernel's side ---
void ipc_init(void) { ksmbd_health_status |= KSMBD_HEALTH_RUNNING; }
void ipc_destroy(void) {}
int ipc_process_event(const sigset_t *mask) { (void)mask; return 0; }
void ipc_msg_free(struct ksmbd_ipc_msg *msg) { g_free(msg); }

struct ksmbd_ipc_msg *ipc_msg_alloc(size_t sz)
{
	struct ksmbd_ipc_msg *msg = g_malloc0(sizeof(*msg) + sz);

	msg->sz = sz;
	return msg;
}

static void bad(const char *what, unsigned int handle)
{
	if (g_atomic_int_add(&refused, 1) < 5)
		printf("refused: %s, question %u, after %d reads\n", what, handle, g_atomic_int_get(&reads));
}

// handle: bit 0 is set if the answer has to be no
int ipc_msg_send(struct ksmbd_ipc_msg *msg)
{
	unsigned int h = *(unsigned int *)msg->payload;
	int ok = 1;

	if (msg->type == KSMBD_EVENT_LOGIN_RESPONSE)
		ok = ((struct ksmbd_login_response *)msg->payload)->status & KSMBD_USER_FLAG_OK;
	else if (msg->type == KSMBD_EVENT_TREE_CONNECT_RESPONSE)
		ok = ((struct ksmbd_tree_connect_response *)msg->payload)->status == KSMBD_TREE_CONN_STATUS_OK;
	else if (msg->type == KSMBD_EVENT_SHARE_CONFIG_RESPONSE)
		ok = ((struct ksmbd_share_config_response *)msg->payload)->flags != KSMBD_SHARE_FLAG_INVALID;
	else if (msg->type == KSMBD_EVENT_LOGIN_RESPONSE_EXT)
		ok = ((struct ksmbd_login_response_ext *)msg->payload)->ngroups > 0;
	if (msg->type == KSMBD_EVENT_TREE_CONNECT_RESPONSE)
		g_atomic_int_set(&answered[h / 2 % 4096], h / 2 + 1);
	if (h & 1) {
		if (ok)
			g_atomic_int_inc(&let_in);
	} else if (!ok) {
		bad(msg->type == KSMBD_EVENT_LOGIN_RESPONSE ? "login" : msg->type == KSMBD_EVENT_TREE_CONNECT_RESPONSE ? "connection" :
		    msg->type == KSMBD_EVENT_LOGIN_RESPONSE_EXT ? "groups" : "share", h);
	}
	g_atomic_int_add(&waiting, -1);
	return 0;
}

static void *ask(int type, size_t size, struct ksmbd_ipc_msg **msg)
{
	*msg = ipc_msg_alloc(size);
	(*msg)->type = type;
	return (*msg)->payload;
}

static void send_it(struct ksmbd_ipc_msg *msg, int answered)
{
	if (answered) {
		g_atomic_int_inc(&waiting);
		g_atomic_int_inc(&asked);
	}
	wp_ipc_msg_push(msg);
}

static void *kernel(void *data)
{
	static const char *const names[] = { "anna", "marc", "tom" };
	gint *stop = data;
	unsigned int i, e;

	for (i = 0; !g_atomic_int_get(stop); i++) {
		int out = g_atomic_int_get(&gone) && i % 4 == 3;
		const char *name = out ? "gone" : names[i % 3];
		unsigned int h = i * 2 + out;
		struct ksmbd_ipc_msg *m;
		struct ksmbd_login_request *l;
		struct ksmbd_share_config_request *s;
		struct ksmbd_tree_connect_request *t;
		struct ksmbd_tree_disconnect_request *d;
		struct ksmbd_logout_request *o;

		while (g_atomic_int_get(&waiting) > 64)
			g_usleep(50);
		l = ask(KSMBD_EVENT_LOGIN_REQUEST, sizeof(*l), &m);
		l->handle = h;
		strcpy((char *)l->account, name);
		send_it(m, 1);
		l = ask(KSMBD_EVENT_LOGIN_REQUEST_EXT, sizeof(*l), &m);
		l->handle = h;
		strcpy((char *)l->account, name);
		send_it(m, 1);
		s = ask(KSMBD_EVENT_SHARE_CONFIG_REQUEST, sizeof(*s), &m);
		s->handle = i * 2;
		strcpy((char *)s->share_name, "family");
		send_it(m, 1);
		t = ask(KSMBD_EVENT_TREE_CONNECT_REQUEST, sizeof(*t), &m);
		t->handle = h;
		t->session_id = i / 2 % 50 + 1;
		t->connect_id = i;
		strcpy((char *)t->account, name);
		strcpy((char *)t->share, "Family");
		strcpy((char *)t->peer_addr, "10.0.0.2");
		send_it(m, 1);
		// Always two connections of a session right after each other: its first ones, on two workers. The two that had this number
		// before end at the same moment. Like the kernel, only after there was an answer for them
		if (i % 2 && i >= 101) {
			for (e = i - 101; e <= i - 100; e++) {
				while (g_atomic_int_get(&answered[e % 4096]) != (gint)e + 1)
					g_usleep(20);
				d = ask(KSMBD_EVENT_TREE_DISCONNECT_REQUEST, sizeof(*d), &m);
				d->session_id = e / 2 % 50 + 1;
				d->connect_id = e;
				send_it(m, 0);
			}
		}
		o = ask(KSMBD_EVENT_LOGOUT_REQUEST, sizeof(*o), &m);
		strcpy((char *)o->account, name);
		send_it(m, 0);
	}
	return NULL;
}

// --- The files ---
static const char *const good_conf = "[global]\n\tmap to guest = never\n\tmax active sessions = 1024\n"
	"[Family]\n\tpath = /srv/data/Family\n\tread only = yes\n\tvalid users = anna marc tom gone\n\twrite list = anna\n\tmax connections = 0\n";
#define THREE "anna:AAAAAAAAAAAAAAAAAAAAAA==\nmarc:BBBBBBBBBBBBBBBBBBBBBB==\ntom:CCCCCCCCCCCCCCCCCCCCCC==\n"

static void put(const char *path, const char *text)
{
	if (!g_file_set_contents(path, text, -1, NULL))
		exit(2);
}

static int read_again(void)
{
	int ret;

	ksmbd_health_status |= KSMBD_SHOULD_RELOAD_CONFIG;
	ret = load_config(pwddb, smbconf);
	if (!ret)
		ksmbd_health_status &= ~KSMBD_SHOULD_RELOAD_CONFIG;
	g_atomic_int_inc(&reads);
	return ret;
}

static int has(char *name)
{
	struct ksmbd_user *u = usm_lookup_user(name);

	put_ksmbd_user(u);
	return !!u;
}

static int failed;
static void check(int ok, const char *what)
{
	printf("%s %s\n", ok ? "ok    " : "FAILED", what);
	failed |= !ok;
}

int main(int argc, char **argv)
{
	pthread_t t;
	gint64 end;
	gint stop = 0;

	setvbuf(stdout, NULL, _IOLBF, 0);
	if (argc != 3)
		return 2;
	pwddb = g_build_filename(argv[1], "ksmbdpwd.db", NULL);
	smbconf = g_build_filename(argv[1], "ksmbd.conf", NULL);
	set_tool_main("ksmbd.mountd");
	set_log_level(-1);
	put(pwddb, THREE "gone:DDDDDDDDDDDDDDDDDDDDDD==\nbroken:??\n");
	put(smbconf, good_conf);
	check(!load_config(pwddb, smbconf) && has("anna") && has("gone") && !has("broken"), "the first reading, and a damaged line shuts out only its own account");
	put(pwddb, THREE "gone:DDDDDDDDDDDDDDDDDDDDDD==\n");
	pthread_create(&t, NULL, kernel, &stop);

	for (end = g_get_monotonic_time() + atoi(argv[2]) * G_USEC_PER_SEC / 2; g_get_monotonic_time() < end;)
		read_again();
	check(!g_atomic_int_get(&refused), "nobody is refused while the files are read");

	put(pwddb, THREE);
	check(!read_again() && !has("gone"), "somebody who is removed is out");
	while (g_atomic_int_get(&waiting)) // questions from before
		g_usleep(50);
	g_atomic_int_set(&gone, 1);
	// The questions of now know it only a little later, and may still ask for the others
	put(smbconf, "[global]\nthis line is wrong\n");
	check(!read_again() && has("anna"), "damaged settings: the old shares stay");
	put(pwddb, "anna:AAAAAAAAAAAAAAAAAAAAAA==\nmarc:??\ntom:CCCCCCCCCCCCCCCCCCCCCC==\nno name\n");
	check(!read_again() && has("anna") && has("marc") && has("tom") && !has("gone"), "a damaged account stays as it was, and only that one");
	unlink(pwddb);
	if (symlink("ksmbdpwd.db", pwddb)) // to itself: cannot be opened, also by root
		return 2;
	check(read_again() && has("anna") && has("marc"), "a file that cannot be opened: the old accounts stay, and the reading is not done");
	unlink(pwddb);
	put(pwddb, THREE);
	unlink(smbconf);
	check(!read_again() && has("anna"), "no settings at all: the old shares stay");
	put(smbconf, good_conf);
	for (end = g_get_monotonic_time() + atoi(argv[2]) * G_USEC_PER_SEC / 2; g_get_monotonic_time() < end;)
		read_again();

	g_atomic_int_set(&stop, 1);
	pthread_join(t, NULL);
	while (g_atomic_int_get(&waiting))
		g_usleep(1000);
	check(!g_atomic_int_get(&refused), "nobody is refused, also after damaged files");
	check(!g_atomic_int_get(&let_in), "somebody who was removed never comes back");
	printf("%d questions, %d refused, %d wrongly let in, %d times read\n", asked, refused, let_in, reads);
	remove_config();
	return failed;
}
