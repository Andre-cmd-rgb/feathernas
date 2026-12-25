#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Single SMB3 requests to the file server, for what no normal client does. Needs impacket.

  smb_raw.py PORT USER%PASSWORD SHARE locks      a cancelled lock that somebody waits behind
  smb_raw.py PORT USER%PASSWORD SHARE cancels    40 cancelled locks on one connection
  smb_raw.py PORT USER%PASSWORD SHARE refused    700 requests without a signature, then one with
  smb_raw.py PORT USER%PASSWORD SHARE sessions   how many times one connection can sign in
  smb_raw.py PORT USER%PASSWORD SHARE signing    requests with and without a signature
Prints one line of JSON.
"""
import json
import struct
import sys
import time

from impacket import smb3
from impacket import smb3structs as s3

EXCLUSIVE, UNLOCK, NOW = 2, 4, 0x10
PENDING = 0x103


class Client:
    """One signed connection with one share. Every request and every answer is sent and read by itself"""

    def __init__(self, port, user, password, share):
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
        if sign:
            p["Flags"] = s3.SMB2_FLAGS_SIGNED
            self.c.signSMB(p)
        self.c._NetBIOSSession.send_packet(p.getData())
        return mid

    def answer(self, seconds=20):
        p = s3.SMB2Packet(self.c._NetBIOSSession.recv_packet(seconds).get_trailer())
        return p["Status"], p

    def open(self, name, access, disposition):
        n = name.encode("utf-16le")
        self.send(s3.SMB2_CREATE, struct.pack("<HBBIQQIIIIIHHII", 57, 0, 0, 2, 0, 0, access, 0, 7, disposition, 0, 120, len(n), 0, 0) + n)
        status, p = self.answer()
        assert status == 0, f"open: {status:#x}"
        return p["Data"][64:80]

    def lock(self, file, flags):
        return self.send(s3.SMB2_LOCK, struct.pack("<HHI16sQQII", 48, 1, 0, file, 0, 10, flags, 0))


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


if __name__ == "__main__":
    port, login, share, what = sys.argv[1:]
    print(json.dumps({"locks": locks, "cancels": cancels, "refused": refused, "sessions": sessions, "signing": signing}[what](int(port), *login.split("%", 1), share)))
