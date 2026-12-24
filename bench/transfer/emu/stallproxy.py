#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""TCP proxy that misbehaves. stallproxy.py LISTEN_PORT TARGET_PORT MODE [ARG]

stall SECONDS   after every 3 MiB from the server, read nothing for SECONDS
chop BYTES      pass data to the server in pieces of BYTES, so it sees tiny segments
cut  BYTES      drop the connection after BYTES from the client
"""
import socket, sys, threading, time

listen, target, mode = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
arg = float(sys.argv[4]) if len(sys.argv) > 4 else 0


def pump(src, dst, up):
    n = 0
    mark = 3 << 20
    try:
        while True:
            d = src.recv(65536)
            if not d:
                break
            n += len(d)
            if up and mode == 'cut' and n > arg:
                break
            if up and mode == 'chop':
                step = int(arg)
                for i in range(0, len(d), step):
                    dst.sendall(d[i:i + step])
            else:
                dst.sendall(d)
            if not up and mode == 'stall' and n > mark:
                mark = n + (3 << 20)
                time.sleep(arg)
    except OSError:
        pass
    for s in (src, dst):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(('127.0.0.1', listen))
s.listen(8)
while True:
    c, _ = s.accept()
    t = socket.socket()
    # A small buffer, otherwise the kernel hides the stall from the server
    if mode == 'stall':
        t.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
    t.connect(('127.0.0.1', target))
    for x in (c, t):
        x.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    threading.Thread(target=pump, args=(c, t, True), daemon=True).start()
    threading.Thread(target=pump, args=(t, c, False), daemon=True).start()
