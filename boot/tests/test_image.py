#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""boot-ctl (the part inside our own system) together with the NAS's real U-Boot code.

  FEATHER_UBOOT=/path/mtd0.bin ./test_image.py [seed [steps] | SECTION]       (root, Linux, busybox)
  ./test_image.py model [...]              the same with an imitation of U-Boot, see uboot_model.py

First fixed scenarios, then a random life of a NAS: starts, updates that work and updates that do not,
power cuts at any write, disks that are pulled and come back.
"""
import hashlib
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import flash_model
import mkenv
import mkimage
from mkenv import L

UB = os.environ.get("FEATHER_UBOOT")
MODEL = "model" in sys.argv[1:]
if not (UB or MODEL) or os.geteuid():
    print("SKIPPED: needs root, and FEATHER_UBOOT or the word \"model\"")
    sys.exit(0)
import uboot_emu
import uboot_model
from uboot_emu import Disk, env_block, flash_image, STOCK_ENV
UBoot = uboot_model.UBoot if MODEL else uboot_emu.UBoot
if MODEL:
    sys.argv.remove("model")

W = os.environ.get("FEATHER_WORK", os.path.expanduser("~/.cache/feathernas/boot-itest"))
R = W + "/root"
A, N = int(L["AREA_LBA"]), int(L["AREA_SECTORS"])
FL = flash_image(mkenv.make(env_block(STOCK_ENV))[0])
BUSYBOX = os.environ.get("FEATHER_BUSYBOX", "/usr/bin/busybox")         # must be a static one (busybox-static)
NO_SPARE = {"SPARE_WAIT": "never", "SPARE_PAUSE": "0"}                  # no copy in the background, the tests ask for it
failed = []


def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (": " + str(detail)[-1500:] if detail and not ok else ""), flush=True)
    if not ok:
        failed.append(name)
    return ok


def put(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(text)


def image(version, works=True, extra=0):
    body = b"\0" * 0x24 + b"\x18\x28\x6f\x01" + b"VERSION %04d %s " % (version, b"good" if works else b"bad ")
    body += random.Random(version).randbytes(20000 + version * 7 % 600 + extra)
    b = mkimage.header(body, "v%d" % version, version) + body
    return b + b"\0" * (-len(b) % 512)


class FileDisk(Disk):
    def __init__(self, path):
        super().__init__(1953525168)
        self.path = path

    def read(self, lba, n):
        with open(self.path, "rb") as f:
            f.seek(lba * 512)
            return f.read(n * 512)

    def write(self, lba, data):
        with open(self.path, "r+b") as f:
            f.seek(lba * 512)
            f.write(data)


class Box:
    """A NAS with two bays. disks: what is in the bays now, a name or None."""

    def __init__(self):
        shutil.rmtree(W, ignore_errors=True)
        for d in ("bin", "dev", "proc/sys/vm", "sys/block", "tmp", "ctl", "usr/lib/feather", "run"):
            os.makedirs(R + "/" + d)
        shutil.copy(BUSYBOX, R + "/bin/busybox.real")
        os.symlink("busybox.real", R + "/bin/sh")
        subprocess.run(["gcc", "-O2", "-static", "-o", R + "/bin/busybox", HERE + "/fakebox.c"], check=True)
        lib = R + "/usr/lib/feather/"
        for f, t in (("boot-ctl", "boot-ctl"), ("image/rescue-once", "rescue-once"), ("image/start-guard", "start-guard"), ("layout.conf", "layout.conf")):
            shutil.copy(HERE + "/../" + f, lib + t)
            os.chmod(lib + t, 0o755)
        for n, minor in (("null", 3), ("zero", 5)):
            os.mknod(R + "/dev/" + n, 0o20666, os.makedev(1, minor))
        put(R + "/proc/sys/vm/drop_caches", "0\n")
        # the eSATA controller comes first, as on the real board under QTS
        for h, name in ((0, "ahci"), (1, "ahci"), (2, "sata_mv"), (3, "sata_mv")):
            put(R + "/sys/class/scsi_host/host%d/proc_name" % h, name + "\n")
        put(R + "/sbin/reboot", "#!/bin/sh\necho rebooted > /ctl/rebooted\n")
        os.chmod(R + "/sbin/reboot", 0o755)
        put(R + "/proc/cpuinfo.nas", "model name\t: Feroceon 88FR131 rev 1 (v5l)\nHardware\t: Marvell Kirkwood (Flattened Device Tree)\n")
        self.loops, self.bays, self.out, self.log, self.ro = {}, [None, None], "", [], set()
        self.foreign, self.seq = set(), 0                # disks of another NAS
        self.silent = None                               # a disk that is there but answers nothing
        self.flush, self.flush_faults = [], set()
        for n in ("one", "two", "three"):
            with open(W + "/" + n, "wb") as f:
                f.truncate((A + N) * 512 + (1 << 20))
            self.loops[n] = subprocess.run(["losetup", "-f", "--show", W + "/" + n], check=True, capture_output=True, text=True).stdout.strip()
            self.readonly(n, False)                          # a loop device keeps this switch from its last use

    def close(self):
        for d in self.loops.values():
            subprocess.run(["losetup", "-d", d])

    def save(self):
        out = [open(R + "/proc/cmdline").read()]
        for n in ("one", "two"):
            out.append(FileDisk(self.loops[n]).read(A, 32768 + 2048))
        return out

    def restore(self, s):
        put(R + "/proc/cmdline", s[0])
        for f in ("/ctl/off", "/ctl/cut"):
            if os.path.exists(R + f):
                os.unlink(R + f)
        for n, data in zip(("one", "two"), s[1:]):
            FileDisk(self.loops[n]).write(A, data)

    def bay(self, n, name):
        self.bays[n] = name
        # bay n is controller port n; the names are the other way round, as QTS gives them
        dev = "sd" + "ba"[n]
        scsi = R + "/sys/devices/platform/ocp@f1000000/f1080000.sata/ata%d/host%d/target%d:0:0/%d:0:0:0" % (n + 3, n + 2, n + 2, n + 2)
        port = scsi + "/block/" + dev
        for p in (R + "/dev/" + dev, R + "/sys/block/" + dev):
            if os.path.lexists(p):
                os.unlink(p)
        shutil.rmtree(port, ignore_errors=True)
        if name:
            os.mknod(R + "/dev/" + dev, 0o60600, os.stat(self.loops[name]).st_rdev)
            put(port + "/queue/logical_block_size", "512\n")
            self.seq += 1
            put(port + "/diskseq", "%d\n" % self.seq)
            for i, s, c in ((1, A, N), (2, A + N, 1000000)):
                put("%s/%s%d/start" % (port, dev, i), "%d\n" % s)
                put("%s/%s%d/size" % (port, dev, i), "%d\n" % c)
            os.symlink("../../../" + os.path.basename(scsi), port + "/device")
            os.symlink(port.replace(R + "/sys", ".."), R + "/sys/block/" + dev)
        self.judge()

    def judge(self):
        """What the script "settings" does in the image, at the start and when a disk comes or goes."""
        text = ""
        for n, name in enumerate(self.bays):
            if name:
                dev = "sd" + "ba"[n]
                text += "%s %s %s\n" % (dev, open(R + "/sys/block/" + dev + "/diskseq").read().strip(), "foreign" if name in self.foreign else "own")
        put(R + "/run/feather/foreign", text)
        for f in ("/ctl/silent", "/run/feather/silent"):
            if os.path.exists(R + f):
                os.unlink(R + f)
        if self.silent in self.bays and self.silent:
            dev = "sd" + "ba"[self.bays.index(self.silent)]
            put(R + "/ctl/silent", "/dev/%s\n" % dev)
            put(R + "/run/feather/silent", "%s %s\n" % (dev, open(R + "/sys/block/" + dev + "/diskseq").read().strip()))

    def readonly(self, name, on=True):
        subprocess.run(["blockdev", "--setro" if on else "--setrw", self.loops[name]], check=True)
        self.ro = self.ro | {name} if on else self.ro - {name}

    def wipe(self, name):
        with open(self.loops[name], "r+b") as f:
            f.seek(A * 512)
            f.write(random.Random(name).randbytes(2 << 20) * 32)

    def install(self, name, img, flag=b"FN1+"):
        """The state that write-boot-area.sh and arm.sh leave behind."""
        self.wipe(name)
        d = FileDisk(self.loops[name])
        d.write(A, bytes(2048 * 512))
        d.write(A + 2048, img)
        for i in ("INFO_a", "INFO_b"):
            d.write(A + int(L[i]), b"confirmed=0\nfails=0\n".ljust(512, b"\0"))
        d.write(A, L["AREA_MAGIC"].encode().ljust(512, b"\0"))
        d.write(A + int(L["FLAG_a"]), flag * 128)

    def power_on(self, cut=None):
        """Returns ("QTS",) or ("OURS", version, works, slot, bay), or whatever went wrong."""
        if os.path.exists(R + "/ctl/off"):
            os.unlink(R + "/ctl/off")
        for d in ("/tmp", "/run"):
            shutil.rmtree(R + d)
            os.makedirs(R + d)
        self.judge()
        disks = [FileDisk(self.loops[n]) if n else None for n in self.bays]
        for d, n in zip(disks, self.bays):
            if n in self.ro:
                d.fault = "write"
        u = UBoot(UB, FL, disks, power_cut_at=cut)
        r = u.run()
        if r.how != "BOOT":
            return (r.how,)
        head = bytes(u.uc.mem_read(r.regs[3], 70))
        if head.startswith(b"QTSKERNEL"):
            return ("QTS",)
        put(R + "/proc/cmdline", "root=x feather.slot=b " + r.atags["cmdline"] + "\n")
        w = dict(x.split("=") for x in r.atags["cmdline"].split() if x.startswith("feather."))
        if head[40:47] != b"VERSION":
            return ("GARBAGE",)
        return ("OURS", int(head[48:52]), head[53:57] == b"good", w["feather.slot"], int(w["feather.disk"]))

    def ctl(self, cmd, cut=None, img=None, env=None, rot=None):
        for f in ["cut", "n", "log", "rot", "flush"] + [x for x in os.listdir(R + "/ctl") if x.startswith("undo.")]:
            if os.path.exists(R + "/ctl/" + f):
                os.unlink(R + "/ctl/" + f)
        if cut:
            put(R + "/ctl/cut", "%d %s\n" % cut)
        if rot:
            put(R + "/ctl/rot", "%d\n" % rot)
        if img:
            put(R + "/tmp/img", img, "wb")
        tool = "rescue-once" if cmd == "rescue-once" else "boot-ctl"
        p = subprocess.run(["/usr/sbin/chroot", R, "/bin/sh", "/usr/lib/feather/" + tool] + ([] if tool == cmd else cmd.split()), capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=120, env=dict(NO_SPARE, **(env or {})))
        self.out = p.stdout.decode("latin1") + p.stderr.decode("latin1")
        self.log = open(R + "/ctl/log").read().split("\n")[:-1] if os.path.exists(R + "/ctl/log") else []
        self.cut = os.path.exists(R + "/ctl/off")
        self.flush = [(int(x[0]), x[1], x[2]) for x in map(str.split, open(R + "/ctl/flush"))] if os.path.exists(R + "/ctl/flush") else []
        if any(x[2] == "all" for x in self.flush):
            self.flush_faults.add("%s waits for all disks" % cmd)
        if p.returncode == 0 and not self.cut:
            refuse = ["/dev/sd" + "ba"[i] for i, n in enumerate(self.bays) if n in self.ro]          # nothing was stored there
            last = {x.split()[1]: int(x.split()[0]) for x in self.log if x.split()[1] not in refuse}
            for what in ("sync", "blockdev"):
                for dev in last:
                    if not any(x[1:] == (what, dev) and x[0] >= last[dev] for x in self.flush):
                        self.flush_faults.add("%s: no %s for %s after its last write" % (cmd, what, dev))
        return p.returncode

    def guard(self):
        """Runs beside everything else, like in the image: it stays for 2 minutes after asking for a restart."""
        subprocess.Popen(["/usr/sbin/chroot", R, "/bin/sh", "/usr/lib/feather/start-guard"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={"GUARD_WAIT": "0"})

    def confirm(self, cut=None):
        """What the image does when a start works, plus the hand that the very first one needs."""
        rc = self.ctl("good", cut=cut)
        if rc and not self.cut and "first start on this NAS" in self.out:
            rc = self.ctl("good first", cut=cut)
        return rc

    def state(self):
        self.ctl("state")
        return self.out.strip()


def scenarios(b):
    v1, v2, bad3 = image(1), image(2), image(3, False)

    def fresh():
        for n, name in enumerate(("one", "two")):
            b.bay(n, name)
            b.install(name, v1)
    fresh()
    check("first start", b.power_on() == ("OURS", 1, True, "a", 0))
    check("  bays by port, eSATA not in it", b.ctl("bays") == 0 and b.out == "0 sdb\n1 sda\n", b.out)
    check("  state before confirming", b.state() == "default=a next=a trial=1 failed=0 other=", b.out)
    check("  the first start cannot confirm itself", b.ctl("good", env={"FIRST_WAIT": "3"}) == 1 and not b.log and "good first" in b.out, b.out)
    time.sleep(5)
    check("  and restarts when nobody does it by hand", os.path.exists(R + "/ctl/rebooted"))
    check("  the next start is then QNAP, and after that ours again", b.power_on() == ("QTS",) and b.power_on()[1] == 1)
    os.unlink(R + "/ctl/rebooted")
    check("  dry run of good first writes nothing", b.ctl("-n good first") == 0 and not b.log and "would write" in b.out, b.out)
    b.ctl("good", env={"FIRST_WAIT": "15"})
    t0 = time.time()
    check("  good first", b.ctl("good first") == 0 and b.state() == "default=a next=a trial=0 failed=0 other=", b.out)
    took = time.time() - t0
    check("  (this PC was fast enough for the next check: %.0f s)" % took, took < 14)
    time.sleep(max(1, 17 - took))
    check("  no restart after that", not os.path.exists(R + "/ctl/rebooted"))
    check("  good again writes nothing but the markers", b.power_on()[1] == 1 and b.ctl("good") == 0 and len(b.log) == 2, b.log)
    lo, hi = A * 512, (A + N) * 512
    check("  only inside the boot area", all(lo <= int(x.split()[2]) and int(x.split()[2]) + int(x.split()[3]) <= hi for x in b.log))
    check("write to the running slot is refused", b.ctl("write a /tmp/img", img=v2) == 1 and not b.log, b.out)
    check("write of a damaged image is refused", b.ctl("write b /tmp/img", img=v2[:999] + b"!" + v2[1000:]) == 1 and not b.log, b.out)
    check("write of a file that is no image is refused", b.ctl("write b /tmp/img", img=bytes(4096)) == 1 and not b.log, b.out)
    check("try of an empty slot is refused", b.ctl("try b") == 1 and b.state().startswith("default=a next=a"), b.out)
    check("update: write and try", b.ctl("write b /tmp/img", img=v2) == 0 and b.ctl("try b") == 0 and b.state() == "default=a next=b trial=0 failed=0 other=v2", b.out)
    check("  starts the new one", b.power_on() == ("OURS", 2, True, "b", 0))
    check("  it is a trial", b.state() == "default=a next=b trial=1 failed=0 other=v1", b.out)
    check("  confirmed", b.ctl("good") == 0 and b.state() == "default=b next=b trial=0 failed=0 other=v1", b.out)
    check("  and stays", [b.power_on()[1], b.ctl("good"), b.power_on()[1], b.ctl("good")] == [2, 0, 2, 0], b.out)
    check("power cut before good: once the old one, then the new one again", b.power_on()[1] == 2 and b.power_on()[1] == 1 and b.ctl("good") == 0 and
          b.power_on()[1] == 2 and b.ctl("good") == 0 and b.state().startswith("default=b"), b.out)
    check("update that does not work: old one is back", b.ctl("write a /tmp/img", img=bad3) == 0 and b.ctl("try a") == 0 and b.power_on()[1] == 3 and
          b.power_on()[1] == 2 and b.state() == "default=b next=b trial=0 failed=1 other=v3" and b.ctl("good") == 0 and
          b.state() == "default=b next=b trial=0 failed=1 other=v3", b.out)
    check("  and stays", b.power_on()[1] == 2 and b.ctl("good") == 0 and b.power_on()[1] == 2 and b.ctl("good") == 0)
    check("rescue once: QNAP, then ours", b.ctl("rescue-once") == 0 and b.power_on() == ("QTS",) and b.power_on()[1] == 2 and b.ctl("good") == 0, b.out)
    for name in ("one", "two"):
        FileDisk(b.loops[name]).write(A + int(L["SETTINGS_1"]), b"hello".ljust(512))
    b.bay(0, None)
    check("left disk gone: starts from the right one", b.power_on() == ("OURS", 2, True, "b", 1) and b.ctl("good") == 0, b.out)
    b.bay(0, "three")
    b.wipe("three")
    check("new empty disk in the left bay: still starts", b.power_on() == ("OURS", 2, True, "b", 1) and b.ctl("good") == 0, b.out)
    check("  gets a copy", b.ctl("disk sdb") == 0, b.out)
    b.bay(1, None)
    check("  and starts alone", b.power_on() == ("OURS", 2, True, "b", 0) and b.ctl("good") == 0 and
          FileDisk(b.loops["three"]).read(A + int(L["SETTINGS_1"]), 1).startswith(b"hello"), b.out)
    b.bay(0, "two")
    b.bay(1, "three")
    check("disks swapped", b.power_on()[:3] == ("OURS", 2, True) and b.ctl("good") == 0 and b.power_on()[1] == 2 and b.ctl("good") == 0, b.out)
    v4 = image(4)
    b.bay(1, None)
    b.ctl("write a /tmp/img", img=v4), b.ctl("try a")
    check("update while a disk is away", b.power_on()[1] == 4 and b.ctl("good") == 0, b.out)
    b.bay(1, "three")
    check("  it comes back with old images and is brought up to date", b.power_on()[1] == 4 and b.ctl("good") == 0, b.out)
    b.bay(0, None)
    check("  and can start the new version alone", b.power_on() == ("OURS", 4, True, "a", 1) and b.ctl("good") == 0, b.out)
    b.bay(0, None), b.bay(1, None)
    check("no disks: QNAP", b.power_on() == ("QTS",))
    b.bay(0, "two"), b.bay(1, "three")
    got = [b.power_on()[1] for _ in range(6)]
    check("disks back, and nobody confirms: both versions in turn, never QNAP", got == [4, 2, 4, 2, 4, 2], got)
    check("  rescue: QNAP once, although both can start", b.ctl("good") == 0 and b.ctl("rescue") == 0 and b.power_on() == ("QTS",) and b.power_on()[1] == 4, b.out)
    check("  and then in turn again, also without a confirmation", [b.power_on()[1] for _ in range(4)] == [2, 4, 2, 4])


def review_cases(b):
    """Disks that the kernel does not find, start-guard, another board, a disk that refuses to be written."""
    v1 = image(1)
    rebooted = R + "/ctl/rebooted"

    def fresh(confirmed):
        for n, name in enumerate(("one", "two")):
            b.bay(n, name)
            b.readonly(name, False)
            b.install(name, v1)
        assert b.power_on()[1] == 1
        if confirmed:
            assert b.ctl("good first") == 0, b.out
        if os.path.exists(rebooted):
            os.unlink(rebooted)

    def soon(want):
        for _ in range(40):
            if os.path.exists(rebooted):
                break
            time.sleep(0.25)
        got = os.path.exists(rebooted)
        if got:
            os.unlink(rebooted)
        return got == want
    for confirmed in (False, True):
        fresh(confirmed)
        b.bay(0, None), b.bay(1, None)                                  # the kernel does not find the disks
        what = "%s image, kernel sees no disk" % ("confirmed" if confirmed else "new")
        check(what + ": counts as a trial", b.state() == "trial=1 failed=0", b.out)
        os.path.exists(R + "/run/feather/confirmed") and os.unlink(R + "/run/feather/confirmed")
        check("  good and good first refuse", b.ctl("good", env={"FIRST_WAIT": "2"}) == 1 and b.ctl("good first") == 1 and "cannot be found" in b.out, b.out)
        check("  and the box restarts", soon(True))
        b.guard()
        check("  start-guard restarts it as well", soon(True))
    fresh(False)
    b.guard()
    check("start-guard restarts a start that nobody confirmed", soon(True))
    fresh(True)
    os.unlink(R + "/run/feather/confirmed")
    b.guard()
    check("start-guard leaves a confirmed image alone, even if this start was not", soon(False))
    os.rename(R + "/usr/lib/feather/boot-ctl", R + "/usr/lib/feather/x")
    b.guard()
    check("start-guard restarts if boot-ctl does not work at all", soon(True))
    os.rename(R + "/usr/lib/feather/x", R + "/usr/lib/feather/boot-ctl")
    for h in (2, 3):
        put(R + "/sys/class/scsi_host/host%d/proc_name" % h, "ahci\n")
    check("no sata_mv on this board: no bays, not some other disk", b.ctl("bays") == 0 and b.out == "", b.out)
    for h in (2, 3):
        put(R + "/sys/class/scsi_host/host%d/proc_name" % h, "sata_mv\n")
    for name, bay in (("one", 1), ("two", 0)):
        fresh(True)
        b.readonly(name)
        got = []
        for _ in range(4):
            r = b.power_on()
            got.append((r[0], r[-1], b.ctl("good")))
        check("disk in bay %d refuses writes: starts from the other one, every time" % (1 - bay), got == [("OURS", bay, 0)] * 4, (got, b.out))
        check("  rescue says that it may not work", b.ctl("rescue") == 1 and "may be featherNAS again" in b.out, b.out)
        got = [b.power_on()[0] for _ in range(3)]
        check("    QNAP's system comes nevertheless, and then ours", got == ["QTS", "OURS", "OURS"], got)
        fresh(True)
        b.power_on()
        b.readonly(name)                                                # both markers are used up by now
        rc, out = b.ctl("good"), b.out
        check("  the same when it starts refusing after the start: confirmed with a warning", rc == 0 and "WARNING" in out and
              os.path.exists(R + "/run/feather/confirmed") and [b.power_on()[0] for _ in range(2)][0] == "OURS", out)
        b.readonly(name, False)


def foreign_cases(b):
    """A disk from another featherNAS in the second bay: nothing is ever written to it."""
    v1, v2, v3 = image(1), image(2), image(3)

    def fresh(ours, theirs):
        """ours in the left bay, version 1, confirmed; theirs in the right one, confirmed by its own NAS"""
        b.foreign = set()
        for name, img in ((ours, v1), (theirs, v2)):
            b.bay(0, name), b.bay(1, None)
            b.install(name, img)
            assert b.power_on()[0] == "OURS" and b.ctl("good first") == 0, b.out
        b.foreign = {theirs}

    def content(name):
        return FileDisk(b.loops[name]).read(A, N)

    def armed(name):
        return FileDisk(b.loops[name]).read(A + int(L["FLAG_a"]), 1)[:4]
    fresh("one", "two")
    b.bay(0, "one"), b.bay(1, "two")
    check("foreign disk on the right: ours starts", b.power_on() == ("OURS", 1, True, "a", 0))
    before = content("two")
    t0 = time.time()
    check("  confirmed, and nothing is written to the foreign one", b.ctl("good") == 0 and armed("one") == b"FN1+" and content("two") == before, b.out)
    check("  without waiting", time.time() - t0 < 20)
    check("  update", b.ctl("write b /tmp/img", img=v3) == 0 and b.ctl("try b") == 0 and b.state().startswith("default=a next=b trial=0") and content("two") == before, b.out)
    check("  rescue", b.ctl("rescue") == 0 and content("two") == before, b.out)
    fresh("one", "two")
    b.bay(0, "one"), b.bay(1, "two")
    b.power_on(), b.ctl("good")
    before = content("two")
    check("  it gets no copy of our system", b.ctl("disk sda") == 1 and "another NAS" in b.out and content("two") == before, b.out)
    b.foreign = set()
    b.judge()
    check("  after somebody has chosen it, it does", b.ctl("disk sda") == 0 and content("two")[2048 * 512:][:len(v1)] == v1, b.out)

    # Somebody asks for QNAP's system. The foreign disk still says "FNK+", and nobody may write there
    for left, right in (("one", "two"), ("two", "one")):
        fresh("one", "two")
        b.bay(0, left), b.bay(1, right)
        while b.power_on()[1] != 1:                                 # on the left, the foreign one comes first
            assert b.ctl("good") == 0, b.out
        assert b.ctl("good") == 0, b.out
        before = content("two")
        assert before[int(L["FLAG_keep"]) * 512:][:4] == b"FNK+"
        check("foreign disk on the %s: rescue leaves it alone" % ("right" if left == "one" else "left"), b.ctl("rescue-once") == 0 and content("two") == before, b.out)
        got = b.power_on()
        check("  and QNAP's system comes", got == ("QTS",), got)
        got = b.power_on()
        if got[1] == 2:                                             # the foreign one again, as at every first start
            b.ctl("good")
            got = b.power_on()
        check("  then ours again", got[:2] == ("OURS", 1), got)

    # The foreign disk is on the left, so U-Boot takes the system on it
    fresh("one", "two")
    b.bay(0, "two"), b.bay(1, "one")
    check("foreign disk on the left: U-Boot starts its system", b.power_on() == ("OURS", 2, True, "a", 0))
    before = content("two")
    check("  U-Boot has used up our marker as well", armed("one") == b"FN1-")
    check("  our disk gets it back, the foreign one is not written", b.ctl("good") == 0 and armed("one") == b"FN1+" and content("two") == before, b.out)
    check("  our own images stay as they are", content("one")[2048 * 512:][:len(v1)] == v1)
    check("  the same again changes nothing", b.ctl("good") == 0 and not b.log and b.state().startswith("default=a next=a trial=0 failed=0"), (b.log, b.out))
    check("  an update goes to our disk only", b.ctl("write b /tmp/img", img=v3) == 0 and b.ctl("try b") == 0 and b.state().startswith("default=a next=b") and
          content("two") == before and b.power_on()[1] == 3 and b.ctl("good") == 0, b.out)
    fresh("one", "two")
    b.bay(0, "two"), b.bay(1, "one")
    b.power_on(), b.ctl("good")
    before = content("two")
    check("  the next start is our system, and it stays that way", [(b.power_on()[1], b.ctl("good")) for _ in range(3)] == [(1, 0)] * 3 and content("two") == before, b.out)
    # The same while an update of ours waits for its first start: the start of the foreign one does not confirm it
    fresh("one", "two")
    b.bay(0, "one"), b.bay(1, None)
    b.power_on(), b.ctl("good")
    b.ctl("write b /tmp/img", img=v3), b.ctl("try b"), b.power_on(), b.ctl("good")                 # 3 runs in b
    b.ctl("write a /tmp/img", img=image(4, False)), b.ctl("try a")                                 # and a is a trial
    b.bay(0, "two"), b.bay(1, "one")
    check("foreign start instead of a trial", b.power_on()[1] == 2)
    check("  does not confirm the trial", b.ctl("good", env={"FIRST_WAIT": "1"}) == 1 and FileDisk(b.loops["one"]).read(A + int(L["INFO_a"]), 1).startswith(b"confirmed=0"), b.out)
    time.sleep(3)
    os.path.exists(R + "/ctl/rebooted") and os.unlink(R + "/ctl/rebooted")
    check("  the next start is our confirmed version", b.power_on()[1] == 3 and b.ctl("good") == 0, b.out)

    # A disk that comes late, before anybody has looked at it
    fresh("one", "two")
    b.bay(0, "one"), b.bay(1, None)
    b.power_on()
    b.bay(1, "two")
    put(R + "/run/feather/foreign", "sdb %s own\n" % open(R + "/sys/block/sdb/diskseq").read().strip())
    before = content("two")
    check("late disk: state does not wait", (lambda t: b.state().startswith("default=a") and time.time() - t < 10)(time.time()), b.out)
    t0 = time.time()
    p = subprocess.Popen(["/usr/sbin/chroot", R, "/bin/sh", "/usr/lib/feather/boot-ctl", "good"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=NO_SPARE)
    time.sleep(5)
    check("  good waits for the judgement", p.poll() is None and content("two") == before)
    b.judge()                                                       # it is a foreign one
    out = p.communicate(timeout=60)[0].decode("latin1")
    check("  and then leaves the disk alone", p.returncode == 0 and content("two") == before and armed("one") == b"FN1+", out)
    b.power_on()
    b.bay(1, None), b.bay(1, "two")
    put(R + "/run/feather/foreign", "sdb %s own\n" % open(R + "/sys/block/sdb/diskseq").read().strip())
    before = content("two")
    t0 = time.time()
    check("  nobody looks at it: good goes on without it after a minute", b.ctl("good") == 0 and 55 < time.time() - t0 < 100 and content("two") == before, (time.time() - t0, b.out))
    # No list at all: the script that makes it does not work, so this system is not good
    fresh("one", "two")
    b.bay(0, "one"), b.bay(1, "two")
    b.power_on()
    os.unlink(R + "/run/feather/foreign")
    before = content("one"), content("two")
    check("no list at all: state works, good refuses and writes nothing", b.state().startswith("default=a next=a trial=0") and
          b.ctl("good", env={"FIRST_WAIT": "600"}) == 1 and (content("one"), content("two")) == before, b.out)
    # Only a foreign disk, whose settings are in use: it is confirmed, but gets no other system
    fresh("one", "two")
    b.bay(0, "two"), b.bay(1, None)
    b.power_on()
    put(R + "/run/feather/foreign", "sdb %s borrowed\n" % open(R + "/sys/block/sdb/diskseq").read().strip())
    before = content("two")
    check("borrowed: the start is confirmed", b.ctl("good") == 0 and armed("two") == b"FN1+", b.out)
    now = content("two")
    check("  only markers are written", now[2048 * 512:] == before[2048 * 512:] and now[128 * 512:384 * 512] == before[128 * 512:384 * 512])
    check("  no other system", b.ctl("write b /tmp/img", img=v3) == 1 and content("two") == now, b.out)
    b.foreign = set()


def spare_cases(b):
    """An empty second slot gets a copy of the confirmed version."""
    v1, v2, bad3 = image(1), image(2), image(3, False)
    note = R + "/run/feather/notes/spare"
    at = {k: int(L[k]) for k in ("SLOT_a", "SLOT_b", "FLAG_a", "FLAG_b", "INFO_a", "INFO_b", "SLOT_SECTORS")}

    def area(name):
        return FileDisk(b.loops[name]).read(A, N)

    def slot(name, s, size=None):
        i = at["SLOT_" + s] * 512
        return area(name)[i:i + (size or len(v1))]

    def flags(name):
        d = area(name)
        return tuple(d[at["FLAG_" + s] * 512:][:4].strip(b"\0").decode("latin1") for s in "ab")

    def without_b(name):
        """everything that a copy into slot b must not change"""
        d = bytearray(area(name))
        for i, n in ((at["SLOT_b"], at["SLOT_SECTORS"]), (at["FLAG_b"], 1), (at["INFO_b"], 1)):
            d[i * 512:(i + n) * 512] = bytes(n * 512)
        return bytes(d)

    def fresh(img=v1, confirm=True, names=("one", "two")):
        b.foreign = set()
        for n in (0, 1):
            name = names[n] if n < len(names) else None
            b.bay(n, name)
            if name:
                b.readonly(name, False)
                b.install(name, img)
        assert b.power_on()[0] == "OURS"
        assert not confirm or b.ctl("good first") == 0, b.out

    def sound():
        """A slot that U-Boot would start holds the complete version 1, on every disk"""
        return all(flags(n)[i][-1:] != "+" or slot(n, "ab"[i]) == v1 for n in ("one", "two") for i in (0, 1))
    fresh(confirm=False)
    before = area("one"), area("two")
    check("spare: a version that is not confirmed is not copied", (b.ctl("spare"), b.log, area("one"), area("two")) == (0, []) + before, b.out)
    assert b.ctl("good first") == 0, b.out
    before = without_b("one"), without_b("two")
    check("  dry run writes nothing", b.ctl("-n spare") == 0 and not b.log and b.out.count("would write") == 6, b.out)
    check("spare: the empty slot gets a copy on both disks", b.ctl("spare") == 0 and slot("one", "b") == slot("two", "b") == v1 and flags("one") == flags("two") == ("FN1+", "FN2+"), b.out)
    check("  nothing else is changed", (without_b("one"), without_b("two")) == before)
    order = [(int(x.split()[2]) // 512 - A, int(x.split()[3]) // 512) for x in b.log]
    kinds = ["body" if o == at["SLOT_b"] + 1 else "header" if o == at["SLOT_b"] else "note" if o == at["INFO_b"] else "marker" if o == at["FLAG_b"] else "?" for o, _ in order]
    check("  the order is: all without its first sector, first sector, note, marker", kinds == ["body"] * 2 + ["header"] * 2 + ["note", "marker"] * 2, kinds)
    done = {dev: [x[0] for x in b.flush if x[1:] == ("sync", dev)] for dev in ("/dev/sda", "/dev/sdb")}
    check("  each disk has stored one step before the next one begins", all({2, 4} <= set(x) for x in done.values()), b.flush)
    check("  the page sees no other version", b.state() == "default=a next=a trial=0 failed=0 other=", b.out)
    check("  once more: writes nothing", b.ctl("spare") == 0 and not b.log, b.log)
    check("one power cut during a start: the copy starts", b.power_on()[:4] == ("OURS", 1, True, "a") and b.power_on()[:4] == ("OURS", 1, True, "b") and b.ctl("good") == 0, b.out)
    check("  no message, no other version", b.state().endswith("trial=0 failed=0 other="), b.out)
    check("  nothing is copied while the first one gets another chance", b.ctl("spare") == 0 and not b.log, b.log)
    check("  then the first one again", b.power_on()[3] == "a" and b.ctl("good") == 0 and b.power_on()[3] == "a" and b.ctl("good") == 0, b.out)
    check("failed starts in a row: both copies in turn, never QNAP", [b.power_on()[-2:] for _ in range(5)] == [("a", 0), ("b", 0)] * 2 + [("a", 0)] and b.ctl("good") == 0, b.out)
    got = []
    for _ in range(3):                                                   # the first copy fails three times in a row
        got.append((b.power_on()[3], b.power_on()[3], b.ctl("good")))
    check("the first copy fails three times in a row: the second one takes over", got == [("a", "b", 0)] * 3 and flags("one") == ("", "FN1+") and
          b.state() == "default=b next=b trial=0 failed=0 other=", (got, flags("one"), b.out))
    check("  its place still holds the same version: it is the second choice again", b.ctl("spare") == 0 and slot("one", "a") == v1 and flags("one") == flags("two") == ("FN2+", "FN1+") and len(b.log) == 4, (b.log, b.out))

    # Updates after a copy
    fresh()
    b.ctl("spare")
    check("update after a copy: goes over the copy", b.ctl("write b /tmp/img", img=v2) == 0 and b.ctl("try b") == 0 and slot("one", "a") == v1 and
          b.state() == "default=a next=b trial=0 failed=0 other=v2" and b.power_on()[:4] == ("OURS", 2, True, "b") and b.ctl("good") == 0, b.out)
    check("  the version before is the way back", b.state() == "default=b next=b trial=0 failed=0 other=v1" and b.ctl("spare") == 0 and not b.log and
          b.power_on()[1] == 2 and b.power_on()[1] == 1 and b.ctl("good") == 0 and b.power_on()[1] == 2 and b.ctl("good") == 0, b.out)
    fresh()
    b.ctl("spare")
    b.power_on()
    check("update while the copy runs: goes over the first one", b.power_on()[3] == "b" and b.ctl("good") == 0 and b.ctl("write a /tmp/img", img=v2) == 0 and
          b.ctl("try a") == 0 and slot("one", "b") == v1 and b.power_on()[:4] == ("OURS", 2, True, "a") and b.ctl("good") == 0 and
          b.state() == "default=a next=a trial=0 failed=0 other=v1", b.out)
    results = []
    for copy in (False, True):
        fresh()
        if copy:
            b.ctl("spare")
        r = [b.ctl("write b /tmp/img", img=bad3), b.ctl("try b"), b.power_on()[1:4], b.power_on()[1:4], b.ctl("good"), b.state()]
        r += [b.ctl("spare"), list(b.log), slot("one", "b", len(bad3)) == bad3, flags("one"), flags("two"), b.state(), b.power_on()[1:4], b.ctl("good"), b.state()]
        results.append(r)
    check("an update that does not work: the same way back with and without a copy", results[0] == results[1] and results[0][3] == (1, True, "a") and results[0][5].endswith("failed=1 other=v3"), results)
    check("  its image is not overwritten", results[1][6:9] == [0, [], True], results[1])

    # Slots that are not empty
    fresh()
    b.ctl("write b /tmp/img", img=v2), b.ctl("try b"), b.power_on(), b.ctl("good")
    before = area("one"), area("two")
    check("both slots filled: nothing is written", b.ctl("spare") == 0 and not b.log and (area("one"), area("two")) == before and not os.path.exists(note), b.out)
    fresh()
    b.ctl("write b /tmp/img", img=v2)
    before = area("one"), area("two")
    check("a complete version that was never started: left alone", b.ctl("spare") == 0 and not b.log and (area("one"), area("two")) == before and not os.path.exists(note), b.out)
    for what, off, data in (("a wrong bit in the middle", 9000, b"\xff\xff\xff"), ("no header, but the kernel behind it", 0, bytes(64)), ("only its beginning, as after a power cut", 4096, bytes(len(v2) - 4096))):
        fresh()
        b.ctl("write b /tmp/img", img=v2)
        for n in ("one", "two"):
            FileDisk(b.loops[n]).write(A + at["SLOT_b"], v2[:off] + data + v2[off + len(data):])
        before = area("one"), area("two")
        check("damaged version (%s): left alone, with a message" % what, b.ctl("spare") == 0 and not b.log and (area("one"), area("two")) == before and
              os.path.exists(note) and "damaged" in b.out, b.out)
        check("  the next update replaces it, the message goes", b.ctl("write b /tmp/img", img=v2) == 0 and b.ctl("try b") == 0 and not os.path.exists(note) and b.power_on()[1] == 2 and b.ctl("good") == 0, b.out)
    fresh()
    for n in ("one", "two"):
        FileDisk(b.loops[n]).write(A + at["INFO_b"], b"confirmed=1\nfails=0\n".ljust(512, b"\0"))
    check("no trace of a version but the note that one has worked: left alone, with a message", b.ctl("spare") == 0 and not b.log and os.path.exists(note), b.out)

    # Disks
    for ours, theirs in (("one", "two"), ("two", "one")):
        fresh()
        b.foreign = {theirs}
        b.judge()
        before = area(theirs)
        check("a disk of another NAS (%s) gets no copy" % theirs, b.ctl("spare") == 0 and flags(ours) == ("FN1+", "FN2+") and area(theirs) == before, b.out)
        fresh()
        b.readonly(theirs)
        check("disk %s takes no writes: the other one gets its copy" % theirs, b.ctl("spare") == 0 and flags(ours) == ("FN1+", "FN2+") and slot(ours, "b") == v1 and flags(theirs)[1] == "", b.out)
        b.readonly(theirs, False)
        check("  and later it gets one as well", b.power_on()[1] == 1 and b.ctl("good") == 0 and b.ctl("spare") == 0 and flags(theirs) == ("FN1+", "FN2+") and slot(theirs, "b") == v1, b.out)
    fresh(names=("one",))
    check("one disk only", b.ctl("spare") == 0 and flags("one") == ("FN1+", "FN2+") and slot("one", "b") == v1, b.out)
    b.bay(1, "two")
    b.wipe("two")
    check("  a new disk gets both", b.ctl("disk sda") == 0 and flags("two") == ("FN1+", "FN2+") and slot("two", "b") == v1 == slot("two", "a"), b.out)
    # The plug is pulled while a new disk gets its copy of the system. It is in the mirror then, and must be able to start the NAS alone later
    part = R + "/sys/block/md0/slaves/sda2"
    n, bad, k = 0, [], 0
    while True:
        k += 1
        hit = False
        for mode in ("none", "half", "late", "all"):
            fresh(names=("one",))
            b.ctl("spare")
            b.bay(1, "two")
            b.wipe("two")
            b.ctl("disk sda", cut=(k, mode))
            hit = b.cut
            if not hit:
                break
            n += 1
            put(part, "")
            ok = b.power_on() == ("OURS", 1, True, "a", 0) and b.ctl("good") == 0 and b.ctl("spare") == 0
            ok = ok and flags("one") == flags("two") == ("FN1+", "FN2+") and all(slot(x, s) == v1 for x in ("one", "two") for s in "ab")
            b.bay(0, None)
            alone = b.power_on()
            if not ok or alone != ("OURS", 1, True, "a", 1):
                bad.append((k, mode, alone, flags("one"), flags("two"), b.out))
        if not hit:
            break
    check("%d power cuts while a new disk gets the system: the next start gives it everything, and it can start the NAS alone" % n, n >= 20 and not bad, bad[:3])
    os.unlink(part)
    fresh(names=("one",))
    b.ctl("spare")
    b.bay(1, "two")
    b.wipe("two")
    before = area("two")
    check("a disk without a copy that is not in use here gets nothing", b.ctl("good") == 0 and b.ctl("spare") == 0 and area("two") == before, b.out)
    for k, what in ((1, "body"), (2, "body on the second disk"), (3, "first sector"), (4, "first sector on the second disk")):
        fresh()
        b.ctl("spare", rot=k)
        wrong = [n for n in ("one", "two") if slot(n, "b") != v1]
        check("a disk stores a wrong bit (%s): that copy is not used" % what, len(wrong) == 1 and flags(wrong[0]) == ("FN1+", "") and sound() and "differently" in b.out and
              [b.power_on()[1] for _ in range(2)] == [1, 1], (wrong, b.log, b.out))
    fresh()
    b.ctl("spare", rot=6)
    check("a disk stores a wrong marker: said, and the copy on the other disk starts", "did not stick" in b.out and "as the second choice" in b.out and
          slot("one", "b") == slot("two", "b") == v1 and [b.power_on()[:4] for _ in range(2)] == [("OURS", 1, True, s) for s in "ab"], b.out)
    check("  and the next good repairs it", b.ctl("good") == 0 and b.power_on()[3] == "a" and b.ctl("good") == 0 and b.ctl("spare") == 0 and
          flags("one") == flags("two") == ("FN1+", "FN2+"), b.out)
    fresh()
    for n in ("one", "two"):
        FileDisk(b.loops[n]).write(A + at["SLOT_a"] + 20, b"?" * 512)
    before = area("one"), area("two")
    check("the running version has become damaged on the disk: it is not copied", b.ctl("spare") == 1 and not b.log and (area("one"), area("two")) == before, b.out)

    # A power cut at every write
    n, bad, k = 0, [], 0
    while True:
        k += 1
        hit = False
        for mode in ("none", "half", "late", "all"):
            fresh()
            first = slot("one", "a"), slot("two", "a"), without_b("one"), without_b("two")
            b.ctl("spare", cut=(k, mode))
            hit = b.cut
            if not hit:
                break
            n += 1
            ok = sound() and (slot("one", "a"), slot("two", "a"), without_b("one"), without_b("two")) == first
            starts = [b.power_on()[:4], b.power_on()[:4]]                   # and the plug is pulled during the next start as well
            ok = ok and starts[0] == ("OURS", 1, True, "a") and starts[1] in (("OURS", 1, True, "b"), ("OURS", 1, True, "a"))
            ok = ok and b.ctl("good") == 0 and (b.power_on()[3], b.ctl("good")) == ("a", 0)
            ok = ok and b.ctl("spare") == 0 and flags("one") == flags("two") == ("FN1+", "FN2+") and slot("one", "b") == slot("two", "b") == v1 and slot("one", "a") == slot("two", "a") == v1
            if not ok:
                bad.append((k, mode, starts, flags("one"), flags("two"), b.out))
        if not hit:
            break
    check("%d power cuts while copying: the first slot stays as it is, the second one is empty or complete, and the next time it is finished" % n, n >= 20 and not bad, bad[:3])

    # In the background, with a version of 4 pieces
    big, big2 = image(1, extra=3 << 20), image(2, extra=3 << 20)
    slow = {"SPARE_WAIT": "1", "SPARE_PAUSE": "2"}

    def until(what, seconds=60):
        end = time.time() + seconds
        while time.time() < end and not what():
            time.sleep(0.2)
        return what()

    def copying():
        try:
            pid = int(open(R + "/run/feather/boot-ctl.lock").read() or 0)
            return pid if pid and os.path.exists("/proc/%d" % pid) else 0
        except (OSError, ValueError):
            return 0

    def same(name, s, img):
        return slot(name, s, len(img)) == img
    times = []
    for env in (NO_SPARE, dict(slow, SPARE_PAUSE="0"), slow):
        fresh(big)
        b.power_on()
        t0 = time.time()
        rc = b.ctl("good", env=env)
        times.append(round(time.time() - t0, 1))
        check("good%s: confirmed at once" % (" with a copy to make" if env is not NO_SPARE else ""), rc == 0 and flags("one")[0] == flags("two")[0] == "FN1+" and flags("one")[1] == "" and
              os.path.exists(R + "/run/feather/confirmed"), b.out)
        if env is not NO_SPARE:
            check("  the copy comes by itself", until(lambda: flags("one") == flags("two") == ("FN1+", "FN2+")) and same("one", "b", big) and same("two", "b", big), b.out)
            until(lambda: not copying())
    check("  and does not make it slower (%s s without, %s and %s s with)" % tuple(times), max(times[1:]) < times[0] + 3, times)
    fresh(big)
    b.power_on(), b.ctl("good", env=slow)
    check("the copy runs with the lowest priority", until(copying) and until(lambda: open("/proc/%d/stat" % copying()).read().rsplit(")", 1)[1].split()[16] == "19", 5))
    t0 = time.time()
    check("an update in the middle of it: stops it and gets its slot", b.ctl("write b /tmp/img", img=big2) == 0 and not copying() and b.ctl("try b") == 0 and
          same("one", "b", big2) and same("two", "b", big2) and same("one", "a", big) and b.state() == "default=a next=b trial=0 failed=0 other=v2", b.out)
    took = time.time() - t0
    time.sleep(6)
    check("  and nothing writes into it later (%.0f s)" % took, same("one", "b", big2) and same("two", "b", big2) and flags("one") == flags("two") == ("FN2+", "FN1+") and
          b.power_on()[1] == 2 and b.ctl("good") == 0 and b.state().endswith("other=v1"), b.out)
    # As in the first setup: the start was confirmed a minute ago, and now the disks are set up
    def ways():
        """what waits or copies: numbers of the processes in this box"""
        out = []
        for p in filter(str.isdigit, os.listdir("/proc")):
            try:
                if os.readlink("/proc/%s/root" % p) == os.path.realpath(R) and b"boot-ctl spare" in open("/proc/%s/cmdline" % p, "rb").read().replace(b"\0", b" "):
                    out.append(int(p))
            except OSError:
                pass
        return out

    def whole():
        return flags("one") == flags("two") == ("FN1+", "FN2+") and same("one", "b", big) and same("two", "b", big) and same("one", "a", big) and same("two", "a", big)
    fresh(big)
    b.power_on(), b.ctl("good", env=slow)
    until(copying), time.sleep(3)
    check("boot-ctl disk in the middle of a copy: stops it, and nobody would start the half of it", b.ctl("disk sda", env=slow) == 0 and not copying() and
          flags("one") == flags("two") == ("FN1+", "") and not any(slot(n, "b").startswith(big[:4]) for n in ("one", "two")), b.out)
    check("  the copy begins again by itself, and is complete", until(whole, 90), (flags("one"), flags("two")))
    until(lambda: not ways())
    # Somebody else writes for longer than "boot-ctl disk" waits. It comes back by itself, but only to the same disk
    for other in (False, True):
        fresh(big)
        b.power_on(), b.ctl("good")
        b.wipe("three")
        b.bay(1, "three")
        holds = subprocess.Popen(["flock", R + "/run/feather/boot-ctl.lock", "sleep", "5"])
        time.sleep(0.3)
        rc = b.ctl("disk sda", env={"DISK_LOCK": "1", "DISK_WAIT": "2"})
        if other:
            b.wipe("two")
            b.bay(1, "two")
        now = b.bays[1]
        theirs = area(now)
        said = rc == 0 and "gets its copy of the system later" in b.out
        holds.wait()
        if other:
            time.sleep(8)
            check("  but not to another disk with its name", said and area(now) == theirs, b.out)
        else:
            check("boot-ctl disk does not get the lock: it comes back by itself", said and until(lambda: flags("three") == flags("one") and same("three", "a", big), 40), (b.out, flags("three")))
            time.sleep(2)
    # Somebody pulls the second disk while the first one is filled, and puts in one with files. It gets the same name here
    for late in (False, True):
        fresh(big)
        b.wipe("three")
        b.power_on(), b.ctl("good", env=slow)
        until(lambda: copying() and (not late or slot("two", "b", 4 << 20)[1 << 20:] == (big + bytes(4 << 20))[1 << 20:4 << 20]))
        theirs = area("three")
        b.foreign = {"three"}
        b.bay(1, "three")
        ended = until(lambda: not ways(), 120)
        check("a disk is exchanged while %s one is filled: the other disk gets nothing" % ("the second" if late else "the first"), area("three") == theirs and flags("one") == ("FN1+", "FN2+") and
              same("one", "b", big), (area("three") == theirs, flags("one"), "ended" if ended else ways(), same("one", "b", big)))
        b.foreign = set()
    fresh(big)
    b.power_on(), b.ctl("good", env=dict(slow, SPARE_PAUSE="25"))
    until(copying), time.sleep(3)
    t0 = time.time()
    check("whoever stops a copy waits for one piece, not for a whole disk", b.ctl("disk sda") == 0 and time.time() - t0 < 12 and not ways(), "%.0f s, %s, %s" % (time.time() - t0, ways(), b.out))
    fresh(big)
    b.power_on(), b.ctl("good", env=dict(slow, SPARE_PAUSE="0", SPARE_WAIT="3"))
    check("an update while a copy waits for its time", b.ctl("write b /tmp/img", img=big2) == 0 and len(ways()) <= 1, (b.out, ways()))
    check("  the copy finds another version and leaves it alone", until(lambda: not ways()) and same("one", "b", big2) and same("two", "b", big2) and flags("one") == flags("two") == ("FN1+", "") and
          b.ctl("try b") == 0 and b.power_on()[1] == 2 and not os.path.exists(note), (b.out, flags("one"), flags("two")))
    until(lambda: not ways())
    fresh(big)
    b.power_on(), b.ctl("good")
    holds = subprocess.Popen(["flock", R + "/run/feather/boot-ctl.lock", "sleep", "5"])
    time.sleep(0.3)
    t0 = time.time()
    b.ctl("spare", env=dict(slow, SPARE_PAUSE="0"))
    check("a copy that finds the lock taken: waits in the background, nobody waits for it", time.time() - t0 < 3 and flags("one")[1] == "" and holds.poll() is None, b.out)
    check("  and comes when the other one has ended", "comes later" in b.out and until(whole), (flags("one"), flags("two"), b.out))
    holds.wait(), until(lambda: not ways())
    fresh(big)
    b.power_on(), b.ctl("good")
    holds = subprocess.Popen(["flock", R + "/run/feather/boot-ctl.lock", "sleep", "3"])
    time.sleep(0.3)
    b.ctl("spare", env=dict(slow, SPARE_TRY="30"))
    check("  but not for ever", "is not made" in b.out and not ways(), (b.out, ways()))
    holds.wait()
    for d in ("sda", "sdb", "sda"):
        b.ctl("disk " + d, env=dict(slow, SPARE_WAIT="4", SPARE_PAUSE="0"))
    check("three times boot-ctl disk: only one waits", len(ways()) == 1, ways())
    check("  and makes the copy", until(whole))
    until(lambda: not ways())
    fresh(big, confirm=False)
    before = area("one"), area("two")
    check("boot-ctl disk in a trial: no copy is planned", b.ctl("disk sda", env=slow) == 0 and not ways(), (b.out, ways()))
    time.sleep(3)
    check("  and none is made", (flags("one")[1], flags("two")[1]) == ("", "") and [slot(x, "b") for x in ("one", "two")] == [x[at["SLOT_b"] * 512:][:len(v1)] for x in before], b.out)
    for cmd, want in (("rescue", ("QTS",)), ("good", ("OURS", 1, True, "a"))):
        fresh(big)
        b.power_on(), b.ctl("good", env=slow)
        until(copying)
        t0 = time.time()
        check("%s in the middle of it: goes first" % cmd, b.ctl(cmd) == 0 and not copying() and flags("one")[1] == "" and time.time() - t0 < 20 and b.power_on()[:4] == want, b.out)
    b.bay(0, None), b.bay(1, None)


def unreadable_cases(b):
    """One sector of a disk cannot be read any more. The other disk, a new one or one that was away, still has to be able to start the NAS alone"""
    v1, v2, v3, v4 = (image(i) for i in (1, 2, 3, 4))
    part, note, where = R + "/sys/block/md0/slaves/sda2", R + "/run/feather/notes/start", R + "/ctl/unreadable"
    at = {k: int(L[k]) for k in ("SLOT_a", "SLOT_b", "FLAG_a", "FLAG_b", "INFO_a", "INFO_b", "HEAD")}
    get = lambda name, place, n=1: FileDisk(b.loops[name]).read(A + at[place], n)
    flags = lambda name: tuple(get(name, "FLAG_" + s)[:4].strip(b"\0").decode("latin1") for s in "ab")
    named = lambda name: get(name, "HEAD").startswith(L["AREA_MAGIC"].encode())
    holds = lambda name, s, img: get(name, "SLOT_" + s, len(img) // 512) == img

    def sector(bay=None, place="SLOT_a", plus=0):
        """this one cannot be read. Without a name all can: the disk has put another one in its place"""
        if os.path.exists(where):
            os.unlink(where)
        if bay is not None:
            put(where, "/dev/sd%s %d\n" % ("ba"[bay], A + at[place] + plus))

    def alone(bay):
        """this disk is the only one"""
        other = b.bays[1 - bay]
        b.bay(1 - bay, None)
        got = [b.power_on()[:2] for _ in range(2)]
        b.bay(1 - bay, other)
        return got

    def begin(second=True):
        """one: in use, version 1, with a copy. two: new, in the other bay, and in the mirror already"""
        b.foreign = set()
        sector()
        b.bay(0, "one"), b.bay(1, None)
        b.install("one", v1)
        assert b.power_on()[0] == "OURS" and b.ctl("good first") == 0 and (not second or b.ctl("spare") == 0), b.out
        b.bay(1, "two")
        b.wipe("two")
        put(part, "")
        assert b.power_on()[0] == "OURS" and b.ctl("good") == 0, b.out

    for name, place, plus, want in (("behind the image in slot a", "SLOT_a", 20000, ("FN1+", "FN2+")), ("behind the image in slot b", "SLOT_b", 20000, ("FN1+", "FN2+")),
                                    ("in the second choice", "SLOT_b", 9, ("FN1+", "")), ("in the first choice", "SLOT_a", 9, ("", "FN2+")), ("the first one of the first choice", "SLOT_a", 0, ("", "FN2+"))):
        begin()
        sector(0, place, plus)
        ok = b.ctl("disk sda") == 0 and flags("two") == want and not os.path.exists(note)
        check("a new disk, and a sector of the old one cannot be read, %s: it gets what can be read" % name, ok, (flags("two"), b.out))
        check("  and starts the NAS alone", alone(1) == [("OURS", 1)] * 2, flags("two"))

    # Version 1 runs and cannot be read, and version 2 has never been started. So the new disk could get an image, but none that starts
    def no_way():
        begin()
        assert b.ctl("write b /tmp/img", img=v2) == 0, b.out
        sector(0, "SLOT_a", 9)
    no_way()
    check("the only version that starts cannot be read: that is an error, and the page says it", b.ctl("disk sda") == 1 and "cannot start" in b.out and os.path.exists(note) and "does not start" in open(note).read(), b.out)
    check("  the new disk has nothing that looks like a system", flags("two") == ("", "") and not named("two"), flags("two"))
    check("  at the next start the same", b.power_on()[1] == 1 and not os.path.exists(note) and b.ctl("good") == 0 and b.ctl("spare") == 1 and os.path.exists(note) and not named("two"), b.out)
    sector()
    check("  the disk can read it again: the next start puts it right, and nothing is on the page", b.power_on()[1] == 1 and b.ctl("good") == 0 and b.ctl("spare") == 0 and not os.path.exists(note) and
          flags("two")[0] == "FN1+" and named("two"), (flags("two"), b.out))
    check("  and the new disk starts the NAS alone", alone(1) == [("OURS", 1)] * 2, flags("two"))
    no_way()
    b.ctl("disk sda")
    told = os.path.exists(note)
    sector()
    check("the same without a restart: the message goes when a disk has got its copy", told and b.ctl("disk sda") == 0 and not os.path.exists(note), b.out)
    no_way()
    b.ctl("disk sda")
    sector()
    check("  or when the next look finds nothing wrong", os.path.exists(note) and b.ctl("spare") == 0 and not os.path.exists(note) and flags("two")[0] == "FN1+", b.out)
    no_way()
    before = get("two", "HEAD", N)
    check("  a dry run says it and writes nothing, also not to the page", b.ctl("-n disk sda") == 1 and not os.path.exists(note) and get("two", "HEAD", N) == before and not b.log, b.out)

    # The system is in the flash memory and starts without disks. So the disk is in use as a place for settings, and "follow" brings the rest
    no_way()
    mtd, head, line = R + "/proc/mtd", R + "/dev/mtd7", open(R + "/proc/cmdline").read()
    put(mtd, 'dev:    size   erasesize  name\nmtd7: 00010000 00010000 "head"\n'), put(head, L["FLASH_MAGIC"] + "\n")
    put(R + "/proc/cmdline", re.sub(r"feather.slot=\w ?", "", line))
    check("the same, but the system is in the flash memory: no error, and the disk has room for the settings", b.ctl("disk sda") == 0 and not os.path.exists(note) and named("two") and flags("two") == ("", ""), b.out)
    check("  then it gets this version from there", b.ctl("follow /tmp/img", img=v1) == 0 and "FN1+" in flags("two"), (flags("two"), b.out))
    os.unlink(mtd), os.unlink(head), put(R + "/proc/cmdline", line)

    # A power cut at each write, while the first choice cannot be read
    def again(saved):
        """the same disks in the same bays, as the system has found them at its start"""
        shutil.rmtree(R + "/run")
        b.restore(saved)
        b.judge()
    begin()
    sector(0, "SLOT_a", 9)
    saved = b.save()
    n, bad, k = 0, [], 0
    while True:
        k += 1
        for mode in ("none", "half", "late", "all"):
            again(saved)
            b.ctl("disk sda", cut=(k, mode))
            hit = b.cut
            if not hit:
                break
            n += 1
            broken = [s for s, f in zip("ab", flags("two")) if f in ("FN1+", "FN2+") and not holds("two", s, v1)]
            ok = b.power_on()[:2] == ("OURS", 1) and b.ctl("good") == 0 and b.ctl("spare") == 0 and not os.path.exists(note) and not broken
            if not ok or alone(1) != [("OURS", 1)] * 2:
                bad.append((k, mode, flags("two"), broken, b.out))
        if not hit:
            break
    check("%d power cuts while a new disk gets what can be read: the next start gives it the rest, and it starts the NAS alone" % n, n >= 20 and not bad, bad[:3])

    # A disk was away during two updates. It has versions 1 and 2, the other one has 3 and 4. Each of them in each bay
    def away(bay, cannot, plus=9, confirmed=True, good=True):
        b.foreign = set()
        sector()
        for i, name in ((bay, "one"), (1 - bay, "two")):
            b.bay(i, name)
            b.install(name, v1)
        assert b.power_on()[0] == "OURS" and b.ctl("good first") == 0, b.out
        for img, s in ((v2, "b"), (v3, "a"), (v4, "b")):
            assert b.ctl("write %s /tmp/img" % s, img=img) == 0 and b.ctl("try " + s) == 0 and b.power_on()[3] == s and b.ctl("good") == 0, b.out
            if img is v2:
                b.bay(1 - bay, None)
        if not confirmed:
            FileDisk(b.loops["two"]).write(A + at["INFO_a"], b"confirmed=0\nfails=1\n".ljust(512, b"\0"))
        # It comes back while the NAS runs, or U-Boot could take its older version
        b.bay(1 - bay, "two")
        sector(bay, cannot, plus)
        return good and b.ctl("good"), b.out
    for bay in (0, 1):
        name = "a disk was away, now in bay %d. " % (2 - bay)
        rc, out = away(bay, "SLOT_a")
        check(name + "The version before cannot be read from the other one: it gets the new version, and its own older one stays the way back",
              rc == 0 and holds("two", "a", v1) and holds("two", "b", v4) and flags("two") == ("FN2+", "FN1+"), (flags("two"), out))
        check("  the disk that runs is as before", flags("one") == ("FN2+", "FN1+"), flags("one"))
        check("  alone it starts both, in turn", alone(1 - bay) == [("OURS", 4), ("OURS", 1)], out)
        rc, out = away(bay, "SLOT_a", confirmed=False)
        check("  if its own was never well, it is not used", rc == 0 and flags("two") == ("", "FN1+") and alone(1 - bay) == [("OURS", 4)] * 2, (flags("two"), out))
        rc, out = away(bay, "SLOT_b")
        check(name + "The running version cannot be read: it keeps both of its own, and says so", rc == 0 and "cannot be read back" in out and holds("two", "a", v1) and holds("two", "b", v2) and
              flags("two") == ("FN2+", "FN1+") and flags("one") == ("FN2+", "FN1+"), (flags("two"), out))
        check("  alone it starts both, in turn", alone(1 - bay) == [("OURS", 2), ("OURS", 1)], out)
        rc, out = away(bay, "SLOT_b", 20000)
        check(name + "A sector behind the running version cannot be read: it gets both", rc == 0 and holds("two", "a", v3) and holds("two", "b", v4) and flags("two") == ("FN2+", "FN1+"), (flags("two"), out))
        away(bay, "SLOT_a", good=False)
        saved = b.save()
        bad, n = [], 0
        for k in range(1, 30):
            for mode in ("none", "half", "late", "all"):
                again(saved)
                b.ctl("good", cut=(k, mode))
                hit = b.cut
                if not hit:
                    break
                n += 1
                if any(f[-1:] == "+" and not any(holds(x, s, v) for v in (v1, v2, v3, v4)) for x in ("one", "two") for s, f in zip("ab", flags(x))) or not holds("two", "a", v1):
                    bad.append((k, mode, flags("one"), flags("two")))
                got = b.power_on()[1]
                if got == 2:                                                    # nothing was written yet, and U-Boot has asked the disk that was away first. See "ahead"
                    b.ctl("good")
                    got = b.power_on()[1]
                if got != 4 or b.ctl("good") or flags("two") != ("FN2+", "FN1+") or alone(1 - bay) != [("OURS", 4), ("OURS", 1)]:
                    bad.append((k, mode, "then", flags("one"), flags("two"), b.out))
            if not hit:
                break
        check("  %d power cuts in that" % n, n >= 15 and not bad, bad[:3])
    sector()
    os.unlink(part)
    b.bay(0, None), b.bay(1, None)


class Saved:
    """A NAS in use with the flash memory of before on disk "one". "two" is new and in the mirror already, as sda"""
    lba, head = A + int(L["SAVED"]), A + int(L["SAVED_HEAD"])
    MTD = (("U-Boot", 0, 0x80000), ("U-Boot Config", 0x80000, 0x40000), ("NAS Config", 0xC0000, 0x140000))

    def __init__(self, b):
        self.b, self.two, v1 = b, FileDisk(b.loops["two"]), image(1)
        self.chip, self.other = (flash_model.unit(flash_model.stage1(), a, q) for a, q in ((flash_model.HERE, 1), (flash_model.THERE, 2)))
        put(R + "/proc/mtd", "dev:    size   erasesize  name\n" + "".join('mtd%d: %08x 00040000 "%s"\n' % (i, size, name) for i, (name, _, size) in enumerate(self.MTD)))
        for i, (_, at, size) in enumerate(self.MTD):
            put(R + "/dev/mtd%d" % i, self.chip[at:at + size], "wb")
        b.foreign = set()
        b.bay(0, "one"), b.bay(1, None)
        b.install("one", v1)
        assert b.power_on()[0] == "OURS" and b.ctl("good first") == 0 and b.ctl("spare") == 0, b.out
        self.save(FileDisk(b.loops["one"]), self.chip)
        b.bay(1, "two")
        b.wipe("two")
        put(R + "/sys/block/md0/slaves/sda2", "")
        assert b.power_on()[0] == "OURS" and b.ctl("good") == 0, b.out
        self.state = b.save()

    def first(self, chip):
        return (L["SAVED_MAGIC"] + "\nsha256=" + hashlib.sha256(chip).hexdigest() + "\n").encode().ljust(512, b"\0")

    def save(self, disk, chip):
        disk.write(self.lba, chip), disk.write(self.head, self.first(chip))

    def again(self, chip=None):
        """as at the beginning. chip: what is saved on the new disk"""
        shutil.rmtree(R + "/run")
        self.b.restore(self.state)
        self.b.judge()
        self.save(self.two, chip or bytes(len(self.chip)))
        if not chip:
            self.two.write(self.head, random.Random(3).randbytes(512))

    def there(self):
        """what the new disk says that it has: "" or "ours", "other", "broken" """
        first, chip = self.two.read(self.head, 1), self.two.read(self.lba, len(self.chip) // 512)
        if not first.startswith(L["SAVED_MAGIC"].encode()):
            return ""
        return {self.first(self.chip) + self.chip: "ours", self.first(self.other) + self.other: "other"}.get(first + chip, "broken")

    def close(self):
        for f in ["/proc/mtd", "/sys/block/md0/slaves/sda2"] + ["/dev/mtd%d" % i for i in range(len(self.MTD))]:
            os.unlink(R + f)
        self.b.bay(0, None), self.b.bay(1, None)


def saved_cases(b):
    """The flash memory of before goes onto a disk with the one of another NAS. A power cut at each write"""
    s = Saved(b)
    b.ctl("disk sda")
    s.state = b.save()                                                          # only what has an area of ours counts as a disk here
    s.again(s.other)
    check("the one of another NAS is on the other disk", b.ctl("saved list") == 0 and b.out == "sdb own\nsda other\n", b.out)
    check("  a dry run writes nothing", b.ctl("-n saved put /tmp/img", img=s.chip) == 0 and not b.log and s.there() == "other", b.out)
    check("  then both have ours, and only that disk was written", b.ctl("saved put /tmp/img", img=s.chip) == 0 and s.there() == "ours" and {x.split()[1] for x in b.log} == {"/dev/sda"}, b.out)
    n, bad, seen, writes = 0, [], set(), len(b.log)
    for k in range(1, writes + 1):
        for mode in ("none", "half", "late", "all"):
            s.again(s.other)
            b.ctl("saved put /tmp/img", cut=(k, mode), img=s.chip)
            n += b.cut
            got = s.there()
            seen.add(got)
            shutil.rmtree(R + "/run")
            b.restore(s.state)
            b.judge()
            if got == "broken" or b.ctl("saved put /tmp/img", img=s.chip) or s.there() != "ours":
                bad.append((k, mode, got, b.out))
    check("%d power cuts in that: the one of the other NAS, none or ours, but never a broken one, and the same once more gives ours" % n, n == writes * 4 and seen == {"other", "", "ours"} and not bad, (writes, seen, bad[:3]))
    s.close()


def saved_along(b):
    """A new disk also gets the flash memory of before. A power cut at each write"""
    s = Saved(b)
    for there, name in ((None, "a new disk gets the saved flash memory"), (s.other, "  also over the one of another NAS")):
        s.again(there)
        check(name, b.ctl("disk sda") == 0 and s.there() == "ours", b.out)
    n, bad, seen, writes = 0, [], set(), len(b.log)
    for k in range(1, writes + 1):
        for mode in ("none", "half", "late", "all"):
            s.again()
            b.ctl("disk sda", cut=(k, mode))
            n += b.cut
            got, named = s.there(), s.two.read(A, 1).startswith(L["AREA_MAGIC"].encode())
            seen.add((named, got))
            # With the name and without the saved one nobody would bring it any more
            if got == "broken" or named and not got or b.power_on()[:2] != ("OURS", 1) or b.ctl("good") or b.ctl("spare") or s.there() != "ours":
                bad.append((k, mode, got, named, b.out))
    check("%d power cuts while a new disk gets its copy: the saved flash memory there is complete or not there, and after the next start it is complete" % n,
          n == writes * 4 and seen == {(False, ""), (False, "ours"), (True, "ours")} and not bad, (writes, seen, bad[:3]))
    s.close()


def silent_cases(b):
    """A disk that is there but answers no read. The start of the system lists it. It must not hold up anything."""
    v1, v2 = image(1), image(2)
    b.foreign = set()

    def area(name):
        return FileDisk(b.loops[name]).read(A, N)

    def flags(name):
        return tuple(FileDisk(b.loops[name]).read(A + int(L["FLAG_" + s]), 1)[:4].strip(b"\0") for s in "ab")

    def holds(name, s, img):
        return FileDisk(b.loops[name]).read(A + int(L["SLOT_" + s]), len(img) // 512) == img

    def quick(cmd, **k):
        t0 = time.time()
        try:
            rc = b.ctl(cmd, **k)
        except subprocess.TimeoutExpired:
            rc, b.out = "never ended", ""
        return rc if time.time() - t0 < 30 else "%s, after %.0f s" % (rc, time.time() - t0)
    for bad, good in (("one", "two"), ("two", "one")):
        for n, name in enumerate(("one", "two")):
            b.silent = None
            b.bay(n, name)
            b.readonly(name, False)
            b.install(name, v1)
        dev = "sd" + "ba"[b.bays.index(bad)]
        assert b.power_on()[1] == 1 and b.ctl("good first") == 0, b.out
        r = b.power_on()
        b.silent = bad                                                  # after U-Boot; this system comes from the disk on the left
        b.judge()
        put(R + "/run/feather/foreign", "".join(x for x in open(R + "/run/feather/foreign").readlines() if not x.startswith(dev)))      # nobody could look at it
        before = area(bad)
        check("silent disk %s (started from %s): state" % (dev, "it" if r[4] == b.bays.index(bad) else "the other one"),
              quick("state") == 0 and b.out.endswith("default=a next=a trial=0 failed=0 other=\n"), b.out)
        check("  neither writes nor flushes anything", not b.log and not b.flush, (b.log, b.flush))
        check("  bays still lists it", quick("bays") == 0 and b.out == "0 sdb\n1 sda\n", b.out)
        os.rename(R + "/run/feather/silent", R + "/run/feather/x")
        check("  also before it is in the list, without a look at any disk", quick("bays") == 0 and b.out == "0 sdb\n1 sda\n" and not b.flush, b.out)
        os.rename(R + "/run/feather/x", R + "/run/feather/silent")
        check("  good confirms the start on the other disk", quick("good") == 0 and flags(good) == (b"FN1+", b"") and "does not answer" in b.out, b.out)
        check("  the other disk gets its copy", quick("spare") == 0 and flags(good) == (b"FN1+", b"FN2+") and holds(good, "b", v1), b.out)
        check("  and an update", quick("write b /tmp/img", img=v2) == 0 and holds(good, "b", v2) and quick("try b") == 0 and flags(good) == (b"FN2+", b"FN1+"), b.out)
        check("  it gets nothing itself, and this is said", quick("disk " + dev) == 1 and "does not answer" in b.out, b.out)
        check("  nothing was written to it", area(bad) == before)
        # It is put in again, answers, and has a new number. The old line in the list does not count any more
        line = open(R + "/run/feather/silent").read()
        b.silent = None
        b.bay(b.bays.index(bad), bad)
        put(R + "/run/feather/silent", line)
        check("  put in again: it is used again", b.ctl("try b") == 1 and "slot b has no complete image" in b.out, b.out)
        check("  the update starts, and it gets everything that it has missed", b.power_on()[1] == 2 and b.ctl("good") == 0 and holds(bad, "b", v2) and
              flags(bad) == flags(good) == (b"FN2+", b"FN1+"), (flags(bad), flags(good), b.out))
        b.silent = bad
        b.judge()
        before = area(bad)
        check("  rescue", quick("rescue") == 0 and flags(good) == (b"FN2-", b"FN1-") and area(bad) == before, b.out)
        b.silent = None
    b.power_on()
    b.judge()
    for f in (R + "/ctl/rebooted", R + "/run/feather/confirmed"):
        os.path.exists(f) and os.unlink(f)
    put(R + "/run/feather/silent", "".join("sd%s %s\n" % (x, open(R + "/sys/block/sd%s/diskseq" % x).read().strip()) for x in "ab"))
    check("both disks silent: a trial that restarts, as without disks", quick("state") == 0 and b.out.endswith("trial=1 failed=0\n") and
          quick("good", env={"FIRST_WAIT": "1"}) == 1 and "cannot be found" in b.out, b.out)
    time.sleep(3)
    check("  it does", os.path.exists(R + "/ctl/rebooted"))
    os.path.exists(R + "/ctl/rebooted") and os.unlink(R + "/ctl/rebooted")
    b.bay(0, None), b.bay(1, None)


def cuts(b, copy=False):
    """copy: before the update, the second slot holds a copy of the running version"""
    """Pull the plug at every single write of an update and of its confirmation."""
    n, bad = 0, []

    def prepare():
        for i, name in enumerate(("one", "two")):
            b.bay(i, name)
            b.install(name, image(1))
        b.power_on(), b.ctl("good first")
        if copy:
            return b.ctl("spare")                                                                 # 1 runs, 1 is the way back
        b.ctl("write b /tmp/img", img=image(2)), b.ctl("try b"), b.power_on(), b.ctl("good")      # 2 runs, 1 is the way back
    now, o = (1, "b") if copy else (2, "a")
    steps = [("write %s /tmp/img" % o, image(5)), ("try " + o, None), ("BOOT", None), ("good", None)]
    for at in range(len(steps)):
        k = 0
        prepare()
        for cmd, img in steps[:at]:
            b.power_on() if cmd == "BOOT" else b.ctl(cmd, img=img)
        saved = b.save()
        while True:
            k += 1
            hit = False
            for mode in ("none", "half", "late", "all"):
                b.restore(saved)
                cmd, img = steps[at]
                if cmd == "BOOT":
                    hit = mode in ("none", "all") and b.power_on(cut=("before" if mode == "none" else "after", k))[0] == "POWERCUT"
                else:
                    b.ctl(cmd, cut=(k, mode), img=img)
                    hit = b.cut
                if not hit and mode in ("none", "all"):
                    break
                n += hit
                seen = []
                for _ in range(4):
                    r = b.power_on()
                    seen.append(r[1] if r[0] == "OURS" else r[0])
                    if r[0] == "OURS" and b.confirm():
                        bad.append((cmd, k, mode, "good failed", b.out))
                if seen[0] not in (now, 5) and not (seen[0] == 1 and cmd.startswith("write")) or seen[-1] not in (now, 5) or seen[-1] != seen[-2]:
                    bad.append((cmd, k, mode, seen))
            if not hit:
                break
    check("%d power cuts during an update%s: always starts a working version, at most one detour" % (n, " over a copy" if copy else ""), n > 20 and not bad, bad[:4])


def away_cuts(b):
    """A disk that was away during an update gets the new version when the next start is confirmed. The plug is pulled in the middle of that,
    also right after the first sector, by which "good" knows a copy"""
    v2 = image(2)
    at = {s: int(L["SLOT_" + s]) for s in "ab"}
    slot = lambda name, s: FileDisk(b.loops[name]).read(A + at[s], len(v2) // 512)
    armed = lambda name: {s for s in "ab" if FileDisk(b.loops[name]).read(A + int(L["FLAG_" + s]), 1)[:4].strip(b"\0")[-1:] == b"+"}
    b.foreign = set()
    for i, name in enumerate(("one", "two")):
        b.bay(i, name)
        b.install(name, image(4))
    b.power_on(), b.ctl("good first")
    b.ctl("write b /tmp/img", img=image(1)), b.ctl("try b"), b.power_on(), b.ctl("good")
    b.bay(1, None)
    b.power_on(), b.ctl("good")
    b.ctl("write a /tmp/img", img=v2), b.ctl("try a"), b.power_on(), b.ctl("good")  # into slot a: U-Boot looks there first, on both disks
    b.bay(1, "two")
    r = b.power_on()
    assert r[:2] == ("OURS", 2) and slot("two", "a") != v2, (r, b.out)
    saved = b.save()
    n, k, bad = 0, 0, []
    while True:
        k += 1
        for mode in ("none", "512", "half", "late", "all"):
            b.restore(saved)
            b.ctl("good", cut=(k, mode))
            hit = b.cut
            if not hit:
                break
            n += 1
            first = [(b.power_on()[1], b.confirm()) for _ in range(2)]  # the first start may have the older version, from the disk that was away
            ok = first[1] == (2, 0) and slot("one", "a") == slot("two", "a") == v2 and "a" in armed("two")
            b.bay(0, None)
            alone = b.power_on()
            if not ok or alone[:2] != ("OURS", 2):
                bad.append((k, mode, first, alone, armed("two"), slot("two", "a") == v2, b.out))
            b.bay(0, "one")
        if not hit:
            break
    check("%d power cuts while a disk that was away gets the new version: the next start gives it all of it, and it can start the NAS alone" % n, n >= 20 and not bad, bad[:3])


def older_comes_back(b):
    """A disk that was away during an update is put back while the NAS is off. U-Boot looks at slot a first, on any disk, so the older version from
    this disk starts. It must not go over the newer one"""
    v1, v2, bad2 = image(1), image(2), image(2, False)
    slot = lambda name, s: FileDisk(b.loops[name]).read(A + int(L["SLOT_" + s]), len(v1) // 512)

    def start(at):
        """The disk "one" is in bay `at` and has version 2 in slot b, "two" was away and has version 1. Returns what starts"""
        b.foreign = set()
        for i, name in ((at, "one"), (1 - at, "two")):
            b.bay(i, name)
            b.install(name, v1)
        b.power_on(), b.ctl("good first")
        b.bay(1 - at, None)
        b.power_on(), b.ctl("good")
        b.ctl("write b /tmp/img", img=v2), b.ctl("try b"), b.power_on(), b.ctl("good")
        b.bay(1 - at, "two")
        return b.power_on()[1]
    for at in (0, 1):
        got = start(at), b.ctl("good"), slot("one", "b") == v2, os.path.exists(R + "/run/feather/notes/older")
        check("an older version comes back with a disk (bay %d): it starts, and the newer one stays" % at, got == (1, 0, True, True), (got, b.out))
        got = b.power_on()[1], b.ctl("good"), slot("one", "b") == slot("two", "b") == v2, os.path.exists(R + "/run/feather/notes/older")
        check("  the next start has the newer one again, and now both disks have it", got == (2, 0, True, False), (got, b.out))
        b.bay(at, None)
        check("  and the disk that was away can start it alone", b.power_on()[1] == 2 and b.ctl("good") == 0, b.out)
    n, k, bad = 0, 0, []
    while True:
        k += 1
        for mode in ("none", "half", "all"):
            start(0)
            b.ctl("good", cut=(k, mode))
            hit = b.cut
            if not hit:
                break
            n += 1
            seen = []
            for _ in range(3):
                seen.append(b.power_on()[1])
                b.ctl("good")
            if seen[-1] != 2 or not slot("one", "b") == slot("two", "b") == v2:
                bad.append((k, mode, seen, b.out))
        if not hit:
            break
    check("  %d power cuts in between: always ends with the newer one on both" % n, n >= 3 and not bad, bad[:3])
    start(0), b.ctl("good")
    FileDisk(b.loops["one"]).write(A + int(L["SLOT_b"]), bad2)  # as if it no longer starts
    got = []
    for _ in range(4):  # it gets two more chances, as somebody may only have pulled the plug
        got += [b.power_on()[1], b.power_on()[1]]
        b.ctl("good")
    check("  the newer one does not start any more: after three times the older one stays", got == [2, 1, 2, 1, 2, 1, 1, 1], (got, b.out))
    # It was away during two updates, so both disks have their first choice in slot b. U-Boot marks both of them as tried, but the newer one was not started
    b.bay(0, "two"), b.bay(1, "one")
    b.install("one", v1), b.install("two", v1)
    b.power_on(), b.ctl("good first"), b.ctl("write b /tmp/img", img=v2), b.ctl("try b"), b.power_on(), b.ctl("good")
    b.bay(0, None)
    v3, v4 = image(3), image(4)
    b.power_on(), b.ctl("good"), b.ctl("write a /tmp/img", img=v3), b.ctl("try a"), b.power_on(), b.ctl("good")
    b.ctl("write b /tmp/img", img=v4), b.ctl("try b"), b.power_on(), b.ctl("good")
    b.bay(0, "two")
    got = b.power_on()[1], b.ctl("good"), FileDisk(b.loops["one"]).read(A + int(L["INFO_b"]), 1).startswith(b"confirmed=1\nfails=0"), b.power_on()[1], b.ctl("good"), slot("two", "b") == v4
    check("a disk that was away during two updates: the newer version is not blamed for this start, and comes next", got == (2, 0, True, 4, 0, True), (got, b.out))
    # Version 2 is on trial. Its way back must not be overwritten, whatever somebody installs now
    b.bay(0, "one"), b.bay(1, "two")
    b.install("one", v1), b.install("two", v1)
    b.power_on(), b.ctl("good first"), b.ctl("write b /tmp/img", img=v2), b.ctl("try b")
    check("an update while the last one is on trial: refused, nothing is written",
          b.power_on()[1] == 2 and b.ctl("write a /tmp/img", img=image(3)) == 1 and not b.log and slot("one", "a") == slot("two", "a") == v1 and b.power_on()[1] == 1, b.out)
    # A new disk gets its boot area later than its place in the mirror: the note about its partner stays, everything else in front of the images goes
    b.bay(1, "two")
    b.install("one", v1), b.power_on(), b.ctl("good first")
    b.wipe("two")
    place, what = FileDisk(b.loops["two"]), b"partner 1:2 3:4 5:6 7 abcdef\nlast 3:4 1".ljust(4096, b"\0")
    place.write(A + 48, b"x" * 512 * 16), place.write(A + int(L["PARTNER"]), what), place.write(A + 80, b"x" * 512 * 40)
    ok = b.ctl("disk sda") == 0 and place.read(A + int(L["PARTNER"]), 8) == what and slot("two", "a") == v1
    rest = place.read(A + 80, int(L["SETTINGS_0"]) - 80)
    check("a new disk gets the system: the note about its partner stays", ok and rest == bytes(len(rest)) and place.read(A + 49, 15) == bytes(15 * 512), b.out)


def flushes(b):
    """At the very end, over everything that boot-ctl was called for"""
    check("boot-ctl never waits for all disks, and flushes each disk that it has written", not b.flush_faults, sorted(b.flush_faults))
    check("  and leaves the memory of the rest of the system alone", open(R + "/proc/sys/vm/drop_caches").read() == "0\n")


def life(b, seed, steps):
    rnd = random.Random(seed)
    for i, name in enumerate(("one", "two")):
        b.bay(i, name)
        b.readonly(name, False)
        b.install(name, image(1))
    works, version, qts, starts, silent, blocked, copies = {1: True}, 1, 0, 0, 0, 0, 0
    trail = []
    kept = asked = False    # a version was confirmed on both disks; somebody has asked for QTS
    ever = False            # has anybody asked at all?

    def cut():
        return (rnd.randint(1, 8), rnd.choice(("none", "half", "all", "late"))) if rnd.random() < 0.15 else None

    def says_qts():
        """A disk that was out, or took no writes, since somebody asked for QTS still says so. It counts once"""
        return ever and any(n and FileDisk(b.loops[n]).read(A + int(L["FLAG_keep"]), 1)[:4] == b"FNK-" for n in b.bays)
    for step in range(steps):
        late = says_qts()
        r = b.power_on(cut=(rnd.choice(("before", "after")), rnd.randint(1, 3)) if rnd.random() < 0.08 else None)
        starts += 1
        trail.append(r)
        if r[0] in ("QTS", "OURS") and not any(n and n not in b.ro for n in b.bays):
            # No disk takes writes, so no marker can be used up: U-Boot must never start our image then
            blocked += 1
            if r[0] == "OURS":
                return check("life %d" % seed, False, ("started from a disk that takes no writes", trail[-12:]))
            if rnd.random() < 0.4:
                n = rnd.choice([d for d in b.bays if d])
                b.readonly(n, False)
                trail.append("%s takes writes again" % n)
            continue
        if r[0] == "POWERCUT":
            continue
        if r[0] == "QTS":
            if kept and not asked and not late:
                return check("life %d" % seed, False, ("QTS, although ours was confirmed and nobody has asked for it", b.bays, b.ro, trail[-16:]))
            asked = False
            qts += 1
            silent += 1
            if all(b.bays) and rnd.random() < 0.5:                                  # QTS copies its md2, either way
                a, c = rnd.sample(b.bays, 2)
                if c not in b.ro:
                    FileDisk(b.loops[c]).write(A, FileDisk(b.loops[a]).read(A, 65536))
                trail.append("copy %s to %s" % (a, c))
        elif r[0] == "OURS":
            if not r[2]:
                silent += 1                                                         # hangs, somebody pulls the plug
            elif rnd.random() < 0.1:
                silent += 1                                                         # plug pulled during the start
            else:
                silent = 0
                rc = b.confirm(cut=cut())
                trail.append("good%s" % (" CUT" if b.cut else ""))
                if b.cut:
                    continue
                if rc and "no disk could be written" in b.out:                       # every disk refuses: nothing can be done
                    for n in list(b.ro):
                        b.readonly(n, False)
                    continue
                if rc:
                    return check("life %d" % seed, False, ("good failed", b.out, trail[-12:]))
                kept, asked = kept or (all(b.bays) and not b.ro), False
                if any(b.bays) and rnd.random() < 0.6:
                    b.ctl("spare", cut=cut())
                    trail.append("spare%s" % (" CUT" if b.cut else ""))
                    copies += "as the second choice" in b.out
                    for n in b.bays:                                                # whatever U-Boot may start next is complete
                        for s in "ab" if n else "":
                            d = FileDisk(b.loops[n])
                            head = d.read(A + int(L["SLOT_" + s]), 1)
                            size = struct.unpack(">I", head[12:16])[0]
                            if d.read(A + int(L["FLAG_" + s]), 1)[3:4] == b"+" and (size > 100000 or
                                    zlib.crc32(d.read(A + int(L["SLOT_" + s]), 256)[64:64 + size]) != struct.unpack(">I", head[24:28])[0]):
                                return check("life %d" % seed, False, ("slot %s of %s is armed but not complete" % (s, n), trail[-12:]))
                    if b.cut:
                        continue
                x = rnd.random()
                if x < 0.35 and any(b.bays):
                    version += 1
                    works[version] = rnd.random() < 0.7
                    o = "ab"[r[3] == "a"]
                    if b.ctl("write %s /tmp/img" % o, cut=cut(), img=image(version, works[version])) == 0 and not b.cut:
                        b.ctl("try " + o, cut=cut())
                    trail.append("update %d %s%s" % (version, works[version], " CUT" if b.cut else ""))
                elif x < 0.40:
                    b.ctl("rescue", cut=cut())
                    trail.append("rescue")
                    asked = ever = True
                elif x < 0.47 and all(b.bays):
                    n = rnd.randint(0, 1)
                    away = b.bays[n]
                    b.bay(n, None)
                    trail.append("pull %d" % n)
                    b.away = (n, away)
                elif x < 0.52:
                    n = rnd.choice([d for d in b.bays if d])
                    b.readonly(n, n not in b.ro)
                    trail.append("%s %s writes" % (n, "refuses" if n in b.ro else "takes"))
                elif x < 0.65 and not all(b.bays):
                    b.bay(*b.away)
                    trail.append("back %d" % b.away[0])
        else:
            return check("life %d" % seed, False, (r, trail[-12:]))
        if silent > 7:
            return check("life %d" % seed, False, ("no working start in 8 tries", b.bays, b.ro, trail[-16:]))
    for n in list(b.ro):
        b.readonly(n, False)
    b.bay(0, "one"), b.bay(1, "two")
    check("life %d: %d starts, %d versions (%d broken), %d copies, %d times QNAP, never stuck%s" % (
        seed, starts, version, sum(not w for w in works.values()), copies, qts, ", %d starts without a writable disk: always QNAP" % blocked if blocked else ""), True)


def lives(b):
    for s in range(1, 5):
        life(b, s, 120)
    for s in range(100, 112):                                                   # the time after an installation: one version and its copy
        life(b, s, 12)


# Without a name all of them, one after the other. They do not need each other, so boot-model.sh runs them at the same time
SECTIONS = {"starts": (scenarios, review_cases, foreign_cases), "spare": (spare_cases, lambda b: cuts(b, copy=True)), "silent": (silent_cases,), "unreadable": (unreadable_cases,), "saved": (saved_cases, saved_along), "cuts": (cuts,), "away": (away_cuts,), "older": (older_comes_back,),
            "lives": (lives,)}


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["sections"]:
        print(" ".join(SECTIONS))
        sys.exit()
    if a and not a[0].isdigit() and a[0] not in SECTIONS:
        sys.exit("sections: " + " ".join(SECTIONS))
    b = Box()
    try:
        if a and a[0].isdigit():
            life(b, int(a[0]), int(a[1]) if len(a) > 1 else 200)
        else:
            for f in [f for name, section in SECTIONS.items() if not a or a[0] == name for f in section]:
                f(b)
        flushes(b)
    finally:
        b.close()
    print("FAILED: %d" % len(failed) if failed else "all passed")
    sys.exit(bool(failed))
