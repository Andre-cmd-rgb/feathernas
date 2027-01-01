#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The installation in the flash memory and the way back (flash-ctl check, install, back), on files like test_copies.py.

  ./test_setup.py [all]        needs busybox and gcc, no root and nothing private. "all": every kind of power cut, and after each the
                               installation goes on to its very end. Without it three kinds, and one of them to the end
  Env: STEPS="copy2 back"      power cuts only in these steps

The chip begins as in stage 1: a made-up U-Boot, its settings by pc/mkenv.py, a kernel that stands for QTS. Between the steps the NAS
restarts, and flash_model.py says what U-Boot starts.
"""
import hashlib
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

import test_copies as C
from test_copies import BLOCK, HOW, F, L, M, check, each
import mkenv
import mkimage
import uboot_emu as E

DISK_WORDS = {"FN1+": "FN1-", "FN2+": "FN2-"}
STOCK = E.env_block(E.STOCK_ENV)
IMAGE = C.version(1)
QUICK = "all" not in sys.argv


OLD = M.stage1()


class Nas(C.Life):
    runs = 0

    def __init__(self, flash=OLD, disks=2):
        super().__init__(flash, disks)
        for d in self.disks:
            self.on_disk(d, "SLOT_a", IMAGE)
            self.on_disk(d, "FLAG_a", b"FN1+" * 128)
            self.on_disk(d, "INFO_a", b"confirmed=1\nfails=0\n".ljust(512, b"\0"))
        # The installation puts our settings into the flash
        self.put("lib/settings", f"""#!/bin/sh
# FLASH_MAGIC: the real one looks for it, see check() in common/setup.sh
cp {self.t}/etc/feather/boot-flash {self.t}/stored 2> /dev/null
[ "$(dd if={self.t}/chip bs=1 skip={F.HEAD} count=10 2> /dev/null)" != featherNAS ] || echo "FEATHER1 7" | dd of={self.t}/chip bs=1 seek={F.SETTINGS + BLOCK} conv=notrunc 2> /dev/null
""", 0o755)

    def on_disk(self, d, name, data):
        with open(f"{self.t}/dev/{d}", "r+b") as f:
            f.seek((C.AREA + int(L[name])) * 512)
            f.write(data)

    def boot(self, power=False, well=True, days=0):
        """the next start, by the settings that U-Boot has now. well: the system confirms it"""
        if power:
            self.put("memory", os.urandom(16))
        armed = [(d, s) for lev in "12" for s in "ab" for d in self.disks if self.disk(d, "FLAG_" + s) == b"FN%s+" % lev.encode() * 128]
        tried = [(d, s, w) for w in DISK_WORDS.values() for s in "ab" for d in self.disks if self.disk(d, "FLAG_" + s) == w.encode() * 128]
        keep = {self.disk(d, "FLAG_keep")[:4] for d in self.disks}
        again = not armed and tried and b"FNK+" in keep and b"FNK-" not in keep
        what, mark = M.starts(self.flash(), self.mark(), "armed" if armed else "again" if again else "", M.kind(self.flash()))
        if not armed and what in ("disk", "qts"):  # U-Boot has armed them again
            for d, s, w in tried:
                self.on_disk(d, "FLAG_" + s, w.replace("-", "+").encode() * 128)
            armed = [(d, s) for d, s, _ in tried]
        self.put("memory", (mark or b"").ljust(16, b"\0"))
        for d in ("run/feather", "etc/feather"):
            shutil.rmtree(f"{self.t}/{d}")
            os.makedirs(f"{self.t}/{d}")
        os.makedirs(self.t + "/run/feather/alerts")
        self.put("run/feather/foreign", "".join("%s %d own\n" % (d, "ab".index(d[-1]) + 1) for d in self.disks))
        if self.read("stored"):
            self.put("etc/feather/boot-flash", self.read("stored"))
        self.runs += 1
        self.put("proc/sys/kernel/random/boot_id", "run-%d\n" % self.runs)
        self.put("proc/uptime", "%d.00 5.00\n" % (days * 86400 + 100))
        self.put("run/feather/last-end", "clean\n")
        self.put("etc/feather-release", "VERSION=2026.12.1\n")
        if what in ("qts", "nothing"):
            return what
        if what == "disk":
            d, s = armed[0]
            for x in self.disks:                # U-Boot uses the marker up
                w = self.disk(x, "FLAG_" + s)[:4].decode()
                if w in DISK_WORDS:
                    self.on_disk(x, "FLAG_" + s, DISK_WORDS[w].encode() * 128)
            self.put("proc/cmdline", "console=ttyS0 feather.slot=%s feather.disk=%d panic=10\n" % (s, self.disks.index(d)))
        else:
            self.put("proc/cmdline", "console=ttyS0 feather.flash=%s panic=10\n" % what[-1])
        if well:
            assert self.ctl("running") == 0, self.out
            if re.match("[ab12] ", self.out):   # as "healthy" does it. In the middle of the way back a copy can start that nobody has to confirm
                assert self.ctl("good") == 0, (what, self.out)
            self.put("run/feather/healthy", "1\n")
        return what

    def tool(self, *words):
        return self.run(["busybox", "sh", self.t + "/lib/flash-ctl", *words])

    def step(self):
        """what "check" says is next: save, test, env, copy2, wrong, right, or "" """
        self.tool("check")
        m = re.search(r"^next: .*\((\w+)\)$", self.out, re.M)
        return m[1] if m else ""


def write(step):
    """the words for this step. The one that takes QNAP's system away needs one more"""
    return ("install", "--write") + (("--qnap-ends",) if step == "copy2" else ())


def functions():
    n = Nas()
    n.boot(days=4)
    n.put("a", mkenv.make(STOCK)[0])
    want = F.make_env(STOCK)[0]
    code = n.sh(f"env_make {n.t}/a {n.t}/b")
    check("U-Boot's settings, made on the NAS: the same bytes as from the PC", (code, n.read("b") == want), (0, True))
    n.put("a", F.make_env(STOCK, two=False)[0])
    check("  also out of those with autostart", (n.sh(f"env_make {n.t}/a {n.t}/b"), n.read("b") == want), (0, True))
    n.put("a", want)
    check("  and out of itself", (n.sh(f"env_make {n.t}/a {n.t}/b"), n.read("b") == want), (0, True))
    pairs = mkenv.parse(mkenv.make(STOCK)[0])[0]
    older = [(k, v.replace("run fn_pk;", "").replace("run fn_kp;run $(fn_k) fn_l1 fn_all;run $(fn_k) fn_l2 fn_all;", "")) for k, v in pairs if k not in ("fn_pk", "fn_lk", "fn_yes", "fn_nay", "fn_kp")]
    n.put("a", mkenv.build(older)[0])
    check("  and out of our older settings without \"keep\", all of ours in one write", (len(older) < len(pairs), n.sh(f"env_make {n.t}/a {n.t}/b"), n.read("b") == want), (True, 0, True))
    wrong = bytearray(mkenv.make(STOCK)[0])
    wrong[600] ^= 1
    for name, block in (("QNAP's own", STOCK), ("one wrong bit", bytes(wrong)), ("erased", b"\xff" * BLOCK),
                        ("another MALLOC_len", mkenv.build([(k, "600" if k == "MALLOC_len" else v) for k, v in pairs])[0]),
                        ("no room", mkenv.build([p for p in pairs if not p[0].startswith("fn_")] + [("x%d" % i, "y" * 400) for i in range(4)])[0])):
        n.put("a", block)
        check("  refused: " + name, n.sh(f"rm -f {n.t}/b; env_make {n.t}/a {n.t}/b"), 1)
    check("U-Boot's checksum", n.sh("uboot_ok"), 0)
    for at in (3, 31, 0x200, 0x30000, 0x201FC + 0x20000):
        f = bytearray(OLD)
        f[at] ^= 0x10
        n.put("chip", bytes(f))
        check("  one wrong bit at %#x" % at, n.sh("uboot_ok"), 1)
    n.close()


def refusals():
    def nothing(name, change, why, disks=2, days=4):
        n = Nas(disks=disks)
        n.boot(days=days)
        change(n)
        before = n.flash()
        code = n.tool("install", "--write")
        check("no installation: " + name, (code, "NO    " in n.out and why in n.out, n.writes(), n.flash() == before, bool(n.disk("sda", "SAVED_HEAD").strip(b"\0"))), (1, True, [], True, False))
        n.close()

    def bit(at):
        def f(n):
            c = bytearray(n.flash())
            c[at] ^= 1
            n.put("chip", bytes(c))
        return f
    def named(version):
        """a build of one's own with this name"""
        body = IMAGE[64:]
        img = mkimage.header(body, "feathernas-" + version, 1) + body

        def f(n):
            for d in n.disks:
                n.on_disk(d, "SLOT_a", img)
            n.put("etc/feather-release", f"VERSION={version}\n")
        return f
    nothing("one disk only", lambda n: None, "both disks", disks=1)
    # The flash memory knows a version by its name only. With one that does not come back from there, each start from it would count as a failure
    nothing("a version with a name that does not fit", named("2026.12.26.1380-mine2"), "longer than 20 characters")
    nothing("a version with other characters in its name", named("2026.12.26_mine"), "letters, digits, dots and lines")
    for version in ("2026.12.26.1380-mine", "2026.12.26.1380", "2026.12.26"):
        n = Nas()
        n.boot(days=4)
        named(version)(n)
        check("the version %s can be installed" % version, (n.step(), "NO    " in n.out), ("save", False))
        n.close()
    nothing("a disk without a marker", lambda n: n.on_disk("sdb", "FLAG_a", bytes(512)), "both disks")
    nothing("a wrong byte in the copy on one disk", lambda n: n.on_disk("sdb", "SLOT_a", IMAGE[:3000] + b"?" + IMAGE[3001:]), "both disks")
    nothing("only two days", lambda n: None, "3 days", days=2)
    nothing("a warning on the page", lambda n: n.put("run/feather/alerts/x", "x"), "warning")
    nothing("this start is not confirmed", lambda n: os.unlink(n.t + "/run/feather/healthy"), "confirmed")
    nothing("a wrong bit in U-Boot", bit(0x2000), "U-Boot's checksum")
    nothing("a wrong bit in its settings", bit(F.ENV + 900), "settings are ours")
    nothing("another chip", lambda n: n.put("sys/class/mtd/mtd3/device/spi-nor/jedec_id", "c22018\n"), "M25P128")
    nothing("a \"settings\" that knows only the disks", lambda n: n.put("lib/settings", "#!/bin/sh\n", 0o755), "keep its settings in the flash memory")
    nothing("QNAP's partitions, an older kernel", lambda n: n.put("proc/mtd", "dev:    size   erasesize  name\n" 'mtd0: 00080000 00040000 "U-Boot"\nmtd1: 00200000 00040000 "Kernel"\n'), "there is no place")


# step -> what starts after it
AFTER = [("save", "disk"), ("test", "disk"), ("env", "disk"), ("copy2", "copy 2"), ("wrong", "copy 2"), ("right", "copy 1")]


def walk():
    """all steps -> {step: (chip, memory, disks, stored) just before it}"""
    n = Nas()
    n.boot(days=4)
    before = {}
    for name, then in AFTER:
        same = n.flash()
        n.power()
        check("step %s is next" % name, n.step(), name)
        n.tool("install")
        check("  without --write nothing happens", (n.writes(), n.flash() == same), ([], True))
        before[name] = snapshot(n)
        said = "NOTHING STARTS ANY MORE" in n.out
        check("  the last warning about QNAP's system comes with this step only", (said, "Any one of these is enough" in n.out), (name == "copy2",) * 2)
        if name == "copy2":
            code = n.tool("install", "--write")
            check("  and --write alone is not enough: it says what is lost, and writes nothing", (code, "NOTHING STARTS ANY MORE" in n.out, n.writes(), n.flash() == same), (1, True, [], True))
        else:
            check("  the word for that step is refused here", (n.tool("install", "--write", "--qnap-ends"), n.writes()), (1, []))
        check("  done", (n.tool(*write(name)), n.out if "FAILED" in n.out or "STOPPED" in n.out else ""), (0, ""))
        if name in ("env", "copy2", "wrong", "right"):
            n.power()
            check("  nothing more before a restart", (n.step(), "Restart now" in n.out, n.tool("install", "--write"), n.writes()), ("", True, 0, []))
        if name in ("save", "test"):
            check("  the flash memory is the same", n.flash() == OLD)
        if name == "env":
            check("  only U-Boot's settings are new", (n.flash()[:F.ENV] == OLD[:F.ENV], n.flash()[F.ENV:F.ENV + BLOCK] == F.make_env(STOCK)[0], n.flash()[F.ENV + BLOCK:] == OLD[F.ENV + BLOCK:]), (True,) * 3)
        check("  then starts", n.boot(), then)
        if name == "copy2":
            n.put("lib/settings", n.read("lib/settings") + f"echo x >> {n.t}/saves\n".encode(), 0o755)
            check("  U-Boot is remembered with the confirmation, and ten minutes later nothing is stored", (b"uboot=" in n.read("stored"), n.ctl("spare"), n.read("saves")), (True, 0, b""))
    k = restored(before["copy2"])
    check("the way back before QNAP's system is gone: only U-Boot's settings", (k.tool("back", "--write"), len(k.writes()), k.flash() == OLD, k.boot()), (0, 1, True, "disk"))
    k.close()
    check("complete", (n.step(), "take the disks out" in n.out, n.tool("copies"), n.out), ("", True, 0, "1 2026.12.1 good running first\n2 2026.12.1 good"))
    check("U-Boot and QNAP's settings are as they were", (n.flash()[:F.ENV] == OLD[:F.ENV], n.flash()[0xC0000:0x200000] == OLD[0xC0000:0x200000]), (True, True))
    check("without disks", (n.ctl("spare"), n.read("run/feather/copies").decode()), (0, "1 good\n2 good\nsda good\nsdb good\n"))
    before["back"] = snapshot(n)
    n.power()
    check("the way back, without --write", (n.tool("back"), n.writes()), (0, []))
    n.close()
    uboots(before["back"])
    n = restored(before["back"])
    for d in n.disks:
        n.on_disk(d, "FLAG_a", bytes(512))
        n.on_disk(d, "FLAG_b", bytes(512))
    check("no way back without a disk that starts", (n.tool("back", "--write"), "no disk can start" in n.out, n.writes()), (1, True, []))
    n.close()
    n = restored(before["back"])
    check("the way back", n.tool("back", "--write"), 0)
    check("  every byte is as before", n.flash() == OLD)
    check("  then the disks start, as in stage 1", (n.boot(), n.boot(power=True)), ("disk", "disk"))
    check("  a second time there is nothing to do", (n.power(), n.tool("back", "--write"), n.writes()), (None, 0, []))
    check("  and the installation can begin again", n.step() in ("save", "test"))
    n.close()
    return before


def uboots(snap):
    """what a person is told about U-Boot: only what is certain"""
    n = restored(snap)
    n.put("etc/feather/boot-flash", re.sub(rb"uboot=.*\n", b"", n.read("etc/feather/boot-flash")))
    whole = n.flash()

    def told(chip, mark="here"):
        n.put("chip", chip)
        n.put("run/feather/settings.mark", mark + "\n")
        n.power()
        assert n.ctl("spare") == 0, n.out
        return b"Do not switch the NAS off" in n.read("run/feather/alerts/uboot"), n.writes()
    other = random.Random(12).randbytes(F.ENV) + whole[F.ENV:]     # made in another way: nobody can say whether it is right
    wrong = bytearray(whole)
    wrong[5000] ^= 1
    check("U-Boot unknown: nobody says that it is damaged", (told(other), b"uboot=" in n.read("etc/feather/boot-flash")), ((False, []), False))
    check("  also not if a wrong bit was there from the start, it was never seen whole", told(bytes(wrong)), (False, []))
    check("U-Boot known and whole: nothing to say, and it is remembered", (told(whole), b"uboot=here:" in n.read("stored")), ((False, []), True))
    check("  the settings came from another NAS, with another U-Boot: nothing to say", told(other, "there"), (False, []))
    check("U-Boot really damaged, a wrong bit since then: a red light, but nothing is written there", told(bytes(wrong)), (True, []))
    check("  and the light goes when it is right again", told(whole), (False, []))
    n.close()


def both_damaged(snap):
    """a long time after the installation both copies break"""
    for disks in (2, 1):
        n = restored(snap)
        if disks == 1:                          # and one disk has died as well
            n.disks = ["sdb"]
            shutil.rmtree(n.t + "/sys/block/sda")
        f = bytearray(n.flash())
        for i in (1, 2):
            f[F.COPY[i] + 300000] ^= 1
        n.put("chip", bytes(f))
        name = "both copies are damaged, %d disk%s: " % (disks, "s" if disks > 1 else "")
        check(name + "the disk starts, with a red light", (n.boot(power=True), "Leave the disks in the NAS" in n.read("run/feather/alerts/flash").decode()), ("disk", True))
        check("  again at each start", [n.boot(power=True), n.boot(), n.boot()], ["disk"] * 3)
        n.put("img", C.version(3))
        check("  no update, it would wait on the disks for nothing", (n.ctl("write", "b", n.t + "/img"), "flash-ctl install" in n.out), (1, True))
        check("  the repair is the next step, and writes nothing without --write", (n.step(), n.tool("install"), n.writes()), ("repair", 0, []))
        # As if copy 1 had been repaired with this version once before: that must not keep it from being written
        n.put("etc/feather/boot-flash", n.read("etc/feather/boot-flash") + b"repaired=1 " + C.subprocess.run(["md5sum"], input=IMAGE[:64], capture_output=True).stdout[:32] + b"\n")
        shutil.copy(n.t + "/etc/feather/boot-flash", n.t + "/stored")
        k = snapshot(n)
        check("  repaired", (n.tool("install", "--write"), "Restart now" in n.out, n.boot()), (0, True, "copy 2"))
        check("  copy 1 follows by itself", (n.ctl("spare"), n.tool("copies"), n.out.split("\n")[0], n.step()), (0, 0, "1 2026.12.1 good", ""))
        n.close()
        n = restored(k)
        n.disks = n.disks[-disks:]
        n.tool("install", "--write")
        w = len(n.writes())
        n.close()
        for at in range(1, w + 1):
            for how in ("erase: random", "half written", "written"):
                n = restored(k)
                if disks == 1:
                    n.disks = ["sdb"]
                    shutil.rmtree(n.t + "/sys/block/sda", ignore_errors=True)
                n.power(at, how)
                cut_off = n.tool("install", "--write")
                n.power()
                got = n.boot(power=True)
                ok = cut_off == "off" and got in ("disk", "copy 2") and n.tool("install", "--write") == 0 and n.boot() == "copy 2"
                ok = ok and n.ctl("spare") == 0 and M.system(n.flash(), 1) == "ours" and n.step() == ""
                check("  a power cut in the repair, write %d, %s" % (at, how), ok, quiet=True)
                n.close()
    n = restored(snap)
    n.disks = []
    f = bytearray(n.flash())
    for i in (1, 2):
        f[F.COPY[i] + 300000] ^= 1
    n.put("chip", bytes(f))
    check("both copies are damaged, no disk: nothing starts. That is what the warning says", n.boot(), "nothing")
    n.close()


HERE, THERE = M.HERE, M.THERE
ANOTHER, NOBODY = "READ THIS FIRST. The saved flash memory of ANOTHER NAS lies on the disk ", "READ THIS FIRST. Nobody can tell"


def save_on(n, d, chip):
    n.on_disk(d, "SAVED", chip)
    n.on_disk(d, "SAVED_HEAD", (L["SAVED_MAGIC"] + "\nsha256=" + hashlib.sha256(chip).hexdigest() + "\n").encode().ljust(512, b"\0"))


def saved_on(n, d):
    """what is saved on this disk, or None if it does not say that it is complete"""
    with open(f"{n.t}/dev/{d}", "rb") as f:
        f.seek((C.AREA + int(L["SAVED"])) * 512)
        chip = f.read(F.SIZE)
    return chip if n.disk(d, "SAVED_HEAD").startswith((L["SAVED_MAGIC"] + "\nsha256=" + hashlib.sha256(chip).hexdigest() + "\n").encode()) else None


def watch_memory(n):
    """from now on n.peak() is the most that /run/feather has held, in MB"""
    os.rename(n.t + "/bb", n.t + "/bb.real")
    n.put("bb", f"#!/bin/sh\ndu -sk {n.t}/run/feather 2> /dev/null >> {n.t}/held\nexec {n.t}/bb.real \"$@\"\n", 0o755)
    n.peak = lambda: max(int(x.split()[0]) for x in n.read("held").splitlines()) / 1024


def later_on(before, address, saved):
    """long after the installation, in a NAS with this address. saved: disk -> the flash memory that is saved there"""
    n = restored(before["back"])
    n.put("chip", M.unit(n.flash(), address, env=F.make_env))
    for d in n.disks:
        n.on_disk(d, "SAVED_HEAD", bytes(512))
    for d, chip in saved.items():
        save_on(n, d, chip)
    return n


def strangers(before):
    """a disk that comes from another NAS has the saved flash memory of that one"""
    mine, other = M.unit(OLD, HERE), M.unit(OLD, THERE, 77)
    for name, on in (("on the second disk", ("sdb",)), ("on the first disk", ("sda",)), ("on both", ("sda", "sdb"))):
        n = Nas(mine)
        n.boot(days=4)
        for d in on:
            save_on(n, d, other)
        check("the flash memory of another NAS is saved %s: look says so, for each, without the address" % name, (n.tool("install"), "(save)" in n.out, [d for d in n.disks if ANOTHER + d in n.out], THERE in n.out), (0, True, list(on), False))
        check("  and nothing was written", ([saved_on(n, d) == other for d in on], n.writes()), ([True] * len(on), []))
        check("  the command that it names gives all of it", (n.run(["sh", "-c", f"busybox sh {n.t}/lib/boot-ctl saved from {on[0]} > {n.t}/got"]), n.read("got") == other), (0, True))
        check("  then both disks have the one of this NAS", (n.tool("install", "--write"), ANOTHER in n.out, [saved_on(n, d) == mine for d in n.disks], n.step(), ANOTHER in n.out), (0, True, [True] * 2, "test", False))
        n.close()
    n = Nas(mine)
    n.boot(days=4)
    save_on(n, "sda", other), save_on(n, "sdb", mine)
    n.put("chip", M.unit(mine, HERE, 5))         # QNAP's system has run since, and has changed its settings
    check("the one of this NAS is on the other disk: that one goes on both", (n.step(), n.tool("install", "--write"), [saved_on(n, d) == mine for d in n.disks]), ("save", 0, [True] * 2))
    n.close()

    def complete(address, **saved):
        return later_on(before, address, saved)
    for on in ({"sda": other, "sdb": mine}, {"sda": mine, "sdb": other}):
        n = complete(HERE, **on)
        check("the way back, %s has the one of another NAS: every byte is as it was in this one" % [d for d in on if on[d] == other][0], (n.tool("back", "--write"), n.flash() == mine, n.boot()), (0, True, "disk"))
        n.close()
    n = complete(HERE, sda=other, sdb=other)
    was = n.flash()
    check("  both have the one of another NAS: no way back, and nothing is written", (n.tool("back"), n.tool("back", "--write"), "is on none of the disks" in n.out, n.writes(), n.flash() == was), (1, 1, True, [], True))
    n.close()

    # U-Boot does not know the address. Then QNAP's settings have to say it
    nameless = M.unit(OLD, "")
    for name, address, chip in (("U-Boot knows no address", "", nameless), ("U-Boot has only the address that it makes up", "00:50:43:00:00:00", OLD)):
        n = complete(address, sda=other, sdb=chip)
        check(name + ", but QNAP's settings are the same: the way back is as always, and takes the right one", (n.tool("back"), NOBODY in n.out, n.tool("back", "--write"), n.flash() == chip), (0, False, 0, True))
        n.close()
    later = M.unit(nameless, "", 5)
    n = complete("", sda=later, sdb=later)
    was = n.flash()
    check("  they are not the same: look says that nobody can tell", (n.tool("back"), NOBODY in n.out and "sda" in n.out, n.writes(), n.flash() == was), (0, True, [], True))
    want = later[:0xC0000] + was[0xC0000:0x200000] + later[0x200000:]
    check("  --write says it too, and goes on. QNAP's settings stay as they are", (n.tool("back", "--write"), NOBODY in n.out, n.flash() == want), (0, True, True))
    n.close()
    n = complete("", sda=later, sdb=nameless)
    check("  the other disk has one that is certain: it takes that one, and has no doubt", (n.tool("back", "--write"), NOBODY in n.out, n.flash() == nameless), (0, False, True))
    n.close()
    n = Nas(nameless)
    n.boot(days=4)
    save_on(n, "sda", later)
    check("  before the installation: nobody can tell, so nothing goes over it", (n.step(), NOBODY in n.out, n.tool("install", "--write"), saved_on(n, "sda") == later), ("save", True, 0, True))
    check("  but the other disk gets what is in the NAS now", (saved_on(n, "sdb") == nameless, n.step(), NOBODY in n.out), (True, "test", False))
    save_on(n, "sdb", later)
    n.put("chip", M.unit(nameless, "", env=F.make_env))
    check("  both are in doubt: it says so again with the step that takes QNAP's system away", (n.step(), NOBODY in n.out and "sda sdb" in n.out), ("copy2", True))
    n.close()


def replaced(before):
    """a disk dies and a new one comes, and some years later the same with the other disk"""
    mine, other, nameless = M.unit(OLD, HERE), M.unit(OLD, THERE, 77), M.unit(OLD, "")

    def new(n, d, saved=None):
        os.truncate(f"{n.t}/dev/{d}", 0)
        os.truncate(f"{n.t}/dev/{d}", (C.AREA + int(L["AREA_SECTORS"])) * 512)
        if saved:
            save_on(n, d, saved)
    n = later_on(before, HERE, {"sda": mine, "sdb": mine})
    for d in ("sdb", "sda"):
        new(n, d)
        check("%s is new: it gets the saved flash memory of this NAS with its copy of the system" % d, (n.ctl("disk", d), saved_on(n, d) == mine, n.ctl("armed"), d + " " in n.out), (0, True, 0, True))
    check("  both disks are new, and the way back is still there: every byte is as before", (n.tool("back", "--write"), n.flash() == mine, n.boot()), (0, True, "disk"))
    n.close()
    wrong = bytearray(mine)
    wrong[9000000] ^= 1
    for name, address, here, there, want in (("the new disk has the one of another NAS: it gets ours, and the log says so", HERE, mine, other, mine),
                                             ("the new disk has one of this NAS already: that stays", HERE, mine, M.unit(mine, HERE, 5), M.unit(mine, HERE, 5)),
                                             ("the old disk has only the one of another NAS: that does not go on", HERE, other, None, None),
                                             ("the old disk has none", HERE, None, other, other),
                                             ("nobody can tell whose it is: a new disk gets it all the same", "", M.unit(nameless, "", 5), None, M.unit(nameless, "", 5)),
                                             ("nobody can tell about the one on the new disk: it stays", "", nameless, M.unit(nameless, "", 5), M.unit(nameless, "", 5))):
        n = later_on(before, address, {"sda": here} if here else {})
        new(n, "sdb", there)
        check(name, (n.ctl("disk", "sdb"), saved_on(n, "sdb") == want, "another NAS" in n.out, n.ctl("armed"), "sdb " in n.out), (0, True, here == mine and there == other, 0, True))
        n.close()
    for there in (None, other):
        n = later_on(before, HERE, {"sda": mine})
        n.on_disk("sda", "SAVED", bytes(wrong))
        new(n, "sdb", there)
        check("one wrong byte in it on the old disk: it goes nowhere, and the new disk%s can start the NAS" % (" keeps what it has and" if there else ""), (n.ctl("disk", "sdb"), saved_on(n, "sdb") == there, n.ctl("armed"), "sdb " in n.out), (0, True, 0, True))
        n.close()
    n = later_on(before, HERE, {"sda": mine})
    new(n, "sdb")
    watch_memory(n)
    check("it goes over in pieces: /run never holds all of it", (n.ctl("disk", "sdb"), saved_on(n, "sdb") == mine, n.peak() < 4), (0, True, True))
    n.close()


def memory(before):
    """/run has 64 MB for everything: also for an update that is on its way, and for the settings"""
    for step in ("save", "back"):
        n = restored(before[step])
        watch_memory(n)
        check("%s: one copy of the flash memory at a time, and no more" % step, (n.tool(*(("back", "--write") if step == "back" else write(step))), 16 <= n.peak() < 19), (0, True))
        print("      %.1f MB" % n.peak(), flush=True)
        n.close()


def forgotten(before):
    """the settings are gone, and with them what flash-ctl remembers: somebody has begun from nothing, or they were lost. In the middle of the installation too"""
    def lost(step, then=(), broken=(), disks=2):
        """just before this step, or after it. broken: these copies have got a wrong bit"""
        n = restored(before[step])
        if disks == 1:
            n.disks = ["sdb"]
            shutil.rmtree(n.t + "/sys/block/sda")
        if then:
            assert n.tool(*write(then)) == 0, n.out
            n.power()
        for f in ("etc/feather/boot-flash", "stored"):
            os.unlink(f"{n.t}/{f}")
        chip = bytearray(n.flash())
        for i in broken:
            chip[F.COPY[i] + 300000] ^= 1
        n.put("chip", bytes(chip))
        return n

    def ends_well(n):
        """both copies, and everything else is as after every installation"""
        ok = n.ctl("spare") == 0 and [M.system(n.flash(), i) for i in (1, 2)] == ["ours", "ours"] and n.step() == "" and "Complete" in n.out
        ok = ok and n.boot() in ("copy 1", "copy 2") and n.flash()[:F.ENV] == OLD[:F.ENV] and n.flash()[0xC0000:0x200000] == OLD[0xC0000:0x200000]
        return ok and n.tool("back", "--write") == 0 and n.flash() == OLD
    for name, step, then, runs in (("after copy 2 was written, before the restart", "copy2", "copy2", "copy 2"), ("while copy 2 runs, and copy 1 was never written", "wrong", "", "copy 2"),
                                   ("with the wrong byte in copy 1, before the restart", "wrong", "wrong", "copy 2"), ("with the wrong byte in copy 1, while copy 2 runs", "right", "", "copy 2"),
                                   ("with copy 1 right, before its trial", "right", "right", "copy 1"), ("at the end", "back", "", "copy 1")):
        n = lost(step, then)
        half = M.system(n.flash(), 1) != "ours"
        check("the settings are lost %s: it starts, and nobody has to do anything" % name, (n.boot(), n.step()), (runs, ""))
        check("  it says what is not complete yet, and that goes by itself", ("copy 1 is not complete" in n.out, ends_well(n)), (half, True))
        n.close()
    for name, step, then, broken, disks in (("with copy 2 damaged and copy 1 never written", "copy2", "copy2", (2,), 2), ("with copy 2 damaged and the wrong byte in copy 1", "right", "", (2,), 2),
                                            ("at the end, with both copies damaged", "back", "", (1, 2), 2), ("at the end, with both copies damaged and one disk", "back", "", (1, 2), 1)):
        n = lost(step, then, broken, disks)
        check("the settings are lost %s: a disk starts, and the next step is the repair" % name, (n.boot(), n.step()), ("disk", "repair"))
        k = snapshot(n)
        check("  then copy 2 starts, and the rest goes by itself", (n.tool("install", "--write"), n.boot(), ends_well(n)), (0, "copy 2", True))
        n.close()
        for at in range(1, 40):
            n = restored(k)
            if disks == 1:
                n.disks = ["sdb"]
                shutil.rmtree(n.t + "/sys/block/sda")
            n.power(at, HOW[at % len(HOW)])
            off = n.tool("install", "--write") == "off"
            n.power()
            if off:
                check("  a power cut in that, write %d" % at, (n.boot(power=True) in ("disk", "copy 2"), n.tool("install", "--write"), n.boot(), ends_well(n)), (True, 0, "copy 2", True), quiet=True)
            n.close()
            if not off:
                break
        check("  %d power cuts in that" % (at - 1), at > 3)
        shutil.rmtree(k[0])


def snapshot(n):
    """files of the NAS as they are now"""
    to = tempfile.mkdtemp(prefix="feather-setup-")
    subprocess.run(["cp", "-a", "--sparse=always", n.t + "/.", to], check=True)
    return to, n.t, n.runs


def restored(snap):
    n = Nas()
    frm, was, runs = snap
    for d in ("dev", "etc", "run/feather", "proc", "chip", "memory", "stored"):
        shutil.rmtree(f"{n.t}/{d}", ignore_errors=True)
        if os.path.exists(f"{frm}/{d}"):
            subprocess.run(["cp", "-a", "--sparse=always", f"{frm}/{d}", f"{n.t}/{d}"] if not os.path.isfile(f"{frm}/{d}") else ["cp", f"{frm}/{d}", f"{n.t}/{d}"], check=True)
    n.runs = runs
    n.power()
    return n


def crashes(before):
    """crashes in a row, in each phase: our own versions are tried again and again"""
    for step, allowed in (("test", {"disk"}), ("copy2", {"disk"}), ("wrong", {"disk", "copy 2"}), ("right", {"disk", "copy 2"}), ("back", {"disk", "copy 1", "copy 2"})):
        n = restored(before[step])
        got = [n.boot(well=False) for _ in range(9)]
        check("9 crashes in a row before step %s" % step, (set(got), n.boot()[:4] in ("disk", "copy")), (allowed, True))
        n.close()


def cut(snap, step, k, how):
    """the power fails at write number k of this step. Something must start, the same command goes on, and the end is the same"""
    n = restored(snap)
    try:
        n.power(k, how)
        words = ("back", "--write") if step == "back" else write(step)
        code = n.tool(*words)
        if code != "off":
            return "no cut", (step, k, code, n.out)
        n.power()
        what = n.boot(power=True)
        if what == "nothing" or what == "qts" and step not in ("test", "env", "back"):
            return what, (step, k, how)
        if n.flash()[:F.ENV] != OLD[:F.ENV] or n.flash()[0xC0000:0x200000] != OLD[0xC0000:0x200000]:
            return "something else was written", (step, k, how)
        if what == "qts":                       # its settings were cut: write them again under QTS, as in stage 1
            return "", "qts", k
        if step == "back":
            if n.tool(*words) != 0 or n.flash() != OLD:
                return "the way back does not go on", (k, how, n.out)
            return "", ""
        for _ in range(8):
            want = n.step()
            if n.tool(*(write("copy2") if "--qnap-ends" in n.out else ("install", "--write"))) != 0:
                return "does not go on", (step, k, how, want, n.out)
            if not want and "Complete" in n.out:
                return "", ""
            if n.boot() in ("qts", "nothing"):
                return "later", (step, k, how, want)
            if QUICK and how != "half written":
                return "", ""
        return "never complete", (step, k, how, n.out)
    finally:
        n.close()


def cuts(before):
    for step in os.environ.get("STEPS", "test env copy2 wrong right back").split():
        n = restored(before[step])
        n.tool(*(("back", "--write") if step == "back" else write(step)))
        w = len(n.writes())
        n.close()
        ks = range(1, w + 1)
        hows = HOW
        if step == "back":
            ks = ks if not QUICK else sorted({1, 2, 3, 4, 5, 6, w // 2, w - 3, w - 2, w - 1, w})
        if QUICK:
            hows = ("erase: random", "half written", "written")
        todo = [(before[step], step, k, how) for k in ks for how in hows]
        got = each(cut, todo)
        bad = [r for r in got if r[0]]
        check("%d power cuts in step %s, %d writes: something always starts, and it goes on" % (len(todo), step, w), bad[:2], [])
        # docs/flash-memory.md says so, under "Before you begin"
        check("  QNAP's system starts %s" % ("only if the last write was cut, the one of U-Boot's settings" if step in ("env", "back") else "after none of them"),
              {r[2] for r in got if r[1] == "qts"}, {w} if step in ("env", "back") else set())


def one_place():
    """nothing else may write to the flash: a second place in the source is a mistake"""
    root = os.path.abspath(os.path.join(C.HERE, "..", ".."))
    found = set()
    for top in ("boot", "rootfs", "scripts", "web/feather-ctl/src", "web/featherd/src", "web/common/src"):
        for d, _, names in os.walk(os.path.join(root, top)):
            if "/tests" in d or "/target" in d or "__pycache__" in d:
                continue
            for name in names:
                p = os.path.join(d, name)
                try:
                    text = open(p, encoding="utf-8").read()
                except (UnicodeDecodeError, OSError):
                    continue
                for line in text.splitlines():
                    if re.match(r"\s*(#|//)", line):
                        continue
                    if re.search(r"(of=|> ?)\"?/dev/mtd|flash_?(erase|cp)\b|flashcp|\bnandwrite|\bmtd write", line):
                        found.add(os.path.relpath(p, root))
    check("these files can write to the flash memory, and no others", sorted(found), ["boot/common/flash.sh", "boot/flash-ctl", "boot/qts/lib.sh", "rootfs/overlay/usr/lib/feather/settings"])


if __name__ == "__main__":
    if not shutil.which("busybox") or not shutil.which("gcc"):
        print("SKIPPED: busybox or gcc is missing")
        sys.exit(0)
    one_place()
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    made = tempfile.mkdtemp(prefix="feather-chip-")
    C.Nas.chip = made + "/fakechip"
    subprocess.run(["gcc", "-O2", "-Wall", "-o", C.Nas.chip, C.HERE + "/fakechip.c"], check=True)
    functions()
    refusals()
    before = walk()
    strangers(before)
    replaced(before)
    memory(before)
    both_damaged(before["back"])
    forgotten(before)
    crashes(before)
    cuts(before)
    for snap in before.values():
        shutil.rmtree(snap[0])
    shutil.rmtree(made)
    print("FAILED: %s" % C.failed if C.failed else "all ok")
    sys.exit(bool(C.failed))
