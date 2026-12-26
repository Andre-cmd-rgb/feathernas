# SPDX-License-Identifier: GPL-2.0-or-later
"""The twin of the emulated NAS: the same system on a PC with 32 bits, which KVM runs at the full speed of this computer. See README.md.

emu.py makes the command line for the ARM board, and command() turns it into the one for the PC. So everything else about the NAS (disks,
boot loader, board controller, network) is the same code. Env:
  FEATHER_TWIN=1         emu.py uses this file
  FEATHER_WARP=8         the clock of the NAS and that of the tests go so many times faster. 1 or nothing: the real time
  FEATHER_WARP_SINCE=T   since when (seconds since 1970), so that all programs of one run agree about the time
"""
import ctypes
import mmap
import os
import re
import struct
import threading
import time

WARP = float(os.environ.get("FEATHER_WARP") or 1)
real_time, real_monotonic, real_sleep = time.time, time.monotonic, time.sleep
_code = None


def ticks():
    """The counter in the processor that the kernel of the twin takes its time from"""
    global _code
    if not _code:
        m = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
        m.write(b"\x0f\x31\x48\xc1\xe2\x20\x48\x09\xd0\xc3")  # rdtsc; shl rdx, 32; or rax, rdx; ret
        _code = m, ctypes.CFUNCTYPE(ctypes.c_uint64)(ctypes.addressof(ctypes.c_char.from_buffer(m)))
    return _code[1]()


def measure():
    """How often it counts in a millisecond"""
    t, n = real_monotonic(), ticks()
    real_sleep(0.1)
    return (ticks() - n) / (real_monotonic() - t) / 1000


if WARP != 1:
    KHZ = measure()
    since = float(os.environ.get("FEATHER_WARP_SINCE") or real_time())
    offset = since - (real_time() - real_monotonic())
    time.time = lambda: since + (real_monotonic() - offset) * WARP
    time.monotonic = lambda: offset + (real_monotonic() - offset) * WARP
    time.sleep = lambda s: real_sleep(s / WARP)
    _wait = threading.Condition.wait  # of Event and Timer too
    threading.Condition.wait = lambda self, timeout=None: _wait(self, timeout and timeout / WARP)


def command(q):
    """The command line of emu.py for the ARM board -> that for the PC"""
    assert q[1:5] == ["-M", "versatilepb", "-cpu", "arm926"]
    q = ["qemu-system-x86_64", "-nodefaults", "-M", "pc,accel=kvm", "-cpu", "host", *q[5:]]
    line = q[q.index("-append") + 1].replace("ttyAMA", "ttyS")
    # The place of the mark is left alone. Without the device tree, a PC says that with other words
    line = re.sub(r"\bmem=63M@0 mem=\d+M@64M", "memmap=1M$63M", line)
    # At each restart the BIOS and the loader write to the end of the memory, so the last messages of the kernel are kept 16 MB below that
    line = re.sub(r"\bmem=(\d+)M ramoops\.mem_address=\d+", lambda m: f"memmap=1M${int(m[1]) - 16}M ramoops.mem_address={(int(m[1]) - 16) << 20}", line)
    line += " tsc=reliable"
    if WARP != 1:
        line += f" tsc_early_khz={KHZ / WARP:.0f} twin_warp={WARP:.0f}"
        if "-rtc" not in q:
            q += ["-rtc", time.strftime("base=%Y-%m-%dT%H:%M:%S", time.gmtime(time.time()))]
    q[q.index("-append") + 1] = line
    q[q.index("-dtb")] = "-initrd"  # build.sh has put the system where the device tree is on the NAS
    for i, word in enumerate(q):
        if word.startswith("virtio-net-pci,"):
            q[i] += ",romfile="  # else the card looks for something to start, which takes a second
        elif word.startswith("if=pflash,"):  # a PC has its BIOS there. See twin-flash.c
            q[i - 1:i + 1] = ["-object", f"memory-backend-file,id=flash,share=on,size=64M,mem-path={word.split('file=')[1]}"]
            q += ["-device", "ivshmem-plain,memdev=flash,master=on"]
        elif word.startswith("if=none,") and "driver=nbd" not in word:
            # What the NAS has written is safe as soon as QEMU has it, also when a test pulls the plug: that ends only QEMU. So nobody waits for the
            # disk of this computer. Its clock is the real one, and three seconds of it would be 24 for the NAS. odd_disk.py has the real rules
            q[i] = word.replace(",cache=writeback", "") + ",cache=unsafe"
    return q


def give_buttons(event, pairs):
    """emu.give_buttons() for this processor. A PC has other numbers for the keys, because its controller translates them"""
    pairs = [({0x07: 0x58, 0x78: 0x57}[code], key) for code, key in pairs]
    path = f"/dev/input/event{event}".encode().ljust(20, b"\0")
    base, head, size = 0x10000, 52 + 32, 23 + 21 * len(pairs) + 9
    data = base + head + size
    number = lambda op, n: bytes([op]) + struct.pack("<I", n)  # b8, bb, b9, ba: eax, ebx, ecx, edx = n
    call = b"\xcd\x80"
    code = number(0xb8, 5) + number(0xbb, data) + number(0xb9, 2) + b"\x31\xd2" + call + b"\x89\xc6\x31\xff"  # esi = open(path, O_RDWR), edi = 0
    for i in range(len(pairs)):  # edi |= ioctl(esi, EVIOCSKEYCODE, pair)
        code += number(0xb8, 54) + b"\x89\xf3" + number(0xb9, 0x40084504) + number(0xba, data + len(path) + 8 * i) + call + b"\x09\xc7"
    code += b"\x89\xfb" + number(0xb8, 1) + call  # exit(edi)
    assert len(code) == size
    code += path + b"".join(struct.pack("<2I", *p) for p in pairs)
    return (b"\x7fELF\1\1\1".ljust(16, b"\0") + struct.pack("<2H5I6H", 2, 3, 1, base + head, 52, 0, 0, 52, 32, 1, 40, 0, 0)
            + struct.pack("<8I", 1, 0, base, base, head + len(code), head + len(code), 5, 4096) + code)
