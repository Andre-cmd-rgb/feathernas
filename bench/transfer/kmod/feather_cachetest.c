// SPDX-License-Identifier: GPL-2.0-only
/*
 * feather_cachetest - does the cache maintenance of this kernel work on this CPU?
 *
 * The CPU of the NAS has a data cache that is tagged by virtual address, and a
 * second level that devices do not look into. No emulator has that. The
 * dataplane patches rely on flush_kernel_vmap_range() for buffers of any size
 * (patch 7), send such buffers to the network chip (patch 9), and can switch the
 * second level to write-through (patch 18). A mistake there would be wrong data
 * without an error message, so try exactly these steps and compare every byte.
 *
 * Load the module and read /proc/feather_cachetest: some seconds per part. It
 * only touches memory it has allocated itself. The device is the DMA engine of
 * the chip.
 */
#include <linux/completion.h>
#include <linux/dma-mapping.h>
#include <linux/dmaengine.h>
#include <linux/highmem.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/proc_fs.h>
#include <linux/random.h>
#include <linux/seq_file.h>
#include <linux/utsname.h>
#include <linux/vmalloc.h>

#define PAGES	64
#define SIZE	(PAGES * PAGE_SIZE)

static unsigned int rounds = 4000;
module_param(rounds, uint, 0644);
MODULE_PARM_DESC(rounds, "Repetitions of each part");

static struct page *pages[PAGES];
static u8 *virt;		/* the pages in random order, next to each other */
static u32 salt;

static inline u8 want(size_t i)
{
	u32 x = (u32)i * 2654435761u + salt;

	return x >> 13;
}

static inline u8 *linear(size_t i)
{
	return (u8 *)page_address(pages[i / PAGE_SIZE]) + i % PAGE_SIZE;
}

/* Nothing of the buffer is in the cache under either address */
static void forget(void)
{
	int i;

	for (i = 0; i < PAGES; i++) {
		flush_kernel_vmap_range(virt + i * PAGE_SIZE, PAGE_SIZE);
		flush_dcache_page(pages[i]);
	}
}

/*
 * This CPU takes a line into its data cache only when it is read, a write to
 * anything else goes straight on to the second level. Without this step nothing
 * is ever dirty in the cache, and the test would see no mistake at all.
 */
static void warm(const u8 *p, size_t len)
{
	size_t i;

	for (i = 0; i < len; i += 32)
		READ_ONCE(p[i]);
	if (len)
		READ_ONCE(p[len - 1]);
}

/* A range of 1 byte to 12 KiB, that fits into the L1, or up to the whole buffer */
static void pick(size_t *off, size_t *len, bool large)
{
	*len = 1 + get_random_u32_below(large ? SIZE : 12 * 1024);
	*off = get_random_u32_below(SIZE - *len + 1);
	salt = get_random_u32();
}

static void result(struct seq_file *m, const char *what, u64 bytes, u64 wrong)
{
	seq_printf(m, "%-66s %s", what, wrong ? "FAILED" : "ok");
	if (wrong)
		seq_printf(m, ", %llu of %llu bytes wrong", wrong, bytes);
	seq_putc(m, '\n');
}

/* Without maintenance there has to be stale data, or this test proves nothing */
static bool test_power(struct seq_file *m)
{
	u64 stale = 0, bytes = 0;
	size_t i, r;

	for (r = 0; r < 200; r++) {
		forget();
		salt = get_random_u32();
		warm(virt, 8192);
		for (i = 0; i < 8192; i++)
			virt[i] = want(i);
		for (i = 0; i < 8192; i++)
			stale += *linear(i) != want(i);
		bytes += 8192;
		cond_resched();
	}
	forget();
	seq_printf(m, "%-66s %llu %%\n", "stale bytes if nothing is flushed (0 % = this test cannot see mistakes)",
		   div64_u64(stale * 100, bytes));
	return stale;
}

static void test_flush(struct seq_file *m, bool large)
{
	u64 wrong = 0, lost = 0, bytes = 0;
	size_t off, len, i, r, from, to;

	for (r = 0; r < (large ? rounds / 16 : rounds); r++) {
		pick(&off, &len, large);
		from = off < 100 ? 0 : off - 100;
		to = min_t(size_t, SIZE, off + len + 100);
		warm(virt + from, to - from);
		/* The neighbours are written, too, and must survive */
		for (i = from; i < to; i++)
			virt[i] = want(i);
		flush_kernel_vmap_range(virt + off, len);
		for (i = off; i < off + len; i++)
			wrong += *linear(i) != want(i);
		for (i = from; i < to; i++)
			lost += virt[i] != want(i);
		bytes += len;
		forget();
		cond_resched();
	}
	result(m, large ? "vmalloc to linear, up to 256 KiB (ksmbd: encrypt, send)" :
	       "vmalloc to linear, up to 12 KiB (ksmbd: encrypt, send)", bytes, wrong);
	result(m, "   data next to it", bytes, lost);
}

static void test_invalidate(struct seq_file *m, bool large)
{
	u64 wrong = 0, bytes = 0;
	size_t off, len, i, r;
	u32 sum = 0;

	for (r = 0; r < (large ? rounds / 16 : rounds); r++) {
		pick(&off, &len, large);
		for (i = off; i < off + len; i += 16)
			sum += READ_ONCE(virt[i]);	/* old data in the cache */
		for (i = off; i < off + len; i++)
			*linear(i) = want(i);
		for (i = off / PAGE_SIZE; i <= (off + len - 1) / PAGE_SIZE; i++)
			flush_dcache_page(pages[i]);
		invalidate_kernel_vmap_range(virt + off, len);
		for (i = off; i < off + len; i++)
			wrong += virt[i] != want(i);
		bytes += len;
		forget();
		cond_resched();
	}
	result(m, large ? "linear to vmalloc, up to 256 KiB (ksmbd: decrypt)" :
	       "linear to vmalloc, up to 12 KiB (ksmbd: decrypt)", bytes, wrong);
}

static void done_cb(void *arg)
{
	complete(arg);
}

/* Copy @len bytes with the DMA engine, as the network chip or a disk would read them */
static int dma_copy(struct dma_chan *chan, struct page *to, struct page *from, size_t off, size_t len)
{
	struct device *dev = chan->device->dev;
	struct dma_async_tx_descriptor *tx;
	DECLARE_COMPLETION_ONSTACK(done);
	dma_addr_t s, d;
	int ret = -EIO;

	s = dma_map_page(dev, from, off, len, DMA_TO_DEVICE);
	d = dma_map_page(dev, to, off, len, DMA_FROM_DEVICE);
	tx = dmaengine_prep_dma_memcpy(chan, d, s, len, DMA_CTRL_ACK | DMA_PREP_INTERRUPT);
	if (tx) {
		tx->callback = done_cb;
		tx->callback_param = &done;
		dmaengine_submit(tx);
		dma_async_issue_pending(chan);
		if (wait_for_completion_timeout(&done, HZ))
			ret = 0;
		else
			dmaengine_terminate_sync(chan);
	}
	dma_unmap_page(dev, d, len, DMA_FROM_DEVICE);
	dma_unmap_page(dev, s, len, DMA_TO_DEVICE);
	return ret;
}

static void test_dma(struct seq_file *m)
{
	static const char * const names[] = {
		"device reads what was written to vmalloc memory (splice_private)",
		"device reads what was written to the page (splice_read, disks)",
		"device reads a page that was only in the L2",
	};
	struct dma_chan *chan;
	dma_cap_mask_t mask;
	int how;

	dma_cap_zero(mask);
	dma_cap_set(DMA_MEMCPY, mask);
	chan = dma_request_chan_by_mask(&mask);
	if (IS_ERR(chan)) {
		seq_puts(m, "no DMA engine that can copy: NOT TESTED what devices see\n");
		return;
	}
	for (how = 0; how < ARRAY_SIZE(names); how++) {
		u64 wrong = 0, bytes = 0;
		size_t i, r;

		for (r = 0; r < rounds; r++) {
			unsigned int p = get_random_u32_below(PAGES);
			unsigned int q = (p + 1 + get_random_u32_below(PAGES - 1)) % PAGES;
			size_t len = r & 1 ? PAGE_SIZE : 1448, off = r & 1 ? 0 : get_random_u32_below(330) * 8;
			u8 *lin = page_address(pages[p]), *out = page_address(pages[q]);

			salt = get_random_u32();
			warm(how ? lin : virt + p * PAGE_SIZE, PAGE_SIZE);
			warm(out, PAGE_SIZE);
			for (i = 0; i < PAGE_SIZE; i++)
				(how ? lin : virt + p * PAGE_SIZE)[i] = want(i);
			if (how == 0)
				flush_kernel_vmap_range(virt + p * PAGE_SIZE + off, len);
			else if (how == 2)
				flush_dcache_page(pages[p]);
			/* The old content must not come back either */
			for (i = 0; i < PAGE_SIZE; i += 4)
				out[i] = ~want(i);
			if (dma_copy(chan, pages[q], pages[p], off, len)) {
				seq_puts(m, "the DMA engine does not answer: STOPPED\n");
				goto out;
			}
			for (i = off; i < off + len; i++)
				wrong += out[i] != want(i);
			bytes += len;
			forget();
			cond_resched();
		}
		result(m, names[how], bytes, wrong);
	}
out:
	dma_release_channel(chan);
}

static int show(struct seq_file *m, void *v)
{
	seq_printf(m, "feather_cachetest on %s, %u rounds\n", utsname()->release, rounds);
	forget();
	test_power(m);
	test_flush(m, false);
	test_flush(m, true);
	test_invalidate(m, false);
	test_invalidate(m, true);
	test_dma(m);
	return 0;
}

static int __init cachetest_init(void)
{
	int i, j;

	for (i = 0; i < PAGES; i++) {
		pages[i] = alloc_page(GFP_KERNEL | __GFP_ZERO);
		if (!pages[i])
			goto err;
	}
	for (i = PAGES - 1; i > 0; i--) {
		j = get_random_u32_below(i + 1);
		swap(pages[i], pages[j]);
	}
	virt = vmap(pages, PAGES, VM_MAP, PAGE_KERNEL);
	if (!virt)
		goto err;
	if (proc_create_single("feather_cachetest", 0400, NULL, show))
		return 0;
	vunmap(virt);
err:
	for (i = 0; i < PAGES; i++)
		if (pages[i])
			__free_page(pages[i]);
	return -ENOMEM;
}

static void __exit cachetest_exit(void)
{
	int i;

	remove_proc_entry("feather_cachetest", NULL);
	vunmap(virt);
	for (i = 0; i < PAGES; i++)
		__free_page(pages[i]);
}

module_init(cachetest_init);
module_exit(cachetest_exit);
MODULE_DESCRIPTION("Checks the cache maintenance that the dataplane patches rely on");
MODULE_LICENSE("GPL");
