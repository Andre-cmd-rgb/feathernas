#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Wrap a zImage (with its device tree appended) as the one image file that U-Boot starts.

  mkimage.py make  zImage OUT [name]     write OUT: uImage header, zImage, zeros up to a whole sector
  mkimage.py check FILE [max_bytes]      check a finished image, exit code 1 if it must not be used

Load address and entry point are 0x02000000. The usual 0x00008000 must not be used: U-Boot itself runs
at 0x00600000 and copies the image over itself if it is larger than about 5.9 MB. The kernel finds its
final place on its own from any address.
"""
import os
import struct
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mkenv import L

LOAD = int(L["IMAGE_LOAD"])
MAX = int(L["SLOT_SECTORS"]) * 512
HEAD = ">7I4B32s"


def header(data, name, when):
    f = [0x27051956, 0, when, len(data), LOAD, LOAD, zlib.crc32(data), 5, 2, 2, 0, name.encode("ascii")[:31]]
    f[1] = zlib.crc32(struct.pack(HEAD, *f))
    return struct.pack(HEAD, *f)


def problem(blob, limit=MAX):
    """None if U-Boot will start this image, else a sentence."""
    if len(blob) < 65 or len(blob) % 512 or len(blob) > limit:
        return "size %d is not a whole number of sectors or larger than %d" % (len(blob), limit)
    magic, hcrc, _, size, load, entry, dcrc, os_, arch, typ, comp, _ = struct.unpack(HEAD, blob[:64])
    if magic != 0x27051956:
        return "not a uImage"
    if zlib.crc32(blob[:4] + b"\0\0\0\0" + blob[8:64]) != hcrc:
        return "header checksum is wrong"
    if (load, entry) != (LOAD, LOAD):
        return "load address %#x or entry point %#x is not %#x" % (load, entry, LOAD)
    if (os_, arch, typ, comp) != (5, 2, 2, 0):
        return "not an uncompressed ARM Linux kernel image"
    if not size + 64 <= len(blob) < size + 64 + 512:
        return "the file does not have the size that its header says"
    if zlib.crc32(blob[64:64 + size]) != dcrc:
        return "data checksum is wrong"
    if blob[64 + size:].strip(b"\0"):
        return "there is something behind the image"
    if blob[64 + 0x24:64 + 0x28] != b"\x18\x28\x6f\x01":
        return "the content is not a zImage"
    return None


def main(a):
    if len(a) in (3, 4) and a[0] == "make":
        data = open(a[1], "rb").read()
        when = int(os.environ.get("SOURCE_DATE_EPOCH", time.time()))
        blob = header(data, a[3] if len(a) == 4 else "featherNAS", when) + data
        blob += b"\0" * (-len(blob) % 512)
        why = problem(blob)
        if why:
            raise SystemExit("REFUSED: " + why)
        with open(a[2], "wb") as f:
            f.write(blob)
        print("ok: %s, %d bytes" % (a[2], len(blob)))
    elif len(a) in (2, 3) and a[0] == "check":
        why = problem(open(a[1], "rb").read(), int(a[2]) if len(a) == 3 else MAX)
        if why:
            raise SystemExit("REFUSED: " + why)
        print("ok")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
