# SPDX-License-Identifier: GPL-2.0-or-later
"""What starts, if our system is in the flash memory? The same decisions as the U-Boot settings of pc/mkflash.py, written independently of
them. test_flash.py compares both with the real U-Boot. Where that is not at hand (it is not ours to share), this alone answers."""
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import mkflash as F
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


def starts(flash, mark=b"", disks="", env="two"):
    """disks: "armed" = a disk has a copy that may start. env: "two" = settings for two copies, "one" = those of stage 1, "none" = QNAP's or damaged
    ones. Returns what starts and the mark in the memory afterwards. What: copy 1, copy 2, disk, qts, nothing"""
    good = {n: system(flash, n) == "ours" for n in (1, 2)}
    plain = {"ours": "copy 1", "qts": "qts", "": "nothing"}[system(flash, 1)]       # QNAP's own command, also the built-in one
    if env == "none":
        return plain, mark
    if env == "one":
        return ("disk" if disks == "armed" else plain), mark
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
    return plain, mark
