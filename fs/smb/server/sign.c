// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Signing of SMB3 messages
 *
 * An AES-CMAC cannot be computed in parallel, and on a CPU without AES
 * instructions it takes more time than everything else ksmbd does with a
 * message. If there is a crypto engine, let it do the work and sleep meanwhile.
 * The workqueue then runs other requests, so that the CPU reads files and sends
 * responses while the engine works through a queue of messages.
 */

#include <crypto/aes.h>
#include <crypto/hash.h>
#include <crypto/utils.h>
#include <linux/highmem.h>
#include <linux/mm.h>
#include <linux/moduleparam.h>
#include <linux/scatterlist.h>
#include <linux/slab.h>
#include <linux/uio.h>

#include "glob.h"
#include "sign.h"

static bool sign_offload = true;
module_param(sign_offload, bool, 0644);
MODULE_PARM_DESC(sign_offload,
		 "Sign large messages with a crypto engine if there is one (default: Y)");

static unsigned int sign_check = 64;
module_param(sign_check, uint, 0644);
MODULE_PARM_DESC(sign_check,
		 "Compare this many more signatures from the engine with software (default: 64)");

/*
 * Handing a message to an engine and waiting for it takes about as much CPU time
 * as signing 1 KB in software.
 */
#define KSMBD_ASYNC_SIGN_MIN	SZ_2K

/*
 * Messages that can be with the engine at the same time. One is processed, the
 * others keep it busy while their successors are read, received or sent.
 */
#define KSMBD_MAX_ASYNC_SIGN	8

struct sign_ctx {
	struct list_head	list;
	struct ahash_request	*hash_req;
	struct crypto_wait	wait;
	struct scatterlist	*sg;
	unsigned int		sg_cnt;
	u8			key[AES_KEYSIZE_128];
	bool			key_set;
};

struct sign_pool {
	int			(*init_ctx)(struct sign_ctx *ctx);
	void			(*exit_ctx)(struct sign_ctx *ctx);
	unsigned int		max;

	spinlock_t		lock;
	unsigned int		cnt;
	bool			unavailable;
	struct list_head	idle;
	wait_queue_head_t	wait;
};

static int cmac_init_ctx(struct sign_ctx *ctx)
{
	struct crypto_ahash *tfm;

	/* The shash API is the better choice for synchronous implementations */
	tfm = crypto_alloc_ahash("cmac(aes)", CRYPTO_ALG_ASYNC,
				 CRYPTO_ALG_ASYNC);
	if (IS_ERR(tfm))
		return PTR_ERR(tfm);

	ctx->hash_req = ahash_request_alloc(tfm, KSMBD_DEFAULT_GFP);
	if (!ctx->hash_req) {
		crypto_free_ahash(tfm);
		return -ENOMEM;
	}

	return 0;
}

static void cmac_exit_ctx(struct sign_ctx *ctx)
{
	struct crypto_ahash *tfm = crypto_ahash_reqtfm(ctx->hash_req);

	ahash_request_free(ctx->hash_req);
	crypto_free_ahash(tfm);
}

static struct sign_pool cmac_pool = {
	.init_ctx	= cmac_init_ctx,
	.exit_ctx	= cmac_exit_ctx,
};

static struct sign_ctx *sign_ctx_alloc(struct sign_pool *pool)
{
	struct sign_ctx *ctx;
	int rc;

	ctx = kzalloc(sizeof(*ctx), KSMBD_DEFAULT_GFP);
	if (!ctx)
		return NULL;

	rc = pool->init_ctx(ctx);
	if (rc) {
		/*
		 * There is none, or it failed its self test. Looking for it is
		 * slow, do not repeat that for every message.
		 */
		if (rc != -ENOMEM)
			WRITE_ONCE(pool->unavailable, true);
		kfree(ctx);
		return NULL;
	}
	crypto_init_wait(&ctx->wait);

	return ctx;
}

static struct sign_ctx *sign_ctx_get(struct sign_pool *pool)
{
	struct sign_ctx *ctx;

	while (1) {
		if (READ_ONCE(pool->unavailable))
			return NULL;

		spin_lock(&pool->lock);
		ctx = list_first_entry_or_null(&pool->idle, struct sign_ctx,
					       list);
		if (ctx) {
			list_del(&ctx->list);
			spin_unlock(&pool->lock);
			return ctx;
		}
		if (pool->cnt < pool->max) {
			pool->cnt++;
			spin_unlock(&pool->lock);
			break;
		}
		spin_unlock(&pool->lock);
		/* Not only for an idle one: those that exist may be given up */
		wait_event(pool->wait, READ_ONCE(pool->unavailable) ||
				       !list_empty(&pool->idle) ||
				       READ_ONCE(pool->cnt) < pool->max);
	}

	ctx = sign_ctx_alloc(pool);
	if (!ctx) {
		spin_lock(&pool->lock);
		pool->cnt--;
		spin_unlock(&pool->lock);
		wake_up(&pool->wait);
	}

	return ctx;
}

static void sign_ctx_put(struct sign_pool *pool, struct sign_ctx *ctx)
{
	/* The last one used is the most likely to have the right key */
	spin_lock(&pool->lock);
	list_add(&ctx->list, &pool->idle);
	spin_unlock(&pool->lock);
	wake_up(&pool->wait);
}

/* Whether @page continues the memory @sg describes */
static bool sign_sg_can_extend(struct scatterlist *sg, struct page *page)
{
	unsigned int end = sg->offset + sg->length;

	return !offset_in_page(end) &&
	       sg_page(sg) + (end >> PAGE_SHIFT) == page &&
	       page_to_phys(sg_page(sg)) + end == page_to_phys(page);
}

/*
 * Describe the message in ctx->sg.
 * Returns its length or an error.
 */
static ssize_t sign_init_sg(struct sign_ctx *ctx, struct kvec *iov, int n_vec)
{
	unsigned int cnt = 0;
	struct scatterlist *sg = NULL;
	ssize_t total = 0;
	int i;

	for (i = 0; i < n_vec; i++) {
		if (is_vmalloc_addr(iov[i].iov_base))
			cnt += DIV_ROUND_UP(offset_in_page(iov[i].iov_base) +
					    iov[i].iov_len, PAGE_SIZE);
		else
			cnt++;
	}

	if (cnt > ctx->sg_cnt) {
		kvfree(ctx->sg);
		ctx->sg_cnt = 0;
		ctx->sg = kvmalloc_array(cnt, sizeof(*ctx->sg),
					 KSMBD_DEFAULT_GFP);
		if (!ctx->sg)
			return -ENOMEM;
		ctx->sg_cnt = cnt;
	}
	sg_init_table(ctx->sg, cnt);

	for (i = 0; i < n_vec; i++) {
		void *data = iov[i].iov_base;
		size_t len = iov[i].iov_len;

		total += len;
		if (len && !is_vmalloc_addr(data)) {
			sg = sg ? sg_next(sg) : ctx->sg;
			sg_set_buf(sg, data, len);
			continue;
		}

		while (len) {
			unsigned int offset = offset_in_page(data);
			size_t n = min(len, PAGE_SIZE - offset);
			struct page *page = vmalloc_to_page(data);

			/*
			 * The page is going to be read by a device and through the
			 * linear mapping. If the data cache is indexed or tagged
			 * by virtual addresses, this makes the data visible to
			 * them. Do it for one page at a time, on some ARM CPUs
			 * the size is ignored. The linear mapping may have been
			 * read before, for an earlier part of a compound.
			 */
			flush_kernel_vmap_range(data - offset, PAGE_SIZE);
			flush_dcache_page(page);

			/* Each entry costs time, and pages are often contiguous */
			if (sg && !offset && sign_sg_can_extend(sg, page)) {
				sg->length += n;
			} else {
				sg = sg ? sg_next(sg) : ctx->sg;
				sg_set_page(sg, page, n, offset);
			}
			data += n;
			len -= n;
		}
	}
	if (!sg)
		return -EINVAL;
	sg_mark_end(sg);

	return total;
}

/**
 * ksmbd_sign_cmac_async() - compute an AES-CMAC with a crypto engine
 * @key:	signing key
 * @iov:	message
 * @n_vec:	number of entries in @iov
 * @sig:	where to store the signature
 *
 * Sleeps until the signature is there.
 *
 * Return:	0 on success, an error if there is no engine, the message is not
 *		worth it or something went wrong. The caller has to compute the
 *		signature itself in this case.
 */
int ksmbd_sign_cmac_async(const char *key, struct kvec *iov, int n_vec,
			  char *sig)
{
	struct crypto_ahash *tfm;
	struct sign_ctx *ctx;
	size_t total = 0;
	ssize_t len;
	int rc, i;

	for (i = 0; i < n_vec; i++)
		total += iov[i].iov_len;
	if (total < KSMBD_ASYNC_SIGN_MIN || !READ_ONCE(sign_offload))
		return -EOPNOTSUPP;

	ctx = sign_ctx_get(&cmac_pool);
	if (!ctx)
		return -ENOENT;
	tfm = crypto_ahash_reqtfm(ctx->hash_req);

	len = sign_init_sg(ctx, iov, n_vec);
	if (len < 0) {
		rc = len;
		goto out;
	}

	if (!ctx->key_set || crypto_memneq(ctx->key, key, sizeof(ctx->key))) {
		rc = crypto_ahash_setkey(tfm, key, sizeof(ctx->key));
		ctx->key_set = !rc;
		if (rc)
			goto out;
		memcpy(ctx->key, key, sizeof(ctx->key));
	}

	ahash_request_set_callback(ctx->hash_req, CRYPTO_TFM_REQ_MAY_BACKLOG |
				   CRYPTO_TFM_REQ_MAY_SLEEP,
				   crypto_req_done, &ctx->wait);
	ahash_request_set_crypt(ctx->hash_req, ctx->sg, sig, len);
	rc = crypto_wait_req(crypto_ahash_digest(ctx->hash_req), &ctx->wait);
	if (rc)
		pr_warn_ratelimited("%s failed to sign: %d\n",
				    crypto_ahash_driver_name(tfm), rc);
out:
	sign_ctx_put(&cmac_pool, ctx);
	return rc;
}

/* Whether to compute a signature that came from the engine in software as well */
bool ksmbd_sign_check_due(void)
{
	unsigned int left = READ_ONCE(sign_check);

	/* It does not matter if two messages count as one */
	if (left)
		WRITE_ONCE(sign_check, left - 1);
	return left;
}

/* The engine and software do not agree: do without the engine */
void ksmbd_sign_engine_wrong(void)
{
	WRITE_ONCE(cmac_pool.unavailable, true);
	wake_up(&cmac_pool.wait);
	pr_err("the crypto engine computed a wrong signature, not using it anymore\n");
}

static void sign_pool_init(struct sign_pool *pool, unsigned int max)
{
	spin_lock_init(&pool->lock);
	INIT_LIST_HEAD(&pool->idle);
	init_waitqueue_head(&pool->wait);
	pool->max = max;
	pool->cnt = 0;
	pool->unavailable = false;
}

static void sign_pool_exit(struct sign_pool *pool)
{
	struct sign_ctx *ctx, *tmp;

	list_for_each_entry_safe(ctx, tmp, &pool->idle, list) {
		list_del(&ctx->list);
		pool->exit_ctx(ctx);
		kvfree(ctx->sg);
		kfree_sensitive(ctx);
	}
}

void ksmbd_sign_init(void)
{
	sign_pool_init(&cmac_pool, KSMBD_MAX_ASYNC_SIGN);
}

void ksmbd_sign_exit(void)
{
	sign_pool_exit(&cmac_pool);
}
