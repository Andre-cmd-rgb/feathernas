#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The QTS-side scripts, run by QTS's own shell and BusyBox 1.01 against fake disks and flash.

  FEATHER_QTS_ROOT=/dir FEATHER_UBOOT=/path/mtd0.bin ./test_qts.py [quick] [native]      (root, Linux)

FEATHER_QTS_ROOT is the unpacked first RAM disk of QTS, see boot/README.md. It runs in
a chroot through qemu-arm-static. Disks and flash are files behind loop devices. After every simulated
power cut the result is given to the real U-Boot code (if FEATHER_UBOOT is set): it must start QTS or a
complete image of ours, and the interrupted script must work when it is run again.
"native" uses this PC's BusyBox instead of QTS's own: ten times faster, for the many power cuts. It also works without
FEATHER_QTS_ROOT, with the few files of QTS that the scripts look at, made up here.
"""
import hashlib
import os
import random
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import mkenv
import mkimage
from mkenv import L

QTS = os.environ.get("FEATHER_QTS_ROOT")
UB = os.environ.get("FEATHER_UBOOT")
NATIVE = "native" in sys.argv[1:]
if os.geteuid() or not (QTS or NATIVE):
    print("SKIPPED: needs root and FEATHER_QTS_ROOT (unpacked public TS-219 firmware), or the word native")
    sys.exit(0)
import uboot_emu
import uboot_model
from uboot_emu import Disk, env_block, flash_image, STOCK_ENV
if not UB:
    print("note: FEATHER_UBOOT is not set, so what starts next is checked with an imitation of U-Boot, see uboot_model.py")
UBoot = uboot_emu.UBoot if UB else uboot_model.UBoot

W = os.environ.get("FEATHER_WORK", os.path.expanduser("~/.cache/feathernas/boot-qtest"))
R = W + "/root"
A = int(L["AREA_LBA"])
SECTORS = 1953525168
PART = {1: (40, 1060250), 2: (1060296, 1060284), 3: (2120584, 1950387386), 4: (1952507976, 996024)}
failed = []
BUSYBOX = os.environ.get("FEATHER_BUSYBOX", "/usr/bin/busybox")         # must be a static one (busybox-static)
CHECK_BOOTCMD = '#!/bin/sh\nif [ "x$cmd" == "xcp.b" ] || [ "x$cmd" == "xcp.l" ]; then :; fi\n'      # what matters of QTS's own file
GETCFG = '#!/bin/sh\ncase "$2" in Model) echo TS-219 ;; Version) echo 4.1.3 ;; esac\n'


def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (": " + str(detail)[-1500:] if detail and not ok else ""), flush=True)
    if not ok:
        failed.append(name)
    return ok


def put(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(text)


class FileDisk(Disk):
    """The emulator's disk on top of the same loop device the scripts wrote to."""

    def __init__(self, path):
        super().__init__(SECTORS)
        self.path = path

    def read(self, lba, n):
        with open(self.path, "rb") as f:
            f.seek(lba * 512)
            return f.read(n * 512)

    def write(self, lba, data):
        with open(self.path, "r+b") as f:
            f.seek(lba * 512)
            f.write(data)
            f.flush()
            pass


class Nas:
    def __init__(self):
        self.loops = {}
        shutil.rmtree(W, ignore_errors=True)
        os.makedirs(R)
        if QTS:
            subprocess.run(["cp", "-a", QTS + "/.", R], check=True)
        else:
            for d in ("bin", "sbin", "usr/bin"):
                os.makedirs(R + "/" + d)
            put(R + "/bin/busybox", "")
            put(R + "/bin/sh", "")
            put(R + "/etc/default_config/BOOT.conf", "TS-NASARM\n")
            put(R + "/etc/init.d/check_bootcmd.sh", CHECK_BOOTCMD)
        for d in ("dev", "proc", "sys", "tmp", "ctl"):
            shutil.rmtree(R + "/" + d, ignore_errors=True)
            os.makedirs(R + "/" + d)
        os.rename(R + "/bin/busybox", R + "/bin/busybox.real")
        if NATIVE:
            shutil.copy(BUSYBOX, R + "/bin/busybox.real")
            os.unlink(R + "/bin/sh")
            os.symlink("busybox.real", R + "/bin/sh")
            put(R + "/sbin/getcfg", GETCFG)
        subprocess.run(["gcc", "-O2", "-static", "-o", R + "/bin/busybox", HERE + "/fakebox.c"], check=True)
        if not NATIVE:
            shutil.copy("/usr/bin/qemu-arm-static", R + "/usr/bin/")
        for n, minor in (("null", 3), ("zero", 5)):
            os.mknod(R + "/dev/" + n, 0o20666, os.makedev(1, minor))
        for n, size in (("sda", SECTORS * 512), ("sdb", SECTORS * 512), ("mtdblock4", 262144)):
            with open(W + "/" + n, "wb") as f:
                f.truncate(size)
            dev = subprocess.run(["losetup", "-f", "--show", W + "/" + n], check=True, capture_output=True, text=True).stdout.strip()
            self.loops[n] = dev
        if os.path.lexists(R + "/sbin/getcfg"):
            os.unlink(R + "/sbin/getcfg")
        put(R + "/sbin/getcfg", GETCFG)
        os.chmod(R + "/sbin/getcfg", 0o755)

    def reset(self, disks=("sda", "sdb"), layout="qnap"):
        for d in ("ctl", "tmp"):
            shutil.rmtree(R + "/" + d)
            os.makedirs(R + "/" + d)
        self.disks = disks
        shutil.rmtree(R + "/sys")
        for n, dev in self.loops.items():
            p = R + "/dev/" + n
            if os.path.exists(p):
                os.unlink(p)
            if n in disks or n == "mtdblock4":
                os.mknod(p, 0o60600, os.stat(dev).st_rdev)
            if n in disks:
                b = R + "/sys/block/" + n
                host = {"sdb": 2, "sda": 3}[n]                       # ports 0 and 1, named as QTS does
                os.makedirs(b)
                os.symlink("../../devices/platform/sata_mv.0/ata%d/host%d/target%d:0:0/%d:0:0:0" % (host + 1, host, host, host), b + "/device")
                put(b + "/size", "%d\n" % SECTORS)
                put(b + "/queue/logical_block_size", "512\n")
                parts = PART if layout == "qnap" else {1: (A, int(L["AREA_SECTORS"])), 2: (2097152, 1951428016)} if layout == "own" else {1: (2048, 1953521664)}
                for i, (s, c) in parts.items():
                    put("%s/%s%d/start" % (b, n, i), "%d\n" % s)
                    put("%s/%s%d/size" % (b, n, i), "%d\n" % c)
        for h, name in ((0, "ahci"), (1, "ahci"), (2, "sata_mv"), (3, "sata_mv")):
            put(R + "/sys/class/scsi_host/host%d/proc_name" % h, name + "\n")
        # an eSATA disk that even has our partitions: must never be touched
        os.makedirs(R + "/sys/block/sdc")
        os.symlink("../../devices/pci0000:00/0000:00:01.0/ata1/host0/target0:0:0/0:0:0:0", R + "/sys/block/sdc/device")
        for n in ("sda", "sdb"):
            with open(self.loops[n], "r+b") as f:            # garbage where the area goes, like old swap
                f.seek(A * 512)
                f.write(random.Random(n).randbytes(1 << 20) + b"\xaa" * (1 << 20))
        self.flash(OLD)
        put(R + "/sys/class/mtd/mtd4/flags", "0xc00\n")
        put(R + "/proc/mtd", 'dev:    size   erasesize  name\nmtd0: 00080000 00040000 "U-Boot"\nmtd1: 00200000 00040000 "Kernel"\n'
            'mtd2: 00900000 00040000 "RootFS1"\nmtd3: 00300000 00040000 "RootFS2"\nmtd4: 00040000 00040000 "U-Boot Config"\n'
            'mtd5: 00140000 00040000 "NAS Config"\n')
        put(R + "/proc/cpuinfo.nas", "Processor\t: Feroceon 88F6282 rev 1 (v5l) @ 1.6 GHz\n")
        put(R + "/proc/meminfo", "MemTotal: 505000 kB\nMemFree: 90000 kB\nCached: 150000 kB\n")
        put(R + "/proc/swaps", "Filename\t\t\t\tType\t\tSize\tUsed\tPriority\n/dev/md2                                partition\t530044\t1200\t-1\n")
        put(R + "/proc/mdstat", "Personalities : [raid1]\nmd0 : active raid1 sda3[0] sdb3[1]\n      975193600 blocks [2/2] [UU]\n\n"
            "md2 : active raid1 sdb2[1] sda2[0]\n      530048 blocks super 1.0 [2/2] [UU]\n\nunused devices: <none>\n")
        put(R + "/proc/sys/vm/drop_caches", "0\n")
        put(R + "/proc/uptime", "412.05 380.11\n")
        for n in ("sda", "sdb"):
            self.readonly(n, False)
        for f, data in SCRIPTS.items():
            put(R + "/tmp/f/" + f, data, "wb")
        put(R + "/tmp/f/old", OLD, "wb")
        put(R + "/tmp/f/new", NEW, "wb")
        put(R + "/tmp/f/img", IMG, "wb")

    def readonly(self, n, on=True):
        subprocess.run(["blockdev", "--setro" if on else "--setrw", self.loops[n]], check=True)
        self.ro = (getattr(self, "ro", set()) | {n}) if on else (getattr(self, "ro", set()) - {n})

    def save(self):
        out = [self.flash(), open(R + "/proc/swaps").read()]
        for n in ("sda", "sdb"):
            with open(self.loops[n], "rb") as f:
                f.seek(A * 512)
                out.append(f.read(4 << 20))
        return out

    def restore(self, s):
        for f in os.listdir(R + "/tmp"):
            if f != "f":
                shutil.rmtree(R + "/tmp/" + f)
        self.flash(s[0])
        put(R + "/proc/swaps", s[1])
        for n, data in zip(("sda", "sdb"), s[2:]):
            if data is None:
                continue
            with open(self.loops[n], "r+b") as f:
                f.seek(A * 512)
                f.write(data)

    def md2_copy(self, a, b):
        """What QTS does about 90 s after each start."""
        with open(self.loops[a], "rb") as f, open(self.loops[b], "r+b") as g:
            f.seek(A * 512), g.seek(A * 512)
            g.write(f.read(4 << 20))

    def flash(self, data=None):
        if data is None:
            return open(self.loops["mtdblock4"], "rb").read()
        with open(self.loops["mtdblock4"], "r+b") as f:
            f.write(data)

    def sh(self, cmd, cut=None, fault=None, shell="/bin/sh"):
        for f in ("off", "cut", "n", "log", "fault"):
            if os.path.exists(R + "/ctl/" + f):
                os.unlink(R + "/ctl/" + f)
        if cut:
            put(R + "/ctl/cut", "%d %s\n" % cut)
        if fault:
            put(R + "/ctl/fault", "%d\n" % fault)
        p = subprocess.run(["/usr/sbin/chroot", R, *shell.split(), "/tmp/f/" + cmd.split()[0], *cmd.split()[1:]], capture_output=True, text=True,
                           env={"QEMU_UNAME": "3.4.6", "PATH": "/bin"}, stdin=subprocess.DEVNULL, timeout=600)
        self.out = p.stdout + p.stderr
        self.log = open(R + "/ctl/log").read().split("\n")[:-1] if os.path.exists(R + "/ctl/log") else []
        self.cut = os.path.exists(R + "/ctl/off")
        return p.returncode

    def start(self):
        """What happens at the next power-on."""
        disks = [FileDisk(self.loops[n]) if n in self.disks else None for n in ("sdb", "sda")]
        for d, n in zip(disks, ("sdb", "sda")):
            if d and n in self.ro:
                d.fault = "write"
        u = UBoot(UB, flash_image(self.flash()), disks)
        r = u.run()
        if r.how != "BOOT":
            return r.how
        at = r.regs[3]
        if bytes(u.uc.mem_read(at, 9)) == b"QTSKERNEL":
            return "QTS"
        return "OURS" if bytes(u.uc.mem_read(at, len(ZIMAGE))) == ZIMAGE else "GARBAGE"

    def close(self):
        for dev in self.loops.values():
            subprocess.run(["losetup", "-d", dev])


SCRIPTS = {f: open("%s/../%s/%s" % (HERE, d, f), "rb").read() for d in ("qts", "common") for f in os.listdir("%s/../%s" % (HERE, d))}
SCRIPTS["layout.conf"] = open(HERE + "/../layout.conf", "rb").read()
rnd = random.Random(7)
ZIMAGE = rnd.randbytes(0x24) + b"\x18\x28\x6f\x01" + rnd.randbytes(300001)
IMG = mkimage.header(ZIMAGE, "test", 0) + ZIMAGE
IMG += b"\0" * (-len(IMG) % 512)
OLD = env_block(STOCK_ENV)
NEW = mkenv.make(OLD)[0]
# Our settings as they were before the marker "keep": what a NAS has that was installed with version 0.9
BEFORE = mkenv.build([(n, "uart1 0x68;run fn_pat;run fn_l1 fn_all;run fn_l2 fn_all;run fn_l1 fn_ra;run fn_l2 fn_ra;run fn_stock" if n == "fn_boot" else v)
                      for n, v in mkenv.parse(NEW)[0] if n not in ("fn_pk", "fn_lk", "fn_yes", "fn_nay", "fn_kp")])[0]


def flow(nas):
    """The whole staged install, then the way back."""
    nas.reset()
    check("preflight passes on the expected NAS", nas.sh("preflight.sh /tmp/f/old") == 0 and "PREFLIGHT PASSED" in nas.out and not nas.log, nas.out)
    for c in ("write-boot-area.sh /tmp/f/img /tmp/f/old", "arm.sh show"):
        check("dry run writes nothing: " + c.split("/")[0], nas.sh(c) == 0 and not nas.log, nas.out)
    check("  and says where it would write", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old") == 0 and
          "would write  /dev/sdb  sector %d to %d  image a" % (A + 2048, A + 2048 + len(IMG) // 512 - 1) in nas.out, nas.out)
    check("boot area written", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0 and "BOOT AREA VERIFIED on: sdb sda" in nas.out, nas.out)
    lo, hi = A * 512, (A + int(L["AREA_SECTORS"])) * 512
    check("every write was inside the boot area", all(x.split()[1] in ("/dev/sda", "/dev/sdb") and lo <= int(x.split()[2]) and
          int(x.split()[2]) + int(x.split()[3]) <= hi for x in nas.log) and len(nas.log) == 10, nas.log)
    check("next start: QTS", nas.start() == "QTS")
    check("marker set to probe, a word of its own for each port", nas.sh("arm.sh probe --write") == 0 and
          "sda: image a FN1-, image b off" in nas.out and "sdb: image a FN2-, image b off" in nas.out, nas.out)
    check("settings dry run writes nothing", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old") == 0 and not nas.log and "would write  /dev/mtdblock4" in nas.out, nas.out)
    check("settings written and verified", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write") == 0 and nas.flash() == NEW and
          [x.split()[1:] for x in nas.log] == [["/dev/mtdblock4", "0", "262144"]], nas.out)
    check("a second run does nothing", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write") == 0 and not nas.log, nas.out)
    check("first start with the new settings: QTS", nas.start() == "QTS")
    check("  U-Boot wrote both disks", nas.sh("arm.sh result") == 0 and nas.out.count("reads and writes this disk") == 2, nas.out)
    saved = nas.save()
    for a, b, port in (("sda", "sdb", 1), ("sdb", "sda", 0)):
        nas.restore(saved)
        nas.md2_copy(a, b)
        check("  after QTS copied %s over %s: an answer for port %d only" % (a, b, port), nas.sh("arm.sh result") == 0 and
              "port %d: U-Boot reads and writes this disk\nthe other port: not known" % port in nas.out, nas.out)
        check("  and the next starts are fine: ours, QTS", [nas.start(), nas.start()] == ["OURS", "QTS"])
    nas.restore(saved)
    check("arm on makes both equal", nas.sh("arm.sh on --write") == 0 and nas.out.count("image a FN1+, image b off") == 2, nas.out)
    check("next start: our image", nas.start() == "OURS")
    check("the one after, nothing confirmed: QTS", nas.start() == "QTS")
    put(R + "/proc/mdstat", "Personalities : [raid1]\nmd2 : active raid1 sdb2[2] sda2[0]\n      530128 blocks super 1.0 [2/1] [U_]\n"
        "      [=>...]  recovery =  9.0% (48000/530128) finish=0.1min speed=48000K/sec\n\nunused devices: <none>\n")
    for c in ("arm.sh on --write", "arm.sh result", "write-boot-area.sh /tmp/f/img /tmp/f/old --write"):
        check("refuses while QTS copies md2: " + c.split()[0] + " " + c.split()[1][-6:], nas.sh(c) == 1 and not nas.log and "until 3 minutes" in nas.out, nas.out)
    put(R + "/proc/mdstat", "Personalities : [raid1]\nmd2 : active raid1 sdb2[2] sda2[0]\n      530128 blocks super 1.0 [2/2] [UU]\n\nunused devices: <none>\n")
    check("reinstall of the image with our settings in flash", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0, nas.out)
    check("next start: QTS", nas.start() == "QTS")
    check("arm", nas.sh("arm.sh on --write") == 0, nas.out)
    check("next start: our image", nas.start() == "OURS")
    check("uninstall dry run writes nothing", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new") == 0 and not nas.log, nas.out)
    check("uninstall", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new --write") == 0 and nas.flash() == OLD, nas.out)
    check("start after uninstall: QTS, twice", [nas.start(), nas.start()] == ["QTS", "QTS"])


def installed(nas, flash):
    """A NAS on which a version of ours is confirmed: what boot-ctl leaves behind, on both disks."""
    nas.reset()
    assert nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0, nas.out
    nas.flash(flash)
    for n in ("sda", "sdb"):
        for at, word in (("FLAG_a", "FN1+"), ("FLAG_keep", "FNK+")):
            FileDisk(nas.loops[n]).write(A + int(L[at]), word.encode() * 128)
    put(R + "/tmp/f/before", BEFORE, "wb")


def other_settings(nas):
    """An installed NAS gets newer settings, or goes back to the ones before."""
    for name, now, new, then in (("newer settings", BEFORE, "new", ["QTS"] + ["OURS"] * 4), ("back to the ones before", NEW, "before", ["QTS", "OURS", "QTS", "OURS"])):
        cmd = "write-uboot-env.sh /tmp/f/%s /tmp/f/old --write" % new
        want = NEW if new == "new" else BEFORE
        installed(nas, now)
        check("%s: refused while a version is armed" % name, nas.sh(cmd) == 1 and nas.flash() == now and not nas.log and "arm.sh pause" in nas.out, nas.out)
        check("  pause", nas.sh("arm.sh pause --write") == 0 and nas.out.count("image a FN1-, image b off, keep FNK-") == 2 and "note" not in nas.out, nas.out)
        check("  dry run", nas.sh(cmd.replace(" --write", "")) == 0 and not nas.log and nas.flash() == now, nas.out)
        check("  written, one write", nas.sh(cmd) == 0 and nas.flash() == want and len(nas.log) == 1, (nas.log, nas.out))
        got = [nas.start() for _ in then]
        check("  then %s" % " ".join(then), got == then, got)
        installed(nas, now)
        nas.sh("arm.sh pause --write")
        rc = nas.sh(cmd, fault=1)
        check("  the flash reads back differently: what was there is back", rc == 2 and nas.flash() == now, (rc, nas.out))
        got = [nas.start(), nas.start()]
        check("    and the NAS starts as before", got == ["QTS", "OURS"], got)
    # The bundles as somebody has them on the PC. MD5SUMS only allows the files that came with it
    def bundle(name):
        out = W + "/" + name
        shutil.rmtree(out, ignore_errors=True)
        subprocess.run(["sh", HERE + "/../pc/bundle.sh", R + "/tmp/f/img", R + "/tmp/f/old", out], check=True, capture_output=True)
        return out

    def copy(folder):
        shutil.rmtree(R + "/tmp/f")
        shutil.copytree(folder, R + "/tmp/f")
    installed(nas, BEFORE)
    second = bundle("second")
    copy(second)
    back = "write-uboot-env.sh /tmp/f/%s /tmp/f/mtd4.bin --write"
    check("a real bundle: newer settings", nas.sh("preflight.sh /tmp/f/mtd4.bin") == 0 and "all files of the bundle are intact" in nas.out and nas.sh("arm.sh pause --write") == 0 and
          nas.sh(back % "new.bin") == 0 and nas.flash() == NEW and [nas.start() for _ in range(3)] == ["QTS", "OURS", "OURS"], nas.out)
    nas.sh("arm.sh pause --write")
    put(R + "/tmp/f/new.bin", BEFORE, "wb")
    check("  another file under the name of one of its own: refused, nothing written", nas.sh(back % "new.bin") == 1 and "new.bin is damaged or missing" in nas.out and nas.flash() == NEW, nas.out)
    put(second + "/first.bin", BEFORE, "wb")
    copy(second)
    check("  back, with the new.bin of the first bundle beside it as first.bin", nas.sh(back % "first.bin") == 0 and nas.flash() == BEFORE and
          [nas.start() for _ in range(2)] == ["QTS", "OURS"], nas.out)
    check("  and uninstall with that one", nas.sh("uninstall.sh /tmp/f/mtd4.bin /tmp/f/first.bin --write") == 0 and nas.flash() == OLD, nas.out)
    installed(nas, NEW)
    check("another image for an installed NAS: nobody has confirmed it, so QTS comes in between", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0 and
          "BOOT AREA VERIFIED on: sdb sda" in nas.out and nas.sh("arm.sh on --write") == 0 and [nas.start() for _ in range(5)] == ["OURS", "QTS"] * 2 + ["OURS"], nas.out)
    installed(nas, NEW)
    check("uninstall: QTS every time", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new --write") == 0 and nas.flash() == OLD and
          [nas.start() for _ in range(3)] == ["QTS"] * 3, nas.out)
    check("  and our settings again: QTS once, then the same version", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write") == 0 and
          [nas.start() for _ in range(4)] == ["QTS"] + ["OURS"] * 3, nas.out)
    installed(nas, NEW)
    for n in ("sda", "sdb"):
        FileDisk(nas.loops[n]).write(A + int(L["FLAG_keep"]), bytes(512))
    check("pause says when the version on the disks is too old for the marker", nas.sh("arm.sh pause --write") == 0 and "Update featherNAS" in nas.out, nas.out)


def second_image(nas):
    """write-boot-area.sh over an older installation: what happens to image b, and what the script says about it."""
    cmd = "write-boot-area.sh /tmp/f/img /tmp/f/old"
    header = IMG[:512]
    note = lambda ok, fails=0: ("confirmed=%d\nfails=%d\n" % (ok, fails)).encode().ljust(512, b"\0")

    def older(a, b, info_a, keep=b"FNK+", image=header):
        installed(nas, NEW)
        for n in ("sda", "sdb"):
            d = FileDisk(nas.loops[n])
            for at, data in (("FLAG_a", a * 128 if a else bytes(512)), ("FLAG_b", b * 128 if b else bytes(512)), ("INFO_a", info_a),
                             ("INFO_b", note(1)), ("FLAG_keep", keep * 128), ("SLOT_b", image)):
                d.write(A + int(L[at]), data)
    first = lambda: [FileDisk(nas.loops[n]).read(A + int(L["SLOT_b"]), 1) for n in ("sda", "sdb")]
    said = lambda: ("stays" if "image b stays" in nas.out else "") + ("gone" if "image b is gone" in nas.out else "")
    for what, state, want in (("a worked last, b is the version before", (b"FN1+", b"FN2+", note(1)), "gone"),
                              ("the same after QNAP's system was asked for", (b"FN1-", b"FN2-", note(1)), "gone"),
                              ("a worked last, b was an update that failed", (b"FN1+", None, note(1)), "gone"),
                              ("b is the running version, as after an update", (b"FN2+", b"FN1+", note(1)), "stays"),
                              ("b worked last, as second choice after a failed start of a", (b"FN1+", b"FN2+", note(1, 1)), "stays"),
                              ("nobody has confirmed a", (b"FN1+", b"FN2+", note(0)), "stays"),
                              ("all markers are off, as after a power cut in the script", (None, None, note(1)), "stays")):
        older(*state)
        check("image b, %s: %s" % (what, want), nas.sh(cmd) == 0 and said() == want and not nas.log and first() == [header] * 2, nas.out)
        rc = nas.sh(cmd + " --write")
        check("  written", rc == 0 and "BOOT AREA VERIFIED on: sdb sda" in nas.out and said() == want and
              first() == [bytes(512) if want == "gone" else header] * 2, nas.out)
        check("  and a second time it says %s" % ("nothing, there is no image b any more" if want == "gone" else "the same"), nas.sh(cmd + " --write") == 0 and
              said() == ("" if want == "gone" else "stays"), nas.out)
    older(b"FN1+", b"FN2+", note(1))
    FileDisk(nas.loops["sdb"]).write(A + int(L["INFO_a"]), note(1, 1))
    check("the disks do not agree: b stays on both", nas.sh(cmd + " --write") == 0 and said() == "stays" and first() == [header] * 2, nas.out)
    nas.reset()
    for n in ("sda", "sdb"):
        FileDisk(nas.loops[n]).write(A + int(L["SLOT_b"]), bytes(512))  # reset() leaves what the cases above have put there
    check("a first installation: not a word about image b", nas.sh(cmd + " --write") == 0 and said() == "" and nas.sh(cmd + " --write") == 0 and said() == "", nas.out)
    # The image is written and read back before b goes. A disk that does not keep it: b is still there
    for i in range(1, 60):
        older(b"FN1+", b"FN2+", note(1))
        nas.sh(cmd + " --write", cut=(i, "none"))
        if not nas.cut:
            break
        there = [FileDisk(nas.loops[n]).read(A + int(L["SLOT_a"]), len(IMG) // 512) == IMG for n in ("sda", "sdb")]
        if first() != [header] * 2 and not all(there):
            check("power cut at write %d: b is gone before a is complete" % i, False)
    check("power cuts at %d writes: b only goes after a is complete on every disk" % (i - 1), 10 < i < 59, i)


def refusals(nas):
    def refuse(name, cmds, change):
        nas.reset()
        change()
        for c in cmds:
            before = nas.flash()
            rc = nas.sh(c)
            check("refuses: %s (%s)" % (name, c.split()[0]), rc == 1 and not nas.log and nas.flash() == before, "%s %s %s" % (rc, nas.log, nas.out))
    both = ["write-boot-area.sh /tmp/f/img /tmp/f/old --write", "write-uboot-env.sh /tmp/f/new /tmp/f/old --write"]
    edit = lambda path, a, b: lambda: put(R + path, open(R + path).read().replace(a, b))
    refuse("other flash table", both, edit("/proc/mtd", "00900000", "00c00000"))
    refuse("mtd4 is something else", both + ["uninstall.sh /tmp/f/old /tmp/f/new --write"],
           edit("/proc/mtd", 'mtd4: 00040000 00040000 "U-Boot Config"', 'mtd4: 00140000 00040000 "NAS Config"'))
    refuse("other processor", both, edit("/proc/cpuinfo.nas", "88F6282", "88F6281"))
    refuse("other QTS version", both, edit("/sbin/getcfg", "4.1.3", "4.2.6"))
    check_bootcmd = open(R + "/etc/init.d/check_bootcmd.sh").read()
    refuse("QTS script that repairs our bootcmd too", both, edit("/etc/init.d/check_bootcmd.sh", '"x$cmd" == "xcp.b"', '"x$cmd" != "xuart1"'))
    put(R + "/etc/init.d/check_bootcmd.sh", check_bootcmd)
    put(R + "/sbin/getcfg", GETCFG)
    refuse("flash is not what the backup says", both, lambda: nas.flash(env_block(STOCK_ENV + [("x", "1")])))
    refuse("damaged settings in flash", both, lambda: nas.flash(OLD[:100] + b"!" + OLD[101:]))
    refuse("swap mirror is rebuilding", both, edit("/proc/mdstat", "[2/2] [UU]\n\nunused", "[2/1] [U_]\n  [=>..]  recovery = 5.0%\n\nunused"))
    refuse("swap is full", both, edit("/proc/swaps", "\t1200\t", "\t300000\t"))
    refuse("write-protected flash", both, edit("/sys/class/mtd/mtd4/flags", "0xc00", "0x0"))
    refuse("damaged image", both[:1], lambda: put(R + "/tmp/f/img", IMG[:5000] + b"!" + IMG[5001:], "wb"))
    low = mkimage.struct.pack(mkimage.HEAD, 0x27051956, 0, 0, len(ZIMAGE), 0x8000, 0x8000, mkimage.zlib.crc32(ZIMAGE), 5, 2, 2, 0, b"low")
    low = low[:4] + mkimage.struct.pack(">I", mkimage.zlib.crc32(low)) + low[8:] + ZIMAGE
    refuse("image with load address 0x8000", both[:1], lambda: put(R + "/tmp/f/img", low + b"\0" * (-len(low) % 512), "wb"))
    refuse("new settings without a boot area", both[1:], lambda: None)
    refuse("new settings that change something else", both[1:],
           lambda: put(R + "/tmp/f/new", mkenv.build([(n, "9" if n == "bootdelay" else v) for n, v in mkenv.parse(NEW)[0]])[0], "wb"))
    sums = "".join("%s *%s\n" % (hashlib.md5(d).hexdigest(), f) for f, d in SCRIPTS.items())
    refuse("a script was damaged on the way", both, lambda: put(R + "/tmp/f/MD5SUMS", sums.replace("arm.sh", "area.sh")))
    nas.reset()
    put(R + "/tmp/f/MD5SUMS", sums)
    check("a complete bundle passes", nas.sh("preflight.sh /tmp/f/old") == 0 and "all files of the bundle are intact" in nas.out, nas.out)
    refuse("damaged backup", both, lambda: put(R + "/tmp/f/old", OLD[:-1], "wb"))
    nas.reset()
    nas.sh(both[0])
    nas.sh("arm.sh on --write")
    check("refuses: new settings while an image is armed", nas.sh(both[1]) == 1 and nas.flash() == OLD and not nas.log and "arm.sh probe" in nas.out, nas.out)
    # The backup came back into the flash while the disks were out. The markers still say that a version of ours was confirmed
    for keep in (b"FNK+", b"FNK-"):
        installed(nas, OLD)
        FileDisk(nas.loops["sda"]).write(A + int(L["FLAG_keep"]), bytes(512))
        FileDisk(nas.loops["sdb"]).write(A + int(L["FLAG_keep"]), keep * 128)
        check("  on an installed NAS it says pause, also if only one disk knows it (%s)" % keep.decode(), nas.sh(both[1]) == 1 and not nas.log and
              "arm.sh pause" in nas.out and "arm.sh probe" not in nas.out, nas.out)
    for layout, word in (("foreign", "no usable disk"),):
        nas.reset(layout=layout)
        check("refuses: disks with unknown partitions", nas.sh(both[0]) == 1 and not nas.log, nas.out)
        check("  arm.sh too", nas.sh("arm.sh on --write") == 1 and not nas.log, nas.out)
        nas.flash(NEW)
        check("  but uninstall works without touching them", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new --write") == 0 and nas.flash() == OLD and
              all("mtdblock4" in x for x in nas.log), nas.out)
    nas.reset(disks=())
    nas.flash(NEW)
    check("uninstall works without any disk", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new --write") == 0 and nas.flash() == OLD, nas.out)
    nas.reset(layout="own")
    put(R + "/proc/swaps", "Filename\t\t\t\tType\t\tSize\tUsed\tPriority\n")
    put(R + "/proc/mdstat", "Personalities : [raid1]\nunused devices: <none>\n")
    check("our own disk layout is accepted", nas.sh(both[0]) == 0, nas.out)


def flash_faults(nas):
    prep = ["write-boot-area.sh /tmp/f/img /tmp/f/old --write", "arm.sh probe --write"]
    for n, want_rc, want in ((1, 2, OLD), (3, 2, OLD), (9, 3, None)):
        nas.reset()
        for c in prep:
            nas.sh(c)
        rc = nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write", fault=n)
        check("flash returns wrong data %d time(s): %s" % (n, "rolled back" if want_rc == 2 else "says so, and QTS still starts"),
              rc == want_rc and (want is None or nas.flash() == want) and nas.start() == "QTS", (rc, nas.out))


def cuts(nas, quick):
    """Pull the plug at every write of every script."""
    area = "write-boot-area.sh /tmp/f/img /tmp/f/old --write"
    probe, on = "arm.sh probe --write", "arm.sh on --write"
    env = "write-uboot-env.sh /tmp/f/new /tmp/f/old --write"
    undo = "uninstall.sh /tmp/f/old /tmp/f/new --write"
    pause = "arm.sh pause --write"
    disk_modes = ["none", "half", "all"]
    flash_modes = ["none", "0", "4", "256", "2048", "2304", "4096", "all"]
    if quick:
        disk_modes, flash_modes = ["half"], ["0", "2048"]
    total = 0
    for name, before, cmd, may in (
            ("first install", [], area, {"QTS"}),
            ("probe", [area], probe, {"QTS"}),
            ("flash write", [area, probe], env, {"QTS"}),
            ("arming", [area, probe, env, "START"], on, {"QTS", "OURS"}),
            ("reinstall over an armed image", [area, probe, env, on], area, {"QTS", "OURS"}),
            ("uninstall", [area, probe, env, on], undo, {"QTS", "OURS"}),
            ("pause of an installed NAS", ["INSTALLED"], pause, {"QTS", "OURS"}),
            ("other settings for an installed NAS", ["INSTALLED", pause], env, {"QTS", "OURS"}),
            ("uninstall of an installed NAS", ["INSTALLED"], undo, {"QTS", "OURS"})):
        k, bad = 0, []
        if before[:1] == ["INSTALLED"]:
            installed(nas, BEFORE)
            before = before[1:]
        else:
            nas.reset()
        for c in before:
            nas.start() if c == "START" else nas.sh(c)
        saved, flash = nas.save(), nas.flash()
        while True:
            k += 1
            is_flash = hit = None
            for mode in disk_modes + [m for m in flash_modes if m not in disk_modes]:
                if is_flash is not None and mode not in (flash_modes if is_flash else disk_modes):
                    continue
                nas.restore(saved)
                nas.sh(cmd, cut=(k, mode))
                hit = nas.cut
                if not hit:
                    break
                is_flash = "mtdblock4" in nas.log[-1]
                total += 1
                got = [nas.start() for _ in range(3)]
                if not set(got) <= may | ({"OURS"} if NEW == nas.flash() else set()) or "QTS" not in got:
                    bad.append((k, mode, nas.log[-1], got))
                rc = nas.sh(cmd)
                if rc and cmd == env and "installed" in name and nas.flash() == flash and "arm.sh pause" in nas.out:
                    # Nothing was written, and the three starts have armed the version of before again. It says what to do, and then it works
                    rc = nas.sh(pause) or nas.sh(cmd)
                if rc and cmd == env and "damaged block" in nas.out:
                    rc = nas.sh(undo) or nas.flash() != OLD or nas.sh(pause if "installed" in name else probe) or nas.sh(cmd) or nas.flash() != NEW
                if rc:
                    bad.append((k, mode, "second run failed", nas.out[-300:]))
                if nas.start() not in ("QTS", "OURS"):
                    bad.append((k, mode, "bad start after the second run"))
            if not hit:
                break
        check("%s: power cut at each of %d writes" % (name, k - 1), k > 1 and not bad, bad[:3])
    print("      %d power cuts simulated" % total)


def one_bay(nas):
    """Only the disk that QTS calls sda is there: that is port 1."""
    nas.reset(disks=("sda",))
    check("one disk only", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0 and nas.sh("arm.sh probe --write") == 0 and
          nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write") == 0 and nas.start() == "QTS" and nas.sh("arm.sh result") == 0 and
          "port 1: U-Boot reads and writes" in nas.out and [nas.start() for _ in range(2)] == ["OURS", "QTS"], nas.out)
    check("  arm.sh names the port", nas.sh("arm.sh show") == 0 and 'sda is "ide device 1" in U-Boot' in nas.out and "sdc" not in nas.out, nas.out)


def review_cases(nas):
    """QTS about to copy its swap, a disk that refuses to be written, settings that somebody else has changed."""
    area, env = "write-boot-area.sh /tmp/f/img /tmp/f/old --write", "write-uboot-env.sh /tmp/f/new /tmp/f/old --write"
    undo = "uninstall.sh /tmp/f/old /tmp/f/new --write"
    nas.reset()
    good = open(R + "/proc/mdstat").read()
    early = good.replace("sdb2[1] sda2[0]", "sda2[0]").replace("[2/2] [UU]\n\nunused", "[1/1] [U]\n\nunused")
    assert early != good
    put(R + "/proc/mdstat", early)
    check("refuses before QTS starts its copy: md2 is [1/1] [U]", nas.sh(area) == 1 and not nas.log and "until 3 minutes" in nas.out, nas.out)
    put(R + "/proc/mdstat", good)
    put(R + "/proc/uptime", "70.10 3.00\n")
    check("refuses in the first 3 minutes of QTS", nas.sh(area) == 1 and not nas.log and "until 3 minutes" in nas.out, nas.out)
    put(R + "/proc/uptime", "412.05 380.11\n")
    for c in (area, "arm.sh probe --write", env, "arm.sh on --write"):
        assert nas.sh(c) == 0, nas.out
    saved = nas.save()
    for bad, ok in (("sdb", "sda"), ("sda", "sdb")):
        nas.restore(saved)
        nas.readonly(bad)
        rc = nas.sh("arm.sh off --write")
        check("%s refuses writes: arm.sh off still switches %s, and says so" % (bad, ok), rc == 1 and "could not be switched: " + bad in nas.out and
              ok + ": image a off, image b off" in nas.out, (rc, nas.out))
        nas.restore([saved[0], saved[1]] + [None, None])
        rc = nas.sh(undo)
        check("  uninstall still restores the flash", rc == 0 and nas.flash() == OLD and "WARNING: " + bad in nas.out and nas.start() == "QTS", (rc, nas.out))
        nas.readonly(bad, False)
    nas.restore(saved)
    changed = mkenv.build([(n, "3" if n == "bootdelay" else v) for n, v in mkenv.parse(NEW)[0]])[0]
    nas.flash(changed)
    check("uninstall when a tool has changed a variable", nas.sh(undo) == 0 and nas.flash() == OLD and "bootdelay=3" in nas.out, nas.out)
    nas.flash(env_block([("bootcmd", "something else")]))
    check("uninstall refuses settings of somebody else", nas.sh(undo) == 1 and not any("mtdblock4" in x for x in nas.log), nas.out)
    nas.restore(saved)
    put(R + "/ctl/otherdev", "")
    check("refuses if /dev/mtdblock4 is another partition", nas.sh(undo) == 1 and not nas.log and "not flash partition 4" in nas.out, nas.out)
    os.unlink(R + "/ctl/otherdev")
    # the tests replace "dd" for writing, so run the real one once: on a disk and on the flash
    nas.reset()
    before = FileDisk(nas.loops["sda"]).read(A + 2040, 700)
    for c in ("dd if=/tmp/f/img of=/dev/sda bs=512 seek=%d count=%d conv=notrunc" % (A + 2048, len(IMG) // 512),
              "dd if=/tmp/f/new of=/dev/mtdblock4 bs=262144 count=1 conv=notrunc"):
        subprocess.run(["/usr/sbin/chroot", R, "/bin/busybox.real", *c.split()], capture_output=True, check=True, env={"PATH": "/bin"})
    after = FileDisk(nas.loops["sda"]).read(A + 2040, 700)
    check("the real dd writes exactly the right sectors", nas.flash() == NEW and after[4096:4096 + len(IMG)] == IMG and
          after[:4096] == before[:4096] and after[4096 + len(IMG):] == before[4096 + len(IMG):])


def shells(nas):
    """QTS 4.1.3 may have BusyBox's own shell as /bin/sh instead of bash."""
    ash = "/bin/busybox.real ash"
    nas.reset()
    rc = [nas.sh(c, shell=ash) for c in ("preflight.sh /tmp/f/old", "write-boot-area.sh /tmp/f/img /tmp/f/old --write", "arm.sh probe --write",
                                         "write-uboot-env.sh /tmp/f/new /tmp/f/old --write")]
    check("same install with BusyBox 1.01's ash", rc == [0] * 4 and nas.flash() == NEW and nas.start() == "QTS" and nas.start() == "OURS", (rc, nas.out))


def lint():
    """Only one line of the installer may write flash, one of stage 2, and only one may write a disk."""
    hits = {"flash": [], "disk": []}
    for top in ("qts", "common", "image", "pc"):
        for d, _, fs in os.walk(os.path.join(HERE, "..", top)):
            for f in fs:
                if f.endswith(".pyc"):
                    continue
                for i, line in enumerate(open(os.path.join(d, f), encoding="utf-8"), 1):
                    # What only reads the chip in our own system does not count. Under QTS there is one place for that as well
                    code = line.split("#")[0] if top == "qts" else re.sub(r'\bif="/dev/mtd', "", line.split("#")[0])
                    if any(w in code for w in ("flash_erase", "flashcp", "nandwrite", "fw_setenv", "ubootcfg", "mtd_debug", "/dev/mtd0", "/dev/mtd1", "/dev/mtd2",
                                               "/dev/mtd3", "/dev/mtd5", "mtdblock0", "mtdblock1", "mtdblock2", "mtdblock3", "mtdblock5", "/dev/mtdblock$", "/dev/mtd$")):
                        hits["flash"].append("%s:%d" % (f, i))
                    if "of=/dev/mtd" in code or "> /dev/mtd" in code or "of=$FLASH" in code or ">$FLASH" in code or "> $FLASH" in code:
                        hits["flash"].append("%s:%d" % (f, i))
                    if 'of="/dev/$' in code or "of=/dev/sd" in code:
                        hits["disk"].append("%s:%d" % (f, i))
    check("one place writes flash under QTS, and it is mtd4. One in our own system", [h.split(":")[0] for h in hits["flash"]] == ["lib.sh", "flash.sh"], hits["flash"])
    check("  and one in the scripts for stage 2", len([h for h in hits["flash"] if h[:9] == "flash.sh:"]) == 1, hits["flash"])
    check("one place writes disks", [h.split(":")[0] for h in hits["disk"]] == ["area.sh"], hits["disk"])


if __name__ == "__main__":
    quick = "quick" in sys.argv[1:]
    lint()
    joined = subprocess.run(["sh", HERE + "/../pc/join.sh", "boot-ctl", W + ".joined"], capture_output=True)
    check("boot-ctl is up to date with its two sources", open(W + ".joined").read() == open(HERE + "/../boot-ctl").read(), joined.stderr)
    nas = Nas()
    try:
        flow(nas)
        one_bay(nas)
        review_cases(nas)
        if not NATIVE:
            shells(nas)
        other_settings(nas)
        second_image(nas)
        refusals(nas)
        flash_faults(nas)
        cuts(nas, quick)
    finally:
        nas.close()
    print("FAILED: %d" % len(failed) if failed else "all passed")
    sys.exit(bool(failed))
