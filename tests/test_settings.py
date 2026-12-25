#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The script "settings" on files instead of disks and a flash chip, with power cuts at every write.

  tests/test_settings.py [PART...]     needs busybox, no root. Part of "make check". PART: a function at the end, like "cuts"

Its absolute paths are moved into a folder, and "dd" is replaced where it writes: that one counts and can lose the power in the middle
of a write. A flash chip erases 256 KB before it writes anything into them. Everything else is the real script in the real shell.
"""
import hashlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..")
L = dict(m.groups() for m in re.finditer(r'^(\w+)="?([^"\n]*)"?$', open(os.path.join(REPO, "boot/layout.conf")).read(), re.M))
AREA, SLOT = int(L["AREA_LBA"]) * 512, [int(L["SETTINGS_0"]) * 512, int(L["SETTINGS_1"]) * 512]
BLOCK, KB64 = 256 << 10, 64 << 10
MAC = "00:08:9b:00:00:01"
mark = lambda mac=MAC: hashlib.sha256(f"featherNAS settings {mac}\n".encode()).hexdigest()[:32]
failed = []

DD = r'''#!%s
import json, os, random, signal, sys
T = %r
a = dict(x.split("=", 1) for x in sys.argv[1:] if "=" in x)
size = lambda s: int(s[:-1]) << 10 if s.endswith("k") else int(s)
bs, data, out = size(a.get("bs", "512")), sys.stdin.buffer.read(), a["of"]
c = json.load(open(T + "/ctl"))
c["n"] += 1
json.dump(c, open(T + "/ctl", "w"))
if out in c["bad"]:
    sys.exit(1)
at, flash = int(a.get("seek", 0)) * bs, "/mtdblock" in out
if flash:                                       # /dev/mtdblock2 and /dev/mtd2 are the same chip
    out = out.replace("mtdblock", "mtd")
cut = c["how"] if c["cut"] == c["n"] else None
rnd = random.Random(c["n"])
with open(out, "r+b") as f:
    if flash:
        e = at // %d * %d
        f.seek(e)
        whole = bytearray(f.read(%d))
        whole[at - e:at - e + len(data)] = data
        data, at = bytes(whole), e
    half = len(data) // 1024 * 512
    if cut == "nothing":
        data = b""
    elif cut == "erased":
        data = (b"\xff" if flash else data[:1]) * (len(data) if flash else 0)
    elif cut == "half":
        data = data[:half] + (b"\xff" * (len(data) - half) if flash else b"")
    elif cut == "torn":
        data = data[:300] + rnd.randbytes(212) + (b"\xff" * (len(data) - 512) if flash else b"")
    f.seek(at)
    f.write(data)
if cut:
    os.killpg(0, signal.SIGKILL)
'''
HOW = ("nothing", "erased", "half", "torn", "done")


def check(name, got, want=True):
    ok = got == want
    if not ok:
        failed.append(name)
        print("FAIL  %s: %s   expected %s" % (name, got, want))
    return ok


def block(number, files, owner=mark()):
    f = io.BytesIO()
    with tarfile.open(fileobj=f, mode="w:gz") as t:
        for k, v in files.items():
            i = tarfile.TarInfo("./" + k)
            i.size = len(v)
            t.addfile(i, io.BytesIO(v))
    b = f.getvalue()
    head = "FEATHER1 %d %d %s%s\n" % (number, len(b), hashlib.sha256(b).hexdigest(), " " + owner if owner else "")
    return head.encode().ljust(512, b"\0") + b


SCRIPT = open(os.path.join(REPO, "rootfs/overlay/usr/lib/feather/settings")).read()


class Nas:
    """flash: "qts" = stage 1, QNAP's files are in it. "ours" = our system is installed there. None = the kernel shows no such partitions"""

    def __init__(self, flash=None, disks=2):
        self.t = tempfile.mkdtemp(prefix="feather-settings-")
        for d in ("run/feather/alerts", "usr/lib/feather", "proc", "dev", "sys/block", "sys/class/net/eth0", "sys/class/mtd", "bin"):
            os.makedirs(f"{self.t}/{d}")
        lib = self.t + "/usr/lib/feather/"
        shutil.copy(os.path.join(REPO, "boot/layout.conf"), lib)
        s, n = re.subn(r"(?<![\w.$/}])/(run|usr/lib|etc|sys|proc|dev(?!/null))/", self.t + r"/\1/", SCRIPT)
        assert n > 30
        for a, b in (('"/$f"', f'"{self.t}/$f"'), ('"/$f/"', f'"{self.t}/$f/"'), ('"/$(dirname', f'"{self.t}/$(dirname'), ("(cd / &&", f"(cd {self.t} &&"), ("tar -C / -cf", f"tar -C {self.t} -cf")):
            assert a in s, a
            s = s.replace(a, b)
        # Nothing of this computer may be left in it, or the test would write there
        for line in s.split(chr(10)):
            code = re.sub(r"(^|[ ;])#.*", "", line).replace("/dev/null", "").replace(self.t, "T")
            assert not re.search(r'(^|[ =(<>])"?/[A-Za-z$*. ]', code) or "$((" in code, line
        # What reads is the real "dd", without what a file in memory cannot do
        s = s.replace("set -u\n", """set -u
dd() {
	dd_=
	for dd_a; do case $dd_a in of=%s/dev/*) %s/bin/dd "$@"; return ;; iflag=*) ;; *) dd_="$dd_ $dd_a" ;; esac; done
	command dd $dd_
}
mdadm() { cat %s/mdadm/"${2##*/}" 2> /dev/null; }
""" % (self.t, self.t, self.t), 1)
        self.write("usr/lib/feather/settings", s)
        self.write("usr/lib/feather/bays", f"#!/bin/sh\ncat {self.t}/bays\n")
        self.write("usr/lib/feather/looking", f"#!/bin/sh\n[ -s {self.t}/looking ] || exit 1\nhead -n 1 {self.t}/looking | sh\nsed -i 1d {self.t}/looking\n")
        self.write("usr/lib/feather/disk-name", "#!/bin/sh\necho Disk\n")
        self.write("bin/dd", DD % (sys.executable, self.t, BLOCK, BLOCK, BLOCK))
        os.mkdir(self.t + "/mdadm")
        self.write("sys/class/net/eth0/address", MAC + "\n")
        self.write("sys/class/net/eth0/addr_assign_type", "0\n")
        self.write("dev/kmsg", "")
        self.write("looking", "")
        self.seq = 0
        self.power()
        self.write("proc/mtd", "dev:    size   erasesize  name\n" + ("" if flash is None else 'mtd4: 00080000 00040000 "settings"\nmtd5: 00040000 00040000 "choice"\nmtd6: 00040000 00040000 "head"\n'))
        if flash:
            self.write("sys/class/mtd/mtd4/size", "524288\n")
            self.write("dev/mtd4", random.Random(1).randbytes(2 * BLOCK) if flash == "qts" else b"\xff" * 2 * BLOCK)
            self.write("dev/mtd6", (random.Random(2).randbytes(BLOCK) if flash == "qts" else (L["FLASH_MAGIC"] + "\n").encode().ljust(BLOCK, b"\xff")))
        for i in range(disks):
            self.new_disk("sd" + "ab"[i])
        self.bays(*["sd" + "ab"[i] for i in range(disks)])

    def write(self, name, data):
        p = f"{self.t}/{name}"
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data.encode() if isinstance(data, str) else data)
        if name.startswith(("usr", "bin")):
            os.chmod(p, 0o755)

    def read(self, name):
        try:
            return open(f"{self.t}/{name}", "rb").read()
        except OSError:
            return None

    def text(self, name):
        return (self.read(name) or b"").decode().strip()

    def new_disk(self, d, area=True):
        with open(f"{self.t}/dev/{d}", "wb") as f:
            f.truncate(AREA + (1 << 20))
            if area:
                f.seek(AREA)
                f.write((L["AREA_MAGIC"] + "\n").encode())
        self.seq += 1
        self.write(f"sys/block/{d}/diskseq", f"{self.seq}\n")

    def data_area(self, d):
        self.write(f"sys/block/{d}/{d}2/start", "1\n")
        self.write(f"mdadm/{d}2", "           Name : nas:feather-data  (local to host nas)\n")

    def bays(self, *disks):
        self.write("bays", "".join(f"{i} {d}\n" for i, d in enumerate(disks) if d))

    def put(self, place, slot, data):
        """place: "sda" or "flash" """
        with open(f"{self.t}/dev/{'mtd4' if place == 'flash' else place}", "r+b") as f:
            f.seek(slot * BLOCK if place == "flash" else AREA + SLOT[slot])
            f.write(data)

    def blocks(self, place):
        """[(number, mark, files)] of a place, the newest last"""
        out = []
        with open(f"{self.t}/dev/{'mtd4' if place == 'flash' else place}", "rb") as f:
            for s in (0, 1):
                f.seek(s * BLOCK if place == "flash" else AREA + SLOT[s])
                b = f.read(KB64)
                m = re.match(rb"FEATHER1 (\d+) (\d+) ([0-9a-f]{64})(?: (\w+))?\n", b)
                if m and hashlib.sha256(b[512:512 + int(m[2])]).hexdigest().encode() == m[3]:
                    with tarfile.open(fileobj=io.BytesIO(b[512:])) as t:
                        out.append((int(m[1]), m[4] and m[4].decode(), {i.name[2:]: t.extractfile(i).read() for i in t if i.isfile()}))
        return sorted(out, key=lambda x: x[0])

    def power(self, cut=0, how="done", bad=()):
        self.write("ctl", json.dumps({"n": 0, "cut": cut, "how": how, "bad": [f"{self.t}/dev/{b}" for b in bad]}))

    def writes(self):
        return json.loads(self.text("ctl"))["n"]

    def run(self, *words):
        """Returns the exit code, or "off" if the power went off"""
        r = subprocess.run(["busybox", "sh", self.t + "/usr/lib/feather/settings", *words], capture_output=True, text=True, start_new_session=True, env=dict(os.environ, LC_ALL="C"))
        self.out = r.stdout + r.stderr
        return "off" if r.returncode == -9 else r.returncode

    def restart(self):
        """Everything in memory is gone: /run and the settings in /etc and /root"""
        for d in ("run", "etc", "root"):
            shutil.rmtree(f"{self.t}/{d}", ignore_errors=True)
        os.makedirs(self.t + "/run/feather/alerts")
        self.power()
        code = self.run("load")
        assert code == 0, self.out
        return self.text("run/feather/settings")

    def set(self, value, save=True):
        self.write("etc/feather/value", value)
        return self.run("save") if save else None

    def owner(self):
        self.write("etc/feather/admin", "robin:SECRETHASH\n")

    def close(self):
        shutil.rmtree(self.t)

    def copy(self):
        other = object.__new__(Nas)
        other.__dict__.update(self.__dict__)
        other.t = tempfile.mkdtemp(prefix="feather-settings-")
        shutil.rmtree(other.t)
        subprocess.run(["cp", "-a", "--sparse=always", self.t, other.t], check=True)
        for f in ("usr/lib/feather/settings", "usr/lib/feather/bays", "usr/lib/feather/looking", "bin/dd"):
            other.write(f, self.read(f).replace(self.t.encode(), other.t.encode()))
        return other


def ready(flash="ours", disks=2, value="one"):
    """A NAS in use: a login, one setting, the same in all places"""
    n = Nas(flash, disks)
    first = block(41, {"etc/feather/admin": b"robin:SECRETHASH\n", "etc/feather/value": value.encode()})
    for p in ["flash"] * (flash == "ours") + ["sda", "sdb"][:disks]:
        n.put(p, 1, first)
    assert n.restart() == "loaded", n.out
    return n


def where_it_looks():
    n = Nas(None, 0)
    check("nothing at all: no place", (n.restart(), n.set("x"), n.writes()), ("nowhere", 0, 0))
    n.close()
    n = Nas("qts", 2)
    before = n.read("dev/mtd4"), n.read("dev/mtd6")
    check("stage 1, first start", n.restart(), "new")
    n.owner()
    n.set("x")
    check("stage 1: stored on both disks, and QNAP's files in the flash are not touched", ([len(n.blocks(d)) for d in ("sda", "sdb")], before == (n.read("dev/mtd4"), n.read("dev/mtd6"))), ([1, 1], True))
    check("  a new life begins with the time", n.blocks("sda")[0][0] > time.time() - 100)
    check("  and is there after a restart", (n.restart(), n.text("etc/feather/value")), ("loaded", "x"))
    n.close()
    for name, word in (("from a disk", "feather.settings=disk"), ("from the flash", "feather.settings=mtd:settings"), ("by U-Boot with lost settings", "root=/dev/ram initrd=0xa00000,0x900000")):
        n = ready()
        n.bays()
        n.write("proc/cmdline", word + "\n")
        check(f"started {name}, no disk: the flash has them", (n.restart(), n.text("etc/feather/value"), n.text("etc/feather/admin")), ("loaded", "one", "robin:SECRETHASH"))
        n.close()
    n = ready()
    n.set("two")
    check("all three places have the same", [n.blocks(p)[-1][2]["etc/feather/value"] for p in ("flash", "sda", "sdb")], [b"two"] * 3)
    got = {n.blocks(p)[-1][0] for p in ("flash", "sda", "sdb")}
    check("  with the same number, which is the time", len(got) == 1 and abs(got.pop() - time.time()) < 100)
    w = n.writes()
    check("  no change: nothing is written", (n.run("save"), n.writes()), (0, w))
    n.close()


def newest():
    for new, old in (("sda", ("flash", "sdb")), ("flash", ("sda", "sdb")), ("sdb", ("flash", "sda"))):
        n = ready()
        n.put(new, 0, block(42, {"etc/feather/admin": b"robin:SECRETHASH\n", "etc/feather/value": b"newest"}))
        check(f"only {new} has the newest", (n.restart(), n.text("etc/feather/value")), ("loaded", "newest"))
        n.run("save")                                   # the start does this
        check("  then all have it", [n.blocks(p)[-1][2]["etc/feather/value"] for p in ("flash", "sda", "sdb")], [b"newest"] * 3)
        n.close()
    # The flash answers at once, a disk with newer settings needs some seconds
    n = ready()
    n.put("sda", 0, block(42, {"etc/feather/value": b"newest"}))
    n.bays()
    n.write("looking", f"true\ntrue\nprintf '0 sda\\n' > {n.t}/bays\n")
    check("a disk that needs time has the newest", (n.restart(), n.text("etc/feather/value")), ("loaded", "newest"))
    n.close()
    n = ready()
    n.put("sdb", 0, block(900, {"etc/feather/value": b"evil", "etc/feather/admin": b"eve:x"}, mark("00:08:9b:00:00:77")))
    n.put("sdb", 1, bytes(KB64))
    b = n.read("dev/sdb")
    check("a disk of another NAS with a higher number", (n.restart(), n.text("etc/feather/value"), n.set("two"), n.read("dev/sdb") == b), ("loaded", "one", 0, True))
    n.bays("sdb")
    check("  the same without a disk of ours: ours are in the flash", (n.restart(), n.text("etc/feather/admin"), n.read("dev/sdb") == b), ("loaded", "robin:SECRETHASH", True))
    n.close()


def lost():
    for name, flash, make in (("both blocks in the flash destroyed", "ours", lambda n: n.write("dev/mtd4", random.Random(3).randbytes(2 * BLOCK))),
                              ("both blocks in the flash erased", "ours", lambda n: n.write("dev/mtd4", b"\xff" * 2 * BLOCK)),
                              ("the only disk has a damaged block", "qts", lambda n: n.put("sda", 1, block(41, {"etc/feather/value": b"one"})[:600].ljust(KB64, b"\0"))),
                              ("a disk with our data area, but no settings", "qts", lambda n: (n.put("sda", 0, bytes(KB64)), n.put("sda", 1, bytes(KB64)), n.data_area("sda")))):
        n = ready(flash, 1)
        if flash == "ours":
            n.bays()
        make(n)
        places = lambda: (n.read("dev/mtd4"), n.read("dev/sda"))
        before = places()
        check(f"{name}: lost, not new", (n.restart(), "Nothing is erased" in n.text("run/feather/alerts/settings-lost")), ("lost", True))
        check("  nothing is stored by itself, so the next start says the same", (n.set("x"), places() == before, n.restart()), (0, True, "lost"))
        n.owner()
        check("  a person has made a new login: stored", (n.set("y"), n.text("run/feather/settings"), n.text("run/feather/alerts/settings-lost")), (0, "new", ""))
        check("  the page still knows until the next start", n.read("run/feather/settings.lost") is not None)
        # Nobody has said yet what happens to the files: a power cut now must not make it look like a new NAS that may erase them
        check("  then it is there, and it still knows", (n.restart(), n.text("etc/feather/value"), n.read("run/feather/settings.lost")), ("loaded", "y", b""))
        n.write("etc/feather/data.conf", "mode=mirror\n")
        n.run("save")
        check("  until the disks are in use again", (n.restart(), n.read("run/feather/settings.lost"), n.read("etc/feather/lost")), ("loaded", None, None))
        n.close()
    n = Nas("qts", 1)
    check("a new NAS is new", n.restart(), "new")
    n.close()
    n = ready("ours", 1)
    n.put("flash", 0, b"\xff" * BLOCK)
    n.put("flash", 1, b"\xff" * BLOCK)
    check("the flash is erased, the disk has them", (n.restart(), n.text("etc/feather/value")), ("loaded", "one"))
    n.run("save")
    check("  and the flash gets them again", len(n.blocks("flash")), 1)
    n.close()


NOTE = "had other settings of this NAS, from an earlier time"
ADMIN = {"etc/feather/admin": b"robin:SECRETHASH\n"}
values = lambda n, *places: [n.blocks(p)[-1][2].get("etc/feather/value") for p in places]


def two_disks():
    """Nobody's settings are overwritten by older ones, and never without a word"""
    old, new = (block(k, dict(ADMIN, **{"etc/feather/value": v})) for k, v in ((1798100000, b"older"), (1798200001, b"newer")))
    notes = lambda n: "".join(n.text(f"etc/feather/notes/{f}") for f in (os.listdir(n.t + "/etc/feather/notes") if os.path.isdir(n.t + "/etc/feather/notes") else []))
    for late in False, True:
        n = Nas("qts", 2)
        n.put("sda", 0, old)
        n.put("sdb", 1, new)
        if late:                                        # the newer one is plugged in while the NAS runs with the older one
            n.bays("sda")
            check("only the disk with the older ones", (n.restart(), n.text("etc/feather/value")), ("loaded", "older"))
            n.bays("sda", "sdb")
            check("  the newer one comes late: it stays, with a message", (n.set("changed"), "came late" in n.text("run/feather/alerts/settings-late"), values(n, "sda", "sdb")), (1, True, [b"changed", b"newer"]))
        check("each disk was used alone: the last change wins", (n.restart(), n.text("etc/feather/value"), n.text("run/feather/alerts/settings-late")), ("loaded", "newer", ""))
        check("  both have it, and the page says so", (n.run("save"), values(n, "sda", "sdb"), NOTE in notes(n)), (0, [b"newer"] * 2, True))
        check("  also after a restart", (n.restart(), NOTE in notes(n)), ("loaded", True))
        n.close()
    n = Nas("qts", 2)                                   # fewer changes, but later
    n.put("sda", 1, block(41, dict(ADMIN, **{"etc/feather/value": b"start"})))
    n.bays("sda")
    n.restart()
    n.set("last")
    n.put("sdb", 0, block(58, dict(ADMIN, **{"etc/feather/value": b"many changes"})))
    n.bays("sda", "sdb")
    check("the time counts, not how often something was changed", (n.restart(), n.text("etc/feather/value")), ("loaded", "last"))
    n.close()
    n = Nas("qts", 2)                                   # the clock was not set
    n.put("sda", 1, block(43, dict(ADMIN, **{"etc/feather/value": b"left"})))
    n.put("sdb", 1, block(43, dict(ADMIN, **{"etc/feather/value": b"right"})))
    n.restart()
    check("the same number, but not the same: one wins, both get it, and it says so", (n.run("save"), len(set(values(n, "sda", "sdb"))), NOTE in notes(n)), (0, 1, True))
    n.close()
    n = ready("qts", 2)
    n.bays("sda")
    n.set("two")
    n.bays("sda", "sdb")
    check("a disk that was out for one change", (n.restart(), n.run("save"), values(n, "sda", "sdb"), notes(n)), ("loaded", 0, [b"two"] * 2, ""))
    n.bays("sda")
    n.set("three")
    n.set("four")
    n.bays("sda", "sdb")
    check("  for two, while the NAS was running", (n.set("five"), values(n, "sda", "sdb"), notes(n)), (0, [b"five"] * 2, ""))
    for i in range(12):                                 # also over many restarts: it has nothing that the others do not know
        n.bays("sda")
        assert n.restart() == "loaded"
        n.set("more %d" % i)
    n.bays("sda", "sdb")
    check("  for twelve starts", (n.restart(), n.run("save"), values(n, "sda", "sdb"), notes(n), n.read("etc/feather/stored-before")), ("loaded", 0, [b"more 11"] * 2, "", None))
    n.close()
    n = Nas("qts", 2)                                   # a NAS whose list is full
    first = block(1798000100, dict(ADMIN, **{"etc/feather/value": b"full", "etc/feather/stored-before": "".join("%d %021x\n" % (1798000000 + i, i) for i in range(100)).encode()}))
    n.put("sda", 0, first)
    n.put("sdb", 0, first)
    n.bays("sda")
    for i in range(3):
        n.restart()
        n.set("more %d" % i)
    n.bays("sda", "sdb")
    check("  with a full list", (n.restart(), n.run("save"), values(n, "sda", "sdb"), notes(n)), ("loaded", 0, [b"more 2"] * 2, ""))
    lines = n.blocks("sda")[-1][2]["etc/feather/stored-before"].splitlines()
    check("  which stays short, the newest last", (len(lines), lines == sorted(set(lines))), (100, True))
    n.close()
    n = ready("qts", 2)                                 # cannot be read back, although it is there
    n.power(bad=["sda", "sdb"])
    n.set("two")
    n.power()
    check("after a failed save the next one works", (n.set("three"), values(n, "sda", "sdb"), n.text("run/feather/alerts/settings")), (0, [b"three"] * 2, ""))
    n.close()


def facts():
    """What a disk knows about failures is not lost when the settings of the other one win. What was settled does not come back"""
    refused, dead, note = "1798150000\n", "SERIAL9 1798140000\n", "Files may be missing.\n"

    def apart(late):
        """Both have the same. Then sdb is used alone and fails, and sda is used alone after that"""
        n = ready("qts", 2)
        n.set("two")
        n.bays("sdb")
        n.restart()
        n.write("etc/feather/disks-refused", refused)
        n.write("etc/feather/failed-disks", dead)
        n.write("etc/feather/notes/repaired", note)
        n.set("on sdb")
        n.bays("sda")
        n.restart()
        assert n.text("etc/feather/failed-disks") == ""
        n.write("etc/feather/failed-disks", "SERIAL1 1798160000\n")
        time.sleep(1.1)                                 # its number is the time
        n.set("on sda")
        n.set("last")
        n.bays("sda", "sdb")
        if not late:
            assert n.restart() == "loaded"
        return n

    got = lambda n: (n.text("etc/feather/value"), n.text("etc/feather/disks-refused"), sorted(n.text("etc/feather/failed-disks").split(chr(10))), n.text("etc/feather/notes/repaired"))
    want = "last", refused.strip(), ["SERIAL1 1798160000", "SERIAL9 1798140000"], note.strip()
    for late in False, True:
        n = apart(late)
        check("facts about failures are taken over" + (", from a disk that comes later" if late else ""), (n.run("save"), got(n)), (0, want))
        check("  the page can read them", {os.stat(f"{n.t}/etc/feather/{f}").st_mode & 0o55 for f in ("notes", "notes/repaired", "notes/settings-sdb")}, {0o55, 0o44})
        n.run("save")
        check("  and are there after a restart", (n.restart(), got(n)), ("loaded", want))
        n.close()
    base = apart(False)
    for k in 1, 2:
        for how in HOW:
            n = base.copy()
            n.power(k, how)
            check(f"facts: cut at write {k} ({how})", n.run("save"), "off")
            n.restart()
            n.run("save")
            check("  nothing is lost", got(n), want)
            n.close()
    base.close()
    # An older state of the same settings brings back nothing that a person has settled since
    n = ready("qts", 2)
    n.write("etc/feather/disks-refused", refused)
    n.write("etc/feather/failed-disks", dead)
    n.set("two")
    n.bays("sda")
    for f in "disks-refused", "failed-disks":
        os.remove(f"{n.t}/etc/feather/{f}")
    n.set("settled")
    n.bays("sda", "sdb")
    check("what is settled stays settled", (n.restart(), n.run("save"), n.text("etc/feather/disks-refused"), n.text("etc/feather/failed-disks"), n.read("etc/feather/notes/settings-sdb")), ("loaded", 0, "", "", None))
    n.close()
    # This start has the older settings, the newer ones come late, and then a disk fails
    n = ready("qts", 2)
    n.set("two")
    n.bays("sda")
    n.restart()
    n.put("sdb", 0, block(int(time.time()) // 2 * 2 + 1000, dict(ADMIN, **{"etc/feather/value": b"newer"})))
    n.bays("sda", "sdb")
    n.write("etc/feather/failed-disks", dead)
    check("a failure while newer settings wait for the restart", (n.run("save"), n.restart(), n.text("etc/feather/value"), n.run("save"), n.text("etc/feather/failed-disks")), (1, "loaded", "newer", 0, dead.strip()))
    n.close()


def newer_version():
    """Settings in a format that this version does not know, and archives that it cannot unpack"""
    future = b"FEATHER2 1798300000 something else\n".ljust(KB64, b"x")
    n = Nas("qts", 1)
    n.put("sda", 0, future)
    b = n.read("dev/sda")
    check("only settings of a newer version: lost, not new", (n.restart(), "newer version" in n.text("run/feather/alerts/settings-newer")), ("lost", True))
    n.owner()
    check("  they stay, also with a new login", (n.set("x"), n.read("dev/sda") == b), (0, True))
    check("  until somebody chooses this disk", (n.run("take", "sda"), n.set("y"), n.restart(), n.text("etc/feather/value"), n.read("run/feather/alerts/settings-newer")), (0, 0, "loaded", "y", None))
    n.close()
    n = ready("ours", 2)
    n.put("sdb", 0, future)
    b = n.read("dev/sdb")
    check("one disk has some of a newer version", (n.restart(), n.set("two"), n.read("dev/sdb") == b, values(n, "flash", "sda")), ("loaded", 0, True, [b"two"] * 2))
    check("  forget: they go as well", (n.run("forget"), n.restart(), b"FEATHER2" in n.read("dev/sdb")), (0, "new", False))
    n.close()
    n = ready("qts", 1)
    junk = b"this is no archive" * 20
    n.put("sda", 0, ("FEATHER1 42 %d %s %s\n" % (len(junk), hashlib.sha256(junk).hexdigest(), mark())).encode().ljust(512, b"\0") + junk)
    b = n.read("dev/sda")
    check("complete, but no archive: lost, and nothing is stored", (n.restart(), n.set("x"), n.read("dev/sda") == b), ("lost", 0, True))
    n.close()


def each(states):
    """Runs a function for each of these states, some at the same time"""
    with ThreadPoolExecutor(int(os.environ.get("JOBS", os.cpu_count()))) as p:
        return list(p.map(lambda s: s[0](*s[1:]), states))


def cut_save(base, flash, disks, k, how):
    n = base.copy()
    n.power(k, how)
    name = f"flash {flash}, {disks} disks, cut at write {k} ({how})"
    check(name, n.run("save"), "off")
    for bays in [None] if flash == "qts" else [None, []]:       # the next start, and if there is a flash also without any disk
        m = n.copy()
        if bays is not None:
            m.bays()
        s = m.restart(), m.text("etc/feather/value")
        check(name + (": the next start" if bays is None else ": the next start without disks"), s in (("loaded", "two"), ("loaded", "three")), True)
        m.set("four")
        check(name + ": then everything goes on", (m.restart(), m.text("etc/feather/value")), ("loaded", "four"))
        m.close()
    n.close()


def cuts():
    """The power fails at every write of "save", in five ways"""
    todo, bases = [], []
    for flash, disks in (("ours", 2), ("ours", 1), ("ours", 0), ("qts", 2), ("qts", 1)):
        base = ready(flash, disks)
        base.set("two")
        assert base.restart() == "loaded"
        base.write("etc/feather/value", "three")
        bases.append(base)
        todo += [(cut_save, base, flash, disks, k, how) for k in range(1, disks + (flash == "ours") + 1) for how in HOW]
    each(todo)
    for b in bases:
        b.close()
    print("      %d power cuts while saving: always the settings of before or the new ones" % len(todo))


def cut_forget(base, flash, disks, k, how):
    n = base.copy()
    n.power(k, how)
    name = f"forget: flash {flash}, {disks} disks, cut at write {k} ({how})"
    check(name, n.run("forget"), "off")
    # As soon as the new block is complete in one place, nothing comes back
    gone = any(b and set(b[-1][2]) == {"etc/feather/forgotten"} for b in map(n.blocks, ["flash"] * (flash == "ours") + ["sda", "sdb"][:disks]))
    check(name + ": the first block", gone or k == 1 and how != "done")
    check(name + ": next start", (n.restart(), n.text("etc/feather/admin")), ("new", "") if gone else ("loaded", "robin:SECRETHASH"))
    if gone and flash == "ours":
        for left in ("sda", "sdb")[:disks]:
            n.bays(left)
            check(name + f": only {left} is there", (n.restart(), n.text("etc/feather/admin")), ("new", ""))
    n.close()
    return gone


def forget():
    """A clean start. The old login must not come back, whatever happens"""
    n = ready()
    n.set("two")
    check("forget", (n.run("forget"), n.text("run/feather/settings")), (0, "forgotten"))
    check("  no old password is left anywhere", [all(b"SECRETHASH" not in str(b).encode() for b in n.blocks(p)) and len(n.blocks(p)) for p in ("flash", "sda", "sdb")], [2, 2, 2])
    w = n.writes()
    check("  the running system stores nothing any more", (n.set("three"), n.writes()), (0, w))
    check("  the next start is a new NAS", (n.restart(), n.read("etc/feather/admin"), n.text("run/feather/alerts/settings-lost")), ("new", None, ""))
    n.write("etc/feather/admin", "tom:NEW\n")
    n.set("fresh")
    check("  with a new owner", (n.restart(), n.text("etc/feather/admin"), n.text("etc/feather/value")), ("loaded", "tom:NEW", "fresh"))
    n.close()
    # One disk was not there. It comes back later, alone and with the others
    n = ready()
    n.set("two")
    n.bays("sda")
    n.run("forget")
    n.bays("sda", "sdb")
    check("a disk from before comes back: still new", (n.restart(), n.read("etc/feather/admin")), ("new", None))
    n.write("etc/feather/admin", "tom:NEW\n")
    n.set("fresh")
    check("  and it gets the new ones", {n.blocks(p)[-1][2]["etc/feather/admin"] for p in ("flash", "sda", "sdb")}, {b"tom:NEW\n"})
    n.close()
    n = ready()
    n.bays()
    n.run("forget")
    n.bays("sdb")
    check("only the flash was there, and then an old disk", (n.restart(), n.read("etc/feather/admin")), ("new", None))
    n.close()
    # Stage 1: both disks were made new without "forget", so there is no number to go on from. An old disk comes back
    n = Nas("qts", 2)
    for d in ("sda", "sdb"):
        n.put(d, 0, block(int(time.time()) // 2 * 2 - 1000, dict(ADMIN, **{"etc/feather/value": b"old"})))
    n.new_disk("sda")
    n.bays("sda")
    n.restart()
    n.write("etc/feather/admin", "tom:NEW\n")
    n.set("fresh")
    n.bays("sda", "sdb")
    check("stage 1, clean disk, and one from before comes back", (n.restart(), n.text("etc/feather/admin")), ("loaded", "tom:NEW"))
    n.close()
    todo, bases = [], []
    for flash, disks in (("ours", 2), ("ours", 1), ("qts", 2)):
        base = ready(flash, disks)
        base.set("two")
        assert base.restart() == "loaded"
        bases.append(base)
        todo += [(cut_forget, base, flash, disks, k, how) for k in range(1, 2 * (disks + (flash == "ours")) + 1) for how in (HOW if k == 1 else ("erased", "torn"))]
    gone = each(todo)
    for b in bases:
        b.close()
    print("      %d power cuts while forgetting: %d before the first block was complete, and nothing has happened. Otherwise a new NAS" % (len(gone), gone.count(False)))


def refused():
    n = ready()
    n.power(bad=["mtdblock4"])
    check("the flash cannot be written: the disks have the new ones", (n.set("two"), n.restart(), n.text("etc/feather/value")), (0, "loaded", "two"))
    n.power(bad=["mtdblock4", "sda", "sdb"])
    check("no place can be written: a message", (n.set("three"), n.text("run/feather/alerts/settings")), (1, "The settings could not be stored."))
    n.restart()
    n.power(bad=["sda"])
    check("forget: one disk refuses, and it says so", (n.run("forget"), "disk:sda" in n.out, n.restart()), (1, True, "new"))
    n.restart()
    n.close()
    n = ready()
    n.power(bad=["mtdblock4", "sda", "sdb"])
    check("forget: nothing can be written, nothing has happened", (n.run("forget"), n.restart(), n.text("etc/feather/value")), (1, "loaded", "one"))
    n.close()


def erased():
    """an erased block has no end of a line. "read" of the shell would take it byte by byte, and a start with six of them more than a minute longer"""
    n = ready()
    for p in ("flash", "sda", "sdb"):
        for s in (0, 1):
            n.put(p, s, bytes(KB64) if p == "sda" else b"\xff" * KB64)
    n.set("two", save=False)
    # The kernel counts for a process and for its children that have ended
    r = subprocess.run(["sh", "-c", 'busybox sh "$0" save > /dev/null 2>&1; cat /proc/$$/io', n.t + "/usr/lib/feather/settings"], capture_output=True, text=True, env=dict(os.environ, LC_ALL="C"))
    calls = int(re.search(r"syscr: (\d+)", r.stdout)[1])
    check("erased blocks are not read byte by byte: %d reads" % calls, calls < 60000)
    check("  and the settings are stored", n.blocks("sda")[-1][2]["etc/feather/value"], b"two")
    n.close()


def no_area():
    """a disk without a boot area is asked for it once, not at every "save": it may sleep"""
    n = ready(disks=1)
    n.new_disk("sdb", area=False)
    n.bays("sda", "sdb")
    n.set("two")
    listed = n.text("run/feather/no-area")
    # If it were read again, it would be found now
    with open(n.t + "/dev/sdb", "r+b") as f:
        f.seek(AREA)
        f.write((L["AREA_MAGIC"] + "\n").encode())
    n.set("three")
    check("a disk without a boot area is read only once", (listed, len(n.blocks("sdb"))), ("sdb %d" % n.seq, 0))
    os.unlink(n.t + "/run/feather/no-area")     # as boot-ctl does it when it has made the place
    n.set("four")
    check("  with a new boot area it gets the settings", n.blocks("sdb")[-1][2]["etc/feather/value"], b"four")
    n.new_disk("sdb", area=False)
    os.rename(n.t + "/dev/sdb", n.t + "/dev/away")
    n.set("five")
    check("  one that cannot be read is asked again later", n.text("run/feather/no-area"), "")
    n.close()


if __name__ == "__main__":
    if os.geteuid() == 0:                       # it needs no rights, so it shall have none
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    began = time.time()
    parts = [f for f in (cuts, forget, two_disks, facts, newer_version, where_it_looks, newest, lost, refused, no_area, erased) if f.__name__ in sys.argv[1:] or not sys.argv[1:]]
    assert parts, "no such part"
    with ThreadPoolExecutor(3) as p:            # each works in folders of its own
        list(p.map(lambda f: f(), parts))
    print("%s settings: %.0f s" % ("FAILED %d:" % len(failed) if failed else "ok   ", time.time() - began))
    sys.exit(bool(failed))
