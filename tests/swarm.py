# SPDX-License-Identifier: GPL-2.0-or-later
"""Everybody else in a torrent: a tracker and a partner that has all of it, both on this computer. For the test of downloads.

All data is made up here. Nothing asks the internet, and no other program for torrents is needed.
"""
import hashlib
import http.server
import os
import random
import socket
import struct
import threading
import time


def bencode(x):
    if isinstance(x, bool):
        raise TypeError(x)
    if isinstance(x, int):
        return b"i%de" % x
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return b"%d:%s" % (len(x), x)
    if isinstance(x, list):
        return b"l" + b"".join(map(bencode, x)) + b"e"
    keys = sorted((k.encode() if isinstance(k, str) else k, v) for k, v in x.items())
    return b"d" + b"".join(bencode(k) + bencode(v) for k, v in keys) + b"e"


class Torrent:
    """files: [(path, size)], or a size for one file. The content is always the same for the same name"""
    def __init__(self, name, files, piece=64 << 10, content=None):
        rng = random.Random(name if content is None else content)
        self.name = name
        one = isinstance(files, int)
        self.files = {}
        whole = b""
        for path, size in ([(name, files)] if one else files):
            d = rng.randbytes(size)
            self.files[path if one else f"{name}/{path}"] = d
            whole += d
        self.data, self.piece = whole, piece
        info = {"name": name, "piece length": piece, "pieces": b"".join(hashlib.sha1(whole[i:i + piece]).digest() for i in range(0, len(whole), piece))}
        if one:
            info["length"] = files
        else:
            info["files"] = [{"length": n, "path": p.split("/")} for p, n in files]
        self.info = bencode(info)
        self.hash = hashlib.sha1(self.info).digest()
        self.id = self.hash.hex()

    def file(self, tracker):
        return b"d8:announce" + bencode(tracker) + b"4:info" + self.info + b"e"

    def magnet(self, tracker):
        return f"magnet:?xt=urn:btih:{self.id}&dn={self.name.replace(' ', '+')}&tr={tracker}"


class Swarm:
    """`address`: how the NAS reaches this computer"""
    def __init__(self, address):
        self.address, self.torrents, self.speed, self.sent, self.asked = address, {}, 0, 0, []
        self.limit = None  # so many bytes in all, and then no more answers
        self.given = []  # number of the torrent, and where in it each answer began
        swarm = self

        class Tracker(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                swarm.asked.append(self.path)
                peers = socket.inet_aton(address) + struct.pack(">H", swarm.port)
                body = bencode({"interval": 60, "min interval": 5, "complete": 1, "incomplete": 0, "peers": peers})
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tracker)
        self.tracker = f"http://{address}:{self.web.server_port}/announce"
        self.door = socket.create_server(("127.0.0.1", 0))
        self.port = self.door.getsockname()[1]
        for f in (self.web.serve_forever, self.open):
            threading.Thread(target=f, daemon=True).start()

    def add(self, t):
        self.torrents[t.hash] = t
        return t

    def open(self):
        while True:
            try:
                s, _ = self.door.accept()
            except OSError:
                return
            threading.Thread(target=self.partner, args=(s,), daemon=True).start()

    def close(self):
        self.web.shutdown()
        self.door.close()

    def partner(self, s):
        def get(n):
            b = b""
            while len(b) < n:
                d = s.recv(n - len(b))
                if not d:
                    raise OSError("gone")
                b += d
            return b

        def say(kind, body=b""):
            s.sendall(struct.pack(">IB", len(body) + 1, kind) + body)
        try:
            s.settimeout(300)
            head = get(48)
            t = self.torrents.get(head[28:48])
            if head[:20] != b"\x13BitTorrent protocol" or not t:
                return s.close()
            # The bit in the middle: we can hand over what is in the .torrent file, for magnet links
            s.sendall(b"\x13BitTorrent protocol" + b"\0\0\0\0\0\x10\0\0" + t.hash + b"-XX0001-" + os.urandom(6).hex().encode())
            get(20)
            n = -(-len(t.data) // t.piece)
            bits = (1 << n) - 1 << (-n % 8)
            theirs, greeted = 0, False
            while True:
                length, = struct.unpack(">I", get(4))
                if not length:
                    continue
                m = get(length)
                if not greeted:
                    # Only now, after the first word of the other side. What comes together with the greeting, Transmission 4.0.5
                    # leaves in its buffer until more arrives, and we have no more to say. 4.1.5 reads it at once
                    greeted = True
                    say(20, b"\0" + bencode({"m": {"ut_metadata": 3}, "metadata_size": len(t.info)}))
                    say(5, bits.to_bytes(-(-n // 8), "big"))
                    say(1)
                if m[0] == 6 and (self.limit is None or self.sent < self.limit):
                    i, at, size = struct.unpack(">III", m[1:13])
                    d = t.data[i * t.piece + at:i * t.piece + at + size]
                    say(7, struct.pack(">II", i, at) + d)
                    self.sent += len(d)
                    self.given.append((t.id, i * t.piece + at))
                    if self.speed:
                        time.sleep(len(d) / self.speed)
                elif m[0] == 20 and m[1] == 0:
                    at = m.find(b"11:ut_metadatai")
                    theirs = int(m[at + 15:m.index(b"e", at + 15)]) if at > 0 else 0
                elif m[0] == 20 and m[1] == 3 and b"8:msg_typei0e" in m and theirs:
                    at = m.index(b"5:piecei") + 8
                    i = int(m[at:m.index(b"e", at)])
                    say(20, bytes([theirs]) + bencode({"msg_type": 1, "piece": i, "total_size": len(t.info)}) + t.info[i << 14:][:1 << 14])
        except (OSError, ValueError):
            s.close()
