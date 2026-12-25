#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Make the new U-Boot settings block from YOUR backup of mtd4. Runs on the PC and writes only files.

  mkenv.py show  mtd4.bin              check a backup and list its variables
  mkenv.py make  mtd4.bin new.bin      write the new 256 KB block next to it
  mkenv.py check new.bin mtd4.bin      is new.bin exactly what "make" gives for this backup?

Refuses unless the backup is the stock block of a TS-219P+: right size, right checksum, the known
bootcmd and bootargs, nothing after the first 4 KB. Every other variable is kept as it is.
The output contains your unit's own values. Keep it private.

Idea of loading from disk with a one-shot marker: github.com/Oignontom8283/qnap-ts219-debian-omv (MIT).
The script below is new: it checks before it writes, never writes a sector that is not ours, tries a
second image and the second disk, and arms itself again so that a power cycle always gets one step further.
"""
import os
import struct
import sys
import zlib

STOCK_CMD = "uart1 0x68;cp.l 0xf8200000 0x800000 0x80000;cp.l 0xf8400000 0xa00000 0x240000;bootm 0x800000"
STOCK_ARGS = "console=ttyS0,115200 root=/dev/ram initrd=0xa00000,0x900000 ramdisk=34816"
MAX_COMMAND = 1023      # U-Boot: "Command too long" from 1024
MAX_WORDS = 32


def layout():
    here = os.path.dirname(os.path.abspath(__file__))
    out = {}
    for line in open(os.path.join(here, "..", "layout.conf"), encoding="ascii"):
        line = line.split("#")[0].strip()
        if line:
            k, v = line.split("=", 1)
            out[k] = v.strip('"')
    return out


L = layout()


def lba(name):
    return "%x" % (int(L["AREA_LBA"]) + int(L[name]))


def word(w):
    return "%x" % struct.unpack("<I", w.encode())[0]


def script():
    """The variables we add. U-Boot 1.1.4 has no "if". What it has, checked in its machine code:
    `run a b c` stops at the first one that fails, and one failed command makes the whole variable fail.
    A list with ";" always goes on. `uart1` always counts as failed, so it stands alone."""
    n = "%x" % int(L["SLOT_SECTORS"])
    f1, t1, f2, t2 = L["FLAG_WORDS"].split()
    keep, qts = L["KEEP_WORDS"].split()
    return [
        # RAM: 1000000 four marker patterns, 1000800 sector just read, 1000a00 two more patterns, 3000000 image
        ("fn_pat", "mw.l 1000000 %s 80;mw.l 1000200 %s 80;mw.l 1000400 %s 80;mw.l 1000600 %s 80" % tuple(map(word, (f1, t1, f2, t2)))),
        ("fn_pk", "mw.l 1000a00 %s 80;mw.l 1000c00 %s 80" % (word(keep), word(qts))),
        ("fn_l1", "setenv fn_y 1000000;setenv fn_z 1000200"),          # first choice: armed, tried
        ("fn_l2", "setenv fn_y 1000400;setenv fn_z 1000600"),          # second choice
        ("fn_a", "setenv fn_s a;setenv fn_f %s;setenv fn_i %s" % (lba("FLAG_a"), lba("SLOT_a"))),
        ("fn_b", "setenv fn_s b;setenv fn_f %s;setenv fn_i %s" % (lba("FLAG_b"), lba("SLOT_b"))),
        ("fn_0", "ide device 0"),
        ("fn_1", "ide device 1"),
        ("fn_p0", "setenv fn_d 0;setenv fn_o 1"),
        ("fn_p1", "setenv fn_d 1;setenv fn_o 0"),
        # is it armed?  load and verify the image  mark as tried and read the mark back  go
        ("fn_ck", "ide read 1000800 $(fn_f) 1;cmp.l $(fn_y) 1000800 80"),
        ("fn_ld", "ide read 3000000 $(fn_i) %s;iminfo 3000000" % n),
        ("fn_mk", "ide write $(fn_z) $(fn_f) 1;ide read 1000800 $(fn_f) 1;cmp.l $(fn_z) 1000800 80"),
        # the other disk is marked too, but only if its sector holds our armed marker
        ("fn_go", "run fn_$(fn_o) fn_ck fn_mk;setenv bootargs console=ttyS0,115200 feather.slot=$(fn_s) "
                  "feather.disk=$(fn_d) feather.settings=disk panic=10 watchdog.open_timeout=120;"
                  "run fn_wd;bootm 3000000;run fn_wo"),
        # The chip's watchdog resets the board 21 s after this unless the kernel's orion_wdt driver takes
        # over. 3 = U-Boot's own timer as it is, 10 = watchdog runs, f1020108 bit 1 = it may reset the board
        ("fn_wd", "mw.l f1020300 3;mw.l f1020324 ffffffff;mw.l f1020108 2;mw.l f1020300 13"),
        ("fn_wo", "mw.l f1020300 3;mw.l f1020108 0"),
        ("fn_try", "run fn_$(fn_d) fn_ck fn_ld fn_mk fn_go"),
        ("fn_all", "run fn_a fn_p0 fn_try;run fn_a fn_p1 fn_try;run fn_b fn_p0 fn_try;run fn_b fn_p1 fn_try"),
        # nothing could be started: turn "tried" back into "armed" for the next power-on
        ("fn_ct", "ide read 1000800 $(fn_f) 1;cmp.l $(fn_z) 1000800 80"),
        ("fn_ar", "ide write $(fn_y) $(fn_f) 1"),
        ("fn_rb", "run fn_0 fn_ct fn_ar;run fn_1 fn_ct fn_ar"),
        ("fn_ra", "run fn_a fn_rb;run fn_b fn_rb"),
        # Was a version of ours confirmed on this NAS? Then fn_k names a variable that works, else one that does not exist. A "-"
        # means: QTS this time, and it wins over a "+" on the other disk: that may belong to another NAS, or take no writes. It is
        # a "+" again afterwards
        ("fn_lk", "setenv fn_k fn_no;setenv fn_f %s;setenv fn_y 1000a00;setenv fn_z 1000c00" % lba("FLAG_keep")),
        ("fn_yes", "setenv fn_k fn_l1"),
        ("fn_nay", "setenv fn_k fn_no"),
        ("fn_kp", "run fn_lk;run fn_0 fn_ck fn_yes;run fn_1 fn_ck fn_yes;run fn_0 fn_ct fn_nay;run fn_1 fn_ct fn_nay;run fn_rb"),
        ("fn_stock", "setenv bootargs %s;%s" % (STOCK_ARGS, STOCK_CMD)),
        # Both choices, arm them again, and then once more: a system that has worked here does not end in QTS because it was started
        # and not confirmed a few times. QTS comes if there is nothing of ours that can be loaded, for example without disks
        ("fn_boot", "uart1 0x68;run fn_pat;run fn_pk;run fn_l1 fn_all;run fn_l2 fn_all;run fn_l1 fn_ra;run fn_l2 fn_ra;run fn_kp;"
                    "run $(fn_k) fn_l1 fn_all;run $(fn_k) fn_l2 fn_all;run fn_stock"),
    ]


# QTS checks the first word of bootcmd at every start and replaces it if it is "cp.b" or "cp.l".
BOOTCMD = "run fn_boot"


def parse(block):
    size, part = int(L["ENV_BYTES"]), int(L["ENV_PART_BYTES"])
    if len(block) != part:
        raise SystemExit("REFUSED: %d bytes, expected %d" % (len(block), part))
    if struct.unpack("<I", block[:4])[0] != zlib.crc32(block[4:size]) & 0xFFFFFFFF:
        raise SystemExit("REFUSED: the checksum of the 4 KB block is wrong")
    text, _, pad = block[4:size].partition(b"\0\0")
    pairs = []
    for item in text.split(b"\0"):
        name, eq, value = item.decode("ascii").partition("=")
        if not eq or not name:
            raise SystemExit("REFUSED: this is not a settings block: %r" % item[:40])
        pairs.append((name, value))
    if len(set(n for n, _ in pairs)) != len(pairs):
        raise SystemExit("REFUSED: a variable is there twice")
    return pairs, pad


def build(pairs):
    size, part = int(L["ENV_BYTES"]), int(L["ENV_PART_BYTES"])
    for name, value in pairs:
        for one in value.split(";"):
            assert len(one.split()) <= MAX_WORDS, name
        assert len(value) <= MAX_COMMAND, name
        assert value.isascii() and value.isprintable() and "'" not in value and "\\" not in value, name
    text = b"".join(("%s=%s" % p).encode("ascii") + b"\0" for p in pairs) + b"\0"
    if len(text) > size - 4:
        raise SystemExit("REFUSED: %d bytes of settings, only %d fit" % (len(text), size - 4))
    data = text.ljust(size - 4, b"\0")
    return (struct.pack("<I", zlib.crc32(data) & 0xFFFFFFFF) + data).ljust(part, b"\xff"), len(text)


def make(block):
    pairs, pad = parse(block)
    env = dict(pairs)
    if env.get("bootcmd") != STOCK_CMD or env.get("bootargs") != STOCK_ARGS:
        raise SystemExit("REFUSED: bootcmd or bootargs are not the stock ones of a TS-219P+")
    if any(n.startswith("fn_") for n in env):
        raise SystemExit("REFUSED: this block already has our variables")
    if pad.strip(b"\0") or block[int(L["ENV_BYTES"]):].strip(b"\xff"):
        raise SystemExit("REFUSED: there is unknown data behind the settings")
    return build([(n, BOOTCMD if n == "bootcmd" else v) for n, v in pairs] + script())


def main(a):
    if len(a) == 2 and a[0] == "show":
        pairs, _ = parse(open(a[1], "rb").read())
        for n, v in pairs:
            print("%s=%s" % (n, "(hidden)" if n in ("ethaddr", "eth1addr") else v))
    elif len(a) == 3 and a[0] == "make":
        new, used = make(open(a[1], "rb").read())
        with open(a[2], "xb") as f:
            f.write(new)
        print("ok: %s, %d of %d bytes used" % (a[2], used, int(L["ENV_BYTES"]) - 4))
    elif len(a) == 3 and a[0] == "check":
        if make(open(a[2], "rb").read())[0] != open(a[1], "rb").read():
            raise SystemExit("DIFFERENT: do not use " + a[1])
        print("ok")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
