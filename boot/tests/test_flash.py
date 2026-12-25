#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Two copies of our system in the flash memory: the U-Boot settings for that, with the real U-Boot code and files instead of a chip.

  FEATHER_UBOOT=/path/to/mtd0.bin [FEATHER_ENV=/path/to/mtd4.bin] ./test_flash.py [states]

Without FEATHER_UBOOT an imitation of it runs the settings (uboot_model.py). It knows nothing of the reset button. states: how many random states are compared with flash_model.py (300)
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import flash_model as M
import mkenv
import mkflash as F
import mkimage
import uboot_emu as E
import uboot_model
from mkenv import L

failed = []
MAGIC = b"\0" * 0x24 + b"\x18\x28\x6f\x01"


def check(name, got, want=True):
    ok = got == want
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok else ": %s   expected %s" % (got, want)), flush=True)
    if not ok:
        failed.append(name)
    return ok


def image(n, size=30000):
    body = MAGIC + random.Random(n).randbytes(size + n)
    b = mkimage.header(body, "feathernas-%d" % n, n) + body
    return b + b"\0" * (-len(b) % 512)


ONE, TWO = image(1), image(2)


def refused(what, *a):
    try:
        what(*a)
    except SystemExit as e:
        return str(e)
    return ""


def without_uboot(stock):
    """what may go into the settings, and into the files for the button"""
    two, used = F.make_env(stock)
    check("settings for two copies: %d bytes, some left for what U-Boot adds while it runs" % used, used < 3800)
    check("  nothing but bootcmd, autostart and our own names differs", F.env_problem(two, stock), None)
    pairs, _ = mkenv.parse(two)
    for n, v in (("MALLOC_len", "600"), ("bootcmd", "run nothing"), ("bootargs", "x"), ("ethaddr", "00:00:00:00:00:00"), ("autostart", "no")):
        bad = mkenv.build([(a, v if a == n else b) for a, b in pairs])[0]
        check("  a block with %s=%s is refused" % (n, v), n in (F.env_problem(bad, stock) or ""))
    check("  and one with a name that is not ours", F.env_problem(mkenv.build(pairs + [("saveenv", "1")])[0], stock), "saveenv is not one of ours")
    check("  and one that lacks something", F.env_problem(mkenv.build([p for p in pairs if p[0] != "loadaddr"])[0], stock) is not None)
    check("settings that are not QNAP's are refused", "REFUSED" in refused(F.make_env, two))
    # A command that fails must end its variable, and U-Boot has nothing that writes the flash in here
    words = {w.split()[0] for n, v in F.script() for w in v.split(";")}
    check("only commands that read the flash or write memory", words <= {"mw.l", "cmp.l", "cp.l", "setenv", "run", "iminfo", "bootm", "uart1"}, True)
    targets = [int(w.split()[2 if w.startswith("cp") else 1], 16) for n, v in F.script() for w in v.split(";") if w.startswith(("cp.l", "mw.l"))]
    check("  and every target is in the first 64 MB of memory", all(0x1000000 <= t < 0x4000000 for t in targets))
    check("an image that does not fit is refused", "larger" in refused(F.build, bytes(F.SIZE), image(3, F.COPY_MAX)))
    old = with_env(QTS, stock)
    new = F.build(old, ONE)
    for name, f, kind in (("to be written", F.button_file(new), 1), ("for memory", F.button_file(new, ram=True), 2)):
        check("file for the button, %s: 16 MB, the last 14 as in the flash" % name, len(f) == F.SIZE and f[0x200000:] == new[0x200000:] and f[30] == kind)
        check("  with nothing of the owner's settings", stock[:4096] not in f and two[:4096] not in f)


def with_env(flash, env):
    return flash[:F.ENV] + env + flash[F.ENV + F.BLOCK:]


def qts():
    f = bytearray(b"\xff" * F.SIZE)
    k = F.uimage(b"QTSKERNEL" * 1000, 0x8000, 0x8000, 2, "Linux-3.4.6")
    f[0x200000:0x200000 + len(k)] = k
    f[0x400000:0x400000 + 9000] = b"QTSROOTFS" * 1000
    return bytes(f)


QTS = qts()

class Imitation(uboot_model.UBoot):
    """with what start() below asks for"""
    most = 0

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.r.ide = []

    def mem_write(self, a, data):
        self.ram[a:a + len(data)] = data

    def do_setenv(self, w, depth):
        super().do_setenv(w, depth)
        Imitation.most = max(Imitation.most, sum(len(k) + len(v) + 2 for k, v in self.env.items()) + 1)
        return True

    def do_ide(self, w, depth):
        if w[0] != "device":
            self.r.ide.append(w)
        return super().do_ide(w, depth)

    def end(self, how):
        self.r.entry = self.r.regs[3] if self.r.regs else 0
        super().end(how)


# --- with the real U-Boot, or the imitation -------------------------------------------------------------------------------


def armed_disk(flag="FN1+", keep=""):
    d = E.Disk()
    at = int(L["AREA_LBA"])
    d.write(at, L["AREA_MAGIC"].encode().ljust(512, b"\0"))
    d.write(at + int(L["SLOT_a"]), image(9))
    d.write(at + int(L["FLAG_a"]), flag.encode() * 128)
    d.write(at + int(L["FLAG_keep"]), (keep.encode() * 128).ljust(512, b"\0"))
    return d


def start(flash, mark=b"", disks=(), button=False):
    """what starts, the mark afterwards, the machine"""
    u = (E.UBoot if UB else Imitation)(UB, flash, list(disks) or [None], button=button, fast_cp=True)
    page = random.Random(len(mark)).randbytes(4096)
    u.uc.mem_write(F.MARK, mark + page[len(mark):])
    r = u.run()
    if r.how.startswith("CRASH"):
        return "CRASH", b"", r
    after = bytes(u.uc.mem_read(F.MARK, 4096))
    if after[16:] != page[16:]:
        return "WROTE NEXT TO THE MARK", b"", r
    if r.flash_writes:
        return "WROTE THE FLASH", b"", r
    if r.how == "PROMPT":
        return "nothing", after[:16], r
    if r.how != "BOOT":
        return r.how, after[:16], r
    got = bytes(u.uc.mem_read(r.entry, 30009))
    for n, i in ((1, ONE), (2, TWO), (9, image(9)), (3, image(3))):
        if got[:20000] == i[64:20064]:
            words = dict(x.split("=", 1) for x in r.atags.get("cmdline", "").split() if "=" in x)
            if "feather.flash" in words:
                return "copy " + words["feather.flash"], after[:16], r
            return ("disk" if "feather.slot" in words else "copy 1"), after[:16], r
    return ("qts" if got.startswith(b"QTSKERNEL") else "GARBAGE"), after[:16], r


def damage(flash, n, how, rnd):
    f = bytearray(flash)
    at = F.COPY[n]
    size = 64 + int.from_bytes(f[at + 12:at + 16], "big")
    if how == "empty":
        f[at:at + F.COPY_MAX] = b"\xff" * F.COPY_MAX
    elif how == "header":
        f[at + rnd.randrange(64)] ^= 1 << rnd.randrange(8)
    elif how == "data":
        f[at + rnd.randrange(64, size)] ^= 1 << rnd.randrange(8)
    elif how == "half":
        k = rnd.randrange(1, size // 256) * 256
        f[at + k:at + F.COPY_MAX] = b"\xff" * (F.COPY_MAX - k)
    elif how == "zeros":
        f[at:at + 0x40000] = bytes(0x40000)
    elif how == "qts" and n == 1:
        f[at:at + 0x10000] = QTS[0x200000:0x210000]
    return bytes(f)


def states(stock, count):
    """random states: the real U-Boot and the model must say the same"""
    envs = {"two": F.make_env(stock)[0], "one": F.make_env(stock, two=False)[0], "none": stock}
    rnd = random.Random(1)
    seen = {}
    marks = {"no mark": b"", "zeros": bytes(16), "first": F.FIRST, "second": F.SECOND, "trial": F.TRIAL, "bad": F.FIRST[:12] + b"FNt0"}
    bad = []
    for i in range(count):
        env = rnd.choice(["two"] * 8 + ["one", "none"])
        flash = F.build(with_env(QTS, stock), ONE, TWO)
        how = [rnd.choice(["good", "good", "good", "empty", "header", "data", "half", "zeros", "qts"]) for _ in (1, 2)]
        for n in (1, 2):
            flash = damage(flash, n, how[n - 1], rnd)
        choice = rnd.choice([b"\xff" * 16, F.CHOICE_2, F.CHOICE_2, bytes(16), F.CHOICE_2[:8] + b"\xff" * 8, rnd.randbytes(16)])
        flash = with_env(flash[:F.CHOICE] + choice + flash[F.CHOICE + 16:], envs[env])
        mark, disks = rnd.choice(list(marks)), rnd.choice(["", "", "armed", "used up", "again", "QTS this time"])
        d = {"": [], "armed": [None, armed_disk()] if rnd.random() < .5 else [armed_disk(), None], "used up": [armed_disk("FN1-")], "again": [armed_disk("FN1-", "FNK+")],
             "QTS this time": [armed_disk("FN1-", "FNK+"), armed_disk("FN1-", "FNK-")]}[disks]
        got = start(flash, marks[mark], d)
        want = M.starts(flash, marks[mark], disks if disks in ("armed", "again") else "", env)
        seen[got[0]] = seen.get(got[0], 0) + 1
        same = got[0] == want[0] and (got[1] == want[1] or want[1] not in (F.FIRST, F.SECOND, F.TRIAL, bytes(16)))
        watchdog = got[2].watchdog == (env != "none" and got[0].startswith(("copy", "disk")) and not (env == "one" and got[0] == "copy 1"))
        asked = got[0].startswith("copy") and env == "two" and mark not in ("first", "second") and got[2].ide
        if not same or not watchdog or asked:
            bad.append((env, how, choice[:8], mark, disks, got[:2], want, "watchdog %s" % got[2].watchdog, "disks asked" if asked else ""))
    check("%d random states, %s and the model agree: %s" % (count, "the real U-Boot" if UB else "the imitation of U-Boot", ", ".join("%d x %s" % (n, k) for k, n in sorted(seen.items()))), bad[:3], [])


def named(stock):
    two = F.make_env(stock)[0]
    flash = F.build(with_env(QTS, stock), ONE, TWO)
    what = lambda *a, **k: start(*a, **k)[0]
    check("both copies are good: copy 1, and no disk is asked for anything", (what(flash, b"", [armed_disk(), armed_disk()]), len(start(flash, b"", [armed_disk()])[2].ide)), ("copy 1", 0))
    check("only the settings are new, QNAP's system is still there: disks, or QTS, as today", (what(with_env(QTS, two), b"", [armed_disk()]), what(with_env(QTS, two))), ("disk", "qts"))
    # Starts that hang, one after the other. A restart by the watchdog keeps the memory
    mark, got = b"", []
    for _ in range(6):
        w, mark, _r = start(flash, mark, [armed_disk("FN1+")])
        got.append(w)
    check("every start hangs: copy 1, copy 2, disk, and from the beginning", got, ["copy 1", "copy 2", "disk"] * 2)
    # The same with one disk that keeps its markers, as a real one
    for name, chip, first, never in (("both copies are ours", flash, ["copy 1", "copy 2", "disk"], ("qts", "nothing")),
                                     ("only copy 2 so far", with_env(flash[:0x200000] + QTS[0x200000:0x400000] + flash[0x400000:], two), ["copy 2", "disk"], ("qts", "nothing")),
                                     ("nothing of ours yet", with_env(QTS, two), ["disk"], ("qts", "nothing"))):
        disk, mark, got = armed_disk("FN1+", "FNK+"), b"", []
        for _ in range(12):
            w, mark, _r = start(chip, mark, [disk])
            got.append(w)
        check("12 crashes in a row, %s: always a version of ours" % name, (got[:len(first)], [w for w in got if w in never], set(got)), (first, [], set(first)))
    half = with_env(flash[:0x200000] + QTS[0x200000:0x400000] + flash[0x400000:], two)
    broken = damage(damage(flash, 1, "data", random.Random(1)), 2, "data", random.Random(2))
    check("both disks pulled out: QTS as long as it is there, then our system, and nothing if both copies are damaged",
          [what(with_env(QTS, two)), what(half), what(flash), what(broken)], ["qts", "copy 2", "copy 1", "nothing"])
    asked = lambda: [armed_disk("FN1-", "FNK-")]
    check("somebody has asked for QTS: it comes as long as it is there, then our system", [what(with_env(QTS, two), b"", asked()), what(half, b"", asked()), what(flash, b"", asked())], ["qts", "copy 2", "copy 1"])
    w, mark, _r = start(flash, F.TRIAL)
    check("a trial of the other copy, and it hangs", (w, start(flash, mark)[0]), ("copy 2", "copy 1"))
    for name, env in (("erased", b"\xff" * F.BLOCK), ("half written", two[:1700] + b"\xff" * (F.BLOCK - 1700)), ("random", random.Random(4).randbytes(F.BLOCK))):
        check("U-Boot's settings %s: copy 1" % name, what(with_env(flash, env), b"", [armed_disk()]), "copy 1")
    pairs, _ = mkenv.parse(two)
    bad = mkenv.build([(a, "600" if a == "MALLOC_len" else b) for a, b in pairs])[0]
    if not UB:
        return
    check("why env_problem is so strict: MALLOC_len=600 crashes U-Boot, also with the reset button held", (what(with_env(flash, bad)), what(with_env(flash, bad), button=True)), ("CRASH",) * 2)
    check("the reset button still reaches QNAP's recovery", what(flash, button=True), "RECOVERY")


if __name__ == "__main__":
    from_owner = os.environ.get("FEATHER_ENV")
    UB = os.environ.get("FEATHER_UBOOT")
    made_up = E.env_block(E.STOCK_ENV)
    without_uboot(made_up)
    named(made_up)
    states(made_up, int(sys.argv[1]) if len(sys.argv) > 1 else 300)
    if from_owner:
        without_uboot(open(from_owner, "rb").read())
        named(open(from_owner, "rb").read())
    if not UB:
        room = int(L["ENV_BYTES"]) - 4
        check("the settings and what they set while they run: %d bytes at most, of %d" % (Imitation.most, room), Imitation.most < room - 100)
        print("SKIPPED: the real U-Boot. Set FEATHER_UBOOT to the mtd0.bin of the flash backup")
    print("FAILED: %s" % failed if failed else "all ok")
    sys.exit(bool(failed))
