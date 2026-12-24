// SPDX-License-Identifier: GPL-2.0-only
/*
 * Check and measure what SMB signing can use on the TS-219P+.
 *
 * Loading the module first compares cmac(aes) from the CESA engine with the
 * software implementation on random messages, then measures throughput and CPU
 * use. The results go to the kernel log, prefixed with "cryptobench:". Loading
 * fails with -EIO if a single result was wrong.
 *
 * CPU use is measured with a thread that only runs when nothing else wants the
 * CPU and counts loops: tick based accounting misses short interrupts.
 */

#define pr_fmt(fmt) "cryptobench: " fmt

#include <crypto/aes.h>
#include <crypto/hash.h>
#include <crypto/sha2.h>
#include <crypto/skcipher.h>
#include <linux/delay.h>
#include <linux/highmem.h>
#include <linux/kthread.h>
#include <linux/module.h>
#include <linux/prandom.h>
#include <linux/random.h>
#include <linux/scatterlist.h>
#include <linux/slab.h>
#include <linux/vmalloc.h>

static unsigned int ms = 1000;
module_param(ms, uint, 0);
MODULE_PARM_DESC(ms, "Time per measurement in milliseconds");

static unsigned int verify = 1000;
module_param(verify, uint, 0);
MODULE_PARM_DESC(verify, "Random messages to compare with software, 0 for none");

static bool measure = true;
module_param(measure, bool, 0);
MODULE_PARM_DESC(measure, "Run the measurements");

static bool sizes_only_cmac;
module_param(sizes_only_cmac, bool, 0);
MODULE_PARM_DESC(sizes_only_cmac, "Only measure small cmac(aes) sizes, to find the crossover");

static bool layouts;
module_param(layouts, bool, 0);
MODULE_PARM_DESC(layouts, "Only measure the engine with messages that lie in memory like those of ksmbd");

/* Large enough that nothing is in the caches when its turn comes again */
#define POOL_PAGES	2048
#define MAX_LEN		SZ_1M
#define MAX_SG		(MAX_LEN / 1460 + 2)
#define MAX_DEPTH	8
#define KEY_LEN		AES_KEYSIZE_128

static struct page *pool[POOL_PAGES];
static unsigned int pool_pos;
static u8 key[AES_MAX_KEY_SIZE];

/* ----------------------------------------------------------------- CPU use */

static struct task_struct *soaker;
static unsigned long soaked;
static u64 soak_per_ms;

static int soak(void *unused)
{
	while (!kthread_should_stop()) {
		int i;

		for (i = 0; i < 100; i++)
			barrier();
		WRITE_ONCE(soaked, soaked + 1);
		cond_resched();
	}
	return 0;
}

struct meter {
	ktime_t start;
	unsigned long soaked;
};

static void meter_start(struct meter *m)
{
	m->soaked = READ_ONCE(soaked);
	m->start = ktime_get();
}

static void meter_report(struct meter *m, const char *what, const char *impl,
			 unsigned int len, unsigned int depth, u64 bytes)
{
	u64 us = max_t(s64, ktime_us_delta(ktime_get(), m->start), 1);
	u64 loops = READ_ONCE(soaked) - m->soaked;
	u32 kbs = div64_u64(bytes * 1000, us);
	u32 busy;

	/* In per mille: loops counted versus loops of an idle CPU */
	busy = 1000 - min(div64_u64(loops * 1000000, us * soak_per_ms), 1000ULL);
	pr_info("%-22s %-18s %8u B depth %u: %4u.%u MB/s, CPU %3u.%u %%, CPU time %llu ns/KB\n",
		what, impl, len, depth, kbs / 1000,
		kbs / 100 % 10, busy / 10, busy % 10,
		bytes ? div64_u64(us * busy * 1024, bytes) : 0);
}

static int soaker_start(void)
{
	unsigned long before;
	ktime_t start;
	u64 us;

	soaker = kthread_create(soak, NULL, "cryptobench_soak");
	if (IS_ERR(soaker))
		return PTR_ERR(soaker);
	sched_set_normal(soaker, 19);
	kthread_bind(soaker, smp_processor_id());
	wake_up_process(soaker);

	msleep(200);
	before = READ_ONCE(soaked);
	start = ktime_get();
	msleep(1000);
	us = ktime_us_delta(ktime_get(), start);
	soak_per_ms = div64_u64((u64)(READ_ONCE(soaked) - before) * 1000, us);
	pr_info("idle CPU runs %llu loops/ms\n", soak_per_ms);
	return soak_per_ms ? 0 : -EINVAL;
}

/* ------------------------------------------------------------------- data */

/* How a message lies in memory */
enum layout { PAGES, READ_RESPONSE, WRITE_REQUEST };
static const char * const layout_name[] = {
	"whole pages", "80 bytes + pages", "1460 byte pieces",
};
static enum layout layout;

/* The next len bytes of the pool. Returns the number of entries in sg */
static unsigned int pool_sg(struct scatterlist *sg, unsigned int len)
{
	/* PAGES is like a vmalloc buffer, the others see above */
	unsigned int size = layout == WRITE_REQUEST ? 1460 : PAGE_SIZE;
	unsigned int head = layout == READ_RESPONSE ? 80 : 0;
	unsigned int offset = layout == WRITE_REQUEST ? 56 : 0;
	unsigned int n = !!head + DIV_ROUND_UP(len - head, size), i;

	if (pool_pos + n > POOL_PAGES)
		pool_pos = 0;
	sg_init_table(sg, n);
	for (i = 0; i < n; i++) {
		/* Walk backwards so that no two entries can be merged */
		sg_set_page(&sg[i], pool[pool_pos + n - 1 - i],
			    head && !i ? head : min(len, size), offset);
		len -= sg[i].length;
	}
	pool_pos += n;
	return n;
}

/* --------------------------------------------------------------- software */

static int sw_shash(const char *what, const char *alg, unsigned int len)
{
	struct crypto_shash *tfm = crypto_alloc_shash(alg, 0, 0);
	struct scatterlist *sg, *s;
	unsigned int n;
	unsigned long end;
	struct meter m;
	u64 bytes = 0;
	int ret, i;

	if (IS_ERR(tfm)) {
		pr_info("%s: not available (%ld)\n", what, PTR_ERR(tfm));
		return 0;
	}
	sg = kvmalloc_array(MAX_SG, sizeof(*sg), GFP_KERNEL);
	ret = sg ? crypto_shash_setkey(tfm, key, KEY_LEN) : -ENOMEM;
	if (ret)
		goto out;
	{
		SHASH_DESC_ON_STACK(desc, tfm);
		u8 mac[HASH_MAX_DIGESTSIZE];

		desc->tfm = tfm;
		end = jiffies + msecs_to_jiffies(ms);
		meter_start(&m);
		while (!ret && time_before(jiffies, end)) {
			n = pool_sg(sg, len);
			ret = crypto_shash_init(desc);
			for_each_sg(sg, s, n, i)
				ret = ret ?: crypto_shash_update(desc, sg_virt(s),
								 s->length);
			ret = ret ?: crypto_shash_final(desc, mac);
			bytes += len;
			cond_resched();
		}
	}
	if (!ret)
		meter_report(&m, what, crypto_shash_driver_name(tfm), len, 1, bytes);
out:
	kvfree(sg);
	crypto_free_shash(tfm);
	return ret;
}

static int sw_hmac_sha256(unsigned int len)
{
	struct hmac_sha256_ctx ctx;
	struct scatterlist *sg, *s;
	u8 mac[SHA256_DIGEST_SIZE];
	unsigned int n;
	unsigned long end;
	struct meter m;
	u64 bytes = 0;
	int i;

	sg = kvmalloc_array(MAX_SG, sizeof(*sg), GFP_KERNEL);
	if (!sg)
		return -ENOMEM;
	end = jiffies + msecs_to_jiffies(ms);
	meter_start(&m);
	while (time_before(jiffies, end)) {
		n = pool_sg(sg, len);
		hmac_sha256_init_usingrawkey(&ctx, key, KEY_LEN);
		for_each_sg(sg, s, n, i)
			hmac_sha256_update(&ctx, sg_virt(s), s->length);
		hmac_sha256_final(&ctx, mac);
		bytes += len;
		cond_resched();
	}
	meter_report(&m, "software HMAC-SHA256", "lib", len, 1, bytes);
	kvfree(sg);
	return 0;
}

/* ----------------------------------------------------------------- engine */

struct slot {
	struct scatterlist *sg;
	struct crypto_wait wait;
	struct ahash_request *hreq;
	struct skcipher_request *creq;
	u8 mac[16];
	u8 iv[16];
	int ret;
	bool busy;
};

static int slot_start(struct slot *s, unsigned int len)
{
	pool_sg(s->sg, len);
	crypto_init_wait(&s->wait);
	s->busy = true;
	if (s->hreq) {
		ahash_request_set_callback(s->hreq, CRYPTO_TFM_REQ_MAY_BACKLOG |
					   CRYPTO_TFM_REQ_MAY_SLEEP,
					   crypto_req_done, &s->wait);
		ahash_request_set_crypt(s->hreq, s->sg, s->mac, len);
		s->ret = crypto_ahash_digest(s->hreq);
	} else {
		skcipher_request_set_callback(s->creq, CRYPTO_TFM_REQ_MAY_BACKLOG |
					      CRYPTO_TFM_REQ_MAY_SLEEP,
					      crypto_req_done, &s->wait);
		skcipher_request_set_crypt(s->creq, s->sg, s->sg, len, s->iv);
		s->ret = crypto_skcipher_encrypt(s->creq);
	}
	return s->ret == -EINPROGRESS || s->ret == -EBUSY ? 0 : s->ret;
}

static int slot_wait(struct slot *s)
{
	if (!s->busy)
		return 0;
	s->busy = false;
	return crypto_wait_req(s->ret, &s->wait);
}

static int engine(bool cmac, unsigned int len, unsigned int depth)
{
	const char *name = cmac ? "mv-cmac-aes" : "mv-cbc-aes";
	const char *what = cmac ? "engine AES-CMAC" : "engine AES-CBC";
	struct crypto_skcipher *ctfm = NULL;
	struct crypto_ahash *htfm = NULL;
	struct slot *slots;
	unsigned int i = 0;
	unsigned long end;
	struct meter m;
	u64 bytes = 0;
	int ret = 0;

	slots = kcalloc(depth, sizeof(*slots), GFP_KERNEL);
	if (!slots)
		return -ENOMEM;
	if (cmac) {
		htfm = crypto_alloc_ahash(name, 0, 0);
		if (IS_ERR(htfm)) {
			pr_info("%s: not available (%ld)\n", what, PTR_ERR(htfm));
			htfm = NULL;
			goto out;
		}
		ret = crypto_ahash_setkey(htfm, key, KEY_LEN);
	} else {
		ctfm = crypto_alloc_skcipher(name, 0, 0);
		if (IS_ERR(ctfm)) {
			pr_info("%s: not available (%ld)\n", what, PTR_ERR(ctfm));
			ctfm = NULL;
			goto out;
		}
		ret = crypto_skcipher_setkey(ctfm, key, KEY_LEN);
	}
	for (i = 0; i < depth && !ret; i++) {
		slots[i].sg = kvmalloc_array(MAX_SG, sizeof(struct scatterlist),
					     GFP_KERNEL);
		if (cmac)
			slots[i].hreq = ahash_request_alloc(htfm, GFP_KERNEL);
		else
			slots[i].creq = skcipher_request_alloc(ctfm, GFP_KERNEL);
		if (!slots[i].sg || (!slots[i].hreq && !slots[i].creq))
			ret = -ENOMEM;
	}
	if (ret)
		goto out;

	end = jiffies + msecs_to_jiffies(ms);
	meter_start(&m);
	for (i = 0; !ret && time_before(jiffies, end); i = (i + 1) % depth) {
		ret = slot_wait(&slots[i]);
		if (!ret)
			ret = slot_start(&slots[i], len);
		bytes += len;
		cond_resched();
	}
	for (i = 0; i < depth; i++) {
		int r = slot_wait(&slots[i]);

		ret = ret ?: r;
	}
	if (!ret)
		meter_report(&m, what, layouts ? layout_name[layout] : name,
			     len, depth, bytes);
out:
	for (i = 0; i < depth; i++) {
		kvfree(slots[i].sg);
		ahash_request_free(slots[i].hreq);
		if (slots[i].creq)
			skcipher_request_free(slots[i].creq);
	}
	if (htfm)
		crypto_free_ahash(htfm);
	if (ctfm)
		crypto_free_skcipher(ctfm);
	kfree(slots);
	return ret;
}

/* ----------------------------------------------------------- verification */

#define VERIFY_MAX	(64 * PAGE_SIZE)
#define VERIFY_SGS	256

struct check {
	u8 *buf;			/* linear or vmalloc copy of the message */
	bool vmalloced;
	struct scatterlist sg[VERIFY_SGS];
	struct ahash_request *req;
	struct crypto_shash *sw;
	struct crypto_wait wait;
	unsigned int len;
	int ret;
	u8 want[16];
	u8 got[16];
};

/* Cut the message at random places, from single bytes to several pages */
static void random_sg(struct check *c, struct rnd_state *rnd)
{
	unsigned int style = prandom_u32_state(rnd) % 4, off = 0, n = 0;
	u8 *p = c->buf + prandom_u32_state(rnd) % 2 *
		(prandom_u32_state(rnd) % 64);
	struct scatterlist *last = NULL;

	memmove(p, c->buf, c->len);
	sg_init_table(c->sg, VERIFY_SGS);
	while (off < c->len) {
		unsigned int left = c->len - off, l = left;

		if (c->vmalloced)
			l = min_t(unsigned int, l, PAGE_SIZE - offset_in_page(p + off));
		if (n < VERIFY_SGS - VERIFY_MAX / PAGE_SIZE - 2) {
			if (style == 1)
				l = min(l, 1 + prandom_u32_state(rnd) % 40);
			else if (style == 2)
				l = min(l, 1 + prandom_u32_state(rnd) % 3000);
			else if (style == 3)
				l = min(l, 16 * (1 + prandom_u32_state(rnd) % 200));
		}
		last = &c->sg[n++];
		if (c->vmalloced) {
			/*
			 * The buffer is used again and again, so drop what the
			 * cache has from the linear mapping as well.
			 */
			flush_kernel_vmap_range((void *)PAGE_ALIGN_DOWN((unsigned long)p + off),
						PAGE_SIZE);
			flush_dcache_page(vmalloc_to_page(p + off));
			sg_set_page(last, vmalloc_to_page(p + off), l,
				    offset_in_page(p + off));
		}
		if (!c->vmalloced)
			sg_set_buf(last, p + off, l);
		off += l;
	}
	if (last)
		sg_mark_end(last);
}

/* Messages queued together may have different keys, like SMB sessions do */
#define VERIFY_KEYS	3

static int check_start(struct check *c, struct rnd_state *rnd,
		       struct crypto_shash **sws, struct crypto_ahash **hws)
{
	unsigned int k = prandom_u32_state(rnd) % VERIFY_KEYS;
	struct crypto_shash *sw = sws[k];

	c->sw = sw;
	ahash_request_set_tfm(c->req, hws[k]);
	switch (prandom_u32_state(rnd) % 4) {
	case 0:
		c->len = prandom_u32_state(rnd) % 100;
		break;
	case 1:
		/* Around the size of one and two engine operations */
		c->len = 1920 * (1 + prandom_u32_state(rnd) % 2) - 40 +
			 prandom_u32_state(rnd) % 80;
		break;
	case 2:
		c->len = prandom_u32_state(rnd) % 9000;
		break;
	default:
		c->len = prandom_u32_state(rnd) % (VERIFY_MAX - 64);
	}
	/* New data every time, so that a missed cache clean shows up */
	prandom_bytes_state(rnd, c->buf, c->len);
	c->ret = crypto_shash_tfm_digest(sw, c->buf, c->len, c->want);
	if (c->ret)
		return c->ret;

	random_sg(c, rnd);
	memset(c->got, 0, sizeof(c->got));
	crypto_init_wait(&c->wait);
	ahash_request_set_callback(c->req, CRYPTO_TFM_REQ_MAY_BACKLOG |
				   CRYPTO_TFM_REQ_MAY_SLEEP,
				   crypto_req_done, &c->wait);
	ahash_request_set_crypt(c->req, c->sg, c->got, c->len);
	c->ret = crypto_ahash_digest(c->req);
	return 0;
}

static int check_finish(struct check *c, unsigned int i)
{
	int ret = crypto_wait_req(c->ret, &c->wait);

	if (ret) {
		pr_err("message %u: error %d\n", i, ret);
		return ret;
	}
	if (memcmp(c->want, c->got, 16)) {
		pr_err("message %u (%u bytes): WRONG cmac(aes), %16phN instead of %16phN\n",
		       i, c->len, c->got, c->want);
		return -EBADMSG;
	}
	return 0;
}

/* The same message once more, in several updates with an export in between */
static int check_updates(struct check *c, struct rnd_state *rnd, unsigned int i)
{
	unsigned int off = 0;
	struct scatterlist sg;
	u8 state[256];
	int ret;

	if (crypto_ahash_statesize(crypto_ahash_reqtfm(c->req)) >
			    sizeof(state))
		return 0;

	prandom_bytes_state(rnd, c->buf, c->len);
	ret = crypto_wait_req(crypto_ahash_init(c->req), &c->wait);
	while (!ret && off < c->len) {
		unsigned int l = min(c->len - off, 1 + prandom_u32_state(rnd) % 7000);

		sg_init_one(&sg, c->buf + off, l);
		ahash_request_set_crypt(c->req, &sg, c->got, l);
		ret = crypto_wait_req(crypto_ahash_update(c->req), &c->wait);
		off += l;
		if (!ret && !(prandom_u32_state(rnd) % 3))
			ret = crypto_ahash_export(c->req, state) ?:
			      crypto_ahash_import(c->req, state);
	}
	if (!ret) {
		ahash_request_set_crypt(c->req, NULL, c->got, 0);
		ret = crypto_wait_req(crypto_ahash_final(c->req), &c->wait);
	}
	c->ret = ret;
	return ret;
}

static int verify_cmac(void)
{
	static const u8 lens[] = { 16, 24, 32 };
	struct crypto_shash *sw[VERIFY_KEYS] = { };
	struct crypto_ahash *hw[VERIFY_KEYS] = { };
	struct check *c[MAX_DEPTH] = { };
	struct rnd_state rnd;
	unsigned int i, j, done = 0;
	int ret = 0, r;

	for (i = 0; i < VERIFY_KEYS; i++) {
		hw[i] = crypto_alloc_ahash("mv-cmac-aes", 0, 0);
		if (IS_ERR(hw[i])) {
			pr_info("engine AES-CMAC: not available (%ld)\n",
				PTR_ERR(hw[i]));
			hw[i] = NULL;
			goto out;
		}
		sw[i] = crypto_alloc_shash("cmac(aes)", 0, 0);
		if (IS_ERR(sw[i])) {
			ret = PTR_ERR(sw[i]);
			sw[i] = NULL;
			goto out;
		}
	}
	for (i = 0; i < MAX_DEPTH; i++) {
		c[i] = kzalloc(sizeof(*c[i]), GFP_KERNEL);
		if (c[i]) {
			c[i]->vmalloced = i & 1;
			c[i]->buf = i & 1 ? vmalloc(VERIFY_MAX) :
				    kmalloc(VERIFY_MAX, GFP_KERNEL);
			c[i]->req = ahash_request_alloc(hw[0], GFP_KERNEL);
		}
		if (!c[i] || !c[i]->buf || !c[i]->req) {
			ret = -ENOMEM;
			goto out;
		}
	}

	prandom_seed_state(&rnd, get_random_u64());
	while (done < verify && !ret) {
		unsigned int n = 1 + prandom_u32_state(&rnd) % MAX_DEPTH;

		for (i = 0; i < VERIFY_KEYS && !ret; i++) {
			unsigned int klen = lens[prandom_u32_state(&rnd) % 3];

			prandom_bytes_state(&rnd, key, klen);
			ret = crypto_shash_setkey(sw[i], key, klen) ?:
			      crypto_ahash_setkey(hw[i], key, klen);
		}
		for (i = 0; i < n && !ret; i++)
			ret = check_start(c[i], &rnd, sw, hw);
		if (ret && i)
			i--;
		for (j = 0; j < i; j++) {
			r = check_finish(c[j], done + j);
			ret = ret ?: r;
		}
		done += n;

		if (!ret) {
			ret = check_updates(c[0], &rnd, done) ?:
			      crypto_shash_tfm_digest(c[0]->sw, c[0]->buf,
						      c[0]->len, c[0]->want) ?:
			      check_finish(c[0], done);
			done++;
		}
		cond_resched();
	}
	pr_info("verify: %u messages, %s\n", done,
		ret ? "FAILED" : "all equal to software");
out:
	for (i = 0; i < MAX_DEPTH; i++) {
		if (!c[i])
			continue;
		ahash_request_free(c[i]->req);
		kvfree(c[i]->buf);
		kfree(c[i]);
	}
	for (i = 0; i < VERIFY_KEYS; i++) {
		if (sw[i])
			crypto_free_shash(sw[i]);
		if (hw[i])
			crypto_free_ahash(hw[i]);
	}
	return ret;
}

/* ------------------------------------------------------------------- main */

static const unsigned int lens[] = { SZ_4K, SZ_64K, SZ_1M };
static const unsigned int small[] = { 64, 128, 256, 512, 1024, 2048, 4096, 8192 };

static int run(void)
{
	int ret = 0, i;

	if (verify)
		ret = verify_cmac();
	if (ret || !measure)
		return ret;

	get_random_bytes(key, sizeof(key));
	ret = soaker_start();
	if (ret)
		return ret;

	if (layouts) {
		static const unsigned int depths[] = { 1, 4, 8 };

		for (layout = PAGES; layout <= WRITE_REQUEST; layout++)
			for (i = 0; i < ARRAY_SIZE(depths) && !ret; i++)
				ret = engine(true, SZ_1M, depths[i]);
		return ret;
	}
	if (sizes_only_cmac) {
		for (i = 0; i < ARRAY_SIZE(small) && !ret; i++)
			ret = sw_shash("software AES-CMAC", "cmac(aes)", small[i]) ?:
			      engine(true, small[i], 1);
		return ret;
	}
	for (i = 0; i < ARRAY_SIZE(lens) && !ret; i++)
		ret = sw_shash("software AES-CMAC", "cmac(aes)", lens[i]);
	for (i = 0; i < ARRAY_SIZE(lens) && !ret; i++)
		ret = sw_hmac_sha256(lens[i]);
	/* A GMAC is a GHASH and a single AES block */
	for (i = 0; i < ARRAY_SIZE(lens) && !ret; i++)
		ret = sw_shash("software GMAC (GHASH)", "ghash", lens[i]);
	for (i = 0; i < ARRAY_SIZE(lens) && !ret; i++)
		ret = engine(false, lens[i], 1) ?: engine(false, lens[i], 4);
	for (i = 0; i < ARRAY_SIZE(lens) && !ret; i++)
		ret = engine(true, lens[i], 1) ?: engine(true, lens[i], 4);
	return ret;
}

static int __init cryptobench_init(void)
{
	int i, ret = -ENOMEM;

	for (i = 0; i < POOL_PAGES; i++) {
		pool[i] = alloc_page(GFP_KERNEL);
		if (!pool[i])
			goto out;
		memset(page_address(pool[i]), i, PAGE_SIZE);
	}
	ret = run();
	pr_info("finished: %d\n", ret);
out:
	if (!IS_ERR_OR_NULL(soaker))
		kthread_stop(soaker);
	for (i = 0; i < POOL_PAGES && pool[i]; i++)
		__free_page(pool[i]);
	return ret == -EBADMSG ? -EIO : ret;
}

static void __exit cryptobench_exit(void)
{
}

module_init(cryptobench_init);
module_exit(cryptobench_exit);

MODULE_DESCRIPTION("SMB signing primitives: correctness and cost");
MODULE_LICENSE("GPL");
