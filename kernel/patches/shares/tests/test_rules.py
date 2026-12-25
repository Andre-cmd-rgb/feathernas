#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Directories with rules of their own: who can do what, with raw SMB3 requests. Needs the machine from vm.sh.

Usage: test_rules.py [part of a test name...]     one line for each check that is wrong, and a sum for each test"""
import random
import socket
import struct
import sys
import threading
import time

import smbtest as S
from impacket import smb3
from smbtest import SmbError, q, srv

GID = {"anna": 1500000001, "marc": 1600000002, "tv": 1700000003}
OWNER = 1001  # group feather-owner: the file helper of the page
DATA = "/srv/ext4"
BIN = S.BIN
DENIED = {"ACCESS_DENIED"}
GONE = {"ACCESS_DENIED", "FILE_CLOSED", "INVALID_HANDLE", "NAME_INVALID", "NOT_FOUND"}
WRITE_DAC, WRITE_OWNER, READ_CONTROL, MAX = 0x40000, 0x80000, 0x20000, 0x2000000
WRITE_ATTR, WRITE_EA = 0x100, 0x10
bad = total = 0


class Client(S.Client):
    """Remembers all connections. The server takes only a few from one address"""
    all = []

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.all.append(self)


def check(what, got, want):
    """want: a value, or a set of errors one of which must come"""
    global bad, total
    total += 1
    ok = got in want if isinstance(want, set) else got == want
    if not ok:
        bad += 1
        print(f"    WRONG {what}: {got!r}, expected {want!r}")
    return ok


def tried(fn, *a, **k):
    try:
        r = fn(*a, **k)
        return "ok" if r is None or isinstance(r, tuple) else r
    except SmbError as e:
        return e.name


def rule(path, **who):
    """What feather-ctl will do: one ACL on the folder, then root owns it"""
    acl = "u::rwx,g::---," + "".join(
        f"g:{GID[p]}:{'rwx' if l == 'write' else 'r-x'}," for p, l in who.items() if l != "none")
    p = q(f"{DATA}/{path}")
    srv(f"setfacl --set {acl}g:{OWNER}:rwx,m::rwx,o::--- {p} && chown 0:0 {p}")


def unrule(path):
    p = q(f"{DATA}/{path}")
    srv(f"chown 990:990 {p} && setfacl -b {p} && chmod 0775 {p}")


def make(path, *files, clean=True):
    """A folder with files, all as ksmbd would have made them"""
    p = q(f"{DATA}/{path}")
    # Folders above that are missing are normal ones, too, also the shared folder itself
    parts = path.split("/")
    above = "".join(f"[ -d {d} ] || install -d -o 990 -g 990 -m 0775 {d}; "
                    for d in (q(f"{DATA}/{'/'.join(parts[:i])}") for i in range(1, len(parts))))
    srv(above + (f"rm -rf {p}; " if clean else "") + f"mkdir -p {p}")
    for f in files:
        full = q(f"{DATA}/{path}/{f}")
        srv(f"mkdir -p $(dirname {full} | sed 's/ /\\\\ /g') 2> /dev/null; mkdir -p \"$(dirname {full})\"; echo {q('old ' + f)} > {full}")
    srv(f"chown -hR 990:990 {p}; chmod -R u+rwX,g+rwX,o+rX {p}")


def names(c, share, path, pattern="*"):
    h = c.open(share, path, S.READ, S.OPEN, S.DIRECTORY)
    try:
        out = []
        while True:
            try:
                raw = c.c.queryDirectory(*h, searchString=pattern, resumeIndex=0, informationClass=12,
                                         maxBufferSize=65535)
            except S.SessionError as e:
                if e.get_error_code() & 0xFFFFFFFF in (0x80000006, 0xC000000F):
                    return sorted(n for n in out if n not in (".", ".."))
                raise SmbError(e.get_error_code()) from None
            while True:
                nxt, _, n = struct.unpack_from("<III", raw)
                out.append(raw[12:12 + n].decode("utf-16le"))
                if not nxt:
                    break
                raw = raw[nxt:]
    finally:
        c.close(h)


def ioctl(c, h, code, data=b"", out=4096):
    try:
        return c.c.ioctl(h[0], h[1], code, smb3.SMB2_0_IOCTL_IS_FSCTL, data, maxOutputResponse=out)
    except S.SessionError as e:
        raise SmbError(e.get_error_code()) from None


def fsctl(c, h, code, data=b""):
    ioctl(c, h, code, data)


COPYCHUNK, COPYCHUNK_WRITE, RESUME, ZERO, SPARSE, DUP = 0x1440F2, 0x1480F2, 0x140078, 0x980C8, 0x900C4, 0x98344


def copychunk(c, src, dst, n=4, key=None, code=COPYCHUNK_WRITE):
    key = key or ioctl(c, src, RESUME, out=32)[:24]
    r = ioctl(c, dst, code, key + struct.pack("<II", 1, 0) + struct.pack("<QQII", 0, 0, n, 0), out=12)
    return struct.unpack_from("<III", r)[0]


def secinfo(c, h, blob):
    """SET_INFO of the security descriptor, what the Security tab sends"""
    try:
        c.c.setInfo(*h, inputBlob=blob, infoType=smb3.SMB2_0_INFO_SECURITY, fileInfoClass=0,
                    additionalInformation=4)
    except S.SessionError as e:
        raise SmbError(e.get_error_code()) from None


def sid(*sub):
    return struct.pack("<BB6s", 1, len(sub), b"\0\0\0\0\0" + bytes([22 if sub[0] in (1, 2) and len(sub) == 2 else 1])) + \
        b"".join(struct.pack("<I", s) for s in sub)


def sd(everyone=0x1F01FF, owner=None):
    """Everybody full control, and perhaps another owner"""
    ace = sid(0)
    ace = struct.pack("<BBHI", 0, 3, 8 + len(ace), everyone) + ace
    acl = struct.pack("<BBHHH", 2, 0, 8 + len(ace), 1, 0) + ace
    o = sid(1, owner) if owner else b""
    return struct.pack("<BBHIIII", 1, 0, 0x8004, 20 + len(acl) if o else 0, 0, 0, 20) + acl + o


def eof(n):
    return struct.pack("<Q", n)


def basic(attr=0x20):
    return struct.pack("<QQQQII", 0, 0, 0x01DA000000000000, 0, attr, 0)


def content(path):
    return srv(f"cat {q(DATA + '/' + path)} 2> /dev/null", check=False)


def state(path):
    return srv(f"stat -c '%u:%g %a' {q(DATA + '/' + path)}; getfacl -cnpE {q(DATA + '/' + path)}", check=False)


# --- Tests -----------------------------------------------------------------------------------------------------

def people():
    return {p: Client(p) for p in GID}


def t_levels():
    """Every way to read and to change, for the three levels, in the folder itself and deeper"""
    c = people()
    for where in ("", "deep/er/"):
        for p, level in (("anna", "write"), ("marc", "read"), ("tv", "none")):
            make("Rules/R", "a.txt", "b.txt", "c.txt", "deep/er/a.txt", "deep/er/b.txt", "deep/er/c.txt")
            make("Rules/Out", "x.txt")
            rule("Rules/R", anna="write", marc="read")
            me, d = c[p], "R/" + where
            r, w = level != "none", level == "write"
            may = lambda yes: "ok" if yes else DENIED  # noqa: E731
            t = f"{p} ({level}) {d}"
            check(t + " list", tried(lambda: len(names(me, "Rules", d.rstrip("/"))) > 2), True if r else DENIED)
            check(t + " read", tried(lambda: me.read("Rules", d + "a.txt")[:3]), b"old" if r else DENIED)
            check(t + " missing name", tried(me.read, "Rules", d + "nothing.txt"),
                  {"NOT_FOUND", "NAME_INVALID"} if r else DENIED)
            check(t + " look at attributes", tried(lambda: me.close(me.open("Rules", d + "a.txt", S.ATTRS))), may(r))
            check(t + " overwrite", tried(me.write, "Rules", d + "a.txt", b"new"), may(w))
            check(t + " open for writing", tried(lambda: me.close(me.open("Rules", d + "a.txt", S.WRITE))), may(w))
            check(t + " open for append", tried(lambda: me.close(me.open("Rules", d + "a.txt", 0x4 | 0x100000))), may(w))
            check(t + " open for new times", tried(lambda: me.close(me.open("Rules", d + "a.txt", WRITE_ATTR))), may(w))
            check(t + " open for new rights", tried(lambda: me.close(me.open("Rules", d + "a.txt", WRITE_DAC))), may(w))
            check(t + " open for new owner", tried(lambda: me.close(me.open("Rules", d + "a.txt", WRITE_OWNER))), may(w))
            check(t + " open for EA", tried(lambda: me.close(me.open("Rules", d + "a.txt", WRITE_EA))), may(w))
            check(t + " open generic all", tried(lambda: me.close(me.open("Rules", d + "a.txt", 0x10000000))), may(w))
            check(t + " open generic write", tried(lambda: me.close(me.open("Rules", d + "a.txt", 0x40000000))), may(w))
            check(t + " supersede", tried(lambda: me.close(me.open("Rules", d + "a.txt", S.READ, S.SUPERSEDE))), may(w))
            check(t + " truncate by open", tried(lambda: me.close(me.open("Rules", d + "a.txt", S.READ, S.OVERWRITE))), may(w))
            check(t + " new file", tried(me.write, "Rules", d + "new.txt", b"new"), may(w))
            check(t + " new file, open_if", tried(lambda: me.close(me.open("Rules", d + "n2", S.READ, S.OPEN_IF))), may(w))
            check(t + " new folder", tried(me.mkdir, "Rules", d + "newdir"), may(w))
            check(t + " rename inside", tried(me.rename, "Rules", d + "b.txt", d + "b2.txt"), may(w))
            check(t + " move out", tried(me.rename, "Rules", d + "c.txt", "Out/c.txt"), may(w))
            check(t + " move in", tried(me.rename, "Rules", "Out/x.txt", d + "x.txt"),
                  may(w) if p != "tv" else DENIED)
            check(t + " delete", tried(me.delete, "Rules", d + "a.txt"), may(w))
            srv(f"echo old > '{DATA}/Rules/{d}a.txt'; chown 990:990 '{DATA}/Rules/{d}a.txt'")
            check(t + " delete on close", tried(me.delete, "Rules", d + "a.txt", True), may(w))
            left = content(f"Rules/{d}a.txt")
            check(t + " what is left", left, "" if w else "old\n")


def t_maximum():
    """What the server says somebody may do, and what a handle opened for "as much as possible" can do"""
    c = people()
    make("Rules/R", "a.txt", "sub/b.txt")
    rule("Rules/R", anna="write", marc="read")
    for name in ("R/a.txt", "R/sub/b.txt"):
        for p, w in (("anna", True), ("marc", False)):
            h = c[p].open("Rules", name, MAX)
            check(f"{p} write through a maximum handle {name}", tried(c[p].pwrite, h, b"X"), "ok" if w else DENIED)
            check(f"{p} cut {name}", tried(c[p].info, h, 20, eof(1)), "ok" if w else DENIED)
            check(f"{p} times {name}", tried(c[p].info, h, 4, basic()), "ok" if w else DENIED)
            check(f"{p} zero {name}", tried(lambda: fsctl(c[p], h, ZERO, struct.pack('<QQ', 0, 1))),
                  "ok" if w else DENIED)
            check(f"{p} sparse {name}", tried(lambda: fsctl(c[p], h, SPARSE, b"\1")), "ok" if w else DENIED)
            check(f"{p} rights {name}", tried(secinfo, c[p], h, sd()), "ok" if w else DENIED)
            check(f"{p} mark for deletion {name}", tried(c[p].mark, h), "ok" if w else DENIED)
            if w:
                c[p].mark(h, False)
            c[p].close(h)
        check(f"tv {name}", tried(c["tv"].open, "Rules", name, MAX), DENIED)
        srv(f"echo old > '{DATA}/Rules/{name}'")


def t_more_than_above():
    """A folder that gives more than the share: tv may only open Rules, but change Rules/Drop"""
    c = people()
    make("Rules/Drop", "a.txt")
    make("Rules/Rest", "a.txt")
    rule("Rules/Drop", tv="write", anna="read")
    tv = c["tv"]
    check("tv new file in Drop", tried(tv.write, "Rules", "Drop/n.txt", b"new"), "ok")
    check("tv new folder in Drop", tried(tv.mkdir, "Rules", "Drop/d"), "ok")
    check("tv new file deeper", tried(tv.write, "Rules", "Drop/d/n.txt", b"new"), "ok")
    check("tv delete in Drop", tried(tv.delete, "Rules", "Drop/a.txt"), "ok")
    check("it is in the bin", content(f"Rules/{BIN}/Drop/a.txt"), "old a.txt\n")
    check("anna only reads Drop", tried(c["anna"].write, "Rules", "Drop/n.txt", b"new"), DENIED)
    for what, fn in {
        "file in the share": lambda: tv.write("Rules", "n.txt", b"new"),
        "file in Rest": lambda: tv.write("Rules", "Rest/n.txt", b"new"),
        "folder in the share": lambda: tv.mkdir("Rules", "n"),
        "overwrite in Rest": lambda: tv.write("Rules", "Rest/a.txt", b"new"),
        "delete in Rest": lambda: tv.delete("Rules", "Rest/a.txt"),
        "move from Drop to Rest": lambda: tv.rename("Rules", "Drop/n.txt", "Rest/n.txt"),
        "move from Rest to Drop": lambda: tv.rename("Rules", "Rest/a.txt", "Drop/r.txt"),
        "replace in Rest": lambda: tv.rename("Rules", "Drop/n.txt", "Rest/a.txt", True),
        "rename Drop itself": lambda: tv.rename("Rules", "Drop", "Drop2"),
    }.items():
        check(f"tv {what}", tried(fn), DENIED)
    h = tv.open("Rules", "Drop/n.txt", S.READ | S.WRITE | S.DELETE)
    check("tv link from Drop to Rest", tried(tv.link_handle, h, "Rest/link.txt"), NO_LINKS)
    check("tv link over a file in Rest", tried(tv.link_handle, h, "Rest/a.txt", True), NO_LINKS)
    tv.close(h)
    check("Rest is as before", srv(f"ls {DATA}/Rules/Rest; cat {DATA}/Rules/Rest/a.txt"), "a.txt\nold a.txt\n")
    check("nothing from Rest in the bin", srv(f"ls '{DATA}/Rules/{BIN}/Rest' 2> /dev/null", check=False), "")
    # A share in which nobody may change anything, and nothing below says otherwise
    make("Look/a", "a.txt")
    for p, me in c.items():
        for what, fn in {"write": lambda: me.write("Look", "a/a.txt", b"n"), "new": lambda: me.write("Look", "n", b"n"),
                         "delete": lambda: me.delete("Look", "a/a.txt"), "mkdir": lambda: me.mkdir("Look", "a/n"),
                         "rename": lambda: me.rename("Look", "a/a.txt", "a/b.txt")}.items():
            check(f"{p} {what} in a share that is only to look at", tried(fn), DENIED)
        h = me.open("Look", "a/a.txt", MAX)
        check(f"{p} maximum handle there", tried(me.pwrite, h, b"X"), DENIED)
        check(f"{p} times there", tried(me.info, h, 4, basic()), DENIED)
        check(f"{p} link there", tried(me.link_handle, h, "a/l.txt"), DENIED | NO_LINKS)
        me.close(h)
    check("Look is as before", srv(f"cd {DATA}/Look && find . && cat a/a.txt"), ".\n./a\n./a/a.txt\nold a.txt\n")


NO_LINKS = {"0xc00000bb"}  # NOT_SUPPORTED


def t_links():
    """A second name would stay open when the folder is closed later. So there are none in these shares, for nobody"""
    c = people()
    make("Rules/R", "a.txt")
    make("Rules/Out", "o.txt")
    rule("Rules/R", anna="write", marc="read")
    before = snapshot("Rules")
    for p, name, access in (("marc", "R/a.txt", S.READ), ("marc", "Out/o.txt", MAX), ("anna", "R/a.txt", MAX), ("anna", "Out/o.txt", MAX)):
        h = c[p].open("Rules", name, access)
        for replace in (False, True):
            for to in ("Out/mine.txt", "Out/o.txt", "R/n.txt", "R/a.txt", "R", name, f"{BIN}/x"):
                check(f"{p} links {name} to {to}, replace {replace}", tried(c[p].link_handle, h, to, replace), NO_LINKS | (DENIED if access != MAX else set()))
        c[p].close(h)
    check("nothing has changed", snapshot("Rules") == before, True)


def t_server_copy():
    """FSCTL copychunk and clone, and keys of somebody else's file"""
    c = people()
    make("Rules/R", "a.txt")
    make("Rules/Out", "o.txt", "p.txt")
    rule("Rules/R", anna="write", marc="read")
    a, m, tv = c["anna"], c["marc"], c["tv"]
    src = m.open("Rules", "R/a.txt", S.READ)
    dst = m.open("Rules", "Out/o.txt", S.READ | S.WRITE)
    check("marc copies out, he may read", tried(copychunk, m, src, dst), 1)
    rmax, omax = m.open("Rules", "R/a.txt", MAX), m.open("Rules", "Out/p.txt", S.READ)
    check("marc copies in", tried(copychunk, m, omax, rmax), DENIED)
    dup = lambda s: s[1] + struct.pack("<QQQ", 0, 0, 4)  # noqa: E731
    check("marc clones in", tried(lambda: fsctl(m, rmax, DUP, dup(omax))), DENIED)
    # anna's key, used by tv in his own session
    key = ioctl(a, a.open("Rules", "R/a.txt", S.READ), RESUME, out=32)[:24]
    ids = struct.unpack("<QQQ", key)
    make("Rules/Tv", "t.txt")
    rule("Rules/Tv", tv="write")
    for vol in range(0, 6):
        for per in {ids[1], *range(0, 6)}:
            t = tv.open("Rules", "Tv/t.txt", S.READ | S.WRITE)
            r = tried(copychunk, tv, None, t, key=struct.pack("<QQQ", vol, per, 0))
            tv.close(t)
            if r == 1:
                check(f"tv copies with a foreign key {vol} {per}", content("Rules/Tv/t.txt")[:4] != "old ", True)
    check("tv has got nothing", content("Rules/Tv/t.txt"), "old t.txt\n")


def t_names():
    """Other spellings of the same folder"""
    c = people()
    make("Rules/Private", "secret.txt", "in/er.txt")
    rule("Rules/Private", anna="write")
    for p in ("marc", "tv"):
        me = c[p]
        check(f"{p} sees the name", "Private" in names(me, "Rules", ""), True)
        for n in ("Private", "private", "PRIVATE", "Private/in", "PRIVAT~1", "PRIVATE~1", "Private.", "Private ", "Private/.",
                  "Out/../Private", "Recycle bin/../Private", "./Private", "/Private", "Private::$INDEX_ALLOCATION",
                  "Private:$I30:$INDEX_ALLOCATION", "Private/in/.."):
            check(f"{p} lists {n!r}", tried(names, me, "Rules", n),
                  GONE | {"INVALID_PARAMETER", "NOT_A_DIRECTORY", "PATH_NOT_FOUND", "0xc00000bb"})
        for n in ("Private/secret.txt", "private/SECRET.TXT", "Private/secret.txt::$DATA", "Private/secret.txt:x",
                  "Private/in/../secret.txt", "Out/../Private/secret.txt", "Private/SECRET~1.TXT", "Private/nothing"):
            for access in (S.READ, S.ATTRS, READ_CONTROL, MAX, S.DELETE, 0x100000):
                check(f"{p} opens {n!r} {access:x}", tried(me.open, "Rules", n, access),
                      GONE | {"INVALID_PARAMETER", "PATH_NOT_FOUND", "0xc00000bb", "PRIVILEGE_NOT_HELD"})
        # The folder itself: attributes may be seen, the list not, by no kind of handle
        for access in (S.ATTRS, READ_CONTROL | S.ATTRS, 0x100000 | S.ATTRS):
            try:
                h = me.open("Rules", "Private", access, S.OPEN, S.DIRECTORY)
            except SmbError:
                continue
            for cls in (12, 37, 2):
                try:
                    me.c.queryDirectory(*h, searchString="*", informationClass=cls)
                    got = "a list"
                except S.SessionError as e:
                    got = SmbError(e.get_error_code()).name
                check(f"{p} lists through a handle for attributes {access:x} {cls}", got, DENIED)
            for what, fn in {"rename": lambda: me.rename_handle(h, "Mine"), "delete": lambda: me.mark(h),
                             "rights": lambda: secinfo(me, h, sd()), "times": lambda: me.info(h, 4, basic(0x10))}.items():
                check(f"{p} {what} through it", tried(fn), DENIED)
            me.close(h)
        # By number instead of by name
        ino = int(srv(f"stat -c %i {DATA}/Rules/Private/secret.txt"))
        raw = struct.pack("<Q", ino).decode("utf-16le", errors="surrogatepass")
        try:
            r = tried(me.open, "Rules", raw, S.READ, S.OPEN, 0x2000)
        except UnicodeError:
            r = "ACCESS_DENIED"
        check(f"{p} opens by file id", r, {"0xc00000bb", "INVALID_PARAMETER"})
        # Change notify
        h = me.open("Rules", "", S.READ, S.OPEN, S.DIRECTORY)
        pk = me.c.SMB_PACKET()
        pk["Command"], pk["TreeID"] = 0xF, h[0]
        pk["Data"] = struct.pack("<HHI", 32, 1, 4096) + h[1] + struct.pack("<II", 0xFFF, 0)
        ans = me.c.recvSMB(me.c.sendSMB(pk))
        check(f"{p} change notify", hex(ans["Status"]), {"0xc0000002"})
        me.close(h)


def t_no_self_service():
    """Security tab, owner, rename or delete the folder with the rules"""
    c = people()
    make("Rules/R", "a.txt", "sub/b.txt")
    rule("Rules/R", anna="write", marc="read")
    before = state("Rules/R")
    for p, me in c.items():
        for access in (WRITE_DAC, WRITE_OWNER, WRITE_DAC | WRITE_OWNER | READ_CONTROL, MAX, 0x10000000, S.ATTRS):
            try:
                h = me.open("Rules", "R", access, S.OPEN, S.DIRECTORY)
            except SmbError:
                continue
            for blob in (sd(), sd(owner=990), sd(owner=GID[p])):
                tried(secinfo, me, h, blob)
            me.close(h)
        check(f"{p} did not change the rules", state("Rules/R"), before)
    for p in ("marc", "tv"):
        me = c[p]
        check(f"{p} renames the folder", tried(me.rename, "Rules", "R", "R2"), DENIED)
        check(f"{p} moves the folder", tried(me.rename, "Rules", "R", "Out/R"), DENIED | {"PATH_NOT_FOUND"})
        check(f"{p} deletes the folder", tried(me.delete, "Rules", "R", False, S.DIRECTORY), DENIED)
        check(f"{p} deletes the folder on close", tried(me.delete, "Rules", "R", True, S.DIRECTORY), DENIED | {"NOT_EMPTY"})
    make("Rules/Empty")
    rule("Rules/Empty", anna="write", marc="read")
    for p in ("marc", "tv"):
        check(f"{p} deletes an empty one", tried(c[p].delete, "Rules", "Empty", False, S.DIRECTORY), DENIED)
        check(f"{p} deletes an empty one on close", tried(c[p].delete, "Rules", "Empty", True, S.DIRECTORY), DENIED)
        check(f"{p} puts a folder in its place", tried(c[p].rename, "Rules", "Out", "Empty", True), GONE | {"COLLISION"})
    check("it is still there", state("Rules/Empty"), before)
    # Files without rules of their own: nobody changes their rights either, or a file could be closed to everybody
    was = state("Rules/R/a.txt")
    h = c["anna"].open("Rules", "R/a.txt", S.READ | WRITE_DAC)
    check("anna sets rights of a file", tried(secinfo, c["anna"], h, sd(everyone=0)), {"ok", "ACCESS_DENIED"})
    c["anna"].close(h)
    check("they are as before", state("Rules/R/a.txt"), was)


def t_moves():
    """What is moved has the rules of its new place at once, whoever made it"""
    c = people()
    make("Rules/Private", "p.txt")
    make("Rules/Photos", "f.txt")
    make("Rules/Open", "o.txt")
    rule("Rules/Private", anna="write")
    rule("Rules/Photos", anna="write", marc="read")
    a, m = c["anna"], c["marc"]
    m.mkdir("Rules", "Open/trip")
    m.write("Rules", "Open/trip/marcs.txt", b"by marc")
    m.write("Rules", "Open/marcs.txt", b"by marc")
    a.rename("Rules", "Open/trip", "Private/trip")
    a.rename("Rules", "Open/marcs.txt", "Photos/marcs.txt")
    check("marc opens his file that is private now", tried(m.read, "Rules", "Private/trip/marcs.txt"), DENIED)
    check("marc reads his file in Photos", tried(m.read, "Rules", "Photos/marcs.txt"), b"by marc")
    check("marc writes his file in Photos", tried(m.write, "Rules", "Photos/marcs.txt", b"x"), DENIED)
    check("anna writes it", tried(a.write, "Rules", "Photos/marcs.txt", b"x"), "ok")
    a.rename("Rules", "Private/trip", "Open/back")
    check("moved out again, marc writes", tried(m.write, "Rules", "Open/back/marcs.txt", b"y"), "ok")
    # A folder with rules that is moved keeps them
    a.rename("Rules", "Private", "Open/Private")
    check("marc and the moved folder", tried(names, m, "Rules", "Open/Private"), DENIED)
    check("marc moves the folder above it", tried(m.rename, "Rules", "Open", "Open2"), "ok")
    check("still private", tried(m.read, "Rules", "Open2/Private/p.txt"), DENIED)
    check("anna still can", tried(a.read, "Rules", "Open2/Private/p.txt"), b"old p.txt\n")
    # Rules inside rules
    make("Rules/Outer", "Inner/i.txt", "Inner/deep/d.txt", "u.txt")
    rule("Rules/Outer/Inner", marc="write", anna="read")
    rule("Rules/Outer", marc="read", anna="write")
    check("marc writes inside", tried(m.write, "Rules", "Outer/Inner/deep/d.txt", b"m"), "ok")
    check("marc not outside", tried(m.write, "Rules", "Outer/u.txt", b"m"), DENIED)
    check("anna the other way round", tried(a.write, "Rules", "Outer/Inner/i.txt", b"m"), DENIED)
    rule("Rules/Outer", anna="write")
    check("closed above is closed below", tried(m.read, "Rules", "Outer/Inner/i.txt"), DENIED)


NO_NAME = {"NOT_FOUND", "PATH_NOT_FOUND", "NAME_INVALID"}


def t_bin():
    """Deleted files of a private folder stay private"""
    c = people()
    srv(f"rm -rf '{DATA}/Rules/{BIN}'; install -d -o 990 -g 990 -m 0770 '{DATA}/Rules/{BIN}'; setfattr -n trusted.feather-hidden -v 1 '{DATA}/Rules/{BIN}'")
    make("Rules/Private", "p.txt", "in/i.txt", "r.txt", "r2.txt")
    rule("Rules/Private", anna="write", marc="read")
    a, m, tv = c["anna"], c["marc"], c["tv"]
    a.delete("Rules", "Private/p.txt")
    a.delete("Rules", "Private/in/i.txt", True)
    a.rename("Rules", "Private/r.txt", "Private/r2.txt", True)
    check("in the bin", srv(f"cd '{DATA}/Rules/{BIN}' && find . -type f | sort"),
          "./Private/in/i.txt\n./Private/p.txt\n./Private/r2.txt\n")
    check("same rules there", state(f"Rules/{BIN}/Private"), state("Rules/Private"))
    for who, me in c.items():
        for n in (f"{BIN}/Private", f"{BIN}/Private/p.txt", f"{BIN}/Private/in/i.txt", BIN):
            check(f"{who} does not see {n}", tried(me.open, "Rules", n, S.READ), NO_NAME)
            check(f"{who} does not take out {n}", tried(me.rename, "Rules", n, "mine"), NO_NAME)
    # What the page does when it puts them back
    srv(f"cd {DATA}/Rules && mv '{BIN}/Private/p.txt' Private/p.txt")
    check("marc may read it again", tried(m.read, "Rules", "Private/p.txt"), b"old p.txt\n")
    check("tv may not", tried(tv.read, "Rules", "Private/p.txt"), DENIED)



def t_live():
    """New rules, and handles that were open before"""
    c = people()
    make("Rules/Live", "a.txt", "b.txt", "sub/c.txt")
    m = c["marc"]
    h = m.open("Rules", "Live/a.txt", S.READ | S.WRITE)
    r = m.open("Rules", "Live/b.txt", S.READ)
    d = m.open("Rules", "Live/sub", S.READ, S.OPEN, S.DIRECTORY)
    check("before: write", tried(m.pwrite, h, b"1"), "ok")
    rule("Rules/Live", anna="write", marc="read")
    check("a new open notices at once", tried(m.open, "Rules", "Live/a.txt", S.WRITE), DENIED)
    time.sleep(2.5)
    check("write through the old handle", tried(m.pwrite, h, b"2"), GONE)
    check("read through the old handle for reading", tried(lambda: m.pread(r)[:3]), b"old")
    rule("Rules/Live", anna="write")
    check("open at once", tried(m.open, "Rules", "Live/b.txt", S.READ), DENIED)
    time.sleep(2.5)
    check("read through the old handle", tried(m.pread, r), GONE)

    def ls():
        try:
            m.c.queryDirectory(*d, searchString="*", informationClass=12)
            return "a list"
        except S.SessionError as e:
            return SmbError(e.get_error_code()).name
    check("list through the old handle", ls(), GONE)
    for x in (h, r, d):
        check("the server has closed it already", tried(m.close, x), {"FILE_CLOSED"})
    unrule("Rules/Live")
    check("rules gone: marc writes again", tried(m.write, "Rules", "Live/a.txt", b"new"), "ok")
    # Somebody moves an open file to a private place
    make("Rules/Private", "p.txt")
    rule("Rules/Private", anna="write")
    r = m.open("Rules", "Live/b.txt", S.READ)
    c["anna"].rename("Rules", "Live/b.txt", "Private/b.txt")
    time.sleep(2.5)
    check("a file that was moved to a private folder while it was open", tried(m.pread, r), GONE)


def t_accounts():
    """Somebody is removed, and somebody else gets the same name"""
    make("Rules/Marcs", "m.txt")
    rule("Rules/Marcs", marc="write")
    check("marc", tried(Client("marc").read, "Rules", "Marcs/m.txt"), b"old m.txt\n")
    was = srv("grep ^p-marc: /etc/group").strip()
    try:
        srv("sed -i 's/^p-marc:.*/p-marc:x:1987654321:marc/' /etc/group; ksmbd.control --reload; sleep 1")
        check("the new marc", tried(Client("marc").read, "Rules", "Marcs/m.txt"), DENIED)
        check("the new marc and the rest", tried(lambda: "Marcs" in names(Client("marc"), "Rules", "")), True)
        srv("sed -i '/^p-marc:/d' /etc/group; ksmbd.control --reload; sleep 1")
        check("marc without a number", tried(Client("marc").read, "Rules", "Marcs/m.txt"), DENIED)
    finally:
        srv(f"sed -i '/^p-marc:/d' /etc/group; echo '{was}' >> /etc/group; ksmbd.control --reload; sleep 1")
    check("marc again", tried(Client("marc").read, "Rules", "Marcs/m.txt"), b"old m.txt\n")


def t_many():
    """All 32 people in one rule"""
    make("Rules/Many", "a.txt")
    acl = "".join(f"g:{1800000000 + i}:rwx," for i in range(31))
    p = f"{DATA}/Rules/Many"
    srv(f"setfacl --set u::rwx,g::---,{acl}g:{GID['marc']}:r-x,g:{OWNER}:rwx,m::rwx,o::--- {p} && chown 0:0 {p}")
    check("marc reads", tried(Client("marc").read, "Rules", "Many/a.txt"), b"old a.txt\n")
    check("anna does not", tried(Client("anna").read, "Rules", "Many/a.txt"), DENIED)


def t_helper():
    """The page's helper runs as feather-files with the group feather-owner"""
    make("Rules/Private", "p.txt")
    rule("Rules/Private", anna="write")
    run = "setpriv --reuid 990 --regid 990 --groups "
    f = f"{DATA}/Rules/Private"
    check("with the group", srv(f"{run}{OWNER} cat {f}/p.txt && {run}{OWNER} sh -c 'echo x > {f}/n && rm {f}/n'"), "old p.txt\n")
    check("without", "denied" in srv(f"{run}990 cat {f}/p.txt", check=False), True)
    check("it cannot change the rules", "not permitted" in srv(f"{run}{OWNER} setfacl -m o::rwx {f}", check=False), True)


def t_links_without_access():
    """A second name for a file in a closed folder, made by somebody who is shut out"""
    c = people()
    make("Rules/Closed", "a.txt")
    make("Rules/Out", "o.txt")
    m = c["marc"]
    old = m.open("Rules", "Closed/a.txt", S.READ | S.WRITE | S.DELETE)
    rule("Rules/Closed", anna="write")
    # At once, without waiting for the check that comes once per second
    for replace in (False, True):
        check(f"with a handle from before, replace {replace}", tried(m.link_handle, old, "Out/mine.txt", replace), GONE | NO_LINKS)
        check(f"over an own file, replace {replace}", tried(m.link_handle, old, "Out/o.txt", replace), GONE | NO_LINKS)
    check("move it out with that handle", tried(m.rename_handle, old, "Out/mine.txt"), GONE)
    tried(m.close, old)
    mine = m.open("Rules", "Out/o.txt", S.READ | S.WRITE | S.DELETE)
    for replace in (False, True):
        for n in ("Closed/n.txt", "Closed/a.txt", "Out/../Closed/n.txt"):
            check(f"own file into the closed folder as {n}, replace {replace}", tried(m.link_handle, mine, n, replace), NO_LINKS)
            check(f"rename to {n}, replace {replace}", tried(m.rename_handle, mine, n, replace),
                  GONE | {"INVALID_PARAMETER", "PATH_NOT_FOUND"})
    m.close(mine)
    ino = int(srv(f"stat -c %i {DATA}/Rules/Closed/a.txt"))
    for size in (8, 16):
        raw = struct.pack("<Q", ino).ljust(size, b"\0")
        try:
            r = tried(m.open, "Rules", raw.decode("utf-16le"), S.READ, S.OPEN, 0x2000)
        except UnicodeError:
            continue
        check(f"by file id of {size} bytes", r, GONE | {"0xc00000bb", "INVALID_PARAMETER"})
    check("one name each", srv(f"stat -c '%h %n' {DATA}/Rules/Closed/* {DATA}/Rules/Out/*"),
          f"1 {DATA}/Rules/Closed/a.txt\n1 {DATA}/Rules/Out/o.txt\n")
    check("as before", content("Rules/Closed/a.txt"), "old a.txt\n")


def t_other_shares():
    """The same folder in a second share, and a share that lies inside a folder with rules"""
    c = people()
    make("Rules/Closed", "a.txt", "in/i.txt")
    make("Rules/Open", "o.txt")
    rule("Rules/Closed", anna="write", tv="read")
    a, m, tv = c["anna"], c["marc"], c["tv"]
    for share, d in (("Twice", "Closed/"), ("Rules", "Closed/")):
        check(f"marc {share}", tried(m.read, share, d + "a.txt"), DENIED)
        check(f"marc lists {share}", tried(names, m, share, "Closed"), DENIED)
        check(f"tv reads {share}", tried(tv.read, share, d + "a.txt"), b"old a.txt\n")
        check(f"tv writes {share}", tried(tv.write, share, d + "a.txt", b"x"), DENIED)
    # Inner is Rules/Closed/in. By itself, that share lets marc and tv change everything
    for p, me, r, w in (("marc", m, False, False), ("tv", tv, True, False), ("anna", a, True, True)):
        check(f"{p} lists Inner", tried(lambda: "i.txt" in names(me, "Inner", "")), True if r else DENIED | {"BAD_SHARE"})
        check(f"{p} reads Inner", tried(me.read, "Inner", "i.txt"), b"old in/i.txt\n" if r else DENIED | {"BAD_SHARE"})
        check(f"{p} new in Inner", tried(me.write, "Inner", p, b"x"), "ok" if w else DENIED | {"BAD_SHARE"})
        check(f"{p} new folder in Inner", tried(me.mkdir, "Inner", p + "d"), "ok" if w else DENIED | {"BAD_SHARE"})
        h = tried(me.open, "Inner", "i.txt", MAX)
        if r:
            h = me.open("Inner", "i.txt", MAX)
            check(f"{p} maximum in Inner", tried(me.pwrite, h, b"x"), "ok" if w else DENIED | {"BAD_SHARE"})
            me.close(h)
        else:
            check(f"{p} maximum in Inner", h, DENIED | {"BAD_SHARE"})
    # A key from one share, used in another
    old = m.open("Twice", "Open/o.txt", S.READ)
    dst = m.open("Rules", "to.txt", S.READ | S.WRITE, S.OVERWRITE_IF)
    check("copy between the shares", tried(copychunk, m, old, dst), 1)
    key = ioctl(m, old, RESUME, out=32)[:24]
    rule("Rules/Open", anna="write")
    time.sleep(1.5)
    check("copy after the folder was closed", tried(copychunk, m, None, dst, key=key), GONE)


def t_share_and_rule():
    """Less or more in the share than in the folder"""
    c = people()
    make("Quiet/For marc", "a.txt")
    rule("Quiet/For marc", marc="write", anna="read")
    check("marc is not in the share", tried(c["marc"].read, "Quiet", "For marc/a.txt"), DENIED | {"BAD_SHARE", "0xc0000022"})
    check("anna less than in the share", tried(c["anna"].write, "Quiet", "For marc/a.txt", b"x"), DENIED)
    check("anna reads", tried(c["anna"].read, "Quiet", "For marc/a.txt"), b"old a.txt\n")
    make("Look/Inbox", "a.txt", "deep/b.txt")
    rule("Look/Inbox", marc="write")
    m = c["marc"]
    check("marc more than in the share", tried(m.write, "Look", "Inbox/deep/n.txt", b"x"), "ok")
    check("not next to it", tried(m.write, "Look", "n.txt", b"x"), DENIED)
    check("not out of it", tried(m.rename, "Look", "Inbox/a.txt", "a.txt"), DENIED)
    check("the others are shut out", tried(c["tv"].read, "Look", "Inbox/a.txt"), DENIED)


def t_rename_over():
    """Something is put in the place of a file or folder with rules, and folders move while a copy runs"""
    c = people()
    a, m = c["anna"], c["marc"]
    make("Rules/R", "a.txt")
    make("Rules/Empty")
    make("Rules/New", "n.txt")
    make("Rules/NewEmpty")
    rule("Rules/R", anna="write", marc="read")
    rule("Rules/Empty", anna="write")
    check("marc's file over one he may only open", tried(m.rename, "Rules", "New/n.txt", "R/a.txt", True), DENIED)
    check("marc's folder over a closed one", tried(m.rename, "Rules", "New", "Empty", True), GONE | {"COLLISION"})
    check("marc's empty folder over a closed one", tried(m.rename, "Rules", "NewEmpty", "Empty", True), GONE | {"COLLISION"})
    check("marc's file over a closed folder", tried(m.rename, "Rules", "New/n.txt", "Empty", True), GONE | {"COLLISION", "IS_DIRECTORY"})
    check("the rules are still there", state("Rules/Empty").split("\n")[0], "0:0 770")
    check("a.txt is as before", content("Rules/R/a.txt"), "old a.txt\n")
    # A copy into Up/Box while somebody renames what is above it
    make("Rules/Up/Box")
    rule("Rules/Up/Box", anna="write")
    h = a.open("Rules", "Up/Box/big.bin", S.READ | S.WRITE, S.OVERWRITE_IF)
    for i in range(20):
        a.pwrite(h, b"x" * 65536)
        r = tried(m.rename, "Rules", "Up", f"Up{i}")
        if r == "ok":
            m.rename("Rules", f"Up{i}", "Up")
    a.close(h)
    check("still closed", tried(m.read, "Rules", "Up/Box/big.bin"), DENIED)
    check("anna has her file", tried(lambda: len(a.read("Rules", "Up/Box/big.bin"))), 65536)
    # Into a closed folder that is moved away meanwhile, by somebody who may
    make("Rules/Up2/Box", "s.txt")
    rule("Rules/Up2/Box", anna="write")
    check("marc moves the folder above", tried(m.rename, "Rules", "Up2", "New/Up3"), "ok")
    check("closed there, too", tried(m.read, "Rules", "New/Up3/Box/s.txt"), DENIED)


def t_only_open():
    """"Can open": all the other ways to change something, with handles for reading"""
    c = people()
    make("Rules/R", "a.txt", "s.txt")
    make("Rules/Out", "o.txt")
    a, m = c["anna"], c["marc"]
    a.write("Twice", "R/s.txt:note", b"stream")
    srv(f"setfattr -n user.mine -v old {DATA}/Rules/R/a.txt")
    rule("Rules/R", anna="write", marc="read")
    before = srv(f"cd {DATA}/Rules/R && stat -c '%n %s %a %u %Y %b' * && getfattr -d -m . * 2> /dev/null; cat a.txt")
    for disposition in (S.SUPERSEDE, S.OVERWRITE, S.OVERWRITE_IF, S.CREATE, S.OPEN_IF):
        for access in (S.READ, S.ATTRS, READ_CONTROL, MAX):
            r = tried(lambda: m.close(m.open("Rules", "R/a.txt", access, disposition)))
            check(f"open {disposition} {access:x}", r, "ok" if disposition == S.OPEN_IF else GONE | {"COLLISION"})
    for access in (S.READ | S.DELETE, MAX, S.READ):
        check(f"delete on close {access:x}", tried(lambda: m.close(m.open("Rules", "R/a.txt", access, S.OPEN, 0x1000))),
              DENIED | {"INVALID_PARAMETER"})
    ea = struct.pack("<IBBH", 0, 0, 4, 3) + b"mine\0new"
    for access in (S.READ, MAX, S.ATTRS):
        h = m.open("Rules", "R/a.txt", access)
        for what, fn in {
            "times": lambda: m.info(h, 4, basic()), "attributes": lambda: m.info(h, 4, basic(0x3)),
            "size": lambda: m.info(h, 20, eof(1)), "allocation": lambda: m.info(h, 19, eof(0)),
            "EA": lambda: m.info(h, 15, ea), "delete": lambda: m.mark(h), "delete, new way": lambda: m.info(h, 64, eof(1)[:4]),
            "rename": lambda: m.rename_handle(h, "R/b.txt"), "move out": lambda: m.rename_handle(h, "Out/b.txt"),
            "write": lambda: m.pwrite(h, b"x"), "rights": lambda: secinfo(m, h, sd(everyone=0)),
            "sparse": lambda: fsctl(m, h, SPARSE, b"\1"), "zero": lambda: fsctl(m, h, ZERO, struct.pack("<QQ", 0, 3)),
            "trim": lambda: fsctl(m, h, 0x98208, struct.pack("<IIQQ", 0, 1, 0, 4096)),
            "compression": lambda: fsctl(m, h, 0x9C040, b"\1\0"),
            "encryption": lambda: fsctl(m, h, 0x900D7, struct.pack("<II", 1, 0)),
            "reparse point": lambda: fsctl(m, h, 0x900A4, struct.pack("<IHH", 0xA000000C, 0, 0)),
            "object id": lambda: fsctl(m, h, 0x90098, bytes(64)),
            "integrity": lambda: fsctl(m, h, 0x9C280, bytes(8)),
        }.items():
            check(f"{what} with {access:x}", tried(fn), GONE | {"INVALID_PARAMETER", "0xc00000bb", "0xc0000003", "0xc0000010"})
        src = m.open("Rules", "Out/o.txt", S.READ)
        check(f"copychunk with {access:x}", tried(copychunk, m, src, h), GONE | {0})
        m.close(src)
        m.close(h)
    # Streams, in the share that has them
    check("reads a stream", tried(m.read, "Twice", "R/s.txt:note"), b"stream")
    for what, fn in {"new stream": lambda: m.write("Twice", "R/s.txt:n2", b"x"), "changes a stream": lambda: m.write("Twice", "R/s.txt:note", b"x"),
                     "deletes a stream": lambda: m.delete("Twice", "R/s.txt:note"),
                     "new stream with a handle for reading": lambda: m.close(m.open("Twice", "R/s.txt:n3", S.READ, S.OPEN_IF)),
                     "empties a stream": lambda: m.close(m.open("Twice", "R/s.txt:note", S.READ, S.OVERWRITE)),
                     "stream of the folder": lambda: m.write("Twice", "R:n4", b"x")}.items():
        check(what, tried(fn), GONE | {"INVALID_PARAMETER", "IS_DIRECTORY"})
    check("nothing has changed", srv(f"cd {DATA}/Rules/R && stat -c '%n %s %a %u %Y %b' * && getfattr -d -m . * 2> /dev/null; cat a.txt"), before)
    # A lock is not a change. On Windows, too, who may open a file can lock it
    h = m.open("Rules", "R/a.txt", S.READ)
    print("    note: may somebody who can only open a file lock it:", tried(lock, m, h, 0, 4, 2 | 16))
    w = a.open("Rules", "R/a.txt", S.READ | S.WRITE)
    print("    note: what the others get then:", tried(a.pwrite, w, b"x"))
    m.close(h)
    time.sleep(1)  # the kernel closes files of its own a moment later
    check("gone with the handle", tried(a.pwrite, w, b"x"), "ok")
    a.close(w)


def lock(c, h, offset, length, flags):
    p = c.c.SMB_PACKET()
    p["Command"], p["TreeID"] = 0xA, h[0]
    p["Data"] = struct.pack("<HHI", 48, 1, 0) + h[1] + struct.pack("<QQII", offset, length, flags, 0)
    ans = c.c.recvSMB(c.c.sendSMB(p))
    if ans["Status"]:
        raise SmbError(ans["Status"])


def t_sessions():
    """Two sessions of the same person when the rules change, and a new one after a break"""
    make("Rules/S", "a.txt")
    one, two = Client("marc"), Client("marc")
    h1, h2 = one.open("Rules", "S/a.txt", S.READ), two.open("Rules", "S/a.txt", S.READ | S.WRITE)
    rule("Rules/S", anna="write")
    for n, me in (("one", one), ("two", two)):
        check(f"session {n} opens", tried(me.read, "Rules", "S/a.txt"), DENIED)
    time.sleep(1.5)
    check("old handle in session one", tried(one.pread, h1), GONE)
    check("old handle in session two", tried(two.pwrite, h2, b"x"), GONE)
    one.c.get_socket().close()
    three = Client("marc")
    check("connected again", tried(three.read, "Rules", "S/a.txt"), DENIED)
    check("an old handle in a new session", tried(three.pread, (three.tree("Rules"), h1[1])), GONE | {"INVALID_PARAMETER"})
    rule("Rules/S", anna="write", marc="read")
    check("allowed again, without signing in", tried(two.read, "Rules", "S/a.txt"), b"old a.txt\n")


# Everything that a client can send to change something. Codes from MS-FSCC and MS-SMB2
FSCTLS = [
    0x90000, 0x90004, 0x90008, 0x9000C, 0x90018, 0x9001C, 0x90020, 0x90028, 0x9002C, 0x90058, 0x9005C, 0x90060, 0x90064, 0x90068,
    0x9006F, 0x90073, 0x90074, 0x90078, 0x90083, 0x90087, 0x9008B, 0x90098, 0x9009C, 0x900A0, 0x900A4, 0x900A8, 0x900AC, 0x900BB,
    0x900BC, 0x900C0, 0x900C4, 0x900D7, 0x900DF, 0x900E3, 0x900EB, 0x900EF, 0x900F0, 0x98098, 0x980A0, 0x980A4, 0x980C8, 0x980D0,
    0x98134, 0x98208, 0x9823C, 0x98344, 0x98348, 0x9C040, 0x9C108, 0x9C280, 0x9C2B0, 0x903BC, 0x940CF, 0x9403C, 0x94064, 0x9027C,
    0x60194, 0x601B0, 0x110018, 0x11001C, 0x11400C, 0x11C017, 0x1401D4, 0x1401FC, 0x140204, 0x1440F2, 0x1480F2, 0x144064, 0x1441BB, 0x140078]


def context(tag, data):
    head = struct.pack("<IHHHHI", 0, 16, 4, 0, 24, len(data)) + tag + bytes(4) + data
    return head + bytes(-len(head) % 8)


def create(c, share, name, access, disposition, options, ctx=b"", attributes=0):
    """An open with contexts of our own, which the library does not offer"""
    req = smb3.SMB2Create()
    path = name.replace("/", "\\").encode("utf-16le")
    pad = -len(path) % 8
    req["RequestedOplockLevel"] = 0
    req["DesiredAccess"], req["ShareAccess"], req["CreateOptions"] = access, S.SHARE_ALL, options
    req["CreateDisposition"], req["ImpersonationLevel"], req["FileAttributes"] = disposition, 2, attributes
    req["NameLength"], req["NameOffset"] = len(path), 120
    req["CreateContextsOffset"], req["CreateContextsLength"] = 120 + len(path) + pad if ctx else 0, len(ctx)
    req["Buffer"] = (path + bytes(pad) + ctx) or b"\0"
    tree = c.tree(share)
    p = c.c.SMB_PACKET()
    p["Command"], p["TreeID"], p["Data"] = smb3.SMB2_CREATE, tree, req
    ans = c.c.recvSMB(c.c.sendSMB(p))
    if ans["Status"]:
        raise SmbError(ans["Status"])
    return tree, smb3.SMB2Create_Response(ans["Data"])["FileID"].getData()


def send(c, h, command, data):
    p = c.c.SMB_PACKET()
    p["Command"], p["TreeID"], p["Data"] = command, h[0], data
    ans = c.c.recvSMB(c.c.sendSMB(p))
    if ans["Status"]:
        raise SmbError(ans["Status"])


def drop(c, h):
    """Close, without the library's own list of open files, which knows each name only once"""
    send(c, h, 6, struct.pack("<HHI", 24, 0, 0) + h[1])


def set_info(c, h, kind, cls, blob, more=0):
    send(c, h, 0x11, struct.pack("<HBBIHHI", 33, kind, cls, len(blob), 96, 0, more) + h[1] + (blob or b"\0"))


def snapshot(path):
    """All that must stay: names, owners, rights, times of change, attributes, content"""
    p = q(f"{DATA}/{path}")
    return srv(f"cd {p} && find . -printf '%p %y %s %m %U:%G %T@ %C@ %i %n\\n' | sort; find . -print0 | sort -z | xargs -0 getfattr -h -d -m . -e hex 2> /dev/null; "
               "find . -type f -print0 | sort -z | xargs -0 sha256sum")


def every_way(c, share, streams, d, out):
    """c tries everything on the folder d. out: a name outside of it. Returns how many requests, and which writes worked"""
    d += "/" if d else ""
    n, worked, handles = 0, [], []
    accesses = (S.READ, S.WRITE, S.DELETE, S.ATTRS, WRITE_ATTR, WRITE_EA, WRITE_DAC, WRITE_OWNER, MAX, 0x10000000, 0x20000000, 0x40000000,
                0x80000000, 0x100000, 0x1000000 | S.READ, 0x2, 0x4, 0x40, S.READ | S.WRITE | S.DELETE)
    objects = [(share, f"{d}a.txt"), (share, d.rstrip("/")), (share, f"{d}d"), (share, f"{d}e/f.txt"), (share, f"{d}zz-new"), (share, f"{d}e/zz-new"),
               (streams, f"{d}a.txt:new"), (streams, f"{d}s.txt:note"), (streams, f"{d}zz-new:new")]
    for where, name in objects:
        for access in accesses:
            for disposition in range(6):
                for options in (0, S.DIRECTORY, S.NOT_DIRECTORY, S.DELETE_ON_CLOSE, S.DIRECTORY | S.DELETE_ON_CLOSE):
                    n += 1
                    try:
                        h = c.open(where, name, access, disposition, options)
                    except SmbError:
                        continue
                    if disposition not in (S.OPEN, S.OPEN_IF) or options & S.DELETE_ON_CLOSE or name.endswith("new"):
                        worked.append(f"open {name} {access:x} {disposition} {options:x}")
                    if tried(c.pwrite, h, b"X") == "ok":
                        worked.append(f"write {name} {access:x}")
                    tried(drop, c, h)
    ea = struct.pack("<IBBH", 0, 0, 4, 3) + b"mine\0new"
    for access in (S.READ, S.ATTRS, MAX, S.WRITE):
        for disposition in range(6):
            for ctx in (context(b"AlSi", struct.pack("<Q", 1 << 20)), context(b"ExtA", ea), context(b"SecD", sd(everyone=0)),
                        context(b"MxAc", b"")):
                for name in ("a.txt", "zz-new"):
                    n += 1
                    r = tried(lambda: drop(c, create(c, share, d + name, access, disposition, 0, ctx, 0x3)))
                    if r == "ok" and (name == "zz-new" or disposition not in (S.OPEN, S.OPEN_IF)):
                        worked.append(f"create with context {name} {access:x} {disposition}")
    new = lambda name, replace=0: struct.pack("<B7xQI", replace, 0, 2 * len(name)) + name.replace("/", "\\").encode("utf-16le")  # noqa: E731
    blobs = [basic(0x3), basic(0x10), eof(0), eof(1), eof(1 << 20), b"\1", b"\1\0\0\0", ea, bytes(64), b"\xff" * 64, new(f"{d}r"), new(f"{d}s.txt", 1),
             new(out), new(out, 1), new(f"{d}d/r"), new(":r")]
    known = {4, 10, 11, 13, 15, 19, 20, 39, 40, 64, 65, 66, 67, 68, 71, 72, 74}
    harmless = {14, 16}  # position and mode belong to the handle
    for where, name in objects[:4] + [(streams, f"{d}s.txt:note")]:
        for access in (S.READ, S.ATTRS, MAX):
            try:
                handles.append((name, c.open(where, name, access)))
            except SmbError:
                pass
    for name, h in handles:
        for cls in range(1, 81):
            for blob in blobs if cls in known else (bytes(64), b"\xff" * 64, eof(1)):
                n += 1
                if tried(set_info, c, h, 1, cls, blob) == "ok" and cls not in harmless:
                    worked.append(f"set info {cls} {name}")
        for kind, classes in ((2, range(1, 13)), (3, (0,)), (4, (0,))):
            for cls in classes:
                for blob in (sd(everyone=0), sd(owner=990)):
                    for more in (1, 4, 0xFF):
                        n += 1
                        if tried(set_info, c, h, kind, cls, blob, more) == "ok":
                            worked.append(f"set info type {kind} {cls} {name}")
        for code in FSCTLS:
            for blob in (b"", b"\1\0", struct.pack("<QQ", 0, 3), h[1] + struct.pack("<QQQ", 0, 0, 3)):
                n += 1
                tried(fsctl, c, h, code, blob)
        for data in (b"X", b"X" * 70000):
            n += 1
            if tried(c.pwrite, h, data) == "ok":
                worked.append(f"write {name}")
        for name2, src in handles:
            for code in (COPYCHUNK, COPYCHUNK_WRITE):
                n += 1
                if tried(copychunk, c, src, h, code=code) == 1:
                    worked.append(f"copychunk {name2} to {name}")
        tried(send, c, h, 7, struct.pack("<HHI", 24, 0, 0) + h[1])
    for _, h in handles:
        tried(drop, c, h)
    for replace in (False, True):
        for fn, args in ((c.rename, (share, f"{d}a.txt", f"{d}b")), (c.rename, (share, f"{d}a.txt", out)), (c.rename, (share, f"{d}d", f"{d}d2")),
                         (c.rename, (share, f"{d}a.txt", f"{d}s.txt", replace)), (c.delete, (share, f"{d}a.txt", replace)),
                         (c.delete, (share, f"{d}d", replace, S.DIRECTORY)), (c.mkdir, (share, f"{d}m")), (c.write, (share, f"{d}w", b"x"))):
            n += 1
            if tried(fn, *args) == "ok":
                worked.append(f"{fn.__name__} {args}")
    return n, worked


def t_every_way_to_write():
    """Whoever may only open a whole share, or a folder in it, sends everything there is. Nothing may change"""
    def fill(top, d, **who):
        make(f"{top}/{d}" if d else top, "a.txt", "s.txt", "e/f.txt", clean=bool(d))
        p = q(f"{DATA}/{top}/{d}")
        srv(f"cd {p} && mkdir -p d && chown 990:990 d && setfattr -n user.mine -v old a.txt && setfattr -n user.DosStream.note:\\$DATA -v x s.txt; "
            "find . -exec touch -h -d '2026-01-02 03:04:05' {} +")
        if who:
            rule(f"{top}/{d}", **who)
    ways = (
        ("a share that nobody may change, the shared folder itself", "marc", "Look", "LookTwice", "", {}),
        ("a folder in it", "anna", "Look", "LookTwice", "deep/er", {}),
        ("a share that others may change", "tv", "Rules", "Twice", "Seen", {}),
        ("the shared folder itself", "tv", "Rules", "Twice", "", {}),
        ("a folder with rules in a share that he may change", "marc", "Rules", "Twice", "Ruled", {"marc": "read"}),
        ("a folder with rules in a share that he may only open", "tv", "Look", "LookTwice", "Ruled", {"tv": "read"}))
    for _, _, share, _, d, rules in ways:
        fill(share, d, **rules)
    before = [snapshot(s) for s in ("Look", "Rules")]
    result = {}

    def one(what, who, share, streams, d, _):
        c = Client(who)
        result[what] = (*every_way(c, share, streams, d, "Ruled/out" if d != "Ruled" else "Ruled/e/out"),
                        tried(c.read, share, f"{d}/a.txt" if d else "a.txt"))
    # All at once, because it is mostly waiting. Each has files of their own
    threads = [threading.Thread(target=one, args=w) for w in ways]
    for x in threads:
        x.start()
    for x in threads:
        x.join()
    for what, who, *_ in ways:
        n, worked, read = result.get(what, (0, ["it has stopped"], None))
        print(f"    {who}, {what}: {n} requests")
        check(f"{what}: requests that said ok", sorted(set(worked)), [])
        check(f"{what}: he can still read", read, b"old a.txt\n")
    for s, was in zip(("Look", "Rules"), before):
        now = snapshot(s)
        check(f"nothing has changed in {s}", now == was, True) or print("      ", [x for x in now.splitlines() if x not in was][:5])
    # The same requests do work for somebody who may change it. Else this test would prove nothing
    fill("Rules", "Mine")
    _, worked = every_way(Client("anna"), "Rules", "Twice", "Mine", "Out-of-it")
    kinds = {" ".join(w.split()[:2]) if w.startswith("set") else w.split()[0] for w in worked}
    check("anna can do all of it", kinds >= {"open", "write", "create", "set info", "copychunk"}, True)


def t_guests():
    """A share that is open without a password: guests can use it, but not the folders with rules in it"""
    make("Open/plain", "a.txt")
    make("Open/closed", "a.txt", "in/b.txt")
    rule("Open/closed", anna="write")
    conf = "/etc/ksmbd/ksmbd.conf"
    again = "ksmbd.control --shutdown; sleep 1; ksmbd.mountd; sleep 1"
    srv(f"cp {conf} /tmp/conf; sed -i 's/map to guest = never/map to guest = bad user/' {conf}; "
        f"printf '[Open]\npath = {DATA}/Open\nread only = no\nguest ok = yes\nforce user = files\nforce group = files\n' >> {conf}; {again}")
    try:
        g = Client("stranger")
        check("a guest reads", tried(g.read, "Open", "plain/a.txt"), b"old a.txt\n")
        check("a guest writes", tried(g.write, "Open", "plain/n.txt", b"x"), "ok")
        check("a guest sees the name", "closed" in names(g, "Open", ""), True)
        for what, fn in {"list": lambda: str(names(g, "Open", "closed")), "read": lambda: g.read("Open", "closed/a.txt"),
                         "read deeper": lambda: g.read("Open", "closed/in/b.txt"), "maximum": lambda: g.open("Open", "closed/a.txt", MAX),
                         "write": lambda: g.write("Open", "closed/a.txt", b"x"), "new": lambda: g.write("Open", "closed/n.txt", b"x"),
                         "move in": lambda: g.rename("Open", "plain/n.txt", "closed/n.txt"), "delete": lambda: g.delete("Open", "closed/a.txt"),
                         "rename the folder": lambda: g.rename("Open", "closed", "c2")}.items():
            check(f"a guest and the closed folder: {what}", tried(fn), DENIED)
        # Somebody with an account and no word about them in the share
        check("anna reads", tried(Client("anna").read, "Open", "closed/in/b.txt"), b"old in/b.txt\n")
        check("marc does not", tried(Client("marc").read, "Open", "closed/in/b.txt"), DENIED)
    finally:
        srv(f"cp /tmp/conf {conf}; {again}")


def when_asked_back(c, h, during):
    """Holds a lease. When the server asks for it back, does something first and answers then. So the server waits in
    the middle of the request of somebody else, up to 35 seconds"""
    did = []

    def wait():
        sock = c.c.get_socket()
        sock.settimeout(30)
        while True:
            try:
                size = struct.unpack(">I", sock.recv(4, socket.MSG_WAITALL))[0]
                msg = sock.recv(size, socket.MSG_WAITALL)
            except (OSError, struct.error):
                return
            if struct.unpack_from("<H", msg, 12)[0] != 0x12:
                continue
            flags, key, _, new = struct.unpack_from("<I16sII", msg, 68)
            did.append(during())
            if flags & 1:
                p = c.c.SMB_PACKET()
                p["Command"], p["TreeID"] = 0x12, h[0]
                p["Data"] = struct.pack("<HHI16sIQ", 36, 0, 0, key, new, 0)
                c.c.sendSMB(p)
            return
    t = threading.Thread(target=wait)
    t.start()
    return t, did


def t_already_under_way():
    """What was asked for before the folder was closed, and happens afterwards. Found by the review of 24 December 2026"""
    for with_bin in (True, False):
        b = q(f"{DATA}/Rules/{BIN}")
        srv(f"rm -rf {b}" + (f"; install -d -o 990 -g 990 -m 0770 {b}; setfattr -n trusted.feather-hidden -v 1 {b}" if with_bin else ""))
        make("Rules/W", "sub/a", "sub/b", "sub/c", "sub/d", "sub/e/x")
        srv(f"cd {DATA}/Rules/W/sub && mkdir -p dir && chown 990:990 dir")
        m = Client("marc")
        closing = S.DELETE | S.ATTRS
        h1 = m.open("Rules", "W/sub/a", closing, S.OPEN, S.DELETE_ON_CLOSE)
        h2 = m.open("Rules", "W/sub/b", closing)
        m.mark(h2)
        h3 = m.open("Rules", "W/sub/c", closing, S.OPEN, S.DELETE_ON_CLOSE)
        h4 = m.open("Rules", "W/sub/d", closing)
        h5 = m.open("Rules", "W/sub/dir", closing, S.OPEN, S.DELETE_ON_CLOSE | S.DIRECTORY)
        # A file that he has made only to delete it, and that others use as well
        h6 = m.open("Rules", "W/sub/tmp", S.READ | S.WRITE | S.DELETE, S.CREATE, S.DELETE_ON_CLOSE)
        rule("Rules/W", anna="write")
        srv(f"for f in a b c d tmp; do echo new > {DATA}/Rules/W/sub/$f; done")
        time.sleep(1.6)
        what = "with a bin" if with_bin else "without a bin"
        check(f"{what}: mark it now", tried(m.mark, h4), GONE)
        check(f"{what}: use a file that goes when it is closed", tried(m.mark, h3, False), GONE)
        for h in (h1, h2, h5, h6):
            tried(m.close, h)
        m.c.get_socket().close()
        time.sleep(1)
        check(f"{what}: all is still there", srv(f"cd {DATA}/Rules/W/sub && ls && cat a b c d tmp").split(), ["a", "b", "c", "d", "dir", "e", "tmp"] + 5 * ["new"])
        check(f"{what}: nothing in the bin", srv(f"find {b} -type f 2> /dev/null; true"), "")
    srv(f"install -d -o 990 -g 990 -m 0770 {q(DATA + '/Rules/' + BIN)}; setfattr -n trusted.feather-hidden -v 1 {q(DATA + '/Rules/' + BIN)}")
    # Those who may still do it are not in the way of each other
    a = Client("anna")
    a.delete("Rules", "W/sub/a", True)
    check("anna deletes", tried(a.read, "Rules", "W/sub/a"), {"NOT_FOUND", "NAME_INVALID"})

    # Overwriting waits for a lease of the same person, and meanwhile the folder is closed and written to by others
    make("Rules/W", "sub/f")
    m, m2 = Client("marc"), Client("marc")
    m.tree("Rules")
    h = m2.lease_folder("Rules", "W/sub/f", 7, S.NOT_DIRECTORY)

    def close_it():
        rule("Rules/W", anna="write")
        srv(f"echo 'written by anna' > {DATA}/Rules/W/sub/f")
        return "closed"
    t, did = when_asked_back(m2, h, close_it)
    r = tried(m.open, "Rules", "W/sub/f", S.READ | S.WRITE, S.OVERWRITE)
    t.join()
    check("the server has waited", did, ["closed"])
    check("a late cut", r, DENIED)
    check("anna's text", content("Rules/W/sub/f"), "written by anna\n")


def t_folders_change_places():
    """A new file is looked up again by its name. Meanwhile somebody puts another folder there"""
    for d in ("D/Read", "E/Read"):
        make(f"Rules/{d}", *(["x"] if d[0] == "D" else []))
    srv(f"cd {DATA}/Rules/E/Read && seq -f 'filler-%06g' 40000 | xargs touch && chown -R 990:990 .", timeout=900)
    rule("Rules/D/Read", anna="write", marc="read")
    maker, mover = Client("marc"), Client("marc")
    fillers = [Client("marc") for _ in range(3)]
    for c in (*fillers, maker, mover):
        c.tree("Rules")
    stop = threading.Event()

    def busy(c):
        while not stop.is_set():
            tried(c.open, "Rules", "E/Read/none", S.READ)
    threads = [threading.Thread(target=busy, args=(c,)) for c in fillers]
    for t in threads:
        t.start()
    began = time.time()
    for _ in range(5):
        tried(maker.open, "Rules", "E/Read/none2", S.READ)
    one = (time.time() - began) / 5
    rnd, swapped, hits, how = random.Random(7), 0, [], {}
    for i in range(80):
        got = []

        def new():
            try:
                got.append(maker.open("Rules", "E/Read/x", S.READ | S.WRITE, S.OPEN_IF, S.NOT_DIRECTORY))
            except SmbError as e:
                got.append(e.name)
        t = threading.Thread(target=new)
        t.start()
        time.sleep(rnd.uniform(0.3, 2.5) * one)
        r1 = tried(mover.rename, "Rules", "E", "F0")
        r2 = tried(mover.rename, "Rules", "D", "E") if r1 == "ok" else ""
        t.join()
        k = (got[0] if isinstance(got[0], str) else "open", r1, r2)
        how[k] = how.get(k, 0) + 1
        if not isinstance(got[0], str):
            tried(maker.pwrite, got[0], b"HACKED")
            tried(maker.close, got[0])
        swapped += r2 == "ok"
        real = "Rules/E/Read/x" if r2 == "ok" else "Rules/D/Read/x"
        if content(real) != "old x\n":
            hits.append((i, content(real)))
            break
        if r2 == "ok":
            mover.rename("Rules", "E", "D")
        if r1 == "ok":
            mover.rename("Rules", "F0", "E")
        srv(f"rm -f {DATA}/Rules/E/Read/x")
    stop.set()
    for t in threads:
        t.join()
    check("rounds in which a protected file was written", hits, [])
    check("the folders did change places", swapped > 5, True)
    print(f"    note: they did so in {swapped} rounds. New file, first and second rename: {how}")


def t_names_by_time():
    """How long an answer takes must not tell whether a name exists in a closed folder"""
    make("Rules/Priv")
    srv(f"cd {DATA}/Rules/Priv && seq -f %06g-filler 60000 | xargs touch; chown -R 990:990 .", timeout=900)
    there = srv(f"ls -U {DATA}/Rules/Priv 2> /dev/null | head -1").split()[0]
    rule("Rules/Priv", anna="write", tv="read")
    m = Client("marc")
    m.tree("Rules")
    took = {}
    for _ in range(4):
        for n in (there, there[:-1] + "X"):
            t = time.time()
            for _ in range(10):
                check(f"marc and {n} in another spelling of the folder", tried(m.open, "Rules", "priv/" + n, S.READ), DENIED)
            took[n] = min(took.get(n, 9), time.time() - t)
    a, b = took.values()
    print(f"    note: a name that exists {a * 100:.1f} ms, one that does not {b * 100:.1f} ms")
    # Reading the folder would take some 30 ms, ten times as long as the rest
    check("both take the same time", max(a, b) < 3 * min(a, b), True)
    # Who may open it finds names in any spelling
    check("tv finds it", tried(Client("tv").read, "Rules", "PRIV/" + there.upper()), b"")


def t_moved_out_of_a_mount():
    """A share on a bind mount, and an open file is moved out of it: the server must not search for ever"""
    conf = "/etc/ksmbd/ksmbd.conf"
    srv(f"mkdir -p {DATA}/B/sub /srv/bind; chown 990:990 {DATA}/B {DATA}/B/sub; mount --bind {DATA}/B/sub /srv/bind; echo x > /srv/bind/f; "
        f"chown 990:990 /srv/bind/f; grep -q '^.Bind' {conf} || printf '[Bind]\npath = /srv/bind\nread only = no\nforce user = files\nforce group = files\n' >> {conf}; "
        "ksmbd.control --reload; sleep 1")
    a = Client("anna", timeout=8)
    h = a.open("Bind", "f", S.READ)
    check("before", tried(a.pread, h), b"x\n")
    srv(f"mv {DATA}/B/sub/f {DATA}/B/f")
    time.sleep(1.5)
    try:
        r = tried(a.pread, h)
    except Exception as e:  # noqa: BLE001
        r = f"no answer: {type(e).__name__}"
    check("after the move", r, GONE)


def t_into_the_bin():
    """The folder around a closed one goes into the bin on the page. It stays closed there, and whole.
    What feather-ctl does with it when it empties the bin has a test of its own"""
    c = people()
    make("Rules/P/Secret", "s")
    rule("Rules/P/Secret", anna="write")
    # The library forgets a handle if the same client opens the name once more
    other = Client("marc")
    h = other.open("Rules", "P", S.READ | S.DELETE, S.OPEN, S.DIRECTORY)
    check("marc cannot move P there", tried(c["marc"].rename, "Rules", "P", f"{BIN}/P"), NO_NAME)
    srv(f"cd {DATA}/Rules && mv P '{BIN}/P'")
    for n in ("P", "P/Secret", "P/Secret/s"):
        check(f"marc and {n}", tried(c["marc"].open, "Rules", f"{BIN}/{n}", S.READ), NO_NAME)
    # He has had P open since before
    check("marc takes P back", tried(other.rename_handle, h, "P"), "ok")
    other.close(h)
    check("marc and Secret", tried(c["marc"].read, "Rules", "P/Secret/s"), DENIED)
    check("whole", tried(c["anna"].read, "Rules", "P/Secret/s"), b"old s\n")



def t_damaged():
    """The folder belongs to root, but its list is gone or damaged: closed"""
    c = people()
    p = f"{DATA}/Rules/D"
    for what, cmd in {"list gone": f"setfacl -b {p}; chmod 0770 {p}", "list and mode gone": f"setfacl -b {p}; chmod 0 {p}",
                      "no entries for people": f"setfacl --set u::rwx,g::---,m::rwx,o::--- {p}",
                      "mask gone": f"chmod g-rwx {p}"}.items():
        make("Rules/D", "a.txt")
        rule("Rules/D", anna="write", marc="read")
        srv(cmd)
        for who, me in c.items():
            check(f"{what}: {who} reads", tried(me.read, "Rules", "D/a.txt"), DENIED)
            check(f"{what}: {who} writes", tried(me.write, "Rules", "D/n.txt", b"x"), DENIED)
        rule("Rules/D", anna="write", marc="read")
        check(f"{what}: made again", tried(c["marc"].read, "Rules", "D/a.txt"), b"old a.txt\n")
    # Damaged on the disk itself, an entry of a kind that does not exist. The kernel must not take that for "no list"
    small = "/srv/small/Files/D"
    srv(f"install -d -o 990 -g 990 -m 0775 {small}; echo old > {small}/a.txt; chown 990:990 {small}/a.txt; "
        f"setfacl --set u::rwx,g::---,g:{GID['anna']}:rwx,m::rwx,o::--- {small}; chown 0:0 {small}")
    ino = srv(f"stat -c %i {small}").strip()
    raw = struct.pack("<IHHHHHH", 1, 1, 7, 0x40, 7, 32, 7)
    srv("printf '" + "".join(f"\\{b:03o}" for b in raw) + "' > /tmp/list; umount /srv/small && "
        f"debugfs -w -R 'ea_set -r -f /tmp/list <{ino}> system.posix_acl_access' /dev/vdc; mount /dev/vdc /srv/small")
    check("the list is damaged", "nvalid argument" in srv(f"getfacl {small} 2>&1", check=False), True)
    for who, me in people().items():
        check(f"damaged on the disk: {who} reads", tried(me.read, "Small", "D/a.txt"), GONE | {"INVALID_PARAMETER", "BAD_SHARE"})
        check(f"damaged on the disk: {who} lists", tried(lambda: str(names(me, "Small", "D"))), GONE | {"INVALID_PARAMETER", "BAD_SHARE"})
        check(f"damaged on the disk: {who} writes", tried(me.write, "Small", "D/n", b"x"), GONE | {"INVALID_PARAMETER", "BAD_SHARE"})
    # setfacl wants to read the old list first. feather-ctl only writes, like this
    good = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in (
        (1, 7, 0xFFFFFFFF), (4, 0, 0xFFFFFFFF), (8, 7, GID["anna"]), (16, 7, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF)))
    srv(f"setfattr -n system.posix_acl_access -v 0x{good.hex()} {small}")
    check("made again on the disk", tried(Client("anna").read, "Small", "D/a.txt"), b"old\n")


def main():
    global bad, total
    all_bad = 0
    srv(f"rm -rf {DATA}/Rules/[!R]* {DATA}/Rules/R {DATA}/Rules/Rest; dmesg -C; dmesg -n 1")
    for name, fn in list(globals().items()):
        if name.startswith("t_") and (len(sys.argv) == 1 or any(a in name for a in sys.argv[1:])):
            bad = total = 0
            print(f"{name[2:]}: {fn.__doc__}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                bad += 1
                import traceback
                traceback.print_exc()
                print(f"    STOPPED: {type(e).__name__}: {e}")
            for c in Client.all:
                c.c.get_socket().close()
            Client.all.clear()
            print(f"    {total - bad} of {total} right")
            all_bad += bad
    k = S.kernel_problems()
    print("\n".join(k[:20]) or "kernel log: clean")
    print("ALL RIGHT" if not all_bad and not k else f"{all_bad} WRONG")
    return bool(all_bad or k)


if __name__ == "__main__":
    sys.exit(main())
