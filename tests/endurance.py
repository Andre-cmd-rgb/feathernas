#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""A busy life for one emulated NAS, for hours: people work with their files over SMB and on the page, and meanwhile something happens.
Started by hand, no workflow does it.

  endurance.py IMAGE [MINUTES] [--seed N] [--stop] [--only WORD] [--until N] [--work DIR] [--prepared FOLDER]

MINUTES: 120 if not given. --seed: another one each time, and it is printed. --stop: ends at the first finding instead of going on
--only: only these pieces of life (see PIECES, a part of the name is enough). --until: ends after this stretch
--prepared: begins with a NAS that tests.py --prepare has made, 3 minutes sooner. WORK must have the key of that run (id, id.pub)
Env: SLOW as for emu.py. Needs the same packages as tests/run.sh

It goes in stretches. In each of them four lanes work at the same time, three over SMB and one on the page, each with files of its own,
and one piece of life happens. Then everything that the NAS has confirmed is compared with the list that only this program has, and
everybody tries what they may and may not do. What it counts is memory, open files, programs, /run, the kernel's log, lights and messages.
The seed fixes who does what and in which order. How the lanes meet is another one each time, so a finding may need some tries.
"""
import argparse
import collections
import concurrent.futures
import hashlib
import http.client
import json
import os
import random
import re
import shlex
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

import emu
import tests as T
from tests import PW, Failed, check

CTL = "/usr/lib/feather/feather-ctl "
OWNER = "robin"
NAMES = ["anna", "ben", "clara", "marc", "opa", "tv"]
FOLDERS = ["Photos", "Family videos", "Music", "Taxes 2026", "back-up_1", "Kids"]
LEVELS = ("none", "read", "write")
BIN = "Recycle bin"
THEIRS = "of the owner.dat"
COPIES, STICK = "USB copies", "CAMERA"
RULED = "Own"          # this folder in each share can have rules of its own
LANES = 4              # the last one works on the page
OPS = 40               # what each lane does in one stretch at least. It goes on until the piece of life is over
LANE_BYTES, LANE_FILES = 6 << 20, 50   # more than that, and a lane deletes something first
BIN_BYTES = 24 << 20
# What came over SMB is on the disks after this time without anybody asking: 30 s until the kernel writes, 5 s until it looks, commit=15
SETTLED = 60
MAX_FINDINGS = 12


# ======== The pieces of life ========
# One more is one more function: @piece("name"), with `life` and its own random numbers. It runs while the lanes work. What it causes and
# what is not a fault goes into what it returns: Fine(...). If it keeps files, put their checksums into life.others, then they are
# compared as well. A new check for the end of each stretch is a function with @after.
# Places for what comes later: torrents, a VPN that goes away, one recycle bin for everything.

PIECES, CHECKS = {}, []


class Wrong(Failed):
    """A complete answer with other content. Nothing excuses that, a broken connection may be excused"""


class Fine:
    """What may be seen after a piece without being a finding"""
    def __init__(self, red=False, beep=False, log=(), notes=()):
        self.red, self.beep, self.log, self.notes = red, beep, tuple(log), tuple(notes)


def piece(name, ends=False):
    """ends: the NAS starts again. Such pieces come rarely in between, so that growth has time to show"""
    def wrap(f):
        PIECES[name] = (f, ends)
        return f
    return wrap


def after(f):
    CHECKS.append(f)
    return f


@piece("nothing special")
def quiet(life, r):
    return Fine()


@piece("people and folders change")
def household(life, r):
    for _ in range(6):
        life.change(r)
        time.sleep(r.uniform(0, 3))
    return Fine(log=[r"sock_read failed: -108"])   # the connections of whoever has lost something are ended


# The disk itself may complain. The mirror (md) and its file system never may: the other disk is there
LOOSE = [r"I/O error(, dev | on dev | on )sd[a-z]", r"^md/raid1:md\d+: Disk failure on sd", r"^watch: .*[Dd]isk", r"^watch: sd\S+ is not in the mirror, try"]


# What may be seen while there is only one disk, and at the next start
MISSING = Fine(red=True, beep=True, log=[*LOOSE, r"not clean -- starting background"], notes=[r"lost its power", r"^The NAS has started with Disk \d only"])


def pull(life, bay):
    n, life.pulled = life.nas, bay
    n.sh(f"echo 1 > /sys/block/$(/usr/lib/feather/bays | sed -n 's/^{bay} //p')/device/delete")
    check(n.wait(lambda: life.suite.status()["missing"] == 1, 60, 2), f"disk {bay + 1} is out, and nobody notices: {life.suite.status()}")
    check(n.wait(lambda: n.pic.last("status") == "status-red-1hz", 60), f"a disk is missing, and the light is {n.pic.last('status')}")


@piece("a disk is loose")
def loose(life, r):
    n, bay = life.nas, r.randrange(2)
    pull(life, bay)
    time.sleep(r.uniform(5, 30))
    n.sh(T.RESCAN)
    life.pulled = None
    check(n.wait(lambda: life.suite.status()["missing"] == 0, 150, 3), f"disk {bay + 1} is in again and was not taken: {life.suite.status()} {T.alerts(n)}")
    life.suite.synced()
    return Fine(red=True, beep=True, log=LOOSE)


@piece("a USB stick is copied")
def stick(life, r):
    n = life.nas
    if life.by_itself:
        life.stick_copied()
        n.sh("/usr/lib/feather/usb-copy", seconds=300)   # as with the button: everything is compared
        check(json.loads(n.sh("cat /run/feather/usb.json"))["state"] == "done", f"the USB copy ended with {n.sh('cat /run/feather/usb.json')}")
        return Fine()
    n.sh("/usr/lib/feather/usb-copy", seconds=300)
    j = json.loads(n.sh("cat /run/feather/usb.json"))
    check(j["state"] == "done", f"the USB copy ended with {j}")
    folder = n.sh("cd /srv/data; ls -d 'USB copies'/* | tail -n 1")
    # Only the newest one stays, else the disk fills up
    n.sh(f"cd '/srv/data/USB copies' && for d in *; do [ \"USB copies/$d\" = '{folder}' ] || rm -rf \"$d\"; done")
    life.others = {f"{folder}/{p}": h for p, h in life.on_stick.items()}
    return Fine()


@piece("the work of the night")
def night(life, r):
    n = life.nas
    # crond leaves out one look after a jump of hours, so not right before 04:10
    n.sh("date -u -s \"@$(($(date +%s) / 86400 * 86400 + 86400 + 4 * 3600 + 8 * 60 + 30))\"")
    since = int(n.sh("date +%s"))
    looked = lambda: json.loads(n.ssh("cat /run/feather/update.json") or '{"checked":0}')["checked"] >= since
    check(n.wait(looked, 240, 4), f"nobody has looked for updates at 04:10: {n.sh('date; cat /run/feather/update.json')}")
    n.sh(CTL + "tidy", seconds=120)
    n.sh(f"date -u -s @{int(time.time())}")
    return Fine()


@piece("the clock jumps")
def clock(life, r):
    n = life.nas
    for day in r.sample(["2000-01-01", "2039-06-01", "2027-03-28", "2025-10-26"], 2):
        n.sh(f"date -u -s '{day} 00:59:50'")
        time.sleep(r.uniform(8, 20))
    n.sh(f"date -u -s @{int(time.time())}")
    return Fine()


@piece("the two disks are compared")
def compare_disks(life, r):
    s = life.suite
    s.synced()
    s.nas.sh("/usr/lib/feather/disks check")
    s.synced()
    check(s.status()["mismatches"] == 0, f"the halves of the mirror differ: {s.status()}")
    return Fine()


@piece("a clean restart", ends=True)
def restart(life, r):
    time.sleep(r.uniform(3, 12))

    def go():
        check(life.nas.reboot() == "reset", "it did not restart: " + life.nas.console()[-600:])
        life.last_words()
    life.down("restart", go)
    return Fine()


@piece("a power cut", ends=True)
def cut(life, r):
    time.sleep(r.uniform(3, 15))
    after_cut = Fine(log=[r"not clean -- starting background", r"recovery"], notes=[r"lost its power"])

    def go():
        life.power_cut()
        if r.random() < 0.4:  # and one more while it starts
            check(life.nas.start(disks=life.disks, **life.how) != "QTS", "the boot loader fell back to QTS")
            time.sleep(r.uniform(2, 40) * emu.SLOW)
            life.nas.kill()
            life.fine, life.log_from = after_cut, 0.0
            life.last_words()
            life.say("cut again during the start")
    life.down("cut", go)
    return after_cut


@piece("a power cut while a disk is out", ends=True)
def cut_alone(life, r):
    """The other disk is in again at the next start. What was saved meanwhile is only on one of them"""
    life.fine = Fine(red=True, beep=True, log=LOOSE)
    pull(life, r.randrange(2))
    time.sleep(r.uniform(5, 40))
    life.down("cut", life.power_cut)
    life.pulled = None
    check(life.nas.wait(lambda: life.suite.status()["missing"] == 0, 150, 3), f"the disk that was out was not taken: {life.suite.status()} {T.alerts(life.nas)}")
    life.suite.synced()
    return Fine(red=True, beep=True, log=[*LOOSE, r"not clean -- starting background"], notes=[r"lost its power"])


@piece("one disk only, then both again", ends=True)
def alone(life, r):
    """The NAS starts with one of the two disks and is used. The other one still has the state of before, and must never win. Sometimes they are
    in each other's place afterwards"""
    life.fine = MISSING
    both, stays = list(life.disks), r.randrange(2)
    life.end_somehow(r, "one disk only", [d if i == stays else None for i, d in enumerate(both)])
    check(life.suite.status()["missing"] == 1, f"with one disk: {life.suite.status()}")
    time.sleep(r.uniform(10, 40))
    if r.random() < 0.5:
        both.reverse()
        life.say("the disks change places")
    life.end_somehow(r, "both disks again", both)
    life.whole_again("after a time with one disk only")
    return MISSING


@piece("a disk is replaced by a new one", ends=True)
def renewed(life, r):
    """Then the NAS starts with the new one alone: has it really got everything? And the old one that was not there is caught up"""
    life.fine, bay = MISSING, r.randrange(2)
    life.new_disks += 1
    old, new = life.disks[bay], emu.Disk(os.path.join(life.nas.work, f"new{life.new_disks}.img"))
    life.end_somehow(r, "a new disk", [new if i == bay else d for i, d in enumerate(life.disks)])
    os.unlink(old.path)
    n = life.nas
    name = n.sh(f"/usr/lib/feather/bays | sed -n 's/^{bay} //p'")
    n.wait(lambda: not json.loads(n.sh("/usr/lib/feather/disks list"))["looking"], 120, 3)
    n.sh(f"/usr/lib/feather/disks replace {name}", seconds=1800)  # as long as the page waits: the new disk gets the system first
    life.whole_again("with a new disk", 1500)
    # These disks are so small that they are the same before the new one has its copy of the system. On the NAS that takes hours, not a minute
    # First only a look at the markers, the last thing that it gets. "armed" reads two images from each disk, and here all the time somebody copies: that has taken three minutes
    marks = "for i in a b; do dd if=/dev/%s bs=512 skip=$((%d + $(sed -n \"s/^FLAG_$i=//p\" /usr/lib/feather/layout.conf))) count=1 2> /dev/null | head -c 4; done" % (name, emu.L["AREA_LBA"])
    n.wait(lambda: "FN1+" in n.sh(marks), 600, 5)
    check(name in n.sh("/usr/lib/feather/boot-ctl armed", seconds=400), f"the new disk cannot start the NAS: {n.sh('/usr/lib/feather/boot-ctl armed; dmesg | tail -20', seconds=400)}")
    both = list(life.disks)
    life.end_somehow(r, "the new disk alone", [d if i == bay else None for i, d in enumerate(both)])
    life.all_there()
    life.end_somehow(r, "both disks again", both)
    life.whole_again("after the new disk was alone")
    # If the plug was pulled while settings were stored, and the old disk was the first to get them, the new one went on without that change
    # for as long as it was alone. Then the page says so, as it should, and the newest ones are in use
    return Fine(MISSING.red, MISSING.beep, MISSING.log, [*MISSING.notes, r"had other settings of this NAS, from an earlier time\. The newest ones are in use"])


@piece("a disk stops working", ends=True)
def broken(life, r):
    """It is still there, but does nothing any more. The kernel throws it out. It must not come back by itself, not even if it seems to work after a
    restart. "Try again" on the page takes it back"""
    if not life.how:
        life.say("left out: this emulator is asked for disks that can fail only together with their cache")
        return Fine()
    life.fine, bay, n = MISSING, r.randrange(2), life.nas
    n.fault(bay, fail=True)
    life.pulled = bay
    check(n.wait(lambda: "stopped working" in T.alerts(n), 300, 3), f"disk {bay + 1} does nothing any more, and nobody says so: {T.alerts(n)!r} {life.suite.status()}")
    time.sleep(r.uniform(5, 20))
    n.fault(bay)
    if r.random() < 0.6:
        life.end_somehow(r, "a start with a disk that had failed", life.disks)
    time.sleep(40)
    check(life.suite.status()["missing"] == 1 and "stopped working" in T.alerts(n), f"a disk that had failed came back by itself: {life.suite.status()} {T.alerts(n)!r}")
    life.page.do("disks", "retry")
    life.pulled = None
    life.whole_again("after Try again")
    return MISSING


@piece("a power cut right after a change", ends=True)
def cut_after_change(life, r):
    """As soon as the page says that somebody has other rights, or is gone, that has to be stored. right_people looks at it after the start"""
    time.sleep(r.uniform(2, 8))
    for _ in range(3):
        life.change(r)
    life.down("cut", lambda: life.power_cut(aim=False))
    return Fine(log=[r"not clean -- starting background", r"sock_read failed: -108"], notes=[r"lost its power"])


# ======== What the NAS has said, and what must be there ========

Step = collections.namedtuple("Step", "at state said sure smb moved")   # state: checksum, None = not there


class Files:
    """The list outside the NAS. For each path the steps since its state was last seen for certain. A step counts from when it was asked for
    (said=False) to when the NAS has confirmed it. sure: a power cut may not take it back"""
    def __init__(self):
        self.steps, self.lock = {}, threading.RLock()
        self.bins = {}          # folder -> checksums that were moved or deleted: they are in it somewhere, most of them in its recycle bin
        self.given_up = set()   # replaced or deleted for good
        self.sizes = collections.defaultdict(int)
        self.cut_at = 0
        self.twice = set()      # paths whose name is in the recycle bin already

    def asked(self, changes, smb):
        """changes: [(path, state, moved)]"""
        with self.lock:
            for path, state, moved in changes:
                self.steps.setdefault(path, [Step(0, None, True, True, False, False)]).append(Step(time.time(), state, False, False, smb, moved))

    def said(self, changes):
        with self.lock:
            for path, _, _ in changes:
                old = self.steps[path][-1]
                if old.at < self.cut_at:   # the answer came just before the power cut, and is told here only now
                    continue
                self.steps[path].append(old._replace(at=time.time(), said=True, sure=not old.smb))
                if old.moved:
                    self.bins.setdefault(path.split("/")[0], set()).add(next(x.state for x in reversed(self.steps[path]) if x.state))

    def open_steps(self, path):
        """The last certain state and all after it"""
        steps = self.steps[path]
        first = max(i for i, x in enumerate(steps) if x.said)
        return steps[first:]

    def certain(self, path):
        s = self.open_steps(path)
        return len({x.state for x in s}) == 1 and s[0].state

    def power_cut(self, at):
        with self.lock:
            self.cut_at = time.time()
            kept, young = set(), set()
            for path, steps in self.steps.items():
                keep = max(i for i, x in enumerate(steps) if x.said and (x.sure or x.at < at - SETTLED))
                kept |= {x.state for x in steps[:keep + 1]}
                young |= {x.state for x in steps[keep + 1:]}
                self.steps[path] = [steps[keep]] + [x._replace(said=False) for x in steps[keep + 1:]]
            self.given_up |= young - kept - {None}   # it came too late, so it need not be anywhere

    def seen(self, there, wrong):
        """there: path -> checksum, from the NAS. Everything is on the disks now"""
        halves = 0
        where = collections.defaultdict(set)
        for path, h in there.items():
            where[path.split("/")[0]].add(h)
        with self.lock:
            for path, steps in list(self.steps.items()):
                now, folder, open_ = there.get(path), path.split("/")[0], self.open_steps(path)
                may = {x.state for x in open_}
                if now not in may:
                    # Broken off, or the power was cut before it was on the disks. But never the whole of another file
                    if now and any(x.smb and x.state and not x.said for x in open_) and self.sizes.get(now, 0) < 16:
                        halves += 1
                    else:
                        wrong(f"{path}: should be {' or '.join(self.word(x) for x in may)}, is {self.word(now)}")
                for x in open_[1:] if now is None else ():
                    if x.moved and x.state is None:
                        old = next((y.state for y in reversed(open_[:open_.index(x)]) if y.state), None)
                        if old and old not in where[folder] and old not in self.given_up:
                            wrong(f"{path} was moved or deleted, and {self.word(old)} is nowhere in {folder}")
                if now:
                    self.steps[path] = [Step(time.time(), now, True, True, False, False)]
                else:
                    del self.steps[path]
            for path in there:
                if path not in self.steps and f"/{BIN}/" not in path:
                    wrong(f"{path} is there, and nobody has made it")
                    self.steps[path] = [Step(time.time(), there[path], True, True, False, False)]
            for folder, must in self.bins.items():
                lost = must - where[folder] - self.given_up
                if lost:
                    wrong(f"{len(lost)} deleted files are not in the recycle bin of {folder} any more: {[self.word(x) for x in lost][:3]}")
            self.bins = collections.defaultdict(set)
            for path, h in there.items():
                if f"/{BIN}/" in path:
                    self.bins[path.split("/")[0]].add(h)
        return halves

    def size(self, h, data):
        self.sizes[h] = len(data)
        if len(data) < 16:   # others may have the same content, so nobody can say where this one is
            self.given_up.add(h)

    def word(self, state):
        return "not there" if state is None else f"{state[:8]} ({self.sizes.get(state, '?')} bytes)"


class Page(T.Browser):
    """The page with a list of files"""
    def do(self, *words, secret=None):
        """Another change may take a while, for example storing the settings on a slow disk. Then the page asks to try again in a minute"""
        end = time.time() + 60 * emu.SLOW
        while True:
            # The NAS gives its own tools up to two minutes for the disks. Whoever asks has to wait longer than that, or nobody hears what they say
            code, j = self.ask("/api/do", [("a", w) for w in words] + ([("s", secret)] if secret is not None else []), seconds=200)
            if code == 200 and j.get("ok"):
                return j
            if "busy with another change" not in str(j) or time.time() > end:
                raise Failed(f"page: {words}: {code} {j}")
            time.sleep(5)

    def raw(self, path, body, **head):
        q = urllib.request.Request(self.base + path, data=body, headers={"Cookie": self.cookie, "Origin": self.base, "X-Feather-Token": self.token, **{k.replace("_", "-"): v for k, v in head.items()}})
        return self.answer(q)

    @staticmethod
    def answer(q):
        try:
            with urllib.request.urlopen(q, timeout=120 * emu.SLOW) as a:
                return a.read()
        except urllib.error.HTTPError as e:
            raise Failed(f"page: {e.code} {e.read()[:300]!r}") from None

    def files(self, word, path="", *names, **more):
        quote = urllib.parse.quote
        body = "&".join([f"do={word}"] + ([f"path={quote(path)}"] if path else []) + [f"name={quote(x)}" for x in names] + [f"{k}={quote(v)}" for k, v in more.items()])
        lines = [json.loads(x) for x in self.raw("/api/files", body.encode()).decode().split("\n") if x]
        if not lines or lines[-1].get("ok") is not True:
            raise Failed(f"page: {word} {path} {names} {more}: {lines[-1:]}")
        return lines

    def put(self, path, data, how="new"):
        j = json.loads(self.raw("/api/put", data, X_Feather_File=f"path={urllib.parse.quote(path)}&how={how}&time=1700000000").decode().strip().split("\n")[-1])
        if j.get("ok") is not True:
            raise Failed(f"page: upload {path} ({how}): {j}")
        return j["name"]

    def get(self, folder, name):
        q = urllib.request.Request(self.base + "/get/" + self.files("get", folder, name)[-1]["id"], headers={"Cookie": self.cookie})
        return self.answer(q)


class Life:
    def __init__(self, image, work, seed, prepared, stop=False, only=""):
        self.seed, self.stop, self.image, self.only = seed, stop, image, only
        self.suite = T.Suite(open(image, "rb").read(), work, prepared)
        self.story, self.findings, self.stretch, self.what = [], [], 0, "the beginning"
        self.files, self.others = Files(), {}
        self.people, self.gone, self.access, self.rules = {OWNER: PW}, {}, {}, {}
        # Disks that lose what they have not flushed when the power is cut, if the emulator has them
        self.pulled = None   # the bay of a disk that is out
        # With its usual 1 GB of translated code, QEMU stands still for up to 8 s when much memory gets a new use, and with it the whole NAS
        calm = ("-accel", "tcg,tb-size=128")
        self.how, self.cuts, self.by_itself = {"odd": "cache", "args": calm} if hasattr(emu.Nas, "cut_power") else {}, 0, False
        self.disks, self.new_disks = [], 0
        self.made, self.ready = set(), set()   # folders that have places for the lanes, and those that they may use now
        self.dead = self.beside = False
        self.lock = threading.RLock()          # for people, access and rules
        self.rough = []                        # [from, to, who or None, why]: then an answer may be an error
        self.up, self.over = threading.Event(), threading.Event()   # over: the piece of life has ended
        self.part, self.told, self.known, self.wrong_tries = "work", collections.Counter(), set(), 0
        self.before, self.repeated = {}, collections.Counter()
        self.old_passwords = []                # (person, password), the newest last
        self.base, self.log_from, self.samples, self.halves, self.done = None, 0.0, [], 0, collections.Counter()
        self.log = open(os.path.join(work, "story.txt"), "w", encoding="utf-8")

    # --- Telling ---
    def say(self, text):
        line = f"{time.strftime('%H:%M:%S')} {self.stretch}: {text}"
        self.story.append(line)
        self.log.write(line + "\n")
        self.log.flush()

    def finding(self, text, same=None):
        """One fault can show itself many times. So each part of a stretch counts once, and the next few are only told. What was found in an
        earlier stretch already does not count again, or a known fault would soon end the run. same: what makes it the same one"""
        self.say("FINDING " + text)
        same = self.part, re.sub(r"[0-9a-f]{8,}|\d+", "#", same or text)[:160]
        if self.before.setdefault(same, self.stretch) < self.stretch:
            self.repeated[same] += 1
            if self.repeated[same] == 1:
                print(f"  again in stretch {self.stretch}, from now on only in story.txt: {text[:300]}", flush=True)
            return
        with self.lock:
            self.told[self.stretch, self.part] += 1
            nth = self.told[self.stretch, self.part]
            if nth == 1:
                self.findings.append((self.stretch, self.what, text))
        if nth > 1:
            if nth < 6:
                print(f"  and: {text}", flush=True)
            return
        print(f"FINDING in stretch {self.stretch} ({self.what}): {text}\n  to see it again: {self.again()}", flush=True)
        if self.stop or len(self.findings) >= MAX_FINDINGS:
            raise Failed("enough findings")

    def again(self):
        return shlex.join(["tests/endurance.py", self.image, "--seed", str(self.seed), "--until", str(max(self.stretch, 1)), *(["--only", self.only] if self.only else [])])

    # --- The NAS ---
    @property
    def nas(self):
        return self.suite.nas

    def begin(self):
        s = self.suite
        n = s.mirror()
        self.disks = [s.a, s.b]
        s.synced()
        self.sign_in()
        self.page.do("setup", "finish")
        try:
            self.one_bin = bool(self.page.files("bin"))
        except Failed:
            self.one_bin = False
        # The account and the folder of the other tests
        n.sh(f"{CTL} share remove Files; {CTL} user remove nas; rm -rf /srv/data/Files", seconds=200)
        # A stick is plugged in all the time. Newer versions copy it by themselves after each start if that is chosen, older ones when somebody asks
        self.by_itself = T.exists(n, "/usr/lib/feather/usb-plugged")
        if self.by_itself:
            n.sh(f"{CTL} usb when plugged")
        d = os.path.join(n.work, "stick")
        os.makedirs(d + "/Trip/2026")
        self.on_stick = {"Trip/2026/beach.jpg": T.rnd_file(d + "/Trip/2026/beach.jpg", 3 << 20, 7), "note.txt": T.rnd_file(d + "/note.txt", 1234, 8)}
        path = os.path.join(n.work, "stick.usb")
        with open(path, "wb") as f:
            f.truncate(24 << 20)
        subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", "-L", STICK, "-d", d, path], check=True)
        n.usb = [path]
        check(n.reboot() == "reset", "it did not restart")
        n.kill()
        s.again([s.a, s.b], **self.how)
        self.sign_in()
        self.up.set()
        for p in NAMES[:3]:
            self.user_add(p)
        r = random.Random(f"{self.seed}/begin")
        for f in FOLDERS[:4]:
            self.share_add(f, {p: r.choice(LEVELS) for p in NAMES[:3]} | {OWNER: "write"})

    def sign_in(self):
        b = T.owner(self.nas)
        self.page = Page(self.nas)
        self.page.token, self.page.cookie = b.token, b.cookie

    def down(self, why, go, disks=None):
        """The NAS goes away and comes back, with other disks if they are given. None is an empty bay"""
        spot = self.trouble(None, why)
        self.up.clear()
        read_log(self)
        go()
        self.nas.kill()
        if self.by_itself:
            self.one_more_picture()
        self.disks = disks or self.disks
        self.suite.again(self.disks, **self.how)
        self.sign_in()
        self.base, self.log_from, self.known, self.wrong_tries = None, 0.0, set(), 0
        spot[1] = time.time()
        self.up.set()
        self.say(f"up again after {why}")

    def end_somehow(self, r, why, disks):
        """In order, or by a power cut"""
        def go():
            if r.random() < 0.5:
                self.power_cut()
            else:
                check(self.nas.reboot() == "reset", "it did not restart: " + self.nas.console()[-600:])
                self.last_words()
        self.down(why, go, disks)
        self.pulled = None

    def whole_again(self, when, seconds=400):
        n, s = self.nas, self.suite
        check(n.wait(lambda: s.status()["missing"] == 0, 200, 3), f"{when} the mirror is not complete: {s.status()} {T.alerts(n)!r}")
        s.synced(seconds)

    def all_there(self):
        """While the lanes go on: whatever is certain before and after the look. Some files go away between "find" and "sha256sum", which is no fault.
        One that is there and cannot be read is found below, because its checksum is missing"""
        with self.files.lock:
            before = {p: self.files.certain(p) for p in self.files.steps}
        out = self.nas.sh("sync; echo 3 > /proc/sys/vm/drop_caches; cd /srv/data; find . -type f ! -path './lost+found/*' -print0 | xargs -0 -r sha256sum 2> /dev/null || true", seconds=300)
        there = {x[66:].removeprefix("./"): x[:64] for x in out.splitlines()}
        with self.files.lock:
            for p, h in before.items():
                if h and self.files.steps.get(p) and self.files.certain(p) == h and there.get(p) != h:
                    self.finding(f"{self.what}: {p} should be {self.files.word(h)}, is {self.files.word(there.get(p))}")

    def one_more_picture(self):
        """Something new comes onto the stick while the NAS is off"""
        name = f"new {len(self.on_stick)}.jpg"
        src = os.path.join(self.nas.work, "picture")
        self.on_stick[name] = T.rnd_file(src, 40_000 + len(self.on_stick), len(self.on_stick) + 100)
        r = subprocess.run(["debugfs", "-w", "-R", f'write {src} "{name}"', self.nas.usb[0]], capture_output=True, text=True)
        check("Allocated inode" in r.stdout, f"the stick could not be changed: {r.stdout} {r.stderr}")

    def stick_copied(self):
        """Since this start, the stick has been copied by itself"""
        n = self.nas
        told = lambda: json.loads(n.ssh("cat /run/feather/usb-last.json 2> /dev/null") or "{}")
        check(n.wait(told, 400, 3), f"the stick was not copied after the start: {n.sh('cat /run/feather/usb.json; dmesg | grep usb: | tail -5')}")
        check(told()["ok"], f"the copy of the stick says {told()}")
        self.others = {f"{COPIES}/{STICK}/Files/{p}": h for p, h in self.on_stick.items()}

    def last_words(self):
        """What the kernel has said since the last look, from the console of the NAS that has just ended"""
        bad_lines(self, self.nas.console().splitlines())

    def cut_disks(self):
        """As Nas.cut_power() of the emulator, but a bay may be empty. -> [lost, not flushed]"""
        n = self.nas
        there = [i for i, d in enumerate(self.disks) if d]
        marks = [f"{n.work}/fault{i}.cut" for i in there]
        for i in there:
            n.fault(i, cut=self.cuts * 10 + i)
        check(n.wait(lambda: all(os.path.exists(m) and open(m).read() for m in marks) or not n.alive(), 20, 0.02), "the disks do not say what they have lost")
        n.kill()
        got = [[int(x) for x in open(m).read().split()] for m in marks]
        for m in marks:
            os.unlink(m)
        return [sum(x) for x in zip(*got)]

    def power_cut(self, aim=True):
        lost = ""
        if self.how:
            self.cuts += 1
            if aim:
                self.aim(random.Random(f"{self.seed}/cut/{self.cuts}"))
        at = time.time()
        if self.how:
            lost = "{} of {} pieces that the disks had not flushed are lost".format(*self.cut_disks())
        self.nas.kill()
        for i in range(2 if self.how else 0):
            if os.path.exists(f"{self.nas.work}/fault{i}.record"):
                os.unlink(f"{self.nas.work}/fault{i}.record")
        self.last_words()
        self.files.power_cut(at)
        self.say(f"power cut. {lost}")

    def aim(self, r):
        """Most of the time there is nothing to lose on a disk: what is new is still in the memory of the NAS, or flushed. So this waits for the
        moment when a disk has got something and no flush after it"""
        disk = r.choice([i for i, d in enumerate(self.disks) if d and i != self.pulled])
        record, enough = f"{self.nas.work}/fault{disk}.record", r.choice([1, 4, 16, 64, 256]) << 10
        with open(record, "wb"):
            pass
        subprocess.Popen(["ssh", "-i", self.nas.key, "-p", str(self.nas.ports[22]), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                          "-o", "BatchMode=yes", "root@127.0.0.1", "sync; sleep 2; sync"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        end, at, waiting = time.time() + 20, 0, 0
        with open(record, "rb") as f:
            while time.time() < end and waiting < enough:
                f.seek(at)
                head = f.read(13)
                kind, _, size = struct.unpack(">BQI", head) if len(head) == 13 else (0, 0, 0)
                if not kind or os.path.getsize(record) < at + 13 + size:
                    time.sleep(0.002)
                    continue
                at += 13 + size
                waiting = waiting + size if kind == 1 else 0

    def trouble(self, who, why):
        spot = [time.time(), None, who, why]
        self.rough.append(spot)
        return spot

    def excused(self, since, who):
        now = time.time()
        return any((to is None or to >= since) and a <= now and (them is None or who in them) for a, to, them, _ in self.rough)

    # --- People and folders. The model changes with the NAS, and whoever is concerned may see an error meanwhile ---
    def may(self, p, f, place=""):
        with self.lock:
            level = self.access.get(f, {}).get(p, "none")
            if place and level != "none" and self.rules.get(f) is not None:
                level = self.rules[f].get(p, "none")
            return level

    def table(self, p):
        return {(f, x): self.may(p, f, x) for f in self.access for x in ("", RULED)}

    def edit(self, words, model, secret=None, also=()):
        with self.lock:
            old = {p: self.table(p) for p in self.people}
            keep = {k: json.loads(json.dumps(getattr(self, k))) for k in ("people", "access", "rules")}
            model()
            who = {p for p in old | self.people if p not in old or p not in self.people or old[p] != self.table(p)} | set(also)
            for k, v in keep.items():
                setattr(self, k, v)
            spot = self.trouble(who, " ".join(words))
        try:
            self.say(f"page: {' '.join(words)}")
            self.page.do(*words, secret=secret)
            with self.lock:
                model()
        finally:
            spot[1] = time.time() + 2

    def user_add(self, p, **levels):
        pw = f"{PW}-{p}-{len(self.gone)}"

        def model():
            self.people[p] = pw
            for f in self.access:
                self.access[f][p] = levels.get(f, "none")
        self.edit(["user", "add", p, *(f"{f}={x}" for f, x in levels.items())], model, secret=pw)

    def share_add(self, f, access):
        def model():
            self.access[f] = {p: access.get(p, "none") for p in self.people}
            self.rules[f] = None
        self.edit(["share", "add", f, *(f"{p}={x}" for p, x in access.items())], model)
        if f not in self.made:
            for place in ("", RULED):
                if place:
                    self.page.files("new", f, place)
                for lane in range(LANES):
                    self.page.files("new", "/".join(filter(None, [f, place])), f"lane {lane}")
                self.theirs(f, place)
        self.made.add(f)
        self.ready.add(f)

    def theirs(self, f, place):
        """A file of the owner, which nobody without the right to write may touch"""
        path, data = "/".join(filter(None, [f, place, THEIRS])), os.urandom(3000)
        new = [(path, hashlib.sha256(data).hexdigest(), False)]
        self.files.size(new[0][1], data)
        self.files.asked(new, False)
        self.page.put(path, data)
        self.files.said(new)

    def change(self, r):
        with self.lock:
            others = [p for p in self.people if p != OWNER]
            free = [p for p in NAMES if p not in self.people]
            shares, away = list(self.access), [f for f in FOLDERS if f not in self.access]
        what = r.choices(["add", "remove", "password", "share", "person", "rules", "away", "back"], [2, 1, 1, 4, 3, 3, 1, 2])[0]
        levels = lambda: {p: r.choice(LEVELS) for p in others}
        if what == "add" and free:
            self.user_add(r.choice(free), **{f: r.choice(LEVELS) for f in r.sample(shares, 2)})
        elif what == "remove" and len(others) > 2:
            p = r.choice(others)

            def model():
                self.gone[p] = self.people.pop(p)
                for t in (*self.access.values(), *(x for x in self.rules.values() if x is not None)):
                    t.pop(p, None)
            self.edit(["user", "remove", p], model)
        elif what == "password" and others:
            p, pw = r.choice(others), f"{PW}-{r.randrange(10 ** 6)}"
            self.old_passwords.append((p, self.people[p]))
            self.edit(["user", "passwd", p], lambda: self.people.update({p: pw}), secret=pw, also=[p])
        elif what == "person" and others:
            p, some = r.choice(others), {f: r.choice(LEVELS) for f in r.sample(shares, min(2, len(shares)))}
            self.edit(["user", "access", p, *(f"{f}={x}" for f, x in some.items())], lambda: [self.access[f].update({p: x}) for f, x in some.items()])
        elif what == "rules":
            f, t = r.choice(shares), levels() | {OWNER: "write"}
            if self.rules[f] is not None and r.random() < 0.5:
                self.edit(["folder", "same", f, RULED], lambda: self.rules.update({f: None}))
            else:
                self.edit(["folder", "access", f, RULED, *(f"{p}={x}" for p, x in t.items())], lambda: self.rules.update({f: dict(t)}))
        elif what == "away" and len(shares) > 3:
            f = r.choice(shares)

            def model():
                del self.access[f], self.rules[f]
            self.ready.discard(f)
            # Its rules stay with the folder on the disk, and a folder that comes back has them. So without rules first
            if self.rules[f] is not None:
                self.edit(["folder", "same", f, RULED], lambda: self.rules.update({f: None}))
            self.edit(["share", "remove", f], model)
        elif what == "back" and away:
            self.share_add(r.choice(away), levels() | {OWNER: "write"})
        else:
            f, t = r.choice(shares), levels() | {OWNER: "write"}
            self.edit(["share", "access", f, *(f"{p}={x}" for p, x in t.items())], lambda: self.access.update({f: dict(t)}))

    # --- The lanes ---
    def smb(self, p, f, commands, pw=None):
        try:
            x = subprocess.run(["smbclient", f"//127.0.0.1/{f}", "-p", str(self.nas.ports[445]), "-U", f"{p}%{pw or self.people.get(p, 'gone')}", "-m", "SMB3", "-t", "60", "-c", commands],
                               capture_output=True, text=True, errors="replace", cwd=self.nas.work, timeout=150 * emu.SLOW)
        except subprocess.TimeoutExpired:
            return False, "no end after 150 s"
        out = (x.stdout + x.stderr).strip()
        self.wrong_tries += "LOGON_FAILURE" in out
        return x.returncode == 0 and "NT_STATUS" not in out, out

    def pick(self, r, lane, need):
        """A person, and one of their folders: [folder, place]"""
        with self.lock:
            who = [OWNER] if lane == LANES - 1 else sorted(self.people)
            all_ = [(p, f, x) for p in who for f in sorted(self.ready) for x in ("", RULED) if LEVELS.index(self.may(p, f, x)) >= LEVELS.index(need)]
        return r.choice(all_) if all_ else None

    def lane(self, lane):
        r = random.Random(f"{self.seed}/{self.stretch}/{lane}")
        page = lane == LANES - 1
        done = 0
        while done < OPS or not self.over.is_set():
            done += 1
            time.sleep(r.uniform(0, 0.5))
            self.up.wait()
            if self.dead:
                return
            got = self.pick(r, lane, "write")
            if not got:
                time.sleep(1)
                continue
            p, f, place = got
            at = "/".join(filter(None, [f, place, f"lane {lane}"]))
            with self.files.lock:
                mine = sorted(x for x in self.files.steps if x.startswith(at + "/") and self.files.certain(x))
                all_ = [self.files.sizes[self.files.certain(x)] for x in self.files.steps if f"lane {lane}/" in x and x.split("/")[1] in (RULED, f"lane {lane}") and self.files.certain(x)]
                full = sum(all_) > LANE_BYTES or len(all_) > LANE_FILES
            ops = ["del", "del", "read"] if full and mine else ["new"] if not mine else ["new"] * 4 + ["over"] * 2 + ["read"] * 3 + ["name", "del"] + (["gone", "undo", "back"] if page else [])
            op, old = r.choice(ops), r.choice(mine) if mine else None
            size = r.choice([0, 1, 700, 5000, 70_000, 300_000, r.randrange(1 << 20, 3 << 20)])
            name = r.choice(["Größe €", "bild ä", "long " + "x" * 90, "a.b.c", "plain"]) + f" {self.stretch}-{r.randrange(10 ** 6)}.dat"
            since = time.time()
            changes = []
            try:
                self.done[("page " if page else "SMB ") + op] += 1
                (self.on_page if page else self.over_smb)(p, f, at, op, old, name, r.randbytes(size), changes)
                self.files.said(changes)
            except (Failed, OSError, ValueError, http.client.HTTPException) as e:
                # After a cut it may rightly have its old content, see Files
                if self.excused(since, p) and (not isinstance(e, Wrong) or self.files.cut_at > since):
                    self.say(f"lane {lane}, {p}: {op} in {at} was broken off, as it may be")
                    time.sleep(1)
                else:
                    self.finding(f"lane {lane}, {p} ({self.may(p, f, place)}): {op} in {at}: {type(e).__name__} {str(e)[-500:]}", f"{type(e).__name__} {str(e)[-70:]}")

    def ask(self, changes, new, smb):
        changes += new
        self.files.asked(new, smb)

    def over_smb(self, p, f, at, op, old, name, data, changes):
        inside = lambda path: path[len(f) + 1:].replace("/", "\\")
        h = hashlib.sha256(data).hexdigest()

        def run(commands):
            ok, out = self.smb(p, f, commands)
            check(ok, out)
        have = old and self.files.certain(old)
        if op in ("new", "over"):
            path = old if op == "over" else f"{at}/{name}"
            src = f"src-{threading.get_ident()}"
            with open(os.path.join(self.nas.work, src), "wb") as x:
                x.write(data)
            self.files.size(h, data)
            if op == "over":
                self.files.given_up.add(have)
            self.ask(changes, [(path, h, False)], True)
            run(f'put {src} "{inside(path)}"')
        elif op == "read":
            dst = f"got-{threading.get_ident()}"
            run(f'get "{inside(old)}" {dst}')
            got = T.sha(os.path.join(self.nas.work, dst))
            if got != have:
                raise Wrong(f"{old} has other content over SMB: {self.files.word(have)} -> {self.files.word(got)}")
        elif op == "name":
            self.ask(changes, [(old, None, True), (f"{at}/{name}", have, False)], True)
            run(f'rename "{inside(old)}" "{inside(f"{at}/{name}")}"')
        else:
            self.ask(changes, [(old, None, True)], True)
            run(f'del "{inside(old)}"')

    def on_page(self, p, f, at, op, old, name, data, changes):
        b, h = self.page, hashlib.sha256(data).hexdigest()
        have, last = old and self.files.certain(old), old and old.rsplit("/", 1)[1]
        self.files.size(h, data)
        if op == "new":
            self.ask(changes, [(f"{at}/{name}", h, False)], False)
            b.put(f"{at}/{name}", data)
        elif op == "over":
            self.ask(changes, [(old, h, False)], False)
            b.put(old, data, "replace")
            with self.files.lock:
                self.files.bins.setdefault(f, set()).add(have)
                self.files.twice.add(old)
        elif op == "read":
            got = hashlib.sha256(b.get(at, last)).hexdigest()
            if got != have:
                raise Wrong(f"{old} has other content on the page: {self.files.word(have)} -> {self.files.word(got)}")
        elif op == "name":
            self.ask(changes, [(old, None, True), (f"{at}/{name}", have, False)], False)
            b.files("name", at, last, to=name)
        elif op == "gone":
            self.files.given_up.add(have)
            self.ask(changes, [(old, None, False)], False)
            b.files("del", at, last, how="gone")
        else:
            self.ask(changes, [(old, None, True)], False)
            undo = b.files("del", at, last, how="bin")[-1]["undo"]
            if op == "undo" or op == "back" and old not in self.files.twice:
                self.files.said(changes)
                self.ask(changes, [(old, have, False)], False)
                if op == "undo":
                    b.files("undo", id=undo)
                else:
                    # With files in the bin from before a change of the rules, what comes later lies in "Own (2)"
                    first, *rest = at[len(f) + 1:].split("/")
                    if self.one_bin:   # newer versions: one list for all folders, the newest first, and not all of it
                        listed = [x[1] for x in b.files("bin") if isinstance(x, list)]
                        thing = next((x for x in listed if re.fullmatch(re.escape(f"{f}/{first}") + r"( \(\d+\))?" + re.escape("/".join(["", *rest, last])), x)), old)
                        landed = thing
                        b.files("back", thing=thing, sure="1")   # it asks if other people can use the place where it was
                    else:
                        tops = [x[1] for x in b.files("list", f"{f}/{BIN}") if isinstance(x, list) and re.fullmatch(re.escape(first) + r"( \(\d+\))?", x[1])]
                        places = ["/".join([f, BIN, x, *rest]) for x in tops]
                        lies = next((x for x in places if last in self.inside(b, x)), None)
                        check(lies, f"{old} was deleted and is in none of {places}")
                        landed = lies.replace(f"/{BIN}/", "/", 1) + "/" + last
                        b.files("back", lies, last, sure="1")
                    if last not in [x[1] for x in b.files("list", at) if isinstance(x, list)]:
                        self.ask(changes, [(old, None, False), (landed, have, False)], False)
                        if not self.beside:
                            self.beside = True   # once in a run: it is the same each time
                            self.finding(f"{old} was deleted and put back, and now it is not there but in {landed}")

    @staticmethod
    def inside(b, path):
        try:
            return [x[1] for x in b.files("list", path) if isinstance(x, list)]
        except Failed:   # not every folder in the bin has the ones further down
            return []

    # --- One stretch ---
    def live(self, name):
        self.stretch += 1
        self.what, self.fine, self.part = name, Fine(), "work"
        self.began, self.rough = time.time(), []
        self.over.clear()
        self.say(f"---- {name}")
        r = random.Random(f"{self.seed}/{self.stretch}/piece")
        with concurrent.futures.ThreadPoolExecutor(LANES + 1) as pool:
            lanes = [pool.submit(self.lane, i) for i in range(LANES)]
            it = pool.submit(self.happen, PIECES[name][0], r)
            for x in (it, *lanes):
                x.result()
        worked = time.time() - self.began
        self.rough = []
        for c in CHECKS:
            self.part = c.__name__
            c(self)
        print(f"{self.stretch:3} {name}: worked {worked:.0f} s, checked {time.time() - self.began - worked:.0f} s, {len(self.files.steps)} files, findings so far {len(self.findings)}", flush=True)

    def happen(self, f, r):
        try:
            self.fine = f(self, r)
        except BaseException as e:
            if isinstance(e, Failed) and self.up.is_set() and self.nas.alive():
                self.finding(str(e))
            else:   # it did not come back: there is nothing to go on with
                self.dead = True
                self.up.set()
                raise
        finally:
            self.over.set()


# ======== After each stretch ========

@after
def same_files(life):
    """Read from the disks, not from memory"""
    n = life.nas
    if life.by_itself:
        life.stick_copied()
    out = n.sh("sync; echo 3 > /proc/sys/vm/drop_caches; cd /srv/data; find . -type f ! -path './lost+found/*' -print0 | xargs -0 -r sha256sum", seconds=300)
    there = {x[66:].removeprefix("./"): x[:64] for x in out.splitlines()}
    usb = {p: h for p, h in there.items() if p.startswith(COPIES + "/")}
    if usb != life.others:
        life.finding(f"the copy of the USB stick has changed: {sorted(set(usb.items()) ^ set(life.others.items()))[:3]}")
        life.others = usb
    halves = life.files.seen({p: h for p, h in there.items() if p not in usb and "/try " not in p}, life.finding)
    life.halves += halves
    for f, size in [x.split("\t")[::-1] for x in n.sh(f"cd /srv/data; du -sk */'{BIN}' 2> /dev/null || true").splitlines()]:
        f = f.split("/")[0]
        if int(size) << 10 > BIN_BYTES / len(FOLDERS) and f in life.access:
            n.sh(f"{CTL} share empty-bin '{f}' sure", seconds=120)
            life.files.bins.pop(f, None)


@after
def right_people(life):
    """Everybody tries to see, to write and to delete in every folder over SMB. Whoever may not write also tries to replace, to rename and to
    delete a file of somebody else. And the table on the page says the same. Only the owner can sign in there"""
    with open(os.path.join(life.nas.work, "try"), "w") as x:
        x.write("try")
    # A temporary name, because those do not go to the recycle bin
    own = ['ls "{d}*"', 'put try "{d}try {p}.tmp"', 'del "{d}try {p}.tmp"']
    foreign = [f'get "{{d}}{THEIRS}" got-{{p}}', f'put try "{{d}}{THEIRS}"', f'rename "{{d}}{THEIRS}" "{{d}}try {{p}}.dat"', f'del "{{d}}{THEIRS}"']
    means = {(True, True, True): "write", (True, False, False): "read", (False, False, False): "none"}

    def look(p, f):
        tries = [(place, c) for place in ("", RULED) for c in own + (foreign if life.may(p, f, place) != "write" else [])]
        said = life.smb(p, f, "; ".join(c.format(d=place and place + "\\", p=p) + "; pwd" for place, c in tries))[1]
        if "tree connect failed: NT_STATUS_ACCESS_DENIED" in said:
            return dict.fromkeys(("", RULED), "none"), said
        did = ["NT_STATUS" not in x for x in said.split("Current directory is ")[:-1]]
        if len(did) != len(tries):
            return dict.fromkeys(("", RULED), "no answer"), said
        levels = {}
        for place in ("", RULED):
            mine = [ok for (x, _), ok in zip(tries, did) if x == place]
            levels[place] = means.get(tuple(mine[:3]), f"only {mine[:3]}")
            if len(mine) > 3 and (any(mine[4:]) or mine[3] != (levels[place] == "read")):
                levels[place] = f"{levels[place]}, but with a file of somebody else: read, replace, rename, delete {mine[3:]}"
        return levels, said
    jobs = [(p, f) for p in life.people for f in life.access]
    gone = [(p, pw) for p, pw in life.gone.items() if p not in life.people]
    old = [(p, pw) for p, pw in life.old_passwords if life.people.get(p, pw) != pw]
    # Not more than three: after 50 in an hour the NAS tells the owner, and that is right
    shut = [(OWNER, "wrong-password"), *gone[-1:], *old[-1:]]
    away = [(p, f) for f in life.made if f not in life.access for p in list(life.people)[:2]]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        got = dict(zip(jobs, pool.map(lambda x: look(*x), jobs)))
        out = [(f"{p} with a password that is not right (any more)", "LOGON_FAILURE", pool.submit(life.smb, p, next(iter(life.access)), "ls", pw)) for p, pw in shut]
        out += [(f"{p} in {f}, which is not shared any more", "BAD_NETWORK_NAME", pool.submit(life.smb, p, f, "ls")) for p, f in away]
    for (p, f), (levels, said) in got.items():
        for place, level in levels.items():
            if level != life.may(p, f, place):
                again = look(p, f)[0][place]
                life.finding(f"{p} in {f}/{place}: should be {life.may(p, f, place)}, is {level}, and a moment later {again}. smbclient: {said[-300:]!r}. "
                             f"The file server says: {life.nas.sh('dmesg | grep -i ksmbd | tail -3')}")
    for who, word, x in out:
        ok, said = x.result()
        if ok or word not in said:
            life.finding(f"{who} must not get in: {said[-200:]}")
    code, state = life.page.ask("/api/state")
    table = {x["name"]: {p: x["access"].get(p, "none") for p in life.people} for x in state["conf"]["shares"]} if code == 200 else code
    # The folder for the copies of sticks is made by the NAS, and only the owner may open it
    if life.by_itself and code == 200:
        copies = table.pop(COPIES, None)
        if copies != {p: "write" if p == OWNER else "none" for p in life.people}:
            life.finding(f"{COPIES} is open like this: {copies}")
        for p in life.people:
            ok, said = life.smb(p, COPIES, "ls")
            if ok != (p == OWNER) or not ok and "ACCESS_DENIED" not in said:
                life.finding(f"{p} in {COPIES}: {said[-200:]}")
    if table != life.access:
        life.finding(f"the page says {table}, and it should be {life.access}")


@after
def calm(life):
    """No message, a green light, nothing in the log that nobody expects"""
    n, fine = life.nas, life.fine
    green = lambda: T.alerts(n) == "" and n.pic.last("status") == "status-green" and n.pic.last("usb") in (None, "usb-off")
    if not n.wait(green, 90, 3):
        life.finding(f"the light is {n.pic.last('status')}, at the USB port {n.pic.last('usb')}, messages: {T.alerts(n)!r}")
    seen = {x for x in n.pic.since(life.began) if "red" in x or "both" in x or x == "beep-long"}
    if {x for x in seen if x != "beep-long"} and not fine.red or "beep-long" in seen and not fine.beep:
        life.finding(f"the NAS has shown {sorted(seen)}")
    for x in T.notes(n).splitlines():
        if not any(re.search(y, x) for y in fine.notes) and not ("wrong passwords for the shared folders" in x and life.wrong_tries >= 50):
            life.finding(f"a note that should not be there: {x}")
    n.sh("rm -f /run/feather/notes/* /etc/feather/notes/*")
    read_log(life)


BAD = (r"BUG|Oops|WARNING: |Call [Tt]race|blocked for more than|EXT4-fs (error|warning)|I/O error|allocation failure|[Oo]ut of memory|oom-kill|segfault|unhandled|refcount|"
       r"Disk failure|not clean|watch: |ksmbd: .*(fail|error|invalid)|mountd.*ERROR|panicked|starting it again")


def bad_lines(life, log):
    lines, last = [], life.log_from
    for x in log:
        m = re.match(r"\[ *(\d+\.\d+)\] (.*)", x)
        if m and float(m[1]) > life.log_from:
            last = max(last, float(m[1]))
            if re.search(BAD, m[2]) and "is over" not in m[2] and not any(re.search(y, m[2]) for y in life.fine.log):
                lines.append(x.strip())
    life.log_from = last
    if lines:
        life.finding(f"{len(lines)} lines in the kernel's log: " + " / ".join(lines[:6]), re.sub(r"^\[.*?\] ", "", lines[0]))


def read_log(life):
    bad_lines(life, life.nas.sh("dmesg").splitlines())


# Number, KB of memory, open files, command; then what belongs to nobody
SAMPLE = r"""for p in /proc/[0-9]*; do r=$(sed -n 's/^VmRSS:[^0-9]*\([0-9]*\).*/\1/p' $p/status 2> /dev/null); [ -n "$r" ] || continue
c=$(tr '\0\n' '  ' < $p/cmdline 2> /dev/null); set -- $p/fd/*; echo "P $r $# ${p#/proc/} $c"; done
awk '/^(MemAvailable|SUnreclaim|Slab|PageTables|KernelStack|Shmem):/ {print "M", $1, $2}' /proc/meminfo
echo "M files: $(cut -f1 /proc/sys/fs/file-nr)"; echo "M run: $(du -sk /run | cut -f1)"; echo "M tmp: $(du -sk /tmp | cut -f1)"; echo "M inrun: $(find /run | wc -l)"
echo "M connections: $(netstat -tn | grep -c ESTABLISHED)"; echo "M threads: $(ls /proc | grep -c '^[0-9]')"; echo "M up: $(cut -d. -f1 /proc/uptime)" """
# How much more than after the first stretch since the start is a finding. In KB or pieces
MORE = {"SUnreclaim": 8192, "PageTables": 1024, "KernelStack": 1024, "Shmem": 2048, "files": 150, "run": 512, "tmp": 1024, "inrun": 40, "connections": 6, "threads": 25}


def sample(n):
    n.sh("sync; echo 3 > /proc/sys/vm/drop_caches")
    m, p = {}, collections.defaultdict(lambda: [0, 0, 0, set()])
    for x in n.sh(SAMPLE, seconds=120).splitlines():
        k, a, b, *c = x.split(" ", 4)
        if k == "M":
            m[a.rstrip(":")] = int(b)
        elif len(c) == 2 and not re.match(r"(sh|-sh|ash|dropbear|/usr/sbin/dropbear|sleep|awk|sed|timeout|tr|nc|head|ntpd) ", c[1] + " "):
            q = p[" ".join(c[1].split()[:2])]
            q[0], q[1], q[2] = q[0] + 1, q[1] + int(a), q[2] + int(b)
            q[3].add(c[0])
    return m, dict(p)


def grown(old, new, before=None):
    """before: a look a moment earlier. A program that was not there then is only passing by"""
    out = [f"{k} {old[0][k]} -> {new[0][k]}" for k, more in MORE.items() if new[0][k] > old[0][k] + more]
    if new[0]["MemAvailable"] < old[0]["MemAvailable"] - 20480:
        out.append(f"free memory {old[0]['MemAvailable']} -> {new[0]['MemAvailable']} KB")
    for name, (count, rss, fds, pids) in new[1].items():
        c, m, f, _ = old[1].get(name, (0, 0, 0, None))
        if before:
            count = len(pids & before[1].get(name, (0, 0, 0, set()))[3])
            if not count:
                continue
        if count > c + (name in old[1]):
            out.append(f"{count} times {name} instead of {c}")
        elif rss > m * 1.25 + 2048 or fds > f + 12:
            out.append(f"{name}: memory {m} -> {rss} KB, open files {f} -> {fds}")
    return out


@after
def no_growth(life):
    # Some time after a start the NAS copies its version into the second slot, in pieces and by way of /run
    life.nas.wait(lambda: "no" in life.nas.ssh("ps | grep -v grep | grep -q 'boot-ctl spare' || echo no"), 400, 5)
    now = sample(life.nas)
    life.samples.append((life.stretch, now))
    if not life.base:
        life.base = now
        return
    life.base = {k: min(x, now[0][k]) if k in MORE else x for k, x in life.base[0].items()}, life.base[1]   # the start leaves something behind for a while
    if grown(life.base, now):
        time.sleep(40 * emu.SLOW)   # some of it may only be on its way out
        before, now = now, sample(life.nas)
        more = grown(life.base, now, before)
        new = [x for x in more if re.sub(r"\d+", "", x) not in life.known]   # until the next start, each thing once
        life.known |= {re.sub(r"\d+", "", x) for x in more}
        if new:
            life.finding(f"more than after the start, {now[0]['up'] - life.base[0]['up']} s before: " + "; ".join(new))


# ======== The whole ========

def deck(seed, only):
    """All pieces again and again in a new order. In every other round the NAS runs through, in the others it starts anew in the middle"""
    r, turn = random.Random(f"{seed}/deck"), 0
    names = [x for x in PIECES if re.search(only, x)]
    check(names, f"no piece of life has {only!r} in its name: {', '.join(PIECES)}")
    while True:
        calm_, ends = [x for x in names if not PIECES[x][1]], [x for x in names if PIECES[x][1]]
        r.shuffle(calm_)
        r.shuffle(ends)
        if turn % 2 == 0 or not calm_:
            for i, x in enumerate(ends):
                calm_.insert(min(2 + 4 * i, len(calm_)), x)
        yield from calm_
        turn += 1


def report(life, minutes):
    print(f"\n{life.stretch} stretches in {minutes:.0f} minutes, seed {life.seed}. {sum(life.done.values())} pieces of work: " + ", ".join(f"{k} {v}" for k, v in sorted(life.done.items())))
    print(f"Files over SMB that are there in part, because they were broken off or copied less than {SETTLED} s before a power cut: {life.halves}")
    print("After a stretch:  up  free KB  SUnreclaim  files  threads  /run KB   ksmbd.mountd KB   featherd KB   feather-ctl KB")
    of = lambda p, word: sum(v[1] for k, v in p.items() if word in k)
    for i, (m, p) in life.samples:
        print(f"  {i:4}  {m['up']:7} {m['MemAvailable']:8} {m['SUnreclaim']:8} {m['files']:6} {m['threads']:6} {m['run']:6} {of(p, 'mountd'):10} {of(p, 'featherd'):10} {of(p, 'feather-ctl'):10}")
    for i, what, text in life.findings:
        print(f"FINDING, stretch {i} ({what}): {text}")
    for (part, text), times in life.repeated.items():
        print(f"  {times} times more ({part}): {text}")
    print("Nothing found" if not life.findings else f"{len(life.findings)} findings")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("minutes", nargs="?", type=float, default=120)
    ap.add_argument("--seed", type=int, default=random.SystemRandom().randrange(10 ** 9))
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--until", type=int, default=0)
    ap.add_argument("--work", default="/tmp/feather-endurance")
    ap.add_argument("--prepared")
    a = ap.parse_args()
    a.image = os.path.abspath(a.image)
    os.makedirs(a.work, exist_ok=True)
    if os.path.exists(os.path.join(a.work, "mirror")):   # of a run that has found something
        earlier = os.path.join(a.work, time.strftime("earlier-%Y%m%d-%H%M%S"))
        os.mkdir(earlier)
        for x in filter(lambda x: os.path.exists(os.path.join(a.work, x)), ("mirror", "story.txt")):
            os.rename(os.path.join(a.work, x), os.path.join(earlier, x))
    print(f"seed {a.seed}, {a.minutes:g} minutes, image {T.sha(a.image)[:16]}, everything that happens is in {a.work}/story.txt", flush=True)
    life, began, broken = Life(a.image, a.work, a.seed, a.prepared, a.stop, a.only), time.time(), False
    try:
        life.begin()
        began = time.time()
        for name in deck(a.seed, a.only):
            life.live(name)
            if (life.stretch >= a.until) if a.until else time.time() - began > a.minutes * 60:
                break
    except Exception as e:  # noqa: whatever it was, it is told with the seed
        broken = True
        if str(e) != "enough findings":
            traceback.print_exc()
            life.findings.append((life.stretch, life.what, f"it ended here: {type(e).__name__}: {str(e)[-1500:]}"))
        print("\nThe last things that happened:\n  " + "\n  ".join(life.story[-40:]))
        print(f"To see it again: {life.again()}\nDisks and logs stay in {life.nas.work if life.nas else a.work}")
    report(life, (time.time() - began) / 60)
    if life.nas:
        life.nas.kill()
        if not life.findings and not broken:
            shutil.rmtree(life.nas.work, ignore_errors=True)
    sys.exit(bool(life.findings))


if __name__ == "__main__":
    main()
