#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Many people delete, rename, replace and write the same few names at once.

Usage: stress_recycle.py [seconds] [workers] [share]

Every file gets content that exists only once. In the end each of them must be found, in the share or
in its recycle bin, unless somebody has deleted or replaced it in the bin. Nothing else may vanish."""

import multiprocessing as mp
import os
import random
import sys
import time

from smbtest import *

SHARE = sys.argv[3] if len(sys.argv) > 3 else "Files"
PATH = {"Small": "/srv/small/Files", "Xfs": "/srv/xfs/Files"}.get(SHARE, f"/srv/ext4/{SHARE}")
NAMES = ["a.txt", "b.txt", "c", "d/a.txt", "d/b.txt", "e/f/a.txt", "e/f/c"]
DIRS = ["d", "e", "e/f"]
EXPECTED = {"0xc00000bb",  # hard links, not supported in shares with "force user"
            "ACCESS_DENIED", "NOT_FOUND", "NAME_INVALID", "PATH_NOT_FOUND", "COLLISION", "SHARING_VIOLATION",
            "DELETE_PENDING", "NOT_EMPTY", "INVALID_PARAMETER", "INVALID_HANDLE", "DISK_FULL", "FILE_CLOSED"}


def worker(n, seconds, logdir):
    rnd = random.Random(n * 7919 + int(os.environ.get("SEED", "1")))
    c = Client(PEOPLE[n % 2])
    log = open(f"{logdir}/{n}.log", "w", buffering=1)
    count, errors, serial = {}, {}, 0
    end = time.time() + seconds

    def new_file():
        """A file with new content under a name nobody else uses"""
        nonlocal serial
        serial += 1
        token, name = f"T{n}-{serial}", f"new-{n}-{serial}.tmp"
        h = c.open(SHARE, name, READ | WRITE | DELETE, CREATE, NOT_DIRECTORY)
        try:
            c.pwrite(h, (token + "\n").encode())
        finally:
            c.close(h)
        print("made", token, file=log)
        return name, token

    def replace():
        name, _ = new_file()
        try:
            c.rename(SHARE, name, rnd.choice(NAMES), True)
        except SmbError:
            c.delete(SHARE, name)
            raise

    def place():
        name, _ = new_file()
        try:
            c.rename(SHARE, name, rnd.choice(NAMES))
        except SmbError:
            c.delete(SHARE, name, True)
            raise

    def link():
        name, _ = new_file()
        h = c.open(SHARE, name)
        try:
            c.link_handle(h, rnd.choice(NAMES), rnd.random() < 0.7)
        finally:
            c.close(h)
            c.delete(SHARE, name)

    def delete():
        c.delete(SHARE, rnd.choice(NAMES), rnd.random() < 0.5)

    def slow_delete():
        """Keep the file open for a while, so that others get in between"""
        h = c.open(SHARE, rnd.choice(NAMES), READ | DELETE)
        time.sleep(rnd.random() * 0.02)
        try:
            c.mark(h)
            if rnd.random() < 0.2:
                c.mark(h, False)
        finally:
            c.close(h)

    def move():
        c.rename(SHARE, rnd.choice(NAMES), rnd.choice(NAMES), rnd.random() < 0.6)

    def move_folder():
        a, b = rnd.choice(DIRS), rnd.choice(DIRS + ["x", "d/y"])
        c.rename(SHARE, a, b)
        time.sleep(rnd.random() * 0.02)
        c.rename(SHARE, b, a)

    def folder():
        d = rnd.choice(DIRS)
        try:
            c.mkdir(SHARE, d)
        except SmbError:
            c.delete(SHARE, d, rnd.random() < 0.5, DIRECTORY)
            c.mkdir(SHARE, d)

    def read():
        c.read(SHARE, rnd.choice(NAMES))

    def on_the_page(old, new):
        """The page does this on the NAS itself, clients do not see the bin"""
        return srv(f"cd '{PATH}' && mv -nT '{old}' '{new}' 2> /dev/null && cat '{new}' 2> /dev/null", check=False).strip()

    def empty_bin():
        """Really delete something: say so before"""
        away = f"{PATH}/../away-{n}"
        token = on_the_page(f"{BIN}/{rnd.choice(NAMES)}", away)
        if token:
            print("gone", token, file=log)
        srv(f"rm -rf {away}")

    def restore():
        on_the_page(f"{BIN}/{rnd.choice(NAMES)}", rnd.choice(NAMES))

    def restore_folder():
        on_the_page(f"{BIN}/{rnd.choice(DIRS)}", f"back-{n}-{rnd.randrange(1 << 30)}")

    def peek():
        """A client that looks for the bin"""
        name = f"{BIN}/{rnd.choice(NAMES)}"
        c.close(c.open(SHARE, name, READ))
        print("odd", "peek has opened", name, file=log)

    ops = [replace] * 6 + [place] * 6 + [link] * 2 + [delete] * 8 + [slow_delete] * 3 + [move] * 4 + \
          [move_folder] + [folder] * 3 + [read] * 2 + [empty_bin] * 2 + [restore] * 2 + [restore_folder, peek]
    while time.time() < end:
        op = rnd.choice(ops)
        try:
            op()
            count[op.__name__] = count.get(op.__name__, 0) + 1
        except SmbError as e:
            errors[e.name] = errors.get(e.name, 0) + 1
            if e.name not in EXPECTED:
                print("odd", op.__name__, e.name, file=log)
        except Exception as e:
            print("odd", op.__name__, type(e).__name__, str(e)[:100], file=log)
            sys.exit(1)
    print("done", count, errors, file=log)


def noise(end):
    """What happens on the NAS itself: the web helper removes empty folders from the bin, disks are busy"""
    while time.time() < end:
        srv(f"cd '{PATH}/{BIN}' && find . -mindepth 1 -type d -empty -delete; sync", check=False)
        time.sleep(0.2)


def check(logdir):
    made, gone, odd, done = set(), set(), [], 0
    for f in sorted(os.listdir(logdir)):
        for line in open(f"{logdir}/{f}"):
            kind, _, rest = line.strip().partition(" ")
            if kind == "made":
                made.add(rest)
            elif kind == "gone":
                gone.add(rest)
            elif kind == "done":
                done += 1
                print("  ", f, rest)
            else:
                odd.append((f, rest))
    found = {}
    out = srv(rf"cd '{PATH}' && find . -type f -printf '%n %i %P\n' -exec cat {{}} \;")
    where = None
    for line in out.splitlines():
        if line.startswith("T"):
            found.setdefault(line, []).append(where)
        else:
            where = line
    lost = made - gone - set(found)
    unknown = set(found) - made
    # link() leaves the first name of the file in the bin. Any other second name was left behind by mistake
    twice = {t: w for t, w in found.items() if len(w) > 1 and not any("new-" in x for x in w)}
    in_bin = sum(BIN in w[0] for w in found.values())
    print(f"made {len(made)}, found {len(found)} ({in_bin} in the bin), deleted from the bin {len(gone - set(found))}, "
          f"lost {len(lost)}, unknown {len(unknown)}, with an odd second name {len(twice)}, workers done {done}")
    for t in sorted(lost)[:20]:
        print("LOST", t)
    for t in list(twice)[:5]:
        print("odd second name:", t, twice[t])
    for o in odd[:10]:
        print("odd error:", o)
    return not lost and not unknown


def main():
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 12
    logdir = f"/tmp/stress-{os.getpid()}"
    os.makedirs(logdir)
    srv(f"cd '{PATH}' && find . -mindepth 1 -maxdepth 1 ! -name '{BIN}' -exec rm -rf {{}} + ; "
        f"find './{BIN}' -mindepth 1 -maxdepth 1 -exec rm -rf {{}} + ; setfattr -n trusted.feather-hidden -v 1 './{BIN}'; dmesg -C")
    if SHARE == "Small":  # Leave little room, so that the disk gets full all the time
        srv(f"head -c 12500000 /dev/zero > {PATH}/fill; sync")
    c = Client("anna")
    for d in DIRS:
        c.mkdir(SHARE, d)
    ps = [mp.Process(target=worker, args=(n, seconds, logdir)) for n in range(workers)]
    ps.append(mp.Process(target=noise, args=(time.time() + seconds,)))
    for p in ps:
        p.start()
    for p in ps:
        p.join()
    ok = all(p.exitcode == 0 for p in ps)
    time.sleep(2)
    ok &= check(logdir)
    problems = kernel_problems()
    if problems:
        print("kernel log:\n" + "\n".join(problems[:20]))
    print("Stress test passed" if ok and not problems else "STRESS TEST FAILED", "- logs in", logdir)
    return not ok or bool(problems)


if __name__ == "__main__":
    sys.exit(main())
