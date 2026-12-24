#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""common/flash.sh on a file instead of a flash chip: the power fails at every write, and then flash_model.py says what starts.

  ./test_copies.py        needs busybox, no root and nothing private

The real shell functions run in the real shell. Only what touches the chip or the memory for the mark goes to a small program here: it erases
256 KB before it writes, like the chip, and can lose the power in the middle of that.
"""
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
BLOCK = 1 << 18
PARTS = {}                                      # name -> (number, offset, size), filled below


def device(argv):
    """stands in for "dd" to and from the chip, and for "devmem". The folder is in $FEATHER_T"""
    t = os.environ["FEATHER_T"]
    c = json.load(open(t + "/ctl"))
    if argv[0] == "devmem":
        at = int(argv[1], 0) - int(c["mark"])
        assert 0 <= at < 16, "outside the place for the mark"
        with open(t + "/memory", "r+b") as f:
            f.seek(at)
            if len(argv) == 3:
                print("0x%08X" % int.from_bytes(f.read(4), "little"))
            else:
                f.write(int(argv[3], 0).to_bytes(4, "little"))
        return 0
    a = dict(x.split("=", 1) for x in argv[1:] if "=" in x)
    bs = int(a.get("bs", 512))
    dev = a.get("of") or a["if"]
    n = int(re.search(r"/dev/mtd(?:block)?(\d+)$", dev)[1])
    start, size = next((o, s) for i, o, s in c["parts"] if i == n)
    if "of" not in a:
        with open(t + "/chip", "rb") as f:
            f.seek(start + int(a.get("skip", 0)) * bs)
            sys.stdout.buffer.write(f.read(min(int(a["count"]) * bs, start + size - f.tell())))
        return 0
    data, at = open(a["if"], "rb").read(), start + int(a.get("seek", 0)) * bs
    assert "/mtdblock" in dev and len(data) == BLOCK and at % BLOCK == 0 and at + BLOCK <= start + size, "only whole blocks inside the partition"
    c["n"] += 1
    c["log"].append(at)
    json.dump(c, open(t + "/ctl", "w"))
    cut, rnd = c["how"] if c["cut"] == c["n"] else None, random.Random(c["n"])
    if at in c["bad"] and not cut:
        data = data[:8000] + bytes(200) + data[8200:]
    with open(t + "/chip", "r+b") as f:
        f.seek(at)
        old = f.read(BLOCK)
        k = rnd.randrange(1, BLOCK // 256) * 256
        data = {None: data, "nothing": old, "erase: zeros": bytes(BLOCK), "erase: random": rnd.randbytes(BLOCK), "erase: half": b"\xff" * k + old[k:],
                "erased": b"\xff" * BLOCK, "half written": (data[:k] + data[k:k + 100] + rnd.randbytes(28)).ljust(BLOCK, b"\xff"), "written": data}[cut]
        f.seek(at)
        f.write(data)
    if cut:
        os.killpg(0, signal.SIGKILL)
    return 0


if len(sys.argv) > 1 and sys.argv[1] in ("dd", "devmem"):
    sys.exit(device(sys.argv[1:]))

sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import flash_model as M
import mkflash as F
import mkimage
from mkenv import L

HOW = ("nothing", "erase: zeros", "erase: random", "erase: half", "erased", "half written", "written")
TABLE = [("U-Boot", 0, 0x80000), ("U-Boot Config", 0x80000, 0x40000), ("NAS Config", 0xC0000, 0x140000), ("copy1", F.COPY[1], F.COPY_MAX), ("copy2", F.COPY[2], F.COPY_MAX),
         ("settings", F.SETTINGS, 0x80000), ("choice", F.CHOICE, BLOCK), ("head", F.HEAD, BLOCK)]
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
    def __init__(self, flash):
        self.t = tempfile.mkdtemp(prefix="feather-copies-")
        for d in ("proc", "run", "tmp", "dev"):
            os.mkdir(f"{self.t}/{d}")
        with open(self.t + "/chip", "wb") as f:
            f.write(flash)
        with open(self.t + "/memory", "wb") as f:
            f.write(random.Random(5).randbytes(16))
        with open(self.t + "/proc/mtd", "w") as f:
            f.write("dev:    size   erasesize  name\n" + "".join('mtd%d: %08x 00040000 "%s"\n' % (i, s, n) for i, (n, o, s) in enumerate(TABLE)))
        for i, (n, o, s) in enumerate(TABLE):
            os.makedirs(f"{self.t}/sys/class/mtd/mtd{i}")
            for f, v in (("size", s), ("erasesize", BLOCK)):
                with open(f"{self.t}/sys/class/mtd/mtd{i}/{f}", "w") as g:
                    g.write(f"{v}\n")
        with open(self.t + "/bb", "w") as f:
            f.write(f"""#!/bin/sh
case "$1 $*" in "dd "*"=/dev/mtd"* | "devmem "*) exec {sys.executable} {os.path.abspath(__file__)} "$@" ;; esac
exec busybox "$@"
""")
        os.chmod(self.t + "/bb", 0o755)
        s = open(HERE + "/../common/area.sh").read() + open(HERE + "/../common/flash.sh").read()
        s = s.replace("BB=/bin/busybox", f"BB={self.t}/bb").replace("/proc/mtd", self.t + "/proc/mtd").replace("/sys/class/mtd", self.t + "/sys/class/mtd")
        s = s.replace("T=/tmp/feather.$$\n[ ! -d /run/feather ] || T=/run/feather/boot.$$", f"T={self.t}/tmp/feather.$$")
        with open(self.t + "/lib.sh", "w") as f:
            f.write(f"HERE={HERE}/..\n" + s)
        self.power()

    def power(self, cut=0, how="written", bad=()):
        json.dump({"n": 0, "log": [], "cut": cut, "how": how, "bad": list(bad), "mark": L["MARK_RAM"], "parts": [(i, o, s) for i, (n, o, s) in enumerate(TABLE)]}, open(self.t + "/ctl", "w"))

    def ctl(self, k):
        return json.load(open(self.t + "/ctl"))[k]

    def sh(self, what, write=1):
        """the exit code, or "off" if the power has failed. The output is in out"""
        r = subprocess.run(["busybox", "sh", "-c", f". {self.t}/lib.sh; WRITE={write}; {what}"], capture_output=True, text=True, start_new_session=True,
                           env=dict(os.environ, FEATHER_T=self.t, PYTHONDONTWRITEBYTECODE="1"))
        self.out = (r.stdout + r.stderr).strip()
        return "off" if r.returncode == -9 else r.returncode

    def flash(self):
        return open(self.t + "/chip", "rb").read()

    def mark(self):
        return open(self.t + "/memory", "rb").read()

    def close(self):
        shutil.rmtree(self.t)


def fresh(one=ONE, two=TWO, choice=1):
    old = bytearray(random.Random(8).randbytes(F.SIZE))
    old[F.ENV:F.ENV + BLOCK] = E.env_block(E.STOCK_ENV)
    return F.build(bytes(old), one, two, choice)


# The steps of an update, as boot-ctl does them. The restart in the middle keeps the memory
UPDATE = 'n={other}; [ "$(copy_state {run})" = good ] && choose {run} && copy_write $n {image} && [ "$(copy_state $n)" = good ] && mark_set trial'
CONFIRM = 'mark_set none; [ "$(copy_state {run})" = good ] && choose {run}'


def one_cut(base, run, k, how):
    """an update from copy "run" to the other one, with a power cut at its write number k. Then the next start"""
    n = Nas(base)
    try:
        path = n.t + "/new.img"
        with open(path, "wb") as f:
            f.write(THREE)
        n.power(k, how)
        words = dict(run=run, other=3 - run, image=path)
        code = n.sh(UPDATE.format(**words))
        if code != "off":                       # it comes later: after the trial
            if code or M.starts(n.flash(), n.mark())[0] != "copy %d" % (3 - run):
                return "update", (code, n.out, M.starts(n.flash(), n.mark()))
            with open(n.t + "/memory", "wb") as f:
                f.write(bytes(16))              # U-Boot has used it up
            if n.sh(CONFIRM.format(run=3 - run)) != "off":
                return "no cut", n.out
        after = n.flash()
        if after[:0x200000] != base[:0x200000] or after[F.SETTINGS:F.CHOICE] != base[F.SETTINGS:F.CHOICE] or after[F.HEAD:] != base[F.HEAD:]:
            return "something else was written", ""
        got = {M.starts(after, m)[0] for m in (b"", F.FIRST, F.SECOND, F.TRIAL)}   # whatever a short power cut leaves in the memory
        good = [i for i in (1, 2) if M.system(after, i) == "ours"]
        return "" if M.starts(after)[0] in ["copy %d" % i for i in good] and "nothing" not in got - ({"nothing"} if len(good) == 1 else set()) else "starts", (got, good)
    finally:
        n.close()


def updates():
    todo = []
    for run in (1, 2):
        base = fresh(choice=run)
        n = Nas(base)
        path = n.t + "/new.img"
        with open(path, "wb") as f:
            f.write(THREE)
        words = dict(run=run, other=3 - run, image=path)
        check("update from copy %d" % run, (n.sh(UPDATE.format(**words)), n.out), (0, ""))
        writes = n.ctl("log")
        check("  the first block goes first, and comes last", (writes[0], writes[-1]), (F.COPY[3 - run],) * 2)
        check("  then one trial", M.starts(n.flash(), n.mark())[0], "copy %d" % (3 - run))
        check("  which is over by itself", M.starts(n.flash(), M.starts(n.flash(), n.mark())[1])[0], "copy %d" % run)
        with open(n.t + "/memory", "wb") as f:
            f.write(bytes(16))
        check("  confirmed: it is the first choice", (n.sh(CONFIRM.format(run=3 - run)), M.starts(n.flash(), n.mark())[0]), (0, "copy %d" % (3 - run)))
        steps = n.ctl("n")
        n.close()
        todo += [(base, run, k, how) for k in range(1, steps + 1) for how in HOW]
    with ThreadPoolExecutor(int(os.environ.get("JOBS", os.cpu_count()))) as p:
        bad = [(t[1:], r) for t, r in zip(todo, p.map(lambda x: one_cut(*x), todo)) if r[0]]
    check("%d power cuts during updates: always a complete copy starts" % len(todo), bad[:3], [])


def single():
    n = Nas(fresh())
    for i, want in ((1, "good"), (2, "good")):
        check("copy %d" % i, (n.sh("copy_state %d; copy_name %d" % (i, i)), n.out), (0, "%s\nfeathernas-2026.12.%d" % (want, i)))
    f = bytearray(n.flash())
    f[F.COPY[1] + 500000] ^= 8
    f[F.COPY[2]:F.COPY[2] + BLOCK] = b"\xff" * BLOCK
    open(n.t + "/chip", "wb").write(f)
    check("one wrong bit, and an erased first block", (n.sh("copy_state 1; copy_state 2"), n.out), (0, "damaged\nempty"))
    for word, want in ((F.FIRST, "first"), (F.SECOND, "second"), (F.TRIAL, "trial"), (F.FIRST[:12] + F.SECOND[:4], "none"), (bytes(16), "none")):
        open(n.t + "/memory", "wb").write(word)
        check("the mark %r" % word[:4], (n.sh("mark_words"), n.out), (0, want))
    check("a trial is the word that U-Boot looks for", (n.sh("mark_set trial"), n.mark()), (0, F.TRIAL))
    check("  and it can be taken back", (n.sh("mark_set none"), n.mark()), (0, bytes(16)))
    before = n.flash()
    for what, why in (('flash_put head 0 $T/x x', "never head"), ('flash_put "U-Boot" 0 $T/x x', "never U-Boot"), ('flash_put "U-Boot Config" 0 $T/x x', "never U-Boot"), ('flash_put settings 0 $T/x x', "never settings"),
                      ('flash_put copy1 26 $T/x x', "no block 26"), ('flash_put choice 1 $T/x x', "no block 1"), ('flash_put copy1 -1 $T/x x', "no block -1"), ('flash_put copy2 0 /nothing x', "missing or too large")):
        code = n.sh(": > $T/x; " + what)
        check("refused: " + what, (code, why in n.out, n.ctl("n")), (1, True, 0))
    check("without WRITE it only says so", (n.sh("choose 2; mark_set trial", write=0), "would write  flash choice" in n.out, n.flash() == before, n.mark()), (0, True, True, bytes(16)))
    n.close()
    old = bytearray(fresh())
    old[F.HEAD:F.HEAD + 512] = random.Random(3).randbytes(512)
    n = Nas(bytes(old))
    check("QNAP's files are there: nothing is ever written", (n.sh("flash_ours"), n.sh("choose 2"), n.ctl("n"), "not installed" in n.out), (1, 1, 0, True))
    n.close()
    n = Nas(fresh())
    with open(n.t + "/big.img", "wb") as f:
        f.write(image(4, F.COPY_MAX))
    before = n.flash()
    check("an image that does not fit is refused before anything is erased", (n.sh("copy_write 2 " + n.t + "/big.img"), "fit into the flash" in n.out, n.flash() == before), (1, True, True))
    with open(n.t + "/new.img", "wb") as f:
        f.write(THREE)
    for bad in (0, 1, 3):
        n.power(bad=[F.COPY[2] + bad * BLOCK])
        check("block %d of copy 2 does not take it: noticed, copy 1 starts" % bad, (n.sh(f"copy_write 2 {n.t}/new.img") != 0, "reads back differently" in n.out, M.starts(n.flash())[0], M.system(n.flash(), 2)), (True, True, "copy 1", ""))
    n.close()


if __name__ == "__main__":
    if os.geteuid() == 0:                       # it needs no rights, so it shall have none
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    if not shutil.which("busybox"):
        print("SKIPPED: busybox is missing")
        sys.exit(0)
    import uboot_emu as E
    single()
    updates()
    print("FAILED: %s" % failed if failed else "all ok")
    sys.exit(bool(failed))
