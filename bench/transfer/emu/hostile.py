#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Hand-made SMB 3.1.1 requests against the data path of ksmbd: wrong lengths, odd pieces,
broken connections, forged signatures, limits. Needs python3-impacket.

  hostile.py [-H ADDRESS] [-p PORT] [-U USER%PASSWORD] [-s SHARE] [-S] [test ...]     -S: sign everything

Rule: a request is carried out completely or refused, nothing else in the file changes, no byte
that was never in the file comes back, and the server goes on working. The kernel log has to be
looked at separately (stress.sh does), best with a KASAN kernel.
"""
import argparse
import os
import random
import socket
import struct
import sys
import threading
import time

from impacket import crypto, smb3
from impacket.smb3structs import SMB2_DIALECT_311

try:                                    # a hundred times faster than impacket's own
    from Cryptodome.Cipher import AES
    from Cryptodome.Hash import CMAC

    def cmac(key, data):
        return CMAC.new(key, ciphermod=AES).update(data).digest()
except ImportError:
    def cmac(key, data):
        return crypto.AES_CMAC(key, data, len(data))

TREE, CREATE, CLOSE, FLUSH, READ, WRITE, LOCK, ECHO, CANCEL = 3, 5, 6, 7, 8, 9, 10, 13, 12
OK, DENIED, EOF, CLOSED, INVALID = 0, 0xC0000022, 0xC0000011, 0xC0000128, 0xC000000D
FULL, CONFLICT = 0xC000007F, 0xC0000054
K, M = 1024, 1 << 20
SIGNED, RELATED = 8, 4
opt = None
bad = 0


def check(cond, what):
    global bad
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    bad += not cond
    return cond


class Gone(Exception):
    """The server has closed the connection"""


class Channel(smb3.SMB3):
    """One more connection for the session of another client. impacket cannot do that by itself"""
    ClientGuid = property(lambda self: self.first.s.ClientGuid, lambda self, value: None)

    def __init__(self, first, *args, **kw):
        self.first = first
        super().__init__(*args, **kw)
        self._Session.update(SessionID=first.sid, SigningKey=first.key, SessionKey=first.s._Session["SessionKey"])

    def sendSMB(self, packet):
        if packet["Command"] == smb3.SMB2_SESSION_SETUP:
            # To be signed with the key of the first channel. The new one is there after the login
            packet["Data"]["Flags"], packet["Flags"], packet["SessionID"] = 1, SIGNED, self.first.sid
            packet["MessageID"], packet["CreditCharge"] = self._Connection["SequenceWindow"], 1
            self.signSMB(packet)
        return super().sendSMB(packet)


class Client:
    def __init__(self, require=None, share=None, timeout=60, channel_of=None):
        require = opt.S if require is None else require
        user, password = opt.U.split("%")
        new = (lambda *a, **k: Channel(channel_of, *a, **k)) if channel_of else smb3.SMB3
        self.s = s = new(opt.H, opt.H, sess_port=opt.p, preferredDialect=SMB2_DIALECT_311, timeout=timeout)
        s.RequireMessageSigning = require
        s._Connection["RequireSigning"] = True      # only makes impacket derive the signing key
        s.login(user, password)
        self.key, self.sid = s._Session["SigningKey"], s._Session["SessionID"]
        self.mid, self.sock = s._Connection["SequenceWindow"], s.get_socket()
        self.sock.settimeout(timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sign, self.tid = require, 0
        n = (f"\\\\{opt.H}\\" + (share or opt.s)).encode("utf-16le")
        r = self.ask(TREE, struct.pack("<HHHH", 9, 0, 72, len(n)) + n)
        assert r[0] == OK, hex(r[0])
        self.tid, = struct.unpack_from("<I", r[1], 36)

    def pdu(self, cmd, body, sign=None, forge=False, flags=0, next=0, charge=None, mid=None, tid=None):
        sign = self.sign if sign is None else sign
        charge = charge or max(1, (len(body) + 65535) // 65536)
        if mid is None:
            mid, self.mid = self.mid, self.mid + charge
        self.last = mid
        flags |= SIGNED if sign or forge else 0
        p = struct.pack("<4sHHIHHIIQIIQ16s", b"\xfeSMB", 64, charge, 0, cmd, 256, flags, next, mid, 0xFEFF,
                        self.tid if tid is None else tid, self.sid, b"\0" * 16) + body
        if sign and not forge:
            p = p[:48] + cmac(self.key, p) + p[64:]
        elif forge:
            p = p[:48] + os.urandom(16) + p[64:]
        return p

    @staticmethod
    def frame(p):
        return struct.pack(">I", len(p)) + p

    def send(self, p):
        try:
            self.sock.sendall(self.frame(p))
        except ConnectionError:
            raise Gone() from None

    def recv(self):
        """The next message as [(status, message id, flags, raw), ...], without STATUS_PENDING"""
        while True:
            try:
                size = struct.unpack(">I", self._all(4))[0]
                raw = self._all(size)
            except (ConnectionError, OSError) as e:
                if isinstance(e, socket.timeout):
                    raise
                raise Gone() from None
            out, off = [], 0
            while True:
                st, _, _, fl, nxt, mid = struct.unpack_from("<IHHIIQ", raw, off + 8)
                end = off + nxt if nxt and off + nxt < len(raw) else len(raw)
                out.append((st, mid, fl, raw[off:end]))
                if end == len(raw):
                    break
                off = end
            if out[-1][0] != 0x103 and struct.unpack_from("<H", raw, 12)[0] != 0x12:
                return out

    def _all(self, n):
        b = bytearray()
        while len(b) < n:
            d = self.sock.recv(min(n - len(b), 1 << 20))
            if not d:
                raise Gone()
            b += d
        return bytes(b)

    def ask(self, cmd, body, **kw):
        self.send(self.pdu(cmd, body, **kw))
        r = self.recv()[0]
        return r[0], r[3]

    # Request bodies
    @staticmethod
    def b_create(name, access=0x0012019F, disposition=3, options=0x40):
        n = name.encode("utf-16le")
        return struct.pack("<HBBIQQIIIIIHHII", 57, 0, 0, 2, 0, 0, access, 0x80, 7, disposition, options, 120,
                           len(n), 0, 0) + n

    @staticmethod
    def b_write(fid, off, data, length=None, data_offset=112, flags=0, channel=0):
        return struct.pack("<HHIQ16sIIHHI", 49, data_offset, len(data) if length is None else length, off, fid,
                           channel, 0, 0, 0, flags) + data

    @staticmethod
    def b_read(fid, off, n, minimum=0):
        return struct.pack("<HBBIQ16sIIIHHB", 49, 0x50, 0, n, off, fid, minimum, 0, 0, 0, 0, 0)

    def open(self, name, **kw):
        st, r = self.ask(CREATE, self.b_create(name, **kw))
        assert st == OK, f"open {name}: {st:#x}"
        return r[64 + 64:64 + 80]

    def write(self, fid, off, data, **kw):
        k = {x: kw.pop(x) for x in ("length", "data_offset", "flags", "channel") if x in kw}
        st, r = self.ask(WRITE, self.b_write(fid, off, data, **k), **kw)
        return st, struct.unpack_from("<I", r, 68)[0] if st == OK else 0

    def read(self, fid, off, n, minimum=0, **kw):
        st, r = self.ask(READ, self.b_read(fid, off, n, minimum), charge=max(1, (n + 65535) // 65536), **kw)
        if st != OK:
            return st, b""
        at, size = r[66], struct.unpack_from("<I", r, 68)[0]
        assert len(r) == at + size, f"READ says {size} bytes, the message has {len(r) - at}"
        return st, r[at:]

    def all(self, fid):
        """The whole file through the ordinary, copying path: 32 KiB at a time"""
        b = b""
        while True:
            st, d = self.read(fid, len(b), 32 * K)
            if st == EOF or not d:
                return b
            assert st == OK, hex(st)
            b += d

    def close(self, fid):
        return self.ask(CLOSE, struct.pack("<HHI16s", 24, 0, 0, fid))[0]


def rnd(n):
    return os.urandom(n)


def alive():
    c = Client()
    f = c.open("alive")
    d = rnd(200 * K)
    return c.write(f, 0, d)[0] == OK and c.all(f)[:len(d)] == d


def t_sizes():
    """writes and reads at odd offsets and of odd sizes, each compared with a copy in memory"""
    c = Client()
    f = c.open("sizes", disposition=5)
    ref = bytearray()
    r = random.Random(1)
    for i in range(60):
        n = r.choice([65423, 65424, 65425, 65536, 65537, 100000, 131071, 262144, 777777, M - 1, M])
        off = r.choice([0, 1, 4095, 4096, 65536, r.randrange(4 * M)])
        d = rnd(n)
        st, w = c.write(f, off, d)
        if st != OK or w != n:
            return check(False, f"write {n} at {off}: {st:#x}, {w}")
        if len(ref) < off + n:
            ref.extend(bytes(off + n - len(ref)))
        ref[off:off + n] = d
        off, n = r.randrange(len(ref)), r.choice([65535, 65536, 65537, 300001, M])
        st, d = c.read(f, off, n)
        if st != OK or d != ref[off:off + n]:
            return check(False, f"read {n} at {off}: {st:#x}, {len(d)} bytes")
    check(c.all(f) == ref, f"60 writes and reads, {len(ref)} bytes equal")


def t_end():
    """reading at, across and beyond the end"""
    c = Client()
    f = c.open("end", disposition=5)
    d = rnd(200001)
    c.write(f, 0, d)
    for off, n, minimum, want in ((200001, 65536, 0, EOF), (200000, 65536, 0, d[-1:]), (100000, M, 0, d[100000:]),
                                  (10 * M, 65536, 0, EOF), (1 << 40, M, 0, EOF), (0, M, 200001, d),
                                  (0, M, 200002, EOF), (200000, 65536, 2, EOF), ((1 << 63) - 65536, 65536, 0, None),
                                  (1 << 63, 65536, 0, INVALID)):
        st, got = c.read(f, off, n, minimum)
        check(st in (EOF, INVALID) if want is None else st == want if isinstance(want, int) else (st, got) == (OK, want),
              f"read {n} at {off}, at least {minimum}: {st:#x}, {len(got)} bytes")


def t_holes():
    """a sparse file has zeros in its holes, whatever was in memory before"""
    c = Client()
    f = c.open("holes", disposition=5)
    c.write(f, 0, b"\xaa" * M)
    c.write(f, 9 * M + 7, b"\xbb" * 70000)
    ok = True
    for off in range(M, 9 * M, M):
        ok &= c.read(f, off, M) == (OK, bytes(M))
    check(ok, "8 MiB of zeros between the data")
    check(c.read(f, 8 * M + 65536, M) == (OK, bytes(M - 65536 + 7) + b"\xbb" * 65529), "the border of a hole")


def t_lengths():
    """large WRITE requests with lengths and offsets that do not fit"""
    old = rnd(300000)
    cases = [("Length larger than the message", dict(length=100001), False),
             ("Length 4 GB", dict(length=0xFFFFFFFF), False), ("Length 0 in front of data", dict(length=0), False),
             ("Length 100 less than the data", dict(length=99900), False), ("8 bytes too many", dict(length=99992), True),
             ("DataOffset 113", dict(data_offset=113), False), ("DataOffset 120", dict(data_offset=120, length=99992), None),
             ("DataOffset 0", dict(data_offset=0), False), ("DataOffset 65535", dict(data_offset=65535), False),
             ("DataOffset 64", dict(data_offset=64), False)]
    for name, kw, ok in cases:
        c = Client()
        f = c.open("lengths", disposition=5)
        c.write(f, 0, old)
        d = rnd(100000)
        try:
            st, n = c.write(f, 5000, d, **kw)
        except Gone:
            st, n = -1, 0
            c = Client()
            f = c.open("lengths")
        got = c.all(f)
        skip, size = kw.get("data_offset", 112) - 112, kw.get("length", 100000)
        done = old[:5000] + d[skip:skip + size] + old[5000 + size:] if 0 < size < 200000 else None
        check(got == old if st != OK else got == done and n == size, f"{name}: {st:#x}")
        if ok is not None:
            check((st == OK) == ok, f"{name}: {'accepted' if ok else 'refused'}")
    c = Client()
    f = c.open("lengths", disposition=5)
    c.write(f, 0, old)
    big = c.pdu(WRITE, c.b_write(f, 0, rnd(100000)))
    for name, p in (("NextCommand behind the end", big[:20] + struct.pack("<I", 1 << 20) + big[24:]),
                    ("NextCommand in the data", big[:20] + struct.pack("<I", 4096) + big[24:]),
                    ("StructureSize 65", big[:4] + struct.pack("<H", 65) + big[6:]),
                    ("body size 48", big[:64] + struct.pack("<H", 48) + big[66:]),
                    ("RDMA channel", big[:64 + 32] + struct.pack("<I", 1) + big[100:])):
        try:
            c.send(p)
            st = c.recv()[0][0]
        except Gone:
            st = -1
        c = Client()
        f = c.open("lengths")
        check(st != OK and c.all(f) == old, f"{name}: {st:#x}, file unchanged")
    # Larger than the server said it takes, but within what it reads from the socket
    d = rnd(int(opt.max) * M + 65536)
    try:
        st = c.write(f, 0, d)[0]
    except Gone:
        st = -1
    c = Client()
    check(st != OK and c.all(c.open("lengths")) == old, f"more than the maximum: {st:#x}, file unchanged")


def t_forged():
    """nothing may reach the file before its signature has been checked"""
    old = rnd(400000)
    for require in (False, True):
        c = Client(require)
        f = c.open("forged", disposition=5)
        check(c.write(f, 0, old)[0] == OK, f"signing {'required' if require else 'optional'}: a good WRITE")
        for n in (1000, 70000, 300000):
            st = c.write(f, 0, rnd(n), forge=True)[0]
            c2 = Client(require)
            check(st == DENIED and c2.all(c2.open("forged")) == old, f"{n} bytes, wrong signature: {st:#x}, unchanged")
        if require:
            st = c.write(f, 0, rnd(300000), sign=False)[0]
            c2 = Client(require)
            check(st == DENIED and c2.all(c2.open("forged")) == old, f"300000 bytes, no signature: {st:#x}, unchanged")
            st, d = c.read(f, 0, 300000)
            check((st, d) == (OK, old[:300000]), "signed READ")
            st = c.read(f, 0, 300000, sign=False)[0]
            check(st == DENIED, f"READ without a signature: {st:#x}")


def t_tampered():
    """a WRITE with a good signature in which one bit has changed, at every kind of position"""
    c = Client(True)
    f = c.open("tampered", disposition=5)
    old = rnd(M)
    check(c.write(f, 0, old)[0] == OK, "a good WRITE")
    r = random.Random(3)
    left = 0
    for at in [0, 1, 1343, 1344, 65423, 65424, 131071, 262144, M // 2, M - 17, M - 16, M - 1] + [r.randrange(M) for _ in range(12)]:
        p = bytearray(c.frame(c.pdu(WRITE, c.b_write(f, 0, rnd(M)))))
        p[4 + 112 + at] ^= 1 << r.randrange(8)
        # Slowly, so that a server that starts early has started
        for i in range(0, len(p), 200000):
            c.sock.sendall(p[i:i + 200000])
            time.sleep(0.003)
        st = c.recv()[0][0]
        left += st != DENIED
    check(not left, "24 changed requests refused")
    check(c.all(f) == old, "the file is unchanged")
    # The header is part of it, too: offset, file, length
    for name, at in (("offset", 4 + 64 + 8), ("credits", 4 + 14), ("message id", 4 + 25)):
        p = bytearray(c.frame(c.pdu(WRITE, c.b_write(f, 0, rnd(300000)))))
        p[at] ^= 1
        try:
            c.sock.sendall(p)
            st = c.recv()[0][0]
        except Gone:
            st = -1
            c = Client(True)
            f = c.open("tampered")
        check(st != OK, f"changed {name}: {st:#x}")
    check(c.all(f) == old and c.write(f, 0, old[::-1])[0] == OK and c.all(f) == old[::-1], "unchanged, and a good WRITE works")


def t_channels():
    """one session over two connections, each with a key of its own"""
    a = Client(True)
    if not a.s._Connection["SupportsMultiChannel"]:
        return print("        left out, the server has 'server multi channel support = no'")
    b = Client(True, channel_of=a)
    check(a.sid == b.sid and a.key != b.key, "the same session, another key")
    b.tid = a.tid                           # a file belongs to the connected share it was opened in
    f = a.open("channels", disposition=5)
    ref = bytearray(8 * M)
    a.write(f, 0, bytes(ref[:M]))
    wrong = []

    def go(c, first):
        for i in range(24):
            d, off = rnd(M - i), (first + 2 * (i % 4)) * M
            ref[off:off + len(d)] = d
            wrong.extend([hex(st) for st in [c.write(f, off, d)[0]] if st != OK])

    t = [threading.Thread(target=go, args=x) for x in ((a, 0), (b, 1))]
    [x.start() for x in t]
    [x.join() for x in t]
    check(not wrong, f"48 requests over both at the same time {' '.join(wrong)}")
    end = max(i for i, x in enumerate(ref) if x) + 1 if any(ref) else 0
    got = b.all(f)
    check(got[:end] == ref[:end], f"all of it is where it belongs, {len(got)} bytes")
    # The key of one channel is worth nothing on the other one
    a.key, b.key = b.key, a.key
    sts = [c.write(f, 0, rnd(M))[0] for c in (a, b)]
    a.key, b.key = b.key, a.key
    check(sts == [DENIED, DENIED] and a.all(f) == got, f"signed with the key of the other channel: {sts[0]:#x} {sts[1]:#x}, unchanged")
    # One of them breaks in the middle of a request
    p = b.frame(b.pdu(WRITE, b.b_write(f, 0, rnd(M))))
    b.sock.sendall(p[:700000])
    time.sleep(0.2)
    b.sock.close()
    d = rnd(M)
    check(a.write(f, M, d)[0] == OK and a.read(f, M, M) == (OK, d) and a.read(f, 0, M) == (OK, got[:M]),
          "one connection is cut, the other goes on")


def t_batch():
    """a request whose data stops for a moment, at every kind of position: the answer must not take long"""
    c = Client()
    f = c.open("batch", disposition=5)
    r = random.Random(4)
    ref = bytearray(4 * M)
    size = 4 + 112 + M
    slow, times = 0, []
    # 32532 bytes are what was left in the queue when it happened on the real NAS
    cuts = [[size - 32532], [116, size - 32532], [116, 116 + 1460, size - 32532]]
    cuts += [[size - n] for n in (1, 412, 1460, 1461, 4096, 16384, 65535, 65536, 131071, 131072, 200000)]
    cuts += [sorted(r.sample(range(1, size), r.choice([1, 2, 3, 8]))) for _ in range(int(opt.n))]
    for cut in cuts:
        d, off = rnd(M), r.randrange(3 * M)
        p = c.frame(c.pdu(WRITE, c.b_write(f, off, d)))
        ref[off:off + M] = d
        for a, b in zip([0] + cut, cut + [size]):
            if a:
                time.sleep(r.choice([0.0005, 0.002, 0.005, 0.012, 0.025]))
            c.sock.sendall(p[a:b])
        t = time.time()
        st = c.recv()[0][0]
        t = time.time() - t
        times.append(t)
        slow += t > float(opt.slow)
        if st != OK:
            return check(False, f"cut at {cut}: {st:#x}")
    times.sort()
    check(not slow, f"{len(cuts)} requests, half of the answers in {times[len(times) // 2] * 1000:.0f} ms, 9 of 10 in "
          f"{times[len(times) * 9 // 10] * 1000:.0f} ms, all in {times[-1] * 1000:.0f} ms, {slow} more than {opt.slow} s")
    got = c.all(f)
    check(got == ref[:len(got)], "all of it is where it belongs")


def t_pieces():
    """the same requests in pieces of every kind, and several in one piece"""
    c = Client()
    f = c.open("pieces", disposition=5)
    r = random.Random(2)
    ref = bytearray(3 * M)
    for name, cut in (("one byte at a time up to the data", lambda i: 1 if i < 200 else 1 << 20),
                      ("3 to 5000 bytes", lambda i: r.randrange(3, 5000)), ("1448 bytes", lambda i: 1448),
                      ("the last byte alone", lambda i: 120000 + 115 - i if i < 120000 + 115 else 1)):
        d, off = rnd(120000), r.randrange(2 * M)
        p = c.frame(c.pdu(WRITE, c.b_write(f, off, d)))
        i = 0
        while i < len(p):
            n = max(1, cut(i))
            c.sock.sendall(p[i:i + n])
            i += n
            if n < 3 or r.random() < 0.05:
                time.sleep(0.002)
        ref[off:off + len(d)] = d
        check(c.recv()[0][0] == OK, name)
    # Everything in one go: the end of one request and the start of the next share a socket buffer
    out, want = b"", {}
    for i in range(24):
        n = r.choice([10, 65423, 65536, 90001, 200000])
        d, off = rnd(n), i * 100000 % (2 * M)
        if i % 5 == 4:
            out += c.frame(c.pdu(ECHO, struct.pack("<HH", 4, 0)))
            want[c.last] = "echo"
            continue
        # One after the other, they overlap
        out += c.frame(c.pdu(WRITE, c.b_write(f, 3 * M + i * 200000, d)))
        want[c.last] = (3 * M + i * 200000, d)
    c.sock.sendall(out)
    ref.extend(bytes(24 * 200000))
    ok, end = True, 0
    for _ in want:
        for st, mid, _, _ in c.recv():
            w = want[mid]
            ok &= st == OK
            if w != "echo":
                ref[w[0]:w[0] + len(w[1])] = w[1]
                end = max(end, w[0] + len(w[1]))
    check(ok, f"{len(want)} requests in one piece")
    got = c.all(f)
    check(got == ref[:len(got)] and len(got) == end, "all of it is where it belongs")


def t_broken():
    """connections that end or stop in the middle of a request"""
    old = rnd(M)
    c = Client()
    f = c.open("broken", disposition=5)
    c.write(f, 0, old)
    for name, cut, rst in (("in the header", 60, False), ("right after the header", 116, False), ("in the data", 500000, False),
                           ("in the data, reset", 700001, True), ("one byte missing", -1, False)):
        x = Client()
        g = x.open("broken")
        p = x.frame(x.pdu(WRITE, x.b_write(g, 0, rnd(M))))
        x.sock.sendall(p[:cut])
        time.sleep(0.2)
        if rst:
            x.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        x.sock.close()
        time.sleep(0.5)
        check(c.all(f) == old, f"closed {name}: file unchanged")
    x = Client(timeout=90)
    g = x.open("broken")
    p = x.frame(x.pdu(WRITE, x.b_write(g, 0, old)))
    for i in range(0, len(p), 200000):      # slower than any timeout for the whole, but it moves
        x.sock.sendall(p[i:i + 200000])
        time.sleep(4)
    check(x.recv()[0][0] == OK, "a client that needs 24 seconds for one request")
    x.sock.sendall(x.frame(x.pdu(WRITE, x.b_write(g, 0, rnd(M))))[:300000])
    t = time.time()
    try:
        x.recv()
        ok = False
    except Gone:
        ok = True
    except socket.timeout:
        ok = False
    check(ok and c.all(f) == old, f"a client that stops is thrown out after {time.time() - t:.0f} s, file unchanged")


def t_pipe():
    """large writes to a pipe, while other requests are cancelled (smb2_cancel reads their headers)"""
    c = Client(share="IPC$")
    try:
        f = c.open("srvsvc", access=0x0012019F, disposition=1, options=0)
    except AssertionError as e:
        return check(False, str(e))
    n, refused = 0, 0
    for i in range(int(opt.n)):
        out = c.frame(c.pdu(WRITE, c.b_write(f, 0, rnd(65424 + i % 4000)), charge=2))
        for _ in range(12):
            out += c.frame(c.pdu(CANCEL, struct.pack("<HH", 4, 0), mid=1 << 40))
        c.sock.sendall(out)
        try:
            refused += c.recv()[0][0] != OK
            n += 1
        except Gone:
            c = Client(share="IPC$")
            f = c.open("srvsvc", access=0x0012019F, disposition=1, options=0)
    check(alive(), f"{n} pipe writes answered, {refused} of them with an error")


def t_streams():
    """named streams are extended attributes with a limit of 64 KiB"""
    c = Client()
    c.close(c.open("streams", disposition=5))
    f = c.open("streams:one", disposition=5)
    d = rnd(60000)
    st, n = c.write(f, 0, d)
    # Without the ea_inode feature ext4 only has room for some of it
    if st == OK:
        check(c.read(f, 0, 65536) == (OK, d), "60000 bytes")
    else:
        d = rnd(3000)
        st2 = c.write(f, 0, d)
        check(st2 == (OK, 3000) and c.read(f, 0, 65536) == (OK, d), f"60000 bytes refused with {st:#x}, 3000 bytes")
    for off, n in ((0, 65537), (0, 200000), (65000, 65536), (1 << 33, 70000), (0, M)):
        st = c.write(f, off, rnd(n))[0]
        check(st != OK and c.read(f, 0, 65536) == (OK, d), f"{n} bytes at {off}: {st:#x}, stream unchanged")


def t_handles():
    """rights, closed files, folders"""
    c = Client()
    d = rnd(200000)
    f = c.open("handles", disposition=5)
    c.write(f, 0, d)
    g = c.open("handles", access=0x00120089, disposition=1)
    st = c.write(g, 0, rnd(200000))[0]
    check(st == DENIED and c.all(f) == d, f"a handle for reading: {st:#x}")
    g = c.open("handles", access=0x00120116, disposition=1)
    st, got = c.read(g, 0, 200000)
    check(st != OK and not got, f"a handle for writing: READ gives {st:#x}")
    c.close(g)
    for st in (c.write(g, 0, rnd(200000))[0], c.read(g, 0, 200000)[0]):
        check(st == CLOSED, f"a closed file: {st:#x}")
    g = c.open("", access=0x00120089, disposition=1, options=1)
    for st in (c.write(g, 0, rnd(200000))[0], c.read(g, 0, 200000)[0]):
        check(st != OK, f"a folder: {st:#x}")
    st = c.write(f, 0, rnd(200000), tid=4711)[0]
    check(st != OK and c.all(f) == d, f"a share that is not connected: {st:#x}")


def t_locks():
    """byte range locks hold for the fast paths as well"""
    a, b = Client(), Client()
    d = rnd(500000)
    f, g = a.open("locks", disposition=5), b.open("locks")
    a.write(f, 0, d)
    body = struct.pack("<HHI16sQQII", 48, 1, 0, f, 250000, 1000, 2 | 0x10, 0)
    st = a.ask(LOCK, body)[0]
    check(st == OK, f"exclusive lock: {st:#x}")
    st = b.write(g, 200000, rnd(100000))[0]
    check(st == CONFLICT and b.all(g)[:32768] == d[:32768], f"WRITE over a lock of another client: {st:#x}")
    st = b.read(g, 200000, 100000)[0]
    check(st == CONFLICT, f"READ over it: {st:#x}")
    check(b.write(g, 300000, d[300000:400000])[0] == OK, "WRITE next to it")
    check(a.read(f, 200000, 100000) == (OK, d[200000:300000]), "the owner reads it, unchanged")


def t_compound():
    """large requests as part of a compound take the other path"""
    c = Client()
    d = rnd(300000)
    # The signature of a part covers its padding and the offset of the next one
    b = c.b_create("compound", disposition=5)
    b += bytes(-len(b) % 8)
    p1 = c.pdu(CREATE, b, next=64 + len(b))
    p2 = c.pdu(WRITE, c.b_write(b"\xff" * 16, 0, d), flags=RELATED)
    c.send(p1 + p2)
    r = c.recv()
    check([x[0] for x in r] == [OK, OK], "CREATE and WRITE of 300000 bytes")
    f = r[0][3][128:144]
    b = c.b_read(f, 0, 100001)
    b += bytes(-len(b) % 8)
    p1 = c.pdu(READ, b, charge=2, next=64 + len(b))
    p2 = c.pdu(CLOSE, struct.pack("<HHI16s", 24, 0, 0, f))
    c.send(p1 + p2)
    r = c.recv()
    raw = r[0][3]
    check(raw[80:80 + 100001] == d[:100001] and not raw[80 + 100001:].strip(b"\0"),
          "READ of 100001 bytes and CLOSE: data right, padding is zero")


def t_overlap():
    """many overlapping writes at once: every 4 KiB page has to be one of them"""
    cs = [Client() for _ in range(4)]
    fs = [c.open("overlap", disposition=5 if i == 0 else 3) for i, c in enumerate(cs)]
    cs[0].write(fs[0], 0, bytes(M))

    def go(c, f, tag):
        for i in range(12):
            c.write(f, 0, bytes([tag]) * M)

    t = [threading.Thread(target=go, args=(c, f, i + 1)) for i, (c, f) in enumerate(zip(cs, fs))]
    [x.start() for x in t]
    [x.join() for x in t]
    got = cs[0].all(fs[0])
    # The inode lock covers a whole request, so it is one of the four from start to end
    check(len(got) == M and len(set(got)) == 1 and got[0] in (1, 2, 3, 4), "one of the four writes, in one piece")
    c, f = cs[0], fs[0]
    for i in range(20):
        c.write(f, 0, bytes([i]) * M)
        c.write(f, 1000, bytes([i + 100]) * 100000)
    got = c.all(f)
    check(got == bytes([19]) * 1000 + bytes([119]) * 100000 + bytes([19]) * (M - 101000), "answered writes stay in order")


def t_flood():
    """more requests in flight than there are credits"""
    c = Client(timeout=120)
    f = c.open("flood", disposition=5)
    n = 96
    d = [rnd(4096) for _ in range(n)]
    mids = []

    def feed():
        try:
            for i in range(n):
                p = c.pdu(WRITE, c.b_write(f, i * M, d[i] * 256))
                mids.append(c.last)
                c.send(p)
        except OSError:
            pass

    t = threading.Thread(target=feed)
    t.start()
    done = {}
    try:
        for _ in range(n):
            for st, mid, _, _ in c.recv():
                done[mid] = st
    except (Gone, socket.timeout) as e:
        print(f"        {type(e).__name__} after {len(done)} answers")
    t.join()
    c2 = Client()
    g = c2.open("flood")
    wrong = 0
    good = [i for i, mid in enumerate(mids) if done.get(mid) == OK]
    for i in good:
        st, got = c2.read(g, i * M, M)
        wrong += got != d[i] * 256
    check(not wrong, f"{sum(v == OK for v in done.values())} of {n} accepted, {len(good)} compared, {wrong} of them wrong")
    check(alive(), "a new connection works")


def t_reads():
    """a client that asks for a lot and does not read it, then goes away"""
    c = Client()
    f = c.open("reads", disposition=5)
    d = rnd(M)
    for i in range(16):
        c.write(f, i * M, d)
    for _ in range(4):
        x = Client()
        g = x.open("reads")
        for i in range(30):
            x.send(x.pdu(READ, x.b_read(g, i % 16 * M, M), charge=16))
        time.sleep(1)
        x.sock.close()
    check(c.read(f, 15 * M, M) == (OK, d) and alive(), "120 MiB asked for and never fetched")


def content(name):
    return random.Random(name).randbytes(3 * M + 777)


def t_keep():
    """write files, wait for the answer, nothing else: cut the power now, then run 'kept'"""
    for sign in (False, True):
        c = Client(sign)
        for how in ("through", "flush", "neither"):
            f = c.open(f"keep-{how}-{sign}", disposition=5)
            d = content(f"{how}{sign}")
            for off in range(0, len(d), M):
                st = c.write(f, off, d[off:off + M], flags=how == "through")[0]
                assert st == OK, hex(st)
            if how == "flush":
                st = c.ask(FLUSH, struct.pack("<HHI16s", 24, 0, 0, f))[0]
                assert st == OK, hex(st)
    print("KEPT", flush=True)
    os._exit(0)


def t_kept():
    """after the power cut: what was written through or flushed is there"""
    c = Client()
    for sign in (False, True):
        for how in ("through", "flush"):
            got = c.all(c.open(f"keep-{how}-{sign}"))
            check(got == content(f"{how}{sign}"), f"{how}, {'signed' if sign else 'not signed'}")
        got = c.all(c.open(f"keep-neither-{sign}"))
        print(f"        without either: {len(got)} bytes, {'the same' if got == content(f'neither{sign}') else 'different'}")


def main():
    global opt
    tests = {k[2:]: v for k, v in globals().items() if k.startswith("t_")}
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("-H", default="127.0.0.1", help="address of the server")
    a.add_argument("-S", action="store_true", help="sign every request")
    a.add_argument("-p", type=int, default=10445)
    a.add_argument("-U", default="test%test")
    a.add_argument("-s", default="data")
    a.add_argument("-n", default="200", help="rounds of the test 'pipe'")
    a.add_argument("--slow", default="2", help="seconds an answer may take in the test 'batch'")
    a.add_argument("--max", default="8", help="smb2 max write of the server in MiB")
    a.add_argument("test", nargs="*", help="default: all but keep and kept: " + " ".join(tests))
    opt = a.parse_args()
    for t in opt.test or [x for x in tests if x not in ("keep", "kept")]:
        print(f"== {t}: {tests[t].__doc__}", flush=True)
        try:
            tests[t]()
        except (Gone, socket.timeout, AssertionError, ConnectionError, smb3.SessionError) as e:
            check(False, f"{t} ended with {type(e).__name__} {e}")
    check(alive(), "the server still works")
    print("PASS" if not bad else f"FAIL: {bad}")
    sys.exit(bad != 0)


main()
