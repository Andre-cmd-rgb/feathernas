#!/usr/bin/env python3
"""The QTS-side scripts, run by QTS's own shell and BusyBox 1.01 against fake disks and flash.

  FEATHER_QTS_ROOT=/dir [FEATHER_UBOOT=/path/mtd0.bin] ./test_qts.py [quick]      (root, Linux)

FEATHER_QTS_ROOT is the unpacked first RAM disk (initrd.boot) of QNAP's public TS-219 firmware. It runs in
a chroot through qemu-arm-static. Disks and flash are files behind loop devices. After every simulated
power cut the result is given to the real U-Boot code (if FEATHER_UBOOT is set): it must start QTS or a
complete image of ours, and the interrupted script must work when it is run again.
"""
import os
import random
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
if not QTS or os.geteuid():
    print("SKIPPED: needs root and FEATHER_QTS_ROOT (unpacked public TS-219 firmware)")
    sys.exit(0)
if UB:
    from uboot_emu import Disk, UBoot, env_block, flash_image, STOCK_ENV
else:
    print("note: FEATHER_UBOOT is not set, results are not checked with U-Boot")
    sys.exit(0)

W = os.environ.get("FEATHER_WORK", "/root/work/boot/qtest")
R = W + "/root"
A = int(L["AREA_LBA"])
SECTORS = 1953525168
PART = {1: (40, 1060250), 2: (1060296, 1060284), 3: (2120584, 1950387386), 4: (1952507976, 996024)}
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
            os.fsync(f.fileno())


class Nas:
    def __init__(self):
        self.loops = {}
        shutil.rmtree(W, ignore_errors=True)
        os.makedirs(R)
        subprocess.run(["cp", "-a", QTS + "/.", R], check=True)
        for d in ("dev", "proc", "sys", "tmp", "ctl"):
            shutil.rmtree(R + "/" + d, ignore_errors=True)
            os.makedirs(R + "/" + d)
        os.rename(R + "/bin/busybox", R + "/bin/busybox.real")
        subprocess.run(["gcc", "-O2", "-static", "-o", R + "/bin/busybox", HERE + "/fakebox.c"], check=True)
        shutil.copy("/usr/bin/qemu-arm-static", R + "/usr/bin/")
        for n, minor in (("null", 3), ("zero", 5)):
            os.mknod(R + "/dev/" + n, 0o20666, os.makedev(1, minor))
        for n, size in (("sda", SECTORS * 512), ("sdb", SECTORS * 512), ("mtdblock4", 262144)):
            with open(W + "/" + n, "wb") as f:
                f.truncate(size)
            dev = subprocess.run(["losetup", "-f", "--show", W + "/" + n], check=True, capture_output=True, text=True).stdout.strip()
            self.loops[n] = dev
        put(R + "/sbin/getcfg", '#!/bin/sh\ncase "$2" in Model) echo TS-219 ;; Version) echo 4.1.3 ;; esac\n')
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
                put(b + "/size", "%d\n" % SECTORS)
                put(b + "/queue/logical_block_size", "512\n")
                parts = PART if layout == "qnap" else {1: (A, int(L["AREA_SECTORS"])), 2: (2097152, 1951428016)} if layout == "own" else {1: (2048, 1953521664)}
                for i, (s, c) in parts.items():
                    put("%s/%s%d/start" % (b, n, i), "%d\n" % s)
                    put("%s/%s%d/size" % (b, n, i), "%d\n" % c)
        for n in ("sda", "sdb"):
            with open(self.loops[n], "r+b") as f:            # garbage where the area goes, like old swap
                f.seek(A * 512)
                f.write(random.Random(n).randbytes(1 << 20) + b"\xaa" * (1 << 20))
        self.flash(OLD)
        put(R + "/sys/class/mtd/mtd4/flags", "0xc00\n")
        put(R + "/proc/mtd", 'dev:    size   erasesize  name\nmtd0: 00080000 00040000 "U-Boot"\nmtd1: 00200000 00040000 "Kernel"\n'
            'mtd2: 00900000 00040000 "RootFS1"\nmtd3: 00300000 00040000 "RootFS2"\nmtd4: 00040000 00040000 "U-Boot Config"\n'
            'mtd5: 00140000 00040000 "NAS Config"\n')
        put(R + "/proc/cpuinfo", "Processor\t: Feroceon 88F6282 rev 1 (v5l) @ 1.6 GHz\n")
        put(R + "/proc/meminfo", "MemTotal: 505000 kB\nMemFree: 90000 kB\nCached: 150000 kB\n")
        put(R + "/proc/swaps", "Filename\t\t\t\tType\t\tSize\tUsed\tPriority\n/dev/md2                                partition\t530044\t1200\t-1\n")
        put(R + "/proc/mdstat", "Personalities : [raid1]\nmd0 : active raid1 sda3[0] sdb3[1]\n      975193600 blocks [2/2] [UU]\n\n"
            "md2 : active raid1 sdb2[1] sda2[0]\n      530048 blocks super 1.0 [2/2] [UU]\n\nunused devices: <none>\n")
        put(R + "/proc/sys/vm/drop_caches", "0\n")
        for f in os.listdir(HERE + "/../qts"):
            put(R + "/tmp/f/" + f, open(HERE + "/../qts/" + f, "rb").read(), "wb")
        put(R + "/tmp/f/layout.conf", open(HERE + "/../layout.conf", "rb").read(), "wb")
        put(R + "/tmp/f/old", OLD, "wb")
        put(R + "/tmp/f/new", NEW, "wb")
        put(R + "/tmp/f/img", IMG, "wb")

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
        disks = [FileDisk(self.loops[n]) if n in self.disks else None for n in ("sda", "sdb")]
        u = UBoot(UB, flash_image(self.flash()), disks)
        r = u.run()
        if r.how != "BOOT":
            return r.how
        at, slot = r.regs[3], None
        if bytes(u.uc.mem_read(at, 9)) == b"QTSKERNEL":
            return "QTS"
        return "OURS" if bytes(u.uc.mem_read(at, len(ZIMAGE))) == ZIMAGE else "GARBAGE"

    def close(self):
        for dev in self.loops.values():
            subprocess.run(["losetup", "-d", dev])


rnd = random.Random(7)
ZIMAGE = rnd.randbytes(0x24) + b"\x18\x28\x6f\x01" + rnd.randbytes(300001)
IMG = mkimage.header(ZIMAGE, "test", 0) + ZIMAGE
IMG += b"\0" * (-len(IMG) % 512)
OLD = env_block(STOCK_ENV)
NEW = mkenv.make(OLD)[0]


def flow(nas):
    """The whole staged install, then the way back."""
    nas.reset()
    check("preflight passes on the expected NAS", nas.sh("preflight.sh /tmp/f/old") == 0 and "PREFLIGHT PASSED" in nas.out and not nas.log, nas.out)
    for c in ("write-boot-area.sh /tmp/f/img /tmp/f/old", "arm.sh show"):
        check("dry run writes nothing: " + c.split("/")[0], nas.sh(c) == 0 and not nas.log, nas.out)
    check("  and says where it would write", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old") == 0 and
          "would write  /dev/sdb  sector %d to %d  image a" % (A + 2048, A + 2048 + len(IMG) // 512 - 1) in nas.out, nas.out)
    check("boot area written", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0 and "BOOT AREA VERIFIED on: sda sdb" in nas.out, nas.out)
    lo, hi = A * 512, (A + int(L["AREA_SECTORS"])) * 512
    check("every write was inside the boot area", all(x.split()[1] in ("/dev/sda", "/dev/sdb") and lo <= int(x.split()[2]) and
          int(x.split()[2]) + int(x.split()[3]) <= hi for x in nas.log) and len(nas.log) == 10, nas.log)
    check("next start: QTS", nas.start() == "QTS")
    check("marker set to probe", nas.sh("arm.sh probe --write") == 0, nas.out)
    check("settings dry run writes nothing", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old") == 0 and not nas.log and "would write  /dev/mtdblock4" in nas.out, nas.out)
    check("settings written and verified", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write") == 0 and nas.flash() == NEW and
          [x.split()[1:] for x in nas.log] == [["/dev/mtdblock4", "0", "262144"]], nas.out)
    check("a second run does nothing", nas.sh("write-uboot-env.sh /tmp/f/new /tmp/f/old --write") == 0 and not nas.log, nas.out)
    check("first start with the new settings: QTS", nas.start() == "QTS")
    nas.sh("arm.sh show")
    check("  and U-Boot has armed the image on both disks", nas.out.count("image a FN1+, image b off") == 2, nas.out)
    check("second start: our image", nas.start() == "OURS")
    check("third start, nothing confirmed: QTS", nas.start() == "QTS")
    check("reinstall of the image with our settings in flash", nas.sh("write-boot-area.sh /tmp/f/img /tmp/f/old --write") == 0, nas.out)
    check("next start: QTS", nas.start() == "QTS")
    check("arm", nas.sh("arm.sh on --write") == 0, nas.out)
    check("next start: our image", nas.start() == "OURS")
    check("uninstall dry run writes nothing", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new") == 0 and not nas.log, nas.out)
    check("uninstall", nas.sh("uninstall.sh /tmp/f/old /tmp/f/new --write") == 0 and nas.flash() == OLD, nas.out)
    check("start after uninstall: QTS, twice", [nas.start(), nas.start()] == ["QTS", "QTS"])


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
    refuse("other processor", both, edit("/proc/cpuinfo", "88F6282", "88F6281"))
    refuse("other QTS version", both, edit("/sbin/getcfg", "4.1.3", "4.2.6"))
    refuse("QTS script that repairs our bootcmd too", both, edit("/etc/init.d/check_bootcmd.sh", '"x$cmd" == "xcp.b"', '"x$cmd" != "xuart1"'))
    shutil.copy(QTS + "/etc/init.d/check_bootcmd.sh", R + "/etc/init.d/check_bootcmd.sh")
    put(R + "/sbin/getcfg", '#!/bin/sh\ncase "$2" in Model) echo TS-219 ;; Version) echo 4.1.3 ;; esac\n')
    refuse("flash is not what the backup says", both, lambda: nas.flash(env_block(STOCK_ENV + [("x", "1")])))
    refuse("damaged settings in flash", both, lambda: nas.flash(OLD[:100] + b"!" + OLD[101:]))
    refuse("mirror is rebuilding", both, edit("/proc/mdstat", "[2/2] [UU]\n\nunused", "[2/1] [U_]\n  [=>..]  recovery = 5.0%\n\nunused"))
    refuse("swap is full", both, edit("/proc/swaps", "\t1200\t", "\t300000\t"))
    refuse("write-protected flash", both, edit("/sys/class/mtd/mtd4/flags", "0xc00", "0x0"))
    refuse("damaged image", both[:1], lambda: put(R + "/tmp/f/img", IMG[:5000] + b"!" + IMG[5001:], "wb"))
    low = mkimage.struct.pack(mkimage.HEAD, 0x27051956, 0, 0, len(ZIMAGE), 0x8000, 0x8000, mkimage.zlib.crc32(ZIMAGE), 5, 2, 2, 0, b"low")
    low = low[:4] + mkimage.struct.pack(">I", mkimage.zlib.crc32(low)) + low[8:] + ZIMAGE
    refuse("image with load address 0x8000", both[:1], lambda: put(R + "/tmp/f/img", low + b"\0" * (-len(low) % 512), "wb"))
    refuse("new settings without a boot area", both[1:], lambda: None)
    refuse("new settings that change something else", both[1:],
           lambda: put(R + "/tmp/f/new", mkenv.build([(n, "9" if n == "bootdelay" else v) for n, v in mkenv.parse(NEW)[0]])[0], "wb"))
    refuse("damaged backup", both, lambda: put(R + "/tmp/f/old", OLD[:-1], "wb"))
    nas.reset()
    nas.sh(both[0])
    nas.sh("arm.sh on --write")
    check("refuses: new settings while an image is armed", nas.sh(both[1]) == 1 and nas.flash() == OLD and not nas.log, nas.out)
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
            ("uninstall", [area, probe, env, on], undo, {"QTS", "OURS"})):
        k, bad = 0, []
        while True:
            k += 1
            is_flash = None
            for mode in disk_modes + [m for m in flash_modes if m not in disk_modes]:
                if is_flash is not None and mode not in (flash_modes if is_flash else disk_modes):
                    continue
                nas.reset()
                for c in before:
                    nas.start() if c == "START" else nas.sh(c)
                nas.sh(cmd, cut=(k, mode))
                if not nas.cut:
                    break
                is_flash = "mtdblock4" in nas.log[-1]
                total += 1
                got = [nas.start() for _ in range(3)]
                if not set(got) <= may | ({"OURS"} if NEW == nas.flash() else set()) or "QTS" not in got:
                    bad.append((k, mode, nas.log[-1], got))
                rc = nas.sh(cmd)
                if rc and not (cmd == env and "is armed" in nas.out):
                    bad.append((k, mode, "second run failed", nas.out[-300:]))
                if nas.start() not in ("QTS", "OURS"):
                    bad.append((k, mode, "bad start after the second run"))
            if not nas.cut:
                break
        check("%s: power cut at each of %d writes" % (name, k - 1), k > 1 and not bad, bad[:3])
    print("      %d power cuts simulated" % total)


def shells(nas):
    """QTS 4.1.3 may have BusyBox's own shell as /bin/sh instead of bash."""
    ash = "/bin/busybox.real ash"
    nas.reset()
    rc = [nas.sh(c, shell=ash) for c in ("preflight.sh /tmp/f/old", "write-boot-area.sh /tmp/f/img /tmp/f/old --write", "arm.sh probe --write",
                                         "write-uboot-env.sh /tmp/f/new /tmp/f/old --write")]
    check("same install with BusyBox 1.01's ash", rc == [0] * 4 and nas.flash() == NEW and nas.start() == "QTS" and nas.start() == "OURS", (rc, nas.out))


def lint():
    """Only one line in all of boot/ may write flash, and only one may write a disk."""
    hits = {"flash": [], "disk": []}
    for top in ("qts", "image", "pc"):
        for d, _, fs in os.walk(os.path.join(HERE, "..", top)):
            for f in fs:
                if f.endswith(".pyc"):
                    continue
                for i, line in enumerate(open(os.path.join(d, f), encoding="utf-8"), 1):
                    code = line.split("#")[0]
                    if any(w in code for w in ("flash_erase", "flashcp", "nandwrite", "fw_setenv", "ubootcfg", "mtd_debug", "/dev/mtd0", "/dev/mtd1", "/dev/mtd2",
                                               "/dev/mtd3", "/dev/mtd5", "mtdblock0", "mtdblock1", "mtdblock2", "mtdblock3", "mtdblock5", "/dev/mtdblock$", "/dev/mtd$")):
                        hits["flash"].append("%s:%d" % (f, i))
                    if "of=/dev/mtd" in code or "> /dev/mtd" in code or "of=$FLASH" in code or ">$FLASH" in code or "> $FLASH" in code:
                        hits["flash"].append("%s:%d" % (f, i))
                    if 'of="/dev/$' in code or "of=/dev/sd" in code:
                        hits["disk"].append("%s:%d" % (f, i))
    check("one place writes flash, and it is mtd4", len(hits["flash"]) == 1 and hits["flash"][0].startswith("lib.sh"), hits["flash"])
    check("one place per side writes disks", [h.split(":")[0] for h in hits["disk"]] in (["lib.sh"], ["lib.sh", "boot-ctl"]), hits["disk"])


if __name__ == "__main__":
    quick = "quick" in sys.argv[1:]
    lint()
    nas = Nas()
    try:
        flow(nas)
        shells(nas)
        refusals(nas)
        flash_faults(nas)
        cuts(nas, quick)
    finally:
        nas.close()
    print("FAILED: %d" % len(failed) if failed else "all passed")
    sys.exit(bool(failed))
