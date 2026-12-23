#!/usr/bin/env python3
"""The new boot settings against the NAS's real U-Boot code (see uboot_emu.py).

  FEATHER_UBOOT=/path/to/mtd0.bin [FEATHER_ENV=/path/to/mtd4.bin] ./test_uboot.py [quick]

Needs python3-unicorn. Without FEATHER_UBOOT it is skipped: that file is private to the owner.
"""
import itertools
import multiprocessing
import os
import random
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "pc")]
import mkenv
from mkenv import L

UB = os.environ.get("FEATHER_UBOOT")
if not UB:
    print("SKIPPED: set FEATHER_UBOOT to the mtd0.bin of the flash backup")
    sys.exit(0)
from uboot_emu import (Disk, UBoot, env_block, flash_image, uimage, multi, STOCK_ENV, STOCK_ARGS)

A = int(L["AREA_LBA"])
FLAG = {"a": A + int(L["FLAG_a"]), "b": A + int(L["FLAG_b"])}
SLOT = {"a": A + int(L["SLOT_a"]), "b": A + int(L["SLOT_b"])}
LOAD = int(L["IMAGE_LOAD"])
WORDS = L["FLAG_WORDS"].split()
OLD = env_block(STOCK_ENV)
NEW = mkenv.make(OLD)[0]
QTS_ARGS = STOCK_ARGS.split(" ", 1)[1]          # U-Boot blanks the first console= itself


def pad(b):
    return b + b"\0" * (-len(b) % 512)


def image(d, s, good=True):
    return pad(uimage(("IMG-%d%s  " % (d, s)).encode() * 1500, LOAD, LOAD, bad_data=not good))


IMG = {(d, s, g): image(d, s, g) for d in (0, 1) for s in "ab" for g in (True, False)}


def mkdisk(n, flags, valid, fault=None):
    """flags: {'a': 'FN1+', ...}, anything unknown is written as is."""
    d = Disk(fault=fault)
    for s in "ab":
        d.write(FLAG[s], (flags[s].encode() * 128)[:512])
        d.write(SLOT[s], IMG[n, s, valid[s]])
    d.writes.clear()
    return d


def flags_of(d):
    if d is None:
        return None
    out = {}
    for s in "ab":
        raw = d.read(FLAG[s], 1)
        w = raw[:4].decode("latin1")
        out[s] = w if raw == w.encode("latin1") * 128 else "torn"
    return out


def start(env, disks, **kw):
    u = UBoot(UB, flash_image(env), disks, **kw)
    r = u.run()
    if r.how == "BOOT":
        head = bytes(u.uc.mem_read(r.regs[3], 8)).decode("latin1")
        r.what = "QTS" if head.startswith("QTSKERN") else head.strip()
    else:
        r.what = r.how
    u.uc = None
    return r


def model(disks):
    """What should happen, written independently of the U-Boot script. disks: [(flags, valid) or None] * 2"""
    f = [dict(d[0]) if d else None for d in disks]
    for level in "12":
        for s in "ab":
            for n in (0, 1):
                if f[n] and f[n][s] == "FN%s+" % level and disks[n][1][s]:
                    f[n][s] = "FN%s-" % level
                    o = f[1 - n]
                    if o and o[s] == "FN%s+" % level:
                        o[s] = "FN%s-" % level
                    return "IMG-%d%s" % (n, s), f
    for d in f:
        if d:
            for s in "ab":
                if d[s] in WORDS:
                    d[s] = d[s][:3] + "+"
    return "QTS", f


STATES = WORDS + ["\0\0\0\0"]
VALID = [dict(a=True, b=True), dict(a=False, b=True), dict(a=True, b=False), dict(a=False, b=False)]


def one(case):
    disks = [None if c is None else mkdisk(n, *c) for n, c in enumerate(case)]
    before = [flags_of(d) for d in disks]
    r = start(NEW, disks)
    want, flags = model(case)
    after = [flags_of(d) for d in disks]
    errs = []
    if r.what != want or after != flags:
        errs.append("got %s %s, expected %s %s" % (r.what, after, want, flags))
    if r.flash_writes:
        errs.append("a flash command was run")
    for n, d in enumerate(disks):
        for lba, cnt in (d.writes if d else ()):
            s = {v: k for k, v in FLAG.items()}.get(lba)
            if cnt != 1 or s is None or before[n][s] not in WORDS:
                errs.append("wrote a sector that was not ours: disk %d sector %d" % (n, lba))
    if want == "QTS" and r.atags.get("cmdline") != QTS_ARGS:
        errs.append("QTS got the wrong command line: %r" % r.atags.get("cmdline"))
    if want != "QTS" and ("feather.slot=%s feather.disk=%s" % (want[5], want[4])) not in r.atags["cmdline"]:
        errs.append("our image got the wrong command line: %r" % r.atags["cmdline"])
    return ["%s: %s" % (case, e) for e in errs]


failed = []


def check(name, ok, detail=""):
    print(("ok    " if ok else "FAIL  ") + name + (": " + str(detail) if detail and not ok else ""), flush=True)
    if not ok:
        failed.append(name)


def explore(quick):
    both = [dict(a=x, b=y) for x in STATES for y in STATES]
    cases = []
    for f0, f1 in itertools.product(both, both):
        for v0, v1 in ((VALID[0], VALID[0]), (VALID[1], VALID[0]), (VALID[3], VALID[2]), (VALID[3], VALID[3])):
            cases.append(((f0, v0), (f1, v1)))
    for f, v in itertools.product(both, VALID):
        cases += [((f, v), None), (None, (f, v))]
    cases.append((None, None))
    if quick:
        cases = random.Random(1).sample(cases, 150)
    with multiprocessing.Pool(4, maxtasksperchild=50) as p:
        errs = [e for r in p.imap_unordered(one, cases, 10) for e in r]
    check("%d combinations of markers, good and bad images, missing disks" % len(cases), not errs, errs[:3])


def termination():
    """With the model proven equal to U-Boot: from every state, unconfirmed starts always reach QTS."""
    worst = in_step = 0
    both = [dict(a=x, b=y) for x in STATES for y in STATES]
    for f0, f1 in itertools.product(both, both):
        d, n = [(f0, VALID[0]), (f1, VALID[0])], 0
        while True:
            what, f = model(d)
            if what == "QTS":
                break
            n += 1
            assert n < 9
            d = [(f[0], VALID[0]), (f[1], VALID[0])]
        worst = max(worst, n)
        if f0 == f1:
            in_step = max(in_step, n)
    check("unconfirmed starts before QTS: at most 2 with equal disks, at most 4 in any state",
          worst <= 4 and in_step <= 2, (worst, in_step))


def faults():
    armed, ok = dict(a="FN1+", b="FN2+"), VALID[0]
    blind = [None, "read", "write", "lie"]
    for f0, f1 in itertools.product(blind, blind):
        disks = [mkdisk(0, armed, ok, f0), mkdisk(1, armed, ok, f1)]
        r = start(NEW, disks)
        want = "IMG-0a" if f0 is None else "IMG-1a" if f1 is None else "QTS"
        check("disk faults %s / %s -> %s" % (f0, f1, want), r.what == want, r.what)
    rng = ("read", SLOT["a"] + 20, SLOT["a"] + 20)
    r = start(NEW, [mkdisk(0, armed, ok, rng), mkdisk(1, armed, ok)])
    check("one bad sector inside image a on disk 1 -> same image from disk 2", r.what == "IMG-1a", r.what)


def cuts():
    """Power fails before or after each write U-Boot makes. The next start must work."""
    ok, bad = VALID[0], []
    n = 0
    for f in (dict(a="FN1+", b="FN2+"), dict(a="FN2+", b="FN1+"), dict(a="FN1-", b="FN2-"), dict(a="FN1-", b="FN2+")):
        for when in ("before", "after"):
            for k in range(1, 9):
                disks = [mkdisk(0, f, ok), mkdisk(1, f, ok)]
                r = start(NEW, disks, power_cut_at=(when, k))
                if r.how != "POWERCUT":
                    break
                n += 1
                case = [(flags_of(d), ok) for d in disks]
                r2 = start(NEW, disks)
                if r2.what != model(case)[0]:
                    bad.append((f, when, k, r2.what))
    check("%d power cuts around U-Boot's own writes" % n, n >= 16 and not bad, bad)


def torn_settings():
    """The flash chip is erased and then programmed in 256-byte pages. Every state in between must start QTS."""
    size = int(L["ENV_BYTES"])

    def crc_ok(b):
        return struct.unpack("<I", b[:4])[0] == zlib.crc32(b[4:size]) & 0xFFFFFFFF
    # the text ends before 4096: a cut in the zero padding leaves 0xff there, so the checksum is wrong too
    states = [(new[:k] + b"\xff" * (len(new) - k)) for new in (NEW, OLD) for k in range(0, size)]
    check("no half-programmed settings block has a valid checksum (%d states)" % len(states),
          not any(crc_ok(s) for s in states))
    rnd = random.Random(2)
    half_erased = [bytes(b | rnd.getrandbits(8) & rnd.getrandbits(8) for b in OLD[:size]) + OLD[size:] for _ in range(6)]
    sample = [states[k] for k in (0, 1, 4, 255, 256, 1024, 2048, 2090, 2091, 4095)] + half_erased + [b"\0" * len(OLD)]
    disks = [mkdisk(0, dict(a="FN1+", b="FN2+"), VALID[0])] * 2
    got = [start(s, disks) for s in sample]
    check("%d of them started in U-Boot: always QTS" % len(sample),
          all(r.what == "QTS" and r.atags["cmdline"] == QTS_ARGS for r in got), [r.what for r in got])


def images():
    """Why boot/ insists on one uImage with a high load address."""
    armed = dict(a="FN1+", b="FN2+")

    def with_image(img, count_ok=True):
        d = [mkdisk(0, armed, VALID[0]), mkdisk(1, armed, VALID[0])]
        for x in d:
            x.write(SLOT["a"], pad(img))
        return start(NEW, d)
    big = bytes(random.Random(3).getrandbits(8) for _ in range(1 << 16)) * 224             # 14 MB
    r = with_image(uimage(b"IMG-big " + big[:28672 * 512 - 72], LOAD, LOAD))
    check("the largest image that fits a slot (14 MB) starts", r.what == "IMG-big", r.what)
    r = with_image(uimage(b"IMG-low " + big[:7000000], 0x8000, 0x8000))
    check("a 7 MB image with the usual load address 0x8000 destroys the running U-Boot", r.how.startswith("CRASH") or r.how != "BOOT", r.how)
    print("      (it ended as: %s)" % r.how)
    r = with_image(uimage(b"IMG-arch" * 99, LOAD, LOAD, arch=5))
    check("an image for another processor is refused, the other slot starts", r.what == "IMG-0b", r.what)
    r = with_image(bytes(512))
    check("a wiped first image: the other slot starts", r.what == "IMG-0b", r.what)
    m = with_image(multi(b"IMG-mult" * 99, b"ROOTFS" * 50, LOAD, LOAD))
    check("a kernel + ramdisk multi image also works", m.what == "IMG-mult" and "initrd" in m.atags, m.what)


def prior_art_claim():
    """Its docs say a damaged second image (bootm KERNEL INITRD) falls through to QTS. It resets instead."""
    env = [(n, "ide read 3000000 %x 10;bootm 3000000 3800000;run fn_stock" % SLOT["a"] if n == "bootcmd" else v) for n, v in STOCK_ENV]
    env += [("fn_stock", dict(mkenv.script())["fn_stock"])]
    d = mkdisk(0, dict(a="FN1+", b="FN2+"), VALID[0])
    d.write(SLOT["a"], pad(uimage(b"KERNEL  " * 100, LOAD, LOAD)))
    r = start(env_block(env), [d, d])
    check("bootm with a bad ramdisk resets the board, it does not fall through", r.how == "RESET", r.how)


def recovery():
    r = start(NEW, [None, None], button=True)
    check("the reset button still reaches QNAP's own recovery with the new settings", r.how == "RECOVERY", r.how)
    broken = bytearray(flash_image(OLD))
    broken[0x200000:0x200040] = b"\xff" * 64
    r = UBoot(UB, bytes(broken), [None, None]).run()
    check("without a valid QTS kernel in flash U-Boot stops and waits (so mtd1 must never be touched)", r.how == "PROMPT", r.how)


def owner_block():
    p = os.environ.get("FEATHER_ENV")
    if not p:
        print("skip  the owner's own settings block (set FEATHER_ENV)")
        return
    old = open(p, "rb").read()
    new = mkenv.make(old)[0]
    d = [mkdisk(n, dict(a="FN1+", b="FN2+"), VALID[0]) for n in (0, 1)]
    got = [start(old, d).what] + [start(new, d).what for _ in range(4)]
    check("the owner's block: old -> QTS, new -> a, b, QTS, a", got == ["QTS", "IMG-0a", "IMG-0b", "QTS", "IMG-0a"], got)


def slow_crc():
    d = [mkdisk(0, dict(a="FN1+", b="FN2+"), VALID[0]), None]
    r = start(NEW, d, fast_crc=False)
    check("same result with U-Boot's own checksum code", r.what == "IMG-0a", r.what)


if __name__ == "__main__":
    quick = "quick" in sys.argv[1:]
    owner_block()
    slow_crc()
    torn_settings()
    faults()
    cuts()
    images()
    prior_art_claim()
    recovery()
    termination()
    explore(quick)
    print("FAILED: %d" % len(failed) if failed else "all passed")
    sys.exit(bool(failed))
