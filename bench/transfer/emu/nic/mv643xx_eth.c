/*
 * Marvell mv643xx / Kirkwood gigabit Ethernet controller, one port, enough of
 * it to run Linux' mv643xx_eth driver, with or without a PHY (phy=on).
 *
 * This is a test tool for the driver's software: descriptor handling, buffer
 * ownership, TSO, checksum flags, scatter-gather. It was written from what the
 * Linux driver expects, not from the chip, and says nothing about timing, cache
 * coherency or undocumented behaviour of the real hardware.
 *
 * The model is stricter than hardware where that finds bugs: buffers that break
 * the documented alignment rules, or frames with a checksum the hardware cannot
 * generate, are reported on stderr and counted.
 *
 * Flow control follows chapter 8.17 and tables 428 and 430 of the functional
 * specification (MV-S104860-00 Rev. E). With peer-fifo=BYTES the other side of
 * the cable has a receive buffer of that size, and its host does not empty it for
 * peer-stall-us out of every peer-period-us. A frame that does not fit is lost.
 * If both sides have agreed to flow control (lp-pause=on), the other side sends
 * pause frames before that happens.
 *
 * dma-stuck=1: the transmit queue does not stop as long as there is a link, 2: it
 * never stops.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "hw/qdev-properties.h"
#include "net/net.h"
#include "net/checksum.h"
#include "net/eth.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "exec/address-spaces.h"
#include "system/system.h"
#include "qom/object.h"

#define TYPE_MV643XX_ETH "mv643xx-eth"
OBJECT_DECLARE_SIMPLE_TYPE(MvEthState, MV643XX_ETH)

#define REGS_SIZE           0x4000
#define P(x)                (0x400 + (x))
#define SMI                 0x004
#define SMI_ERR_CAUSE       0x080
#define  SMI_READ_OP        (1u << 26)
#define  SMI_READ_VALID     (1u << 27)
#define PORT_CONFIG         P(0x000)
#define  RXCSUM_PSEUDO      0x02000000
#define SDMA_CONFIG         P(0x01c)
#define PORT_SERIAL_CONTROL P(0x03c)
#define  SERIAL_PORT_ENABLE 0x00000001
#define  FORCE_LINK_PASS    0x00000002
#define  AN_FC_DISABLE      0x00000008
#define  PAUSE_ADV          0x00000010
#define  FORCE_FC_MODE      0x00000060
#define  FORCE_BP_MODE      0x00000180
#define  NOT_LINK_FAIL      0x00000400
#define  SET_FC_EN          0x00400000
#define PORT_STATUS         P(0x044)
#define TXQ_COMMAND         P(0x048)
#define INT_CAUSE           P(0x060)
#define INT_CAUSE_EXT       P(0x064)
#define INT_MASK            P(0x068)
#define INT_MASK_EXT        P(0x06c)
#define RXQ_CURRENT         P(0x20c)
#define RXQ_COMMAND         P(0x280)
#define TXQ_CURRENT         P(0x2c0)

#define INT_EXT             0x00000002
#define INT_RX_0            0x00000004
#define INT_EXT_LINK        0x00100000
#define INT_TX_END_0        0x00080000

#define OWNED               0x80000000u
#define ERR_SUMMARY         0x00000001
/* RX status */
#define RX_L4_OK            0x40000000
#define RX_ENABLE_INT       0x20000000
#define RX_FIRST            0x08000000
#define RX_LAST             0x04000000
#define RX_IP_HDR_OK        0x02000000
#define RX_IPV4             0x01000000
/* TX command */
#define TX_ENABLE_INT       0x00800000
#define TX_GEN_CRC          0x00400000
#define TX_FIRST            0x00200000
#define TX_LAST             0x00100000
#define TX_ZERO_PAD         0x00080000
#define TX_IP_CSUM          0x00040000
#define TX_L4_CSUM          0x00020000

#define MAX_FRAME           10240

typedef struct { uint32_t cmd_sts, w1, buf_ptr, next; } Desc;

struct MvEthState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    NICState *nic;
    NICConf conf;
    qemu_irq irq;
    QEMUTimer *tx_timer, *rx_timer;
    uint32_t csum_limit;        /* largest IP packet with hardware checksum */
    uint32_t ns_per_byte;
    uint32_t rx_coal_us;
    uint32_t regs[REGS_SIZE / 4];
    bool tx_on, rx_on, rx_int_pending;
    uint32_t frames_bad;

    /* Link: always up without a PHY */
    bool phy, lp_pause, phy_link, phy_lost, mac_link, tx_stopping;
    uint16_t phyreg[32];
    QEMUTimer *link_timer;

    /* Flow control, and the other side of the cable */
    int64_t pause_until;
    uint32_t dma_stuck, mib_fc, peer_fifo, peer_stall_us, peer_period_us, peer_ns_per_byte;
    double peer_level;
    int64_t peer_time;
    bool peer_pausing;
    uint32_t peer_lost, peer_pauses;
    QEMUTimer *peer_timer;
    Notifier exit;
};

#define R(off) s->regs[(off) / 4]

static void mv_complain(MvEthState *s, const char *what, uint32_t a, uint32_t b)
{
    if (s->frames_bad++ < 50) {
        fprintf(stderr, "mv643xx-eth: DRIVER BUG: %s (0x%x 0x%x)\n", what, a, b);
    }
}

static void mv_update_irq(MvEthState *s)
{
    uint32_t cause = R(INT_CAUSE) & ~INT_EXT;

    if (R(INT_CAUSE_EXT) & R(INT_MASK_EXT)) {
        cause |= INT_EXT;
    }
    qemu_set_irq(s->irq, !!(cause & R(INT_MASK)));
}

static void mv_read_desc(uint32_t addr, Desc *d)
{
    address_space_read(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED,
                       d, sizeof(*d));
    d->cmd_sts = le32_to_cpu(d->cmd_sts);
    d->w1 = le32_to_cpu(d->w1);
    d->buf_ptr = le32_to_cpu(d->buf_ptr);
    d->next = le32_to_cpu(d->next);
}

static void mv_write_u32(uint32_t addr, uint32_t v)
{
    v = cpu_to_le32(v);
    address_space_write(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED,
                        &v, 4);
}

static bool tx_l4_ok(const uint8_t *f, int len)
{
    /* Checksum a copy and compare, to find frames the driver got wrong */
    g_autofree uint8_t *c = g_memdup2(f, len);

    if (len < 34 || lduw_be_p(f + 12) != ETH_P_IP) {
        return true;
    }
    net_checksum_calculate(c, len, CSUM_ALL);
    return !memcmp(c, f, len);
}

static int64_t mv_now(void)
{
    return qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
}

static bool mv_link(MvEthState *s)
{
    if (!s->phy) {
        return true;
    }
    return (R(PORT_SERIAL_CONTROL) & FORCE_LINK_PASS) ||
           (s->phy_link && (R(PORT_SERIAL_CONTROL) & NOT_LINK_FAIL));
}

/* <EnFC> of the port status register */
static bool mv_obeys_pause(MvEthState *s)
{
    if (R(PORT_SERIAL_CONTROL) & AN_FC_DISABLE) {
        return R(PORT_SERIAL_CONTROL) & SET_FC_EN;
    }
    return s->phy && s->phy_link && (s->phyreg[4] & s->phyreg[5] & 0x400);
}

static bool mv_paused(MvEthState *s)
{
    return mv_now() < s->pause_until;
}

static void mv_kick_tx(MvEthState *s)
{
    if (s->tx_on) {
        timer_mod(s->tx_timer, mv_now() + 1000);
    }
}

static void mv_pause_frame(MvEthState *s, unsigned quanta)
{
    s->mib_fc++;
    if (mv_obeys_pause(s)) {
        /* 512 bit times each, at 1 Gb/s */
        s->pause_until = quanta ? mv_now() + quanta * 512ll : 0;
        mv_kick_tx(s);
    }
}

static double peer_active(MvEthState *s, int64_t t)
{
    int64_t period = s->peer_period_us * 1000ll, stall = s->peer_stall_us * 1000ll;

    return (double)(t / period) * (period - stall) + MAX(0, t % period - stall);
}

static void peer_drain(MvEthState *s)
{
    int64_t now = mv_now();

    s->peer_level -= (peer_active(s, now) - peer_active(s, s->peer_time)) /
                     s->peer_ns_per_byte;
    s->peer_level = MAX(s->peer_level, 0);
    s->peer_time = now;
}

static bool peer_can_pause(MvEthState *s)
{
    return s->phy && s->lp_pause && (s->phyreg[4] & 0x400);
}

/* Is there room for this frame in the buffer of the other side? */
static bool peer_takes(MvEthState *s, unsigned len)
{
    if (!s->peer_fifo) {
        return true;
    }
    peer_drain(s);
    if (s->peer_level + len > s->peer_fifo) {
        s->peer_lost++;
        return false;
    }
    s->peer_level += len;
    if (!s->peer_pausing && peer_can_pause(s) &&
        s->peer_level > s->peer_fifo * 0.6) {
        s->peer_pausing = true;
        s->peer_pauses++;
        mv_pause_frame(s, 0xffff);
        timer_mod(s->peer_timer, mv_now() + 20000);
    }
    return true;
}

static void peer_tick(void *opaque)
{
    MvEthState *s = opaque;

    peer_drain(s);
    if (s->peer_level < s->peer_fifo * 0.3) {
        s->peer_pausing = false;
        mv_pause_frame(s, 0);
    } else {
        timer_mod(s->peer_timer, mv_now() + 20000);
    }
}

static void mv_exit(Notifier *n, void *data)
{
    MvEthState *s = container_of(n, MvEthState, exit);

    if (s->peer_fifo) {
        fprintf(stderr, "mv643xx-eth: the other side lost %u frames and paused us %u times\n",
                s->peer_lost, s->peer_pauses);
    }
}

/* Something about the link may have changed */
static void mv_update_link(MvEthState *s)
{
    bool link = mv_link(s);

    if (!s->phy || link == s->mac_link) {
        return;
    }
    s->mac_link = link;
    R(INT_CAUSE_EXT) |= INT_EXT_LINK;
    if (link) {
        mv_kick_tx(s);
    } else {
        s->pause_until = 0;
        /* "The ENQ bits are cleared on link down" */
        if (s->dma_stuck < 2) {
            s->tx_on = s->tx_stopping = false;
        }
        if (!(R(PORT_SERIAL_CONTROL) & AN_FC_DISABLE)) {
            /* The MAC writes to the PHY what it can do */
            s->phyreg[4] &= ~0xc00;
            if (R(PORT_SERIAL_CONTROL) & PAUSE_ADV) {
                s->phyreg[4] |= 0x400;
            }
        }
    }
    mv_update_irq(s);
}

static void phy_link_up(void *opaque)
{
    MvEthState *s = opaque;

    s->phy_link = true;
    s->phyreg[1] |= 0x0024;             /* link, negotiation complete */
    s->phyreg[5] = 0x41e1 | (s->lp_pause ? 0xc00 : 0);
    s->phyreg[10] = 0x7c00;
    mv_update_link(s);
}

static void phy_negotiate(MvEthState *s)
{
    s->phy_link = false;
    s->phy_lost = true;
    s->phyreg[1] &= ~0x0024;
    s->phyreg[5] = s->phyreg[10] = 0;
    mv_update_link(s);
    /* IEEE 802.3: silence for at least 1.2 s, then the negotiation */
    timer_mod(s->link_timer, mv_now() + 1700000000ll);
}

static void phy_reset(MvEthState *s)
{
    memset(s->phyreg, 0, sizeof(s->phyreg));
    s->phyreg[0] = 0x1140;
    s->phyreg[1] = 0x7949;
    s->phyreg[2] = 0x0141;              /* Marvell 88E1116R */
    s->phyreg[3] = 0x0e40;
    s->phyreg[4] = 0x01e1;
    s->phyreg[9] = 0x0300;
    s->phyreg[15] = 0x3000;
}

static void mv_smi(MvEthState *s, uint32_t val)
{
    unsigned addr = (val >> 16) & 31, reg = (val >> 21) & 31;

    R(SMI_ERR_CAUSE) |= 0x10;
    if (val & SMI_READ_OP) {
        uint16_t v = !s->phy || addr ? 0xffff : s->phyreg[reg];

        /* A link that was away is reported once, even if it is back */
        if (reg == 1 && s->phy && !addr) {
            v &= s->phy_lost ? ~0x4 : 0xffff;
            s->phy_lost = !s->phy_link;
        }
        R(SMI) = v | (val & 0x07ff0000) | SMI_READ_VALID;
        return;
    }
    R(SMI) = val & 0x07ffffff;
    val &= 0xffff;
    /* Other pages than 0 are not there */
    if (!s->phy || addr || (reg != 22 && s->phyreg[22])) {
        return;
    }
    switch (reg) {
    case 0:
        s->phyreg[0] = val & ~0x8200;
        if (val & 0x8200) {
            phy_negotiate(s);
        }
        break;
    case 1: case 2: case 3: case 5: case 10: case 15: case 17:
        break;
    default:
        s->phyreg[reg] = val;
    }
}

/* Transmit one frame, false if there is none */
static bool mv_tx_one(MvEthState *s, unsigned *bytes)
{
    static uint8_t frame[MAX_FRAME + 64];
    uint32_t addr = R(TXQ_CURRENT), first_cmd = 0;
    unsigned len = 0;
    int n = 0;
    Desc d;

    for (;;) {
        unsigned cnt;

        mv_read_desc(addr, &d);
        if (!(d.cmd_sts & OWNED)) {
            if (n) {
                mv_complain(s, "TX frame without a last descriptor", addr, n);
            }
            return false;
        }
        cnt = d.w1 >> 16;
        if (!n) {
            first_cmd = d.cmd_sts;
            if (!(d.cmd_sts & TX_FIRST)) {
                mv_complain(s, "TX frame without the first flag", addr, d.cmd_sts);
            }
        } else if (d.cmd_sts & TX_FIRST) {
            mv_complain(s, "TX first flag inside a frame", addr, n);
        }
        if (!cnt) {
            mv_complain(s, "TX descriptor without data", addr, d.cmd_sts);
        }
        if (cnt <= 8 && (d.buf_ptr & 7)) {
            mv_complain(s, "TX short unaligned buffer", d.buf_ptr, cnt);
        }
        if (len + cnt > MAX_FRAME) {
            mv_complain(s, "TX frame too long", len, cnt);
            cnt = 0;
        }
        address_space_read(&address_space_memory, d.buf_ptr,
                           MEMTXATTRS_UNSPECIFIED, frame + len, cnt);
        len += cnt;
        n++;
        /* Give the descriptor back. The first one last would be nicer, but
         * hardware closes them in order, too. */
        mv_write_u32(addr, d.cmd_sts & ~OWNED);
        addr = d.next;
        R(TXQ_CURRENT) = addr;
        if (d.cmd_sts & TX_LAST) {
            break;
        }
    }

    if (first_cmd & (TX_L4_CSUM | TX_IP_CSUM)) {
        if (len - 14 > s->csum_limit) {
            mv_complain(s, "TX checksum offload for a too large packet", len, s->csum_limit);
        } else {
            net_checksum_calculate(frame, len, CSUM_ALL);
        }
    } else if (!tx_l4_ok(frame, len)) {
        mv_complain(s, "TX frame without a valid checksum and without offload", len, first_cmd);
    }
    if (len < 60 && (d.cmd_sts & TX_ZERO_PAD)) {
        memset(frame + len, 0, 60 - len);
        len = 60;
    }
    if (peer_takes(s, len + 24)) {
        qemu_send_packet(qemu_get_queue(s->nic), frame, len);
    }
    if (d.cmd_sts & TX_ENABLE_INT) {
        R(INT_CAUSE_EXT) |= 1;
    }
    *bytes += len + 24;
    return true;
}

static void mv_tx_timer(void *opaque)
{
    MvEthState *s = opaque;
    unsigned bytes = 0;
    int i;

    if (mv_paused(s)) {
        timer_mod(s->tx_timer, s->pause_until);
        return;
    }
    if (s->tx_stopping) {
        s->tx_on = s->tx_stopping = false;
    }
    if (!mv_link(s)) {
        return;                 /* the link timer or the driver start it again */
    }
    for (i = 0; s->tx_on && i < 8 && !mv_paused(s); i++) {
        if (!mv_tx_one(s, &bytes)) {
            if (s->dma_stuck) {
                bytes += 25000;         /* look again a little later */
                break;
            }
            s->tx_on = false;
            R(INT_CAUSE) |= INT_TX_END_0;
        }
    }
    if (s->tx_on) {
        timer_mod(s->tx_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  bytes * s->ns_per_byte);
    }
    mv_update_irq(s);
}

static void mv_rx_timer(void *opaque)
{
    MvEthState *s = opaque;

    s->rx_int_pending = false;
    R(INT_CAUSE) |= INT_RX_0;
    mv_update_irq(s);
}

static bool mv_can_receive(NetClientState *nc)
{
    MvEthState *s = qemu_get_nic_opaque(nc);
    Desc d;

    if (!mv_link(s)) {
        return true;            /* into the void */
    }
    if (!s->rx_on) {
        return false;
    }
    mv_read_desc(R(RXQ_CURRENT), &d);
    return d.cmd_sts & OWNED;
}

static ssize_t mv_receive(NetClientState *nc, const uint8_t *buf, size_t size)
{
    MvEthState *s = qemu_get_nic_opaque(nc);
    static uint8_t frame[MAX_FRAME + 64];
    uint32_t addr = R(RXQ_CURRENT), sts = RX_FIRST;
    size_t len, off = 0;
    Desc d;

    if (size >= 18 && !memcmp(buf, "\x01\x80\xc2\x00\x00\x01\x00", 6) &&
        lduw_be_p(buf + 12) == 0x8808 && lduw_be_p(buf + 14) == 1) {
        mv_pause_frame(s, lduw_be_p(buf + 16));
        return size;
    }
    if (!mv_link(s)) {
        return size;
    }
    if (!mv_can_receive(nc)) {
        return 0;
    }
    if (size > 9700) {
        return size;
    }
    /* Two bytes of padding in front, CRC behind */
    frame[0] = frame[1] = 0;
    memcpy(frame + 2, buf, size);
    len = size + 2;
    if (len < 62) {
        memset(frame + len, 0, 62 - len);
        len = 62;
    }
    memset(frame + len, 0xcc, 4);
    len += 4;

    if (size >= 34 && lduw_be_p(buf + 12) == ETH_P_IP) {
        sts |= RX_IPV4 | RX_IP_HDR_OK;
        if ((R(PORT_CONFIG) & RXCSUM_PSEUDO) && tx_l4_ok(buf, size) &&
            (buf[23] == IP_PROTO_TCP || buf[23] == IP_PROTO_UDP) &&
            !(lduw_be_p(buf + 20) & 0x3fff)) {
            sts |= RX_L4_OK;
        }
    }

    while (off < len) {
        unsigned room, part;

        mv_read_desc(addr, &d);
        if (!(d.cmd_sts & OWNED)) {
            break;              /* overrun in the middle of a frame */
        }
        room = d.w1 & 0xfff8;
        if (d.buf_ptr & 7) {
            mv_complain(s, "RX buffer not aligned to 8 bytes", d.buf_ptr, room);
        }
        part = MIN(room, len - off);
        address_space_write(&address_space_memory, d.buf_ptr,
                            MEMTXATTRS_UNSPECIFIED, frame + off, part);
        off += part;
        if (off == len) {
            sts |= RX_LAST;
        }
        mv_write_u32(addr + 4, (d.w1 & 0xffff) | (uint32_t)len << 16);
        smp_wmb();
        mv_write_u32(addr, sts);
        sts &= ~RX_FIRST;
        addr = d.next;
    }
    R(RXQ_CURRENT) = addr;

    if (!s->rx_int_pending) {
        s->rx_int_pending = true;
        timer_mod(s->rx_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  s->rx_coal_us * 1000);
    }
    return size;
}

static uint64_t mv_read(void *opaque, hwaddr off, unsigned size)
{
    MvEthState *s = opaque;

    switch (off) {
    case PORT_STATUS:
        /* up, full duplex, flow control, gigabit, TX busy or FIFO empty */
        return (mv_link(s) ? 0x2 : 0) | 0x4 | (mv_obeys_pause(s) ? 0x8 : 0) | 0x10 |
               (s->tx_on ? (mv_paused(s) ? 0 : 0x80) : 0x400);
    case TXQ_COMMAND:
        return s->tx_on;
    case RXQ_COMMAND:
        return s->rx_on;
    case INT_CAUSE:
        return (R(INT_CAUSE) & ~INT_EXT) |
               ((R(INT_CAUSE_EXT) & R(INT_MASK_EXT)) ? INT_EXT : 0);
    case 0x1000 ... 0x107f:     /* MIB counters, cleared by reading */
        if (off == 0x1058) {
            uint32_t v = s->mib_fc;

            s->mib_fc = 0;
            return v;
        }
        return 0;
    }
    return R(off);
}

static void mv_write(void *opaque, hwaddr off, uint64_t val, unsigned size)
{
    MvEthState *s = opaque;

    switch (off) {
    case INT_CAUSE:
    case INT_CAUSE_EXT:
        R(off) &= val;
        mv_update_irq(s);
        return;
    case INT_MASK:
    case INT_MASK_EXT:
        R(off) = val;
        mv_update_irq(s);
        return;
    case TXQ_COMMAND:
        if ((val & 0x100) && s->tx_on &&
            (s->dma_stuck == 2 || (s->dma_stuck && mv_link(s)))) {
            return;
        }
        if ((val & 0x100) && s->tx_on && mv_paused(s)) {
            s->tx_stopping = true;      /* not before the frame is out */
        } else if (val & 0x100) {
            s->tx_on = false;
            timer_del(s->tx_timer);
        }
        if ((val & 1) && !s->tx_on && mv_link(s)) {
            s->tx_on = true;
            timer_mod(s->tx_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 1000);
        }
        return;
    case PORT_SERIAL_CONTROL:
        if (s->phy) {
            uint32_t free = SERIAL_PORT_ENABLE | FORCE_LINK_PASS | FORCE_FC_MODE |
                            FORCE_BP_MODE | NOT_LINK_FAIL;

            if ((R(off) & SERIAL_PORT_ENABLE) && s->tx_on && ((val ^ R(off)) & ~free)) {
                mv_complain(s, "serial control changed while sending", R(off), val);
            }
            if (val & FORCE_FC_MODE) {
                mv_complain(s, "sends pause frames", val, 0);
            }
        } else if (val & ~R(off) & SERIAL_PORT_ENABLE) {
            /* The link comes up as soon as the port is enabled */
            R(INT_CAUSE_EXT) |= INT_EXT_LINK;
        }
        if (!(val & SERIAL_PORT_ENABLE)) {
            /* No document says that a pause ends in another way */
            s->pause_until = 0;
            if (s->tx_on && s->phy && (R(off) & SERIAL_PORT_ENABLE)) {
                mv_complain(s, "port disabled while the DMA is running", R(off), val);
            }
            if (s->dma_stuck < 2) {
                s->tx_on = s->tx_stopping = false;
            }
        }
        R(off) = val;
        mv_update_link(s);
        mv_update_irq(s);
        return;
    case SMI:
        mv_smi(s, val);
        return;
    case RXQ_COMMAND:
        if (val & 0x100) {
            s->rx_on = false;
        }
        if (val & 1) {
            s->rx_on = true;
            qemu_flush_queued_packets(qemu_get_queue(s->nic));
        }
        return;
    }
    R(off) = val;
}

static const MemoryRegionOps mv_ops = {
    .read = mv_read,
    .write = mv_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
};

static NetClientInfo net_mv_info = {
    .type = NET_CLIENT_DRIVER_NIC,
    .size = sizeof(NICState),
    .can_receive = mv_can_receive,
    .receive = mv_receive,
};

static void mv_reset(DeviceState *dev)
{
    MvEthState *s = MV643XX_ETH(dev);

    memset(s->regs, 0, sizeof(s->regs));
    s->tx_on = s->rx_on = s->rx_int_pending = s->tx_stopping = false;
    s->pause_until = 0;
    s->mac_link = s->phy_link = false;
    if (s->phy) {
        phy_reset(s);
        phy_negotiate(s);
    }
    timer_del(s->tx_timer);
    timer_del(s->rx_timer);
}

/* The driver refills the ring without telling the device, so look again */
static void mv_poll_rx(void *opaque)
{
    MvEthState *s = opaque;

    if (s->rx_on) {
        qemu_flush_queued_packets(qemu_get_queue(s->nic));
    }
}

static void mv_rx_tick(void *opaque)
{
    MvEthState *s = opaque;

    mv_rx_timer(s);
    mv_poll_rx(s);
}

static QEMUTimer *poll_timer;
static void mv_poll_tick(void *opaque)
{
    mv_poll_rx(opaque);
    timer_mod(poll_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 200000);
}

static void mv_realize(DeviceState *dev, Error **errp)
{
    MvEthState *s = MV643XX_ETH(dev);

    memory_region_init_io(&s->iomem, OBJECT(s), &mv_ops, s, "mv643xx-eth", REGS_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->iomem);
    sysbus_init_irq(SYS_BUS_DEVICE(dev), &s->irq);
    s->tx_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, mv_tx_timer, s);
    s->rx_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, mv_rx_tick, s);
    poll_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, mv_poll_tick, s);
    timer_mod(poll_timer, 1000000);
    s->link_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, phy_link_up, s);
    s->peer_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, peer_tick, s);
    s->exit.notify = mv_exit;
    qemu_add_exit_notifier(&s->exit);
    qemu_macaddr_default_if_unset(&s->conf.macaddr);
    s->nic = qemu_new_nic(&net_mv_info, &s->conf, object_get_typename(OBJECT(dev)),
                          dev->id, &dev->mem_reentrancy_guard, s);
    qemu_format_nic_info_str(qemu_get_queue(s->nic), s->conf.macaddr.a);
}

static const Property mv_properties[] = {
    DEFINE_NIC_PROPERTIES(MvEthState, conf),
    DEFINE_PROP_UINT32("csum-limit", MvEthState, csum_limit, 1600),
    DEFINE_PROP_UINT32("ns-per-byte", MvEthState, ns_per_byte, 8),
    DEFINE_PROP_UINT32("rx-coal-us", MvEthState, rx_coal_us, 250),
    DEFINE_PROP_BOOL("phy", MvEthState, phy, false),
    DEFINE_PROP_BOOL("lp-pause", MvEthState, lp_pause, false),
    DEFINE_PROP_UINT32("dma-stuck", MvEthState, dma_stuck, 0),
    DEFINE_PROP_UINT32("peer-fifo", MvEthState, peer_fifo, 0),
    DEFINE_PROP_UINT32("peer-stall-us", MvEthState, peer_stall_us, 1000),
    DEFINE_PROP_UINT32("peer-period-us", MvEthState, peer_period_us, 20000),
    DEFINE_PROP_UINT32("peer-ns-per-byte", MvEthState, peer_ns_per_byte, 4),
};

static void mv_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = mv_realize;
    dc->desc = "Marvell mv643xx Ethernet (driver test model)";
    device_class_set_legacy_reset(dc, mv_reset);
    device_class_set_props(dc, mv_properties);
    set_bit(DEVICE_CATEGORY_NETWORK, dc->categories);
}

static const TypeInfo mv_info = {
    .name = TYPE_MV643XX_ETH,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(MvEthState),
    .class_init = mv_class_init,
};

static void mv_register_types(void)
{
    type_register_static(&mv_info);
}
type_init(mv_register_types)
