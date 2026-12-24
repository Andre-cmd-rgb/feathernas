/*
 * Model of the Marvell CESA crypto engine with TDMA (Kirkwood generation).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Written from the "88F6180/88F619x/88F628x Functional Specifications"
 * (MV-S104860-00 Rev. E, chapter 10 and appendix A.10) and from the register
 * use of the Linux driver. It exists to run the Linux driver's TDMA chains and
 * compare the results with software. It is deliberately strict: anything the
 * specification calls reserved or illegal is reported as a VIOLATION.
 *
 * It knows nothing about real timing, about the CPU caches (QEMU has none) or
 * about undocumented behaviour and errata of the real chip.
 *
 * Extra registers, which the real chip does not have, at 0xff00:
 *   0xff00 RO violations seen
 *   0xff04 RO accelerator operations run
 *   0xff08 RO TDMA descriptors processed
 *   0xff0c RO bytes moved DRAM -> SRAM
 *   0xff10 RO bytes moved SRAM -> DRAM
 *   0xff14 RO completion interrupts raised
 *   0xff20 RW fault to inject: 0 none, 1 stall, 2 stall and ignore the abort,
 *             3 stop early but still signal completion, 4 flip a result bit,
 *             5 flip a bit of every result from now on
 *   0xff24 RW operations to let pass before the fault fires (one shot)
 */
#include "qemu/osdep.h"
#include <math.h>
#include "qemu/log.h"
#include "qemu/timer.h"
#include "qemu/error-report.h"
#include "qemu/bswap.h"
#include "qapi/error.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "hw/qdev-properties.h"
#include "exec/address-spaces.h"
#include "crypto/aes.h"
#include "crypto/cipher.h"

#define TYPE_MV_CESA "mv-cesa"
OBJECT_DECLARE_SIMPLE_TYPE(MvCesaState, MV_CESA)

#define SRAM_SIZE 0x800
#define SRAM_MASK (SRAM_SIZE - 1)

#define INT_ACCEL0      (1u << 5)
#define INT_ACC0_IDMA   (1u << 7)
#define INT_IDMA        (1u << 9)
#define INT_IDMA_OWN    (1u << 10)
#define INT_ACC0_CM     (1u << 11)

#define CFG_WAIT_IDMA   (1u << 7)
#define CFG_ACT_IDMA    (1u << 9)
#define CFG_MULTI       (1u << 11)

#define TDMA_CHAIN_OFF  (1u << 9)
#define TDMA_EN         (1u << 12)
#define TDMA_ACT        (1u << 14)

struct MvCesaState {
    SysBusDevice parent_obj;

    MemoryRegion iomem;
    MemoryRegion sram;
    qemu_irq irq;
    QEMUTimer *timer;

    uint32_t sram_addr;
    uint32_t dram_size;
    uint32_t tdma_ps;           /* picoseconds per byte moved */
    uint32_t aes_ps;            /* picoseconds per byte ciphered or hashed */
    uint32_t desc_ns;           /* per TDMA descriptor and per operation */

    uint32_t byte_cnt, src, dst, next, control, cur, err_cause, err_mask;
    uint32_t win[16];
    uint32_t desc_p0, cfg, int_status, int_mask;
    uint32_t ivdig[5];

    bool running;
    bool finish;
    bool stalled;
    uint8_t fresh[SRAM_SIZE];

    uint32_t violations, ops, descs, bytes_in, bytes_out, irqs;
    uint32_t fault, fault_count;
};

#define VIOLATION(s, fmt, ...) do {                                     \
        if ((s)->violations++ < 50) {                                   \
            error_report("cesa model: VIOLATION: " fmt, ##__VA_ARGS__); \
        }                                                               \
    } while (0)

static uint8_t *sram(MvCesaState *s)
{
    return memory_region_get_ram_ptr(&s->sram);
}

static void update_irq(MvCesaState *s)
{
    qemu_set_irq(s->irq, !!(s->int_status & s->int_mask));
}

/* ------------------------------------------------------------- hashes --- */

#define ROL(x, n) (((x) << (n)) | ((x) >> (32 - (n))))

static void sha1_block(uint32_t *h, const uint8_t *p)
{
    uint32_t w[80], a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], t;
    int i;

    for (i = 0; i < 16; i++) {
        w[i] = ldl_be_p(p + 4 * i);
    }
    for (; i < 80; i++) {
        w[i] = ROL(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    }
    for (i = 0; i < 80; i++) {
        if (i < 20) {
            t = ((b & c) | (~b & d)) + 0x5a827999;
        } else if (i < 40) {
            t = (b ^ c ^ d) + 0x6ed9eba1;
        } else if (i < 60) {
            t = ((b & c) | (b & d) | (c & d)) + 0x8f1bbcdc;
        } else {
            t = (b ^ c ^ d) + 0xca62c1d6;
        }
        t += ROL(a, 5) + e + w[i];
        e = d; d = c; c = ROL(b, 30); b = a; a = t;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e;
}

static void md5_block(uint32_t *h, const uint8_t *p)
{
    static const uint8_t r[4][4] = {
        { 7, 12, 17, 22 }, { 5, 9, 14, 20 }, { 4, 11, 16, 23 }, { 6, 10, 15, 21 }
    };
    static uint32_t k[64];
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], f, t;
    int i, g;

    if (!k[0]) {
        for (i = 0; i < 64; i++) {
            k[i] = (uint32_t)(fabs(sin(i + 1)) * 4294967296.0);
        }
    }
    for (i = 0; i < 64; i++) {
        switch (i >> 4) {
        case 0: f = (b & c) | (~b & d); g = i; break;
        case 1: f = (d & b) | (~d & c); g = (5 * i + 1) & 15; break;
        case 2: f = b ^ c ^ d; g = (3 * i + 5) & 15; break;
        default: f = c ^ (b | ~d); g = (7 * i) & 15; break;
        }
        t = a + f + k[i] + ldl_le_p(p + 4 * g);
        a = d; d = c; c = b;
        b += ROL(t, r[i >> 4][i & 3]);
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d;
}

static void hash_blocks(bool sha, uint32_t *h, const uint8_t *p, uint32_t len)
{
    for (; len; len -= 64, p += 64) {
        sha ? sha1_block(h, p) : md5_block(h, p);
    }
}

static void hash_final(bool sha, uint32_t *h, const uint8_t *p, uint32_t len,
                       uint64_t total)
{
    uint8_t pad[128] = { 0 };
    uint32_t rem = len % 64, n = rem < 56 ? 64 : 128;

    hash_blocks(sha, h, p, len - rem);
    memcpy(pad, p + len - rem, rem);
    pad[rem] = 0x80;
    if (sha) {
        stq_be_p(pad + n - 8, total * 8);
    } else {
        stq_le_p(pad + n - 8, total * 8);
    }
    hash_blocks(sha, h, pad, n);
}

static void hash_init(bool sha, uint32_t *h)
{
    h[0] = 0x67452301; h[1] = 0xefcdab89; h[2] = 0x98badcfe; h[3] = 0x10325476;
    h[4] = sha ? 0xc3d2e1f0 : 0;
}

/* -------------------------------------------------------- accelerator --- */

static void check_fresh(MvCesaState *s, uint32_t off, uint32_t len, bool dma)
{
    uint32_t i;

    if (off + len > SRAM_SIZE) {
        VIOLATION(s, "data 0x%x+%u leaves the SRAM", off, len);
        return;
    }
    for (i = 0; dma && i < len; i++) {
        if (!s->fresh[off + i]) {
            VIOLATION(s, "op %u reads SRAM byte 0x%x that no transfer wrote "
                      "since the last op", s->ops, off + i);
            return;
        }
    }
}

static void do_mac(MvCesaState *s, const uint32_t *d, bool dma)
{
    uint32_t mode = (d[0] >> 4) & 7, frag = d[0] >> 30;
    uint32_t src = d[5] & 0x7ff, total = d[5] >> 16;
    uint32_t dig = d[6] & 0x7ff, len = (d[6] >> 16) & 0x7ff;
    uint32_t iiv = d[7] & 0x7ff, oiv = (d[7] >> 16) & 0x7ff;
    bool sha = mode & 1, hmac = mode & 2;
    int words = sha ? 5 : 4, i;
    uint8_t buf[64], *m = sram(s);
    uint32_t *h = s->ivdig;

    if (!(mode & 4)) {
        VIOLATION(s, "reserved MacMode %u (SHA-256 on this chip?)", mode);
        return;
    }
    if ((src | dig | iiv | oiv) & 7) {
        VIOLATION(s, "unaligned MAC pointer");
    }
    check_fresh(s, src, len, dma);

    if (frag == 0 || frag == 1) {
        if (hmac) {
            for (i = 0; i < words; i++) {
                h[i] = ldl_be_p(m + iiv + 4 * i);
            }
        } else {
            hash_init(sha, h);
        }
    }
    if (frag == 1 || frag == 3) {
        if (len & 63) {
            VIOLATION(s, "fragment of %u bytes is not a block multiple", len);
        }
        hash_blocks(sha, h, m + src, len & ~63u);
        return;
    }
    if (frag == 0 && total != len) {
        VIOLATION(s, "unfragmented MAC with total %u != length %u", total, len);
    }
    hash_final(sha, h, m + src, len, total + (hmac ? 64 : 0));
    if (hmac) {
        for (i = 0; i < words; i++) {
            sha ? stl_be_p(buf + 4 * i, h[i]) : stl_le_p(buf + 4 * i, h[i]);
            h[i] = ldl_be_p(m + oiv + 4 * i);
        }
        hash_final(sha, h, buf, 4 * words, 64 + 4 * words);
    }
    for (i = 0; i < words; i++) {
        sha ? stl_be_p(m + dig + 4 * i, h[i]) : stl_le_p(m + dig + 4 * i, h[i]);
    }
}

/* The engine wants the end of the key schedule for decryption: undo it. */
static void aes_undo_schedule(const uint8_t *k, int nk, uint8_t *out)
{
    static const uint8_t rcon[] = { 1, 2, 4, 8, 16, 32, 64, 128, 0x1b, 0x36 };
    uint32_t w[60], t;
    int total = 4 * (nk + 7), i;

    /* k holds the last round key first, then the words before it. */
    for (i = 0; i < 4; i++) {
        w[total - 4 + i] = ldl_be_p(k + 4 * i);
    }
    for (i = 4; i < nk; i++) {
        w[total - nk + i - 4] = ldl_be_p(k + 4 * i);
    }
    for (i = total - 1; i >= nk; i--) {
        t = w[i - 1];
        if (i - 1 < total - nk && i - 1 < 0) {
            abort();
        }
        if (i % nk == 0) {
            t = ROL(t, 8);
            t = AES_sbox[t >> 24] << 24 | AES_sbox[(t >> 16) & 255] << 16 |
                AES_sbox[(t >> 8) & 255] << 8 | AES_sbox[t & 255];
            t ^= rcon[i / nk - 1] << 24;
        } else if (nk > 6 && i % nk == 4) {
            t = AES_sbox[t >> 24] << 24 | AES_sbox[(t >> 16) & 255] << 16 |
                AES_sbox[(t >> 8) & 255] << 8 | AES_sbox[t & 255];
        }
        w[i - nk] = w[i] ^ t;
    }
    for (i = 0; i < nk; i++) {
        stl_be_p(out + 4 * i, w[i]);
    }
}

static void do_crypt(MvCesaState *s, const uint32_t *d, bool dma)
{
    uint32_t mode = (d[0] >> 8) & 3, frag = d[0] >> 30;
    bool dec = d[0] & (1 << 12), cbc = d[0] & (1 << 16);
    uint32_t src = d[1] & 0x7ff, dst = (d[1] >> 16) & 0x7ff;
    uint32_t len = d[2] & 0x7ff, key = d[3] & 0x7ff;
    uint32_t iv = d[4] & 0x7ff, ivbuf = (d[4] >> 16) & 0x7ff;
    uint32_t bs = mode == 3 ? 16 : 8, i, j;
    uint8_t chain[16], save[16], k[32], *m = sram(s);
    QCryptoCipher *des = NULL;
    AES_KEY aes;

    if (!mode) {
        VIOLATION(s, "reserved EncryptMode 0");
        return;
    }
    if ((src | dst | key | iv | ivbuf) & 7) {
        VIOLATION(s, "unaligned cipher pointer");
    }
    if (!len || (len & (bs - 1)) || (d[2] & ~0x7ffu)) {
        VIOLATION(s, "bad cipher length 0x%x", d[2]);
        return;
    }
    if (frag) {
        VIOLATION(s, "cipher fragments are not modelled");
        return;
    }
    check_fresh(s, src, len, dma);
    if (dst + len > SRAM_SIZE) {
        VIOLATION(s, "cipher output leaves the SRAM");
        return;
    }

    if (mode == 3) {
        int nk = 4 + 2 * ((d[0] >> 24) & 3);

        if (nk > 8) {
            VIOLATION(s, "reserved AES key length");
            return;
        }
        if (dec) {
            aes_undo_schedule(m + key, nk, k);
            AES_set_decrypt_key(k, nk * 32, &aes);
        } else {
            AES_set_encrypt_key(m + key, nk * 32, &aes);
        }
    } else {
        des = qcrypto_cipher_new(mode == 1 ? QCRYPTO_CIPHER_ALGO_DES :
                                 QCRYPTO_CIPHER_ALGO_3DES,
                                 QCRYPTO_CIPHER_MODE_ECB, m + key,
                                 mode == 1 ? 8 : 24, &error_abort);
    }

    if (dec) {
        memmove(m + iv, m + ivbuf, bs);
    } else {
        memmove(m + ivbuf, m + iv, bs);
    }
    memcpy(chain, m + iv, bs);

    for (i = 0; i < len; i += bs) {
        uint8_t *in = m + src + i, *out = m + dst + i, tmp[16];

        memcpy(save, in, bs);
        memcpy(tmp, in, bs);
        if (cbc && !dec) {
            for (j = 0; j < bs; j++) {
                tmp[j] ^= chain[j];
            }
        }
        if (mode == 3) {
            dec ? AES_decrypt(tmp, tmp, &aes) : AES_encrypt(tmp, tmp, &aes);
        } else if (dec) {
            qcrypto_cipher_decrypt(des, tmp, tmp, bs, &error_abort);
        } else {
            qcrypto_cipher_encrypt(des, tmp, tmp, bs, &error_abort);
        }
        if (cbc && dec) {
            for (j = 0; j < bs; j++) {
                tmp[j] ^= chain[j];
            }
        }
        memcpy(chain, dec ? save : tmp, bs);
        memcpy(out, tmp, bs);
    }
    if (cbc) {
        memcpy(m + iv, chain, bs);
    }
    qcrypto_cipher_free(des);
}

/* Returns the time the operation takes, in ns. */
static int64_t run_op(MvCesaState *s, bool dma)
{
    uint32_t d[8], len = 0;
    int i;

    if (s->desc_p0 & 7) {
        VIOLATION(s, "unaligned accelerator descriptor");
    }
    for (i = 0; i < 8; i++) {
        d[i] = ldl_le_p(sram(s) + (s->desc_p0 & 0x7f8) + 4 * i);
    }
    switch (d[0] & 3) {
    case 0:
        do_mac(s, d, dma);
        len = (d[6] >> 16) & 0x7ff;
        break;
    case 1:
        do_crypt(s, d, dma);
        len = d[2] & 0x7ff;
        break;
    default:
        VIOLATION(s, "combined operations are not modelled");
    }
    s->ops++;
    s->int_status |= INT_ACCEL0;
    memset(s->fresh, 0, sizeof(s->fresh));
    return s->desc_ns + (int64_t)len * s->aes_ps / 1000;
}

/* --------------------------------------------------------------- TDMA --- */

static bool in_sram(MvCesaState *s, uint32_t a, uint32_t len)
{
    return a >= s->sram_addr && a + len <= s->sram_addr + SRAM_SIZE;
}

static bool in_dram(MvCesaState *s, uint32_t a, uint32_t len)
{
    return a + len <= s->dram_size;
}

static void tdma_copy(MvCesaState *s)
{
    uint32_t n = s->byte_cnt & 0xffff, off;
    uint8_t buf[SRAM_SIZE];

    if (s->byte_cnt & 0x7fff0000) {
        VIOLATION(s, "reserved byte count bits 0x%x", s->byte_cnt);
    }
    if (!n) {
        return;
    }
    if (n > SRAM_SIZE) {
        VIOLATION(s, "transfer of %u bytes is larger than 2 KB", n);
        return;
    }
    if (in_dram(s, s->src, n) && in_sram(s, s->dst, n)) {
        off = s->dst - s->sram_addr;
        address_space_read(&address_space_memory, s->src,
                           MEMTXATTRS_UNSPECIFIED, buf, n);
        memcpy(sram(s) + off, buf, n);
        memset(s->fresh + off, 1, n);
        s->bytes_in += n;
    } else if (in_sram(s, s->src, n) && in_dram(s, s->dst, n)) {
        off = s->src - s->sram_addr;
        memcpy(buf, sram(s) + off, n);
        if ((s->fault == 4 || s->fault == 5) && !s->fault_count) {
            buf[n > 0x40 ? 0x40 : 0] ^= 1;
            if (s->fault == 4) {
                s->fault = 0;
            }
        }
        address_space_write(&address_space_memory, s->dst,
                            MEMTXATTRS_UNSPECIFIED, buf, n);
        s->bytes_out += n;
    } else {
        VIOLATION(s, "transfer 0x%x -> 0x%x (%u) is not DRAM <-> SRAM",
                  s->src, s->dst, n);
        s->err_cause |= 5;
    }
}

static void complete(MvCesaState *s, uint32_t bits)
{
    s->running = false;
    s->finish = false;
    s->int_status |= bits;
    s->irqs++;
    update_irq(s);
}

static bool fault_hits(MvCesaState *s)
{
    if (!s->fault || s->fault >= 4) {
        if (s->fault_count && s->fault) {
            s->fault_count--;
        }
        return false;
    }
    if (s->fault_count) {
        s->fault_count--;
        return false;
    }
    return true;
}

static void cesa_run(void *opaque)
{
    MvCesaState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL), t = 0;

    while (s->running && !s->stalled) {
        uint32_t d[4];

        if (s->finish) {
            complete(s, INT_ACC0_IDMA | INT_IDMA);
            return;
        }
        if (t > 20000) {
            break;
        }
        if ((s->next & 15) || !in_dram(s, s->next, 16)) {
            VIOLATION(s, "bad descriptor address 0x%x", s->next);
            s->stalled = true;
            return;
        }
        address_space_read(&address_space_memory, s->next,
                           MEMTXATTRS_UNSPECIFIED, d, 16);
        s->cur = s->next;
        s->byte_cnt = le32_to_cpu(d[0]);
        s->src = le32_to_cpu(d[1]);
        s->dst = le32_to_cpu(d[2]);
        s->next = le32_to_cpu(d[3]);
        s->descs++;
        t += s->desc_ns;

        if (!(s->byte_cnt & 0x80000000)) {
            /* Not owned by the TDMA: this is what starts the accelerator. */
            if (fault_hits(s)) {
                if (s->fault == 3) {
                    s->fault = 0;
                    s->finish = true;
                    break;
                }
                s->stalled = true;
                return;
            }
            t += run_op(s, true);
            s->int_status |= INT_ACC0_CM;
        } else {
            tdma_copy(s);
            t += (int64_t)(s->byte_cnt & 0xffff) * s->tdma_ps / 1000;
        }
        if (!s->next) {
            s->finish = true;
        }
    }
    if (s->running && !s->stalled) {
        timer_mod(s->timer, now + t);
    }
}

static void cesa_start(MvCesaState *s)
{
    uint32_t dma = s->cfg & (CFG_WAIT_IDMA | CFG_ACT_IDMA);

    if (s->running) {
        VIOLATION(s, "started while busy");
        return;
    }
    if (!dma) {
        run_op(s, false);
        s->int_status |= INT_ACC0_IDMA;
        s->irqs++;
        update_irq(s);
        return;
    }
    if (dma != (CFG_WAIT_IDMA | CFG_ACT_IDMA) || !(s->cfg & CFG_MULTI)) {
        VIOLATION(s, "TDMA configuration 0x%x is not modelled", s->cfg);
        return;
    }
    if (!(s->control & TDMA_EN) || (s->control & TDMA_CHAIN_OFF) || !s->next) {
        VIOLATION(s, "started without an enabled TDMA chain");
        return;
    }
    memset(s->fresh, 0, sizeof(s->fresh));
    s->running = true;
    s->finish = false;
    timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 200);
}

static void cesa_abort(MvCesaState *s)
{
    if (s->stalled && s->fault == 2) {
        return;
    }
    if (s->stalled) {
        s->fault = 0;
    }
    timer_del(s->timer);
    s->running = false;
    s->finish = false;
    s->stalled = false;
    s->int_status &= ~(INT_ACCEL0 | INT_ACC0_IDMA);
    update_irq(s);
}

/* ---------------------------------------------------------- registers --- */

static uint64_t cesa_read(void *opaque, hwaddr a, unsigned size)
{
    MvCesaState *s = opaque;

    switch (a) {
    case 0x800: return s->byte_cnt;
    case 0x810: return s->src;
    case 0x820: return s->dst;
    case 0x830: return s->next;
    case 0x840: return s->control | (s->running ? TDMA_ACT : 0);
    case 0x870: return s->cur;
    case 0x8c8: return s->err_cause;
    case 0x8cc: return s->err_mask;
    case 0xa00 ... 0xa3c: return s->win[(a - 0xa00) / 4];
    case 0xdd00 ... 0xdd10: return s->ivdig[(a - 0xdd00) / 4];
    case 0xdd28 ... 0xdd30: return 0;
    case 0xdd68: return 0;
    case 0xde00: return s->running ? 1 : 0;
    case 0xde04: return s->desc_p0;
    case 0xde08: return s->cfg;
    case 0xde0c: return s->running ? 1 : 0;
    case 0xde20: return s->int_status;
    case 0xde24: return s->int_mask;
    case 0xff00: return s->violations;
    case 0xff04: return s->ops;
    case 0xff08: return s->descs;
    case 0xff0c: return s->bytes_in;
    case 0xff10: return s->bytes_out;
    case 0xff14: return s->irqs;
    case 0xff20: return s->fault;
    case 0xff24: return s->fault_count;
    }
    VIOLATION(s, "read of unknown register 0x%x", (unsigned)a);
    return 0;
}

static void cesa_write(void *opaque, hwaddr a, uint64_t v64, unsigned size)
{
    MvCesaState *s = opaque;
    uint32_t v = v64;

    switch (a) {
    case 0x800: s->byte_cnt = v; break;
    case 0x810: s->src = v; break;
    case 0x820: s->dst = v; break;
    case 0x830:
        if (s->running) {
            VIOLATION(s, "next descriptor written while running");
        }
        s->next = v;
        break;
    case 0x840:
        if (s->running && !s->stalled && (v & TDMA_EN)) {
            VIOLATION(s, "TDMA control written while running");
        }
        s->control = v & 0x3fff;
        break;
    case 0x8c8: s->err_cause &= v; break;
    case 0x8cc: s->err_mask = v; break;
    case 0xa00 ... 0xa3c: s->win[(a - 0xa00) / 4] = v; break;
    case 0xdd00 ... 0xdd10:
        if (s->running) {
            VIOLATION(s, "digest register written while running");
        }
        s->ivdig[(a - 0xdd00) / 4] = v;
        break;
    case 0xdd28 ... 0xdd30: break;
    case 0xdd68: break;
    case 0xde00:
        if (v & 4) {
            cesa_abort(s);
        } else if (v & 1) {
            cesa_start(s);
        }
        break;
    case 0xde04: s->desc_p0 = v & 0x1ff8; break;
    case 0xde08: s->cfg = v; break;
    case 0xde20: s->int_status &= v; update_irq(s); break;
    case 0xde24: s->int_mask = v; update_irq(s); break;
    case 0xff20:
        s->fault = v;
        if (!v && s->stalled) {
            cesa_abort(s);
        }
        break;
    case 0xff24: s->fault_count = v; break;
    default:
        VIOLATION(s, "write of unknown register 0x%x", (unsigned)a);
    }
}

static const MemoryRegionOps cesa_ops = {
    .read = cesa_read,
    .write = cesa_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .impl = { .min_access_size = 4, .max_access_size = 4 },
};

static void cesa_realize(DeviceState *dev, Error **errp)
{
    MvCesaState *s = MV_CESA(dev);
    SysBusDevice *sbd = SYS_BUS_DEVICE(dev);

    memory_region_init_io(&s->iomem, OBJECT(dev), &cesa_ops, s, "mv-cesa",
                          0x10000);
    sysbus_init_mmio(sbd, &s->iomem);
    memory_region_init_ram(&s->sram, OBJECT(dev), "mv-cesa.sram", 0x1000,
                           &error_fatal);
    sysbus_init_mmio(sbd, &s->sram);
    sysbus_init_irq(sbd, &s->irq);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cesa_run, s);
}

static const Property cesa_props[] = {
    DEFINE_PROP_UINT32("sram-addr", MvCesaState, sram_addr, 0),
    DEFINE_PROP_UINT32("dram-size", MvCesaState, dram_size, 0),
    DEFINE_PROP_UINT32("tdma-ps", MvCesaState, tdma_ps, 4000),
    DEFINE_PROP_UINT32("aes-ps", MvCesaState, aes_ps, 8000),
    DEFINE_PROP_UINT32("desc-ns", MvCesaState, desc_ns, 100),
    DEFINE_PROP_UINT32("fault", MvCesaState, fault, 0),
};

static void cesa_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = cesa_realize;
    dc->desc = "Marvell CESA crypto engine (Kirkwood), strict test model";
    device_class_set_props(dc, cesa_props);
}

static const TypeInfo cesa_info = {
    .name = TYPE_MV_CESA,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(MvCesaState),
    .class_init = cesa_class_init,
};

static void cesa_register(void)
{
    type_register_static(&cesa_info);
}
type_init(cesa_register)
