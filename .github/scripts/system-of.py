#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""system-of.py IMAGE ROOTFS [RELEASE]     takes the root file system (cpio) out of a finished image for the NAS, and
from that the file etc/feather-release. An image is a kernel that unpacks itself (xz), with the system inside.
system-of.py differ ROOTFS ROOTFS     the files that are not the same in both, or are only in one. Not looked at: the time of a file"""
import lzma
import sys


def unpacked(image):
    """The kernel. The same sign is also in the program that unpacks it, so the first one may be the wrong one"""
    at = image.find(b"\xfd7zXZ\0")
    while at >= 0:
        try:
            return lzma.LZMADecompressor().decompress(image[at:])
        except lzma.LZMAError:
            at = image.find(b"\xfd7zXZ\0", at + 1)
    sys.exit("no kernel packed with xz in the image")


def system(image):
    kernel = unpacked(image)
    at = kernel.find(b"070701")
    while at >= 0:
        files, end = archive(kernel, at)
        if "etc/feather-release" in files:
            return kernel[at:end], files["etc/feather-release"]
        at = kernel.find(b"070701", max(end, at + 6))
    sys.exit("no root file system in the kernel")


def archive(data, at):
    """-> name: content of the small files, and where the archive ends (it is filled up to 512 bytes)"""
    start, files = at, {}
    while data[at:at + 6] == b"070701":
        try:
            size, name = int(data[at + 54:at + 62], 16), int(data[at + 94:at + 102], 16)
        except ValueError:
            break
        body = at + (110 + name + 3 & ~3)
        path = data[at + 110:at + 109 + name].decode(errors="replace").removeprefix("./")
        if path == "TRAILER!!!":
            return files, start + (body - start + 511 & ~511)
        if size < 4096:
            files[path] = data[body:body + size]
        at = body + (size + 3 & ~3)
    return {}, at


def whole(path):
    """-> name: everything about each file of a cpio, but not its number and its time"""
    with open(path, "rb") as f:
        data = f.read()
    at, files = 0, {}
    while True:
        if data[at:at + 6] != b"070701":
            sys.exit(f"{path}: no cpio at byte {at}")
        _, mode, uid, gid, links, _, size, *disk, name, _ = (int(data[at + 6 + 8 * i:at + 14 + 8 * i], 16) for i in range(13))
        path_, body = data[at + 110:at + 109 + name].decode(errors="surrogateescape").removeprefix("./"), at + (110 + name + 3 & ~3)
        if path_ == "TRAILER!!!":
            return files
        if path_ in files:
            sys.exit(f"{path}: {path_} is in it twice")
        files[path_] = mode, uid, gid, links, disk, data[body:body + size]
        at = body + (size + 3 & ~3)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "differ":
        one, two = whole(sys.argv[2]), whole(sys.argv[3])
        print("\n".join(sorted(n for n in one.keys() | two.keys() if one.get(n) != two.get(n))))
        sys.exit()
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    with open(sys.argv[1], "rb") as f:
        cpio, about = system(f.read())
    for path, data in zip(sys.argv[2:], (cpio, about)):
        with open(path, "wb") as f:
            f.write(data)
