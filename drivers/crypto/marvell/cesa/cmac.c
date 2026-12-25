// SPDX-License-Identifier: GPL-2.0-only
/*
 * CMAC(AES) on top of the CESA's AES-CBC mode.
 *
 * A CMAC is the last ciphertext block of an AES-CBC encryption with a zero IV
 * whose last plaintext block has been XORed with a subkey. After a CBC operation
 * the engine leaves the last ciphertext block at the IV pointer in its SRAM, from
 * where the next operation picks it up. So the message only ever has to travel
 * from DRAM to the SRAM, the ciphertext is overwritten there by the next chunk,
 * and a single transfer at the end returns the MAC.
 *
 * A TDMA chain for a large message has many descriptors: at least one transfer,
 * one descriptor copy and one launch for every 1920 bytes. Taking each of them
 * from a coherent DMA pool, as the other algorithms do, costs a good part of the
 * CPU time the engine is supposed to save on a CPU without coherent DMA. The
 * bulk of the chain is therefore written to normal cached pages, which are then
 * handed to the device as a whole. Only the first and the last descriptor are
 * regular ones, which is all the TDMA core needs to track a request:
 *
 *   regular: accelerator descriptor + key + IV -> SRAM
 *   pages:   [accelerator descriptor], data..., launch     for each chunk
 *   regular: SRAM -> result
 */

#include <crypto/aes.h>
#include <crypto/b128ops.h>
#include <crypto/scatterwalk.h>
#include <crypto/utils.h>
#include <linux/dma-mapping.h>
#include <linux/moduleparam.h>
#include <linux/scatterlist.h>

#include "cesa.h"

/*
 * Setting up the engine, the interrupt and two context switches cost more than
 * a few hundred bytes of AES in software.
 */
static unsigned int cmac_min_len = 512;
module_param(cmac_min_len, uint, 0644);
MODULE_PARM_DESC(cmac_min_len,
		 "Process shorter cmac(aes) requests in software (bytes)");

struct mv_cesa_cmac_ctx {
	struct mv_cesa_ctx base;
	u32 cfg;
	__le32 key[AES_MAX_KEY_SIZE / sizeof(__le32)];
	be128 subkeys[2];
};

/* The part of a TDMA descriptor the engine reads */
struct mv_cesa_cmac_desc {
	__le32 byte_cnt;
	__le32 src;
	__le32 dst;
	__le32 next_dma;
};

#define CESA_CMAC_DESCS	(PAGE_SIZE / sizeof(struct mv_cesa_cmac_desc) - 1)

/**
 * struct mv_cesa_cmac_page - page of TDMA descriptors
 * @desc:	descriptors
 * @next:	next page of the same request
 * @dma:	DMA address of this page
 */
struct mv_cesa_cmac_page {
	struct mv_cesa_cmac_desc desc[CESA_CMAC_DESCS];
	struct mv_cesa_cmac_page *next;
	dma_addr_t dma;
};

/**
 * struct mv_cesa_cmac_data - data at the start of the first descriptor page
 * @full:	accelerator descriptor for a chunk that fills the SRAM
 * @last:	accelerator descriptor for the last chunk
 * @block:	last block of the message, padded and XORed with the subkey
 */
struct mv_cesa_cmac_data {
	struct mv_cesa_sec_accel_desc full;
	struct mv_cesa_sec_accel_desc last;
	u8 block[AES_BLOCK_SIZE];
};

#define CESA_CMAC_DATA_DESCS						\
	DIV_ROUND_UP(sizeof(struct mv_cesa_cmac_data),			\
		     sizeof(struct mv_cesa_cmac_desc))

/**
 * struct mv_cesa_cmac_req - CMAC request
 * @base:	type independent request information
 * @state:	last ciphertext block
 * @pages:	descriptor pages
 * @src_nents:	number of entries in the scatterlist
 * @len:	number of message bytes the engine reads from the scatterlist
 * @last:	whether this is the end of the message
 * @done:	the engine has delivered the result
 */
struct mv_cesa_cmac_req {
	struct mv_cesa_req base;
	u8 state[AES_BLOCK_SIZE] __aligned(4);
	struct mv_cesa_cmac_page *pages;
	int src_nents;
	unsigned int len;
	bool last;
	bool done;
};

/**
 * struct mv_cesa_cmac_iter - state while writing the descriptor pages
 * @page:	current page
 * @idx:	next free descriptor in @page
 * @data:	accelerator descriptors and last block
 * @data_dma:	DMA address of @data
 * @sram_dma:	DMA address of the SRAM
 * @left:	bytes left to process, including the current chunk
 * @chunk:	size of the current chunk
 * @fill:	bytes of the current chunk that have been added
 * @first:	the current chunk is the first one
 */
struct mv_cesa_cmac_iter {
	struct mv_cesa_cmac_page *page;
	unsigned int idx;
	struct mv_cesa_cmac_data *data;
	dma_addr_t data_dma;
	dma_addr_t sram_dma;
	unsigned int left;
	unsigned int chunk;
	unsigned int fill;
	bool first;
};

static struct mv_cesa_cmac_page *mv_cesa_cmac_alloc_page(gfp_t gfp)
{
	struct mv_cesa_cmac_page *page;

	BUILD_BUG_ON(sizeof(*page) > PAGE_SIZE);

	page = (void *)__get_free_page(gfp);
	if (!page)
		return NULL;

	page->next = NULL;
	page->dma = dma_map_single_attrs(cesa_dev->dev, page, PAGE_SIZE,
					 DMA_TO_DEVICE, DMA_ATTR_SKIP_CPU_SYNC);
	if (dma_mapping_error(cesa_dev->dev, page->dma)) {
		free_page((unsigned long)page);
		return NULL;
	}

	return page;
}

static void mv_cesa_cmac_free_pages(struct mv_cesa_cmac_req *creq)
{
	struct mv_cesa_cmac_page *page = creq->pages, *next;

	/* Together with the message this would reveal the subkey */
	if (page)
		memzero_explicit(((struct mv_cesa_cmac_data *)page)->block,
				 AES_BLOCK_SIZE);

	/*
	 * An engine that does not stop may still follow these descriptors. Its
	 * writes would go wherever the next user of the page points them, so
	 * rather lose the memory. This happens once, see mv_cesa_kill_engine().
	 */
	if (page && creq->base.engine && creq->base.engine->stuck)
		page = NULL;

	for (; page; page = next) {
		next = page->next;
		dma_unmap_single_attrs(cesa_dev->dev, page->dma, PAGE_SIZE,
				       DMA_TO_DEVICE, DMA_ATTR_SKIP_CPU_SYNC);
		free_page((unsigned long)page);
	}
	creq->pages = NULL;
}

/*
 * Append a descriptor. Its next pointer is set to the following one right away,
 * the caller corrects that for the very last one.
 */
static int mv_cesa_cmac_add_desc(struct mv_cesa_cmac_iter *iter, u32 byte_cnt,
				 dma_addr_t src, dma_addr_t dst, gfp_t gfp)
{
	struct mv_cesa_cmac_page *page = iter->page;
	struct mv_cesa_cmac_desc *desc;

	if (iter->idx == CESA_CMAC_DESCS) {
		page->next = mv_cesa_cmac_alloc_page(gfp);
		if (!page->next)
			return -ENOMEM;

		page->desc[iter->idx - 1].next_dma =
			cpu_to_le32(page->next->dma);
		page = page->next;
		iter->page = page;
		iter->idx = 0;
	}

	desc = &page->desc[iter->idx++];
	desc->byte_cnt = cpu_to_le32(byte_cnt);
	desc->src = cpu_to_le32(src);
	desc->dst = cpu_to_le32(dst);
	desc->next_dma = cpu_to_le32(page->dma +
				     iter->idx * sizeof(*desc));

	return 0;
}

static int mv_cesa_cmac_add_transfer(struct mv_cesa_cmac_iter *iter,
				     dma_addr_t src, unsigned int sram_off,
				     unsigned int len, gfp_t gfp)
{
	return mv_cesa_cmac_add_desc(iter, len | BIT(31), src,
				     iter->sram_dma + sram_off, gfp);
}

/* Determine the size of the next chunk and load its accelerator descriptor */
static int mv_cesa_cmac_start_chunk(struct mv_cesa_cmac_iter *iter, gfp_t gfp)
{
	dma_addr_t sa = iter->data_dma;
	bool first = iter->first;

	iter->first = false;
	iter->chunk = min(iter->left, CESA_SA_SRAM_PAYLOAD_SIZE);
	if (iter->chunk == iter->left) {
		sa += offsetof(struct mv_cesa_cmac_data, last);
	} else {
		/* The first one came along with the key and the IV */
		if (first)
			return 0;
		sa += offsetof(struct mv_cesa_cmac_data, full);
	}

	return mv_cesa_cmac_add_transfer(iter, sa, CESA_SA_CFG_SRAM_OFFSET,
					 sizeof(struct mv_cesa_sec_accel_desc),
					 gfp);
}

/* Append part of the message, launching an operation whenever a chunk is full */
static int mv_cesa_cmac_add_data(struct mv_cesa_cmac_iter *iter,
				 dma_addr_t src, unsigned int len, gfp_t gfp)
{
	unsigned int n;
	int ret;

	while (len) {
		if (!iter->fill) {
			ret = mv_cesa_cmac_start_chunk(iter, gfp);
			if (ret)
				return ret;
		}

		n = min(len, iter->chunk - iter->fill);
		ret = mv_cesa_cmac_add_transfer(iter, src,
						CESA_SA_DATA_SRAM_OFFSET +
						iter->fill, n, gfp);
		if (ret)
			return ret;

		src += n;
		len -= n;
		iter->fill += n;
		if (iter->fill < iter->chunk)
			continue;

		/* A descriptor the TDMA does not own starts the accelerator */
		ret = mv_cesa_cmac_add_desc(iter, 0, 0, 0, gfp);
		if (ret)
			return ret;

		iter->left -= iter->chunk;
		iter->fill = 0;
	}

	return 0;
}

/* The end of the message: pad it if necessary and mix in the subkey */
static void mv_cesa_cmac_last_block(struct ahash_request *req, u8 *block)
{
	struct mv_cesa_cmac_ctx *ctx = crypto_ahash_ctx(crypto_ahash_reqtfm(req));
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);
	unsigned int len = req->nbytes - creq->len;
	be128 *subkey = &ctx->subkeys[0];

	if (len)
		memcpy_from_sglist(block, req->src, creq->len, len);
	if (len < AES_BLOCK_SIZE) {
		block[len] = 0x80;
		memset(block + len + 1, 0, AES_BLOCK_SIZE - len - 1);
		subkey = &ctx->subkeys[1];
	}
	crypto_xor(block, (u8 *)subkey, AES_BLOCK_SIZE);
}

static int mv_cesa_cmac_dma_init(struct ahash_request *req,
				 struct mv_cesa_engine *engine, gfp_t gfp)
{
	struct mv_cesa_cmac_ctx *ctx = crypto_ahash_ctx(crypto_ahash_reqtfm(req));
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);
	struct mv_cesa_req *basereq = &creq->base;
	struct mv_cesa_cmac_iter iter = { };
	struct mv_cesa_op_ctx tmpl = { };
	struct mv_cesa_cmac_page *page;
	struct mv_cesa_op_ctx *op;
	struct scatterlist *sg;
	unsigned int len = creq->len;
	int nents = 0, ret, i;

	mv_cesa_tdma_desc_iter_init(&basereq->chain);
	creq->pages = NULL;
	creq->src_nents = 0;
	creq->done = false;

	if (len) {
		creq->src_nents = sg_nents_for_len(req->src, len);
		if (creq->src_nents < 0)
			return creq->src_nents;

		nents = dma_map_sg(cesa_dev->dev, req->src, creq->src_nents,
				   DMA_TO_DEVICE);
		if (!nents)
			return -ENOMEM;
	}

	ret = -ENOMEM;
	creq->pages = mv_cesa_cmac_alloc_page(gfp);
	if (!creq->pages)
		goto err;

	iter.page = creq->pages;
	iter.idx = CESA_CMAC_DATA_DESCS;
	iter.data = (void *)creq->pages;
	iter.data_dma = creq->pages->dma;
	iter.sram_dma = engine->sram_dma;
	iter.left = len + (creq->last ? AES_BLOCK_SIZE : 0);
	iter.first = true;

	mv_cesa_set_op_cfg(&tmpl, ctx->cfg);
	mv_cesa_adjust_op(engine, &tmpl);
	mv_cesa_set_crypt_op_len(&tmpl, CESA_SA_SRAM_PAYLOAD_SIZE);
	memcpy(tmpl.ctx.skcipher.key, ctx->key, sizeof(ctx->key));
	memcpy(tmpl.ctx.skcipher.iv, creq->state, sizeof(creq->state));
	iter.data->full = tmpl.desc;

	op = mv_cesa_dma_add_op(&basereq->chain, &tmpl, false, gfp);
	memzero_explicit(&tmpl.ctx, sizeof(tmpl.ctx));
	if (IS_ERR(op)) {
		ret = PTR_ERR(op);
		goto err;
	}

	/*
	 * The engine ignores the MAC length for a cipher operation. It marks the
	 * descriptor of the last operation, which is in the SRAM next to the IV
	 * when the result is copied: see mv_cesa_cmac_complete().
	 */
	mv_cesa_set_crypt_op_len(&tmpl, iter.left % CESA_SA_SRAM_PAYLOAD_SIZE ?:
				 CESA_SA_SRAM_PAYLOAD_SIZE);
	mv_cesa_set_mac_op_total_len(&tmpl, 1);
	iter.data->last = tmpl.desc;

	for_each_sg(req->src, sg, nents, i) {
		unsigned int n = min(len, sg_dma_len(sg));

		ret = mv_cesa_cmac_add_data(&iter, sg_dma_address(sg), n, gfp);
		if (ret)
			goto err;
		len -= n;
	}

	if (creq->last) {
		mv_cesa_cmac_last_block(req, iter.data->block);
		ret = mv_cesa_cmac_add_data(&iter, iter.data_dma +
					    offsetof(struct mv_cesa_cmac_data,
						     block),
					    AES_BLOCK_SIZE, gfp);
		if (ret)
			goto err;
	}

	ret = mv_cesa_dma_add_result_op(&basereq->chain,
					CESA_SA_CFG_SRAM_OFFSET,
					CESA_SA_DATA_SRAM_OFFSET,
					CESA_TDMA_SRC_IN_SRAM, gfp);
	if (ret)
		goto err;
	basereq->chain.last->flags |= CESA_TDMA_END_OF_REQ;

	/* Put the pages between the first and the last descriptor */
	iter.page->desc[iter.idx - 1].next_dma =
		cpu_to_le32(basereq->chain.last->cur_dma);
	basereq->chain.first->next_dma =
		cpu_to_le32(creq->pages->dma +
			    CESA_CMAC_DATA_DESCS *
			    sizeof(struct mv_cesa_cmac_desc));

	for (page = creq->pages; page; page = page->next)
		dma_sync_single_for_device(cesa_dev->dev, page->dma,
					   page == iter.page ?
					   iter.idx * sizeof(page->desc[0]) :
					   sizeof(page->desc),
					   DMA_TO_DEVICE);

	basereq->engine = engine;
	mv_cesa_dma_prepare(basereq, engine);

	return 0;

err:
	mv_cesa_dma_cleanup(basereq);
	mv_cesa_cmac_free_pages(creq);
	if (creq->src_nents)
		dma_unmap_sg(cesa_dev->dev, req->src, creq->src_nents,
			     DMA_TO_DEVICE);

	return ret;
}

static void mv_cesa_cmac_cleanup(struct ahash_request *req)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);

	if (creq->src_nents)
		dma_unmap_sg(cesa_dev->dev, req->src, creq->src_nents,
			     DMA_TO_DEVICE);
	mv_cesa_dma_cleanup(&creq->base);
	mv_cesa_cmac_free_pages(creq);
	atomic_sub(creq->len, &creq->base.engine->load);
}

/* Do the same as the engine would, starting from the same state */
static int mv_cesa_cmac_software(struct ahash_request *req)
{
	HASH_FBREQ_ON_STACK(fbreq, req);
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);
	int ret;

	ret = crypto_ahash_import_core(fbreq, creq->state);
	if (ret)
		goto out;

	if (creq->last) {
		ret = crypto_ahash_finup(fbreq);
		goto out;
	}

	/*
	 * The hash API always holds back at least one byte for the final
	 * operation. The one it held back here is the next byte in the
	 * scatterlist, let it do the same with the fallback.
	 */
	fbreq->nbytes = creq->len + 1;
	ret = crypto_ahash_update(fbreq);
	if (!ret)
		ret = crypto_ahash_export_core(fbreq, creq->state);
out:
	HASH_REQUEST_ZERO(fbreq);
	return ret;
}

static void mv_cesa_cmac_step(struct crypto_async_request *req)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(ahash_request_cast(req));

	mv_cesa_dma_step(&creq->base);
}

static int mv_cesa_cmac_process(struct crypto_async_request *req, u32 status)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(ahash_request_cast(req));

	/* A request the engine failed to process is not lost, see below */
	creq->done = !mv_cesa_dma_process(&creq->base, status);

	return 0;
}

static void mv_cesa_cmac_complete(struct crypto_async_request *req)
{
	struct ahash_request *ahashreq = ahash_request_cast(req);
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(ahashreq);
	struct mv_cesa_op_ctx *op = creq->base.chain.last->op;

	/*
	 * The result is copied together with the descriptor of the operation
	 * that produced it. If that is not the last one, the engine did not
	 * finish the chain. Never use such a result.
	 */
	if (!(op->desc.mac_src_p & CESA_SA_DESC_MAC_TOTAL_LEN_MSK))
		creq->done = false;

	if (!creq->done)
		return;

	if (creq->last)
		memcpy(ahashreq->result, op->ctx.skcipher.iv, AES_BLOCK_SIZE);
	else
		memcpy(creq->state, op->ctx.skcipher.iv, AES_BLOCK_SIZE);
}

static void mv_cesa_cmac_req_cleanup(struct crypto_async_request *req)
{
	mv_cesa_cmac_cleanup(ahash_request_cast(req));
}

static int mv_cesa_cmac_result(struct crypto_async_request *req)
{
	struct ahash_request *ahashreq = ahash_request_cast(req);
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(ahashreq);
	int ret;

	if (!creq->done) {
		dev_warn_ratelimited(cesa_dev->dev,
				     "cmac(aes) failed, using software\n");
		ret = mv_cesa_cmac_software(ahashreq);
		if (ret)
			return ret;
	}

	return creq->last ? 0 : ahashreq->nbytes - creq->len;
}

static const struct mv_cesa_req_ops mv_cesa_cmac_req_ops = {
	.step = mv_cesa_cmac_step,
	.process = mv_cesa_cmac_process,
	.cleanup = mv_cesa_cmac_req_cleanup,
	.complete = mv_cesa_cmac_complete,
	.result = mv_cesa_cmac_result,
};

static int mv_cesa_cmac_queue_req(struct ahash_request *req)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);
	gfp_t gfp = (req->base.flags & CRYPTO_TFM_REQ_MAY_SLEEP) ?
		    GFP_KERNEL : GFP_ATOMIC;
	struct mv_cesa_engine *engine;
	int ret;

	if (req->nbytes < READ_ONCE(cmac_min_len))
		goto software;

	engine = mv_cesa_select_engine(creq->len);
	ret = -EIO;
	if (!READ_ONCE(engine->dead))
		ret = mv_cesa_cmac_dma_init(req, engine, gfp);
	if (ret) {
		atomic_sub(creq->len, &engine->load);
		goto software;
	}

	ret = mv_cesa_queue_req(&req->base, &creq->base);
	if (!mv_cesa_req_needs_cleanup(&req->base, ret))
		return ret;

	mv_cesa_cmac_cleanup(req);

software:
	ret = mv_cesa_cmac_software(req);
	if (ret)
		return ret;

	return creq->last ? 0 : req->nbytes - creq->len;
}

static int mv_cesa_cmac_init(struct ahash_request *req)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);

	memset(creq, 0, sizeof(*creq));

	return 0;
}

static int mv_cesa_cmac_update(struct ahash_request *req)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);

	creq->last = false;
	creq->len = round_down(req->nbytes, AES_BLOCK_SIZE);

	return mv_cesa_cmac_queue_req(req);
}

static int mv_cesa_cmac_finup(struct ahash_request *req)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);

	/* The last block may be a full one, it is never processed as it is */
	creq->last = true;
	creq->len = req->nbytes ?
		    round_down(req->nbytes - 1, AES_BLOCK_SIZE) : 0;

	return mv_cesa_cmac_queue_req(req);
}

static int mv_cesa_cmac_digest(struct ahash_request *req)
{
	return mv_cesa_cmac_init(req) ?: mv_cesa_cmac_finup(req);
}

static int mv_cesa_cmac_export(struct ahash_request *req, void *out)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);

	memcpy(out, creq->state, sizeof(creq->state));

	return 0;
}

static int mv_cesa_cmac_import(struct ahash_request *req, const void *in)
{
	struct mv_cesa_cmac_req *creq = ahash_request_ctx(req);

	mv_cesa_cmac_init(req);
	memcpy(creq->state, in, sizeof(creq->state));

	return 0;
}

static void mv_cesa_cmac_mul_by_x(be128 *y, const be128 *x)
{
	u64 a = be64_to_cpu(x->a);
	u64 b = be64_to_cpu(x->b);

	y->a = cpu_to_be64((a << 1) | (b >> 63));
	y->b = cpu_to_be64((b << 1) ^ ((a >> 63) ? 0x87 : 0));
}

static int mv_cesa_cmac_setkey(struct crypto_ahash *tfm, const u8 *key,
			       unsigned int len)
{
	struct mv_cesa_cmac_ctx *ctx = crypto_ahash_ctx(tfm);
	struct crypto_aes_ctx aes;
	be128 l = { };
	int ret;

	ret = aes_expandkey(&aes, key, len);
	if (ret)
		return ret;

	aes_encrypt(&aes, (u8 *)&l, (u8 *)&l);
	mv_cesa_cmac_mul_by_x(&ctx->subkeys[0], &l);
	mv_cesa_cmac_mul_by_x(&ctx->subkeys[1], &ctx->subkeys[0]);

	memset(ctx->key, 0, sizeof(ctx->key));
	memcpy(ctx->key, key, len);
	ctx->cfg = CESA_SA_DESC_CFG_OP_CRYPT_ONLY | CESA_SA_DESC_CFG_CRYPTM_AES |
		   CESA_SA_DESC_CFG_CRYPTCM_CBC | CESA_SA_DESC_CFG_DIR_ENC;
	if (len == AES_KEYSIZE_192)
		ctx->cfg |= CESA_SA_DESC_CFG_AES_LEN_192;
	else if (len == AES_KEYSIZE_256)
		ctx->cfg |= CESA_SA_DESC_CFG_AES_LEN_256;

	memzero_explicit(&aes, sizeof(aes));
	memzero_explicit(&l, sizeof(l));

	return 0;
}

static int mv_cesa_cmac_init_tfm(struct crypto_ahash *tfm)
{
	struct mv_cesa_cmac_ctx *ctx = crypto_ahash_ctx(tfm);

	ctx->base.ops = &mv_cesa_cmac_req_ops;

	return 0;
}

struct ahash_alg mv_cesa_cmac_aes_alg = {
	.init = mv_cesa_cmac_init,
	.update = mv_cesa_cmac_update,
	.finup = mv_cesa_cmac_finup,
	.digest = mv_cesa_cmac_digest,
	.export = mv_cesa_cmac_export,
	.import = mv_cesa_cmac_import,
	.setkey = mv_cesa_cmac_setkey,
	.init_tfm = mv_cesa_cmac_init_tfm,
	.halg = {
		.digestsize = AES_BLOCK_SIZE,
		.statesize = AES_BLOCK_SIZE,
		.base = {
			.cra_name = "cmac(aes)",
			.cra_driver_name = "mv-cmac-aes",
			.cra_priority = 300,
			.cra_flags = CRYPTO_ALG_ASYNC |
				     CRYPTO_ALG_ALLOCATES_MEMORY |
				     CRYPTO_ALG_KERN_DRIVER_ONLY |
				     CRYPTO_ALG_NEED_FALLBACK |
				     CRYPTO_AHASH_ALG_BLOCK_ONLY |
				     CRYPTO_AHASH_ALG_FINAL_NONZERO,
			.cra_blocksize = AES_BLOCK_SIZE,
			.cra_ctxsize = sizeof(struct mv_cesa_cmac_ctx),
			.cra_reqsize = sizeof(struct mv_cesa_cmac_req),
			.cra_module = THIS_MODULE,
		}
	}
};
