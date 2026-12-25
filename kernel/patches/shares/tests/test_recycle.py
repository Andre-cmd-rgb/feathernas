#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Recycle bin and access tests with two people, anna and marc. Needs the machine from vm.sh.

Usage: test_recycle.py [part of a test name...]
Env: TEMPORARY=gone if the kernel has patch 13"""

import os
import struct
import subprocess
import sys
import time
import traceback

from smbtest import *

TESTS = []
R = "/srv/ext4"
# Whether clients see the bin. The page of the NAS hides those that it can show. Others are as they always were
HIDDEN = True
KEEPS_TEMPORARY = os.environ.get("TEMPORARY") != "gone"


def test(fn):
    TESTS.append(fn)
    return fn


def visible(fn):
    """A test with a bin that clients see"""
    def run():
        global HIDDEN
        HIDDEN = False
        try:
            clean()
            fn()
        finally:
            HIDDEN = True
    run.__name__ = "visible_" + fn.__name__
    TESTS.append(run)


def eq(a, b, what=""):
    assert a == b, f"{what}: {a!r} is not {b!r}"


def fails(name, fn, *a, **k):
    names = (name,) if isinstance(name, str) else name
    try:
        fn(*a, **k)
    except SmbError as e:
        assert e.name in names, f"expected {names}, got {e.name}"
        return
    raise AssertionError(f"expected {names}, but it worked")


def files(path):
    """All files below a directory of the test machine with their content."""
    out = srv(f"cd {q(path)} && find . -type f -printf '%P\\n' | sort")
    return {n: srv(f"cat {q(path + '/' + n)}") for n in out.splitlines()}


def names(path):
    return sorted(srv(f"cd {q(path)} && find . -mindepth 1 -printf '%P\\n'").splitlines())


def stat(path, fmt):
    return srv(f"stat -c {q(fmt)} {q(path)}").strip()


def clean(*shares):
    for s in shares or ("Files", "NoBin", "Mixed", "Unix", "Acl"):
        base = s if s.startswith("/") else f"{R}/{s}"
        srv(f"cd {q(base)} && find . -mindepth 1 ! -path './{BIN}' ! -path ./other -prune -exec chattr -R -i {{}} + 2>/dev/null; "
            f"cd {q(base)} && find . -mindepth 1 -maxdepth 1 ! -name '{BIN}' ! -name other -exec rm -rf {{}} + ; "
            f"[ {q(s)} = NoBin ] && rm -rf '{BIN}' || {{ mkdir -p '{BIN}'; chown --reference=. '{BIN}'; "
            f"chmod --reference=. '{BIN}'; find './{BIN}' -mindepth 1 -maxdepth 1 -exec rm -rf {{}} +; "
            f"setfattr {'-n trusted.feather-hidden -v 1' if HIDDEN else '-x trusted.feather-hidden'} '{BIN}'; }} 2>/dev/null", check=False)


def param(on):
    srv(f"echo {'Y' if on else 'N'} > /sys/module/ksmbd/parameters/recycle_bin")


class People:
    def __getattr__(self, name):
        c = Client(name)
        setattr(self, name, c)
        return c


P = People()

# ---- What the web page relies on -------------------------------------------------------------


@test
def visible_in_sysfs():
    eq(srv("cat /sys/module/ksmbd/parameters/recycle_bin").strip(), "Y")


@test
def smbclient_delete():
    """del at the root and in folders, the same name again and again, and what the names look like"""
    a = P.anna
    for d in ("a", "a/b"):
        a.mkdir("Files", d)
    for n in ("x.txt", "a/b/y.tar.gz", "a/none", "a/.dot"):
        for i in range(3):
            a.write("Files", n, f"{n} {i}".encode())
            p, _, f = n.rpartition("/")
            code, out = smbclient("anna", "Files", *([f'cd "{p}"'] if p else []), f'del "{f}"')
            assert code == 0 and "NT_STATUS" not in out, out
    eq(files(f"{R}/Files/{BIN}"), {
        "x.txt": "x.txt 0", "x (2).txt": "x.txt 1", "x (3).txt": "x.txt 2",
        "a/b/y.tar.gz": "a/b/y.tar.gz 0", "a/b/y.tar (2).gz": "a/b/y.tar.gz 1", "a/b/y.tar (3).gz": "a/b/y.tar.gz 2",
        "a/none": "a/none 0", "a/none (2)": "a/none 1", "a/none (3)": "a/none 2",
        "a/.dot": "a/.dot 0", "a/.dot (2)": "a/.dot 1", "a/.dot (3)": "a/.dot 2"})
    eq([n for n in names(f"{R}/Files") if not n.startswith(BIN)], ["a", "a/b"])


@test
def ctime_is_the_time_of_deletion():
    P.anna.write("Files", "old.txt", b"old")
    srv(f"touch -d 2001-02-03 {R}/Files/old.txt")
    time.sleep(2.1)
    before = int(srv("date +%s"))
    P.anna.delete("Files", "old.txt")
    ctime, mtime = stat(f"{R}/Files/{BIN}/old.txt", "%Z %Y").split()
    assert int(ctime) >= before, "ctime was not set"
    eq(mtime, srv("date -d 2001-02-03 +%s").strip(), "mtime")


@test
def clients_never_see_the_bin():
    """No way to write the name, and no kind of list, shows a client that there is a recycle bin"""
    a = P.anna
    a.mkdir("Files", "d")
    for n in ("f", "d/f"):
        a.write("Files", n, b"1")
        a.delete("Files", n)
    a.write("Files", "Recycle bin 2", b"another name")
    a.mkdir("Files", f"d/{BIN}")
    a.write("Files", f"d/{BIN}/x", b"only the one at the root is hidden")
    want = files(f"{R}/Files")
    tree = a.tree("Files")
    for kind in (1, 2, 3, 12, 37, 38):
        for pattern in ("*", "R*", "*.*", "<", "Recycle?bin", BIN, BIN.upper(), "RECYCL~1", "f", "d"):
            _, fid = a.open("Files", "", READ, OPEN, DIRECTORY)
            got = b""
            try:
                while True:
                    got += a.c.queryDirectory(tree, fid, pattern, informationClass=kind)
            except Exception as e:
                assert "NO_MORE_FILES" in str(e) or "NO_SUCH_FILE" in str(e), e
            a.close((tree, fid))
            got = got.decode("utf-16le", errors="replace") + got[1:].decode("utf-16le", errors="replace")
            assert BIN not in got.replace("Recycle bin 2", ""), f"list {kind} for {pattern!r}"
            eq("Recycle bin 2" in got, pattern in ("*", "R*"), f"list {kind} for {pattern!r}: the other name")
    code, out = smbclient("anna", "Files", "recurse", "ls")
    eq(out.count(BIN), 3, "names in smbclient")  # the other name, and the folder in d with its headline
    nowhere = ("NOT_FOUND", "NAME_INVALID", "PATH_NOT_FOUND")
    for top in (BIN, BIN.upper(), BIN.lower(), f"./{BIN}", f"d/../{BIN}", f"{BIN}/.", f"nothing/../{BIN}", f"{BIN}/d/..",
                f"/{BIN}", f"d/../d/.././{BIN}", "RECYCL~1", f"{BIN}/../{BIN}"):
        for n in ("", "/f", "/F", "/d", "/d/f", "/nothing", "/d/nothing/x"):
            for access, options in ((READ, 0), (ATTRS, 0), (DELETE | ATTRS, 0), (READ, DIRECTORY), (0x2000000, 0)):
                fails(nowhere, a.open, "Files", top + n, access, OPEN, options)
        fails(nowhere, a.delete, "Files", f"{top}/f", True)
    for n in (f"{BIN}:x", f"{BIN}/f:x", f"{BIN}::$DATA", f"{BIN}/f::$DATA"):
        fails(nowhere, a.open, "Files", n, READ)
    for n in (f'cd "{BIN}"', f'ls "{BIN}/*"', f'get "{BIN}/f" /dev/null', f'allinfo "{BIN}"', f'del "{BIN}/f"', f'deltree "{BIN}"'):
        code, out = smbclient("anna", "Files", n)
        assert "NT_STATUS_" in out and "ACCESS_DENIED" not in out, (n, out)
    eq(files(f"{R}/Files"), want)
    # The same if the switch is off
    param(False)
    try:
        fails(nowhere, a.open, "Files", f"{BIN}/f", READ)
        assert f"{BIN}  " not in smbclient("anna", "Files", "ls")[1]
    finally:
        param(True)


@test
def nobody_gets_the_name_of_the_bin():
    """Making something with this name or renaming to it is refused, if there is a hidden bin"""
    a = P.anna
    for share in ("Files", "Mixed"):
        a.write(share, "f", b"1")
        a.mkdir(share, "d")
        before = names(f"{R}/{share}")
        for n in (BIN, BIN.upper(), "recycle Bin", f"d/../{BIN}"):
            fails("ACCESS_DENIED", a.mkdir, share, n)
            for how in (CREATE, OPEN_IF, OVERWRITE_IF, SUPERSEDE):
                fails("ACCESS_DENIED", a.write, share, n, b"2", how)
            for replace in (False, True):
                fails("ACCESS_DENIED", a.rename, share, "f", n, replace)
                fails("ACCESS_DENIED", a.rename, share, "d", n, replace)
        for n in (f"{BIN}/x", f"{BIN}/f", f"{BIN}/d/x"):
            fails(("NOT_FOUND", "PATH_NOT_FOUND", "NAME_INVALID"), a.mkdir, share, n)
            fails(("NOT_FOUND", "PATH_NOT_FOUND", "NAME_INVALID"), a.write, share, n, b"2", CREATE)
            for replace in (False, True):
                fails(("NOT_FOUND", "PATH_NOT_FOUND", "NAME_INVALID"), a.rename, share, "f", n, replace)
                fails(("NOT_FOUND", "PATH_NOT_FOUND", "NAME_INVALID"), a.rename, share, "d", n, replace)
        eq(names(f"{R}/{share}"), before)
    # Further down it is a name like any other
    a.mkdir("Files", f"d/{BIN}")
    a.rename("Files", "f", f"d/{BIN}/f")
    a.delete("Files", f"d/{BIN}/f")
    eq(files(f"{R}/Files"), {f"{BIN}/d/{BIN}/f": "1"})


@test
def nobody_sees_it_by_any_door():
    """Old and new protocols, a second share of the same folder, and people with fewer rights or none"""
    a = P.anna
    for share, path in (("Files", "Files"), ("Mixed", "Mixed")):
        a.write(share, "f", b"1")
        a.delete(share, "f")
        a.write(share, "stays", b"1")
        assert files(f"{R}/{path}/{BIN}") == {"f": "1"}
    srv(f"mkdir -p {R}/Rules/'{BIN}' && setfattr -n trusted.feather-hidden -v 1 {R}/Rules/'{BIN}' && echo old > {R}/Rules/'{BIN}'/f && chown -R 990:990 {R}/Rules/'{BIN}'")
    try:
        for who, share, dialect in (("marc", "Files", 0x300), ("anna", "Files", 0x302), ("anna", "Files", 0x311),
                                    ("marc", "Mixed", 0x311), ("tv", "Rules", 0x311), ("marc", "Rules", 0x300), ("anna", "Twice", 0x311)):
            c = Client(who, dialect=dialect)
            tree, fid = c.open(share, "", READ, OPEN, DIRECTORY)
            got = b""
            try:
                while True:
                    got += c.c.queryDirectory(tree, fid, "*", informationClass=3)
            except Exception as e:
                assert "NO_MORE_FILES" in str(e), e
            assert BIN.encode("utf-16le") not in got, (who, share, hex(dialect))
            for name in (BIN, BIN.upper(), f"{BIN}/f", f"{BIN.upper()}/F"):
                fails(("NOT_FOUND", "PATH_NOT_FOUND"), c.open, share, name, READ)
            fails("ACCESS_DENIED", c.mkdir, share, BIN)
        # SMB2 is not spoken at all, here and on the NAS
        for old in (0x202, 0x210):
            try:
                Client("anna", dialect=old)
            except Exception as e:
                assert "NOT_SUPPORTED" in str(e), e
            else:
                raise AssertionError(f"{old:x} works, so it needs the same test")
        # Nobody who has no rights in a share learns anything, and nobody speaks SMB1
        fails(("ACCESS_DENIED", "BAD_SHARE"), Client("marc").tree, "Anna")
        p = subprocess.run(["smbclient", f"//{HOST}/Files", "-p", str(PORT), "-U", "anna%secret-anna", "-m", "NT1", "--option=client min protocol=NT1", "-c", "ls"],
                           capture_output=True, text=True, timeout=100)
        assert p.returncode != 0 and BIN not in p.stdout, p.stdout + p.stderr
    finally:
        srv(f"rm -r {R}/Rules/'{BIN}'")


NUMBER = {"anna": 1500000001, "marc": 1600000002}


def mark(path):
    """Who has deleted something and when, or None. A name of our own for the attribute, the page has the same one"""
    out = srv(f"getfattr --absolute-names --only-values -n trusted.feather {q(path)} 2> /dev/null | od -An -tx1 | tr -d ' \\n'", check=False).strip()
    return struct.unpack(">III", bytes.fromhex(out)) if out else None


def by(path, who):
    got, now = mark(path), int(srv("date +%s"))
    assert got and got[0] == NUMBER[who] and got[1] == got[2] and 0 <= now - got[1] < 100, f"{path}: {got}, not {who} at {now}"
    ctime = int(stat(path, "%Z"))
    assert abs(ctime - got[2]) <= 100, f"{path}: written at {got[2]}, changed at {ctime}"


@test
def who_has_deleted_it():
    a, m = P.anna, P.marc
    for c, name in ((a, "anna"), (m, "marc")):
        c.mkdir("Files", name)
        for i, on_close in enumerate((False, True)):
            c.write("Files", f"{name}/{i}", b"1")
            assert mark(f"{R}/Files/{name}/{i}") is None
            c.delete("Files", f"{name}/{i}", on_close)
            by(f"{R}/Files/{BIN}/{name}/{i}", name)
        c.write("Files", f"{name}/r", b"old")
        c.write("Files", "new", b"new")
        c.rename("Files", "new", f"{name}/r", True)
        by(f"{R}/Files/{BIN}/{name}/r", name)
        eq(mark(f"{R}/Files/{name}/r"), None, "the new one was not deleted")
    # The same name from two people
    for c in (a, m):
        c.write("Files", "same.txt", c.user.encode())
        c.delete("Files", "same.txt")
    eq(files(f"{R}/Files/{BIN}")["same.txt"] + files(f"{R}/Files/{BIN}")["same (2).txt"], "annamarc")
    by(f"{R}/Files/{BIN}/same.txt", "anna")
    by(f"{R}/Files/{BIN}/same (2).txt", "marc")
    # marc closes it last, but it was anna who has deleted it
    a.write("Files", "open", b"1")
    ha, hm = a.open("Files", "open"), m.open("Files", "open", READ)
    a.mark(ha)
    a.close(ha)
    m.close(hm)
    by(f"{R}/Files/{BIN}/open", "anna")
    # In a share without "force user", also by a link that takes the place
    a.write("Unix", "f", b"1")
    a.write("Unix", "g", b"2")
    h = a.open("Unix", "f")
    a.link_handle(h, "g", True)
    a.close(h)
    by(f"{R}/Unix/{BIN}/g", "anna")
    # f has two names now. A mark would be on both
    a.delete("Unix", "f")
    eq(mark(f"{R}/Unix/{BIN}/f"), None, "a file with two names")


@test
def nobody_makes_up_who_it_was():
    m = P.marc
    fake = struct.pack(">III", NUMBER["anna"], 1, 1)
    for n in (b"trusted.feather", b"feather", b"TRUSTED.FEATHER"):
        m.write("Files", "f", b"1")
        h = m.open("Files", "f", READ | WRITE | DELETE)
        ea = struct.pack("<IBBH", 0, 0, len(n), len(fake)) + n + b"\0" + fake
        try:
            m.info(h, 15, ea)
        except SmbError:
            pass
        m.close(h)
        eq(mark(f"{R}/Files/f"), None, n)
        m.delete("Files", "f")
    for n in srv(f"ls '{R}/Files/{BIN}'").splitlines():
        by(f"{R}/Files/{BIN}/{n}", "marc")
    # An old mark, as after an older version: a new one takes its place, and clients do not see it
    m.write("Files", "g", b"1")
    srv(f"setfattr -n trusted.feather -v 0x{fake.hex()} {R}/Files/g")
    code, out = smbclient("marc", "Files", "geteas g")
    assert "feather" not in out.lower() and "trusted" not in out.lower(), out
    m.delete("Files", "g")
    by(f"{R}/Files/{BIN}/g", "marc")


@test
def no_mark_without_a_deletion():
    """What stays where it is has none. Without room for it, the file is deleted all the same and has no old one"""
    a = P.anna
    a.mkdir("Files", "d")
    a.write("Files", "d/f", b"old")
    a.write("Files", "new", b"new")
    srv(f"chattr +i {R}/Files/new")
    fails(("ACCESS_DENIED", "SHARING_VIOLATION"), a.rename, "Files", "new", "d/f", True)
    srv(f"chattr -i {R}/Files/new")
    eq((mark(f"{R}/Files/d/f"), mark(f"{R}/Files/new")), (None, None))
    # The place for attributes is full to the last byte
    a.write("Files", "x", b"1")
    fake = struct.pack(">III", NUMBER["marc"], 1, 1).hex()
    srv(f"cd {R}/Files && setfattr -n trusted.feather -v 0x{fake} x; for s in 2000 1000 500 200 100 50 20 10 5 1; do i=0; "
        f"while setfattr -n user.$s.$i -v $(printf '%0*d' $s 0) x 2> /dev/null; do i=$((i+1)); done; done", check=False)
    before = mark(f"{R}/Files/x")
    assert before, "the test did not work"
    a.delete("Files", "x")
    got = mark(f"{R}/Files/{BIN}/x")
    assert got is None or got[0] == NUMBER["anna"], f"an old mark: {got}"
    eq(files(f"{R}/Files/{BIN}"), {"x": "1"})


@test
def deleted_on_the_page_while_it_is_open():
    """The page moves it into the bin, whole folders too. An open handle does not tell where it is now"""
    a = P.anna
    a.mkdir("Files", "d")
    a.write("Files", "d/f", b"1")
    a.write("Files", "g", b"2")
    h, g, d = a.open("Files", "d/f"), a.open("Files", "g"), a.open("Files", "d", READ, OPEN, DIRECTORY)
    srv(f"cd {R}/Files && mv d g '{BIN}/'")
    for x in (h, g, d):
        got = a.c.queryInfo(*x, fileInfoClass=18)
        assert BIN.encode("utf-16le") not in got, "the name of the bin"
        assert got.endswith({h: "\\d\\f", g: "\\g", d: "\\d"}[x].encode("utf-16le")), got[-40:]
    eq(a.pread(h), b"1")
    fails(("NOT_FOUND", "PATH_NOT_FOUND"), a.open, "Files", "d/f")
    # Marked now: it is in the bin already
    a.mark(g)
    for x in (h, g, d):
        a.close(x)
    eq(files(f"{R}/Files"), {f"{BIN}/d/f": "1", f"{BIN}/g": "2"})


@test
def free_space():
    """What is in the bin still takes room, and clients are told so"""
    a = P.anna
    a.write("Files", "f", b"1")
    srv(f"head -c 20000000 /dev/zero > {R}/Files/f; sync")
    room = lambda: int(smbclient("anna", "Files", "du")[1].split(" blocks available")[0].split()[-1])
    before = room()
    a.delete("Files", "f")
    srv("sync")
    assert abs(before - room()) < 500, (before, room())
    srv(f"rm '{R}/Files/{BIN}/f'; sync")
    assert room() > before + 4000, (before, room())


@test
def deltree():
    """What Explorer does with a folder: delete the files, then the empty folders"""
    a, want = P.anna, {}
    for d in ("t", "t/one", "t/one/two", "t/empty"):
        a.mkdir("Files", d)
    for i in range(30):
        n = ("t", "t/one", "t/one/two")[i % 3] + f"/f{i}"
        want[n] = f"content {i}"
        a.write("Files", n, want[n].encode())
    code, out = smbclient("anna", "Files", "deltree t")
    assert code == 0 and "NT_STATUS" not in out, out
    eq(files(f"{R}/Files/{BIN}"), want)
    eq([n for n in names(f"{R}/Files") if not n.startswith(BIN)], [])


@test
def no_bin():
    P.anna.write("NoBin", "f", b"1")
    P.anna.delete("NoBin", "f")
    eq(names(f"{R}/NoBin"), [])
    # It works as soon as the folder is made, and stops when it is removed
    srv(f"install -d -o files -g files '{R}/NoBin/{BIN}'")
    P.anna.write("NoBin", "f", b"1")
    P.anna.delete("NoBin", "f")
    eq(files(f"{R}/NoBin"), {f"{BIN}/f": "1"})
    srv(f"rm -r '{R}/NoBin/{BIN}'")
    P.anna.write("NoBin", "f", b"1")
    P.anna.delete("NoBin", "f")
    eq(names(f"{R}/NoBin"), [])


@test
def bin_that_is_a_symlink_or_a_file():
    srv(f"mkdir -p {R}/outside && chown files {R}/outside && ln -s ../outside '{R}/NoBin/{BIN}'")
    P.anna.write("NoBin", "f", b"1")
    P.anna.delete("NoBin", "f")
    eq(names(f"{R}/outside"), [])
    eq(names(f"{R}/NoBin"), [BIN])
    srv(f"rm '{R}/NoBin/{BIN}' && echo hello > '{R}/NoBin/{BIN}'")
    P.anna.write("NoBin", "f", b"1")
    P.anna.delete("NoBin", "f")
    eq(files(f"{R}/NoBin"), {BIN: "hello\n"})


@test
def symlink_inside_the_bin():
    srv(f"mkdir -p {R}/outside && chown files {R}/outside && ln -s ../../outside '{R}/Files/{BIN}/d'")
    P.anna.mkdir("Files", "d")
    P.anna.write("Files", "d/f", b"1")
    P.anna.delete("Files", "d/f")
    eq(names(f"{R}/outside"), [])
    eq(files(f"{R}/Files/{BIN}"), {"d (2)/f": "1"})


@test
def switched_off():
    param(False)
    try:
        P.anna.write("Files", "f", b"1")
        P.anna.delete("Files", "f")
        eq(files(f"{R}/Files"), {})
    finally:
        param(True)
    P.anna.write("Files", "f", b"1")
    P.anna.delete("Files", "f")
    eq(files(f"{R}/Files"), {f"{BIN}/f": "1"})


@test
def the_bin_itself_is_protected():
    a = P.anna
    for on_close in (False, True):
        fails("NOT_FOUND", a.delete, "Files", BIN, on_close)
    fails("NOT_FOUND", a.rename, "Files", BIN, "other")
    eq(names(f"{R}/Files"), [BIN])


# ---- Handles ---------------------------------------------------------------------------------


@test
def mark_and_unmark():
    a = P.anna
    a.write("Files", "f", b"1")
    h = a.open("Files", "f")
    a.mark(h)
    a.mark(h, False)
    a.close(h)
    eq(files(f"{R}/Files"), {"f": "1"})


@test
def last_handle_deletes():
    a, m = P.anna, P.marc
    a.write("Files", "f", b"1")
    ha, hm = a.open("Files", "f"), m.open("Files", "f")
    a.mark(ha)
    a.close(ha)
    fails("DELETE_PENDING", a.open, "Files", "f")
    eq(files(f"{R}/Files"), {"f": "1"})
    m.pwrite(hm, b"2")
    m.close(hm)
    eq(files(f"{R}/Files"), {f"{BIN}/f": "2"})


@test
def last_handle_of_a_reader():
    """marc may only read, but it is anna who deletes"""
    a, m = P.anna, P.marc
    a.write("Mixed", "f", b"1")
    ha, hm = a.open("Mixed", "f"), m.open("Mixed", "f", READ)
    a.mark(ha)
    a.close(ha)
    m.close(hm)
    eq(files(f"{R}/Mixed"), {f"{BIN}/f": "1"})
    srv(f"chmod 2755 {R}/Unix; chown anna {R}/Unix '{R}/Unix/{BIN}'; chmod 2755 '{R}/Unix/{BIN}'")
    try:
        a.write("Unix", "f", b"1")
        ha, hm = a.open("Unix", "f"), m.open("Unix", "f", READ)
        a.mark(ha)
        a.close(ha)
        m.close(hm)
        eq(files(f"{R}/Unix"), {f"{BIN}/f": "1"})
    finally:
        srv(f"chown root {R}/Unix '{R}/Unix/{BIN}'; chmod 2775 {R}/Unix '{R}/Unix/{BIN}'")


@test
def deleted_by_two_people():
    """Two handles that were open outside of the bin never add up to a real delete"""
    a = P.anna
    a.write("Files", "f", b"1")
    h = a.open("Files", "f")
    srv(f"mv {R}/Files/f '{R}/Files/{BIN}/f'")  # what marc's delete does
    a.mark(h)
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/f": "1"})
    # Restored on the page before the handle is closed: moved again, not destroyed
    srv(f"mv '{R}/Files/{BIN}/f' {R}/Files/f")
    h = a.open("Files", "f")
    srv(f"mv {R}/Files/f '{R}/Files/{BIN}/f'")
    a.mark(h)
    srv(f"mv '{R}/Files/{BIN}/f' {R}/Files/g")
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/g": "1"})


@test
def deleted_on_the_nas_meanwhile():
    a = P.anna
    a.write("Files", "f", b"1")
    h = a.open("Files", "f")
    srv(f"rm {R}/Files/f && echo new > {R}/Files/f")
    a.mark(h)
    a.close(h)
    eq(files(f"{R}/Files"), {"f": "new\n"})


@test
def lost_connection():
    """Files that are marked are also moved when the client just goes away"""
    c = Client("anna")
    c.write("Files", "f", b"1")
    c.mark(c.open("Files", "f"))
    c.open("Files", "g", READ | WRITE | DELETE, CREATE, DELETE_ON_CLOSE)
    c.c.close_session()
    want = {f"{BIN}/f": "1"} | ({f"{BIN}/g": ""} if KEEPS_TEMPORARY else {})
    for _ in range(50):
        if files(f"{R}/Files") == want:
            break
        time.sleep(0.2)
    eq(files(f"{R}/Files"), want)


@test
def temporary_files():
    """Made to be deleted, like the lock files of Office. patch 13 does not keep them"""
    a, m = P.anna, P.marc
    new = lambda: a.open("Files", "~$x.docx", READ | WRITE | DELETE, CREATE, DELETE_ON_CLOSE)
    h = new()
    a.pwrite(h, b"anna")
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/~$x.docx": "anna"} if KEEPS_TEMPORARY else {})
    # It has got a real name, or somebody else deletes it: no temporary file any more
    clean("Files")
    a.write("Files", "x.docx", b"old")
    h = new()
    a.pwrite(h, b"new")
    a.rename_handle(h, "x.docx", True)
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/x.docx": "old", f"{BIN}/x (2).docx": "new"})
    clean("Files")
    h = new()
    a.pwrite(h, b"1")
    hm = m.open("Files", "~$x.docx")
    m.mark(hm)
    m.close(hm)
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/~$x.docx": "1"})
    # The file was there before
    clean("Files")
    a.write("Files", "x.docx", b"1")
    a.delete("Files", "x.docx", True)
    eq(files(f"{R}/Files"), {f"{BIN}/x.docx": "1"})


# ---- Rename and hard links -------------------------------------------------------------------


@test
def rename_over_a_file():
    a = P.anna
    a.mkdir("Files", "d")
    a.write("Files", "d/doc", b"old")
    a.write("Files", "new", b"new")
    fails("COLLISION", a.rename, "Files", "new", "d/doc")
    eq(files(f"{R}/Files"), {"d/doc": "old", "new": "new"})
    code, out = smbclient("anna", "Files", "rename new d/doc -f")
    assert code == 0 and "NT_STATUS" not in out, out
    eq(files(f"{R}/Files"), {"d/doc": "new", f"{BIN}/d/doc": "old"})
    eq(stat(f"{R}/Files/{BIN}/d/doc", "%h"), "1", "links")


@test
def rename_that_fails_changes_nothing():
    a = P.anna
    a.mkdir("Files", "d")
    a.write("Files", "d/f", b"old")
    a.write("Files", "new", b"new")
    srv(f"chattr +i {R}/Files/new")
    fails(("ACCESS_DENIED", "SHARING_VIOLATION"), a.rename, "Files", "new", "d/f", True)
    srv(f"chattr -i {R}/Files/new; chattr +i {R}/Files/d/f")
    fails("ACCESS_DENIED", a.rename, "Files", "new", "d/f", True)
    srv(f"chattr -i {R}/Files/d/f")
    eq(files(f"{R}/Files"), {"d/f": "old", "new": "new"})
    eq(stat(f"{R}/Files/d/f", "%h"), "1", "links")


@test
def rename_over_an_open_file():
    a, m = P.anna, P.marc
    a.write("Files", "f", b"old")
    a.write("Files", "new", b"new")
    h = m.open("Files", "f", READ)
    fails("ACCESS_DENIED", a.rename, "Files", "new", "f", True)
    m.close(h)
    eq(files(f"{R}/Files"), {"f": "old", "new": "new"})


@test
def rename_over_a_file_that_another_pc_keeps_open():
    """marc has only looked at f. His Windows keeps it open for some seconds and has to be asked"""
    a = P.anna
    for state, breaks in ((3, ["3>1"]), (7, ["7>3", "3>1"])):
        clean("Files")
        a.write("Files", "f", b"old")
        a.write("Files", "new", b"new")
        end = Client("marc", dialect=0x300).cached_file("Files", "f", state)
        a.rename("Files", "new", "f", True)
        eq(end(), breaks, "lease breaks")
        eq(files(f"{R}/Files"), {"f": "new", f"{BIN}/f": "old"})
    # A program that really uses it wins, as before
    clean("Files")
    a.write("Files", "f", b"old")
    a.write("Files", "new", b"new")
    end = Client("marc", dialect=0x300).cached_file("Files", "f", 7, in_use=True)
    fails("ACCESS_DENIED", a.rename, "Files", "new", "f", True)
    end()
    eq(files(f"{R}/Files"), {"f": "old", "new": "new"})


@test
def delete_a_file_that_another_pc_keeps_open():
    """The same, and the program did not even allow others to delete it"""
    a = P.anna
    for on_close in (False, True):
        for state in (3, 7):
            clean("Files")
            a.write("Files", "f", b"old")
            end = Client("marc", dialect=0x300).cached_file("Files", "f", state, sharing=1)
            a.delete("Files", "f", on_close)
            end()
            eq(files(f"{R}/Files"), {f"{BIN}/f": "old"})
    clean("Files")
    a.write("Files", "f", b"old")
    end = Client("marc", dialect=0x300).cached_file("Files", "f", 7, sharing=1, in_use=True)
    fails("SHARING_VIOLATION", a.delete, "Files", "f")
    end()
    eq(files(f"{R}/Files"), {"f": "old"})


@test
def an_answer_that_had_to_wait_is_asynchronous():
    """Windows ignores the final answer if it does not look like the interim one, and then hangs"""
    a = Client("anna")
    a.write("Files", "new", b"new")
    for what in ("open", "rename"):
        a.write("Files", what, b"old")
        end = Client("marc", dialect=0x300).cached_file("Files", what, 7, slow=0.3)
        h = a.open("Files", "new", DELETE | ATTRS)
        seen = a.record()
        if what == "open":
            a.close(a.open("Files", what, READ))
        else:
            a.rename_handle(h, what, True)
        end()
        a.close(h)
        first = seen[0]
        same = [s for s in seen if s[2] == first[2]]
        assert first[0] == 0x103 and first[1] & 2 and first[3], f"{what}: no interim answer: {seen}"
        eq(len(same), 2, f"{what}: answers to one request")
        eq((same[1][0], same[1][1] & 2, same[1][3]), (0, 2, first[3]), f"{what}: status, flag and id of the final answer")
        assert not any(s[1] & 2 for s in seen if s[2] != first[2]), f"{what}: another answer is asynchronous"


@test
def rename_over_itself():
    a = P.anna
    a.write("Files", "f", b"1")
    srv(f"ln {R}/Files/f {R}/Files/g")
    a.rename("Files", "f", "f", True)
    a.rename("Files", "f", "g", True)
    eq(sorted(set(files(f"{R}/Files").values())), ["1"])
    assert not names(f"{R}/Files/{BIN}")


@test
def saving_like_office():
    a = P.anna
    a.write("Files", "r.docx", b"v1")
    a.write("Files", "~WRD1.tmp", b"v2")
    a.rename("Files", "r.docx", "~WRL2.tmp")
    a.rename("Files", "~WRD1.tmp", "r.docx")
    a.delete("Files", "~WRL2.tmp")
    eq(files(f"{R}/Files"), {"r.docx": "v2", f"{BIN}/~WRL2.tmp": "v1"})


@test
def hard_links():
    """In a share without "force user", the others have none"""
    a = P.anna
    a.write("Unix", "f", b"1")
    h = a.open("Unix", "f")
    a.link_handle(h, "g")
    a.close(h)
    eq(files(f"{R}/Unix"), {"f": "1", "g": "1"})
    a.delete("Unix", "f")
    eq(files(f"{R}/Unix"), {"g": "1", f"{BIN}/f": "1"})
    srv(f"rm '{R}/Unix/{BIN}/f'")
    eq(files(f"{R}/Unix"), {"g": "1"})
    eq(stat(f"{R}/Unix/g", "%h"), "1", "links")


@test
def hard_link_over_a_file():
    a = P.anna
    a.write("Unix", "f", b"1")
    a.write("Unix", "g", b"2")
    h = a.open("Unix", "f")
    fails("COLLISION", a.link_handle, h, "g")
    a.link_handle(h, "g", True)
    fails("ACCESS_DENIED", a.link_handle, h, BIN, True)
    a.close(h)
    eq(files(f"{R}/Unix"), {"f": "1", "g": "1", f"{BIN}/g": "2"})


@test
def hard_link_over_itself():
    for share in ("Unix",):
        P.anna.write(share, "f", b"1")
        h = P.anna.open(share, "f")
        P.anna.link_handle(h, "f", True)
        P.anna.close(h)
        eq(files(f"{R}/{share}"), {"f": "1"})


# ---- Streams, attributes, overwriting --------------------------------------------------------


@test
def streams_and_attributes_move_along():
    a = P.anna
    a.write("Files", "f", b"1")
    a.write("Files", "f:note", b"stream")
    before = srv(f"getfattr -d -m - -e hex --absolute-names {R}/Files/f | tail -n +2")
    assert "DosStream.note" in before and "DOSATTRIB" in before, before
    a.delete("Files", "f")
    eq(srv(f"getfattr -d -m - -e hex --absolute-names '{R}/Files/{BIN}/f' | tail -n +2 | grep -v ^trusted.feather="), before)
    srv(f"mv '{R}/Files/{BIN}/f' {R}/Files/f")
    eq(a.read("Files", "f:note"), b"stream")


@test
def deleting_a_stream_keeps_the_file():
    a = P.anna
    for on_close in (False, True):
        a.write("Files", "f", b"1")
        a.write("Files", "f:note", b"stream")
        a.write("Files", "f:other", b"stay")
        a.delete("Files", "f:note", on_close)
        eq(files(f"{R}/Files"), {"f": "1"})
        fails("NOT_FOUND", a.read, "Files", "f:note")
        eq(a.read("Files", "f:other"), b"stay")


@test
def overwriting_is_not_deleting():
    a = P.anna
    for d in (OVERWRITE, OVERWRITE_IF, SUPERSEDE):
        a.write("Files", "f", b"old")
        a.write("Files", "f", b"new", d)
        eq(files(f"{R}/Files"), {"f": "new"})


# ---- Folders and names -----------------------------------------------------------------------


@test
def folders():
    a = P.anna
    a.mkdir("Files", "d")
    a.write("Files", "d/f", b"1")
    fails("NOT_EMPTY", a.delete, "Files", "d", False, DIRECTORY)
    eq(files(f"{R}/Files"), {"d/f": "1"})
    a.delete("Files", "d/f")
    a.delete("Files", "d", False, DIRECTORY)
    eq(names(f"{R}/Files"), [BIN, f"{BIN}/d", f"{BIN}/d/f"])


@test
def file_and_folder_with_the_same_name():
    a = P.anna
    a.write("Files", "n", b"file")
    a.delete("Files", "n")
    a.mkdir("Files", "n")
    a.write("Files", "n/f", b"1")
    a.delete("Files", "n/f")
    a.write("Files", "n/f", b"2")
    a.delete("Files", "n/f")
    a.delete("Files", "n", False, DIRECTORY)
    a.write("Files", "n", b"again")
    a.delete("Files", "n")
    eq(files(f"{R}/Files/{BIN}"), {"n": "file", "n (2)/f": "1", "n (2)/f (2)": "2", "n (3)": "again"})


@test
def names_that_differ_only_in_case():
    """Windows would take them for one file, show the same content for both and could delete the wrong one"""
    a = P.anna
    for i, n in enumerate(("Report.txt", "report.txt", "REPORT.TXT", "report.txt", "Ab", "aB", "x (2).c", "x.c", "X.c")):
        a.write("Files", n, str(i).encode())
        a.delete("Files", n)
    eq(files(f"{R}/Files/{BIN}"), {
        "Report.txt": "0", "report (2).txt": "1", "REPORT (3).TXT": "2", "report (4).txt": "3",
        "Ab": "4", "aB (2)": "5", "x (2).c": "6", "x.c": "7", "X (3).c": "8"})
    # Other letters than a to z need CONFIG_UNICODE, here as for everything else that ksmbd does
    clean("Files")
    a.write("Files", "Straße Ü.doc", b"1")
    try:
        a.read("Files", "straße ü.doc")
    except SmbError:
        print("   this kernel has no CONFIG_UNICODE")
    else:
        a.delete("Files", "Straße Ü.doc")
        a.write("Files", "straße ü.doc", b"2")
        a.delete("Files", "straße ü.doc")
        eq(files(f"{R}/Files/{BIN}"), {"Straße Ü.doc": "1", "straße ü (2).doc": "2"})
    # Replaced instead of deleted, and one that is in a folder
    clean("Files")
    a.mkdir("Files", "d")
    for i, n in enumerate(("d/Doc", "d/doc")):
        a.write("Files", n, str(i).encode())
        a.write("Files", "new", b"new")
        a.rename("Files", "new", n, True)
        a.delete("Files", f"{n}")
        srv(f"rm -f '{R}/Files/{BIN}/{n} (2)' '{R}/Files/{BIN}/{n} (3)'")
    got = names(f"{R}/Files/{BIN}/d")
    eq(len({n.lower() for n in got}), len(got), f"names {got}")


@test
def folders_that_differ_only_in_case():
    a = P.anna
    for d in ("Docs", "docs", "DOCS"):
        a.mkdir("Files", d)
        a.write("Files", f"{d}/f", d.encode())
        a.delete("Files", f"{d}/f")
        a.write("Files", f"{d}/{d}", d.encode())
        a.delete("Files", f"{d}/{d}")
        a.delete("Files", d, False, DIRECTORY)
    eq(files(f"{R}/Files/{BIN}"), {"Docs/f": "Docs", "Docs/f (2)": "docs", "Docs/f (3)": "DOCS", "Docs/Docs": "Docs",
                                   "Docs/docs (2)": "docs", "Docs/DOCS (3)": "DOCS"})
    # A folder with other rights is still not used, whatever the case
    a.mkdir("Unix", "Priv")
    a.write("Unix", "Priv/f", b"1")
    a.delete("Unix", "Priv/f")
    a.delete("Unix", "Priv", False, DIRECTORY)
    a.mkdir("Unix", "priv")
    srv(f"chmod 700 {R}/Unix/priv")
    a.write("Unix", "priv/f", b"2")
    a.delete("Unix", "priv/f")
    eq(files(f"{R}/Unix/{BIN}"), {"Priv/f": "1", "Priv (2)/f": "2"})
    eq(stat(f"{R}/Unix/{BIN}/Priv (2)", "%a"), stat(f"{R}/Unix/priv", "%a"))


@test
def long_names():
    a = P.anna
    todo = ["a" * 251 + ".txt", "b" * 255, "ä" * 125 + ".jpeg", "日本" * 42 + "xyz"]
    for n in todo:
        assert len(n.encode()) == 255, len(n.encode())
        for i in range(12):
            a.write("Files", n, str(i).encode())
            a.delete("Files", n)
    got = files(f"{R}/Files/{BIN}")
    eq(len(got), 12 * len(todo))
    for n in got:
        n.encode()  # fails if a character was cut in two
        assert len(n.encode()) <= 255
    eq(sum(n.endswith(".txt") for n in got), 12)
    eq(sum(n.endswith(".jpeg") for n in got), 12)
    eq(sorted(map(int, got.values())), sorted(list(range(12)) * len(todo)))


@test
def many_with_the_same_name():
    a = P.anna
    for i in range(300):
        a.write("Files", "same.txt", str(i).encode())
        a.delete("Files", "same.txt")
    want = {"same.txt"} | {f"same ({i}).txt" for i in range(2, 301)}
    eq(set(names(f"{R}/Files/{BIN}")), want)
    eq(srv(f"cd '{R}/Files/{BIN}' && cat * | wc -c").strip(), str(sum(len(str(i)) for i in range(300))))


@test
def path_too_long_for_the_bin():
    """The path still fits, but not with the name of the bin in front: goes into the bin itself"""
    part, depth = "d" * 200, 20
    path = "/".join([part] * depth)  # 4019 characters
    srv(f"cd {R}/Files && for i in $(seq {depth}); do mkdir {part} && chown files:files {part} && "
        f"chmod 775 {part} && cd {part}; done; echo deep > deep.txt; chown files deep.txt")
    P.anna.delete("Files", path + "/deep.txt")
    eq(files(f"{R}/Files/{BIN}"), {"deep.txt": "deep\n"})


# ---- Who may see what ------------------------------------------------------------------------


@test
def a_number_is_noted():
    """"Own (2)" for files from Own is not the same as "Own (2)" for files from a folder that has this name"""
    a = P.anna
    noted = lambda d: srv(f"getfattr --absolute-names --only-values -n trusted.feather-number '{R}/Unix/{BIN}/{d}' 2> /dev/null", check=False)

    def delete(place, name, mode):
        srv(f"mkdir -p '{R}/Unix/{place}' && chown --reference={R}/Unix '{R}/Unix/{place}' && chmod {mode} '{R}/Unix/{place}'")
        a.write("Unix", f"{place}/{name}", name.encode())
        a.delete("Unix", f"{place}/{name}")
    delete("Own", "1", 2775)
    delete("Own", "2", 2770)
    # The same rights as that one, but another place
    delete("Own (2)", "3", 2770)
    delete("Own", "4", 2770)
    delete("Own (2)", "5", 2770)
    delete("Own", "6", 2775)
    got = files(f"{R}/Unix/{BIN}")
    eq(got, {"Own/1": "1", "Own/6": "6", "Own (2)/2": "2", "Own (2)/4": "4", "Own (2) (2)/3": "3", "Own (2) (2)/5": "5"})
    eq([noted(d) for d in ("Own", "Own (2)", "Own (2) (2)")], ["", "1", "1"])
    # Real first, then one that needs a number
    clean("Unix")
    delete("Own (2)", "1", 2770)
    delete("Own", "2", 2775)
    delete("Own", "3", 2770)
    eq(files(f"{R}/Unix/{BIN}"), {"Own (2)/1": "1", "Own/2": "2", "Own (3)/3": "3"})
    eq([noted(d) for d in ("Own", "Own (2)", "Own (3)")], ["", "", "1"])
    # Nobody can see or make up the note
    got = a.query_ea("Unix", "Own") if hasattr(a, "query_ea") else b""
    assert b"feather" not in got


@test
def private_folder_stays_private():
    a = P.anna
    a.mkdir("Unix", "p")
    a.mkdir("Unix", "p/q")
    srv(f"chmod 700 {R}/Unix/p")
    # marc puts an open folder with the same name in place first
    srv(f"install -d -o marc -g marc -m 0777 '{R}/Unix/{BIN}/p'")
    a.write("Unix", "p/q/secret", b"1")
    srv(f"chmod 644 {R}/Unix/p/q/secret")
    a.delete("Unix", "p/q/secret")
    eq(files(f"{R}/Unix/{BIN}"), {"p (2)/q/secret": "1"})
    for d in ("p", "p/q"):
        eq(stat(f"{R}/Unix/{BIN}/{d.replace('p', 'p (2)', 1)}", "%U %G %a"), stat(f"{R}/Unix/{d}", "%U %G %a"))
    # The folder gets new permissions later: the old one in the bin is not used any more
    srv(f"chmod 750 {R}/Unix/p")
    a.write("Unix", "p/q/other", b"2")
    a.delete("Unix", "p/q/other")
    eq(files(f"{R}/Unix/{BIN}"), {"p (2)/q/secret": "1", "p (3)/q/other": "2"})


@test
def access_lists_are_copied():
    a = P.anna
    srv(f"install -d -o anna -g family -m 2770 {R}/Unix/l && setfacl -m u:990:r-x,g:1002:--- "
        f"-d -m u:marc:rwx,o::--- {R}/Unix/l")
    a.write("Unix", "l/f", b"1")
    a.delete("Unix", "l/f")
    a.write("Unix", "l/f", b"1")
    a.delete("Unix", "l/f")
    acl = lambda p: srv(f"getfacl -cpE '{p}'")
    eq(acl(f"{R}/Unix/{BIN}/l"), acl(f"{R}/Unix/l"))
    eq(names(f"{R}/Unix/{BIN}"), ["l", "l/f", "l/f (2)"])


@test
def windows_access_lists_are_copied():
    a = P.anna
    a.mkdir("Acl", "w")
    a.write("Acl", "w/f", b"1")
    nt = lambda p: srv(f"getfattr -n security.NTACL -e hex --absolute-names '{p}' | tail -n +2")
    assert "0x" in nt(f"{R}/Acl/w")
    a.delete("Acl", "w/f")
    a.write("Acl", "w/f", b"2")
    a.delete("Acl", "w/f")
    eq(nt(f"{R}/Acl/{BIN}/w"), nt(f"{R}/Acl/w"))
    eq(files(f"{R}/Acl/{BIN}"), {"w/f": "1", "w/f (2)": "2"})


@test
def not_allowed_to_delete():
    a, m = P.anna, P.marc
    a.write("Mixed", "f", b"1")
    a.write("Mixed", "g", b"2")
    for on_close in (False, True):
        fails("ACCESS_DENIED", m.delete, "Mixed", "f", on_close)
    fails("ACCESS_DENIED", m.rename, "Mixed", "f", "g", True)
    a.delete("Mixed", "f")
    eq(files(f"{R}/Mixed"), {"g": "2", f"{BIN}/f": "1"})
    # UNIX permissions: a folder of anna that marc may read, and a sticky one
    a.mkdir("Unix", "ro")
    a.write("Unix", "ro/f", b"1")
    srv(f"chmod 755 {R}/Unix/ro; install -d -o root -g family -m 3775 {R}/Unix/sticky; "
        f"echo 1 > {R}/Unix/sticky/f; chown anna {R}/Unix/sticky/f")
    for n in ("ro/f", "sticky/f"):
        for on_close in (False, True):
            fails(("ACCESS_DENIED", "SHARING_VIOLATION"), m.delete, "Unix", n, on_close)
    eq(sorted(files(f"{R}/Unix")), ["ro/f", "sticky/f"])


@test
def no_access_to_a_folder():
    """The names of all shares may be seen, but nothing in them"""
    a, m = P.anna, P.marc
    a.write("Anna", "private.txt", b"secret")
    for share in ("Anna",):
        fails(("ACCESS_DENIED", "BAD_SHARE"), Client("marc").tree, share)
        for cmd in ("ls", "get private.txt /dev/null", "put /etc/hostname x", "del private.txt", "mkdir d",
                    "rename private.txt y", f'ls "{BIN}/*"'):
            code, out = smbclient("marc", share, cmd)
            assert code != 0 and "NT_STATUS_ACCESS_DENIED" in out, (cmd, out)
    # Requests that use the numbers of anna's open folder and file
    tree, fid = a.open("Anna", "private.txt", READ)
    fails(("ACCESS_DENIED", "FILE_CLOSED", "INVALID_HANDLE", "BAD_SHARE", "0xc00000c9", "INVALID_PARAMETER"),
          smb(m.c.read), tree, fid, 0, 100)
    a.close((tree, fid))
    # Reading is not changing
    a.write("Mixed", "f", b"1")
    eq(m.read("Mixed", "f"), b"1")
    for fn, args in ((m.write, ("f", b"2")), (m.write, ("new", b"2")), (m.mkdir, ("d",)),
                     (m.rename, ("f", "g")), (m.delete, ("f",))):
        fails("ACCESS_DENIED", fn, "Mixed", *args)
    # Unknown people and wrong passwords
    for who, pw in (("nobody", ""), ("guest", ""), ("eve", "x"), ("marc", "wrong"), ("", "")):
        for share in ("Anna", "Mixed"):
            try:
                Client(who, pw).tree(share)
            except (SmbError, Exception):
                continue
            raise AssertionError(f"{who!r} got into {share}")
    eq(files(f"{R}/Mixed"), {"f": "1"})
    eq(files(f"{R}/Files"), {"private.txt": "secret"})


# ---- When it cannot work ---------------------------------------------------------------------


@test
def cannot_be_moved():
    a = P.anna
    a.write("Files", "f", b"1")
    srv(f"chattr +i {R}/Files/f")
    for on_close in (False, True):
        fails(("ACCESS_DENIED", "SHARING_VIOLATION"), a.delete, "Files", "f", on_close)
    srv(f"chattr -i {R}/Files/f; chattr +i '{R}/Files/{BIN}'")
    try:
        a.mkdir("Files", "d")
        a.write("Files", "d/f", b"2")
        for n in ("f", "d/f"):
            for on_close in (False, True):
                fails("ACCESS_DENIED", a.delete, "Files", n, on_close)
    finally:
        srv(f"chattr -i '{R}/Files/{BIN}'")
    eq(files(f"{R}/Files"), {"f": "1", "d/f": "2"})


@test
def another_file_system():
    a = P.anna
    a.write("Cross", "other/f", b"1")
    a.write("Cross", "f", b"2")
    for on_close in (False, True):
        fails("ACCESS_DENIED", a.delete, "Cross", "other/f", on_close)
    a.delete("Cross", "f")
    eq(files(f"{R}/Cross"), {"other/f": "1", f"{BIN}/f": "2"})
    srv(f"rm {R}/Cross/other/f '{R}/Cross/{BIN}/f'")


@test
def full_disk():
    """Deleting must work on a full disk, and deleting from the bin must give the space back"""
    a, base = P.anna, "/srv/small/Files"
    clean(base)
    a.mkdir("Small", "d")
    for i in range(5):
        a.mkdir("Small", f"d/{i}")
        a.write("Small", f"d/{i}/big", bytes([48 + i]) * 60000)
        srv(f"yes {i} | head -c 500000 >> {base}/d/{i}/big")
    srv(f"cat /dev/zero > {base}/fill; sync; cat /dev/zero >> {base}/fill; sync", check=False)
    srv(f"i=0; while echo x > {base}/s$i; do i=$((i+1)); done 2>/dev/null; sync", check=False)
    free = lambda: int(srv("stat -f -c %a /srv/small"))
    eq(free(), 0, "free blocks")
    sizes = srv(f"cd {base} && md5sum d/*/big | sort")
    for i in range(5):
        a.delete("Small", f"d/{i}/big", i % 2)
    eq([n for n in files(f"{base}/d")], [])
    got = srv(f"cd '{base}/{BIN}' && find . -type f -exec md5sum {{}} + | cut -c1-32 | sort")
    eq(got.split(), sorted(l.split()[0] for l in sizes.splitlines()))
    print("   in the bin:", names(f"{base}/{BIN}"))
    for n in srv(f"cd '{base}/{BIN}' && find . -type f -printf '%P\\n'").splitlines():
        got = mark(f"{base}/{BIN}/{n}")
        assert got is None or got[0] == NUMBER["anna"], f"{n}: {got}"
    srv(f"rm -r '{base}/{BIN}'/*; sync")
    assert free() > 2000, f"no space was freed: {free()}"
    # No inodes left: no folder can be made, but files can still be moved
    clean(base)
    a.mkdir("Small", "e")
    a.write("Small", "e/f", b"1")
    srv(f"mkdir {base}/many; i=0; while : > {base}/many/$i; do i=$((i+1)); done 2>/dev/null; sync", check=False)
    a.delete("Small", "e/f")
    eq(files(f"{base}/{BIN}"), {"f": "1"})
    clean(base)


@test
def full_disk_does_not_open_private_folders():
    base = "/srv/small/Files"
    clean(base)
    P.anna.mkdir("Small", "p")
    P.anna.write("Small", "p/f", b"1")
    srv(f"chmod 700 {base}/p; mkdir {base}/many; i=0; while : > {base}/many/$i; do i=$((i+1)); done 2>/dev/null; sync",
        check=False)
    for on_close in (False, True):
        fails("DISK_FULL", P.anna.delete, "Small", "p/f", on_close)
    eq(files(f"{base}/p"), {"f": "1"})
    clean(base)


@test
def other_file_systems():
    for share, base in (("Xfs", "/srv/xfs/Files"), ("Vfat", "/srv/vfat/Files")):
        if "yes" not in srv(f"grep -q ' {base[:-6]} ' /proc/mounts && echo yes", check=False):
            print("   not there:", share)
            continue
        clean(base)
        a = P.anna
        a.mkdir(share, "d")
        for i in range(3):
            a.write(share, "d/f.txt", str(i).encode())
            a.delete(share, "d/f.txt", i % 2)
        a.write(share, "d/g", b"old")
        a.write(share, "new", b"new")
        a.rename(share, "new", "d/g", True)
        eq(files(base), {f"{BIN}/d/f.txt": "0", f"{BIN}/d/f (2).txt": "1", f"{BIN}/d/f (3).txt": "2",
                         f"{BIN}/d/g": "old", "d/g": "new"}, share)
        clean(base)


# ---- A bin that clients see -------------------------------------------------------------------


@visible
def delete_in_the_bin_is_final_():
    a = P.anna
    a.mkdir("Files", "d")
    for on_close in (False, True):
        a.write("Files", "d/f", b"1")
        a.delete("Files", "d/f", on_close)
        eq(files(f"{R}/Files/{BIN}"), {"d/f": "1"})
        a.delete("Files", f"{BIN}/d/f", on_close)
        eq(files(f"{R}/Files"), {})
    # The name does not have to be written the same way
    a.write("Files", "g", b"1")
    a.delete("Files", "g")
    a.delete("Files", f"{BIN.upper()}/G")
    eq(files(f"{R}/Files"), {})


@visible
def deltree_():
    """What Explorer does with a folder: delete the files, then the empty folders"""
    a, want = P.anna, {}
    for d in ("t", "t/one", "t/one/two", "t/empty"):
        a.mkdir("Files", d)
    for i in range(30):
        n = ("t", "t/one", "t/one/two")[i % 3] + f"/f{i}"
        want[n] = f"content {i}"
        a.write("Files", n, want[n].encode())
    code, out = smbclient("anna", "Files", "deltree t")
    assert code == 0 and "NT_STATUS" not in out, out
    eq(files(f"{R}/Files/{BIN}"), want)
    eq([n for n in names(f"{R}/Files") if not n.startswith(BIN)], [])
    # Emptying the bin in the same way really deletes everything, but the bin stays
    code, out = smbclient("anna", "Files", f'deltree "{BIN}/t"')
    eq(names(f"{R}/Files"), [BIN])


@visible
def the_bin_itself_is_protected_():
    a = P.anna
    fails("ACCESS_DENIED", a.delete, "Files", BIN)
    fails("ACCESS_DENIED", a.delete, "Files", BIN, True)
    fails("ACCESS_DENIED", a.rename, "Files", BIN, "other")
    a.mkdir("Files", "d")
    fails(("ACCESS_DENIED", "COLLISION"), a.rename, "Files", "d", BIN, True)
    eq(names(f"{R}/Files"), [BIN, "d"])


@visible
def deleted_by_two_people_():
    """Two handles that were open outside of the bin never add up to a real delete"""
    a = P.anna
    a.write("Files", "f", b"1")
    h = a.open("Files", "f")
    srv(f"mv {R}/Files/f '{R}/Files/{BIN}/f'")  # what marc's delete does
    a.mark(h)
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/f": "1"})
    # Opened in the bin and restored in the meantime: moved again, not destroyed
    h = a.open("Files", f"{BIN}/f")
    srv(f"mv '{R}/Files/{BIN}/f' {R}/Files/g")
    a.mark(h)
    a.close(h)
    eq(files(f"{R}/Files"), {f"{BIN}/g": "1"})


@visible
def others_see_the_bin_change_():
    """marc has the folder in the bin open and may cache it (a directory lease): he must be told"""
    a, m = P.anna, Client("marc", dialect=0x300)
    a.mkdir("Files", "d")
    a.write("Files", "d/f", b"1")
    a.delete("Files", "d/f")
    for name in (f"{BIN}/d", BIN):
        h = m.lease_folder("Files", name)
        eq(h[2], 3, "lease state")  # read and handle caching
        a.write("Files", "d/f", b"2")
        a.write("Files", "f", b"2")
        ack = m.answer_lease_breaks()
        a.delete("Files", "d/f" if name != BIN else "f")
        assert ack(), f"no news about {name}"
        m.close_folder(h)


@visible
def rename_over_a_file_():
    a = P.anna
    a.mkdir("Files", "d")
    a.write("Files", "d/doc", b"old")
    a.write("Files", "new", b"new")
    fails("COLLISION", a.rename, "Files", "new", "d/doc")
    eq(files(f"{R}/Files"), {"d/doc": "old", "new": "new"})
    code, out = smbclient("anna", "Files", "rename new d/doc -f")
    assert code == 0 and "NT_STATUS" not in out, out
    eq(files(f"{R}/Files"), {"d/doc": "new", f"{BIN}/d/doc": "old"})
    eq(stat(f"{R}/Files/{BIN}/d/doc", "%h"), "1", "links")
    # In the bin, a file is replaced for good
    a.write("Files", "x", b"3")
    a.rename("Files", "x", f"{BIN}/d/doc", True)
    eq(files(f"{R}/Files"), {"d/doc": "new", f"{BIN}/d/doc": "3"})


@visible
def move_in_and_out_by_hand_():
    a = P.anna
    a.write("Files", "f", b"1")
    a.rename("Files", "f", f"{BIN}/f")
    a.write("Files", "g", b"2")
    a.rename("Files", f"{BIN}/f", "g", True)
    eq(files(f"{R}/Files"), {"g": "1", f"{BIN}/g": "2"})


@visible
def hard_links_():
    """In a share without "force user", the others have none"""
    a = P.anna
    a.write("Unix", "f", b"1")
    h = a.open("Unix", "f")
    a.link_handle(h, "g")
    a.close(h)
    eq(files(f"{R}/Unix"), {"f": "1", "g": "1"})
    a.delete("Unix", "f")
    eq(files(f"{R}/Unix"), {"g": "1", f"{BIN}/f": "1"})
    a.delete("Unix", f"{BIN}/f")
    eq(files(f"{R}/Unix"), {"g": "1"})
    eq(stat(f"{R}/Unix/g", "%h"), "1", "links")


@visible
def hard_link_over_a_file_():
    a = P.anna
    a.write("Unix", "f", b"1")
    a.write("Unix", "g", b"2")
    h = a.open("Unix", "f")
    fails("COLLISION", a.link_handle, h, "g")
    a.link_handle(h, "g", True)
    fails("ACCESS_DENIED", a.link_handle, h, BIN, True)
    a.close(h)
    eq(files(f"{R}/Unix"), {"f": "1", "g": "1", f"{BIN}/g": "2"})


@visible
def streams_and_attributes_move_along_():
    a = P.anna
    a.write("Files", "f", b"1")
    a.write("Files", "f:note", b"stream")
    before = srv(f"getfattr -d -m - -e hex --absolute-names {R}/Files/f | tail -n +2")
    assert "DosStream.note" in before and "DOSATTRIB" in before, before
    a.delete("Files", "f")
    eq(srv(f"getfattr -d -m - -e hex --absolute-names '{R}/Files/{BIN}/f' | tail -n +2 | grep -v ^trusted.feather="), before)
    eq(a.read("Files", f"{BIN}/f:note"), b"stream")


@visible
def private_folder_stays_private_():
    a, m = P.anna, P.marc
    a.mkdir("Unix", "p")
    a.mkdir("Unix", "p/q")
    srv(f"chmod 700 {R}/Unix/p")
    # marc puts an open folder with the same name in place first
    srv(f"install -d -o marc -g marc -m 0777 '{R}/Unix/{BIN}/p'")
    a.write("Unix", "p/q/secret", b"1")
    srv(f"chmod 644 {R}/Unix/p/q/secret")
    a.delete("Unix", "p/q/secret")
    eq(files(f"{R}/Unix/{BIN}"), {"p (2)/q/secret": "1"})
    for d in ("p", "p/q"):
        eq(stat(f"{R}/Unix/{BIN}/{d.replace('p', 'p (2)', 1)}", "%U %G %a"), stat(f"{R}/Unix/{d}", "%U %G %a"))
    fails(("ACCESS_DENIED", "INVALID_PARAMETER", "NAME_INVALID"), m.open, "Unix", f"{BIN}/p (2)", READ)
    fails(("ACCESS_DENIED", "INVALID_PARAMETER", "NAME_INVALID", "PATH_NOT_FOUND"), m.read, "Unix",
          f"{BIN}/p (2)/q/secret")
    code, out = smbclient("marc", "Unix", f'cd "{BIN}/p (2)"', "ls")
    assert "NT_STATUS" in out and "secret" not in out, out
    eq(a.read("Unix", f"{BIN}/p (2)/q/secret"), b"1")
    # The folder gets new permissions later: the old one in the bin is not used any more
    srv(f"chmod 750 {R}/Unix/p")
    a.write("Unix", "p/q/other", b"2")
    a.delete("Unix", "p/q/other")
    eq(files(f"{R}/Unix/{BIN}"), {"p (2)/q/secret": "1", "p (3)/q/other": "2"})


@visible
def not_allowed_to_delete_():
    a, m = P.anna, P.marc
    a.write("Mixed", "f", b"1")
    a.write("Mixed", "g", b"2")
    for on_close in (False, True):
        fails("ACCESS_DENIED", m.delete, "Mixed", "f", on_close)
    fails("ACCESS_DENIED", m.rename, "Mixed", "f", "g", True)
    a.delete("Mixed", "f")
    fails("ACCESS_DENIED", m.delete, "Mixed", f"{BIN}/f")
    eq(files(f"{R}/Mixed"), {"g": "2", f"{BIN}/f": "1"})
    # UNIX permissions: a folder of anna that marc may read, and a sticky one
    a.mkdir("Unix", "ro")
    a.write("Unix", "ro/f", b"1")
    srv(f"chmod 755 {R}/Unix/ro; install -d -o root -g family -m 3775 {R}/Unix/sticky; "
        f"echo 1 > {R}/Unix/sticky/f; chown anna {R}/Unix/sticky/f")
    for n in ("ro/f", "sticky/f"):
        for on_close in (False, True):
            fails(("ACCESS_DENIED", "SHARING_VIOLATION"), m.delete, "Unix", n, on_close)
    eq(sorted(files(f"{R}/Unix")), ["ro/f", "sticky/f"])


@visible
def other_letters_():
    """What clients see of the bin, they can use"""
    a = P.anna
    a.write("Files", "f", b"1")
    a.delete("Files", "f")
    assert BIN in smbclient("anna", "Files", "ls")[1]
    eq(a.read("Files", f"{BIN.upper()}/F"), b"1")


@test
def a_folder_that_only_looks_like_it():
    """The same name in other letters is a folder like any other, also beside a hidden bin. Without a bin, the name itself is one, too"""
    a, like = P.anna, "RECYCLE bin"
    for share in ("Files", "NoBin"):
        srv(f"install -d -o 990 -g 990 -m 775 '{R}/{share}/{like}/sub'; echo mine > '{R}/{share}/{like}/doc'; chown -R 990:990 '{R}/{share}/{like}'")
        assert like in smbclient("anna", share, "ls")[1], share
        eq(a.read(share, f"{like}/doc"), b"mine\n")
        a.write(share, f"{like}/new", b"2")
        a.delete(share, f"{like}/new")
        a.rename(share, like, "Old things")
        eq(a.read(share, "Old things/doc"), b"mine\n")
    assert files(f"{R}/Files/{BIN}") == {f"{like}/new": "2"}
    a.mkdir("NoBin", BIN)
    a.write("NoBin", f"{BIN}/x", b"1")
    assert BIN in smbclient("anna", "NoBin", "ls")[1]
    eq(a.read("NoBin", f"{BIN}/x"), b"1")


def main():
    wanted = sys.argv[1:]
    bad = []
    srv("dmesg -C")
    for t in TESTS:
        if wanted and not any(w in t.__name__ for w in wanted):
            continue
        clean()
        try:
            t()
            problems = kernel_problems()
            assert not problems, "kernel log: " + "\n".join(problems[:10])
            print("ok    ", t.__name__, flush=True)
        except Exception as e:
            bad.append(t.__name__)
            print("FAILED", t.__name__, "-", e, flush=True)
            if not isinstance(e, (AssertionError, RuntimeError, SmbError)):
                traceback.print_exc(limit=-3)
            srv("dmesg -C")
            P.__dict__.clear()
    clean()
    print(f"{len(bad)} failed: {' '.join(bad)}" if bad else "All tests passed")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
