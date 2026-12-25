#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Takes the root file system (cpio) out of an image: rootfs_of.py IMAGE OUT.cpio

image.sh links it uncompressed into the kernel, which is compressed as a whole with xz."""
import lzma
import sys

XZ, CPIO = b"\xfd7zXZ\0", b"070701"


def rootfs(image):
    at = -1
    while (at := image.find(XZ, at + 1)) >= 0:
        try:
            kernel = lzma.LZMADecompressor(format=lzma.FORMAT_XZ).decompress(image[at:])
        except lzma.LZMAError:
            continue
        end = kernel.rfind(b"TRAILER!!!\0")
        # The first entry whose neighbour is an entry as well: the kernel also has the word 070701 in its own code
        start = kernel.find(CPIO)
        while 0 <= start < end:
            try:
                size, name = int(kernel[start + 54:start + 62], 16), int(kernel[start + 94:start + 102], 16)
                follow = start + (110 + name + 3 & ~3) + (size + 3 & ~3)
                if kernel[follow:follow + 6] == CPIO:
                    # Up to a full block of 512 bytes, as cpio writes it
                    return kernel[start:end + 11].ljust((end + 11 - start + 511) // 512 * 512, b"\0")
            except ValueError:
                pass
            start = kernel.find(CPIO, start + 1)
    raise SystemExit("There is no root file system in this image.")


if __name__ == "__main__":
    data = rootfs(open(sys.argv[1], "rb").read())
    open(sys.argv[2], "wb").write(data)
    print(len(data), "bytes")
