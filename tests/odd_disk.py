#!/usr/bin/env python3
"""odd_disk.py FILE SOCKET CONTROL: a disk that can misbehave. Offers FILE to QEMU over the NBD protocol.
CONTROL is a JSON file that may change at any time: {"silent": true} = no request gets an answer until it is gone
again, {"delay": seconds} for each request, {"fail": true} = every request ends with an error.
Made by the stability audit of 24 Dec 2026."""
import json
import os
import socket
import struct
import sys
import threading
import time

path, address, control = sys.argv[1:4]
disk = os.open(path, os.O_RDWR)
size = os.fstat(disk).st_size
HAS_FLAGS, FLUSH, FUA, TRIM = 1, 4, 8, 32
MAGIC = 0x3e889045565a9
seen = {"at": None, "now": {}}


def fault():
    try:
        at = os.stat(control).st_mtime_ns
        if at != seen["at"]:
            seen["now"], seen["at"] = json.load(open(control)), at
    except (OSError, ValueError):
        pass
    return seen["now"]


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


def serve(c):
    greet(c)
    lock = threading.Lock()

    def answer(kind, handle, offset, n, data):
        while fault().get("silent"):
            time.sleep(0.2)
        time.sleep(fault().get("delay", 0))
        out, error = b"", 0
        if fault().get("fail"):
            error = 5
        elif kind == 0:
            out = os.pread(disk, n, offset)
        elif kind == 1:
            os.pwrite(disk, data, offset)
        with lock:
            c.sendall(struct.pack(">IIQ", 0x67446698, error, handle) + out)
    while True:
        _, _, kind, handle, offset, n = struct.unpack(">IHHQQI", get(c, 28))
        if kind == 2:
            return
        data = get(c, n) if kind == 1 else b""
        if fault():  # others may overtake a slow one
            threading.Thread(target=answer, args=(kind, handle, offset, n, data), daemon=True).start()
        else:
            answer(kind, handle, offset, n, data)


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
