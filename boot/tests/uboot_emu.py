# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the NAS's real U-Boot 1.1.4 machine code against fake disks and a fake flash chip.

What is real:  start_armboot, the environment CRC check and defaults, the autoboot loop, the command
               parser, `run`, `setenv`, `ide`, `mw`, `cmp`, `cp`, `iminfo`, `bootm` and the ATAG code.
What is fake:  SATA sector transfers, UARTs, delays, the reset line and the SPI read function.
So this proves what the boot script does. It proves nothing about SATA timing or the kernel.

The U-Boot binary is not ours to share. Pass the path of your own (mtd0.bin of the backup).
The addresses below belong to one exact build and are checked with a hash before anything runs.
"""
import gc
import hashlib
import struct
import zlib

try:
    from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_PROT_ALL
    from unicorn import arm_const as A
except ImportError:                             # the made-up settings and images at the end need no emulator
    Uc = None

BASE = 0x5FFE00                      # file offset 0 is loaded here (boot header is 0x200 long)
CODE_END = 0x672628
CODE_SHA256 = "18aa3aabb9ce5a1c5edbf9bdc26c4390f5d63a768765be48acb67ae36634b626"
SECTOR = 512
RAM = 128 * 1024 * 1024                # enough for everything the boot script touches
FLASH = 0xF8000000
ENV_OFF = 0x80000

GD = 0x600000 - 0x34
IDE_DESC, IDE_DESC_SIZE = 0x685108, 0x64
CURR_DEVICE = 0x671144
IDE_READ_FN = 0x60E410

MAX_INSN = 4_000_000_000


class Disk:
    """A sparse disk. Faults: 'read' and 'write' fail, 'lie' = write reports success but is lost."""

    def __init__(self, sectors=1953525168, fault=None):
        self.s, self.sectors, self.fault, self.writes = {}, sectors, fault, []

    def read(self, lba, n):
        return b"".join(self.s.get(i, b"\0" * SECTOR) for i in range(lba, lba + n))

    def write(self, lba, data):
        for i in range(0, len(data), SECTOR):
            self.s[lba + i // SECTOR] = bytes(data[i:i + SECTOR])


class Result:
    def __init__(self):
        self.how, self.regs, self.console, self.uart1, self.ide = None, None, "", [], []
        self.atags, self.flash_writes = {}, 0
        self.mem = None
        self.timer_writes, self.watchdog = [], False


class UBoot:
    def __init__(self, path, flash, disks, button=False, fast_crc=True, fast_cp=False, power_cut_at=None):
        blob = open(path, "rb").read()
        got = hashlib.sha256(blob[0x200:CODE_END - BASE]).hexdigest()
        if got != CODE_SHA256:
            raise SystemExit("this is not the U-Boot build these tests were written for: " + got)
        self.code_hash = got
        assert len(flash) == 16 * 1024 * 1024
        gc.collect()                                           # frees the memory of earlier machines
        self.disks, self.button, self.r = disks, button, Result()
        self.power_cut_at, self.ide_writes = power_cut_at, 0
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_926)
        uc.mem_map(0, RAM, UC_PROT_ALL)
        uc.mem_map(FLASH, len(flash), UC_PROT_ALL)
        uc.mem_write(FLASH, bytes(flash))
        self.mmio = {}
        uc.mmio_map(0xF1000000, 0x100000, self._mmio_r, None, self._mmio_w, None)
        uc.mem_write(0x600000, blob[0x200:CODE_END - BASE])
        self._hooks(fast_crc)
        if fast_cp:
            self._fn(0x630178, self._cp)
        self._ide_init()

    # --- register file -------------------------------------------------------------------------
    def _mmio_r(self, uc, off, size, _):
        if off in (0x12014, 0x12114):
            return 0x60                                        # UART: transmitter empty, nothing received
        if off == 0x10034:
            return 0x6282 << 16 | 0x1                          # not used by the code under test
        return self.mmio.get(off & ~3, 0) >> (8 * (off & 3)) & ((1 << 8 * size) - 1)

    def _mmio_w(self, uc, off, size, val, _):
        self.mmio[off & ~3] = val
        if off in (0x20300, 0x20324, 0x20108):
            self.r.timer_writes.append((off, val))

    # --- helpers -------------------------------------------------------------------------------
    def reg(self, n):
        return self.uc.reg_read(getattr(A, "UC_ARM_REG_" + n.upper()))

    def setreg(self, n, v):
        self.uc.reg_write(getattr(A, "UC_ARM_REG_" + n.upper()), v & 0xFFFFFFFF)

    def u32(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def cstr(self, a, limit=4096):
        b = bytes(self.uc.mem_read(a, limit))
        return b[:b.index(b"\0")].decode("latin1")

    def _stop(self, how):
        self.r.how = how
        self.r.watchdog = bool(self.mmio.get(0x20300, 0) & 0x10 and self.mmio.get(0x20108, 0) & 2)
        self.r.regs = [self.reg("r%d" % i) for i in range(4)]
        self.uc.emu_stop()

    def _fn(self, addr, py):
        """Replace the function at addr by a Python one. Its return value goes to r0."""
        def cb(uc, a, size, _):
            v = py()
            if self.r.how:
                return
            if v is not None:
                self.setreg("r0", v)
            self.setreg("pc", self.reg("lr"))
        self.uc.hook_add(UC_HOOK_CODE, cb, begin=addr, end=addr)

    # --- SATA ----------------------------------------------------------------------------------
    def _ide_init(self):
        """Leave the same state as the real ide_init: a slot per SATA channel, empty ones included."""
        cur = 0xFFFFFFFF
        for i in range(32):
            b = bytearray(IDE_DESC_SIZE)
            struct.pack_into("<II", b, 0, 1, i)
            b[0xB] = 0xFF
            d = self.disks[i] if i < len(self.disks) else None
            if d:
                b[0xB] = 0
                struct.pack_into("<II", b, 0x10, d.sectors, 512)
                cur = min(cur, i)
            struct.pack_into("<I", b, 0x60, IDE_READ_FN)
            self.uc.mem_write(IDE_DESC + i * IDE_DESC_SIZE, bytes(b))
        self.w32(CURR_DEVICE, cur)
        self.w32(0x688FF0 - 0xA2C, 1)
        self.w32(0x688FF0 - 0xA30, 2)

    def _block_io(self):
        dev, lba, n, buf = (self.reg("r%d" % i) for i in range(4))
        rd = self.u32(self.reg("sp"))
        d = self.disks[dev] if dev < len(self.disks) else None
        self.r.ide.append(("r" if rd else "w", dev, lba, n))
        if buf & 1 or not d:
            return 0
        if rd:
            if d.fault == "read" or (isinstance(d.fault, tuple) and d.fault[0] == "read" and d.fault[1] <= lba + n - 1 and lba <= d.fault[2]):
                return 0
            self.uc.mem_write(buf, d.read(lba, n))
            return n
        self.ide_writes += 1
        if self.power_cut_at == ("before", self.ide_writes):
            return self._stop("POWERCUT")
        if d.fault == "write":
            return 0
        d.writes.append((lba, n))
        if d.fault != "lie":
            d.write(lba, bytes(self.uc.mem_read(buf, n * SECTOR)))
        if self.power_cut_at == ("after", self.ide_writes):
            return self._stop("POWERCUT")
        return n

    def _cp(self):
        """cp.l SOURCE TARGET COUNT: the 11 MB copy of the QTS system takes most of the time otherwise."""
        a = [self.cstr(self.u32(self.reg("r3") + 4 * i), 64) for i in range(4)]
        assert a[0] == "cp.l"
        src, dst, n = (int(x, 16) for x in a[1:])
        self.uc.mem_write(dst, bytes(self.uc.mem_read(src, n * 4)))
        return 0

    # --- everything else that touches hardware ---------------------------------------------------
    def _hooks(self, fast_crc):
        r = self.r

        def puts():
            r.console += self.cstr(self.reg("r0"))
            return 0

        def putc():
            r.console += chr(self.reg("r0") & 0xFF)
            return 0

        def board_init():
            bd = self.u32(GD)
            self.w32(bd + 0x14, 0x20F)
            self.w32(bd + 0x18, 0x100)
            return 0

        def dram_init():
            bd = self.u32(GD)
            self.uc.mem_write(bd + 0x1C, struct.pack("<8I", 0, 0x10000000, 0x10000000, 0x10000000, 0, 0, 0, 0))
            return 0

        def sflash_read():
            src, dst, n = (self.reg("r%d" % i) for i in range(3))
            self.uc.mem_write(dst, bytes(self.uc.mem_read(src, n)))
            return 0

        def misc_init():
            self.setreg("pc", 0x602CDC)                        # the part that fills in missing variables

        zero = lambda: 0
        self._fn(0x6344C0, puts)
        self._fn(0x6345F8, putc)
        self._fn(0x60384C, board_init)
        self._fn(0x63D800, dram_init)
        self._fn(0x601DF4, sflash_read)
        self._fn(0x60DE44, self._block_io)
        self._fn(0x60E54C, lambda: (self._ide_init(), 0)[1])
        self._fn(0x61AAEC, lambda: (r.uart1.append(self.reg("r1") & 0xFF), 0)[1])
        self._fn(0x61ABC8, lambda: int(self.button))
        self._fn(0x622A0C, zero)                               # udelay
        self._fn(0x634614, zero)                               # tstc: no key pressed
        self._fn(0x60A62C, lambda: self._stop("RESET"))
        self._fn(0x62A134, lambda: self._stop("PROMPT"))       # readline: autoboot gave up
        self._fn(0x63935C, lambda: self._stop("RECOVERY"))     # QNAP reset-button recovery
        for a in (0x622A88, 0x63DA48, 0x6342D4, 0x62899C, 0x60C2D8, 0x6346EC, 0x635D44, 0x6342E4,
                  0x622880, 0x622884, 0x625C30, 0x602848, 0x641C8C, 0x604B38, 0x604B7C):
            self._fn(a, zero)
        for a in (0x60CD58,):                                  # clock report used to make up a MAC address
            self._fn(a, zero)
        # any attempt to change flash from the boot script would go through these commands
        for a in (0x62CE1C, 0x62C8D0, 0x630D80, 0x60BC2C, 0x6019F0):
            self._fn(a, lambda: (setattr(r, "flash_writes", r.flash_writes + 1), 1)[1])
        if fast_crc:
            def crc():
                p, buf, n = (self.reg("r%d" % i) for i in range(3))
                return zlib.crc32(bytes(self.uc.mem_read(buf, n)), p) & 0xFFFFFFFF
            self._fn(0x639430, crc)

        def jump(uc, a, size, _):
            r.entry = self.reg("r3")
            self._stop("BOOT")
            self._atags(r.regs[2])
        self.uc.hook_add(UC_HOOK_CODE, jump, begin=0x6423F8, end=0x6423F8)

        def misc(uc, a, size, _):
            misc_init()
        self.uc.hook_add(UC_HOOK_CODE, misc, begin=0x6039AC, end=0x6039AC)

    def _atags(self, p):
        while True:
            n, tag = self.u32(p), self.u32(p + 4)
            if not n:
                return
            body = bytes(self.uc.mem_read(p + 8, (n - 2) * 4))
            if tag == 0x54410009:
                self.r.atags["cmdline"] = body.split(b"\0")[0].decode()
            elif tag == 0x54420005:
                self.r.atags["initrd"] = struct.unpack("<II", body[:8])
            elif tag == 0x54410002:
                self.r.atags.setdefault("mem", []).append(struct.unpack("<II", body[:8]))
            p += n * 4

    def run(self):
        self.setreg("sp", 0x5FFF70)
        try:
            self.uc.emu_start(0x622E78, 0, count=0)
        except UcError as e:
            self.r.how = "CRASH %s at pc=%#x lr=%#x" % (e, self.reg("pc"), self.reg("lr"))
        return self.r


# --- synthetic images ---------------------------------------------------------------------------
def uimage(payload, load, entry, typ=2, name=b"test", bad_data=False, arch=2):
    dcrc = zlib.crc32(payload) & 0xFFFFFFFF
    if bad_data:
        dcrc ^= 1
    h = struct.pack(">7I4B32s", 0x27051956, 0, 0, len(payload), load, entry, dcrc, 5, arch, typ, 0, name.ljust(32, b"\0"))
    h = h[:4] + struct.pack(">I", zlib.crc32(h) & 0xFFFFFFFF) + h[8:]
    return h + payload


def multi(kernel, root, load, entry, **kw):
    kernel += b"\0" * (-len(kernel) % 4)
    return uimage(struct.pack(">III", len(kernel), len(root), 0) + kernel + root, load, entry, typ=4, **kw)


def env_block(pairs, size=0x1000, total=0x40000):
    text = b"".join(("%s=%s" % kv).encode() + b"\0" for kv in pairs) + b"\0"
    assert len(text) <= size - 4, "environment too large"
    data = text.ljust(size - 4, b"\0")
    return (struct.pack("<I", zlib.crc32(data) & 0xFFFFFFFF) + data).ljust(total, b"\xff")


def flash_image(env, kernel_payload=b"QTSKERNEL" * 1000, rootfs=b"QTSROOTFS" * 1000):
    f = bytearray(b"\xff" * (16 * 1024 * 1024))
    f[ENV_OFF:ENV_OFF + len(env)] = env
    k = uimage(kernel_payload, 0x8000, 0x8000, name=b"Linux-3.4.6")
    f[0x200000:0x200000 + len(k)] = k
    f[0x400000:0x400000 + len(rootfs)] = rootfs
    return bytes(f)


STOCK_CMD = "uart1 0x68;cp.l 0xf8200000 0x800000 0x80000;cp.l 0xf8400000 0xa00000 0x240000;bootm 0x800000"
STOCK_ARGS = "console=ttyS0,115200 root=/dev/ram initrd=0xa00000,0x900000 ramdisk=34816"
# The variables of a real TS-219P+; the MAC is made up.
STOCK_ENV = [
    ("baudrate", "115200"), ("loads_echo", "0"), ("ipaddr", "192.168.0.50"), ("serverip", "192.168.0.1"),
    ("rootpath", "/mnt/ARM_FS/"), ("netmask", "255.255.255.0"), ("run_diag", "yes"),
    ("console", "console=ttyS0,115200"), ("CASset", "min"), ("MALLOC_len", "1"), ("ethprime", "egiga0"),
    ("bootargs", STOCK_ARGS), ("bootcmd", STOCK_CMD), ("ethaddr", "00:50:43:00:00:00"), ("ethmtu", "1500"),
    ("usb0Mode", "host"), ("netretry", "no"), ("rcvrip", "169.254.100.100"), ("loadaddr", "0x02000000"),
    ("autoload", "no"), ("ethact", "egiga0"), ("stdin", "serial"), ("stdout", "serial"), ("stderr", "serial"),
    ("mainlineLinux", "no"), ("enaMonExt", "no"), ("enaCpuStream", "no"), ("enaWrAllo", "no"), ("pexMode", "RC"),
    ("disL2Cache", "no"), ("setL2CacheWT", "yes"), ("disL2Prefetch", "yes"), ("enaICPref", "yes"),
    ("enaDCPref", "yes"), ("sata_dma_mode", "yes"), ("netbsd_en", "no"), ("bootdelay", "1"), ("disaMvPnp", "no"),
    ("enaAutoRecovery", "yes"), ("pcieTune", "no"),
]
