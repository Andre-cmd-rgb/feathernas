#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""boot-ctl (the part inside our own system) together with the NAS's real U-Boot code.

  FEATHER_UBOOT=/path/mtd0.bin ./test_image.py [seed [steps]]        (root, Linux, busybox)

First fixed scenarios, then a random life of a NAS: starts, updates that work and updates that do not,
power cuts at any write, disks that are pulled and come back.
"""
import os
import random
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import mkenv
import mkimage
from mkenv import L

UB = os.environ.get("FEATHER_UBOOT")
if not UB or os.geteuid():
    print("SKIPPED: needs root and FEATHER_UBOOT")
    sys.exit(0)
from uboot_emu import Disk, UBoot, env_block, flash_image, STOCK_ENV

W = os.environ.get("FEATHER_WORK", os.path.expanduser("~/.cache/feathernas/boot-itest"))
R = W + "/root"
A, N = int(L["AREA_LBA"]), int(L["AREA_SECTORS"])
FL = flash_image(mkenv.make(env_block(STOCK_ENV))[0])
BUSYBOX = os.environ.get("FEATHER_BUSYBOX", "/usr/bin/busybox")         # must be a static one (busybox-static)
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


def image(version, works=True):
    body = b"\0" * 0x24 + b"\x18\x28\x6f\x01" + b"VERSION %04d %s " % (version, b"good" if works else b"bad ")
    body += random.Random(version).randbytes(20000 + version * 7 % 600)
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

    def ctl(self, cmd, cut=None, img=None, env=None):
        for f in ("cut", "n", "log"):
            if os.path.exists(R + "/ctl/" + f):
                os.unlink(R + "/ctl/" + f)
        if cut:
            put(R + "/ctl/cut", "%d %s\n" % cut)
        if img:
            put(R + "/tmp/img", img, "wb")
        tool = "rescue-once" if cmd == "rescue-once" else "boot-ctl"
        p = subprocess.run(["/usr/sbin/chroot", R, "/bin/sh", "/usr/lib/feather/" + tool] + ([] if tool == cmd else cmd.split()), capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=120, env=env or {})
        self.out = p.stdout.decode("latin1") + p.stderr.decode("latin1")
        self.log = open(R + "/ctl/log").read().split("\n")[:-1] if os.path.exists(R + "/ctl/log") else []
        self.cut = os.path.exists(R + "/ctl/off")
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
    check("  it gets no copy of our system", b.ctl("disk sda") == 1 and "another NAS" in b.out and content("two") == before, b.out)
    b.foreign = set()
    b.judge()
    check("  after somebody has chosen it, it does", b.ctl("disk sda") == 0 and content("two")[2048 * 512:][:len(v1)] == v1, b.out)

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
    p = subprocess.Popen(["/usr/sbin/chroot", R, "/bin/sh", "/usr/lib/feather/boot-ctl", "good"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={})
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


def cuts(b):
    """Pull the plug at every single write of an update and of its confirmation."""
    n, bad = 0, []

    def prepare():
        for i, name in enumerate(("one", "two")):
            b.bay(i, name)
            b.install(name, image(1))
        b.power_on(), b.ctl("good first")
        b.ctl("write b /tmp/img", img=image(2)), b.ctl("try b"), b.power_on(), b.ctl("good")      # 2 runs, 1 is the way back
    steps = [("write a /tmp/img", image(5)), ("try a", None), ("BOOT", None), ("good", None)]
    for at in range(len(steps)):
        k = 0
        prepare()
        for cmd, img in steps[:at]:
            b.power_on() if cmd == "BOOT" else b.ctl(cmd, img=img)
        saved = b.save()
        while True:
            k += 1
            hit = False
            for mode in ("none", "half", "all"):
                b.restore(saved)
                cmd, img = steps[at]
                if cmd == "BOOT":
                    hit = mode != "half" and b.power_on(cut=("before" if mode == "none" else "after", k))[0] == "POWERCUT"
                else:
                    b.ctl(cmd, cut=(k, mode), img=img)
                    hit = b.cut
                if not hit and mode != "half":
                    break
                n += hit
                seen = []
                for _ in range(4):
                    r = b.power_on()
                    seen.append(r[1] if r[0] == "OURS" else r[0])
                    if r[0] == "OURS" and b.confirm():
                        bad.append((cmd, k, mode, "good failed", b.out))
                if seen[0] not in (2, 5) and not (seen[0] == 1 and cmd == "write a /tmp/img") or seen[-1] not in (2, 5) or seen[-1] != seen[-2]:
                    bad.append((cmd, k, mode, seen))
            if not hit:
                break
    check("%d power cuts during an update: always starts a working version, at most one detour" % n, n > 20 and not bad, bad[:4])


def life(b, seed, steps):
    rnd = random.Random(seed)
    for i, name in enumerate(("one", "two")):
        b.bay(i, name)
        b.readonly(name, False)
        b.install(name, image(1))
    works, version, qts, starts, silent, blocked = {1: True}, 1, 0, 0, 0, 0
    trail = []

    def cut():
        return (rnd.randint(1, 8), rnd.choice(("none", "half", "all"))) if rnd.random() < 0.15 else None
    for step in range(steps):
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
    check("life %d: %d starts, %d versions (%d broken), %d times QNAP, never stuck%s" % (
        seed, starts, version, sum(not w for w in works.values()), qts, ", %d starts without a writable disk: always QNAP" % blocked if blocked else ""), True)


if __name__ == "__main__":
    a = [int(x) for x in sys.argv[1:]]
    b = Box()
    try:
        if a:
            life(b, a[0], a[1] if len(a) > 1 else 200)
        else:
            scenarios(b)
            review_cases(b)
            foreign_cases(b)
            cuts(b)
            for s in range(1, 5):
                life(b, s, 120)
    finally:
        b.close()
    print("FAILED: %d" % len(failed) if failed else "all passed")
    sys.exit(bool(failed))
