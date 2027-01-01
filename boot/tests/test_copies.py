#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""flash-ctl and common/flash.sh on a file instead of a flash chip: the power fails at every write, and then flash_model.py says what starts.

  ./test_copies.py [LIVES]     needs busybox and gcc, no root and nothing private. LIVES: how many random lives of a NAS (24)

The real scripts run in the real shell. Only what touches the chip or the memory for the mark goes to fakechip.c.
"""
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import flash_model as M
import mkflash as F
import mkimage
import uboot_emu as E
from mkenv import L

BLOCK = 1 << 18
HOW = ("nothing", "erase: zeros", "erase: random", "erase: half", "erased", "half written", "written")
TABLE = [("U-Boot", 0, 0x80000), ("U-Boot Config", 0x80000, 0x40000), ("NAS Config", 0xC0000, 0x140000), ("copy1", F.COPY[1], F.COPY_MAX), ("copy2", F.COPY[2], F.COPY_MAX),
         ("settings", F.SETTINGS, 0x80000), ("choice", F.CHOICE, BLOCK), ("head", F.HEAD, BLOCK)]
AREA = int(L["AREA_LBA"])
with open(HERE + "/../../web/featherd/ui/app.js", encoding="utf-8") as page:
    PAGE = next(x for x in page if "c.update_state === 'rolled-back'" in x)       # what the owner reads then
failed = []


def check(name, got, want=True, quiet=False):
    ok = got == want
    if not ok or not quiet:
        print(("ok    " if ok else "FAIL  ") + name + ("" if ok else ": %s   expected %s" % (got, want)), flush=True)
    if not ok:
        failed.append(name)
    return ok


def image(n, size=3 * BLOCK - 5000):
    body = b"\0" * 0x24 + b"\x18\x28\x6f\x01" + random.Random(n).randbytes(size + n)
    b = mkimage.header(body, "feathernas-2026.12.%d" % n, n) + body
    return b + b"\0" * (-len(b) % 512)


ONE, TWO, THREE = image(1), image(2), image(3, 4 * BLOCK - 9000)


class Nas:
    chip = None

    def __init__(self, flash, disks=0):
        self.t = tempfile.mkdtemp(prefix="feather-copies-")
        for d in ("run/feather", "tmp", "dev", "etc/feather", "lib", "sys/block"):
            os.makedirs(f"{self.t}/{d}")
        self.put("chip", flash)
        self.put("proc/cpuinfo", "")
        self.put("memory", random.Random(5).randbytes(16))
        self.put("proc/mtd", "dev:    size   erasesize  name\n" + "".join('mtd%d: %08x 00040000 "%s"\n' % (i, s, n) for i, (n, o, s) in enumerate(TABLE)))
        self.put("parts", "".join("%d %d %d\n" % (i, o, s) for i, (n, o, s) in enumerate(TABLE)))
        for i, (n, o, s) in enumerate(TABLE):
            self.put(f"sys/class/mtd/mtd{i}/size", f"{s}\n")
            self.put(f"sys/class/mtd/mtd{i}/erasesize", f"{BLOCK}\n")
        self.put("bb", f"""#!/bin/sh
case "$1 $*" in
"dd "*"=/dev/mtd"* | "devmem "*) exec {Nas.chip} "$@" ;;
"dd "*"=/dev/sd"*) a=; for x; do case $x in ?f=/dev/sd*) x=${{x%%=*}}={self.t}${{x#*=}} ;; esac; a="$a $x"; done; exec busybox $a ;;
"sync "* | "blockdev "*) exit 0 ;;
esac
exec busybox "$@"
""", 0o755)
        os.symlink("/bin/busybox", self.t + "/run/shell")
        move = lambda s: s.replace("BB=/bin/busybox", f"BB={self.t}/bb").replace("/proc/sys/", "/proc/SYS/").replace("/proc/", self.t + "/proc/").replace("/sys/", self.t + "/sys/").replace("/proc/SYS/", "/proc/sys/").replace("/etc/feather", self.t + "/etc/feather").replace(
            "/run/feather", self.t + "/run/feather").replace("T=/tmp/feather.$$", f"T={self.t}/tmp/feather.$$").replace("/dev/kmsg", "/dev/null").replace('[ -b "/dev/$1" ]', f'[ -e "{self.t}/dev/$1" ]')
        for f in ("boot-ctl", "flash-ctl", "layout.conf", "uboot-flash.txt"):
            self.put("lib/" + f, move(open(HERE + "/../" + f).read()), 0o755)
        self.put("lib/functions", move(f"HERE={self.t}/lib\n" + "".join(open(HERE + f"/../common/{f}.sh").read() for f in ("area", "flash", "setup"))))
        self.put("lib/settings", f"#!/bin/sh\ncp {self.t}/etc/feather/boot-flash {self.t}/stored\n", 0o755)      # what survives a restart
        # two bays, as the emulator of the whole system has them
        for i in range(disks):
            d = "sd" + "ab"[i]
            for k, v in (("device/vendor", "ATA\n"), ("queue/logical_block_size", "512\n"), (f"{d}1/start", f"{AREA}\n"), (f"{d}1/size", L["AREA_SECTORS"] + "\n"), ("diskseq", f"{i + 1}\n")):
                self.put(f"sys/block/{d}/{k}", v)
            with open(f"{self.t}/dev/{d}", "wb") as f:
                f.truncate((AREA + int(L["AREA_SECTORS"])) * 512)
                f.seek(AREA * 512)
                f.write(L["AREA_MAGIC"].encode() + b"\n")
        self.put("run/feather/foreign", "".join("sd%s %d own\n" % ("ab"[i], i + 1) for i in range(disks)))
        self.disks = ["sda", "sdb"][:disks]
        self.power()

    def put(self, name, data, mode=0o644):
        p = f"{self.t}/{name}"
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data.encode() if isinstance(data, str) else data)
        os.chmod(p, mode)

    def read(self, name):
        try:
            return open(f"{self.t}/{name}", "rb").read()
        except OSError:
            return b""

    def power(self, cut=0, how="written", bad=-1):
        self.put("ctl", "0 %d %d %s %d\n" % (cut, HOW.index(how), L["MARK_RAM"], bad))
        self.put("log", "")

    def writes(self):
        return [int(x) for x in self.read("log").split()]

    def run(self, argv):
        r = subprocess.run(argv, capture_output=True, text=True, start_new_session=True, env=dict(os.environ, FEATHER_T=self.t, SPARE_WAIT="never"))
        self.out = (r.stdout + r.stderr).strip()
        return "off" if r.returncode == -9 else r.returncode

    def sh(self, what, write=1):
        """functions of common/: the exit code, or "off" if the power has failed. The output is in out"""
        return self.run(["busybox", "sh", "-c", f". {self.t}/lib/functions; WRITE={write}; {what}"])

    def ctl(self, *words):
        """boot-ctl, as the image calls it"""
        return self.run(["busybox", "sh", self.t + "/lib/boot-ctl", *map(str, words)])

    def said(self, *words):
        assert self.ctl(*words) == 0, self.out
        return dict(x.split("=", 1) for x in self.out.split())

    def flash(self):
        return self.read("chip")

    def mark(self):
        return self.read("memory")

    def disk(self, d, name):
        with open(f"{self.t}/dev/{d}", "rb") as f:
            f.seek((AREA + int(L[name])) * 512)
            return f.read(512)

    def close(self):
        shutil.rmtree(self.t)


def fresh(one=ONE, two=TWO, choice=1):
    old = bytearray(random.Random(8).randbytes(F.SIZE))
    old[F.ENV:F.ENV + BLOCK] = E.env_block(E.STOCK_ENV)
    return F.build(bytes(old), one, two, choice)


# --- the functions ---------------------------------------------------------------------------------------

# The steps of an update. The restart in the middle keeps the memory
UPDATE = 'n={other}; [ "$(copy_state {run})" = good ] && choose {run} && copy_write $n {image} && [ "$(copy_state $n)" = good ] && mark_set trial'
CONFIRM = 'mark_set none; [ "$(copy_state {run})" = good ] && choose {run}'


def one_cut(base, run, k, how):
    """an update from copy "run" to the other one, with a power cut at its write number k. Then the next start"""
    n = Nas(base)
    try:
        n.put("new.img", THREE)
        n.power(k, how)
        code = n.sh(UPDATE.format(run=run, other=3 - run, image=n.t + "/new.img"))
        if code != "off":                       # it comes later: after the trial
            if code or M.starts(n.flash(), n.mark())[0] != "copy %d" % (3 - run):
                return "update", (code, n.out, M.starts(n.flash(), n.mark()))
            n.put("memory", bytes(16))          # U-Boot has used it up
            if n.sh(CONFIRM.format(run=3 - run)) != "off":
                return "no cut", n.out
        after = n.flash()
        if after[:0x200000] != base[:0x200000] or after[F.SETTINGS:F.CHOICE] != base[F.SETTINGS:F.CHOICE] or after[F.HEAD:] != base[F.HEAD:]:
            return "something else was written", ""
        good = ["copy %d" % i for i in (1, 2) if M.system(after, i) == "ours"]
        got = {M.starts(after, m)[0] for m in (b"", F.FIRST, F.SECOND, F.TRIAL)}   # whatever a short power cut leaves in the memory
        return ("" if M.starts(after)[0] in good and (len(good) == 1 or got <= set(good)) else "starts"), (got, good)
    finally:
        n.close()


def updates():
    todo = []
    for run in (1, 2):
        base = fresh(choice=run)
        n = Nas(base)
        n.put("new.img", THREE)
        words = dict(run=run, other=3 - run, image=n.t + "/new.img")
        check("update from copy %d" % run, (n.sh(UPDATE.format(**words)), n.out), (0, ""))
        w = n.writes()
        check("  the first block goes first, and comes last", (w[0], w[-1]), (F.COPY[3 - run],) * 2)
        check("  then one trial", M.starts(n.flash(), n.mark())[0], "copy %d" % (3 - run))
        check("  which is over by itself", M.starts(n.flash(), M.starts(n.flash(), n.mark())[1])[0], "copy %d" % run)
        n.put("memory", bytes(16))
        check("  confirmed: it is the first choice", (n.sh(CONFIRM.format(run=3 - run)), M.starts(n.flash(), n.mark())[0]), (0, "copy %d" % (3 - run)))
        todo += [(base, run, k, how) for k in range(1, len(n.writes()) + 1) for how in HOW]
        n.close()
    bad = [(t[1:], r) for t, r in zip(todo, each(one_cut, todo)) if r[0]]
    check("%d power cuts during updates: always a complete copy starts" % len(todo), bad[:3], [])


def each(what, todo):
    with ThreadPoolExecutor(int(os.environ.get("JOBS", os.cpu_count()))) as p:
        return list(p.map(lambda x: what(*x), todo))


def single():
    n = Nas(fresh())
    for i, want in ((1, "good"), (2, "good")):
        check("copy %d" % i, (n.sh("copy_state %d; copy_name %d" % (i, i)), n.out), (0, "%s\nfeathernas-2026.12.%d" % (want, i)))
    f = bytearray(n.flash())
    f[F.COPY[1] + 500000] ^= 8
    f[F.COPY[2]:F.COPY[2] + BLOCK] = b"\xff" * BLOCK
    n.put("chip", bytes(f))
    check("one wrong bit, and an erased first block", (n.sh("copy_state 1; copy_state 2"), n.out), (0, "damaged\nempty"))
    for word, want in ((F.FIRST, "first"), (F.SECOND, "second"), (F.TRIAL, "trial"), (F.FIRST[:12] + F.SECOND[:4], "none"), (bytes(16), "none")):
        n.put("memory", word)
        check("the mark %r" % word, (n.sh("mark_words"), n.out), (0, want))
    check("a trial is the word that U-Boot looks for", (n.sh("mark_set trial"), n.mark()), (0, F.TRIAL))
    check("  and it can be taken back", (n.sh("mark_set none"), n.mark()), (0, bytes(16)))
    before = n.flash()
    for what, why in (('flash_put head 0 $T/x x', "never head"), ('flash_put "U-Boot" 0 $T/x x', "never U-Boot"), ('flash_put "U-Boot Config" 0 $T/x x', "never U-Boot"), ('flash_put settings 0 $T/x x', "never settings"),
                      ('flash_put copy1 26 $T/x x', "no block 26"), ('flash_put choice 1 $T/x x', "no block 1"), ('flash_put copy1 -1 $T/x x', "no block -1"), ('flash_put copy2 0 /nothing x', "missing or too large")):
        code = n.sh(": > $T/x; " + what)
        check("refused: " + what, (code, why in n.out, n.writes()), (1, True, []))
    check("without WRITE it only says so", (n.sh("choose 2; mark_set trial", write=0), "would write  flash choice" in n.out, n.flash() == before, n.mark()), (0, True, True, bytes(16)))
    n.close()
    old = bytearray(fresh())
    old[F.HEAD:F.HEAD + 512] = random.Random(3).randbytes(512)
    n = Nas(bytes(old))
    check("QNAP's files are there: nothing is ever written", (n.sh("flash_ours"), n.sh("choose 2"), n.writes(), "not installed" in n.out), (1, 1, [], True))
    n.close()
    n = Nas(fresh())
    n.put("big.img", image(4, F.COPY_MAX))
    before = n.flash()
    check("an image that does not fit is refused before anything is erased", (n.sh("copy_write 2 " + n.t + "/big.img"), "fit into the flash" in n.out, n.flash() == before), (1, True, True))
    n.put("new.img", THREE)
    for bad in (0, 1, 3):
        n.power(bad=F.COPY[2] + bad * BLOCK)
        check("block %d of copy 2 does not take it: noticed, copy 1 starts" % bad, (n.sh(f"copy_write 2 {n.t}/new.img") != 0, "reads back differently" in n.out, M.starts(n.flash())[0], M.system(n.flash(), 2)), (True, True, "copy 1", ""))
    n.close()


# --- the tool, and whole lives -----------------------------------------------------------------------------

VERSIONS = {}                                   # number -> image, and whether it works


def version(n, works=True):
    VERSIONS[n] = (image(n), works)
    return VERSIONS[n][0]


def number(raw):
    """which version is this?"""
    m = re.match(rb"feathernas-2026\.12\.(\d+)", raw[32:64])
    return int(m[1]) if m else None


class Life(Nas):
    """a NAS that is started again and again"""

    def boot(self, power=False):
        """the next start, as U-Boot does it -> (what, version)"""
        if power:
            self.put("memory", os.urandom(16))
        armed = [(d, s) for lev in "12" for s in "ab" for d in self.disks if self.disk(d, "FLAG_" + s) == b"FN%s+" % lev.encode() * 128]
        what, mark = M.starts(self.flash(), self.mark(), "armed" if armed else "")
        self.put("memory", (mark or b"").ljust(16, b"\0"))
        shutil.rmtree(self.t + "/run/feather")
        shutil.rmtree(self.t + "/etc/feather")
        os.makedirs(self.t + "/etc/feather")
        self.put("run/feather/foreign", "".join("%s %d own\n" % (d, i + 1) for i, d in enumerate(self.disks)))
        if self.read("stored"):
            self.put("etc/feather/boot-flash", self.read("stored"))
        if what.startswith("copy"):
            self.put("proc/cmdline", "console=ttyS0 feather.flash=%s panic=10\n" % what[-1])
            v = number(self.flash()[F.COPY[int(what[-1])]:])
        elif what == "disk":
            d, s = armed[0]
            self.put("proc/cmdline", "console=ttyS0 feather.slot=%s feather.disk=%d panic=10\n" % (s, self.disks.index(d)))
            v = number(self.disk(d, "SLOT_" + s))
        else:
            v = None
        self.put("etc/feather-release", "VERSION=2026.12.%s\n" % v)
        return what, v


def steps():
    """what must happen, step by step"""
    n = Life(fresh(version(1), version(2)), disks=2)
    check("first start: copy 1", n.boot(), ("copy 1", 1))
    check("  which is not confirmed yet", (n.ctl("running"), n.out, n.said("state")["trial"]), (0, "1 2", "1"))
    check("  good", (n.ctl("good"), n.mark(), n.said("state")), (0, bytes(16), {"default": "1", "next": "1", "trial": "0", "failed": "0", "other": "2026.12.2"}))
    check("  again without a write", (n.ctl("good"), n.writes()), (0, []))
    check("  the disks get it, as the first choice", (n.ctl("spare"), {n.disk(d, "SLOT_a") == VERSIONS[1][0][:512] for d in n.disks}, {n.disk(d, "FLAG_a")[:4] for d in n.disks}), (0, {True}, {b"FN1+"}))
    n.put("img", version(3))
    check("update", (n.ctl("write", 2, n.t + "/img"), n.ctl("try", 2), n.said("state")["next"]), (0, 0, "2"))
    check("  the new version starts", n.boot(), ("copy 2", 3))
    check("  on trial", n.said("state"), {"default": "1", "next": "1", "trial": "1", "failed": "0", "other": "2026.12.1"})
    check("  confirmed", (n.ctl("good"), n.said("state"), n.boot()), (0, {"default": "2", "next": "2", "trial": "0", "failed": "0", "other": "2026.12.1"}, ("copy 2", 3)))
    n.ctl("good")
    check("  the disks have both now", (n.ctl("spare"), [n.disk("sda", "SLOT_b") == VERSIONS[3][0][:512], n.disk("sda", "FLAG_b")[:4], n.disk("sda", "FLAG_a")[:4]]), (0, [True, b"FN1+", b"FN2+"]))
    n.put("img", version(4, works=False))
    check("a version that does not work", (n.ctl("write", 1, n.t + "/img"), n.ctl("try", 1), n.boot()), (0, 0, ("copy 1", 4)))
    check("  the old one is back, and it says so", (n.boot(), n.said("state")["failed"], n.ctl("good"), n.said("state")["failed"]), (("copy 2", 3), "1", 0, "1"))
    check("  it stays like that", (n.mark(), n.boot(), n.boot(power=True)), (bytes(16), ("copy 2", 3), ("copy 2", 3)))
    n.ctl("good")
    n.put("img", version(5))
    check("  the same if the plug was pulled before the first start: nobody can tell one from the other, so the page names both",
          (n.ctl("write", 1, n.t + "/img"), n.ctl("try", 1), n.boot(power=True), n.ctl("good"), n.said("state")["failed"], "switched off" in PAGE), (0, 0, ("copy 2", 3), 0, "1", True))
    check("  the next update is no failure any more", (n.ctl("write", 1, n.t + "/img"), n.ctl("try", 1), n.boot(), n.ctl("good"), n.said("state")["failed"]), (0, 0, ("copy 1", 5), 0, "0"))
    check("the way back to the version before", (n.ctl("try", 2), n.boot(), n.ctl("good"), n.said("state")["default"]), (0, ("copy 2", 3), 0, "2"))
    # The first choice hangs once: bad luck. Twice: the other one takes over
    n.boot()
    check("the first choice hangs", n.boot(), ("copy 1", 5))
    check("  once: it gets another chance", (n.ctl("good"), n.boot()), (0, ("copy 2", 3)))
    check("  and is well: forgotten", (n.ctl("good"), n.boot(), n.boot(), n.ctl("good"), n.boot()), (0, ("copy 2", 3), ("copy 1", 5), 0, ("copy 2", 3)))
    check("  twice in a row: the other one is the first choice now", (n.boot(), n.ctl("good"), n.boot()), (("copy 1", 5), 0, ("copy 1", 5)))
    n.ctl("good")
    # A copy gets a wrong bit
    f = bytearray(n.flash())
    f[F.COPY[2] + 300000] ^= 1
    n.put("chip", bytes(f))
    check("a wrong bit in the other copy: repaired from the running one", (n.ctl("copies"), n.out, n.ctl("spare"), n.ctl("copies"), n.out, os.path.exists(n.t + "/run/feather/notes/flash-copy")),
          (0, "1 2026.12.5 good running first\n2 2026.12.3 damaged", 0, 0, "1 2026.12.5 good running first\n2 2026.12.5 good", False))
    f = bytearray(n.flash())
    f[F.COPY[2] + 300000] ^= 1
    n.put("chip", bytes(f))
    n.power()
    check("  again: not a second time, but a note", (n.ctl("spare"), n.writes(), "could not be repaired" in n.read("run/feather/notes/flash-copy").decode()), (0, [], True))
    f[F.COPY[1] + 300000] ^= 1
    n.put("chip", bytes(f))
    check("both copies are damaged: the disks, with the version that was well last", n.boot(), ("disk", 5))
    check("  and that system does not say that it comes from the flash", (n.ctl("running"), n.out), (0, "a b"))
    n.close()
    # What must be refused
    n = Life(fresh(version(1), version(2)))
    n.boot()
    n.put("img", version(3))
    check("no update before this start is confirmed", (n.ctl("write", 2, n.t + "/img"), n.writes()), (1, []))
    n.ctl("good")
    n.power()
    check("the running copy is never written", (n.ctl("write", 1, n.t + "/img"), "is running now" in n.out, n.writes()), (1, True, []))
    f = bytearray(n.flash())
    f[F.COPY[1] + 300000] ^= 1
    n.put("chip", bytes(f))
    check("the running copy has a wrong bit: the other one stays as it is", (n.ctl("write", 2, n.t + "/img"), n.ctl("spare"), n.writes()), (1, 1, []))
    check("QNAP's system once: not any more", (n.ctl("rescue"), "not in the flash memory any more" in n.out), (1, True))
    n.put("etc/feather-release", "VERSION=2026.12.99\n")
    check("started from the memory by the reset button: not the version in copy 1, so nothing is confirmed", (n.ctl("good"), n.mark() != bytes(16) or n.writes() == []), (1, True))
    n.close()


def life(seed):
    """a random life: updates that work and that do not, power cuts, hangs, a wrong bit now and then"""
    r = random.Random(seed)
    n = Life(fresh(VERSIONS[1][0], VERSIONS[1][0]), disks=r.choice([0, 1, 2]))
    story, newest, flips, power = [], 1, 0, True
    try:
        for _ in range(14):
            what, v = n.boot(power)
            power = False
            story.append("%s=%s" % (what, v))
            if v is None:
                return "nothing starts", story
            if not VERSIONS[v][1]:              # it hangs, or restarts because it is not well
                if what == "disk":
                    return "a version that never worked is on a disk", story
                continue
            if r.random() < .12:                # a good one can hang as well
                story.append("hangs")
                continue
            cut = r.random() < .5
            n.power(r.randrange(1, 9) if cut else 0, r.choice(HOW))

            def do(*words):
                code = n.ctl(*words)
                story.append(" ".join(map(str, words)).replace(n.t, "") + (" OFF" if code == "off" else "" if code == 0 else " refused"))
                return code
            code = do("good")
            if code not in (0, "off"):
                return "good was refused: " + n.out, story
            if code != "off" and r.random() < .6:
                code = do("spare")
            if code != "off" and what != "disk" and r.random() < .7:
                new = r.choice([k for k in VERSIONS if k >= 10 and k != v])
                n.put("img", VERSIONS[new][0])
                other = 3 - int(what[-1])
                code = do("write", other, n.t + "/img")
                if code == 0:
                    code = do("try", other)
                    if code == 0:
                        newest = new
                        what, v = n.boot()
                        story.append("-> %s=%s" % (what, v))
                        if v != newest:
                            return "the new version did not start", story
                        if VERSIONS[v][1]:
                            code = do("good")
                            if code == 0 and n.said("state")["default"] != what[-1]:
                                return "confirmed, and not the first choice", story
            power = code == "off" or r.random() < .3
            if r.random() < .15 and not flips and all(M.system(n.flash(), i) == "ours" for i in (1, 2)):
                flips += 1                      # one fault at a time, as long as there are no disks
                f = bytearray(n.flash())
                f[F.COPY[r.choice((1, 2))] + r.randrange(300000)] ^= 1 << r.randrange(8)
                n.put("chip", bytes(f))
                story.append("wrong bit")
            elif flips and all(M.system(n.flash(), i) == "ours" for i in (1, 2)):
                flips = 0
        return "", story
    finally:
        n.close()


def lives(count):
    version(1)
    for i in range(10, 16):
        version(i)
    version(16, works=False)
    version(17, works=False)
    res = each(life, [(i,) for i in range(count)])
    bad = [(i, r[0], " | ".join(r[1])) for i, r in enumerate(res) if r[0]]
    check("%d random lives, %d starts: something good always starts" % (count, sum(x.count("=") for r in res for x in r[1])), bad[:2], [])


if __name__ == "__main__":
    if not shutil.which("busybox") or not shutil.which("gcc"):
        print("SKIPPED: busybox or gcc is missing")
        sys.exit(0)
    if os.geteuid() == 0:                       # it needs no rights, so it shall have none
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    made = tempfile.mkdtemp(prefix="feather-chip-")
    Nas.chip = made + "/fakechip"
    subprocess.run(["gcc", "-O2", "-Wall", "-o", Nas.chip, HERE + "/fakechip.c"], check=True)
    single()
    updates()
    steps()
    lives(int(sys.argv[1]) if len(sys.argv) > 1 else 24)
    shutil.rmtree(made)
    print("FAILED: %s" % failed if failed else "all ok")
    sys.exit(bool(failed))
