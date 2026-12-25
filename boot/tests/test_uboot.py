#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The new boot settings against the NAS's real U-Boot code (see uboot_emu.py).

  FEATHER_UBOOT=/path/to/mtd0.bin [FEATHER_ENV=/path/to/mtd4.bin] ./test_uboot.py [quick]

Needs python3-unicorn. FEATHER_UBOOT is U-Boot from the backup of your own NAS, see boot/README.md. It cannot be part of this
project. Without it, the order of the starts is tested with an imitation of U-Boot (uboot_model.py), and the rest is left out.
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
import uboot_emu
import uboot_model
from uboot_emu import (Disk, env_block, flash_image, uimage, multi, STOCK_ENV, STOCK_ARGS)
UBoot = uboot_emu.UBoot if UB else uboot_model.UBoot

A = int(L["AREA_LBA"])
FLAG = {"a": A + int(L["FLAG_a"]), "b": A + int(L["FLAG_b"])}
SLOT = {"a": A + int(L["SLOT_a"]), "b": A + int(L["SLOT_b"])}
LOAD = int(L["IMAGE_LOAD"])
WORDS = L["FLAG_WORDS"].split()
KEEP = L["KEEP_WORDS"].split()
FLAG["keep"] = A + int(L["FLAG_keep"])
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
    for s, w in flags.items():
        d.write(FLAG[s], (w.encode() * 128)[:512])
    for s in "ab":
        d.write(SLOT[s], IMG[n, s, valid[s]])
    d.writes.clear()
    return d


def flags_of(d):
    if d is None:
        return None
    out = {}
    for s in FLAG:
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
    f = [dict(d[0], keep=d[0].get("keep", NONE)) if d else None for d in disks]

    def choose():
        for level in "12":
            for s in "ab":
                for n in (0, 1):
                    if f[n] and f[n][s] == "FN%s+" % level and disks[n][1][s]:
                        f[n][s] = "FN%s-" % level
                        o = f[1 - n]
                        if o and o[s] == "FN%s+" % level:
                            o[s] = "FN%s-" % level
                        return "IMG-%d%s" % (n, s)
    first = choose()
    if first:
        return first, f
    keep = [d["keep"] for d in f if d]
    ours = KEEP[0] in keep and KEEP[1] not in keep       # "QTS this time" on one disk is enough
    for d in f:
        for s in d or ():
            if d[s] in WORDS + KEEP:
                d[s] = d[s][:3] + "+"
    return (ours and choose()) or "QTS", f


NONE = "\0\0\0\0"
STATES = WORDS + [NONE]
VALID = [dict(a=True, b=True), dict(a=False, b=True), dict(a=True, b=False), dict(a=False, b=False)]


def one(case):
    disks = [None if c is None else mkdisk(n, *c) for n, c in enumerate(case)]
    before = [flags_of(d) for d in disks]
    r = start(NEW, disks, fast_cp=True)
    want, flags = model(case)
    after = [flags_of(d) for d in disks]
    errs = []
    if r.what != want or after != flags:
        errs.append("got %s %s, expected %s %s" % (r.what, after, want, flags))
    if r.watchdog != (want != "QTS"):
        errs.append("watchdog on: %s" % r.watchdog)
    if r.flash_writes:
        errs.append("a flash command was run")
    for n, d in enumerate(disks):
        for lba, cnt in (d.writes if d else ()):
            s = {v: k for k, v in FLAG.items()}.get(lba)
            if cnt != 1 or s is None or before[n][s] not in WORDS + KEEP:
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
    # The same with the marker "keep", which can also be different on both disks
    rnd = random.Random(3)

    def kept(c, k):
        return c and (dict(c[0], keep=k), c[1])
    cases += [(kept(a, rnd.choice(KEEP + [NONE])), kept(b, rnd.choice(KEEP + [NONE]))) for a, b in rnd.sample(cases, len(cases) // 2)]
    if quick:
        cases = random.Random(1).sample(cases, 150)
    with multiprocessing.Pool(int(os.environ.get("JOBS", "2")), maxtasksperchild=25) as p:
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
    # While QTS runs it may copy one disk's area over the other. The result is one of the states above, so the
    # same limit holds again: it cannot give more tries than any other state
    for f0, f1 in itertools.product(both, both):
        for side in (0, 1):
            d = [(f0, VALID[0]), (f1, VALID[0])]
            while model(d)[0] != "QTS":
                d = [(x, VALID[0]) for x in model(d)[1]]
            keep = model(d)[1][side]
            d, n = [(keep, VALID[0]), (dict(keep), VALID[0])], 0
            while model(d)[0] != "QTS":
                d, n = [(x, VALID[0]) for x in model(d)[1]], n + 1
            worst = max(worst, n + 2)                       # both disks are equal now: at most 2
    check("unconfirmed starts before QTS: at most 2 with equal disks, at most 4 in any state",
          worst <= 4 and in_step <= 2, (worst, in_step))


def order():
    """After the first confirmation: our versions in turn for as long as one can be loaded. The model is proven equal to U-Boot"""
    both = [dict(a=x, b=y) for x in STATES for y in STATES]

    def life(flags, valid, starts):
        d, got = [(dict(f), v) if f else None for f, v in zip(flags, valid)], []
        for _ in range(starts):
            what, f = model(d)
            got.append(what)
            d = [(x, v) if x else None for x, v in zip(f, valid)]
        return got
    bad, n = [], 0
    for f, v, k in itertools.product(both, VALID, KEEP + [NONE]):
        # What U-Boot can choose: a complete image whose marker is one of our words
        can = any(v[s] and f[s] in WORDS for s in "ab")
        for disks in ((dict(f, keep=k), None), (None, dict(f, keep=k)), (dict(f, keep=k), dict(f, keep=k)), (dict(f, keep=NONE), dict(f, keep=k))):
            got, n = life(disks, (v, v), 12), n + 1
            if k == KEEP[0] and can and "QTS" in got:
                bad.append(("QTS although ours can start", f, v, got))
            if k == KEEP[1] and can and (got.count("QTS") != 1 or got.index("QTS") > 2):
                bad.append(("not once QTS, and at most two starts before it", f, v, got))
            if k == NONE and "QTS" not in got[:5]:
                bad.append(("no QTS in five starts, although nobody has confirmed anything", f, v, got))
            if not can and set(got) != {"QTS"}:
                bad.append(("nothing to start, but no QTS", f, v, got))
    check("%d states, 12 starts each that nobody confirms: ours in turn after the first confirmation, QTS once if asked for, "
          "QTS as before without it" % n, not bad, bad[:2])
    f = dict(a="FN1+", b="FN2+", keep=KEEP[0])
    check("both versions get their turn", life((f, f), (VALID[0],) * 2, 6) == ["IMG-0a", "IMG-0b"] * 3, life((f, f), (VALID[0],) * 2, 6))
    # And the script itself, not only the model
    d, got = [mkdisk(n, f, VALID[0]) for n in (0, 1)], []
    for _ in range(5):
        got.append(start(NEW, d).what)
    check("the same in U-Boot", got == ["IMG-0a", "IMG-0b"] * 2 + ["IMG-0a"], got)
    got = [start(NEW, [None, None]).what, start(NEW, [mkdisk(0, f, VALID[3]), None]).what]
    check("without disks, or with damaged versions only: QTS", got == ["QTS", "QTS"], got)
    d = [mkdisk(n, dict(a="FN1-", b="FN2-", keep=KEEP[1]), VALID[0]) for n in (0, 1)]
    got = [start(NEW, d).what for _ in range(3)]
    check("after \"rescue\": QTS once, then ours again", got == ["QTS", "IMG-0a", "IMG-0b"], got)
    d = [mkdisk(n, f, VALID[0], "write") for n in (0, 1)]
    check("no disk takes a marker: QTS, nothing is started twice from the same one", start(NEW, d).what == "QTS")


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
    kept = [dict(a="FN1-", b="FN2-", keep=k) for k in KEEP] + [dict(a="FN1+", b="FN2-", keep=KEEP[0])]
    for f in [dict(a="FN1+", b="FN2+"), dict(a="FN2+", b="FN1+"), dict(a="FN1-", b="FN2-"), dict(a="FN1-", b="FN2+")] + kept:
        for when in ("before", "after"):
            for k in range(1, 12):
                disks = [mkdisk(0, f, ok), mkdisk(1, f, ok)]
                r = start(NEW, disks, power_cut_at=(when, k))
                if r.how != "POWERCUT":
                    break
                n += 1
                case = [(flags_of(d), ok) for d in disks]
                r2 = start(NEW, disks)
                if r2.what != model(case)[0] or (f.get("keep") == KEEP[0] and r2.what == "QTS"):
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


def watchdog():
    d = lambda: [mkdisk(n, dict(a="FN1+", b="FN2-"), VALID[0]) for n in (0, 1)]
    r = start(NEW, d())
    check("our image starts with the watchdog at its maximum, U-Boot's own timer untouched", r.what == "IMG-0a" and r.watchdog and
          r.timer_writes == [(0x20300, 3), (0x20324, 0xFFFFFFFF), (0x20108, 2), (0x20300, 0x13)], r.timer_writes)
    refused = d()
    for x in refused:
        x.write(SLOT["a"], pad(uimage(b"IMG-arch" * 99, LOAD, LOAD, arch=5)))
    r = start(NEW, refused)
    check("bootm refuses the image after that: watchdog off again before QTS starts", r.what == "QTS" and not r.watchdog and r.timer_writes[4:] == [(0x20300, 3), (0x20108, 0)], r.timer_writes)
    r = start(NEW, [None, None])
    check("nothing to start: the watchdog registers are never touched", r.what == "QTS" and not r.timer_writes, r.timer_writes)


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


def stage2():
    """QNAP's boot command copies 2 MB and then 9 MB, and both ends meet: in flash and in RAM. So one image of
    up to 11 MB at 0x200000 starts without any change to the settings, even when they are destroyed."""
    big = bytes(random.Random(5).getrandbits(8) for _ in range(1 << 16)) * 176

    def flash(env, size):
        f = bytearray(flash_image(env))
        img = uimage(b"IMG-flash" + big[:size - 73], LOAD, LOAD)
        f[0x200000:0x200000 + len(img)] = img
        return bytes(f)

    def go(env, size, disks=(None, None)):
        u = UBoot(UB, flash(env, size), list(disks))
        r = u.run()
        ok = r.how == "BOOT" and bytes(u.uc.mem_read(r.regs[3], 9)) == b"IMG-flash" and bytes(u.uc.mem_read(r.regs[3] + 9, size - 73)) == big[:size - 73]
        return "flash" if ok else r.how
    limit = 11 << 20
    off = [mkdisk(n, dict(a="\0\0\0\0", b="\0\0\0\0"), VALID[0]) for n in (0, 1)]
    names = {"stock settings": (OLD, (None, None)), "erased settings": (b"\xff" * len(OLD), (None, None)),
             "our settings, no disks": (NEW, (None, None)), "our settings, disks with markers off": (NEW, off)}
    for name, (env, disks) in names.items():
        check("stage 2: an 11 MB image in flash starts with %s" % name, go(env, limit, disks) == "flash", go(env, limit, disks))
    check("stage 2: one byte more does not", go(NEW, limit + 1) == "PROMPT", go(NEW, limit + 1))
    armed = [mkdisk(n, dict(a="FN1+", b="FN2+"), VALID[0]) for n in (0, 1)]
    u = UBoot(UB, bytes(flash(NEW, limit)[:0x500000]) + b"\xff" * (11 << 20), armed)
    r = u.run()
    # In daily use: a good start from flash leaves the disk markers on "tried". U-Boot arms them on its way to
    # the flash image, so the start after an unconfirmed one comes from the disk
    tried, got = [mkdisk(n, dict(a="FN1-", b="\0\0\0\0"), VALID[0]) for n in (0, 1)], []
    for _ in range(4):
        v = UBoot(UB, flash(NEW, limit), tried)
        q = v.run()
        got.append(bytes(v.uc.mem_read(q.regs[3], 6)) if q.how == "BOOT" else q.how)
    check("stage 2: unconfirmed starts go flash, disk, flash, disk", got == [b"IMG-fl", b"IMG-0a"] * 2, got)
    check("stage 2: half-written flash with an armed copy on a disk: starts from the disk", r.how == "BOOT" and bytes(u.uc.mem_read(r.regs[3], 6)) == b"IMG-0a", r.how)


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
    if "stage2" in sys.argv[1:]:
        stage2()
        sys.exit(bool(failed))
    if not UB:
        order()
        faults()
        cuts()
        watchdog()
        termination()
        explore(quick)
        print("FAILED: %d" % len(failed) if failed else "SKIPPED: the real U-Boot code, set FEATHER_UBOOT to the mtd0.bin of the flash backup")
        sys.exit(bool(failed))
    owner_block()
    order()
    stage2()
    slow_crc()
    torn_settings()
    faults()
    cuts()
    images()
    watchdog()
    prior_art_claim()
    recovery()
    termination()
    explore(quick)
    print("FAILED: %d" % len(failed) if failed else "all passed")
    sys.exit(bool(failed))
