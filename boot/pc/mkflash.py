#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Stage 2, on the PC and only with files: the U-Boot settings for two copies in the flash memory, and the files for the reset
button. Nothing in here can reach a flash chip, a NAS or the network.

  mkflash.py env1   mtd4.bin new4.bin             the settings of stage 1 and "autostart=yes" (needs the STOCK backup)
  mkflash.py env    mtd4.bin new4.bin             the same for two copies in the flash
  mkflash.py build  DUMPDIR IMAGE flash.bin       the complete new flash, 16 MB
  mkflash.py button DUMPDIR file.bin [IMAGE]      for the reset button, to be WRITTEN to the flash: QTS, or our system
  mkflash.py ram    DUMPDIR file.bin IMAGE        for the reset button: starts IMAGE from memory and writes nothing, if "autostart=yes" is
                                                  set. If it is not, U-Boot writes it, and it is a complete system
  mkflash.py look   flash.bin                     what is in such a file
  mkflash.py names                                our variables for two copies, for boot/uboot-flash.txt: flash-ctl on the NAS makes the
                                                  same block out of that file and the settings that are there

DUMPDIR holds the backup, mtd0.bin to mtd5.bin. The results contain your own keys and addresses: keep them private.
The design, and what is not proven: boot/docs/stage2-flash.md
"""
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mkenv
import mkimage
from mkenv import L

SIZE = 1 << 24
BLOCK = int(L["FLASH_BLOCK"])                   # what the chip erases at once
PARTS = [("mtd0", 0x000000, 0x080000), ("mtd4", 0x080000, 0x040000), ("mtd5", 0x0C0000, 0x140000),
         ("mtd1", 0x200000, 0x200000), ("mtd2", 0x400000, 0x900000), ("mtd3", 0xD00000, 0x300000)]
ENV = 0x080000
COPY = {1: int(L["FLASH_COPY1"]), 2: int(L["FLASH_COPY2"])}     # copy 1 is where every U-Boot looks, also with damaged settings
COPY_MAX = int(L["FLASH_COPY_BYTES"])
SETTINGS, CHOICE, HEAD = int(L["FLASH_SETTINGS"]), int(L["FLASH_CHOICE"]), int(L["FLASH_HEAD"])
MAPPED = 0xF8000000                             # where U-Boot sees the flash
MARK = int(L["MARK_RAM"])
CHOICE_2 = L["CHOICE_2"].encode() * 4
FIRST, SECOND, TRIAL = (w.encode() * 4 for w in L["MARK_WORDS"].split())
AUTO = [("autostart", "yes")]                   # the reset button first starts what it has loaded, before it may write


def le(b):
    return "%x" % struct.unpack("<I", b[:4])[0]


def script():
    """The variables on top of stage 1. Only commands that the stage 1 script or QNAP's own command use already, and they write only
    memory. As in mkenv.py: "run a b c" stops at the first that fails, a list with ";" goes on."""
    first, disks = dict(mkenv.script())["fn_boot"].split(";", 1)
    disks, again = disks.split(";run fn_kp;")
    return [
        # patterns: 1001000 first was tried, 1001010 second was tried, 1001020 try the second once, 1001030 choice, 1001040 our load address
        ("fg_p", "mw.l 1001000 %s 4;mw.l 1001010 %s 4;mw.l 1001020 %s 4;mw.l 1001030 %s 4;mw.l 1001040 2 2" % (
            le(FIRST), le(SECOND), le(TRIAL), le(CHOICE_2))),
        ("fg_1", "setenv fg_c 1;setenv fg_q %x" % (MAPPED + COPY[1])),
        ("fg_2", "setenv fg_c 2;setenv fg_q %x" % (MAPPED + COPY[2])),
        ("fg_o1", "setenv fg_x 1;setenv fg_y 2;cp.l %x 1001800 4" % (MAPPED + CHOICE)),
        ("fg_oc", "cmp.l 1001800 1001030 4"),
        ("fg_o2", "setenv fg_x 2;setenv fg_y 1"),
        ("fg_h", "cp.l $(fg_q) 3000000 10;cmp.l 3000010 1001040 2"),                    # is there a system of ours?
        ("fg_ld", "cp.l $(fg_q) 3000000 %x;iminfo 3000000" % (COPY_MAX // 4)),          # all of it, with both checksums
        ("fg_go", "setenv bootargs console=ttyS0,115200 feather.flash=$(fg_c) panic=10 watchdog.open_timeout=120;run fn_wd;bootm 3000000;run fn_wo"),
        ("fg_mf", "mw.l %x %s 4" % (MARK, le(FIRST))),
        ("fg_ms", "mw.l %x %s 4" % (MARK, le(SECOND))),
        ("fg_m0", "mw.l %x 0 4" % MARK),
        ("fg_if", "cmp.l %x 1001000 4" % MARK),
        ("fg_is", "cmp.l %x 1001010 4" % MARK),
        ("fg_it", "cmp.l %x 1001020 4" % MARK),
        ("fg_F", "run fg_$(fg_x) fg_h fg_ld fg_mf fg_go"),
        ("fg_S", "run fg_$(fg_y) fg_h fg_ld fg_ms fg_go"),
        ("fg_T", "run fg_$(fg_y) fg_h fg_ld fg_go"),
        ("fg_no", "setenv fg_a fg_m0;setenv fg_b fg_m0"),
        # Both have failed in a row: not the flash this time, but the disks. Somebody has asked for the second one: once. The first
        # has failed: the second one, or the disks. Otherwise the first, and if that is damaged, the second
        ("fg_all", "setenv fg_a fg_F;setenv fg_b fg_S;run fg_is fg_no;run fg_it fg_m0 fg_T;run fg_if fg_S;run fg_if fg_no;run $(fg_a);run $(fg_b)"),
        # Then what mkenv.py does with the disks. When all their tries are used up: our copies in the flash again, and the disks from the
        # beginning, if a version of ours was confirmed on this NAS. The last word starts copy 1, or QTS as long as that is there
        ("fn_boot", first + ";run fg_p;run fg_o1 fg_oc fg_o2;run fg_all;" + disks + ";run fn_kp;run fg_F;run fg_S;" + again),
    ]


def env_problem(new, stock):
    """A block with a right checksum and a bad value can be worse than a damaged one: with MALLOC_len=600 U-Boot crashes before it looks at
    the reset button. So nothing but "bootcmd" and our own names may differ from the owner's own block. None, or what is wrong"""
    old, _ = mkenv.parse(stock)
    now, _ = mkenv.parse(new)
    for (a, va), (b, vb) in zip(old, now):
        if a != b or va != vb and not (a == "bootcmd" and vb == mkenv.BOOTCMD):
            return "%s was changed" % a
    if len(now) < len(old):
        return "something is missing"
    for a, v in now[len(old):]:
        if not (a.startswith(("fn_", "fg_")) or (a, v) in AUTO):
            return "%s is not one of ours" % a
    if dict(now).get("MALLOC_len") != "1" or dict(old).get("bootcmd") != mkenv.STOCK_CMD:
        return "this is not the block of a TS-219P+ as QNAP made it"
    if new[int(L["ENV_BYTES"]):].strip(b"\xff"):
        return "there is something behind the settings"
    return None


def names():
    """everything that "env" adds, one "name=value" in each line"""
    return "".join("%s=%s\n" % p for p in AUTO + [(n, v) for n, v in mkenv.script() if n != "fn_boot"] + script())


def make_env(stock, two=True):
    """like mkenv.make, with the variables above. Refuses everything that is not the stock block. -> block, bytes used"""
    mkenv.make(stock)                           # all its checks
    pairs, _ = mkenv.parse(stock)
    ours = [(n, v) for n, v in mkenv.script() if n != "fn_boot"] + script() if two else mkenv.script()
    r = mkenv.build([(n, mkenv.BOOTCMD if n == "bootcmd" else v) for n, v in pairs] + AUTO + ours)
    if env_problem(r[0], stock):
        raise SystemExit("REFUSED: " + env_problem(r[0], stock))
    return r


def dump(folder):
    f = bytearray(SIZE)
    for name, at, size in PARTS:
        d = open(os.path.join(folder, name + ".bin"), "rb").read()
        if len(d) != size:
            raise SystemExit("REFUSED: %s.bin has %d bytes, not %d" % (name, len(d), size))
        f[at:at + size] = d
    return bytes(f)


def build(old, one, two=None, choice=1):
    """old: the whole flash. Only U-Boot's settings and everything from 0x200000 on are changed. The settings of our system are not in it"""
    two = two or one
    for i in (one, two):
        why = mkimage.problem(i, COPY_MAX)
        if why:
            raise SystemExit("REFUSED: " + why)
    f = bytearray(old)
    f[ENV:ENV + BLOCK] = make_env(old[ENV:ENV + BLOCK])[0]
    f[0x200000:] = b"\xff" * (SIZE - 0x200000)
    f[COPY[1]:COPY[1] + len(one)] = one
    f[COPY[2]:COPY[2] + len(two)] = two
    f[HEAD:HEAD + 512] = (L["FLASH_MAGIC"] + "\n").encode().ljust(512, b"\xff")
    if choice == 2:
        f[CHOICE:CHOICE + 16] = CHOICE_2
    return bytes(f)


def uimage(body, load, entry, kind, name):
    h = struct.pack(mkimage.HEAD, 0x27051956, 0, 0, len(body), load, entry, zlib.crc32(body), 5, 2, kind, 0, name.encode())
    return h[:4] + struct.pack(">I", zlib.crc32(h)) + h[8:] + body


def button_file(flash, ram=False):
    """The button loads the file to 0x800000. It writes bytes 0x200000 to 0xffffff to the same place in the flash and ignores the rest, so
    nothing private goes in. With "autostart=yes" U-Boot first takes the file for a program with a checksum over all of it, and starts that:
      ram=False  the program does nothing and returns. So U-Boot has checked the whole file before it erases anything
      ram=True   the program copies our system from the file to its place in the memory and starts it. Nothing is written"""
    if ram:
        size = struct.unpack(">I", flash[COPY[1] + 12:COPY[1] + 16])[0]
        code = [0xE59F3018, 0xE59F4018, 0xE59F5018, 0xE4936004, 0xE4846004, 0xE2555004, 0xCAFFFFFB, 0xE59FF000,     # copy words, jump
                0x800000 + COPY[1] + 64, mkimage.LOAD, size]
    else:
        code = [0xE3A00000, 0xE1A0F00E]                                                                             # return 0
    front = struct.pack("<%dI" % len(code), *code)
    return uimage(front.ljust(0x200000 - 64, b"\xff") + flash[0x200000:], 0x800000, 0x800040, 2 if ram else 1, "feathernas from memory" if ram else "write the flash")


def look(f):
    for i, at in COPY.items():
        h = struct.unpack(mkimage.HEAD, f[at:at + 64])
        n = (h[3] + 64 + 511) // 512 * 512
        print("copy %d at %#x: %s" % (i, at, "nothing of ours" if h[0] != 0x27051956 else "%s, %s" % (
            h[11].rstrip(b"\0").decode("latin1"), mkimage.problem(f[at:at + min(n, COPY_MAX)], COPY_MAX) or "complete, %d bytes, %d left" % (n, COPY_MAX - n))))
    print("first choice: copy", 2 if f[CHOICE:CHOICE + 16] == CHOICE_2 else 1)
    print("installed:", "yes" if f[HEAD:].startswith(L["FLASH_MAGIC"].encode()) else "no")


def main(a):
    rd = lambda p: open(p, "rb").read()

    def wr(p, d):
        with open(p, "xb") as f:                # never over a file that is there
            f.write(d)
        print("written: %s, %d bytes" % (p, len(d)))
    if len(a) == 3 and a[0] in ("env", "env1"):
        new, used = make_env(rd(a[1]), a[0] == "env")
        wr(a[2], new)
        print("%d of %d bytes used" % (used, int(L["ENV_BYTES"]) - 4))
    elif len(a) == 4 and a[0] == "build":
        wr(a[3], build(dump(a[1]), rd(a[2])))
    elif len(a) in (3, 4) and a[0] == "button":
        wr(a[2], button_file(build(dump(a[1]), rd(a[3])) if len(a) == 4 else dump(a[1])))
    elif len(a) == 4 and a[0] == "ram":
        wr(a[2], button_file(build(dump(a[1]), rd(a[3])), ram=True))
    elif a == ["names"]:
        sys.stdout.write(names())
    elif len(a) == 2 and a[0] == "look":
        look(rd(a[1]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
