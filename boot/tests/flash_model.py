# SPDX-License-Identifier: GPL-2.0-or-later
"""What starts, if our system is in the flash memory? The same decisions as the U-Boot settings of pc/mkflash.py, written independently of
them. test_flash.py compares both with the real U-Boot. Where that is not at hand (it is not ours to share), this alone answers."""
import os
import random
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import mkenv
import mkflash as F
import uboot_emu
from mkenv import L

LOAD = int(L["IMAGE_LOAD"])


def system(flash, n):
    """at the place of copy n: "ours", "qts" (any other kernel that starts), or "" for nothing that does"""
    at = F.COPY[n]
    h = struct.unpack(">7I4B", flash[at:at + 32])
    if h[0] != 0x27051956 or zlib.crc32(flash[at:at + 4] + bytes(4) + flash[at + 8:at + 64]) != h[1]:
        return ""
    if h[3] > F.COPY_MAX - 64 or zlib.crc32(flash[at + 64:at + 64 + h[3]]) != h[6] or h[7:11] != (5, 2, 2, 0):
        return ""
    return "ours" if (h[4], h[5]) == (LOAD, LOAD) else "qts"


def kind(flash):
    """whose settings U-Boot has, for starts()"""
    b = flash[F.ENV:F.ENV + int(L["ENV_BYTES"])]
    if struct.unpack("<I", b[:4])[0] != zlib.crc32(b[4:]) or b"\0bootcmd=run fn_boot\0" not in b.replace(b[:4], b"\0", 1):
        return "none"
    return "two" if b"\0fg_all=" in b else "one"


def starts(flash, mark=b"", disks="", env="two"):
    """disks: "armed" = a disk has a copy that may start, "again" = all are used up, but a version of ours was confirmed on this NAS. env: "two" = settings for two copies, "one" = those of stage 1, "none" = QNAP's or damaged
    ones. Returns what starts and the mark in the memory afterwards. What: copy 1, copy 2, disk, qts, nothing"""
    good = {n: system(flash, n) == "ours" for n in (1, 2)}
    plain = {"ours": "copy 1", "qts": "qts", "": "nothing"}[system(flash, 1)]       # QNAP's own command, also the built-in one
    if env == "none":
        return plain, mark
    if env == "one":
        return ("disk" if disks else plain), mark
    first = 2 if flash[F.CHOICE:F.CHOICE + 16] == F.CHOICE_2 else 1
    second = 3 - first
    name = "copy %d"
    flash_first = mark != F.SECOND                              # both have failed in a row: this time the disks
    if mark == F.SECOND:
        mark = bytes(16)
    elif mark == F.TRIAL:                                       # used up before the start
        mark = bytes(16)
        if good[second]:
            return name % second, mark
    elif mark == F.FIRST:                                       # the first choice was started and has not said that it is well
        if good[second]:
            return name % second, F.SECOND
        flash_first = False
        mark = bytes(16)
    if flash_first:
        if good[first]:
            return name % first, F.FIRST
        if good[second]:
            return name % second, F.SECOND
    if disks == "armed":
        return "disk", mark
    if good[first]:
        return name % first, F.FIRST
    if good[second]:
        return name % second, F.SECOND
    return ("disk" if disks == "again" else plain), mark


# --- A flash memory for the tests ---

def uboot(size=0x40000):
    """a header as the boot ROM wants it, and something behind it with the sum at its end"""
    body = random.Random(4).randbytes(size - 4)
    body += struct.pack("<I", sum(struct.unpack("<%dI" % (len(body) // 4), body)) & 0xFFFFFFFF)
    h = struct.pack("<BBHIIIIIBBHHBB", 0x5A, 0, 0, size, 0, 0x200, 0x600000, 0x600000, 0, 0, 0, 0, 0, 0)[:31]
    return (h + bytes([sum(h) & 255])).ljust(0x200, b"\0") + body


def stage1():
    """a made-up flash memory as it is with our system on the disks"""
    f = bytearray(random.Random(9).randbytes(F.SIZE))
    f[:F.ENV] = uboot().ljust(F.ENV, b"\xff")
    f[F.ENV:F.ENV + F.BLOCK] = mkenv.make(uboot_emu.env_block(uboot_emu.STOCK_ENV))[0]
    qts = F.uimage(random.Random(7).randbytes(1500000), 0x8000, 0x8000, 2, "Linux of QNAP")
    f[F.COPY[1]:F.COPY[1] + len(qts)] = qts
    return bytes(f)


HERE, THERE = "02:00:00:00:00:01", "02:00:00:00:00:02"                             # made up


def unit(chip, address, qnap=None, env=mkenv.make):
    """this flash memory in another NAS. address: of its network port, "" if U-Boot does not know it. qnap: other settings of QNAP"""
    block = uboot_emu.env_block([(k, address if k == "ethaddr" else v) for k, v in uboot_emu.STOCK_ENV if address or k != "ethaddr"])
    chip = bytearray(chip)
    chip[F.ENV:F.ENV + F.BLOCK] = env(block)[0]
    if qnap:
        chip[0xC0000:0x200000] = random.Random(qnap).randbytes(0x140000)
    return bytes(chip)
