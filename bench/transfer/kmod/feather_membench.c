// SPDX-License-Identifier: GPL-2.0-only
/*
 * feather_membench - what the building blocks of a file copy cost on this CPU
 *
 * Load the module and read /proc/feather_membench, that runs all tests (a few
 * seconds, the machine is busy meanwhile). It only touches memory it has
 * allocated itself.
 *
 *   MB/s   = 1000000 bytes per second
 *   ns/op  = per call, loop overhead included
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt
#include <linux/bvec.h>
#include <linux/completion.h>
#include <linux/dma-mapping.h>
#include <linux/dmaengine.h>
#include <linux/etherdevice.h>
#include <linux/highmem.h>
#include <linux/ktime.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/platform_device.h>
#include <linux/proc_fs.h>
#include <linux/random.h>
#include <linux/seq_file.h>
#include <linux/skbuff.h>
#include <linux/slab.h>
#include <linux/utsname.h>
#include <linux/vmalloc.h>
#include <net/checksum.h>

#define ORDER	10			/* 4 MiB, 16 times the L2 cache */
#define AREA	(PAGE_SIZE << ORDER)
#define MIN_NS	(40 * NSEC_PER_MSEC)

static struct platform_device *pdev;
static struct page *src_pages, *dst_pages;
static u8 *src, *dst;

/* Run @op with i = 0, 1, 2 ... until MIN_NS have passed, @r = ns per 1000 calls */
#define BENCH(r, op) do {						\
	u64 __t0, __t = 0; u32 i = 0, __j;				\
	cond_resched();							\
	__t0 = ktime_get_ns();						\
	do {								\
		for (__j = 0; __j < 64; __j++, i++) { op; }		\
		__t = ktime_get_ns() - __t0;				\
	} while (__t < MIN_NS);						\
	r = div_u64(__t * 1000, i);					\
} while (0)

static void row_op(struct seq_file *m, const char *name, u64 ps)
{
	seq_printf(m, "%-46s %8llu.%02llu ns/op\n", name, div_u64(ps, 1000),
		   div_u64(ps - div_u64(ps, 1000) * 1000, 10));
}

static void row_mb(struct seq_file *m, const char *name, size_t bytes, u64 ps)
{
	/* bytes per ps/1000 ns -> MB/s */
	seq_printf(m, "%-46s %8llu MB/s\n", name,
		   div64_u64((u64)bytes * 1000 * 1000, ps ?: 1));
}

/* ---- copy loops: whole cache lines, different prefetch distances ---- */
#define COPY_LDM(name, pldstr)						\
static noinline void name(void *d, const void *s, size_t n)		\
{									\
	asm volatile(							\
	"1:	" pldstr "\n"						\
	"	ldmia	%1!, {r3, r4, r5, r6}\n"			\
	"	ldmia	%1!, {r8, r9, r10, ip}\n"			\
	"	subs	%2, %2, #32\n"					\
	"	stmia	%0!, {r3, r4, r5, r6, r8, r9, r10, ip}\n"	\
	"	bgt	1b\n"						\
	: "+r" (d), "+r" (s), "+r" (n) : :				\
	"r3", "r4", "r5", "r6", "r8", "r9", "r10", "ip", "cc", "memory"); \
}
#define COPY_LDRD(name, pldstr)						\
static noinline void name(void *d, const void *s, size_t n)		\
{									\
	asm volatile(							\
	"1:	" pldstr "\n"						\
	"	ldrd	r4, r5, [%1], #8\n"				\
	"	ldrd	r8, r9, [%1], #8\n"				\
	"	subs	%2, %2, #32\n"					\
	"	strd	r4, r5, [%0], #8\n"				\
	"	strd	r8, r9, [%0], #8\n"				\
	"	ldrd	r4, r5, [%1], #8\n"				\
	"	ldrd	r8, r9, [%1], #8\n"				\
	"	strd	r4, r5, [%0], #8\n"				\
	"	strd	r8, r9, [%0], #8\n"				\
	"	bgt	1b\n"						\
	: "+r" (d), "+r" (s), "+r" (n) : :				\
	"r4", "r5", "r8", "r9", "cc", "memory");			\
}
#ifdef CONFIG_ARM
COPY_LDM(ldm_nopld, "nop")
COPY_LDM(ldm_pld64, "pld [%1, #64]")
COPY_LDM(ldm_pld96, "pld [%1, #96]")
COPY_LDM(ldm_pld128, "pld [%1, #128]")
COPY_LDM(ldm_pld192, "pld [%1, #192]")
COPY_LDM(ldm_pld256, "pld [%1, #256]")
COPY_LDM(ldm_pld384, "pld [%1, #384]")
COPY_LDRD(ldrd_nopld, "nop")
COPY_LDRD(ldrd_pld128, "pld [%1, #128]")
COPY_LDRD(ldrd_pld256, "pld [%1, #256]")
static const struct { const char *name; void (*fn)(void *, const void *, size_t); } copies[] = {
	{ "ldm/stm, no prefetch", ldm_nopld },
	{ "ldm/stm, prefetch 64", ldm_pld64 },
	{ "ldm/stm, prefetch 96", ldm_pld96 },
	{ "ldm/stm, prefetch 128", ldm_pld128 },
	{ "ldm/stm, prefetch 192", ldm_pld192 },
	{ "ldm/stm, prefetch 256", ldm_pld256 },
	{ "ldm/stm, prefetch 384", ldm_pld384 },
	{ "ldrd/strd, no prefetch", ldrd_nopld },
	{ "ldrd/strd, prefetch 128", ldrd_pld128 },
	{ "ldrd/strd, prefetch 256", ldrd_pld256 },
};
#endif

/* Position for the i-th buffer of @step bytes, going through the whole area */
static inline size_t at(u32 i, size_t step)
{
	return (size_t)(i % (u32)(AREA / step - 1)) * step;
}

static void test_copy(struct seq_file *m)
{
	void *v = vmalloc(SZ_1M);
	u64 ps;
	int c;

	seq_puts(m, "\n== Copies, source and destination not in any cache ==\n");
	BENCH(ps, memcpy(dst + at(i, 4096), src + at(i, 4096), 4096));
	row_mb(m, "memcpy 4096", 4096, ps);
	BENCH(ps, memcpy(dst + at(i, 1448), src + at(i, 2048) + 64 + 52, 1448));
	row_mb(m, "memcpy 1448 (packet to page cache)", 1448, ps);
	BENCH(ps, memcpy(dst + at(i, 4096) + 2, src + at(i, 4096), 4094));
	row_mb(m, "memcpy 4094, not word aligned to each other", 4094, ps);
	if (v) {
		BENCH(ps, memcpy(v + (i % 256) * 4096, src + at(i, 4096), 4096));
		row_mb(m, "memcpy 4096 into vmalloc memory", 4096, ps);
	}
	BENCH(ps, memset(dst + at(i, 4096), 0, 4096));
	row_mb(m, "memset 4096", 4096, ps);
	BENCH(ps, csum_partial(src + at(i, 1448) + 4, 1444, 0));
	row_mb(m, "csum_partial 1444 (software checksum)", 1444, ps);
#ifdef CONFIG_ARM
	seq_puts(m, "\n== Candidates for a faster copy, 4096 bytes ==\n");
	for (c = 0; c < ARRAY_SIZE(copies); c++) {
		get_random_bytes(src, 4096);
		copies[c].fn(dst, src, 4096);
		if (memcmp(dst, src, 4096)) {
			seq_printf(m, "%s: WRONG RESULT\n", copies[c].name);
			continue;
		}
		/* The prefetch must not leave the area */
		BENCH(ps, copies[c].fn(dst + at(i, 4096), src + at(i, 4096), 4096));
		row_mb(m, copies[c].name, 4096, ps);
	}
#endif
	seq_puts(m, "\n== Buffers ==\n");
	vfree(v);
	BENCH(ps, vfree(__vmalloc(SZ_1M, GFP_KERNEL)));
	row_op(m, "vmalloc and vfree 1 MiB", ps);
	BENCH(ps, __free_page(alloc_page(GFP_KERNEL)));
	row_op(m, "alloc and free one page", ps);
}

static void test_dma(struct seq_file *m)
{
	struct device *dev = &pdev->dev;
	dma_addr_t coh_dma, a;
	u32 __iomem *io;
	void *coh, *hdr;
	u64 ps, base;

	seq_puts(m, "\n== Cache maintenance for DMA ==\n");
	BENCH(ps, a = dma_map_single(dev, src + at(i, 4096), 4096, DMA_TO_DEVICE);
	      dma_unmap_single(dev, a, 4096, DMA_TO_DEVICE));
	row_op(m, "to device, 4096 bytes, not in cache", ps);
	BENCH(base, memset(dst + at(i, 4096), i, 4096));
	BENCH(ps, memset(dst + at(i, 4096), i, 4096);
	      a = dma_map_single(dev, dst + at(i, 4096), 4096, DMA_TO_DEVICE);
	      dma_unmap_single(dev, a, 4096, DMA_TO_DEVICE));
	row_op(m, "to device, 4096 bytes, just written", ps - min(ps, base));
	BENCH(ps, a = dma_map_single(dev, dst + at(i, 4096), 4096, DMA_FROM_DEVICE));
	row_op(m, "from device, 4096 bytes, map", ps);
	base = ps;
	BENCH(ps, a = dma_map_single(dev, dst + at(i, 4096), 4096, DMA_FROM_DEVICE);
	      dma_unmap_single(dev, a, 4096, DMA_FROM_DEVICE));
	row_op(m, "from device, 4096 bytes, unmap", ps - min(ps, base));
	BENCH(ps, a = dma_map_single(dev, dst + at(i, 2048), 1600, DMA_FROM_DEVICE);
	      dma_unmap_single(dev, a, 1600, DMA_FROM_DEVICE));
	row_op(m, "from device, 1600 bytes, map and unmap (packet)", ps);

	coh = dma_alloc_coherent(dev, PAGE_SIZE, &coh_dma, GFP_KERNEL);
	hdr = kzalloc(PAGE_SIZE, GFP_KERNEL);
	if (!coh || !hdr)
		goto out;
	io = (u32 __force __iomem *)coh;

	seq_puts(m, "\n== Descriptor memory (coherent, uncached) ==\n");
	BENCH(ps, (void)READ_ONCE(((u32 *)coh)[i & 1023]));
	row_op(m, "read one word", ps);
	BENCH(ps, WRITE_ONCE(((u32 *)coh)[i & 1023], i));
	row_op(m, "write one word", ps);
	BENCH(ps, memcpy(coh + (i & 15) * 256, src, 54);
	      ((u16 *)(coh + (i & 15) * 256))[8] = i;
	      ((u16 *)(coh + (i & 15) * 256))[9] = i;
	      ((u32 *)(coh + (i & 15) * 256))[9] = i;
	      ((u16 *)(coh + (i & 15) * 256))[23] &= ~1);
	row_op(m, "TSO header in coherent memory", ps);
	a = dma_map_single(dev, hdr, PAGE_SIZE, DMA_TO_DEVICE);
	BENCH(ps, memcpy(hdr + (i & 15) * 256, src, 54);
	      ((u16 *)(hdr + (i & 15) * 256))[8] = i;
	      ((u16 *)(hdr + (i & 15) * 256))[9] = i;
	      ((u32 *)(hdr + (i & 15) * 256))[9] = i;
	      ((u16 *)(hdr + (i & 15) * 256))[23] &= ~1;
	      dma_sync_single_for_device(dev, a + (i & 15) * 256, 54, DMA_TO_DEVICE));
	row_op(m, "TSO header in cached memory (tso_cached_headers)", ps);
	dma_unmap_single(dev, a, PAGE_SIZE, DMA_TO_DEVICE);
out:
	kfree(hdr);
	if (coh)
		dma_free_coherent(dev, PAGE_SIZE, coh, coh_dma);
}

static int no_poll(struct napi_struct *n, int budget) { return 0; }

static void test_skb(struct seq_file *m)
{
	struct net_device *nd = alloc_netdev_dummy(0);
	struct napi_struct *napi = kzalloc(sizeof(*napi), GFP_KERNEL);
	u64 ps;

	if (!nd || !napi)
		goto out;
	netif_napi_add(nd, napi, no_poll);
	seq_puts(m, "\n== Receive buffers ==\n");
	local_bh_disable();
	BENCH(ps, dev_kfree_skb_any(netdev_alloc_skb(nd, 1536)));
	row_op(m, "netdev_alloc_skb and free", ps);
	BENCH(ps, napi_consume_skb(napi_alloc_skb(napi, 1536 + 32), 1));
	row_op(m, "napi_alloc_skb and free (rx_napi_skb)", ps);
	local_bh_enable();
	netif_napi_del(napi);
	synchronize_net();
out:
	kfree(napi);
	if (nd)
		free_netdev(nd);
}

static void xor_done(void *arg) { complete(arg); }

static void test_dmaengine(struct seq_file *m)
{
	static const unsigned int sizes[] = { 1448, 4096, 65536 };
	struct dma_chan *chan;
	dma_cap_mask_t mask;
	int s, n;

	seq_puts(m, "\n== Copy by the XOR/DMA engine ==\n");
	dma_cap_zero(mask);
	dma_cap_set(DMA_MEMCPY, mask);
	chan = dma_request_chan_by_mask(&mask);
	if (IS_ERR(chan)) {
		seq_puts(m, "no engine with memcpy\n");
		return;
	}
	for (s = 0; s < ARRAY_SIZE(sizes); s++) {
		struct device *dev = chan->device->dev;
		u64 cpu = 0, total = 0;

		for (n = 0; n < 256; n++) {
			struct dma_async_tx_descriptor *tx;
			DECLARE_COMPLETION_ONSTACK(done);
			dma_addr_t ds, dd;
			u64 t0, t1;

			t0 = ktime_get_ns();
			ds = dma_map_single(dev, src + at(n, 65536), sizes[s], DMA_TO_DEVICE);
			dd = dma_map_single(dev, dst + at(n, 65536), sizes[s], DMA_FROM_DEVICE);
			tx = dmaengine_prep_dma_memcpy(chan, dd, ds, sizes[s],
						       DMA_CTRL_ACK | DMA_PREP_INTERRUPT);
			if (tx) {
				tx->callback = xor_done;
				tx->callback_param = &done;
				dmaengine_submit(tx);
				dma_async_issue_pending(chan);
			}
			t1 = ktime_get_ns();
			if (tx && !wait_for_completion_timeout(&done, HZ)) {
				seq_puts(m, "engine timed out\n");
				dmaengine_terminate_sync(chan);
				tx = NULL;
			}
			total += ktime_get_ns() - t0;
			cpu += t1 - t0;
			dma_unmap_single(dev, ds, sizes[s], DMA_TO_DEVICE);
			dma_unmap_single(dev, dd, sizes[s], DMA_FROM_DEVICE);
			if (!tx)
				goto out;
			cond_resched();
		}
		seq_printf(m, "%6u bytes: %6llu ns CPU to start it, %7llu ns until done\n",
			   sizes[s], div_u64(cpu, n), div_u64(total, n));
	}
	seq_puts(m, "Worth it only if starting costs far less than memcpy of that size.\n");
out:
	dma_release_channel(chan);
}

static int show(struct seq_file *m, void *v)
{
	seq_printf(m, "feather_membench on %s, HZ=%d\n", utsname()->release, HZ);
	test_copy(m);
	test_dma(m);
	test_skb(m);
	test_dmaengine(m);
	return 0;
}

static int __init membench_init(void)
{
	int ret;

	src_pages = alloc_pages(GFP_KERNEL | __GFP_ZERO, ORDER);
	dst_pages = alloc_pages(GFP_KERNEL | __GFP_ZERO, ORDER);
	ret = -ENOMEM;
	if (!src_pages || !dst_pages)
		goto err;
	src = page_address(src_pages);
	dst = page_address(dst_pages);
	pdev = platform_device_register_simple("feather_membench", -1, NULL, 0);
	if (IS_ERR(pdev)) {
		ret = PTR_ERR(pdev);
		goto err;
	}
	ret = dma_coerce_mask_and_coherent(&pdev->dev, DMA_BIT_MASK(32));
	if (ret || !proc_create_single("feather_membench", 0400, NULL, show)) {
		platform_device_unregister(pdev);
		ret = ret ?: -ENOMEM;
		goto err;
	}
	return 0;
err:
	if (src_pages)
		__free_pages(src_pages, ORDER);
	if (dst_pages)
		__free_pages(dst_pages, ORDER);
	return ret;
}

static void __exit membench_exit(void)
{
	remove_proc_entry("feather_membench", NULL);
	platform_device_unregister(pdev);
	__free_pages(src_pages, ORDER);
	__free_pages(dst_pages, ORDER);
}

module_init(membench_init);
module_exit(membench_exit);
MODULE_DESCRIPTION("Memory, cache maintenance and DMA micro-benchmarks");
MODULE_LICENSE("GPL");
