#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""odd_disk.py FILE SOCKET CONTROL: a disk that can misbehave. Offers FILE to QEMU over the NBD protocol.
CONTROL is a JSON file that may change at any time: {"silent": true} = no request gets an answer until it is gone
again, or an error after 31 s: Linux has given up after 30 s and does not listen any more, but QEMU would stand still
until there is one. {"delay": seconds} for each request, {"fail": true} = every request ends with an error, {"bad_read": [[sector, count]]} and
{"bad_write": [[sector, count]]} = only requests that touch these places. {"torn": true}: of such a write, everything else is stored.
{"slow_read": [[sector, count, seconds]]} = the disk tries that long before the error, and nobody else gets an answer meanwhile, like a real one.
While there is a file CONTROL.record, every write and flush that was done is added to it: kind (1 write, 3 flush), offset, length, data.
{"cache": true} from the start on: a write cache. {"cut": number} later: the power fails. Of what was written since the last flush, each piece of
4 KB is lost or not, by chance, and from then on nothing is taken any more. The file CONTROL.cut then says how many were lost."""
import json
import os
import random
import socket
import struct
import sys
import threading
import time

if os.environ.get("FEATHER_TWIN"):  # its clock may go faster, and so must ours
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "twin"))
    __import__("twin")

path, address, control = sys.argv[1:4]
disk = os.open(path, os.O_RDWR)
size = os.fstat(disk).st_size
HAS_FLAGS, FLUSH, FUA, TRIM = 1, 4, 8, 32
MAGIC = 0x3e889045565a9
seen = {"at": None, "now": {}}
note, busy = threading.Lock(), threading.Lock()


def fault():
    try:
        at = os.stat(control).st_mtime_ns
        if at != seen["at"]:
            seen["now"], seen["at"] = json.load(open(control)), at
    except (OSError, ValueError):
        pass
    return seen["now"]


def record(kind, offset, data):
    try:
        with note, open(control + ".record", "r+b") as f:
            f.seek(0, 2)
            f.write(struct.pack(">BQI", kind, offset, len(data)) + data)
    except FileNotFoundError:
        pass


def hit(places, offset, n):
    return any(first * 512 < offset + n and offset < (first + count) * 512 for first, count in places or [])


def get(c, n):
    b = b""
    while len(b) < n:
        x = c.recv(n - len(b))
        if not x:
            raise EOFError
        b += x
    return b


def greet(c):
    flags = HAS_FLAGS | FLUSH | FUA | TRIM
    c.sendall(b"NBDMAGIC" + b"IHAVEOPT" + struct.pack(">H", 1))
    get(c, 4)
    while True:
        get(c, 8)
        option, n = struct.unpack(">II", get(c, 8))
        get(c, n)
        if option == 1:  # EXPORT_NAME
            return c.sendall(struct.pack(">QH", size, flags) + bytes(124))
        if option in (6, 7):  # INFO, GO
            info = struct.pack(">HQH", 0, size, flags)
            c.sendall(struct.pack(">QIII", MAGIC, option, 3, len(info)) + info + struct.pack(">QIII", MAGIC, option, 1, 0))
            if option == 7:
                return
        else:
            c.sendall(struct.pack(">QIII", MAGIC, option, 0x80000001, 0))


cache = {"on": fault().get("cache"), "before": {}, "dead": False, "lock": threading.Lock()}


def keep(offset, data):
    """Remembers what each piece had at the last flush"""
    for at in range(offset // 4096 * 4096, offset + len(data), 4096):
        if at not in cache["before"]:
            cache["before"][at] = os.pread(disk, 4096, at)


def cut(number):
    r = random.Random(number)
    lost = {at for at in cache["before"] if r.random() < 0.5}
    for at in lost:
        os.pwrite(disk, cache["before"][at], at)
    cache["dead"] = True
    with open(control + ".cut", "w") as f:
        f.write(f"{len(lost)} {len(cache['before'])}")


def watch():
    while not cache["dead"]:
        time.sleep(0.02)
        if "cut" in fault():
            with cache["lock"]:
                cut(fault()["cut"])


if cache["on"]:
    threading.Thread(target=watch, daemon=True).start()


def serve(c):
    greet(c)
    lock = threading.Lock()

    def answer(kind, handle, offset, n, data, now=False):
        came, given_up = time.time(), False
        while fault().get("silent") and not given_up:
            time.sleep(0.2)
            given_up = time.time() - came > 31
        time.sleep(fault().get("delay", 0))
        out, error = b"", 0
        with busy:
            for first, count, seconds in fault().get("slow_read", []) if kind == 0 else []:
                if hit([[first, count]], offset, n):
                    time.sleep(seconds)
                    error = 5
        if error or given_up or fault().get("fail") or hit(fault().get({0: "bad_read", 1: "bad_write"}.get(kind)), offset, n):
            error = 5
            if kind == 1 and fault().get("torn"):
                for i in range(0, n, 512):
                    if not hit(fault().get("bad_write"), offset + i, 512):
                        os.pwrite(disk, data[i:i + 512], offset + i)
        elif kind == 0:
            out = os.pread(disk, n, offset)
        elif cache["on"] and kind in (1, 3):
            with cache["lock"]:
                if cache["dead"]:
                    error = 5
                elif kind == 3:
                    cache["before"].clear()
                else:
                    if not now:
                        keep(offset, data)
                    os.pwrite(disk, data, offset)
                    for at in cache["before"] if now else ():  # FUA: this part is safe from now on
                        a, b = max(at, offset), min(at + 4096, offset + len(data))
                        if a < b:
                            old = cache["before"][at]
                            cache["before"][at] = old[:a - at] + data[a - offset:b - offset] + old[b - at:]
        elif kind == 1:
            os.pwrite(disk, data, offset)
        if kind in (1, 3) and not error:
            record(kind, offset, data)
        with lock:
            c.sendall(struct.pack(">IIQ", 0x67446698, error, handle) + out)
    while True:
        _, how, kind, handle, offset, n = struct.unpack(">IHHQQI", get(c, 28))
        if kind == 2:
            return
        data = get(c, n) if kind == 1 else b""
        if fault():  # others may overtake a slow one
            threading.Thread(target=answer, args=(kind, handle, offset, n, data, how & 1), daemon=True).start()
        else:
            answer(kind, handle, offset, n, data, how & 1)


def talk(c):
    try:
        serve(c)
    except (EOFError, OSError):
        pass
    finally:
        c.close()


s = socket.socket(socket.AF_UNIX)
s.bind(address)
s.listen(4)
while True:
    threading.Thread(target=talk, args=(s.accept()[0],), daemon=True).start()
