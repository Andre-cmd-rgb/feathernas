#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The script "settings" on files instead of disks and a flash chip, with power cuts at every write.

  tests/test_settings.py [PART...]     needs busybox, no root. Part of "make check". PART: a function at the end, like "cuts"

Its absolute paths are moved into a folder, and "dd" is replaced where it writes: that one counts and can lose the power in the middle
of a write. A flash chip erases 256 KB before it writes anything into them. Everything else is the real script in the real shell.
"""
import fcntl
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
        s, n = re.subn(r"(?<![\w.$/}])/(run|usr/lib|etc|sys|proc|srv|dev(?!/null))/", self.t + r"/\1/", SCRIPT)
        assert n > 30
        for a, b in (('"/$f"', f'"{self.t}/$f"'), ('"/$f/"', f'"{self.t}/$f/"'), ('"/$(dirname', f'"{self.t}/$(dirname'), ("(cd / &&", f"(cd {self.t} &&"), ("tar -C / -cf", f"tar -C {self.t} -cf")):
            assert a in s, a
            s = s.replace(a, b)
        # Nothing of this computer may be left in it, or the test would write there
        for line in s.split(chr(10)):
            code = re.sub(r"(^|[ ;])#.*", "", line).replace("/dev/null", "").replace(self.t, "T")
            assert not re.search(r'(^|[ =(<>])"?/[A-Za-z$*. ]', code) or "$((" in code, line
        # What reads is the real "dd", without what a file in memory cannot do
        s, n = re.subn("\nset -u\n", f"\nset -u\n. {self.t}/bin/instead\n", s)
        assert n == 1
        a = "sh -c '"                                   # a program that is asked aside, see \"ask\"
        assert s.count(a) == 1
        s = s.replace(a, f"busybox sh -c '. {self.t}/bin/instead; ")
        self.write("bin/instead", """
dd() {
	dd_=
	# Written to what is open already
	case " $* " in *" of="*) ;; *" seek="*) %s/bin/dd "$@" of="$(readlink /proc/self/fd/4)"; return ;; esac
	for dd_a; do case $dd_a in of=%s/dev/*) %s/bin/dd "$@"; return ;; iflag=*) ;; *) dd_="$dd_ $dd_a" ;; esac; done
	case $dd_ in *if=*/dev/*skip=*) dd_f=${dd_#*if=} dd_s=${dd_#*skip=}; ! grep -qx "${dd_f%%%% *} ${dd_s%%%% *}" %s/noread || return 1
		sleep "$(sed -n "s#^${dd_f%%%% *} ${dd_s%%%% *} ##p" %s/slow-places)0" ;; esac
	command dd $dd_
}
mdadm() { cat %s/mdadm/"${2##*/}" 2> /dev/null; }
mountpoint() { [ -d "$2" ]; }
""" % (self.t, self.t, self.t, self.t, self.t, self.t))
        self.write("usr/lib/feather/settings", s)
        self.write("usr/lib/feather/bays", f"#!/bin/sh\ncat {self.t}/bays\n")
        self.write("usr/lib/feather/looking", f"#!/bin/sh\n[ -s {self.t}/looking ] || exit 1\nhead -n 1 {self.t}/looking | sh\nsed -i 1d {self.t}/looking\n")
        self.write("usr/lib/feather/disk-name", f"#!/bin/sh\n[ $1 != serial ] || {{ cat {self.t}/sys/block/$2/serial; exit; }}\necho Disk\n")
        self.write("bin/dd", DD % (sys.executable, self.t, BLOCK, BLOCK, BLOCK))
        os.mkdir(self.t + "/mdadm")
        self.write("sys/class/net/eth0/address", MAC + "\n")
        self.write("sys/class/net/eth0/addr_assign_type", "0\n")
        self.write("dev/kmsg", "")
        self.write("looking", "")
        self.write("noread", "")
        self.write("slow-places", "")
        os.symlink("/proc/uptime", self.t + "/proc/uptime")
        self.write("usr/lib/feather/disks", "#!/bin/sh\n[ -e %s/slow ] && sleep 100\ncat %s/list 2> /dev/null && exit\n" % (self.t, self.t)
                   + """echo '{"data":"none"}'; sed 's/.* \\(.*\\)/{"name":"\\1","state":"foreign"}/' %s/bays\n""" % self.t)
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

    def made(self, name):
        """When it was written. feather-board beeps for a message that is newer than the last one"""
        return os.stat(f"{self.t}/{name}").st_mtime_ns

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
        self.write(f"sys/block/{d}/serial", f"SN-{self.seq}")

    def data_area(self, d, name="feather-data", uuid="1:2:3:4"):
        self.write(f"sys/block/{d}/{d}2/start", "1\n")
        self.write(f"mdadm/{d}2", f"     Array UUID : {uuid}\n           Name : nas:{name}  (local to host nas)\n")

    def noread(self, *places):
        """("sda", 0) = this block gives a read error, ("sda", None) = the name of the boot area does. Nothing = all can be read"""
        self.write("noread", "".join(f"{self.t}/dev/{d} {AREA // 512 if s is None else (AREA + SLOT[s]) // KB64}\n" for d, s in places))

    def slow(self, *places):
        """("sda", 0, 2) = this block needs 20 seconds for each answer"""
        self.write("slow-places", "".join(f"{self.t}/dev/{d} {(AREA + SLOT[s]) // KB64} {tens}\n" for d, s, tens in places))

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
        for f in ("usr/lib/feather/settings", "usr/lib/feather/bays", "usr/lib/feather/looking", "bin/dd", "bin/instead"):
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
        n.write("etc/feather/data.conf", "mode=mirror\nuuid=1:2:3:4\n")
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
    old, new = (block(k, dict(ADMIN, **{"etc/feather/value": v, "etc/feather/stored-before": b"this %d\n" % k})) for k, v in ((1798100000, b"older"), (1798200001, b"newer")))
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
    first = block(1798000100, dict(ADMIN, **{"etc/feather/value": b"full", "etc/feather/stored-before": ("this 1798000100\n" + "".join("%d %021x\n" % (1798000000 + i, i) for i in range(100))).encode()}))
    n.put("sda", 0, first)
    n.put("sdb", 0, first)
    n.bays("sda")
    for i in range(3):
        n.restart()
        n.set("more %d" % i)
    n.bays("sda", "sdb")
    check("  with a full list", (n.restart(), n.run("save"), values(n, "sda", "sdb"), notes(n)), ("loaded", 0, [b"more 2"] * 2, ""))
    lines = [x for x in n.blocks("sda")[-1][2]["etc/feather/stored-before"].splitlines() if x[:1].isdigit()]
    check("  which stays short, the newest last", (len(lines), lines == sorted(set(lines))), (100, True))
    n.close()
    n = ready("qts", 2)                                 # cannot be read back, although it is there
    n.power(bad=["sda", "sdb"])
    n.set("two")
    n.power()
    check("after a failed save the next one works", (n.set("three"), values(n, "sda", "sdb"), n.text("run/feather/alerts/settings")), (0, [b"three"] * 2, ""))
    n.close()


REFUSED, DEAD, READ_ME = "1798150000\n", "SERIAL9 1798140000\n", "Files may be missing.\n"

def apart(late):
    """Both have the same. Then sdb is used alone and fails, and sda is used alone after that"""
    n = ready("qts", 2)
    n.set("two")
    n.bays("sdb")
    n.restart()
    n.write("etc/feather/disks-refused", REFUSED)
    n.write("etc/feather/failed-disks", DEAD)
    n.write("etc/feather/notes/repaired", READ_ME)
    n.write("etc/feather/compare", "")
    n.write("etc/feather/kept-disks", "SERIAL7 1798130000\n")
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


def facts():
    """What a disk knows about failures is not lost when the settings of the other one win. What was settled does not come back"""
    want = "last", REFUSED.strip(), ["SERIAL1 1798160000", "SERIAL9 1798140000"], READ_ME.strip()
    for late in False, True:
        n = apart(late)
        check("facts about failures are taken over" + (", from a disk that comes later" if late else ""), (n.run("save"), got(n)), (0, want))
        check("  the page can read them", {os.stat(f"{n.t}/etc/feather/{f}").st_mode & 0o55 for f in ("notes", "notes/repaired", "notes/settings-sdb")}, {0o55, 0o44})
        n.run("save")
        check("  the wish to compare both halves as well, and a disk that has the only copy of something", (n.read("etc/feather/compare"), n.text("etc/feather/kept-disks")), (b"", "SERIAL7 1798130000"))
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


def long_away():
    """What is settled stays settled, however long a disk is away"""
    # The same if it was away for more changes than the list has, over some restarts. Its serial number is enough for that
    n = ready("qts", 2)
    n.write("etc/feather/failed-disks", DEAD)
    n.set("two")
    n.bays("sda")
    os.remove(f"{n.t}/etc/feather/failed-disks")
    for i in range(105):
        n.set("change %d" % i)
        if i % 40 == 39:
            n.restart()
    n.bays("sda", "sdb")
    check("  also after 105 changes", (n.restart(), n.run("save"), values(n, "sda", "sdb"), n.text("etc/feather/failed-disks"), n.read("etc/feather/notes/settings-sdb")), ("loaded", 0, [b"change 104"] * 2, "", None))
    n.close()


def settled():
    """What was settled or belongs to an earlier life stays away"""
    # An older state of the same settings brings back nothing that a person has settled since
    n = ready("qts", 2)
    n.write("etc/feather/disks-refused", REFUSED)
    n.write("etc/feather/failed-disks", DEAD)
    n.set("two")
    n.bays("sda")
    for f in "disks-refused", "failed-disks":
        os.remove(f"{n.t}/etc/feather/{f}")
    n.set("settled")
    n.bays("sda", "sdb")
    check("what is settled stays settled", (n.restart(), n.run("save"), n.text("etc/feather/disks-refused"), n.text("etc/feather/failed-disks"), n.read("etc/feather/notes/settings-sdb")), ("loaded", 0, "", "", None))
    n.close()
    # Blocks of an older version have no list. Then the lower number is only older
    n = Nas("qts", 2)
    n.put("sda", 0, block(44, dict(ADMIN, **{"etc/feather/value": b"44"})))
    n.put("sdb", 1, block(41, dict(ADMIN, **{"etc/feather/value": b"41", "etc/feather/failed-disks": DEAD.encode()})))
    check("  first start after an older version", (n.restart(), n.run("save"), values(n, "sda", "sdb"), n.text("etc/feather/failed-disks"), n.read("etc/feather/notes/settings-sdb")), ("loaded", 0, [b"44"] * 2, "", None))
    n.close()
    # A new owner after "forget", and a disk from before comes back days later
    n = ready("qts", 2)
    n.write("etc/feather/failed-disks", DEAD)
    n.write("etc/feather/notes/repaired", READ_ME)
    n.set("two")
    n.bays("sda")
    n.run("forget")
    n.restart()
    n.write("etc/feather/admin", "tom:NEW\n")
    n.set("fresh")
    n.restart()
    n.set("fresh 2")
    n.restart()
    n.bays("sda", "sdb")
    check("  nothing of an earlier owner", (n.restart(), n.run("save"), n.text("etc/feather/admin"), values(n, "sda", "sdb"), n.text("etc/feather/failed-disks"), n.read("etc/feather/notes/repaired"), NOTE in n.text("etc/feather/notes/settings-sdb")), ("loaded", 0, "tom:NEW", [b"fresh 2"] * 2, "", None, True))
    n.close()
    # Second line of "disks-refused", as "disks" and "watch" write it. The worse one wins: "filling", then none, then "itself" and "gone"
    for ours, theirs, want in ((None, "1798150000\nitself\n", "1798150000\nitself"), (None, "1798150000\ngone\n", "1798150000\ngone"), (None, "1798150000\nfilling\n", "1798150000\nfilling"),
                               ("1798160000\nitself\n", "1798150000\n", "1798150000"), ("1798160000\n", "1798150000\ngone\n", "1798160000"), ("1798160000\n", "1798150000\nfilling\n", "1798150000\nfilling"),
                               (None, "1798150000\n../nonsense\n", "1798150000")):
        n = ready("qts", 2)
        n.set("two")
        n.bays("sdb")
        n.restart()
        n.write("etc/feather/disks-refused", theirs)
        n.set("on sdb")
        n.bays("sda")
        n.restart()
        if ours:
            n.write("etc/feather/disks-refused", ours)
        time.sleep(1.1)
        n.set("on sda")
        n.set("last")
        n.bays("sda", "sdb")
        check(f"disks-refused: {ours!r} and {theirs!r}", (n.restart(), n.run("save"), n.text("etc/feather/disks-refused")), ("loaded", 0, want))
        n.close()
    # A person has filled a new disk from it since: the old mark does not come back, one from later does
    for settled, want in ("1798140000", ""), ("1798139999", DEAD.strip()):
        n = apart(False)
        n.write("etc/feather/failures-settled", f"SERIAL9 {settled}\n")
        n.run("save")
        check(f"settled at {settled}", DEAD.strip() in n.text("etc/feather/failed-disks"), bool(want))
        n.close()
    # The note about a pairing alone is not worth a write, it goes with the next change
    n = ready("qts", 2)
    n.run("save")
    w = n.writes()
    n.write("etc/feather/failures-settled", "SERIAL9 1798140000\n")
    check("the pairing alone: nothing is written", (n.run("save"), n.writes() - w), (0, 0))
    n.set("two")
    check("  it goes with the next change", (n.restart(), n.text("etc/feather/failures-settled")), ("loaded", "SERIAL9 1798140000"))
    n.close()
    n = ready("qts", 2)
    check("a block without a list: no error in the log", "open" in n.out, False)
    n.close()
    # Folders and people that only the other disk has are named
    n = ready("qts", 2)
    conf = "[global]\n\tx = y\n[Files]\n\tpath = %s/srv/data/Files\n[Deep]\n\tpath = %s/srv/data/Work/deep/\n" % (n.t, n.t)
    n.write("etc/ksmbd/ksmbd.conf", conf)
    n.write("etc/ksmbd/ksmbdpwd.db", "robin:eA==\n")
    n.set("two")
    n.bays("sdb")
    n.write("etc/ksmbd/ksmbd.conf", conf + "[Photos]\n\tpath = /srv/data/Photos\n[My things]\n\tpath = /srv/data/My things\n")
    n.write("etc/ksmbd/ksmbdpwd.db", "robin:eA==\nkim:eA==\n")
    n.set("on sdb")
    n.bays("sda")
    n.restart()
    time.sleep(1.1)
    n.set("on sda")
    n.set("last")
    n.bays("sda", "sdb")
    n.restart()
    n.run("save")
    check("people that are missing now", "people: kim. They have no login now." in n.text("etc/feather/notes/settings-sdb"))
    check("  the data area is not open yet", (n.run("folders"), "Folders" in n.text("etc/feather/notes/settings-sdb")), (0, False))
    for f in ("Files", "Work/deep", "Photos", "My things", "lost+found"):
        os.makedirs(f"{n.t}/srv/data/{f}")
    n.run("folders")
    n.run("folders")
    said = n.text("etc/feather/notes/settings-sdb")
    check("  folders that nobody shares", (said.endswith("nobody shares now: My things, Photos. They are still there: add them again with the same names."), said.count("Folders"), len(said) < 1000), (True, 1, True))
    n.close()
    # One place cannot be written, and the power fails in the next one, which has the facts
    for how in "erased", "half", "torn":
        n = apart(False)
        n.power(2, how, bad=["sda"])
        check(f"facts: the first place refuses, cut in the second ({how})", n.run("save"), "off")
        n.restart()
        n.run("save")
        check("  nothing is lost", got(n)[1:], ("1798150000", ["SERIAL1 1798160000", "SERIAL9 1798140000"], READ_ME.strip()))
        n.close()
    # This start has the older settings, the newer ones come late, and then a disk fails
    n = ready("qts", 2)
    n.set("two")
    n.bays("sda")
    n.restart()
    n.put("sdb", 0, block(int(time.time()) // 2 * 2 + 1000, dict(ADMIN, **{"etc/feather/value": b"newer"})))
    n.bays("sda", "sdb")
    n.write("etc/feather/failed-disks", DEAD)
    check("a failure while newer settings wait for the restart", (n.run("save"), n.restart(), n.text("etc/feather/value"), n.run("save"), n.text("etc/feather/failed-disks")), (1, "loaded", "newer", 0, DEAD.strip()))
    n.close()


def undone():
    """What was changed and undone while one place could not be written stays undone"""
    for how in "a disk refuses", "no disk takes it", "a disk with newer ones is waiting":
        n = ready("qts", 2)
        n.run("save")
        assert n.restart() == "loaded"
        if "newer" in how:
            n.put("sdb", 0, block(int(time.time()) // 2 * 2 + 1000, dict(ADMIN, **{"etc/feather/value": b"newer"})))
            n.new_disk("sdc")
            n.bays("sda", "sdb")
            n.write("sys/block/sdb/diskseq", "99\n")
        else:
            n.power(bad=["sdb"] if how.startswith("a disk") else ["sda", "sdb"])
        n.set("a change")
        n.set("one")
        if "newer" in how:
            n.bays("sda")
        n.power()
        check(f"undone while {how}", (n.restart(), n.text("etc/feather/value")), ("loaded", "one"))
        n.close()
    # The same for the mark of a disk
    n = ready("qts", 2)
    n.run("save")
    n.restart()
    n.power(bad=["sdb"])
    n.write("etc/feather/failed-disks", DEAD)
    n.run("save")
    os.remove(n.t + "/etc/feather/failed-disks")
    n.run("save")
    n.power()
    check("a mark that was taken back", (n.restart(), n.text("etc/feather/failed-disks")), ("loaded", ""))
    n.close()
    # The message about newer settings goes when that disk is taken out
    n = ready("qts", 1)
    n.run("save")
    n.new_disk("sdb")
    n.put("sdb", 0, block(int(time.time()) // 2 * 2 + 1000, dict(ADMIN, **{"etc/feather/value": b"newer"})))
    n.bays("sda", "sdb")
    check("a disk with newer settings", (n.run("save"), n.read("run/feather/alerts/settings-late") is not None), (1, True))
    n.bays("sda")
    check("  is taken out again: no message", (n.run("save"), n.read("run/feather/alerts/settings-late"), n.restart(), n.text("etc/feather/value")), (0, None, "loaded", "one"))
    n.close()


def one_place_has_not():
    """One disk does not store a change, the other one does. It says so until all have it, and somebody tries again"""
    n = ready("qts", 2)
    n.run("save")
    n.power(bad=["sdb"])
    check("one disk does not store the change: a message", (n.set("nobody may enter"), "has not stored" in n.text("run/feather/alerts/settings")), (0, True))
    check("  it stays as long as that is so", (n.run("save"), "has not stored" in n.text("run/feather/alerts/settings")), (0, True))
    n.power()
    check("  the next save goes everywhere, and it is gone", (n.run("save"), n.read("run/feather/alerts/settings")), (0, None))
    n.bays(None, "sdb")
    check("  then this disk alone has the change as well", (n.restart(), n.text("etc/feather/value")), ("loaded", "nobody may enter"))
    n.close()



def address_on_trial():
    """While a new network address is on trial, a "save" stores the last good one. When somebody confirms the new one, that is stored"""
    for how, now in ("confirmed", "mode = static new\n"), ("not confirmed", "mode = auto\n"):
        n = ready("ours", 2)
        n.write("etc/feather/network", "mode = auto\n")
        n.run("save")
        n.write("etc/feather/network", "mode = static new\n")
        n.write("run/feather/network.good", "mode = auto\n")
        n.set("something else, meanwhile")
        kept = [b[-1][2]["etc/feather/network"] for b in (n.blocks("flash"), n.blocks("sda"), n.blocks("sdb"))]
        check("an address on trial is not stored", kept, [b"mode = auto\n"] * 3)
        os.remove(n.t + "/run/feather/network.good")  # what "network confirm" does, or the end of the two minutes
        n.write("etc/feather/network", now)
        n.run("save")
        before = n.writes()
        n.run("save")
        check(f"  {how}: the next start has the right one, and nothing is written twice", (n.writes() == before, n.restart(), n.read("etc/feather/network")), (True, "loaded", now.encode()))
        n.close()


def not_ready():
    """"forget" does nothing, and says why, unless every disk is in use, has not failed and answers"""
    one = '{"name":"sd%s","state":"%s","detail":"","files":%s,"failed":%d,"keep":false}'
    ok = one % ("a", "member", "false", 0)
    for name, data, second, why in (("both in use", "ok", one % ("b", "member", "false", 0), None), ("one disk", "ok", None, None), ("not set up", "none", one % ("b", "foreign", "false", 0), None),
                                    ("a failed disk", "degraded", one % ("b", "foreign", "false", 1798191244), "stopped working"), ("failed, and still a member", "degraded", one % ("b", "member", "false", 1798191244), "stopped working"),
                                    ("one that is not in use", "ok", one % ("b", "blank", "false", 0), "not in use"), ("files that are not in use", "none", one % ("b", "feather", "true", 0), "not in use"),
                                    ("one that was silent at the start", "ok", None, "did not answer when the NAS started"), ("no list", None, None, "could not look")):
        n = ready("qts", 2)
        if name == "one disk":
            n.bays("sda")
        n.write("list", "" if data is None else '{"data":"%s","disks":[%s]}' % (data, ",".join(x for x in (ok, second) if x)))
        b = n.read("dev/sda"), n.read("dev/sdb")
        code = n.run("forget")
        check(f"forget with {name}", (code, "Nothing was done" in n.out and (why or "?") in n.out, b == (n.read("dev/sda"), n.read("dev/sdb"))), (0, False, False) if why is None else (1, True, True))
        n.close()
    # md has just thrown one out, and nobody has noted it yet
    n = ready("qts", 2)
    n.write("sys/block/md0/md/dev-sdb2/state", "faulty,write_error\n")
    check("forget with a disk that has just failed", (n.run("forget"), "just stopped working" in n.out), (1, True))
    n.close()
    # A disk that gives no answer, at the first question and in the middle of the storing
    n = ready("qts", 2)
    os.remove(n.t + "/dev/sdb")
    os.mkfifo(n.t + "/dev/sdb")
    s = n.text("usr/lib/feather/settings")
    n.write("usr/lib/feather/settings", s.replace("[ $i -lt 30 ]", "[ $i -lt 3 ]").replace("[ $i -lt 300 ]", "[ $i -lt 10 ]") + "\n")
    b, t = n.read("dev/sda"), time.time()
    check("forget with a disk that does not answer", (n.run("forget"), "does not answer" in n.out, n.read("dev/sda") == b, time.time() - t < 20), (1, True, True, True))
    # The other disk answers just while somebody looks who has answered: that must not count as "all of them"
    n.write("usr/lib/feather/settings", n.text("usr/lib/feather/settings").replace("[ ! -e \"$f\" ] ||", "sleep 0.1; mv {0}/sda.asked {0}/sda.ok 2> /dev/null; [ ! -e \"$f\" ] ||".format(n.t + "/run/feather/forget.d")) + "\n")
    check("  and the other one answers at that moment", (n.run("forget"), "does not answer" in n.out), (1, True))
    os.close(os.open(n.t + "/dev/sdb", os.O_RDWR))      # whoever still reads there comes to an end
    n.close()
    # The first one hangs and ends, with an error, while the second one is still storing: that one has worked all the same
    n = ready("qts", 2)
    s = n.text("usr/lib/feather/settings")
    n.write("usr/lib/feather/settings", s.replace("[ $i -lt 300 ]", "[ $i -lt 10 ]").replace("write_slot() {", 'write_slot() {\n\tcase $1 in *sda) sleep 3; return 1 ;; *) sleep 1.7 ;; esac', 1) + "\n")
    check("one hangs, the other one is slow", (n.run("forget"), "disk:sda" in n.out, "disk:sdb" in n.out, n.restart()), (1, True, False, "new"))
    n.close()
    # Somebody else is storing, and waits for a disk
    n = ready("qts", 2)
    s = n.text("usr/lib/feather/settings")
    n.write("usr/lib/feather/settings", s.replace("[ $i -lt 60 ] || nothing \"The settings", "[ $i -lt 2 ] || nothing \"The settings") + "\n")
    with open(n.t + "/run/feather/settings.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        check("forget while somebody stores", (n.run("forget"), "Nothing was done" in n.out), (1, True))
    check("  and after that", (n.run("forget"), n.restart()), (0, "new"))
    n.close()
    n = ready("qts", 2)
    s = n.text("usr/lib/feather/settings")
    n.write("usr/lib/feather/settings", s.replace("[ $i -lt 300 ]", "[ $i -lt 10 ]").replace("write_slot() {", 'write_slot() {\n\tcase $1 in *sdb) sleep 15 ;; esac', 1) + "\n")
    t = time.time()
    check("a disk that dies while it stores", (n.run("forget"), "disk:sdb" in n.out, time.time() - t < 14, n.restart()), (1, True, True, "new"))
    n.close()


def read_errors():
    """A block that cannot be read is not an empty one"""
    top = int(time.time()) // 2 * 2 + 1000      # the numbers are times, and "newest" has to stay newer than what is stored here
    newest = block(top, dict(ADMIN, **{"etc/feather/value": b"newest", "etc/feather/stored-before": b"this %d\n" % top}))
    n = ready("qts", 2)
    n.put("sdb", 0, newest)
    n.noread(("sdb", 0))
    b = n.read("dev/sdb")
    check("the newest block cannot be read: the older ones are in use, and it says so", (n.restart(), n.text("etc/feather/value"), n.run("save"), "cannot be read" in n.text("run/feather/alerts/settings-unread-sdb")), ("loaded", "one", 0, True))
    n.set("a change")
    n.set("another one")
    check("  nothing is written to that disk", n.read("dev/sdb") == b)
    n.noread()
    check("  it can be read later in this start: it is newer, and stays", (n.set("three"), "came late" in n.text("run/feather/alerts/settings-late"), n.read("dev/sdb") == b), (1, True, True))
    check("  after the restart it is in use", (n.restart(), n.text("etc/feather/value"), n.run("save"), values(n, "sda", "sdb"), n.read("run/feather/alerts/settings-unread-sdb")), ("loaded", "newest", 0, [b"newest"] * 2, None))
    n.noread(("sdb", 0), ("sdb", 1))
    check("  what was read once in this start may be written, also if it fails later", (n.set("four"), values(n, "sda", "sdb")), (0, [b"four"] * 2))
    n.close()
    n = ready("qts", 1)
    n.put("sda", 0, newest)
    n.noread(("sda", 0))
    b = n.read("dev/sda")
    check("the only disk: a change is not stored, and it says so", (n.restart(), n.set("x"), "not stored" in n.text("run/feather/alerts/settings"), n.read("dev/sda") == b), ("loaded", 1, True, True))
    check("  until somebody chooses it", (n.run("take", "sda"), n.set("y"), n.noread(), n.restart(), n.text("etc/feather/value")), (0, 0, None, "loaded", "y"))
    n.close()
    # Whose disk is it?
    for what in ((("sdb", None),), (("sdb", 0), ("sdb", 1))):
        n = ready("qts", 2)
        for s in 0, 1:
            n.put("sdb", s, block(900 + s, {"etc/feather/value": b"theirs"}, mark("00:08:9b:00:00:77")))
        n.noread(*what)
        b = n.read("dev/sdb")
        n.restart()
        n.set("two")
        check(f"a disk of another NAS that cannot be read: {len(what)}", (n.read("dev/sdb") == b, "sdb" in n.text("run/feather/foreign")), (True, False))
        n.noread()
        n.set("three")
        check("  asked again later: foreign", (n.read("dev/sdb") == b, n.text("run/feather/foreign").splitlines()[-1].split()[-1], n.read("run/feather/alerts/foreign-sdb") is not None), (True, "foreign", True))
        n.close()


def half_in_use():
    """Lost settings and two separate disks: it is not over while the second one is not in use"""
    n = Nas("qts", 2)
    for d, name, uuid in ("sda", "feather-data", "1:1:1:1"), ("sdb", "feather-data2", "2:2:2:2"):
        n.data_area(d, name, uuid)
    check("two separate disks without settings", n.restart(), "lost")
    n.owner()
    n.write("etc/feather/data.conf", "mode=single\nuuid=1:1:1:1\nuuid2=\n")
    n.write("etc/feather/setup-done", "")
    n.run("save")
    check("  only the first one is in use", (n.restart(), n.read("run/feather/settings.lost")), ("loaded", b""))
    n.write("etc/feather/data.conf", "mode=separate\nuuid=1:1:1:1\nuuid2=2:2:2:2\n")
    n.run("save")
    check("  both", (n.restart(), n.read("run/feather/settings.lost")), ("loaded", None))
    n.close()
    # "forget" keeps that the two halves may differ, and nothing else
    for name, content, want in (("disks-refused", "1798150000\n", b""), ("disks-refused", "1798150000\nfilling\n", b""), ("compare", "", b""), ("disks-refused", "1798150000\nitself\n", None), ("disks-refused", "1798150000\ngone\n", None), ("value", "x", None)):
        n = ready("ours", 2)
        n.write("etc/feather/" + name, content)
        n.run("save")
        got_ = n.run("forget"), n.restart(), n.read("etc/feather/compare"), n.read("etc/feather/disks-refused"), n.read("etc/feather/admin")
        check(f"forget with {name} {content!r}", got_, (0, "new", want, None, None))
        n.close()


CONF = "mode=mirror\nuuid=%s\nuuid2=\n"


def other_files():
    """Two disks of ours with different data areas: the later settings are in use, and the other disk keeps its own until a person has chosen"""
    def tried(forget):
        """A mirror "a:a:a:a" of sda and sdb. Then only sdc was in this NAS, with a data area of its own"""
        n = Nas("qts", 2)
        n.new_disk("sdc")
        n.run("load")
        n.write("etc/feather/data.conf", CONF % "a:a:a:a")
        n.write("etc/ksmbd/ksmbdpwd.db", "robin:eA==\nkim:eA==\n")
        n.owner()
        n.set("family")
        n.set("family 2")
        time.sleep(3.1)                             # the numbers are the time, and two quick changes can be two seconds ahead of it
        n.bays("sdc")
        n.restart()
        n.write("etc/feather/admin", "tom:NEW\n")
        n.write("etc/feather/data.conf", CONF.replace("mirror", "single") % "c:c:c:c")
        n.set("tried out")
        if forget:
            n.run("forget")
        n.bays("sdc", "sdb")
        return n
    for forget in False, True:
        n = tried(forget)
        b = n.read("dev/sdb")
        what = "forget on it" if forget else "a new data area"
        check(f"a disk that was only tried out, {what}: it is in use", (n.restart(), n.text("etc/feather/admin")), ("new", "") if forget else ("loaded", "tom:NEW"))
        for i in range(3):
            n.set("later %d" % i)
        check("  the disk with the files is not written, and the page says so", (n.read("dev/sdb") == b, "has settings and files of its own" in n.text("run/feather/alerts/other-files-sdb")), (True, True))
        n.restart()
        n.set("later still")
        check("  also not after another start", n.read("dev/sdb") == b)
        n.bays("sdb")
        check("  alone it has everything", (n.restart(), n.text("etc/feather/admin"), n.text("etc/feather/value"), n.read("run/feather/alerts/other-files-sdb")), ("loaded", "robin:SECRETHASH", "family 2", None))
        n.close()
        n = tried(forget)
        n.restart()
        check("  a person has chosen this disk: it gets the settings in use", (n.run("take", "sdb"), n.set("chosen"), values(n, "sdb", "sdc"), n.read("run/feather/alerts/other-files-sdb")), (0, 0, [b"chosen"] * 2, None))
        n.close()
    # "forget" with a power cut: the disks that were there are settled, also the one that was not reached
    n = ready("qts", 2)
    n.write("etc/feather/data.conf", CONF % "a:a:a:a")
    n.set("two")
    n.power(1, "done")
    check("forget, cut after the first disk", (n.run("forget"), n.restart()), ("off", "new"))
    n.write("etc/feather/admin", "tom:NEW\n")
    n.set("fresh")
    n.set("fresh 2")
    check("  the other one was there: nothing of it is left", (any(b"SECRETHASH" in str(x).encode() for x in n.blocks("sdb")), n.read("run/feather/alerts/other-files-sdb")), (False, None))
    n.close()
    # The files were changed on the same disks: the settings of before name other files, and somebody has made the new area on one of them
    n = ready("qts", 2)
    n.write("etc/feather/data.conf", CONF % "a:a:a:a")
    n.set("two")
    b = n.read("dev/sdb")
    n.write("etc/feather/data.conf", CONF.replace("mirror", "single") % "d:d:d:d")
    n.run("take", "sda")
    n.set("new area on sda")
    check("a new data area on one of two disks", (n.read("dev/sdb") == b, values(n, "sda")), (True, [b"new area on sda"]))
    n.close()
    # People are named also if nobody has a login now
    n = ready("qts", 2)
    n.write("etc/ksmbd/ksmbdpwd.db", "robin:eA==\nkim:eA==\n")
    n.set("two")
    n.bays("sdb")
    n.restart()
    n.set("on sdb")
    n.bays("sda")
    n.restart()
    os.remove(n.t + "/etc/ksmbd/ksmbdpwd.db")
    time.sleep(1.1)
    n.set("on sda")
    n.set("last")
    n.bays("sda", "sdb")
    n.restart()
    n.run("save")
    check("people, and nobody has a login now", "people: robin, kim. They" in n.text("etc/feather/notes/settings-sdb"))
    n.close()


def old_one_back():
    """Two separate disks. The first one was away, and a new one has its place. Then the old one is put in again: both of them name the second disk, but
    the old one still has files of its own, and alone it has to open them"""
    both = "mode=separate\nuuid=%s\nuuid2=2:2:2:2\n"
    n = Nas("qts", 2)
    n.new_disk("sdc")
    for d, name, uuid in ("sda", "feather-data", "1:1:1:1"), ("sdb", "feather-data2", "2:2:2:2"), ("sdc", "feather-data", "3:3:3:3"):
        n.data_area(d, name, uuid)
    n.run("load")
    n.write("etc/feather/data.conf", both % "1:1:1:1")
    n.owner()
    n.set("one")
    n.set("two")
    time.sleep(3.1)
    n.bays("sdc", "sdb")                                # as "disks replace" does it
    n.restart()
    n.write("etc/feather/data.conf", both % "3:3:3:3")
    n.run("take", "sdc")
    n.power(bad=["sdb"])                                # the second disk has not got them when the power fails
    n.set("three")
    check("the new disk has the new pair, and the second disk the old one", [b"uuid=%s\n" % x in n.blocks(d)[-1][2]["etc/feather/data.conf"] for d, x in (("sdc", b"3:3:3:3"), ("sdb", b"1:1:1:1"))], [True, True])
    check("  the second disk gets them later: its files are in use", (n.restart(), n.set("four"), values(n, "sdc", "sdb"), n.read("run/feather/alerts/other-files-sdb")), ("loaded", 0, [b"four"] * 2, None))
    b = n.read("dev/sda")
    n.bays("sda", "sdb")
    check("the old one is back: it is not written, and the page says so", (n.restart(), n.run("save"), n.set("five"), n.read("dev/sda") == b, "has settings and files of its own" in n.text("run/feather/alerts/other-files-sda"), values(n, "sdb")),
          ("loaded", 0, 0, True, True, [b"five"]))
    n.bays("sda")
    check("  alone it opens its files", (n.restart(), n.text("etc/feather/data.conf") + "\n"), ("loaded", both % "1:1:1:1"))
    n.close()


def few_requests():
    """A dying disk takes long for each request. So a block is one request, and "save" asks for it once"""
    n = ready("qts", 2)
    n.run("save")
    s = n.text("bin/instead") + "\n"
    n.write("bin/instead", s.replace("dd() {\n", "dd() {\n\tcase \" $* \" in *\" iflag=direct \"*) echo \"$*\" >> %s/asked ;; esac\n" % n.t, 1))
    n.write("asked", "")
    check("a change is stored", (n.set("two"), values(n, "sda", "sdb")), (0, [b"two"] * 2))
    asked = n.text("asked").splitlines()
    # Both blocks of each disk, and once more the one that was written
    check("  with one request for each block", (len(asked), len(set(asked)), {re.search(r"bs=\S+ .*count=\d+", x)[0].split()[0] + " " + x.split("count=")[1].split()[0] for x in asked}), (6, 4, {"bs=64k 1"}))
    n.close()


def comes_late():
    """The disk in use has the files, and one that was tried out later is put in: no advice to restart, and the next start still uses the files"""
    n = Nas("qts", 2)
    n.bays("sda")
    n.run("load")
    n.write("etc/feather/data.conf", CONF.replace("mirror", "single") % "a:a:a:a")
    n.owner()
    n.set("family")
    n.bays("sdb")
    n.restart()
    n.write("etc/feather/admin", "tom:NEW\n")
    n.write("etc/feather/data.conf", CONF.replace("mirror", "single") % "c:c:c:c")
    time.sleep(2.1)
    n.set("tried out")
    top, b = n.blocks("sdb")[-1][0], n.read("dev/sdb")
    n.bays("sda")
    n.restart()
    check("the disk that was tried out is newer", n.blocks("sda")[-1][0] < top)
    n.bays("sda", "sdb")
    check("  it comes later: nobody has to restart", (n.run("save"), n.read("run/feather/alerts/settings-late"), "files of its own" in n.text("run/feather/alerts/other-files-sdb"), n.read("dev/sdb") == b), (0, None, True, True))
    check("  the disk with the files stays in use, also at the next start", (n.blocks("sda")[-1][0] > top, n.restart(), n.text("etc/feather/value"), n.read("run/feather/alerts/other-files-sda")), (True, "loaded", "family", None))
    check("  a person erases it: it gets the settings", (n.run("take", "sdb"), n.run("save"), values(n, "sda", "sdb"), any(b"NEW" in str(x).encode() for x in n.blocks("sdb"))), (0, 0, [b"family"] * 2, False))
    n.close()
    # Settings without any files do not win against those that have some
    n = Nas("qts", 2)
    n.put("sdb", 0, block(int(time.time()) // 2 * 2 + 1000, dict(ADMIN, **{"etc/feather/data.conf": (CONF % "a:a:a:a").encode()})))
    n.bays("sda")
    n.restart()
    n.set("nothing yet")
    n.bays("sda", "sdb")
    check("nothing is set up, and a disk with files comes late: restart", (n.run("save"), n.read("run/feather/alerts/settings-late") is not None, n.restart(), n.text("etc/feather/admin")), (1, True, "loaded", "robin:SECRETHASH"))
    n.close()


def unread():
    """Neither block of a disk can be read, or not even whether it has any"""
    for what in ((("sdb", None),), (("sdb", 0), ("sdb", 1))):
        n = ready("qts", 2)
        n.noread(*what)
        b = n.read("dev/sda"), n.read("dev/sdb")
        check(f"no block can be read: it says so ({len(what)})", (n.restart(), "cannot be read" in n.text("run/feather/alerts/settings-unread-sdb"), n.read("run/feather/alerts/settings-unread-sda")), ("loaded", True, None))
        check("  forget does nothing", (n.run("forget"), "Nothing was done" in n.out, b == (n.read("dev/sda"), n.read("dev/sdb")), n.text("run/feather/settings")), (1, True, True, "loaded"))
        made = n.made("run/feather/alerts/settings-unread-sdb")
        n.set("two")
        check("  still there after a change", (n.read("run/feather/alerts/settings-unread-sdb") is not None, values(n, "sda")), (True, [b"two"]))
        check("  and it is the same message: the NAS does not beep for it again", n.made("run/feather/alerts/settings-unread-sdb"), made)
        n.noread()
        check("  it can be read again: the message goes, and it gets the settings", (n.set("three"), n.read("run/feather/alerts/settings-unread-sdb"), values(n, "sda", "sdb")), (0, None, [b"three"] * 2))
        n.close()
    # A disk with other files is not wiped either
    n = ready("qts", 2)
    n.write("etc/feather/data.conf", CONF % "a:a:a:a")
    n.set("two")
    n.put("sdb", 0, block(1798000000, dict(ADMIN, **{"etc/feather/data.conf": (CONF % "f:f:f:f").encode()})))
    n.put("sdb", 1, b"\0" * KB64)
    b = n.read("dev/sdb")
    check("forget beside a disk with other files", (n.restart(), n.run("forget"), "Nothing was done" in n.out, n.read("dev/sdb") == b, n.restart()), ("loaded", 1, True, True, "loaded"))
    n.close()


def ended():
    """ "forget" is ended in the middle, and the NAS runs on"""
    for turns, state in ((0, "loaded"), (1, "forgotten"), (2, "forgotten")):
        for change in False, True:
            n = ready("qts", 2)
            n.run("save")
            s, at = n.text("usr/lib/feather/settings") + "\n", '\t\t\tlimited $number "$p"'
            assert s.count(at) == 1
            n.write("usr/lib/feather/settings", s.replace(at, '\t\t\t[ "${turns:-0}" -lt %d ] || kill -9 $$\n' % turns + at, 1))
            check(f"forget is ended after {turns} blocks", n.run("forget"), "off")
            n.write("usr/lib/feather/settings", s)
            if change:
                n.write("etc/feather/value", "a change")
            check("  the running NAS knows it", (n.run("save"), n.text("run/feather/settings")), (0, state))
            check("  the next start", (n.restart(), n.text("etc/feather/admin")), ("new", "") if turns else ("loaded", "robin:SECRETHASH"))
            n.close()
    # The write is done, but the state could not be noted any more
    n = ready("qts", 2)
    s = n.text("usr/lib/feather/settings") + "\n"
    n.write("usr/lib/feather/settings", s.replace("\t\t\t\tgood=1\n", "\t\t\t\tkill -9 $$\n", 1))
    check("ended just after the first block", (n.run("forget"), n.text("run/feather/settings")), ("off", "forgetting"))
    n.write("usr/lib/feather/settings", s)
    check("  a change does not bring the old login back", (n.set("a change"), n.text("run/feather/settings"), n.restart(), n.text("etc/feather/admin")), (0, "forgotten", "new", ""))
    n.close()
    # Written, but it cannot be checked
    n = ready("qts", 2)
    s = n.text("usr/lib/feather/settings") + "\n"
    n.write("usr/lib/feather/settings", s.replace("\tif store \"$@\"; then echo 0", "\tif store \"$@\" && false; then echo 0").replace("(tmp=$mine; if store \"$@\";", "(tmp=$mine; if store \"$@\" && false;"))
    check("written, but not checked: no word that nothing was done", (n.run("forget"), "Nothing was done" in n.out, "Restart the NAS" in n.out, n.text("run/feather/settings")), (1, False, True, "forgotten"))
    n.write("usr/lib/feather/settings", s)
    check("  and it stays like that", (n.run("save"), n.restart()), (0, "new"))
    n.close()


def choice():
    """A person has chosen a disk. What it knows about failures and people is not lost with that, and one failed write does not take the choice back"""
    def other():
        n = ready("qts", 2)
        n.write("etc/feather/data.conf", CONF % "a:a:a:a")
        n.set("two")
        n.put("sdb", 0, block(1798000000, dict(ADMIN, **{"etc/feather/data.conf": (CONF % "f:f:f:f").encode(), "etc/ksmbd/ksmbdpwd.db": b"anna:eA==\n", "etc/hostname": b"familie\n",
                                                         "etc/feather/kept-disks": b"WD-1 1798000001\nWD-2 1798000003 part\nWD-5 1798000005 whole\nWD-3 5 other\n", "etc/feather/catching-up": b"WD-4 1798000004\n", "etc/feather/compare": b"", "etc/feather/disks-refused": b"1798000002\nfilling\n"})))
        n.put("sdb", 1, b"\0" * KB64)
        n.restart()
        return n
    n = other()
    check("a disk with other files", n.read("run/feather/alerts/other-files-sdb") is not None)
    made = n.made("run/feather/alerts/other-files-sdb")
    check("  a change makes no new message of it", (n.set("x"), n.set("two"), n.made("run/feather/alerts/other-files-sdb")), (0, 0, made))
    code = n.run("facts", "sdb")
    note = n.text("etc/feather/notes/settings-sdb")
    check("  its files are chosen: what it knows is here before they are opened", (code, n.text("etc/feather/kept-disks"), n.text("etc/feather/catching-up"), n.read("etc/feather/compare"), n.text("etc/feather/disks-refused")), (0, "WD-1 1798000001\nWD-2 1798000003 part\nWD-5 1798000005 whole", "WD-4 1798000004", b"", "1798000002\nfilling"))
    check("  and a note names the people and the old name", ("people: anna. They" in note, "familie" in note, n.text("run/feather/settings.merged")), (True, True, "settings-sdb"))
    check("  then it gets the settings in use", (n.run("take", "sdb"), n.run("save"), values(n, "sda", "sdb")), (0, 0, [b"two"] * 2))
    n.close()
    # Its files are being opened, and somebody else stores something before "take": the note with the names stays
    n = other()
    n.run("facts", "sdb")
    n.write("etc/feather/data.conf", CONF % "f:f:f:f")
    n.run("save")
    note = n.text("etc/feather/notes/settings-sdb")
    check("a save between facts and take", ("people: anna. They" in note, "familie" in note, values(n, "sdb")), (True, True, [b"two"]))
    n.close()
    n = ready("qts", 2)
    n.run("save")
    check("a disk whose settings are known here: no note", (n.run("facts", "sda", "sdb"), n.read("etc/feather/notes/settings-sda"), n.read("etc/feather/notes/settings-sdb")), (0, None, None))
    n.close()
    n = other()
    n.run("take", "sdb")
    n.power(bad=["sdb"])
    n.set("three")
    n.power()
    check("a write to a chosen disk fails once: it is still chosen", (n.set("four"), values(n, "sda", "sdb"), n.read("run/feather/alerts/other-files-sdb"), n.read("run/feather/settings.taken")), (0, [b"four"] * 2, None, None))
    check("  and nothing of before is left on it", any("familie" in str(x) for x in n.blocks("sdb")), False)
    n.close()


def swapped():
    """Another disk gets the name of one of ours while somebody stores: nothing is written to it"""
    for words, before in (("save",), None), (("forget",), None), (("save",), "take"):
        for moment in "before it is opened", "while it is opened":
            n = ready("qts", 2)
            n.run("save")
            if before:
                n.run(before, "sdb")
            stranger = random.Random(5).randbytes(1 << 20)
            n.write("dev/new", b"")
            with open(n.t + "/dev/new", "wb") as f:
                f.truncate(AREA)
                f.seek(AREA)
                f.write((L["AREA_MAGIC"] + "\n").encode().ljust(512, b"\0") + stranger[512:])
            b = n.read("dev/new")
            t = n.t
            swap = f"[ $d != sdb ] || [ ! -e {t}/dev/new ] || {{ mv {t}/dev/new {t}/dev/sdb; echo 77 > {t}/sys/block/sdb/diskseq; }}\n"
            s, at = n.text("usr/lib/feather/settings") + "\n", f'[ -e "{t}/dev/$d" ] && exec 4<>'
            check("  the place in the script", s.count(at), 1)
            n.write("usr/lib/feather/settings", s.replace(at, swap + at) if moment.startswith("before") else s.replace("echo \"$judged\" |", swap + "echo \"$judged\" |", 1))
            n.write("etc/feather/value", "two")
            code = n.run(*words)
            check(f"{before or ''} {words[0]}, another disk {moment}", (n.text("sys/block/sdb/diskseq"), n.read("dev/sdb") == b, ("on: disk:sdb" if words == ("forget",) else "another disk now") in n.out, code), ("77", True, True, 1 if words == ("forget",) else 0))
            if words == ("save",):
                check("  the other one has it", values(n, "sda"), [b"two"])
                n.write("usr/lib/feather/settings", s)
                check("  the new one is judged by itself", (n.run("judge"), "sdb 77 own" in n.text("run/feather/foreign")), (0, True))
            n.close()


def held():
    """Every disk is open from before it is judged until the end, so nobody else can get its name. What goes on in the background does not keep it"""
    # It looks at what it has inherited itself: not every computer lets one process look at the open files of another one
    n = ready("qts", 2)
    s, look = n.text("usr/lib/feather/settings") + "\n", "{ echo %s; for f in /proc/self/fd/[567]; do readlink $f; done; } >> " + n.t + "/held\n"
    n.write("usr/lib/feather/settings", s.replace("judge() {\n", "judge() {\n" + look % "judge", 1).replace("write_slot() { # place slot < file\n", "write_slot() { # place slot < file\n" + look % "write", 1))
    both = f"{n.t}/dev/sda\n{n.t}/dev/sdb"
    n.write("etc/feather/value", "two")
    for words, want in (("save",), ["judge", both, "write", both, "write", both]), (("take", "sdb"), ["judge", both, "judge", both]), (("facts", "sdb"), ["judge", both]), (("forget",), ["judge", both] + ["write"] * 4):
        n.write("held", "")
        check(f"{words[0]}: the disks are held", (n.run(*words), n.text("held")), (0, "\n".join(want)))
    n.close()


def newer_version():
    """Settings in a format that this version does not know, and archives that it cannot unpack"""
    future = b"FEATHER2 1798300000 something else\n".ljust(KB64, b"x")
    n = Nas("qts", 1)
    n.put("sda", 0, future)
    b = n.read("dev/sda")
    check("only settings of a newer version: lost, not new", (n.restart(), "newer version" in n.text("run/feather/alerts/settings-newer")), ("lost", True))
    n.owner()
    check("  they stay, and with a new login it says that nothing is stored", (n.set("x"), n.read("dev/sda") == b, "not stored" in n.text("run/feather/alerts/settings")), (1, True, True))
    check("  until somebody chooses this disk", (n.run("take", "sda"), n.set("y"), n.restart(), n.text("etc/feather/value"), n.read("run/feather/alerts/settings-newer")), (0, 0, "loaded", "y", None))
    n.close()
    # A newer version was on trial, has stored something on every disk, and this one is back
    n = ready("qts", 2)
    for d in ("sda", "sdb"):
        n.put(d, 0, future)
    b = n.read("dev/sda"), n.read("dev/sdb")
    check("a newer version was tried: ours are still in use", (n.restart(), n.text("etc/feather/admin"), n.text("etc/feather/value"), n.run("save"), n.read("run/feather/alerts/settings")), ("loaded", "robin:SECRETHASH", "one", 0, None))
    check("  a change is not stored, and it says so", (n.set("x"), "not stored" in n.text("run/feather/alerts/settings"), b == (n.read("dev/sda"), n.read("dev/sdb"))), (1, True, True))
    check("  taken back: no message", (n.set("one"), n.read("run/feather/alerts/settings")), (0, None))
    n.close()
    n = ready("qts", 2)
    n.bays()
    check("all disks are gone, nothing has changed: no message", (n.run("save"), n.read("run/feather/alerts/settings")), (0, None))
    check("  something is changed", (n.set("two"), "not stored" in n.text("run/feather/alerts/settings")), (1, True))
    n.bays("sda", "sdb")
    check("  they come back", (n.run("save"), n.read("run/feather/alerts/settings"), values(n, "sda", "sdb")), (0, None, [b"two"] * 2))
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


def cut_slot():
    """Each disk loses its older block, never its newest, also if it was behind the others"""
    for how in HOW:
        n = Nas("qts", 2)
        blocks = {k: block(1798000000 + k, dict(ADMIN, **{"etc/feather/value": b"%d" % k})) for k in (9, 10, 11)}
        for d, k in (("sda", 10), ("sda", 11), ("sdb", 9), ("sdb", 10)):
            n.put(d, k % 2, blocks[k])
        assert n.restart() == "loaded"
        n.bays("sdb")
        n.power(1, how)
        n.write("etc/feather/value", "12")
        check(f"a disk that is behind, cut while saving ({how})", (n.run("save"), n.restart(), n.text("etc/feather/value")), ("off", "loaded", "12" if how == "done" else "10"))
        n.close()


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
    check("no place can be written: a message that says what to do", (n.set("three"), n.text("run/feather/alerts/settings")), (1,
          "The settings could not be stored, so the last changes are gone after a restart. Make the last change once more. If this message stays, look at the page Disks: a disk may be failing."))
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


def too_large():
    """More than one block can take: nothing is written, and it does not stay a secret"""
    n = ready()
    before = [n.blocks(p) for p in ("flash", "sda", "sdb")]
    n.write("root/.ssh/authorized_keys", random.Random(5).randbytes(80 << 10))
    w = n.writes()
    said = lambda: "too large to be stored" in n.text("run/feather/alerts/settings")
    check("settings that are too large: it says so", (n.set("two"), said()), (1, True))
    check("  and nothing is written", (n.writes(), [n.blocks(p) for p in ("flash", "sda", "sdb")] == before), (w, True))
    check("  a second try says the same", (n.run("save"), said()), (1, True))
    n.write("root/.ssh/authorized_keys", "ssh-ed25519 AAAA\n")
    check("  smaller again: stored, and the message is gone", (n.run("save"), values(n, "flash", "sda", "sdb"), n.read("run/feather/alerts/settings")), (0, [b"two"] * 3, None))
    check("  also after a restart", (n.restart(), n.text("etc/feather/value")), ("loaded", "two"))
    n.close()


def slow_answers():
    """At the start the watchdog gives two minutes. A disk that needs longer for its settings must not use them up"""
    n = ready()
    b = n.read("dev/sdb")
    n.slow(("sdb", 0, 10), ("sdb", 1, 10))
    t = time.monotonic()
    got = n.restart(), n.text("etc/feather/value"), "cannot be read" in n.text("run/feather/alerts/settings-unread-sdb")
    check("one disk needs 100 s for each answer: the others have the settings", got, ("loaded", "one", True))
    n.set("two")                                         # the start stores as well, and does not ask it again
    took = time.monotonic() - t
    check("  and the start has the time for it: %.0f s" % took, took < 30)
    check("  nothing is written to it", (values(n, "flash", "sda"), n.read("dev/sdb") == b), ([b"two"] * 2, True))
    n.slow()
    n.write("run/feather/started", "")
    check("  after the start there is no limit, and it gets them", (n.set("three"), values(n, "flash", "sda", "sdb"), n.read("run/feather/alerts/settings-unread-sdb")), (0, [b"three"] * 3, None))
    n.close()
    n = ready("qts", 1)
    n.data_area("sda")
    b = n.read("dev/sda")
    n.slow(("sda", 0, 10), ("sda", 1, 10))
    t = time.monotonic()
    check("the only disk is that slow: lost, and not a new NAS", (n.restart(), n.set("x"), n.read("dev/sda") == b, time.monotonic() - t < 30), ("lost", 0, True, True))
    n.slow(("sda", 1, 1))
    check("a disk that needs 10 s once is waited for", (n.restart(), n.text("etc/feather/value"), n.read("run/feather/alerts/settings-unread-sda")), ("loaded", "one", None))
    n.close()
    n = ready("qts", 2)
    n.bays("sda")
    n.set("two")                                         # sdb is away, and keeps the older ones
    n.bays("sda", "sdb")
    n.slow(("sda", 1, 10))
    check("the newest ones were read, and then the other block of that disk takes too long: they count all the same", (n.restart(), n.text("etc/feather/value")), ("loaded", "two"))
    b = n.read("dev/sda")
    check("  the next change goes to the other disk, with a higher number", (n.set("three"), values(n, "sdb"), n.read("dev/sda") == b), (0, [b"three"], True))
    n.slow()
    check("  and it is there after the next start", (n.restart(), n.text("etc/feather/value")), ("loaded", "three"))
    n.write("run/feather/started", "")
    n.set("four")
    check("  then nothing of what the disks have said stays in the memory", (values(n, "sda", "sdb"), n.read("run/feather/settings.said"), os.path.exists(n.t + "/run/feather/settings.said")), ([b"four"] * 2, None, False))
    n.close()


if __name__ == "__main__":
    if os.geteuid() == 0:                       # it needs no rights, so it shall have none
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    began = time.time()
    parts = [f for f in (long_away, cuts, forget, undone, one_place_has_not, address_on_trial, not_ready, read_errors, half_in_use, other_files, old_one_back, few_requests, comes_late, swapped, held, unread, ended, choice, settled, facts, two_disks, cut_slot, newer_version, where_it_looks, newest, lost, refused, no_area, erased, too_large, slow_answers) if f.__name__ in sys.argv[1:] or not sys.argv[1:]]
    assert parts, "no such part"
    with ThreadPoolExecutor(3) as p:            # each works in folders of its own
        list(p.map(lambda f: f(), parts))
    print("%s settings: %.0f s" % ("FAILED %d:" % len(failed) if failed else "ok   ", time.time() - began))
    sys.exit(bool(failed))
