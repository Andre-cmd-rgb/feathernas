#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Somebody goes back to a kernel without patches 19 and 20 and later to the new one again. run.sh restarts the machine in between.

new:   anna and marc delete things
old:   the bin is a folder again and all is there. marc takes a file of anna out and deletes it again
again: nothing is lost, and nobody is named for what somebody else has done"""

import sys

from smbtest import *

BASE = "/srv/ext4/Files"


def number(name):
    out = srv(f"getfattr --absolute-names --only-values -n trusted.feather {q(f'{BASE}/{BIN}/{name}')} 2> /dev/null | od -An -tx1 | tr -d ' \\n'", check=False).strip()
    return out and struct.unpack(">III", bytes.fromhex(out))


def content():
    return dict(l.split(" ", 1) for l in srv(f"cd {q(BASE)} && find . -type f -printf '%f ' -exec cat {{}} \\; -exec echo \\;").splitlines())


def new():
    srv(f"cd {BASE} && find . -mindepth 1 -maxdepth 1 ! -name '{BIN}' -exec rm -rf {{}} + ; rm -rf '{BIN}'/*; setfattr -n trusted.feather-hidden -v 1 '{BIN}'")
    for who in PEOPLE:
        c = Client(who)
        c.mkdir("Files", who)
        for i in range(3):
            c.write("Files", f"{who}/{who}{i}", f"{who} {i}".encode())
            c.delete("Files", f"{who}/{who}{i}")
    assert BIN not in smbclient("anna", "Files", "ls")[1].replace(f"{BIN}/", "")
    srv("sync")


def old():
    marc = Client("marc")
    code, out = smbclient("marc", "Files", f'cd "{BIN}"', "recurse", "ls")
    assert code == 0 and all(f"{p}{i}" in out for p in PEOPLE for i in range(3)), out
    assert marc.read("Files", f"{BIN}/anna/anna0") == b"anna 0"
    marc.rename("Files", f"{BIN}/anna/anna0", "anna/anna0")
    # Not in the same minute: nobody restarts two times in it
    time.sleep(1)
    srv("date -s @$(($(date +%s) + 300)); true")
    marc.delete("Files", "anna/anna0")
    marc.write("Files", "marc/only-old", b"x")
    marc.delete("Files", "marc/only-old")
    srv("sync")


def again():
    want = {f"{p}{i}": f"{p} {i}" for p in PEOPLE for i in range(3)} | {"only-old": "x"}
    assert content() == want, content()
    out = smbclient("anna", "Files", "ls")[1]
    assert BIN not in out, out
    assert number("anna/anna1")[0] == 1500000001 and number("marc/marc1")[0] == 1600000002
    assert not number("marc/only-old")
    # The note of anna is still there, but it was written long before the file got its last time. So it does not count
    who, _, at = number("anna/anna0")
    ctime = int(srv(f"stat -c %Z '{BASE}/{BIN}/anna/anna0'"))
    assert who == 1500000001 and ctime - at > 100, (who, at, ctime)


if __name__ == "__main__":
    {"new": new, "old": old, "again": again}[sys.argv[1]]()
    print("ok    ", sys.argv[1])
