#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Directories with rules while everything moves: does somebody without access ever see a byte?

Usage: stress_rules.py [seconds] [workers]     needs the machine from vm.sh

Secret files are only ever made in a folder that is closed for marc. marc renames and moves the folders above it, anna
deletes, restores and moves things in it, and root changes the rules of another folder all the time. marc and tv read
whatever they can open, by names and with handles that they keep."""
import random
import sys
import threading
import time

import smbtest as S
from smbtest import SmbError, kernel_problems, srv
from test_rules import DATA, GID, OWNER, Client, make, q, rule

SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 60
WORKERS = int(sys.argv[2]) if len(sys.argv) > 2 else 6
SECRET, LOOK = b"SECRET" * 20, b"LOOK" * 30
TOPS = ["T1", "T2", "T3"]
found, broken, done = [], [], {}
end = 0.0


def loop(name, who, act):
    """Repeats act until the time is over. Errors of the file system are normal here, others are not"""
    rnd = random.Random(name)
    c = Client(who)
    n = ok = 0
    while time.time() < end and not found:
        n += 1
        try:
            act(c, rnd)
            ok += 1
        except SmbError:
            pass
        except Exception as e:  # noqa: BLE001
            broken.append(f"{name}: {type(e).__name__}: {e}")
            if len(broken) > 20:
                return
            c = Client(who)
    done[name] = (n, ok)


def places(rnd):
    """Where the closed folder may be just now"""
    t = rnd.choice(TOPS)
    return rnd.choice([f"{t}/Closed", f"{t}/sub/Closed", f"{t}/moved/Closed", f"{S.BIN}/{t}/Closed", f"{S.BIN}/{t}/sub/Closed"])


def seen(who, data, name):
    if b"SECRET" in data:
        found.append(f"{who} has read a secret file as {name}")


held = []


def snoop(c, rnd):
    name = f"{places(rnd)}/{rnd.choice(['', 'in/'])}s{rnd.randrange(6)}"
    h = c.open("Rules", name, rnd.choice([S.READ, 0x2000000, S.READ | S.WRITE]))
    held.append(name)
    try:
        for _ in range(3):
            seen(c.user, c.pread(h), name)
    finally:
        c.close(h)


def move(c, rnd):
    """marc, who may change everything around the closed folder"""
    t, u = rnd.choice(TOPS), rnd.choice(TOPS)
    old, new = rnd.choice([(f"{t}/sub", f"{t}/moved"), (f"{t}/moved", f"{t}/sub"), (t, "Tx"), ("Tx", t), (f"{t}/sub", f"{u}/sub"),
                           (f"{t}/Closed", "Mine"), (f"{t}/sub/Closed", f"{u}/open")])
    c.rename("Rules", old, new)
    if new.startswith("Mine") or new.endswith("open"):
        found.append(f"marc has moved a closed folder: {old} to {new}")


def link(c, rnd):
    """marc tries to get a second name for a secret file"""
    h = c.open("Rules", f"{places(rnd)}/s{rnd.randrange(6)}", 0x80)
    try:
        c.link_handle(h, f"T1/link{rnd.randrange(9)}", True)
        found.append("marc has made a link to a secret file")
    finally:
        c.close(h)


def work(c, rnd):
    """anna, who may change everything"""
    p = places(rnd)
    if p.startswith(S.BIN):
        # Clients do not see the bin, the page puts things back
        srv(f"cd {DATA}/Rules && mv -nT '{p}/s{rnd.randrange(6)}' {rnd.choice(TOPS)}/Closed/s{rnd.randrange(6)}", check=False)
        return
    name = f"{p}/{rnd.choice(['', 'in/'])}s{rnd.randrange(6)}"
    a = rnd.random()
    if a < 0.5:
        # Exclusive, so that this never writes into a file somewhere else
        h = c.open("Rules", name, S.READ | S.WRITE, S.OPEN_IF, S.NOT_DIRECTORY)
        c.pwrite(h, SECRET)
        c.close(h)
    elif a < 0.8:
        c.delete("Rules", name, rnd.random() < 0.5)
    elif a < 0.9:
        c.rename("Rules", name, name + "x")
        c.rename("Rules", name + "x", name, True)
    else:
        c.rename("Rules", p, places(rnd))


def switch(c, rnd):
    """root changes the rules of Turn. The files in it have the rule in their content"""
    who = rnd.choice(["marc", "tv"])
    p = q(f"{DATA}/Rules/Turn")
    acl = f"u::rwx,g::---,g:{GID['anna']}:rwx,g:{GID[who]}:r-x,g:{OWNER}:rwx,m::rwx,o::---"
    srv(f"setfacl --set {acl} {p}")
    time.sleep(rnd.random() / 5)


def look(c, rnd):
    """Who may only look never writes"""
    h = c.open("Rules", f"Turn/{rnd.choice(['', 'in/'])}l{rnd.randrange(4)}", 0x2000000)
    try:
        c.pread(h)
        c.pwrite(h, b"x")
        found.append(f"{c.user} has written a file that is only to look at")
    finally:
        c.close(h)


def main():
    global end
    srv(f"rm -rf {DATA}/Rules/[!R]*; setfattr -n trusted.feather-hidden -v 1 '{DATA}/Rules/{S.BIN}'; dmesg -C", check=False)
    for t in TOPS:
        for d in (f"{t}/Closed", f"{t}/sub/Closed"):
            make(f"Rules/{d}", "in/x")
            rule(f"Rules/{d}", anna="write")
    make("Rules/Turn", "l0", "l1", "l2", "l3", "in/l0", "in/l1", "in/l2", "in/l3")
    srv(f"for f in {DATA}/Rules/Turn/l? {DATA}/Rules/Turn/in/l?; do printf {LOOK.decode()} > $f; done")
    rule("Rules/Turn", anna="write", marc="read")
    end = time.time() + SECONDS
    # The server takes 8 connections from one address by default; this machine has no such limit
    jobs = [("work", "anna", work), ("snoop", "marc", snoop), ("move", "marc", move), ("snoop tv", "tv", snoop),
            ("look", "marc", look), ("link", "marc", link), ("look tv", "tv", look), ("switch", "anna", switch)]
    threads = [threading.Thread(target=loop, args=(f"{n} {i}", who, act))
               for i in range(max(1, WORKERS // 6)) for n, who, act in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for n, (tries, ok) in sorted(done.items()):
        print(f"{n:12} {tries:6} tries, {ok:6} worked")
    changed = srv(f"cd {DATA}/Rules/Turn && for f in l? in/l?; do [ \"$(cat $f)\" = {LOOK.decode()} ] || echo $f; done")
    if changed:
        found.append(f"files in Turn have changed: {changed}")
    # No secret file outside a closed folder, and every closed folder still is one
    out = srv(f"cd {DATA}/Rules && grep -rl SECRET . | grep -v '/Closed\\( ([0-9]*)\\)\\?/' ; find . -name 'Closed*' -type d ! -user root", check=False)
    if out.strip():
        found.append(f"not closed: {out}")
    n = int(srv(f"cd {DATA}/Rules && grep -rl SECRET . | wc -l"))
    print(f"{n} secret files in the end, opened by somebody who should not: {len(held)}")
    if not n:
        broken.append("there was nothing to protect")
    for line in found + broken[:5] + kernel_problems()[:20]:
        print("WRONG", line)
    ok = not found and not broken and not held and not kernel_problems()
    print("ALL RIGHT" if ok else "FAILED")
    return not ok


if __name__ == "__main__":
    sys.exit(main())
