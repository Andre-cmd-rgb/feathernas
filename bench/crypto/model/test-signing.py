#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What ksmbd accepts and how it signs, tested with hand-made SMB 3.1.1 requests.

Usage: test-signing.py <port> [required|optional|encrypted|flood ...]   (needs python3-impacket)

required   the client requires signing, like Windows 11: unsigned or wrongly signed requests must be
           refused, every response must have a correct signature, errors included (MS-SMB2 3.3.5.2.4)
optional   nobody requires signing: unsigned requests must work
encrypted  the client requires signing but encrypts: the requests carry no signature and must work
flood      60 signed writes in one burst, before any other large message was signed
"""
import socket
import struct
import sys

from impacket import crypto, smb3
from impacket.smb3structs import (SMB2_CLOSE, SMB2_CREATE, SMB2_ECHO, SMB2_FLAGS_SIGNED, SMB2_LOGOFF,
                                  SMB2_OPLOCK_BREAK, SMB2_QUERY_INFO,
                                  SMB2_READ, SMB2_SESSION_FLAG_ENCRYPT_DATA, SMB2_TREE_CONNECT, SMB2_WRITE,
                                  SMB2_DIALECT_311)

OK, DENIED, EOF, CLOSED = 0, 0xC0000022, 0xC0000011, 0xC0000128
bad = 0


def check(cond, what):
    global bad
    print(("ok    " if cond else "FAIL  ") + what, flush=True)
    bad += not cond


class Client:
    def __init__(self, port, require, encrypt=False):
        self.s = s = smb3.SMB3("127.0.0.1", "127.0.0.1", sess_port=port, preferredDialect=SMB2_DIALECT_311,
                               timeout=60)
        s.RequireMessageSigning = require
        s._Connection["RequireSigning"] = True      # only makes impacket derive the signing key
        s.login("tester", "secret")
        self.key = s._Session["SigningKey"]
        self.sid = s._Session["SessionID"]
        self.mid = s._Connection["SequenceWindow"]
        self.nb = s._NetBIOSSession
        self.require = require
        if encrypt:
            s._Session["SessionFlags"] |= SMB2_SESSION_FLAG_ENCRYPT_DATA
        self.tid = 0

    def pdu(self, cmd, body, tid=None, sid=None, sign=True, spoil=False, more=False, related=False, charge=1,
            flag=None):
        """One request. sign=False: no flag, no signature. spoil: a wrong signature. more: a compound follows."""
        flags = (SMB2_FLAGS_SIGNED if sign else 0) | (4 if related else 0)
        if flag is not None:
            flags = flag
        if more:
            body += b"\0" * (-(64 + len(body)) % 8)
        mid, self.mid = self.mid, self.mid + charge
        hdr = struct.pack("<4sHHIHHIIQIIQ16s", b"\xfeSMB", 64, charge, 0, cmd, 127, flags,
                          64 + len(body) if more else 0, mid, 0xFEFF, self.tid if tid is None else tid,
                          self.sid if sid is None else sid, b"\0" * 16)
        p = hdr + body
        if sign:
            mac = bytearray(crypto.AES_CMAC(self.key, p, len(p)))
            if spoil:
                mac[5] ^= 1
            p = p[:48] + bytes(mac) + p[64:]
        return p

    def send(self, *pdus):
        self.nb.send_packet(b"".join(pdus))

    def recv(self):
        """The responses in the next message: [(status, signed, signature correct, raw)], without STATUS_PENDING"""
        while True:
            raw = self.nb.recv_packet(60).get_trailer()
            out, off = [], 0
            while True:
                nxt, = struct.unpack_from("<I", raw, off + 20)
                if off + nxt >= len(raw):       # ksmbd leaves this field when it aborts a compound
                    nxt = 0
                p = raw[off:off + nxt] if nxt else raw[off:]
                status, flags = struct.unpack_from("<I", p, 8)[0], struct.unpack_from("<I", p, 16)[0]
                z = p[:48] + b"\0" * 16 + p[64:]
                out.append((status, bool(flags & SMB2_FLAGS_SIGNED), crypto.AES_CMAC(self.key, z, len(z)) == p[48:64], p))
                if not nxt:
                    break
                off += nxt
            if out[-1][0] != 0x103:
                return out

    def ask(self, *args, **kw):
        self.send(self.pdu(*args, **kw))
        return self.recv()[0]

    # ---- request bodies
    @staticmethod
    def b_tree(share="\\\\127.0.0.1\\share"):
        n = share.encode("utf-16le")
        return struct.pack("<HHHH", 9, 0, 72, len(n)) + n

    @staticmethod
    def b_create(name, disposition=5, oplock=0):
        n = name.encode("utf-16le")
        return struct.pack("<HBBIQQIIIIIHHII", 57, 0, oplock, 2, 0, 0, 0x0012019F, 0x80, 7, disposition, 0x40, 120,
                           len(n), 0, 0) + n

    @staticmethod
    def b_write(fid, off, data):
        return struct.pack("<HHIQ16sIIHHI", 49, 112, len(data), off, fid, 0, 0, 0, 0, 0) + data

    @staticmethod
    def b_read(fid, off, n, minimum=0):
        return struct.pack("<HBBIQ16sIIIHHB", 49, 0x50, 0, n, off, fid, minimum, 0, 0, 0, 0, 0)

    @staticmethod
    def b_close(fid):
        return struct.pack("<HHI16s", 24, 0, 0, fid)

    @staticmethod
    def b_info(fid, kind=1, cls=5, size=24, what=0):
        return struct.pack("<HBBIHHIII16s", 41, kind, cls, size, 0, 0, 0, what, 0, fid)

    @staticmethod
    def b_break(fid):
        return struct.pack("<HBBI16s", 24, 0, 0, 0, fid)

    def setup(self, name="signtest", oplock=0):
        r = self.ask(SMB2_TREE_CONNECT, self.b_tree(), tid=0)
        assert r[0] == OK, hex(r[0])
        self.tid, = struct.unpack_from("<I", r[3], 36)
        r = self.ask(SMB2_CREATE, self.b_create(name, oplock=oplock))
        assert r[0] == OK, hex(r[0])
        return r[3][64 + 64:64 + 80]


def good(r, status):
    return r[0] == status and r[1] and r[2]


def show(r):
    return f"status {r[0]:#x}, {'signature ' + ('right' if r[2] else 'WRONG') if r[1] else 'not signed'}"


def required(port):
    c = Client(port, True)
    fid = c.setup()
    r = c.ask(SMB2_WRITE, c.b_write(fid, 0, b"original" * 1000))
    check(good(r, OK), f"signed WRITE: {show(r)}")
    r = c.ask(SMB2_READ, c.b_read(fid, 0, 8000))
    check(good(r, OK), f"signed READ: {show(r)}")
    r = c.ask(SMB2_READ, c.b_read(fid, 8000, 4096))
    check(good(r, EOF), f"signed READ at the end of the file: {show(r)}")
    r = c.ask(SMB2_READ, c.b_read(b"\x77" * 16, 0, 4096))
    check(good(r, CLOSED), f"signed READ of a closed file: {show(r)}")
    r = c.ask(SMB2_QUERY_INFO, c.b_info(fid))
    check(good(r, OK), f"signed QUERY_INFO: {show(r)}")
    r = c.ask(SMB2_QUERY_INFO, c.b_info(fid, 3, 0, 65536, 7))
    check(good(r, OK), f"signed QUERY_INFO for the security descriptor: {show(r)}")

    c.send(c.pdu(SMB2_READ, c.b_read(fid, 0, 5000), more=True), c.pdu(SMB2_READ, c.b_read(fid, 8000, 5000), more=True),
           c.pdu(SMB2_READ, c.b_read(fid, 3000, 5000)))
    rs = c.recv()
    check(len(rs) == 3 and good(rs[0], OK) and good(rs[1], EOF) and good(rs[2], OK),
          "compound of READs, one at the end of the file: " + "; ".join(map(show, rs)))

    r = c.ask(SMB2_WRITE, c.b_write(fid, 0, b"tampered"), spoil=True)
    check(r[0] == DENIED, f"WRITE with a wrong signature: {show(r)}")
    r = c.ask(SMB2_WRITE, c.b_write(fid, 0, b"tampered" * 9000), charge=2, spoil=True)
    check(r[0] == DENIED, f"72 KB WRITE with a wrong signature: {show(r)}")
    for name, cmd, body, kw in (
            ("TREE_CONNECT", SMB2_TREE_CONNECT, c.b_tree(), {"tid": 0}),
            ("CREATE", SMB2_CREATE, c.b_create("unsigned-create"), {}),
            ("WRITE", SMB2_WRITE, c.b_write(fid, 0, b"tampered"), {}),
            ("72 KB WRITE", SMB2_WRITE, c.b_write(fid, 0, b"tampered" * 9000), {"charge": 2}),
            ("READ", SMB2_READ, c.b_read(fid, 0, 8), {}),
            ("128 KB READ", SMB2_READ, c.b_read(fid, 0, 131072), {"charge": 2}),
            ("QUERY_INFO", SMB2_QUERY_INFO, c.b_info(fid), {}),
            ("OPLOCK_BREAK", SMB2_OPLOCK_BREAK, c.b_break(fid), {}),
            ("CLOSE", SMB2_CLOSE, c.b_close(fid), {}),
            ("LOGOFF", SMB2_LOGOFF, struct.pack("<HH", 4, 0), {"tid": 0})):
        r = c.ask(cmd, body, sign=False, **kw)
        check(r[0] == DENIED, f"unsigned {name}: {show(r)}")
        if name == "LOGOFF" and r[0] == OK:
            return
    # The flag alone must not be enough either
    p = c.pdu(SMB2_WRITE, c.b_write(fid, 0, b"tampered"), sign=False, flag=SMB2_FLAGS_SIGNED)
    c.send(p)
    r = c.recv()[0]
    check(r[0] == DENIED, f"WRITE with the flag but an empty signature: {show(r)}")
    c.send(c.pdu(SMB2_QUERY_INFO, c.b_info(fid), more=True), c.pdu(SMB2_WRITE, c.b_write(fid, 0, b"tampered"), sign=False))
    rs = c.recv()
    check(rs[-1][0] == DENIED, "compound, second request unsigned: " + "; ".join(map(show, rs)))
    c.send(c.pdu(SMB2_QUERY_INFO, c.b_info(fid), sign=False, more=True), c.pdu(SMB2_WRITE, c.b_write(fid, 0, b"tampered")))
    rs = c.recv()
    check(all(r[0] == DENIED for r in rs), "compound, first request unsigned: " + "; ".join(map(show, rs)))

    r = c.ask(SMB2_READ, c.b_read(fid, 0, 8000))
    check(good(r, OK) and b"tampered" not in r[3], f"nothing of that reached the file: {show(r)}")
    r = c.ask(SMB2_OPLOCK_BREAK, c.b_break(fid))
    check(r[0] != DENIED and r[1] and r[2], f"signed OPLOCK_BREAK is looked at: {show(r)}")
    r = c.ask(SMB2_OPLOCK_BREAK, c.b_break(fid), spoil=True)
    check(r[0] == DENIED, f"OPLOCK_BREAK with a wrong signature: {show(r)}")
    r = c.ask(SMB2_ECHO, struct.pack("<HH", 4, 0), sign=False, sid=0, tid=0)
    check(r[0] == OK, f"ECHO without a session needs no signature: {show(r)}")
    r = c.ask(SMB2_CLOSE, c.b_close(fid))
    check(good(r, OK), f"signed CLOSE: {show(r)}")


def optional(port):
    c = Client(port, False)
    r = c.ask(SMB2_TREE_CONNECT, c.b_tree(), tid=0, sign=False)
    check(r[0] == OK, f"signing not required, unsigned TREE_CONNECT: {show(r)}")
    c.tid, = struct.unpack_from("<I", r[3], 36)
    r = c.ask(SMB2_CREATE, c.b_create("signtest-optional"), sign=False)
    check(r[0] == OK, f"signing not required, unsigned CREATE: {show(r)}")
    fid = r[3][128:144]
    r = c.ask(SMB2_WRITE, c.b_write(fid, 0, b"x" * 5000), sign=False)
    check(r[0] == OK, f"signing not required, unsigned WRITE: {show(r)}")
    r = c.ask(SMB2_WRITE, c.b_write(fid, 0, b"x" * 5000), spoil=True)
    check(r[0] == DENIED, f"signing not required, WRITE with a wrong signature: {show(r)}")
    r = c.ask(SMB2_READ, c.b_read(fid, 5000, 4096))
    check(good(r, EOF), f"signing not required, signed READ at the end of the file: {show(r)}")


def encrypted(port):
    c = Client(port, True, encrypt=True)
    s = c.s
    s._Session["SigningActivated"] = False
    tid = s.connectTree("share")
    fid = s.create(tid, "signtest-encrypted", 0x0012019F, 7, 0x40, 5, 0x80)
    n = s.write(tid, fid, b"secret" * 1000, 0, 6000)
    data = s.read(tid, fid, 0, 6000)
    s.close(tid, fid)
    check(n == 6000 and data == b"secret" * 1000, "encrypted, unsigned requests in a session that requires signing")


def flood(port):
    c = Client(port, True)
    fid = c.setup("signtest-flood")
    n, block = 60, 2500
    c.nb.get_socket().setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    pdus = [c.pdu(SMB2_WRITE, c.b_write(fid, i * block, bytes([i + 1]) * block)) for i in range(n)]
    c.nb.get_socket().sendall(b"".join(struct.pack(">I", len(p)) + p for p in pdus))
    got = []
    try:
        for i in range(n):
            got.append(c.recv()[0])
    except Exception as e:                                          # noqa: BLE001  (impacket has its own)
        print("      ", type(e).__name__, e)
    check(len(got) == n and all(good(r, OK) for r in got), f"{len(got)} of {n} parallel signed WRITEs answered")


port = int(sys.argv[1])
for t in sys.argv[2:] or ["required", "optional", "encrypted"]:
    try:
        {"required": required, "optional": optional, "encrypted": encrypted, "flood": flood}[t](port)
    except Exception as e:                                          # noqa: BLE001
        check(False, f"{t}: {type(e).__name__}: {e}")
sys.exit(bool(bad))
