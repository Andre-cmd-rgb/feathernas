#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Single SMB3 requests to the file server, for what no normal client does. Needs impacket.

  smb_raw.py PORT USER%PASSWORD SHARE locks      a cancelled lock that somebody waits behind
  smb_raw.py PORT USER%PASSWORD SHARE cancels    40 cancelled locks on one connection
  smb_raw.py PORT USER%PASSWORD SHARE refused    700 requests without a signature, then one with
  smb_raw.py PORT USER%PASSWORD SHARE sessions   how many times one connection can sign in
  smb_raw.py PORT USER%PASSWORD SHARE signing    requests with and without a signature
  smb_raw.py PORT USER%PASSWORD SHARE inside     copies inside one file, by the server, where old and new place overlap
  smb_raw.py PORT USER%PASSWORD SHARE encrypted  somebody with encryption who has to wait for a lock
  smb_raw.py PORT USER%PASSWORD SHARE copy       the server copies source.bin to copy.bin, 1 MB at a time
  smb_raw.py PORT USER%PASSWORD SHARE behind     writes behind the end of what a file can have
Prints one line of JSON.
"""
import json
import os
import struct
import sys
import time

from impacket import smb3
from impacket import smb3structs as s3

EXCLUSIVE, UNLOCK, NOW = 2, 4, 0x10
PENDING = 0x103
READ_WRITE = 0x12019f
RESUME_KEY, COPY_CHUNKS = 0x140078, 0x1480f2


class Client:
    """One signed connection with one share. Every request and every answer is sent and read by itself"""

    def __init__(self, port, user, password, share, encrypt=False):
        self.encrypt, self.clear = encrypt, 0  # how many answers to a request with encryption came without
        self.c = smb3.SMB3("127.0.0.1", "127.0.0.1", sess_port=port, timeout=20, preferredDialect=s3.SMB2_DIALECT_302)
        self.c._Connection["RequireSigning"] = True  # else impacket makes no key for signatures
        self.c.login(user, password)
        self.c._Session["SessionFlags"] &= ~s3.SMB2_SESSION_FLAG_ENCRYPT_DATA
        path = f"\\\\127.0.0.1\\{share}".encode("utf-16le")
        self.tree = 0
        self.send(s3.SMB2_TREE_CONNECT, struct.pack("<HHHH", 9, 0, 72, len(path)) + path)
        status, answer = self.answer()
        assert status == 0, f"tree connect: {status:#x}"
        self.tree = answer["TreeID"]

    def send(self, command, body, mid=None, sign=True):
        p = s3.SMB2Packet()
        if mid is None:
            mid = self.c._Connection["SequenceWindow"]
            self.c._Connection["SequenceWindow"] += 1
        p["Command"], p["Data"], p["MessageID"] = command, body, mid
        p["CreditCharge"], p["CreditRequestResponse"] = 1, 10
        p["SessionID"], p["TreeID"] = self.c._Session["SessionID"], self.tree
        if sign and not self.encrypt:
            p["Flags"] = s3.SMB2_FLAGS_SIGNED
            self.c.signSMB(p)
        self.c._NetBIOSSession.send_packet(self.sealed(p.getData()) if self.encrypt else p.getData())
        return mid

    def sealed(self, data):
        h = s3.SMB2_TRANSFORM_HEADER()
        h["Nonce"], h["OriginalMessageSize"] = os.urandom(11), len(data)
        h["EncryptionAlgorithm"], h["SessionID"] = s3.SMB2_ENCRYPTION_AES128_CCM, self.c._Session["SessionID"]
        aes = smb3.AES.new(self.c._Session["EncryptionKey"], smb3.AES.MODE_CCM, h["Nonce"])
        aes.update(h.getData()[20:])
        data, h["Signature"] = aes.encrypt_and_digest(data)
        return h.getData() + data

    def answer(self, seconds=20):
        data = self.c._NetBIOSSession.recv_packet(seconds).get_trailer()
        if data[:4] == b"\xfdSMB":
            h = s3.SMB2_TRANSFORM_HEADER(data)
            aes = smb3.AES.new(self.c._Session["DecryptionKey"], smb3.AES.MODE_CCM, h["Nonce"][:11])
            aes.update(data[20:52])
            data = aes.decrypt_and_verify(data[52:], h["Signature"])
        else:
            self.clear += self.encrypt
        p = s3.SMB2Packet(data)
        return p["Status"], p

    def ask(self, command, body):
        self.send(command, body)
        status, p = self.answer()
        while status == PENDING:
            status, p = self.answer()
        return status, p["Data"]

    def open(self, name, access, disposition):
        n = name.encode("utf-16le")
        self.send(s3.SMB2_CREATE, struct.pack("<HBBIQQIIIIIHHII", 57, 0, 0, 2, 0, 0, access, 0, 7, disposition, 0, 120, len(n), 0, 0) + n)
        status, p = self.answer()
        assert status == 0, f"open: {status:#x}"
        return p["Data"][64:80]

    def lock(self, file, flags):
        return self.send(s3.SMB2_LOCK, struct.pack("<HHI16sQQII", 48, 1, 0, file, 0, 10, flags, 0))

    def write(self, file, at, data):
        return self.ask(s3.SMB2_WRITE, struct.pack("<HHIQ16sIIHHI", 49, 112, len(data), at, file, 0, 0, 0, 0, 0) + data)[0]

    def read(self, file, at, size):
        status, d = self.ask(s3.SMB2_READ, struct.pack("<HBBIQ16sIIIHHB", 49, 0x50, 0, size, at, file, 0, 0, 0, 0, 0, 0))
        assert status == 0, f"read: {status:#x}"
        return d[d[2] - 64:][:struct.unpack("<I", d[4:8])[0]]

    def ioctl(self, code, file, data, room):
        status, d = self.ask(s3.SMB2_IOCTL, struct.pack("<HHI16sIIIIIIII", 57, 0, code, file, 120, len(data), 0, 0, 0, room, 1, 0) + data)
        at, size = struct.unpack("<II", d[32:40]) if len(d) >= 48 else (0, 0)
        return status, d[at - 64:][:size] if size else b""

    def copy(self, source, to, chunks):
        """The server copies by itself. Chunks are (from, to, length). -> status, how many bytes it says it has copied"""
        status, key = self.ioctl(RESUME_KEY, source, b"", 32)
        assert status == 0, f"resume key: {status:#x}"
        status, d = self.ioctl(COPY_CHUNKS, to, key[:24] + struct.pack("<II", len(chunks), 0) + b"".join(struct.pack("<QQII", *c, 0) for c in chunks), 12)
        return status, struct.unpack("<III", d)[2] if len(d) == 12 else None


def locks(*who):
    """One has the lock, two wait for it. The first of them is cancelled, by its MessageId"""
    a, b, c = (Client(*who) for _ in range(3))
    fa, fb, fc = (x.open("locks.txt", 0x120089, 3) for x in (a, b, c))
    a.lock(fa, EXCLUSIVE | NOW)
    has = a.answer()[0]
    mid = b.lock(fb, EXCLUSIVE)
    waits = [b.answer()[0]]
    c.lock(fc, EXCLUSIVE)
    waits.append(c.answer()[0])
    b.send(s3.SMB2_CANCEL, struct.pack("<HH", 4, 0), mid)
    try:
        cancelled = b.answer(5)[0]  # at once, not when the lock is given back
    except Exception:  # impacket has its own for a timeout
        cancelled = None
    time.sleep(0.5)
    a.lock(fa, UNLOCK)
    given = c.answer()[0]
    while given == PENDING:  # it was woken by the cancelled one, and had to go on waiting
        given = c.answer()[0]
    return {"has": has, "wait": waits, "cancelled": cancelled, "unlock": a.answer()[0], "next": given}


def cancels(*who):
    """As Office does it all day long. Each answer has to grant a credit again, else the connection is over some time"""
    a, b = (Client(*who) for _ in range(2))
    fa, fb = (x.open("cancels.txt", 0x120089, 3) for x in (a, b))
    a.lock(fa, EXCLUSIVE | NOW)
    assert a.answer()[0] == 0
    answers, credits = [], []
    for _ in range(40):
        mid = b.lock(fb, EXCLUSIVE)
        status, p = b.answer()
        if status == PENDING:
            b.send(s3.SMB2_CANCEL, struct.pack("<HH", 4, 0), mid)
            status, p = b.answer()
        answers.append(status)
        credits.append(p["CreditRequestResponse"])
    b.send(s3.SMB2_ECHO, struct.pack("<HH", 4, 0))
    return {"cancelled": answers.count(0xc0000120), "without_credits": credits.count(0), "others": sorted(set(answers) - {0xc0000120}), "after": b.answer()[0]}


def refused(*who):
    """A request that ends early must not cost the connection anything. 700 is more than the credits of a connection"""
    a = Client(*who)
    f = a.open("refused.txt", 0x120089, 3)
    answers = set()
    for _ in range(700):
        a.send(s3.SMB2_LOCK, struct.pack("<HHI16sQQII", 48, 1, 0, f, 0, 10, EXCLUSIVE | NOW, 0), sign=False)
        answers.add(a.answer()[0])
    a.lock(f, EXCLUSIVE | NOW)
    return {"refused": sorted(answers), "after": a.answer()[0]}


def sessions(port, user, password, _share):
    c = smb3.SMB3("127.0.0.1", "127.0.0.1", sess_port=port, timeout=20, preferredDialect=s3.SMB2_DIALECT_302)
    n = 0
    why = ""
    while n < 100:
        c._Session["SessionID"], c._Session["SigningActivated"], c._Session["SessionFlags"] = 0, False, 0
        try:
            c.login(user, password)
        except Exception as e:  # any answer but "welcome"
            why = str(e)
            break
        n += 1
    return {"sessions": n, "why": why}


def signing(*who):
    a = Client(*who)
    a.send(s3.SMB2_FLUSH, struct.pack("<HHI16s", 24, 0, 0, b"\xff" * 16))
    signed = a.answer()[0]
    a.send(s3.SMB2_FLUSH, struct.pack("<HHI16s", 24, 0, 0, b"\xff" * 16), sign=False)
    return {"signed": signed, "unsigned": a.answer()[0]}


def inside(*who):
    """Somebody who inserts or removes something in a large file moves the rest like this. What is read for the second part may not be overwritten already"""
    a, size = Client(*who), 1 << 20
    f = a.open("inside.bin", READ_WRITE, 5)
    old = b"".join(struct.pack("<II", i, ~i & 0xffffffff) for i in range(size // 8))
    answers, wrong = [], {}
    for source, to, n in (0, 65536, 524288), (0, 4096, 262144), (65536, 0, 524288), (4096, 0, 262144), (0, 100, 200000), (100, 0, 200000), (8192, 8192, 65536), (0, 524288, 524288):
        written = {a.write(f, at, old[at:at + 65536]) for at in range(0, size, 65536)}
        answers.append([*written, *a.copy(f, f, [(source, to, n)])] == [0, 0, n])
        want = old[:to] + old[source:source + n] + old[to + n:]
        got = b"".join(a.read(f, at, 65536) for at in range(0, size, 65536))
        wrong[f"{source} {to} {n}"] = sum(got[at:at + 4096] != want[at:at + 4096] for at in range(0, size, 4096)) + (len(got) != len(want))
    return {"wrong": {k: v for k, v in wrong.items() if v}, "copies": answers.count(True)}


def encrypted(*who):
    """The answer "please wait" has to be encrypted like every other one. Some PCs end the connection otherwise"""
    a, b = Client(*who), Client(*who, encrypt=True)
    fa, fb = (x.open("encrypted.txt", 0x120089, 3) for x in (a, b))
    a.lock(fa, EXCLUSIVE | NOW)
    has = a.answer()[0]
    b.lock(fb, EXCLUSIVE)
    wait = b.answer()[0]
    a.lock(fa, UNLOCK)
    return {"has": has, "wait": wait, "unlock": a.answer()[0], "then": b.answer()[0], "in_clear_text": b.clear}


def copy(*who):
    a = Client(*who)
    source, to = a.open("source.bin", 0x120089, 1), a.open("copy.bin", READ_WRITE, 5)
    size = struct.unpack("<Q", a.ask(s3.SMB2_QUERY_INFO, struct.pack("<HBBIHHIII16s", 41, 1, 5, 24, 0, 0, 0, 0, 0, source))[1][16:24])[0]
    at = 0
    while at < size:
        n = min(1 << 20, size - at)
        status, done = a.copy(source, to, [(at, at, n)])
        if (status, done) != (0, n):
            return {"status": status, "asked": n, "copied": done, "chunks_before": at >> 20}
        at += n
    return {"status": 0, "chunks_before": at >> 20}


def behind(*who):
    a = Client(*who)
    f, most = a.open("behind.bin", READ_WRITE, 5), 0xfffffff0000
    answers = []
    for at in (most - 8, most, (1 << 63) - 8, 1 << 63, (1 << 64) - 8):
        try:
            answers.append(a.write(f, at, b"featherN"))
        except Exception:  # impacket has its own for a timeout
            answers.append(None)
    return {"answers": answers, "after": a.write(f, 0, b"featherN"), "content": a.read(f, 0, 100).decode("latin1")}


if __name__ == "__main__":
    port, login, share, what = sys.argv[1:]
    print(json.dumps({"locks": locks, "cancels": cancels, "refused": refused, "sessions": sessions, "signing": signing, "inside": inside,
                      "encrypted": encrypted, "copy": copy, "behind": behind}[what](int(port), *login.split("%", 1), share)))
