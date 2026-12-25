# SPDX-License-Identifier: GPL-2.0-or-later
"""Our boot settings in an imitation of U-Boot 1.1.4, for everybody who has no copy of the real one.

It runs the text of the variables, command by command, with the rules that were read in the machine code of the real
U-Boot (see pc/mkenv.py): a list with ";" always goes on, one failed command makes the variable fail, and `run a b` stops
at the first one that fails. Everything else is as in uboot_emu.py, which runs the real one and has the last word.
"""
import mmap
import re
import struct
import zlib

from mkenv import STOCK_CMD

RAM = 128 << 20
FLASH = 0xF8000000
ENV_OFF = 0x80000
MAX_NESTED = 8          # a limit of ours: `run` inside `run` needs stack


class Result:
    def __init__(self):
        self.how, self.regs, self.atags, self.watchdog = None, None, {}, False
        self.flash_writes, self.timer_writes = 0, []


class End(Exception):
    pass


class UBoot:
    def __init__(self, _path, flash, disks, power_cut_at=None, **_):
        self.flash, self.disks, self.cut, self.writes = flash, disks, power_cut_at, 0
        self.ram, self.dev, self.r, self.timer, self.uc = mmap.mmap(-1, RAM), None, Result(), {}, self
        self.deepest = 0

    def mem_read(self, a, n):
        return self.flash[a - FLASH:a - FLASH + n] if a >= FLASH else self.ram[a:a + n]

    def run(self):
        block = self.flash[ENV_OFF:ENV_OFF + 4096]
        if struct.unpack("<I", block[:4])[0] == zlib.crc32(block[4:]):
            self.env = dict(v.decode().split("=", 1) for v in block[4:].split(b"\0\0")[0].split(b"\0"))
        else:                                            # the real one then uses the settings that are built into it. They start QTS
            self.env = {"bootcmd": STOCK_CMD}
        try:
            self.line(self.env["bootcmd"], 0)
            self.end("PROMPT")
        except End:
            pass
        return self.r

    def end(self, how):
        self.r.how = how
        self.r.watchdog = bool(self.timer.get(0xF1020300, 0) & 0x10 and self.timer.get(0xF1020108, 0) & 2)
        raise End

    def line(self, text, depth):
        good = True
        for command in text.split(";"):
            # each command gets the values of this moment
            words = re.sub(r"\$\((\w+)\)", lambda m: self.env.get(m.group(1), ""), command).split()
            if words:
                good &= bool(getattr(self, "do_" + words[0].replace(".", "_"))(words[1:], depth))
        return good

    def do_run(self, names, depth):
        self.deepest = max(self.deepest, depth + 1)
        assert depth < MAX_NESTED, "too many `run` inside each other"
        return all(n in self.env and self.line(self.env[n], depth + 1) for n in names)

    def do_setenv(self, w, _):
        self.env[w[0]] = " ".join(w[1:])
        return True

    def do_uart1(self, _w, _):
        return False

    def do_mw_l(self, w, _):
        a, v = int(w[0], 16), int(w[1], 16)
        n = int(w[2], 16) if len(w) > 2 else 1
        if a >= RAM:
            self.timer[a] = v
            self.r.timer_writes.append((a - 0xF1000000, v))
        else:
            self.ram[a:a + 4 * n] = struct.pack("<I", v) * n
        return True

    def do_cmp_l(self, w, _):
        a, b, n = (int(x, 16) for x in w)
        return self.ram[a:a + 4 * n] == self.ram[b:b + 4 * n]

    def do_cp_l(self, w, _):
        a, b, n = (int(x, 16) for x in w)
        self.ram[b:b + 4 * n] = self.mem_read(a, 4 * n).ljust(4 * n, b"\xff")
        return True

    def do_ide(self, w, _):
        if w[0] == "device":
            n = int(w[1])
            if n >= len(self.disks) or not self.disks[n]:
                return False
            self.dev = n
            return True
        d = self.disks[self.dev] if self.dev is not None else None
        a, lba, n = (int(x, 16) for x in w[1:])
        if not d:
            return False
        if w[0] == "read":
            f = d.fault
            if f == "read" or (isinstance(f, tuple) and f[1] <= lba + n - 1 and lba <= f[2]):
                return False
            self.ram[a:a + 512 * n] = d.read(lba, n)
            return True
        assert w[0] == "write"
        self.writes += 1
        if self.cut == ("before", self.writes):
            self.end("POWERCUT")
        if d.fault == "write":
            return False
        d.writes.append((lba, n))
        if d.fault != "lie":
            d.write(lba, self.ram[a:a + 512 * n])
        if self.cut == ("after", self.writes):
            self.end("POWERCUT")
        return True

    def image(self, a):
        head = self.ram[a:a + 64]
        magic, hcrc, _, size, load, entry, dcrc = struct.unpack(">7I", head[:28])
        if magic != 0x27051956 or zlib.crc32(head[:4] + bytes(4) + head[8:]) != hcrc or a + 64 + size > RAM:
            return None
        return (load, entry, head[29], self.ram[a + 64:a + 64 + size]) if zlib.crc32(self.ram[a + 64:a + 64 + size]) == dcrc else None

    def do_iminfo(self, w, _):
        return self.image(int(w[0], 16)) is not None

    def do_bootm(self, w, _):
        i = self.image(int(w[0], 16))
        if not i or i[2] != 2:  # for another processor
            return False
        self.ram[i[0]:i[0] + len(i[3])] = i[3]
        self.r.regs = [0, 0, 0, i[1]]
        # U-Boot blanks the first console= itself, and QTS brings its own
        self.r.atags["cmdline"] = self.env.get("bootargs", "").split(" ", 1)[-1]
        self.end("BOOT")
