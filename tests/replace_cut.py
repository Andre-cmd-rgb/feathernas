#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""replace_cut.py IMAGE WORK CASE [PREPARED]    the power fails while md writes its notes to both disks, and only one of them has stored them

CASE: replace  a new disk is filled                       single  a single disk gets a second one
      back     a disk that was away comes back            setup   a new mirror
      resume   the filling goes on after a restart
PREPARED: a folder made with "tests.py IMAGE --work WORK --prepare FOLDER", saves two minutes. Env: CUTS=8, how many moments at most.
Needs 6 GB while it runs, and a short path for WORK (sockets).

Every write that reaches the disks is recorded (odd_disk.py). md writes the superblocks of both disks at the same time, with the same number of
events. For each such pair in which a role or a mark changes, the disks are made as they are if only one of the two was stored, in both
directions, and the NAS starts with them. Afterwards, without the NAS: is the file right on the old disk, and on the other one if it counts as
complete? Do the two halves hold the same? Says "BAD" and ends with 1 if not. It is no part of tests.py.
"""
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import time
import traceback

import tests
from emu import Disk, copy_file
from tests import Failed, Suite, alerts, check

DATA = tests.AREA_END  # here begins the partition with the data
PAPERS = (DATA + 8) * 512  # md's superblock
FILE = "/srv/data/Files/cut.bin"


def say(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


def papers(b):
    """What a superblock says: (events, time), and what it says about the disks"""
    if b[:4] != b"\xfc\x4e\x2b\xa9":
        return None
    word = lambda at, n: int.from_bytes(b[at:at + n], "little")
    roles = [word(256 + 2 * i, 2) for i in range(4)]
    own = roles[word(160, 4)] if word(160, 4) < 4 else 0xffff
    return {"id": (word(200, 8), word(192, 8)), "events": word(200, 8), "own": "spare" if own == 0xffff else own, "filling": bool(word(8, 4) & 2),
            "roles": ["-" if r == 0xffff else "x" if r == 0xfffe else r for r in roles], "synced": word(208, 8) == 2**64 - 1, "disks": word(92, 4)}


def writes(path, begin=0):
    """(number, offset, data) of every write in a record"""
    with open(path, "rb") as f:
        i = 0
        while head := f.read(13):
            kind, offset, n = struct.unpack(">BQI", head)
            data = f.read(n)
            if kind == 1 and f.tell() > begin:
                yield i, offset, data
            i += 1


def superblocks(path, begin):
    out = []
    for i, offset, data in writes(path, begin):
        if offset <= PAPERS < offset + len(data) and (p := papers(data[PAPERS - offset:])):
            out.append((i, p))
    return out


def replay(record, base, to, last):
    """The disk as it is after this write"""
    copy_file(base, to)
    with open(to, "r+b") as f:
        for i, offset, data in writes(record):
            if i > last:
                break
            f.seek(offset)
            f.write(data)


def moments(one, two):
    """Where both got the same note and something important was new in it: [(text, last write of one, last write of two)]"""
    out, at = [], 0
    said = lambda p: (p["own"], p["filling"], p["roles"], p["synced"], p["disks"])
    for k, (i, p) in enumerate(one):
        j = next((j for j in range(at, len(two)) if two[j][1]["id"] == p["id"]), None)
        if j is None:
            continue
        at = j + 1
        q = two[j][1]
        if k and j and (said(one[k - 1][1]) != said(p) or said(two[j - 1][1]) != said(q)):
            out.append((f"event {p['events']}, only disk 1 has it: {p} / {two[j - 1][1]}", i, two[j][0] - 1))
            out.append((f"event {p['events']}, only disk 2 has it: {one[k - 1][1]} / {q}", one[k][0] - 1, two[j][0]))
    return out


def half(disk):
    """Without the NAS: (where the data begins in bytes, its length)"""
    b = disk.read(DATA + 8, 1)
    return (DATA + int.from_bytes(b[128:136], "little")) * 512, int.from_bytes(b[80:88], "little") * 512


def file_on(disk):
    r = subprocess.run(["debugfs", "-R", "cat /Files/cut.bin", f"{disk.path}?offset={half(disk)[0]}"], capture_output=True)
    return hashlib.sha256(r.stdout).hexdigest()


def different(a, b):
    """MB in which the two halves differ"""
    (x, n), (y, _) = half(a), half(b)
    bad = 0
    with open(a.path, "rb") as f, open(b.path, "rb") as g:
        f.seek(x)
        g.seek(y)
        while n > 0:
            bad += f.read(min(n, 1 << 20)) != g.read(min(n, 1 << 20))
            n -= 1 << 20
    return bad


class Case:
    def __init__(self, s, name):
        self.s, self.name, self.settings = s, name, {"settings": "disk"}

    def new_file(self, seed):
        n = self.s.nas
        with open(os.path.join(n.work, "cut.bin"), "wb") as f:
            for i in range(4096):
                f.write(hashlib.sha256(b"%d %d" % (seed, i)).digest() * 128)
        with open(os.path.join(n.work, "cut.bin"), "rb") as f:
            data = f.read()
        n.ssh(f"mkdir -p /srv/data/Files; dd of={FILE} bs=64k conv=notrunc,fsync 2> /dev/null", data=data, check=True, seconds=300)
        self.want = hashlib.sha256(data).hexdigest()

    def start(self, disks):
        n = self.s.nas
        if self.settings["settings"] == "disk":
            self.s.boot(disks, odd=True)
        else:
            n.start(image=self.s.image, disks=disks, odd=True, **self.settings)
        self.s.up()

    def stop(self):
        self.s.nas.ssh("reboot")
        self.s.nas.ended(200)
        self.s.nas.kill()

    def recorded(self, one, two):
        """From this start on"""
        n = self.s.nas
        self.one, self.two = one, two
        n.kill()
        for i, d in enumerate((one, two)):
            copy_file(d.path, f"{n.work}/base{i}")
            open(f"{n.work}/fault{i}.record", "wb").close()
        copy_file(n.flash, f"{n.work}/flash.before")
        self.start([one, two])

    def begins(self):
        self.begin = [os.path.getsize(f"{self.s.nas.work}/fault{i}.record") for i in (0, 1)]

    def prepare(self):
        s = self.s
        if self.name in ("single", "setup"):
            n = s.fresh("cut")
            n.seed_flash(s.seed())
            self.settings = {"settings": "flash"}
            a, b = s.disk("a.img"), s.disk("b.img")
            if self.name == "single":
                self.start([a, None])
                n.sh("/usr/lib/feather/disks setup single sda", seconds=400)
                self.new_file(1)
                self.stop()
        else:
            n = s.mirror()
            a, b = s.a, s.b
            s.synced()
            self.new_file(1)
            n.is_mirror = False
            self.stop()
        if self.name in ("replace", "resume"):
            b = s.disk("new.img")
        if self.name == "back":  # meanwhile the other one is used alone
            self.start([a, None])
            self.new_file(2)
            self.stop()
        if self.name == "resume":
            self.start([a, b])
            n.sh("echo 20000 > /proc/sys/dev/raid/speed_limit_max")  # slow enough to be stopped in the middle
            n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
            check(n.wait(lambda: s.status()["percent"] > 15, 200, 1), f"it does not begin: {s.status()}")
            say("stopped at", s.status())
            self.stop()
        self.recorded(a, b)
        if self.name in ("back", "resume"):  # begins by itself
            self.begin = [0, 0]
        else:
            self.begins()
            n.sh("/usr/lib/feather/disks " + ("setup mirror sda sdb" if self.name == "setup" else "replace sdb"), seconds=400)
            if self.name == "setup":
                self.new_file(1)
        n.wait(lambda: s.status()["missing"] == 0, 300, 2)
        s.synced()
        time.sleep(5)
        say("without a cut:", s.status(), alerts(n))
        self.flash = f"{n.work}/flash.before"
        if self.name == "setup":  # which data area belongs to the NAS is only stored at the end
            self.stop()
            shutil.copy(n.flash, f"{n.work}/flash.after")
            self.flash = f"{n.work}/flash.after"
        n.kill()
        self.records = []
        for i in (0, 1):
            os.rename(f"{n.work}/fault{i}.record", f"{n.work}/record{i}")
            self.records.append(f"{n.work}/record{i}")

    def cut(self, text, i, j):
        n, s = self.s.nas, self.s
        say("CUT", text)
        # A full disk here looks like a broken disk of the NAS
        check(shutil.disk_usage(n.work).free > 8 << 30, "less than 8 GB are free on this computer")
        disks = [Disk(f"{n.work}/cut{k}.img") for k in (0, 1)]
        for k, last in enumerate((i, j)):
            replay(self.records[k], f"{n.work}/base{k}", disks[k].path, last)
        copy_file(self.flash, n.flash)
        try:
            self.start(disks)
            say("  after the start:", s.status(), n.sh("cat /sys/block/md0/md/dev-*/state 2> /dev/null | xargs"), "|", alerts(n).replace("\n", " "))
            n.wait(lambda: s.status()["action"] == "idle", 300, 2)
            time.sleep(8)  # another half may be taken back a moment later
            n.wait(lambda: s.status()["action"] == "idle", 300, 2)
            both = n.sh("cat /sys/block/md0/md/dev-*/state 2> /dev/null | grep -c in_sync || true") == "2"  # a single disk is not "missing" anything
            here = n.ssh(f"echo 3 > /proc/sys/vm/drop_caches; sha256sum {FILE}", seconds=200)[:64]
            repaired = "needs repair" in n.ssh("dmesg")
            end = s.status(), alerts(n).replace("\n", " ")
        except Failed as e:
            both, here, repaired, end = None, "", None, str(e)[:300]
        self.stop()
        on = [file_on(d) == self.want for d in disks]
        differ = different(*disks) if both else None
        there = self.name != "setup"  # is the file older than the cut?
        bad = both is None or repaired or bool(differ) or there and (here != self.want or not any(on) or both and not all(on))
        if there and not any(on):  # the only copy is gone? Look at the old disk itself
            at = f"{disks[0].path}?offset={half(disks[0])[0]}"
            for q in (["debugfs", "-R", "ls -p /Files", at], ["e2fsck", "-fn", at]):
                r = subprocess.run(q, capture_output=True, text=True, errors="replace")
                say("  the old disk,", q[0], (r.stdout + r.stderr).strip()[:700].replace("\n", " / "))
        for d in disks:
            os.unlink(d.path)
        say("RESULT", "BAD" if bad else "ok", {"counts as complete": both, "file on the NAS": here == self.want, "file on disk 1, 2": on, "MB that differ": differ, "file system repaired": repaired}, end)
        return bad

    def run(self):
        self.prepare()
        all_ = moments(*[superblocks(r, b) for r, b in zip(self.records, self.begin)])
        most = int(os.environ.get("CUTS", "8"))
        say(len(all_), "moments" + (f", only the first {most}" if len(all_) > most else ""))
        for r, b in zip(self.records, self.begin):
            for i, p in superblocks(r, b)[:12]:
                say("  ", os.path.basename(r), i, p)
        return sum([self.cut(*m) for m in all_[:most]])


def main():
    image, work, name = sys.argv[1:4]
    os.makedirs(work, exist_ok=True)
    os.chdir(tests.HERE)
    s = Suite(open(image, "rb").read(), work, *sys.argv[4:5])
    try:
        bad = Case(s, name).run()
        say("END", name, "BAD:" if bad else "all right:", bad)
    except Exception:  # noqa: a broken test is a failed test
        traceback.print_exc()
        say("DIED", name)
        bad = 1
    finally:
        if s.nas:
            s.nas.kill()
            shutil.rmtree(s.nas.work, ignore_errors=True)  # 6 GB
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
