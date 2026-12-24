/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * cachealias - QEMU TCG plugin that finds mistakes with a virtually tagged data cache
 *
 * QEMU has no caches, so a missing flush goes unnoticed there and corrupts data on
 * the NAS. This plugin follows the memory that a kernel for the 88F6282 (CPU
 * "feroceon" of nic/build-qemu.sh) reads and writes, and the cache instructions it
 * executes, and keeps the state of an L1 cache that is as bad as the architecture
 * allows: a line stays in it until an instruction removes it. Memory with a second
 * mapping in the vmalloc area, which includes kernel stacks, is followed per 8 bytes.
 *
 * Reported, with the address of the instruction and of its caller:
 *   stale-read     data is read that is older than the last write to that memory
 *   lost-write     a dirty line is written back over newer data
 *   dma-stale      memory is handed to a device while the other mapping is dirty
 *   range-crosses  a range operation of the L1 goes over a page border in the
 *                  vmalloc area, where the next page is somewhere else in memory
 *
 * Not covered: user mappings, the L2 (physically tagged, no aliases), the data a
 * device writes or reads, and timing. A line that is evicted in time hides a
 * mistake on the real CPU, but not here.
 *
 *   -plugin cachealias.so,out=FILE[,ram=MiB]      the report is written at exit
 */
#include <glib.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

#define LINEAR		0xc0000000u	/* PAGE_OFFSET, the RAM of versatilepb starts at 0 */
#define VMALLOC_END	0xff800000u
#define LINE		32
#define GRAN		4		/* parts of 8 bytes in a line */
#define LINES		(4096 / LINE)

struct copy {				/* a line in the cache under one virtual address */
	uint32_t ver[GRAN];
	uint32_t epoch, pc;
	uint8_t state;			/* 0 not there, 1 clean, 2 dirty */
};

struct line {
	uint32_t newest[GRAN], mem[GRAN];	/* last write, and what is in the L2 */
	uint32_t wpc[GRAN];
	struct copy c[2];			/* linear mapping, vmalloc */
};

struct page { uint32_t va; struct line l[LINES]; };

struct report { const char *kind; uint32_t pc, lr, other, va, pa; uint64_t count; };

static struct page **pages;
static uint32_t nr_pages, vmalloc_start, epoch = 1, version, range_start[3];
static uint32_t *v2p;				/* page of the vmalloc area -> page + 1 */
static uint64_t tracked, cache_ops, full_flushes, accesses;
static GHashTable *reports;
static struct qemu_plugin_register *reg[16];
static char *out;

static uint32_t get_reg(int n)
{
	g_autoptr(GByteArray) b = g_byte_array_new();

	if (!reg[n] || qemu_plugin_read_register(reg[n], b) < 4)
		return 0;
	return b->data[0] | b->data[1] << 8 | b->data[2] << 16 | (uint32_t)b->data[3] << 24;
}

static void report(const char *kind, uint32_t pc, uint32_t other, uint32_t va, uint32_t pa)
{
	uint32_t lr = get_reg(14);
	g_autofree char *key = g_strdup_printf("%s %x %x %x", kind, pc, lr, other);
	struct report *r = g_hash_table_lookup(reports, key);

	if (!r) {
		r = g_new0(struct report, 1);
		*r = (struct report){ kind, pc, lr, other, va, pa, 0 };
		g_hash_table_insert(reports, g_steal_pointer(&key), r);
	}
	r->count++;
}

/* Write a dirty copy back to memory */
static void clean(struct line *l, struct copy *c, uint32_t pc, uint32_t va, uint32_t pa)
{
	if (c->state != 2)
		return;
	for (int g = 0; g < GRAN; g++) {
		if (l->mem[g] > c->ver[g])
			report("lost-write", pc, l->wpc[g], va, pa);
		l->mem[g] = c->ver[g];
	}
	c->state = 1;
}

/* Whole cache flushes are only counted. Apply those a line has missed */
static void catch_up(struct line *l, uint32_t pc, uint32_t va, uint32_t pa)
{
	for (int i = 0; i < 2; i++) {
		struct copy *c = &l->c[i];

		if (c->state && c->epoch != epoch) {
			clean(l, c, pc, va, pa);
			c->state = 0;
		}
	}
}

static struct page *track(uint32_t pa)
{
	struct page *p = g_new0(struct page, 1);

	tracked++;
	return pages[pa >> 12] = p;
}

static void on_mem(unsigned int cpu, qemu_plugin_meminfo_t info, uint64_t vaddr, void *data)
{
	uint32_t va = vaddr, pc = (uintptr_t)data, pa;
	unsigned int size, g, last;
	struct page *p;
	struct line *l;
	struct copy *c;
	int alias;

	if (va < LINEAR || va >= VMALLOC_END)
		return;
	if (va < vmalloc_start) {
		pa = va - LINEAR;
		if (pa >> 12 >= nr_pages || !pages[pa >> 12])
			return;
		alias = 0;
	} else {
		struct qemu_plugin_hwaddr *hw = qemu_plugin_get_hwaddr(info, vaddr);

		if (!hw || qemu_plugin_hwaddr_is_io(hw))
			return;
		pa = qemu_plugin_hwaddr_phys_addr(hw);
		if (pa >> 12 >= nr_pages)
			return;
		v2p[(va - LINEAR) >> 12] = (pa >> 12) + 1;
		alias = 1;
	}
	accesses++;
	p = pages[pa >> 12] ?: track(pa);
	size = 1u << qemu_plugin_mem_size_shift(info);
	l = &p->l[(pa & 4095) / LINE];
	c = &l->c[alias];
	catch_up(l, pc, va, pa);
	if (alias && p->va != (va & ~4095u)) {
		/* Mapped at another address now. Unmapping has flushed the cache */
		for (int i = 0; i < LINES; i++) {
			catch_up(&p->l[i], pc, va, pa);
			if (p->l[i].c[1].state == 2)
				report("remap-dirty", pc, p->l[i].c[1].pc, va, pa);
			p->l[i].c[1].state = 0;
		}
		p->va = va & ~4095u;
	}
	if (!c->state) {
		memcpy(c->ver, l->mem, sizeof(c->ver));
		c->state = 1;
		c->epoch = epoch;
	}
	g = (pa & (LINE - 1)) / 8;
	last = MIN(((pa & (LINE - 1)) + size - 1) / 8, GRAN - 1);
	for (; g <= last; g++) {
		if (qemu_plugin_mem_is_store(info)) {
			c->ver[g] = l->newest[g] = ++version;
			l->wpc[g] = pc;
			c->state = 2;
			c->pc = pc;
		} else if (c->ver[g] < l->newest[g]) {
			report("stale-read", pc, l->wpc[g], va, pa);
			c->ver[g] = l->newest[g];	/* once is enough */
		}
	}
}

enum { CLEAN = 1, INV = 2, DMA = 4 };

static void line_op(uint32_t va, int op, uint32_t pc)
{
	int alias = va >= vmalloc_start;
	uint32_t pfn, pa;
	struct line *l;

	if (va < LINEAR || va >= VMALLOC_END)
		return;
	pfn = alias ? v2p[(va - LINEAR) >> 12] - 1 : (va - LINEAR) >> 12;
	if (pfn >= nr_pages || !pages[pfn] || (alias && pages[pfn]->va != (va & ~4095u)))
		return;
	pa = pfn << 12 | (va & 4095);
	l = &pages[pfn]->l[(va & 4095) / LINE];
	catch_up(l, pc, va, pa);
	if (op & CLEAN)
		clean(l, &l->c[alias], pc, va, pa);
	if (op & DMA && l->c[!alias].state == 2)
		report("dma-stale", pc, l->c[!alias].pc, va, pa);
	if (op & INV) {
		if (!(op & CLEAN) && !alias)	/* a device is going to write here */
			for (int g = 0; g < GRAN; g++)
				l->newest[g] = l->mem[g] = ++version;
		l->c[alias].state = 0;
	}
}

/* mcr p15, opc1, Rt, CRn, CRm, opc2 */
static void on_mcr(unsigned int cpu, void *data)
{
	uint64_t *d = data;
	uint32_t insn = d[0], pc = d[1];
	unsigned int opc1 = insn >> 21 & 7, crn = insn >> 16 & 15, crm = insn & 15, opc2 = insn >> 5 & 7;
	uint32_t val = get_reg(insn >> 12 & 15);

	if (crn == 7 && opc1 == 0) {
		if (crm == 14 && opc2 == 2) {
			epoch++;
			full_flushes++;
		} else if (opc2 == 1 && (crm == 10 || crm == 14 || crm == 6)) {
			cache_ops++;
			line_op(val, crm == 10 ? CLEAN : crm == 14 ? CLEAN | INV : INV, pc);
		}
	} else if (crn == 15 && opc1 == 5 && crm >= 13 && opc2 <= 1) {
		uint32_t *start = &range_start[crm - 13];

		if (!opc2) {
			*start = val;
			return;
		}
		cache_ops++;
		if (val - *start > 1u << 24) {
			report("bad-range", pc, *start, *start, val);
			return;
		}
		if (*start >= vmalloc_start && *start < VMALLOC_END && (*start ^ val) >> 12)
			report("range-crosses", pc, 0, *start, val);
		/* Only lines whose first byte is in the range are processed */
		for (uint32_t va = (*start + LINE - 1) & ~(LINE - 1u); va <= val; va += LINE)
			line_op(va, crm == 13 ? CLEAN | DMA : crm == 14 ? INV : CLEAN | INV, pc);
	}
}

static void on_tb(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
	for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); i++) {
		struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
		uint32_t pc = qemu_plugin_insn_vaddr(insn), code = 0;

		if (pc < 0xbf000000u)
			continue;		/* user space */
		qemu_plugin_insn_data(insn, &code, 4);
		if ((code & 0x0f100f10) == 0x0e000f10) {
			uint64_t *d = g_new(uint64_t, 2);

			d[0] = code;
			d[1] = pc;
			qemu_plugin_register_vcpu_insn_exec_cb(insn, on_mcr, QEMU_PLUGIN_CB_R_REGS, d);
		}
		qemu_plugin_register_vcpu_mem_cb(insn, on_mem, QEMU_PLUGIN_CB_R_REGS, QEMU_PLUGIN_MEM_RW,
						 (void *)(uintptr_t)pc);
	}
}

static void on_vcpu(qemu_plugin_id_t id, unsigned int cpu)
{
	g_autoptr(GArray) regs = qemu_plugin_get_registers();

	for (guint i = 0; i < regs->len; i++) {
		qemu_plugin_reg_descriptor *d = &g_array_index(regs, qemu_plugin_reg_descriptor, i);
		int n = !strcmp(d->name, "sp") ? 13 : !strcmp(d->name, "lr") ? 14 : !strcmp(d->name, "pc") ? 15 : -1;

		if (n < 0 && d->name[0] == 'r' && g_ascii_isdigit(d->name[1]))
			n = atoi(d->name + 1);
		if (n >= 0 && n < 16)
			reg[n] = d->handle;
	}
}

static void on_exit_cb(qemu_plugin_id_t id, void *data)
{
	FILE *f = fopen(out, "w");
	GHashTableIter it;
	struct report *r;

	if (!f)
		return;
	fprintf(f, "# pages with two mappings %" PRIu64 ", accesses to them %" PRIu64 ", cache instructions %" PRIu64
		", whole-cache flushes %" PRIu64 " (lines)\n", tracked, accesses, cache_ops, full_flushes);
	g_hash_table_iter_init(&it, reports);
	while (g_hash_table_iter_next(&it, NULL, (void **)&r))
		fprintf(f, "%s count=%" PRIu64 " pc=%08x caller=%08x other=%08x va=%08x pa=%08x\n",
			r->kind, r->count, r->pc, r->lr, r->other, r->va, r->pa);
	fclose(f);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info, int argc, char **argv)
{
	uint32_t ram = 256;

	for (int i = 0; i < argc; i++) {
		if (g_str_has_prefix(argv[i], "out="))
			out = g_strdup(argv[i] + 4);
		else if (g_str_has_prefix(argv[i], "ram="))
			ram = atoi(argv[i] + 4);
	}
	if (!out || !info->system_emulation)
		return -1;
	nr_pages = ram << 8;
	/* arch/arm: 8 MiB of nothing, then the vmalloc area */
	vmalloc_start = LINEAR + (ram << 20) + (8 << 20);
	pages = g_new0(struct page *, nr_pages);
	v2p = g_new0(uint32_t, (0u - LINEAR) >> 12);
	reports = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
	qemu_plugin_register_vcpu_init_cb(id, on_vcpu);
	qemu_plugin_register_vcpu_tb_trans_cb(id, on_tb);
	qemu_plugin_register_atexit_cb(id, on_exit_cb, NULL);
	return 0;
}
