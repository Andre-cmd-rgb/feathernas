#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests of the featherNAS image in the emulator. Usually started by tests/run.sh.

  tests.py IMAGE [--work DIR] [--report FILE] [--only WORD] [--keep]

Every number in the report is from an emulated 2002 ARM board and says nothing about the speed of the NAS.
"""
import argparse
import collections
import concurrent.futures
import copy
import difflib
import glob
import gzip
import hashlib
import http.client
import io
import json
import os
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

import emu
from emu import Disk, Nas, flash_model, mark, mkflash, settings_block, uboot_emu

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = []
NOTES = []
PW = "geheim-12345"
# Seconds, for standing_still. For a closer look: STILL="6 10 30" CUT="4 8"
STILL, CUT = ([int(x) for x in os.environ.get(k, v).split()] for k, v in (("STILL", "12 25"), ("CUT", "8")))


class Failed(Exception):
    pass


def check(ok, what):
    if not ok:
        raise Failed(what)


def note(name, value):
    NOTES.append((name, value))
    print(f"      {name}: {value}", flush=True)


def not_running(n):
    """The services that are down or end again and again: at two looks some seconds apart, each one has to be the same process. Not the
    seconds that sv tells: it reckons with the clock, and after the clock was set back they are 0 for hours. The time service is ended
    every minute on purpose, until the time is known, so it only has to be there at one of the looks"""
    def look():
        lines = n.sh("sv status /etc/sv/*").splitlines()
        return {x.split()[1].rstrip(":").split("/")[-1]: (re.match(r"run: \S+ \(pid (\d+)\)", x) or [0, ""])[1] for x in lines}
    first = look()
    time.sleep(6)
    second = look()
    return [f"{x}: pid {first.get(x) or 'none'}, 6 s later {second[x] or 'none'}" for x in second
            if not (second[x] and first.get(x) == second[x] or x == "time" and (first.get(x) or second[x]))]


def test(title):
    def wrap(f):
        TESTS.append((title, f))
        return f
    return wrap


def rnd_file(path, size, seed):
    r = random.Random(seed)
    with open(path, "wb") as f:
        while size > 0:
            n = min(size, 1 << 20)
            f.write(r.randbytes(n))
            size -= n
    return sha(path)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Suite:
    def __init__(self, image, work, prepared=None, part=(1, 1)):
        self.image, self.work, self.prepared, self.part = image, work, prepared, part
        self.asked, self.did = [], []
        os.makedirs(work, exist_ok=True)
        self.key = os.path.join(work, "id")
        if not os.path.exists(self.key):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key], check=True)
        self.pub = open(self.key + ".pub", "rb").read()
        self.nas = None

    # A long test does things one after the other that do not need each other. On GitHub each part of it runs by itself (--part 2/3), with its
    # share of these cases, on whichever computer. Every part names all cases and those that it has tried, and emulator-tests.py takes the
    # test for passed only if all parts know the same ones and each was tried
    def case(self, name):
        """Is this one ours?"""
        if name in self.asked:
            raise ValueError(f"two cases are called {name}")
        self.asked.append(name)
        ours = (len(self.asked) - 1) % self.part[1] == self.part[0] - 1
        if ours:
            self.did.append(name)
        return ours

    def cases(self, all_, name=str):
        """Those of a list that are ours. name: what one of them is called"""
        ours = [x for x in all_ if self.case(name(x))]
        for x in ours:
            print(f"      case: {name(x)}", flush=True)
            yield x

    def fresh(self, name, **k):
        if self.nas:
            self.nas.kill()
        self.nas = Nas(os.path.join(self.work, name), self.key, **k)
        return self.nas

    def seed(self):
        return settings_block({"root/.ssh/authorized_keys": (self.pub, 0o600)})

    def disk(self, name, **k):
        return Disk(os.path.join(self.nas.work, name), **k)

    def up(self, seconds=300):
        s = self.nas.healthy(seconds)
        check(s, "did not become healthy; " + self.why())
        # Then it confirms this version, which takes a few seconds more, or waits for a person at the very first start
        # With other emulators beside it this alone has taken more than 90 s: it reads whole images
        check(self.nas.wait(lambda: {"healthy", "first-start"} & set(self.nas.ssh("ls /run/feather").split()), 300), "ready, but never confirmed: " + self.why())
        return s

    def why(self):
        try:
            return "log: " + self.nas.ssh("dmesg | head -3; dmesg | wc -l; dmesg | grep -v 'Child connection\\|Pubkey auth\\|Exit (root)' | tail -60; ps | tail -40", seconds=60)
        except subprocess.TimeoutExpired:
            return "console: " + self.nas.console()[-1500:]

    # A NAS with a mirror and one account. Later tests go on with it. With a prepared one (--prepared) it is taken from there, as it
    # was after all of this, and with the two disks alike
    def mirror(self):
        n = self.nas
        if n and getattr(n, "is_mirror", False) and n.alive():
            return n
        if self.prepared:
            if n:
                n.kill()
            n = self.nas = Nas.thaw(os.path.join(self.work, "mirror"), self.key, self.prepared, self.image)
            self.a, self.b = n.disks
            n.is_mirror = True
            return n
        return self.new_mirror("mirror")

    def new_mirror(self, name, **size):
        n = self.fresh(name)
        self.a, self.b = self.disk("a.img", **size), self.disk("b.img", **size)
        self.a.make_area(self.image, "a", self.seed())
        self.b.make_area(self.image, "a", self.seed())
        check(n.start(disks=[self.a, self.b]) == "a", "boot loader did not find the image")
        self.up()
        d = json.loads(n.sh("/usr/lib/feather/disks list"))
        check(all(x["state"] == "foreign" for x in d["disks"]), f"disks with QNAP's partitions: {d}")
        check(n.sh("ls /run/feather/alerts /run/feather/healthy 2>/dev/null || true") == "/run/feather/alerts:", "an unconfirmed first start is neither good nor a fault")
        n.sh("/usr/lib/feather/boot-ctl good first")
        check(n.wait(lambda: "healthy" in n.ssh("ls /run/feather"), 30), "not healthy after the confirmation")
        n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
        n.sh("mkdir /srv/data/Files; chown feather-files:feather-files /srv/data/Files; chmod 2775 /srv/data/Files; "
             "printf '\\n[Files]\\n\\tpath = /srv/data/Files\\n\\tread only = no\\n\\tvalid users = nas\\n' >> /etc/ksmbd/ksmbd.conf; "
             f"ksmbd.adduser --add --password={PW} nas; ksmbd.control --reload; /usr/lib/feather/settings save")
        n.is_mirror = True
        return n

    def prepare(self, to):
        """Makes the NAS that the tests can go on with, and tries it out"""
        n = self.mirror()
        self.synced()
        # A minute after the confirmation the system writes its second copy. Else it does that in the middle of a test, and only on a fast computer
        check(n.wait(lambda: self.a.flag("b") == self.b.flag("b") == "FN2+", 300, 3), f"no second copy: {n.sh('/usr/lib/feather/boot-ctl state')}")
        n.smb("ls")
        check(n.code == 0, "no login on the prepared NAS")
        n.sh("sync; echo 3 > /proc/sys/vm/drop_caches")
        n.freeze(to)

    def status(self):
        return json.loads(self.nas.sh("/usr/lib/feather/disks status"))

    def again(self, disks, **k):
        """Next start through the boot loader."""
        n = self.nas
        got = n.start(disks=disks, **k)
        check(got != "QTS", "the boot loader fell back to QTS")
        return self.up()

    def boot(self, disks, **k):
        """Through the boot loader, also when it is QNAP's turn first."""
        got = self.nas.start(disks=disks, **k)
        return got if got != "QTS" else self.nas.start(disks=disks, **k)

    def synced(self, seconds=600):
        n = self.nas
        check(n.wait(lambda: self.status()["action"] == "idle", seconds, 3), "the mirror did not finish copying")


# --- First start ---

@test("First start without any disk: healthy, settings kept in flash")
def no_disks(s):
    n = s.fresh("flash")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash")
    t = s.up()
    note("Start to \"ready\" without disks (30 s of it is the health check itself)", f"{t} s, emulator")
    check(n.sh("cat /run/feather/settings") == "loaded", "settings were not read from flash")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check(d["data"] == "none" and d["disks"] == [] and d["modes"] == [], f"disks list: {d}")
    # The safety nets of boot/ are in the image and in use
    for name in ("boot-ctl", "image/start-guard", "image/rescue-once", "layout.conf"):
        want = sha(os.path.join(HERE, "..", "boot", name))
        check(n.sh(f"sha256sum /usr/lib/feather/{os.path.basename(name)}").startswith(want), f"{name} in the image is not the one in boot/")
    note("boot-ctl in the image", "SHA-256 " + sha(os.path.join(HERE, "..", "boot", "boot-ctl"))[:12] + ", the same as boot/boot-ctl")
    check(n.sh("grep -c 'start-guard &' /etc/init.d/start") == "1", "start-guard is not started")
    alerts = n.sh("ls /run/feather/alerts")
    check(alerts == "", f"unexpected alerts: {alerts}")
    m = dict(re.findall(r"^(\w+):\s+(\d+) kB", n.sh("cat /proc/meminfo"), re.M))
    used = (int(m["MemTotal"]) - int(m["MemAvailable"])) / 1024
    note("RAM in use after the start, everything included", f"{used:.0f} MB of {int(m['MemTotal']) // 1024} MB")
    note("... of that the unpacked system", n.sh("du -sxm / | cut -f1") + " MB")
    ps = n.sh("for p in /proc/[0-9]*; do r=$(awk '/^Pss:/{print $2}' $p/smaps_rollup 2>/dev/null); [ -z \"$r\" ] || echo \"$r $(tr '\\0' ' ' < $p/cmdline)\"; done | sort -rn | head -14")
    note("Largest programs (PSS in KB)", "; ".join(x.strip()[:60] for x in ps.splitlines()))
    first = n.sh("dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key | grep ssh-ed25519")
    check(n.reboot() == "reset", "did not restart")
    n.start(image=s.image, settings="flash")
    s.up()
    check(first == n.sh("dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key | grep ssh-ed25519"), "the SSH key changed: settings were not kept")
    check(n.sh("dmesg | grep -i 'oops\\|BUG:' || true") == "", "kernel fault")


@test("Login with the key that was built in, no other way in")
def built_in_key(s):
    n = s.fresh("key")
    n.one_connection = False
    n.start(image=s.image, settings="flash")  # no settings in the flash and no disk
    check(n.reachable(), "the key given as FEATHER_SSH_KEY does not work")
    check(n.sh("cat /run/feather/settings; ls /root/.ssh") == "lost", "this start was seeded with something")
    other = os.path.join(n.work, "other")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", other], check=True)
    n.key = other
    n.ssh("true")
    check(n.code == 255 and "Permission denied" in n.err, f"another key was accepted, or SSH did not work at all: {n.code} {n.err}")
    n.key = s.key
    r = subprocess.run(["ssh", "-p", str(n.ports[22]), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "PubkeyAuthentication=no",
                        "-o", "PreferredAuthentications=password,keyboard-interactive,none", "-v", "-o", "BatchMode=yes", "root@127.0.0.1", "true"], capture_output=True, text=True)
    offered = re.findall(r"Authentications that can continue: (\S+)", r.stderr)
    check(r.returncode == 255 and set(offered) == {"publickey"}, f"offered: {offered}")


@test("No secrets in the image, unique keys per device")
def no_secrets(s):
    keys = set()
    for i in range(2):
        n = s.fresh(f"unique{i}")
        n.seed_flash(s.seed())
        n.start(image=s.image, settings="flash")
        check(n.reachable(), "not reachable")
        keys.add(n.sh("dropbearkey -y -f /etc/dropbear/dropbear_ed25519_host_key | grep ssh-ed25519"))
    check(len(keys) == 2, "two devices have the same SSH host key")
    root = os.path.join(os.environ.get("WORK", ""), "br", "target")
    if os.path.isdir(root):
        check("PRIVATE" not in open(os.path.join(root, "usr/share/feather/authorized_keys")).read(), "a private key is in the image")
        for p in ("etc/dropbear", "root/.ssh"):
            check(os.listdir(os.path.join(root, p)) == [], f"{p} is not empty in the image")
        shadow = open(os.path.join(root, "etc/shadow")).read()
        check(re.search(r"^root:\*:", shadow, re.M), "root has a password")


@test("Blank, foreign and other people's disks are never written to before setup")
def foreign_disks(s):
    n = s.fresh("foreign")
    n.seed_flash(s.seed())
    blank, other = s.disk("blank.img"), s.disk("other.img")
    # Like a QNAP disk: partitions with old mirrors on them, and one with ext4
    subprocess.run(["sfdisk", "-q", other.path], input="label: dos\n2048,524288,fd\n,524288,fd\n,2097152,83\n,524288,fd\n", text=True, check=True)
    part = os.path.join(n.work, "ext4")
    with open(part, "wb") as f:
        f.truncate(1 << 30)
    subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", part], check=True)
    other.write(2048 + 2 * 524288, open(part, "rb").read())
    os.unlink(part)
    before = blank.digest(), other.digest()
    n.start(image=s.image, settings="flash", disks=[blank, other])
    s.up()
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    states = {x["name"]: x["state"] for x in d["disks"]}
    check(states == {"sda": "blank", "sdb": "foreign"}, f"disks list: {d}")
    check("ext4" in d["disks"][1]["detail"], f"detail: {d['disks'][1]}")
    check(d["disks"][0]["model"] == "EMULATED-DISK" and d["disks"][0]["serial"] == "FEATHER0" and d["disks"][0]["bytes"] == 3 << 30, f"identity: {d['disks'][0]}")
    check(d["modes"][0] == "mirror", "mirror is not offered")
    n.reboot()
    n.start(image=s.image, settings="flash", disks=[blank, other])
    s.up()
    n.ssh("poweroff")
    check(n.ended() == "off", "did not switch off")
    check(before == (blank.digest(), other.digest()), "a disk was changed without being asked")


# --- Safety nets of a start from the disks ---

@test("boot-ctl under the image's own BusyBox: two disks, one, none")
def boot_tools(s):
    n = s.fresh("boottools")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b])
    check(n.reachable(), "SSH")
    check(n.sh("pidof start-guard >/dev/null || ps | grep -v grep | grep -c start-guard") != "0", "start-guard is not running")
    ctl = "/usr/lib/feather/boot-ctl "
    got = [n.sh(ctl + "bays"), n.sh(ctl + "state")]
    check(got == ["0 sda\n1 sdb", "default=a next=a trial=1 failed=0 other="], f"two disks, not confirmed: {got}")
    s.up()
    n.sh(ctl + "good first")
    got = [n.sh(ctl + "bays"), n.sh(ctl + "state")]
    check(got == ["0 sda\n1 sdb", "default=a next=a trial=0 failed=0 other="], f"two disks, confirmed: {got}")
    n.reboot()
    n.start(disks=[a, None])
    check(n.reachable(), "SSH")
    got = [n.sh(ctl + "bays"), n.sh(ctl + "state")]
    check(got == ["0 sda", "default=a next=a trial=0 failed=0 other="], f"one disk: {got}")
    n.kill()
    n.start(image=s.image)
    check(n.reachable(), "SSH")
    got = [n.sh(ctl + "bays"), n.sh(ctl + "state")]
    check(got == ["", "trial=1 failed=0"], f"no disk: {got}")
    note("boot-ctl bays and state", "correct with two disks (before and after the confirmation), one and none")


# The two waits are read from the environment. The kernel hands words it does not know on its command line to
# the first program as environment, so the tests can shorten them and the image needs no switch for it
SHORT = "ignore_loglevel FIRST_WAIT=60 GUARD_WAIT=300"  # far enough apart for a slow computer
# Ends "healthy". It starts others for its questions, and one that is over by itself before `kill` comes to it is no fault
NOT_HEALTHY = ("i=0; while p=$(ps | grep -v grep | grep feather/healthy | awk '{print $1}'); [ -n \"$p\" ]; do "
               "i=$((i + 1)); [ $i -lt 30 ] || exit 1; kill -9 $p 2> /dev/null; sleep 1; done")


@test("A first start that nobody confirms goes back to QTS; without a disk it restarts")
def unconfirmed(s):
    n = s.fresh("unconfirmed")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b], extra=SHORT)
    n.hurry(10)  # until the end: every start here only waits
    check(n.ended(400) == "reset", "two disks: no restart")
    check("nobody confirmed this start" in n.console(), "restarted for another reason: " + n.console()[-500:])
    check(n.start(disks=[a, b]) == "QTS", "QTS does not come next")
    n.start(image=s.image, extra=SHORT)
    check(n.ended(400) == "reset", "no disk: no restart")
    check("nobody confirmed this start" in n.console(), "no disk, another reason: " + n.console()[-500:])
    # start-guard alone, when "healthy" is broken
    n.start(image=s.image, extra=SHORT)
    check(n.reachable(), "SSH")
    n.sh(NOT_HEALTHY)
    check(n.ended(700) == "reset", "start-guard did nothing")
    check("start-guard: this start was never confirmed" in n.console(), "another reason: " + n.console()[-500:])


@test("The very first start is confirmed by the button with the page open, or by signing in")
def first_button(s):
    n = s.fresh("firstbutton")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    press = lambda: n.sh("/usr/lib/feather/button-copy")  # what feather-board starts when the button is pressed
    open_page = lambda p: p.ask("/api/button", [("id", getattr(p, "id", ""))])[1]
    here = lambda: set(n.sh("ls /run/feather || true").split())
    n.start(disks=[a, b])
    check(n.wait(lambda: n.pic.last("status") == "status-green-1hz", 300), f"light: {n.pic.last('status')}; {s.why()}")
    check("beep-short" in n.pic.since(n.began) and "first-start" in here(), "no sound when it waits for a person")
    p = Browser(n)
    check(p.ask("/api/hello")[1]["first_start"] is True, f"{p.ask('/api/hello')}")
    # Nobody has the page open: not enough
    press()
    time.sleep(15)
    check(not {"confirmed", "reached", "healthy"} & here(), "the button alone was enough")
    # The page alone: not enough
    n.sh("rm -f /run/feather/claim")
    p.id = open_page(p)["id"]
    for i in range(5):
        check(open_page(p)["button"] == "waiting", "button")
        time.sleep(2)
    check(not {"confirmed", "reached", "healthy"} & here(), "an open page alone was enough")
    # Both
    t = time.time()
    press()
    check(n.wait(lambda: open_page(p)["button"] == "yours", 20, 1), "the button was not noticed")
    check(n.wait(lambda: "confirmed" in here(), 60, 1), f"not confirmed: {here()} {n.sh('dmesg | tail -20')}")
    check(n.wait(lambda: n.pic.last("status") == "status-green" and "beep-short" in n.pic.since(t), 40), f"light and sound: {n.pic.since(t)}")
    note("From the button to the steady green light", f"{time.time() - t:.0f} s, emulator")
    check(p.ask("/api/hello")[1]["first_start"] is False and n.sh("ls /run/feather/alerts") == "", "after the confirmation")
    check("trial=0" in n.sh("/usr/lib/feather/boot-ctl state"), n.sh("/usr/lib/feather/boot-ctl state"))
    # The login comes afterwards, as long as it may take
    code, j = p.ask("/api/claim", [("name", "robin"), ("password", PW), ("id", p.id)])
    check(code == 200, f"first login: {code} {j}")
    # It was the wrong device: five quick presses, and somebody else can have it
    # Somebody presses eight times, every half second and without waiting. Meanwhile another page keeps asking for the button
    other, answers, asking = Browser(n), [], threading.Event()

    def keep_asking():
        while not asking.is_set():
            try:
                code, j = other.ask("/api/button", [("id", getattr(other, "id", ""))], seconds=20)
                other.id = j["id"] if code == 200 else ""
                answers.append(j["button"] if code == 200 else code)
            except (OSError, ValueError, TypeError, KeyError):  # the page is just being started again
                pass
            time.sleep(0.5)
    asker = threading.Thread(target=keep_asking, daemon=True)
    asker.start()
    t = time.time()
    n.sh("for i in 1 2 3 4 5 6 7 8; do /usr/lib/feather/button-copy > /dev/null 2>&1 & sleep 0.5; done; wait", seconds=120)
    check(n.sh("ls /etc/feather/admin 2> /dev/null || true") == "", f"eight presses in {time.time() - t:.0f} s did not delete the login: {n.sh('dmesg | tail -20')}")
    time.sleep(10)
    check(n.sh("ls /run/feather/claim 2> /dev/null || true") == "", "one press too many counts for the next login")
    asking.set()
    asker.join(30)
    check("waiting" in answers and "yours" not in answers, f"the other page has got the button, or never asked: {set(answers)}")
    check(n.wait(lambda: port_open(n.ports[80]) and p.ask("/api/hello")[1].get("phase") == "claim", 60), "the page does not ask for a new login")
    check(n.sh("cut -d: -f1 /etc/ksmbd/ksmbdpwd.db 2> /dev/null | grep -x robin || true") == "", "the login still opens shared folders")
    p = Browser(n)
    p.id = open_page(p)["id"]
    check(open_page(p)["button"] == "waiting", "the presses gave the login to the next one")
    check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > int(n.sh("cut -d' ' -f2 /run/feather/start-over")) + 31, 60), "time")
    press()
    check(n.wait(lambda: open_page(p)["button"] == "yours", 20, 1), "the button does not work a second time")
    code, j = p.ask("/api/claim", [("name", "robin"), ("password", PW), ("id", p.id)])
    check(code == 200, f"second login: {code} {j}")
    n.sh("touch /etc/feather/setup-done; /usr/lib/feather/settings save")
    saved = a.settings()[-1][2]
    n.reboot()
    check(n.start(disks=[a, b]) == "a", "it did not stay")
    s.up()

    # A press in the first minute, before the NAS waits for it
    n.kill()
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
        for x in ("INFO_a", "INFO_b"):
            d.write(emu.L["AREA_LBA"] + emu.L[x], bytes(512))
        d.write(emu.L["AREA_LBA"] + emu.L["SETTINGS_0"], bytes(512))
    n.start(disks=[a, b])
    p = Browser(n)
    check(n.wait(lambda: port_open(n.ports[80]) and p.ask("/api/hello")[1].get("phase") == "claim", 240), "page")
    p.id = open_page(p)["id"]
    check(n.reachable() and "first-start" not in here(), "the test was too slow")
    press()
    check(n.wait(lambda: open_page(p)["button"] == "yours", 20, 1) and "reached" in here(), "an early press")
    check(n.wait(lambda: {"confirmed", "healthy"} <= here(), 200, 2), f"the early press did not count: {here()}")

    # Installed again: the owner is known, so signing in is enough
    n.kill()
    for d in (a, b):
        files = {k: (v, 0o600) for k, v in saved.items() if k.startswith("etc/") and v}
        files["etc/feather/setup-done"] = (b"", 0o644)
        files["etc/feather/admin"] = (saved["etc/feather/admin"], 0o644)  # the page is not root and has to read it
        files["root/.ssh/authorized_keys"] = (s.pub, 0o600)
        d.make_area(s.image, "a", settings_block(files, int(time.time()) + 1000, mark()))  # above what is there already
        for x in ("INFO_a", "INFO_b"):
            d.write(emu.L["AREA_LBA"] + emu.L[x], bytes(512))
    n.start(disks=[a, b])
    check(n.wait(lambda: n.pic.last("status") == "status-green-1hz", 300), f"light: {n.pic.last('status')}; {s.why()}")
    p = Browser(n)
    check(n.wait(lambda: p.ask("/api/hello")[1].get("phase") == "ready", 60), f"page: {p.ask('/api/hello')}")
    got = p.ask("/api/login", [("name", "robin"), ("password", "wrong-password")])
    check(got[0] == 403, f"a wrong password: {got}")
    time.sleep(5)
    check("reached" not in here(), "a wrong password was enough")
    code, j = p.ask("/api/login", [("name", "robin"), ("password", PW)])
    check(code == 200, f"login: {code} {j}")
    check(n.wait(lambda: "confirmed" in here(), 60, 1), "signing in did not confirm it")


def ruin(program, service):
    """A command that breaks a service so that starting it again does not help. "sv stop" is not enough: "watch" would start it"""
    return f"rm -f {program}; printf '#!/bin/sh\\nexit 1\\n' > {program}; chmod 755 {program}; sv restart {service} || true"


@test("Restarting twice in a row, a power cut and a broken start stay with us; rescue leads to QTS once")
def restart_twice(s):
    n = s.fresh("twice")
    quiet = "SPARE_WAIT=never"  # no copy of this version into the second slot, it would start instead of this one
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b], extra=quiet)
    s.up()
    n.sh(quiet + " /usr/lib/feather/boot-ctl good first")

    def early(action, want, why):
        """A confirmed version starts, something happens before "healthy": what starts next?"""
        n.reboot() if n.alive() else None
        got = n.start(disks=[a, b], extra=quiet)
        if got == "QTS":
            got = n.start(disks=[a, b], extra=quiet)
        check(got == "a" and n.reachable(), f"{why}: start {got}")
        check("healthy" not in n.sh("ls /run/feather || true").split(), f"{why}: the test was too slow, it was confirmed already")
        action()
        if n.alive():
            n.kill()
        got = n.start(disks=[a, b], extra=quiet)
        check(got == want, f"{why}: {got} came next, expected {want}")
        if got == "QTS":
            check(n.start(disks=[a, b], extra=quiet) == "a", f"{why}: the start after QTS must be ours")
        s.up()

    def broken():
        n.sh(ruin("/usr/bin/featherd", "web"))
        check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 125, 200, 5), "time")
        check("healthy" not in n.sh("ls /run/feather || true").split(), "healthy without a web page")
        n.reboot()
    for case in s.cases(((lambda: check(n.reboot() == "reset", "no restart"), "a", "restart on request"), (lambda: (n.ssh("poweroff"), n.ended()), "a", "power-off on request"),
                         (n.kill, "a", "power cut"), (lambda: (n.sh("/usr/lib/feather/rescue-once"), n.reboot()), "QTS", "rescue"),
                         (broken, "a", "a start whose page stays dead for two minutes")), lambda x: x[2]):
        early(*case)
    n.kill()
    check(n.start(disks=[None, None], extra=quiet) == "QTS", "without disks QTS must come: it is the way in for the owner")


@test("The first installation has only one version. A copy of it goes into the second place, and it starts when the first one is damaged")
def second_copy(s):
    n = s.fresh("copy")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b])
    s.up()
    status = lambda: json.loads(n.sh("/usr/lib/feather/update status"))
    t = time.time()
    n.sh("SPARE_WAIT=20 /usr/lib/feather/boot-ctl good first")
    # It takes its time, so that nobody has to wait for the disks because of it. The marker comes last
    check(n.wait(lambda: a.flag("b") == b.flag("b") == "FN2+", 600, 5),
          f"no copy: {a.flag('b')!r} {b.flag('b')!r} {n.sh('/usr/lib/feather/boot-ctl state; dmesg | grep -v Child | tail')}")
    note("Copy of the first version into the second place", f"there {time.time() - t:.0f} s after the confirmation, emulator")
    place = lambda d, slot: d.read(emu.L["AREA_LBA"] + emu.L["SLOT_" + slot], (len(s.image) + 511) // 512)[:len(s.image)]
    check(all(place(d, x) == s.image for d in (a, b) for x in "ab"), "the copy differs")
    # It is no other version: the page has nothing to offer for going back
    n.sh("rm -f /run/feather/boot-state")
    check(status()["other"] == "", f"{status()}")
    check(n.sh("cat /run/feather/notes/spare 2> /dev/null || true") == "", "a message, although nothing is wrong")
    n.reboot()
    check(n.start(disks=[a, b]) == "a", "the copy must not be the first choice")
    s.up()
    n.reboot()
    for d in (a, b):
        d.write(emu.L["AREA_LBA"] + emu.L["SLOT_a"] + 100, bytes(512))  # a place in the image that has gone bad
    got = n.start(disks=[a, b])
    check((n.start(disks=[a, b]) if got == "QTS" else got) == "b", "the copy did not start")
    s.up()
    check(status()["slot"] == "b", f"{status()}")


@test("A disk is exchanged while the second copy is written: the other disk gets nothing of it")
def exchanged_disk(s):
    n = s.fresh("exchanged")
    a, b, theirs = s.disk("a.img"), s.disk("b.img"), s.disk("theirs.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    for i in range(64):  # something everywhere in the place where our disks have the copy
        theirs.write(emu.L["AREA_LBA"] + i * 2048, random.Random(i).randbytes(1 << 20))
    before = theirs.digest()
    n.start(disks=[a, b], late=theirs)
    s.up()
    # Only the first disk is set up. The second one has a boot area of ours as well, and is the one that is taken out
    n.sh("SPARE_WAIT=never /usr/lib/feather/boot-ctl good first; SPARE_WAIT=1 SPARE_PAUSE=5 /usr/lib/feather/disks setup single sda", seconds=400)
    check(n.wait(lambda: n.ssh("ps | grep '[b]usybox sleep 5$'"), 120, 0.5), "the copy does not begin to write: this proves nothing")
    # The first disk is being filled. The second one goes, and one with files comes
    n.sh("echo 1 > /sys/block/sdb/device/delete")
    n.plug()
    check(n.wait(lambda: "LATE-DISK" in n.ssh("cat /sys/block/sd*/device/model"), 30), "the other disk was not seen")
    check(n.ssh("ps | grep '[b]oot-ctl spare'"), "the copy has ended before the other disk was there: this proves nothing")
    name = n.sh("grep -l LATE-DISK /sys/block/sd*/device/model").split("/")[3]
    check(n.wait(lambda: not n.ssh("ps | grep '[b]oot-ctl spare'"), 200, 2), "the copy does not end")
    said = n.sh("dmesg | grep -E 'disk_put|copy of this version'")
    n.sh("sync; blockdev --flushbufs /dev/" + name)
    n.kill()
    check(theirs.digest() == before, f"the other disk ({name}) was written to: {said}")
    check(a.flag("b") == "FN2+", f"the disk that stayed has no copy: {a.flag('b')!r} {said}")
    note("Another disk in the place of the second one, in the middle of the copy", f"it is called {name} and stays as it is; {said.splitlines()[0].split('] ')[-1]}")


@test("The disks are set up while the first version is just being copied: the copy is made all the same")
def copy_and_setup(s):
    n = s.fresh("copysetup")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b])
    s.up()
    # A minute after somebody has confirmed the first start. That is when most people set up the disks. The copy rests for 9 s after each
    # piece: whoever sees that, sees it in the middle of writing
    n.sh("SPARE_WAIT=1 SPARE_PAUSE=9 /usr/lib/feather/boot-ctl good first")
    check(n.wait(lambda: n.ssh("ps | grep '[b]usybox sleep 9$'"), 120, 0.5), "the copy does not begin to write: this proves nothing")
    out = n.sh("/usr/lib/feather/disks setup mirror sda sdb 2>&1", seconds=400)
    t = time.time()
    said = lambda: n.ssh("dmesg | grep -E 'copy of this version|slot|boot-ctl'; ps | grep '[b]oot-ctl spare'")
    check("is stopped: another boot-ctl has to write" in said(), f"the copy was not stopped, this proves nothing: {said()}")
    check("able to start" not in out and "still writes" not in out, f"the setup has not waited long enough for the copy: {out}")
    check(n.wait(lambda: a.flag("b") == b.flag("b") == "FN2+", 400, 5), f"no second copy: {a.flag('b')!r} {b.flag('b')!r} {said()}")
    note("Disks set up in the middle of the copy: it is there", f"{time.time() - t:.0f} s after the setup, emulator")
    place = lambda d, slot: d.read(emu.L["AREA_LBA"] + emu.L["SLOT_" + slot], (len(s.image) + 511) // 512)[:len(s.image)]
    check(all(place(d, x) == s.image for d in (a, b) for x in "ab"), "the copy differs")
    check(n.sh("cat /run/feather/notes/spare 2> /dev/null || true") == "", "a message, although nothing is wrong")


# --- The page, as a browser uses it ---

class Browser:
    def __init__(self, nas):
        self.base = f"http://127.0.0.1:{nas.ports[80]}"
        self.token, self.cookie = "", ""

    def ask(self, path, fields=None, seconds=120):
        """fields: list of (name, value) for POST. Returns status and the answer (JSON or text)."""
        body = urllib.parse.urlencode(fields).encode() if fields is not None else None
        q = urllib.request.Request(self.base + path, data=body)
        q.add_header("Cookie", self.cookie)
        if body is not None:
            q.add_header("Origin", self.base)
            q.add_header("X-Feather-Token", self.token)
        try:
            with urllib.request.urlopen(q, timeout=seconds) as r:
                code, text, head = r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            code, text, head = e.code, e.read(), e.headers
        if head.get("Set-Cookie"):
            self.cookie = head["Set-Cookie"].split(";")[0]
        if head.get("Content-Type", "").startswith("application/json"):
            j = json.loads(text)
            self.token = j.get("token") or self.token
            return code, j
        return code, text

    def do(self, *words, secret=None):
        code, j = self.ask("/api/do", [("a", w) for w in words] + ([("s", secret)] if secret is not None else []))
        check(code == 200 and j.get("ok"), f"page: {words}: {code} {j}")
        return j


def page_look(n):
    """The look of the page for somebody who is not signed in: what the NAS says and what comes. None: a version without looks"""
    b = Browser(n)
    said, (code, page) = b.ask("/api/hello")[1].get("look"), b.ask("/")
    found = re.search(rb'<html[^>]* data-look="(\w+)"', gzip.decompress(page) if page[:2] == b"\x1f\x8b" else page)
    comes = found and found.group(1).decode()
    check(code == 200 and said == comes, f"the NAS says {said}, the page comes in {comes} ({code})")
    return said


def browser_setup(s, n, disks, by_button):
    """The whole first setup, only over HTTP."""
    return browser_disks(n, browser_claim(n, by_button), disks)


def browser_claim(n, by_button):
    """Its first part: the login, and the proof that somebody is at the NAS"""
    b = Browser(n)
    check(n.wait(lambda: port_open(n.ports[80]) and b.ask("/api/hello")[1].get("phase") == "claim", 240), "the setup page did not come up")
    note("Start of the emulator to the setup page", f"{time.time() - n.began:.0f} s, emulator")
    code, page = b.ask("/")
    check(code == 200 and (b"<!doctype html" in page[:200].lower() or page[:2] == b"\x1f\x8b"), f"page: {code} {page[:80]}")
    look = page_look(n)
    check(look in (None, "sunset"), f"a new NAS has the look {look}")
    login = [("name", "robin"), ("password", PW)]
    code, j = b.ask("/api/claim", login)
    check(code == 403, f"a login without proof: {code} {j}")
    if by_button:
        my = b.ask("/api/button", [("id", "")])[1]["id"]
        n.sh("/usr/lib/feather/button-copy")  # what feather-board starts when the button is pressed
        check(n.wait(lambda: b.ask("/api/button", [("id", my)])[1]["button"] == "yours", 20), "the button was not noticed")
        proof = ("id", my)
    else:
        m = re.search(r"[Ss]etup code[^\n]*: (\S+)", n.sh("dmesg"))
        check(m, "no setup code in the log")
        proof = ("code", m.group(1))
    code, j = b.ask("/api/claim", login + [proof])
    # Version .4 can still be busy with its own start then, and says so. It cannot be changed any more. This version has to take the first try
    end = time.time() + 60
    while look is None and "busy with another change" in json.dumps(j) and time.time() < end:
        time.sleep(3)
        code, j = b.ask("/api/claim", login + [proof])
    check(code == 200 and j["phase"] == "setup", f"first login: {code} {j}")
    return b


def browser_disks(n, b, disks, way="safe", word="ERASE"):
    """And the rest: name, look, disks, the first folder"""
    b.do("name", "wohnzimmer")
    if page_look(n):
        b.do("look", "midnight")
    j = b.do("disks", "plan", way, *disks)
    plan = json.loads(j["msg"]) if j.get("msg", "").startswith("{") else j
    text = json.dumps(plan)
    token = re.search(r'token\W+([0-9a-f]{8,})', text)
    check(token, f"plan: {j}")
    code, j = b.ask("/api/do", [("a", "disks"), ("a", "create"), ("a", token.group(1)), ("a", "erase"), ("s", "")])
    check(not j.get("ok"), "the wrong word was accepted")
    if word != "ERASE":  # the old files are still there: one word is not enough
        code, j = b.ask("/api/do", [("a", "disks"), ("a", "create"), ("a", token.group(1)), ("a", "ERASE"), ("s", "")])
        check(word in json.dumps(j) and not j.get("ok"), f"erased with one word: {code} {j}")
        token = re.search(r'token\W+([0-9a-f]{8,})', json.dumps(b.do("disks", "plan", way, *disks)))
    b.do("disks", "create", token.group(1), word, secret="")
    check(n.wait(lambda: n.ssh("mountpoint -q /srv/data && echo yes") == "yes", 300, 3), f"no data area: {b.ask('/api/live')} {n.ssh('dmesg | tail -20')}")
    check(n.wait(lambda: '"run"' not in json.dumps(b.ask("/api/live")[1].get("job", "")), 120, 2), f"{b.ask('/api/live')}")
    b.do("share", "add", "Our photos", "robin=write")
    b.do("setup", "finish")
    check(n.wait(lambda: b.ask("/api/hello")[1]["phase"] == "ready", 60, 2), f"{b.ask('/api/hello')}")
    return b, text


def exists(n, path):
    """Is there such a file or folder on the NAS? An empty answer of n.ssh() can also mean that SSH did not work, and is no "no\""""
    return n.sh(f"[ -e '{path}' ] && echo yes || echo no") == "yes"


def refused(n):
    """Did the last command of n.ssh() run, and say no? 255 comes from SSH itself: then nobody knows"""
    return n.code not in (0, 255)


def port_open(port):
    with socket.socket() as c:
        c.settimeout(3)
        try:
            c.connect(("127.0.0.1", port))
            c.sendall(b"GET /api/hello HTTP/1.1\r\nHost: feathernas\r\n\r\n")
            return c.recv(100).startswith(b"HTTP/1")
        except OSError:
            return False


def after_setup(s, n, b, older=False, look="midnight"):
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 5 << 20, 2)
    out = n.smb("put src.bin bild.bin; get bild.bin back.bin", user=f"robin%{PW}", share="Our photos")
    check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"file sharing after the setup: {out}")
    check(n.sh("hostname") == "wohnzimmer", "name")
    check(page_look(n) == look, f"the look is {page_look(n)}, not {look}")
    j = b.ask("/api/state")[1]
    check("Our photos" in json.dumps(j), f"state: {j}")
    j = b.ask("/api/live")[1]
    check(j, "live")
    if not older:
        files_on_the_page(s, n, b)


def files_on_the_page(s, n, b):
    """The file list and Windows look at the same files. What counts here is a real kernel for a 32-bit ARM."""
    q = urllib.parse.quote

    def raw(path, body=None, **more):
        r = urllib.request.Request(b.base + path, data=body, headers={"Cookie": b.cookie, **{k.replace("_", "-"): v for k, v in more.items()}})
        if body is not None:
            r.add_header("Origin", b.base)
            r.add_header("X-Feather-Token", b.token)
        try:
            with urllib.request.urlopen(r, timeout=300) as a:
                return a.status, a.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def ask(word, path="", *names, **more):
        at = "/".join(q(p) for p in ["Our photos", *filter(None, path.split("/"))])
        body = f"do={word}&path={at}" + "".join(f"&name={q(x)}" for x in names) + "".join(f"&{k}={q(v)}" for k, v in more.items())
        code, text = raw("/api/files", (body if word != "undo" else f"do=undo&id={more['id']}").encode())
        lines = [json.loads(x) for x in text.decode().split("\n") if x]
        check(lines and lines[-1].get("ok") is True, f"page: {word} {path} {names}: {code} {lines[-1:]}")
        return lines

    def names(path=""):
        return {x[1]: x for x in ask("list", path) if isinstance(x, list)}

    def deleted():
        """The list of the recycle bin on the page"""
        return {x[1].removeprefix("Our photos/"): x for x in ask("bin") if isinstance(x, list) and x[1].startswith("Our photos/")}

    def thing(word, *places):
        time.sleep(0.1)  # what came at the same moment as the list stays
        seen = "&seen=" + q(next(x["now"] for x in ask("bin") if isinstance(x, dict) and "now" in x)) if word == "gone" else ""
        code, text = raw("/api/files", (f"do={word}{seen}" + "".join(f"&thing={q('Our photos/' + p)}" for p in places)).encode())
        check(json.loads(text.decode().strip().split("\n")[-1]).get("ok") is True, f"page: {word} {places}: {code} {text[-300:]}")

    def get(path, *what, **more):
        return raw("/get/" + ask("get", path, *what)[-1]["id"], **more)

    share = {"user": f"robin%{PW}", "share": "Our photos"}
    who = n.sh("for p in $(pidof feather-ctl); do tr '\\0' ' ' < /proc/$p/cmdline | grep -q 'feather-ctl files' && cat /proc/$p/status; done; true")
    of = lambda k: re.search(rf"^{k}:\s*(.*)$", who, re.M).group(1).split()
    check(of("Uid") == ["1000"] * 4 and of("CapEff") == ["0" * 16] and of("NoNewPrivs") == ["1"], f"rights of the file helper: {who}")
    check(of("Seccomp") == ["2"], f"the file helper can start programs: {who}")

    if not ask("list")[0]["bin"]:
        # Made by a version that knew no recycle bin. The page must know that, and one can switch it on there
        text = raw("/api/files", f"do=del&path={q('Our photos')}&name=bild.bin&how=bin".encode())[1].decode()
        check("no recycle bin" in text and "bild.bin" in names(), f"deleted although there is no recycle bin: {text}")
        b.do("share", "bin", "Our photos", "on")
        check(ask("list")[0]["bin"] is True, "the recycle bin was not switched on")

    src = os.path.join(n.work, "src.bin")
    want = open(src, "rb").read()
    out = n.smb("mkdir Trip; cd Trip; put src.bin one.bin; put src.bin two.bin; put src.bin three.bin; put src.bin four.bin", **share)
    check(n.code == 0, out)
    check(names()["bild.bin"][3] == len(want) and set(names("Trip")) == {"one.bin", "two.bin", "three.bin", "four.bin"}, f"the page does not see what came over SMB: {names()}")
    check(get("Trip", "one.bin")[1] == want, "download differs")
    check(get("Trip", "one.bin", Range="bytes=1000000-1000099") == (206, want[1000000:1000100]), "part of a file")
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(get("Trip")[1]))
    check(z.testzip() is None and z.read("Trip/two.bin") == want, f"zip: {z.namelist()}")

    # Upload, read it over SMB. Same owner and mode as a file that came over SMB
    up = lambda name, how="new": raw("/api/put", want, X_Feather_File=f"path={q('Our photos')}/Trip/{q(name)}&how={how}&time=1700000000")
    code, text = up("Größe €.bin")
    check(code == 200, f"upload: {code} {text}")
    out = n.smb("cd Trip; get \"Größe €.bin\" back.bin", **share)
    check(n.code == 0 and open(os.path.join(n.work, "back.bin"), "rb").read() == want, f"what was uploaded cannot be read over SMB: {out}")
    base = "/srv/data/Our photos"
    check(n.sh(f"stat -c '%U:%G %Y' '{base}/Trip/Größe €.bin'") == "feather-files:feather-files 1700000000", "owner and time of an upload")
    note("Mode of a file from SMB and from the page", n.sh(f"stat -c %a '{base}/Trip/one.bin' '{base}/Trip/Größe €.bin' | tr '\\n' ' '"))

    # Both must use the same folder in the recycle bin, whoever was there first
    undo = ask("del", "Trip", "one.bin", how="bin")[-1]["undo"]
    check(n.sh(f"ls '{base}/Recycle bin'") == "Trip", "the page has put it somewhere else")
    out = n.smb("cd Trip; del two.bin", **share)
    check(n.code == 0 and n.sh(f"ls '{base}/Recycle bin' '{base}/Recycle bin/Trip'").split() == ["/srv/data/Our", "photos/Recycle", "bin:", "Trip", "/srv/data/Our", "photos/Recycle", "bin/Trip:", "one.bin", "two.bin"],
          f"the file server does not take the folder of the page: {out} " + n.sh(f"find '{base}/Recycle bin'"))
    out = n.smb("mkdir Second; cd Second; put src.bin a.bin; put src.bin b.bin; del a.bin", **share)
    ask("del", "Second", "b.bin", how="bin")
    check(n.sh(f"ls '{base}/Recycle bin'").split() == ["Second", "Trip"], "the page does not take the folder of the file server: " + n.sh(f"find '{base}/Recycle bin'"))
    ask("undo", id=undo)
    check("one.bin" in names("Trip"), "undo")
    code, text = up("three.bin", "replace")
    check(code == 200 and deleted()["Trip/three.bin"][0] == "f", f"replace: {code} {text}")
    ask("del", "", "Trip", how="bin")
    there = deleted()
    check("Trip" not in names() and there["Trip"][0] == "d" and there["Trip"][3] >= 5 * len(want) and {"Second/a.bin", "Second/b.bin"} <= set(there), f"a whole folder: {there}")
    # The page and the file server both note who it was. robin is the owner, and the only person here
    check(there["Trip"][4:] == ["robin"] and there["Second/a.bin"][4:] == ["robin"] and there["Second/b.bin"][4:] == ["robin"], f"who it was: {there}")
    # Windows sees nothing of it, and nobody gets the name
    out = n.smb("ls; recurse; ls", **share)
    check(n.code == 0 and "bild.bin" in out and "recycle" not in out.lower(), f"the bin over SMB: {out}")
    for c in ('ls "Recycle bin/*"', 'cd "recycle BIN"; ls', 'get "Recycle bin/Trip/one.bin" back.bin', 'del "Recycle bin/Trip/one.bin"', 'mkdir "recycle bin"', 'rename bild.bin "Recycle Bin"',
              'put src.bin "Recycle bin"'):
        out = n.smb(c, **share)
        check(re.search("NT_STATUS_(OBJECT_(NAME|PATH)_NOT_FOUND|NO_SUCH_FILE|ACCESS_DENIED)", out), f"{c}: {out}")
    check(deleted() == there and "bild.bin" in names(), f"changed over SMB: {deleted()}")
    thing("back", "Trip")
    check(set(names()) == {"bild.bin", "Second", "Trip"} and "two.bin" in names("Trip"), f"put back: {names()}")

    # A share that somebody has set up by hand outside of the data disks: its bin is a folder in Windows, and the list does without it. A folder
    # with nearly the same name is one like any other, beside our bin
    n.sh("cp /etc/ksmbd/ksmbd.conf /tmp/before; mkdir -p '/tmp/hand/Recycle bin' && echo old > '/tmp/hand/Recycle bin/old.txt' && chown -R feather-files:feather-files /tmp/hand && "
         "printf '\\n[Hand]\\n\\tpath = /tmp/hand\\n\\tread only = no\\n\\tvalid users = robin\\n' >> /etc/ksmbd/ksmbd.conf && ksmbd.control --reload && /usr/lib/feather/feather-ctl status publish && "
         f"mkdir '{base}/RECYCLE BIN' && echo mine > '{base}/RECYCLE BIN/doc' && chown -R feather-files:feather-files '{base}/RECYCLE BIN'; sleep 1")
    out = n.smb("ls; put src.bin new.bin; del new.bin; del \"Recycle bin/old.txt\"; ls \"Recycle bin/*\"", user=f"robin%{PW}", share="Hand")
    check(n.code == 0 and "Recycle bin" in out and "new.bin" in out.split("putting")[1] and n.sh("ls '/tmp/hand/Recycle bin'") == "new.bin", f"a bin that Windows sees: {out}")
    check(not any(isinstance(x, list) and x[1].startswith("Hand") for x in ask("bin")), "the bin of a share by hand is in the list")
    out = n.smb("ls; get \"RECYCLE BIN/doc\" back.bin; put src.bin \"RECYCLE BIN/new\"; rename \"RECYCLE BIN\" Mine; ls Mine/*", **share)
    check(n.code == 0 and "NT_STATUS" not in out and "RECYCLE BIN" in out and "Recycle bin" not in out and "new" in names("Mine"), f"a folder with other capitals: {out}")
    n.sh("cat /tmp/before > /etc/ksmbd/ksmbd.conf; ksmbd.control --reload; /usr/lib/feather/feather-ctl status publish; rm -r /tmp/hand")
    # The process that notes who it was has ended: both start again, and only one deletion has no name
    marks = "for p in $(pidof feather-ctl); do tr '\\0' ' ' < /proc/$p/cmdline | grep -q ' marks' && echo $p; done; true"
    pid = n.sh(marks)
    n.sh(f"kill {pid}")
    ask("del", "Mine", "doc", how="bin")
    check(n.wait(lambda: n.sh(marks) not in ("", pid) and n.sh("/usr/lib/feather/feather-ctl files ping; echo $?") == "0", 30, 1), "it does not start again")
    ask("del", "Mine", "new", how="bin")
    there = deleted()
    check(there["Mine/doc"][4:] == [] and there["Mine/new"][4:] == ["robin"], f"with and without a name: {there}")
    ask("del", "", "Mine", how="gone")
    # The rules of a folder change while something of it is in the bin. What is deleted after that has another place there, by the page and by
    # Windows, and still comes back to where it was. A folder that really has such a name has a third place
    n.smb("mkdir Own; put src.bin Own/1; put src.bin Own/2; put src.bin Own/3", **share)
    n.sh("/usr/lib/feather/feather-ctl folder access 'Our photos' Own robin=write")
    n.smb("del Own/1", **share)
    n.sh("/usr/lib/feather/feather-ctl folder same 'Our photos' Own")
    n.smb("del Own/2; mkdir \"Own (2)\"; put src.bin \"Own (2)/4\"; del \"Own (2)/4\"", **share)
    ask("del", "Own", "3", how="bin")
    there = {p: x[5:] for p, x in deleted().items() if p.startswith("Own")}
    check(there == {"Own/1": [], "Own (2)/2": ["Our photos/Own/2"], "Own (2)/3": ["Our photos/Own/3"], "Own (2) (2)/4": ["Our photos/Own (2)/4"]}, f"places in the bin: {there}")
    thing("back", "Own (2)/2", "Own (2)/3", "Own (2) (2)/4")
    check(set(names("Own")) == {"2", "3"} and set(names("Own (2)")) == {"4"}, f"back in the wrong place: {names('Own')} {names('Own (2)')}")
    ask("del", "", "Own", "Own (2)", how="gone")
    n.sh(f"rm -r '{base}/Recycle bin/Own'")  # it has rules, so the page would ask before it goes for good

    # More than 2 GB, which a program with 32 bits only can open if it says so
    n.sh(f"dd if=/dev/zero of='{base}/large' bs=1 count=0 seek=2500M 2> /dev/null; printf end >> '{base}/large'; chown feather-files:feather-files '{base}/large'")
    check(names()["large"][3] == 2_621_440_003 and get("", "large", Range="bytes=2621440000-") == (206, b"end"), "a file with more than 2 GB")
    ask("del", "", "large", how="gone")

    n.sh(f"mkdir '{base}/many'; cd '{base}/many'; i=0; while [ $i -lt 3000 ]; do : > $i.jpg; i=$((i + 1)); done; chown -R feather-files:feather-files .", seconds=300)
    began = time.time()
    check(len(names("many")) == 3000, "3000 files")
    note("List of 3000 files on the page", f"{time.time() - began:.1f} s, emulator")
    check(ask("count", "")[-1]["files"] >= 3006, "count")
    ask("del", "", "many", how="gone")
    check("many" not in names(), "delete for good")
    # Everything as before, because this is done again after a restart
    ask("del", "", "Trip", "Second", how="gone")
    old = deleted()
    if old:
        thing("gone", *old)
    check(set(names()) == {"bild.bin"} and not deleted() and not n.sh(f"ls '{base}/Recycle bin'"), f"left over: {names()} {old}")
    mem = n.sh("for p in $(pidof feather-ctl featherd); do echo $(tr '\\0' ' ' < /proc/$p/cmdline) $(grep VmRSS /proc/$p/status); done")
    note("Memory of the page's programs", mem.replace("\n", ", "))
    bad = not_running(n)
    check(not bad, f"services not running, or not for long: {bad}")


@test("Setup in the browser with two blank disks")
def web_blank(s):
    n = s.fresh("webblank")
    n.seed_flash(s.seed())
    disks = [s.disk("a.img"), s.disk("b.img")]
    n.start(image=s.image, settings="flash", disks=disks)
    check(n.reachable(), "SSH")
    b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=False)
    after_setup(s, n, b)
    s.up()
    # A wrong fixed address, set on the page, goes back by itself
    n.near.who_has("10.0.2.15", "10.0.2.77")
    code, j = b.ask("/api/do", [("a", w) for w in ("network", "fixed", "192.168.50.5/24", "-", "-")])
    check(n.wait(lambda: n.near.who_has("192.168.50.5", "192.168.50.9", 1), 40), f"fixed address from the page: {code} {j}")
    check(n.wait(lambda: n.near.who_has("10.0.2.15", "10.0.2.77", 1), 180), "did not go back")
    check(n.reachable(90), "SSH after going back")
    b.do("power", "restart")
    check(n.ended() == "reset", "restart from the page")
    n.start(image=s.image, settings="flash", disks=disks)
    s.up()
    b = Browser(n)
    check(b.ask("/api/hello")[1]["phase"] == "ready", "the setup was forgotten")
    code, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
    check(code == 200 and j.get("ok"), f"login: {code} {j}")
    after_setup(s, n, b)


@test("Undo for 120,000 files, with the real limits of the file helper")
def many_files(s):
    """The helper may use 64 MB of addresses. The emulator for single programs ignores that, so this needs a whole system."""
    n = s.fresh("many")
    n.seed_flash(s.seed())
    # The NAS makes one inode for each 256 KB, and this needs 195,000 of them. The images stay small, empty space is not stored
    n.start(image=s.image, settings="flash", disks=[s.disk(d, size=56 << 30) for d in ("a.img", "b.img")])
    check(n.reachable(), "SSH")
    b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=True)
    n.sh("echo frozen > /sys/block/md0/md/sync_action")  # 56 GB of nothing need not be copied to the other disk
    q, count, base = urllib.parse.quote, 120_000, "/srv/data/Our photos"
    free = int(n.sh("stat -f -c %d /srv/data"))
    check(free > 200_000, f"room for only {free} files")

    def ask(body):
        r = urllib.request.Request(b.base + "/api/files", data=body.encode(), headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
        with urllib.request.urlopen(r, timeout=1800) as a:
            return json.loads(a.read().decode().strip().split("\n")[-1])

    def helper():
        out = n.sh("for p in $(pidof feather-ctl); do tr '\\0' ' ' < /proc/$p/cmdline | grep -q 'feather-ctl files' && { echo $p; grep -E 'VmPeak|VmHWM' /proc/$p/status; grep 'Max address space' /proc/$p/limits; }; done; true")
        m = re.fullmatch(r"(\d+)\nVmPeak:\s+(\d+) kB\nVmHWM:\s+(\d+) kB\nMax address space\s+(\d+)\s+(\d+)\s+bytes\s*", out + "\n")
        check(m, f"the file helper: {out}")
        return [int(x) for x in m.groups()]
    here = lambda: int(n.sh(f"ls '{base}/Many' 2> /dev/null | wc -l", seconds=600))  # a computer with other tests on it takes minutes to sort them
    many, wide = s.case("put into the bin and taken back, twice"), s.case("too many folders")
    pid, _, _, soft, hard = helper()
    check(soft == hard == 64 << 20, f"limit of the file helper: {soft} {hard}")
    if many:
        # A folder with this name is in the bin already, so all of them are moved one by one, and told one by one
        n.sh(f"cd '{base}' && mkdir -p 'Recycle bin/Many' Many && chown feather-files:feather-files 'Recycle bin/Many' Many && chmod 775 'Recycle bin/Many' Many && "
             f": > 'Recycle bin/Many/first' && cd Many && awk 'BEGIN {{ for (i = 1; i <= {count}; i++) printf \"IMG_%06d.jpg\\n\", i }}' | xargs touch && chown -R feather-files:feather-files . && sync", seconds=1800)
        check(here() == count, "the files for the test")
        ids, times = ["ab" * 16, "cd" * 16], []
        for i in ids:
            for what in (f"do=del&path={q('Our photos')}&name=Many&how=bin&id={i}", f"do=undo&id={i}"):
                began = time.time()
                r = ask(what)
                times.append(f"{time.time() - began:.0f}")
                check(r.get("ok") is True, f"{what}: {r}, {helper()}, {n.ssh('dmesg | tail -5')}")
                check(here() == (count if "undo" in what else 0), f"{what}: {here()} files are there")
        now = helper()
        check(now[0] == pid, "the file helper ended and was started again")
        note("Files put into the bin and taken back one by one", f"{count}, twice: {', '.join(times)} s, emulator")
        note("The file helper needed at most", f"{now[2] / 1024:.1f} MB of memory, {now[1] / 1024:.0f} of {soft >> 20} MB of addresses")
    # What does not fit into its memory is refused with a sentence
    if not wide:
        return
    n.sh(f"mkdir '{base}/wide'; cd '{base}/wide' && x=$(printf 'x%.0s' $(seq 240)) && awk -v x=$x 'BEGIN {{ for (i = 1; i <= 75000; i++) print i x }}' | xargs mkdir && chown -R feather-files:feather-files .", seconds=1800)
    r = ask(f"do=count&path={q('Our photos')}/wide")
    check(r.get("ok") is False and "too many folders" in r["text"], f"more folders than the helper can keep in mind: {r}")
    check(helper()[0] == pid and n.sh("/usr/lib/feather/feather-ctl files ping; echo $?") == "0", "the file helper does not live on")
    check(ask(f"do=list&path={q('Our photos')}").get("ok") is True, "a list afterwards")


@test("Power cuts around the moment when the page says done: it is there, and half a file never has a name")
def page_cut(s):
    n = s.fresh("pagecut")
    n.seed_flash(s.seed())
    disks = [s.disk("a.img"), s.disk("b.img")]
    n.start(image=s.image, settings="flash", disks=disks, odd=True)
    check(n.reachable(), "SSH")
    b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=False)
    n.sh("echo frozen > /sys/block/md0/md/sync_action")
    top, q = "Our photos", urllib.parse.quote

    def send(path, body, **more):
        r = urllib.request.Request(b.base + path, data=body, headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token, **{k.replace("_", "-"): v for k, v in more.items()}})
        with urllib.request.urlopen(r, timeout=300) as a:
            return json.loads(a.read().decode().strip().split("\n")[-1])

    def do(word, path, name, **more):
        r = send("/api/files", (f"do={word}&path={q(path)}&name={q(name)}" + "".join(f"&{k}={q(v)}" for k, v in more.items())).encode())
        check(r.get("ok") is True, f"{word} {path} {name}: {r}")

    def names(path):
        r = urllib.request.Request(b.base + "/api/files", data=f"do=list&path={q(path)}".encode(), headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
        with urllib.request.urlopen(r, timeout=300) as a:
            return {x[1] for x in map(json.loads, a.read().decode().splitlines()) if isinstance(x, list)}

    def put(path, data, how="new"):
        r = send("/api/put", data, X_Feather_File=f"path={q(path)}&how={how}&time=1700000000")
        check(r.get("ok") is True, f"upload {path}: {r}")
        return r["name"]

    # A disk has a cache of its own, and a power cut takes away what was not flushed. So every write to one disk is recorded, and
    # then the power is cut many times, always when the end of a journal entry has just arrived: that is the worst moment.
    # Somebody else saves small files meanwhile, so that the journal is written all the time
    if s.case("cuts while files are uploaded"):
        put(f"{top}/film", b"the first")
        n.sh("sync; sleep 2")
        base, one, got, writes = (os.path.join(n.work, x) for x in ("base", "one", "got", "fault0.record"))
        n.command("stop")
        time.sleep(0.3)
        emu.copy_file(disks[0].path, base)
        open(writes, "w").close()
        n.command("cont")
        n.sh("(while [ ! -e /tmp/enough ]; do dd if=/dev/zero of=/srv/data/other bs=4k count=1 conv=fsync; usleep 30000; done) > /dev/null 2>&1 < /dev/null &")
        r = random.Random(3)
        want, told = {"film": [b"the first"]}, []
        for i, how in enumerate(["new", "both", "replace"] * 5):
            name, data = f"new {i}" if how == "new" else "film", r.randbytes(2 << 20)
            want.setdefault(put(f"{top}/{name}", data, how), []).append(data)
            told.append((os.path.getsize(writes), name))
        n.kill()
        with open(writes, "rb") as f:
            raw = f.read()
        ops, at = [], 0
        while at + 13 <= len(raw):
            kind, offset, size = struct.unpack(">BQI", raw[at:at + 13])
            ops.append((kind, offset, raw[at + 13:at + 13 + size], at + 13 + size))
            at += 13 + size
        ends = [i for i, (kind, _, d, _) in enumerate(ops) if kind == 1 and any(d[x:x + 8] == b"\xc0\x3b\x39\x98\0\0\0\2" for x in range(0, len(d), 4096))]
        check(len(ends) > 30, f"only {len(ends)} journal entries in {len(ops)} writes")
        start = (emu.L["AREA_LBA"] + emu.L["AREA_SECTORS"]) * 512
        with open(base, "rb") as f, open(one, "wb") as h:
            f.seek(start)
            h.write(f.read(1 << 20))
            h.truncate(os.path.getsize(base) - start)
        m = re.search(r"Data Offset : (\d+)", subprocess.run(["mdadm", "--examine", one], capture_output=True, text=True).stdout)
        check(m, "where the files begin on the disk")
        fs, safe, bad = f"{one}?offset={start + int(m.group(1)) * 512}", 0, []
        cuts = sorted(r.choices(ends, k=150))
        for cut in cuts:
            flushed = max((i for i in range(cut) if ops[i][0] == 3), default=0)
            with open(base, "r+b") as f:
                for kind, offset, d, _ in ops[safe:flushed]:
                    if kind == 1:
                        f.seek(offset)
                        f.write(d)
            safe = max(safe, flushed)
            emu.copy_file(base, one)
            with open(one, "r+b") as f:
                for i in range(flushed, cut + 1):
                    if ops[i][0] == 1 and (i == cut or r.random() < 0.8):
                        f.seek(ops[i][1])
                        f.write(ops[i][2])
            subprocess.run(["e2fsck", "-y", "-E", "journal_only", fs], capture_output=True)
            shutil.rmtree(got, ignore_errors=True)
            os.mkdir(got)
            subprocess.run(["debugfs", "-R", f'rdump "/{top}" {got}', fs], capture_output=True)
            there = {x: open(os.path.join(got, top, x), "rb").read() for x in os.listdir(os.path.join(got, top)) if x in want}
            check("film" in there, f"after a power cut there is no film at all: {list(there)}")
            bad += [f"{x} is damaged" for x, d in there.items() if d not in want[x]]
            bad += [f"{x} is not there, but the page had said done" for size, x in told if size <= ops[flushed][3] and x not in there]
        check(not bad, f"{len(cuts)} power cuts: {len(bad)} times something is wrong, first {bad[:3]}")
        before = sum(ops[c][3] < told[-1][0] for c in cuts)
        check(before > 50, f"only {before} of {len(cuts)} power cuts came before the page had said done")
        note("Power cuts while files are uploaded, 20 % of what was not flushed is lost", len(cuts))
        os.unlink(writes)
    steps_, silent = s.case("a cut right after each step"), s.case("one disk is silent")
    if steps_ or not n.alive():
        if n.alive():
            n.reboot()
        n.start(image=s.image, settings="flash", disks=disks)
        s.up()
        n.sh("echo frozen > /sys/block/md0/md/sync_action")
        b = Browser(n)
        check(b.ask("/api/login", [("name", "robin"), ("password", PW)])[0] == 200, "login")
    if steps_:
        # Not one of these may wait for the next time that the journal is written by itself
        for x in ("name", "bin", "back"):
            put(f"{top}/{x}", x.encode())
        steps = [("a new folder", lambda: do("new", top, "folder"), {"folder"}, set()),
                 ("another name", lambda: do("name", top, "name", to="other name"), {"other name"}, {"name"}),
                 ("deleted", lambda: do("del", top, "bin", how="bin"), set(), {"bin"}),
                 ("put back", lambda: (do("del", top, "back", how="bin"), send("/api/files", f"do=back&thing={q(top)}/back".encode())), {"back"}, set())]
        for what, go, there, gone in steps:
            go()
            n.kill()
            n.start(image=s.image, settings="flash", disks=disks)
            s.up()
            b = Browser(n)
            check(b.ask("/api/login", [("name", "robin"), ("password", PW)])[0] == 200, "login")
            now = names(top)
            check(there <= now and not gone & now, f"{what}: the page had said done, but after the power cut there is {now}")
            n.sh("echo frozen > /sys/block/md0/md/sync_action")
    # A silent disk can keep the NAS waiting for longer than the page does. Then it says so, and either nothing was moved or there is an Undo
    if silent:
        for x in ("slow", "first"):
            put(f"{top}/{x}", x.encode())
        n.sh("sync")
        n.kill()
        n.start(image=s.image, settings="flash", disks=disks, odd=True)
        s.up()
        b = Browser(n)
        check(b.ask("/api/login", [("name", "robin"), ("password", PW)])[0] == 200, "login")
        # Once before, so that what is needed for it was read from the disk
        do("del", top, "first", how="bin")
        n.fault(1, silent=True)
        began = time.time()
        r = send("/api/files", f"do=del&path={q(top)}&name=slow&how=bin&id={'ab' * 16}".encode())
        note("Delete while one disk is silent", f"{time.time() - began:.0f} s, {r.get('text', 'done')}")
        n.fault(1)
        if r.get("undo"):
            check(n.wait(lambda: send("/api/files", f"do=undo&id={'ab' * 16}".encode()).get("ok") is True or "slow" in names(top), 300, 10), f"Undo afterwards: {names(top)}")
        time.sleep(10)
        check("slow" in names(top), f"it is not in its place and there was no Undo: {r}, {names(top)}")


def tidy_after(n, days, even=True):
    """Sets the clock so many days ahead of ours and tidies the bins. `even`: as if these days had really passed, with a clock that has
    run evenly for 31 days. Else it is a jump, and `clock.rs` of `feather-ctl` lets nothing go"""
    now = int(time.time()) + int(days * 86400)
    state = f"echo {now - 31 * 86400} {31 * 86400} {now} $(cut -d. -f1 /proc/uptime) 0 0 0 $(cat /proc/sys/kernel/random/boot_id) 0 > /run/feather/clock-steady; "
    n.sh(f"date -u -s @{now}; {state if even else ''}/usr/lib/feather/feather-ctl tidy")


def share_bin(n, share):
    """Clients do not see the recycle bin. This shares it as a folder of its own, for the same people, so that the file server itself
    can be asked who would get at what is in it. The rules of the folders in there count as ever. Returns its name"""
    n.sh(f"""cd /etc/ksmbd && ! grep -q '^.{share} deleted.$' ksmbd.conf && awk -v want='[{share}]' -v new='[{share} deleted]' '
        /^\\[/ {{ on = $0 == want; if (on) {{ out = new "\\n"; next }} }}
        on {{ if ($1 == "path") $0 = $0 "/Recycle bin"; out = out $0 "\\n" }}
        END {{ printf "\\n%s", out }}' ksmbd.conf > /tmp/more && cat /tmp/more >> ksmbd.conf && /usr/lib/feather/settings save && ksmbd.control --reload && sleep 1""")
    return f"{share} deleted"


@test("What was deleted waits 30 days in the recycle bin, also a whole folder, and then it goes")
def bin_days(s):
    n = s.fresh("bindays")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", disks=[s.disk("a.img"), s.disk("b.img")])
    check(n.reachable(), "SSH")
    b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=False)
    base, day = "/srv/data/Our photos", 0

    def page(word, path, name, **more):
        body = urllib.parse.urlencode([("do", word), ("path", path), ("name", name), *more.items()], quote_via=urllib.parse.quote).encode()
        r = urllib.request.Request(b.base + "/api/files", data=body, headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
        with urllib.request.urlopen(r, timeout=300) as a:
            # Work that takes longer first says how far it is, one line each time
            j = json.loads(a.read().decode().strip().split("\n")[-1])
        check(j.get("ok") is True, f"{word} {path} {name}: {j}")

    def listed():
        r = urllib.request.Request(b.base + "/api/files", data=b"do=bin", headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
        with urllib.request.urlopen(r, timeout=300) as a:
            return a.read().decode()

    def smb(commands):
        out = n.smb(commands, user=f"robin%{PW}", share="Our photos")
        check(n.code == 0 and "NT_STATUS" not in out, f"{commands}: {out}")

    def tidied(days, even=True):
        """That many days later. What is in the bin after the tidying"""
        nonlocal day
        day += days
        tidy_after(n, day, even)
        return set(n.sh(f"cd '{base}/Recycle bin' && find . -type f | sort").splitlines())
    with open(os.path.join(n.work, "x"), "w") as f:
        f.write("x")
    all_ = {"./Trip/a.jpg", "./Trip/deep/b.jpg"}
    smb("mkdir Trip; mkdir Trip/deep; put x Trip/a.jpg; put x Trip/deep/b.jpg")
    page("del", "Our photos", "Trip", how="bin")
    check(tidied(1) == all_, "one day later")
    back = urllib.request.Request(b.base + "/api/files", data=b"do=back&thing=Our%20photos/Trip", headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
    with urllib.request.urlopen(back, timeout=300) as a:
        check(json.loads(a.read().decode().strip().split("\n")[-1]).get("ok") is True, "put back")
    check(tidied(40) == set(), "not everything was taken out")
    # In the bin as a whole, as somebody with an older version could drag it there. Its files have not been touched for 40 days, but
    # that is not when they were deleted
    n.sh(f"cd '{base}' && mv Trip 'Recycle bin/Trip'")
    for days in (0, 1, 27):
        there = tidied(days)
        check(there == all_, f"deleted less than 30 days ago, and only this is left: {there}")
    check(tidied(5, even=False) == all_, "a clock that has just jumped ahead has emptied the bin")
    check(tidied(0) == set(), "after more than 30 days they are still there")
    # The clock is behind while something is deleted, by the page and over SMB. It waits its 30 days from the first tidying with the right
    # time on. Who it was is known, the day is not
    n.sh("date -u -s @1000000")
    smb("mkdir Trip; mkdir Trip/deep; put x Trip/a.jpg; put x Trip/deep/b.jpg; put x early; del early")
    page("del", "Our photos", "Trip", how="bin")
    late = all_ | {"./early"}
    check(tidied(0) == late and tidied(29) == late, "deleted with a wrong clock")
    lines = [json.loads(x) for x in listed().split("\n") if x.startswith("[")]
    check({(x[1], x[2], x[4]) for x in lines} == {("Our photos/Trip", 0, "robin"), ("Our photos/early", 0, "robin")}, f"the page says {lines}")
    check(tidied(3) == set(), "after more than 30 days with the right clock they are still there")
    # 40 days behind, which is still a time that can be true. The note has the wrong time as well, so only the clock rules help
    n.sh(f"date -u -s @{int(time.time()) + (day - 40) * 86400}")
    # The service looks at the clock every half minute. The fifth number is 1 once it has seen the jump
    n.sh("for i in $(seq 90); do set -- $(cat /run/feather/clock-steady); [ $5 = 1 ] && exit 0; sleep 1; done; exit 1")
    check(n.code == 0, "nobody has noticed that the clock was set back")
    smb("mkdir Trip; mkdir Trip/deep; put x Trip/a.jpg; put x Trip/deep/b.jpg; put x early; del early")
    page("del", "Our photos", "Trip", how="bin")
    for _ in range(2):
        there = tidied(0, even=False)
        check(there == late, f"deleted minutes ago by a clock that was 40 days behind, and only this is left: {there}")
    check(tidied(31) == set(), "a month with the right clock later they are still there")
    # Something is deleted from the same folder and beside it all the time, and still it gets empty
    smb("mkdir Used")
    for i in range(8):
        smb(f"put x Used/{i}; del Used/{i}; mkdir Beside{i}; put x Beside{i}/x; del Beside{i}/x")
        tidied(1)  # a new folder counts from here on
        there = tidied(6)
    check(there == {f"./{x}" for i in range(4, 8) for x in (f"Used/{i}", f"Beside{i}/x")}, f"a week between two files, 56 days: {there}")


@test("Page on a full disk: Delete and Replace, and the bin looks at the rights of every folder on the way")
def full_page(s):
    n = s.fresh("fullpage")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", disks=[s.disk("a.img"), s.disk("b.img")])
    check(n.reachable(), "SSH")
    b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=False)
    n.sh("echo frozen > /sys/block/md0/md/sync_action")
    top, q = "Our photos", urllib.parse.quote
    b.do("user", "add", "marc", secret=PW)
    b.do("share", "access", top, "robin=write", "marc=write")

    def send(path, body, **more):
        r = urllib.request.Request(b.base + path, data=body, headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token, **{k.replace("_", "-"): v for k, v in more.items()}})
        try:
            with urllib.request.urlopen(r, timeout=300) as a:
                return json.loads(a.read().decode().strip().split("\n")[-1])
        except urllib.error.HTTPError as e:
            return json.loads(e.read().decode().strip().split("\n")[-1])

    put = lambda path, data, how="new": send("/api/put", data, X_Feather_File=f"path={q(top + '/' + path)}&how={how}&time=1700000000")
    delete = lambda path, name: send("/api/files", f"do=del&path={q(top + '/' + path)}&name={q(name)}&how=bin".encode())
    read = lambda path: n.sh(f"cat '/srv/data/{top}/{path}'")
    for d in ("open", "open/more", "open/closed"):
        up, name = (top + "/" + d).rsplit("/", 1)
        check(send("/api/files", f"do=new&path={q(up)}&name={q(name)}".encode()).get("ok"), f"new folder {d}")
    b.do("folder", "access", top, "open/closed", "robin=write", "marc=none")
    for d in ("open/more", "open/closed"):
        for x in ("deleted", "replaced"):
            check(put(f"{d}/{x}", d.encode()).get("ok"), f"{d}/{x}")
    for d in ("2019", "2019/RAW", "2020", "2020/RAW"):
        up, name = (top + "/" + d).rsplit("/", 1)
        check(send("/api/files", f"do=new&path={q(up)}&name={name}".encode()).get("ok"), f"new folder {d}")
        for x in (1, 2):
            check(put(f"{d}/{x}.jpg", d.encode()).get("ok"), f"{d}/{x}.jpg")
    bin_ = {"user": f"marc%{PW}", "share": share_bin(n, top)}
    # 40 days go by
    n.sh(f"date -u -s @{int(time.time()) + 40 * 86400}")
    n.ssh("dd if=/dev/zero of=/srv/data/fill bs=1M; dd if=/dev/zero of=/srv/data/fill2 bs=4k; dd if=/dev/zero of=/srv/data/fill3 bs=1; sync", seconds=900)
    check(n.ssh("df -k /srv/data | awk 'NR == 2{print $4}'") == "0", "the disk is not full")
    for what, r in (("delete", delete("open/closed", "deleted")), ("replace", put("open/closed/replaced", b"", "replace"))):
        check(r.get("ok") is False and "space" in json.dumps(r), f"{what} in the closed folder: {r}")
    check(read("open/closed/deleted") == read("open/closed/replaced") == "open/closed", "not everything has stayed where it was")
    out = n.smb("ls", **bin_)
    check(n.code == 0 and "deleted" not in out and "replaced" not in out, f"in the bin: {out}")
    for what, r in (("delete", delete("open/more", "deleted")), ("replace", put("open/more/replaced", b"", "replace"))):
        check(r.get("ok") is True, f"{what} in the open folder: {r}")
    check(read("Recycle bin/deleted") == read("Recycle bin/replaced") == "open/more" and read("open/more/replaced") == "", "from the open folder: " + n.sh(f"find '/srv/data/{top}'"))
    # Two files with one name stay two, also for Undo of the first after the second. Folders stay in their places, or two with
    # one name would become one in the bin
    ids = ["19" * 16, "20" * 16]
    for year, i in zip(("2019", "2020"), ids):
        r = send("/api/files", f"do=del&path={q(top)}/{year}&name=1.jpg&name=RAW&how=bin&id={i}".encode())
        check(r.get("undo") == i and r.get("left") == ["RAW"] and "RAW" in r["text"] and "space" in r["text"], f"a file and a folder: {r}")
    tree = lambda: n.sh(f"cd '/srv/data/{top}' && find 2019 2020 'Recycle bin' -type f | sort").splitlines()
    raw = [f"{y}/RAW/{x}.jpg" for y in ("2019", "2020") for x in (1, 2)]
    check(sorted(tree()) == sorted([*raw, "2019/2.jpg", "2020/2.jpg", *(f"Recycle bin/{x}" for x in ("1 (2).jpg", "1.jpg", "deleted", "replaced"))]), f"{tree()}")
    r = send("/api/files", f"do=undo&id={ids[0]}".encode())
    check(r.get("ok") is True and read("2019/1.jpg") == "2019" and read("Recycle bin/1 (2).jpg") == "2020", f"Undo of the first: {r} {tree()}")
    tidy_after(n, 41)
    check(set(tree()) >= {*raw, "2019/1.jpg", "Recycle bin/1 (2).jpg"}, f"a day later: {tree()}")
    n.sh("rm /srv/data/fill*")
    check(delete("open/closed", "deleted").get("ok") is True and read("Recycle bin/open/closed/deleted") == "open/closed", "with room again")
    out = n.smb("get open/closed/deleted back", **bin_)
    check("NT_STATUS_ACCESS_DENIED" in out, f"the place in the bin has other rights than the folder: {out}")
    # The same for paths that would get longer than 3900 bytes in the bin
    deep = "/".join(["d" * 200] * 19)
    for i in range(19):
        up = "/".join([top, *["d" * 200] * i])
        check(send("/api/files", f"do=new&path={q(up)}&name={'d' * 200}".encode()).get("ok"), f"level {i}")
    for x in "ef":
        at = f"{deep}/{x * 71}"
        check(send("/api/files", f"do=new&path={q(top + '/' + deep)}&name={x * 71}".encode()).get("ok") and send("/api/files", f"do=new&path={q(top + '/' + at)}&name=R".encode()).get("ok"), f"folders in {x}")
        check(put(f"{at}/g", x.encode()).get("ok") and put(f"{at}/R/a", x.encode()).get("ok"), f"files in {x}")
        r = send("/api/files", f"do=del&path={q(top + '/' + at)}&name=g&name=R&how=bin".encode())
        check(r.get("left") == ["R"] and read(f"{at}/R/a") == x, f"a long path: {r}")
    check((read("Recycle bin/g"), read("Recycle bin/g (2)")) == ("e", "f"), "two files with one name from long paths")


@test("Setup in the browser with two disks that carry QNAP partitions, started from them")
def web_qnap(s):
    n = s.fresh("webqnap")
    disks = [s.disk("a.img"), s.disk("b.img")]
    for d in disks:
        d.make_area(s.image, "a", s.seed())
    check(n.start(disks=disks) == "a", "boot loader")
    check(n.reachable(), "SSH")
    b, plan = browser_setup(s, n, ["sda", "sdb"], by_button=True)
    after_setup(s, n, b)
    s.up()
    n.sh("/usr/lib/feather/boot-ctl good first")
    b.do("power", "restart")
    check(n.ended() == "reset", "restart from the page")
    check(n.start(disks=disks) == "a", "the boot area did not survive the setup")
    s.up()
    b = Browser(n)
    code, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
    check(code == 200 and j.get("ok"), f"login: {code} {j}")
    after_setup(s, n, b)
    # The other start: QNAP's own system, once
    n.sh("/usr/lib/feather/rescue-once")
    n.reboot()
    check(n.start(disks=disks) == "QTS", "rescue-once did not lead to QTS")
    check(n.start(disks=disks) == "a", "the start after that must be ours again")
    s.up()


# --- Disks and file sharing ---

@test("Extra disks (third SATA port, USB disk) are left alone by the setup")
def extra_disk(s):
    n = s.fresh("extra")
    n.seed_flash(s.seed())
    a, b, c, u = s.disk("a.img"), s.disk("b.img"), s.disk("c.img"), s.disk("u.img", size=1 << 30)
    for d in (c, u):
        d.write(0, os.urandom(1 << 20))
    before = c.digest(), u.digest()
    n.usb = [u.path]
    n.start(image=s.image, settings="flash", disks=[a, b, c])
    s.up()
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    names_ = [x["name"] for x in d["disks"]]
    # The kernel looks at all ports at the same time: the disk at the third one may be sdb. So by their serial numbers
    called = {x["serial"]: x["name"] for x in d["disks"]}
    check({"FEATHER0", "FEATHER1"} <= set(called) and "sdd" not in names_, f"{d}")
    note("Names of the disks at the first, second and third port", " ".join(called.get(f"FEATHER{i}", "?") for i in range(3)))
    n.ssh("/usr/lib/feather/disks setup single sdd")
    check(refused(n), f"the USB disk was accepted: {n.code} {n.err}")
    n.sh(f"/usr/lib/feather/disks setup mirror {called['FEATHER0']} {called['FEATHER1']}", seconds=400)
    check(json.loads(n.sh("/usr/lib/feather/disks status"))["state"] == "ok", "mirror")
    n.ssh("poweroff")
    check(n.ended() == "off", "did not switch off")
    check(before == (c.digest(), u.digest()), "an extra disk was changed")
    n.usb = []
    # The same data area in another NAS, which has its own settings: only offered, not used, until somebody adopts it. (In the same NAS its settings
    # would be found on the disks, and it would simply go on)
    n = s.fresh("adopt")
    n.seed_flash(s.seed())
    before = a.digest(), b.digest()
    n.start(image=s.image, settings="flash", disks=[a, b], mac=emu.OTHER_MAC)
    s.up()
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check([x["state"] for x in d["disks"]] == ["feather", "feather"] and d["data"] == "none", f"{d}")
    uuid = d["disks"][0]["detail"]
    n.ssh("poweroff")
    n.ended()
    check(before == (a.digest(), b.digest()), "a featherNAS disk was changed without being asked")
    n.start(image=s.image, settings="flash", disks=[a, b], mac=emu.OTHER_MAC)
    s.up()
    n.sh(f"/usr/lib/feather/disks adopt {uuid}", seconds=300)
    check(json.loads(n.sh("/usr/lib/feather/disks status"))["state"] == "ok", "adopt")


@test("The second disk comes 15 s late: setup waits, mirror waits, settings reach it")
def late_disk(s):
    n = s.fresh("late")
    a, b = s.disk("a.img"), s.disk("b.img")
    a.make_area(s.image, "a", s.seed())
    b.make_area(s.image, "a", s.seed())
    disks = "/usr/lib/feather/disks "
    published = lambda: json.loads(n.sh("cat /run/feather/disks.json 2> /dev/null || echo '{\"disks\":[]}'"))

    def start():
        check(n.start(disks=[a, None], late=b) == "a", "boot loader")
        # 15 s of the NAS's own time after its first program, as on the real one
        check(n.wait(lambda: "Run /init" in n.console(), 100, 0.2), "no start")
        time.sleep(15)
        n.plug()
    start()
    check(n.reachable(), "SSH")
    check(n.wait(lambda: len(published()["disks"]) == 2, 60, 2), f"the page still sees one disk: {published()}")
    d = json.loads(n.sh(disks + "list"))
    check(d["looking"] is False and d["modes"][0] == "mirror" and published()["modes"][0] == "mirror", f"{d} {published()}")
    s.up()
    n.sh("/usr/lib/feather/boot-ctl good first")
    n.sh(disks + "setup mirror sda sdb", seconds=400)
    check(n.wait(lambda: s.status()["action"] == "idle", 600, 3), "first copy")
    n.reboot()
    start()
    s.up()
    check(s.status()["missing"] == 0, f"the mirror did not wait for the late disk: {s.status()}")
    check("missing a disk" not in n.sh("dmesg"), "the mirror started with one half")
    check("re-add" not in n.sh("dmesg") and "recovery" not in n.sh("cat /proc/mdstat"), "the late half was filled again")
    note("Start with a disk that is 15 s late", "complete mirror, nothing copied again")
    n.reboot()
    # Really missing: goes on without it, and stops looking
    n.start(disks=[a, None])
    t = s.up()
    check(s.status()["state"] == "degraded", f"{s.status()}")
    check(n.wait(lambda: json.loads(n.sh(disks + "list"))["looking"] is False, 60, 3), "looks for ever")
    # A dead disk can hold its connection longer than the 45 s after which feather-board looks for the last time, and then nothing comes
    n.sh("while [ $(cut -d. -f1 /proc/uptime) -lt 50 ]; do sleep 1; done; cd /usr/lib/feather; cp -p looking /tmp; printf '#!/bin/sh\\n[ ! -e /tmp/quiet ]\\n' > looking; setsid ./event disks > /dev/null 2>&1 < /dev/null &", seconds=100)
    check(n.wait(lambda: published()["looking"] is True, 60, 2), f"{published()}")
    n.sh(": > /tmp/quiet")
    check(n.wait(lambda: published()["looking"] is False, 60, 2), "the page says for ever that the NAS looks for disks")
    n.sh("cp -p /tmp/looking /usr/lib/feather")
    note("Start with a mirror whose second disk is really gone", f"{t} s, emulator")


@test("Only folders in the data area are ever shared, also from old settings")
def no_example(s):
    n = s.mirror()
    # ksmbd makes the last two itself: a random identifier of this server, and the accounts
    extra = set(n.sh("ls /etc/ksmbd").split()) - {"ksmbd.conf", "ksmbd.subauth", "ksmbdpwd.db"}
    check(not extra, f"extra files: {extra}")
    shares = lambda: subprocess.run(["smbclient", "-g", "-L", "//127.0.0.1", "-p", str(n.ports[445]), "-U", f"nas%{PW}", "-m", "SMB3"], capture_output=True, text=True, timeout=60).stdout
    disks_ = lambda: sorted(re.findall(r"^Disk\|([^|]*)", shares(), re.M))
    check(disks_() == ["Files"], f"shares: {shares()}")
    n.sh("printf '\\n[example]\\n\\tpath = /tmp\\n[Etc]\\n path=/etc\\n[Up]\\n\\tpath = /srv/data/../../etc\\n[Second]\\n\\tpath = /srv/data/Files\\n\\tvalid users = nas\\n' >> /etc/ksmbd/ksmbd.conf; sed -i 's/smb3 encryption = .*/smb3 encryption = mandatory/' /etc/ksmbd/ksmbd.conf; /usr/lib/feather/settings save")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True
    check(n.sh("grep '^\\[' /etc/ksmbd/ksmbd.conf") == "[global]\n[Files]\n[Second]", n.sh("grep '^\\[' /etc/ksmbd/ksmbd.conf"))
    check(disks_() == ["Files", "Second"], f"shares: {shares()}")
    want = "auto" if "+dataplane" in n.sh("uname -r") else "disabled"
    check(n.sh("grep 'smb3 encryption =' /etc/ksmbd/ksmbd.conf").strip() == f"smb3 encryption = {want}", "a stored encryption setting survived")
    check("example" not in n.sh("cat /run/feather/state.json"), "the page still lists it")


@test("Setup of a mirror, share, services")
def setup(s):
    n = s.mirror()
    st = s.status()
    check(st["state"] == "ok" and st["mode"] == "mirror", f"status {st}")
    check(n.sh("mountpoint /srv/data; stat -c %U /srv/data/Files").endswith("feather-files"), "share folder is missing")
    bad = not_running(n)
    check(not bad, f"services not running, or not for long: {bad}")
    restarts = n.sh("for s in /etc/sv/*; do cat $s/supervise/stat; done | sort | uniq -c")
    note("Services", restarts)
    check(n.reachable(), "unreachable")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check([x["state"] for x in d["disks"]] == ["member", "member"] and d["modes"] == [], f"{d}")
    check(s.a.has_area() and s.b.has_area(), "the boot area did not survive the setup")
    # The test put settings without a mark on the disks, like version .4. Now they have the mark of this NAS
    check([d.settings()[-1][1] for d in (s.a, s.b)] == [mark()] * 2, f"marks: {[(b[0], b[1]) for d in (s.a, s.b) for b in d.settings()]}")
    check(re.search(r"^rootfs / \S+ \S*nosuid", n.sh("cat /proc/mounts"), re.M), "programs can still become root: " + n.sh("grep ' / ' /proc/mounts"))
    # /tmp has a limit. Anywhere else, every account could fill the memory of the whole system
    check((got := n.sh("find / -xdev -type d -perm -002").split()) in ([], ["/tmp"]), f"every account may write in {got}")
    check(n.sh("cat /proc/sys/kernel/randomize_va_space") == "2", "address randomization")
    check(n.sh("readlink -f /etc/resolv.conf; ls /tmp | grep -c resolv || true") == "/run/feather/resolv.conf\n0", "resolv.conf: " + n.sh("ls -l /etc/resolv.conf"))
    check(n.sh("/usr/lib/feather/boot-ctl state").startswith("default=a next=a trial=0"), "boot state")
    check(n.ssh("/usr/lib/feather/disks setup single sdb") == "" and refused(n), f"a second setup must be refused: {n.code} {n.err}")


@test("SMB3 write and read: signing, plain, encryption, versions, no guests")
def smb(s):
    n = s.mirror()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    # Encryption is only allowed with a kernel that can do it safely on the NAS's processor
    safe = "+dataplane" in n.sh("uname -r")
    check(f"smb3 encryption = {'auto' if safe else 'disabled'}" in n.sh("cat /etc/ksmbd/ksmbd.conf"), "encryption setting")
    if not safe:
        out = n.smb("put src.bin secret.bin; get secret.bin back.bin", protection="encrypt")
        check(n.code != 0 and not exists(n, "/srv/data/Files/secret.bin"), f"encryption was not refused: {out}")
    note("SMB3 encryption", "works" if safe else "refused, as it must be with this kernel")
    for prot in ("sign", "off", "encrypt") if safe else ("sign", "off"):
        for version in ("SMB3_11", "SMB3_00"):
            back = os.path.join(n.work, "back.bin")
            out = n.smb(f"put src.bin {prot}-{version}.bin; get {prot}-{version}.bin back.bin", protection=prot, version=version)
            check(n.code == 0, f"{prot} {version}: {out}")
            check(sha(back) == want, f"{prot} {version}: content differs")
            check(n.sh(f"sha256sum /srv/data/Files/{prot}-{version}.bin").startswith(want), f"{prot} {version}: content on the disk differs")
    n.smb("ls", version="SMB2_10")
    check(n.code != 0, "SMB 2.1 must be refused")
    n.smb("ls", user="%")
    check(n.code != 0, "access without an account must be refused")
    n.smb("ls", user="nas%wrong-password")
    check(n.code != 0, "a wrong password must be refused")
    r = subprocess.run(["smbclient", "-L", "//127.0.0.1", "-p", str(n.ports[445]), "-U", f"nas%{PW}", "-m", "SMB3"], capture_output=True, text=True, timeout=60)
    check("Files" in r.stdout, f"the share is not listed: {r.stdout} {r.stderr}")
    names = "mkdir Ordner; cd Ordner; put src.bin \"Umlaut äöü ß €.bin\"; rename \"Umlaut äöü ß €.bin\" neu.bin; del neu.bin; cd ..; rmdir Ordner"
    out = n.smb(names)
    check(n.code == 0 and "NT_STATUS" not in out, f"names, rename, delete: {out}")
    got = n.sh("stat -c '%U:%G %a' /srv/data/Files/sign-SMB3_11.bin")
    # The middle digit is the mask of the ACL that ksmbd adds
    check(got.startswith("feather-files:feather-files 6") and got.endswith("4"), f"wrong owner or mode: {got}")


@test("Rules of single folders: people, bin, USB copy, restart, a name that comes back, no kernel for it")
def folder_rules(s):
    n = s.mirror()
    ctl = "/usr/lib/feather/feather-ctl "
    if not exists(n, "/sys/module/ksmbd/parameters/folder_rules"):
        check("no rules for single folders" in n.sh(ctl + "folder access Family Private anna=write 2>&1; true"), "offered without a kernel for it")
        note("Rules of single folders", "this kernel does not know them")
        return
    for p in ("anna", "marc"):
        n.sh(f"echo {PW}-{p} | {ctl} user add {p}")
    n.sh(ctl + "share add Family anna=write marc=write")
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 3 << 20, 5)
    who = {p: dict(user=f"{p}%{PW}-{p}", share="Family") for p in ("anna", "marc")}

    def fails(p, commands, what):
        out = n.smb(commands, **who[p])
        check("NT_STATUS_ACCESS_DENIED" in out, f"{p} {what}: {out}")

    def works(p, commands, what):
        out = n.smb(commands, **who[p])
        check(n.code == 0 and "NT_STATUS" not in out, f"{p} {what}: {out}")
        return out
    works("anna", "mkdir Private; cd Private; mkdir in; put src.bin a.bin; cd in; put src.bin b.bin", "makes a folder")
    works("marc", "cd Private; get a.bin back.bin", "opens it")
    # The page says it, and Windows notices at once
    n.sh(ctl + "folder access Family Private anna=write marc=none")
    check(n.sh("stat -c '%u:%g %a' /srv/data/Family/Private") == "0:0 770", "owner and mode")
    state = json.loads(n.sh("cat /run/feather/state.json"))
    check(state["can_rules"] is True and {"anna", "marc"} <= set(state["people"]), f"state: {state}")
    for c in ("ls Private/*", "get Private/a.bin back.bin", "get Private/in/b.bin back.bin", "put src.bin Private/n.bin", "del Private/a.bin", "rename Private P2",
              "rmdir Private"):
        fails("marc", c, c)
    check("Private" in works("marc", "ls", "sees the name"), "the name is gone")
    works("anna", "cd Private; get a.bin back.bin; put src.bin n.bin; del n.bin; cd in; get b.bin back.bin", "goes on")
    check(sha(os.path.join(n.work, "back.bin")) == want, "content")
    # Deleted files, also when the page changes the rules later. Nobody sees them in Windows, and also without that they would be closed
    who["bin"] = {**who["marc"], "share": share_bin(n, "Family")}
    check(exists(n, "/srv/data/Family/Recycle bin/Private/n.bin"), "not in the bin: " + n.ssh("find /srv/data/Family"))
    fails("bin", "cd Private; get n.bin back.bin", "reads a deleted file")
    out = n.smb('get "Recycle bin/Private/n.bin" back.bin', **who["anna"])
    check("NOT_FOUND" in out, f"the bin over SMB: {out}")
    # Only open
    n.sh(ctl + "folder access Family Private anna=write marc=read")
    works("marc", "cd Private; get a.bin back.bin; cd in; get b.bin back.bin", "may open again")
    for c in ("put src.bin Private/n.bin", "put src.bin Private/in/b.bin", "del Private/in/b.bin", "mkdir Private/x", "rename Private/a.bin a.bin"):
        fails("marc", c, c)
    fails("bin", "cd Private; get n.bin back.bin", "gets back what was closed")
    del who["bin"]
    check(n.sh("sha256sum /srv/data/Family/Private/in/b.bin").startswith(want), "changed by somebody who may only open it")
    # The security tab and smbclient's chmod do nothing
    n.smb("cd Private; setmode a.bin +r; chmod 777 a.bin", **who["marc"])
    check(n.sh("stat -c '%u %a' /srv/data/Family/Private /srv/data/Family/Private/a.bin").split("\n")[0] == "0 770", "rights changed over SMB")
    # Copies to a closed folder, as the button on the front makes them
    n.sh("mkdir -p /tmp/stick/deep; echo hi > /tmp/stick/deep/x.txt; /usr/lib/feather/feather-tool copy /run/feather/usb.json /srv/data/Family/Private /tmp/stick id new stick; [ $? = 1 ]")
    n.sh(ctl + "folder access Family Private anna=write")
    works("anna", "cd Private; cd stick; cd Files; cd deep; get x.txt back.txt; del x.txt", "uses the copy")
    fails("marc", "cd Private; cd stick; ls", "sees the copy")
    check('"state":"doubt"' in n.sh("cat /run/feather/usb.json"), "a folder that is no USB stick cannot be proven to be copied")
    # The folder around it goes into the bin as a whole. Nothing empties it without a question
    n.sh(ctl + "folder same Family Private")
    works("anna", "mkdir Around; rename Private Around/Private", "puts it into another folder")
    n.sh(ctl + "folder access Family Around/Private anna=write")
    n.sh("cd /srv/data/Family && mv Around 'Recycle bin/Around'")
    n.sh(ctl + "share empty-bin Family", seconds=120)
    kept = "/srv/data/Family/Recycle bin/Around/Private/in/b.bin"
    check(n.sh(f"sha256sum '{kept}'").startswith(want), "emptying the bin has deleted a closed folder")
    n.sh("cd /srv/data/Family && mv 'Recycle bin/Around' Around")
    works("anna", "rename Around/Private Private; rmdir Around", "takes it back")
    n.smb("hardlink Private/a.bin b.bin", **who["anna"])
    check(not exists(n, "/srv/data/Family/b.bin"), "a hard link was made")
    # Somebody else with the same name
    number = n.sh("grep '^marc ' /etc/feather/people")
    n.sh(ctl + "folder access Family Private marc=write")
    works("marc", "cd Private; ls", "before")
    # marc is connected and copies, and signs in again and again. When the command ends, all of it is over
    copies = subprocess.Popen(["smbclient", "//127.0.0.1/Family", "-p", str(n.ports[445]), "-U", who["marc"]["user"], "-m", "SMB3", "-c",
                               "; ".join(["get Private/a.bin copies.bin"] * 2000)], cwd=n.work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    tries, end = [], []

    def knock():
        while not end or time.monotonic() < end[0] + 3:
            t = time.monotonic()
            tries.append((t, "getting file" in n.smb("get Private/a.bin tries.bin", **who["marc"])))
    knocking = threading.Thread(target=knock)
    knocking.start()
    try:
        check(n.wait(lambda: any(ok for _, ok in tries), 30, 0.2), "marc does not get in before")
        n.sh(ctl + "user remove marc", seconds=120)
    finally:
        end.append(time.monotonic())
        knocking.join()
    out = copies.communicate(timeout=30)[0]
    check(copies.returncode != 0 or "NT_STATUS" in out, "the connection of somebody who is gone goes on")
    late = [round(t - end[0], 1) for t, ok in tries if ok and t > end[0]]
    check(not late and tries[-1][0] > end[0], f"got in {late} s after the end")
    note("Somebody who is removed gets in for the last time", f"{end[0] - max(t for t, ok in tries if ok):.1f} s before the command ends, emulator")
    check("marc" not in n.sh("cat /etc/group /etc/passwd /etc/feather/people /etc/ksmbd/ksmbdpwd.db"), "traces of a person who is gone")
    n.sh(f"echo {PW}-marc | {ctl} user add marc Family=write")
    check(n.sh("grep '^marc ' /etc/feather/people") != number, "the same number again")
    works("marc", "ls", "the new one")
    fails("marc", "ls Private/*", "the new one sees the old one's folder")
    n.sh(ctl + "folder access Family Private anna=write")
    # Everything stays after a restart
    check(n.reboot() == "reset", "did not restart")
    s.again([s.a, s.b])
    n.is_mirror = True
    works("anna", "cd Private; get a.bin back.bin", "after the restart")
    fails("marc", "ls Private/*", "after the restart")
    # An older version has no numbers, and after lost settings everybody gets a new one. The second may also happen in the middle of the
    # first: 45 s after a start, "event" runs feather-ctl, which gives numbers to all who have none
    def restarted(change):
        # "sv" waits for the new server, "sharing" until it answers
        n.sh(change + "; sv -w 30 restart ksmbd && i=0 && until /usr/lib/feather/sharing; do i=$((i + 1)); [ $i -lt 30 ] || exit 1; sleep 1; done", seconds=200)
    for what, change in (("without numbers", "cp /etc/group /etc/passwd /etc/feather/people /tmp; rm /etc/feather/people; sed -i '/^p-/d' /etc/group; "
                                             "sed -i '/featherNAS person/d' /etc/passwd"), ("with new numbers", ctl + "people apply")):
        restarted(change)
        for p in who:
            fails(p, "ls Private/*", what)
            works(p, "ls", f"{what}, the rest")
    restarted("cp /tmp/people /etc/feather; cp /tmp/group /tmp/passwd /etc")
    # Damaged, then made again on the page
    n.sh("chmod 0 /srv/data/Family/Private")
    fails("anna", "ls Private/*", "damaged")
    n.sh(ctl + "folder access Family Private anna=write")
    works("anna", "cd Private; ls", "repaired")
    n.sh(ctl + "folder same Family Private")
    works("marc", "cd Private; get a.bin back.bin", "without rules again")
    n.sh(ctl + "share remove 'Family deleted'; " + ctl + "share remove Family; rm -rf /srv/data/Family /tmp/stick; " + ctl + "user remove marc; " + ctl + "user remove anna", seconds=200)


@test("Power cuts while the rules of folders change: the old or the new ones, and the recycle bin is never more open")
def rules_cut(s):
    n = s.mirror()
    if not exists(n, "/sys/module/ksmbd/parameters/folder_rules"):
        note("Power cuts while rules change", "this kernel does not know them")
        return
    ctl, top = "/usr/lib/feather/feather-ctl ", "/srv/data/Rules"
    people, rounds, places = ("anna", "marc", "tv"), 15, [""] + [f" ({i})" for i in range(2, 13)]
    for p in people:
        n.sh(f"echo {PW}-{p} | {ctl} user add {p}")
    n.sh(ctl + "share add Rules " + " ".join(p + "=write" for p in people))
    n.sh(f"mkdir {top}/Both {top}/Turn; echo x | tee {top}/Both/f.txt > {top}/Turn/f.txt; chown -R feather-files:feather-files {top}/*")
    deleted_ = share_bin(n, "Rules")
    # "Both" changes between two lists, tv is in neither. "Turn" has rules or none. In each round, one more folder is closed
    # to marc and tv. It has deleted files in 12 places in the bin. Every second cut aims at the moment when some of them are closed
    # and the folder is not. That needs luck: if it was too late, it aims again up to 4 times, also at an earlier place
    steps = ["Both anna=write marc=read", "$c-$r anna=write", "Both anna=read", "Turn anna=write", "Turn"]
    lines = " ".join(f"{ctl} folder {'access' if '=' in x else 'same'} Rules {x} || exit; echo {i};" for i, x in enumerate(steps))
    levels = {"Both": [{"anna": "rw", "marc": "r", "tv": ""}, {"anna": "r", "marc": "", "tv": ""}],
              "Turn": [{"anna": "rw", "marc": "", "tv": ""}, dict.fromkeys(people, "rw")]}
    with open(os.path.join(n.work, "w.txt"), "w") as f:
        f.write("w")

    def can(p, commands, share="Rules"):
        out = n.smb(commands, user=f"{p}%{PW}-{p}", share=share)
        check(not set(re.findall(r"NT_STATUS_\w+", out)) - {"NT_STATUS_ACCESS_DENIED"}, f"{p}: {out}")
        return out

    def opened(out, path):
        return f"getting file \\{path} of size" in out

    def expected(k):
        """What everybody may do after k steps of a run"""
        last = {i: (k - 1 - i) // len(steps) for i in range(len(steps))}  # the round in which step i was done last
        return {"Both": levels["Both"][0 if last[0] > last[2] else 1], "Turn": levels["Turn"][0 if last[3] > last[4] else 1]}

    def begin(command):
        return subprocess.Popen(["ssh", "-i", n.key, "-p", str(n.ports[22]), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                                 "-o", "BatchMode=yes", "root@127.0.0.1", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    r, wrong, cuts, half = random.Random(int(os.environ.get("RULES_CUTS_SEED", "1"))), [], int(os.environ.get("RULES_CUTS", "3")), 0
    aim_at, c = [6, 3, 1, 4, 2], 0
    while c < cuts or (half < cuts // 2 and not wrong and c < cuts + 4):
        aims = c % 2 or c >= cuts
        bins = " ".join(f"'Recycle bin/{c}-'$r'{x}'" for x in places)
        n.sh(f"cd {top}; for r in $(seq 0 {rounds - 1}); do for d in {c}-$r {bins}; do mkdir \"$d\"; echo x > \"$d/f.txt\"; done; done; "
             f"chown -R feather-files:feather-files {c}-* 'Recycle bin'/{c}-*; sync", seconds=200)
        # "b" restarts at once and writes nothing any more, like a power cut. "find" has the same order as feather-ctl
        aimed = f"w=$(find 'Recycle bin' -maxdepth 1 | grep -E '/{c}-1( |$)' | sed -n {aim_at[0]}p); (until [ -O \"$w\" ]; do :; done; echo b > /proc/sysrq-trigger) & " if aims else ""
        # Something else writes all the time, so that the disk has more to do
        p = begin(f"cd {top}; {aimed}(while :; do dd if=/dev/urandom of=load bs=64k count=32 conv=fsync 2> /dev/null; done) & "
                  f"c={c}; for r in $(seq 0 {rounds - 1}); do {lines} done")
        said = [p.stdout.readline().strip() for _ in steps]
        if aims:
            check(n.ended(120) == "reset", f"cut {c} did not come: {said}")
        else:
            time.sleep(r.uniform(0.5, 12))
        n.kill()
        said += [x for x in p.stdout.read().split("\n") if x.isdigit()]
        p.wait()
        done = len(said)
        check(said == [str(i % len(steps)) for i in range(done)] and done < rounds * len(steps), f"cut {c}: {said[:10]} {said[-10:]} {p.returncode}")
        s.again([s.a, s.b])
        check(s.status()["state"] == "ok", f"cut {c}: {s.status()}")
        check("EXT4-fs error" not in n.sh("dmesg"), f"cut {c}: file system")
        got = {}
        for d in levels:
            for q in people:
                out = can(q, f"get {d}/f.txt got; put w.txt {d}/{q}{c}")
                got.setdefault(d, {})[q] = "r" * opened(out, f"{d}\\f.txt") + "w" * (f"putting file w.txt as \\{d}\\{q}{c}" in out)
        # What was said to be done is there. The last word may have been lost, and one step was under way
        if got not in [expected(k) for k in range(done, done + 3)]:
            wrong.append(f"cut {c} after {done} steps: {got}")
        rows = range((done + 3) // len(steps) + 1)
        for q in people:
            out = can(q, "; ".join(f"get {c}-{i}/f.txt a" for i in rows))
            out_bin = can(q, "; ".join(f'get "{c}-{i}{x}/f.txt" b' for x in places for i in rows), deleted_)
            for i in rows:
                own, deleted = opened(out, f"{c}-{i}\\f.txt"), sum(opened(out_bin, f"{c}-{i}{x}\\f.txt") for x in places)
                closed = i * len(steps) + 1 < done
                if q == "anna" and not (own and deleted == len(places)):
                    wrong.append(f"cut {c} after {done} steps: anna cannot open {c}-{i}: {own}, deleted files {deleted}")
                if q != "anna" and (deleted and not own or closed and own):
                    wrong.append(f"cut {c} after {done} steps: {q} opens {c}-{i}: {own}, deleted files {deleted}")
                half += q == "marc" and (own and deleted < len(places) or deleted and not own)
        print(f"      cut {c}{f', aimed at place {aim_at[0]}' if aims else ''}: {done} steps, {got}, wrong so far: {len(wrong)}, between bin and folder so far: {half}", flush=True)
        n.sh(f"rm -rf {top}/{c}-* {top}/'Recycle bin'/{c}-* {top}/load", seconds=200)
        if aims:
            aim_at.append(aim_at.pop(0))
        c += 1
    note("Power cuts while rules change", f"{c}, {half} of them between the recycle bin and the folder" + ("" if half else ". NOT HIT: this moment was not tested this time") + ", emulator")
    # A person who is removed is there with everything, or gone with everything. Who gets the name later gets nothing of it
    gone = 0
    n.sh(f"mkdir {top}/Own; echo x > {top}/Own/f.txt; chown -R feather-files:feather-files {top}/Own")
    for c in range((cuts + 1) // 2):
        n.sh(f"echo {PW}-kim | {ctl} user add kim Rules=write; {ctl} folder access Rules Own kim=write", seconds=200)
        check(opened(can("kim", "get Own/f.txt got"), "Own\\f.txt"), "kim cannot open the folder")
        p = begin(f"echo go; {ctl} user remove kim && echo done")
        p.stdout.readline()
        time.sleep(r.uniform(0, 6))
        n.kill()
        said = p.stdout.read()
        p.wait()
        s.again([s.a, s.b])
        there = [int(n.sh(f"grep -c {x} || true")) for x in ("'^kim:' /etc/ksmbd/ksmbdpwd.db", "'^kim ' /etc/feather/people", "'users.*kim' /etc/ksmbd/ksmbd.conf", "'^p-kim:' /etc/group")]
        check(there in ([1, 1, 1, 1], [0, 0, 0, 0]), f"removed halfway: {there}")
        check(there[0] == 0 or "done" not in said, "kim is back")
        gone += not there[0]
        if there[0]:
            check(opened(can("kim", "get Own/f.txt got"), "Own\\f.txt"), "kim is there and cannot open the folder")
            n.sh(ctl + "user remove kim", seconds=200)
        n.sh(f"echo {PW}-kim | {ctl} user add kim Rules=write", seconds=200)
        check(not opened(can("kim", "get Own/f.txt got"), "Own\\f.txt"), "the new kim opens the folder of the old one")
        n.sh(ctl + "user remove kim", seconds=200)
    n.is_mirror = True
    note("Power cuts while a person is removed", f"{(cuts + 1) // 2}, gone after {gone} of them, emulator")
    check(not wrong, "; ".join(wrong))
    n.sh(f"{ctl} share remove '{deleted_}'; {ctl} share remove Rules; rm -rf {top}; " + "; ".join(f"{ctl} user remove {p}" for p in people), seconds=200)


@test("Changed accounts and folders count at once, also when two changes come close together")
def accounts(s):
    n = s.mirror()
    login = lambda u: (n.smb("ls", user=f"{u}%{PW}"), n.code == 0)[1]
    # The second change comes while the file server is reading after the first one. To hit that moment for certain, a pipe
    # stands in for its settings: it waits there until somebody opens the other end
    first = []
    for u in ("eva", "tom", "ida"):
        n.sh(f"cd /etc/ksmbd; sed 's/valid users = nas.*/&, {u}/' ksmbd.conf > /tmp/good; mkfifo /tmp/pipe; ln -s /tmp/pipe x; mv x ksmbd.conf; "
             f"ksmbd.control --reload; sleep 2; ksmbd.adduser -C /tmp/good --add --password={PW} {u}; sleep 1; "
             "cp /tmp/good x; mv x ksmbd.conf; : > /tmp/pipe; rm /tmp/pipe")
        time.sleep(4)
        first.append(login(u))
        check(login(u), f"{u} cannot log in at all: {n.sh('cat /etc/ksmbd/ksmbd.conf | tail -5; cut -d: -f1 /etc/ksmbd/ksmbdpwd.db')}")
    check(all(first), f"the first login after a change was judged by the old accounts, {first.count(False)} of {len(first)} times")
    # As the page does it: an account that a folder still names cannot be deleted
    n.sh("sed -i 's/, eva, tom//' /etc/ksmbd/ksmbd.conf && ksmbd.adduser --delete eva && ksmbd.adduser --delete tom && ksmbd.control --reload")
    time.sleep(3)
    got = {u: (login(u), n.smb("ls", user=f"{u}%{PW}").splitlines()[-1:]) for u in ("eva", "tom", "ida")}
    check([x[0] for x in got.values()] == [False, False, True], f"after two accounts were removed: {got} {n.sh('cut -d: -f1 /etc/ksmbd/ksmbdpwd.db; dmesg | tail -15')}")
    note("A change while the file server reads the one before", "counts for the very next login, 3 of 3 times")

    # The first login was the wrong one, and it has made another account. Five presses put accounts, access and settings back to
    # what they were before that login, also if its page is still working. The files stay
    kept = "/etc/ksmbd/ksmbdpwd.db /etc/ksmbd/ksmbd.conf /etc/feather/people /etc/feather/look /etc/feather/network /etc/hostname /etc/passwd /etc/group"
    all_of_it = lambda: n.sh(f"for f in {kept}; do echo \"== $f\"; cat $f 2> /dev/null || true; done")
    # These people were made without the page. They get their numbers at the next start, or now
    n.sh("/usr/lib/feather/feather-ctl people apply")
    before = all_of_it()
    b = owner(n)
    b.do("user", "add", "guest1", "Files=write", secret=PW)
    b.do("user", "passwd", "ida", secret=PW + "x")
    out = n.smb("mkdir theirs; ls", user=f"guest1%{PW}")
    check(n.code == 0 and "theirs" in out, f"the second account cannot write: this check proves nothing: {out}")
    done, end = [0] * 4, threading.Event()

    def ask_on(k):
        x, i = Browser(n), 0
        x.token, x.cookie = b.token, b.cookie
        while not end.is_set():
            i += 1
            words, secret = [(("user", "add", f"more{i}", "Files=write"), PW), (("user", "passwd", "ida"), PW + "y"),
                             (("share", "access", "Files", "ida=write"), None), (("share", "add", f"New{i}", "ida=write"), None)][k]
            try:
                code, j = x.ask("/api/do", [("a", w) for w in words] + ([("s", secret)] if secret else []), seconds=60)
                done[k] += code == 200 and bool(j.get("ok"))
            except (OSError, ValueError, http.client.HTTPException):  # the page has ended
                time.sleep(0.2)
    # Half of a file. The other half comes after the presses
    half = socket.create_connection(("127.0.0.1", n.ports[80]), 30)
    half.sendall(f"POST /api/put HTTP/1.1\r\nHost: 127.0.0.1:{n.ports[80]}\r\nOrigin: {b.base}\r\nCookie: {b.cookie}\r\nX-Feather-Token: {b.token}\r\n"
                 "X-Feather-File: path=Files/late.bin&how=new&time=1700000000\r\nContent-Length: 200000\r\n\r\n".encode() + bytes(100000))
    asking = [threading.Thread(target=ask_on, args=(k,), daemon=True) for k in range(4)]
    for a in asking:
        a.start()
    check(n.wait(lambda: all(done), 90, 1), f"the page does not work while four ask, this check proves nothing: {done}")
    # A finger does not wait for the answer to each press
    n.sh("for i in 1 2 3 4 5; do /usr/lib/feather/button-copy > /dev/null 2>&1 & sleep 0.3; done; wait", seconds=180)
    check(n.wait(lambda: port_open(n.ports[80]) and Browser(n).ask("/api/hello")[1].get("phase") == "claim", 60),
          f"no new login, {done}: {n.sh('cat /run/feather/again /run/feather/start-over /proc/uptime 2>&1; dmesg | tail -40')}")
    try:
        half.sendall(bytes(100000))
        half.settimeout(10)
        half.recv(1000)
    except OSError:
        pass
    half.close()
    time.sleep(5)
    end.set()
    for a in asking:
        a.join(70)
    after = all_of_it()
    check(after == before, "not as before the first login:\n" + "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="")) + n.sh("dmesg | tail -20"))
    left = n.sh("ls /etc/feather/claimed /run/feather/alerts/start-over 2> /dev/null || true")
    check(left == "", f"it says that something is left: {left}")
    check(n.sh("ls /srv/data/Files/late.bin 2> /dev/null || true") == "", "an upload of the first login has come to its end")
    note("Five presses while the page is asked by four at once", f"{sum(done)} changes taken back")
    check(n.wait(lambda: login("nas"), 60), "the file server does not come back")
    for who in ("guest1", "robin"):
        out = n.smb("ls", user=f"{who}%{PW}")
        check(n.code != 0 and "LOGON_FAILURE" in out, f"{who} can still open the folder: {out}")
    code, j = b.ask("/api/state")
    check(code != 200, f"the first login is still signed in: {code}")
    out = n.smb("ls")
    check(n.code == 0 and "theirs" in out, f"who was there before has to stay, with all files: {out}")


@test("Accounts and folders are read again and again: nobody with the right password is refused, and who is removed is out")
def reload_logins(s):
    n = s.mirror()
    for u in ("eva", "tom"):
        n.sh(f"sed -i 's/valid users = nas.*/&, {u}/' /etc/ksmbd/ksmbd.conf; ksmbd.adduser --add --password={PW} {u}")
    n.sh("ksmbd.control --reload; /usr/lib/feather/sharing")
    n.sh("dmesg -c > /dev/null")
    login = lambda u: (n.smb("ls", user=f"{u}%{PW}"), n.code == 0)
    check(login("eva")[1] and login("tom")[1], "eva or tom cannot log in at all")
    # smb() keeps its result in n, so each PC has its own words
    tries, refused, stop = [], [], threading.Event()

    def knock(user):
        while not stop.is_set():
            r = subprocess.run(["smbclient", "//127.0.0.1/Files", "-p", str(n.ports[445]), "-U", f"{user}%{PW}", "-m", "SMB3", "-c", "ls"], capture_output=True, text=True, timeout=60 * emu.SLOW)
            tries.append(user)
            if r.returncode:
                refused.append(re.sub(r"\s+", " ", r.stdout + r.stderr)[-90:].strip())
    n.sh("touch /tmp/again; (while [ -e /tmp/again ]; do ksmbd.control --reload; echo >> /tmp/reloads; sleep 0.1; done) > /dev/null 2>&1 &")
    pcs = [threading.Thread(target=knock, args=(u,)) for u in ("nas", "eva", "tom")]
    for t in pcs:
        t.start()
    time.sleep(75)
    stop.set()
    for t in pcs:
        t.join()
    n.sh("rm /tmp/again")
    reloads = int(n.sh("wc -l < /tmp/reloads"))
    note("Logins while accounts and folders are read again", f"{len(tries)}, refused {len(refused)}, read {reloads} times, emulator")
    check(len(tries) >= 60 and reloads >= 60, f"only {len(tries)} logins and {reloads} times read: this proves little")
    check(not refused, f"{len(refused)} of {len(tries)} logins were refused: {sorted(set(refused))}")
    # Damaged folders: the old ones stay in use. Whoever is not in the accounts any more is out all the same
    earlier = n.sh("dmesg -c | grep mountd || true")
    n.sh("cp /etc/ksmbd/ksmbd.conf /tmp/good; echo 'this line is wrong' >> /etc/ksmbd/ksmbd.conf; "
         "sed '/^tom:/d' /etc/ksmbd/ksmbdpwd.db > /tmp/db; cat /tmp/db > /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload; /usr/lib/feather/sharing")
    got = {u: login(u) for u in ("nas", "eva", "tom")}
    check([ok for _, ok in got.values()] == [True, True, False], f"with damaged settings, tom removed: {got}")
    log = n.sh("dmesg | grep mountd || true")
    check("the shares stay as they were" in log and "Reloaded config" in log, f"the log does not say that the settings are damaged: {log[-600:]}")
    check("Listed config" not in earlier + log, "the log is full of lines about each look at the file server")
    # A damaged account stays as it was, and only that one
    n.sh("cp /tmp/good /etc/ksmbd/ksmbd.conf; sed -i 's/^eva:.*/eva:?/' /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload; /usr/lib/feather/sharing")
    got = {u: login(u) for u in ("nas", "eva", "tom")}
    check([ok for _, ok in got.values()] == [True, True, False], f"with a damaged account: {got}")
    # After a new start there is nothing to keep: then only this account is out
    n.sh("sv -w 30 force-restart ksmbd; i=0; until /usr/lib/feather/sharing; do i=$((i + 1)); [ $i -lt 30 ] || exit 1; sleep 1; done", seconds=120)
    got = {u: login(u) for u in ("nas", "eva")}
    check([ok for _, ok in got.values()] == [True, False], f"started with a damaged account: {got}")
    # Accounts that cannot be opened: nobody says that they were read. When they are back, the first question is answered
    n.sh("mv /etc/ksmbd/ksmbdpwd.db /tmp/db; ln -s ksmbdpwd.db /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload")
    n.ssh("/usr/lib/feather/sharing")
    check(n.code != 0 and login("nas")[1], "accounts that cannot be opened: said to be read, or the old ones are gone")
    n.sh("rm /etc/ksmbd/ksmbdpwd.db; mv /tmp/db /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload")
    n.ssh("/usr/lib/feather/sharing")
    check(n.code == 0, "the accounts are back, but the first question gets no answer")
    n.sh("sed -i 's/, eva, tom//' /etc/ksmbd/ksmbd.conf; sed -i '/^eva:/d' /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload; /usr/lib/feather/sharing; rm -f /tmp/reloads /tmp/good /tmp/db")
    check(login("nas")[1] and not login("eva")[1], "at the end only nas can log in")


@test("Nobody in the network, and no wrong file, pushes a line about a failing disk out of the kernel's log")
def quiet_log(s):
    n = s.mirror()
    ctl = "/usr/lib/feather/feather-ctl "
    n.sh(f"echo {PW}-eva | {ctl} user add eva; {ctl} share add Private eva=write", seconds=120)
    # As the kernel writes it. There is no md9, so nothing else happens
    line = "EXT4-fs warning (device md9): ext4_end_bio:343: I/O error 10 writing to inode 4711"
    ours = lambda: int(n.sh("dmesg | grep -cE 'ksmbd' || true"))
    lines = lambda: int(n.sh("dmesg | wc -l"))
    still = lambda: "inode 4711" in n.sh("dmesg")

    def mark():
        n.sh(f"dmesg -c > /dev/null; echo '{line}' > /dev/kmsg")
        check(still(), "the line does not get into the log at all")

    def many(count, user, commands, wants):
        def one(_):
            r = subprocess.run(["smbclient", "//127.0.0.1/Files", "-p", str(n.ports[445]), "-U", user, "-m", "SMB3", "-c", commands], capture_output=True, text=True, timeout=300 * emu.SLOW)
            return (r.stdout + r.stderr).count(wants)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            return sum(pool.map(one, range(count)))
    mark()
    got = many(4, f"nas%{PW}", "tcon Private; " * 100 + "tcon Nowhere; " * 100, "NT_STATUS")
    check(got >= 600, f"only {got} connections were refused: this proves nothing")
    note("Lines after refused connections to folders", f"{got} refused, {ours()} lines of the file server, {lines()} in all")
    check(still(), "refused connections have pushed the line out of the log")
    got = many(300, "nobody-here%wrong", "ls", "LOGON_FAILURE") + many(12, "eva%wrong", "ls", "LOGON_FAILURE")
    check(got >= 300, f"only {got} logins were refused: this proves nothing")
    note("Lines after wrong logins", f"{got} refused, {ours()} lines of the file server, {lines()} in all")
    check(still(), "wrong logins have pushed the line out of the log")
    check(ours() < 20, f"the file server writes for single requests: {n.sh('dmesg | grep ksmbd | tail -5')}")
    # The accounts cannot be opened: then each request makes it try again
    n.sh("mv /etc/ksmbd/ksmbdpwd.db /tmp/db; ln -s ksmbdpwd.db /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload")
    many(30, "nobody-here%wrong", "ls", "")
    n.sh("rm /etc/ksmbd/ksmbdpwd.db; mv /tmp/db /etc/ksmbd/ksmbdpwd.db; ksmbd.control --reload; /usr/lib/feather/sharing")
    log = n.sh("dmesg | grep 'accounts stay as they were'")
    check(len(log.splitlines()) == 1, f"one file that cannot be opened, but in the log: {log}")
    # A wrong line and a new start: it gives up again and again
    mark()
    n.sh("cp /etc/ksmbd/ksmbd.conf /tmp/good; echo 'this line is wrong' >> /etc/ksmbd/ksmbd.conf")
    n.ssh("sv force-restart ksmbd", seconds=60)
    n.rest(60)
    note("Lines after a minute with a file server that cannot start", f"{ours()} of the file server, {lines()} in all")
    check("this line is wrong" in n.sh("dmesg"), "the log does not say why the file server does not start")
    check(still() and ours() < 60, f"a file server that cannot start fills the log: {n.sh('dmesg | tail -20')}")
    n.sh("cp /tmp/good /etc/ksmbd/ksmbd.conf")
    check(n.wait(lambda: n.ssh("/usr/lib/feather/sharing; echo $?") == "0", 60, 2), "the file is right again, but the file server does not come back")
    n.rest(10)
    n.sh("ksmbd.control --reload; /usr/lib/feather/sharing")
    check("Reloaded config" in n.sh("dmesg"), "after such a loop the file server says nothing any more")
    # A crash first, and only then the wrong line: the log must not stop at the crash
    n.rest(20)  # one that has worked for less is still part of the loop above
    worker = "for p in $(pidof ksmbd.mountd); do for q in $(pidof ksmbd.mountd); do grep -q \"^PPid:[[:space:]]*$q$\" /proc/$p/status && echo $p; done; done; true"
    n.sh(f"dmesg -c > /dev/null; echo 'wrong after a crash' >> /etc/ksmbd/ksmbd.conf; kill -9 $({worker})")
    check(n.wait(lambda: "wrong after a crash" in n.sh("dmesg"), 30, 2), f"the log says only that it has crashed: {n.sh('dmesg | grep ksmbd | tail -20')}")
    # Somebody corrects the file by hand and makes another mistake: told at the next try. The second time with a file that looks old,
    # as after a jump of the clock, and with a restart (which does not wait as long as the pause between two tries)
    looped = lambda: n.sh("read -r _ _ _ quiet < /run/feather/ksmbd.again; echo $quiet") == "1"
    for was, now, more in (("after a crash", "in another way", ""), ("in another way", "for the third time", "; touch -d '2000-01-01 00:00' /etc/ksmbd/ksmbd.conf; sv restart ksmbd || true")):
        check(n.wait(looped, 30, 1), "the next try is not a quiet one: this proves nothing")
        n.sh(f"sed 's/{was}/{now}/' /etc/ksmbd/ksmbd.conf > /tmp/other; cat /tmp/other > /etc/ksmbd/ksmbd.conf{more}")
        check(n.wait(lambda: f"wrong {now}" in n.sh("dmesg"), 40, 2), f"the log does not have the new line: {n.sh('dmesg | grep ksmbd | tail -20; cat /run/feather/ksmbd.again')}")
    # The same file: quiet again, until the ten minutes are over. That is sooner here
    time.sleep(5)
    # A quiet try leaves nothing in the log. So "finish" is asked how many there were (it may be writing the file just now)
    tried = lambda: int(n.sh("until read -r count _ < /run/feather/ksmbd.again && [ -n \"$count\" ]; do sleep 0.2; done; echo $count"))
    before = tried()
    n.sh("dmesg -c > /dev/null")
    n.rest(45)
    log, more = n.sh("dmesg"), tried() - before
    check(more > 0, f"{more} tries in 45 s: this proves nothing")
    check("wrong for" not in log, f"the same line of the same file is told again: {log[-1500:]}")
    n.sh("read -r count last said quiet < /run/feather/ksmbd.again; echo \"$count $last -600 $quiet\" > /run/feather/ksmbd.again")
    check(n.wait(lambda: "wrong for the third time" in n.sh("dmesg"), 90, 3), f"the log does not have the reason again after ten minutes: {n.sh('dmesg | grep ksmbd | tail -20; cat /run/feather/ksmbd.again')}")
    n.sh("cp /tmp/good /etc/ksmbd/ksmbd.conf")
    check(n.wait(lambda: n.sh("/usr/lib/feather/sharing; echo $?") == "0", 90, 2), "it does not come back after the second loop")
    # Its worker crashes again and again, and it waits longer. It must end all the same when it is told to. Without the watcher, as when the NAS
    # stops: after the long silence above it may just be starting the file server again
    n.sh("sv -w 20 force-stop watch || true")
    for i in range(6):
        check(n.wait(lambda: n.sh(worker), 15, 0.5), f"no worker after {i} crashes")
        n.sh(f"kill -ABRT $({worker})")
    time.sleep(3)
    check(n.sh("pidof ksmbd.mountd | wc -w") == "1" and n.sh(worker) == "", "it does not wait: this proves nothing")
    n.ssh("sv -w 10 stop ksmbd", seconds=60)
    code, left = n.code, n.sh("pidof ksmbd.mountd || true")
    check(code == 0 and left == "", f"it does not end while it waits: {code}, still there: {left!r} {n.sh('ps | grep -E [k]smbd; dmesg | tail -20')}")
    n.sh("sv start ksmbd; sv start watch")
    check(n.wait(lambda: n.sh("/usr/lib/feather/sharing; echo $?") == "0", 60, 2), "it does not start again")
    # A program that begins to answer and then hangs, or ends badly, is not a healthy one
    head = "printf '%28s    %s\\n' Name Comment"
    for what, script, want in (("hangs after the headline", f"{head}; exec sleep 60", False), ("fails after the headline", f"{head}; exit 1", False), ("has no headline", "echo Listed mountd shares", False), ("answers", head, True)):
        n.sh("mkdir -p /tmp/fake; cat > /tmp/fake/ksmbd.control; chmod 755 /tmp/fake/ksmbd.control", data=f"#!/bin/sh\n{script}\n".encode())
        n.ssh("PATH=/tmp/fake:$PATH /usr/lib/feather/sharing", seconds=60)
        check(n.code == 0 if want else refused(n), f"ksmbd.control {what}, and \"sharing\" ends with {n.code} {n.err}")
    n.sh(f"rm -rf /tmp/fake /tmp/good; {ctl} share remove Private; {ctl} user remove eva; rm -rf /srv/data/Private", seconds=120)


class Copy:
    """A copy with smbclient that we feed through a pipe, 1 MB per second, until finish(), and only 100 KB per second after the first half. So it is certainly
    under way when something happens, however slow this computer is, and it never stands still for as long as the file server waits. smbclient asks for many megabytes ahead, and alone it gives up
    if an answer takes more than 20 s. At this speed that happens on a busy computer, so it gets more time"""
    PIECE = 512 << 10

    def __init__(self, n, user, password, share, data, put=None, get=None):
        self.put, self.data, self.done, self.broken, self.fast = put, data, 0, False, threading.Event()
        self.name = f"{user}'s copy {'to' if put else 'from'} the NAS"
        self.log = os.path.join(n.work, f"{user}-{'put' if put else 'get'}-{time.monotonic_ns()}.txt")
        self.p = subprocess.Popen(["smbclient", f"//127.0.0.1/{share}", "-p", str(n.ports[445]), "-U", f"{user}%{password}", "-m", "SMB3", "-t", "300", "-c",
                                   f"put - {put}" if put else f"get {get} -"], cwd=n.work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(self.log, "wb"))
        self.thread = threading.Thread(target=self.flow, daemon=True)
        self.thread.start()

    def flow(self):
        while self.done < len(self.data):
            piece = self.data[self.done:self.done + self.PIECE]
            try:
                if self.put:
                    self.p.stdin.write(piece)
                    self.p.stdin.flush()
                elif self.p.stdout.read(len(piece)) != piece:
                    raise BrokenPipeError
            except (BrokenPipeError, ValueError):
                self.broken = True
                return
            self.done += len(piece)
            self.fast.wait(0.5 if self.done < len(self.data) // 2 else 5)

    def said(self):
        with open(self.log, encoding="utf-8", errors="replace") as f:
            return f"after {self.done >> 20} MB: {f.read().strip()[-300:]}"

    def moves(self, seconds=60):
        """Does it still get on? From now on, not some time before"""
        start, end = self.done, time.monotonic() + seconds
        while time.monotonic() < end and not self.broken and self.done < min(start + (4 << 20), len(self.data)):
            time.sleep(0.1)
        return (self.done > start or self.done == len(self.data)) and not self.broken  # one that is complete was not stopped

    def finish(self, seconds=120):
        """The rest as fast as it goes. True if all of it has gone through"""
        self.fast.set()
        self.thread.join(seconds)
        check(not self.thread.is_alive(), f"{self.name} hangs {self.said()}")
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            return self.p.wait(seconds) == 0 and not self.broken
        except subprocess.TimeoutExpired:
            self.p.kill()
            raise Failed(f"{self.name} does not end {self.said()}") from None


@test("Somebody is removed, has a new password or fewer rights: their copies stop at once, those of the others go on")
def others_keep_copying(s):
    n = s.mirror()
    check(n.ssh("ls /sys/class/ksmbd-control/end_sessions"), "this kernel cannot end the connections of one person: is kernel/patches/shares/0018 missing?")
    n.sh("dmesg -c > /dev/null")  # what is in it from the preparation has nothing to do with this
    ctl = "/usr/lib/feather/feather-ctl "
    pw = {p: f"{PW}-{p}" for p in ("anna", "marc")}
    for p in pw:
        n.sh(f"echo {pw[p]} | {ctl} user add {p}")
    n.sh(ctl + "share add Family anna=write marc=write", seconds=120)
    big = random.Random(7).randbytes(96 << 20)
    want = hashlib.sha256(big).hexdigest()
    n.ssh("cat > /srv/data/Family/big.bin; mkdir /srv/data/Family/Private; chown feather-files:feather-files /srv/data/Family/*", data=big, seconds=300, check=True)
    server = n.sh("pidof ksmbd.mountd")
    size = lambda f: int(n.ssh(f"stat -c %s /srv/data/Family/{f}") or 0)
    connected = lambda: int(n.ssh("netstat -tn | grep ':445 ' | grep -c ESTABLISHED") or 0)
    took = []

    def opens(p, what="ls"):
        return n.smb(what, user=f"{p}%{pw[p]}", share="Family"), n.code == 0

    def copies(p, to):
        return [Copy(n, p, pw[p], "Family", big, get="big.bin"), Copy(n, p, pw[p], "Family", big, put=to)]

    def change(what, command, folder="", stops=True):
        """Both copy in both directions while the command runs. anna's copies always arrive whole, marc's only if nothing was taken away"""
        anna, marc = copies("anna", "anna.bin"), copies("marc", folder + "marc.bin")
        for c in anna + marc:
            check(c.moves(), f"{what}: {c.name} does not even begin, {c.said()}")
        check(n.wait(lambda: size(folder + "marc.bin") > 0 and size("anna.bin") > 0, 30, 0.3), f"{what}: nothing of the copies is on the NAS")
        check(n.wait(lambda: connected() == 4, 20, 0.3), f"{what}: {connected()} connections instead of one for each of the four copies. Over: "
              f"{[(c.name, c.p.poll(), c.said()) for c in anna + marc if c.p.poll() is not None or c.broken]}")
        t = time.monotonic()
        n.sh(command, seconds=120)
        took.append(time.monotonic() - t)
        left, after = connected(), size(folder + "marc.bin")
        for c in anna + ([] if stops else marc):
            check(c.done < len(big), f"{what}: {c.name} was over before the change was, so this proves nothing")
        check(left == (2 if stops else 4), f"{what}: {left} connections are left after it")
        for c in anna + ([] if stops else marc):
            check(c.moves(), f"{what}: {c.name} has stopped {c.said()}")
        for c in marc if stops else []:
            # smbclient may still hand on what it had received before
            check(not c.finish() and c.done < len(big), f"{what}: {c.name} went on until its end")
        if stops:
            check(size(folder + "marc.bin") == after, f"{what}: marc has written {size(folder + 'marc.bin') - after} bytes after it")
        for c in anna + ([] if stops else marc):
            check(c.finish(), f"{what}: {c.name} did not arrive {c.said()}")
        for f in ["anna.bin"] + ([] if stops else [folder + "marc.bin"]):
            check(n.sh(f"sha256sum /srv/data/Family/{f}", seconds=120).split()[0] == want, f"{what}: {f} on the NAS has other content")
        check(n.sh("pidof ksmbd.mountd") == server, f"{what}: the file server was started again")
        n.sh(f"rm -f /srv/data/Family/anna.bin /srv/data/Family/{folder}marc.bin")

    change("Something that takes nothing from anybody", f"{ctl} share add Other anna=write && echo {PW}-tom | {ctl} user add tom Family=read && "
           f"{ctl} share access Other anna=write marc=read && {ctl} share rename Other Else && {ctl} user remove tom", stops=False)
    change("New password", f"echo {PW}-new | {ctl} user passwd marc")
    check(not opens("marc")[1], "the old password still opens the folder")
    pw["marc"] = PW + "-new"
    check(opens("marc")[1], "the new password does not open the folder")

    change("Only open", ctl + "share access Family anna=write marc=read")
    rnd_file(os.path.join(n.work, "no.bin"), 1000, 3)
    out, _ = opens("marc", "put no.bin")
    check("ACCESS_DENIED" in out and not n.ssh("ls /srv/data/Family/no.bin"), f"marc may still write: {out}")
    check(opens("marc")[1], "marc cannot open the folder any more")
    n.sh(ctl + "share access Family anna=write marc=write")

    change("Shut out of a folder inside", ctl + "folder access Family Private anna=write marc=none", folder="Private/")
    out, _ = opens("marc", "ls Private/*")
    check("ACCESS_DENIED" in out, f"marc sees the closed folder: {out}")
    check(opens("marc")[1], "marc cannot open the rest any more")

    change("Shut out of the shared folder", ctl + "share access Family anna=write marc=none")
    check(not opens("marc")[1], "marc can still open the folder")
    n.sh(ctl + "share access Family anna=write marc=write")

    change("Removed", ctl + "user remove marc")
    check(not opens("marc")[1], "marc can still sign in")
    out = n.sh("dmesg | grep -iE 'BUG|WARNING|Oops|kill command|still connected' || true")
    check(not out, f"in the kernel's log: {out}")
    note("Connections of one person ended while others copy", f"{len(took) - 1} changes, each took at most {max(took[1:]):.1f} s with SSH, emulator")

    # A shared folder that is not there any more is closed for everybody
    last = Copy(n, "anna", pw["anna"], "Family", big, get="big.bin")
    check(last.moves(), f"{last.name} does not begin, {last.said()}")
    n.sh(ctl + "share remove Family", seconds=120)
    check(not last.finish() and last.done < len(big), "a copy from a folder that is not shared any more went on until its end")
    n.sh(f"rm -rf /srv/data/Family; {ctl} share remove Else; rm -rf /srv/data/Other; {ctl} user remove anna", seconds=120)


@test("People lose rights or are removed while a request hangs: the change counts within 10 seconds for all of them")
def hanging_request(s):
    from impacket import smb3, smb3structs  # only here: no normal client does this
    n = s.mirror()
    ctl = "/usr/lib/feather/feather-ctl "
    for p in ("anna", "marc", "tom"):
        n.sh(f"echo {PW}-{p} | {ctl} user add {p}")
    n.sh(ctl + "share add Family anna=write marc=write tom=write", seconds=120)

    class Client:
        def __init__(self, user, before=0):
            """before: a session that this one takes the place of"""
            self.c = smb3.SMB3("127.0.0.1", "127.0.0.1", sess_port=n.ports[445], timeout=60, preferredDialect=smb3structs.SMB2_DIALECT_302)
            first = smb3.SMB2SessionSetup

            def setup():
                x = first()
                x["PreviousSessionId"] = before
                return x
            smb3.SMB2SessionSetup = setup
            try:
                self.c.login(user, f"{PW}-{user}")
            finally:
                smb3.SMB2SessionSetup = first
            self.c._Connection["SupportsDirectoryLeasing"] = False  # impacket fails with it if a file is not in a folder
            self.tree = self.c.connectTree("Family")

        def open(self, name, oplock=smb3structs.SMB2_OPLOCK_LEVEL_NONE):
            return self.c.create(self.tree, name, 0x12019f, 7, 0x40, 3, 0x80, oplockLevel=oplock)

    def aside(f):
        """In the background. Nobody needs the answer, it may also never come"""
        def run():
            try:
                f()
            except Exception as e:  # noqa: impacket has many, and each means that the connection is over
                over.append(str(e))
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t
    over, ls = [], lambda p: (n.smb("ls", user=f"{p}%{PW}-{p}", share="Family"), n.code == 0)[1]

    def change(what, holder, waiter, command, limit, again=False):
        """marc writes, and a request of the waiter hangs. Then the change. How long marc has gone on, and how long all of it took"""
        wrote, client = [], Client("marc")
        file = client.open("grows.bin")

        def write():
            at = 0
            while True:
                client.c.write(client.tree, file, b"x" * 60000, at)
                at += 60000
                wrote.append(time.monotonic())
        writing = aside(write)
        # The first keeps the file for itself and does not answer when it is asked to share it. So the second waits
        first, second = Client(holder), Client(waiter)
        first.open("held.bin", smb3structs.SMB2_OPLOCK_LEVEL_BATCH)
        waiting = aside(lambda: second.open("held.bin"))
        time.sleep(2)
        if again:  # a new login takes the place of the one that waits, and has to wait for that itself
            aside(lambda: Client(waiter, second.c._Session["SessionID"]))
            time.sleep(2)
        check(waiting.is_alive() and writing.is_alive() and wrote and time.monotonic() - wrote[-1] < 2, f"{what}: nothing hangs, or nothing is written, so this proves nothing. {over}")
        size = lambda: n.sh("stat -c %s /srv/data/Family/grows.bin")
        start = time.monotonic()
        said = n.ssh(command + " 2>&1", seconds=120)
        took, code, count, after = time.monotonic() - start, n.code, len(wrote), size()
        writing.join(5)
        check(not writing.is_alive() and len(wrote) == count and size() == after, f"{what}: marc still writes after it")
        last = max(wrote[-1] - start, 0)
        check(last < limit * emu.SLOW, f"{what}: marc has written for {last:.1f} s more")
        check(code == 0 and took < 70 * emu.SLOW, f"{what}: it took {took:.1f} s: {said}")
        check(n.wait(lambda: ls("tom"), 60, 1), f"{what}: the others cannot sign in again")
        slow = re.findall(r"(\w+) is still connected", said)
        check(slow == [waiter], f"{what}: a request of {waiter} hangs, and nobody waits for the others, but the log names {slow}")
        note(what, f"last write after {last:.1f} s, all of it took {took:.1f} s, emulator")

    # anna comes before marc, and the kernel waits 6 s for the request of anna. Whoever had to wait for that would be over this limit
    change("Two people lose a right, and a request of the first one hangs", "tom", "anna", ctl + "share access Family anna=read marc=read tom=write", 6)
    out = n.smb("mkdir no", user=f"marc%{PW}-marc", share="Family")
    check("ACCESS_DENIED" in out and ls("marc"), f"marc may only open the folder now: {out}")
    n.sh(ctl + "share access Family anna=write marc=write tom=write", seconds=120)
    change("Somebody is removed, and a request of theirs hangs", "marc", "marc", ctl + "user remove marc", 10, again=True)
    check(not ls("marc"), "marc can still sign in")
    n.sh(f"{ctl} share remove Family; rm -rf /srv/data/Family; {ctl} user remove anna; {ctl} user remove tom", seconds=120)


@test("Five people and ten folders in random states: the page, its file list and smbclient say the same")
def people(s):
    # On 25 December 2026, in run 51728901314, a folder was refused to somebody who may open it, late in a long run of this test. It is not
    # the reading of the accounts after a change (#31), because it came back with the same SEED when that was corrected: ask the lead first
    n = s.mirror()
    b, ctl = Browser(n), "/usr/lib/feather/feather-ctl "
    who = ("robin", "anna", "ben", "clara", "opa")
    code = re.search(r": (\S+)", n.sh(ctl + "admin code")).group(1)
    check(b.ask("/api/claim", [("name", "robin"), ("password", PW), ("code", code)])[0] == 200, "no owner")
    b.do("setup", "finish")
    folders = ["Photos", "Films", "Music", "Family videos", "Documents", "Taxes 2026", "back-up_1", "v1.2", "Kids", "z"]
    for p in who[1:]:
        b.do("user", "add", p, secret=PW)
    for f in folders:
        b.do("share", "add", f, "robin=write")
    n.sh("cd /srv/data; for f in " + " ".join(f"'{f}'" for f in folders) + "; do mkdir -p \"$f/Own/Deep/In\"; for p in . Own Own/Deep Own/Deep/In; do echo x > \"$f/$p/f\"; done; "
         "chown -R feather-files:feather-files \"$f\"; done")

    # A name may be typed as phones do it. The rights are those of the one person that it means
    for name, there in (("Anna", False), ("ANNA", False), ("Robin", True), ("Mallory", False)):
        out = n.smb("ls", user=f"{name}%{PW}", share="Photos")
        check((n.code == 0) == there and ("LOGON_FAILURE" in out) == (name == "Mallory"), f"{name}: {out}")
    check("LOGON_FAILURE" in n.smb("ls", user=f"Robin%{PW}x", share="Photos"), "a wrong password with a capital letter in the name")
    # The rules of a folder inside go by the groups of a person, which the kernel asks for separately
    b.do("share", "access", "Kids", "robin=write", "anna=read", "ben=read")
    b.do("folder", "access", "Kids", "Own", "robin=write", "anna=write", "ben=none")
    for name, may in (("anna", True), ("Anna", True), ("ANNA", True), ("Ben", False)):
        out = n.smb("cd Own; ls", user=f"{name}%{PW}", share="Kids")
        check((n.code == 0 and "NT_STATUS" not in out) == may, f"{name} in a folder with rules of its own: {out}")
    b.do("folder", "same", "Kids", "Own")
    b.do("share", "access", "Kids", "robin=write")
    # A list that was written by hand has to name an account exactly, for the file server as on the page
    n.sh("cp /etc/ksmbd/ksmbd.conf /tmp/hand; sed -i '/^\\[z\\]/,/^$/s/valid users = robin$/valid users = robin Anna/' /etc/ksmbd/ksmbd.conf; grep -q 'robin Anna' /etc/ksmbd/ksmbd.conf; "
         "ksmbd.control --reload; /usr/lib/feather/sharing; " + ctl + "look sunset")
    says = {x["name"]: x["access"]["anna"] for x in b.ask("/api/state")[1]["conf"]["shares"]}["z"]
    out = [n.smb("ls", user=f"{name}%{PW}", share="z") for name in ("anna", "Anna")]
    check(says == "none" and all("tree connect failed: NT_STATUS_ACCESS_DENIED" in x for x in out), f"a list with Anna by hand: the page says {says}, smbclient {out}")
    b.do("user", "remove", "anna")
    check("LOGON_FAILURE" in n.smb("ls", user=f"anna%{PW}", share="z"), "anna is removed and still gets in")
    n.sh("mv /tmp/hand /etc/ksmbd/ksmbd.conf; ksmbd.control --reload; /usr/lib/feather/sharing")
    b.do("user", "add", "anna", secret=PW)

    # Passwords: the same one on the page and over the network
    now = PW
    for pw in ("  Größe € 😀  ", "пароль-пароль", "$(id)`x`;'\"\\,%&=+#", "x" * 64):
        code, j = b.ask("/api/do", [("a", "admin"), ("a", "passwd"), ("s", now), ("s", pw)])
        check(j.get("ok"), f"{pw!r}: {j}")
        # That answer has another cookie than the one of the session
        b = Browser(n)
        code, j = b.ask("/api/login", [("name", "Robin"), ("password", pw)])
        r = subprocess.run(["smbclient", "//127.0.0.1/Photos", "-p", str(n.ports[445]), "-U", "robin", "-m", "SMB3", "-c", "ls"], capture_output=True, text=True,
                           env=dict(os.environ, PASSWD=pw, LC_ALL="C.UTF-8"), timeout=100)
        check(code == 200 and r.returncode == 0, f"{pw!r}: page {code}, network {r.stdout[-200:]}")
        now = pw
    code, j = b.ask("/api/do", [("a", "admin"), ("a", "passwd"), ("s", now), ("s", PW)])
    b = Browser(n)
    check(j.get("ok") and b.ask("/api/login", [("name", "robin"), ("password", PW)])[0] == 200, f"the first password again: {j}")

    levels, places, ruled = ("none", "read", "write"), ("", "Own", "Own/Deep", "Own/Deep/In"), ("Own", "Own/Deep")
    seed = int(os.environ.get("SEED", time.time()))
    r = random.Random(seed)
    # What we have asked for: {folder: {place with rules: {person: level}}}
    asked = {f: {"": dict.fromkeys(who, "none") | {"robin": "write"}} for f in folders}

    def should(f, place, p):
        """Worked out here once more, without a look at the code of the page: the nearest rules count, and closed above is closed below"""
        level, at = asked[f][""][p], ""
        for part in filter(None, place.split("/")):
            at = f"{at}/{part}".strip("/")
            if level != "none" and at in asked[f]:
                level = asked[f][at][p]
        return level

    said = {}

    def really(p, f):
        """What smbclient can do in each place"""
        words = []
        for place in places:
            d = place.replace("/", "\\") + ("\\" if place else "")
            for c in (f'ls "{d}*"', f'get "{d}f" got-{p}', f'put src "{d}{p}"', f'rename "{d}{p}" "{d}{p}2"', f'del "{d}{p}2"', f'mkdir "{d}{p}d"', f'rmdir "{d}{p}d"'):
                words += [c, "pwd"]
        out = subprocess.run(["stdbuf", "-o0", "-e0", "smbclient", f"//127.0.0.1/{f}", "-p", str(n.ports[445]), "-U", f"{p}%{PW}", "-m", "SMB3", "-c", "; ".join(words)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=n.work, timeout=200).stdout
        said[p] = out.strip()[-200:]
        if "tree connect failed: NT_STATUS_ACCESS_DENIED" in out:
            return dict.fromkeys(places, "none")
        did = ["NT_STATUS" not in x for x in out.split("Current directory is ")[:-1]]
        check(len(did) == 7 * len(places), f"seed {seed}, {p} in {f}: {out[-500:]}")
        means = {(True,) * 7: "write", (True, True) + (False,) * 5: "read", (False,) * 7: "none"}
        return {place: means.get(tuple(did[i * 7:i * 7 + 7]), f"only a part: {did[i * 7:i * 7 + 7]}") for i, place in enumerate(places)}

    with open(os.path.join(n.work, "src"), "w") as x:
        x.write("hello")
    compared, end = 0, time.monotonic() + 100 * emu.SLOW
    states = 0
    while states < 5 or time.monotonic() < end:
        states += 1
        f = r.choice(folders)
        if r.random() < 0.5:
            asked[f][""] = {p: r.choice(levels) for p in who}
            b.do("share", "access", f, *(f"{p}={l}" for p, l in asked[f][""].items()))
        else:
            # Not a set: its order is another one each time, also with the same seed
            p, some = r.choice(who), {x: r.choice(levels) for x in dict.fromkeys([f, *r.sample(folders, 3)])}
            b.do("user", "access", p, *(f"{x}={l}" for x, l in some.items()))
            for x, l in some.items():
                asked[x][""] = {**asked[x][""], p: l}
        for d in ruled:
            if r.random() < 0.3:
                b.do("folder", "same", f, d)
                asked[f].pop(d, None)
            elif r.random() < 0.7:
                asked[f][d] = {p: r.choice(levels) for p in who}
                b.do("folder", "access", f, d, *(f"{p}={l}" for p, l in asked[f][d].items()))
        shares = {x["name"]: x["access"] for x in b.ask("/api/state")[1]["conf"]["shares"]}
        smb = {p: really(p, f) for p in who}
        first = dict(said)
        for place in places:
            path = "/".join(urllib.parse.quote(x) for x in [f, *filter(None, place.split("/"))])
            q = urllib.request.Request(b.base + "/api/files", data=f"do=list&path={path}".encode(), headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
            head = json.loads(urllib.request.urlopen(q, timeout=60).read().splitlines()[0])
            for p in who:
                want = should(f, place, p)
                got = {"smbclient": smb[p][place], "file list": head["rights"]["access"][p]} | ({} if place else {"table": shares[f][p]})
                if set(got.values()) != {want}:
                    # Is it still so? What the file server says tells an account that it did not find from one that the rules shut out
                    log = n.sh(r"dmesg | grep 'treecon\|not found\|Reload\|feather-ctl\|settings:' | tail -14; date; cat /proc/uptime; grep -A5 -F '[" + f + "]' /etc/ksmbd/ksmbd.conf")
                    now = [really(p, f)[place], time.sleep(5), really(p, f)[place]]
                    raise Failed(f"seed {seed}, state {states}, {p} in {f}/{place}: should be {want}, but {got}. smbclient: {first[p]!r}. Afterwards {now[0]}, 5 s later {now[2]}. "
                                 f"The others: {({x: y[place] for x, y in smb.items()})}. Log: {log}")
                compared += 1
            # The owner may always look on the page, but changes only what the rules allow
            check(head["can"] == max("read", should(f, place, "robin")), f"seed {seed}, state {states}, {f}/{place}: the page lets the owner {head['can']}")
    # A clock that is wrong by years: nobody is thrown out, and the page and the file server go on
    b.do("share", "access", folders[0], "robin=write")
    b.do("share", "bin", folders[0], "on")
    asked[folders[0]][""] = dict.fromkeys(who, "none") | {"robin": "write"}
    where = "/srv/data/" + folders[0]

    def files(what, path="/api/files", **head):
        q = urllib.request.Request(b.base + path, data=what, headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token, **{k.replace("_", "-"): v for k, v in head.items()}})
        return [json.loads(x) for x in urllib.request.urlopen(q, timeout=60).read().decode().splitlines()]

    for day in ("2000-01-01", "2039-06-01"):
        n.sh(f"date -u -s '{day} 12:00:00'")
        said = [b.ask("/api/" + x)[0] for x in ("state", "live")] + [Browser(n).ask("/api/login", [("name", "robin"), ("password", PW)])[0]]
        b.do("user", "passwd", "anna", secret=PW)
        out = n.smb("ls", user=f"robin%{PW}", share=next(f for f in folders if asked[f][""]["robin"] != "none"))
        check(said == [200] * 3 and n.code == 0, f"on {day}: page {said}, {out}")
        # Whatever asks for the time while files change their places
        n.sh(f"cd '{where}' && echo old > doc && echo x > gone && chown feather-files:feather-files doc gone")
        there = urllib.parse.quote(folders[0])
        date = 1700000000 if day < "2038" else 2190000000  # of the file on the PC: it is kept
        said = [files(b"new", "/api/put", X_Feather_File=f"path={there}/doc&how=replace&time={date}")[-1], files(f"do=del&path={there}&name=gone&how=bin".encode())[-1]]
        rows = files(b"do=bin")
        said += [rows[-1], files(f"do=back&thing={there}/gone".encode())[-1]]
        time.sleep(0.1)
        seen = next(x["now"] for x in files(b"do=bin") if isinstance(x, dict) and "now" in x)
        said.append(files(f"do=gone&seen={seen}&thing={there}/doc".encode())[-1])
        names = [x[1] for x in rows if isinstance(x, list)]
        left = n.sh(f"cd '{where}' && cat doc; echo; date -r doc +%s; for f in gone 'Recycle bin/doc' 'Recycle bin/gone'; do [ -e \"$f\" ] && echo $f; done; find . -name '.feather-*'").split("\n")
        check(all(x["ok"] for x in said) and f"{folders[0]}/doc" in names and f"{folders[0]}/gone" in names and left == ["new", str(date), "gone"],
              f"on {day}: replace, delete, list, put back, delete for good: {said} {left} {names}")
    # The tidying knows also in 2039 what has been in the bin for 30 days
    for name, days in ("early", 0), ("late", 40):
        n.sh(f"date -u -s @{2190542400 + days * 86400}; cd '{where}' && echo x > {name} && chown feather-files:feather-files {name}")
        check(files(f"do=del&path={there}&name={name}&how=bin".encode())[-1]["ok"], f"{name}: not deleted")
    tidy_after(n, (2190542400 - time.time()) / 86400 + 40)
    left = n.sh(f"ls '{where}/Recycle bin'").split()
    check("late" in left and "early" not in left, f"tidying in 2039: {left}")
    n.sh(f"date -u -s @{int(time.time())}")
    note("Random rules, compared on the page and with smbclient", f"{states} states, {compared} times person and place, no difference (seed {seed})")
    for f in folders:
        b.do("share", "remove", f)
    for p in who[1:]:
        b.do("user", "remove", p)
    n.sh("rm -f /etc/feather/admin /etc/feather/setup-done; sv restart web; ksmbd.adduser --delete robin; " + ctl + "people apply; cd /srv/data && rm -rf " + " ".join(f"'{f}'" for f in folders), seconds=200)


@test("A PC stands still for a while, or loses the network: its copies go on. Nobody else waits long for it")
def standing_still(s):
    import smb_raw
    from impacket import smb3
    n = s.mirror()
    ctl = "/usr/lib/feather/feather-ctl "
    pw = {p: f"{PW}-{p}" for p in ("anna", "marc")}
    for p in pw:
        n.sh(f"echo {pw[p]} | {ctl} user add {p}")
    n.sh(ctl + "share add Family anna=write marc=write", seconds=120)
    big = random.Random(11).randbytes(64 << 20)
    want = hashlib.sha256(big).hexdigest()
    n.ssh("cat > /srv/data/Family/big.bin; chown feather-files:feather-files /srv/data/Family/*", data=big, seconds=300, check=True)
    n.sh("dmesg -c > /dev/null")

    class Copy:
        """smbclient, as fast as it goes. The long time limit is for smbclient: this is about the patience of the NAS"""
        def __init__(self, put=None):
            self.put, self.done, self.log = put, 0, tempfile.TemporaryFile()
            # Into a file and not through a pipe: if smbclient is stopped while it writes into a full pipe, some of it is lost, and it does not notice
            self.to = os.path.join(n.work, "got.bin")
            if not put and os.path.exists(self.to):  # of the copy before
                os.unlink(self.to)
            self.p = subprocess.Popen(["smbclient", "//127.0.0.1/Family", "-p", str(n.ports[445]), "-U", f"anna%{PW}-anna", "-m", "SMB3", "-t", "300", "-c",
                                       f"put - {put}" if put else f"get big.bin {self.to}"], stdin=subprocess.PIPE, stdout=self.log, stderr=self.log)
            self.thread = threading.Thread(target=self.flow, daemon=True)
            self.thread.start()

        def flow(self):
            try:
                while not self.put and self.p.poll() is None:
                    time.sleep(0.05)
                    self.done = os.path.exists(self.to) and os.path.getsize(self.to)
                while self.put and self.done < len(big):
                    x = big[self.done:self.done + (256 << 10)]
                    self.p.stdin.write(x)
                    self.p.stdin.flush()
                    self.done += len(x)
                self.p.stdin.close()
            except (BrokenPipeError, ValueError):
                pass

        def result(self):
            """"" or what is wrong"""
            self.thread.join(240 * emu.SLOW)
            try:
                code = self.p.wait(60 * emu.SLOW)
            except subprocess.TimeoutExpired:
                self.p.kill()
                code = "hangs"
            self.log.seek(0)
            right = code == 0 and (n.sh(f"sha256sum < '/srv/data/Family/{self.put}'", seconds=120).split()[0] if self.put else sha(self.to)) == want
            return "" if right else f"{'to' if self.put else 'from'} the NAS: over after {self.done >> 20} of {len(big) >> 20} MB, {self.log.read().decode(errors='replace').strip()[-200:]}"

    def both(what, stop, go, seconds):
        copies = [Copy(), Copy("back.bin")]
        check(n.wait(lambda: all(c.done > 12 << 20 for c in copies), 120, 0.05), f"the copies do not begin: {[c.done for c in copies]}")
        stop(copies)
        time.sleep(seconds)
        go(copies)
        wrong = [x for x in (c.result() for c in copies) if x]
        n.sh("rm -f /srv/data/Family/back.bin")
        print(f"{what}, {seconds} s: {wrong or 'both copies go on'}", flush=True)
        return [f"{what}, {seconds} s: {x}" for x in wrong]
    signal_all = lambda which: lambda copies: [c.p.send_signal(which) for c in copies]
    wrong = []
    for seconds in STILL:
        wrong += both("The PC stands still", signal_all(signal.SIGSTOP), signal_all(signal.SIGCONT), seconds)
    for seconds in CUT:
        wrong += both("Nothing gets through the network", lambda _: n.link("user", False), lambda _: n.link("user", True), seconds)
    log = n.sh("dmesg | grep -i 'ksmbd' || true")
    check(not wrong, f"{wrong}; {log[-1500:]}")
    note("A PC or a network that stands still", f"{STILL} and {CUT} s, copies in both directions go on")

    class Stuck(smb_raw.Client):
        """Asks for so many times 64 KB and takes nothing of it. locks: has a range of the file for itself"""
        def __init__(self, oplock=0, asks=220, locks=False):
            super().__init__(n.ports[445], "marc", pw["marc"], "Family")
            name = "big.bin".encode("utf-16le")
            self.c._NetBIOSSession._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 << 10)
            for _ in range(asks // 9 + 5):  # for the credits
                self.send(smb_raw.s3.SMB2_ECHO, struct.pack("<HH", 4, 0))
                self.answer()
            self.send(smb_raw.s3.SMB2_CREATE, struct.pack("<HBBIQQIIIIIHHII", 57, 0, oplock, 2, 0, 0, 0x120089, 0, 7, 1, 0, 120, len(name), 0, 0) + name)
            status, answer = self.answer()
            check(status == 0 and answer["Data"][2] == oplock, f"open: {status:#x}, it has the oplock {answer['Data'][2]}")
            if locks:
                self.lock(answer["Data"][64:80], smb_raw.EXCLUSIVE | smb_raw.NOW)
                check(self.answer()[0] == 0, "no lock")
            for i in range(asks):
                self.send(smb_raw.s3.SMB2_READ, struct.pack("<HBBIQ16sIIIIHHB", 49, 0, 0, 64 << 10, i << 16, answer["Data"][64:80], 0, 0, 0, 0, 0, 0, 0))
            queues, end = [[]], time.monotonic() + 30 * emu.SLOW
            while not (max(queues[-1], default=0) > 0 and queues[-2:-1] == queues[-1:]):  # what is still to be sent does not get less
                check(time.monotonic() < end, f"nothing is stuck, so this proves nothing: {queues}")
                queues.append([int(x.split()[2]) for x in n.sh("sleep 0.7; netstat -tn | grep ':445 ' || true").splitlines()])

    def login(user, before=0):
        """Signs in. before: the number of a session that this one takes the place of, as a PC does whose connection was lost"""
        first = smb3.SMB2SessionSetup

        def setup():
            x = first()
            x["PreviousSessionId"] = before
            return x
        c = smb3.SMB3("127.0.0.1", "127.0.0.1", sess_port=n.ports[445], timeout=100, preferredDialect=smb_raw.s3.SMB2_DIALECT_302)
        smb3.SMB2SessionSetup = setup
        try:
            c.login(user, pw[user])
        finally:
            smb3.SMB2SessionSetup = first
        return c

    def waits(what, limit, act, more=(), **how):
        """How long this takes while somebody is stuck"""
        stuck = Stuck(**how)
        t = time.monotonic()
        act(stuck)
        took = time.monotonic() - t
        print(f"{what}: {took:.1f} s", flush=True)
        slow.extend([f"{what}: {took:.1f} s"] if took > limit * emu.SLOW else [])
        note(f"While somebody stands still: {what}", f"{took:.1f} s, emulator")
        for x in (stuck, *more):
            x.c.close_session()
        left = lambda: n.sh("netstat -tn | grep ':445 ' | grep ESTABLISHED || true")
        check(n.wait(lambda: not left(), 60, 1), f"{what}: connections that nobody needs any more are still there: {left()}")
    slow = []

    def write(_):
        out = n.smb("put /etc/hostname big.bin", user=f"anna%{PW}-anna", share="Family")
        check(n.code == 0, f"the other one cannot write: {out}")

    def again(stuck):
        back = []
        t = threading.Thread(target=lambda: back.append(login("marc", stuck.c._Session["SessionID"])), daemon=True)
        t.start()
        time.sleep(0.5)
        login("anna").close_session()  # everybody has to wait for the one before
        t.join(100)
        check(back, "the PC that comes back cannot sign in")
        back[0].close_session()

    def restart(_):
        n.sh("sv -w 45 restart ksmbd; i=0; until /usr/lib/feather/sharing; do i=$((i + 1)); [ $i -lt 60 ] || exit 1; sleep 0.5; done", seconds=150)
    waits("somebody else changes a file that they have open", 12, write, oplock=smb_raw.s3.SMB2_OPLOCK_LEVEL_BATCH)
    n.ssh("cat > /srv/data/Family/big.bin", data=big, seconds=300, check=True)
    waits("somebody else changes a file that they only keep in mind", 12, write, oplock=smb_raw.s3.SMB2_OPLOCK_LEVEL_II)
    n.ssh("cat > /srv/data/Family/big.bin", data=big, seconds=300, check=True)
    for _ in range(3):  # it depends on what the old connection is just doing
        waits("they come back with a new connection, and somebody else signs in", 12, again)
    def lock(_):
        c = smb_raw.Client(n.ports[445], "anna", pw["anna"], "Family")
        c.lock(c.open("big.bin", 0x120089, 1), smb_raw.EXCLUSIVE)
        status = smb_raw.PENDING
        while status == smb_raw.PENDING:
            status = c.answer(100)[0]
        check(status == 0, f"lock: {status:#x}")
        c.c.close_session()
    waits("somebody else wants the range that they have locked", 12, lock, locks=True)
    waits("the file server starts again", 40, restart)
    # Several at once: together they must not take all workers of the file server
    many = [Stuck(asks=440) for _ in range(5)]
    waits("somebody else signs in, and five more stand still", 12, lambda _: login("anna").close_session(), more=many)
    def password(_):
        """Their connections end at once, and nobody else's. If that does not work, the file server starts again, for everybody. The time
        alone does not show which of the two it was"""
        server = n.sh("pidof ksmbd.mountd")
        said = n.sh(f"echo {PW}-new | {ctl} user passwd marc 2>&1", seconds=120)
        check(n.sh("pidof ksmbd.mountd") == server, f"the file server was started again for everybody: {said}")
    # Six connections with a long queue that nobody will ever take
    waits("they get a new password", 30, password, more=[Stuck(asks=440) for _ in range(5)])
    # Whoever never comes back is given up some time. Their place, and what is still to be sent, are needed again
    pw["marc"] = PW + "-new"
    stuck, t = Stuck(), time.monotonic()
    there = lambda: n.ssh("netstat -tn | grep ':445 ' | grep -c ESTABLISHED") != "0"
    time.sleep(18)
    check(there(), "given up after 18 s")
    check(n.wait(lambda: not there(), 60, 1), "somebody who takes nothing for 100 s is still connected")
    note("Somebody who takes nothing is given up", f"after {time.monotonic() - t:.0f} s, emulator")
    stuck.c.close_session()
    check(not slow, f"{slow}")
    n.sh(f"{ctl} share remove Family; rm -rf /srv/data/Family; {ctl} user remove anna; {ctl} user remove marc", seconds=120)


@test("Somebody who stands still while they write never writes over what others do with the file afterwards")
def whose_file(s):
    import smb_raw
    n = s.mirror()
    ctl = "/usr/lib/feather/feather-ctl "
    for p in ("anna", "marc"):
        n.sh(f"echo {PW}-{p} | {ctl} user add {p}")
    n.sh(ctl + "share add Family anna=write marc=write; sync", seconds=120)
    s3, block = smb_raw.s3, 64 << 10

    class Writer(smb_raw.Client):
        def __init__(self, user):
            super().__init__(n.ports[445], user, f"{PW}-{user}", "Family")

        def begin(self, name, keeps="", access=0x12019f, seconds=100, key=None, share=7, want=0):
            """keeps: asks for a batch oplock, or for a lease for reading, writing and keeping it open. key: the same one = the same lease.
            share: what others may do meanwhile. want: the answer that is right"""
            name, more, at = name.encode("utf-16le"), b"", 0
            if keeps == "lease":
                name += bytes(-len(name) % 8)
                more = struct.pack("<IHHHHI4s4x16sIIQ", 0, 16, 4, 0, 24, 32, b"RqLs", key or os.urandom(16), 7, 0, 0)
                at = 120 + len(name)
            level = {"": 0, "oplock": 9, "lease": 0xff}[keeps]
            long = len(name.decode("utf-16le").rstrip("\0").encode("utf-16le"))
            self.send(s3.SMB2_CREATE, struct.pack("<HBBIQQIIIIIHHII", 57, 0, level, 2, 0, 0, access, 0x80, share, 3, 0, 120, long, at, len(more)) + name + more)
            status, a = self.answer(seconds)
            while status == smb_raw.PENDING or a["Command"] != s3.SMB2_CREATE:  # the other ones answer something from before
                status, a = self.answer(seconds)
            check(status == want, f"open: {status:#x}, and not {want:#x}")
            if want:
                return
            self.file, self.rest, self.asked, self.has = a["Data"][64:80], b"", None, a["Data"][2]
            at = a["Data"].find(b"RqLs", 88)
            self.lease = struct.unpack("<I", a["Data"][at + 24:at + 28])[0] if at > 0 else 0  # 1 read, 2 keep it open, 4 write

        def write(self, i, letter, only=None):
            """Block i. only: just so many bytes of the request, finish() sends the others"""
            p = s3.SMB2Packet()
            p["Command"], p["CreditCharge"], p["CreditRequestResponse"], p["Flags"] = s3.SMB2_WRITE, 1, 10, s3.SMB2_FLAGS_SIGNED
            p["MessageID"], p["SessionID"], p["TreeID"] = self.c._Connection["SequenceWindow"], self.c._Session["SessionID"], self.tree
            self.c._Connection["SequenceWindow"] += 1
            p["Data"] = struct.pack("<HHIQ16sIIHHI", 49, 112, block, i * block, self.file, 0, 0, 0, 0, 0) + letter * block
            self.c.signSMB(p)
            data = p.getData()
            data = struct.pack(">I", len(data)) + data
            self.sock = self.c._NetBIOSSession._sock
            self.sock.sendall(data[:only])
            self.rest = data[only:] if only else b""
            return None if only else self.done()

        def done(self):
            status, a = self.answer(30)
            while a["MessageID"] == 0xffffffffffffffff or status == smb_raw.PENDING:  # it is asked to give the file back, and does not hear it
                self.asked = a["Data"] if a["Command"] == s3.SMB2_OPLOCK_BREAK else self.asked
                status, a = self.answer(30)
            return status

        def gives_back(self):
            """The answer to that question"""
            if self.asked[:2] == b"\x2c\0":  # a lease: its key, and what may be kept
                self.send(s3.SMB2_OPLOCK_BREAK, struct.pack("<HHI16sIQ", 36, 0, 0, self.asked[8:24], struct.unpack("<I", self.asked[28:32])[0], 0))
            else:
                self.send(s3.SMB2_OPLOCK_BREAK, struct.pack("<HBBI16s", 24, 1, 0, 0, self.file))

        def finish(self):
            self.sock.sendall(self.rest)
            return self.done()

        def closes(self):
            """Gives the file back, and has the answer. close_session() only ends the connection, and the server closes the file a moment later"""
            self.send(s3.SMB2_CLOSE, struct.pack("<HHI16s", 24, 0, 0, self.file))
            status = self.done()
            check(status == 0, f"close: {status:#x}")

    def two(keeps, half):
        """A has the file for itself and stands still. B wants it"""
        name = f"{keeps}-{half}.bin"
        a, b = Writer("marc"), Writer("anna")
        a.begin(name, keeps)
        check(a.has == {"oplock": 9, "lease": 0xff}[keeps], f"A does not have the file for itself: {a.has}")
        for i in range(4):
            check(a.write(i, b"A") == 0, "A cannot write")
        if half:
            a.write(4, b"A", 20000)
        t = time.monotonic()
        b.begin(name)
        took = time.monotonic() - t
        for i in range(8):
            check(b.write(i, b"B") == 0, "B cannot write")
        b.send(s3.SMB2_FLUSH, struct.pack("<HHI16s", 24, 0, 0, b.file))
        check(b.answer()[0] == 0, "flush")
        wrote = []
        try:
            wrote.append(a.finish() if half else a.write(4, b"A"))
            wrote += [a.write(i, b"A") for i in (5, 6)]
        except Exception as e:  # noqa: impacket has many, and each means that the connection is over
            wrote.append(type(e).__name__)
        b.c.close_session()
        has = n.sh(f"for i in 0 1 2 3 4 5 6 7; do dd if='/srv/data/Family/{name}' bs=64k skip=$i count=1 2> /dev/null | head -c 1; done")
        return f"{keeps}, {'in the middle of a request' if half else 'between two'}: B waits {took:.0f} s, the file has {has}, A hears {wrote}", took, has, wrote
    cases = [(k, h) for k in ("oplock", "lease") for h in (True, False)]
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda c: two(*c), cases))
    for (_, half), (said, took, has, wrote) in zip(cases, got):
        note("Two write one file, and A stands still", said)
        check(has == "B" * 8 and not isinstance(wrote[0], int), f"both were told that all is well, or the file is mixed: {[x[0] for x in got]}")
        check(took < (12 if half else 50) * emu.SLOW, f"B waits too long: {said}")

    # And whoever is at work keeps the connection, however long that takes
    def much_to_write():
        """A writes back what it has kept, for 55 s, and answers after that. B only wants to read"""
        a, b, n_ = Writer("marc"), Writer("anna"), 138
        a.begin("much.bin", "lease")
        for i in range(4):
            check(a.write(i, b"A") == 0, "A cannot write")
        with ThreadPoolExecutor(1) as aside:
            t = time.monotonic()
            opens = aside.submit(b.begin, "much.bin", access=0x120089)
            for i in range(4, n_):
                check(a.write(i, b"A") == 0, f"A cannot write block {i}")
                time.sleep(max(0, t + i * 0.4 - time.monotonic()))
            check(a.asked and not opens.done(), "B has the file already, or A was not asked")
            a.gives_back()
            opens.result()
            took = time.monotonic() - t
        a.c.close_session()
        b.c.close_session()
        size = int(n.sh("stat -c %s /srv/data/Family/much.bin"))
        check(size == n_ * block and took > 50, f"{size} of {n_ * block} bytes, after {took:.0f} s")
        note("Two and one file, and A is at work", f"A writes for {took:.0f} s before it answers, all of it arrives, B may read then")

    def much_to_read():
        """A gets 27 MB of one file, slowly, and has another one for itself. B wants that one"""
        a, b, asks = Writer("marc"), Writer("anna"), 440
        a.c._NetBIOSSession._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 << 10)
        for _ in range(asks // 9 + 5):  # for the credits
            a.send(s3.SMB2_ECHO, struct.pack("<HH", 4, 0))
            a.answer()
        a.begin("large.bin", access=0x120089)
        large = a.file
        a.begin("second.bin", "oplock")
        for i in range(asks):
            a.send(s3.SMB2_READ, struct.pack("<HBBIQ16sIIIIHHB", 49, 0, 0, block, i * block, large, 0, 0, 0, 0, 0, 0, 0))
        with ThreadPoolExecutor(1) as aside:
            t = time.monotonic()
            opens, got = aside.submit(b.begin, "second.bin"), 0
            while got < asks:
                status, x = a.answer(30)
                if x["Command"] == s3.SMB2_OPLOCK_BREAK:
                    a.asked = x["Data"]
                    a.gives_back()
                elif x["Command"] == s3.SMB2_READ:
                    check(status == 0 and len(x["Data"]) == 16 + block, f"answer {got}: {status:#x}")
                    got += 1
                time.sleep(max(0, t + got * 0.14 - time.monotonic()))
            took = time.monotonic() - t
            opens.result()
        a.c.close_session()
        b.c.close_session()
        note("Two and one file, and A is at work", f"A reads another one for {took:.0f} s, and gets all of it")

    def two_wait():
        """A stands still. B and C both want the file for themselves. One after the other"""
        a, others = Writer("marc"), [Writer("anna"), Writer("anna")]
        a.begin("three.bin", "oplock")
        times = []

        def one(w):
            w.begin("three.bin", "oplock")
            began, alone = time.monotonic(), w.has == 9
            check(w.write(0, b"B") == 0, "cannot write")
            time.sleep(3)
            w.c.close_session()
            times.append((began, time.monotonic(), alone))
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(one, others))
        times.sort()
        check(times[0][2] and (times[1][0] >= times[0][1] - 0.5), f"both have the file for themselves at the same time: {times}")
        note("Two who wait for one file", f"the second one gets it {times[1][0] - times[0][0]:.0f} s after the first")

    def somebody_looks(keeps, lookers):
        """A has the file for itself. Others only look at its attributes and stay. B may still not get it before A was asked"""
        name, a, b = f"looks-{keeps}.bin", Writer("marc"), Writer("anna")
        a.begin(name, keeps)
        check(a.write(0, b"A") == 0, "A cannot write")
        others = [Writer("anna") for _ in range(lookers)]
        for x in others:
            x.begin(name, access=0x100080)
        with ThreadPoolExecutor(1) as aside:
            opens, i = aside.submit(b.begin, name, keeps), 1
            end = time.monotonic() + 10 * emu.SLOW
            while not a.asked and time.monotonic() < end:
                check(a.write(i, b"A") == 0, "A cannot write")
                i += 1
                time.sleep(0.2)
            check(a.asked and not opens.done(), f"{keeps}, and {lookers} only look: B has the file, and A was not asked")
            a.gives_back()
            opens.result()
        a.c.close_session()  # else B asks for the rest that A has kept
        check(b.write(0, b"B") == 0, "B cannot write")
        for x in (b, *others):
            x.c.close_session()
        note("Two and one file, and others look", f"{keeps}, {lookers} of them: A is asked before B gets it")

    def open_twice():
        """A has the file open three times with one lease, as Windows does it. A is asked once for all of them, and a fourth open does not bring the right back"""
        a, b, key = Writer("marc"), Writer("anna"), os.urandom(16)
        for i in range(3):
            a.begin("twice.bin", "lease", key=key)
            check(a.lease == 7, f"open {i} of A: {a.lease}")
        with ThreadPoolExecutor(1) as aside:
            t = time.monotonic()
            opens = aside.submit(b.begin, "twice.bin")
            end = t + 10 * emu.SLOW
            while not a.asked and time.monotonic() < end:
                check(a.write(0, b"A") == 0, "A cannot write")
                time.sleep(0.2)
            check(a.asked, "A was not asked")
            a.gives_back()
            a.asked = None
            end = time.monotonic() + 5 * emu.SLOW
            while time.monotonic() < end and not (opens.done() and time.monotonic() > end - 2):
                check(a.write(0, b"A") == 0, "A cannot write")
                time.sleep(0.2)
            check(not a.asked, f"A is asked again for what it has given back: {a.asked}")
            check(opens.done(), "B still waits, but A has given it back")
            opens.result()
        a.begin("twice.bin", "lease", key=key)
        check(not a.lease & 4, f"A may keep writes back again, and B has the file open: {a.lease}")
        for x in (a, b):
            x.c.close_session()
        note("One PC has a file open three times", "asked once for all of them")

    def looked_first():
        """B has the file for itself. A only looks at it, and wants to write later, with the same lease"""
        a, b, key = Writer("marc"), Writer("anna"), os.urandom(16)
        b.begin("first.bin", "lease")
        check(b.lease == 7 and b.write(0, b"B") == 0, f"B does not have the file for itself: {b.lease}")
        a.begin("first.bin", "lease", access=0x100080, key=key)
        check(a.lease == 0 and not b.asked, f"A only looks, and gets {a.lease}")
        with ThreadPoolExecutor(1) as aside:
            opens, i = aside.submit(a.begin, "first.bin", "lease", key=key), 1
            end = time.monotonic() + 10 * emu.SLOW
            while not b.asked and time.monotonic() < end:
                check(b.write(i, b"B") == 0, "B cannot write")
                i += 1
                time.sleep(0.2)
            check(b.asked and not opens.done(), "A has the file, and B was not asked")
            b.gives_back()
            opens.result()
        check(not a.lease & 4, f"both may keep writes back: {a.lease}")
        for x in (a, b):
            x.c.close_session()
        note("One PC has looked at a file first", "the other one is asked")

    def both_work():
        """B works with a file and keeps nothing in memory. A opens it as well: nobody would tell B what A keeps back, so A may only read ahead"""
        a, b = Writer("marc"), Writer("anna")
        b.begin("both.bin")
        check(b.write(0, b"B") == 0, "B cannot write")
        a.begin("both.bin", "lease")
        check(a.lease & 1 and not a.lease & 4, f"B has the file open, and A gets {a.lease}")
        check(a.write(0, b"A") == 0, "A cannot write")
        b.write(1, b"B", 1 << 20)  # everything is sent, but it does not wait for the answer: first A is told that what it has read is old
        a.asked = a.answer(30)[1]["Data"]
        check(a.asked[:2] == b"\x2c\0", f"A hears something else: {a.asked}")
        a.gives_back()
        check(b.finish() == 0, "B cannot write")
        b.begin("mine.bin", share=1)  # others may read
        a.begin("mine.bin", "lease", want=0xc0000043)
        a.begin("mine.bin", "lease", access=0x120089, share=7)
        for x in (a, b):
            x.c.close_session()
        note("Two PCs work with one file", "none of them keeps writes back, and a file that others may only read stays so")

    def shares_less():
        """B has a file open that others may only read. A has it open as well, with a lease, and opens it once more with the same one to write"""
        a, b, key = Writer("marc"), Writer("anna"), os.urandom(16)
        b.begin("less.bin", share=1)
        a.begin("less.bin", "lease", access=0x120089, key=key)
        check(a.lease & 1, f"A has no lease, this proves nothing: {a.lease}")
        a.begin("less.bin", "lease", key=key, want=0xc0000043)
        a.begin("less.bin", "lease", access=0x120089, key=key)  # what fits still works
        b.closes()
        a.begin("less.bin", "lease", key=key)
        check(a.write(0, b"A") == 0, "A cannot write, and it is alone")
        b.c.close_session()
        a.c.close_session()
        note("A file that others may only read", "stays so, also for somebody who has a lease for it")

    def both_want():
        """A has the file for itself. B and C both wait for it, and neither of them lets the other one write. A closes it: one of them gets it"""
        a, others = Writer("marc"), [Writer("anna"), Writer("anna")]
        a.begin("want.bin", "oplock")
        got = []

        def one(w):
            try:
                w.begin("want.bin", share=1)
                got.append("file")
            except Failed as e:
                got.append(str(e))
        with ThreadPoolExecutor(2) as pool:
            waits = []
            for w in others:
                waits.append(pool.submit(one, w))
                time.sleep(2 * emu.SLOW)
            check(not got, f"nobody has waited, this proves nothing: {got}")
            a.c.close_session()
            [w.result() for w in waits]
        check(sorted("file" if x == "file" else x[:16] for x in got) == ["file", "open: 0xc0000043"], f"B and C: {got}")
        for w in others:
            w.c.close_session()

    with ThreadPoolExecutor(2) as pool:
        for x in [pool.submit(somebody_looks, *c) for c in (("oplock", 1), ("lease", 2))] + [pool.submit(f) for f in (open_twice, looked_first, both_work, shares_less, both_want)]:
            x.result()

    n.sh("dd if=/dev/zero of=/srv/data/Family/large.bin bs=1M count=28 2> /dev/null; chown feather-files:feather-files /srv/data/Family/large.bin")
    with ThreadPoolExecutor(3) as pool:
        for x in [pool.submit(f) for f in (much_to_write, much_to_read, two_wait)]:
            x.result()

    # All eight places of one address are taken by such PCs. A new connection takes one of them, and the others go on
    check(n.wait(lambda: n.ssh("netstat -tn | grep ':445 ' | grep -c ESTABLISHED") == "0", 60, 1), "connections are left")
    still = []
    for i in range(8):
        still.append(Writer("marc"))
        still[-1].begin(f"{i}.bin")
        still[-1].write(0, b"A", 20000)
    time.sleep(8)
    c = Writer("anna")
    c.c.close_session()
    went_on = []
    for w in still:
        try:
            went_on.append(w.finish() == 0)
        except Exception:  # noqa: as above
            went_on.append(False)
    check(went_on == [False] + [True] * 7, f"only the one that stood still for the longest time has to go: {went_on}")
    for w in still:
        w.c.close_session()
    n.sh(f"{ctl} share remove Family; rm -rf /srv/data/Family; {ctl} user remove anna; {ctl} user remove marc", seconds=120)


@test("Many small files")
def small_files(s):
    n = s.mirror()
    d = os.path.join(n.work, "many")
    os.makedirs(d, exist_ok=True)
    for i in range(300):
        rnd_file(f"{d}/f{i:03}.txt", 100 + i * 37, i)
    out = n.smb("prompt off; recurse on; mkdir many; lcd many; cd many; mput *", seconds=600)
    check(n.code == 0, out)
    mine = hashlib.sha256("".join(sha(f"{d}/f{i:03}.txt") for i in range(300)).encode()).hexdigest()
    theirs = n.sh("cd /srv/data/Files/many && for f in f*; do sha256sum < $f | cut -c1-64; done | tr -d '\\n' | sha256sum").split()[0]
    check(mine == theirs, "content differs")


@test("Speed switches of the kernel: every copy is right with each one and with all of them")
def speed_switches(s):
    n = s.mirror()
    p = "/sys/module/ksmbd/parameters/"
    wish = {"direct_write_signed": "Y", "read_pages": "Y", "write_dontcache": "Y", "verify_early": "Y", "recv_batch": "65536", "send_window": "64", "send_rate": "40"}
    there = [k for k in wish if n.ssh(f"[ -e {p}{k} ] && echo yes") == "yes"]
    note("Speed switches in this kernel", ", ".join(there) or "none")
    off = {k: "N" if wish[k] == "Y" else "0" for k in there}
    # What the real NAS has shown to be right and faster is on, see /etc/sv/ksmbd/run
    start = {k: "Y" if k in ("direct_write_signed", "read_pages") else off[k] for k in there}
    for k in there:
        check(n.sh(f"cat {p}{k}") == start[k], f"{k} after a start: {n.sh(f'cat {p}{k}')}")
    src, back = os.path.join(n.work, "src.bin"), os.path.join(n.work, "back.bin")
    # Not a multiple of anything: the last piece of a file takes other ways than the rest
    want = rnd_file(src, (20 << 20) + 777, 11)
    try:
        for on in [[k] for k in there] + [there]:
            for k in there:
                n.sh(f"echo {wish[k] if k in on else off[k]} > {p}{k}")
            for prot in ("sign", "off"):
                what = f"{' and '.join(on)}, {prot}"
                if os.path.exists(back):
                    os.remove(back)
                out = n.smb("put src.bin fast.bin; get fast.bin back.bin", protection=prot)
                check(n.code == 0, f"{what}: {out}")
                # smbclient says nothing if a download ends too early
                check(sha(back) == want, f"{what}: the download differs, {os.path.getsize(back)} bytes")
                n.sh("echo 3 > /proc/sys/vm/drop_caches")
                check(n.sh("sha256sum /srv/data/Files/fast.bin").startswith(want), f"{what}: content on the disk differs")
    finally:
        for k in there:
            n.ssh(f"echo {start[k]} > {p}{k}")
    check(n.sh("dmesg | grep -ciE 'bad smb2 signature|wrong signature' || true") == "0", "signatures that do not fit, see dmesg")


def raw_smb(n, what):
    r = subprocess.run([sys.executable, os.path.join(HERE, "smb_raw.py"), str(n.ports[445]), f"nas%{PW}", "Files", what],
                       capture_output=True, text=True, timeout=120 * emu.SLOW)
    check(r.returncode == 0, f"smb_raw.py {what}: {r.stderr[-600:]}")
    return json.loads(r.stdout)


@test("Signatures: on all transfers, until the owner says that only who asks for them gets them")
def signing_choice(s):
    n = s.mirror()
    b = owner(n)
    denied = 0xc0000022
    said = lambda: n.sh("sed -n 's/^\\tserver signing = //p' /etc/ksmbd/ksmbd.conf")
    shares = n.sh("grep -A9 '^\\[Files\\]' /etc/ksmbd/ksmbd.conf")
    src, back = os.path.join(n.work, "src.bin"), os.path.join(n.work, "back.bin")
    want = rnd_file(src, (6 << 20) + 5, 12)

    def choose(which):
        code, j = b.ask("/api/do", [("a", "signing"), ("a", which)])
        check(code == 200 and j.get("ok"), f"signing {which}: {code} {j}")
        check(n.wait(lambda: b.ask("/api/state")[1]["conf"].get("signing") == which, 20), "the page does not know it")

    def copies(what):
        for prot in ("sign", "off"):
            if os.path.exists(back):
                os.remove(back)
            out = n.smb("put src.bin signing.bin; get signing.bin back.bin", protection=prot)
            check(n.code == 0 and sha(back) == want, f"{what}, a client that says {prot}: {out}")

    check(said() == "mandatory" and b.ask("/api/state")[1]["conf"].get("signing") == "always", "signatures are not the standard")
    check(raw_smb(n, "signing")["unsigned"] == denied, "a request without a signature must be refused")
    try:
        choose("asked")
        check(said() == "auto", f"in ksmbd.conf: {said()}")
        r = raw_smb(n, "signing")
        check(denied not in r.values(), f"a client that does not ask for signatures still needs them: {r}")
        copies("asked")
        # The next start writes the image's part of the file anew
        n.sh("/usr/lib/feather/name config")
        check(said() == "auto" and n.sh("grep -A9 '^\\[Files\\]' /etc/ksmbd/ksmbd.conf") == shares, "the choice or the folders are gone after a start")
        # Anything that is not exactly the word means signatures
        n.sh("echo maybe > /etc/feather/signing; /usr/lib/feather/name config")
        check(said() == "mandatory", f"with a damaged setting: {said()}")
    finally:
        choose("always")
    check(said() == "mandatory", f"in ksmbd.conf: {said()}")
    check(raw_smb(n, "signing")["unsigned"] == denied, "signatures are back on, and a request without one was accepted")
    copies("always")


@test("Ports from outside: local network and foreign addresses")
def ports(s):
    n = s.mirror()
    near = n.near
    check(near.who_has("10.0.2.15", "10.0.2.77"), "the NAS does not answer ARP")
    want = [80, 445] if n.sh("[ -x /usr/bin/featherd ] && echo yes || true") else [445]
    want = sorted(want + [22, 3702])
    got = near.scan("10.0.2.15", "10.0.2.77", list(range(1, 65536)))
    note("Open TCP ports from the local network (all 65535 tried)", got)
    check(got == want, f"open: {got}, expected {want}")
    mac = near.arp["10.0.2.15"]
    # A foreign source: the answer would go to the router, so answer ARP for that as well
    near.mine.add("10.0.2.99")
    got = near.scan("10.0.2.15", "8.8.4.4", want + [5353, 5355, 8080], mac)
    check(got == [], f"open for the internet: {got}")
    # A sender can choose its port: answers of DNS and time servers must not be a way to our own services
    ask = b"\0\x07\0\0\0\x01\0\0\0\0\0\0\x0afeathernas\0\0\x01\0\x01"
    ip = bytes([10, 0, 2, 15])
    check(near.ask_udp("10.0.2.77", 53, "10.0.2.15", 5355, ask, ip), "no LLMNR answer inside the network: this check proves nothing")
    for port in (53, 123):
        check(not near.ask_udp("8.8.4.4", port, "10.0.2.15", 5355, ask, ip, mac=mac), f"a packet from the internet, port {port}, reached a service")
    listening = n.sh("netstat -lntu | awk 'NR > 2{print $1, $4}' | sort -u")
    note("Listening sockets", listening.replace("\n", ", "))


@test("Found by name from Windows: mDNS, LLMNR, WS-Discovery")
def names(s):
    n = s.mirror()
    near = n.near
    check(near.who_has("10.0.2.15", "10.0.2.77"), "no ARP answer")

    def query(name):
        q = b"".join(bytes([len(p)]) + p.encode() for p in name.split("."))
        return struct.pack(">HHHHHH", 7, 0, 1, 0, 0, 0) + q + b"\0\0\x01\0\x01"
    ip = bytes([10, 0, 2, 15])
    a = near.ask_udp("10.0.2.77", 5353, "224.0.0.251", 5353, query("feathernas.local"), ip)
    check(a, "no mDNS answer with the address")
    a = near.ask_udp("10.0.2.77", 5353, "224.0.0.251", 5353, query("_smb._tcp.local").replace(b"\0\x01\0\x01", b"\0\x0c\0\x01"), b"feathernas")
    check(a, "no mDNS answer for _smb._tcp")
    a = near.ask_udp("10.0.2.77", 50123, "224.0.0.252", 5355, query("feathernas"), ip)
    check(a, "no LLMNR answer with the address")
    probe = ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
             'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
             'xmlns:wsdp="http://schemas.xmlsoap.org/ws/2006/02/devprof"><soap:Header><wsa:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>'
             '<wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</wsa:Action><wsa:MessageID>urn:uuid:0a6dc791-2be6-4991-9af1-454778a1917a</wsa:MessageID>'
             '</soap:Header><soap:Body><wsd:Probe><wsd:Types>wsdp:Device</wsd:Types></wsd:Probe></soap:Body></soap:Envelope>').encode()
    a = near.ask_udp("10.0.2.77", 50124, "239.255.255.250", 3702, probe, b"ProbeMatches")
    check(a, "no answer to a WS-Discovery probe")
    # Somebody connects and says nothing: only that connection ends, the socket for all others stays open
    lines = lambda: (x.split() for x in n.sh("cat /proc/net/tcp").splitlines()[1:])
    sockets = lambda: sorted(x[9] for x in lines() if x[1].endswith(":0E76") and x[3] == "0A")  # port 3702
    before = sockets()
    check(len(before) == 1, f"port 3702: {before}")
    # QEMU's own network sees these connections too, does not know them and would end them
    n.sh("nft insert rule ip feather input ip saddr 10.0.2.77 'tcp flags & rst != 0' drop")
    opened = len(near.open)
    near.connect_silently("10.0.2.15", "10.0.2.77", 3702, 1)
    check(len(near.open) == opened + 1, "no connection to port 3702: this check proves nothing")
    near.forget_open()
    check(sockets() == before, "a silent connection has made wsdd2 open its sockets again")


@test("Broken or hostile devices: silent connections, floods, bad packets")
def hostile(s):
    n = s.mirror()
    near = n.near
    check(near.who_has("10.0.2.15", "10.0.2.77"), "no ARP answer")
    # A1: one device opens 40 connections to the file server and says nothing
    # QEMU's own network sees these connections too, does not know them and would end them
    n.sh("nft insert rule ip feather input ip saddr 10.0.2.77 'tcp flags & rst != 0' drop")
    got = near.connect_silently("10.0.2.15", "10.0.2.77", 445, 40)
    held = int(n.sh("netstat -tn | grep ':445 ' | grep 10.0.2.77 | grep -c ESTABLISHED || true"))
    check(got >= 30 and 1 <= held <= 8, f"{got} opened, {held} held")
    for i in range(3):
        out = n.smb("ls")
        check(n.code == 0, f"nobody else can log in: {out}; {n.ssh('dmesg | grep -v netstat | tail -40')}")
    note("40 silent connections from one address", f"{held} are kept, others can still log in")
    near.forget_open()

    # A2: answers to questions that nobody has asked. mDNS remembers them
    pid = n.sh("pidof mdnsd; pidof wsdd2").split()
    rss = lambda name: int(n.sh(f"awk '/^VmRSS/{{print $2}}' /proc/$(pidof {name})/status"))
    before = rss("mdnsd")
    mac = bytes([1, 0, 0x5e, 0, 0, 251])
    for i in range(3500):
        rr = b"".join(b"\x20" + hashlib.md5(b"%d-%d" % (i, k)).hexdigest().encode() + b"\x05local\0\0\x01\0\x01\0\0\x11\x94\0\x04\x0a\0\0\x01" for k in range(24))
        m = struct.pack(">HHHHHH", 0, 0x8400, 0, 24, 0, 0) + rr
        near.send_ip(mac, "10.0.2.77", "224.0.0.251", 17, struct.pack(">HHHH", 5353, 5353, 8 + len(m), 0) + m)
        if i % 20 == 19:
            time.sleep(0.03)
    time.sleep(3)
    after = rss("mdnsd")
    check(3000 < after < 8000, f"memory of mdnsd: {before} -> {after} KB")
    q = struct.pack(">HHHHHH", 7, 0, 1, 0, 0, 0) + b"\x0afeathernas\x05local\0\0\x01\0\x01"
    check(n.wait(lambda: near.ask_udp("10.0.2.77", 5353, "224.0.0.251", 5353, q, bytes([10, 0, 2, 15])), 60), "mDNS does not answer any more")
    note("84,000 invented names", f"mdnsd went from {before} to {after} KB, its limit is 6 MB, and still answers")
    check("8000000" in n.sh("grep 'Max data size' /proc/$(pidof wsdd2)/limits"), "wsdd2 has no limit")

    # C11: names that run over the end of the packet
    r = random.Random(4)
    head = struct.pack(">HHHHHH", 7, 0, 1, 0, 0, 0)
    for i in range(300):
        body = [b"\xbf", b"\x0afeather", b"\x0afeathernas", b"\x0afeathernas\0", b"\x0afeathernas\0\0\x01\0", b"\x01a" * 40 + b"\xbf"][i % 6] + (r.randbytes(r.randrange(3)) if i > 60 else b"")
        near.send_ip(near.arp["10.0.2.15"], "10.0.2.77", "10.0.2.15", 17, struct.pack(">HHHH", 50000 + i, 5355, 8 + 12 + len(body), 0) + head + body)
    time.sleep(2)
    q = head + b"\x0afeathernas\0\0\x01\0\x01"
    check(near.ask_udp("10.0.2.77", 50999, "10.0.2.15", 5355, q, bytes([10, 0, 2, 15])), "LLMNR does not answer any more")
    check(n.sh("pidof mdnsd; pidof wsdd2").split() == pid, "one of the two was started again")

    # Many wrong passwords: the owner hears of it, and the right one still works. After ten the NAS answers 5 s later each time
    wrong = lambda i: subprocess.run(["smbclient", "//127.0.0.1/Files", "-p", str(n.ports[445]), "-U", f"nas%wrong{i}", "-m", "SMB3", "-c", "ls"], capture_output=True, text=True, timeout=180)
    note_there = lambda: n.sh("cat /run/feather/notes/passwords 2> /dev/null || true")
    with ThreadPoolExecutor(6) as pool:
        answers = [p.stdout + p.stderr for p in pool.map(wrong, range(40))]
        check(all("NT_STATUS_LOGON_FAILURE" in a for a in answers), f"not looked at as a wrong password: {[a for a in answers if 'NT_STATUS_LOGON_FAILURE' not in a][:3]}")
        time.sleep(2)
        check(note_there() == "", f"40 wrong passwords, and there is a note already: {note_there()!r}")
        answers = [p.stdout + p.stderr for p in pool.map(wrong, range(10))]
        check(all("NT_STATUS_LOGON_FAILURE" in a for a in answers), "not looked at as a wrong password, the last 10")
    check(n.wait(lambda: "50 wrong passwords" in note_there() and "nas" in note_there(), 10), f"no note about 50 wrong passwords: {note_there()!r} {n.sh('ls -la /run/feather; dmesg | tail')}")
    b = owner(n)
    check(any("50 wrong passwords" in t for t in b.ask("/api/live")[1]["notes"]), f"the page does not show it: {b.ask('/api/live')[1]['notes']}")
    out = n.smb("ls")
    check(n.code == 0, f"the right password does not work after that: {out}")
    n.sh("rm /run/feather/notes/passwords")


@test("File server: signatures, waiting requests, many logins, forgotten connections")
def server_limits(s):
    n = s.mirror()
    near = n.near
    raw = lambda what: raw_smb(n, what)
    r = raw("signing")
    check(r["unsigned"] == 0xc0000022 and r["signed"] != r["unsigned"], f"a request without a signature must be refused: {r}")
    for user in ("%", "nobody%x", "guest%"):
        out = n.smb("ls", user=user)
        check("LOGON_FAILURE" in out, f"no guests, also not by this name: {user}: {out}")
    r = raw("locks")
    check(r == {"has": 0, "wait": [0x103, 0x103], "cancelled": 0xc0000120, "unlock": 0, "next": 0}, f"a cancelled lock that somebody waits behind: {r}")
    r = raw("cancels")
    check(r == {"cancelled": 40, "without_credits": 0, "others": [], "after": 0}, f"40 cancelled locks on one connection: {r}")
    r = raw("refused")
    check(r == {"refused": [0xc0000022], "after": 0}, f"700 refused requests on one connection, then a right one: {r}")
    r = raw("sessions")
    check(r["sessions"] == 64, f"logins on one connection: {r}")
    r = raw("inside")
    check(r == {"wrong": {}, "copies": 8}, f"copies inside one file, damaged pages for each: {r}")
    r = raw("encrypted")
    check(r == {"has": 0, "wait": 0x103, "unlock": 0, "then": 0, "in_clear_text": 0}, f"somebody with encryption who has to wait for a lock: {r}")
    n.sh("dmesg -c > /dev/null")
    r = raw("behind")
    check(r == {"answers": [0xc000007f] + [0xc000000d] * 4, "after": 0, "content": "featherN"}, f"writes behind the end of what a file can have: {r}")
    check("WARNING" not in n.sh("dmesg"), f"the kernel complains about a write: {n.sh('dmesg')[-800:]}")
    # Many tries at a folder of somebody else, on one connection, and then the own folder
    n.sh("printf '\\n[Other]\\n\\tpath = /srv/data/Files\\n\\tvalid users = nobody-here\\n' >> /etc/ksmbd/ksmbd.conf; ksmbd.control --reload; /usr/lib/feather/sharing")
    out = n.smb("; ".join(["tdis"] + ["tcon Other"] * 70 + ["tcon Files", "ls"]))
    check(out.count("tcon failed: NT_STATUS_ACCESS_DENIED") == 70 and "tcon to Files successful" in out, f"70 tries at the folder of somebody else, then the own one: {out[-400:]}")
    out = n.smb("ls")
    check(n.code == 0, f"the next login after that: {out}")
    out = n.smb("ls", share="Other")
    check("tree connect failed: NT_STATUS_ACCESS_DENIED" in out, f"the folder of somebody else: {out}")
    # Connections that say nothing, from more addresses than there are places
    check(near.who_has("10.0.2.15", "10.0.2.77"), "no ARP answer")
    n.sh("nft insert rule ip feather input ip saddr 10.0.2.64/27 'tcp flags & rst != 0' drop")
    for i in range(5):
        near.connect_silently("10.0.2.15", f"10.0.2.{70 + i}", 445, 8)
    held = lambda: int(n.sh("netstat -tn | grep ':445 ' | grep '10.0.2.7' | grep -c ESTABLISHED || true"))
    before = held()
    check(before >= 24, f"only {before} silent connections: this check proves nothing")
    for _ in range(3):
        out = n.smb("ls")
        check(n.code == 0, f"no place for somebody who signs in: {out}")
    check(n.wait(lambda: held() == 0, 40, 2), f"{held()} connections without a login are still there")
    # One address that has all its places taken by silent connections: the next one gets the place of the oldest
    near.connect_silently("10.0.2.15", "10.0.2.77", 445, 8)
    check(held() == 8, f"{held()} instead of 8 silent connections: this check proves nothing")
    near.connect_silently("10.0.2.15", "10.0.2.77", 445, 3, first=31000)
    ports = sorted(int(p) for p in re.findall(r"10\.0\.2\.77:(\d+) +ESTABLISHED", n.sh("netstat -tn | grep ':445 '")))
    check(ports == [*range(30003, 30008), *range(31000, 31003)], f"8 silent connections and three new ones from one address: {ports} are left")
    near.forget_open()
    note("Silent connections to the file server", f"{before} held, others can sign in, none left after 20 to 30 s")


@test("Restart keeps settings, account and data")
def restart(s):
    n = s.mirror()
    n.sh("echo 'spindown_minutes=20' > /etc/feather/board.conf; echo hello > /srv/data/Files/hello; /usr/lib/feather/settings save")
    check(n.reboot() == "reset", "did not restart")
    check(re.search(r"stopped\s*$|reboot: Restarting", n.console()[-600:]), "no clean end: " + n.console()[-600:])
    t = s.again([s.a, s.b], extra="ignore_loglevel")  # the console gets every line, the log is too small for a whole start
    n.is_mirror = True
    note("Start to \"ready\" with a mirror (30 s of it is the health check itself)", f"{t} s, emulator")
    out = n.smb("get hello back.txt")
    check(n.code == 0 and open(os.path.join(n.work, "back.txt")).read() == "hello\n", f"file or account lost: {out}")
    log = n.sh("dmesg")
    check("not clean" not in log and "recovering journal" not in log, "the disks were not left clean")
    start = n.console()
    check("Linux version" in start and "ready after" in start and "mdnsd" in start, "the console has not everything, the next check proves nothing")
    wrong = [x for x in start.splitlines() if "ERROR" in x]
    check(not wrong, f"a healthy start with errors in its log: {wrong}")


@test("Start with one disk missing, either one; disk comes back and is filled up")
def degraded(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    for gone in ("b", "a"):
        n.reboot()
        t = s.again([s.a, None] if gone == "b" else [None, s.b])
        st = s.status()
        check(st["state"] == "degraded" and st["missing"] == 1, f"without {gone}: {st}")
        check(n.wait(lambda: n.pic.last("status") == "status-red-1hz", 30), f"light is {n.pic.last('status')}")
        out = n.smb(f"put src.bin ohne-{gone}.bin")
        check(n.code == 0, f"without {gone}: {out}")
        note(f"Start without disk {gone}", f"{t} s, emulator")
        n.reboot()
        s.again([s.a, s.b])
        check(n.wait(lambda: s.status()["missing"] == 0, 300, 2), f"disk {gone} was not taken back: {s.status()} {n.ssh('dmesg | tail -20')}")
        s.synced()
        check(n.sh(f"sha256sum /srv/data/Files/ohne-{gone}.bin").startswith(want), "content differs")
    n.sh("/usr/lib/feather/disks check")
    s.synced()
    check(s.status()["mismatches"] == 0, f"the halves differ: {s.status()}")
    n.is_mirror = True


@test("Both disks used separately: no mixing, nothing lost, owner decides")
def split(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    s.again([s.a, None])
    n.sh("echo from-a > /srv/data/Files/a.txt; sync")
    n.reboot()
    s.again([None, s.b])
    n.sh("for i in 1 2 3 4 5 6; do echo from-b > /srv/data/Files/b$i.txt; sync; sleep 1; done")
    n.reboot()
    s.again([s.a, s.b])
    st = s.status()
    check(st["missing"] == 1, f"the two halves were merged: {st}")
    files = n.sh("cd /srv/data/Files; ls a.txt b1.txt 2>/dev/null || true").split()
    check(len(files) == 1, f"files of both sides: {files}")
    check(n.wait(lambda: "were used without each other, so each may have files that the other one does not have. Do not erase" in n.ssh("cat /run/feather/alerts/mirror"), 60), "no message for the owner")
    lost = "sda" if files == ["b1.txt"] else "sdb"
    n.ssh(f"/usr/lib/feather/disks replace {lost}", seconds=200)
    check(n.code == 1 and "may have files that the disk in use does not have" in n.err, f"it can be erased without the owner: {n.err}")
    n.sh(f"/usr/lib/feather/disks replace {lost} erase-the-only-copy", seconds=200)
    s.synced()
    check(s.status()["state"] == "ok", f"{s.status()}")
    n.is_mirror = True


@test("New blank disk replaces a dead one")
def replace(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    new = s.disk("c.img")
    s.again([s.a, new])
    check(json.loads(n.sh("/usr/lib/feather/disks list"))["disks"][1]["state"] == "blank", "the new disk is not blank")
    n.sh("/usr/lib/feather/disks replace sdb", seconds=200)
    s.synced()
    check(s.status()["state"] == "ok", f"{s.status()}")
    n.reboot()
    s.b = new
    s.again([None, new])
    check(s.status()["state"] == "degraded", "the new disk alone does not work")
    n.reboot()
    s.again([s.a, s.b])
    check(n.wait(lambda: s.status()["missing"] == 0, 300, 2), "not complete again")
    n.is_mirror = True


@test("Power cut during writes, three times")
def power_cut(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("put src.bin safe.bin")
    n.sh("sync")
    for i in range(3):
        p = subprocess.Popen(["smbclient", "//127.0.0.1/Files", "-p", str(n.ports[445]), "-U", f"nas%{PW}", "-m", "SMB3", "-c",
                              "; ".join(f"put src.bin cut{i}-{k}.bin" for k in range(20))], cwd=n.work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(4 + 3 * i)
        n.kill()
        p.kill()
        p.wait()
        t = s.again([s.a, s.b])
        check(s.status()["state"] == "ok", f"cut {i}: {s.status()}")
        check(n.sh("sha256sum /srv/data/Files/safe.bin").startswith(want), f"cut {i}: an old file is damaged")
        check(n.sh("ls /run/feather/alerts") == "", "alerts: " + n.ssh("cat /run/feather/alerts/*"))
    note("Start after a power cut", f"{t} s, emulator")
    s.synced()
    n.sh("/usr/lib/feather/disks check")
    s.synced()
    check(s.status()["mismatches"] == 0, f"the halves differ: {s.status()}")
    n.reboot()
    # Full check of the file system from outside
    start = emu.L["AREA_LBA"] + emu.L["AREA_SECTORS"]
    offset = int(re.search(r"Data Offset : (\d+)", subprocess.run(["mdadm", "--examine", loop_free(s.a, start, n.work)], capture_output=True, text=True).stdout).group(1))
    part = loop_free(s.a, start + offset, n.work)
    r = subprocess.run(["e2fsck", "-fn", part], capture_output=True, text=True)
    os.unlink(part)
    check(r.returncode == 0, f"file system check: {r.stdout[-600:]}")
    s.again([s.a, s.b])
    n.is_mirror = True


def loop_free(disk, lba, work):
    """The rest of a disk from lba on as a file of its own. Without root there are no loop devices."""
    out = os.path.join(work, "part.img")
    subprocess.run(["dd", f"if={disk.path}", f"of={out}", "bs=1M", f"skip={lba * 512}", "iflag=skip_bytes", "conv=sparse"], check=True, capture_output=True)
    return out


@test("Full disk: clear error, system keeps working")
def full(s):
    n = s.mirror()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.sh("cd /srv/data/Files; chpst -u feather-files dd if=/dev/urandom of=source.bin bs=1M count=3 2>/dev/null")
    n.sh("cd /srv/data/Files; k=$(df -k . | awk 'NR == 2{print $4}'); chpst -u feather-files dd if=/dev/zero of=fill bs=1M count=$((k / 1024 - 10)) 2>/dev/null; sync", seconds=600)
    # ksmbd may use the 1 % that ext4 keeps for the system, so it takes a few files until nothing fits. Every
    # file that was accepted without an error must be complete, also after it had to be read from the disk
    good, failed = [], ""
    for i in range(6):
        out = n.smb(f"put src.bin big{i}.bin")
        if n.code == 0 and "NT_STATUS" not in out:
            good.append(i)
        else:
            failed = out
            break
    check("DISK_FULL" in failed or "NO_SPACE" in failed, f"no clear error: accepted {good}, then {failed!r}")
    n.sh("sync; echo 3 > /proc/sys/vm/drop_caches")
    for i in good:
        check(n.sh(f"sha256sum /srv/data/Files/big{i}.bin").startswith(want), f"big{i}.bin was accepted but is damaged")
    note("Full disk", f"{len(good)} more file(s) of 24 MB fitted and are complete, then a clear error")
    # Room for one and a half of the three parts that the NAS copies by itself. ext4 always keeps some blocks for itself
    n.sh("cd /srv/data/Files; dd if=/dev/zero of=rest bs=1M 2>/dev/null; sync; room=$((384 + $(cat /sys/fs/ext4/md0/reserved_clusters) - $(stat -f -c %f .)));"
         "truncate -s $(($(stat -c %s fill) - room * 4096)) fill; sync")
    r = raw_smb(n, "copy")
    check(r["status"] == 0xc000007f, f"a copy by the NAS itself, without room for all of it: {r}, {n.sh('ls -l /srv/data/Files; df -k /srv/data')}")
    check(json.loads(n.sh("cat /run/feather/board.json"))["fan"], "board service died")
    out = n.smb("del fill; del rest; del big*.bin; put src.bin fits.bin; del fits.bin")
    check(n.code == 0 and "FULL" not in out, f"after making space: {out}")
    r = raw_smb(n, "copy")
    check(r["status"] == 0, f"the same copy with room for it: {r}")
    n.sh("cmp /srv/data/Files/source.bin /srv/data/Files/copy.bin")


# --- Updates ---

def make_update(s, image, version, broken=False, release=""):
    """A signed update made from the image under test, with another version in its header."""
    raw = bytearray(image)
    raw[32:64] = f"feathernas-{version}".encode().ljust(32, b"\0")
    if broken:
        raw[70000:80000] = bytes(10000)
        raw[24:28] = struct.pack(">I", zlib.crc32(raw[64:64 + struct.unpack(">I", raw[12:16])[0]]))
    raw[4:8] = bytes(4)
    raw[4:8] = struct.pack(">I", zlib.crc32(raw[:64]))
    path = os.path.join(s.work, f"update-{version}.uimg")
    open(path, "wb").write(raw)
    key = os.path.join(s.work, "sign.key")
    if not os.path.exists(key):
        s.sign_pub = subprocess.run([f"{HERE}/../rootfs/sign.sh", "--new-key", key], capture_output=True, text=True, check=True).stdout.strip()
        open(key + ".pub", "w").write(s.sign_pub)
    env = dict(os.environ, FEATHER_SIGNING_KEY=open(key).read())
    subprocess.run(["bash", f"{HERE}/../rootfs/sign.sh", path, path + ".fth", f"Test {version}", release], env=env, check=True, capture_output=True)
    return open(path + ".fth", "rb").read()


@test("Image update, bad files refused, automatic way back")
def update(s):
    n = s.mirror()
    good = make_update(s, s.image, "2099.01.01")
    # The running image trusts another key; for this test it gets ours. Root's file system is only RAM
    # As the second of two keys, like the spare one
    use_key = f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} >> /etc/feather-update.pub"

    def install(data, name="u.img"):
        n.sh(f"cat > /tmp/{name}", data=data)
        return n.ssh(f"/usr/lib/feather/update install /tmp/{name}; code=$?; rm -f /tmp/{name}; exit $code", seconds=200) + n.err
    # The image as it is delivered: it has the owner's key and takes nothing that this test has signed
    key = open(os.path.join(HERE, "..", "rootfs", "update.pub")).read().strip()
    check(n.sh("cat /etc/feather-update.pub") == key, "the key in the image is not rootfs/update.pub")
    check(re.fullmatch(r"[0-9a-f]{64}\n[0-9a-f]{64}", key), "the image should have two keys, the main one and the spare one")
    slot_b = s.a.read(emu.L["AREA_LBA"] + emu.L["SLOT_b"], 16)
    before = n.sh("/usr/lib/feather/update status")
    out = install(good)
    check(n.code != 0 and "signature is wrong" in out, f"an image signed with another key was accepted: {out}")
    check(before == n.sh("/usr/lib/feather/update status") and slot_b == s.a.read(emu.L["AREA_LBA"] + emu.L["SLOT_b"], 16), "something was written all the same")
    note("Update signed with the test key, against the key in the image", "refused, nothing written")
    n.sh(use_key)
    bad = bytearray(good)
    bad[5000] ^= 1
    out = install(bytes(bad))
    check(n.code != 0 and "damaged" in out, f"a changed image was accepted: {out}")
    bad = bytearray(good)
    bad[27 + 3] ^= 1
    out = install(bytes(bad))
    check(n.code != 0 and "signature" in out, f"a changed header was accepted: {out}")
    out = install(good[:-1000])
    check(n.code != 0 and "incomplete" in out, f"an incomplete file was accepted: {out}")
    out = install(make_update(s, s.image, "2001.01.01"))
    check(n.code != 0 and "not newer" in out, f"an old version was accepted: {out}")
    st = json.loads(n.sh("/usr/lib/feather/update status"))
    check(st["slot"] == "a" and st["next"] == "a" and st["state"] == "good", f"{st}")

    n.sh(CTL + "look midnight")
    out = install(good)
    check(n.code == 0, f"install: {out}")
    check(json.loads(n.sh("/usr/lib/feather/update status"))["next"] == "b", "not armed")
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "b", "the new version was not started")
    s.up()
    st = json.loads(n.sh("/usr/lib/feather/update status"))
    check(st["slot"] == "b" and st["state"] == "good", f"{st}")
    check(n.smb("ls") and n.code == 0, "file sharing does not work after the update")
    check(page_look(n) == "midnight", f"the look after the update: {page_look(n)}")
    check(s.a.flag("b") == "FN1+" == s.b.flag("b"), "the new version is not the first choice")

    # A version that starts but never becomes healthy (power cycled by the owner)
    n.sh(use_key)
    out = install(make_update(s, s.image, "2099.01.02"))
    check(n.code == 0, f"install: {out}")
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "a", "the trial was not started")
    check(n.reachable(), "not reachable")
    n.kill()
    check(n.start(disks=[s.a, s.b]) == "b", "power cut during the trial: the old version must start")
    s.up()
    st = json.loads(n.sh("/usr/lib/feather/update status"))
    check(st["state"] == "rolled-back", f"{st}")

    # A version that does not start at all
    n.sh(use_key)
    out = install(make_update(s, s.image, "2099.01.03", broken=True))
    check(n.code == 0, f"install: {out}")
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "a", "the trial was not started")
    time.sleep(40)
    check("Linux version" not in n.console(), "the broken image started")
    n.kill()
    check(n.start(disks=[s.a, s.b]) == "b", "the old version must start")
    s.up()
    n.is_mirror = True


@test("Update between two real versions with different kernels, and back")
def update_between(s):
    """OTHER_IMAGE: a second image. This one starts first, gets the other as an update, and comes back."""
    path = os.environ.get("OTHER_IMAGE")
    if not path:
        note("Update between two versions", "SKIPPED, no second image (OTHER_IMAGE)")
        return
    other = open(path, "rb").read()
    version = lambda raw: raw[32:64].rstrip(b"\0").decode().removeprefix("feathernas-")
    n = s.mirror()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("put src.bin keep.bin")
    make_update(s, s.image, "2099.09.09")  # makes the test's key if there is none
    raw = os.path.join(s.work, "update-other.uimg")
    open(raw, "wb").write(other)
    env = dict(os.environ, FEATHER_SIGNING_KEY=open(os.path.join(s.work, "sign.key")).read())
    subprocess.run(["bash", f"{HERE}/../rootfs/sign.sh", raw, raw + ".fth", "other"], env=env, check=True, capture_output=True)
    what = "grep VERSION /etc/feather-release; uname -r; grep 'smb3 encryption =' /etc/ksmbd/ksmbd.conf"

    def works(image, slot):
        s.up()
        got = n.sh(what).split("\n")
        check(got[0] == "VERSION=" + version(image), f"{got}, expected {version(image)}")
        safe = "+dataplane" in got[1]
        check(got[2].strip() == f"smb3 encryption = {'auto' if safe else 'disabled'}", f"{got}")
        for prot in ("sign", "off") + (("encrypt",) if safe else ()):
            out = n.smb("get keep.bin back.bin; put src.bin new.bin", protection=prot)
            check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want and n.sh("sha256sum /srv/data/Files/new.bin").startswith(want), f"{got} {prot}: {out}")
        if not safe:
            n.smb("ls", protection="encrypt")
            check(n.code != 0, f"{got}: encryption was not refused")
        st = json.loads(n.sh("/usr/lib/feather/update status"))
        check(st["slot"] == slot and st["state"] == "good", f"{st}")
        # The other version may be one without looks. It keeps what it does not know
        look = page_look(n)
        check(look == "midnight" or (look is None and image is other), f"{got}: the look is {look}")
        return f"{got[0][8:]} ({got[1]})"
    n.sh(CTL + "look midnight")
    trail = [works(s.image, "a")]
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; cat > /tmp/u.img", data=open(raw + ".fth", "rb").read())
    out = n.ssh("FORCE=1 /usr/lib/feather/update install /tmp/u.img", seconds=200) + n.err
    check(n.code == 0, f"install: {out}")
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "b", "the other version was not started")
    trail.append(works(other, "b"))
    n.sh(f"echo x > /etc/feather/some-setting; {KEEP}")
    n.sh("/usr/lib/feather/update rollback", seconds=300)
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "a", "going back did not start the first version")
    trail.append(works(s.image, "a"))
    check(s.status()["state"] == "ok", f"{s.status()}")
    n.is_mirror = True
    note("Update between two versions", " -> ".join(trail))


@test("Update check and download from a server")
def update_server(s):
    import http.server
    import ssl
    n = s.mirror()
    data = make_update(s, s.image, "2099.02.01")

    sent, over = [], threading.Event()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/endless":
                self.send_response(200)
                self.end_headers()
                try:
                    for i in range(4000):
                        self.wfile.write(data[:512] + bytes(65024) if i == 0 else bytes(65536))
                        sent.append(i)
                except OSError:
                    pass
                return
            if self.path in ("/404", "/500"):
                self.send_error(int(self.path[1:]))
                return
            if self.path.startswith("/open"):
                self.wfile.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nNot Found")
                over.wait(300)  # and the connection stays open
                return
            if self.path == "/page":
                page = b"<html>Please log in to the hotel network" + b" " * 2000
                self.send_response(200)
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass  # "check" only wants the beginning

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # The same with https, like GitHub
    pem = os.path.join(s.work, "server.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=10.0.2.2", "-keyout", pem, "-out", pem + ".crt"], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pem + ".crt", pem)
    safe = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    safe.socket = tls.wrap_socket(safe.socket, server_side=True)
    threading.Thread(target=safe.serve_forever, daemon=True).start()
    n.reboot()
    s.again([s.a, s.b], neighbour=False, host=True)
    n.sh("sv stop time")  # this NAS may reach a time server, and then it would not stay noon
    at_noon(n)
    server = lambda path: n.sh(f"echo 'url = http://10.0.2.2:{srv.server_port}/{path}' > /etc/feather/update.conf")
    secure = lambda path: n.sh(f"echo 'url = https://10.0.2.2:{safe.server_port}/{path}' > /etc/feather/update.conf")
    not_ours = "not from featherNAS"
    # Signed by somebody else: an attack must not look like "nothing new"
    server("f.img")
    out = n.ssh("/usr/lib/feather/update check")
    check(n.code == 1 and not_ours in n.err and json.loads(out)["version"] == "" and not_ours in n.sh("cat /run/feather/alerts/update"), f"wrong signature: {n.code} {out} {n.err}")
    out = n.ssh("/usr/lib/feather/update install", seconds=300)
    check(n.code == 1 and "signature is wrong" in n.err, f"wrong signature: {out} {n.err}")
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub")
    # An error page is not an attack
    got = json.loads(n.sh("/usr/lib/feather/update check; [ ! -e /run/feather/alerts/update ]"))
    check(got["worked"] == got["checked"] and got["failing"] == 0, f"a check that worked: {got}")
    worked = got["worked"]
    server("page")
    out = n.ssh("/usr/lib/feather/update check")
    check(n.code == 1 and not_ours in n.err and n.sh("ls /run/feather/alerts") == "", f"web page instead of an update: {n.code} {n.err}")
    got = json.loads(out)
    check(got["worked"] == worked and got["failing"] == got["checked"] > 0, f"a check that did not work: {got}")
    # No version is published, or a router without internet says so: another sentence, but it still counts as not reached
    state, look = "/etc/feather/update-state", lambda: json.loads(n.sh("/usr/lib/feather/update check"))
    started = lambda: json.loads(n.sh("rm -f /run/feather/update.json /run/feather/update-state; /usr/lib/feather/update start; cat /run/feather/update.json"))
    aged = f"touch -d @$(($(date +%s) - 90000)) {state}; stat -c %Y {state}"  # it may be stored again
    since = got["failing"]
    server("404")
    got = look()
    check(got["online"] is False and got["none"] is True and got["worked"] == worked and got["failing"] == since, f"answer 404: {got}")
    n.ssh("/usr/lib/feather/update install")
    check(n.code == 1 and "No published version was found" in n.err, f"install, answer 404: {n.code} {n.err}")
    # It begins to fail with this answer: that is stored, and the sentence with it
    n.sh(f"echo '{worked} 0' > {state}; rm /run/feather/update-state; {aged}")
    got = look()
    again = started()
    check(again["online"] is False and again["none"] is True and again["failing"] == got["failing"] > 0, f"answer 404, after a restart: {again}")
    check(n.sh(f"read -r a b < {state}; echo $b") == str(got["failing"]), "an older version does not understand what is stored")
    # Another answer each day is no reason to store the settings: that would make those of a disk that is behind the newest ones
    since = got["failing"]
    for path in ("500", "404", "500"):  # a server that is broken is not that
        server(path)
        when = n.sh(aged)
        got = look()
        check(got["online"] is False and got.get("none", False) == (path == "404") and got["failing"] == since, f"answer {path}: {got}")
        check(n.sh(f"stat -c %Y {state}") == when, f"answer {path}: stored, although only the reason is another one")
    n.sh(f"cp {state} /tmp/state; dd if=/dev/zero of={state} bs=64 count=1 2> /dev/null")
    again = started()
    check(again["worked"] == again["failing"] == 0, f"a file with zeros: {again}")
    n.sh(f"cat /tmp/state > {state}; rm /tmp/state; rm -f /run/feather/update-state")
    # The output of the download is limited
    n.sh("mkdir -p /tmp/bin; cat > /tmp/bin/wget; chmod 755 /tmp/bin /tmp/bin/wget", data=b"#!/bin/sh\necho 'wget: server returned error: HTTP/1.1 404 Not Found' >&2\nexec dd if=/dev/zero bs=64k count=160 >&2\n")
    used = lambda: int(n.sh("df -k /run | awk 'NR == 2{print $3}'"))
    for what in ("check", "install"):
        before = used()
        n.sh(f"(PATH=/tmp/bin:$PATH /usr/lib/feather/update {what} > /tmp/said.log 2>&1; echo code $? >> /tmp/said.log) > /dev/null 2>&1 &")
        most = 0
        while "code" not in (out := n.sh("cat /tmp/said.log 2> /dev/null || true")):
            most = max(most, used())
        most = max(most, used())
        check(most - before < 200, f"{what}: the output of the download is not limited, {most - before} KB more in /run")
        check('"none":true' in out if what == "check" else "No published version" in out, f"{what} with many messages: {out}")
        n.sh("rm /tmp/said.log")
    check(int(n.sh("stat -c %s /run/feather/update.said")) == 4096, "not limited, or this wget was not used at all")
    n.sh("rm -r /tmp/bin")
    # https, and the server leaves the connection open after its 404: wget ends, and nobody waits for the rest
    secure("open")
    begin = time.monotonic()
    got = look()
    check(got["none"] is True and time.monotonic() - begin < 20 * emu.SLOW, f"an open connection: {time.monotonic() - begin:.0f} s, {got}")
    for _ in range(2):  # the lock of the first one is gone
        n.ssh("/usr/lib/feather/update install")
        check(n.code == 1 and "No published version was found" in n.err, f"install, an open connection: {n.code} {n.err}")
    check(time.monotonic() - begin < 60 * emu.SLOW, f"check and two times install, an open connection: {time.monotonic() - begin:.0f} s")
    # The parts come from the same folder
    secure("open/feathernas.img")
    begin = time.monotonic()
    for _ in range(2):
        n.ssh("/usr/lib/feather/part get torrents")
        check(n.code == 1 and "could not be loaded" in n.err, f"part, an open connection: {n.code} {n.err}")
    check(time.monotonic() - begin < 40 * emu.SLOW, f"two times part, an open connection: {time.monotonic() - begin:.0f} s")
    over.set()
    server("page")
    # A restart remembers it. It is stored when it turns, but not twice within a day
    n.sh("rm -f /run/feather/update.json /run/feather/update-state; /usr/lib/feather/update start")
    again = json.loads(n.sh("cat /run/feather/update.json"))
    check(again["online"] is False and again["failing"] > 0, f"after a restart: {again}")
    # Only this file: others may store something meanwhile, for example when the NAS stops looking for disks after 45 s
    number = lambda: s.a.settings()[-1][0]
    kept = lambda: n.sh("cat /etc/feather/update-state; stat -c %Y /etc/feather/update-state")
    before = kept()
    for _ in range(3):
        n.ssh("/usr/lib/feather/update check")
        check(n.code == 1, f"a check that did not work: {n.code} {n.err}")
    server("f.img")
    n.sh("/usr/lib/feather/update check")
    check(kept() == before, f"stored more than once a day: {before} -> {kept()} {n.sh('dmesg | grep settings: || true')}")
    before = number()
    n.sh("touch -d @$(($(date +%s) - 90000)) /etc/feather/update-state; /usr/lib/feather/update check; cat /etc/feather/update-state")
    check(number() > before and n.sh("cut -d' ' -f2 /etc/feather/update-state") == "0", "it works again, and that is not stored")
    # An answer without an end. Whatever talks to the server has no rights
    server("endless")
    n.sh("(/usr/lib/feather/update install > /tmp/end.log 2>&1; echo code $? >> /tmp/end.log) > /dev/null 2>&1 &")
    who = n.wait(lambda: n.ssh("awk '/^Uid/{print $2, $3}' /proc/$(pidof wget | cut -d' ' -f1)/status"), 20, 0.3)
    check(who == "901 901", f"wget runs as {who!r}")
    check(n.wait(lambda: "code" in n.sh("cat /tmp/end.log"), 200, 2), "the endless download did not end")
    out = n.sh("cat /tmp/end.log; ls /run/feather | grep -c update.d || true")
    check("code 1" in out and "incomplete" in out and out.split()[-1] == "0", f"after an endless answer: {out}")
    # For a while the NAS may need more itself: a minute after the start it makes its second copy of the system there. A left download would stay
    check(n.wait(lambda: used() < 2000, 120, 2), f"after an endless answer: {used()} KB are left in /run: {n.sh('du -k /run/feather | sort -n | tail -5')}")
    check(len(sent) < 400, f"{len(sent) / 16:.0f} MB were sent")
    note("Update server with a wrong signature, a web page, an endless answer", f"refused with a message; the endless one ended after {len(sent) / 16:.0f} MB")
    server("f.img")
    got = json.loads(n.sh("/usr/lib/feather/update check"))
    check(got["online"] and got["version"] == "2099.02.01" and got["notes"] == "Test 2099.02.01" and got["bytes"] == len(data) - 512, f"{got}")
    secure("f.img")
    begin = time.monotonic()
    out = n.sh("/usr/lib/feather/update install", seconds=600)
    check("2099.02.01 is ready" in out, out)
    note("Update downloaded over https and stored", f"{time.monotonic() - begin:.0f} s, emulator")
    n.sh("/usr/lib/feather/boot-ctl good; echo 'url = http://10.0.2.2:9/x' > /etc/feather/update.conf")
    got = json.loads(n.sh("/usr/lib/feather/update check"))
    check(got["online"] is False and got["version"] == "", f"offline: {got}")
    n.sh("rm /etc/feather/update.conf")
    srv.shutdown()
    safe.shutdown()
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True


def signed_part(s, name, version, key="sign.key"):
    """This part as a release has it, signed with a key of the tests. A NAS takes none that is older than its own system"""
    path = os.path.join(s.work, f"{name}-{version}.part")
    key = os.path.join(s.work, key)
    if not os.path.exists(key):
        pub = subprocess.run(["bash", f"{HERE}/../rootfs/sign.sh", "--new-key", key], capture_output=True, text=True, check=True).stdout.strip()
        open(key + ".pub", "w").write(pub)
    env = dict(os.environ, FEATHER_SIGNING_KEY=open(key).read())
    kind = open(f"{HERE}/../parts/{name}/kind").read().strip()
    subprocess.run(["bash", f"{HERE}/../rootfs/sign.sh", "--part", kind, version, os.environ[f"{name.upper()}_IMAGE"], path], env=env, check=True, capture_output=True)
    return open(path, "rb").read()


def torrents_part(s, version, key="sign.key"):
    return signed_part(s, "torrents", version, key)


class Loads:
    """A NAS with downloads, somebody at its page, and a world outside with a tracker and a partner. For the tests of downloads"""
    def __init__(self, s, name, odd=False):
        import http.server
        from swarm import Swarm
        self.s, self.odd, self.offer, self.key = s, odd, {}, None
        offer = self.offer
        # Nothing is loaded with less than 5 GB free
        n = self.n = s.new_mirror(name, size=14 << 30)
        n.is_mirror = False  # the others want one of their own afterwards

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                d = offer.get(self.path)
                self.send_response(200 if d else 404)
                self.send_header("Content-Length", str(len(d or b"")))
                self.end_headers()
                self.wfile.write(d or b"")

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        # The world outside has an address that is not one of a home: the rules for torrents make a difference
        self.world = Swarm("198.51.100.2")
        n.sh(f"echo 'url = http://10.0.2.2:{self.srv.server_port}/feathernas.img' > /etc/feather/update.conf; {KEEP}")
        n.reboot()
        self.b = Browser(n)
        self.start(first=True)
        code = re.search(r"[a-z2-9]{4}(-?[a-z2-9]{4}){3}", n.sh(CTL + "admin code")).group(0)
        # An owner who is also a person with an account for the folders
        c, j = self.b.ask("/api/claim", [("name", "nas"), ("password", PW), ("code", code)])
        check(c == 200, f"login: {c} {j}")

    def start(self, first=False, trusted=True):
        """trusted: False = as after a real start, where it refuses the part of the tests"""
        wan = ["-netdev", "user,id=wan,net=198.51.100.0/24,host=198.51.100.2,dhcpstart=198.51.100.15", "-device", "virtio-net-pci,netdev=wan"]
        self.s.again([self.s.a, self.s.b], neighbour=False, host=True, args=wan, odd=self.odd)
        # 13 GB of nothing need not be copied to the other disk
        self.n.sh("ip addr add 198.51.100.15/24 dev eth1; ip link set eth1 up; echo frozen > /sys/block/md0/md/sync_action")
        if trusted:
            self.trust()
        # Another start has other ports, and has forgotten who was signed in
        self.b.__init__(self.n)
        if not first:
            c, j = self.b.ask("/api/login", [("name", "nas"), ("password", PW)])
            check(c == 200, f"login after a start: {c} {j}")

    def trust(self):
        # After a start it knows only the key of the real releases again
        if self.key:
            self.n.sh(f"echo {self.key} > /etc/feather-update.pub; sv -w 60 restart torrents", seconds=120)

    def ask(self, **f):
        c, j = self.b.ask("/api/downloads", list(f.items()))
        return c == 200 and j["ok"], j.get("text", ""), j.get("id")

    def ok(self, **f):
        r = self.ask(**f)
        check(r[0], f"{f}: {r}")
        return r

    def view(self):
        c, j = self.b.ask("/api/downloads")
        check(c == 200, f"GET /api/downloads: {c} {j}")
        return j

    def one(self, t):
        return next((x for x in self.view()["list"] if x["id"] == t.id), {"state": "not there"})

    def loaded(self, t):
        """So many percent. While something is checked, also when it is new, the page says how far the check is: that does not count"""
        x = self.one(t)
        return x["percent"] if x["state"] == "loading" else 0

    def until(self, what, seconds, why):
        got = self.n.wait(what, seconds, 2)
        check(got, f"{why}: {self.view()} {self.n.ssh('cat /run/feather/torrents.json /run/feather/torrents.logs/log; dmesg | grep -v Pubkey | tail -15; ps | grep -i -E \"torrent|transmission\"; ls -laR /run/feather/part | head -50')}")
        return got

    def upload(self, t, where=None):
        b = self.b
        q = urllib.request.Request(b.base + "/api/torrent", data=t.file(self.world.tracker))
        for k, v in {"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token, "Content-Type": "application/octet-stream", **({"X-Feather-File": "path=" + urllib.parse.quote(where)} if where else {})}.items():
            q.add_header(k, v)
        with urllib.request.urlopen(q, timeout=120) as r:
            j = json.loads(r.read())
        check(j["ok"] and j["id"] == t.id, f"upload: {j}")

    def same(self, t, folder, name=None):
        """What is in the folder is what was made here, byte for byte"""
        out = self.n.sh(f"cd '{folder}' && find . -type f -exec sha256sum {{}} +")
        have = {x[66:].removeprefix("./"): x[:64] for x in out.splitlines()}
        for p, d in t.files.items():
            if name:
                p = p.replace(t.name, name, 1)
            check(have.get(p) == hashlib.sha256(d).hexdigest(), f"{p} is wrong or not there: {out}")

    def switch_on(self):
        """With the way that nobody can choose on the page yet"""
        self.n.sh("echo open > /etc/feather/torrents.network; " + CTL + "torrents publish")
        self.offer["/feathernas-torrents.part"] = torrents_part(self.s, "2098.01.01")
        self.key = open(os.path.join(self.s.work, "sign.key.pub")).read()
        self.n.sh(f"echo {self.key} > /etc/feather-update.pub")
        self.ok(do="on")
        self.until(lambda: self.view()["state"] == "on", 120, "switched on")

    def end(self):
        self.world.close()
        self.srv.shutdown()


@test("Downloads: torrents with a tracker and a partner of our own, from the switch on the page to the file on the PC")
def downloads(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads")
    n, b, world, offer = w.n, w.b, w.world, w.offer
    ask, ok, view, one, until, upload, same, start = w.ask, w.ok, w.view, w.one, w.until, w.upload, w.same, w.start
    # As long as nobody can choose a way, there are no downloads at all. Later nothing starts before somebody has chosen
    c, j = b.ask("/api/downloads")
    check(c == 404 or (j["state"], j["network"], j["list"]) == ("off", "none", []), f"before: {c} {j}")
    check(not ask(do="on")[0], "switched on before the owner has chosen a way")
    n.sh("echo open > /etc/feather/torrents.network; " + CTL + "torrents publish")
    v = view()
    check((v["state"], v["network"], v["list"]) == ("off", "open", []), f"with a way: {v}")
    # Signed by somebody else, then an update in place of a part, then the real one
    n.sh(f"echo {'0' * 64} > /etc/feather-update.pub")
    offer["/feathernas-torrents.part"] = torrents_part(s, "2098.01.01")
    pub = w.key = open(os.path.join(s.work, "sign.key.pub")).read()
    ok(do="on")
    until(lambda: view()["state"] == "failed" and "not from featherNAS" in view()["text"], 60, "a part with a wrong signature")
    # The program is not there yet, but a link can wait for it. A file cannot, and what is removed does not come back
    early, never = world.add(Torrent("Early one.bin", 700_000)), world.add(Torrent("Changed my mind.bin", 700_000))
    for t in (early, never):
        ok(do="add", link=t.magnet(world.tracker))
        check((one(t)["state"], one(t)["name"]) == ("waiting", t.name), f"a link that waits: {one(t)}")
    ok(do="remove", id=never.id, files="yes")
    try:
        upload(never)
        raise Failed("a file was accepted without the program")
    except urllib.error.HTTPError as e:
        check("not running yet" in json.loads(e.read())["text"], "a file without the program")
    n.sh(f"echo {pub} > /etc/feather-update.pub")
    # An old one with a good signature: it may have holes that everybody knows by now
    offer["/feathernas-torrents.part"] = torrents_part(s, "2026.01.01")
    ok(do="on")
    until(lambda: view()["state"] == "failed" and "older than this system" in view()["text"], 90, "an old part")
    offer["/feathernas-torrents.part"] = make_update(s, s.image, "2099.03.01")
    ok(do="on")
    until(lambda: view()["state"] == "failed", 90, "an update in place of a part")
    offer["/feathernas-torrents.part"] = torrents_part(s, "2098.01.01")
    t0 = time.time()
    ok(do="on")
    until(lambda: view()["state"] == "on", 120, "switched on")
    note("Downloads: from the switch to running", f"{time.time() - t0:.0f} s")
    check(view()["set"]["share"] == "Downloads" and "Downloads" in n.sh("cat /etc/ksmbd/ksmbd.conf"), "no folder for downloads")
    until(lambda: one(early)["state"] == "shared", 120, "a link that was added before the program was there")
    same(early, "/srv/data/Downloads")
    check([x["id"] for x in view()["list"]] == [early.id], f"something else is on the list: {view()['list']}")
    # Much that it says stays in a small place of its own. The rest of the memory does not feel it
    room = lambda: int(n.sh("df -k /run | awk 'NR == 2 { print $4 }'"))
    before = room()
    n.ssh("dd if=/dev/zero of=/proc/$(pidof transmission-daemon)/fd/2 bs=64k count=64 2> /dev/null")
    kb = int(n.sh("du -k /run/feather/torrents.logs/log | cut -f1"))
    check(100 < kb <= 256 and room() > before - 512, f"4 MB for the log: {kb} KB are there, {before - room()} KB of /run are gone")

    # What Transmission is, and what it can see
    out = n.sh("p=$(pidof transmission-daemon); grep -E '^(Uid|Gid|Groups|CapEff|NoNewPrivs|Seccomp|VmRSS)' /proc/$p/status; ls /proc/$p/root/ /proc/$p/root/run -l; cat /proc/$p/oom_score_adj; cut -d' ' -f19 /proc/$p/stat; ls -ld /srv/data/.feather /srv/data/.feather/torrents")
    for want in ("Uid:\t902\t902\t902\t902", "Groups:\t902", "CapEff:\t0000000000000000", "NoNewPrivs:\t1", "Seccomp:\t2", "srwxrwx---"):
        check(want in out, f"{want!r} is missing: {out}")
    owner = n.sh("stat -c '%U' /srv/data/.feather/torrents/open/state/settings.json")
    check(owner == "feather-torrents", f"it writes its settings itself: {owner}")
    note("Memory of Transmission at rest", re.search(r"VmRSS:\s*(.*)", out).group(1))
    # The last digit of the flags: 0 is only to read
    out = n.sh("p=$(pidof transmission-daemon); cd /proc/$p/fd; for f in *; do grep -q '^flags:.*0$' ../fdinfo/$f 2> /dev/null || readlink $f; done; true").split("\n")
    own = ("/run/feather/part/torrents/world/", "/run/feather/torrents.logs/log", "socket:", "pipe:", "anon_inode:")
    check(len(out) > 5 and all(x.startswith(own) for x in out), f"open for writing: {out}")
    check("not permitted" in n.ssh("chpst -u nobody ls /srv/data/.feather/torrents 2>&1; chpst -u feather ls /srv/data/.feather/torrents 2>&1").lower() or "denied" in n.ssh("chpst -u feather ls /srv/data/.feather/torrents 2>&1").lower(), "others see the folder of the torrents")

    # A folder with many files, into the standard folder, and the PC opens it
    many = world.add(Torrent("Some songs", [(f"Part {i % 3}/song {i:02} äö.mp3", 30000 + 1111 * i) for i in range(40)] + [("empty.txt", 0)]))
    upload(many)
    until(lambda: one(many)["state"] == "shared", 240, "the first download")
    same(many, "/srv/data/Downloads")
    e = one(many)
    check(e["place"] == "Some songs" and e["percent"] == 100 and e["files"] == 41 and e["until"] > time.time() + 86400, f"{e}")
    check(set(n.sh("find '/srv/data/Downloads/Some songs' -exec stat -c '%U:%G' {} +").split()) == {"feather-files:feather-files"}, "files of another account in the shared folder")
    # As long as it is shared with others it is one file with two names, and needs its space once
    check(set(n.sh("find '/srv/data/Downloads/Some songs' -type f -exec stat -c %h {} +").split()) == {"2"}, "it was copied")
    out = n.smb('get "Some songs/Part 1/song 01 äö.mp3" got.mp3; rename "Some songs/Part 1/song 04 äö.mp3" "Some songs/x.mp3"; del "Some songs/x.mp3"; ls "Some songs/Part 1/*"', share="Downloads")
    check(n.code == 0 and sha(os.path.join(n.work, "got.mp3")) == hashlib.sha256(many.files["Some songs/Part 1/song 01 äö.mp3"]).hexdigest() and "song 04" not in out, f"from the PC: {out}")
    check("Permission denied" in n.ssh("chpst -u feather-torrents sh -c 'echo x >> \"/srv/data/.feather/torrents/open/files/" + many.id + "/Some songs/empty.txt\"' 2>&1"), "the program can still write to finished files")

    # A magnet link, into a folder with rules of its own
    n.sh("mkdir /srv/data/Files/Private; chown feather-files:feather-files /srv/data/Files/Private; chmod 775 /srv/data/Files/Private")
    b.do("folder", "access", "Files", "Private", "nas=write")
    film = world.add(Torrent("Film.2026.mkv", 3_000_000))
    ok(do="add", link=film.magnet(world.tracker), share="Files", path="Private")
    check("already" in ok(do="add", link=film.magnet(world.tracker))[1], "the same link twice")
    until(lambda: one(film)["state"] == "shared", 240, "a magnet link")
    same(film, "/srv/data/Files/Private")

    # The same name again, and nothing is shared afterwards. Our own second name of the file is gone then
    ok(do="set", after="none", up="0", speed="0")
    again = world.add(Torrent("Film.2026.mkv", 2_000_000, content="another one"))
    upload(again, "Files/Private")
    until(lambda: one(again)["state"] == "ready", 240, "a name that is taken")
    check(one(again)["place"] == "Film.2026 (2).mkv", f"{one(again)}")
    same(again, "/srv/data/Files/Private", "Film.2026 (2).mkv")
    until(lambda: n.sh("stat -c %h '/srv/data/Files/Private/Film.2026 (2).mkv'") == "1", 60, "the second name of a file that is not shared any more")

    # Names that lead out, and names that Windows cannot store
    odd = world.add(Torrent("odd", [("../../../../etc/evil", 5000), ("a:b?.txt", 5000), ("aux", 5000), ("end.", 5000)]))
    upload(odd)
    until(lambda: one(odd)["state"] == "ready", 120, "strange names")
    out = n.sh("cd /srv/data/Downloads/odd && find . -type f | sort; find / -name evil -not -path '/proc/*' | grep -v /srv/data/ || true")
    check(out.split() == ["./___/___/___/___/etc/evil", "./_aux", "./a_b_.txt", "./end_"], f"strange names: {out}")

    # The plug is pulled in the moment when the page has said that it was added
    world.speed = 60_000
    just = world.add(Torrent("Just added.bin", 700_000))
    upload(just)
    n.kill()
    start()
    until(lambda: view()["state"] == "on", 240, "after the first power cut")
    world.speed = 0
    until(lambda: one(just)["state"] == "ready", 300, "added right before a power cut")
    same(just, "/srv/data/Downloads")

    # Pause, go, other folder, remove. Half a file never shows up anywhere
    world.speed = 60_000
    slow = world.add(Torrent("Slow one.bin", 4_000_000))
    upload(slow)
    until(lambda: one(slow)["state"] == "loading" and one(slow)["percent"] > 2, 120, "a slow one")
    e = one(slow)
    check(e["down"] > 0 and e["partners"] == 1 and 0 < e["have"] < e["size"] == 4_000_000 and e["place"] is None, f"{e}")
    ok(do="pause", id=slow.id)
    until(lambda: one(slow)["state"] == "paused", 20, "paused")
    ok(do="folder", id=slow.id, share="Files", path="")
    ok(do="go", id=slow.id)
    until(lambda: one(slow)["state"] == "loading", 60, "it goes on")
    gone = world.add(Torrent("Never mind.bin", 2_000_000))
    upload(gone)
    until(lambda: w.loaded(gone) > 1, 120, "another slow one")
    ok(do="remove", id=gone.id, files="yes")
    check(one(gone)["state"] == "not there" and gone.id not in n.sh("find /srv/data -name '*" + gone.id[:16] + "*'"), "something is left of a removed one")
    check("Slow one" not in n.sh("ls /srv/data/Files /srv/data/Downloads"), "half a file in a shared folder")

    # The plug is pulled. It goes on by itself, and ends with the right content
    ids = {x["id"] for x in view()["list"]}
    n.kill()
    # The program cannot be used: the page says so, and still shows what is on the list
    start(trusted=False)
    until(lambda: view()["state"] == "failed", 120, "a part that is refused after a start")
    check({x["id"] for x in view()["list"]} == ids, f"the list without the program: {view()['list']}")
    w.trust()
    until(lambda: view()["state"] == "on", 240, "after a power cut")
    first = one(slow)
    check(first["state"] in ("checking", "loading", "looking", "waiting"), f"after a power cut: {first}")
    world.speed = 0
    until(lambda: one(slow)["state"] == "ready", 300, "it goes on after a power cut")
    check("torrents check" in n.sh("dmesg"), "nothing was checked after the power cut")
    same(slow, "/srv/data/Files")

    # Ready ones: with their files into the recycle bin, and off the list
    ok(do="remove", id=odd.id, files="yes")
    check("odd" not in n.sh("ls /srv/data/Downloads").split() and "/odd/" in n.sh("find '/srv/data/Downloads/Recycle bin' -type f"), "a removed one is not in the recycle bin")
    # The owner has given it another name, and something else has the old one now. That is not ours
    n.sh("cd /srv/data/Downloads && mv 'Just added.bin' Mine.bin && chpst -u feather-files sh -c 'echo precious > \"Just added.bin\"'")
    r = ok(do="remove", id=just.id, files="yes")
    check("something else" in r[1] and n.sh("cat '/srv/data/Downloads/Just added.bin'; ls /srv/data/Downloads/Mine.bin").split("\n")[0] == "precious", f"another file with the same name: {r}")
    # The folder "Files" of these tests was made by hand and has none. Then nothing is deleted for good, and the page says why
    r = ask(do="remove", id=again.id, files="yes")
    check(not r[0] and "no recycle bin" in r[1] and "(2)" in n.sh("ls /srv/data/Files/Private"), f"a folder without a recycle bin: {r}")
    ok(do="clear")
    check({x["id"] for x in view()["list"]} <= {many.id, film.id, early.id}, f"after clearing: {view()['list']}")

    # What it has to refuse
    for f, why in ((dict(do="add", link="http://198.51.100.2/x.torrent"), "a link that is no magnet link"), (dict(do="add", link=film.magnet("x"), share="Files", path="nothing"), "a folder that does not exist"),
                   (dict(do="add", link=film.magnet("x"), share="Nope"), "a shared folder that does not exist"), (dict(do="set", speed="-1"), "a speed below zero")):
        check(not ask(**f)[0], f"accepted: {why}")
    c, j = b.ask("/api/do", [("a", "torrents"), ("a", "forget"), ("a", film.id)])
    check(c == 403, f"the page may use words that are not for it: {c} {j}")

    # A clean restart and the switch. The list is still there, and the disks could be stopped although it was running
    n.reboot()
    start()
    # After a power cut there is "power". What the kernel says at the end does not get through a new start of the emulator
    check(n.sh("cat /run/feather/last-end 2> /dev/null || true") in ("", "clean") and "torrents check" not in n.sh("dmesg"), "the end was not clean")
    until(lambda: view()["state"] == "on", 240, "after a restart")
    ids = {x["id"] for x in view()["list"]}
    ok(do="off")
    until(lambda: not n.ssh("pidof transmission-daemon"), 30, "switched off")
    check(view()["state"] == "off" and "part" not in n.sh("mount | grep /run/feather/part || true"), "it still uses memory")
    ok(do="on")
    until(lambda: view()["state"] == "on" and {x["id"] for x in view()["list"]} == ids, 90, "switched on again")
    # Back to an older system: the part that belongs to it is taken, not the newest one, and an even older one never
    own = n.sh(". /etc/feather-release; echo $VERSION")
    for v in (own, "2026.01.02"):
        open(os.path.join(s.work, "x.part"), "wb").write(torrents_part(s, v))
        n.ssh("cat > /tmp/x.part; /usr/lib/feather/part put torrents /tmp/x.part", data=open(os.path.join(s.work, "x.part"), "rb").read())
        check((n.code == 0) == (v == own), f"part {v} for system {own}: {n.code} {n.err}")
    n.sh("cp '/srv/data/.feather/parts/torrents-2098.01.01.part' /srv/data/.feather/parts/torrents-2099.01.01.part; sv -w 60 restart torrents", seconds=120)
    # While it is unpacked there is none
    until(lambda: n.ssh("cat /run/feather/part/torrents/VERSION") == own, 90, "the wrong one of two parts")
    until(lambda: n.ssh("pidof transmission-daemon") and view()["state"] == "on", 90, "with two parts")
    note("Torrents that were loaded", f"6, {world.sent / 1e6:.0f} MB, from a file, from a magnet link, through a power cut; all bytes right")
    w.end()
    n.sh(f"rm /etc/feather/update.conf /etc/feather/torrents.network; {CTL} torrents off; {KEEP}")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True


@test("Downloads: what was loaded before a power cut is checked to the end, and not loaded again")
def downloads_cut(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads_cut")
    n, world = w.n, w.world
    w.switch_on()
    home = "/srv/data/.feather/torrents/open"

    def off():
        began = time.time()
        w.ok(do="off")
        note("Switching the downloads off", f"{time.time() - began:.1f} s")
        check(time.time() - began < 15 * emu.SLOW, f"switching off took {time.time() - began:.0f} s, somebody waits for himself")
        w.until(lambda: not n.ssh("pidof transmission-daemon"), 60, "switched off")

    # Its first note about a download may be empty after a power cut. What was loaded before is still there
    if s.case("an empty note"):
        note_ = world.add(Torrent("Empty note.bin", 30_000_000))
        world.speed, world.limit = 2_000_000, 21_000_000
        w.upload(note_)
        w.until(lambda: w.loaded(note_) > 50, 200, "it does not load")
        off()
        there = world.sent / len(note_.data)
        check(0.5 <= there < 0.95, f"{there:.0%} was loaded before the power cut, this proves nothing")
        n.sh(f": > {home}/state/resume/{note_.id}.resume; echo yes > {home}/running; sync")
        before, world.speed, world.limit = world.sent, 0, None
        w.ok(do="on")
        # As on a slow computer: Transmission runs for a while before featherd looks at it. Nothing may be loaded in that time
        n.sh("kill -STOP $(pidof featherd)")
        began = n.wait(lambda: n.ssh("pidof transmission-daemon"), 90, 1)
        time.sleep(15)
        early = world.sent - before
        n.sh("kill -CONT $(pidof featherd)")
        check(began and not early, f"{early} bytes were loaded before anybody looked at what is there")
        w.until(lambda: w.one(note_)["state"] == "shared", 300, "it does not go on with an empty note")
        again = (world.sent - before) / len(note_.data)
        check(again < 1.1 - there, f"{again:.0%} was loaded, although {there:.0%} was there")
        w.same(note_, "/srv/data/Downloads")
        note("After a power cut with an empty note", f"{there:.0%} was there, {again:.0%} was loaded")

    # A check that does not come to its end is still due after the next start, however clean the end in between was
    if s.case("a check that does not come to its end"):
        t = world.add(Torrent("Long check.bin", 200_000_000))
        world.speed, world.limit = 8_000_000, world.sent + 140_000_000
        w.upload(t)
        w.until(lambda: w.loaded(t) > 60, 400, "it does not load")
        n.sh("sync")
        n.kill()
        w.start()
        check(n.wait(lambda: w.one(t)["state"] == "checking", 120, 0.3), f"no check after the power cut: {w.one(t)}")
        off()
        check('"check":true' in n.sh(f"cat {home}/list") and n.sh(f"cat {home}/running") == "no", "the check was over too soon, or nobody knows of it")
        # A block that has never reached the disk: zeros, and the file has its old time
        done = n.sh(f"""cd {home}/files/{t.id}; f=$(ls); d=$(stat -c %Y "$f")
            for i in $(seq 100 40 2900); do
                [ "$(dd if="$f" bs=64k skip=$i count=1 2> /dev/null | tr -d '\\0' | head -c 1 | wc -c)" = 1 ] || continue
                dd if=/dev/zero of="$f" bs=64k seek=$i count=1 conv=notrunc 2> /dev/null; touch -d "@$d" "$f"; echo "$i"; break
            done; sync""")
        check(done.isdigit(), f"no block to damage: {done!r}")
        n.reboot()
        w.start()
        w.ok(do="on")
        world.speed, world.limit = 0, None
        w.until(lambda: w.one(t)["state"] == "shared", 600, "it does not end after a check that was interrupted")
        w.same(t, "/srv/data/Downloads")
        note("A damaged block, and a restart in the middle of the check", "found and loaded again")
    w.end()


def lies_at(w, t, disk):
    """The sector where this file of one piece begins. Only answers that were given are on the disk"""
    at = [x for i, x in w.world.given if i == t.id]
    first = {find(disk, t.data[x:x + 64]) - x // 512 for x in (min(at), max(at), at[len(at) // 2])}
    check(len(first) == 1, f"the file lies in several places: {first}")
    return first.pop()


@test("Downloads: the last disk refuses one single block, and nobody calls it ready")
def downloads_lost(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads_lost", odd=True)
    n, world = w.n, w.world
    w.switch_on()
    n.sh("echo idle > /sys/block/md0/md/sync_action")
    check(n.wait(lambda: s.status()["action"] == "idle", 900, 3), "the mirror did not finish copying")
    n.fault(0, fail=True)
    n.sh("echo x > /srv/data/Files/x; sync")
    check(n.wait(lambda: s.status()["missing"] == 1, 120, 3), f"the failed disk is not out: {s.status()}")
    t = world.add(Torrent("One block.bin", 24_000_000))
    world.speed, world.limit = 2_000_000, 8_000_000
    w.upload(t)
    w.until(lambda: world.sent >= world.limit, 200, "it does not load")
    time.sleep(5)
    n.sh("sync")
    first, given = lies_at(w, t, s.b), {x for i, x in world.given if i == t.id}
    miss = next(x for x in range(5 << 20, len(t.data), 64 << 10) if not any(y in given for y in range(x, x + (64 << 10), 16 << 10)))
    n.fault(1, bad_write=[[first + miss // 512 + 16, 8]])
    # The kernel tells about it only once, and somebody else is always quicker
    n.sh(f"""(cd /srv/data/.feather/torrents/open/files/{t.id}; while :; do dd if=/dev/null of="$(ls)" conv=notrunc,fsync || echo "$?" >> /tmp/heard; sleep 0.1; done) > /dev/null 2>&1 < /dev/null &""")
    world.speed, world.limit = 0, None
    seen, end = [], time.time() + 90
    while time.time() < end:
        e = w.one(t)
        if [e["state"], e["error"]] not in seen:
            seen.append([e["state"], e["error"]])
        check(e["state"] not in ("ready", "shared"), f"ready, and the disk has refused a part of it: {seen}")
        time.sleep(0.5)
    check(n.ssh("cat /tmp/heard"), "nobody else has heard of it")
    # With luck the file system can still write down why. If its journal was busy with the same file it has stopped, and the page says that
    # nothing can be saved any more. Both times it is a problem, and "not safe"
    check(any(x[0] == "problem" and ("disk did not take it" in x[1] or "not safe on the disk yet" in x[1]) for x in seen), f"the page does not say it: {seen}")
    n.fault(1)
    n.ssh("reboot", seconds=30)
    if n.ended(300) is None:
        raise Failed("no restart: " + n.console()[-800:])
    w.start()
    w.until(lambda: w.one(t)["state"] in ("ready", "shared"), 400, "it does not go on with a good disk")
    n.sh("echo 3 > /proc/sys/vm/drop_caches")
    w.same(t, "/srv/data/Downloads")
    note("The last disk has refused one block", " -> ".join(x[0] for x in seen) + ", after a restart complete and right")
    w.end()


@test("Downloads: the plug is pulled while one is handed over: it is there once, and complete")
def downloads_twice(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads_twice")
    n, world = w.n, w.world
    w.switch_on()
    home = "/srv/data/.feather/torrents/open"

    def busy_when(what):
        """As soon as `what` is true, another change keeps the lock for a while: it looks at disks that take their time"""
        n.sh(f"""cd /usr/lib/feather; mv disks disks.real; printf '#!/bin/sh\\nsleep 50\\n' > disks; chmod 755 disks
            (until {what}; do sleep 0.1; done; ./feather-ctl disks scan) > /dev/null 2>&1 < /dev/null &""")

    # Each of the four cases begins with a NAS that has the downloads switched on
    inside = lambda: sorted(x for x in n.sh("ls -A /srv/data/Downloads").split("\n") if x != "Recycle bin")

    # It gets its name in the folder, and that cannot be written down
    if s.case("many files"):
        many = world.add(Torrent("Many files", [(f"{i:04}.txt", 700 + i) for i in range(300)]))
        busy_when(f"grep -q taken {home}/list")
        w.upload(many)
        w.until(lambda: "taken" in n.sh(f"cat {home}/list"), 200, "it is not handed over")
        time.sleep(20)
        n.kill()
        w.start()
        w.until(lambda: w.one(many)["state"] in ("ready", "shared"), 300, "it does not get into its folder")
        time.sleep(10)
        check(inside() == ["Many files"], f"not exactly once: {inside()} " + n.ssh(f"date; cat {home}/list; cd /srv/data/Downloads; stat -c '%n %i %h %u %s %y %z' */0000.txt */0299.txt {home}/files/*/*/0000.txt; ls 'Left from a download' | wc -l"))
        w.same(many, "/srv/data/Downloads")

    # Its files have their new owner already, and one block of them has never reached the disks
    if s.case("a block that is missing"):
        t = world.add(Torrent("Handed over.bin", 24_000_000))
        file = f"{home}/files/{t.id}/Handed over.bin"
        busy_when(f"[ \"$(stat -c %U '{file}' 2> /dev/null)\" = feather-files ]")
        # As long as somebody has it open, the NAS waits, right after the change of the owner
        n.sh(f"""(until f=$(ls '{file}'*); do sleep 0.1; done; exec 9<> "$f"; sleep 100) > /dev/null 2>&1 < /dev/null &""")
        w.upload(t)
        w.until(lambda: "feather-files" in n.ssh(f"stat -c %U '{file}'"), 200, "it is not handed over")
        time.sleep(8)
        n.sh("sync")
        check('"taken"' not in n.sh(f"cat {home}/list"), "the hand-over was too quick for this test")
        n.kill()
        for d in (s.a, s.b):
            d.write(lies_at(w, t, d) + (10 << 20) // 512, bytes(64 << 10))
        w.start()
        w.until(lambda: w.one(t)["state"] in ("ready", "shared"), 300, "a block that is missing is not loaded again")
        w.same(t, "/srv/data/Downloads")

    # One file has the name that others give to a half one of the other
    if s.case("names like those of half files"):
        twins = world.add(Torrent("Twins", [("x", 100_000), ("x.part", 90_000), ("y.part", 80_000), ("y", 70_000)]))
        w.upload(twins)
        w.until(lambda: w.one(twins)["state"] == "shared", 120, "it is not ready")
        w.same(twins, "/srv/data/Downloads")
        check(inside() == ["Handed over.bin"] * ("a block that is missing" in s.did) + ["Many files"] * ("many files" in s.did) + ["Twins"], f"{inside()}")

    # It has its name, that is not in the list yet, and the power fails. Before the downloads go on, the owner deletes the folder for good
    # and makes a new one, which gets the same number on the disk. That one is his
    if s.case("a folder of the owner"):
        w.ok(do="set", after="none")
        album = world.add(Torrent("Album", [("1.jpg", 90_000), ("2.jpg", 70_000)]))
        w.upload(album)
        own = f"{home}/files/{album.id}"
        w.until(lambda: w.one(album)["state"] == "ready" and not n.ssh(f"ls {own}"), 200, "ready, and no longer shared")
        w.same(album, "/srv/data/Downloads")
        w.ok(do="remove", id=album.id, files="yes")
        w.ok(do="set", after="long")
        w.upload(album)
        w.until(lambda: w.one(album)["state"] == "shared", 200, "the same once more")
        w.ok(do="off")
        w.until(lambda: not n.ssh("pidof transmission-daemon"), 60, "switched off")
        n.sh(f"""sed -i 's/\\("id":"{album.id}"[^}}]*"stage":"\\)ready/\\1taken/' {home}/list; grep -q taken {home}/list; sync""")
        n.kill()
        w.start()
        n.sh("""cd /srv/data/Downloads; old=$(ls -di Album | awk '{print $1}'); rm -r Album
            for i in $(seq 200); do mkdir "new $i"; [ "$(ls -di "new $i" | awk '{print $1}')" != "$old" ] || { mv "new $i" "My photos"; break; }; done
            rmdir new* 2> /dev/null; echo mine > "My photos/me.jpg"; sync""")
        w.ok(do="set", after="none")
        w.ok(do="on")
        w.until(lambda: w.one(album)["state"] == "problem", 200, "the folder of the owner was taken for the download")
        e = w.one(album)
        check("moved or deleted" in e["error"] and e["name"] == "Album" and n.sh(f"ls {own}/Album"), f"{e}")
        w.ok(do="folder", id=album.id, share="Downloads", path="")
        w.until(lambda: w.one(album)["state"] == "ready", 200, "not again after the owner has chosen")
        w.same(album, "/srv/data/Downloads")
        w.ok(do="remove", id=album.id, files="yes")
        check(n.sh("cat '/srv/data/Downloads/My photos/me.jpg'") == "mine" and "Album" not in inside(), f"what belongs to the owner: {inside()}")

    note("The plug pulled during the hand-over", "each is there once, and a block that was missing is loaded again")
    w.end()


@test("Downloads: a disk that gets full, and goes on when there is room")
def downloads_full(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads_full")
    n, world = w.n, w.world
    w.switch_on()
    free = lambda: int(n.sh("df -k /srv/data | awk 'NR == 2{print $4}'")) << 10
    # Somebody else fills the disk while it loads: first below the 5 GB that stay free for people, then to the last byte
    world.speed = 100_000
    t = world.add(Torrent("While it gets full.bin", 12_000_000))
    w.upload(t)
    w.until(lambda: w.one(t)["state"] == "loading" and w.one(t)["percent"] > 2, 120, "it does not begin")
    n.sh(f"fallocate -l {free() - 4_500_000_000} /srv/data/Files/a.fill; sync", seconds=300)
    w.until(lambda: w.view()["state"] == "full", 60, "nobody sees that less than 5 GB are free")
    v = w.view()
    check(v["text"] == "It goes on by itself when there is room.", f"{v}")  # the page says itself that less than 5 GB are free
    w.until(lambda: w.view()["down"] == 0, 90, "it goes on loading")
    before = world.sent
    time.sleep(20)
    check(world.sent - before <= 256 << 10, f"{world.sent - before} bytes came although the disk is nearly full")
    note("Bytes that still came in 20 s with less than 5 GB free", world.sent - before)
    n.sh("rm /srv/data/Files/a.fill; sync")
    w.until(lambda: w.view()["state"] == "on" and w.one(t)["state"] == "loading", 200, "it does not go on when there is room")
    # Faster than anybody can look: there is nothing left at all
    n.sh(f"fallocate -l {free() - 1_000_000} /srv/data/Files/b.fill; chpst -u feather-files dd if=/dev/zero of=/srv/data/Files/c.fill bs=64k 2> /dev/null; sync", seconds=300)
    world.speed = 0
    w.until(lambda: w.one(t)["state"] == "problem" or w.view()["state"] == "full", 120, "a disk without room")
    time.sleep(20)
    e = w.one(t)
    check(e["state"] != "ready" and e["state"] != "shared" and "While" not in n.sh("ls /srv/data/Downloads"), f"ready without room: {e}")
    note("With no room at all", f"{w.view()['state']}, the download: {e['state']} {e['error']}")
    out = n.smb("ls; mkdir can; rmdir can")
    check(n.code == 0, f"the folders with a full disk: {out}")
    n.sh("rm /srv/data/Files/[bc].fill; sync")
    t0 = time.time()
    # What had no room is tried again after 10 minutes at the latest
    w.until(lambda: w.one(t)["state"] == "shared", 900, "it does not end when there is room again")
    note("From the room to the finished file", f"{time.time() - t0:.0f} s, emulator")
    w.same(t, "/srv/data/Downloads")
    w.end()


@test("Downloads: one disk fails, then the last one refuses to be written")
def downloads_disk(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads_disk", odd=True)
    n, world = w.n, w.world
    w.switch_on()
    # The test of the copy is another one: both disks must be alike before one goes
    n.sh("echo idle > /sys/block/md0/md/sync_action")
    check(n.wait(lambda: s.status()["action"] == "idle", 900, 3), "the mirror did not finish copying")
    world.speed = 60_000
    t, u = world.add(Torrent("One disk is enough.bin", 3_000_000)), world.add(Torrent("Nobody takes it.bin", 12_000_000))
    w.upload(t)
    w.until(lambda: w.one(t)["state"] == "loading" and w.one(t)["percent"] > 2, 120, "it does not begin")
    n.fault(0, fail=True)
    check(n.wait(lambda: s.status()["missing"] == 1, 120, 3), f"the failed disk is not out: {s.status()}")
    w.until(lambda: w.one(t)["state"] == "shared", 300, "with one disk")
    n.sh("echo 3 > /proc/sys/vm/drop_caches")
    w.same(t, "/srv/data/Downloads")
    # Now nothing can be written any more. It must not say "ready", and everything else has to stay alive
    w.upload(u)
    w.until(lambda: w.one(u)["state"] == "loading" and w.one(u)["percent"] > 2, 120, "the second one does not begin")
    n.fault(1, bad_write=[[0, 1 << 40]])
    world.speed = 0
    check(n.wait(lambda: "readonly:" in alerts(n), 240, 3), f"no message: {alerts(n)} {n.sh('dmesg | tail -20')}")
    time.sleep(40)
    e = w.one(u)
    check(e["state"] not in ("ready", "shared"), f"ready on a disk that takes nothing: {e}")
    said = n.sh("dmesg | grep -c 'download was not taken\\|stays outside\\|has stopped a download' || true")
    note("The last disk refuses to be written", f"{w.view()['state']}, the download: {e['state']} {e['error']}, {said} lines in the log")
    check(sha_of(n, "/srv/data/Downloads/One disk is enough.bin") == hashlib.sha256(t.data).hexdigest(), "what was there before cannot be read any more")
    # The disk takes everything again after a restart. The download goes on, and what it had is checked first
    n.fault(1)
    n.ssh("reboot", seconds=30)
    if n.ended(300) is None:
        raise Failed("no restart: " + n.console()[-800:])
    w.start()
    w.until(lambda: w.view()["state"] == "on", 240, "after the restart")
    if w.one(u)["state"] == "problem":
        w.ok(do="go", id=u.id)
    w.until(lambda: w.one(u)["state"] == "shared", 400, "it does not go on after the restart")
    w.same(u, "/srv/data/Downloads")
    w.end()


def sha_of(n, path):
    return n.sh(f"sha256sum '{path}'").split()[0]


@test("Downloads: 300 torrents, and the memory of the NAS")
def downloads_many(s):
    if not os.environ.get("TORRENTS_IMAGE"):
        note("Downloads", "SKIPPED, no part (TORRENTS_IMAGE)")
        return
    from swarm import Torrent
    w = Loads(s, "downloads_many")
    n, world = w.n, w.world
    w.switch_on()
    memory = lambda: {k: int(v) for k, v in re.findall(r"^(MemAvailable|VmRSS|VmHWM|VmSize):\s+(\d+) kB", n.sh("cat /proc/meminfo /proc/$(pidof transmission-daemon)/status"), re.M)}
    note("Memory before", f"{memory()}")
    # As from a real page: each has a few files, and nearly all of them have nobody who loads them. 5 load at the same time, and their
    # partner is slow, so that all others wait
    world.speed = 20_000
    all_ = [world.add(Torrent(f"Number {i:03}", [(f"file {k}.bin", 40_000) for k in range(5)])) for i in range(300)]
    t0, refused = time.time(), []
    for t in all_:
        try:
            w.upload(t)
        except urllib.error.HTTPError as e:
            refused.append(json.loads(e.read())["text"])
    check(len(refused) == 100 and all("There are 200 downloads on the list" in x for x in refused), f"{len(refused)} refused: {set(refused)}")
    note("300 torrents added", f"200 are on the list, 100 were refused with a sentence, {time.time() - t0:.0f} s, emulator")
    check(len(w.view()["list"]) == 200, "not 200 on the list")
    m = memory()
    note("Memory with 200 torrents, 256 MB in the emulator", f"{m}")
    check(m["VmRSS"] < 64 << 10 and m["MemAvailable"] > 60 << 10, f"too much memory: {m}")
    t0 = time.time()
    w.view()
    note("One look at the list of 200", f"{time.time() - t0:.1f} s, emulator")
    # The rest of the NAS goes on meanwhile
    want = rnd_file(os.path.join(n.work, "big.bin"), 64 << 20, 7)
    out = n.smb("put big.bin; get big.bin back.bin")
    check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"a copy beside 200 torrents: {out}")
    world.speed = 0
    ready = lambda: sum(x["state"] in ("ready", "shared") for x in w.view()["list"])
    t0, got = time.time(), 0
    w.until(lambda: ready() >= 40, 900, "40 of them")
    got = ready()
    note("Small torrents that got ready", f"{got} in {time.time() - t0:.0f} s, emulator")
    m = memory()
    note("Memory while many get ready", f"{m}")
    check(m["VmHWM"] < 96 << 10 and m["MemAvailable"] > 60 << 10, f"too much memory: {m}")
    done = {x["id"] for x in w.view()["list"] if x["state"] in ("ready", "shared")}
    for t in [t for t in all_ if t.id in done][:10]:
        check(sha_of(n, f"/srv/data/Downloads/{t.name}/file 3.bin") == hashlib.sha256(t.files[f"{t.name}/file 3.bin"]).hexdigest(), f"{t.name} is wrong")
    check("Out of memory" not in n.sh("dmesg") and "oom" not in n.sh("dmesg").lower(), "the NAS ran out of memory")
    # All of them are there again after a restart, without a check of everything
    n.reboot()
    w.start()
    w.until(lambda: w.view()["state"] == "on" and len(w.view()["list"]) == 200, 300, "after a restart")
    w.end()


class Tailnet:
    """A made-up tailnet on this computer: a server, a relay, and the device "phone", from which somebody comes to the NAS. See parts/tailscale/README.md"""
    def __init__(self, s):
        program = os.path.join(os.path.dirname(os.environ["TAILSCALE_IMAGE"]), f"tailscale-world-{os.uname().machine}")
        os.chmod(program, 0o755)  # what comes from another job of GitHub has lost it
        self.p = subprocess.Popen([program, "-listen", "127.0.0.1", "-nas", "10.0.2.2"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=dict(os.environ, TMPDIR=s.work))
        j = json.loads(self.p.stdout.readline())
        self.server, self.api = j["server"], j["api"]

    def ask(self, what, **o):
        q = urllib.request.Request(f"{self.api}/{what}", json.dumps(o).encode(), {"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=90) as r:
            return json.load(r)

    def end(self):
        self.p.stdin.close()
        self.p.wait(30)


@test("Tailscale: from the switch on the page to a folder that is opened from outside, with a tailnet of our own")
def tailscale(s):
    if not os.environ.get("TAILSCALE_IMAGE"):
        note("Tailscale", "SKIPPED, no part (TAILSCALE_IMAGE)")
        return
    import http.server
    n, net, offer = s.mirror(), Tailnet(s), {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            d = offer.get(self.path)
            self.send_response(200 if d else 404)
            self.send_header("Content-Length", str(len(d or b"")))
            self.end_headers()
            self.wfile.write(d or b"")

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    n.sh(f"echo 'url = http://10.0.2.2:{srv.server_port}/feathernas.img' > /etc/feather/update.conf; {KEEP}")
    n.reboot()
    s.again([s.a, s.b], neighbour=False, host=True)
    n.is_mirror = False  # the others want one of their own afterwards
    b = Browser(n)
    code = re.search(r"[a-z2-9]{4}(-?[a-z2-9]{4}){3}", n.sh(CTL + "admin code")).group(0)
    c, j = b.ask("/api/claim", [("name", "nas"), ("password", PW), ("code", code)])
    check(c == 200, f"login: {c} {j}")
    b.do("setup", "finish")
    view = lambda: b.ask("/api/live")[1]["tailscale"]

    how = lambda: n.ssh("cat /run/feather/tailscale.json; dmesg | grep -v Pubkey | tail -60; ps | grep -i tailscale; ls -laR /run/feather/part | head -30; nft list table ip tailscale; "
                        "netstat -tn; cat /proc/net/dev; free")

    def until(state, seconds, why, more=lambda j: True):
        end = n.wait(lambda: (lambda j: j["state"] == state and more(j) and j)(view()), seconds, 2)
        check(end, f"{why}: {view()} {how()}")
        return end

    def reached(why):
        """The first packets need their time: both sides have to find the relay, and agree on keys"""
        check(n.wait(lambda: net.ask("try", name=name, proto="tcp", port=445)["result"] == "open", 120, 2), f"{why}: {view()} {net.ask('path', name=name)} {how()}")

    def stays():
        """Its service starts it again, so nobody would notice"""
        log = n.sh("dmesg | grep -i tailscale || true")
        check("The program for Tailscale" not in log and "panic" not in log, f"the program has ended by itself: {log}")
    gone = lambda: n.sh("ls -d /sys/class/net/tailscale0 /run/feather/part/tailscale/VERSION 2> /dev/null; nft list tables | grep tailscale; pidof tailscale; true")
    tun = n.sh("ls /dev/net/tun; grep -c ' tun$' /proc/misc; true").split()
    check(tun == ["/dev/net/tun", "1"], f"the kernel has no TUN device: {tun}")

    # Off, as on a new NAS: nothing of it is there, and nothing has been loaded
    check((view()["on"], view()["says"]) == (False, "Off") and not gone(), f"before: {view()} {gone()}")
    # With the free pages that the kernel keeps for its next work. They are in no line of meminfo
    free = lambda: int(n.sh("sync; echo 3 > /proc/sys/vm/drop_caches; sleep 2; awk '/^MemAvailable/ { m += $2 } $1 == \"count:\" { m += 4 * $2 } END { print m }' /proc/meminfo /proc/zoneinfo"))
    # The page does not choose the server. With root one can
    check(not b.ask("/api/do", [("a", x) for x in ("tailscale", "server", net.server)])[1]["ok"], "the page can choose the server")
    n.sh(CTL + f"tailscale server {net.server}")
    # Signed by somebody else, then an old one, then the real one. It tries again by itself
    offer["/feathernas-tailscale.part"] = signed_part(s, "tailscale", "2098.01.01")
    n.sh(f"echo {'0' * 64} > /etc/feather-update.pub")
    b.do("tailscale", "on")
    until("failed", 120, "a part with a wrong signature", lambda j: "not from featherNAS" in j["text"])
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub")
    offer["/feathernas-tailscale.part"] = signed_part(s, "tailscale", "2026.01.01")
    b.do("tailscale", "on")
    until("failed", 120, "an old part", lambda j: "older than this system" in j["text"])
    offer["/feathernas-tailscale.part"] = signed_part(s, "tailscale", "2098.01.01")
    # Everything of this tailnet is at home, where the program may speak with nobody but the server. On the internet nothing is in the way of the relay
    relay = lambda: n.sh("for i in $(seq 100); do nft insert rule ip tailscale program ip daddr 10.0.2.2 accept 2> /dev/null && exit; sleep 1; done; exit 1", seconds=150)
    t0 = time.time()
    b.do("tailscale", "on")
    relay()
    j = until("login", 240, "a link to sign in", lambda j: j["url"])
    note("Tailscale: from the switch to the link", f"{time.time() - t0:.0f} s, emulator")
    check(j["url"].startswith(net.server + "/"), f"the link leads to {j['url']}")
    check(net.ask("open", url=j["url"])["ok"], "nobody can sign in")
    j = until("connected", 120, "after signing in", lambda j: j["online"])
    name, address = j["name"].split(".")[0], j["address"]
    check(j["says"] == "Connected" and not j["url"] and not j["worry"] and address.startswith("100."), f"connected: {j}")
    check(n.sh("hostname").lower() == name, f"its name there is {j['name']}")

    # What the program may do: nothing
    out = n.sh("p=$(pidof tailscale); grep -E '^(Uid|Gid|Groups|CapEff|CapPrm|NoNewPrivs|Seccomp|VmRSS|Threads)' /proc/$p/status; readlink /proc/$p/root; cat /proc/$p/oom_score_adj; cut -d' ' -f19 /proc/$p/stat")
    for want in ("Uid:\t905\t905\t905\t905", "Gid:\t905\t905\t905\t905", "CapEff:\t0000000000000000", "CapPrm:\t0000000000000000", "NoNewPrivs:\t1", "Seccomp:\t2", "Seccomp_filters:\t2", "/run/feather/part/tailscale/world", "\n700\n10"):
        check(want in out, f"{want!r} is missing: {out}")
    note("Tailscale: memory of its program", re.search(r"VmRSS:\s*(.*)", out).group(1))

    # From outside only these three ports, and no others
    reached("nobody gets in")
    want = {"22": "open", "80": "open", "445": "open", "53": "silent", "111": "silent", "5353": "silent", "8080": "silent"}
    seen = {p: net.ask("try", name=name, proto="tcp", port=int(p))["result"] for p in want}
    check(seen == want, f"ports: {seen}")

    # The folders from outside: what goes in comes out again, and the file server takes it for the same person
    far = {p: net.ask("forward", name=name, port=p)["port"] for p in (80, 445)}
    what = rnd_file(os.path.join(n.work, "far.bin"), 3 << 20, 905)

    def smb(commands, user="nas%" + PW):  # with more than 20 s for each answer, see Copy in emu.py
        r = subprocess.run(["smbclient", "//127.0.0.1/Files", "-p", str(far[445]), "-U", user, "-m", "SMB3", "--client-protection=sign", "-t", "300", "-c", commands],
                           cwd=n.work, capture_output=True, text=True, timeout=600 * emu.SLOW)
        return r.returncode, r.stdout + r.stderr
    code, out = smb("put far.bin; get far.bin back.bin; ls")
    check(code == 0 and sha(os.path.join(n.work, "back.bin")) == what, f"a file through the tailnet: {out}")
    code, out = smb("ls", "nas%wrong")
    check(code != 0 and "LOGON_FAILURE" in out, f"a wrong password from outside: {out}")
    check(n.sh("sha256sum /srv/data/Files/far.bin").split()[0] == what, "on the disk it is another file")
    n.smb("del far.bin")

    # The page from outside, by its address and its name there. Any other name is refused: a page of a stranger could have it
    def page(host, path="/api/hello"):
        c = http.client.HTTPConnection("127.0.0.1", far[80], timeout=120)
        c.request("GET", path, headers={"Host": host})
        r = c.getresponse()
        return r.status, r.read()
    for host in (address, j["name"], name):
        code, text = page(host)
        check(code == 200 and json.loads(text)["phase"] == "ready" and "10.0.2" not in text.decode(), f"the page as {host}: {code} {text[:300]}")
    code, text = page("evil.example")
    check(code != 200 and b"phase" not in text, f"the page under a strange name: {code} {text[:200]}")
    check(page(address, "/api/live")[0] == 401, "the numbers of the NAS without a login")

    stays()

    # The plug is pulled. Nobody has to sign in again, and everything of it is as before. The part lies on the disks
    offer.clear()
    n.sh("sync")
    n.kill()
    s.again([s.a, s.b], neighbour=False, host=True)
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub")  # after a start it knows only the real one
    b = Browser(n)
    c, k = b.ask("/api/login", [("name", "nas"), ("password", PW)])
    check(c == 200, f"login after a start: {c} {k}")
    b.do("tailscale", "on")  # "Try again", or it waits longer and longer for a part that it can take
    relay()
    k = until("connected", 300, "after a power cut", lambda j: j["online"])
    check((k["address"], k["name"]) == (address, j["name"]), f"after a power cut it is another device: {k}, before {j}")
    reached("nobody gets in after a power cut")
    alerts = n.sh("ls /run/feather/alerts")
    check("tailscale" not in alerts, f"alerts: {alerts}")

    # Off and on again is no new sign-in either. Out is
    b.do("tailscale", "off")
    check(n.wait(lambda: view()["says"] == "Off" and not gone(), 30), f"after switching it off: {view()} {gone()}")
    off = free()
    b.do("tailscale", "on")
    relay()
    check(until("connected", 300, "on again", lambda j: j["online"])["address"] == address, "on again with another address")
    reached("nobody gets in after off and on")
    b.do("tailscale", "out")
    check(n.wait(lambda: view()["says"] == "Off" and not gone(), 60), f"after signing out: {view()} {gone()}")
    again = free()
    note("Tailscale: memory that is free after it was off once, and twice", f"{off >> 10} MB, {again >> 10} MB")
    check(again > off - (8 << 10), f"it does not give its memory back: {off} kB, then {again} kB")
    left = [x["state"] for x in net.ask("nodes")["nodes"] if x["name"].startswith(name)]
    check(left == ["out"], f"the server still knows it as {left}")
    stays()
    log = n.sh("dmesg | grep -i 'tailscale' || true")
    check(address not in log and "10.0.2.2" not in log and j["name"] not in log, f"private things in the log: {log}")
    srv.shutdown()
    net.end()


# --- docs/install.md from step 10 on, the way a person goes: the page, the button, the plug ---

def sign_in(n, phase="ready"):
    b = Browser(n)
    code, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
    check(code == 200 and j.get("ok"), f"login: {code} {j}")
    check(b.ask("/api/hello")[1]["phase"] == phase, f"{b.ask('/api/hello')}")
    return b


def first_steps(s, n, disks):
    """Steps 10 and 11: the first start, the login and the button. Then switched off and on, and unplugged, before anything is erased"""
    before = [d.read(2120580, 4096) for d in disks]
    check(n.start(disks=disks, neighbour=False, host=True) == "a", "boot loader")
    check(n.wait(lambda: n.pic.last("status") == "status-green-1hz", 300), f"light: {n.pic.last('status')}; {s.why()}")
    b = browser_claim(n, by_button=True)
    check(n.wait(lambda: n.pic.last("status") == "status-green", 60), f"no steady light after the button: {n.pic.last('status')}")
    b.do("power", "off")
    check(n.ended() == "off", "did not switch off")
    for plug in (False, True):
        s.again(disks, neighbour=False, host=True)
        check(n.wait(lambda: n.pic.last("status") == "status-green", 60), f"no steady light by itself: {n.pic.last('status')}")
        b = sign_in(n, "setup")
        if not plug:
            n.kill()
    check(before == [d.read(2120580, 4096) for d in disks], "something behind the boot area was changed before the setup")
    return b


def first_file(n):
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 5 << 20, 7)
    out = n.smb("put src.bin first.bin", user=f"robin%{PW}", share="Our photos")
    check(n.code == 0, f"the first file: {out}")

    def there():
        out = n.smb("get first.bin back.bin", user=f"robin%{PW}", share="Our photos")
        check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"the first file is not what it was: {out}")
    there()
    return there


def whole_way(s, name, sizes, way, release):
    """From the first start to the way back to the version before. Returns the disks and a check of the first file"""
    import http.server
    n = s.fresh(name)
    disks = [s.disk(f"{x}.img", size=g << 30) for x, g in zip("ab", sizes)]
    for d in disks:
        d.make_area(s.image, "a", s.seed())
    b = first_steps(s, n, disks)
    b, _ = browser_disks(n, b, ["sda", "sdb"][:len(disks)], way)
    there = first_file(n)
    # An update, as the page offers it, and its name
    data = make_update(s, s.image, "2099.03.01.905", release=release)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass  # "check" only wants the beginning

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # The image trusts only the owner's key, and asks GitHub
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} >> /etc/feather-update.pub; echo 'url = http://10.0.2.2:{srv.server_port}/f.img' > /etc/feather/update.conf; {KEEP}")
    b.do("updates", "check")
    news = lambda: b.ask("/api/state")[1]["update"] or {}  # nothing before the first look
    check(n.wait(lambda: news().get("version") == "2099.03.01.905", 60, 2), f"the page offers no update: {news()} {n.ssh('dmesg | tail -5')}")
    check(news()["release"] == release, f"name of the release: {news()}")
    # The answer is there a moment before the look for updates has ended. A person sees that, and needs longer for the next click
    check(n.wait(lambda: (b.ask("/api/live")[1].get("job") or {}).get("state") == "done", 30, 1), f"the look for updates does not end: {b.ask('/api/live')[1].get('job')}")
    b.do("updates", "install")
    check(n.ended(400) == "reset", f"no restart into the new version: {n.console()[-500:]}")
    srv.shutdown()
    status = lambda: json.loads(n.sh("/usr/lib/feather/update status"))
    for again in (False, True):
        s.again(disks, neighbour=False, host=True)
        check(status()["slot"] == "b" and status()["state"] == "good", f"after the update: {status()}")
        b = sign_in(n)
        there()
        if not again:
            b.do("power", "restart")
            check(n.ended() == "reset", "restart from the page")
    b.do("updates", "undo")
    check(n.ended() == "reset", "no restart into the version before")
    s.again(disks, neighbour=False, host=True)
    check(status()["slot"] == "a" and status()["state"] == "good", f"back to the version before: {status()}")
    sign_in(n)
    there()
    return disks, there


@test("The whole way of the guide with one disk: button, restarts, setup, first file, update, back. Then a QNAP disk next to it")
def install_one(s):
    disks, there = whole_way(s, "installone", [3], "single", "v1.0.0")
    n = s.nas
    check(s.status()["mode"] == "single", f"{s.status()}")
    # Never do this on a real NAS: if QTS starts, it erases ours. Our own system must leave both alone
    n.sh("poweroff")
    check(n.ended() == "off", "did not switch off")
    qnap = s.disk("qnap.img")
    qnap.make_area()
    qnap.write(emu.L["AREA_LBA"], bytes(512))  # a disk that featherNAS has never seen
    before = qnap.digest()
    s.again([disks[0], qnap])
    b = sign_in(n)
    there()
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check([x["state"] for x in d["disks"]] == ["member", "foreign"] and d["modes"] == [], f"{d}")
    b.do("power", "off")
    check(n.ended() == "off", "did not switch off")
    check(before == qnap.digest(), "the QNAP disk was written without a question")


@test("The whole way of the guide with two disks of different size")
def install_unequal(s):
    disks, _ = whole_way(s, "installunequal", [5, 3], "safe", "v1.0.0-beta.2")
    n = s.nas
    size = [int(x) for x in n.sh("cat /sys/block/sda/sda2/size /sys/block/sdb/sdb2/size").split()]
    check(size[0] == size[1] < 2 << 21 and s.status()["mode"] == "mirror" and s.status()["missing"] == 0, f"a mirror as large as the smaller disk: {size} {s.status()}")
    s.synced()


def guide_scripts(s, n, write=True):
    """"Installed before" in the guide, with the real scripts of boot/qts/. They run in our own system instead of QTS's, on the same disks.
    The flash memory is a file with one of our settings in it: that is how the script sees that step 8 was done"""
    boot = os.path.join(HERE, "..", "boot")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for f in glob.glob(f"{boot}/qts/*.sh") + [f"{boot}/common/area.sh", f"{boot}/layout.conf"]:
            t.add(f, os.path.basename(f))
        i = tarfile.TarInfo("image")
        i.size = len(s.image)
        t.addfile(i, io.BytesIO(s.image))
    # Our own system has another part of its flash memory under that name. The file lies over it as long as the scripts run
    n.sh("mkdir /tmp/f && tar -C /tmp/f -xf - && printf 'crc fn_boot=x\\0' > /tmp/f/env && { [ -e /dev/mtdblock4 ] || : > /dev/mtdblock4; } && "
         "mount --bind /tmp/f/env /dev/mtdblock4", data=buf.getvalue())
    check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 185, 300, 3), "the scripts want three minutes")
    dry = n.sh("cd /tmp/f; sh write-boot-area.sh image mtd4.bin", seconds=200)
    check("DRY RUN finished" in dry and "writing " not in dry, dry)
    if not write:
        n.sh("umount /dev/mtdblock4 && rm -r /tmp/f")
        return dry
    check(dry.count("image b is gone") == 2, dry)
    out = n.sh("cd /tmp/f; sh write-boot-area.sh image mtd4.bin --write", seconds=200)
    check("BOOT AREA VERIFIED on: sda sdb" in out, out)
    out = n.sh("cd /tmp/f; sh arm.sh on --write; sync; cd /; umount /dev/mtdblock4 && rm -r /tmp/f", seconds=100)
    check("done on 2 disk(s)" in out, out)


def new_beginning():
    """The commands of "Begin with nothing", as they stand in the guide"""
    text = open(os.path.join(HERE, "..", "docs", "install.md"), encoding="utf-8").read()
    found = re.search(r"```sh\n([^`]*?settings forget[^`]*)```", text)
    check(found, "the guide has no commands for a new beginning")
    return found.group(1).strip()


@test("Installed again on disks of a featherNAS: files, folders and login stay. Or everything is new, if the owner wants that")
def install_again(s):
    n = s.fresh("installagain")
    disks = [s.disk("a.img"), s.disk("b.img")]
    for d in disks:
        d.make_area(s.image, "a", s.seed(), confirmed=True)
    n.start(disks=disks)
    browser_setup(s, n, ["sda", "sdb"], by_button=True)
    there = first_file(n)
    s.up()
    n.ssh("poweroff")
    check(n.ended() == "off", "did not switch off")
    for d in disks:
        check(d.has_area() and d.settings(), "the boot area did not survive the setup")
    # It has an older version as well, as after an update
    make_update(s, s.image, "2026.12.20")
    old = open(os.path.join(s.work, "update-2026.12.20.uimg"), "rb").read()
    for d in disks:
        d.write(emu.L["AREA_LBA"] + emu.L["SLOT_b"], old)
        d.write(emu.L["AREA_LBA"] + emu.L["INFO_b"], b"confirmed=1\nfails=0\n".ljust(512, b"\0"))
        d.flag("b", "FN2+")
    s.again(disks)
    before = lambda: json.loads(n.sh("/usr/lib/feather/update status"))["other"]
    check(before() == "2026.12.20", f"the version before: {before()}")
    guide_scripts(s, n)
    n.kill()  # not a restart: that would be our own system, and here QTS restarts
    check([(d.flag("a"), d.flag("b")[0]) for d in disks] == [("FN1+", "\0")] * 2, f"markers: {[(d.flag('a'), d.flag('b')) for d in disks]}")
    check(n.start(disks=disks) == "a", "boot loader")
    check(n.wait(lambda: n.pic.last("status") == "status-green-1hz", 300), f"light: {n.pic.last('status')}; {s.why()}")
    b = sign_in(n)  # and this confirms it
    check(n.wait(lambda: n.pic.last("status") == "status-green", 60), f"signing in did not confirm it: {n.pic.last('status')}")
    there()
    check(n.sh("hostname") == "wohnzimmer", "name")
    check(before() == "", f"the page offers a version that was erased: {before()}")
    # The second copy, so that a power cut during a start does not lead to QTS, where anybody can erase the disks
    check(n.wait(lambda: [d.flag("b") for d in disks] == ["FN2+"] * 2, 300, 3), f"no second copy: {[d.flag('b') for d in disks]} {n.sh('/usr/lib/feather/boot-ctl spare; dmesg | tail -5')}")
    n.kill()
    n.start(disks=disks)
    n.kill()
    check(n.start(disks=disks) == "b", "a power cut during a start leads to QTS")
    s.up()
    sign_in(n)
    there()
    # Now b was the last one that worked, as second choice. Then the scripts must not touch it. Nor if it is the first choice, as after an update
    out = guide_scripts(s, n, write=False)
    check("image b stays" in out and "image b is gone" not in out, f"{[(d.flag('a'), d.flag('b')) for d in disks]} {out}")
    for x, word in (("a", "FN2+"), ("b", "FN1+")):
        for d in ("sda", "sdb"):
            n.sh(f"awk 'BEGIN {{ for (i = 0; i < 128; i++) printf \"{word}\" }}' | dd of=/dev/{d} bs=512 seek={emu.L['AREA_LBA'] + emu.L['FLAG_' + x]} conv=notrunc,fsync 2> /dev/null")
            n.sh(f"printf 'confirmed=1\\nfails=0\\n' | dd of=/dev/{d} bs=512 seek={emu.L['AREA_LBA'] + emu.L['INFO_' + x]} conv=notrunc,sync,fsync 2> /dev/null")
    out = guide_scripts(s, n, write=False)
    check("image b stays" in out and "image b is gone" not in out, f"after an update: {out}")

    # Everything new, with the commands of the guide
    clean = new_beginning()
    # Not with two separate disks: "Keep my files" opens both again, but nobody has tried that on a real NAS
    for mode in ("separate", "stripe"):
        n.sh(f"cp /etc/feather/data.conf /run/data.conf; sed -i 's/^mode=.*/mode={mode}/' /etc/feather/data.conf")
        out = n.ssh(clean)
        check("Nothing was done" in out and n.alive() and n.sh("ls /etc/feather/admin /etc/hostname | wc -l; mv /run/data.conf /etc/feather/data.conf") == "2", f"{mode}: something was done: {out}")
    # Nor with another disk that is not in use: the page could take that one. Nor with one that has failed, or if the list does not come
    tool = "/usr/lib/feather/disks"
    now = n.sh(tool + " list")
    member = '"state":"member","detail":"","files":false,"failed":0'
    check(now.count(member) == 2, now)
    for answer, why in ((now.replace(member, '"state":"feather","detail":"1:2:3:4","files":true,"failed":0', 1), "not in use"),
                        (now.replace(member, '"state":"foreign","detail":"unknown partitions","files":false,"failed":1798191244', 1), "stopped working"),
                        (now.replace(member, '"state":"foreign","detail":"QNAP system","files":false,"failed":0', 1), "not in use"), ("", "could not look"), (None, "does not answer")):
        n.sh(f"mv {tool} {tool}.real; cat > {tool}; chmod 755 {tool}", data=("#!/bin/sh\n" + ("sleep 300" if answer is None else f"echo '{answer}'") + "\n").encode())
        out = n.ssh(clean, seconds=150) + n.err
        n.sh(f"mv {tool}.real {tool}")
        check("Nothing was done" in out and why in out and n.alive() and n.sh("ls /etc/feather/admin /etc/hostname | wc -l") == "2", f"{why}: {out}")
    n.ssh(clean)
    check(n.ended() == "reset", "no restart")
    s.again(disks)
    check(n.sh("cat /etc/hostname; ls /etc/ksmbd/ksmbdpwd.db 2> /dev/null || true") == "feathernas", "the old name or the old people are still there")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check(d["data"] == "none" and [x["state"] for x in d["disks"]] == ["feather", "feather"], f"the page would not ask about the old files: {d}")
    b = browser_claim(n, by_button=True)
    check("Our photos" not in json.dumps(b.ask("/api/state")[1]), "the old folder is still shared")
    browser_disks(n, b, ["sda", "sdb"], word="ERASE MY FILES")
    n.smb("get first.bin back.bin", user=f"robin%{PW}", share="Our photos")
    check(n.code != 0, "the old file is still there")
    first_file(n)


# --- Disks and settings of another NAS, and of older versions ---

KEEP = "/usr/lib/feather/settings save"
CTL = "/usr/lib/feather/feather-ctl "
NAME = "cat /etc/hostname; cat /run/feather/settings; ls /run/feather/alerts"


def pack(s, name, **more):
    files = {"etc/hostname": (name.encode() + b"\n", 0o644), "root/.ssh/authorized_keys": (s.pub, 0o600)}
    files.update({k.replace("__", "/"): (v.encode(), 0o600) for k, v in more.items()})
    return files


def area(disk, *parts):
    """What another NAS has in the boot area: its settings and systems, without the start markers."""
    a = emu.L["AREA_LBA"]
    return hashlib.sha256(disk.read(a + emu.L["SETTINGS_0"], emu.L["AREA_SECTORS"] - emu.L["SETTINGS_0"])).hexdigest()


@test("A disk from another NAS: our settings stay, nothing is written to it")
def foreign_settings(s):
    evil = {"etc__feather__data.conf": "mode=single\nuuid=1\ntouch /run/evil\n", "etc__feather__buttons__copy": "#!/bin/sh\ntouch /run/evil\n"}
    seen = {}
    # left: is the foreign disk in the bay where U-Boot looks first? None: it is put in while the NAS runs
    name = lambda x: f"{'marked' if x[1] else 'without a mark'}, {'left' if x[0] else 'plugged in later' if x[0] is None else 'right'}"
    for left, owner in s.cases(((False, mark(emu.OTHER_MAC)), (True, mark(emu.OTHER_MAC)), (None, mark(emu.OTHER_MAC)), (False, None)), name):
        what = name((left, owner))
        n = s.fresh("foreign")
        ours, theirs = s.disk("ours.img"), s.disk("theirs.img")
        ours.make_area(s.image, "a", settings_block(pack(s, "ours"), 5, mark()), confirmed=True)
        theirs.make_area(s.image, "a", settings_block(pack(s, "stranger", **evil), 901, owner), confirmed=True)
        if left is None:
            n.start(disks=[ours, None], late=theirs)
        else:
            n.start(disks=[theirs, ours] if left else [ours, theirs])
        before, all_ = area(theirs), theirs.digest()  # after U-Boot has changed its marker
        s.up()
        if left is None:
            check("foreign" not in n.sh("cat /run/feather/foreign"), "too early")
            n.plug()
        check(n.wait(lambda: "another featherNAS" in n.ssh("cat /run/feather/alerts/foreign-*"), 60, 2), f"{what}: no message: {n.ssh('cat /run/feather/foreign; dmesg | tail -20')}")
        got = n.sh(NAME)
        check(got.startswith("ours\nloaded\nforeign-sd"), f"{what}: {got}")
        check(not exists(n, "/run/evil"), f"{what}: something from the foreign disk was run")
        n.sh("echo hello > /etc/feather/some-setting; " + KEEP)
        n.sh("/usr/lib/feather/settings judge; /usr/lib/feather/boot-ctl good")
        check(ours.settings()[-1][0] >= 6 and ours.settings()[-1][1] == mark() and "etc/feather/some-setting" in ours.settings()[-1][2], f"{what}: our settings were not stored")
        check(ours.flag("a") == "FN1+", f"{what}: our own marker: {ours.flag('a')}")
        n.reboot()
        check(before == area(theirs) and all_ == theirs.digest(), f"{what}: the foreign disk was written")
        # From now on U-Boot starts our disk, wherever it is
        n.start(disks=[theirs, ours] if left else [ours, theirs])
        s.up()
        got = n.sh(NAME)
        check(got.startswith("ours\nloaded\nforeign-sd") and before == area(theirs), f"{what}, second start: {got}")
        seen[what] = "left alone"
    if name((False, None)) in s.did:
        # Now somebody decides to use it. (This last one has no mark, and its number is far above ours. Its versions were changed more often than ours, too)
        changes = emu.L["AREA_LBA"] + emu.L["CHANGES"]
        n.sh(f"printf 'changes=77\\n' | dd of=/dev/sdb bs=512 seek={changes} conv=sync,notrunc,fsync 2> /dev/null")
        n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
        check(theirs.read(changes, 1) == ours.read(changes, 1), f"its versions still count: {theirs.read(changes, 1)[:16]}")
        check(all(theirs.flag(x) == ours.flag(x) for x in "ab") and theirs.has_area() and theirs.slot("a") == ours.slot("a"), "it did not get our system")
        check(n.sh("ls /run/feather/alerts") == "" and "foreign" not in n.sh("cat /run/feather/foreign"), "still a message")
        for d in (ours, theirs):
            b = d.settings()
            check([x[1] for x in b] == [mark()] * 2 and all(x[2]["etc/hostname"] == b"ours\n" for x in b) and b[-1][0] > 901, f"after the setup: {[(x[0], x[1]) for x in b]}")
        n.sh("/usr/lib/feather/boot-ctl good")
        n.reboot()
        check(n.start(disks=[None, theirs]) == "a", "the taken disk does not start")
        s.up()
        check(n.sh(NAME).startswith("ours\nloaded") and s.status()["state"] == "degraded", f"the taken disk alone: {n.sh(NAME)} {s.status()}")
    note("Disk of another NAS with a higher number", "; ".join(f"{k}: {v}" for k, v in seen.items()) + "; set up on purpose: becomes ours completely")


@test("Only disks of another NAS: files, folders and accounts can be kept, but it asks first")
def moved_disks(s):
    n = s.mirror()
    s.synced()
    n.sh("rm -f /etc/feather/setup-done; echo altesnas > /etc/hostname; echo '#!/bin/sh' > /etc/feather/some-script; chmod +x /etc/feather/some-script; "
         "mkdir -p /root/.ssh; cat /usr/share/feather/authorized_keys > /root/.ssh/authorized_keys; echo hello > /srv/data/Files/hello; "
         f"printf 'robin:x' > /etc/feather/admin; touch /etc/feather/setup-done; {KEEP}")
    key = n.sh("sha256sum < /etc/dropbear/dropbear_ed25519_host_key")
    n.reboot()
    data = lambda: [hashlib.sha256(d.read(emu.L["AREA_LBA"] + emu.L["SETTINGS_0"], 256)).hexdigest() for d in (s.a, s.b)]
    before = data()
    slot = n.start(disks=[s.a, s.b], mac=emu.OTHER_MAC)
    s.up()
    b = Browser(n)
    got = n.sh(NAME + "; mountpoint -q /srv/data || echo not mounted; ls /etc/feather /root/.ssh")
    check(got.startswith("altesnas\nnowhere\nborrowed\nnot mounted"), got)
    check("another NAS" in n.sh("cat /run/feather/alerts/borrowed"), "message")
    check(not {"admin", "setup-done", "some-script", "data.conf", "authorized_keys"} & set(got.split()), f"too much was taken over: {got}")
    check(n.sh("sha256sum < /etc/dropbear/dropbear_ed25519_host_key") != key, "the SSH key of the other NAS")
    check("[Files]" in n.sh("cat /etc/ksmbd/ksmbd.conf"), "folders")
    n.sh("echo x > /etc/feather/x; " + KEEP)
    check(before == data(), "settings were stored before anybody said so")
    check(s.a.flag(slot) == s.b.flag(slot) == "FN1+", "this start was not confirmed")
    # The setup page, as in a browser: a person at the NAS, a new login, and the question about the disks
    check(b.ask("/api/hello")[1]["phase"] == "claim", f"{b.ask('/api/hello')}")
    my = b.ask("/api/button", [("id", "")])[1]["id"]
    n.sh("/usr/lib/feather/button-copy")
    check(n.wait(lambda: b.ask("/api/button", [("id", my)])[1]["button"] == "yours", 20), "the button was not noticed")
    code, j = b.ask("/api/claim", [("name", "robin"), ("password", PW), ("id", my)])
    check(code == 200 and j["phase"] == "setup", f"first login: {code} {j}")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check([x["state"] for x in d["disks"]] == ["feather", "feather"], f"{d}")
    b.do("disks", "adopt", d["disks"][0]["detail"])
    check(n.wait(lambda: s.status()["state"] == "ok", 120, 2), f"adopt: {s.status()} {n.ssh('dmesg | tail -20')}")
    # It looks through the disks, starts the file server again and stores the settings twice. On a PC with seven emulators that took 37 s
    began = n.now()
    check(n.wait(lambda: '"run"' not in json.dumps(b.ask("/api/live")[1].get("job", "")), 300, 2), f"{b.ask('/api/live')}")
    note("From the mirror in use to the end of \"Opening your data\"", f"{n.now() - began:.0f} s, emulator")
    b.do("setup", "finish")
    out = n.smb("get hello back.txt")
    check(n.code == 0 and open(os.path.join(n.work, "back.txt")).read() == "hello\n", f"the old account on the old folder: {out}")
    for x in (s.a, s.b):
        check([q[1] for q in x.settings()] == [mark(emu.OTHER_MAC)] * 2, f"marks: {[(q[0], q[1]) for q in x.settings()]}")
    n.reboot()
    n.start(disks=[s.a, s.b], mac=emu.OTHER_MAC)
    s.up()
    got = n.sh(NAME)
    check(got == "altesnas\nloaded" and s.status()["state"] == "ok", f"{got} {s.status()}")
    b = Browser(n)
    code, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
    check(code == 200 and j.get("ok") and n.smb("ls") and n.code == 0, f"login: {code} {j}")
    note("Both disks moved to another NAS", "name, folders, accounts and files are there, the login is new, nothing was written before the question was answered")
    n.is_mirror = False


@test("Network port dead or with an invented address: our settings stay ours")
def no_address(s):
    n = s.fresh("noaddress")
    ours, theirs = s.disk("ours.img"), s.disk("theirs.img")
    ours.make_area(s.image, "a", settings_block(pack(s, "ours", etc__feather__admin="robin:x"), 5, mark()))
    # U-Boot makes up an address like this one when its own settings are damaged
    n.start(disks=[ours, None], mac="00:50:43:12:34:56")
    s.up()
    n.ssh("/usr/lib/feather/boot-ctl good first")
    check(n.sh(NAME) == "ours\nloaded" and n.sh("ls /etc/feather/admin; ls /root/.ssh"), f"invented address: {n.sh(NAME)}")
    n.sh("echo one > /etc/feather/some-setting; " + KEEP)
    b = ours.settings()[-1]
    check(b[1] == mark() and b[2]["etc/feather/some-setting"] == b"one\n", f"the mark changed: {b[:2]}")
    n.reboot()
    n.start(disks=[ours, None])
    s.up()
    check(n.sh(NAME + "; cat /etc/feather/some-setting") == "ours\nloaded\none", f"normal again: {n.sh(NAME)}")
    n.reboot()
    # No port at all. Nobody can log in, but the settings are loaded and stay as they are
    n.start(disks=[ours, None], nic=False, neighbour=False, dhcp=False, extra="ignore_loglevel")
    check(n.wait(lambda: "settings: loaded" in n.console(), 200, 2), "dead port: " + n.console()[-800:])
    time.sleep(20)
    n.kill()
    check([q[1] for q in ours.settings()][-1] == mark() and "borrowed" not in n.console(), "dead port: the settings were changed")
    # An invented address, and disks of two NASes: nobody can tell which is ours. Then neither is written
    theirs.make_area(s.image, "a", settings_block(pack(s, "stranger"), 901, mark(emu.OTHER_MAC)))
    s.boot([ours, theirs], mac="00:50:43:12:34:56")
    before = area(ours), area(theirs)
    s.up()
    n.sh("echo two > /etc/feather/some-setting; " + KEEP)
    check(before == (area(ours), area(theirs)), "a disk was written without knowing whose it is")
    n.reboot()
    s.boot([ours, theirs])
    s.up()
    check(n.sh(NAME + "; cat /etc/feather/some-setting") == "ours\nloaded\nforeign-sdb\none", f"normal again, with a foreign disk: {n.sh(NAME)}")
    note("Network port without an address of its own", "settings are used and keep their mark; with disks of two NASes nothing is written until the port works again")


@test("Our disk comes only after the start: its settings are not overwritten")
def late_settings(s):
    n = s.fresh("latesettings")
    ours, theirs = s.disk("ours.img"), s.disk("theirs.img")
    ours.make_area(s.image, "a", settings_block(pack(s, "ours"), 5, mark()))
    theirs.make_area(s.image, "a", settings_block(pack(s, "stranger"), 901, mark(emu.OTHER_MAC)))
    # Without any disk, and with one of another NAS: then its settings are in use, and their number is higher than ours
    for first, name in ([], "feathernas"), ([theirs], "stranger"):
        n.start(image=s.image, disks=first, late=ours)
        check(n.reachable(), "SSH")
        check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 60, 200, 3), "time")
        check(n.sh("cat /etc/hostname /run/feather/settings") == f"{name}\nnowhere", f"settings without a disk of ours: {n.sh(NAME)}")
        before = area(ours)
        n.plug()
        check(n.wait(lambda: "Restart the NAS" in n.ssh("cat /run/feather/alerts/settings-late"), 60, 2), f"{name}: no message: {n.ssh('dmesg | tail -20')}")
        n.ssh("echo x > /etc/feather/x; " + KEEP)
        check(n.code == 1 and before == area(ours), f"{name}: other settings were stored over the real ones: {n.code}")
        n.reboot()
    n.start(disks=[ours])
    s.up()
    n.ssh("/usr/lib/feather/boot-ctl good first")
    check(n.sh(NAME) == "ours\nloaded", n.sh(NAME))


@test("An old mark \"has stopped working\" on a disk from the shelf: the newest files stay in use and are not overwritten")
def old_mark(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 16 << 20, 1)
    n.reboot()
    n.is_mirror = False
    # Disk 1 stops working. Only disk 2 can store that, and then it goes onto the shelf
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.fault(0, fail=True)
    n.sh("dd if=/dev/zero of=/srv/data/Files/w bs=64k count=800 conv=fsync 2> /dev/null", seconds=300)
    check(n.wait(lambda: n.sh("cat /etc/feather/failed-disks 2> /dev/null || true") != "" and s.status()["missing"] == 1, 150, 3), f"not marked: {s.status()} {alerts(n)}")
    n.sh(KEEP)
    n.kill()
    # Disk 1 works again, is used alone, and a new disk is filled from it
    new = s.disk("new.img")
    s.boot([s.a, new])
    s.up()
    check(n.sh("cat /etc/feather/failed-disks 2> /dev/null || true") == "", "disk 1 knows about its failure, so this shows nothing")
    n.smb("put src.bin weeks.bin")
    n.sh("mkdir '/srv/data/Not shared'")
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    s.synced()
    n.smb("put src.bin later.bin")
    n.sh("sync; for i in 1 2 3 4 5 6; do echo $i > /etc/feather/some-setting; " + KEEP + "; echo x > /srv/data/Files/x$i; sync; sleep 1; done", seconds=200)
    n.reboot()
    # The new one is out, and the one from the shelf is back
    has = lambda: [n.ssh(f"sha256sum /srv/data/Files/{f}.bin 2> /dev/null", seconds=200).startswith(want) for f in ("weeks", "later")]
    s.boot([s.a, s.b])
    s.up()
    check(has() == [True, True] and n.sh("cat /etc/feather/some-setting") == "6", f"the old files are in use: {s.status()} {alerts(n)} {n.sh('dmesg | tail -20')}")
    check("failed-sda" not in alerts(n), f"what was settled is back: {alerts(n)}")
    check(n.wait(lambda: "nobody shares now: Not shared. They are still there" in notes(n), 60, 3), f"the note does not name the folder: {notes(n)!r}")
    n.ssh("/usr/lib/feather/disks retry", seconds=200)
    check(has() == [True, True], "gone after \"Try again\"")
    n.reboot()
    # Also if the mark is there all the same, for example because a clock was wrong: the disk with more is never the one that is left out or erased
    s.boot([s.a, s.b])
    s.up()
    n.sh("echo \"$(/usr/lib/feather/disk-name serial sda) $(date +%s)\" > /etc/feather/failed-disks; " + KEEP)
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(has() == [True, True], f"left out because of its mark: {s.status()} {alerts(n)}")
    n.reboot()
    # The old one is in use, and the one with more is put in
    s.boot([None, s.b], late=s.a)
    s.up()
    n.plug()
    dev = n.wait(lambda: next((d["name"] for d in json.loads(n.sh("/usr/lib/feather/disks list"))["disks"] if d["state"] == "feather"), None), 90, 2)
    check(dev, f"the disk that was put in is not in the list: {n.sh('/usr/lib/feather/disks list')}")
    n.ssh("/usr/lib/feather/disks retry", seconds=300)
    check(n.code != 0 and "does not have. Nothing was changed" in n.err, f"retry: {n.code} {n.err}")
    n.sh("rm -f /run/feather/alerts/settings-late")  # that alone would refuse it already
    n.ssh(f"/usr/lib/feather/disks replace {dev}", seconds=300)
    check(n.code != 0 and "that the disk in use does not have" in n.err, f"the disk with the newest files was erased: {n.code} {n.err}")
    n.reboot()
    s.boot([s.a, None])
    s.up()
    check(has() == [True, True], f"disk 1 has lost files: {n.sh('ls -la /srv/data/Files')}")


@test("The NAS is restarted while a new disk gets its copy of the system: it gets it afterwards, with the newest settings, and can start the NAS alone")
def copy_broken_off(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    new = s.disk("new.img")
    s.boot([s.a, new])
    s.up()
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    s.synced()
    # As it is before the last steps: the system is there, but not the name of the area and not the markers. See boot/layout.conf
    n.sh("dd if=/dev/zero of=/dev/sdb bs=512 seek=1966080 count=64 conv=notrunc,fsync 2> /dev/null")
    n.reboot()
    s.boot([s.a, new])
    s.up()
    n.sh("echo newest > /etc/feather/some-setting; " + KEEP)
    check("sdb" not in n.sh("/usr/lib/feather/boot-ctl armed"), "the new disk can start the NAS already, so this shows nothing")
    # Only a look at the marker, which comes last. "armed" reads whole images: asked again and again it takes the processor away from the copy
    marker = f"dd if=/dev/sdb bs=512 skip={emu.L['AREA_LBA'] + emu.L['FLAG_a']} count=1 2> /dev/null | head -c 4"
    check(n.wait(lambda: n.sh(marker) == "FN1+", 400, 4), f"the new disk never gets the system: {n.sh('dmesg | grep -v dropbear | tail -20')}")
    time.sleep(10)
    check("sdb" in n.sh("/usr/lib/feather/boot-ctl armed", seconds=200), "the new disk cannot start the NAS")
    n.kill()
    check(n.start(disks=[None, new]) != "QTS", "the new disk cannot start the NAS")
    s.up()
    check(n.sh("cat /etc/feather/some-setting") == "newest", "the new disk has older settings")


@test("Newer settings wait for a restart: no data area is made or taken until then")
def late_area(s):
    n = s.fresh("latearea")
    a, b = s.disk("a.img"), s.disk("b.img")
    now = int(time.time())
    a.make_area(s.image, "a", settings_block(pack(s, "older", etc__feather__admin="robin:x"), now - 1000, mark()), confirmed=True)
    b.make_area(s.image, "a", settings_block(pack(s, "newer", etc__feather__admin="robin:x"), now + 1000, mark()), confirmed=True)
    n.start(disks=[a, None], late=b)
    s.up()
    check(n.sh("cat /etc/hostname") == "older", n.sh(NAME))
    n.plug()
    check(n.wait(lambda: "Restart the NAS" in n.ssh("cat /run/feather/alerts/settings-late"), 60, 2), "no message")
    before = a.digest(AREA_END), b.digest(AREA_END)
    for what in ("setup single sda", "setup single sdb", "adopt 0:0:0:0", "replace sdb"):
        n.ssh("/usr/lib/feather/disks " + what, seconds=300)
        check(n.code == 1 and "Restart the NAS first" in n.err, f"{what}: {n.code} {n.err}")
    n.reboot()
    check(before == (a.digest(AREA_END), b.digest(AREA_END)), "a disk was changed")
    s.boot([a, b])
    s.up()
    check(n.sh("cat /etc/hostname") == "newer" and "settings-late" not in alerts(n), n.sh(NAME))
    n.sh("/usr/lib/feather/disks setup single sda", seconds=400)
    check(s.status()["state"] == "ok", f"{s.status()}")


LIST = "/usr/lib/feather/disks list"


def by_page(n, *words):
    """What the page sends to erase disks: a plan, and then the word. -> exit code, message. Before the setup is finished, no password is wanted"""
    plan = json.loads(n.sh(CTL + " ".join(words)))
    n.ssh(f"echo | {CTL}disks create {plan['token']} ERASE", seconds=400)
    return n.code, n.err


@test("Two separate disks after \"forget\" and with lost settings: both are opened again, and neither is offered as an empty one")
def separate_again(s):
    n = s.fresh("separateagain")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b])
    s.up()
    n.sh("/usr/lib/feather/boot-ctl good first; /usr/lib/feather/disks setup separate sda sdb", seconds=400)
    n.sh("echo first > /srv/data/first.txt; echo second > /srv/data2/second.txt; sync")
    both = lambda: n.ssh("cat /srv/data/first.txt /srv/data2/second.txt") == "first\nsecond"
    area_ = emu.L["AREA_LBA"]

    def without_settings(how):
        if how == "forget":
            n.sh("/usr/lib/feather/settings forget")
        n.reboot()
        for d in (a, b):
            if how == "lost":
                d.write(area_ + emu.L["SETTINGS_0"], bytes(256 * 512))

    for how, state, first in s.cases((("forget", "new", 0), ("lost", "lost", 1)), lambda x: x[0]):
        without_settings(how)
        s.boot([a, b])
        s.up()
        d = json.loads(n.sh(LIST))["disks"]
        check(n.sh("cat /run/feather/settings") == state and [x["files"] for x in d] == [True, True], f"{how}: {n.sh('cat /run/feather/settings')} {d}")
        code, said = by_page(n, "disks", "plan", "single", d[1]["name"])
        check(code != 0 and "ERASE MY FILES" in said, f"{how}: one word was enough to erase: {code} {said}")
        n.ssh("/usr/lib/feather/disks setup single sdb", seconds=300)
        check(n.code != 0 and "ERASE MY FILES" in n.err, f"{how}: the script has erased: {n.code} {n.err}")
        n.sh("printf 'robin:x' > /etc/feather/admin; /usr/lib/feather/disks adopt " + d[first]["detail"], seconds=400)
        check(both() and json.loads(n.sh(LIST))["mode"] == "separate", f"{how}: {n.sh(LIST)} {alerts(n)}")
        n.sh("touch /etc/feather/setup-done; " + KEEP)
        n.reboot()
        s.boot([a, b])
        s.up()
        check(n.wait(both, 60, 2) and n.sh("ls /run/feather/settings.lost 2> /dev/null || true") == "", f"{how}: after a restart: {alerts(n)}")
    # Only one of them is there. Then the second one comes back
    if not s.case("only one of them is there"):
        return
    without_settings("forget")
    s.boot([a, None])
    s.up()
    n.sh("/usr/lib/feather/disks adopt " + json.loads(n.sh(LIST))["disks"][0]["detail"], seconds=400)
    check("This is one of two separate disks. The other one is not there" in notes(n), f"nobody says that there is a second one: {notes(n)!r}")
    n.reboot()
    s.boot([a, b], odd=True)
    s.up()
    d = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
    check(d["sdb"]["files"] is True and n.ssh("mountpoint -q /srv/data2 && echo yes") == "", f"{d}")
    code, said = by_page(n, "disks", "plan", "repair", "sdb")
    check(code != 0 and "ERASE MY FILES" in said, f"offered as a second copy: {code} {said}")
    n.ssh("/usr/lib/feather/disks replace sdb", seconds=300)
    check(n.code != 0 and "ERASE MY FILES" in n.err, f"the script has erased: {n.code} {n.err}")
    # Its files cannot be read at first, neither the beginning of the file system nor its copy: the first disk stays in use, and the downloads go on
    running = lambda: n.sh("sv status torrents").startswith("run:")
    check(n.wait(running, 60, 1), n.sh("sv status torrents"))
    start = AREA_END + struct.unpack("<Q", b.read(AREA_END + 8, 1)[128:136])[0]
    n.fault(1, bad_read=[[start, 8], [start + (128 << 11), 8]])
    out = n.ssh("/usr/lib/feather/disks adopt " + d["sdb"]["detail"], seconds=400) + n.err
    check(n.code != 0 and "cannot be opened. Nothing was erased." in out and json.loads(n.sh(LIST))["mode"] == "single", f"files that cannot be read: {n.code} {out}")
    check(n.wait(running, 30, 1), f"the downloads stay off: {n.sh('sv status torrents')}")
    n.fault(1)
    n.sh("/usr/lib/feather/disks adopt " + d["sdb"]["detail"], seconds=400)
    check(both(), f"the second one is not open: {alerts(n)}")
    n.reboot()
    s.boot([a, b])
    s.up()
    check(n.wait(both, 60, 2) and [x["files"] for x in json.loads(n.sh(LIST))["disks"]] == [False, False], f"at the end: {n.sh(LIST)}")


@test("The second of two separate disks has a read error in its table or in md's papers: it is not called free, and one word does not erase it")
def unclear_disk(s):
    n = s.fresh("unclear")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b])
    s.up()
    tool = "/usr/lib/feather/disks"
    n.sh(f"/usr/lib/feather/boot-ctl good first; {tool} setup separate sda sdb", seconds=400)
    n.sh("echo first > /srv/data/first.txt; echo second > /srv/data2/second.txt; sync; /usr/lib/feather/settings forget")
    # Whatever is refused below, it shall change nothing on the second disk
    n.reboot()
    before = b.digest(AREA_END)
    papers = AREA_END + 8
    # "once": only while the kernel looks for the partitions
    # Or somebody has wiped a part of it: the table with our boot area, or only md's papers. The files are still behind that
    head = emu.L["AREA_LBA"]
    for what, sector, once, wiped in s.cases((("the table, once", 0, True, ()), ("the table", 0, False, ()), ("the table is wiped", None, False, ((0, 2048), (head, 8))),
                                              ("the papers are wiped", None, False, ((papers, 8),)), ("the papers of md", papers, False, ())), lambda x: x[0]):
        was = [(at, b.read(at, many)) for at, many in wiped]
        for at, many in wiped:
            b.write(at, bytes(many * 512))
        s.boot([a, b], **({} if wiped else {"odd": {1: {"bad_read": [[sector, 8]]}}}))
        s.up()
        if once:
            n.fault(1)
        d = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
        check((d["sdb"]["state"], d["sdb"]["files"], d["sda"]["state"]) == ("unknown", True, "feather"), f"{what}: {d}")
        check(n.wait(lambda: "cannot be read at an important place" in alerts(n), 90, 3), f"{what}: no message: {alerts(n)}")
        code, said = by_page(n, "disks", "plan", "single", "sdb")
        check(code != 0 and "ERASE MY FILES" in said, f"{what}: one word was enough to erase: {code} {said}")
        n.ssh(f"{tool} setup single sdb", seconds=300)
        check(n.code != 0 and "ERASE MY FILES" in n.err, f"{what}: the script has erased: {n.code} {n.err}")
        n.ssh("/usr/lib/feather/settings forget", seconds=100)
        check(n.code != 0 and "Nothing was done" in n.err, f"{what}: forget: {n.code} {n.err}")
        if sector == papers:
            # Only the first one is opened. Nobody is told to put in a disk that is there
            n.sh(f"printf 'robin:x' > /etc/feather/admin; {tool} adopt {d['sda']['detail']}", seconds=400)
            check(json.loads(n.sh(LIST))["mode"] == "single" and "may have files, too. Nothing on it is changed" in notes(n) and "Put it in" not in notes(n), f"{what}: {notes(n)!r} {n.sh(LIST)}")
            code, said = by_page(n, "disks", "plan", "repair", "sdb")
            check(code != 0 and "ERASE MY FILES" in said, f"{what}: one word was enough for a second copy: {code} {said}")
            n.ssh(f"{tool} replace sdb", seconds=300)
            check(n.code != 0 and "ERASE MY FILES" in n.err, f"{what}: replace has erased: {n.code} {n.err}")
        n.reboot()
        for at, data in was:
            b.write(at, data)
        check(b.digest(AREA_END) == before, f"{what}: the second disk was changed")
    # A disk that can be read again, after one of the two was opened alone
    if "the papers of md" not in s.did:
        return
    s.boot([a, b])
    s.up()
    d = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
    check(d["sdb"]["state"] == "feather" and n.wait(lambda: "important place" not in alerts(n), 60, 3), f"{d} {alerts(n)}")
    n.sh(f"{tool} adopt {d['sdb']['detail']}", seconds=400)
    check(n.sh("cat /srv/data/first.txt /srv/data2/second.txt") == "first\nsecond", f"the files: {alerts(n)}")


@test("Two pairs of separate disks: only those that belong together are opened together, and nothing on another one is overwritten")
def two_pairs(s):
    tool = "/usr/lib/feather/disks"
    n = s.fresh("twopairs")
    one, two = [s.disk("a.img"), s.disk("b.img")], [s.disk("c.img"), s.disk("d.img")]
    for name, pair in ("one", one), ("two", two):
        for d in pair:
            d.make_area(s.image, "a", s.seed())
        n.start(disks=pair)
        s.up()
        n.sh(f"/usr/lib/feather/boot-ctl good first; {tool} setup separate sda sdb; "
             f"echo {name}1 > /srv/data/first.txt; echo {name}2 > /srv/data2/second.txt; {KEEP}; sync", seconds=400)
        check(pair[0].partner()[2] == pair[1].partner()[1] and pair[1].partner()[2] == pair[0].partner()[1], f"they do not name each other: {pair[0].partner()} {pair[1].partner()}")
        n.sh("/usr/lib/feather/settings forget")
        n.reboot()
    # The first of one pair beside the second of the other pair
    a, d = one[0], two[1]
    before = d.digest(AREA_END)
    s.boot([a, d])
    s.up()
    x = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
    n.sh(f"{tool} adopt {x['sda']['detail']}", seconds=400)
    check(json.loads(n.sh(LIST))["mode"] == "single" and n.sh("cat /srv/data/first.txt; mountpoint -q /srv/data2 || echo alone") == "one1\nalone", f"a disk of another pair was opened: {n.sh(LIST)}")
    check("may have files, too. Nothing on it is changed" in notes(n), f"nobody says that the other one has files: {notes(n)!r}")
    n.reboot()
    check(d.digest(AREA_END) == before, "the files of the other pair were changed")
    # Its own partner is opened by itself
    s.boot(one)
    s.up()
    x = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
    check(x["sdb"]["files"] is True, f"{x}")
    n.sh(f"{tool} adopt {x['sdb']['detail']}", seconds=400)
    check(n.sh("cat /srv/data/first.txt /srv/data2/second.txt") == "one1\none2", f"the first pair: {alerts(n)}")


@test("A disk that was only tried out in this NAS, and one of the family's mirror: nothing of the mirror is overwritten, and nobody is told that it is free")
def tried_disk(s):
    for how in s.cases(("setup", "forget")):
        n = s.fresh("tried" + how)
        a, b, c = (s.disk(x + ".img") for x in "abc")
        for d in (a, b, c):
            d.make_area(s.image, "a", s.seed())
        n.start(disks=[a, b])
        s.up()
        n.sh("/usr/lib/feather/boot-ctl good first; /usr/lib/feather/disks setup mirror sda sdb", seconds=400)
        s.synced()
        n.sh("echo family > /srv/data/family.txt; printf 'robin:x' > /etc/feather/admin; printf 'anna:eA==\\n' > /etc/ksmbd/ksmbdpwd.db; echo familie > /etc/hostname; touch /etc/feather/setup-done; " + KEEP + "; sync")
        n.reboot()
        # Only the new disk, for a try
        s.boot([c, None])
        s.up()
        n.sh("/usr/lib/feather/boot-ctl good first; /usr/lib/feather/disks setup single sda; printf 'tom:x' > /etc/feather/admin; echo versuch > /etc/hostname; " + KEEP, seconds=400)
        if how == "forget":
            n.sh("/usr/lib/feather/settings forget")
        n.reboot()
        before = area(b), b.digest(AREA_END)
        settings = emu.L["AREA_LBA"] + emu.L["SETTINGS_0"]
        earlier = b.read(settings, 2 * emu.L["SETTINGS_SECTORS"])
        # Together with one half of the mirror
        for _ in range(2):
            s.boot([c, b])
            s.up()
            check(n.wait(lambda: "has settings and files of its own" in alerts(n), 60, 2), f"{how}: nobody says that the other disk has files: {alerts(n)}")
            n.sh("echo x$(date +%s) > /etc/feather/some-setting; " + KEEP + "; " + KEEP)
            d = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
            check(d["sdb"]["state"] == "feather" and d["sdb"]["files"] is True, f"{how}: {d}")
            words = ("plan", "repair", "sdb") if how == "setup" else ("plan", "safe", "sda", "sdb")
            code, said = by_page(n, "disks", *words)
            check(code != 0 and "ERASE MY FILES" in said, f"{how}: one word was enough to erase: {code} {said}")
            n.ssh("/usr/lib/feather/disks " + ("replace sdb" if how == "setup" else "setup mirror sda sdb"), seconds=300)
            check(n.code != 0 and "ERASE MY FILES" in n.err, f"{how}: the script has erased: {n.code} {n.err}")
            n.reboot()
        check(before == (area(b), b.digest(AREA_END)), f"{how}: the disk of the mirror was written")
        s.boot([None, b])
        s.up()
        check(n.sh("cat /etc/hostname /srv/data/family.txt; cut -d: -f1 /etc/feather/admin") == "familie\nfamily\nrobin", f"{how}: alone it does not have everything: {n.sh(NAME)} {alerts(n)}")
        if how == "forget":
            # Beside the empty one a person opens it: its settings are replaced, and a note names what is gone with them. Its settings are those
            # from before again: it has just been in use, and would be the newest
            n.reboot()
            b.write(settings, earlier)
            s.boot([c, b])
            s.up()
            x = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}["sdb"]
            n.sh(f"printf 'tom:x' > /etc/feather/admin; {KEEP}; /usr/lib/feather/disks adopt {x['detail']}", seconds=400)
            check(n.sh("cat /srv/data/family.txt") == "family" and "Its name was familie then" in notes(n) and "people: anna. They" in notes(n), f"{how}: {notes(n)!r} {alerts(n)}")


@test("Settings on the disks and in the flash memory: never a new NAS by mistake")
def settings_everywhere(s):
    n = s.mirror()
    s.synced()
    n.sh("echo keller > /etc/hostname; echo hello > /srv/data/Files/hello; printf 'robin:x' > /etc/feather/admin; touch /etc/feather/setup-done; " + KEEP)
    top = s.a.settings()[-1][0]
    check(n.flash_settings() == [], "stage 1 has written to the flash memory")
    n.reboot()
    n.is_mirror = False
    state = lambda: n.sh("cat /etc/hostname /run/feather/settings")
    phase = lambda: Browser(n).ask("/api/hello")[1]["phase"]
    numbers = lambda: [x[-1][0] if x else 0 for x in (n.flash_settings(), s.a.settings(), s.b.settings())]

    # The flash memory has none yet: they come from the disks, and it gets them
    if s.case("from each place to the others"):
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(state() == "keller\nloaded" and s.status()["state"] == "ok", f"from the disks: {state()} {s.status()}")
        check(numbers()[0] > top and len(set(numbers())) == 1, f"not the same everywhere: {top} {numbers()}")
        n.sh("echo one > /etc/feather/some-setting; " + KEEP)
        n.kill()
        # No disk at all
        n.start(image=s.image, settings="flash")
        s.up()
        check(state() == "keller\nloaded" and phase() == "ready", f"without disks: {state()} {phase()}")
        check(n.sh("cat /etc/feather/some-setting") == "one", "the last change is not in the flash memory")
        n.sh("echo two > /etc/feather/some-setting; " + KEEP)
        n.reboot()
        # Now the flash memory has the newest, and the disks come back
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(n.sh("cat /etc/feather/some-setting") == "two" and s.status()["state"] == "ok", f"the disks came back: {s.status()}")
        check(len(set(numbers())) == 1, f"the disks did not get them: {numbers()}")
        n.kill()
        # Both blocks in the flash memory are gone
        n.seed_flash(b"")
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(state() == "keller\nloaded" and len(set(numbers())) == 1, f"flash memory erased: {state()} {numbers()}")
        n.reboot()
    # All settings are gone, everywhere. The files are not
    if s.case("lost everywhere, and a clean start"):
        n.seed_flash(b"")
        a = emu.L["AREA_LBA"]
        for d in (s.a, s.b):
            d.write(a + emu.L["SETTINGS_0"], bytes(256 * 512))
        before = area(s.a), area(s.b)
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(state().endswith("\nlost") and phase() == "claim", f"everything lost: {state()} {phase()}")
        check("Nothing is erased" in n.sh("cat /run/feather/alerts/settings-lost"), "message")
        n.sh("echo x > /etc/feather/x; " + KEEP)
        check(before == (area(s.a), area(s.b)) and n.flash_settings() == [], "something was stored before anybody said so")
        n.reboot()
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(state().endswith("\nlost"), f"the second start: {state()}")
        d = json.loads(n.sh("/usr/lib/feather/disks list"))
        check([x["state"] for x in d["disks"]] == ["feather", "feather"], f"{d}")
        # A new login, and then the power fails before anybody has decided about the files
        n.sh("printf 'robin:x' > /etc/feather/admin; " + KEEP)
        check(n.sh("cat /run/feather/settings; ls /run/feather/alerts") == "new", "the new login was not stored")
        n.kill()
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        hello = Browser(n).ask("/api/hello")[1]
        check(state().endswith("\nloaded") and (hello["phase"], hello["lost"] != "") == ("setup", True), f"a new login, and a power cut: {state()} {hello}")
        n.sh("/usr/lib/feather/disks adopt " + d["disks"][0]["detail"], seconds=400)
        check(n.sh("cat /srv/data/Files/hello") == "hello", "the files")
        n.reboot()
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(state().endswith("\nloaded") and s.status()["state"] == "ok" and n.sh("ls /run/feather/alerts; ls /run/feather/settings.lost 2> /dev/null || true") == "", f"after that: {state()} {s.status()}")
        # A clean start on purpose
        out = n.sh("/usr/lib/feather/settings forget")
        check("Restart the NAS now" in out, out)
        n.reboot()
        n.start(image=s.image, settings="flash", disks=[s.a, s.b])
        s.up()
        check(state().endswith("\nnew") and phase() == "claim" and n.sh("ls /run/feather/alerts") == "", f"a clean start: {state()} {phase()}")
        check(all("etc/feather/admin" not in b[2] for d in (s.a.settings(), s.b.settings(), n.flash_settings()) for b in d), "the old login is still stored somewhere")
    note("Settings lost everywhere", "the NAS says so, stores nothing, and the files are used again. After \"settings forget\" it is a new NAS, also without a disk")


# --- The system in the flash memory, see boot/docs/stage2-flash.md ---

def named(n, version):
    """The versions of make_update() differ only in the header, so the system inside does not know its name. On a real NAS both are the same"""
    check(n.reachable(), "SSH")
    n.sh(f"sed -i 's/^VERSION=.*/VERSION={version}/' /etc/feather-release")


def versions(n):
    n.sh("rm -f /run/feather/boot-state")
    return json.loads(n.sh("/usr/lib/feather/update status"))


def flash_install(n, s, data):
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read().strip()} >> /etc/feather-update.pub; cat > /tmp/u.img", data=data)
    out = n.ssh("/usr/lib/feather/update install /tmp/u.img; code=$?; rm -f /tmp/u.img; exit $code", seconds=300) + n.err
    check(n.code == 0, f"install: {out}")


@test("Two copies in the flash memory, no disk: update there and back, a version that hangs, a crash, a wrong bit")
def flash_copies(s):
    n = s.fresh("flashcopies")
    n.seed_flash(s.seed())
    one = make_update(s, s.image, "2099.01.01")
    known = lambda: n.sh("cat /etc/hostname /run/feather/settings")

    def begin(two=None):
        """two: what is in the second place"""
        n.install_flash(s.image, two)
        check(n.start(settings="flash") == "copy 1", "copy 1 is not the first choice")
        s.up()
        n.sh("echo keller > /etc/hostname; printf 'robin:x' > /etc/feather/admin; touch /etc/feather/setup-done; " + KEEP)

    def as_it_begins(two):
        """The NAS is now as begin(two) makes it, so the next case may begin there. The place of the settings is written at any time"""
        now, want = ((c := of())[:mkflash.SETTINGS] + bytes(mkflash.CHOICE - mkflash.SETTINGS) + c[mkflash.CHOICE:] for of in (n.chip, lambda: n.installed(s.image, two)))
        check(now == want, f"not where the next case begins: {[hex(i << 16) for i in range(len(want) >> 16) if now[i << 16:(i + 1) << 16] != want[i << 16:(i + 1) << 16]]}")
        check(known() == "keller\nloaded", known())
    first = open(os.path.join(s.work, "update-2099.01.01.uimg"), "rb").read()

    if s.case("an update there and back"):
        begin()
        own = versions(n)
        check((own["slot"], own["next"], own["state"], own["other"]) == ("1", "1", "good", ""), f"{own}")
        check(json.loads(n.sh("cat /run/feather/state.json")).get("can_rescue") is False, "the page offers QNAP's system, which is not there")
        t = time.time()
        flash_install(n, s, one)
        note("An update into the flash memory", f"{time.time() - t:.0f} s with all checks, emulator")
        check(versions(n)["next"] == "2", f"no trial: {versions(n)}")
        n.reboot()
        check(n.start(settings="flash") == "copy 2", "the new version was not started")
        named(n, "2099.01.01")
        s.up()
        v = versions(n)
        check((v["slot"], v["next"], v["state"], v["other"]) == ("2", "2", "good", own["running"]) and known() == "keller\nloaded", f"{v} {known()}")
        n.kill()
        check(n.start(settings="flash") == "copy 2", "a confirmed version is not the first choice")
        named(n, "2099.01.01")
        s.up()
        n.sh("/usr/lib/feather/update rollback", seconds=300)
        n.reboot()
        check(n.start(settings="flash") == "copy 1", "the way back")
        s.up()
        check(versions(n)["state"] == "good" and known() == "keller\nloaded", f"after the way back: {versions(n)} {known()}")
        as_it_begins(first)

    if s.case("a version that hangs"):
        if not s.did[:-1]:
            begin(first)
        # A version that does not even start. The mark was used up before
        flash_install(n, s, make_update(s, s.image, "2099.01.03", broken=True))
        n.reboot()
        check(n.start(settings="flash") == "copy 2", "the trial was not started")
        time.sleep(20)
        check("Linux version" not in n.console(), "the broken image started")
        n.command("system_reset")
        check(n.ended(30) == "reset", "reset")
        check(n.start(settings="flash") == "copy 1", "after a version that hangs")
        s.up()
        check(versions(n)["state"] == "rolled-back", f"{versions(n)}")
        as_it_begins(open(os.path.join(s.work, "update-2099.01.03.uimg"), "rb").read())

    if s.case("a crash, and a wrong bit"):
        if not s.did[:-1]:
            make_update(s, s.image, "2099.01.03", broken=True)
            begin(open(os.path.join(s.work, "update-2099.01.03.uimg"), "rb").read())
        # The first choice crashes before it is confirmed: the mark in the memory survives the restart, and the other copy starts
        chip = n.chip()
        n.kill()
        n.burn(mkflash.COPY[2], chip[mkflash.COPY[1]:mkflash.COPY[1] + mkflash.COPY_MAX])
        check(n.start(settings="flash") == "copy 1", "start")
        check(n.reachable(), "SSH")
        n.ssh("(sleep 1; echo c > /proc/sysrq-trigger) > /dev/null 2>&1 &")
        check(n.ended(90) == "reset", "no restart after the crash")
        check(n.start(settings="flash") == "copy 2", f"after a crash of copy 1, mark {n.mark}")
        s.up()
        check(known() == "keller\nloaded" and versions(n)["slot"] == "2", f"{known()}")
        n.reboot()
        check(n.start(settings="flash") == "copy 1", "one crash is not enough to give up the first choice")
        s.up()
        # One wrong bit in the copy that runs next: the other one starts, and puts it right by itself
        n.kill()
        n.burn(mkflash.COPY[1] + 3000000, bytes([n.chip(mkflash.COPY[1] + 3000000, 1)[0] ^ 4]))
        check(n.start(settings="flash") == "copy 2", "a wrong bit in copy 1 was not noticed")
        s.up()
        n.sh("/usr/lib/feather/flash-ctl spare", seconds=400)
        check(n.sh("cat /run/feather/copies") == "1 good\n2 good" and flash_model.system(n.chip(), 1) == "ours", f"not repaired: {n.sh('cat /run/feather/copies')}")
        check(Browser(n).ask("/api/hello")[1]["phase"] == "ready", "it looks like a new NAS")


@test("Power cut while an update is written into the flash memory: the other copy starts, every time")
def flash_cuts(s):
    n = s.fresh("flashcuts")
    n.seed_flash(s.seed())
    new = make_update(s, s.image, "2099.01.01")
    n.start(image=s.image, settings="flash")
    s.up()
    n.sh("echo keller > /etc/hostname; printf 'robin:x' > /etc/feather/admin; " + KEEP)
    key = open(os.path.join(s.work, "sign.key.pub")).read().strip()
    head = lambda: n.chip(mkflash.COPY[2], 4)
    seen = []
    for wait in (0, 0.4, 1.5, 4):
        whole = head()
        n.sh(f"echo {key} >> /etc/feather-update.pub; cat > /tmp/u.img", data=new)
        n.ssh("/usr/lib/feather/update install /tmp/u.img > /tmp/log 2>&1 < /dev/null &")
        check(n.wait(lambda: head() != whole or not whole.startswith(b"\x27\x05"), 200, 0.02), "nothing was written: " + n.ssh("cat /tmp/log"))
        if not whole.startswith(b"\x27\x05"):  # it is empty since the last cut. So wait for the end of the image, which is written first
            end = mkflash.COPY[2] + len(s.image) // mkflash.BLOCK * mkflash.BLOCK
            n.wait(lambda: n.chip(end, 64) != before, 60, 0.02)
        time.sleep(wait)
        n.kill()
        before = n.chip(mkflash.COPY[2] + len(s.image) // mkflash.BLOCK * mkflash.BLOCK, 64)
        seen.append(flash_model.system(n.chip(), 2) or "incomplete")
        got = n.start(settings="flash")
        check(got == "copy 1", f"{got} after a cut {wait} s after the first write")
        s.up()
        check(n.sh("cat /etc/hostname /run/feather/settings; ls /run/feather/alerts") == "keller\nloaded", f"after a cut: {n.sh('cat /etc/hostname /run/feather/settings /run/feather/alerts/* 2> /dev/null || true')}")
    check("incomplete" in seen, f"no cut came while it was writing: {seen}")
    note("Power cuts while the flash memory is written", f"the other copy then was: {', '.join(seen)}")
    flash_install(n, s, new)
    n.reboot()
    check(n.start(settings="flash") == "copy 2", "the update after the cuts")


FLASH_CTL = "/usr/lib/feather/flash-ctl "


class Moving:
    """A NAS in use, with a mirror, on its way from the disks into the flash memory or back. The chip begins as in stage 1"""

    def __init__(self, s):
        self.s, self.n = s, s.mirror()
        s.synced()
        self.n.sh("echo keller > /etc/hostname; echo hello > /srv/data/Files/hello; printf 'robin:x' > /etc/feather/admin; touch /etc/feather/setup-done; " + KEEP)
        self.disks, self.old = [s.a, s.b], flash_model.stage1()

    def begin(self, copy1=None, copy2=None, kept="", **more):
        """copy1, copy2 and more, see chip(): what is there already. Then the flash memory of before is saved on both disks.
        kept: what flash-ctl remembers"""
        if kept:
            self.n.sh(f"printf '{kept}' > /etc/feather/boot-flash; {KEEP}")
        self.n.reboot()
        self.n.is_mirror = False
        if copy2 or more:
            head = (emu.L["SAVED_MAGIC"] + "\nsha256=" + hashlib.sha256(self.old).hexdigest() + "\n").encode().ljust(512, b"\0")
            for d in self.disks:
                d.write(emu.L["AREA_LBA"] + emu.L["SAVED"], self.old)
                d.write(emu.L["AREA_LBA"] + emu.L["SAVED_HEAD"], head)
        self.n.burn(0, self.chip(copy1, copy2, **more))
        return self.up()

    def chip(self, copy1=None, copy2=None, choice=1, env=False, wrong=False):
        """The flash memory with these copies in it. env: only with U-Boot's settings for two copies. wrong: copy 1 with the wrong byte of flash-ctl"""
        before, stock, after = self.old[:mkflash.ENV], uboot_emu.env_block(uboot_emu.STOCK_ENV), self.old[mkflash.ENV + mkflash.BLOCK:]
        if not copy2:
            return before + mkflash.make_env(stock)[0] + after if env else self.old
        chip = bytearray(mkflash.build(before + stock + after, copy1 or copy2, copy2, choice))
        if not copy1:
            chip[mkflash.COPY[1]:mkflash.COPY[2]] = self.old[mkflash.COPY[1]:mkflash.COPY[2]]
        if wrong:
            at = mkflash.COPY[1] + mkflash.BLOCK + 1000
            chip[at] = 0xA5 if chip[at] == 0x5A else 0x5A
        return bytes(chip)

    def like(self, copy1, copy2, wrong=False):
        """Is the chip now as begin() leaves it, in everything that somebody reads? Then a test may go on from there, or begin there"""
        def read(c):
            c = bytearray(c)
            # Nobody reads what is behind the end of a copy. flash-ctl leaves there what was there before
            for i, ours in ((1, copy1), (2, copy2)):
                if ours:
                    end = mkflash.COPY[i] + (len(ours) + mkflash.BLOCK - 1) // mkflash.BLOCK * mkflash.BLOCK
                    c[end:mkflash.COPY[i] + mkflash.COPY_MAX] = bytes(mkflash.COPY[i] + mkflash.COPY_MAX - end)
            # The NAS itself may store its settings at any moment, and they have a place of their own there
            c[mkflash.SETTINGS:mkflash.CHOICE] = bytes(mkflash.CHOICE - mkflash.SETTINGS)
            # One word means copy 2, and anything else copy 1
            c[mkflash.CHOICE:mkflash.HEAD] = bytes([c[mkflash.CHOICE:mkflash.CHOICE + 16] == mkflash.CHOICE_2]) * (mkflash.HEAD - mkflash.CHOICE)
            return bytes(c)
        # Each start that went well makes the copy that runs the first choice, also the one at the end of begin()
        now, want = read(self.n.chip()), read(self.chip(copy1, copy2, 1 if copy1 and not wrong else 2, wrong=wrong))
        places = [hex(i << 16) for i in range(len(want) >> 16) if now[i << 16:(i + 1) << 16] != want[i << 16:(i + 1) << 16]]
        print(f"      flash-ctl remembers: {self.n.sh('cat /etc/feather/boot-flash')!r}", flush=True)
        check(not places, f"not where other tests begin: different at {places}")

    def up(self, disks=True, alerts=""):
        """the next start: our system, with the same settings and files. Three days go by at once"""
        got = self.n.start(settings="flash", disks=self.disks if disks else [])
        check(got in ("a", "b", "copy 1", "copy 2"), f"{got} starts")
        self.s.up()
        say = "cat /etc/hostname /run/feather/settings" + " /srv/data/Files/hello" * disks
        check(self.n.sh(say) == "keller\nloaded" + "\nhello" * disks, f"it is another NAS: {self.n.ssh(say)}")
        if disks:
            check(self.n.sh("ls /run/feather/alerts").split() == alerts.split(), f"{self.n.ssh('head /run/feather/alerts/*')}")
        self.three_days()
        return got

    def three_days(self):
        """go by at once. The watcher goes along, or it says that nobody has looked for so long"""
        self.n.sh("echo 300000.00 1.00 > /run/uptime; echo 300000 > /run/feather/watch/looked; mount --bind /run/uptime /proc/uptime")

    def tool(self, words, code=0):
        out = self.n.ssh(FLASH_CTL + words, seconds=600) + self.n.err
        if self.n.code != code:
            raise Failed(f"flash-ctl {words}: {self.n.code} {out} {alerts(self.n)}")
        return out

    def step(self, name):
        """looks first, which changes nothing, and then does it"""
        # The NAS itself may store its settings at any moment, and they have a place of their own there
        others = lambda: (lambda c: c[:mkflash.SETTINGS] + bytes(mkflash.CHOICE - mkflash.SETTINGS) + c[mkflash.CHOICE:])(self.n.chip())
        chip = others()
        out, now = self.tool("install"), others()
        check(f"({name})" in out, f"{name} is not next: {out}")
        check(now == chip, f"something was written before {name}, at {[hex(i << 16) for i in range(len(chip) >> 16) if now[i << 16:(i + 1) << 16] != chip[i << 16:(i + 1) << 16]]}")
        return self.tool("install --write" + " --qnap-ends" * (name == "copy2"))

    def cut(self, words, wait):
        """gives the command, and pulls the plug `wait` seconds after the first thing that it writes"""
        n, places = self.n, [emu.L["AREA_LBA"] + emu.L[x] for x in ("SAVED_HEAD", "SAVED")]
        look = lambda: (n.chip(), [d.read(x, 8) for d in self.disks for x in places])
        before = look()
        n.ssh(f"{FLASH_CTL}{words} > /run/said 2>&1 < /dev/null &")
        check(n.wait(lambda: look() != before, 300, 0.05), f"{words} writes nothing: {n.ssh('cat /run/said')}")
        time.sleep(wait)
        n.kill()
        chip = n.chip()
        check(chip[:mkflash.ENV] == self.old[:mkflash.ENV] and chip[0xC0000:0x200000] == self.old[0xC0000:0x200000], "U-Boot or QNAP's settings were written")
        return flash_model.kind(chip) != "none"  # else U-Boot starts QNAP's system, and its settings are written there once more


@test("From the disks into the flash memory with flash-ctl, and a start without disks")
def flash_setup(s):
    m = Moving(s)
    n = m.n
    if s.case("from the start to the first copy"):
        n.reboot()
        n.is_mirror = False
        n.burn(0, m.old)
        check(n.start(settings="flash", disks=m.disks) == "a", "stage 1")
        s.up()
        out = m.tool("check", code=1)
        check("NO    it has run for 3 days" in out and out.count("NO    ") == 1, f"check: {out}")
        m.tool("install --write", code=1)
        check(n.chip() == m.old, "written although a check has failed")
        m.three_days()
        flash_steps(m, (("save", None), ("test", None), ("env", "a"), ("copy2", "copy 2")))
    if s.case("from the first copy to the end, and without disks"):
        if not s.did[:-1]:  # the other half shows with like() that its chip looks like this at its end
            check(m.begin(None, s.image, "setup=copy2 before\\n") == "copy 2", "the first copy")
        flash_steps(m, (("wrong", "copy 2"), ("right", "copy 1")))
        check("Complete" in m.tool("install"), "not complete")
        check(n.flash_settings()[-1][0] == s.a.settings()[-1][0] == s.b.settings()[-1][0], "the settings are not the same everywhere")
        n.ssh("poweroff")
        check(n.ended() == "off", "off")
        check(m.up(disks=False) == "copy 1", "without disks")
        check(Browser(n).ask("/api/hello")[1]["phase"] == "ready", "without disks it looks like a new NAS")
        check("cannot be started" in n.sh("cat /run/feather/alerts/data"), "the page does not say what docs/flash-memory.md promises")
        check("no disk can start" in m.tool("back --write", code=1), "the way back without a disk")
        note("Into the flash memory", "six steps, and a start without disks")


def flash_steps(m, steps):
    """steps: the name of each, and what starts after it"""
    n = m.n
    for name, then in steps:
        if name == "copy2":
            chip = n.chip()
            check("NOTHING STARTS ANY MORE" in m.tool("install --write", code=1) and n.chip() == chip, "QNAP's system goes without the last question")
        t = time.time()
        m.step(name)
        print(f"      {name}: {time.time() - t:.0f} s", flush=True)
        if not then:
            check(n.chip() == m.old, f"{name} has changed the flash memory")
            continue
        check(name != "env" or n.chip() == m.chip(env=True), "env has written something else than U-Boot's settings for two copies")
        n.reboot()
        got = m.up()
        check(got == then, f"after {name} starts {got}")
        if name in ("copy2", "wrong", "right"):
            m.like(None if name == "copy2" else m.s.image, m.s.image, name == "wrong")


@test("Both copies in the flash memory are damaged: a disk starts, says so, and repairs them. Then the way back")
def flash_broken(s):
    m = Moving(s)
    n = m.n
    check(m.begin(s.image, s.image, "installed=yes\\n") == "copy 1", "the installation")
    n.reboot()
    for i in (1, 2):
        at = mkflash.COPY[i] + 2000000 + i
        n.burn(at, bytes([n.chip(at, 1)[0] ^ 16]))
    check(n.start(settings="flash") == "nothing", "both copies are damaged, and something starts without a disk")
    got = m.up(alerts="flash")
    check(got in ("a", "b"), f"both copies are damaged: {got}")
    check(any("Leave the disks in the NAS" in t for t in Browser(n).ask("/api/live")[1].get("alerts", [])) or "Leave the disks" in n.sh("cat /run/feather/alerts/flash"), "nobody says so")
    check("Restart now" in m.step("repair"), "the repair")
    n.reboot()
    check(m.up() == "copy 2", "after the repair")
    n.sh(FLASH_CTL + "spare", seconds=600)
    check(n.sh("cat /run/feather/copies; ls /run/feather/alerts") == "1 good\n2 good\nsda good\nsdb good", f"after the repair: {n.ssh('head /run/feather/copies /run/feather/alerts/*')}")
    m.tool("back --write")
    check(n.chip() == m.old, "the flash memory is not as before")
    n.reboot()
    check(m.up() in ("a", "b"), "after the way back")
    note("Both copies damaged", "the disk starts, one step repairs them, and after the way back all 16 MB are as before")


@test("The power fails in the middle of each step into the flash memory: something of ours starts, and it goes on")
def flash_setup_cuts(s):
    m = Moving(s)
    n = m.n
    begins, copy = s.case("save, test and env"), s.case("the first copy")
    if begins:
        m.begin()
    else:  # flash_setup shows that the chip looks like this after "env"
        m.begin(kept="setup=env before\\n", env=True)
    seen, got = [], ""
    # "test" writes what is there already, so nobody sees from outside when that is. test_setup.py has it
    for name, waits in (("save", [0.2]), ("test", []), ("env", [0])) * begins + (("copy2", [0, 2]),) * copy:
        for k, wait in enumerate(waits):
            out = m.tool("install")
            check(f"({name})" in out or k, f"{name} is not next: {out}")
            if f"({name})" not in out:           # the last cut came right after the end of this step
                break
            if not m.cut("install --write" + " --qnap-ends" * ("--qnap-ends" in out), wait):
                check(name == "env", f"{name} has damaged the settings of U-Boot")
                n.burn(mkflash.ENV, m.old[mkflash.ENV:mkflash.ENV + mkflash.BLOCK])
            # Without a copy in the flash that starts, U-Boot has to start a disk, and that is an alert as soon as the head is there
            chip = n.chip()
            got = m.up(alerts="flash" * (chip[mkflash.HEAD:].startswith(emu.L["FLASH_MAGIC"].encode()) and flash_model.system(chip, 2) != "ours"))
            seen.append(f"{name}: {got}")
        out = m.tool("install")
        if f"({name})" in out:
            out = m.tool("install --write" + " --qnap-ends" * ("--qnap-ends" in out))
        if name in ("env", "copy2") and "Restart now" in out:
            n.reboot()
            got = m.up()
    out = m.tool("install")
    check("(wrong)" in out and got == "copy 2" if copy else "(copy2)" in out and got in ("a", "b"), f"at the end {got!r} has started, and after the cuts {seen}. Next: {out}")
    note("The plug pulled in the middle of each step, and what started then", ", ".join(seen))


@test("The power fails while the second copy is written, and on the way back: something of ours starts, and it goes on")
def flash_later_cuts(s):
    m = Moving(s)
    n = m.n
    wrong, right, back = s.case("the second copy with a wrong byte"), s.case("the second copy"), s.case("the way back")
    # flash_setup shows that the chip looks like this after each of these steps
    if wrong:
        check(m.begin(None, s.image, "setup=copy2 before\\n") == "copy 2", "the first copy")
    elif right:
        check(m.begin(s.image, s.image, "setup=wrong before\\n", wrong=True) == "copy 2", "the wrong byte")
    else:
        check(m.begin(s.image, s.image, "installed=yes\\n") == "copy 1", "the installation")
    seen = []
    for name, waits in (("wrong", (0.1, 3)),) * wrong + (("right", (0,)),) * right:
        for k, wait in enumerate(waits):
            here = f"({name})" in m.tool("install")
            check(here or k, f"{name} is not next")
            if here:                             # else the last cut came right after the end of this step
                m.cut("install --write", wait)
                seen.append(f"{name}: {m.up()}")
        if f"({name})" in m.tool("install"):
            check("Restart now" in m.tool("install --write"), f"{name} does not go on")
            n.reboot()
            m.up()
    check(all(flash_model.system(n.chip(), i) == "ours" for i in ((1, 2) if right or back else (2,))), "the copies are not complete")
    for wait in (0, 1, 4) if back else ():
        if not m.cut("back --write", wait):
            break
        ours = n.chip(mkflash.HEAD, 64).startswith(emu.L["FLASH_MAGIC"].encode())
        seen.append(f"back: {m.up(alerts='flash' * ours if flash_model.system(n.chip(), 1) != 'ours' and flash_model.system(n.chip(), 2) != 'ours' else '')}")
    if back and flash_model.kind(n.chip()) != "none":
        m.tool("back --write")
        check(n.chip() == m.old, "the flash memory is not as before")
        n.reboot()
        check(m.up() in ("a", "b"), "after the way back")
    note("The plug pulled later, and what started then", ", ".join(seen))


@test("From version 2026.12.24.4 to this one and back, before the setup")
def from_four_new(s):
    from_four(s, False)


@test("From version 2026.12.24.4 to this one and back, after the setup and with files")
def from_four_used(s):
    from_four(s, True)


def from_four(s, finished):
    """OLD_IMAGE: the real .4 on the emulator's kernel. It writes no mark and ignores ours."""
    path = os.environ.get("OLD_IMAGE")
    if not path:
        note("Update from version .4", "SKIPPED, no image (OLD_IMAGE)")
        return
    old = open(path, "rb").read()
    make_update(s, s.image, "2099.09.09")  # makes the test's key if there is none
    raw = os.path.join(s.work, "update-this.uimg")
    open(raw, "wb").write(s.image)
    env = dict(os.environ, FEATHER_SIGNING_KEY=open(os.path.join(s.work, "sign.key")).read())
    subprocess.run(["bash", f"{HERE}/../rootfs/sign.sh", raw, raw + ".fth", "this"], env=env, check=True, capture_output=True)
    version = lambda i: "VERSION=" + i[32:64].rstrip(b"\0").decode().removeprefix("feathernas-")
    host = "sha256sum < /etc/dropbear/dropbear_ed25519_host_key"
    trail = []

    def now(image, slot, disks, name, marked):
        check(n.reachable(), "SSH")
        at_noon(n)  # what is stored is counted here
        s.up()
        check(n.sh("grep VERSION /etc/feather-release") == version(image), n.sh("cat /etc/feather-release"))
        got = n.sh(NAME)
        check(got == f"{name}\nloaded", f"{version(image)}: {got}")
        check(n.sh(host) == key, f"{version(image)}: another SSH key, so the settings are not the same")
        b = [d.settings()[-1] for d in disks]
        check(b[0][:2] == b[1][:2] and b[0][1] in (None, mark()), f"{version(image)}: marks {[(q[0], q[1]) for q in b]}")
        # .4 may have stored something of its own already, without a mark
        check(marked is None or (b[0][1] is not None) == marked, f"{version(image)}: marks {[(q[0], q[1]) for q in b]}")
        marked = b[0][1] is not None
        st = json.loads(n.sh("/usr/lib/feather/update status"))
        check(st["slot"] == slot and st["state"] == "good", f"{st}")
        trail.append(f"{version(image)[8:]}, settings {b[0][0]}{' with' if marked else ' without'} mark")
        return b[0][0]

    n = s.fresh("four")
    disks = [s.disk("a.img"), s.disk("b.img")]
    for d in disks:
        d.make_area(old, "a", s.seed())
    check(n.start(disks=disks) == "a", "boot loader")
    check(n.reachable(), "SSH")
    if finished:
        b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=True)
        after_setup(s, n, b, older=True, look=None)
        name = "wohnzimmer"
    else:
        name = "feathernas"
    s.up()
    n.sh("/usr/lib/feather/boot-ctl good first; " + KEEP)
    key = n.sh(host)
    setup_code = lambda: n.sh("cat /etc/feather/setup-code 2> /dev/null || true")
    code = setup_code()
    first = now(old, "a", disks, name, False)
    trail[-1] = f"{'after' if finished else 'before'} the setup: " + trail[-1]
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; cat > /tmp/u.img", data=open(raw + ".fth", "rb").read())
    out = n.ssh("FORCE=1 /usr/lib/feather/update install /tmp/u.img", seconds=200) + n.err
    check(n.code == 0, f"install: {out}")
    n.reboot()

    def fine(image, look):
        """The page and the files, as the owner sees them"""
        check(page_look(n) == look, f"{version(image)}: the look is {page_look(n)}, not {look}")
        if not finished:
            check(Browser(n).ask("/api/hello")[1]["phase"] == "claim" and setup_code() == code, "the setup page")
            return
        b = Browser(n)
        c, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
        check(c == 200 and j.get("ok"), f"{version(image)}: login: {c} {j}")
        after_setup(s, n, b, older=image is old, look=look)
        check(s.status()["state"] == "ok", f"{s.status()}")
    check(n.start(disks=disks) == "b", "the new version was not started")
    second = now(s.image, "b", disks, name, True)
    # Once for all that the new version changes, and once more if the second disk came later
    log = n.sh("dmesg | grep settings: || true")
    check(first < second and 1 <= log.count("settings: stored") <= 2, f"stored too often: {first} -> {second} {log}")
    # Nobody has chosen a look yet
    fine(s.image, "sunset")
    n.sh(CTL + "look midnight")
    # The way back. The old version reads the settings with the mark, and stores some without
    n.sh("/usr/lib/feather/update rollback", seconds=300)
    n.reboot()
    check(n.start(disks=disks) == "a", "going back")
    now(old, "a", disks, name, None)
    fine(old, None)
    for i in range(2 if finished else 1):  # one or both places without a mark
        n.sh(f"echo {i} > /etc/feather/some-setting; {KEEP}")
    third = now(old, "a", disks, name, False)
    check(all(d.settings()[-1][2].get("etc/feather/look") == b"midnight\n" for d in disks), "the old version has dropped a setting that it does not know")
    n.sh("/usr/lib/feather/update rollback", seconds=300)
    n.reboot()
    check(n.start(disks=disks) == "b", "forward again")
    now(s.image, "b", disks, name, True)
    check(n.sh("cat /etc/feather/some-setting") == ("1" if finished else "0"), "what the old version stored is lost")
    fine(s.image, "midnight")
    check(disks[0].settings()[-1][0] > third, "number")
    # And the next start writes nothing
    last = disks[0].settings()[-1][0]
    n.reboot()
    n.start(disks=disks)
    now(s.image, "b", disks, name, True)
    check(disks[0].settings()[-1][0] == last, "stored again without a change")
    note("Update from version .4 and back", " -> ".join(trail))


# --- Board, watchdog, faults ---

@test("Fan, light, power button")
def board(s):
    n = s.mirror()
    pic = n.pic
    check([x for _, x in pic.log[:3]] == ["fan-high", "watchdog-off", "status-green-2hz"], f"first commands: {pic.log[:5]}")
    check(n.wait(lambda: pic.last("status") == "status-green", 60), f"light: {pic.last('status')}")
    for temp, want in ((30, "fan-silence"), (42, "fan-medium"), (60, "fan-high"), (70, "fan-full"), (33, "fan-low")):  # each level ends a few degrees below its start
        pic.temp = temp
        check(n.wait(lambda: pic.last("fan") == want, 30), f"{temp} degrees: {pic.last('fan')}, expected {want}")
    pic.temp = 38
    time.sleep(8)
    check(pic.last("fan") == "fan-low", f"38 degrees, coming from below: {pic.last('fan')}")
    t = time.time()
    n.sh("kill -9 $(pidof feather-board)")
    check(n.wait(lambda: "fan-high" in pic.since(t), 20), "the fan did not go to high when its program died")
    check(n.wait(lambda: pic.last("fan") == "fan-low", 40), "the program did not come back")
    # Fan stuck: three reports
    for _ in range(3):
        pic.send(0x73)
        time.sleep(1)
    check(n.wait(lambda: pic.last("status") == "status-red-2hz" and pic.last("fan") == "fan-full", 20), "no alarm for a stuck fan")
    pic.send(0x74)
    check(n.wait(lambda: pic.last("status") == "status-green", 20), "the alarm did not end")
    pic.send(0x40)
    check(n.ended() == "off", "the power button did not switch off")
    check(pic.last("fan") == "fan-high", f"fan at the end: {pic.last('fan')}")
    s.again([s.a, s.b])
    log = n.sh("dmesg")
    check("not clean" not in log and "recovering journal" not in log and s.status()["action"] == "idle", "the power button did not leave the disks clean")
    n.is_mirror = True


@test("Buttons on the case: reset does nothing, the copy button copies a USB stick")
def buttons(s):
    n = usb_nas(s, s.mirror(), "button")
    done = []
    for i in (0, 1):  # which one is the keyboard is not the same at every start
        n.ssh(f"cat > /tmp/buttons{i}; chmod 755 /tmp/buttons{i}; /tmp/buttons{i}", data=emu.give_buttons(i))
        done.append(n.code == 0)
    check(done.count(True) == 1, f"the keyboard of the emulator: {done}")
    # It beeps once when the NAS is ready, and again when it is started again
    check(n.wait(lambda: "beep-short" in n.pic.since(n.began), 30), "no beep that says ready")
    began = time.time()
    n.sh("sv restart board")
    check(n.wait(lambda: "1 button device(s)" in n.sh("dmesg | grep 'started on' | tail -n 1"), 20), "the emulator has no buttons")
    check(n.wait(lambda: "beep-short" in n.pic.since(began), 30), "no beep after it was started again")
    began = time.time()
    n.press("f11")
    check(n.wait(lambda: "reset button pressed, nothing to do" in n.ssh("dmesg"), 20), "the reset button was not seen")
    d = os.path.join(n.work, "stick")
    os.makedirs(d)
    rnd_file(f"{d}/x.bin", 300000, 4)
    check("beep-short" not in n.pic.since(began), "a beep for a button that does nothing")
    at = n.plug_stick(stick_image(n, "press", d))
    check(n.wait(lambda: n.sh(PACK + "usb-sticks"), 30), "the stick is not there")
    _, j, told = usb_after(n, lambda: n.press("f12"))
    check("copy button pressed" in n.sh("dmesg") and n.lit.count("beep-short") == 2, f"one beep for the press and one at the end: {n.lit}")
    check(j["files"] == 1 and told["ok"], f"{j} {told}")
    usb_same(n, "PRESS", d)
    n.pull_stick(at)
    began = time.time()
    n.press("f12")
    check(n.wait(lambda: "beep-long" in n.pic.since(began), 30), "no long beep without a stick")


@test("Hanging system: the watchdog resets the box")
def watchdog(s):
    n = s.mirror()
    n.sh("kill -STOP $(pidof feather-board)")
    check(n.ended(90) == "reset", "no reset")
    check("WATCHDOG" in n.events, f"events: {n.events}")
    s.again([s.a, s.b])
    check(s.status()["state"] == "ok", f"{s.status()}")
    n.is_mirror = True


@test("No program can be started any more: the watchdog resets the box")
def no_programs(s):
    n = s.mirror()
    # The sign of life that feather-board looks for once a minute. It does not depend on any disk
    n.sh("mv /bin/true /bin/true.gone")
    t = time.time()
    check(n.ended(600) == "reset" and "WATCHDOG" in n.events, f"no reset: {n.events}")
    note("From the last program that could be started to the reset", f"{(time.time() - t) / 60:.1f} min")
    s.again([s.a, s.b])
    n.is_mirror = True


@test("A disk of the mirror falls silent: no reset, the page answers")
def silent_disk(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    s.again([s.a, s.b], odd=True)
    b = Browser(n)
    m = re.search(r"[Ss]etup code[^\n]*: (\S+)", n.sh("/usr/lib/feather/feather-ctl admin code"))
    code, j = b.ask("/api/claim", [("name", "robin"), ("password", PW), ("code", m.group(1))])
    check(code == 200, f"login: {code} {j}")
    seen = []
    for seconds, both in ((25, False), (25, True)):
        for wait in (1, 2, 3, 5):  # the kernel writes its notes about the mirror some seconds after a small write
            what = f"{'both disks' if both else 'one disk'} silent for {seconds} s, {wait} s after a small write"
            n.sh("dd if=/dev/zero of=/srv/data/Files/s bs=64k count=20 conv=fsync 2> /dev/null; "
                 f"dd if=/dev/zero of=/srv/data/Files/s2 bs=64k count=1 seek={int(time.time()) % 9000} conv=fsync 2> /dev/null", seconds=200)
            time.sleep(wait)
            n.fault(1, silent=True)
            if both:
                n.fault(0, silent=True)
            start, worst = time.time(), 0
            while time.time() - start < seconds and n.alive():
                t = time.time()
                code, j = b.ask("/api/live", seconds=60)
                check(code == 200, f"{what}: page: {code}")
                worst = max(worst, time.time() - t)
                time.sleep(1)
            n.fault(0)
            n.fault(1)
            time.sleep(8)
            check(n.alive(), f"{what}: the NAS was reset, {n.events}")
            check(worst < 8 * emu.SLOW, f"{what}: the page stood still for {worst:.0f} s")
            seen.append(worst)
            check(n.wait(lambda: s.status()["state"] == "ok" and s.status()["action"] == "idle", 300, 3), f"{what}: the mirror did not recover: {s.status()}")
    check(n.wait(lambda: n.pic.last("status") == "status-green", 60), f"light: {n.pic.last('status')}")
    note("A disk that does not answer for 25 s, 8 times", f"no reset, the page answered within {max(seen):.1f} s")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True


@test("A disk that answers no read, or much too slowly, from the first moment: the NAS starts without it, and says so")
def mute_from_start(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 8 << 20, 1)
    if not s.case("no answer at all"):
        n.smb("put src.bin mute.bin")  # what the other cases read
        n.sh("sync")
    else:
        n.reboot()
        t = time.time()
        s.again([s.a, s.b], odd={1: {"silent": True}})
        note("Start with a disk that answers no read", f"ready after {time.time() - t:.0f} s")
        check(s.status()["state"] == "degraded", f"{s.status()}")
        check(disk_names(n)[1] + " does not answer, or much too slowly, so the NAS runs without it" in alerts(n), f"nobody says so: {alerts(n)}")
        check("starting without them" in n.console(), "the kernel did not have to wait: this test proves nothing")
        check(Browser(n).ask("/api/hello")[0] == 200, "page")
        n.smb("put src.bin mute.bin")
        # Not a general "sync": that waits for the silent disk as well, for as long as the kernel tries to read it
        check(n.sh("sync -f /srv/data/Files/mute.bin; sha256sum /srv/data/Files/mute.bin", seconds=200).startswith(want), "mute.bin")
        # Restart and switch off, while the kernel still waits for that disk
        t = time.time()
        check(n.reboot() == "reset", f"no restart: {n.console()[-800:]}")
        note("Restart while a disk does not answer", f"{time.time() - t:.0f} s until it begins, emulator")
        s.again([s.a, s.b], odd={1: {"silent": True}})
        t = time.time()
        n.ssh("poweroff")
        check(n.wait(lambda: "switch-off" in n.pic.since(t), 90), f"not switched off: {n.pic.since(t)} {n.console()[-800:]}")
        n.ended()
        # It answers again: back into the mirror by itself, because nothing of it was thrown out
        s.again([s.a, s.b])
        check(n.wait(lambda: s.status()["state"] == "ok" and s.status()["action"] == "idle", 300, 3), f"it was not taken back: {s.status()} {alerts(n)}")
        check("does not answer" not in alerts(n), alerts(n))
    for delay in s.cases((1, 3, 10), lambda x: f"{x} s for each answer"):
        n.reboot()
        t = time.time()
        s.again([s.a, s.b], odd={1: {"delay": delay}})
        note(f"Start with a disk that needs {delay} s for each answer", f"ready after {time.time() - t:.0f} s, {s.status()['state']}")
        n.fault(1)
        check(n.sh("sha256sum /srv/data/Files/mute.bin", seconds=200).startswith(want), f"{delay} s: mute.bin")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True


AREA_END = emu.L["AREA_LBA"] + emu.L["AREA_SECTORS"]  # here begins the partition with the data


def replace_says(n, disk):
    """What "Replace" answers. The NAS may still be busy with these disks, on a slow computer for longer than "Replace" waits. That erases nothing,
    but it is not the answer that counts"""
    end = n.now() + 300 * emu.SLOW
    while "disks are busy" in (out := n.ssh(f"/usr/lib/feather/disks replace {disk}", seconds=300) + n.err) and n.now() < end:
        time.sleep(2)
    return out


def alerts(n):
    return n.sh("for f in /run/feather/alerts/*; do [ ! -e $f ] || echo \"${f##*/}: $(cat $f)\"; done")


def disk_names(n):
    """What the messages call the disk sda and the disk sdb. The test "bay_names" compares that with the page"""
    return [n.sh(f"/usr/lib/feather/disk-name known {d}") for d in ("sda", "sdb")]


def short(name):
    """In a sentence that has the serial number already"""
    return name.split(" (")[0]


def notes(n):
    """What is over but good to know. Each line is a sentence for the page"""
    out = n.sh("cat /etc/feather/notes/* /run/feather/notes/* 2> /dev/null || true")
    check(all(re.fullmatch(r"[A-Z].* .*\.", x) for x in out.splitlines()), f"that is no sentence for people: {out!r}")
    return out


def owner(n):
    """The page, signed in. The first time with the setup code"""
    b = Browser(n)
    if exists(n, "/etc/feather/admin"):
        code, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
    else:
        m = re.search(r"[Ss]etup code[^\n]*: (\S+)", n.sh("/usr/lib/feather/feather-ctl admin code"))
        code, j = b.ask("/api/claim", [("name", "robin"), ("password", PW), ("code", m.group(1))])
    check(code == 200, f"login: {code} {j}")
    return b


def find(disk, words):
    """The sector where this text begins"""
    with open(disk.path, "rb") as f:
        at = AREA_END * 512
        while True:
            f.seek(at)
            b = f.read(4 << 20)
            i = b.find(words)
            if i >= 0:
                return (at + i) // 512
            if len(b) < 4 << 20:
                raise Failed("the text is not on the disk")
            at += len(b) - 4096


def marked_file(s):
    """A file whose blocks can be found on the disks. Returns its checksum, after everything is on the disks"""
    n = s.nas
    text = os.path.join(n.work, "marked.bin")
    with open(text, "wb") as f:
        for i in range(2048):
            f.write(b"MARK%08d" % i + os.urandom(4084))
    out = n.smb("put marked.bin marked.bin")
    check(n.code == 0, out)
    n.sh("sync")
    time.sleep(3)
    return sha(text)


def unread_line(n, disk, sector):
    """Has the kernel said that this place cannot be read? It says so nowhere else, and it names the start of what it wanted to read"""
    for more in (2, 1, 0):
        if any(sector - 4096 < int(x) < sector + 8 for x in n.sh(f"dmesg | sed -n 's/.* error, dev {disk}, sector \\([0-9]*\\) op 0x0:(READ).*/\\1/p'").split()):
            return True
        if more:
            # At most 10 such lines in 5 seconds, and other places may have used them up. So wait, and read it from the disk again
            time.sleep(6)
            n.sh("echo 3 > /proc/sys/vm/drop_caches; cat /srv/data/Files/marked.bin > /dev/null 2>&1 || true", seconds=200)
    return False


# Writes into a file at the place that it has already
OVER = "dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=4 conv=notrunc"


@test("The last disk refuses to be written: no copy looks successful for long, everybody is told")
def refusing_disk(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("put src.bin old.bin")
    marked_file(s)
    one, two = find(s.b, b"MARK00000500"), find(s.b, b"MARK00000900")
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    # With two disks, a place that one of them refuses is no danger. But the owner should know
    n.fault(1, bad_write=[[one, 32]])
    n.sh(f"{OVER} seek=500; sync", seconds=300)
    check(n.wait(lambda: f"spots: {disk_names(n)[1]} has spots" in alerts(n), 90, 3), f"no message about the spots: {alerts(n)} {n.sh('cat /sys/block/md0/md/dev-*/bad_blocks /sys/block/md0/md/dev-*/state')}")
    note("One of two disks refuses a place", alerts(n))
    # Now the good one dies. The other one goes on, although it has given up some spots earlier. "watch" has to look once in between:
    # it cannot know whether what it sees for the first time then is older, and in doubt it stops everything
    n.rest(25)
    n.fault(0, fail=True)
    out = n.smb("put src.bin x.bin")
    n.sh("sync", seconds=300)
    check(n.wait(lambda: s.status()["missing"] == 1, 120, 3), f"{s.status()}")
    n.rest(45)
    out = n.smb("put src.bin after.bin")
    check(n.code == 0 and "NT_STATUS" not in out and "readonly" not in alerts(n), f"one disk is enough: {out} {alerts(n)}")
    # And then it refuses something new
    n.fault(1, bad_write=[[one, 32], [two, 32]])
    started, accepted = time.time(), 0
    n.sh(f"{OVER} seek=900")
    while time.time() - started < 240:
        out = n.smb(f"put src.bin last{accepted}.bin")
        if n.code or "NT_STATUS" in out:
            break
        accepted += 1
        time.sleep(1)
    refused = time.time() - started
    check("WRITE_PROTECTED" in out, f"what the PC hears after {refused:.0f} s: {out}")
    check(refused < 90 * emu.SLOW, f"copies looked successful for {refused:.0f} s")
    check(n.wait(lambda: "readonly: Nothing is saved any more: the disks do not accept new files" in alerts(n) and "spots" not in alerts(n), 60, 2), f"no message: {alerts(n)} {n.sh('dmesg | tail -20')}")
    check(n.wait(lambda: n.pic.last("status") == "status-red" and "beep-long" in n.pic.since(started), 30), f"light and sound: {n.pic.since(started)}")
    note("The last disk refuses to be written", f"{accepted} copies of 24 MB looked successful, after {refused:.0f} s every copy was refused: {out.splitlines()[-1][:90]}")
    out = n.smb("get old.bin back.bin")
    check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"old files must stay readable: {out}")
    n.rest(60)
    check(n.pic.since(started).count("beep-long") == 1 and "readonly" in alerts(n), f"one beep, and the message stays: {n.pic.since(started)}")
    # A restart helps for the moment. If the disk still refuses the place, it stops again and says that it must be replaced
    n.ssh("reboot", seconds=30)
    if n.ended(300) is None:
        raise Failed("no restart: " + n.console()[-800:])
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.fault(1, bad_write=[[one, 32], [two, 32]])  # a new start of the emulator has made it good
    check("readonly" not in alerts(n) and s.status()["missing"] == 1, f"after the first restart: {alerts(n)} {s.status()}")
    out = n.smb("put src.bin again.bin")
    check(n.code == 0 and "NT_STATUS" not in out, f"no copy after the first restart: {out}")
    n.sh(f"{OVER} seek=900")
    check(n.wait(lambda: "readonly:" in alerts(n), 120, 2), f"it did not stop again: {alerts(n)} {n.sh('dmesg | tail -20')}")
    check("If this message comes back, the disk has to be replaced" in alerts(n), alerts(n))
    note("After a restart, with a disk that still refuses the place", "works at first, stops again at the next lost write")
    # Now the disks work again
    n.fault(0)
    n.fault(1)
    n.ssh("reboot", seconds=30)
    if n.ended(300) is None:
        raise Failed("no restart: " + n.console()[-800:])
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(n.sh("sha256sum /srv/data/Files/old.bin").startswith(want), "old.bin is damaged")
    check("readonly" not in alerts(n), f"after the restart: {alerts(n)}")
    want_note = r"The disks could not store everything on \d+ \w+ at \d\d:\d\d\. Files that were saved shortly before may be missing, although the PC has shown no error\."
    check("lost its power" not in notes(n) and "by itself" not in notes(n), f"the disks were the reason, nothing else: {notes(n)!r}")
    check(re.search(want_note, notes(n)), f"what may be missing: {notes(n)!r} {n.sh('dmesg | grep -i \"fsck\\|data:\\|with errors\" | tail')}")
    check(("lost+found" in notes(n)) == (n.sh("ls -A /srv/data/lost+found") != ""), f"lost+found: {notes(n)}")
    check("other settings" not in notes(n), f"Disk 1 only had an earlier state of the same settings: {notes(n)!r}")
    note("After the restart", notes(n).replace("\n", "; "))
    out = n.smb("put src.bin new.bin")
    check(n.code == 0 and "NT_STATUS" not in out, f"no copy after the restart: {out}")
    # It stays until somebody has read it
    check(s.synced() is None and n.reboot() and s.boot([s.a, s.b], odd=True) and s.up(), "restart")
    check(re.search(want_note, notes(n)), f"forgotten after another restart: {notes(n)!r}")
    b = owner(n)
    text = next(t for t in b.ask("/api/live")[1]["notes"] if "could not store" in t)
    b.do("note", "read", text)
    # Only the note: the same words are in the message about the other disk, see below
    live = b.ask("/api/live")[1]
    check(not any(re.search(want_note, x) for x in live["notes"] + live["alerts"]) and not re.search(want_note, notes(n)), f"read, but still there: {live['notes']} {live['alerts']} {notes(n)}")
    # What this disk had refused while there were two is only on the other one. So that one is not taken back by itself, see "only_on_partner"
    check(re.search("mirror: Disk .* still has files that Disk .*, the disk in use, could not store", alerts(n)) and s.status()["missing"] == 1, f"the other disk: {s.status()} {alerts(n)}")


@test("One of two disks: a bad spot is no reason to throw it out, also a slow one. A dying one is out soon, and nothing is missing later")
def dying_disk(s):
    """kernel/patches/fixes/0012. Without it, a mirror stood still for 400 s while md tried each sector of a dying disk"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    one = find(s.b, b"MARK00000500")
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 48 << 20, 1)
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    spots = lambda: n.sh("cat /sys/block/md0/md/dev-sdb2/bad_blocks")
    # Each request takes 4 s, and a refused one is tried six times. So this spot alone needs longer than the 15 s of the patch
    n.fault(1, bad_write=[[one, 8]], delay=4)
    t = time.time()
    n.sh(f"{OVER} seek=500; sync -f /srv/data", seconds=600)
    check(n.wait(lambda: spots() != "", 300, 3), f"the disk has refused nothing: {s.status()}")
    took = time.time() - t
    n.fault(1)
    n.rest(10)
    check(s.status()["missing"] == 0 and "failed-" not in alerts(n), f"thrown out for one bad spot: {s.status()} {alerts(n)} {n.sh('dmesg | grep -i raid1 | tail -5')}")
    check(spots().split()[1:] == ["8"], f"more than one spot: {spots()!r}")
    check(took > 15, f"only {took:.0f} s, this proves nothing")
    note("One bad spot that takes long", f"{took:.0f} s, and the disk stays in the mirror")
    # Twenty small requests, each refused: the limit counts in one request, so the disk stays in. The page says that it has spots, and everything
    # is on the other disk and is read from there
    places = range(600, 1000, 20)
    n.fault(1, bad_write=[[find(s.b, b"MARK%08d" % i), 8] for i in places])
    n.sh("dd if=/dev/urandom of=/tmp/small bs=4k count=20 2> /dev/null; "
         f"i=0; for at in {' '.join(map(str, places))}; do dd if=/tmp/small of=/srv/data/Files/marked.bin bs=4k count=1 skip=$i seek=$at conv=notrunc 2> /dev/null; "
         "sync -f /srv/data; i=$((i + 1)); done", seconds=900)
    n.fault(1)
    check(len(spots().splitlines()) == 21, f"not every place was refused: {spots()!r}")
    check(s.status()["missing"] == 0 and n.wait(lambda: f"spots: {disk_names(n)[1]} has spots that it cannot store" in alerts(n), 90, 3), f"{s.status()} {alerts(n)}")
    same = n.sh(f"echo 3 > /proc/sys/vm/drop_caches; i=0; for at in {' '.join(map(str, places))}; do dd if=/srv/data/Files/marked.bin bs=4k count=1 skip=$at 2> /dev/null; done | "
                "cmp - /tmp/small && echo same", seconds=300)
    check(same == "same", f"what was refused is not on the other disk: {same}")
    # Now it takes md's notes, but none of the data. Not "from some place on": the files can all be in front of that, and then only a few blocks
    # of the journal are refused, which is no reason to throw it out
    data = int(n.sh("mdadm --examine /dev/sdb2 | sed -n 's/^ *Data Offset : *\\([0-9]*\\).*/\\1/p'"))
    n.fault(1, bad_write=[[AREA_END + data, 6_000_000]])
    t = time.time()
    out = n.smb("; ".join(f"put src.bin new{i}.bin" for i in range(3)), seconds=900)
    n.sh("sync -f /srv/data", seconds=900)
    took = time.time() - t
    check(n.code == 0 and "NT_STATUS" not in out, f"the other disk is fine: {out}")
    check(n.wait(lambda: s.status()["missing"] == 1 and f"failed-sdb: {disk_names(n)[1]} stopped working" in alerts(n), 90, 3), f"nobody says that it is out: {s.status()} {alerts(n)}")
    check("readonly" not in alerts(n), f"saving must go on: {alerts(n)}")
    check(took < 150 * emu.SLOW, f"144 MB took {took:.0f} s")
    note("144 MB while one disk dies", f"on the other disk after {took:.0f} s, emulator")
    # It works again: what it has missed must be filled in, by the marks in the bitmap
    n.fault(1)
    n.sh("/usr/lib/feather/disks retry", seconds=200)
    check(n.wait(lambda: s.status()["state"] == "ok" and s.status()["action"] == "idle", 600, 3), f"not taken back: {s.status()} {alerts(n)}")
    # The spots from before are still noted: md writes them again in a repair, a comparison leaves them out
    for what in ("repair", "check"):
        n.sh(f"echo {what} > /sys/block/md0/md/sync_action")
        time.sleep(3)
        s.synced()
    check(n.sh("cat /sys/block/md0/md/mismatch_cnt") == "0" and spots() == "", f"the disks differ: {n.sh('cat /sys/block/md0/md/mismatch_cnt')} {spots()!r}")
    # And from the disk that was out, alone
    n.reboot()
    s.boot([None, s.b], odd=True)
    s.up()
    for i in range(3):
        check(n.sh(f"sha256sum /srv/data/Files/new{i}.bin", seconds=200).startswith(want), f"new{i}.bin is damaged on the disk that was out")


@test("One disk is dead, and the other one refuses a long stretch: everybody is told while it still hangs, also after a power cut")
def refusing_stretch(s):
    """md tries a refused request again, each sector alone. Meanwhile nobody else gets an answer, also not whoever wants to stop the
    file system. In v12 the service "watch" hung there: no message, no red light, and nothing after the restart"""
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 48 << 20, 1)
    n.smb("put src.bin before.bin")
    n.sh("sync")
    journal = find(s.b, b"\xc0\x3b\x39\x98\x00\x00\x00\x04")  # its first block, of 32 MB
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    n.fault(0, fail=True)
    out = n.smb("put src.bin one.bin")
    check(n.code == 0 and "NT_STATUS" not in out, f"one disk is enough: {out}")
    n.sh("sync -f /srv/data", seconds=200)
    check(n.wait(lambda: s.status()["missing"] == 1 and "failed-sda" in alerts(n), 120, 3), f"{s.status()} {alerts(n)}")
    n.rest(25)
    # Only files, not the journal: without it the file system would stop by itself, and nobody would have to
    begin = AREA_END + 300_000
    check(begin < journal, f"the journal is at {journal}, this test proves nothing")
    # A dying disk takes its time. Without the delay a request of 1 MB is over after 10 to 100 s, and the test would depend on chance
    files = [[begin, journal - 8 - begin], [journal + 65536 + 8, 6_000_000]]
    n.fault(1, bad_write=files, delay=0.3)
    t = time.time()
    first = n.smb("put src.bin two.bin; put src.bin three.bin")
    told = n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 120, 2)
    check(told, f"files are lost, and nobody says so: {first} {alerts(n)} {n.ssh('dmesg | grep -v Child | tail -15; ps | grep watch')}")
    note("The last disk refuses a long stretch", f"told {time.time() - t:.0f} s after the copy began; the file system {'is stopped already' if n.sh('grep -c emergency_ro /proc/mounts || true') != '0' else 'still waits for the disk'}")
    check(n.wait(lambda: "status-red" in n.pic.since(t) and "beep-long" in n.pic.since(t), 30), f"light and sound: {n.pic.since(t)}")
    n.rest(45)
    check("readonly:" in alerts(n) and "watch:" not in alerts(n), f"the message must stay, and the looks go on: {alerts(n)}")
    # The mark for after the restart waits behind md's repeats, too, each single request of it. Without the limit in the kernel
    # (fixes/0012) that took 621 s with this disk, and after a power cut in that time nobody would have been told. With it 247 s
    # On the disk itself. The log of the kernel is full of errors, older lines are gone
    stored = lambda: any("etc/feather/disks-refused" in x[2] for x in s.b.settings())
    check(n.wait(stored, 400, 3), f"not stored for after the restart: {n.ssh('ls /etc/feather | xargs; cat /run/feather/settings.number')} {[x[0] for x in s.b.settings()]}")
    note("The mark for after the restart", f"on the disk {time.time() - t:.0f} s after the copy began")
    check("readonly:" in alerts(n), f"the message is gone: {alerts(n)}")
    n.kill()  # no power: the worst moment
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(re.search(r"The disks could not store everything on \d+ \w+ at \d\d:\d\d\. Files that were saved shortly before may be missing", notes(n)), f"nobody says that files may be missing: {notes(n)!r}")
    check("lost its power" not in notes(n) and "stopped working" not in notes(n), f"another reason next to it: {notes(n)!r}")
    check("readonly" not in alerts(n) and n.sh("sha256sum /srv/data/Files/before.bin").startswith(want), f"after the restart: {alerts(n)}")
    out = n.smb("put src.bin after.bin")
    check(n.code == 0 and "NT_STATUS" not in out, f"no copy after the restart: {out}")


@test("The last disk refuses everything, also after the restart: all old files can be read over SMB and on the page, and nothing makes it worse")
def only_reading(s):
    """In v15 the data area was not opened at all then: "check that they are plugged in", although everything was still there"""
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("mkdir Old; cd Old; put src.bin a.bin; put src.bin b.bin; mkdir Deeper; cd Deeper; put src.bin c.bin")
    n.sh("sync")
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    n.fault(0, fail=True)
    n.smb("put src.bin newer.bin")
    n.sh("sync -f /srv/data", seconds=200)
    check(n.wait(lambda: s.status()["missing"] == 1 and "failed-sda" in alerts(n), 120, 3), f"{s.status()} {alerts(n)}")
    # The power fails in the middle of many small files, and from then on the disk refuses everything. So the journal stays as it is:
    # some folders point to things that are not there
    n.sh("(cd /srv/data/Files; mkdir small; i=0; while :; do echo $i > small/$i; mkdir -p small/d$((i % 40)); mv small/$i small/d$((i % 40))/; "
         "rm -rf small/d$(((i + 20) % 40)); i=$((i + 1)); done) > /dev/null 2>&1 &")
    n.rest(40)
    n.kill()
    everything = {"bad_write": [[0, os.path.getsize(s.b.path) // 512]]}
    older = hashlib.sha256(s.a.read(AREA_END, 65536)).hexdigest()  # md's notes and the start of the file system
    spare = s.disk("spare.img")
    s.boot([spare, s.b], odd={1: everything})
    s.up(600)
    check(n.wait(lambda: f"readonly: The disk with your files, {disk_names(n)[1]}, does not accept anything new. Everything on it can still be read" in alerts(n), 120, 3),
          f"not opened: {alerts(n)} {n.sh('cat /proc/mdstat; grep srv /proc/mounts; dmesg | grep -v Child | tail -20')}")
    check("before you restart the NAS" in alerts(n) and "Check that they are plugged in" not in alerts(n), f"{alerts(n)}")
    check(re.search(r" /srv/data ext4 ro,", n.sh("cat /proc/mounts")) and n.sh("cat /sys/block/md0/md/array_state") == "readonly", n.sh("grep srv /proc/mounts; cat /sys/block/md0/md/array_state"))
    services = lambda: n.sh("pidof ksmbd.mountd; pidof featherd; sv status /etc/sv/files | sed 's/).*//'")
    before = services()

    def readable(what):
        for f in ("Old/a.bin", "Old/b.bin", "Old/Deeper/c.bin", "newer.bin"):
            folder, name = os.path.split(f)
            out = n.smb(f'cd "{folder or "."}"; get {name} back.bin')
            check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"{what}: {f} over SMB: {out}")
    readable("only the disk that refuses")
    b = owner(n)
    q = urllib.parse.quote

    def page(path, body=None):
        r = urllib.request.Request(b.base + path, data=body and body.encode(), headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
        try:
            with urllib.request.urlopen(r, timeout=300) as a:
                return a.read()
        except urllib.error.HTTPError as e:
            return e.read()
    files = lambda body: [json.loads(x) for x in page("/api/files", body).decode().split("\n") if x]
    names = {x[1] for x in files(f"do=list&path={q('Files/Old')}") if isinstance(x, list)}
    check(names == {"a.bin", "b.bin", "Deeper"}, f"the list on the page: {names}")
    got = files(f"do=get&path={q('Files/Old')}&name=a.bin")[-1]
    check(hashlib.sha256(page("/get/" + got["id"])).hexdigest() == want, f"download on the page: {got}")
    # Nobody may believe that something was saved
    for what in ("put src.bin new.bin", "del newer.bin", "rename newer.bin other.bin", "mkdir new"):
        out = n.smb(what)
        check("WRITE_PROTECTED" in out, f"{what}: {out}")
    got = files(f"do=del&path=Files&name={q('newer.bin')}&how=bin")[-1]
    check(got.get("ok") is False, f"deleted on the page: {got}")
    out = n.ssh("/usr/lib/feather/disks replace sda") + n.err
    check("no other one can be filled from it" in out, f"replace: {out}")
    # What the journal has left behind: an error for this one file at most, and everything goes on
    out = n.smb("cd small; ls; recurse; ls")
    n.ssh("find /srv/data/Files/small -type f -exec cat {} + > /dev/null", seconds=200)
    files(f"do=list&path={q('Files/small')}")
    note("Damaged entries after the power cut", n.sh("dmesg | grep -c 'EXT4-fs error' || true") + " in the log of the kernel")
    check(services() == before, f"a service has started again: {before} -> {services()}")
    readable("after looking into the damaged folder")
    # The other half is there as well, with older files: it is not taken, and not touched
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    s.boot([s.a, s.b], odd={1: everything})
    s.up(600)
    first, second = map(re.escape, disk_names(n))
    words = rf"mirror: {first} has your files as they were on \d+ \w+ at \d\d:\d\d\. If you need those: shut the NAS down, take {second} out and start it again\. Do not erase either of them\."
    check(n.wait(lambda: re.search(words, alerts(n)) and "readonly: The disk with your files" in alerts(n), 120, 3), f"the older half: {alerts(n)}")
    readable("with the older half next to it")
    check(hashlib.sha256(s.a.read(AREA_END, 65536)).hexdigest() == older, "the older half was written")
    # And if it works again, everything is as before
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    s.boot([None, s.b], odd=True)
    s.up(600)
    # A disk that refuses everything has not taken the mark either. The journal is still open from the power cut, and now it is used
    check(n.wait(lambda: "readonly" not in alerts(n), 60, 3) and re.search("could not store everything|lost its power", notes(n)), f"it works again: {alerts(n)} {notes(n)}")
    out = n.smb("put src.bin works.bin")
    check(n.code == 0 and "NT_STATUS" not in out, f"it works again: {out}")
    readable("it works again")


def belong(a, b):
    """Do both disks name each other, and the same mirror?"""
    x, y = a.partner(), b.partner()
    return bool(x and y and x[0] == y[0] and x[2] == y[1] and y[2] == x[1])


SLOW_FILLING = "echo 4000 > /proc/sys/dev/raid/speed_limit_max; echo 1000 > /proc/sys/dev/raid/speed_limit_min"


@test("Three disks: one that went on with a new one, and one that was used instead of it. Neither is touched, and each still has its own files")
def third_disk(s):
    """md says "AA" on both, and the bitmap of the one reaches back far enough. Up to v17 the other one was filled from it, without a word"""
    n = s.mirror()
    s.synced()
    check(belong(s.a, s.b), f"the two disks do not know each other: {s.a.partner()} {s.b.partner()}")
    src = os.path.join(n.work, "src.bin")
    want = {}
    for i, name in enumerate(("old", "only_a", "only_b")):
        want[name] = rnd_file(src, 16 << 20, i + 1)
        os.rename(src, os.path.join(n.work, name + ".bin"))
    n.smb("put old.bin")
    n.sh("sync")
    n.reboot()
    n.is_mirror = False
    # s.b out, a new one in. While it is being filled, something new is saved, and s.a fails
    new = s.disk("new.img")
    s.boot([s.a, new])
    s.up()
    n.sh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 2) and belong(s.a, new) and not belong(s.a, s.b), f"{s.status()} {s.a.partner()} {new.partner()}")
    n.smb("put only_a.bin")
    n.sh("sync; for i in 1 2 3 4 5 6; do echo x > /srv/data/Files/x$i; sync; sleep 1; done", seconds=200)
    n.kill()
    # s.b is used instead, for some time
    for _ in range(2):
        s.boot([None, s.b])
        s.up()
        n.smb("put only_b.bin")
        n.sh("sync; for i in 1 2 3 4 5 6; do echo x > /srv/data/Files/y$i; sync; sleep 1; done", seconds=200)
        n.reboot()
    before = {"only_a": s.a.digest(AREA_END), "only_b": s.b.digest(AREA_END)}
    disks = {"only_a": s.a, "only_b": s.b}
    has = lambda name: n.ssh(f"sha256sum /srv/data/Files/{name}.bin 2> /dev/null", seconds=200).startswith(want[name])
    # Both at the start: one is used, the other one is not touched
    s.boot([s.a, s.b])
    s.up()
    used = [x for x in disks if has(x)]
    check(len(used) == 1 and has("old") and s.status()["missing"] == 1, f"in use: {used} {s.status()}")
    other = "only_b" if used == ["only_a"] else "only_a"
    check(n.wait(lambda: "mirror: Disk " in alerts(n), 60, 3), f"nobody says that there are other files: {alerts(n)}")
    n.ssh("/usr/lib/feather/disks retry", seconds=200)
    n.smb("put old.bin later.bin")
    check(s.status()["missing"] == 1, f"taken back by \"Try again\": {s.status()}")
    n.reboot()
    check(disks[other].digest(AREA_END) == before[other], f"the disk with {other} was written")
    # Alone it has everything that it had
    s.boot([s.a, None] if other == "only_a" else [None, s.b])
    s.up()
    check(has(other) and has("old") and not has(used[0]), f"files of the other disk: {n.sh('ls -la /srv/data/Files')}")
    n.reboot()
    # The same while the NAS is running
    before = s.a.digest(AREA_END)
    s.boot([None, s.b], late=s.a)
    s.up()
    n.plug()
    check(n.wait(lambda: "mirror: Disk " in alerts(n), 90, 3) and s.status()["missing"] == 1 and has("only_b"), f"put in while it runs: {s.status()} {alerts(n)}")
    n.reboot()
    check(s.a.digest(AREA_END) == before, "s.a was written")


@test("The old disk refuses something while a new one is being filled: from that moment on they do not belong together, also weeks later")
def parted_disk(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 48 << 20, 1)
    n.smb("put src.bin old.bin")
    n.sh("sync")
    n.reboot()
    n.is_mirror = False
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    n.sh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 2) and belong(s.a, new), f"{s.status()} {s.a.partner()} {new.partner()}")
    # It takes md's notes and its own ones, but not the new files
    n.fault(0, bad_write=[[AREA_END + 300_000, 6_000_000]])
    n.smb("put src.bin lost.bin; put src.bin lost2.bin")
    check(n.wait(lambda: "readonly:" in alerts(n), 240, 3), f"nobody says it: {alerts(n)}")
    check(n.wait(lambda: (new.partner() or [""] * 3)[2] == "-", 60, 3), f"the new disk does not know that it has ended: {new.partner()}")
    n.wait(lambda: (s.a.partner() or [""] * 3)[2] == "-", 120, 3)
    note("After a refusal during the filling", f"the new disk says {new.partner()[2]!r}, the old one {(s.a.partner() or [0, 0, '?'])[2]!r}")
    n.fault(0)
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    before = new.digest(AREA_END)
    # The old one works again, and both are there. md calls the new one a spare by now, with the same number as the old one. Up to v17 nothing
    # could be started then: "cannot find a valid disk"
    s.boot([s.a, new])
    s.up()
    md = n.sh("for d in sda2 sdb2; do mdadm --examine /dev/$d | grep -E 'Events|Device Role|Array State'; done | xargs")
    check(s.status()["missing"] == 1 and "data:" not in alerts(n) and n.sh("sha256sum /srv/data/Files/old.bin", seconds=200).startswith(want), f"both there: {s.status()} {alerts(n)} {md}")
    check(n.wait(lambda: f"mirror: {disk_names(n)[1]} was being filled and has only a part of your files" in alerts(n), 60, 3), f"both there: {alerts(n)} {md}")
    note("Notes of md after the refusal, the old disk first", md)
    n.reboot()
    # The new one is out. The old one gets far ahead, alone
    s.boot([s.a, None], late=new)
    s.up()
    n.sh("for i in $(seq 30); do echo x > /srv/data/Files/z$i; sync; sleep 0.5; done", seconds=300)
    n.plug()
    check(n.wait(lambda: "has only a part of your files" in alerts(n), 90, 3) and s.status()["missing"] == 1, f"{s.status()} {alerts(n)}")
    n.ssh("/usr/lib/feather/disks retry", seconds=200)
    check(s.status()["missing"] == 1 and n.sh("sha256sum /srv/data/Files/old.bin", seconds=200).startswith(want), f"taken back: {s.status()}")
    n.reboot()
    check(new.digest(AREA_END) == before, "the new disk was written without being asked")


@test("The notes about who belongs together: after an update there are none yet, and a power cut can come between any two of them")
def partner_notes(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    whole = lambda: s.status()["state"] == "ok" and s.status()["missing"] == 0 and "mirror:" not in alerts(n)
    for what, a, b in s.cases((("no notes, as after an update", "", ""), ("only one note", None, ""), ("an old note", "aaaaaaaa:bbbbbbbb:cccccccc:dddddddd", None)), lambda x: x[0]):
        if a is not None:
            s.a.partner(a)
        if b is not None:
            s.b.partner(b)
        s.again([s.a, s.b])
        check(n.wait(whole, 60, 3) and belong(s.a, s.b), f"{what}: {s.status()} {alerts(n)} {s.a.partner()} {s.b.partner()}")
        n.reboot()
    # A disk that was only pulled out and put back: by itself, as always
    if s.case("pulled out and put back"):
        s.again([s.a, None])
        n.sh("echo x > /srv/data/Files/alone; sync")
        n.reboot()
        s.again([s.a, s.b])
        check(n.wait(whole, 120, 3), f"pulled out and put back: {s.status()} {alerts(n)}")
        n.reboot()
    # The same with equal numbers of md, as in a moment when one disk is lost a little before the other one (test "vanished"). Started together, md
    # would take both for complete, and what is missing on one of them would stay missing without a word
    for alone, back in s.cases(((s.a, s.b), (s.b, s.a)), lambda x: f"equal numbers, the disk in bay {1 if x[0] is s.a else 2} is newer"):
        s.again([d if d is alone else None for d in (s.a, s.b)])
        n.sh("head -c 9000000 /dev/urandom > /srv/data/Files/alone; sync")
        n.reboot()
        check(back.md_events() < alone.md_events(), f"the numbers: {back.md_events()} {alone.md_events()}")
        back.md_events(alone.md_events())
        s.again([s.a, s.b])
        what = f"equal numbers, the disk in bay {1 if alone is s.a else 2} is newer"
        check(n.wait(whole, 120, 3) and belong(s.a, s.b), f"{what}: {s.status()} {alerts(n)} {n.sh('cat /proc/mdstat')}")
        s.synced()
        n.sh("echo check > /sys/block/md0/md/sync_action")
        time.sleep(3)
        s.synced()
        check(n.sh("cat /sys/block/md0/md/mismatch_cnt") == "0", f"{what}: something is missing on one of them: {n.sh('cat /sys/block/md0/md/mismatch_cnt')} {alerts(n)}")
        n.reboot()
    # The power fails in "Replace", after the disk was added and before it has its note
    if not s.case("a power cut in Replace, and a stranger"):
        return
    n.is_mirror = False
    new = s.disk("new.img")
    s.boot([s.a, new])
    s.up()
    n.sh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 2) and belong(s.a, new), f"{s.status()} {s.a.partner()} {new.partner()}")
    n.kill()
    s.a.partner("-")
    new.partner("")
    s.boot([s.a, new])
    s.up()
    check(n.wait(lambda: "has only a part of your files" in alerts(n), 60, 3) and s.status()["missing"] == 1, f"it must ask: {s.status()} {alerts(n)}")
    # Slowly again: the limits did not outlive the power cut. On a quick computer this small disk would be filled before "replace" has ended
    n.sh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover" and "mirror:" not in alerts(n), 60, 2) and belong(s.a, new), f"and \"Replace\" must work: {s.status()} {alerts(n)}")
    # The old one is put in by mistake while the new one is out. It is left alone, and that ends nothing: the new one is taken back by itself
    n.sh("echo 200000 > /proc/sys/dev/raid/speed_limit_max")
    s.synced()
    n.reboot()
    before = s.b.digest(AREA_END)
    s.boot([s.a, s.b])
    s.up()
    check(n.wait(lambda: f"mirror: {disk_names(n)[1]} has your files as they were on" in alerts(n), 60, 3) and s.status()["missing"] == 1, f"a stranger: {s.status()} {alerts(n)}")
    n.sh("echo x > /srv/data/Files/meanwhile; sync")
    n.reboot()
    check(s.b.digest(AREA_END) == before, "the old disk was written")
    s.boot([s.a, new])
    s.up()
    check(n.wait(whole, 120, 3) and belong(s.a, new), f"after a stranger: {s.status()} {alerts(n)} {s.a.partner()} {new.partner()}")


def only_part(n):
    """The message about the second disk, that it was being filled and must not be lost. [1]: since when files may be only there, if that is known"""
    return re.search("mirror: " + re.escape(disk_names(n)[1]) + r" was being filled and has only a part of your files\. Files that were saved (?:after (\d+ \w+ at \d\d:\d\d)|last) may be only there\. "
                     r"If you do not miss any, add it again as a new disk, which erases it\.", alerts(n))


@test("A new disk is being filled, the old one dies, and an even older one is put in: nothing on the new one is touched, and the page says so")
def older_half_back(s):
    """The newest files may be only on the half-filled disk then. A first version of the start erased it without a word"""
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("put src.bin old.bin")
    n.sh("sync")
    n.reboot()
    n.is_mirror = False
    # s.b is taken out, a new disk goes in and is filled from s.a. Meanwhile something new is saved
    new = s.disk("new.img")
    s.boot([s.a, new])
    s.up()
    n.sh("echo 4000 > /proc/sys/dev/raid/speed_limit_max; echo 1000 > /proc/sys/dev/raid/speed_limit_min; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 2), f"it is not being filled: {s.status()} {alerts(n)}")
    n.smb("put src.bin newest.bin")
    n.sh("sync; for i in 1 2 3 4 5 6; do echo x > /srv/data/Files/x$i; sync; sleep 1; done", seconds=200)
    check(s.status()["action"] == "recover", f"filled already, this test proves nothing: {s.status()}")
    n.kill()
    # s.a is dead, and somebody puts s.b back
    before = new.digest(AREA_END)
    for what in ("the first start", "one more start"):
        s.boot([s.b, new])
        s.up()
        check(n.sh("sha256sum /srv/data/Files/old.bin", seconds=200).startswith(want) and s.status()["state"] == "degraded", f"{what}: {s.status()} {alerts(n)}")
        check(n.wait(lambda: only_part(n), 60, 3), f"{what}: nobody says that something may be only there: {alerts(n)}")
        n.ssh("/usr/lib/feather/disks retry", seconds=200)
        n.smb("put src.bin later.bin")
        check(only_part(n) and s.status()["missing"] == 1, f"{what}: taken back by \"Try again\": {s.status()} {alerts(n)}")
        if what == "the first start":
            old = re.search("The NAS has started with " + re.escape(disk_names(n)[0]) + r" only\. This disk was last used on (\d+ \w+ at \d\d:\d\d)\. Files that were saved later may be on the other disk\.", notes(n))
            check(old, f"nobody says how old it is: {notes(n)}")
            # Not the time of the other disk: what was saved in between is only there
            check(only_part(n)[1] == old[1], f"two different times: {alerts(n)} {notes(n)}")
        n.reboot()
        check(new.digest(AREA_END) == before, f"{what}: the half-filled disk was written")
    # Only a person erases it
    s.boot([s.b, new])
    s.up()
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    # On a quick computer it may be filled before "replace" has ended. Then the kernel has to say so: "ok" alone proves nothing here
    filled = lambda: s.status()["missing"] == 0 and "md0: recover done" in n.sh("dmesg")
    check(n.wait(lambda: (s.status()["action"] == "recover" or filled()) and "mirror:" not in alerts(n), 60, 2), f"it cannot be replaced: {s.status()} {alerts(n)}")


@test("A new disk is being filled, and the old one refuses to be written: after the restart the complete one is used, not the new one")
def filling_stopped(s):
    """md can only store its notes on the new disk then. In v15 mdadm took that one for the better one, and nothing could be started"""
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("; ".join(f"put src.bin old{i}.bin" for i in range(6)))
    n.sh("sync")
    n.reboot()
    n.is_mirror = False
    new = s.disk("new.img")
    everything = {"bad_write": [[0, os.path.getsize(s.a.path) // 512]]}

    def filling():
        """Disk 1 is the old one, disk 2 is new and is being filled, slowly. Then disk 1 refuses everything"""
        check(n.wait(lambda: s.status()["action"] == "recover", 60, 2), f"it is not being filled: {s.status()} {alerts(n)}")
        time.sleep(8)
        n.fault(0, **everything)
        out = n.smb("put src.bin lost.bin")
        check(n.wait(lambda: "readonly:" in alerts(n), 240, 3), f"nobody says it: {out} {alerts(n)}")
        n.sh("for i in 1 2 3 4 5 6; do echo x > /srv/data/Files/x$i; sleep 1; done 2> /dev/null; true")
        return n.sh("for d in sda2 sdb2; do mdadm --examine /dev/$d | grep -E 'Events|Recovery Offset'; done | xargs")

    def all_there(what):
        for i in range(6):
            check(n.sh(f"sha256sum /srv/data/Files/old{i}.bin", seconds=200).startswith(want), f"{what}: old{i}.bin")
    slow = "echo 4000 > /proc/sys/dev/raid/speed_limit_max; echo 1000 > /proc/sys/dev/raid/speed_limit_min"
    s.boot([s.a, new], odd=True)
    s.up()
    n.sh(slow)
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    md = filling()
    note("Notes of md, the old disk first", md)
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    # It still refuses: only reading, and not from the new one
    s.boot([s.a, new], odd={0: everything})
    s.up(600)
    check(n.wait(lambda: f"readonly: The disk with your files, {disk_names(n)[0]}, does not accept anything new" in alerts(n) and f"mirror: {disk_names(n)[1]} was just being filled and has only a part of your files" in alerts(n), 120, 3),
          f"the old disk still refuses: {alerts(n)} {n.sh('cat /proc/mdstat; dmesg | grep -v Child | tail -20')}")
    all_there("it still refuses")
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    # It works again. The new one is not touched by itself, only a person can know whether something is only there
    s.boot([s.a, new], odd=True)
    s.up(600)
    check(n.wait(lambda: s.status()["state"] in ("degraded", "ok") and "data:" not in alerts(n), 120, 3), f"not started: {s.status()} {alerts(n)} {n.sh('cat /proc/mdstat; dmesg | grep -v Child | tail -20')}")
    all_there("it works again")
    check(n.wait(lambda: only_part(n), 60, 3), f"nobody says what to do: {alerts(n)}")
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["state"] == "ok" and s.status()["action"] == "idle", 900, 5), f"the new disk is not filled: {s.status()} {alerts(n)} {n.sh('dmesg | grep -v Child | tail -20')}")
    # The NAS wants a comparison here as well, and "watch" may have begun with it at this moment. Then the kernel says "busy", and it is running already
    n.sh("echo check > /sys/block/md0/md/sync_action 2> /dev/null || grep -qx check /sys/block/md0/md/sync_action")
    time.sleep(3)
    s.synced()
    check(n.sh("cat /sys/block/md0/md/mismatch_cnt") == "0" and "mirror:" not in alerts(n), f"the halves differ: {n.sh('cat /sys/block/md0/md/mismatch_cnt')} {alerts(n)}")
    n.reboot()
    s.boot([None, new], odd=True)
    s.up()
    all_there("only the new disk")


@test("The last disk refuses only the journal: noticed without another save, and the time in the message is right")
def refusing_journal(s):
    n = s.mirror()
    s.synced()
    small = os.path.join(n.work, "small.txt")
    with open(small, "w") as f:
        f.write("hello")
    n.smb("put small.txt small.txt")
    n.sh("sync")
    journal = find(s.b, b"\xc0\x3b\x39\x98\x00\x00\x00\x04")  # its first block, of 32 MB
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    n.fault(0, fail=True)
    n.sh("dd if=/dev/zero of=/srv/data/Files/w bs=64k count=100 conv=fsync 2> /dev/null", seconds=300)
    check(n.wait(lambda: s.status()["missing"] == 1, 120, 3), f"{s.status()}")
    n.rest(30)  # "watch" has seen the last disk alone
    check("readonly" not in alerts(n), alerts(n))
    n.fault(1, bad_write=[[journal + 8, 60000]])
    when = time.time()
    # The dead disk is noisy and uses up the lines about errors that the kernel writes
    n.sh("for i in 1 2 3 4 5 6 7 8; do dd if=/dev/sda of=/dev/null bs=4k count=9 iflag=direct skip=$i 2> /dev/null & done; "
         "echo x > /srv/data/Files/one-small-file; sync; wait", seconds=200)
    # Nobody saves anything after that
    check(n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 60, 2), f"nobody noticed: {alerts(n)} {n.sh('cat /sys/block/md0/md/dev-*/bad_blocks; dmesg | grep -v Child | tail -20')}")
    note("The last disk refuses the journal", f"noticed after {time.time() - when:.0f} s, without another save")
    check(abs(int(n.sh("cat /etc/feather/disks-refused")) - when) < 90 * emu.SLOW, "the time for the message after the restart is wrong")
    check("NT_STATUS_MEDIA_WRITE_PROTECTED" in n.smb("put small.txt later.txt"), "a copy looks successful")


@test("A place that cannot be read: a full mirror repairs it, the last disk only warns, and saving goes on")
def unreadable_spot(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    whole = marked_file(s)
    one, two = find(s.b, b"MARK00000500"), find(s.b, b"MARK00000900")
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    read = "echo 3 > /proc/sys/vm/drop_caches; sha256sum /srv/data/Files/marked.bin"
    saves = lambda name: (lambda out: check(n.code == 0 and "NT_STATUS" not in out, f"{name}: saving must go on: {out} {alerts(n)}"))(n.smb(f"put src.bin {name}.bin"))

    # A full mirror, one disk has a place that it can neither read nor write: the user notices nothing but the warning
    n.fault(1, bad_read=[[one, 8]], bad_write=[[one, 8]])
    for _ in range(4):  # the mirror reads from either disk
        check(n.sh(read).startswith(whole), "a file of a full mirror is damaged")
    n.sh(f"{OVER} seek=500; sync", seconds=300)
    mixed = n.sh("sha256sum /srv/data/Files/marked.bin")
    check(n.wait(lambda: f"spots: {disk_names(n)[1]} has spots" in alerts(n), 90, 3), f"no warning about the disk: {alerts(n)}")
    saves("full-mirror")
    check(alerts(n).count(":") == 1 and s.status()["state"] == "ok", f"more than the warning about the disk: {alerts(n)} {s.status()}")
    note("Full mirror, one disk has a bad place", alerts(n))
    check(n.sh(read) == mixed, "the content changed")

    # Then the good disk dies, and another place of the last one cannot be read. "write_error" is still set from before
    n.fault(0, fail=True)
    saves("one-disk")
    n.sh("sync", seconds=300)
    check(n.wait(lambda: s.status()["missing"] == 1, 120, 3), f"{s.status()}")
    check("write_error" in n.sh("cat /sys/block/md0/md/dev-sdb2/state"), "the trap of this test is not there")
    n.fault(1, bad_read=[[one, 8], [two, 8]], bad_write=[[one, 8]])
    n.fault(0, fail=True)
    n.smb("get marked.bin back.bin")
    n.sh("echo 3 > /proc/sys/vm/drop_caches; cat /srv/data/Files/marked.bin > /dev/null 2>&1 || true")
    check(unread_line(n, "sdb", two), "the place could be read, this test proves nothing")
    n.rest(45)
    check("readonly" not in alerts(n), f"stopped because of an old file: {alerts(n)} {n.sh('dmesg | tail -30')}")
    saves("after")
    check(n.sh("sync; sha256sum /srv/data/Files/after.bin", seconds=200).startswith(want), "after.bin")
    check("Some spots on the disk cannot be used any more. Files on them are damaged" in alerts(n), f"no warning: {alerts(n)}")
    note("The last disk cannot read a place", alerts(n).replace("\n", "; "))


def fs_block(disk, at, what):
    """Asks debugfs on this computer, while the NAS is off. at: the sector where the file system begins. Returns the sector of the block"""
    out = subprocess.run(["debugfs", "-R", what, f"{disk.path}?offset={at * 512}"], capture_output=True, text=True)
    m = re.search(r"located at block (\d+)|^(\d+)", out.stdout, re.M)
    check(m, f"debugfs {what}: {out.stdout} {out.stderr}")
    return at + int(m[1] or m[2]) * 8


@test("Only one disk, and a place that cannot be read: nothing is written over it, the rest can be copied off, and nothing is lost")
def unreadable_alone(s):
    """e2fsck -fy writes zeros over a block that it cannot read. Up to v17 a block of the inodes cost 16 files, the one of the uppermost folder all names"""
    n = s.mirror()
    s.synced()
    n.sh("cd /srv/data/Files; mkdir many d0 d1 d2 d3 d4; for i in $(seq 60); do head -c 9000 /dev/urandom > many/f$i; done; "
         "for d in d0 d1 d2 d3 d4; do for i in 1 2; do head -c 9000 /dev/urandom > $d/b$i; done; done; sync", seconds=200)

    def sums():
        """name -> hash of each file that can be read"""
        out = n.ssh("cd /srv/data/Files/many && sha256sum f* 2> /dev/null", seconds=300)
        return {name: h for h, name in (x.split("  ") for x in out.split("\n") if x)}
    want = sums()
    check(len(want) == 60, f"{want}")
    folders = {f"d{i}": n.sh(f"cd /srv/data/Files/d{i}; sha256sum *") for i in range(5)}
    at = AREA_END + int(n.sh("mdadm --examine /dev/sda2 | sed -n 's/^ *Data Offset : *\\([0-9]*\\).*/\\1/p'"))
    n.reboot()
    n.is_mirror = False

    def start(*bad):
        s.boot([s.a, None], odd={0: {"bad_read": [[x, 8] for x in bad]}} if bad else True)
        s.up(600)

    def off(fault=False):
        """fault: the file system has noted an error, so the next start looks at everything"""
        if fault:
            n.sh("echo test > /sys/fs/ext4/md0/trigger_fs_error; sync")
        n.ssh("reboot")
        check(n.ended(300), "no restart")

    def why():
        return f"{alerts(n)} {n.sh('grep srv /proc/mounts; cat /run/feather/e2fsck.out; dmesg | grep -v Child | tail -12')}"

    def whole(what):
        check(n.wait(lambda: " /srv/data ext4 rw," in n.ssh("cat /proc/mounts"), 60, 3) and "readonly:" not in alerts(n) and "data:" not in alerts(n), f"{what}: not opened normally: {why()}")
        got = sums()
        check(got == want, f"{what}: not right any more: {sorted(x for x in want if got.get(x) != want[x])} {why()}")

    def only_reading(what):
        check(n.wait(lambda: f"readonly: Some places on the disk with your files, {disk_names(n)[0]}, cannot be read" in alerts(n), 120, 3) and " /srv/data ext4 ro," in n.sh("cat /proc/mounts"), f"{what}: {why()}")
        out = n.smb("mkdir new")
        check("WRITE_PROTECTED" in out, f"{what}: {out}")
        out = n.smb("cd many; get f1 back.bin")
        check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want["f1"], f"{what}: over SMB: {out}")
        got = sums()
        check(all(got[x] == want[x] for x in got), f"{what}: a file with a wrong content")
        return sorted(set(want) - set(got))
    start()
    whole("one disk")
    # Each of these begins with a NAS that runs

    # A block of inodes, and the file system wants to be checked
    if s.case("a block of inodes"):
        off(fault=True)
        place = fs_block(s.a, at, "imap /Files/many/f30")
        old = s.a.read(place, 8)
        start(place)
        lost = only_reading("inodes")
        check("f30" in lost and len(lost) <= 16, f"inodes: these cannot be read: {lost}")
        note("A block of inodes cannot be read", f"{len(lost)} of 60 files give an error, and after it can be read again, all are there")
        off()
        check(s.a.read(place, 8) == old, "the block of the inodes was written over")
        start()
        whole("the inodes can be read again")

    # The uppermost folder. Without it no file can be found, so nothing is opened, but nothing is written over it either
    if s.case("the uppermost folder"):
        off(fault=True)
        place = fs_block(s.a, at, "blocks <2>")
        old = s.a.read(place, 8)
        start(place)
        check(n.wait(lambda: "data: The disk with your files is there, but it is damaged or cannot be read" in alerts(n), 120, 3) and " /srv/data " not in n.sh("cat /proc/mounts"), f"uppermost folder: {why()}")
        off()
        check(s.a.read(place, 8) == old, "the uppermost folder was written over")
        start()
        whole("the uppermost folder can be read again")

    # The superblock: ext4 has a copy
    if s.case("the superblock"):
        off()
        old = s.a.read(at, 8)
        start(at)
        lost = only_reading("superblock")
        check(not lost, f"superblock: these cannot be read: {lost}")
        off()
        check(s.a.read(at, 8) == old, "the superblock was written over")
        start()
        whole("the superblock can be read again")

    # The journal, after a power cut
    if s.case("the journal"):
        n.sh("echo late | dd of=/srv/data/Files/late bs=5 conv=fsync 2> /dev/null")  # not "sync", that writes everything to its place
        n.kill()
        first = int.from_bytes(s.a.read(fs_block(s.a, at, "bmap <8> 0"), 1)[28:32], "big")
        check(first > 0, "the journal is empty, this proves nothing")
        place = fs_block(s.a, at, f"bmap <8> {first}")
        old = s.a.read(place, 8)
        start(place)
        lost = only_reading("journal")
        check(not lost, f"journal: these cannot be read: {lost}")
        off()
        check(s.a.read(place, 8) == old, "the journal was written over")
        start()
        whole("the journal can be read again")
        check(n.ssh("cat /srv/data/Files/late") == "late", "what was only in the journal is lost")

    # In a file: only this one gives an error, everything else goes on
    if s.case("a place in a file"):
        off()
        place = fs_block(s.a, at, "blocks /Files/many/f40")
        start(place)
        got = sums()
        check(sorted(set(want) - set(got)) == ["f40"] and all(got[x] == want[x] for x in got), f"a file: {sorted(set(want) - set(got))}")
        out = n.smb("mkdir saved")
        check(n.code == 0 and "NT_STATUS" not in out and "readonly:" not in alerts(n) and "data:" not in alerts(n), f"a file: saving must go on: {out} {why()}")

    # A folder is damaged, and one that is checked after it cannot be read. "-p" ends at the first one, and "-fn" gives up there. So the repair
    # meets the place that cannot be read: it must end there and not write over it (rootfs/patches/e2fsprogs)
    if s.case("a damaged folder, and one that cannot be read"):
        off(fault=True)
        blocks = sorted((fs_block(s.a, at, f"blocks /Files/{d}"), d) for d in folders)
        damaged, place = blocks[0][1], blocks[-1][0]
        s.a.write(blocks[0][0], bytes(4096))
        old = s.a.read(place, 8)
        start(place)
        lost = only_reading("damaged, and a folder cannot be read")
        check(not lost, f"these cannot be read: {lost}")
        said = n.sh("cat /run/feather/e2fsck.out")
        check("Salvage? yes" in said and "Error reading block" in said and "Force rewrite" not in said, f"the repair did not meet it, this proves nothing: {said}")
        off()
        check(s.a.read(place, 8) == old, "the repair has written over the folder that cannot be read")

        # When it can be read again, the damage is repaired as always
        start()
        whole("a folder was damaged")
        for d, inside in folders.items():
            if d != damaged:
                check(n.sh(f"cd /srv/data/Files/{d}; sha256sum *") == inside, f"the folder {d}")
        found = {x.split()[0] for x in n.ssh("find '/srv/data/lost+found' -type f -exec sha256sum {} +", seconds=200).split("\n") if x}
        check(found == {x.split()[0] for x in folders[damaged].split("\n")}, f"the files of the damaged folder were not found again: {found} {why()}")
        check("lost+found of the data area" in notes(n), f"nobody says that there are parts of files: {notes(n)}")


@test("The last disk refuses a write and is well again after the restart: what it still has can be read, in a file, the journal and the superblock")
def refused_once(s):
    """kernel/patches/fixes/0013. md noted each refused place and never read it again. ext4 writes into its superblock when it stops, the disk refused that as well, and
    then nothing could be opened any more. What was refused while there were two disks stays noted: the other one has taken it, so it is outdated here"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    one, two = find(s.a, b"MARK00000500"), find(s.a, b"MARK00000900")
    at = AREA_END + int(n.sh("mdadm --examine /dev/sda2 | sed -n 's/^ *Data Offset : *\\([0-9]*\\).*/\\1/p'"))
    n.reboot()
    journal = fs_block(s.a, at, "bmap <8> 1")
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.is_mirror = False
    spots = lambda: n.sh("cat /sys/block/md0/md/dev-sda2/bad_blocks")
    mark = lambda i: n.ssh(f"echo 3 > /proc/sys/vm/drop_caches; dd if=/srv/data/Files/marked.bin bs=4k skip={i} count=1 2> /dev/null | head -c 12")
    why = lambda: f"{alerts(n)} {n.sh('grep srv /proc/mounts; cat /sys/block/md0/md/array_state /sys/block/md0/md/dev-*/bad_blocks; dmesg | grep -v Child | tail -15')}"

    # Two disks, and this one refuses a place. The other one has the new content
    n.fault(0, bad_write=[[one, 8]])
    n.sh(f"{OVER} seek=500; sync", seconds=300)
    check(n.wait(lambda: spots() != "", 60, 3) and s.status()["missing"] == 0, f"nothing was refused: {why()}")
    n.fault(0)
    n.reboot()
    check(s.a.read(one, 1)[:12] == b"MARK00000500", "the old content is not there, this proves nothing")
    s.boot([s.a, None], odd=True)
    s.up()
    noted = spots()
    check(noted != "" and mark(500) == "", f"outdated content is given out as the file: {mark(500)!r} {why()}")

    def refuse(what, places, write):
        """It refuses these places once, and works again after the restart"""
        n.rest(25)  # "watch" has seen the disk alone
        n.fault(0, bad_write=places)
        n.ssh(write, seconds=300)
        check(n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 90, 2), f"{what}: nobody says it: {why()}")
        check(n.sh("cat /sys/block/md0/md/array_state") == "broken" and spots() == noted, f"{what}: noted as bad, or not stopped: {why()}")
        n.fault(0)
        n.ssh("reboot")
        check(n.ended(300), "no restart")
        s.boot([s.a, None], odd=True)
        s.up()
        check(n.wait(lambda: " /srv/data ext4 rw," in n.ssh("cat /proc/mounts"), 60, 3) and "readonly:" not in alerts(n) and "data:" not in alerts(n), f"{what}: not opened normally: {why()}")
        check(re.search(r"The disks could not store everything on \d+ \w+ at \d\d:\d\d", notes(n)), f"{what}: nobody says that files may be missing: {notes(n)!r}")
        check(mark(900) == "MARK00000900" and spots() == noted, f"{what}: the old content is gone: {mark(900)!r} {why()}")
        out = n.smb("mkdir after; rmdir after")
        check(n.code == 0 and "NT_STATUS" not in out, f"{what}: nothing can be saved: {out} {why()}")
        n.sh("rm -f /etc/feather/notes/*")
    refuse("a file", [[two, 8]], f"{OVER} seek=900; sync -f /srv/data")
    refuse("the journal and the superblock", [[journal, 60000], [at, 8]], "echo x > /srv/data/Files/one-small-file; sync")


@test("Both disks of a mirror refuse a write for a moment, or the file system stops by itself: after the restart both are in use again, and saving works")
def both_refuse(s):
    """md noted the place as bad on both, and nobody could read it any more: only reading, for good, with two disks that are well. And what is meant for a new
    disk that is being filled ("parted") ended the partnership of two complete ones"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.is_mirror = False
    why = lambda: f"{s.status()} {alerts(n)} {n.sh('grep srv /proc/mounts; cat /sys/block/md0/md/array_state /sys/block/md0/md/dev-*/bad_blocks; dmesg | grep -v Child | tail -15')}"
    everything = [[0, os.path.getsize(s.a.path) // 512]]

    def after(what, write, places=None):
        for i in (0, 1) if places else ():
            n.fault(i, bad_write=places)
        n.ssh(write, seconds=300)
        check(n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 90, 2), f"{what}: nobody says it: {why()}")
        n.rest(30)  # everything that "watch" starts then is done
        check("failed-" not in alerts(n), f"{what}: one of them was thrown out, but none is better than the other: {why()}")
        n.fault(0)
        n.fault(1)
        # The disks are well again. The mark with the time could not be stored before if they had refused everything
        check(n.wait(lambda: any("etc/feather/disks-refused" in x[2] for x in s.a.settings()), 120, 3), f"{what}: the time was never stored: {why()}")
        for start in 1, 2:
            n.ssh("reboot")
            check(n.ended(300), "no restart")
            s.boot([s.a, s.b], odd=True)
            s.up()
            check(n.wait(lambda: " /srv/data ext4 rw," in n.ssh("cat /proc/mounts"), 60, 3) and "readonly:" not in alerts(n), f"{what}, start {start}: not opened normally: {why()}")
            check(s.status()["missing"] == 0 and belong(s.a, s.b) and "mirror:" not in alerts(n) and "failed-" not in alerts(n), f"{what}, start {start}: only one is in use: {why()}")
            check(n.sh("cat /sys/block/md0/md/dev-*/bad_blocks") == "", f"{what}, start {start}: noted as bad: {why()}")
            if start == 1:
                check(re.search(r"The disks could not store everything on \d+ \w+ at \d\d:\d\d", notes(n)), f"{what}: nobody says that files may be missing: {notes(n)!r}")
            s.synced()
            out = n.smb("mkdir after; rmdir after")
            check(n.code == 0 and "NT_STATUS" not in out and "mismatch" not in alerts(n), f"{what}, start {start}: nothing can be saved: {out} {why()}")
            check(n.sh("dd if=/srv/data/Files/marked.bin bs=4k skip=900 count=1 2> /dev/null | head -c 12") == "MARK00000900", f"{what}, start {start}: old files")
        n.sh("rm -f /etc/feather/notes/*; /usr/lib/feather/settings save")
    small = "echo x > /srv/data/Files/one-small-file; sync"
    for case in s.cases((("an error in the file system", "echo test > /sys/fs/ext4/md0/trigger_fs_error"), ("one place", small, [[AREA_END + 300_000, 6_000_000]]), ("everything", small, everything)), lambda x: x[0]):
        after(*case)
    if not s.case("a new disk is being filled"):
        return
    # The same while a new disk is being filled: if ext4 stops by itself, no disk has refused anything, and the filling goes on after the restart
    n.reboot()
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    n.sh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 2) and belong(s.a, new), why())
    n.sh("echo test > /sys/fs/ext4/md0/trigger_fs_error")
    check(n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 90, 2), why())
    n.rest(30)
    check(belong(s.a, new), f"parted, although no disk has refused anything: {s.a.partner()} {new.partner()} {why()}")
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    s.boot([s.a, new], odd=True)
    s.up()
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5) and "mirror:" not in alerts(n) and belong(s.a, new), f"the filling does not go on: {why()}")


@test("Both disks refuse a write, and each has taken another part of it: after the next start both have the same, whatever comes in between")
def torn_on_both(s):
    """64 KB in one request: one disk stores all but the end, the other one all but the beginning. The write has failed, but what somebody reads there must not change later"""
    n = s.mirror()
    s.synced()
    large_file(s)
    n.reboot()
    n.is_mirror = False
    everything = [[0, os.path.getsize(s.a.path) // 512]]

    def wish():
        """Is a comparison wanted? Only a clear yes or no counts: no answer from the NAS is neither"""
        got = n.wait(lambda: n.ssh("if [ -e /etc/feather/compare ]; then echo yes; else echo no; fi") or None, 30)
        check(got in ("yes", "no"), f"the NAS does not say whether a comparison is wanted: {got!r} {n.err}")
        return got == "yes"
    for what in s.cases(("a normal restart", "one goes on refusing, and is thrown out", "only the second one is there at the next start", "a power cut before anybody has looked")):
        if what != s.did[0]:  # the text to look for, once more
            s.boot([s.a, s.b])
            s.up()
            n.sh(middle(s, n, "OLDCONTENT") + "; rm -f /etc/feather/notes/*; /usr/lib/feather/settings save; sync")
            s.synced()
            n.reboot()
        s.boot([s.a, s.b], odd=True)
        s.up()
        s.synced()
        place = find(s.a, b"OLDCONTENT")
        n.rest(30)  # the bitmap has nothing any more
        n.sh("head -c 65536 /dev/urandom > /tmp/torn")
        parts = lambda: [d.read(place, 128) for d in (s.a, s.b)]
        before = parts()
        check(before[0] == before[1], f"{what}: not the same at the beginning")
        n.fault(0, bad_write=[[place + 120, 8]], torn=True)
        n.fault(1, bad_write=[[place, 8]], torn=True)
        out = n.ssh("dd if=/tmp/torn of=/srv/data/Files/large bs=64k seek=3200 count=1 conv=notrunc oflag=direct") + n.err
        now = parts()
        check("error" in out and now[0] != now[1] and before[0] not in now, f"{what}: not torn, this test proves nothing: {out}")
        if what.startswith("one goes on"):
            n.fault(0, bad_write=everything)
            check(n.wait(lambda: "sda2[0](F)" in n.sh("cat /proc/mdstat") or "sda2[2](F)" in n.sh("cat /proc/mdstat") or s.status()["missing"] == 1, 90, 2), f"{what}: not thrown out: {n.sh('cat /proc/mdstat')}")
        if what.startswith("a power cut"):
            time.sleep(6)
            n.kill()
        else:
            check(n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 90, 2), f"{what}: nobody says it: {alerts(n)}")
            check(n.sh("cat /sys/block/md0/md/dev-*/bad_blocks") == "", f"{what}: noted as bad")
            # What the start decides by: a refusal, not "itself", "gone" or "filling"
            mark = n.sh("cat /etc/feather/disks-refused")
            check(mark.isdigit(), f"{what}: the mark is not that of a refusal: {mark!r}")
            n.fault(0)
            n.fault(1)
            n.ssh("reboot")
            check(n.ended(300), "no restart")
        if what.startswith("only the second"):
            s.boot([None, s.b])
            s.up()
            n.sh("echo x > /srv/data/Files/meanwhile; sync")
            check(n.ssh("ls /dev | grep ' '") == "", "a file with a space in its name instead of a disk")
            n.reboot()
        s.boot([s.a, s.b])
        s.up()
        check(belong(s.a, s.b) and "mirror:" not in alerts(n), f"{what}: two healthy disks were parted: {s.a.partner()} {s.b.partner()} {alerts(n)}")
        check(n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"{what}: only one is in use: {s.status()} {alerts(n)}")
        if not what.startswith("a power cut"):
            # On a fast computer that is over already, and the wish is gone. md forgets at each start what it did last, so this was after the start.
            # Without a wish it says "resync" or "recover" here
            wanted, last = wish(), n.sh("cat /sys/block/md0/md/last_sync_action")
            check(wanted or last in ("check", "repair"), f"{what}: nobody wants to compare them, md did last: {last}, {notes(n)}")
            note(f"Two disks that differ, {what}", f"wish to compare: {wanted}, md did last: {last}")
            check(n.wait(lambda: not wish() and s.status()["action"] == "idle", 600, 3), f"{what}: it does not come to its end: {s.status()} {alerts(n)}")
        # What the comparison finds is evened out and compared again
        check(n.wait(lambda: n.sh("cut -d' ' -f1 /etc/feather/mirror-check 2> /dev/null; true") in ("", "done") and s.status()["action"] == "idle", 900, 3), f"{what}: {s.status()} {alerts(n)}")
        n.reboot()
        now = parts()
        check(now[0] == now[1], f"{what}: the two disks hold different content, and nobody says so")
    # A restart in the middle of such a comparison: it begins again
    if s.case("a comparison that is interrupted"):
        what = "interrupted"
        s.boot([s.a, s.b])
        s.up()
        s.synced()
        n.sh("echo 3000 > /proc/sys/dev/raid/speed_limit_max; echo 1000 > /proc/sys/dev/raid/speed_limit_min; : > /etc/feather/compare")
        check(n.wait(lambda: s.status()["action"] == "check", 120, 1) and wish(), f"{what}: not compared: {s.status()}")
        n.rest(25)
        check(s.status()["action"] == "check" and wish(), f"{what}: taken back before the end: {s.status()}")
        # Interrupted while the NAS runs: that is not the end either. It begins again, from the front
        n.sh("echo idle > /sys/block/md0/md/sync_action")
        check(n.wait(lambda: s.status()["action"] == "idle", 20, 0.5), f"{what}: not interrupted: {s.status()}")
        check(n.wait(lambda: s.status()["action"] == "check", 90, 1) and wish(), f"{what}: interrupted, and that counts as the end: {s.status()} wish: {wish()}")
        check(int(n.sh("cut -d' ' -f1 /sys/block/md0/md/sync_completed")) < 400_000 and n.sh("cat /sys/block/md0/md/sync_min") == "0", f"{what}: it goes on in the middle: {n.sh('cat /sys/block/md0/md/sync_completed')}")
        n.reboot()
        s.boot([s.a, s.b])
        s.up()
        check(n.wait(lambda: not wish(), 600, 3) and n.sh("cat /sys/block/md0/md/last_sync_action") == "check", f"{what}: forgotten in the middle: {s.status()}")
        n.reboot()


def middle(s, n, text):
    """Writes this text into the middle of a large file, past the memory, at the place that it has. Far from everything else: md's bitmap has one bit for 64 MB"""
    n.sh(f"head -c 4096 /dev/zero | tr '\\0' '{text[-1]}' > /tmp/block; printf {text} | dd of=/tmp/block conv=notrunc 2> /dev/null")
    return "dd if=/tmp/block of=/srv/data/Files/large bs=4k seek=51200 count=1 conv=notrunc oflag=direct"


def cut_between(s, late, first, place, new, busy=False):
    """The power fails when one disk has the new content, and the other one, which answers late, not yet. busy: others have been writing for a
    while, at the front of the same file"""
    n = s.nas
    command = middle(s, n, new)
    n.fault(late, delay=4)
    if busy:
        n.sh("for i in 1 2 3 4; do (sleep $i; while :; do dd if=/dev/zero of=/srv/data/Files/large bs=4k seek=$i count=1 conv=notrunc oflag=direct; done) > /dev/null 2>&1 & done")
        n.rest(25)
        # Until md has noted on the disk that something was written completely since the start. It does that every five seconds, and each step of
        # the slow disk takes four. A busy computer needs longer for all of it
        noted = lambda: struct.unpack("<4x4x16xQQ", first.read(AREA_END + 16, 1)[:40])[1] == first.md_events()
        end = time.time() + 150
        while not noted() and time.time() < end:
            time.sleep(1)
    threading.Thread(target=lambda: n.ssh(command, seconds=300), daemon=True).start()
    has = lambda disk: disk.read(place, 1)[:len(new)] == new.encode()
    end = time.time() + 240  # each step of the slow disk takes 4 s
    while not has(first) and time.time() < end:
        time.sleep(0.02)
    n.kill()
    check(has(first) and not has(n.disks[late]), f"the power did not fail in between, this test proves nothing: {has(first)} {has(n.disks[late])}")


def large_file(s):
    n = s.nas
    n.sh("dd if=/dev/zero of=/srv/data/Files/large bs=1M count=400 2> /dev/null; sync", seconds=600)
    n.sh(middle(s, n, "OLDCONTENT") + "; sync")


@test("The power fails while something reaches only one of the two disks, and the other one is missing at the next start: later both have the same")
def cut_one_missing(s):
    """md forgets at a start with one disk what was just being written. kernel/patches/fixes/0028"""
    n = s.mirror()
    s.synced()
    large_file(s)
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    place = find(s.a, b"OLDCONTENT")
    check(find(s.b, b"OLDCONTENT") == place, "the place is not the same on both")
    n.rest(30)  # the bitmap has nothing any more
    cut_between(s, 1, s.a, place, "NEWCONTENT", busy=True)
    # Only then md took the marks for old ones: something was written completely since the mirror is in use, see bitmap_load
    cleared = struct.unpack("<4x4x16xQQ", s.a.read(AREA_END + 16, 1)[:40])
    check(cleared[1] == s.a.md_events(), f"the marks would be kept anyway, this test proves nothing: {cleared} {s.a.md_events()}")
    s.boot([s.a, None])
    s.up()
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"not taken back: {s.status()} {alerts(n)}")
    s.synced()
    n.reboot()
    got = [d.read(place, 1)[:10] for d in (s.a, s.b)]
    check(got == [b"NEWCONTENT"] * 2, f"the two disks hold different content, and nobody says so: {got}")


@test("The power fails while a new disk is being filled, and something has only reached the old one: afterwards both have the same")
def cut_filling(s):
    """md went on where the filling was, and what was being written before that place was never evened out"""
    n = s.mirror()
    s.synced()
    large_file(s)
    n.reboot()
    n.is_mirror = False
    # The new one comes first: then everybody reads from it as soon as it is complete
    new = s.disk("new.img")
    s.boot([new, s.a], odd=True)
    s.up()
    place = find(s.a, b"OLDCONTENT")
    n.sh("echo 40000 > /proc/sys/dev/raid/speed_limit_max; echo 1000 > /proc/sys/dev/raid/speed_limit_min; /usr/lib/feather/disks replace sda", seconds=300)
    offset = lambda: int(n.sh("mdadm --examine /dev/sda2 | sed -n 's/^ *Recovery Offset : *\\([0-9]*\\).*/\\1/p'") or 0)
    # md stores how far it is only now and then, together with something that is written
    check(n.wait(lambda: n.ssh("echo x > /srv/data/Files/x; sync") == "" and offset() > place - AREA_END + 100_000, 600, 5), f"not that far: {offset()} {s.status()}")
    n.sh("echo 1000 > /proc/sys/dev/raid/speed_limit_max")
    check(s.status()["action"] == "recover" and new.read(place, 1)[:10] == b"OLDCONTENT", f"filled already, this test proves nothing: {s.status()}")
    cut_between(s, 0, s.a, place, "NEWCONTENT")
    s.boot([new, s.a])
    s.up()
    check(n.wait(lambda: s.status()["action"] == "recover" or s.status()["missing"] == 0, 120, 2) and "mirror:" not in alerts(n) and belong(new, s.a), f"it does not go on: {s.status()} {alerts(n)}")
    # The complete one was started alone for a moment. Nobody may believe that the new one has newer files, and pull out the wrong one
    check("on the other disk" not in notes(n) and n.ssh("ls /run/feather/used-before 2> /dev/null") == "", f"it says that the other disk has something: {notes(n)}")
    n.sh("echo 200000 > /proc/sys/dev/raid/speed_limit_max")
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5), f"not complete: {s.status()} {alerts(n)}")
    s.synced()
    n.reboot()
    got = [d.read(place, 1)[:10] for d in (new, s.a)]
    check(got == [b"NEWCONTENT"] * 2, f"the two disks hold different content, and nobody says so: {got}")


@test("One disk gets a second one, and the power fails before the settings are stored: it is a mirror all the same, with everything that belongs to it")
def single_to_mirror(s):
    n = s.fresh("grown")
    n.seed_flash(s.seed())
    disks = [s.disk("a.img"), s.disk("b.img")]
    n.start(image=s.image, settings="flash", disks=[disks[0], None])
    s.up()
    n.sh("/usr/lib/feather/disks setup single sda; echo first > /srv/data/first; sync", seconds=400)
    n.reboot()
    n.start(image=s.image, settings="flash", disks=disks)
    s.up()
    check(s.status()["mode"] == "single", f"{s.status()}")
    # The power fails a moment earlier: the new one is added, but the mirror does not count two yet
    n.sh("cp $(which mdadm) /run/real-mdadm; printf '#!/bin/sh\\n[ \"$1\" != --grow ] || exec sleep 617\\nexec /run/real-mdadm \"$@\"\\n' > /run/held-mdadm; chmod 755 /run/held-mdadm; "
         "mount --bind /run/held-mdadm $(readlink -f $(which mdadm)); /usr/lib/feather/disks replace sdb > /dev/null 2>&1 &")
    # Only that program counts: the shell that got the line above has the same words in its name, from the first moment on
    check(n.wait(lambda: re.search(r"(?m) sleep 617$", n.sh("ps")), 120, 1) and not belong(*disks), f"{s.status()} {n.sh('ps | grep mdadm; cat /proc/mdstat')}")
    n.sh("sync -f /srv/data")
    n.kill()
    n.start(image=s.image, settings="flash", disks=disks)
    s.up()
    free = {d["name"]: d["state"] for d in json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]}
    check(s.status()["mode"] == "single" and n.sh("cat /srv/data/first") == "first" and free == {"sda": "member", "sdb": "feather"}, f"the new one is not free: {free} {s.status()} {alerts(n)}")
    # Storing them never comes to its end
    n.sh("cp /usr/lib/feather/settings /run/real; printf '#!/bin/sh\\n[ \"$1\" != save ] || exec sleep 600\\nexec sh /run/real \"$@\"\\n' > /run/held; chmod 755 /run/held; "
         "mount --bind /run/held /usr/lib/feather/settings; " + SLOW_FILLING + "; /usr/lib/feather/disks replace sdb > /dev/null 2>&1 &")
    check(n.wait(lambda: s.status()["mode"] == "mirror" and s.status()["action"] == "recover", 120, 1) and belong(*disks), f"{s.status()} {alerts(n)}")
    n.sh("sync -f /srv/data")
    # This NAS has its settings in the flash memory, in two places
    stored = lambda: b"".join(files.get("etc/feather/data.conf", b"") for _, _, files in n.flash_settings()).decode()
    check("mode=single" in stored() and "mode=mirror" not in stored(), f"the settings were stored, or cannot be read, this test proves nothing: {stored()}")
    n.kill()
    # The number of one of them was not stored any more. The complete one, here disks[0], decides. Never "ok" with only one disk in use, and "Replace" is a way out
    for d in disks:
        subprocess.run(["cp", "--sparse=always", d.path, d.path + ".before"], check=True)
    name = lambda x: f"the {'complete' if x[0] else 'new'} one says 1, {'first' if x[1] == 1 else 'second'} bay is the complete one"
    for old_says_one, order in s.cases(((True, 1), (True, -1), (False, 1), (False, -1)), name):
        for d in disks:
            subprocess.run(["cp", "--sparse=always", d.path + ".before", d.path], check=True)
        disks[0 if old_says_one else 1].md_halves(1)
        n.start(image=s.image, settings="flash", disks=disks[::order])
        s.up()
        what = name((old_says_one, order))
        st = s.status()
        check(n.sh("cat /srv/data/first") == "first" and st["mode"] == ("single" if old_says_one else "mirror"), f"{what}: {st} {alerts(n)}")
        check(st["mode"] == "single" or st["state"] == "degraded", f"{what}: ok with one disk: {st}")
        if st["mode"] == "single" or st["action"] != "recover":
            n.sh("/usr/lib/feather/disks replace " + ("sdb" if order == 1 else "sda"), seconds=300)
        # On a quick computer it may be filled before "replace" has ended. Then the kernel has to say so: "ok" alone proves nothing here
        filled = lambda: s.status()["missing"] == 0 and "md0: recover done" in n.sh("dmesg")
        check(n.wait(lambda: s.status()["mode"] == "mirror" and (s.status()["action"] == "recover" or filled()), 60, 2),
              f"{what}: no way out: {s.status()} {alerts(n)} {n.sh('dmesg | grep md0 | tail; cat /proc/mdstat')}")
        n.kill()
    if not s.case("filled, and then used one after the other"):
        return
    for d in disks:
        os.replace(d.path + ".before", d.path)
    n.start(image=s.image, settings="flash", disks=disks)
    s.up()
    check(s.status()["mode"] == "mirror" and n.sh("cat /srv/data/first") == "first", f"{s.status()} {alerts(n)}")
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5), f"not filled: {s.status()} {alerts(n)}")
    check(n.wait(lambda: "mode=mirror" in stored(), 60, 3), f"not stored afterwards either: {stored()}")
    # And what protects a mirror works: used one after the other, they are not put together
    s.synced()
    n.reboot()
    for i in 0, 1:
        n.start(image=s.image, settings="flash", disks=[d if d is disks[i] else None for d in disks])
        s.up()
        n.sh(f"for i in 1 2 3; do echo {i} > /srv/data/only{i}; sync; sleep 1; done")
        n.reboot()
    n.start(image=s.image, settings="flash", disks=disks)
    s.up()
    check(n.wait(lambda: "were used without each other, so each may have files" in alerts(n), 60, 3) and s.status()["missing"] == 1, f"{s.status()} {alerts(n)}")


def kept_by_partner(s, ways):
    """md noted the place as bad on the disk that came back as well. Its content was still there, but nobody could read it any more, on neither of the two"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    place, near = find(s.a, b"MARK00000500"), "seek=501"
    old = s.a.read(place, 8)
    n.reboot()
    n.is_mirror = False
    for d in (s.a, s.b):
        subprocess.run(["cp", "--sparse=always", d.path, d.path + ".before"], check=True)
    # Written with dd: block 500 is the one that disk 1 refuses, block 501 is next to it, so it has the same mark in md's bitmap
    block = "dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 conv=notrunc,fsync 2> /dev/null; "

    # A disk that is plugged in again while the NAS runs can have another name
    other = lambda: n.sh("ls /sys/block | grep '^sd' | grep -vx sda")

    def said():
        one, two = [n.sh(f"/usr/lib/feather/disk-name known {d}") for d in ("sda", other())]
        return re.search(rf"mirror: {re.escape(two)} still has files that {re.escape(one)}, the disk in use, could not store\. .* saved after \d+ \w+ at \d\d:\d\d .* Do not erase {short(two)}\.", alerts(n))

    def held_back(what):
        """The page says it, and neither "Try again" nor "Replace" does it. Then the good content is still there"""
        check(n.wait(said, 90, 3), f"{what}: nobody says it: {s.status()} {alerts(n)}")
        check(len(said()[0]) < 1000 and not re.search("to the new disk|old disk", alerts(n)), f"{what}: {alerts(n)}")
        n.ssh("/usr/lib/feather/disks retry", seconds=200)
        out = replace_says(n, other())
        check("still has files that the disk in use could not store" in out and s.status()["missing"] == 1 and said(), f"{what}: {out} {s.status()} {alerts(n)}")

    for what in s.cases(ways):
        for d in (s.a, s.b):
            subprocess.run(["cp", "--sparse=always", d.path + ".before", d.path], check=True)
        s.boot([s.a, s.b], odd=True)
        s.up()
        n.fault(0, bad_write=[[place, 8]])
        n.sh(block.replace("count=1", "count=1 seek=500"))
        good = s.b.read(place, 8)
        check(good != old and s.a.read(place, 8) == old, f"{what}: not refused, this test proves nothing")
        check(n.wait(lambda: n.ssh("cat /sys/block/md0/md/dev-sda2/bad_blocks") != "", 20, 0.5), f"{what}: not noted, this test proves nothing")
        n.fault(0)
        if what.startswith("loose"):
            n.rest(30)
            n.sh("echo 1 > /sys/block/sdb/device/delete; " + block.replace("count=1", "count=1 " + near) + RESCAN)
            held_back(what)
            n.reboot()
        else:
            if "after some rest" in what:
                n.rest(40)
            if "power cut" in what:
                if "next to it" in what:
                    n.ssh(f"(while :; do {block.replace('count=1', 'count=1 ' + near)} done) > /dev/null 2>&1 &")
                time.sleep(1)
                n.kill()
            else:
                n.reboot()
            s.boot([s.a, None], odd=True)
            s.up()
            if what.startswith("a normal restart with one disk, something"):
                n.sh(block.replace("count=1", "count=1 " + near))
            if "three files" in what:
                n.sh("for i in 1 2 3; do echo x > /srv/data/Files/meanwhile$i; sync; done")
            n.reboot()
        check(s.b.read(place, 8) == good, f"{what}: the only good content is gone")
        for start in ("the next start", "one more start") if "three files" in what else ("the next start",):
            s.boot([s.a, s.b], odd=True)
            s.up()
            held_back(f"{what}, {start}")
            n.reboot()
            check(s.b.read(place, 8) == good, f"{what}, {start}: the only good content is gone")
        # As the message says: the other one alone. The file is there
        s.boot([None, s.b], odd=True)
        s.up()
        got = n.sh("dd if=/srv/data/Files/marked.bin bs=4k skip=500 count=1 2> /dev/null | sha256sum | cut -c1-64")
        check(got == hashlib.sha256(good).hexdigest() and "spots:" not in alerts(n), f"{what}: not readable on the disk that has it: {alerts(n)} {n.sh('dmesg | tail')}")
        n.reboot()
    return place, good


@test("One disk could not store a file, and is used alone for a while: the other one still has it, is not taken back by itself, and nobody can erase it by mistake")
def only_on_partner(s):
    ways = "a normal restart with one disk, something is written next to it", "a normal restart with one disk, three files are saved", "loose for some seconds, no restart"
    place, good = kept_by_partner(s, ways)
    if ways[-1] not in s.did:
        return
    # And a new disk makes it a mirror again
    n = s.nas
    new = s.disk("new.img")
    s.boot([new, s.b])
    s.up()
    n.sh("/usr/lib/feather/disks replace sda", seconds=300)
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5) and "mirror:" not in alerts(n) and "spots:" not in alerts(n), f"no mirror afterwards: {s.status()} {alerts(n)}")
    s.synced()
    n.reboot()
    check(new.read(place, 8) == good, "not on the new disk")


@test("The same after a power cut, and if nothing is written while the disk is away")
def only_on_partner_cut(s):
    kept_by_partner(s, ("a power cut while something is written next to it, then one disk", "a power cut right after it, then one disk, nothing is saved", "a normal restart after some rest, nothing is written"))


def held(s, when):
    """It was half copied when md had to end it. It must not be offered for erasing"""
    n = s.nas
    other = n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
    words = r"mirror: Disk \d .* was being brought up to date, and that has ended too early: some places on Disk \d .* do not work, or the power failed just then\. .* 3\. Do not erase Disk \d if"
    check(n.wait(lambda: re.search(words, alerts(n)), 120, 3) and s.status()["missing"] == 1, f"{when}: {s.status()} {alerts(n)} {n.sh('cat /etc/feather/kept-disks /etc/feather/catching-up; dmesg | grep md | tail')}")
    check("new disk, which erases it" not in alerts(n), f"{when}: {alerts(n)}")
    got = {d["name"]: (d["state"] != "member", d["keep"]) for d in json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]}
    check(got == {"sda": (False, False), other: (True, True)}, f"{when}: the list for the page: {got}")
    out = replace_says(n, other)
    check("may have the only copy" in out, f"{when}: replace: {out}")
    out = n.ssh("/usr/lib/feather/feather-ctl disks retry", seconds=200) + n.err
    check("Do not erase Disk" in out and "eplace it" not in out, f"{when}: the answer to \"Try again\": {out}")
    check(re.search(words, alerts(n)) and s.status()["missing"] == 1, f"{when}: after \"Try again\": {s.status()} {alerts(n)}")


def weak_source(s, ways):
    """Disk 2 was away. Before it catches up, disk 1 cannot read a place any more that nobody has changed. It has the same mark in md's bitmap as what is new. md
    noted it as bad on both, and wrote a page without content over the good one"""
    n = s.mirror()
    s.synced()
    want = marked_file(s)
    place = find(s.a, b"MARK00000500")
    good = s.b.read(place, 8)
    n.reboot()
    n.is_mirror = False
    for d in (s.a, s.b):
        subprocess.run(["cp", "--sparse=always", d.path, d.path + ".before"], check=True)
    weak = {"bad_read": [[place, 8]]}
    block = "dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync 2> /dev/null; "
    other = lambda: n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
    for what in s.cases(ways):
        for d in (s.a, s.b):
            subprocess.run(["cp", "--sparse=always", d.path + ".before", d.path], check=True)
        s.boot([s.a, s.b], odd=True)
        s.up()
        if "loose" in what or "in between" in what:
            n.rest(30)
            n.sh("echo none > /run/feather/source-read; echo 1 > /sys/block/sdb/device/delete; " + block)
            n.fault(0, **weak)
            if "in between" in what:  # the NAS has read everything, and then the spot goes bad
                # What it had read is forgotten when the disk is seen missing, so that has to be over
                n.wait(lambda: n.sh("test -e /run/feather/source-read || echo gone") == "gone", 30, 1)
                n.sh("flock /run/feather/disks.lock sh -c 'seq 0 99 > /run/feather/source-read'")
            n.sh(RESCAN)
        else:
            if "without a pause" in what:
                n.ssh(f"(while :; do {block} done) > /dev/null 2>&1 &")
            elif "power cut" in what:
                n.sh(block)
            time.sleep(1)
            if "power cut" in what:
                n.kill()
            else:
                n.reboot()
            s.boot([s.a, None], odd=True)
            s.up()
            if "something is saved" in what:
                n.sh(block)
            n.reboot()
            s.boot([s.a, s.b], odd={0: weak, 1: {}})
            s.up()
        if "in between" in what:
            check(n.wait(lambda: "catching: The second disk could not be brought up to date" in alerts(n), 200, 3), f"{what}: nobody says it: {s.status()} {alerts(n)} {n.sh('dmesg | grep md | tail')}")
            check(s.status()["missing"] == 1 and s.status()["state"] == "degraded", f"{what}: {s.status()}")
            held(s, f"{what}, then")
            n.reboot()
            check(s.b.read(place, 8) == good, f"{what}: the only good content was overwritten")
            # It stays like this: after a normal restart, and when it was loose once more
            s.boot([s.a, s.b], odd={0: weak, 1: {}})
            s.up()
            held(s, "after a restart")
            n.sh(f"echo 1 > /sys/block/{other()}/device/delete")
            check(n.wait(lambda: re.search(r"kept: The disk with the serial number ending in HER1 may still have files that are nowhere else\. .* 2\. Put a new disk in the free place\.", alerts(n)), 60, 3), f"while it is out: {alerts(n)}")
            n.sh(RESCAN)
            held(s, "loose once more")
            n.reboot()
            check(s.b.read(place, 8) == good, "the only good content was overwritten later")
            # Only somebody who says so in clear words can have it erased
            s.boot([s.a, s.b], odd={0: weak, 1: {}})
            s.up()
            held(s, "at the end")
            out = n.ssh(f"/usr/lib/feather/disks replace {other()} erase-the-only-copy", seconds=300) + n.err
            check(n.code == 0 and n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"in clear words: {out} {s.status()}")
            check("mirror:" not in alerts(n) and "kept:" not in alerts(n) and n.ssh("cat /etc/feather/kept-disks 2> /dev/null") == "", f"in clear words: {alerts(n)}")
            n.reboot()
            continue

        def said():
            one, two = [n.sh(f"/usr/lib/feather/disk-name known {d}") for d in ("sda", other())]
            return re.search(rf"mirror: {re.escape(two)} still has files that cannot be read any more on {re.escape(one)}, the disk in use\. .* Do not erase {short(two)}\.", alerts(n))
        check(n.wait(said, 120, 3) and s.status()["missing"] == 1, f"{what}: nobody says it: {s.status()} {alerts(n)} {n.sh('dmesg | grep md | tail')}")
        out = replace_says(n, other())
        check("still has files" in out, f"{what}: replace: {out}")
        out = n.ssh("/usr/lib/feather/feather-ctl disks retry", seconds=200) + n.err
        check("Do not erase Disk" in out and "eplace it" not in out, f"{what}: the answer to \"Try again\": {out}")
        check(said() and s.status()["missing"] == 1, f"{what}: taken back by \"Try again\": {s.status()} {alerts(n)}")
        if "loose" in what:  # it was a bad moment, and the disk can read the place again
            n.fault(0)
            n.ssh("/usr/lib/feather/disks retry", seconds=200)
            check(n.wait(lambda: s.status()["missing"] == 0, 300, 3) and "mirror:" not in alerts(n), f"{what}: not taken back when all can be read: {s.status()} {alerts(n)}")
            s.synced()
            # Both have everything now. If the disk goes away once more, nobody may say that it has files of its own
            n.sh(f"echo 1 > /sys/block/{other()}/device/delete; " + block)
            check(n.wait(lambda: s.status()["missing"] == 1, 60, 2), f"{what}: {s.status()}")
            n.rest(25)
            check("kept:" not in alerts(n) and "nowhere else" not in notes(n), f"{what}: whole again, and still a disk to keep: {alerts(n)} {notes(n)}")
            n.sh(RESCAN)
            check(n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"{what}: not taken back: {s.status()} {alerts(n)}")
            s.synced()
            n.reboot()
            check(s.a.read(place, 8) == s.b.read(place, 8) == good, f"{what}: not the same")
            continue
        n.reboot()
        check(s.b.read(place, 8) == good, f"{what}: the only good content was overwritten")
        s.boot([None, s.b], odd=True)
        s.up()
        got = n.sh("dd if=/srv/data/Files/marked.bin bs=4k skip=500 count=1 2> /dev/null | sha256sum | cut -c1-64")
        check(got == hashlib.sha256(good).hexdigest() and "spots:" not in alerts(n), f"{what}: not readable on disk 2 alone: {alerts(n)}")
        n.reboot()
    return want


@test("Disk 2 was loose, and disk 1 has got a weak spot: nothing is copied over the last good content")
def weak_source_loose(s):
    weak_source(s, ("loose for some seconds, one write", "loose, and the spot goes bad in between"))


@test("Disk 2 is loose for the second time, and disk 1 has got a weak spot since the first time: everything is read again")
def weak_source_twice(s):
    """The list of what had been read stayed from the first time. Somebody writes all the time, so md throws the disk out before the event of the cable comes"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    place = find(s.a, b"MARK00000500")
    good = s.b.read(place, 8)
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.rest(30)
    n.ssh("(while :; do dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync; sleep 0.2; done) > /dev/null 2>&1 &")
    other = lambda: n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
    n.sh(f"echo 1 > /sys/block/{other()}/device/delete")
    time.sleep(8)
    n.sh(RESCAN)
    check(n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"the first time: {s.status()} {alerts(n)}")
    s.synced()
    n.rest(30)
    n.sh(f"echo 1 > /sys/block/{other()}/device/delete")
    n.fault(0, bad_read=[[place, 8]])
    time.sleep(8)
    n.sh(RESCAN)
    check(n.wait(lambda: re.search(r"mirror: Disk \d .* still has files that cannot be read any more on Disk \d", alerts(n)), 120, 3), f"the second time: {s.status()} {alerts(n)} {n.sh('cat /run/feather/source-read; dmesg | grep md | tail')}")
    check("catching up ends here" not in n.sh("dmesg") and s.status()["missing"] == 1, f"md had to end it: {n.sh('dmesg | grep md | tail')}")
    out = replace_says(n, other())
    check("still has files" in out, f"replace: {out}")
    n.reboot()
    # A new disk takes its place. When it comes back it is still not one to erase
    new, weak = s.disk("third.img", serial="THIRD3"), {"bad_read": [[place, 8]]}
    s.boot([s.a, new], odd={0: weak, 1: {}})
    s.up()
    out = replace_says(n, "sdb")
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5), f"the third disk is not filled: {out} {s.status()} {alerts(n)}")
    check(n.wait(lambda: "kept:" not in alerts(n) and "ending in HER1 still has files" in notes(n), 90, 3), f"complete with the third disk: {alerts(n)} {notes(n)}")
    n.reboot()
    s.boot([s.a, s.b], odd={0: weak, 1: {}})
    s.up()
    check(n.wait(lambda: re.search(r"mirror: Disk \d .* still has files that are nowhere else, as they were on .* So it is not used and not erased\.", alerts(n)), 120, 3), f"it is back: {alerts(n)}")
    out = replace_says(n, other())
    check("still has files" in out, f"replace: {out}")
    n.reboot()
    check(s.b.read(place, 8) == good, "the only good content was overwritten")
    # Nothing was copied, so it is whole and can be used alone
    s.boot([None, s.b], odd=True)
    s.up()
    got = n.sh("dd if=/srv/data/Files/marked.bin bs=4k skip=500 count=1 2> /dev/null | sha256sum | cut -c1-64")
    check(got == hashlib.sha256(good).hexdigest(), f"not readable on disk 2 alone: {alerts(n)}")
    check(n.wait(lambda: n.ssh("cat /etc/feather/kept-disks 2> /dev/null") == "", 60, 3), f"in use itself, and still remembered: {alerts(n)}")


def record_writes(n, *disks):
    """From now on every write to these disks is recorded. As they are now, there is a copy of them"""
    if n.alive():
        n.command("stop")
        time.sleep(0.3)
    for i, d in enumerate(disks):
        emu.copy_file(d.path, d.path + ".before")
        open(os.path.join(n.work, f"fault{i}.record"), "w").close()
    if n.alive():
        n.command("cont")


MdNote = collections.namedtuple("MdNote", "end events place far places")


def md_writes(n, i):
    """What was recorded: [(offset, data)], and each superblock of md in it. end: how many writes there were with this one. place: in the mirror, by the disk's own papers.
    far: how far it is filled, None = to its end. places: number of a disk -> its place, by these papers"""
    at = (AREA_END + 8) * 512
    with open(os.path.join(n.work, f"fault{i}.record"), "rb") as f:
        raw = f.read()
    os.unlink(os.path.join(n.work, f"fault{i}.record"))
    ops, found, pos = [], [], 0
    while pos + 13 <= len(raw):
        kind, offset, size = struct.unpack(">BQI", raw[pos:pos + 13])
        d = raw[pos + 13:pos + 13 + size]
        pos += 13 + size
        if kind != 1:
            continue
        ops.append((offset, d))
        sb = d[at - offset:] if offset <= at < offset + size else b""
        if len(sb) >= 512 and sb[:4] == b"\xfc\x4e\x2b\xa9":
            number, events, features = struct.unpack("<I", sb[160:164])[0], struct.unpack("<Q", sb[200:208])[0], struct.unpack("<I", sb[8:12])[0]
            places = {x: p for x, p in enumerate(struct.unpack("<128H", sb[256:512])) if p < 0xFF00}
            found.append(MdNote(len(ops), events, places.get(number), struct.unpack("<Q", sb[152:160])[0] if features & 2 else None, places))
    return ops, found


def put_together(n, *parts):
    """(disk, its writes, how many of them it had when the power failed)"""
    for d, ops, many in parts:
        emu.copy_file(d.path + ".before", d.path)
        with open(d.path, "r+b") as f:
            for offset, data in ops[:many]:
                f.seek(offset)
                f.write(data)


ORDERS = "only the old disk has it", "only the other disk has it"


def orders(s, when=""):
    """For both_orders(): which of the two are ours"""
    return [x for x in ORDERS if s.case(when + x)]


def both_orders(s, ours, new, look, spots=(), last=False, start=None, came_back=False):
    """The power fails when md has written its next superblock on one of the two disks only, and md's rule is that one event less is fine. In each of the two orders (ours: which of them) both must
    end up with the same content, and it must be the right one. look: how to see that. spots: places that the old disk cannot read. last: not the first superblock with both of them, but the last one. came_back: it had files. On that one md first writes
    that it is a spare. If the power fails right then, nobody can tell it from one that was half copied, so it may be kept instead. Never may it be used as it is"""
    n, start_with = s.nas, start or (lambda disks: s.boot(disks, odd=True))
    (ops_a, notes_a), (ops_b, notes_b) = md_writes(n, 0), md_writes(n, 1)
    check(notes_b, "no superblock on the other disk, this test proves nothing")
    if last:
        notes_b = [x for x in notes_b if x.events == max({x.events for x in notes_a} & {x.events for x in notes_b})]
    if last:
        notes_a, notes_b = notes_a[::-1], notes_b[::-1]
    first_b = next((x for x in notes_b if x.place is not None), None)
    check(first_b, f"it never got a place: {notes_b}")
    first_a = next((x for x in notes_a if x.events == first_b.events and len(x.places) == 2), None)
    check(first_a, f"no superblock with the same number on the old disk: {notes_a} {notes_b}")
    note("Superblocks at the cut", f"old {first_a}, other {first_b}")
    start, size = (struct.unpack("<Q", s.a.read(AREA_END + 8, 1)[x:x + 8])[0] for x in (128, 136))
    for what, many_a, many_b in ("only the old disk has it", first_a.end, first_b.end - 1), ("only the other disk has it", first_a.end - 1, first_b.end):
        if what not in ours:
            continue
        if last:  # everything that came after it as well, and only the one superblock is missing
            late_a, late_b = (ops if many == x.end else ops[:x.end - 1] + ops[x.end:] for ops, many, x in ((ops_a, many_a, first_a), (ops_b, many_b, first_b)))
            put_together(n, (s.a, late_a, len(late_a)), (new, late_b, len(late_b)))
        else:
            put_together(n, (s.a, ops_a, many_a), (new, ops_b, many_b))
        start_with([s.a, new])
        s.up()
        look(what + ", right after the start")
        check("nowhere else" not in alerts(n) and "may be only there" not in alerts(n) and "does not have" not in alerts(n) and "readonly" not in alerts(n), f"{what}: {alerts(n)}")
        check("needs repair" not in n.sh("dmesg"), f"{what}: the file system was damaged: {n.sh('dmesg | grep -v Child | tail -40')}")
        n.wait(lambda: (s.status()["missing"] == 0 and s.status()["action"] == "idle") or (came_back and "was being brought up to date" in alerts(n)), 900, 3)
        if came_back and "was being brought up to date" in alerts(n):
            note("Kept, and not taken back by itself", what)
            held(s, what)
            look(what + ", with the other disk kept")
            n.reboot()
            continue
        check(s.status()["missing"] == 0 and s.status()["action"] == "idle", f"{what}: not a mirror again: {s.status()} {alerts(n)} {n.sh('cat /proc/mdstat; dmesg | grep md | tail')}")
        look(what + ", at the end")
        n.reboot()
        different = []
        with open(s.a.path, "rb") as f, open(new.path, "rb") as g:
            for at in range(0, size, 8192):
                many = min(8192, size - at)
                for h in (f, g):
                    h.seek((AREA_END + start + at) * 512)
                x, y = f.read(many * 512), g.read(many * 512)
                if x != y:
                    different += [AREA_END + start + at + k for k in range(0, many, 8) if x[k * 512:(k + 8) * 512] != y[k * 512:(k + 8) * 512]]
        check(set(different) <= set(spots), f"{what}: {len(different)} blocks are not the same on both, the first at {different[:3]}")
        start_with([None, new])
        s.up()
        look(what + ", with only the other disk")
        n.reboot()


def right(s, but=None):
    """A function that checks marked.bin, without one block"""
    n = s.nas
    ask = "sync; echo 3 > /proc/sys/vm/drop_caches; " + (f"(dd if=/srv/data/Files/marked.bin bs=4k count={but}; dd if=/srv/data/Files/marked.bin bs=4k skip={but + 1})" if but else "dd if=/srv/data/Files/marked.bin bs=4k") + " 2> /dev/null | sha256sum | cut -c1-64"
    want = n.sh(ask, seconds=200)

    def look(what):
        got = [n.ssh(ask, seconds=200) for _ in range(3)]
        check(got == [want] * 3, f"{what}: the file is not right: {got} {want} {s.status()} {alerts(n)} {n.sh('dmesg | grep -v Child | tail -30')}")
    return look


def replaced_and_cut(s, spot):
    ours = orders(s)
    n = s.mirror()
    s.synced()
    marked_file(s)
    place = find(s.a, b"MARK00000500")
    n.reboot()
    n.is_mirror = False
    if spot:
        s.boot([s.a, s.b], odd=True)
        s.up()
        n.fault(0, bad_write=[[place, 8]])
        n.sh("dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=500 conv=notrunc,fsync 2> /dev/null")
        check(n.wait(lambda: n.ssh("cat /sys/block/md0/md/dev-sda2/bad_blocks") != "", 20, 0.5), "not noted, this test proves nothing")
        n.fault(0)
        n.reboot()
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    look = right(s, 500 if spot else None)
    n.rest(10)
    record_writes(n, s.a, new)
    out = n.ssh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300) + n.err
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 1), f"not being filled: {out} {s.status()}")
    time.sleep(5)
    n.kill()
    both_orders(s, ours, new, look, [place] if spot else [])


@test("Replace, and the power fails while md gives the new disk its place, on one disk but not on the other: it is filled from the front")
def replace_cut(s):
    """kernel/patches/fixes/0032. The empty disk looked complete then, and the start repaired that mixture on both"""
    replaced_and_cut(s, False)


@test("The same with a spot on the old disk that it could not store")
def replace_cut_spot(s):
    replaced_and_cut(s, True)


@test("A disk comes back, or is being filled, and the power fails while md writes its papers on one of the two: both are the same afterwards")
def back_cut(s):
    loose, filling = orders(s, "loose for a moment: "), orders(s, "being filled, and a restart: ")
    n = s.mirror()
    s.synced()
    marked_file(s)
    n.reboot()
    n.is_mirror = False
    if loose:
        s.boot([s.a, s.b], odd=True)
        s.up()
        n.rest(30)
        n.sh("echo 1 > /sys/block/sdb/device/delete; dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync 2> /dev/null")
        look = right(s)
        n.rest(10)
        record_writes(n, s.a, s.b)
        n.sh(RESCAN)
        check(n.wait(lambda: s.status()["missing"] == 0, 300, 1), f"not back: {s.status()} {alerts(n)}")
        n.kill()
        both_orders(s, loose, s.b, look, came_back=True)
    # A filling that goes on after a restart
    if not filling:
        return
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    look = right(s)
    n.ssh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 1), f"not being filled: {s.status()}")
    n.rest(20)
    n.reboot()
    record_writes(n, s.a, new)
    s.boot([s.a, new], odd=True)
    check(n.wait(lambda: '"action":"recover"' in n.ssh("/usr/lib/feather/disks status"), 300, 1), "it does not go on")
    time.sleep(5)
    n.kill()
    both_orders(s, filling, new, look)


@test("Set up, and the power fails while md writes its papers on one of the two disks: both are the same afterwards")
def setup_cut(s):
    ours = orders(s)
    n = s.fresh("setupcut")
    n.seed_flash(s.seed())
    s.a, s.b = s.disk("a.img"), s.disk("b.img")
    n.start(image=s.image, settings="flash", disks=[s.a, s.b], odd=True)
    s.up()
    record_writes(n, s.a, s.b)
    n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
    n.sh("mkdir -p /srv/data/Files; head -c 8388608 /dev/urandom > /srv/data/Files/marked.bin; sync; /usr/lib/feather/settings save", seconds=200)
    look = right(s)
    n.rest(10)
    n.kill()
    # Not the first ones: until the end of Set up nobody knows of these disks. The last ones, when there are files
    both_orders(s, ours, s.b, look, last=True, start=lambda disks: n.start(image=s.image, settings="flash", disks=disks, odd=True))


@test("A disk comes back and cannot be read in the first seconds: it is taken back all the same. If that stays, somebody says it")
def not_read_at_once(s):
    """The NAS was told once that a disk had come. If its partitions were not known at that moment, it stayed out without a word"""
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.rest(30)
    nothing = {"bad_read": [[0, os.path.getsize(s.b.path) // 512]]}
    for what in s.cases(("some seconds", "for good")):
        other = n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
        n.sh(f"echo 1 > /sys/block/{other}/device/delete; echo x > /srv/data/Files/more; sync")
        check(n.wait(lambda: s.status()["missing"] == 1, 60, 1), f"{what}: {s.status()}")
        time.sleep(8)
        n.fault(1, **nothing)
        n.sh(RESCAN)
        check(n.wait(lambda: len(n.sh("ls /sys/block | grep '^sd'").split()) == 2, 60, 1), "the disk is not there")
        n.rest(15)
        if what == "some seconds":
            check(s.status()["missing"] == 1, f"it could be read, this test proves nothing: {s.status()}")
            n.fault(1)
        else:
            check(n.wait(lambda: re.search(r"out: Disk \d .* is in the NAS, but it cannot be read, so there is only one copy of your files\.", alerts(n)), 900, 5), f"nobody says it: {alerts(n)} {n.sh('dmesg | grep watch: | tail')}")
            n.fault(1)
            other = n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
            n.sh(f"echo 1 > /sys/block/{other}/device/delete")
            time.sleep(8)
            n.sh(RESCAN)
        check(n.wait(lambda: s.status()["missing"] == 0, 240, 3), f"{what}: not taken back: {s.status()} {alerts(n)} {n.sh('dmesg | grep -v Child | tail -30')}")
        s.synced()
        check(n.wait(lambda: "out:" not in alerts(n), 60, 3), f"{what}: over, and still said: {alerts(n)}")


@test("Somebody swaps disks while Replace waits or works: nothing is written to a disk that nobody has looked at")
def swapped(s):
    """The program knows "sdb". The kernel gives this name to the next disk as soon as nobody holds it any more"""
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    name = lambda: next(x for x in n.sh("ls /sys/block | grep '^sd'").split() if x != "sda")
    number = lambda: n.sh(f"cat /sys/block/{name()}/diskseq")
    was, before = number(), new.digest(AREA_END)
    # It has to wait, and meanwhile the disk is another one (here: the same one, put in again, which gets a new number)
    # Replace waits 20 s at most, and whoever deals with the disk that went and came is in front of it. So it is held no longer than needed
    n.sh("flock /run/feather/disks.lock true; (flock /run/feather/disks.lock sh -c 'while [ ! -e /run/swapped ]; do sleep 0.2; done') > /dev/null 2>&1 < /dev/null &")
    n.sh(f"(/usr/lib/feather/disks replace sdb:{was}; echo $?) > /tmp/said 2>&1 < /dev/null &")
    time.sleep(1)
    n.sh("echo 1 > /sys/block/sdb/device/delete; sleep 2; " + RESCAN + "; touch /run/swapped")
    check(n.wait(lambda: "Nothing was erased" in n.sh("cat /tmp/said"), 90, 1), f"it went on: {n.sh('cat /tmp/said')}")
    check(n.wait(lambda: len(n.sh("ls /sys/block | grep '^sd'").split()) == 2, 60, 1) and number() != was and s.status()["action"] == "idle" and new.digest(AREA_END) == before, "it was written")

    def pulled_out(i, name, command):
        """Its table is written, and then another disk is in its place before mdadm gets it"""
        n.sh("cp /usr/lib/feather/boot-ctl /run/real-ctl; cp /usr/lib/feather/layout.conf /run/; printf '#!/bin/sh\\n[ \"$1\" != disk ] || sleep 14\\nexec sh /run/real-ctl \"$@\"\\n' > /run/held-ctl; chmod 755 /run/held-ctl; "
             "mount --bind /run/held-ctl /usr/lib/feather/boot-ctl")
        n.sh(f"(/usr/lib/feather/disks {command} {name}:$(cat /sys/block/{name}/diskseq); echo $?) > /tmp/said 2>&1 < /dev/null &")
        check(n.wait(lambda: "sleep 14" in n.sh("ps"), 60, 0.5), f"{command}: it did not get that far: {n.sh('cat /tmp/said')}")
        many = len(n.sh("ls /sys/block | grep '^sd'").split())
        n.sh(f"echo 1 > /sys/block/{name}/device/delete")
        time.sleep(1)
        with open(os.path.join(n.work, f"fault{i}.record"), "w"):
            pass
        n.sh(RESCAN)
        time.sleep(2)
        check("sleep 14" in n.sh("ps"), f"{command}: it went on too early, this test proves nothing")
        check(n.wait(lambda: re.search(r"^\d+$", n.sh("cat /tmp/said"), re.M), 200, 1), f"{command}: it does not end")
        note(f"Pulled out in the middle of {command}", n.sh("cat /tmp/said").replace("\n", " "))
        check(re.search(r"^[1-9]\d*$", n.sh("cat /tmp/said"), re.M), f"{command}: it says that all is well")
        names = n.sh("ls /sys/block | grep '^sd'").split()
        check(len(names) == many and name not in names, f"{command}: the name was given away while somebody worked with it: {names}")
        time.sleep(5)
        ops, _ = md_writes(n, i)
        check(not [x for x, d in ops if x + len(d) > AREA_END * 512], f"{command}: the disk that came was written: {[x for x, d in ops][:5]}")
    pulled_out(1, name(), "replace")
    n = s.fresh("swapped-setup")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", disks=[s.disk("one.img")], odd=True)
    s.up()
    pulled_out(0, "sda", "setup single")


def ended_by_md(s, record=False, newer=False, slow=0):
    """The spot goes bad when the NAS has read everything already. md ends the copying to disk 2 there, and the power fails.
    newer: something new was saved at that place while disk 2 was away. slow: for how many seconds the disk tries before each error. Returns the place, what disk 2 had there, the fault"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    place = find(s.a, b"MARK00000500")
    good = s.b.read(place, 8)
    n.reboot()
    n.is_mirror = False
    weak = {"bad_read": [[place, 8]]}
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.rest(30)
    n.sh("echo none > /run/feather/source-read; echo 1 > /sys/block/sdb/device/delete; dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync 2> /dev/null")
    if newer:
        n.sh("dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=500 conv=notrunc,fsync 2> /dev/null; sync; echo 3 > /proc/sys/vm/drop_caches")
    n.fault(0, **({"slow_read": [[place, 8, slow]]} if slow else weak))
    n.wait(lambda: n.sh("test -e /run/feather/source-read || echo gone") == "gone", 30, 1)
    n.sh("flock /run/feather/disks.lock sh -c 'seq 0 99 > /run/feather/source-read'")
    if record:
        record_writes(n, s.a, s.b)
    n.sh(RESCAN)
    # The settings are stored before the disk is taken back, and the NAS may just be copying its own system
    check(n.wait(lambda: "catching up ends here" in n.sh("dmesg"), 240 if slow else 180, 0.5), f"md had nothing to end, this test proves nothing: {alerts(n)} {n.sh('ps w | grep -v Child | tail -40; ls /sys/block; cat /proc/mdstat; dmesg | tail -40')}")
    if record:
        time.sleep(3)  # its next superblock is there as well
    n.kill()
    return place, good, weak


@test("The power fails just when md has ended the copying to disk 2: after the start nobody can erase it with Replace")
def weak_source_ended(s):
    """On md's papers it is a new disk that was not filled to its end. Only what was noted before the copying says that it is not"""
    place, good, weak = ended_by_md(s)
    n = s.nas
    s.boot([s.a, s.b], odd={0: weak, 1: {}})
    check(n.wait(lambda: "md0 : active" in n.ssh("cat /proc/mdstat"), 300, 1), "not started")
    other = n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
    out = replace_says(n, other)
    check("may have the only copy" in out or "is in use" in out, f"Replace right after the start: {out}")
    s.up()
    held(s, "after the power cut")
    n.reboot()
    check(s.b.read(place, 8) == good, "the only good content was overwritten")


@test("The power fails between the two notes that md writes when it ends the copying: the next start does not go on behind the bad place")
def weak_source_notes(s):
    between_the_notes(s, 0)


@test("The same with a disk that tries for 7 seconds before it gives up, as a real one does")
def weak_source_notes_slow(s):
    """md also counts how far it is every 5 seconds, at another place in the kernel. That is what happens with a real disk"""
    between_the_notes(s, 7)


def between_the_notes(s, slow):
    """kernel/patches/fixes/0031. Every write to both disks is recorded. The first of the two notes says how far md has got, and disk 2 still has its place in the mirror"""
    place, good, weak = ended_by_md(s, record=True, newer=True, slow=slow)
    n = s.nas
    (ops_a, notes_a), (ops_b, notes_b) = md_writes(n, 0), md_writes(n, 1)
    first = place - AREA_END - struct.unpack("<Q", s.b.read(AREA_END + 8, 1)[128:136])[0]
    filling = [x for x in notes_b if x.place is not None]
    check(filling, f"no note with a place in the mirror: {notes_b}")
    note("Notes of md on the disk that catches up (write, Events, place, how far)", f"{notes_b}, the bad place is at {first}")
    check(all(x.far is not None and x.far <= first for x in filling), f"a note says that more has been copied than what is before the bad place at {first}: {notes_b}")
    # And the start from exactly there
    same = [x for x in notes_a if x.events <= filling[-1].events]
    put_together(n, (s.a, ops_a, same[-1].end if same else 0), (s.b, ops_b, filling[-1].end))
    s.boot([s.a, s.b], odd={0: weak, 1: {}})
    s.up()
    held(s, "after the power cut")
    # What disk 2 has there is outdated. An error is right, the old content would be a lie
    for _ in range(4):
        got = n.ssh("echo 3 > /proc/sys/vm/drop_caches; dd if=/srv/data/Files/marked.bin bs=4k skip=500 count=1 2> /dev/null | sha256sum | cut -c1-64")
        check(got != hashlib.sha256(good).hexdigest(), "old content is given out for something that was saved later")
    n.reboot()
    check(s.b.read(place, 8) == good, "disk 2 was written")


@test("Somebody restarts the NAS while the copying to disk 2 waits for a bad place at the end of a piece: that place is not forgotten")
def weak_source_restart(s):
    """kernel/patches/fixes/0031. md has a mark for each 64 MB. It asks for the next piece already while it waits for the end of this one, and took the mark of this one away"""
    n = s.mirror()
    s.synced()
    n.sh("dd if=/dev/zero of=/srv/data/Files/wide.bin bs=1M count=76 conv=fsync 2> /dev/null", seconds=300)
    n.reboot()
    fs = AREA_END + struct.unpack("<Q", s.a.read(AREA_END + 8, 1)[128:136])[0]
    first = (fs_block(s.a, fs, "bmap /Files/wide.bin 0") - fs) // 8
    piece = (64 << 20) // 4096
    block = (first // piece + 1) * piece - 64 - first  # 256 KB before the end of its piece
    place = fs_block(s.a, fs, f"bmap /Files/wide.bin {block}")
    check(((place - fs) // 8) % piece == piece - 64, f"not at the end of a piece, this test proves nothing: {place - fs}")
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.rest(30)
    n.sh(f"echo none > /run/feather/source-read; echo 1 > /sys/block/sdb/device/delete; dd if=/dev/urandom of=/srv/data/Files/wide.bin bs=4k count=1 seek={block} conv=notrunc,fsync 2> /dev/null")
    n.fault(0, slow_read=[[place, 8, 4]])
    n.wait(lambda: n.sh("test -e /run/feather/source-read || echo gone") == "gone", 30, 1)
    n.sh("flock /run/feather/disks.lock sh -c 'seq 0 99 > /run/feather/source-read'; dmesg -c > /dev/null")
    n.sh(RESCAN)
    # The settings are stored before the disk is taken back, and the NAS may just be copying its own system
    check(n.wait(lambda: "md: recover of RAID array md0" in n.sh("dmesg"), 180, 0.3), f"it does not catch up: {alerts(n)} {n.sh('head -c 60 /run/feather/source-read; ps w | grep -v Child | tail -40; cat /proc/mdstat; dmesg | tail -40')}")
    time.sleep(2)
    check("catching up ends here" not in n.sh("dmesg"), "too late, this test proves nothing")
    n.reboot()
    s.boot([s.a, s.b], odd={0: {"bad_read": [[place, 8]]}, 1: {}})
    s.up()
    n.wait(lambda: s.status()["missing"] == 0 or "being brought up to date" in alerts(n), 120, 3)
    old = hashlib.sha256(bytes(4096)).hexdigest()
    for _ in range(4):
        got = n.ssh(f"echo 3 > /proc/sys/vm/drop_caches; dd if=/srv/data/Files/wide.bin bs=4k skip={block} count=1 2> /dev/null | sha256sum | cut -c1-64")
        check(got != old, f"old content is given out for something that was saved later: {s.status()} {alerts(n)}")
    held(s, "after the restart")
    n.reboot()


@test("Disk 2 has to be kept, and a new disk takes its place: it is still kept when it comes back, and Set up does not erase it either")
def weak_source_third(s):
    place, good, weak = ended_by_md(s)
    n = s.nas
    s.boot([s.a, s.b], odd={0: weak, 1: {}})
    s.up()
    held(s, "after the power cut")
    n.reboot()
    # Only this one is there. It cannot be started alone, and nobody shall take it for a disk without files
    s.boot([None, s.b], odd=True)
    check(n.reachable(), "SSH")
    check(n.wait(lambda: re.search(r"data: Disk \d .* has only a part of your files, so it cannot be started alone\. .* Do not erase either of them\.", alerts(n)), 300, 3), f"alone: {alerts(n)}")
    there = json.loads(n.sh("/usr/lib/feather/disks list"))
    check(there["modes"] == [] and [d["keep"] for d in there["disks"]] == [True], f"alone: {there}")
    out = n.ssh("/usr/lib/feather/disks setup single " + there["disks"][0]["name"], seconds=300) + n.err
    check("may have the only copy" in out, f"Set up: {out}")
    # In clear words it gets as far as the number of the disk, which is wrong here
    out = n.ssh("/usr/lib/feather/disks setup single " + there["disks"][0]["name"] + ":1000000 erase-the-only-copy", seconds=300) + n.err
    check("The disks have changed" in out, f"Set up in clear words, for another disk: {out}")
    n.reboot()
    new = s.disk("third.img", serial="THIRD3")
    s.boot([s.a, new], odd={0: weak, 1: {}})
    s.up()
    check(n.wait(lambda: "kept: The disk with the serial number ending in HER1 may still have files" in alerts(n), 60, 3), f"with a new disk: {alerts(n)}")
    out = replace_says(n, "sdb")
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5), f"not filled: {out} {s.status()} {alerts(n)}")
    check(n.wait(lambda: "kept:" not in alerts(n) and "ending in HER1 may still have files" in notes(n), 90, 3), f"complete with the new disk: {alerts(n)} {notes(n)}")
    n.reboot()
    s.boot([s.a, s.b], odd={0: weak, 1: {}})
    s.up()
    held(s, "back in the place of the third one")
    n.reboot()
    check(s.b.read(place, 8) == good, "the only good content was overwritten")


@test("Disk 2 had failed and has missed much: \"Try again\" says what happens, and it comes back also if nobody waits for it")
def much_missed(s):
    """More than 16 places take longer to read, and go on in the background. That wrote to whoever had asked, and mdadm was killed by it in the middle"""
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.rest(30)
    n.fault(1, fail=True)
    # The same content once more, in places 64 MB apart. That is new for md, and nothing for the files
    n.sh("i=0; while [ $i -lt 26 ]; do at=$((i * 16384 + 9000)); dd if=/dev/md0 of=/tmp/same bs=4k count=1 skip=$at iflag=direct && dd if=/tmp/same of=/dev/md0 bs=4k count=1 seek=$at oflag=direct conv=notrunc; i=$((i + 1)); done 2> /dev/null", seconds=200)
    check(n.wait(lambda: "failed-sdb:" in alerts(n) and s.status()["missing"] == 1, 150, 3), f"not thrown out: {s.status()} {alerts(n)}")
    n.fault(1)
    marks = n.sh("mdadm --examine-bitmap /dev/sda2 | sed -n 's/.* \\([0-9]*\\) dirty.*/\\1/p'")
    check(int(marks or 0) > 16, f"only {marks} places, this test proves nothing")
    out = n.ssh("/usr/lib/feather/feather-ctl disks retry", seconds=200) + n.err
    check("Before anything is copied to it, the NAS looks" in out and "Leave both disks in the NAS." in out and "eplace it" not in out, f"the answer: {out}")
    check(n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"not taken back: {s.status()} {alerts(n)} {n.sh('cat /sys/block/md0/md/sync_action; dmesg | grep md | tail')}")
    s.synced()
    check(n.wait(lambda: "mirror:" not in alerts(n) and "failed-" not in alerts(n), 60, 3), f"over, and still said: {alerts(n)}")


@test("Disk 2 was missing at a start, and disk 1 has got a weak spot: nothing is copied over the last good content")
def weak_source_cut(s):
    weak_source(s, ("one write, a power cut, disk 1 alone, nothing is saved", "writing without a pause, a power cut, disk 1 alone", "a normal restart with disk 1, something is saved"))


@test("Each disk has a place that only the other one has: both are kept, also while one of them is out")
def both_keep(s):
    n = s.mirror()
    s.synced()
    marked_file(s)
    places = [find(s.a, b"MARK00000500"), find(s.a, b"MARK00000900")]
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.is_mirror = False
    for i, seek in (0, 500), (1, 900):
        n.fault(i, bad_write=[[places[i], 8]])
        n.sh(f"dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek={seek} conv=notrunc,fsync 2> /dev/null")
        n.fault(i)
    check(n.wait(lambda: n.sh("cat /sys/block/md0/md/dev-*/bad_blocks | wc -l") == "2", 30, 1), "not both noted, this test proves nothing")
    n.reboot()
    s.boot([s.a, None], odd=True)
    s.up()
    n.sh("echo x > /srv/data/Files/alone; sync")
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(n.wait(lambda: re.search(r"mirror: Disk \d .* could not store, too\. Keep both disks\. 1\. Copy all files .* do not erase either of them\.", alerts(n)), 90, 3) and "new disk" not in alerts(n), f"{alerts(n)}")
    check([d["keep"] for d in json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]] == [False, True], n.sh("/usr/lib/feather/disks list"))
    n.reboot()
    # Whichever is out: the message about it stays, and says which one it is
    for i, one in enumerate(([s.a, None], [None, s.b])):
        s.boot(one, odd=True)
        s.up()
        end = f"HER{1 - i}"
        check(n.wait(lambda: f"kept: The disk with the serial number ending in {end} still has files that are nowhere else." in alerts(n), 90, 3), f"without {end}: {alerts(n)} {n.sh('cat /etc/feather/kept-disks')}")
        n.reboot()


@test("The disk in use has a spot that it could not store: a new disk can take the place of the other one all the same")
def replace_beside_spot(s):
    """kernel/patches/fixes/0030. "sdb cannot be added", at each try, also with an empty disk: just when a second copy was needed most"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    place = find(s.a, b"MARK00000500")
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.fault(0, bad_write=[[place, 8]])
    n.sh("dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=500 conv=notrunc,fsync 2> /dev/null")
    check(n.wait(lambda: n.ssh("cat /sys/block/md0/md/dev-sda2/bad_blocks") != "", 20, 0.5), "not noted, this test proves nothing")
    n.fault(0)
    n.reboot()
    # The other one is gone for good. The first one has the entry, and an empty disk comes in
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    check(n.sh("cat /sys/block/md0/md/dev-sda2/bad_blocks") != "", "the entry is gone, this test proves nothing")
    rest = "(dd if=/srv/data/Files/marked.bin bs=4k count=500; dd if=/srv/data/Files/marked.bin bs=4k skip=501) 2> /dev/null | sha256sum | cut -c1-64"
    before = n.sh(rest, seconds=200)
    out = replace_says(n, "sdb")
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5), f"not filled: {out} {s.status()} {alerts(n)} {n.sh('dmesg | grep md | tail')}")
    s.synced()
    # Everything but this one place is on both now, and the page says that there is such a place
    check(n.wait(lambda: "Some spots cannot be read on either of the two disks" in alerts(n) and "the one that was taken out may still have" in alerts(n), 90, 3), f"nobody says that a place is missing: {alerts(n)}")
    n.reboot()
    s.boot([None, new], odd=True)
    s.up()
    check(n.sh(rest, seconds=200) == before, "the other places are not on the new disk")
    check(n.ssh("dd if=/srv/data/Files/marked.bin bs=4k skip=500 count=1 2> /dev/null | wc -c") == "0", "a place that nobody has is given out as good")


@test("Disk 1 has lost its list of bad spots: it is not taken for good, or old content would come back")
def lost_list(s):
    """A disk that is in use for long has zeros where its list was. Only the list says that a block there is outdated. A new disk has such zeros, too, and is accepted
    (kernel/patches/fixes/0030)"""
    n = s.mirror()
    s.synced()
    marked_file(s)
    place = find(s.a, b"MARK00000500")
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    n.fault(0, bad_write=[[place, 8]])
    n.sh("dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=500 conv=notrunc,fsync 2> /dev/null")
    check(n.wait(lambda: n.ssh("cat /sys/block/md0/md/dev-sda2/bad_blocks") != "", 20, 0.5), "not noted, this test proves nothing")
    n.fault(0)
    n.reboot()
    good = s.b.read(place, 8)
    check(s.a.read(place, 8) != good, "both have it, this test proves nothing")
    sb = AREA_END + 8
    at = sb + struct.unpack("<i", s.a.read(sb, 1)[188:192])[0]
    entry = struct.unpack("<Q", s.a.read(at, 1)[:8])[0]
    check(entry & 0x3FF and entry != (1 << 64) - 1, f"no list there: {entry:x}")
    with open(s.a.path, "r+b") as f:
        f.seek(at * 512)
        f.write(bytes(4096))
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(n.wait(lambda: s.status()["missing"] == 1 and "mirror:" in alerts(n), 90, 3), f"disk 1 was taken for good: {s.status()} {alerts(n)}")
    n.ssh("/usr/lib/feather/disks retry", seconds=200)
    for _ in range(4):
        got = n.sh("echo 3 > /proc/sys/vm/drop_caches; dd if=/srv/data/Files/marked.bin bs=4k skip=500 count=1 2> /dev/null | sha256sum | cut -c1-64")
        check(got == hashlib.sha256(good).hexdigest(), "old content is given out")
    check(s.status()["missing"] == 1, f"taken back by \"Try again\": {s.status()} {alerts(n)}")
    n.reboot()
    check(s.b.read(place, 8) == good, "the new content was overwritten")


@test("A disk goes away and comes back while nothing is written: it is in the mirror again by itself")
def loose_and_quiet(s):
    """md does not see that a disk is gone before it writes to it. It waited for the old name, and the state was "ok" with only one disk in use"""
    n = s.mirror()
    s.synced()
    n.rest(60)  # nothing is on its way any more
    for one in ("sdb", "sda"):
        there = set(n.sh("cd /sys/block; ls -d sd*").split())
        one = one if one in there else (there - {"sda", "sdb"}).pop()
        n.sh(f"echo 1 > /sys/block/{one}/device/delete")
        check(n.wait(lambda: s.status()["state"] == "degraded", 30, 1), f"{one} is out, and nobody says it: {s.status()} {n.sh('dmesg | tail -20')}")
        time.sleep(8)
        n.sh(RESCAN)

        def both():
            disks = n.sh("cd /sys/block; ls -d sd*").split()
            used = n.sh("cd /sys/block/md0/md; grep -l in_sync dev-*/state").split()
            return len(disks) == 2 and sorted(used) == [f"dev-{d}2/state" for d in sorted(disks)]
        check(n.wait(both, 90, 3), f"{one} is back, and not in use: {s.status()} {alerts(n)} {n.sh('cat /proc/mdstat; dmesg | grep md | tail')}")
        check(s.status()["state"] == "ok" and s.status()["missing"] == 0 and "mirror:" not in alerts(n) and "failed-" not in alerts(n), f"{s.status()} {alerts(n)}")
        n.rest(30)
    n.smb("mkdir After")
    s.synced()


@test("RAID 0: one disk refuses to be written, everybody is told as well")
def refusing_stripe(s):
    n = s.fresh("stripe")
    n.seed_flash(s.seed())
    disks = [s.disk("a.img"), s.disk("b.img")]
    n.start(image=s.image, settings="flash", disks=disks, odd=True)
    s.up()
    n.sh("/usr/lib/feather/disks setup stripe sda sdb", seconds=400)
    n.sh("mkdir /srv/data/Files; chown feather-files:feather-files /srv/data/Files; chmod 2775 /srv/data/Files; "
         "printf '\\n[Files]\\n\\tpath = /srv/data/Files\\n\\tread only = no\\n\\tvalid users = nas\\n' >> /etc/ksmbd/ksmbd.conf; "
         f"ksmbd.adduser --add --password={PW} nas; ksmbd.control --reload")
    marked_file(s)
    try:
        i, place = 0, find(disks[0], b"MARK00000500")
    except Failed:
        i, place = 1, find(disks[1], b"MARK00000500")
    check(alerts(n) == "", alerts(n))
    # A place that cannot be read: a warning, and saving goes on
    try:
        j, other = 0, find(disks[0], b"MARK00000900")
    except Failed:
        j, other = 1, find(disks[1], b"MARK00000900")
    n.fault(j, bad_read=[[other, 8]])
    n.sh("echo 3 > /proc/sys/vm/drop_caches; cat /srv/data/Files/marked.bin > /dev/null 2>&1 || true")
    check(unread_line(n, "sda" if j == 0 else "sdb", other), "the place could be read, this test proves nothing")
    check(n.wait(lambda: "spots: Some spots on the disk cannot be used any more" in alerts(n), 90, 3), f"no warning: {alerts(n)} {n.sh('dmesg | tail -20')}")
    out = n.smb("put marked.bin more.bin")
    check(n.code == 0 and "NT_STATUS" not in out and "readonly" not in alerts(n), f"saving must go on: {out} {alerts(n)}")
    n.fault(j)
    n.fault(i, bad_write=[[place, 32]])
    n.sh(f"{OVER} seek=500")
    t = time.time()
    check(n.wait(lambda: "readonly:" in alerts(n), 120, 2), f"no message: {alerts(n)} {n.sh('dmesg | tail -20')}")
    out = n.smb("put marked.bin new.bin")
    check("WRITE_PROTECTED" in out, f"what the PC hears: {out}")
    note("RAID 0, one disk refuses a place", f"stopped after {time.time() - t:.0f} s")


@test("A new disk is filled while the old one has an unreadable spot; the halves of the mirror differ")
def bad_spots(s):
    n = s.mirror()
    s.synced()
    want = marked_file(s)
    place = find(s.a, b"MARK00000500")
    n.reboot()
    n.is_mirror = False
    one, more, two = s.case("the two halves differ"), s.case("they differ once more"), s.case("a spot, and a new disk")
    stage = lambda: n.sh("cut -d' ' -f1 /etc/feather/mirror-check 2> /dev/null || true")

    # 1. Written behind the back of the mirror
    if one:
        with open(s.b.path, "r+b") as f:
            f.seek(find(s.b, b"MARK00000900") * 512)
            f.write(b"\xaa" * 65536)
        s.again([s.a, s.b], odd=True)
        # As the page and the monthly work do it. Older versions have left a time in that file
        n.sh("echo 1798100000 > /etc/feather/mirror-check; " + CTL + "disks check")
        seen = []
        check(n.wait(lambda: (seen.append((stage(), "mismatch" in alerts(n))), stage() == "done")[1], 1800, 3), f"it was not evened out: {stage()} {s.status()}")
        check(not any(x[1] for x in seen), f"a red light for something that was put right: {seen}")
        check(s.status()["evened"] > 0 and s.status()["evened_time"] > 0, f"{s.status()}")
        check(n.sh("sha256sum /srv/data/Files/marked.bin").startswith(want), "the wrong half was taken")
        note("The two halves differ in some places", f"evened out and compared again without an alarm: {s.status()['evened']} places")
    if more:
        if not one:
            s.again([s.a, s.b], odd=True)
        # Now some again, at the second comparison
        n.sh("echo 'again 5 1798100000' > /etc/feather/mirror-check; sync; echo 3 > /proc/sys/vm/drop_caches")
        with open(s.b.path, "r+b") as f:
            f.seek(find(s.b, b"MARK00000900") * 512)
            f.write(b"\xbb" * 65536)
        n.sh("/usr/lib/feather/disks check")
        check(n.wait(lambda: re.search(r"mismatch: The two disks do not hold the same in \d+ places, although this was put right just before", alerts(n)), 900, 5), f"no message: {stage()} {alerts(n)} {s.status()}")
        n.reboot()
        s.boot([s.a, s.b], odd=True)
        s.up()
        check(n.wait(lambda: "mismatch:" in alerts(n), 60, 3), "forgotten after a restart")
        n.sh("echo repair > /sys/block/md0/md/sync_action")
        check(n.wait(lambda: s.status()["action"] == "idle", 900, 5), "repair")
        n.sh("/usr/lib/feather/disks check")
        check(n.wait(lambda: s.status()["action"] == "idle" and "mismatch" not in alerts(n), 900, 5), f"the message stays although it is over: {alerts(n)} {s.status()}")
        n.reboot()

    # 2. A new disk, and one place on the old one cannot be read
    if not two:
        return
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    n.fault(0, bad_read=[[place, 8]])
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    # The copy goes on, and so does everybody's work
    done = lambda: s.status()["action"] == "idle" and s.status()["state"] == "ok"
    end = time.time() + 900
    while not done() and time.time() < end:
        out = n.smb("put marked.bin meanwhile.bin")
        check(n.code == 0 and "NT_STATUS" not in out and "readonly" not in alerts(n), f"stopped while the new disk is filled: {out} {alerts(n)}")
        time.sleep(3)
    check(done(), f"{s.status()}")
    check(n.wait(lambda: "spots: Some spots cannot be read on either of the two disks" in alerts(n), 90, 3), f"no message about the spot: {alerts(n)} {n.sh('cat /sys/block/md0/md/dev-*/bad_blocks')}")
    note("An unreadable spot while a new disk is filled", alerts(n))
    n.fault(0)
    n.reboot()
    s.boot([s.a, new], odd=True)
    s.up()
    check(n.wait(lambda: "spots: Some spots cannot be read on either" in alerts(n), 60, 3), f"forgotten after a restart: {alerts(n)}")
    check(n.wait(lambda: n.pic.last("status") == "status-red", 30), "light")
    # Both have the same entry. So the new one has nothing there that the old one does not have, and comes back by itself as always
    n.reboot()
    s.boot([s.a, None], odd=True)
    s.up()
    n.sh("echo x > /srv/data/Files/alone; sync")
    n.reboot()
    s.boot([s.a, new], odd=True)
    s.up()
    check(n.wait(lambda: s.status()["missing"] == 0, 300, 3) and "mirror:" not in alerts(n), f"not taken back: {s.status()} {alerts(n)}")


@test("The program behind the file server hangs: started again, and the page says so")
def hung_server(s):
    n = s.mirror()
    check(n.smb("ls") and n.code == 0, "login")
    # It only needs longer, for example because the disks are busy: the right password works, and a wrong one is still wrong
    for password, answer in ((PW, ""), ("wrong", "NT_STATUS_LOGON_FAILURE")):
        t = time.time()
        n.sh("kill -STOP $(pidof ksmbd.mountd); (sleep 5; kill -CONT $(pidof ksmbd.mountd)) > /dev/null 2>&1 < /dev/null &")
        out = n.smb("ls", user=f"nas%{password}")
        check(time.time() - t > 4, f"the login did not have to wait: this proves nothing: {out}")
        check(answer in out and (n.code == 0) == (not answer), f"a login that has to wait: {out}")
    t = time.time()
    n.sh("kill -STOP $(pidof ksmbd.mountd)")
    out = n.smb("ls")
    check(n.code != 0, "the program is not needed for a login? Then this test proves nothing")
    check("LOGON_FAILURE" not in out and "INSUFFICIENT_RESOURCES" in out, f"nobody has looked at the password, but it is called wrong: {out}")
    check(n.wait(lambda: n.smb("ls") and n.code == 0, 180, 3), f"it was not started again: {n.smb('ls')} {alerts(n)} {n.sh('ps | grep ksmbd; dmesg | tail -20')}")
    # When the first process is killed, Linux wakes the second one for a moment, and it may answer this login. Then both are new
    check(n.wait(lambda: len(n.ssh("pidof ksmbd.mountd").split()) == 2, 60, 2), f"the one that hangs is still there: {n.sh('ps | grep ksmbd')}")
    check(n.wait(lambda: n.smb("ls") and n.code == 0, 60, 3), f"no login with the new one: {n.smb('ls')}")
    note("The file server's program hangs", f"logins work again after {time.time() - t:.0f} s, until then: {out.splitlines()[-1][:80]}")
    check(n.wait(lambda: "sharing" not in alerts(n), 60, 3), f"the message stays: {alerts(n)}")
    check(re.search(r"File sharing had stopped answering on \d+ \w+ at \d\d:\d\d\. It was started again\.", notes(n)), f"note: {notes(n)!r}")


@test("Both disks are gone for a moment and come back under other names")
def vanished(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    n.smb("put src.bin before.bin")
    n.sh("sync; echo part > /srv/data/lost+found/part; sync")
    # Nothing may be written between the two: then the first one has failed, the second one knows that, and it rightly stays out.
    # The mirror's notes about what was written come up to 10 s after it
    n.sh("a=; for i in 1 2 3 4 5 6 7 8; do b=$(awk '{print $5}' /sys/block/sda/stat /sys/block/sdb/stat); [ \"$a\" != \"$b\" ] || break; a=$b; sleep 11; done", seconds=150)
    n.sh("echo 1 > /sys/block/sda/device/delete; echo 1 > /sys/block/sdb/device/delete; sleep 3; for h in /sys/class/scsi_host/host*/scan; do echo '- - -' > $h; done")
    t = time.time()
    n.smb("put src.bin during.bin")
    ok = lambda: s.status()["state"] == "ok" and n.ssh("ls -d /sys/block/md0/slaves/sd*/partition") != "" and n.sh("grep -c ' /srv/data ' /proc/mounts") == "1"
    check(n.wait(ok, 180, 3), f"the data area was not started again: {s.status()} {alerts(n)} {n.sh('ls /sys/block; cat /proc/mdstat; dmesg | tail -30')}")
    check(n.wait(lambda: "blocks" in n.smb("put src.bin after.bin; ls"), 60, 3), "no copy afterwards")
    note("Both disks gone for 3 s", f"data area works again after {time.time() - t:.0f} s")
    check("could not store everything on" in notes(n), f"what was saved in between is lost, and nobody says so: {notes(n)!r}")
    check("they are in the folder lost+found" in notes(n), f"nobody says where the parts of files are: {notes(n)!r}")
    check("lost its power" not in notes(n), f"it was not the power: {notes(n)!r}")
    n.sh("rm /srv/data/lost+found/part")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True
    for f in ("before.bin", "after.bin"):
        check(n.sh(f"sha256sum /srv/data/Files/{f}").startswith(want), f"{f} is damaged")
    check(s.status()["missing"] == 0, f"{s.status()}")
    n.sh("rm -f /etc/feather/notes/*; /usr/lib/feather/settings save")


@test("The file server cannot start, or the web page hangs: the light says so")
def dead_services(s):
    n = s.mirror()
    light = lambda want, seconds: n.wait(lambda: n.pic.last("status") == want, seconds)
    check(light("status-green", 60), f"light: {n.pic.last('status')}")
    n.sh("dmesg -c > /dev/null; cp /usr/sbin/ksmbd.mountd /run/keep; printf '#!/bin/sh\\nexit 1\\n' > /run/bad; chmod 755 /run/bad; mount --bind /run/bad /usr/sbin/ksmbd.mountd 2> /dev/null "
         "|| { rm /usr/sbin/ksmbd.mountd; cp /run/bad /usr/sbin/ksmbd.mountd; }; sv -w 60 restart ksmbd || true", seconds=200)  # it may well wait to the end
    check(light("status-red", 150), f"the file server cannot start: light {n.pic.last('status')} {alerts(n)}")
    check("sharing:" in alerts(n) and "started again on" not in notes(n) and "It was started again" not in notes(n), f"{alerts(n)} {notes(n)}")
    # If it does not help, it is not tried for ever: each time cuts what may still work
    tries = lambda: int(n.sh("dmesg | grep -c 'starting the file server again' || true"))
    check(n.wait(lambda: tries() == 3, 500, 5), f"{tries()} times")
    n.rest(90)
    check(tries() == 3 and "sharing:" in alerts(n), f"{tries()} times; {alerts(n)}")
    # The name is a link to the program behind all "ksmbd." commands, also behind the one that "watch" asks with. And what is just
    # running cannot be unmounted: runsv starts it again and again
    n.sh("sv -w 10 force-stop ksmbd > /dev/null; i=0; while grep -q ksmbd /proc/mounts && [ $i -lt 50 ]; do umount /usr/sbin/ksmbd.mountd 2> /dev/null || sleep 0.2; i=$((i + 1)); done; "
         "rm -f /usr/sbin/ksmbd.mountd; cp /run/keep /usr/sbin/ksmbd.mountd; chmod 755 /usr/sbin/ksmbd.mountd; sv -w 60 start ksmbd", seconds=200)
    check(n.sh("grep -c ksmbd /proc/mounts || true") == "0", "the test could not take the broken program away")
    check(light("status-green", 120) and n.smb("ls") and n.code == 0,
          f"it works again: {alerts(n)} {n.pic.last('status')} {n.ssh('ksmbd.control --list; echo $?; sv status /etc/sv/ksmbd /etc/sv/watch; ls -l /run/feather/alerts; dmesg | grep -v Child | tail -15')}")
    t = time.time()
    n.sh("kill -STOP $(pidof featherd)")
    check(n.wait(lambda: "status-red" in n.pic.since(t), 150), f"the page hangs: light {n.pic.since(t)} {alerts(n)}")
    check(n.wait(lambda: port_open(n.ports[80]), 60, 2), "the page was not started again")
    check(light("status-green", 90), f"{alerts(n)}")
    note("The web page hangs", f"red light, and it answers again after {time.time() - t:.0f} s at the latest")
    if n.sh("[ -e /etc/sv/files ] && echo yes || true"):
        t = time.time()
        n.sh("kill -STOP $(sv status /etc/sv/files | sed -n 's/.*(pid \\([0-9]*\\)).*/\\1/p')")
        check(n.wait(lambda: "The list of files on this page had stopped answering on" in notes(n), 150, 3), f"the list of files hangs, and nobody noticed: {notes(n)}")
        check(n.wait(lambda: n.ssh("/usr/lib/feather/feather-ctl files ping; echo $?").endswith("0"), 60, 3), "the list of files was not started again")
        check("status-red" not in n.pic.since(t), f"a red light for that: {n.pic.since(t)}")


@test("A disk that has failed does not come back by itself; one that was only pulled out does")
def failed_disk(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    marks = "cat /etc/feather/failed-disks 2> /dev/null || true"
    fill = "dd if=/dev/zero of=/srv/data/Files/w bs=64k count=800 conv=fsync"

    # Pulled out in the middle of writing, put in again a minute later
    if s.case("pulled out while writing"):
        n.sh(f"({fill}; {fill}) > /dev/null 2>&1 & sleep 1; echo 1 > /sys/block/sdb/device/delete")
        check(n.wait(lambda: s.status()["missing"] == 1, 60, 2), f"{s.status()}")
        n.rest(60)
        check(n.sh(marks) == "" and "failed-" not in alerts(n), f"a pulled disk was marked: {n.sh(marks)} {alerts(n)}")
        n.sh("for h in /sys/class/scsi_host/host*/scan; do echo '- - -' > $h; done")
        check(n.wait(lambda: s.status()["missing"] == 0, 300, 2), f"the pulled disk did not come back: {s.status()} {alerts(n)} {n.sh('dmesg | tail -20')}")
        s.synced()
        check(n.sh(marks) == "" and "failed-" not in alerts(n), f"marked: {n.sh(marks)} {alerts(n)}")
        note("A disk pulled out while writing and put in again", "is back in the mirror without a click")
        n.reboot()
        s.boot([s.a, s.b], odd=True)
        s.up()

    if s.case("stops working"):
        # It stops working, but is still there. Meanwhile the page is open: it asks for the numbers, and for everything else only if "rev" is a new one
        page, shown = owner(n), {}

        def look():
            rev = page.ask("/api/live")[1]["rev"]
            if rev != shown.get("rev"):
                shown.update(rev=rev, scan=page.ask("/api/state")[1]["scan"]["disks"])
            return [bool(d["failed"]) for d in sorted(shown["scan"], key=lambda d: d["dev"])]
        check(look() == [False, False], f"{shown}")
        n.fault(1, fail=True)
        n.sh(fill + " 2> /dev/null", seconds=300)
        words = "failed-sdb: " + re.escape(disk_names(n)[1]) + r" stopped working on \d+ \w+\. Replace it, or try it again\."
        check(n.wait(lambda: re.search(words, alerts(n)), 150, 3), f"no message: {alerts(n)} {n.sh('cat /sys/block/md0/md/dev-*/state')}")
        note("A disk stops working", alerts(n))
        check(n.wait(lambda: look() == [False, True], 120, 2), f"an open page does not show it: {shown} {n.sh('cat /run/feather/disks.json; dmesg | grep -v Child | tail -20')}")
        # The guide's commands for a new beginning would make the NAS forget that
        out = n.ssh(new_beginning(), seconds=150) + n.err
        check("Nothing was done" in out and n.alive() and n.sh("test -s /etc/feather/data.conf && test -s /etc/feather/failed-disks && cat /run/feather/settings") == "loaded", f"a new beginning with a failed disk: {out}")
        note("A new beginning while a disk has failed", out)
        n.fault(1)  # after a restart it seems to work again

        def left_alone(what):
            s.boot([s.a, s.b], odd=True)
            s.up()
            check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 100, 200, 5), "time")  # all looks at the disks are over
            check(s.status()["missing"] == 1, f"{what}: the failed disk was taken back: {s.status()}")
            check(re.search(words, alerts(n)), f"{what}: the message is gone: {alerts(n)}")
            check([x["failed"] > 0 for x in json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]] == [False, True], "disks list")
        n.reboot()
        left_alone("restart")
        # Now it works again and has the note as well. When it had failed, that could not be stored on it
        check(all("etc/feather/failed-disks" in x.settings()[-1][2] for x in (s.a, s.b)), "one of the disks has older settings")
        n.kill()
        left_alone("power cut")
        # One more try, with one click
        b = owner(n)
        b.do("disks", "retry")
        check(n.wait(lambda: s.status()["missing"] == 0, 60, 2), f"{s.status()} {alerts(n)}")
        s.synced()
        check(n.sh(marks) == "" and "failed-" not in alerts(n), f"{n.sh(marks)} {alerts(n)}")
        n.reboot()
        s.boot([s.a, s.b], odd=True)
        s.up()
        check(s.status()["missing"] == 0 and alerts(n) == "", f"{s.status()} {alerts(n)}")

    # It gives no answer at all any more, and the NAS has not noticed that yet: the list still calls it a member. Nothing may be forgotten then, and
    # nobody waits for that disk
    if not s.case("no answer at all"):
        return
    n.fault(1, silent=True)
    began = time.time()
    out = n.ssh(new_beginning(), seconds=200) + n.err
    check("Nothing was done" in out and "does not answer" in out and n.alive() and n.sh("cat /run/feather/settings; sed -n 's/^mode=//p' /etc/feather/data.conf") == "loaded\nmirror", f"a new beginning with a dead disk: {out}")
    note("A new beginning with a disk that does not answer", f"{out} ({time.time() - began:.0f} s, emulator)")


def fail_second(s):
    """The second disk does not do its work, the kernel throws it out. Then it seems to work again, as after a restart"""
    n = s.nas
    words = "failed-sdb: " + re.escape(disk_names(n)[1]) + r" stopped working on \d+ \w+\. Replace it, or try it again\."
    n.fault(1, fail=True)
    n.sh("dd if=/dev/zero of=/srv/data/Files/w bs=64k count=800 conv=fsync 2> /dev/null; rm /srv/data/Files/w", seconds=300)
    check(n.wait(lambda: re.search(words, alerts(n)), 150, 3), f"no message: {alerts(n)}")
    n.fault(1)


def all_disks_looked_at(n):
    """45 to 50 s after a start the NAS stops looking for disks, see board.c. Then it goes through all of them once more, notes one that has just failed, and
    says things anew. On a fast computer that is in the middle of a test"""
    check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 52 and not n.ssh("ps | grep 'feather/[e]vent disks'"), 200), "it looks at its disks all the time")


def use(n, times):
    """Somebody works with it: each time the mirror writes on its papers that it was used once more"""
    n.sh(f"for i in $(seq {times}); do echo $i > /srv/data/Files/used; sync; sleep 0.4; done", seconds=60 + 3 * times)


RESCAN = "for h in /sys/class/scsi_host/host*/scan; do echo '- - -' > $h; done"


@test("The guide's commands for a new beginning do nothing with a bad disk that nobody has noted yet, or that was silent from the start")
def begin_bad_disk(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    commands = new_beginning()

    def refused(what, before, word):
        out = n.ssh(before + "\n" + commands, seconds=200) + n.err
        check(out.startswith("as planned"), f"{what}: this proves nothing: {out}")
        check("Nothing was done" in out and re.search(word, out), f"{what}: {out}")
        check(n.alive() and n.sh("test -s /etc/feather/data.conf && test -s /etc/hostname && echo there") == "there", f"{what}: something was erased")
        note(what, out)
    all_disks_looked_at(n)
    # It still reads, but refuses every write. The mirror throws it out at once, "watch" notes it only at its second look. Without
    # "watch", so that it stays like that
    n.sh("kill -STOP $(cat /etc/sv/watch/supervise/pid)")
    n.fault(1, bad_write=[[0, 1 << 40]])
    n.sh("dd if=/dev/zero of=/srv/data/Files/w bs=64k count=16 conv=fsync 2> /dev/null", seconds=200)
    unnoted = "grep -q faulty /sys/block/md0/md/dev-sdb*/state && [ ! -e /etc/feather/failed-disks ] && echo as planned"
    refused("A new beginning with a faulty disk, not noted", unnoted, "just stopped working")
    # And with "watch", which notes it and takes it out of the mirror while the commands wait. While the kernel still tries again what this disk has refused, a
    # question to it can fail as well
    refused("The same, noted meanwhile", unnoted + "; kill -CONT $(cat /etc/sv/watch/supervise/pid)", "stopped working|does not answer")
    check(n.wait(lambda: "failed-sdb" in alerts(n), 90, 3), f"it was never noted: {alerts(n)}")

    # Silent from the start: the list leaves that disk out
    n.reboot()
    s.again([s.a, s.b], odd={1: {"silent": True}})
    refused("A new beginning with a disk that was silent from the start",
            "[ $(/usr/lib/feather/disks list | grep -o '\"name\"' | wc -l) = 1 ] && echo as planned", "does not answer")
    check(n.sh("test -s /etc/feather/failed-disks && echo there") == "there", "the note about the bad disk is gone")
    # It answers again, but the NAS still runs without it
    n.fault(1)
    n.rest(35)
    refused("The same disk, answering again", "[ $(/usr/lib/feather/disks list | grep -o '\"name\"' | wc -l) = 1 ] && echo as planned", "did not answer when the NAS started")


# --- Two halves that were used without each other: which one was used last? ---

def alone(s, disk, name, times=0, **k):
    """The NAS with this disk only, in the bay where it belongs. A file is saved, and the start is confirmed"""
    n, was = s.nas, (disk.last() or {"count": 0})["count"]
    s.boot([disk if d is disk else None for d in (s.a, s.b)], **k)
    s.up()
    n.sh(f"echo {name} > /srv/data/Files/{name}.txt; sync")
    if times:
        use(n, times)
    confirmed(s, disk, was)


def confirmed(s, disk, was=0):
    """The disk itself knows that this start was good"""
    check(s.nas.wait(lambda: (disk.last() or {"count": 0})["count"] > was, 60, 2), f"the disk does not say that it was used: {was} {disk.last()}")


def in_use(n):
    """Which of these files are there"""
    return {x.removesuffix(".txt") for x in n.sh("ls /srv/data/Files").split() if x.endswith(".txt")}


def parted(n, left, used, sure=True):
    """The message if both may have files that the other one does not have. left, used: 0 or 1. sure: the NAS knows which one was used last"""
    names = disk_names(n)
    which = f"It uses {short(names[used])} now, which was used last." if sure else f"The NAS cannot tell which one was used last. It uses {short(names[used])} now."
    return (f"mirror: {names[left]} and {names[used]} were used without each other, so each may have files that the other one does not have. Do not erase either of them. {which} "
            f"1. To see the files on {short(names[left])}, shut the NAS down, take {short(names[used])} out and start it again. 2. Copy what you need to another computer. "
            f"3. Shut the NAS down, put {short(names[used])} back, and a new disk in the place of {short(names[left])}.")


def must_stay(s, left, text, what):
    """The page says it, and neither "Try again" nor "Replace" touches the disk that is left out. left: 0 or 1"""
    n, dev = s.nas, ("sda", "sdb")[left]
    check(n.wait(lambda: text in alerts(n), 60, 3), f"{what}: {alerts(n)}")
    check("which erases it" not in alerts(n) and "Replace it" not in alerts(n), f"{what}: it is offered for erasing: {alerts(n)}")
    keep = {d["name"]: d["keep"] for d in json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]}
    check(sorted(keep.values()) == [False, True] and (keep.get(dev) or dev not in keep), f"{what}: the page would offer to use it as a new disk: {keep}")
    n.ssh("/usr/lib/feather/disks retry", seconds=200)
    n.ssh(f"/usr/lib/feather/disks replace {dev if dev in keep else next(d for d in keep if keep[d])}", seconds=200)
    # If it was used last, it also has the newest settings, and then that is what is said first
    check(n.code == 1 and re.search("may have files that the disk in use does not have|A disk with newer settings of this NAS was put in", n.err), f"{what}: \"Replace\" would erase it: {n.code} {n.err}")
    check(s.status()["missing"] == 1 and text in alerts(n), f"{what}: {s.status()} {alerts(n)}")


@test("The older half was used more often than the newer one: the newest files are in use, also after the newer one got a new partner, at each start")
def older_used_more(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "older", 60)
    n.reboot()
    alone(s, s.b, "newest")
    n.reboot()
    before = s.a.digest(AREA_END)
    check(s.a.md_events() > s.b.md_events() + 20, f"the older one has no higher number, this test proves nothing: {s.a.md_events()} {s.b.md_events()}")
    s.boot([s.a, s.b])
    s.up()
    check(in_use(n) == {"newest"}, f"the older files are in use: {in_use(n)} {alerts(n)}")
    must_stay(s, 0, parted(n, 0, 1), "both were used alone")
    n.reboot()
    check(s.a.digest(AREA_END) == before, "the disk that was left out was written")
    # The newer one gets a new partner. From then on it says "AA": md has forgotten that it was ever alone. The old one still names it
    new = s.disk("new.img")
    s.boot([new, s.b])
    s.up()
    n.sh("/usr/lib/feather/disks replace sda", seconds=300)
    s.synced()
    n.sh("echo later > /srv/data/Files/later.txt; sync")
    n.reboot()
    check(s.a.md_events() > s.b.md_events(), f"the older one has no higher number, this test proves nothing: {s.a.md_events()} {s.b.md_events()}")
    for what in ("the first start", "the second one", "the third one"):
        s.boot([s.a, s.b])
        s.up()
        check(in_use(n) == {"newest", "later"}, f"{what}: the older files are in use: {in_use(n)} {alerts(n)}")
        must_stay(s, 0, parted(n, 0, 1), what)
        n.reboot()
        check(s.a.digest(AREA_END) == before, f"{what}: the disk that was left out was written")
    # And the two that belong together find each other again
    s.boot([new, s.b])
    s.up()
    check(n.wait(lambda: s.status()["missing"] == 0 and "mirror:" not in alerts(n), 120, 3), f"{s.status()} {alerts(n)}")


@test("The NAS runs with the older half when the newer one is put in: nobody can erase the newer one, and after a restart it is in use")
def newer_comes_late(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "older", 60)
    n.reboot()
    alone(s, s.b, "newest")
    n.reboot()
    before, was = s.b.digest(AREA_END), s.a.last()["count"]
    s.boot([s.a, None], late=s.b)
    s.up()
    confirmed(s, s.a, was)
    n.plug()
    names = lambda: [n.sh(f"/usr/lib/feather/disk-name known {d}") for d in n.sh("ls /sys/block | grep '^sd'").split()]
    check(n.wait(lambda: "mirror: " in alerts(n), 90, 3), alerts(n))
    first, second = names()
    text = f"mirror: {second} was used later than {first}, the disk in use, and may have newer files. Do not erase it. Restart the NAS, then it uses {short(second)}."
    must_stay(s, 1, text, "put in while it runs")
    use(n, 20)
    n.reboot()
    check(s.b.digest(AREA_END) == before, "the newer one was written")
    before = s.a.digest(AREA_END)
    for what in ("the next start", "one more start"):
        s.boot([s.a, s.b])
        s.up()
        check(in_use(n) == {"newest"}, f"{what}: not the one that the message has named: {in_use(n)} {alerts(n)}")
        must_stay(s, 0, parted(n, 0, 1), what)
        n.reboot()
        check(s.a.digest(AREA_END) == before, f"{what}: the other one was written")


@test("A half that must stay is used alone, but that start is never confirmed: it must stay all the same, and only the owner can say otherwise")
def stays_protected(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "first")
    n.reboot()
    alone(s, s.b, "second", clock="2000-01-01T00:00:00")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    got = in_use(n)
    check(got in ({"first"}, {"second"}), f"mixed: {got}")
    used = 0 if got == {"first"} else 1
    left, disks = 1 - used, (s.a, s.b)
    must_stay(s, left, parted(n, left, used, False), "at the start")
    n.reboot()
    # As the message says: the other one alone. But the power goes before that start is confirmed
    s.boot([d if d is disks[left] else None for d in disks])
    check(n.reachable() and n.wait(lambda: n.ssh("mountpoint -q /srv/data && echo yes") == "yes", 60, 1), "no files")
    n.sh("echo lost > /srv/data/Files/lost.txt; sync")
    check(n.ssh("ls /run/feather/healthy 2> /dev/null") == "", "it was confirmed, this test proves nothing")
    n.kill()
    alone(s, disks[used], "more")
    n.reboot()
    before = disks[left].digest(AREA_END)
    for what in ("both again", "one more start"):
        s.boot([s.a, s.b])
        s.up()
        check(in_use(n) == got | {"more"}, f"{what}: {in_use(n)} {alerts(n)}")
        must_stay(s, left, parted(n, left, used), what)
        n.reboot()
        check(disks[left].digest(AREA_END) == before, f"{what}: the disk that was left out was written")
    s.boot([s.a, s.b])
    s.up()
    n.sh(f"/usr/lib/feather/disks replace {('sda', 'sdb')[left]} erase-the-only-copy", seconds=300)
    s.synced()
    check(s.status()["state"] == "ok" and in_use(n) == got | {"more"} and n.wait(lambda: alerts(n) == "", 60, 3), f"{s.status()} {alerts(n)}")


@test("The newest half gives no answer at one start: the page says that the files may be older, and the newest half can never be erased because of it")
def newest_silent(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "older")
    n.reboot()
    alone(s, s.b, "newest", 30)
    n.reboot()
    before, was = s.b.digest(AREA_END), s.a.last()["count"]
    s.boot([s.a, s.b], odd={1: {"silent": True}})
    s.up()
    check(in_use(n) == {"older"}, f"{in_use(n)}")
    check(n.wait(lambda: "mirror: The other disk does not answer. It may have been used last, so what you see now may be older files." in alerts(n), 90, 3), alerts(n))
    confirmed(s, s.a, was)
    n.fault(1)
    n.reboot()
    # That start counts for which one is in use, and for nothing else
    for what in ("it answers again", "one more start"):
        s.boot([s.a, s.b])
        s.up()
        check(in_use(n) == {"older"}, f"{what}: {in_use(n)} {alerts(n)}")
        must_stay(s, 1, parted(n, 1, 0), what)
        n.reboot()
        check(s.b.digest(AREA_END) == before, f"{what}: the newest one was written")
    # And one start with it alone brings its files back
    alone(s, s.b, "back")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(in_use(n) == {"newest", "back"}, f"{in_use(n)} {alerts(n)}")
    must_stay(s, 0, parted(n, 0, 1), "after a start with it alone")


@test("The clock was in the year 2000 while one half was used alone: nobody can tell which one is newer, the same one is in use at each start, and one start alone changes it")
def clock_of_2000(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "first")
    n.reboot()
    alone(s, s.b, "second", 30, clock="2000-01-01T00:00:00")
    check(n.sh("date +%Y") == "2000", "the clock is right, this test proves nothing")
    n.reboot()
    disks, names = (s.a, s.b), ("first", "second")
    s.boot([s.a, s.b])
    s.up()
    got = in_use(n)
    check(len(got) == 1, f"mixed: {got}")
    used = names.index(got.pop())
    left = 1 - used
    must_stay(s, left, parted(n, left, used, False), "at the start")
    n.reboot()
    before = disks[left].digest(AREA_END)
    s.boot([s.a, s.b], clock="2000-01-01T00:00:00")
    s.up()
    check(in_use(n) == {names[used]}, f"one more start uses the other one: {in_use(n)}")
    must_stay(s, left, parted(n, left, used), "one more start, with the wrong clock")
    n.reboot()
    check(disks[left].digest(AREA_END) == before, "the disk that was left out was written")
    # Then somebody looks at the other one, also with the wrong clock. That counts
    alone(s, disks[left], "looked", clock="2000-01-01T00:00:00")
    check(in_use(n) == {names[left], "looked"}, f"{in_use(n)}")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(in_use(n) == {names[left], "looked"}, f"not the one that was used last: {in_use(n)} {alerts(n)}")
    must_stay(s, used, parted(n, used, left), "after somebody has looked")


@test("Both halves were used alone before there were notes about it: the way out that the page names works, with one start")
def way_out_after_update(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    disks, names = (s.a, s.b), ("first", "second")
    for d, name in zip(disks, names):
        alone(s, d, name)
        n.reboot()
    for d in disks:
        d.partner("")
    s.boot([s.a, s.b])
    s.up()
    got = in_use(n)
    check(len(got) == 1, f"mixed: {got}")
    used = names.index(got.pop())
    left = 1 - used
    must_stay(s, left, parted(n, left, used, False), "after the update")
    confirmed(s, disks[used])
    n.reboot()
    alone(s, disks[left], "looked")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(in_use(n) == {names[left], "looked"}, f"not the one that was used last: {in_use(n)} {alerts(n)}")
    must_stay(s, used, parted(n, used, left), "after somebody has looked")


@test("A disk was out during the update to the first version with notes, and was never used alone: the mirror can be made whole with it")
def out_during_update(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "newest", 5)
    n.reboot()
    for d in (s.a, s.b):
        d.partner("")
    before = s.b.digest(AREA_END)
    for what in ("the first start", "one more start"):
        s.boot([s.a, s.b])
        s.up()
        confirmed(s, s.a)
        check(in_use(n) == {"newest"}, f"{what}: {in_use(n)} {alerts(n)}")
        check(n.wait(lambda: f"mirror: {disk_names(n)[1]} has your files as they were on" in alerts(n), 60, 3), f"{what}: {alerts(n)}")
        n.reboot()
        check(s.b.digest(AREA_END) == before, f"{what}: it was written without being asked")
    s.boot([s.a, s.b])
    s.up()
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
    s.synced()
    check(s.status()["state"] == "ok" and in_use(n) == {"newest"} and n.wait(lambda: alerts(n) == "", 60, 3), f"{s.status()} {alerts(n)}")


@test("The battery of the clock is empty at the start with both halves: the newest one is in use, and the time is written as soon as the clock is right")
def clock_at_start(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "older", 60)
    n.reboot()
    alone(s, s.b, "newest")
    n.reboot()
    check(s.a.md_events() > s.b.md_events() + 20, f"the older one has no higher number, this test proves nothing: {s.a.md_events()} {s.b.md_events()}")
    before, was = s.a.digest(AREA_END), s.b.last()
    s.boot([s.a, s.b], clock="2000-01-01T00:00:00")
    s.up()
    check(in_use(n) == {"newest"}, f"the older one is in use: {in_use(n)} {alerts(n)}")
    must_stay(s, 0, parted(n, 0, 1, False), "with the wrong clock")
    confirmed(s, s.b, was["count"])
    now = s.b.last()
    check(now["time"] == 0, f"a time from the wrong clock was noted: {now}")
    n.sh(f"date -u -s @{int(time.time())}; /usr/lib/feather/event step")  # what ntpd does
    check(n.wait(lambda: s.b.last()["time"] >= n.began, 60, 2) and s.b.last()["count"] == now["count"], f"the time is not written anew: {now} {s.b.last()}")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(in_use(n) == {"newest"}, f"one more start: {in_use(n)} {alerts(n)}")
    must_stay(s, 0, parted(n, 0, 1), "one more start")
    n.reboot()
    check(s.a.digest(AREA_END) == before, "the disk that was left out was written")


@test("The clock was years ahead while one half was used alone: one start with that disk alone and the right clock is enough")
def clock_ahead(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "first")
    n.reboot()
    alone(s, s.b, "second", clock="2031-01-01T00:00:00")
    check(s.b.last()["time"] > time.time() + 1e8, f"the clock was not ahead, this test proves nothing: {s.b.last()}")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    got = in_use(n)
    check(got in ({"first"}, {"second"}), f"mixed: {got}")
    used = 0 if got == {"first"} else 1
    must_stay(s, 1 - used, parted(n, 1 - used, used, False), "at the start")
    n.reboot()
    alone(s, s.b, "looked")
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(in_use(n) == {"second", "looked"}, f"not the one that was used last: {in_use(n)} {alerts(n)}")
    must_stay(s, 0, parted(n, 0, 1), "after a start with it alone")


@test("Twenty starts with the older half that were never confirmed: it is not the newest one because of them")
def twenty_starts(s):
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    alone(s, s.a, "newest")
    n.reboot()
    for i in range(20):
        s.boot([None, s.b])
        check(n.reachable() and n.wait(lambda: n.ssh("mountpoint -q /srv/data && echo yes") == "yes", 60, 1), f"start {i + 1}: no files")
        check(n.ssh("ls /run/feather/healthy 2> /dev/null") == "", f"start {i + 1} was confirmed, this test proves nothing")
        n.kill()
    check(s.b.md_events() > s.a.md_events(), f"the older one has no higher number, this test proves nothing: {s.a.md_events()} {s.b.md_events()}")
    before = s.b.digest(AREA_END)
    for what in ("both are in", "one more start"):
        s.boot([s.a, s.b])
        s.up()
        check(in_use(n) == {"newest"}, f"{what}: the older one is in use: {in_use(n)} {alerts(n)}")
        state = n.sh("mdadm --examine /dev/sdb2 | sed -n 's/.*Array State : \\([^ ]*\\).*/\\1/p'")
        check(state != "AA", f"{what}: the half that was used alone does not say so: {state}")
        must_stay(s, 1, parted(n, 1, 0), what)
        n.reboot()
        check(s.b.digest(AREA_END) == before, f"{what}: the disk that was left out was written")


@test("A disk has failed: try again and replace work at once. Then the good one is pulled out by mistake: nothing is lost")
def good_disk_pulled(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 8 << 20, 1)
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    all_disks_looked_at(n)
    fail_second(s)
    stamp = "stat -c '%i %Y %Z' /run/feather/alerts/failed-sdb; cat /run/feather/alerts/failed-sdb"
    first = n.sh(stamp)
    n.rest(40)
    again = n.sh(stamp)
    check(again == first, f"the same message is made again and again, and each time it beeps: {first} {again}")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]
    check([x["failed"] > 0 for x in d] == [False, True] and d[1]["state"] == "feather", f"the page cannot offer anything: {d}")
    n.sh("/usr/lib/feather/disks retry", seconds=120)
    check(n.wait(lambda: s.status()["missing"] == 0, 60, 2) and "failed-" not in alerts(n), f"try again: {s.status()} {alerts(n)}")
    s.synced()
    fail_second(s)
    n.smb("put src.bin newest.bin")
    use(n, 60)
    # By its serial number: a disk that is put in again may get another letter, and in the emulator the letters say which bay it is
    name_of = lambda i: n.sh(f"for d in /sys/block/sd*; do [ $(/usr/lib/feather/disk-name serial ${{d##*/}}) != FEATHER{i} ] || echo ${{d##*/}}; done")

    def pull_first():
        name = name_of(0)
        check(re.fullmatch(r"sd[a-z]", name), f"the good disk has no name, or two: {name!r}")
        n.sh(f"echo 1 > /sys/block/{name}/device/delete")

    # The wrong one
    pull_first()
    check(n.wait(lambda: re.search(r"data: Only Disk \d \([^)]*HER1\) is there, and it had stopped working before\. Put the other disk in again", alerts(n)), 150, 3), f"{alerts(n)} {s.status()}")
    check(s.status()["state"] == "failed", f"it goes on with the old files: {s.status()}")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check(d["modes"] == [], f"a new setup is offered, which would erase the disk that is left: {d}")
    n.sh(RESCAN)
    check(n.wait(lambda: s.status()["state"] == "degraded", 150, 3), f"the good disk is back: {s.status()} {alerts(n)}")
    check(n.sh("sha256sum /srv/data/Files/newest.bin").startswith(want), "newest.bin")
    check(n.wait(lambda: "data:" not in alerts(n), 60, 2) and "Replace it, or try it again" in alerts(n), alerts(n))
    note("A disk has failed, and the good one is pulled out and put in again", "the newest files are there")

    # Now the NAS starts with the failed one only, and later the good one is there
    pull_first()
    log = lambda: n.sh("dmesg | grep -v 'Child\\|Exit\\|ata[0-9]' | tail -40")
    check(n.wait(lambda: s.status()["state"] == "failed" and "data: Only Disk" in alerts(n), 150, 3), f"the good one is out for the second time: {s.status()} {alerts(n)} {log()}")
    n.sh("/usr/lib/feather/disks start", seconds=200)  # as at the next start
    now = s.status()
    check(now["state"] == "degraded", f"started with the failed one: {now}, and now {s.status()} {alerts(n)} {log()}")
    check(re.search(r"failed-sdb: Disk \d \([^)]*HER1\) had stopped working on \d+ \w+, and it is the only disk in use now\. Newer files may be on the other disk: put that one in and restart the NAS\.", alerts(n)), alerts(n))
    check("Replace" not in alerts(n) and "mirror:" not in alerts(n), f"this disk must not be replaced or erased, it is the only one: {alerts(n)}")
    n.sh("echo side > /srv/data/Files/side; sync")
    n.sh(RESCAN)
    check(n.wait(lambda: "mirror: " in alerts(n), 150, 3), alerts(n))
    first, second = (n.sh(f"/usr/lib/feather/disk-name known {name_of(i)}") for i in (0, 1))
    check("HER0" in first and "HER1" in second, f"{first}, {second}")
    check(f"mirror: {first} was used later than {second}, the disk in use, and may have newer files. Do not erase it. Restart the NAS, then it uses {short(first)}." in alerts(n), alerts(n))
    good = n.sh("for d in /sys/block/sd*; do d=${d##*/}; [ -e /sys/block/md0/slaves/${d}2 ] || echo $d; done")
    n.ssh(f"/usr/lib/feather/disks replace {good}", seconds=120)
    check(n.code == 1 and f"{first} may have files that the disk in use does not have. Put a new disk in its place." in n.err, f"the disk with the newest files would be erased: {n.code} {n.err}")
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(n.sh("sha256sum /srv/data/Files/newest.bin").startswith(want), "after a restart the NAS uses the wrong disk")
    # Disk 2 was used alone after disk 1, for a moment. So only the owner can say that nobody needs what is on it
    must_stay(s, 1, parted(n, 1, 0), "after the restart")
    note("Both disks were used alone", alerts(n))
    n.sh("/usr/lib/feather/disks replace sdb erase-the-only-copy", seconds=300)
    s.synced()
    check(s.status()["state"] == "ok" and n.wait(lambda: alerts(n) == "", 60, 3), f"{s.status()} {alerts(n)}")
    check(n.sh("sha256sum /srv/data/Files/newest.bin").startswith(want), "newest.bin after replacing disk 2")


@test("The failed disk was used alone for weeks, then the other one is back: the files of those weeks stay")
def failed_alone(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 8 << 20, 1)
    marked_file(s)
    place = find(s.b, b"MARK00000500")
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    fail_second(s)
    n.reboot()
    s.boot([None, s.b], odd=True)
    s.up()
    # The disk could not store that it had failed. But it knows when it was used last
    check(s.status()["state"] == "degraded", f"{s.status()} {alerts(n)}")
    check(re.search(r"The NAS has started with Disk \d \([^)]*HER1\) only\. This disk was last used on \d+ \w+ at \d\d:\d\d\. Files that were saved later are on the other disk\.", notes(n)), f"{notes(n)!r} {alerts(n)}")
    n.smb("put src.bin weeks.bin")
    use(n, 120)
    # A place that the only disk cannot read. Nothing else was wrong with it before
    check("spots" not in alerts(n), alerts(n))
    n.fault(1, bad_read=[[place, 8]])
    n.sh("echo 3 > /proc/sys/vm/drop_caches; cat /srv/data/Files/marked.bin > /dev/null 2>&1 || true")
    check(unread_line(n, "sda", place), "the place could be read, this test proves nothing")
    check(n.wait(lambda: "spots: Some spots on the disk cannot be used any more" in alerts(n), 90, 3), f"no warning: {alerts(n)} {n.sh('dmesg | tail -20')}")
    out = n.smb("put src.bin more.bin")
    check(n.code == 0 and "NT_STATUS" not in out and "readonly" not in alerts(n), f"saving must go on: {out} {alerts(n)}")
    n.fault(1)
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(n.sh("sha256sum /srv/data/Files/weeks.bin 2> /dev/null || true").startswith(want), f"the files of those weeks are gone from view: {alerts(n)}")
    check(n.wait(lambda: "mirror: " in alerts(n), 60, 3), alerts(n))
    first, second = disk_names(n)
    check(parted(n, 0, 1) in alerts(n), alerts(n))
    check("Replace" not in alerts(n) and "put that one in" not in alerts(n) and "has started with" not in notes(n), alerts(n) + notes(n))
    note("The failed disk was used for a long time, then the other one is back", alerts(n))


@test("Disk 1 and Disk 2 are the same ones in the messages, in the list and on the page, whichever port is bay 1")
def bay_names(s):
    """Somebody pulls out a disk because of its number. The serial number on its label decides who is right"""
    n = s.mirror()
    s.synced()
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    fail_second(s)

    def same(what, serials, failed=None):
        """The page as a browser gets it, and each message, for the disks with these serial numbers: {serial number: kernel name}.
        `failed`: the ones that have stopped working, None if that does not matter"""
        check(n.wait(lambda: port_open(n.ports[80]), 60), "page")
        seen, called = {}, {}

        def there():
            state = owner(n).ask("/api/state")[1]
            seen.update({"scan": (state["scan"] or {}).get("disks", []), "disks": state["disks"]})
            # Whatever the page knows by now, a disk never has two numbers
            for serial, dev in serials.items():
                on_page = {d["bay"] for d in seen["scan"] if d["serial"] == serial} | {d["bay"] for d in seen["disks"] if d["dev"] == dev}
                check(len(on_page) < 2, f"{what}: the page has two numbers for {serial}: {seen}")
                called[serial] = f"Disk {''.join(map(str, on_page))} (serial number ending in {serial[-4:]})"
            # For some seconds after the start of its programs the page still has the list from before, and that may be older than the failure
            stopped = [d["serial"] for d in seen["scan"] if d.get("failed")]
            return {d["serial"] for d in seen["scan"]} >= set(serials) and failed in (None, stopped)
        check(n.wait(there, 90, 3), f"{what}: the page does not know the disks, or shows another one than {failed} as failed: {seen}")
        for serial, dev in serials.items():
            script = n.sh(f"/usr/lib/feather/disk-name {dev}")
            check(script == called[serial], f"{what}: the page says {called[serial]}, the messages say {script}")
        return called
    both = {"FEATHER0": "sda", "FEATHER1": "sdb"}
    numbers = {}
    for swap in ("as the image has it", "yes", "no"):
        # What is not this setting, not "yes" or "no", or a comment does not count, and the file of this NAS comes last
        text = "" if swap == "as the image has it" else f"# swap_bays = maybe\nswap_bays={swap} # looked\nxswap_bays = other\n"
        n.sh("cat > /etc/feather/feather.conf; sv restart ctl web", data=text.encode(), seconds=200)
        called = same(swap, both, ["FEATHER1"])
        # The next look at the disks says it again
        said = f"failed-sdb: {called['FEATHER1']} stopped working on "
        check(n.wait(lambda: said in n.sh("/usr/lib/feather/disks faulty") + alerts(n), 90, 5), f"{swap}: {called} {alerts(n)}")
        numbers[swap] = short(called["FEATHER1"])
    check(numbers["yes"] == "Disk 1" and numbers["no"] == "Disk 2", f"{numbers}")
    # board.conf has nothing to say about it
    n.sh("rm /etc/feather/feather.conf; echo 'swap_bays = no' >> /etc/feather/board.conf; sv restart ctl web", seconds=200)
    check(short(same("board.conf", both, ["FEATHER1"])["FEATHER1"]) == numbers["as the image has it"], "board.conf counts")
    n.sh("sed -i /swap_bays/d /etc/feather/board.conf; /usr/lib/feather/settings save")
    # The note at a start with the one that had failed
    n.reboot()
    s.boot([None, s.b], odd=True)
    s.up()
    called = same("one disk", {"FEATHER1": "sda"})
    check(f"The NAS has started with {called['FEATHER1']} only." in notes(n), f"{called} {notes(n)!r} {alerts(n)}")
    note("The second disk, by port, page and messages", ", ".join(f"swap_bays {k}: {v}" for k, v in numbers.items()))


@test("Two separate disks: when the second one is pulled out, the first goes on")
def separate_pulled(s):
    n = s.fresh("separate")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", disks=[s.disk("a.img"), s.disk("b.img")])
    s.up()
    n.sh('echo "$(/usr/lib/feather/disk-name serial sda) 1798100000" > /etc/feather/failed-disks')
    n.sh("/usr/lib/feather/disks setup separate sda sdb", seconds=400)
    check(n.sh("cat /etc/feather/failed-disks 2> /dev/null || true") == "", "a new data area with a disk that counts as failed")
    mount = "grep ' /srv/data ' /proc/self/mountinfo | cut -d' ' -f1"
    before = n.sh(mount)
    n.sh("echo 1 > /sys/block/sdb/device/delete")
    check(n.wait(lambda: re.search(r"data2: \S.* is missing or does not work\. .* works, and its folders can be used as always\.", alerts(n)), 150, 3), alerts(n))
    check(before != "" and n.sh(mount) == before, "the first disk was stopped as well")
    n.sh("echo x > /srv/data/x; sync; " + RESCAN)
    check(n.wait(lambda: n.ssh("mountpoint -q /srv/data2 && echo yes") == "yes" and "data2" not in alerts(n), 150, 3), f"the second disk is back: {alerts(n)}")
    check(n.sh(mount) == before, "the first disk was stopped when the second came back")


@test("Two separate disks, and the first one is gone: a file server that hangs is found and started again also then")
def separate_server(s):
    """The look at the file server asked only for the first disk, but it also runs for the second one alone"""
    n = s.fresh("server")
    n.seed_flash(s.seed())
    pair = [s.disk(f"{x}.img", serial=f"OLD{x}") for x in "ab"]
    n.start(image=s.image, settings="flash", disks=pair)
    s.up()
    b = owner(n)
    set_up(n, b, "separate", ["sda", "sdb"], "ERASE")
    b.do("share", "add", "Second", "on=2", "robin=write")
    b.do("setup", "finish")
    n.ssh("reboot")
    check(n.ended(300), "no restart")
    n.start(image=s.image, settings="flash", disks=[None, pair[1]])
    s.up(600)
    login = lambda: "NT_STATUS" not in n.smb("ls", user=f"robin%{PW}", share="Second") and n.code == 0
    check(n.wait(login, 60, 2), f"no login: {alerts(n)}")
    n.sh("kill -STOP $(pidof ksmbd.mountd)")
    check(not login(), "the program is not needed for a login? Then this test proves nothing")
    check(n.wait(login, 180, 3), f"it was not started again: {alerts(n)} {n.sh('ps | grep ksmbd; dmesg | tail -20')}")


@test("Two separate disks: one with a bad spot is pulled out, and a new one is put in while the NAS runs. Nothing that was said about the old one is said about the new one")
def separate_hot(s):
    n = s.fresh("hot")
    n.seed_flash(s.seed())
    pair, new = [s.disk(f"{x}.img", serial=f"OLD{x}") for x in "ab"], s.disk("new.img")
    n.start(image=s.image, settings="flash", disks=pair, late=new, odd=True)
    s.up()
    b = owner(n)
    set_up(n, b, "separate", ["sda", "sdb"], "ERASE")
    for name, more in ("First", []), ("Second", ["on=2"]):
        b.do("share", "add", name, *more, "robin=write")
    b.do("setup", "finish")
    n.sh("{ printf MARKHERE0001; dd if=/dev/zero bs=4k count=64; } > /srv/data/First/old; echo second > /srv/data2/Second/old; sync")
    place, bad = find(pair[0], b"MARKHERE0001"), short(disk_names(n)[0])
    n.fault(0, bad_read=[[place, 8]])
    n.ssh("echo 3 > /proc/sys/vm/drop_caches; cat /srv/data/First/old > /dev/null", seconds=200)
    check(n.wait(lambda: f"spots: Some spots on {bad}" in alerts(n), 90, 3), f"no warning: {alerts(n)} {n.sh('dmesg | tail')}")
    n.sh("echo 1 > /sys/block/sda/device/delete")
    check(n.wait(lambda: re.search(r"data: \S.* is missing or does not work", alerts(n)), 150, 3), alerts(n))
    check(n.wait(lambda: "spots:" not in alerts(n), 60, 3), alerts(n))
    n.plug()
    check(n.wait(lambda: n.ssh("/usr/lib/feather/bays").count("sd") == 2, 90, 3), n.ssh("/usr/lib/feather/bays; cat /proc/partitions"))
    dev = next(d["name"] for d in json.loads(n.sh(LIST))["disks"] if d["state"] != "member")
    said = set_up(n, b, "repair", [dev], "ERASE")
    note("Put in while it runs", f"{dev}: {said[-300:]}")
    check('"state": "done"' in said and json.loads(n.sh(LIST))["data"] == "ok", f"{said} {alerts(n)}")
    check(n.sh("cat /srv/data2/Second/old") == "second" and not exists(n, "/srv/data/First/old"), n.sh("ls -laR /srv"))
    n.rest(60)
    check(alerts(n) == "", f"about the new disk {dev}: {alerts(n)}")


@test("Two separate disks, and one of them is dying: the message names that one, nobody shall touch the other one, and it is not put to sleep")
def separate_dying(s):
    """The first version of "reading only" knew only md0: the second disk was put to sleep, and "The disk with your files" could be either of them"""
    n = s.fresh("dying")
    n.seed_flash(s.seed())
    disks = [s.disk("a.img"), s.disk("b.img")]
    n.start(image=s.image, settings="flash", disks=disks, odd=True)
    s.up()
    n.sh("/usr/lib/feather/disks setup separate sda sdb; sed -i '/^spindown/d' /etc/feather/board.conf; echo 'spindown_minutes=1' >> /etc/feather/board.conf; "
         "echo first > /srv/data/old; echo second > /srv/data2/old; sync; /usr/lib/feather/settings save", seconds=400)
    everything = {"bad_write": [[0, os.path.getsize(disks[0].path) // 512]]}
    folder = ("/srv/data", "/srv/data2")
    ro = lambda i: f" {folder[i]} ext4 ro," in n.ssh("cat /proc/mounts")
    why = lambda: f"{alerts(n)} {n.sh('cat /proc/mdstat; grep srv /proc/mounts; dmesg | grep -v Child | tail -20')}"

    def restart(odd):
        n.ssh("reboot")
        check(n.ended(300), "no restart")
        n.start(image=s.image, settings="flash", disks=disks, odd=odd)
        s.up(600)

    def said(name):
        """This alert, or nothing"""
        return n.ssh(f"cat /run/feather/alerts/{name} 2> /dev/null")

    name = lambda x: f"disk {x[0] + 1} refuses everything"
    for bad, alert in s.cases(((1, "readonly2"), (0, "readonly")), name):
        what, good = name((bad,)), 1 - bad
        restart({bad: everything})
        names = disk_names(n)
        check(names[0] != names[1] and all("serial number ending in" in x for x in names), f"{names}")
        check(n.wait(lambda: said(alert).startswith(f"{names[bad]} does not accept anything new. Everything on it can still be read."), 120, 3), f"{what}: {why()}")
        check(said("readonly" if bad else "readonly2") == "" and "data" not in n.ssh("ls /run/feather/alerts"), f"{what}: a message about the healthy one: {why()}")
        check(ro(bad) and not ro(good) and n.sh(f"cat {folder[0]}/old {folder[1]}/old") == "first\nsecond", f"{what}: {why()}")
        n.sh(f"echo new > {folder[good]}/new{bad}; sync -f {folder[good]}; cat {folder[good]}/new{bad}")
        # The reasons, one after the other, as "disks" writes them. No step may lead to the healthy disk, or to "already set up"
        for reason, begins in ("unread", "has places that cannot be read."), ("damaged", "is damaged and could not be repaired."), ("refused", "does not accept anything new."):
            n.sh(f"echo {reason} > /run/feather/only-read-md{bad}")
            check(n.wait(lambda: said(alert).startswith(f"{names[bad]} {begins}"), 60, 2), f"{what}, {reason}: {why()}")
            text = said(alert)
            check(short(names[good]) not in text and "Copy the files from this disk" in text and "Leave the other disk in the NAS and do not erase it." in text
                  and not re.search("[Ss]et the NAS up|put a new disk", text) and len(text) < 1000, f"{what}, {reason}: {text}")
            # Each of them works without the other one, and a new one can take its place once this one is out
            check("Copy the files from the other disk as well" not in text and "The other one goes on alone." in text and "a new disk can take the place of this one" in text, f"{what}, {reason}: {text}")
        # Nothing is offered that would be refused, or make the NAS forget the healthy one
        check(json.loads(n.sh("/usr/lib/feather/disks list"))["modes"] == [], "a new setup is offered")
        out = n.ssh("/usr/lib/feather/disks setup single " + ("sdb" if bad else "sda")) + n.err
        check("already set up" in out and n.sh(f"cat {folder[good]}/old") == ("second" if good else "first"), f"setup: {out}")
        # One minute without use, then the disk would go to sleep
        n.rest(130)
        check("put to sleep" not in n.sh("dmesg") and "asleep" not in n.sh("cat /run/feather/board.json"), f"{what}: put to sleep: {why()}")
        mark = n.sh("cat /etc/feather/disks-refused")
        check("could not store everything" not in notes(n), f"{what}: it still refuses, and the note says that it is over: {notes(n)}")
    if name((0,)) in s.did:
        note("One of two separate disks refuses everything", said("readonly"))
        # Both work again. The time in the note is the one of the refusal, and it comes once
        restart(True)
        check(n.wait(lambda: not ro(0) and not ro(1) and "readonly" not in alerts(n), 60, 3), f"both work again: {why()}")
        check("The disks could not store everything on" in notes(n) and n.ssh("ls /etc/feather/disks-refused 2> /dev/null") == "" and mark.isdigit(), f"both work again: {notes(n)!r}")
        # Now they may sleep. That also shows that the look above would have found it
        check(n.wait(lambda: "put to sleep" in n.sh("dmesg"), 300, 10), f"not put to sleep: {why()}")

    # While it runs: only the disk that refuses is named, and the other one goes on
    if not s.case("while it runs"):
        return
    names = disk_names(n)
    n.fault(1, **everything)
    n.ssh("dd if=/dev/zero of=/srv/data2/lost bs=64k count=100 conv=fsync", seconds=200)
    check(n.wait(lambda: said("readonly2").startswith(f"Nothing is saved any more on {names[1]}: "), 120, 2) and said("readonly") == "", f"while it runs: {why()}")
    n.sh("echo x > /srv/data/goes-on; sync -f /srv/data")
    # Nothing on it can be read except for md's own notes
    n.fault(1)
    at = AREA_END + int(n.sh("mdadm --examine /dev/sdb2 | sed -n 's/^ *Data Offset : *\\([0-9]*\\).*/\\1/p'"))
    restart({1: {"bad_read": [[at, 2_000_000]]}})
    check(n.wait(lambda: said("data2").startswith(f"{names[1]} is there, but it is damaged"), 120, 3) and said("data") == "" and not ro(0), f"nothing can be read: {why()}")
    check("Leave the other disk in the NAS" in said("data2") and json.loads(n.sh("/usr/lib/feather/disks list"))["modes"] == [], f"{why()}")


def set_up(n, b, mode, devs, word):
    """Disks are set up with this word, as the page does it, up to the end -> what it says"""
    said = json.dumps(b.do("disks", "plan", mode, *devs))
    code, j = b.ask("/api/do", [("a", "disks"), ("a", "create"), ("a", re.search(r'token\W+([0-9a-f]{8,})', said).group(1)), ("a", word), ("s", PW)], 400)
    if j.get("ok"):
        check(n.wait(lambda: '"run"' not in json.dumps(b.ask("/api/live")[1].get("job", "")), 400, 2), f"{b.ask('/api/live')}")
    return said + json.dumps(j) + json.dumps(b.ask("/api/live")[1].get("job", ""))


@test("Two separate disks, and one of them is gone: the folders on the other one stay open, nothing is written in its place, and a new disk can take it")
def separate_alone(s):
    """Before, nobody reached the folders on the second disk without the first one, and there was no way back to two"""
    n = s.fresh("alone")
    n.seed_flash(s.seed())
    pair, me, folder, names = [s.disk(f"{x}.img", serial=f"OLD{x}") for x in "ab"], f"robin%{PW}", ("/srv/data", "/srv/data2"), ("First", "Second")

    def start(disks):
        if n.starts:
            n.ssh("reboot")
            check(n.ended(300), "no restart")
        n.start(image=s.image, settings="flash", disks=disks)
        s.up(600)
        return owner(n)

    def opened(b, name):
        """What the page gets when somebody opens this folder"""
        q = urllib.request.Request(b.base + "/api/files", data=f"do=list&path={name}".encode(), headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
        try:
            with urllib.request.urlopen(q, timeout=120) as r:
                return r.read().decode()
        except urllib.error.HTTPError as e:
            return e.read().decode()

    mounts = lambda: {d: n.ssh(f"grep ' {d} ' /proc/self/mountinfo") for d in folder}
    b = start(pair)
    set_up(n, b, "separate", ["sda", "sdb"], "ERASE")
    hello = lambda i: n.sh(f"echo hello {i} > {folder[i]}/{names[i]}/hello; chown feather-files:feather-files {folder[i]}/{names[i]}/hello; sync")
    for i in (0, 1):
        b.do("share", "add", names[i], *["on=2"] * i, "robin=write")
        hello(i)
    b.do("setup", "finish")

    for gone in s.cases((0, 1), lambda i: f"disk {i + 1} is gone"):
        works, what = 1 - gone, f"disk {gone + 1} is gone"
        b = start([None if i == gone else d for i, d in enumerate(pair)])
        why = lambda: f"{what}: {alerts(n)} {n.sh(LIST)} {n.ssh('sv status ksmbd; cat /proc/mdstat; grep srv /proc/mounts; dmesg | tail -20')}"
        # The message: which one it is, which one works, and what to do. A single disk has the number of the first bay in the emulator, whichever it is in
        good = n.sh("/usr/lib/feather/disk-name known sda")
        bad = {"Disk 1": "Disk 2", "Disk 2": "Disk 1"}[short(good)]
        says = f"data{'2' * gone}: {bad} is missing or does not work. The folders on it cannot be opened. {good} works, and its folders can be used as always. 1. Shut the NAS down, push {bad} in firmly"
        check(n.wait(lambda: alerts(n).startswith(says), 60, 2) and alerts(n).endswith(f"Leave {short(good)} in the NAS and do not erase it."), why())
        scan = json.loads(n.sh(LIST))
        check((scan["data"], scan["mode"], scan["modes"]) == ("half", "separate", []), why())
        # Two times: also when the file server has been restarted
        for _ in range(2):
            check(n.wait(lambda: "NT_STATUS" not in n.smb("get hello back.txt", user=me, share=names[works]) and n.code == 0, 60, 2), why())
            check(open(os.path.join(n.work, "back.txt")).read() == f"hello {works}\n", why())
            out = n.smb("put back.txt lost", user=me, share=names[gone])
            check(n.code != 0 and "NT_STATUS" in out, f"{what}: its folder is open: {out}")
            n.sh("sv -w 45 restart ksmbd", seconds=100)
        check("hello" in opened(b, names[works]), f"{what}: {opened(b, names[works])}")
        check("is missing or does not work. The page Disks says what to do." in opened(b, names[gone]), f"{what}: {opened(b, names[gone])}")
        # Nobody can write where the other one was, also not root. It would be in memory, and gone with the next start
        for cmd in (f"mkdir {folder[gone]}/x", f"echo x > {folder[gone]}/x", "mkdir /srv/x"):
            n.ssh(cmd)
            check(n.code != 0 and "Read-only" in n.err, f"{what}, {cmd}: {n.code} {n.err}")
        if gone == 0:  # the programs for Downloads and Tailscale are kept on the first one
            out = n.ssh("/usr/lib/feather/part open torrents 2>&1")
            check(n.code != 0 and "missing or does not work" in out, f"{what}: a part: {n.code} {out}")
        code, j = b.ask("/api/do", [("a", x) for x in ("share", "add", "There", "on=2", "robin=write")])
        check(bool(j.get("ok")) == (works == 1), f"{what}: a folder on the second disk: {j}")
        b.do("share", "add", f"New {works}", "robin=write")
        check(exists(n, f"{folder[works]}/New {works}") and n.sh(f"ls -A {folder[gone]}") == "", why())
        b.do("share", "remove", "There") if works == 1 else None

        # A new one in its place: with the same word as everywhere, and the other one does not notice it
        old, pair[gone] = pair[gone], s.disk(f"new{gone}.img", serial=f"NEW{gone}")
        b = start(pair)
        before, dev, server = mounts(), "sdb" if gone else "sda", n.sh("pidof ksmbd.mountd")
        check(before[folder[gone]] == "" and before[folder[works]] != "", why())
        said = set_up(n, b, "repair", [dev], "erase it")
        check("Type ERASE" in said and mounts() == before and pair[gone].read(AREA_END, 2048).strip(b"\0") == b"", f"{what}: erased without the word: {said}")
        said = set_up(n, b, "repair", [dev], "ERASE")
        check('"state": "done"' in said and mounts()[folder[works]] == before[folder[works]] and mounts()[folder[gone]] != "", f"{said} {why()}")
        check(n.wait(lambda: alerts(n) == "", 60, 2) and json.loads(n.sh(LIST))["data"] == "ok", why())
        check(n.sh(f"cat {folder[works]}/{names[works]}/hello") == f"hello {works}" and n.sh("pidof ksmbd.mountd") == server, f"copies to the other disk were cut off: {why()}")
        b.do("share", "add", f"Fresh {gone}", *["on=2"] * gone, "robin=write")
        n.smb("put back.txt first", user=me, share=f"Fresh {gone}")
        check(n.code == 0 and exists(n, f"{folder[gone]}/Fresh {gone}/first"), why())

        # The folder that was on the old one is there again, empty, for the same people
        check(n.wait(lambda: "NT_STATUS" not in n.smb("put back.txt again; get again again.txt", user=me, share=names[gone]) and n.code == 0, 60, 2), why())
        check(sorted(n.sh(f"ls {folder[gone]}/{names[gone]}").splitlines()) == ["Recycle bin", "again"], why())

        # The old one comes back. It has files, so one word is not enough, and it is not touched
        content = old.digest(AREA_END)
        b = start([old if i == gone else d for i, d in enumerate(pair)])
        said = set_up(n, b, "repair", [dev], "ERASE")
        check("ERASE MY FILES" in said and '"state": "done"' not in said, f"{what}: the old disk: {said}")
        n.ssh(f"/usr/lib/feather/disks replace {dev}", seconds=100)
        check(n.code != 0 and "ERASE MY FILES" in n.err, f"{what}: the script has erased: {n.code} {n.err}")
        check(old.digest(AREA_END) == content, f"{what}: something has changed on the old disk")
        b = start(pair)
        check(alerts(n) == "" and all(mounts().values()) and exists(n, f"{folder[gone]}/Fresh {gone}/first"), f"{what}, after a restart: {why()}")
        hello(gone)  # the new disk does not have it, and the next case wants to read it


@test("Two separate disks, and a new one has the place of one of them: the old one is put in again, first beside the other one and then alone. Its files can be opened")
def separate_back(s):
    """Both pairs name the same other disk, so the settings of the old one were replaced, and alone it was called dead"""
    me, names, folder = f"robin%{PW}", ("First", "Second"), ("/srv/data", "/srv/data2")
    for old in s.cases((0, 1), lambda i: f"the old one was disk {i + 1}"):
        n = s.fresh("back")
        n.seed_flash(s.seed())

        def start(*disks):
            if n.starts:
                n.ssh("reboot")
                check(n.ended(300), "no restart")
            n.start(image=s.image, settings="flash", disks=list(disks))
            s.up(600)
            return owner(n)

        def opens(name):
            check(n.wait(lambda: "NT_STATUS" not in n.smb("get hello back.txt", user=me, share=name) and n.code == 0, 400, 3), f"{name}: {alerts(n)} {n.sh(LIST)} {n.sh('grep path /etc/ksmbd/ksmbd.conf')}")
            check(open(os.path.join(n.work, "back.txt")).read() == f"hello {name}\n", f"{name}: {alerts(n)}")
        pair, new = [s.disk(f"old{i}.img", serial=f"OLD{i}") for i in (1, 2)], s.disk("new1.img", serial="NEW1")
        b = start(*pair)
        set_up(n, b, "separate", ["sda", "sdb"], "ERASE")
        for i in (0, 1):
            b.do("share", "add", names[i], *["on=2"] * i, "robin=write")
            n.sh(f"echo hello {names[i]} > {folder[i]}/{names[i]}/hello; chown feather-files:feather-files {folder[i]}/{names[i]}/hello; sync")
        b.do("setup", "finish")
        b = start(*[new if i == old else d for i, d in enumerate(pair)])
        said = set_up(n, b, "repair", ["sdb" if old else "sda"], "ERASE")
        check('"state": "done"' in said and json.loads(n.sh(LIST))["data"] == "ok", said)
        b = start(*pair)
        check("has files from before" in alerts(n) and "is gone" not in alerts(n), f"beside the other one: {alerts(n)}")
        opens(names[1 - old])
        b = start(*[d if i == old else None for i, d in enumerate(pair)])
        d = json.loads(n.sh(LIST))
        check(d["data"] == "failed" and d["disks"][0].get("other") is True, f"alone, and the page cannot know that these are other files: {d} {alerts(n)}")
        b.do("disks", "adopt", d["disks"][0]["detail"])
        opens(names[old])
        if old == 1:  # it has the place of the first one now. That one comes later, and gets the other place
            b = start(*pair)
            d = json.loads(n.sh(LIST))
            b.do("disks", "adopt", next(x["detail"] for x in d["disks"] if x["state"] == "feather"))
            for name in names:
                opens(name)


@test("Big, and one of the disks is dead: with a new one it begins again, and the folders are there, empty, for the same people")
def big_dead(s):
    n = s.fresh("bigdead")
    n.seed_flash(s.seed())
    old, dead, new = (s.disk(f"{x}.img", serial=x) for x in ("OLD1", "OLD2", "NEW2"))

    def start(disks):
        if n.starts:
            n.ssh("reboot")
            check(n.ended(300), "no restart")
        n.start(image=s.image, settings="flash", disks=disks)
        s.up(600)
        return owner(n)
    b = start([old, dead])
    set_up(n, b, "big", ["sda", "sdb"], "ERASE")
    b.do("share", "add", "Photos", "robin=write")
    n.sh("echo x > /srv/data/Photos/old; sync")
    b.do("setup", "finish")
    b = start([old, new])
    why = lambda: f"{alerts(n)} {n.sh(LIST)}"
    check(n.wait(lambda: "They were set up as Big" in alerts(n) and "offers to begin again" in alerts(n), 60, 2), why())
    # What is left on the old one is worth nothing, but only the owner can say so
    said = set_up(n, b, "big", ["sda", "sdb"], "ERASE")
    check("type ERASE MY FILES" in said and json.loads(n.sh(LIST))["data"] == "failed", said)
    # Somebody stores the settings in the middle of it, while they still name the data area from before. For that, these disks must not count as disks of
    # another NAS afterwards: they would never get the settings again
    n.sh("cp /etc/feather/data.conf /tmp/was; (while cmp -s /etc/feather/data.conf /tmp/was; do /usr/lib/feather/settings save; sleep 1; done) > /dev/null 2>&1 < /dev/null &")
    said = set_up(n, b, "big", ["sda", "sdb"], "ERASE MY FILES")
    check('"state": "done"' in said and json.loads(n.sh(LIST))["data"] == "ok", f"{said} {why()}")
    with open(os.path.join(n.work, "hello"), "w") as f:
        f.write("hello\n")
    for turn in ("first", "after a restart"):
        # A change is stored, and for that all disks are looked at. Each time the messages are made anew, so nobody may be doing it while we read them
        b.do("share", "add", f"New {turn}", "robin=write")
        check(n.sh("flock /run/feather/settings.lock ls /run/feather/alerts", seconds=100) == "", f"{turn}: {why()}")
        check(n.wait(lambda: "NT_STATUS" not in n.smb(f"put hello {turn[:5]}", user=f"robin%{PW}", share="Photos") and n.code == 0, 60, 2), f"{turn}: {why()}")
        check(exists(n, "/srv/data/Photos/first") and not exists(n, "/srv/data/Photos/old"), f"{turn}: {n.sh('ls -la /srv/data/Photos')}")
        if turn == "first":
            b = start([old, new])


@test("Both disks are gone for a moment, and one is back 12 seconds after the other: still one mirror, also after a restart")
def vanished_apart(s):
    n = s.mirror()
    s.synced()
    host = lambda d: n.sh(f"readlink -f /sys/block/{d}/device | sed 's/.*\\/\\(host[0-9]*\\)\\/.*/\\1/'")
    a, b = host("sda"), host("sdb")
    check(a != b, f"{a} {b}")
    scan = "echo '- - -' > /sys/class/scsi_host/%s/scan"
    n.sh(f"echo 1 > /sys/block/sda/device/delete; echo 1 > /sys/block/sdb/device/delete; sleep 3; {scan % a}; sleep 12; {scan % b}", seconds=100)
    whole = lambda: s.status()["state"] == "ok" and s.status()["missing"] == 0 and n.ssh("ls -d /sys/block/md0/slaves/sd*/partition") != ""
    check(n.wait(whole, 240, 3) and belong(s.a, s.b) and "mirror:" not in alerts(n), f"{s.status()} {alerts(n)} {s.a.partner()} {s.b.partner()} {n.sh('cat /proc/mdstat; dmesg | tail -30')}")
    check("could not store everything on" in notes(n), f"{notes(n)}")
    s.synced()
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True
    check(whole() and belong(s.a, s.b) and "mirror:" not in alerts(n), f"after the restart: {s.status()} {alerts(n)}")
    n.sh("rm -f /etc/feather/notes/*; /usr/lib/feather/settings save")


@test("Files that change while they are written: both disks get the same")
def same_on_both(s):
    n = s.mirror()
    s.synced()
    check(n.sh("cat /sys/block/md0/queue/stable_writes") == "1", "the switch is off")
    # The same pages again and again, and all the time somebody wants them on the disk. Then the file goes
    n.sh("cd /srv/data/Files; for f in 1 2 3; do (i=0; while [ $i -lt 40 ]; do dd if=/dev/urandom of=busy$f bs=1000 count=1500 conv=notrunc 2> /dev/null; i=$((i + 1)); done; rm busy$f) & done; "
         "i=0; while [ $i -lt 100 ]; do sync; i=$((i + 1)); done; wait; sync", seconds=900)
    n.sh("echo check > /sys/block/md0/md/sync_action")
    # Not the watch service, which would even it out: the first number that the kernel gives
    check(n.wait(lambda: n.sh("cat /sys/block/md0/md/sync_action") != "check", 900, 1), "check")
    places = int(n.sh("cat /sys/block/md0/md/mismatch_cnt"))
    note("Differences between the disks after pages were changed while they were written", places)
    check(places == 0, f"{places} sectors differ")


@test("What does the watch service read out of the kernel's log? Each kind of line")
def watch_logic(s):
    n = s.mirror()
    script = r"""
seen=/tmp/wl; rm -rf /tmp/wl; mkdir $seen
sed -n '/^value()/p; /^more()/,/^}/p; /^lost()/,/^}/p; /^unwritten()/,/^}/p; /^unread()/,/^}/p' /usr/lib/feather/watch | sed 's|/run/feather/watch/|/tmp/wl/|; s/^value()/real_value()/; s/^unwritten()/real_unwritten()/' > /tmp/wl.sh
. /tmp/wl.sh
value() { case $1 in */warning_count | */ioerr_cnt) cat $seen/count ;; *) real_value "$1" ;; esac; }
dmesg() { cat $seen/log; }
S=$(cat /sys/block/sdb/sdb2/start)
line() { echo "[ $1] $2 error, dev sdb, sector $3 op $4 flags 0x800 phys_seg 1 prio class 2"; }
is() { # name wanted command...
	name=$1 want=$2; shift 2
	if "$@"; then got=yes; else got=no; fi
	[ $got = $want ] || echo "WRONG: $name: $got"
}
W='0x1:(WRITE)' R='0x0:(READ)'
# Spots of the last disk: is there a new one?
spots() { printf "$1" > $seen/new; printf "$2" > $seen/old; more $seen/new $seen/old; }
is "no spots" no spots '' ''
is "the first one" yes spots '900000 8\n' ''
is "the same as before" no spots '5000 8\n900000 8\n' '5000 8\n900000 8\n'
is "one more" yes spots '5000 8\n900000 8\n' '5000 8\n'
is "one has grown" yes spots '5000 16\n' '5000 8\n'
is "one is gone, writing worked again" no spots '900000 8\n' '5000 8\n900000 8\n'
is "one is smaller now" no spots '5000 4\n' '5000 8\n'
# While a new disk is filled: did something not get onto the disk?
line 9.1 I/O $((S + 40000)) $W > $seen/log; echo "900000 8" > $seen/new; : > $seen/old
is "a write failed once and worked when repeated, now another place cannot be read" no lost sdb2 $seen/new $seen/old
line 9.1 I/O $((S + 900000)) $W > $seen/log; printf '5000 8
900000 8
' > $seen/new; echo "5000 8" > $seen/old
is "a place is known, now writing fails at a higher one" yes lost sdb2 $seen/new $seen/old
line 9.1 I/O $((S + 5000)) $W > $seen/log
is "writing failed at the place that is known, the new one cannot be read" no lost sdb2 $seen/new $seen/old
line 9.1 I/O $((S + 900000 - 1024)) $W > $seen/log
is "the line for exactly this spot is missing, only the large request before it is there" yes lost sdb2 $seen/new $seen/old
line 9.1 I/O $((S + 900000 - 4000)) $W > $seen/log
is "writing failed somewhere else" no lost sdb2 $seen/new $seen/old
for kind in I/O "critical target" "critical medium"; do
	line 9.1 "$kind" $((S + 900004)) $W > $seen/log; echo "900000 8" > $seen/new; : > $seen/old
	is "$kind error" yes lost sdb2 $seen/new $seen/old
done
line 9.1 I/O $((S + 900000)) $R > $seen/log
is "only reading failed" no lost sdb2 $seen/new $seen/old
# The warnings of ext4
bad='EXT4-fs warning (device md0): ext4_end_bio:368: I/O error 10 writing to inode 12 starting block 5'
unwritten() { real_unwritten "$1" "$(cat $seen/count)"; }
echo 0 > $seen/count; : > $seen/log; is "nothing" no unwritten md0
echo 1 > $seen/count; echo "[ 50.1] $bad" > $seen/log; is "the first lost write" yes unwritten md0
echo 2 > $seen/count; echo "[ 60.1] EXT4-fs warning (device md0): ext4_dx_find_entry: error" >> $seen/log; is "another warning, the old line is still there" no unwritten md0
echo 3 > $seen/count; echo "[ 70.1] $bad" >> $seen/log; is "a second lost write" yes unwritten md0
rm $seen/md0.line; echo 1 > $seen/count; echo "[ 80.1] EXT4-fs (md0): mounted filesystem 1234 r/w" >> $seen/log; is "all of that was before the last mount" no unwritten md0
echo 2 > $seen/count; echo "[ 90.1] $bad" >> $seen/log; is "a lost write after it" yes unwritten md0
echo 3 > $seen/count; echo "[ 95.1] Aborting journal on device md0-8." >> $seen/log; is "the journal has given up" yes unwritten md0
echo 4 > $seen/count; echo "[ 96.1] Aborting journal on device md1-8." >> $seen/log; is "the journal of the other area" no unwritten md0
echo 4 > $seen/count; echo "[ 97.1] $bad" >> $seen/log; is "the line came a moment after the number" yes unwritten md0
is "the same line" no unwritten md0
echo "[ 98.1] $bad" >> $seen/log; is "no number has changed for a while, so the log is not read" no unwritten md0
echo 5 > $seen/count; echo "[ 99.1] JBD2: I/O error when updating journal superblock for md0-8." >> $seen/log; is "the journal cannot be written" yes unwritten md0
# Places that the last disk cannot read
try() { echo $((k = k + 1)) > $seen/count; rm -f $seen/md0.sdb2.unread; unread md0 "$1" sdb2; }
k=0; echo 100 > $seen/md0.since
line 120.5 I/O $((S + 77)) $R > $seen/log; is "the last disk cannot read a place" yes try 1
is "two disks: the other one has it" no try 2
echo 100 > $seen/md0.since
line 99.5 I/O $((S + 77)) $R > $seen/log; is "that was before the other disk was gone" no try 1
line 120.5 I/O $((S - 100)) $R > $seen/log; is "outside of the data" no try 1
line 120.5 I/O $((S + 77)) $W > $seen/log; is "writing" no try 1
# A disk has stopped working only if md has thrown it out. While a new bad spot is not noted on a slow disk yet, its state says "faulty"
# as well, but next to "in_sync" or "spare"
mkdir -p /tmp/wl/md/dev-sda2 /tmp/wl/md/dev-sdb2 /tmp/wl/lib; echo in_sync > /tmp/wl/md/dev-sda2/state
printf '#!/bin/sh\necho "$1$2"\n' > /tmp/wl/lib/disk-name; printf '#!/bin/sh\n' > /tmp/wl/lib/settings; chmod 755 /tmp/wl/lib/*
{ sed -n '/^thrown_out()/,/^}/p' /usr/lib/feather/watch
	sed -n '/^gave_up()/,/^}/p; /^note_failed()/,/^}/p; /^thrown()/,/^}/p; /^stamp()/,/^}/p; /^alert()/p' /usr/lib/feather/disks; } |
	sed 's|/sys/block/md0/md|/tmp/wl/md|; s|/usr/lib/feather/disks faulty|echo asked >> /tmp/wl/asked|' > /tmp/wl/out.sh
for state in "no faulty,in_sync,blocked,write_error" "no faulty,blocked,spare,write_error" "yes faulty,blocked,write_error" "yes faulty"; do
	echo "${state#* }" > /tmp/wl/md/dev-sdb2/state; rm -f /tmp/wl/asked /tmp/wl/failed
	(
		. /tmp/wl/out.sh
		was_out='' lib=/tmp/wl/lib alerts=/tmp/wl/lib failed=/tmp/wl/failed
		mdadm() { :; }
		say_failed() { :; }
		thrown_out; thrown_out; thrown_out; wait
		note_failed > /dev/null
	)
	. /tmp/wl/out.sh
	is "watch, a disk with the state ${state#* } is out" ${state%% *} [ -e /tmp/wl/asked ]
	is "disks, a disk with the state ${state#* } has stopped working" ${state%% *} [ -e /tmp/wl/failed ]
	is "the list for the page, a disk with the state ${state#* } is out" ${state%% *} thrown sdb
done
# All looks one after the other, as the loop does it, in a shell of its own. The file server stops answering for a while: what the page
# says then must not be mixed up with what the other looks keep in mind
mkdir -p /tmp/wl/run/alerts; : > $seen/log
sed 's|/run/feather|/tmp/wl/run|g; /^exec >/d; s|/usr/lib/feather/sharing;|[ ! -e /tmp/wl/hangs ];|; s/^while :; do$/look() {/; s/^done$/}/; /^\tsleep /d; /^guard &$/d
	s|/usr/lib/feather/settings |settings |; s|/etc/feather/disks-refused|/tmp/wl/refused|; s|"/sys/fs/ext4/$1/trigger_fs_error"|/tmp/wl/trigger|
	s/sleep 30/sleep 1/; s/-gt 180/-gt 3/' /usr/lib/feather/watch > /tmp/wl-all.sh
cat >> /tmp/wl-all.sh <<-'END'
	sv() { echo "sv $*" >> /tmp/wl/sv; }
	dmesg() { cat /tmp/wl/log; }
	uptime=$(cut -d. -f1 /proc/uptime)
	look; look; look; look
	said() { (cd $run && grep -r . notes alerts 2> /dev/null); }
	[ -z "$(said)" ] || echo "WRONG: a quiet NAS says: $(said)"
	: > /tmp/wl/hangs
	look; [ ! -e /tmp/wl/sv ] || echo "WRONG: started again at the first look"
	look; grep -q ksmbd /tmp/wl/sv || echo "WRONG: not started again"
	grep -q "does not answer and is started again" $alerts/sharing || echo "WRONG: no alert"
	look; look; look
	[ "$(grep -c ksmbd /tmp/wl/sv)" -eq 1 ] || echo "WRONG: again, before it had time to start"
	rm /tmp/wl/hangs; echo "[ 1.0] another line" >> /tmp/wl/log
	look; look; look; look
	grep -qx "File sharing had stopped answering on .* at [0-9:]*\. It was started again\." $run/notes/sharing || echo "WRONG: the note is: $(cat $run/notes/sharing)"
	[ "$(said | wc -l)" -eq 1 ] || echo "WRONG: also there: $(said)"
	# The disk refuses something, and then it does not answer for a long time: neither whoever stops the file system nor whoever
	# stores the settings. A pipe that nobody reads behaves the same. The loop must go on, say it, and not take it back
	rm $run/notes/sharing; mkfifo /tmp/wl/trigger /tmp/wl/store
	refuses() { [ -e /tmp/wl/refuses ]; }
	settings() { echo "$*" >> /tmp/wl/stored; echo x > /tmp/wl/store; }
	: > /tmp/wl/refuses
	look; grep -q "^Nothing is saved any more" $alerts/readonly || echo "WRONG: nobody says that nothing is saved"
	rm /tmp/wl/refuses
	look; look; grep -q "^Nothing is saved any more" $alerts/readonly || echo "WRONG: taken back, although the file system still waits for the disk"
	sleep 1; [ "$(cat /tmp/wl/stored)" = save ] || echo "WRONG: stored: $(cat /tmp/wl/stored)"
	[ "$(ls $seen | grep '^busy-' | xargs)" = "busy-mark busy-md0" ] || echo "WRONG: each of the two waits once, not: $(ls $seen)"
	grep -qx "[0-9]*" /tmp/wl/refused || echo "WRONG: no time for the message after the restart"
	cat /tmp/wl/trigger > /dev/null; cat /tmp/wl/store > /dev/null; sleep 1
	[ -z "$(ls $seen | grep '^busy-')" ] || echo "WRONG: the disk answers, and it still counts as busy"
	rm $seen/md0.refused; look; [ -z "$(said)" ] || echo "WRONG: mounted again, and still: $(said)"
	# Opened for reading only: one sentence, no new mark, nothing is stopped again
	rm -f /tmp/wl/refused $run/disks-refused; : > $run/only-read-md0; look; look
	grep -q "^The disk with your files does not accept anything new" $alerts/readonly || echo "WRONG: nobody says that it can only be read"
	[ ! -e /tmp/wl/refused ] && [ -z "$(ls $seen | grep '^busy-')" ] || echo "WRONG: a new mark, or stopped again: $(ls /tmp/wl $seen)"
	for i in refused:"The disk with your files does not accept anything new" unread:"Some places on the disk with your files cannot be read" damaged:"The disk with your files is damaged"; do
		echo ${i%%:*} > $run/only-read-md0; look; grep -q "^${i#*:}" $alerts/readonly || echo "WRONG: $i: $(said)"
	done
	rm $run/only-read-md0; look; [ -z "$(said)" ] || echo "WRONG: opened normally, and still: $(said)"
	# A look that hangs all the same
	up > $seen/looked; guard & sleep 7
	grep -q "^The NAS cannot check itself" $alerts/watch || echo "WRONG: nobody says that a look hangs"
	kill $!; look; [ -z "$(said)" ] || echo "WRONG: it goes on, and still: $(said)"
	# The file with the time may be empty at the moment when somebody reads it. That must not end whoever reads it
	: > $seen/looked; guard & sleep 3
	kill -0 $! || echo "WRONG: an empty file has ended the guard"
	[ -z "$(said)" ] || echo "WRONG: an empty file counts as hanging: $(said)"
	echo 1 > $seen/looked; sleep 3; [ -e $alerts/watch ] || echo "WRONG: the guard sleeps"
	kill $!; rm -f $alerts/watch
	sed -n '/^up()/p; /^since()/p' /usr/lib/feather/bays > /tmp/wl/since; . /tmp/wl/since; : > /tmp/wl/empty
	[ "$(since /tmp/wl/empty) $(since /tmp/wl/none)" = "0 0" ] || echo "WRONG: a disk that has just answered counts as silent: $(since /tmp/wl/empty)"
	echo looked
END
sh -u /tmp/wl-all.sh 2>&1 | grep -v '^watch: ' > /tmp/wl/out
[ "$(cat /tmp/wl/out)" = looked ] || cat /tmp/wl/out
rm -rf /tmp/wl /tmp/wl.sh /tmp/wl-all.sh; echo end
"""
    n.sh("cat > /tmp/test-wl", data=script.encode())
    out = n.sh("sh /tmp/test-wl 2>&1; rm /tmp/test-wl")
    check(out == "end", out)


@test("Kernel crash: restart after 10 s")
def crash(s):
    n = s.mirror()
    n.sh("sync; (sleep 2; echo c > /proc/sysrq-trigger) > /dev/null 2>&1 &")
    check(n.ended(90) == "reset", "no restart after a kernel crash")
    check("Rebooting in 10 seconds" in n.console(), "it was something else: " + n.console()[-300:])
    s.again([s.a, s.b])
    n.is_mirror = True


@test("After a restart that nobody asked for, the page says why")
def crash_report(s):
    n = s.fresh("report")
    ours = s.disk("ours.img")
    ours.make_area(s.image, "a", settings_block(pack(s, "ours", etc__feather__timezone="CET-1CEST,M3.5.0,M10.5.0/3\n"), 5, mark()), confirmed=True)
    n.start(disks=[ours, None], stay=True)
    s.up()
    n.sh("/usr/lib/feather/disks setup single sda", seconds=300)
    notes = lambda: n.sh("cat /run/feather/last-end /run/feather/notes/* 2> /dev/null || true")

    # Only here the restart happens inside the same QEMU. So nobody closes a connection that was open in that moment
    def ask(what):
        try:
            return n.ssh(what, seconds=20)
        except subprocess.TimeoutExpired:
            return ""
    boot = lambda: ask("cat /proc/sys/kernel/random/boot_id")
    when = lambda: time.strftime("%-d %B at %H:", time.gmtime(time.time() + 3600))

    def again(what, seconds=300):
        """What happens, and then the next start in the same QEMU"""
        old = boot()
        check(old, "SSH does not work, so a new start could not be told from the old one")
        ask(what)
        time.sleep(5)
        def new_start():
            try:
                return n.reachable(5) and boot() not in ("", old)
            except subprocess.TimeoutExpired:  # it was reset in the middle of this question, so nobody will answer it
                return False
        check(n.wait(new_start, seconds, 3), f"no new start: {n.console()[-600:]}")
        check(n.wait(lambda: n.ssh("mountpoint -q /srv/data && echo yes") == "yes", 60, 2), "data area")
        return notes()
    check(notes() == "", f"first start: {notes()}")
    got = again("reboot")
    check(got == "clean", f"a normal restart: {got}")
    hours = {when(), time.strftime("%-d %B at %H:", time.gmtime(time.time() + 3600 + 900))}
    got = again("sync; (sleep 1; echo c > /proc/sysrq-trigger) > /dev/null 2>&1 &")
    hours.add(when())
    check(re.match(r"crash\nThe NAS restarted by itself on (\d+ \w+ at \d\d:)\d\d, because the system had crashed\.$", got) and any(h in got for h in hours), f"a crash: {got}")
    log = n.sh("cat /run/feather/last-crash; stat -c %a /run/feather/last-crash")
    check("sysrq: Trigger a crash" in log and log.endswith("600"), f"the last messages: {log[-800:]}")
    note("After a crash", got.split("\n")[1])
    got = again("kill -STOP $(pidof feather-board)")
    check(got.startswith("hang\nThe NAS restarted by itself on ") and got.endswith("because the system had stopped working."), f"the watchdog: {got}")
    note("After a reset by the watchdog", got.split("\n")[1])
    got = again("reboot")
    check(got == "clean", f"the note must be gone after a normal restart: {got}")
    # The plug is pulled in the middle of writing
    n.sh("(while :; do dd if=/dev/zero of=/srv/data/x bs=64k count=20 conv=fsync; done) > /dev/null 2>&1 &")
    n.rest(10)
    n.kill()
    n.start(disks=[ours, None], stay=True)
    s.up()
    got = notes()
    check(got.startswith("power\nThe NAS had lost its power or was switched off hard. It started again on "), f"power cut: {got}")
    note("After a power cut", got.split("\n")[1])
    check(n.sh("ls /run/feather/alerts") == "" and n.wait(lambda: n.pic.last("status") == "status-green", 60), "this is no reason for a red light")


@test("Programs that die are started again")
def supervise(s):
    n = s.mirror()
    n.one_connection = False  # is there somebody again who lets people in?
    for p, port in (("dropbear", 22), ("ksmbd.mountd", 445), ("wsdd2", 0), ("mdnsd", 0), ("udhcpc", 0), ("featherd", 80)):
        if p == "featherd" and not n.sh("pidof featherd || true"):
            continue
        n.ssh(f"for p in /proc/[0-9]*; do case \"$(tr '\\0' ' ' < $p/cmdline 2>/dev/null)\" in *{p}*) [ $$ = ${{p#/proc/}} ] || kill -9 ${{p#/proc/}} ;; esac; done" if p != "dropbear" else "kill -9 $(cat /etc/sv/ssh/supervise/pid)")
        check(p == "dropbear" or n.code != 255, f"{p} was not stopped: {n.err}")  # with dropbear, the connection may go as well
        check(n.wait(lambda: n.ssh(f"ps | grep -v grep | grep -c {p}") not in ("", "0"), 40, 2), f"{p} did not come back")
    check(n.wait(lambda: n.smb("ls") and n.code == 0, 60, 3), "file sharing did not recover")


def at_noon(n):
    """The NAS has its work for the night: at 04:10 it looks for updates, and may store how that went. That wakes the disks once, and it is meant
    to. A test of a quiet NAS, or one that counts what is stored, shall not fall into it, whatever time it is here. Until the next start"""
    n.sh("date -s \"$(date +%Y-%m-%d) 12:00:00\"")


@test("Disks fall asleep and nothing wakes them")
def sleep(s):
    n = s.mirror()
    n.one_connection = False  # nobody is signed in while the NAS is idle
    n.sh("dmesg -c > /dev/null")
    at_noon(n)
    s.synced()
    src = os.path.join(n.work, "src.bin")
    rnd_file(src, 24 << 20, 1)
    # Fill the cache first, so that programs could have been pushed out of memory
    n.sh("for i in 1 2 3; do cat /srv/data/Files/*.bin > /dev/null; done; sed -i 's/^spindown.*/spindown_minutes=1/' /etc/feather/board.conf; sv restart board", seconds=300)
    check(n.wait(lambda: n.ssh("dmesg | grep -c 'put to sleep'") == "2", 240, 10), "not put to sleep: " + n.ssh("dmesg | tail -5"))
    check(n.wait(lambda: json.loads(n.ssh("cat /run/feather/board.json") or "{}").get("disks") == {"sda": "asleep", "sdb": "asleep"}, 20), "board.json")
    stat = "cat /sys/block/sd[ab]/stat | awk '{print $1, $5}'"
    before = n.sh(stat)
    n.rest(300)
    after = n.sh(stat)
    check(before == after, f"disk access while idle: {before} -> {after}")
    check(n.near.who_has("10.0.2.15", "10.0.2.77"), "no answer while the disks sleep")
    note("Idle for 5 minutes", "no read and no write on either disk")
    n.smb("ls")
    check(n.code == 0, "no access after waking up")


@test("The work at 04:10 does not wake the disks if there is nothing new")
def nightly(s):
    n = s.mirror()
    s.synced()
    at_noon(n)
    # Nobody can be asked for updates here. That is stored once, and the next time nothing has turned
    n.sh("/usr/lib/feather/update check")
    kept = lambda: n.sh("cat /etc/feather/update-state; stat -c %Y /etc/feather/update-state")
    before = kept()
    check(before.split()[1] != "0", f"the look for updates should have failed: {before}")
    n.sh("sed -i 's/^spindown.*/spindown_minutes=1/' /etc/feather/board.conf; /usr/lib/feather/settings save; sv restart board")
    asleep = lambda: n.sh("cat /run/feather/board.json").count('"asleep"') == 2
    check(n.wait(asleep, 300, 5), "not asleep: " + n.sh("cat /run/feather/board.json"))
    # It turns, and more than a day has gone: that is stored. But not while one of two disks is away. That one may have a change by the owner, and
    # the settings that were stored last would win
    turned = "echo '1 0' > /etc/feather/update-state; touch -d @1000000000 /etc/feather/update-state; rm -f /run/feather/update-state; "
    degraded, look = "/sys/block/md0/md/degraded", "/usr/lib/feather/update check > /dev/null 2>&1; cat /etc/feather/update-state"
    alone = n.sh(f"{turned} echo 1 > /tmp/degraded; mount --bind /tmp/degraded {degraded}; {look}; umount {degraded}; rm /tmp/degraded")
    check(alone == "1 0", f"a disk is away, and the daily look has stored something: {alone}")
    both = n.sh(turned + look)
    check(both.split()[:1] == ["1"] and both.split()[1] != "0", f"both disks are there, and that it turned is not stored: {both}")
    before = kept()
    # Two days later: "update" stores nothing twice within 20 hours, and that must not be the reason. For the NAS its clock jumps here. It
    # stores that once, within half a minute, and once more after ten minutes. So first wait for the one, and be done before the other
    jumped = lambda: n.sh("cat /etc/feather/clock-steady").split()[0]
    first = jumped()
    n.sh("date -s \"@$(($(date +%s) / 86400 * 86400 + 2 * 86400 + 12 * 3600))\"")
    began = time.time()
    check(n.wait(lambda: jumped() != first, 60, 2), "the NAS does not store that its clock has jumped")
    n.rest(10)
    n.sh("sync")
    check(n.wait(asleep, 300, 5), "not asleep after the jump: " + n.sh("cat /run/feather/board.json"))
    # From noon to that night is less than a day, so it is no jump
    n.sh("date -s \"@$(($(date +%s) / 86400 * 86400 + 4 * 3600 + 8 * 60 + 30))\"")
    time.sleep(5)
    was, since = n.disk_access(), int(n.sh("date +%s"))
    check(len(was) == 2 and all(r > 0 for r, w in was), f"counting does not work: {was}")
    looked = lambda: json.loads(n.sh("cat /run/feather/update.json"))["checked"] >= since
    check(n.wait(looked, 240, 5), f"nobody has looked for updates at 04:10: {n.sh('date; cat /run/feather/update.json')}")
    n.rest(30)  # the jobs after it, and what is still on its way
    now, took = n.disk_access(), time.time() - began
    check(took < 570, f"{took:.0f} s since the clock has jumped: what is stored after ten minutes may be in it, so this proves nothing")
    check(was == now and kept() == before, f"(reads, writes) {was} -> {now}, {before} -> {kept()}; {n.sh('dmesg | tail -20')}")
    check(asleep(), "awake: " + n.sh("cat /run/feather/board.json"))
    note("The work at 04:10", "has looked for updates, no read and no write on either disk")
    n.is_mirror = False


@test("SMART values")
def smart(s):
    n = s.mirror()
    n.sh("/usr/lib/feather/feather-tool smart")
    j = json.loads(n.sh("cat /run/feather/smart.json"))
    check(len(j["disks"]) == 2, f"{j}")
    d = j["disks"][0]
    check(d["model_name"] == "EMULATED-DISK" and d["smart_status"]["passed"] is True and d["user_capacity"]["bytes"] == 3 << 30, f"{d}")
    ids = {a["id"]: a for a in d["ata_smart_attributes"]["table"]}
    check({5, 9, 12, 190} <= set(ids), f"attributes: {sorted(ids)}")
    check(d["temperature"]["current"] == 31 and ids[190]["thresh"] == 50, f"QEMU reports 31 degrees: {d.get('temperature')} {ids.get(190)}")


# --- Network ---

@test("No DHCP server: 169.254.100.100, and back when one appears")
def no_dhcp(s):
    n = s.fresh("nodhcp")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", dhcp=False, extra="ignore_loglevel")
    near = n.near
    check(n.wait(lambda: near.conn and near.discovers, 200), "no DHCP request seen")
    # Packets that claim to be shorter than their own headers
    started = n.console().count("udhcpc: started")
    for i in range(60):
        body = struct.pack(">HHHH", 67, 68, (i % 28) - 20 & 0xffff, 0) + bytes(236) + b"\x63\x82\x53\x63" + bytes(60)
        h = struct.pack(">BBHHHBBH", 0x45, 0, i % 28, 1, 0, 64, 17, 0) + emu.ip4("10.0.2.9") + b"\xff" * 4
        near.out(b"\xff" * 6, 0x0800, h[:10] + struct.pack(">H", emu.checksum(h)) + h[12:] + body)
        time.sleep(0.02)
    time.sleep(2)
    check(started == 1 and n.console().count("udhcpc: started") == 1, "a bad packet ended the DHCP client: " + n.console()[-400:])
    t = time.time()
    check(n.wait(lambda: near.who_has("169.254.100.100", "169.254.7.7", 1), 90), "no fallback address")
    note("From the first DHCP request to the fallback address", f"{time.time() - t:.0f} s, emulator")
    got = near.scan("169.254.100.100", "169.254.7.7", [22, 80, 443, 445, 3702])
    check(22 in got, f"open at the fallback address: {got}")
    q = struct.pack(">HHHHHH", 7, 0, 1, 0, 0, 0) + b"\x0afeathernas\x05local\0\0\x01\0\x01"
    check(near.ask_udp("169.254.7.7", 5353, "224.0.0.251", 5353, q, bytes([169, 254, 100, 100])), "no mDNS answer at the fallback address")
    near.lease = ("192.168.77.20", "192.168.77.1")
    check(n.wait(lambda: near.who_has("192.168.77.20", "192.168.77.1", 1), 90), "the DHCP address was not taken")
    check(not near.who_has("169.254.100.100", "169.254.7.7"), "the old address is still in use")
    check(22 in near.scan("192.168.77.20", "192.168.77.1", [22]), "SSH does not answer at the DHCP address")


# With its length in front: "feathernas-2" is another name. Without ".local", which may only be a hint to another place in the packet
OUR_NAME = b"\x0afeathernas"


def knows_its_name(near, mine):
    """Does the NAS still answer to feathernas.local? With two addresses it took itself for another NAS and changed its name all the time"""
    q = struct.pack(">HHHHHH", 7, 0, 1, 0, 0, 0) + b"\x0afeathernas\x05local\0\0\x01\0\x01"
    return all(near.ask_udp(mine[1], 5353, "224.0.0.251", 5353, q, (OUR_NAME, emu.ip4(mine[0]))) for _ in range(3))


@test("The cable flickers while the router is off: the NAS keeps its address, and gives it up when somebody else has it")
def flicker(s):
    n = s.fresh("flicker")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", dhcp=False)
    near = n.near
    mine, straight = ("192.168.77.20", "192.168.77.1"), ("169.254.100.100", "169.254.7.7")
    near.lease = mine
    check(n.wait(lambda: near.conn and near.discovers, 200), "no DHCP request seen")
    check(n.wait(lambda: near.who_has(*mine, 1), 240), "the DHCP address was not taken")

    def pull_and_plug():
        n.link("nic", False)
        time.sleep(3)
        n.link("nic", True)
        time.sleep(2)
    near.lease = None
    asked = near.discovers
    pull_and_plug()
    t, gone = time.time(), 0
    while time.time() - t < 60:
        gone += not near.who_has(*mine)
    check(near.discovers > asked, "the NAS has not noticed the cable: this test proves nothing")
    check(gone == 0, f"the address was gone {gone} times within a minute, copies break off")
    check(22 in near.scan(*mine, [22]), "SSH does not answer any more")
    check(n.wait(lambda: near.who_has(*straight, 1), 60), "nobody can reach it straight from a PC")
    note("Cable out for 3 s, router off", "the address stays, and 169.254.100.100 answers as well")
    time.sleep(10)
    check(knows_its_name(near, mine), "with two addresses the NAS is not found by name any more")
    # The router is back
    near.lease = mine
    check(n.wait(lambda: not near.who_has(*straight, 1), 120), "the second address stays")
    check(near.who_has(*mine), "the address is gone although the router is back")
    # In another network, where somebody else has this address
    near.lease = None
    near.mine.add(mine[0])
    near.arp.pop(mine[0], None)
    pull_and_plug()
    check(n.wait(lambda: near.who_has(*straight, 1), 90), "no address for a PC")
    near.mine.discard(mine[0])
    check(not near.who_has(*mine), "two computers with the same address")


@test("Fixed address: tried, goes back by itself, kept when confirmed")
def fixed(s):
    n = s.fresh("fixed")
    n.one_connection = False  # the address goes away and comes back
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash")
    s.up()
    near = n.near
    check(near.who_has("10.0.2.15", "10.0.2.77"), "no ARP answer")
    # In the background: the change takes away the address that this SSH connection uses
    apply = "(sleep 1; /usr/lib/feather/network apply) > /dev/null 2>&1 < /dev/null &"
    wrong = "printf 'mode = fixed\\naddress = 192.168.50.5/24\\ngateway = -\\ndns = -\\n' > /etc/feather/network; " + apply
    n.sh(wrong)
    check(n.wait(lambda: near.who_has("192.168.50.5", "192.168.50.9", 1), 30), "the fixed address is not used")
    check(near.who_has("169.254.100.100", "169.254.7.7"), "169.254.100.100 is missing")
    check(n.wait(lambda: near.who_has("10.0.2.15", "10.0.2.77", 1), 180), "did not go back")
    check(n.reachable(60) and "auto" in n.sh("cat /etc/feather/network"), "old settings are not back")
    n.sh("printf 'mode = fixed\\naddress = 10.0.2.15/24\\ngateway = 10.0.2.2\\ndns = 10.0.2.77\\n' > /etc/feather/network; " + apply)
    check(n.wait(lambda: "fixed address 10.0.2.15" in n.ssh("dmesg"), 40), "the right address was not set")
    check(n.reachable(60), "not reachable under the right fixed address")
    n.sh("/usr/lib/feather/network confirm")
    # DNS and NTP through the firewall: the clock jumps to the time of the server, three days ahead
    near.clock = 86400 * 3
    ahead = lambda: int(n.sh("date +%s")) - time.time()
    check(n.wait(lambda: abs(ahead() - near.clock) < 60, 200, 5), f"the clock was not set over the network: {ahead():.0f} s ahead")
    near.clock = 0
    n.reboot()
    n.start(image=s.image, settings="flash")
    s.up()
    check("mode = fixed" in n.sh("cat /etc/feather/network"), "the fixed address was not kept")
    check(n.near.who_has("169.254.100.100", "169.254.7.7"), "169.254.100.100 is missing after the restart")
    check(knows_its_name(n.near, ("10.0.2.15", "10.0.2.77")), f"with a fixed address the NAS is not found by its name: {n.sh('dmesg | grep conflicting | tail -3')}")


# --- From one network to another. All seconds are those of the emulator ---

def ask_name(near, pc, knows=None):
    """A PC at the address pc asks everybody for feathernas.local, and may say which address it knows already"""
    m = struct.pack(">HHHHHH", 7, 0, 1, bool(knows), 0, 0) + OUR_NAME + b"\x05local\0\0\x01\0\x01"
    if knows:
        m += OUR_NAME + b"\x05local\0\0\x01\0\x01" + struct.pack(">IH", 120, 4) + emu.ip4(knows)
    near.send_ip(bytes([1, 0, 0x5e, 0, 0, 251]), pc, "224.0.0.251", 17, struct.pack(">HHHH", 5353, 5353, 8 + len(m), 0) + m)


def name_answers(near, start=0):
    """What the NAS has answered under its name since then. Its own questions do not count"""
    return [u[4] for u in near.udp[start:] if u[1] == 5353 and u[4][2] & 0x80 and OUR_NAME in u[4]]


def not_found(near, me, pc):
    """What does not work for a PC with the address pc that looks for the NAS at the address me? By its name in three ways, page, file server, SSH"""
    q = lambda name: struct.pack(">HHHHHH", 7, 0, 1, 0, 0, 0) + b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0\0\x01\0\x01"
    probe = (b'<?xml version="1.0"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
             b'xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:wsdp="http://schemas.xmlsoap.org/ws/2006/02/devprof"><soap:Header>'
             b'<wsa:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To><wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</wsa:Action>'
             b'<wsa:MessageID>urn:uuid:0a6dc791-2be6-4991-9af1-454778a1917a</wsa:MessageID></soap:Header><soap:Body><wsd:Probe><wsd:Types>wsdp:Device</wsd:Types>'
             b'</wsd:Probe></soap:Body></soap:Envelope>')
    wrong = [] if near.ask_udp(pc, 5353, "224.0.0.251", 5353, q("feathernas.local"), (OUR_NAME, emu.ip4(me)), wait=2) else ["mDNS"]
    wrong += [] if near.ask_udp(pc, 50123, "224.0.0.252", 5355, q("feathernas"), emu.ip4(me), wait=2) else ["LLMNR"]
    a = near.ask_udp(pc, 50124, "239.255.255.250", 3702, probe, b"ProbeMatches", wait=2)
    wrong += [] if a and a[0] == me else ["WS-Discovery"]
    got = near.scan(me, pc, [22, 80, 445])
    return wrong + [f"port {p}" for p in (22, 80, 445) if p not in got]


def replug(n, routers, qemu=False, out=3):
    """Takes the cable out and puts it in where these routers are. qemu: also the one that QEMU has, 10.0.2.2"""
    n.link("nic", False)
    time.sleep(out)
    n.link("user", qemu)
    n.near.routers = routers
    n.near.mine.clear()
    n.near.mine.update(r.server for r in routers)  # a renewal goes to its address, so it has to answer ARP
    n.near.arp.clear()
    n.link("nic", True)
    return time.time()


def arrives(n, me, pc, since, seconds=60):
    """-> seconds until the NAS has this address, and until everything is found there"""
    check(n.wait(lambda: n.near.who_has(me, pc, 1), seconds, 0), f"the NAS does not take {me}; {n.console()[-700:]}")
    has, wrong = time.time() - since, []
    n.wait(lambda: not wrong.__setitem__(slice(None), not_found(n.near, me, pc)) and not wrong, 40, 1)
    check(not wrong, f"at {me}, a PC at {pc} does not find: {', '.join(wrong)}")
    return f"{has:.0f} s, all found after {time.time() - since:.0f} s"


def longest_gap(near, me, pc, seconds):
    """The longest time without an answer at this address"""
    longest, last, end = 0, time.time(), time.time() + seconds
    while time.time() < end:
        if near.who_has(me, pc, 1):
            last = time.time()
        longest = max(longest, time.time() - last)
    return longest


@test("A copy goes on while the cable flickers")
def copy_flicker(s):
    n = s.mirror()
    src = os.path.join(n.work, "long.bin")
    whole = 160 << 20
    want = rnd_file(src, whole, 21)
    before = n.sh("ip -4 -o addr show dev eth0 | cut -c1-50")
    # The NAS itself writes down whether the cable is in, and how much has arrived: a question from here comes after the cut, and may be too late
    size = "$(stat -c %s /srv/data/Files/long.bin 2> /dev/null || echo 0)"
    n.sh(f"(while sleep 0.1; do read -r in < /sys/class/net/eth0/carrier; echo $in {size}; done >> /tmp/seen) > /dev/null 2>&1 < /dev/null &")
    pc = copy.copy(n)  # with a "code" of its own, we ask the NAS other things meanwhile
    # How fast a copy is depends on the computer. So as many as it takes until each of these cuts was in the middle of one
    outs, cuts, copies, end = [3, 6, 0.3, 1], [], 0, time.time() + 480 * emu.SLOW
    while outs and time.time() < end:
        got = []
        # Begins a moment later, so that somebody at the NAS is watching when the file begins to grow
        going = threading.Thread(target=lambda: time.sleep(2) or got.append((pc.smb("put long.bin", seconds=900), pc.code)))
        going.start()
        at = 0
        while outs:
            n.ssh(f"i=0; while [ {size} -le {at} ] && [ $i -lt 300 ]; do sleep 0.1; i=$((i + 1)); done")
            if not going.is_alive():
                break
            n.link("nic", False)
            time.sleep(outs[0])
            n.link("nic", True)
            seen = n.wait(lambda: n.ssh("cat /tmp/seen && : > /tmp/seen"), 60, 0.2) or ""
            there = [int(x.split()[1]) for x in seen.splitlines() if x.startswith("0 ")]
            if not there or not 0 < there[-1] < whole:
                break  # all of it had arrived before the cut. The next copy
            at = there[-1]
            cuts.append(outs.pop(0))
        going.join()
        copies += 1
        check(got[0][1] == 0, f"copy {copies} broke off, cable out for {cuts} s so far: {got[0][0]}")
        check(n.sh("sha256sum /srv/data/Files/long.bin; rm /srv/data/Files/long.bin; : > /tmp/seen", seconds=200).startswith(want), f"copy {copies} is not the same, cable out for {cuts} s so far")
    check(len(cuts) >= 2, f"only {len(cuts)} cuts in the middle of {copies} copies, this test proves nothing")
    after = n.sh("ip -4 -o addr show dev eth0 | cut -c1-50")
    check(before == after, f"address: {before}, then {after}")
    note("Cable out during a copy", f"{len(cuts)} times in {copies} copies, for {', '.join(map(str, cuts))} s. Each copy went on and is the same")
    n.is_mirror = False  # somebody is still writing things down there


@test("Into the network of another router, straight to a PC, and back: found each time, by its name as well")
def moving(s):
    n = s.mirror()
    near = n.near
    home, other, pc = ("10.0.2.15", "10.0.2.77"), ("192.168.77.20", "192.168.77.9"), ("169.254.100.100", "169.254.7.7")
    check(near.who_has(*home) and not_found(near, *home) == [], "not even found before the move")
    # Nobody can log in there, so the NAS writes down its way out. Not in the first second, while the script is still at it
    n.sh("(while sleep 1; do has=$now; now=$(ip -4 -o addr show dev eth0 | grep -c 192.168.77.20); [ \"$has$now\" != 11 ] || "
         "echo $(ip route | grep ^default) $(cat /etc/resolv.conf); done > /tmp/way) > /dev/null 2>&1 < /dev/null &")
    router = emu.Router(other[0], "192.168.77.1")
    note("Into another network while the old lease still runs", arrives(n, *other, replug(n, [router])))
    check(not near.who_has(*home), "the address of the old network is still there")
    # The lease still runs, so the address stays as well. A PC without a router only has 169.254...
    since = replug(n, [])
    check(n.wait(lambda: near.who_has(*pc, 1), 60, 0), "no address for a PC")
    note("From the router straight to a PC", f"{time.time() - since:.0f} s")
    # The name service is started anew just now. Before its first word nobody would hear the question
    start = len(near.udp)
    check(n.wait(lambda: any(u[1] == 5353 for u in near.udp[start:]), 20, 0.1), "the name service says nothing")
    # The PC asks once and then only listens. The name service repeats what it has said, in the first seconds and again before the 120 s
    # of an answer are over, and each time the PC forgets every address that is not there again
    start, heard = len(near.udp), []
    ask_name(near, pc[1])
    for second in range(130):
        time.sleep(1)
        new = [[x for x in (pc[0], other[0]) if emu.ip4(x) in a] for a in name_answers(near, start)]
        heard += [(second + 1, x) for x in new[len(heard):]]
    heard = [(when, x) for when, x in heard if x]
    first = next((i for i, (_, x) in enumerate(heard) if pc[0] in x), None)
    check(first is not None and heard[first][0] <= 5, f"no answer with the address for a PC: {heard}")
    check(any(when < 15 for when, _ in heard[first + 1:]) and heard[-1][0] > 100, f"nothing was repeated, this test proves nothing: {heard}")
    check(all(pc[0] in x for _, x in heard[first:]), f"asked once, then the PC loses the address again: {heard}")
    arrives(n, *pc, since)
    # A PC that asks again says what it knows: the address of the router, from before or from the first seconds here. That is no
    # reason to keep quiet about the one that it can reach. If it knows both, nobody has to say anything
    start = len(near.udp)
    ask_name(near, pc[1], knows=other[0])
    check(n.wait(lambda: any(emu.ip4(pc[0]) in a for a in name_answers(near, start)), 5, 0.2), "a PC that knows only the address of the router does not hear of the other one")
    replug(n, [])
    gap = longest_gap(near, *pc, 30)
    note("Straight at a PC, cable out for 3 s: then away for", f"{gap:.0f} s")
    check(gap < 5, f"away for {gap:.0f} s after the cable was out for a moment")
    note("From the PC back to that router", arrives(n, *other, replug(n, [router])))
    # The address of the router was there all the time, as its lease still ran. The one for a PC goes when the router has answered, and "network plugged"
    # gives it 4 s before it begins anew
    check(n.wait(lambda: not near.who_has(*pc), 20, 1), "169.254.100.100 is still there although a router has given an address")
    note("Back into the first network", arrives(n, *home, replug(n, [], qemu=True)))
    check(not near.who_has(*other), "the address of the second network is still there")
    check(n.reachable(60), "no login after all the moves")
    # In the other network the way out led through its router. QEMU's own router names none, so nothing of the old one may be left
    # The script sets the route anew with each lease. A look in just that moment finds none, two in a row must not
    way = n.sh("cat /tmp/way").splitlines()
    good = ["default via 192.168.77.1 dev eth0 nameserver 192.168.77.1" == x for x in way]
    check(len(way) > 20 and all(a or b for a, b in zip(good, good[1:])), f"in the other network, second by second: {way}")
    # Right after its start the name service announces itself. The NAS starts it anew just when it takes the address for a PC. The first
    # announcement may come before the first question, the answer to that must have both
    start = len(near.udp)
    n.sh("ip addr add 169.254.100.100/16 broadcast + scope link dev eth0; sv restart mdns")
    for _ in range(12):
        ask_name(near, pc[1])
        time.sleep(1)
    got = [[x for x in (pc[0], home[0]) if emu.ip4(x) in a] for a in name_answers(near, start)]
    got = [x for x in got if home[0] in x]
    check(len(got) > 5 and any(pc[0] in x for x in got[:2]), f"the first answers after the start: {got}")
    # Everybody else hears only the address of this network
    start = len(near.udp)
    ask_name(near, home[1])
    check(n.wait(lambda: name_answers(near, start), 5, 0.2), "no answer for a PC in the normal network")
    time.sleep(10)
    check(not any(emu.ip4(pc[0]) in a for a in name_answers(near, start)), "a PC in the normal network gets 169.254.100.100")
    n.sh("ip addr del 169.254.100.100/16 dev eth0; sv restart mdns")
    left = n.sh("ip route; cat /etc/resolv.conf")
    check("192.168.77" not in left, f"left from the other network: {left}")


@test("A PC asks before the NAS has an address for it, and then only listens: it hears of that address and does not lose it")
def early_question(s):
    n = s.mirror()
    near = n.near
    mine, pc = ("192.168.77.20", "192.168.77.9"), ("169.254.100.100", "169.254.7.7")
    arrives(n, *mine, replug(n, [emu.Router(mine[0], "192.168.77.1")]))
    since = replug(n, [])
    time.sleep(5)
    start = len(near.udp)
    ask_name(near, pc[1])
    time.sleep(1)
    addresses = lambda a: sorted((x for x in (mine[0], pc[0]) if emu.ip4(x) in a), key=lambda x: a.index(emu.ip4(x)))
    check([addresses(a) for a in name_answers(near, start)] == [[mine[0]]], "the NAS has the address for a PC already, this test proves nothing")
    check(n.wait(lambda: near.who_has(*pc, 1), 60, 0), "no address for a PC")
    note("Asked 5 s after the cable was in, the address for a PC is there after", f"{time.time() - since:.0f} s")
    # The name service repeats itself in the first seconds, and then every 118 s, so that nobody has a reason to ask again
    start, heard = len(near.udp), []
    for second in range(250):
        time.sleep(1)
        heard += [(second + 1, addresses(a)) for a in name_answers(near, start)[len(heard):]]
    heard = [(when, x) for when, x in heard if x]
    check(any(when < 15 for when, _ in heard) and any(100 < when < 140 for when, _ in heard) and heard[-1][0] > 200, f"not repeated twice, this test proves nothing: {heard}")
    # For those with a normal address, who hear this as well, theirs is the first
    check(all(x == [mine[0], pc[0]] for _, x in heard), f"what a PC hears that has asked too early: {heard}")
    for asks, want in (pc[1], [pc[0], mine[0]]), (mine[1], [mine[0]]):
        start = len(near.udp)
        ask_name(near, asks)
        check(n.wait(lambda: name_answers(near, start), 5, 0.2) and addresses(name_answers(near, start)[0]) == want, f"the answer for {asks}: {[addresses(a) for a in name_answers(near, start)]}")


@test("Straight at a PC without any lease: a flickering cable does not take the address away")
def straight(s):
    n = s.mirror()
    pc = ("169.254.100.100", "169.254.7.7")
    router = emu.Router("192.168.77.20", "192.168.77.1", seconds=30)
    arrives(n, "192.168.77.20", "192.168.77.9", replug(n, [router]))
    replug(n, [])
    check(n.wait(lambda: n.near.who_has(*pc, 1), 60, 0), "no address for a PC")
    check(n.wait(lambda: not n.near.who_has("192.168.77.20", "192.168.77.9", 1), 90), "the lease is over, and the address is still there")
    # The name service begins anew with the only address that is left. It says it by itself, and then as an answer
    start = len(n.near.udp)
    time.sleep(9)
    ask_name(n.near, pc[1])
    time.sleep(1)
    said = [a.count(emu.ip4(pc[0])) for a in name_answers(n.near, start)]
    check(len(said) >= 3 and set(said) == {1}, f"so many times the only address is in each packet: {said}")
    t = replug(n, [])
    gap = longest_gap(n.near, *pc, 30)
    note("Straight at a PC, no lease, cable out for 3 s: then away for", f"{gap:.0f} s")
    check(gap < 5, f"away for {gap:.0f} s")
    arrives(n, *pc, t)
    # Another device has it: then the NAS takes the next one
    n.near.arp.clear()
    n.link("nic", False)
    time.sleep(3)
    n.near.mine.add(pc[0])
    n.link("nic", True)
    check(n.wait(lambda: n.near.who_has("169.254.100.101", pc[1], 1), 60, 0), "169.254.100.100 is taken, and the NAS has no other address")
    check(not n.near.who_has(*pc), "two computers with the same address")


@test("Two routers, and one that has forgotten the NAS: it keeps its address")
def two_routers(s):
    n = s.mirror()
    near = n.near
    me = ("192.168.77.20", "192.168.77.9")
    ours = emu.Router(me[0], "192.168.77.1")
    arrives(n, *me, replug(n, [ours]))
    # A second one is there now and answers faster
    ours.after = 0.7
    t = replug(n, [ours, emu.Router("10.0.9.5", "10.0.9.1")])
    gap = longest_gap(near, *me, 40)
    check(gap < 5, f"two routers: the address was away for {gap:.0f} s after {time.time() - t:.0f} s")
    check(not near.who_has("10.0.9.5", "10.0.9.9"), "two routers: the NAS has gone over to the other one, copies break off")
    # It was restarted, has forgotten who had which address, and gives another one unless somebody asks for the old one
    replug(n, [emu.Router("192.168.77.21", "192.168.77.1", knows=[me[0]])])
    gap = longest_gap(near, *me, 40)
    check(gap < 5, f"restarted router: the address was away for {gap:.0f} s")
    note("Two routers, and a router that has forgotten the NAS", "the address stays")
    # It says that the address belongs to somebody else now
    note("The router wants another address for the NAS", arrives(n, "192.168.77.22", me[1], replug(n, [emu.Router("192.168.77.22", "192.168.77.1")])))
    check(not near.who_has(*me), "two addresses in the same network")


@test("Routers that answer slowly, and many short leases in a row")
def slow_routers(s):
    n = s.mirror()
    near = n.near
    me = ("192.168.77.20", "192.168.77.9")
    # Some look for two seconds whether anybody else has the address. After 6 s without an offer the NAS takes 169.254.100.100
    for slow in (3, 5):
        note(f"A router that takes {slow} s for each answer", arrives(n, *me, replug(n, [emu.Router(me[0], "192.168.77.1", after=slow)]), 120))
        arrives(n, "10.0.9.5", "10.0.9.9", replug(n, [emu.Router("10.0.9.5", "10.0.9.1")]))
    # Many leases in a row, each for 30 s. The shortest that udhcpc takes seriously, so 0 means the same
    for seconds in (30, 0):
        arrives(n, *me, replug(n, [emu.Router(me[0], "192.168.77.1", seconds=seconds)]))
        gap = longest_gap(near, *me, 50)
        check(gap < 3, f"leases of {seconds} s: the address was away for {gap:.0f} s")


@test("A router that talks nonsense: the NAS stays reachable and takes the next good address")
def odd_routers(s):
    n = s.mirror()
    near = n.near
    me, pc = ("192.168.77.20", "192.168.77.9"), ("169.254.100.100", "169.254.7.7")
    wrong = []
    for what in ({"gives": "0.0.0.0"}, {"gives": "127.0.0.1"}, {"gives": "255.255.255.255"}, {"gives": "224.0.0.5"}, {"gives": "192.168.77.1"}, {"mask": "0.0.0.0"}, {"mask": "255.255.255.255"}, {"gateway": "10.99.0.1"}):
        replug(n, [emu.Router(**{"gives": me[0], "server": "192.168.77.1", **what})])
        t = time.time()
        # With a usable address the NAS may take it. Otherwise it has to be there for a PC
        if not n.wait(lambda: (near.who_has(*pc, 1) if "gives" in what else near.who_has(*me, 1)), 40, 0):
            wrong.append(f"{what}: no address after {time.time() - t:.0f} s")
        # And a good router is there again
        near.routers = [emu.Router(me[0], "192.168.77.1")]
        if not n.wait(lambda: near.who_has(*me, 1), 60, 0):
            wrong.append(f"{what}: a good router does not help within 60 s")
    check(not wrong, "; ".join(wrong))
    # Another router offers the address that the NAS has, then says no, and nothing more
    # From rest: while the last change of the cable is still being handled, a second start of udhcpc would hide the fault
    arrives(n, *me, replug(n, [emu.Router(me[0], "192.168.77.1")]))
    time.sleep(10)
    t = replug(n, [emu.Router(me[0], "192.168.77.2", refuses=True)])
    check(n.wait(lambda: near.routers[0].silent, 40, 0.2), "the NAS has not taken the offer, this test proves nothing")
    check(n.wait(lambda: near.who_has(*pc, 1), 40, 0), "refused by the router: no address for a PC")
    check(not near.who_has(*me), "refused by the router: the NAS still has that address")
    note("A router that offers, refuses and is silent then: an address for a PC after", f"{time.time() - t:.0f} s")
    replug(n, [], qemu=True)
    check(n.reachable(90), "not reachable after all the nonsense")


@test("Minutes without a router, with one that talks nonsense, and with short leases: nothing new in the log")
def quiet_network(s):
    n = s.mirror()
    near = n.near
    me = ("192.168.77.20", "192.168.77.9")
    # The last thing that a start does by itself, some minutes later
    check(n.wait(lambda: "has a copy of this version now" in n.ssh("dmesg"), 200, 5),
          f"the start has not copied itself to the second place: {n.ssh('ps | grep [b]oot-ctl; /usr/lib/feather/boot-ctl state; dmesg | tail -40')}")
    # The log says when each line was written, in seconds since the start of the NAS. So does this
    ahead = float(n.sh("cut -d' ' -f1 /proc/uptime")) - time.time()
    windows = []

    def quiet(what, seconds, settle):
        time.sleep(settle)
        start, asked = time.time(), near.requests
        time.sleep(seconds)
        windows.append((what, start + ahead, time.time() + ahead))
        check(near.requests - asked >= 3, f"{what}: the NAS has not asked for an address, this test proves nothing")
    arrives(n, *me, replug(n, [emu.Router(me[0], "192.168.77.1", seconds=30)]))
    quiet("leases of 30 s", 70, 15)
    # The router is off, and its lease is over during the first seconds. That may be in the log
    replug(n, [])
    quiet("no router", 180, 75)
    replug(n, [emu.Router("0.0.0.0", "192.168.77.1"), emu.Router("127.0.0.1", "192.168.77.2")])
    quiet("two routers that give 0.0.0.0 and 127.0.0.1", 60, 60)
    # The same while the lease of another router still runs. Its address stays
    arrives(n, *me, replug(n, [emu.Router(me[0], "192.168.77.1")]))
    replug(n, [emu.Router("0.0.0.0", "192.168.77.2")])
    quiet("0.0.0.0 while a lease still runs", 90, 40)
    check(longest_gap(near, *me, 25) < 3, "the address with the running lease was away")
    # Good again without a touch of the cable, and then gone: now there is something to write
    near.mine.add("192.168.77.1")
    near.routers = [emu.Router(me[0], "192.168.77.1", seconds=30)]
    good = time.time() + ahead
    check(longest_gap(near, *me, 40) < 3, "the address was away when the router was good again")
    near.routers = []
    check(n.wait(lambda: not near.who_has(*me, 1), 90), "the lease is over, and the address is still there")
    replug(n, [], qemu=True)
    check(n.reachable(90), "not reachable any more")
    log = [(float(x[1:].split("]")[0]), x) for x in n.sh("dmesg").splitlines() if re.match(r"\[ *\d+\.\d+\] .", x)]
    check(log[0][0] < windows[0][1], "the log does not go back far enough")
    new = {what: [x for at, x in log if a < at < b] for what, a, b in windows}
    check(not any(new.values()), f"new lines although nothing has changed: {new}")
    text = "\n".join(x for _, x in log)
    for want in ("lease of 192.168.77.20 obtained", "network: address 169.254.100.100", "the router gives the address 0.0.0.0", "lease of 10.0.2.15 obtained"):
        check(want in text, f"not in the log: {want}")
    after = "\n".join(x for at, x in log if at > good)
    for want in ("lease of 192.168.77.20 obtained from 192.168.77.1", "lease lost"):
        check(want in after, f"good again after the nonsense, but not in the log: {want}")
    note("Lines in the log in 3 minutes without a router, 150 s with one that talks nonsense, 70 s of short leases", "none")


@test("The internet comes long after the router: then the clock is set soon")
def late_internet(s):
    n = s.mirror()
    near = n.near
    # The neighbour is the DNS and the time server. It is silent, like a router whose line is not up yet
    near.mine.add("10.0.2.77")
    n.sh("echo nameserver 10.0.2.77 > /etc/resolv.conf; sv kill time")
    # The worst moment for it to come: right after the NAS has asked in vain
    n.rest(200)
    asked = lambda: sum(u[3] == 53 for u in near.udp)
    before = asked()
    check(n.wait(lambda: asked() > before, 300), "the NAS does not ask for the time servers any more")
    n.rest(15)
    near.clock = 86400 * 3
    t = time.time()
    check(n.wait(lambda: int(n.sh("date +%s")) - time.time() > 86400 * 2, 600, 2), "the clock was not set")
    took = time.time() - t
    note("From the internet to the right time, after some minutes without", f"{took:.0f} s")
    check(took < 100, f"the clock was set only {took:.0f} s after the internet was there")


@test("A fixed address is never given up, and the page says when another device has it too")
def fixed_taken(s):
    n = s.mirror()
    n.one_connection = False  # as in "fixed"
    near = n.near
    me = ("10.0.2.15", "10.0.2.77")
    n.sh("dmesg -c > /dev/null; printf 'mode = fixed\\naddress = 10.0.2.15/24\\ngateway = 10.0.2.2\\ndns = -\\n' > /etc/feather/network; "
         "(sleep 1; /usr/lib/feather/network apply) > /dev/null 2>&1 < /dev/null &")
    check(n.wait(lambda: "fixed address 10.0.2.15" in n.ssh("dmesg"), 40) and n.reachable(60), "the fixed address is not used")
    n.sh("/usr/lib/feather/network confirm")
    alerts = lambda: n.ssh("cat /run/feather/alerts/* 2> /dev/null; echo end", seconds=30)  # without the "end", SSH did not work
    check(alerts() == "end", f"before: {alerts()}")
    replug(n, [], qemu=True)
    gap = longest_gap(near, *me, 20)
    check(gap < 5, f"cable out for a moment: away for {gap:.0f} s")
    # What the page shows while SSH may end at the other device
    n.sh("(while sleep 1; do cat /run/feather/alerts/* 2> /dev/null; done > /tmp/said) > /dev/null 2>&1 < /dev/null &")
    near.mine.add(me[0])
    t = time.time()
    red = n.wait(lambda: n.pic.last("status") == "status-red", 150, 0.5)
    took = time.time() - t
    gap = longest_gap(near, *me, 15)
    near.mine.discard(me[0])
    check(n.reachable(120), "not reachable after the other device has gone")
    said = sorted(set(n.sh("cat /tmp/said").splitlines()))
    check(gap < 5, f"the NAS has given up its fixed address, away for {gap:.0f} s")
    check(red and len(said) == 1 and me[0] in said[0], f"another device has the address, and the page says: {said}")
    note("Another device takes the fixed address", f"on the page after {took:.0f} s: {said[0]}")
    check(n.wait(lambda: alerts() == "end", 150, 3), "the other device is gone, the message is not")
    check(near.who_has(*me) and not_found(near, *me) == [], "not found any more")


# --- USB ---

COPIES = "/srv/data/USB copies"
PACK = "/usr/lib/feather/"


def usb_nas(s, n, when="plugged", **k):
    """Gives this NAS, from s.mirror(), an owner, a finished setup and USB ports. `when` a stick is copied is always chosen: most of these
    tests are about the copy by itself, which is not the standard"""
    if not n.usb_ports:
        n.sh(PACK + "button-copy")
        n.sh(f"printf 'button\\n{PW}\\n' | {PACK}feather-ctl admin setup robin; {PACK}feather-ctl setup finish; {PACK}feather-ctl usb when {when}", seconds=120)
        n.usb_ports = True
        n.reboot()
        s.again([s.a, s.b], **k)
        check(n.wait(lambda: "healthy" in n.ssh("ls /run/feather"), 120), "not healthy")
    else:
        n.sh(f"{PACK}feather-ctl usb when {when}")
    return n


def exfat_put(image, files):
    """Puts files and folders into a fresh exFAT image. There is no program for that which needs no root. Each of them lies in one piece.
    -> folder: its first sector and how many"""
    with open(image, "r+b") as f:
        def at(pos, fmt):
            f.seek(pos)
            return struct.unpack(fmt, f.read(struct.calcsize(fmt)))
        heap, root, sector, per = at(88, "<I")[0], at(96, "<I")[0], 1 << at(108, "B")[0], 1 << at(109, "B")[0]
        size, place = sector * per, lambda c: heap * sector + (c - 2) * sector * per
        f.seek(place(root))
        old = f.read(size)
        used = next(i for i in range(0, size, 32) if old[i] == 0)
        bitmap = next(struct.unpack_from("<I", old, i + 20)[0] for i in range(0, used, 32) if old[i] == 0x81)
        f.seek(place(bitmap))
        bits = bytearray(f.read(size))
        free = [next(i for i in range(0, size * 8, 8) if not any(bits[i // 8 + k] for k in range(1, 64))) + 8]
        folders = {}

        def store(data):
            first, much = free[0], -(-len(data) // size)
            f.seek(place(first + 2))
            f.write(data)
            for i in range(first, first + much):
                bits[i // 8] |= 1 << i % 8
            free[0] += much
            return first + 2, much

        def entries(folder):
            new = b""
            for name in sorted(os.listdir(folder)):
                path, wide = os.path.join(folder, name), name.encode("utf-16-le")
                data = entries(path) if os.path.isdir(path) else open(path, "rb").read()
                if os.path.isdir(path):
                    data = data.ljust(-(-len(data) // size) * size or size, b"\0")
                first, much = store(data)
                if os.path.isdir(path):
                    folders[os.path.relpath(path, files)] = (place(first) // 512, much * size // 512)
                h = 0
                for b in "".join(c.upper() if len(c.upper()) == 1 else c for c in name).encode("utf-16-le"):
                    h = ((h << 15 | h >> 1) + b) & 0xffff
                when = (2025 - 1980) << 25 | 12 << 21 | 24 << 16 | 12 << 11
                parts = [wide[i:i + 30].ljust(30, b"\0") for i in range(0, len(wide), 30)]
                e = struct.pack("<BBHHHIIIBBBBB7x", 0x85, 1 + len(parts), 0, 0x10 if os.path.isdir(path) else 0x20, 0, when, when, when, 0, 0, 0x80, 0x80, 0x80)
                e += struct.pack("<BBBBHHQIIQ", 0xc0, 3, 0, len(name), h, 0, len(data), 0, first if data else 0, len(data))
                e += b"".join(b"\xc1\0" + x for x in parts)
                c = 0
                for i, b in enumerate(e):
                    if i not in (2, 3):
                        c = ((c << 15 | c >> 1) + b) & 0xffff
                new += e[:2] + struct.pack("<H", c) + e[4:]
            return new
        new = entries(files)
        assert used + len(new) < size, "too much for the top folder"
        f.seek(place(root) + used)
        f.write(new)
        f.seek(place(bitmap))
        f.write(bits)
    return folders


def stick_image(n, name, files, kind="ext4", mb=48, label=None, uuid=None, inodes=None, more=()):
    """A stick of this kind with these files (a folder of this computer)"""
    p = os.path.join(n.work, name + ".usb")
    with open(p, "wb") as f:
        f.truncate(mb << 20)
    label, quiet = label or name.upper(), dict(check=True, capture_output=True)
    if kind in ("ext3", "ext4"):
        subprocess.run(["mke2fs", "-q", "-F", "-t", kind, *more, "-L", label, *(["-U", uuid] if uuid else []), *(["-N", str(inodes)] if inodes else []), "-d", files, p], **quiet)
    if kind == "vfat":
        subprocess.run(["mkfs.vfat", "-F", "32", "-n", label, *(["-i", uuid] if uuid else []), p], **quiet)
        subprocess.run(["mcopy", "-s", "-m", "-i", p, *(os.path.join(files, f) for f in sorted(os.listdir(files))), "::"], env=dict(os.environ, LC_ALL="C.UTF-8", TZ="UTC0"), **quiet)
    if kind == "exfat":
        subprocess.run(["mkfs.exfat", "-L", label, p], **quiet)
        n.folders = {**getattr(n, "folders", {}), p: exfat_put(p, files)}
    if kind == "ntfs":
        subprocess.run(["mkntfs", "-q", "-F", "-L", label, p], **quiet)
        for f in os.listdir(files):
            subprocess.run(["ntfscp", p, os.path.join(files, f), f], **quiet)
    return p


def usb_told(n):
    """What the page knows about the last copy, None before the first"""
    t = n.ssh("cat /run/feather/usb-last.json 2>/dev/null")
    return json.loads(t) if t.startswith("{") else None


def usb_state(n):
    t = n.ssh("cat /run/feather/usb.json 2>/dev/null")
    return json.loads(t) if t.startswith("{") else {}


def usb_after(n, do, seconds=300):
    """Does something, then waits until the copy after it has ended and the light is off. -> its numbers, what the page says"""
    n.sh("rm -f /run/feather/usb-last.json")
    began, r = time.time(), do()
    told = n.wait(lambda: usb_told(n), seconds)
    state = usb_state(n)
    check(told, f"nothing was copied: {usb_state(n)} {n.ssh('ls /sys/block; cat /run/feather/usb-seen; dmesg | tail -40')}")
    check(n.wait(lambda: n.pic.last("usb") == "usb-off", 20), "the light still blinks")
    n.lit = n.pic.since(began)
    check("usbstick" not in n.sh("cat /proc/mounts"), "the stick is still open")
    n.untouched()
    return r, state, told


def usb_honest(n, stick, files, told, what):
    """The one rule: only if everything on the stick is on the NAS with its content, the page may say that all is well. And what is
    there is right. -> how many files are missing or different"""
    want = {os.path.relpath(os.path.join(d, f), files): sha(os.path.join(d, f)) for d, _, fs in os.walk(files) for f in fs}
    out = n.ssh(f"cd '{COPIES}/{stick}/Files' 2>/dev/null && find . -type f -exec sha256sum {{}} +", seconds=600)
    got = {x[68:]: x[:64] for x in out.splitlines() if len(x) > 68}
    wrong = [f for f in want if got.get(f) not in (None, want[f])]
    missing = [f for f in want if f not in got]
    check(not wrong, f"{what}: not the content of the stick: {wrong[:5]}")
    lie = told["ok"] is True and missing
    check(not lie, f"{what}: {len(missing)} files are missing, and it says {told} {lie and n.ssh('cat /run/feather/usb.json; dmesg | grep -v Child | tail -40')}")
    check(told["ok"] or told["text"].endswith("Do not empty the stick yet."), f"{what}: {told}")
    return len(missing)


def usb_same(n, stick, files, what="Files"):
    """Does the NAS have exactly these files (folder of this computer)?"""
    want = sorted(f"{sha(os.path.join(d, f))}  ./{os.path.relpath(os.path.join(d, f), files)}" for d, _, fs in os.walk(files) for f in fs if not os.path.islink(os.path.join(d, f)))
    got = sorted(n.sh(f"cd '{COPIES}/{stick}/{what}' && find . -type f -exec sha256sum {{}} +", seconds=600).splitlines())
    check(got == want, f"{stick}: not the same files: {sorted(set(got) ^ set(want))[:6]}")


@test("USB sticks by themselves: FAT, exFAT, NTFS and ext4, then only what is new, and nobody writes to them")
def usb(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(f"{d}/Fotos/2026")
    first = rnd_file(f"{d}/Fotos/2026/bild ä.jpg", 3 << 20, 7)
    rnd_file(f"{d}/notiz.txt", 1234, 8)
    flat = os.path.join(n.work, "flat")
    os.makedirs(flat)
    rnd_file(f"{flat}/notiz.txt", 1234, 8)
    rnd_file(f"{flat}/Größe und ein langer Name.bin", 2 << 20, 11)
    os.symlink("/etc/shadow", f"{d}/link")
    ext4 = stick_image(n, "ext4", d)
    os.unlink(f"{d}/link")
    sticks = {"EXT4": ext4, "VFAT": stick_image(n, "vfat", d, "vfat"), "EXFAT": stick_image(n, "exfat", flat, "exfat"), "NTFS": stick_image(n, "ntfs", flat, "ntfs")}
    before = {k: sha(p) for k, p in sticks.items()}
    for name, path in sticks.items():
        at, j, told = usb_after(n, lambda p=path: n.plug_stick(p))
        check(j["state"] == "done" and told["ok"] and j["stick"] == name, f"{name}: {j} {told}")
        check("usb-8hz" in n.lit and "beep-short" in n.lit and "beep-long" not in n.lit, f"{name}: light and beep {n.lit}")
        check(j["files"] == 2 and told["text"] == f"Copied from {name}: 2 files new." + (" One link was left out." if name == "EXT4" else ""), f"{name}: {j} {told}")
        usb_same(n, name, d if name in ("EXT4", "VFAT") else flat)
        n.pull_stick(at)
        # The same one again
        at, j, told = usb_after(n, lambda p=path: n.plug_stick(p))
        check(j["files"] == j["changed"] == 0 and told["ok"], f"{name} again: {j} {told}")
        n.pull_stick(at)
        check(sha(path) == before[name], f"{name}: something was written to the stick")
    check("link" not in n.sh(f"find '{COPIES}/EXT4'"), "the link was copied")
    check(n.sh(f"ls '{COPIES}/EXT4'") == "Files", "older versions without a reason")
    rights = n.sh(f"stat -c '%U %a' '{COPIES}' '{COPIES}/VFAT' '{COPIES}/VFAT/Files/Fotos' '{COPIES}/VFAT/Files/notiz.txt'").splitlines()
    check(rights == ["feather-files 770", "feather-files 2770", "feather-files 2770", "feather-files 660"], f"owner and rights: {rights}")  # the first as each shared folder
    # Changed, new, and gone
    old = sha(f"{d}/notiz.txt")
    rnd_file(f"{d}/notiz.txt", 99, 9)
    rnd_file(f"{d}/neu.txt", 5000, 10)
    env = dict(os.environ, LC_ALL="C.UTF-8", TZ="UTC0")
    subprocess.run(["mdel", "-i", sticks["VFAT"], "::Fotos/2026/bild ä.jpg"], check=True, env=env)
    subprocess.run(["mcopy", "-o", "-m", "-i", sticks["VFAT"], f"{d}/notiz.txt", f"{d}/neu.txt", "::"], check=True, env=env)
    at, j, told = usb_after(n, lambda: n.plug_stick(sticks["VFAT"]))
    check((j["files"], j["changed"], j["same"]) == (1, 1, 0) and told["text"] == "Copied from VFAT: 1 file new, 1 changed.", f"{j} {told}")
    usb_same(n, "VFAT", d)  # also what is gone from the stick
    check(n.sh(f"cat '{COPIES}/VFAT/Older versions/'*/notiz.txt | sha256sum").startswith(old), "the older version is gone")
    check(n.sh(f"sha256sum '{COPIES}/VFAT/Files/Fotos/2026/'*").startswith(first), "a file that was deleted on the stick is gone")
    # The owner, and nobody else
    who = f"robin%{PW}"
    check("VFAT" in n.smb("ls", user=who, share="USB copies"), "the owner does not see the copies")
    n.smb("ls", share="USB copies")
    check(n.code != 0, "somebody else can open the copies")
    # Another name for the folder, and the setting, survive a restart. The stick is in when it starts, and is not copied again
    n.smb('rename VFAT "From the camera"', user=who, share="USB copies")
    n.reboot()
    n.usb = [sticks["VFAT"]]
    s.again([s.a, s.b])
    check(n.wait(lambda: usb_told(n), 120), "a stick that is there at the start is not noticed")
    check(usb_told(n)["text"] == "Nothing new on VFAT." and "VFAT" not in n.sh(f"ls '{COPIES}'"), f"after a restart: {usb_told(n)}")
    check("From the camera" in n.smb("ls", user=who, share="USB copies"), "the folder is not shared any more after a restart")
    n.usb = []


@test("USB sticks: nothing by itself if nobody has chosen that, not before the setup is finished, and not again after a crash")
def usb_when(s):
    n = s.mirror()
    d = os.path.join(n.work, "stick")
    os.makedirs(d)
    rnd_file(f"{d}/a.bin", 100000, 1)
    p = stick_image(n, "one", d)
    n.usb_ports = True
    n.reboot()
    s.again([s.a, s.b])
    n.sh("echo plugged > /etc/feather/usb")  # as if it had been chosen before
    quiet = lambda: usb_told(n) is None and "USB copies" not in n.sh("ls /srv/data") and n.pic.last("usb") in (None, "usb-off")
    # A NAS that has no owner yet, then one whose setup is not finished
    n.plug_stick(p)
    check(n.wait(lambda: "sd" in n.sh(PACK + "usb-sticks new"), 30), "the stick is not there")
    n.rest(15)
    check(quiet(), "copied before there was an owner")
    n.sh(PACK + "button-copy")
    n.sh(f"printf 'button\\n{PW}\\n' | {PACK}feather-ctl admin setup robin", seconds=60)
    n.rest(15)
    check(quiet(), "copied before the setup was finished")
    # Then the stick that waits is copied
    _, j, told = usb_after(n, lambda: n.sh(PACK + "feather-ctl setup finish", seconds=60))
    check(j["files"] == 1 and told["ok"], f"{j} {told}")
    n.pull_stick("stick1")
    # Only with the button. That is the standard, also if there is no choice stored
    rnd_file(f"{d}/b.bin", 1000, 2)
    p = stick_image(n, "two", d)
    for when in ("", "button"):
        n.sh((f"{PACK}feather-ctl usb when {when}" if when else "rm /etc/feather/usb") + "; rm -f /run/feather/usb-last.json")
        at = n.plug_stick(p)
        check(n.wait(lambda: "sd" in n.sh(PACK + "usb-sticks new"), 30), "the stick is not there")
        n.rest(15)
        check(usb_told(n) is None and "TWO" not in n.sh(f"ls '{COPIES}'"), f"{when or 'nothing stored'}: copied by itself")
        check("usbstick" not in n.sh("cat /proc/mounts"), "opened although nobody has asked for it")
        _, j, told = usb_after(n, lambda: n.sh(PACK + "button-copy"))
        check(j["files"] == 2 and told["ok"], f"{when or 'nothing stored'}, with the button: {j} {told}")
        n.pull_stick(at)
        n.sh(f"rm -rf '{COPIES}/TWO'")
    _, _, told = usb_after(n, lambda: n.sh(PACK + "button-copy"))
    check(not told["ok"] and "no USB stick" in told["text"], f"the button without a stick: {told}")
    # A stick must not crash the NAS again and again
    n.sh(PACK + "feather-ctl usb when plugged")
    n.sh("sync")
    n.kill()
    n.usb = [p]
    s.again([s.a, s.b], stay=True)
    check(n.wait(lambda: usb_told(n), 120) and usb_told(n)["ok"], "not copied after a power cut")
    n.sh(f"rm -rf '{COPIES}/TWO'; sync")
    started = lambda: len(re.findall(r"Booting Linux", n.console()))
    was = started()
    try:
        n.ssh("echo c > /proc/sysrq-trigger", seconds=10)
    except subprocess.TimeoutExpired:
        pass
    check(n.wait(lambda: started() > was, 90), "it did not start again")
    s.up()
    check(n.sh("cat /run/feather/last-end") == "crash", "the NAS does not know that it has crashed")
    check("not copied by itself" in n.sh("cat /run/feather/notes/usb"), "no word about the stick")
    n.rest(15)
    check("TWO" not in n.sh(f"ls '{COPIES}'"), "copied again after a crash")
    _, j, told = usb_after(n, lambda: n.sh(PACK + "button-copy"))
    check(j["files"] == 2 and told["ok"] and not n.ssh("ls /run/feather/notes/usb 2>/dev/null"), f"with the button after a crash: {j} {told}")
    n.usb = []


def hold_at(n, share, seconds=200):
    """Waits until so much (0 to 1) of a stick is copied"""
    def there():
        j = usb_state(n)
        return j.get("state") == "copying" and j["total"] and j["bytes"] / j["total"] >= share
    check(n.wait(there, seconds, 0.2), f"the copy does not get that far: {usb_state(n)}")


@test("USB sticks: pulled out, power cut, bad spots, too large, two that look the same, partitions, a file system full of traps")
def usb_trouble(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(f"{d}/deep")
    for i in range(12):
        rnd_file(f"{d}/deep/{i}.bin", 12 << 20, i)
    for i in range(300):
        rnd_file(f"{d}/deep/small {i}", 100 + i, 1000 + i)
    p = stick_image(n, "large", d, mb=200)
    before = sha(p)

    def whole(what):
        """No half file, whatever has happened"""
        for line in n.sh(f"cd '{COPIES}/LARGE/Files/deep' && find . -type f -exec sha256sum {{}} +", seconds=300).splitlines():
            h, f = line.split("  ./")
            check(sha(f"{d}/deep/{f}") == h, f"{what}: {f} is not whole")
    # Pulled out in the middle
    if s.case("pulled out, and a power cut"):
        def pulled():
            at = n.plug_stick(p)
            hold_at(n, 0.4)
            n.pull_stick(at)
        _, j, told = usb_after(n, pulled)
        check(not told["ok"] and "pulled out too early" in told["text"] and "beep-long" in n.lit, f"pulled out: {j} {told}")
        whole("pulled out")
        # A power cut
        n.plug_stick(p)
        hold_at(n, 0.4)
        n.kill()
        n.usb = [p]
        s.again([s.a, s.b])
        check(n.wait(lambda: usb_told(n), 300), f"not copied after the power cut: {usb_state(n)}")
        j, told = usb_state(n), usb_told(n)
        check(told["ok"] and j["same"] > 0, f"after the power cut: {j} {told}")
        usb_same(n, "LARGE", d)
        check(n.sh(f"ls '{COPIES}/LARGE'") == "Files", "something was left behind")
        n.usb = []
        n.pull_stick("first0")
        check(sha(p) == before, "something was written to the stick")
    # A restart in the middle does not wait for the copy
    if s.case("a restart in the middle"):
        n.sh(f"rm -rf '{COPIES}/LARGE'")
        n.plug_stick(p)
        hold_at(n, 0.1)
        check(n.reboot(120) == "reset", "the copy holds up the restart")
        s.again([s.a, s.b])
        log = n.sh("dmesg")
        check("not clean" not in log and "recovering journal" not in log, "the disks were not closed cleanly")
        whole("restarted")
    # A spot that cannot be read: only that file is missing, and it is named
    if s.case("a spot that cannot be read"):
        out = subprocess.run(["debugfs", "-R", "blocks /deep/5.bin", p], capture_output=True, text=True, check=True).stdout.split()
        size = int(re.search(r"Block size:\s+(\d+)", subprocess.run(["dumpe2fs", "-h", p], capture_output=True, text=True, check=True).stdout).group(1))
        n.sh(f"rm -rf '{COPIES}/LARGE'")
        at, j, told = usb_after(n, lambda: n.plug_stick(p, bad=int(out[len(out) // 2]) * (size // 512)), 600)
        check((j["state"], j["failed"], j["files"]) == ("doubt", 1, 311) and not told["ok"] and "Could not be copied from LARGE: 5.bin." in told["text"], f"bad spot: {j} {told}")
        check(n.ssh(f"ls '{COPIES}/LARGE/Files/deep/5.bin'") == "", "half a file")
        whole("bad spot")
        n.pull_stick(at)
    # Too large: said before anything is copied, and there is always some space left
    if s.case("too large"):
        n.sh(f"rm -rf '{COPIES}/LARGE'; sync")
        free = int(n.sh("df -m /srv/data | tail -n 1 | awk '{print $4}'"))
        n.sh(f"dd if=/dev/zero of=/srv/data/fill bs=1M count={free - 120}; sync", seconds=600)
        at, j, told = usb_after(n, lambda: n.plug_stick(p))
        check(not told["ok"] and "not enough space" in told["text"] and "Nothing was copied" in told["text"] and n.ssh(f"ls '{COPIES}/LARGE'") == "", f"too large: {j} {told}")
        n.sh("rm /srv/data/fill")
        n.pull_stick(at)
    # Too many files, although they need no space
    if s.case("too many files"):
        crowd = os.path.join(n.work, "crowd")
        os.makedirs(crowd)
        for i in range(9000):
            open(f"{crowd}/{i}", "w").close()
        at, j, told = usb_after(n, lambda: n.plug_stick(stick_image(n, "crowd", crowd, inodes=10000)))
        check(not told["ok"] and "cannot hold so many more files" in told["text"] and "CROWD" not in n.sh(f"ls '{COPIES}'"), f"too many files: {j} {told}")
        n.pull_stick(at)
    # The disks can only be read. Afterwards it goes on by itself
    if s.case("only reading, equal names, a full NAS, and partitions"):
        n.sh("mkdir -p /run/feather/alerts; echo test > /run/feather/alerts/readonly; rm -f /run/feather/usb-last.json; sv force-stop watch")
        small = os.path.join(n.work, "small")
        os.makedirs(small)
        rnd_file(f"{small}/x", 5000, 1)
        twin = "11111111-2222-4333-8444-555555555555"
        q = stick_image(n, "a", small, uuid=twin, label="TWIN")
        at = n.plug_stick(q, serial="A")
        n.rest(20)
        check(usb_told(n) is None, "copied although the disks can only be read")
        _, j, told = usb_after(n, lambda: n.sh("rm /run/feather/alerts/readonly; sv start watch"))
        check(j["files"] == 1, f"{j} {told}")
        n.pull_stick(at)
        # The same file system and the same name, but another stick
        rnd_file(f"{small}/x", 5000, 2)
        q2 = stick_image(n, "b", small, uuid=twin, label="TWIN")
        at, j, told = usb_after(n, lambda: n.plug_stick(q2, serial="B"))
        check((j["files"], j["changed"]) == (1, 0) and {"TWIN", "TWIN 2"} <= set(n.sh(f"ls '{COPIES}'").splitlines()), f"{j} {n.sh(f'find {COPIES!r} | head -30')}")
        n.pull_stick(at)
        # On a full NAS, a stick without anything new is no problem
        n.sh("dd if=/dev/zero of=/srv/data/fill bs=1M 2> /dev/null; sync; true", seconds=600)
        at, j, told = usb_after(n, lambda: n.plug_stick(q2, serial="B"))
        check(told == {**told, "ok": True, "text": "Nothing new on TWIN."}, f"full: {j} {told}")
        n.sh("rm /srv/data/fill")
        n.pull_stick(at)
        # Several partitions: FAT, ext4, one that nobody can read, and an empty one
        rnd_file(f"{small}/y", 700, 3)
        nothing = os.path.join(n.work, "nothing")
        os.makedirs(nothing)
        parts = [stick_image(n, "p1", small, "vfat"), stick_image(n, "p2", small), None, stick_image(n, "p4", nothing, "exfat")]
        many = os.path.join(n.work, "parts.usb")
        with open(many, "wb") as f:
            f.truncate(700 << 20)
        sizes, at = [48, 48, 300, 48], 1
        table = "label: gpt\n" + "".join(f"start={2048 * (1 + sum(sizes[:i]))}, size={2048 * m}\n" for i, m in enumerate(sizes))
        subprocess.run(["sfdisk", "-q", many], input=table, text=True, check=True)
        with open(many, "r+b") as f:
            for i, x in enumerate(parts):
                f.seek((1 + sum(sizes[:i])) << 20)
                f.write(open(x, "rb").read() if x else b"no file system")
        at, j, told = usb_after(n, lambda: n.plug_stick(many, serial="PARTS"))
        check(j["files"] == 4 and not told["ok"] and "Partition 3 of" in told["text"] and "P4" not in n.sh(f"ls '{COPIES}'"), f"partitions: {j} {told}")
        usb_same(n, "P1", small)
        usb_same(n, "P2", small)
        n.pull_stick(at)
        # Nothing that can be read
        with open(q, "r+b") as f:
            f.write(os.urandom(2 << 20))
        at, j, told = usb_after(n, lambda: n.plug_stick(q, serial="NOISE"))
        check(not told["ok"] and "cannot be read" in told["text"], f"noise: {told}")
        n.pull_stick(at)
    # Folders with names of the system, links to everywhere, devices, damaged structures
    if s.case("folders and links that are traps"):
        traps = os.path.join(n.work, "traps")
        os.makedirs(f"{traps}/ok")
        for name, to in (("etc", "/etc"), ("up", "../../../../../etc/shadow"), ("Files", "/srv/data/Files")):
            os.symlink(to, f"{traps}/{name}")
        os.mkfifo(f"{traps}/pipe")
        open(f"{traps}/ok/$(reboot)", "w").write("x")
        open(f"{traps}/ok/-rf", "w").write("x")
        open(f"{traps}/ok/new\nline", "w").write("x")
        t = stick_image(n, "traps", traps, label='";reboot;"')
        subprocess.run(["debugfs", "-w", "-R", "mknod disk b 8 0", t], check=True, capture_output=True)
        for name in ("one", "two"):  # both names lead to the same folder, and "round" to the folder around it
            subprocess.run(["debugfs", "-w", "-R", f"link ok {name}", t], check=True, capture_output=True)
        subprocess.run(["debugfs", "-w", "-R", "link / ok/round", t], check=True, capture_output=True)
        at, j, told = usb_after(n, lambda: n.plug_stick(t, serial='x" /; reboot'), 600)
        found = n.sh(f"find '{COPIES}' -type l -o -type b -o -type p | wc -l")
        check(found == "0" and j["skipped"] >= 5 and n.sh("ls -d /etc/passwd") and not n.ssh("dmesg | grep -i 'oops\\|BUG:'"), f"traps: {found} {j} {told}")
        n.pull_stick(at)
    # A damaged file system, whatever it says itself about what to do then: the NAS goes on, and the other files are copied
    if s.case("a damaged file system"):
        hurt = os.path.join(n.work, "hurt")
        os.makedirs(f"{hurt}/broken")
        for i in range(20):
            rnd_file(f"{hurt}/{i}", 3000, i)
            rnd_file(f"{hurt}/broken/{i}", 3000, i)
        h = stick_image(n, "hurt", hurt)
        subprocess.run(["tune2fs", "-e", "panic", h], check=True, capture_output=True)
        block = int(subprocess.run(["debugfs", "-R", "blocks /broken", h], capture_output=True, text=True, check=True).stdout.split()[0])
        size = int(re.search(r"Block size:\s+(\d+)", subprocess.run(["dumpe2fs", "-h", h], capture_output=True, text=True, check=True).stdout).group(1))
        with open(h, "r+b") as f:
            f.seek(block * size)
            f.write(b"\xff" * size)
        was = n.sh("cat /proc/sys/kernel/random/boot_id")
        at, j, told = usb_after(n, lambda: n.plug_stick(h, serial="HURT"))
        check(n.sh("cat /proc/sys/kernel/random/boot_id") == was, "a damaged stick has restarted the NAS")
        check("EXT4-fs error" in n.sh("dmesg"), "the damage was not noticed, so this shows nothing")
        check(j["files"] == 20 and j["failed"] == 1 and "broken" in told["text"], f"damaged: {j} {told}")
        n.pull_stick(at)


def sector_of(image, folder):
    """The sector in the middle of a folder on FAT, and the one in its table that has the chain of this folder"""
    b = open(image, "rb").read(512)
    per, reserved, tables, size = b[13], int.from_bytes(b[14:16], "little"), b[16], int.from_bytes(b[36:40], "little")
    out = subprocess.run(["mshowfat", "-i", image, "::" + folder], capture_output=True, text=True, check=True).stdout
    clusters = [c for a, z in re.findall(r"<(\d+)(?:-(\d+))?>", out) for c in range(int(a), int(z or a) + 1)]
    return reserved + tables * size + (clusters[len(clusters) // 2] - 2) * per, reserved + clusters[0] * 4 // 512


@test("USB sticks: bad spots in folders and tables of FAT, exFAT and NTFS, which these do not report, and pulled out while it counts")
def usb_silent(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(f"{d}/DCIM")
    for i in range(300):
        rnd_file(f"{d}/DCIM/a picture with a long name {i:03}.jpg", 700 + i, i)
    rnd_file(f"{d}/A film.bin", 3 << 20, 1000)  # before the folder, so that this has its chain in another sector of the table than the top
    flat = os.path.join(n.work, "flat")
    os.makedirs(flat)
    for i in range(150):
        rnd_file(f"{flat}/a file with a long name {i:03}.jpg", 700 + i, i)
    fat, exfat, ntfs = (stick_image(n, k, f, k) for k, f in (("vfat", d), ("exfat", d), ("ntfs", flat)))
    raw = open(ntfs, "rb").read()
    index = [m.start() // 512 for m in re.finditer(b"INDX", raw) if m.start() % 4096 == 0 and "a file with".encode("utf-16-le") in raw[m.start():m.start() + 4096]]
    check(len(index) > 2, f"no folder found on NTFS: {index}")
    del raw
    folder, table = sector_of(fat, "DCIM")
    start = int.from_bytes(open(fat, "rb").read(16)[14:], "little")  # of the table: with this one it cannot even be opened
    check(table > start, f"the chain of the folder is in the first sector of the table: {table}")
    first, much = n.folders[exfat]["DCIM"]
    lost = {}
    for name, image, files, bad in (("VFAT", fat, d, folder), ("VFAT", fat, d, table), ("VFAT", fat, d, start), ("EXFAT", exfat, d, first + much // 4), ("NTFS", ntfs, flat, index[len(index) // 2])):
        what = f"{name}, sector {bad} is bad"
        at, j, told = usb_after(n, lambda: n.plug_stick(image, bad=bad), 600)
        missing = usb_honest(n, name, files, told, what)
        check(not told["ok"], f"{what}: {j} {told}")
        lost[what] = f"{missing} missing, {told['text'][:200]}"
        n.pull_stick(at)
        # The same stick without the bad spot, and then with it once more: now the NAS has everything, but nobody can know that
        at, j, told = usb_after(n, lambda: n.plug_stick(image))
        check(told["ok"] and usb_honest(n, name, files, told, name) == 0, f"{name}, good again: {j} {told}")
        n.pull_stick(at)
        at, j, told = usb_after(n, lambda: n.plug_stick(image, bad=bad), 600)
        check(not told["ok"] and "Nothing new" not in told["text"][:11], f"{what}, a known one: {j} {told}")
        n.pull_stick(at)
        n.sh(f"rm -rf '{COPIES}/{name}'")
    for what, x in lost.items():
        note(what, x)
    # Pulled out while it still looks for what is new
    for i in range(3000):
        os.makedirs(f"{flat}/{i // 300}", exist_ok=True)
        open(f"{flat}/{i // 300}/{i}", "w").write(f"{i}")
    p = stick_image(n, "count", flat, "vfat", mb=100)
    at, j, told = usb_after(n, lambda: n.plug_stick(p), 900)
    check(told["ok"] and usb_honest(n, "COUNT", flat, told, "3150 files") == 0, f"{j} {told}")
    n.pull_stick(at)
    rnd_file(f"{flat}/9/the new one", 5000, 5)
    subprocess.run(["mcopy", "-m", "-i", p, f"{flat}/9/the new one", "::9/"], check=True, env=dict(os.environ, TZ="UTC0"))
    for wait in (0, 0.7, 1.5, 3):
        def pulled():
            at = n.plug_stick(p)
            check(n.wait(lambda: usb_state(n).get("state") == "counting", 60, 0.05), "it does not count")
            time.sleep(wait)
            n.pull_stick(at)
        n.sh("rm -f /run/feather/usb.json")
        _, j, told = usb_after(n, pulled)
        missing = usb_honest(n, "COUNT", flat, told, f"pulled out {wait} s after it began to count")
        note(f"Pulled out {wait} s after it began to count", f"{missing} missing, {told['text'][:80]}")
        if not missing:
            break


@test("USB sticks: not removed safely from the computer, clocks that were never set, two cards that look the same")
def usb_doubt(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(d)
    rnd_file(f"{d}/thesis.txt", 5000, 1)
    rnd_file(f"{d}/b.bin", 200000, 2)
    images = {k: stick_image(n, k, d, k) for k in ("vfat", "exfat", "ntfs", "ext4")}

    def patch(p, at, value):
        with open(p, "r+b") as f:
            f.seek(at)
            f.write(value)
    raw = open(images["ntfs"], "rb").read()
    word = lambda at, size=2: int.from_bytes(raw[at:at + size], "little")
    volume = word(48, 8) * word(11) * raw[13] + 3 * 1024
    info = next(i for i in range(volume + word(volume + 20), volume + 1000, 8) if word(i, 4) == 0x70)
    flags = {"vfat": 65, "exfat": 106, "ntfs": info + word(info + 20) + 10}
    before = {}
    for kind, at in flags.items():
        before[kind] = raw[at:at + 1] if kind == "ntfs" else b"\0"
        patch(images[kind], at, b"\2" if kind == "exfat" else b"\1")
    subprocess.run(["debugfs", "-w", "-R", "feature needs_recovery", images["ext4"]], check=True, capture_output=True)
    for kind, p in images.items():
        name = kind.upper()
        at, j, told = usb_after(n, lambda: n.plug_stick(p))
        missing = usb_honest(n, name, d, told, kind)
        check(not told["ok"] and f"{name} was not removed safely" in told["text"] and "eject it there" in told["text"], f"{kind}: {j} {told}")
        check(missing == (2 if kind == "ext4" else 0), f"{kind}: {missing} files are missing")
        n.pull_stick(at)
        # The computer has put it in order
        if kind == "ext4":
            subprocess.run(["debugfs", "-w", "-R", "feature -needs_recovery", p], check=True, capture_output=True)
        else:
            patch(p, flags[kind], before[kind])
        at, j, told = usb_after(n, lambda: n.plug_stick(p))
        check(told["ok"] and usb_honest(n, name, d, told, kind) == 0, f"{kind}, in order again: {j} {told}")
        n.pull_stick(at)
    # A recorder without a clock, and a container that keeps its time
    r = os.path.join(n.work, "rec")
    os.makedirs(r)

    def record(name, seed, when):
        rnd_file(f"{r}/{name}", 300000, seed)
        os.utime(f"{r}/{name}", (when, when))
    record("REC001.WAV", 1, 315532800)
    record("vera.hc", 2, 1_700_000_000)
    at, j, told = usb_after(n, lambda: n.plug_stick(stick_image(n, "recorder", r, "vfat", uuid="12345678")))
    check(told["ok"], f"{told}")
    n.pull_stick(at)
    old = sha(f"{r}/REC001.WAV")
    record("REC001.WAV", 3, 315532800)
    record("vera.hc", 4, 1_700_000_000)
    p = stick_image(n, "recorder", r, "vfat", uuid="12345678")
    at, j, told = usb_after(n, lambda: n.plug_stick(p))
    check(j["changed"] == 1 and n.sh(f"sha256sum < '{COPIES}/RECORDER/Files/REC001.WAV'").startswith(sha(f"{r}/REC001.WAV")), f"the second recording: {j} {told}")
    check(n.sh(f"cat '{COPIES}/RECORDER/Older versions/'*/REC001.WAV | sha256sum").startswith(old), "the first recording is gone")
    _, j, told = usb_after(n, lambda: n.sh(PACK + "button-copy"))
    check(told["ok"] and j["changed"] == 1 and usb_honest(n, "RECORDER", r, told, "with the button") == 0, f"the button does not compare everything: {j} {told}")
    n.pull_stick(at)
    # Two cards in one reader, copies of each other, then with other files of the same size and time
    for i, seed in enumerate((5, 6)):
        record("same.jpg", seed, 1_700_000_000)
        record("REC001.WAV", 7, 1_700_000_000)
        p = stick_image(n, f"card{i}", r, "vfat", label="CARD", uuid="87654321")
        at, j, told = usb_after(n, lambda: n.plug_reader(p))
        check(told["ok"] and usb_honest(n, "CARD", r, told, f"card {i + 1}") == 0, f"card {i + 1}: {j} {told}")
        n.pull_stick(at)
    check(j["changed"] == 1 and n.sh(f"ls '{COPIES}/CARD/Older versions/'*") == "same.jpg", f"the file of the first card is gone: {j}")


@test("USB card reader: cards that come and go while it is plugged in, and one that is changed in the middle of a copy")
def usb_cards(s):
    n = usb_nas(s, s.mirror())
    folders, cards = [], []
    for i in range(3):
        d = os.path.join(n.work, f"cards{i}")
        os.makedirs(d)
        for k in range(1 + 7 * (i == 1)):
            rnd_file(f"{d}/{i}-{k}.bin", (12 << 20) if i == 1 else 50000, 10 * i + k)
        folders.append(d)
        cards.append(stick_image(n, f"card{i}", d, "vfat", mb=48 + 80 * (i == 1), uuid=f"0000000{i + 1}"))
    reader, j, told = usb_after(n, lambda: n.plug_reader(cards[0]))
    check(told["ok"] and usb_honest(n, "CARD0", folders[0], told, "the first card") == 0, f"{j} {told}")
    # Taken out: nothing to say, no beep
    n.sh("rm -f /run/feather/usb-last.json")
    began = time.time()
    n.card(reader)
    check(n.wait(lambda: n.sh(PACK + "usb-sticks") == "", 30), "the card is still there")
    n.rest(12)
    check(usb_told(n) is None and "beep-long" not in n.pic.since(began), f"a card that was taken out: {usb_told(n)}")
    # Another one, of another size
    _, j, told = usb_after(n, lambda: n.card(reader, cards[2]))
    check(told["ok"] and usb_honest(n, "CARD2", folders[2], told, "the card that came later") == 0, f"{j} {told}")

    # Changed while it is copied, so quickly that the reader never looks empty. The NAS looks at the card that is in now by itself, perhaps only two
    # seconds after it has said something about the other one. So it writes down there what the page says, one after the other
    def change():
        n.sh(": > /tmp/listen; (o=; while [ -e /tmp/listen ]; do l=; read -r l < /run/feather/usb-last.json; [ \"$l\" = \"$o\" ] || echo \"$l\"; o=$l; sleep 0.2; done) "
             "> /tmp/said 2> /dev/null < /dev/null &")
        n.card(reader, cards[1])
        hold_at(n, 0.2)
        n.card(reader, cards[0])
    _, j, told = usb_after(n, change)
    told = json.loads(n.sh("rm /tmp/listen; head -n 1 /tmp/said"))
    missing = usb_honest(n, "CARD1", folders[1], told, "changed in the middle")
    check(missing and not told["ok"], f"changed in the middle: {missing} {j} {told}")
    # The first card is in the reader now, so the NAS looks at that by itself, and says so by its name
    check(n.wait(lambda: "CARD0" in usb_told(n)["text"], 60), f"the card that is in now was not looked at: {usb_told(n)}")
    check(usb_told(n)["ok"] and n.wait(lambda: n.pic.last("usb") == "usb-off", 20), f"the card that is in now: {usb_told(n)}")
    _, j, told = usb_after(n, lambda: n.card(reader, cards[1]))
    check(told["ok"] and usb_honest(n, "CARD1", folders[1], told, "once more") == 0, f"{j} {told}")
    check(set(n.sh(f"find '{COPIES}/CARD1/Files' -type f | sed 's/.*[/]//'").split()) == set(os.listdir(folders[1])), "files of another card in this folder")
    n.pull_stick(reader)


@test("USB sticks: power cuts while files are replaced, and the disks lose a part of what they had in their caches")
def usb_cuts(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(d)
    names = [f"{i}.bin" for i in range(44)]
    size = lambda i: 4 << 20 if i % 11 == 0 else 90000 + i
    versions = {f: [rnd_file(f"{d}/{f}", size(i), i)] for i, f in enumerate(names)}
    p = stick_image(n, "cuts", d, mb=100, uuid="11111111-2222-4333-8444-555555555555")
    at, j, told = usb_after(n, lambda: n.plug_stick(p))
    check(told["ok"] and j["files"] == 44, f"{j} {told}")
    n.sh("sync")
    n.reboot()
    chance, losses = random.Random(11), []
    for turn in range(4):
        for i, f in enumerate(names):
            versions[f].append(rnd_file(f"{d}/{f}", size(i) + turn + 1, 100 * (turn + 1) + i))
        p = stick_image(n, "cuts", d, mb=100, uuid="11111111-2222-4333-8444-555555555555")
        n.usb = []
        s.again([s.a, s.b], odd="cache")
        n.plug_stick(p)
        check(n.wait(lambda: usb_state(n).get("state") == "copying", 200, 0.05), f"nothing is copied: {usb_state(n)}")
        time.sleep(chance.random() * 3)
        losses.append(n.cut_power(turn))
        n.usb = [p]
        s.boot([s.a, s.b])
        s.up()
        check(n.wait(lambda: usb_told(n), 300), f"not copied after the power cut: {usb_state(n)}")
        told = usb_told(n)
        check(told["ok"] and usb_honest(n, "CUTS", d, told, f"cut {turn + 1}") == 0, f"cut {turn + 1}: {told}")
        there = set(re.findall(r"^[0-9a-f]{64}", n.sh(f"find '{COPIES}/CUTS' -type f -exec sha256sum {{}} +", seconds=300), re.M))
        gone = [(f, k) for f, all_of_it in versions.items() for k, h in enumerate(all_of_it) if h not in there]
        check(not gone, f"cut {turn + 1}: versions are gone: {gone[:5]}")
        strange = there - {h for v in versions.values() for h in v}
        check(not strange, f"cut {turn + 1}: {len(strange)} files with content that never was on the stick")
        n.reboot()
    n.usb = []
    note("Power cuts while 44 files are replaced: pieces of 4 KB lost, of those not flushed", ", ".join(f"{a} of {b}" for a, b in losses))
    s.again([s.a, s.b])


def folder_blocks(image, folder):
    """-> size of a block, the blocks of this folder on ext"""
    out = subprocess.run(["debugfs", "-R", f"blocks {folder}", image], capture_output=True, text=True, check=True).stdout.split()
    size = re.search(r"Block size:\s+(\d+)", subprocess.run(["dumpe2fs", "-h", image], capture_output=True, text=True, check=True).stdout).group(1)
    return int(size), [int(b) for b in out]


def ntfs_remains(image):
    """Gives a FAT32 stick without "-s" of 200 MB and more the marks of NTFS, and there a list of two entries whose lengths are wrong"""
    with open(image, "r+b") as f:
        b = f.read(512)
        cluster = b[13] * struct.unpack_from("<H", b, 11)[0]
        mft = struct.unpack_from("<Q", b, 48)[0] * cluster  # FAT32 has other numbers there, and they stay
        check(mft + 4096 <= os.path.getsize(image), f"the stick ends before {mft}")
        f.seek(3)
        f.write(b"NTFS    ")
        f.seek(64)
        f.write(b"\xf6")  # 1024 bytes each
        f.seek(mft + 3 * 1024)
        f.write((b"FILE" + struct.pack("<HH", 48, 3) + bytes(12) + struct.pack("<H", 56)).ljust(56, b"\0") + struct.pack("<II16xII", 0x10, 24, 0x30, (1 << 32) - 24))


@test("USB sticks with a damaged file system: what the kernel says once is not forgotten, and a spot that can be read the second time is no damage")
def usb_damaged(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(f"{d}/DCIM")
    for i in range(400):
        rnd_file(f"{d}/DCIM/a picture with a long name {i:03}.jpg", 700 + i, i)
    crowd = os.path.join(n.work, "crowd")
    for k in range(12):
        os.makedirs(f"{crowd}/{k}")
        for i in range(60):
            rnd_file(f"{crowd}/{k}/a picture with a long name {i:03}.jpg", 300 + i, 100 * k + i)

    def hurt(image, folder, how):
        size, blocks = folder_blocks(image, folder)
        with open(image, "r+b") as f:
            f.seek(blocks[len(blocks) // 2] * size)
            b = bytearray(f.read(size))
            if how == "zeros":
                b[:] = bytes(size)
            if how == "half":
                b[size // 2:] = bytes(size - size // 2)
            if how == "bit":
                b[size // 2] ^= 4
            f.seek(blocks[len(blocks) // 2] * size)
            f.write(b)
    seen = []
    # An index as Linux makes it: "e2fsck -D" writes the folders anew with one
    for name, files, kind, more, index, how, folders in s.cases((
            ("EXT3", d, "ext3", (), False, "zeros", ["/DCIM"]), ("EXT3X", d, "ext3", (), True, "zeros", ["/DCIM"]),
            ("NOSUM", d, "ext4", ("-O", "^metadata_csum"), False, "half", ["/DCIM"]), ("NOSUMX", d, "ext4", ("-O", "^metadata_csum"), True, "half", ["/DCIM"]),
            ("FLIP", d, "ext4", (), False, "bit", ["/DCIM"]), ("CROWD", crowd, "ext4", (), False, "bit", [f"/{k}" for k in range(12)])), lambda x: x[0]):
        p = stick_image(n, name.lower(), files, kind, more=more)
        if index:
            subprocess.run(["e2fsck", "-fyD", p], capture_output=True)
        good = p + ".good"
        shutil.copy(p, good)
        for f in folders:
            hurt(p, f, how)
        for turn in ("new", "known", "known, everything compared"):
            n.sh("dmesg -c > /dev/null")
            at, j, told = usb_after(n, lambda: n.plug_stick(p, serial=name), 600)
            if "compared" in turn:
                _, j, told = usb_after(n, lambda: n.sh(PACK + "button-copy"), 600)
            missing = usb_honest(n, name, files, told, f"{name}, {turn}")
            check(missing, f"{name}: nothing is missing, so this shows nothing")
            check("EXT4-fs" in n.sh("dmesg"), f"{name}, {turn}: the kernel has said nothing")
            check(not told["ok"] and "Nothing new" not in told["text"], f"{name}, {turn}: {j} {told}")
            n.pull_stick(at)
        seen.append(f"{name} {missing} missing")
        # The computer has repaired it: then all is well, nothing is left of the doubt
        at, j, told = usb_after(n, lambda: n.plug_stick(good, serial=name), 600)
        check(told["ok"] and usb_honest(n, name, files, told, f"{name}, repaired") == 0, f"{name}, repaired: {j} {told}")
        n.pull_stick(at)
        n.sh(f"rm -rf '{COPIES}/{name}'")
    note("Damaged file systems that were not called complete", ", ".join(seen))
    # A spot in a folder on FAT that cannot be read the first time only
    if s.case("ONCE"):
        p = stick_image(n, "once", d, "vfat")
        at, j, told = usb_after(n, lambda: n.plug_stick(p, bad=sector_of(p, "DCIM")[0], times=6), 600)
        check("I/O error, dev" in n.sh("dmesg"), "the spot could be read at once, so this shows nothing")
        check(usb_honest(n, "ONCE", d, told, "readable the second time") == 0 and told["ok"], f"readable the second time: {j} {told}")
        n.pull_stick(at)
    # FAT with damaged remains of NTFS: whatever looks at them comes to an end, and the next stick is copied as well
    if s.case("REMAINS"):
        few = os.path.join(n.work, "few")
        os.makedirs(few)
        for i in range(5):
            rnd_file(f"{few}/picture {i}.jpg", 30000 + i, 500 + i)
        for name, mb in (("QEMU HARDDISK", 220), ("AFTER", 48)):  # the first one shows no name of its own
            p = stick_image(n, f"remains{mb}", few, "vfat", mb=mb, label="AFTER")
            if mb == 220:
                ntfs_remains(p)
            at, j, told = usb_after(n, lambda: n.plug_stick(p, serial=name), 300)
            check(usb_honest(n, name, few, told, name) == 0, f"{name}: {j} {told}")
            n.pull_stick(at)


@test("Two USB sticks at once, and two partitions of one: what is wrong with one of them does not concern the other one")
def usb_two(s):
    n = usb_nas(s, s.mirror())
    d = {}
    for name, much, size in (("first", 6, 12 << 20), ("second", 20, 40000)):
        d[name] = os.path.join(n.work, name)
        os.makedirs(f"{d[name]}/DCIM")
        for i in range(much):
            rnd_file(f"{d[name]}/DCIM/{i}.bin", size, 100 * len(name) + i)
        rnd_file(f"{d[name]}/A film.bin", 100000, len(name))  # between the top and the folder: a bad spot in one is not in the same 4 KB as the other
    first, second = stick_image(n, "firsts", d["first"], "vfat", mb=100), stick_image(n, "seconds", d["second"], "vfat")

    def together(order, then=None, **k):
        """Both at once: the copy only begins when the second one is there"""
        n.sh("echo button > /etc/feather/usb")
        at = {}
        for p in order:
            at[p] = n.plug_stick(p, serial="A" if p == first else "B", **(k if p == first else {}))
            check(n.wait(lambda: len(n.sh(PACK + "usb-sticks").split()) == len(at), 30), "the stick is not there")
        n.sh("echo plugged > /etc/feather/usb; (" + PACK + "usb-plugged > /dev/null 2>&1 &)")
        if then:
            then(at)
        return at
    for order in ((first, second), (second, first)):
        def pull(at):
            check(n.wait(lambda: n.ssh(f"ls '{COPIES}/FIRSTS/Files/DCIM' 2> /dev/null") or (usb_state(n).get("bytes") or 0) > 9 << 20, 200, 0.1), f"nothing is copied: {usb_state(n)}")
            n.pull_stick(at[first])
        at, j, told = usb_after(n, lambda: together(order, pull), 600)
        check(usb_honest(n, "SECONDS", d["second"], {"ok": True}, "the one that stayed") == 0, f"the one that stayed: {j} {told}")
        check(not told["ok"] and "FIRSTS was pulled out too early" in told["text"] and "SECONDS was" not in told["text"], f"{j} {told}")
        n.pull_stick(at[second])
        # Now the rest of the first one, alone
        again, j, told = usb_after(n, lambda: n.plug_stick(first, serial="A"), 600)
        check(told["ok"] and usb_honest(n, "FIRSTS", d["first"], told, "the rest") == 0, f"{j} {told}")
        n.pull_stick(again)
        n.sh(f"rm -rf '{COPIES}/FIRSTS' '{COPIES}/SECONDS'")
        # One with a bad spot in a folder
        at, j, told = usb_after(n, lambda: together(order, bad=sector_of(first, "DCIM")[0]), 600)
        check(usb_honest(n, "SECONDS", d["second"], {"ok": True}, "the good one") == 0, f"the good one: {j} {told}")
        check(not told["ok"] and "Not everything on FIRSTS" in told["text"] and "SECONDS could" not in told["text"], f"{j} {told}")
        n.pull_stick(at[first])
        n.pull_stick(at[second])
        n.sh(f"rm -rf '{COPIES}/FIRSTS' '{COPIES}/SECONDS'")
    # Two partitions: one is good, the first sector of the other one is damaged. Its size says nothing about what was in it
    data = open(second, "rb").read()
    torn = b"\xff" * 512 + data[512:]
    for good, bad in ((1, 2), (2, 1)):
        image = os.path.join(n.work, "both.usb")
        with open(image, "wb") as f:
            f.truncate(100 << 20)
        subprocess.run(["sfdisk", "-q", image], input=f"label: dos\nstart={2048}, size={2048 * 48}, type=c\nstart={2048 * 49}, size={2048 * 48}, type=c\n", text=True, check=True)
        with open(image, "r+b") as f:
            for k in (1, 2):
                f.seek((1 if k == 1 else 49) << 20)
                f.write(data if k == good else torn)
        at, j, told = usb_after(n, lambda: n.plug_stick(image, serial=f"BOTH{good}"))
        check(not told["ok"] and f"Partition {bad} of" in told["text"], f"partition {bad} is damaged: {j} {told}")
        check(usb_honest(n, "SECONDS", d["second"], {"ok": True}, "the good partition") == 0, f"the good partition: {j} {told}")
        n.pull_stick(at)
        n.sh(f"rm -rf '{COPIES}/SECONDS'")


@test("USB sticks: somebody works with the copy while it is compared, a card that cannot be closed, small partitions that cannot be read")
def usb_around(s):
    n = usb_nas(s, s.mirror())
    # Written into while it is compared
    d = os.path.join(n.work, "work")
    os.makedirs(d)
    rnd_file(f"{d}/base.db", 150 << 20, 1)
    p = stick_image(n, "work", d, mb=200)
    at, j, told = usb_after(n, lambda: n.plug_stick(p), 600)
    check(told["ok"] and j["files"] == 1, f"{j} {told}")
    n.pull_stick(at)
    base = f"'{COPIES}/WORK/Files/base.db'"
    n.sh(f"touch {base}")

    def write():
        n.plug_stick(p)
        hold = n.wait(lambda: usb_state(n).get("state") == "copying", 120, 0.05)
        check(hold, "it does not compare")
        n.sh(f"printf 'written by anna' | dd of={base} conv=notrunc bs=15 2> /dev/null")
        check(usb_told(n) is None, "it was done before anybody could write, so this shows nothing")
        return f"stick{n.sticks}"
    at, j, told = usb_after(n, write, 900)
    check(told["ok"] and j["changed"] == 1 and usb_honest(n, "WORK", d, told, "written into meanwhile") == 0, f"written into meanwhile: {j} {told}")
    check(n.sh(f"head -c 15 '{COPIES}/WORK/Older versions/'*/base.db") == "written by anna", "what somebody has written is gone")
    n.pull_stick(at)
    n.sh(f"rm -rf '{COPIES}/WORK'")
    # The top folder of a card is damaged. The next cards in this reader are good
    flat = os.path.join(n.work, "flat")
    os.makedirs(flat)
    for i in range(150):
        rnd_file(f"{flat}/a file with a long name {i:03}.jpg", 700 + i, i)
    bad, good, fat = stick_image(n, "bad", flat, "ntfs"), stick_image(n, "good", flat, "ntfs"), stick_image(n, "fat", flat, "vfat")
    with open(good, "r+b") as f:  # made in the same second, both have the same serial number, and then they are one stick for the NAS
        f.seek(72)
        f.write(b"\1\2\3\4\5\6\7\x08")
    raw = open(bad, "rb").read()
    index = [m.start() for m in re.finditer(b"INDX", raw) if m.start() % 4096 == 0 and "a file with".encode("utf-16-le") in raw[m.start():m.start() + 4096]]
    with open(bad, "r+b") as f:
        f.seek(index[len(index) // 2])
        f.write(bytes(4096))
    del raw
    reader, j, told = usb_after(n, lambda: n.plug_reader(bad), 600)
    check(not told["ok"] and usb_honest(n, "BAD", flat, told, "damaged top folder") > 0, f"damaged top folder: {j} {told}")
    for name, card in (("FAT", fat), ("GOOD", good)):
        _, j, told = usb_after(n, lambda: n.card(reader, card), 600)
        check(told["ok"] and usb_honest(n, name, flat, told, f"{name} after the damaged card") == 0, f"{name} after the damaged card: {j} {told}")
    n.pull_stick(reader)
    # Partitions. Each: its kind, MB, what is in it
    small = os.path.join(n.work, "small")
    os.makedirs(small)
    rnd_file(f"{small}/x", 5000, 1)
    windows, luks, linux = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7", "CA7D7CCB-63ED-4C53-861C-1742536059CC", "0FC63DAF-8483-4772-8E79-3D69D8477DE4"
    fat = open(stick_image(n, "pa", small, "vfat"), "rb").read()
    noise = random.Random(1).randbytes(2 << 20)
    for what, parts, named in (
            ("from Windows", [("E3C9E316-0B5C-4DB8-817D-F92DF00215AE", 16, noise), (windows, 48, fat)], None),
            ("from a Mac", [("C12A7328-F81F-11D2-BA4B-00A0C93EC93B", 100, noise), (windows, 48, fat), ("426F6F74-0000-11AA-AA11-00306543ECAC", 100, noise)], None),
            ("from Linux", [("21686148-6449-6E6F-744E-656564454649", 1, noise[:1 << 20]), (windows, 48, fat), ("0657FD6D-A4AB-43C4-84E5-0933C84B4F4F", 100, noise)], None),
            ("empty", [(windows, 48, fat), (linux, 100, b"")], None),
            ("encrypted", [(windows, 48, fat), (luks, 200, b"LUKS\xba\xbe\0\2" + noise)], "partition 2")):
        image = os.path.join(n.work, "table.usb")
        with open(image, "wb") as f:
            f.truncate(300 << 20)
        starts = [1 + sum(m for _, m, _ in parts[:i]) for i in range(len(parts))]
        subprocess.run(["sfdisk", "-q", image], input="label: gpt\n" + "".join(f"start={2048 * a}, size={2048 * m}, type={k}\n" for a, (k, m, _) in zip(starts, parts)), text=True, check=True)
        with open(image, "r+b") as f:
            for a, (_, _, content) in zip(starts, parts):
                f.seek(a << 20)
                f.write(content)
        at, j, told = usb_after(n, lambda: n.plug_stick(image, serial="TABLE"))
        check(told["ok"] is (named is None) and (named or "") in told["text"].lower(), f"{what}: {j} {told}")
        n.pull_stick(at)


@test("USB sticks: a press of the copy button is never lost, whatever the NAS is doing just then")
def usb_press(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "vera")
    os.makedirs(d)
    rnd_file(f"{d}/vault.hc", 3 << 20, 1)
    old = sha(f"{d}/vault.hc")
    at, j, told = usb_after(n, lambda: n.plug_stick(stick_image(n, "vera", d, "vfat", mb=200, uuid="12345678")))
    check(told["ok"] and usb_honest(n, "VERA", d, told, "new") == 0, f"{j} {told}")
    n.pull_stick(at)
    # An encrypted container: other content, the same size and time. And something new, so that the copy takes a while
    when = os.stat(f"{d}/vault.hc").st_mtime_ns
    rnd_file(f"{d}/vault.hc", 3 << 20, 2)
    os.utime(f"{d}/vault.hc", ns=(when, when))
    rnd_file(f"{d}/film.bin", 100 << 20, 3)
    p = stick_image(n, "vera", d, "vfat", mb=200, uuid="12345678")

    def in_the_middle():
        at = n.plug_stick(p)
        hold_at(n, 0.05)
        n.sh(PACK + "button-copy; " + PACK + "button-copy")
        check(usb_told(n) is None, "it was done before the button was pressed, so this shows nothing")
        return at
    began = time.time()
    at, j, told = usb_after(n, in_the_middle, 900)
    check(told["ok"] and j["changed"] + j["same"] >= 1 and usb_honest(n, "VERA", d, told, "pressed in the middle") == 0, f"pressed in the middle: {j} {told}")
    check(n.sh(f"cat '{COPIES}/VERA/Older versions/'*/vault.hc | sha256sum").split()[0] == old, "the old version is gone")
    n.rest(35)  # one press is one copy, also for the service that looks every half minute
    beeps = [b for b in n.pic.since(began) if b.startswith("beep")]
    check(beeps == ["beep-short"], f"one press, one beep: {beeps}")
    check(n.sh("ls /run/feather | grep usb-press$ || true") == "", "the press is still waiting")
    # While the page does something else
    n.sh("rm -f /run/feather/usb-last.json; (flock 9; sleep 15) 9> /run/feather/job.lock > /dev/null 2>&1 &")
    check(n.wait(lambda: n.ssh("flock -n /run/feather/job.lock true || echo busy") == "busy", 10), "nothing else is running, so this shows nothing")
    n.sh(PACK + "button-copy")
    check(usb_told(n) is None, "it did not wait")
    check(n.wait(lambda: usb_told(n), 300), "the press is lost, because something else was running")
    check(usb_told(n)["ok"] and "Nothing new on VERA" in usb_told(n)["text"], f"{usb_told(n)}")
    n.pull_stick(at)
    # Two sticks. The button is pressed, and then the one that is being copied is pulled out: the good news about the other one is not all
    two = os.path.join(n.work, "two")
    os.makedirs(two)
    rnd_file(f"{two}/b.bin", 50000, 5)
    other, j, told = usb_after(n, lambda: n.plug_stick(stick_image(n, "two", two, "vfat"), serial="TWO"))
    check(told["ok"], f"{j} {told}")
    n.sh(f"rm -rf '{COPIES}/VERA' /run/feather/usb-last.json")
    began = time.time()
    n.pull_stick(in_the_middle())
    check(n.wait(lambda: "TWO" in (usb_told(n) or {}).get("text", ""), 200), f"the press is lost: {usb_told(n)}")
    told = usb_told(n)
    check(not told["ok"] and "VERA was pulled out too early" in told["text"] and told["text"].endswith("Do not empty the stick yet."), f"pulled out after the press: {told}")
    check(n.wait(lambda: n.pic.last("usb") == "usb-off", 20) and "beep-short" not in n.pic.since(began), f"a good beep: {n.pic.since(began)}")
    n.pull_stick(other)
    # The second pass dies before it has said a word. What the first one has said is no answer to the press
    n.sh(f"rm -rf '{COPIES}/VERA'; mv {PACK}feather-tool {PACK}feather-tool.real; cat > {PACK}feather-tool; chmod 755 {PACK}feather-tool",
         data=f'#!/bin/sh\n[ "$1" != copy ] || [ ! -e /run/feather/usb-press-done ] || exit 137\nexec {PACK}feather-tool.real "$@"\n'.encode())
    at, j, told = usb_after(n, in_the_middle, 900)
    check(n.sh("ls /run/feather | grep usb-press-done || true"), "there was no second pass, so this shows nothing")
    check(not told["ok"] and "Do not empty" in told["text"], f"the second pass has died: {j} {told}")
    n.pull_stick(at)


@test("USB sticks: the folder of a stick is deleted on the page while it is copied")
def usb_moved(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "kings")
    os.makedirs(d)
    for i in range(30):
        rnd_file(f"{d}/{i}.bin", 3 << 20, i)
    p = stick_image(n, "kings", d, "vfat", mb=150)
    n.sh("mkdir -p '/srv/data/Our bin'")
    for to, ok in (("/srv/data/Our bin/KINGS", False), (f"{COPIES}/Another name", True)):
        def move():
            at = n.plug_stick(p)
            hold_at(n, 0.15)
            n.sh(f"mv '{COPIES}/KINGS' '{to}'")
            check(usb_told(n) is None, "it was done before, so this shows nothing")
            return at
        at, j, told = usb_after(n, move, 600)
        check(told["ok"] is ok and ("moved to the recycle bin" in told["text"]) is not ok, f"{to}: {j} {told}")
        n.pull_stick(at)
    check(usb_honest(n, "Another name", d, {"ok": True}, "with another name") == 0, "renamed while it was copied")


@test("USB sticks: if the folder for the copies cannot be made, that is said once, with the long beep")
def usb_refused(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "stick")
    os.makedirs(d)
    rnd_file(f"{d}/a.bin", 50000, 1)
    p = stick_image(n, "refused", d, "vfat")
    n.sh(PACK + "feather-ctl share add 'usb copies'")
    at, _, told = usb_after(n, lambda: n.plug_stick(p))
    check(not told["ok"] and "There is already a folder with that name." in told["text"] and told["text"].endswith("Do not empty the stick yet."), f"{told}")
    check(n.wait(lambda: "beep-long" in n.lit + n.pic.since(n.began), 20), f"no beep: {n.lit}")
    # Not again and again
    n.sh("rm -f /run/feather/usb-last.json")
    began = time.time()
    n.rest(35)
    check(usb_told(n) is None and "beep-long" not in n.pic.since(began), f"it tries again: {usb_told(n)} {n.pic.since(began)}")
    # The button does, and so does plugging it in again
    began = time.time()
    _, _, told = usb_after(n, lambda: n.sh(PACK + "button-copy || true"))
    check(not told["ok"] and "already a folder" in told["text"], f"with the button: {told}")
    check(n.wait(lambda: "beep-long" in n.pic.since(began), 20) and "usb-8hz" in n.pic.since(began), f"no beep or no light for the button: {n.pic.since(began)}")
    n.pull_stick(at)
    n.sh(PACK + "feather-ctl share rename 'usb copies' other")
    # Somebody has written lines into the kernel's log that get very long when they are read
    n.sh("y=$(head -c 900 /dev/zero | tr '\\0' '\\377'); for i in 1 2 3 4 5 6 7 8; do echo \"$y\" > /dev/kmsg; done")
    for what in ("with room for the folder", "once more"):
        at, j, told = usb_after(n, lambda: n.plug_stick(p))
        check(told["ok"] and usb_honest(n, "REFUSED", d, told, what) == 0, f"{what}: {j} {told}")
        n.pull_stick(at)


@test("USB sticks: a partition that the kernel leaves out, because the list of them is damaged, is not forgotten")
def usb_parts(s):
    n = usb_nas(s, s.mirror())
    d, content = {}, {}
    for i, name in enumerate(("ONE", "TWO", "THREE")):
        d[name] = os.path.join(n.work, name.lower())
        os.makedirs(d[name])
        for k in range(3 + 5 * i):
            rnd_file(f"{d[name]}/{k}.bin", 9000 + k, 100 * i + k)
        content[name] = open(stick_image(n, name.lower() + "-part", d[name], "vfat", label=name), "rb").read()
    image = os.path.join(n.work, "parts.usb")
    M = 2048

    def make(table, at):
        with open(image, "wb") as f:
            f.truncate(200 << 20)
        subprocess.run(["sfdisk", "-q", image], input=table, text=True, check=True)
        with open(image, "r+b") as f:
            for name, start in at.items():
                f.seek(start * 512)
                f.write(content[name])
    # One, and an extended one with two in it. Their links are at 60 MB and at 110 MB
    dos = f"label: dos\n1 : start={M}, size={48 * M}, type=c\n2 : start={60 * M}, size={130 * M}, type=5\n5 : start={61 * M}, size={48 * M}, type=c\n6 : start={111 * M}, size={48 * M}, type=c\n"
    gpt = "label: gpt\n" + "".join(f"start={a * M}, size={48 * M}, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\n" for a in (1, 61, 111))
    over = f"label: dos\n1 : start={M}, size={100 * M}, type=c\n"
    three = "label: dos\n" + "".join(f"start={a * M}, size={48 * M}, type=c\n" for a in (1, 61, 111))
    flipped = f"label: dos\n1 : start={M}, size={48 * M}, type=b\n2 : start={61 * M}, size={48 * M}, type=f\n3 : start={111 * M}, size={48 * M}, type=b\n"
    where = {"ONE": M, "TWO": 61 * M, "THREE": 111 * M}
    make(dos, where)
    raw = open(image, "rb").read()
    links = [k for k in range(60 * M, 111 * M) if raw[k * 512 + 510:k * 512 + 512] == b"\x55\xaa" and k != 61 * M and any(raw[k * 512 + 446:k * 512 + 510]) and not any(raw[k * 512:k * 512 + 446])]
    del raw
    check(len(links) == 2 and links[0] == 60 * M, f"the links are not where they should be: {links}")
    every = ("ONE", "TWO", "THREE")
    for what, table, zero, bad, there in (
            ("good, with a chain", dos, None, None, every),
            ("first link zeros", dos, links[0], None, ("ONE",)),
            ("first link unreadable", dos, None, links[0], ("ONE",)),
            ("second link zeros", dos, links[1], None, ("ONE", "TWO")),
            ("second link unreadable", dos, None, links[1], ("ONE", "TWO")),
            ("good, GPT", gpt, None, None, every),
            ("GPT, first copy damaged", gpt, 1, None, ()),
            ("one wrong bit, and FAT is one with others inside", flipped, None, None, ("ONE", "THREE")),
            ("one wrong bit, and the size is 0", three, None, None, ("ONE", "THREE")),
            ("one wrong bit, and two begin at the same place", three, None, None, ("ONE", "THREE")),
            ("the table goes over the end", over, None, None, ("ONE",))):
        make(table, where)
        if what == "one wrong bit, and the size is 0":
            with open(image, "r+b") as f:
                f.seek(446 + 16 + 12)
                f.write(bytes(4))
        if what == "one wrong bit, and two begin at the same place":
            with open(image, "r+b") as f:
                f.seek(446 + 16 + 8)
                f.write(struct.pack("<I", M))
        if table is over:  # as some cameras do. The file system in it is smaller, and all there
            os.truncate(image, 60 << 20)
        if zero is not None:
            with open(image, "r+b") as f:
                f.seek(zero * 512)
                f.write(bytes(512))
        at, j, told = usb_after(n, lambda: n.plug_stick(image, serial="PARTS", bad=bad), 600)
        for name in every if table is not over else there:
            missing = usb_honest(n, name, d[name], {"ok": True} if name in there else told, f"{what}, {name}")
            check((missing == 0) is (name in there), f"{what}, {name}: {missing} files are missing. {j} {told}")
        check(told["ok"] is (there == every or table is over), f"{what}: {j} {told}")
        if there and there != every and table is not over:
            check("A part of QEMU HARDDISK cannot be found" in told["text"], f"{what}: {told}")
        note(what, told["text"][:200])
        n.pull_stick(at)
        n.sh(f"rm -rf '{COPIES}/ONE'* '{COPIES}/TWO' '{COPIES}/THREE'")


@test("USB sticks: a file system that is longer than its disk, with a folder that is partly behind the end")
def usb_beyond(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "long")
    os.makedirs(f"{d}/DCIM")
    for i in range(300):
        rnd_file(f"{d}/DCIM/a picture with a long name {i:03}.jpg", 700 + i, i)
    flat = os.path.join(n.work, "flat")
    os.makedirs(flat)
    for i in range(300):
        rnd_file(f"{flat}/a file with a long name {i:03}.jpg", 700 + i, i)
    exfat, ntfs = stick_image(n, "exfat", d, "exfat"), stick_image(n, "ntfs", flat, "ntfs")
    raw = {"EXFAT": open(exfat, "rb").read(), "NTFS": open(ntfs, "rb").read()}
    index = [m.start() for m in re.finditer(b"INDX", raw["NTFS"]) if m.start() % 4096 == 0 and "a file with".encode("utf-16-le") in raw["NTFS"][m.start():m.start() + 4096]]
    first, much = n.folders[exfat]["DCIM"]
    middle = {"EXFAT": (first + much // 2) * 512, "NTFS": sorted(index)[len(index) // 2]}
    for name, files in (("NTFS", flat), ("EXFAT", d)):
        end = middle[name] // 4096 * 4096
        for table in (True, False):
            image = os.path.join(n.work, "beyond.usb")
            start = 1 << 20 if table else 0
            with open(image, "wb") as f:
                f.truncate(start + len(raw[name]))
            if table:
                subprocess.run(["sfdisk", "-q", image], input=f"label: dos\nstart=2048, size={len(raw[name]) // 512}, type=7\n", text=True, check=True)
            with open(image, "r+b") as f:
                f.seek(start)
                f.write(raw[name][:end])
                f.truncate(start + end)
            what = f"{name}, {'with' if table else 'without'} a table"
            n.sh("dmesg -c > /dev/null")
            at, j, told = usb_after(n, lambda: n.plug_stick(image, serial="LONG"), 600)
            said = n.sh("dmesg | grep -A1 -E 'beyond end|failed to read volume|not proven' || true")
            missing = usb_honest(n, name, files, told, what)
            note(what, f"{missing} files missing. {told['text'][:160]}")
            check(missing, f"{what}: nothing is missing, so this shows nothing")
            # exFAT does not open such a folder at all, so it has a name in the message. NTFS does
            # The first line comes if a file lies there, the second one if only the list of the folder does. Where they lie differs with each stick
            behind = [x for x in re.findall(r"failed to read volume at offset (0x[0-9a-f]+)", said) if int(x, 16) >= end]
            check("beyond end of device" in said or behind or name == "EXFAT" and "DCIM" in told["text"], f"{what}: nothing behind the end, {end:#x}, was read, so this shows nothing: {said}")
            check(not told["ok"], f"{what}: {j} {told}")
            n.pull_stick(at)
            n.sh(f"rm -rf '{COPIES}/{name}'")


def ntfs_mark(image, name, tag, data=b"", empty=False, flags=0):
    """Gives a file on NTFS a mark as Windows does ("reparse point"). empty: its content is not on the disk any more"""
    with open(image, "r+b") as f:
        raw = f.read()
        want = name.encode("utf-16-le")
        for at in range(0, len(raw) - 1024, 1024):
            if raw[at:at + 4] == b"FILE" and want in raw[at:at + 1024] and struct.unpack_from("<H", raw, at + 22)[0] & 1:
                break
        else:
            raise AssertionError(f"{name} is not on this NTFS")
        rec = bytearray(raw[at:at + 1024])
        fix, count, = struct.unpack_from("<HH", rec, 4)
        for i in range(1, count):
            rec[i * 512 - 2:i * 512] = rec[fix + i * 2:fix + i * 2 + 2]
        pos, out = struct.unpack_from("<H", rec, 20)[0], []
        first = pos
        while struct.unpack_from("<I", rec, pos)[0] != 0xffffffff:
            kind, size = struct.unpack_from("<II", rec, pos)
            a = bytearray(rec[pos:pos + size])
            if kind == 0x10:
                v = struct.unpack_from("<H", a, 20)[0] + 32
                struct.pack_into("<I", a, v, struct.unpack_from("<I", a, v)[0] | 0x400 | flags)
            if kind == 0x80 and empty:
                if a[8]:
                    last, = struct.unpack_from("<Q", a, 24)
                    real, valid = struct.unpack_from("<QQ", a, 48)
                else:  # a small one, inside the record
                    last, real = 0, struct.unpack_from("<I", a, 16)[0]
                    valid = real
                clusters = (last + 16) // 16 * 16
                run = bytes([4]) + struct.pack("<I", clusters) + bytes(3)
                a = bytearray(struct.pack("<IIBBHHHQQHHIQQQQ", 0x80, 72 + len(run), 1, 0, 72, 0x8000, struct.unpack_from("<H", a, 14)[0], 0, clusters - 1, 72, 4, 0, clusters * 4096, real, valid, 0) + run)
            out.append(a)
            pos += size
        content = struct.pack("<IHH", tag, len(data), 0) + data
        content_size = len(content)
        content += bytes(-len(content) % 8)
        number, = struct.unpack_from("<H", rec, 40)
        out.append(bytearray(struct.pack("<IIBBHHHIHBB", 0xC0, 24 + len(content), 0, 0, 24, 0, number, content_size, 24, 0, 0) + content))
        struct.pack_into("<H", rec, 40, number + 1)
        body = b"".join(out) + struct.pack("<II", 0xffffffff, 0)
        assert first + len(body) <= 1022
        rec[first:] = body + bytes(1024 - first - len(body))
        struct.pack_into("<I", rec, 24, first + len(body))
        for i in range(1, count):
            rec[fix + i * 2:fix + i * 2 + 2] = rec[i * 512 - 2:i * 512]
            rec[i * 512 - 2:i * 512] = rec[fix:fix + 2]
        f.seek(at)
        f.write(rec)


@test("USB sticks: files that Windows keeps only in the cloud, or in a form of its own, are not copied as zeros")
def usb_cloud(s):
    n = usb_nas(s, s.mirror())
    d = os.path.join(n.work, "cloud")
    os.makedirs(d)
    names = ["thesis.docx", "fetched.docx", "packed.exe", "twice.bin", "plain.txt"]
    for i, name in enumerate(names):
        rnd_file(f"{d}/{name}", 1500000 + i, i)
    # Small ones lie in the record of the file itself, and have no blocks at all
    small = {"empty.md": 0, "little.md": 100, "note.md": 300, "page.md": 600, "leaf.md": 5000}
    for name, size in small.items():
        rnd_file(f"{d}/{name}", size, size)
    rnd_file(f"{d}/away.md", 400, 9)
    good = stick_image(n, "cloud", d, "ntfs")
    p = os.path.join(n.work, "away.usb")
    shutil.copy(good, p)
    cloud = 0x9000601A
    ntfs_mark(p, "thesis.docx", cloud, bytes(16), empty=True)
    ntfs_mark(p, "fetched.docx", cloud, bytes(16))  # was opened: its mark stays, but all of it is here
    for name in small:
        ntfs_mark(p, name, cloud, bytes(16))
    ntfs_mark(p, "away.md", cloud, bytes(16), empty=True)
    ntfs_mark(p, "packed.exe", 0x80000017, struct.pack("<IIII", 1, 2, 1, 0), empty=True)
    ntfs_mark(p, "twice.bin", 0x80000013, bytes(16), empty=True)
    here = os.path.join(n.work, "here")
    os.makedirs(here)
    for name in ("fetched.docx", "plain.txt", *small):
        os.link(f"{d}/{name}", f"{here}/{name}")

    def named(told, what):
        check(not told["ok"], f"{what}: {told}")
        for text in ("thesis.docx (is only in the cloud, not on the stick)", "away.md (is only in the cloud, not on the stick)", "packed.exe (only Windows can read it)", "twice.bin (only Windows can read it)"):
            check(text in told["text"], f"{what}, {text}: {told}")
        check(not any(name in told["text"] for name in ("fetched", "plain", *small)), f"{what}: {told}")
    # The NAS never had them
    at, j, told = usb_after(n, lambda: n.plug_stick(p, serial="CLOUD"), 600)
    named(told, "new")
    check(usb_honest(n, "CLOUD", d, told, "new") == 4 and usb_honest(n, "CLOUD", here, {"ok": True}, "what is on the stick") == 0, f"{j} {told}")
    n.pull_stick(at)
    note("Files that are only in the cloud", told["text"])
    # It has them from before, and the button compares everything
    n.sh(f"rm -rf '{COPIES}/CLOUD'")
    at, j, told = usb_after(n, lambda: n.plug_stick(good, serial="CLOUD"), 600)
    check(told["ok"] and usb_honest(n, "CLOUD", d, told, "all there") == 0, f"{j} {told}")
    n.pull_stick(at)
    at, j, told = usb_after(n, lambda: n.plug_stick(p, serial="CLOUD"), 600)
    check(usb_honest(n, "CLOUD", d, {"ok": True}, "by itself") == 0, f"{j} {told}")
    _, j, told = usb_after(n, lambda: n.sh(PACK + "button-copy"), 600)
    named(told, "with the button")
    check(usb_honest(n, "CLOUD", d, {"ok": True}, "with the button") == 0 and j["changed"] == 0, f"a real file was replaced: {j} {told}")
    n.pull_stick(at)
    # Windows says itself that they are not here, although they have all of their blocks
    shutil.copy(good, p)
    says = {"thesis.docx": 0x1000, "fetched.docx": 0x40000, "plain.txt": 0x400000}
    for name, flags in says.items():
        ntfs_mark(p, name, cloud, bytes(16), flags=flags)
    n.sh(f"rm -rf '{COPIES}/CLOUD'")
    at, j, told = usb_after(n, lambda: n.plug_stick(p, serial="CLOUD"), 600)
    check(not told["ok"] and all(f"{name} (is only in the cloud, not on the stick)" in told["text"] for name in says), f"offline and recall: {told}")
    check(usb_honest(n, "CLOUD", d, told, "offline and recall") == len(says), f"offline and recall: {j} {told}")
    n.pull_stick(at)


def file_page(b, word, path, *names, **more):
    """One question about files, as the page asks it. Names are text, or bytes if they are not UTF-8. -> (the last line of the answer, the others)"""
    q = urllib.parse.quote
    body = f"do={word}&path={q(path)}" + "".join(f"&name={q(x)}" for x in names) + "".join(f"&{k}={q(v)}" for k, v in more.items())
    r = urllib.request.Request(b.base + "/api/files", data=body.encode(), headers={"Cookie": b.cookie, "Origin": b.base, "X-Feather-Token": b.token})
    try:
        with urllib.request.urlopen(r, timeout=300) as a:
            text = a.read()
    except urllib.error.HTTPError as e:
        text = e.read()
    lines = [json.loads(x) for x in text.decode().split("\n") if x]
    return lines[-1], lines[:-1]


def file_got(b, word, path, *names):
    """What a download has in it, or what the page shows of a file"""
    j, _ = file_page(b, word, path, *names)
    check(j.get("ok"), f"{word} {path} {names}: {j}")
    with urllib.request.urlopen(urllib.request.Request(b.base + "/get/" + j["id"], headers={"Cookie": b.cookie}), timeout=300) as a:
        return a.read()


def stick_place(n, b):
    """Waits until the page knows a stick. -> its first part, for file_page()"""
    there = lambda: [f":usb-{p[0]}-{d['seq']}" for d in b.ask("/api/state")[1]["disks"] if d["usb"] and d["bytes"] for p in d["parts"]]
    found = n.wait(there, 60)
    check(found, f"the page knows of no stick: {b.ask('/api/state')[1]['disks']}")
    return found[0]


def usb_open(n):
    """What of a stick is open now"""
    return [x for x in n.sh("cat /proc/mounts").splitlines() if " /run/feather/usb" in x]


def pick_state(n):
    try:
        return json.loads(n.ssh("cat /run/feather/pick.json 2>/dev/null"))
    except ValueError:  # it is just being written
        return {}


def hold_pick(n, share, seconds=200):
    """Waits until so much (0 to 1) of what was chosen is copied"""
    def there():
        j = pick_state(n)
        return j.get("state") == "copying" and j["total"] and j["bytes"] / j["total"] >= share
    check(n.wait(there, seconds, 0.2), f"the copy does not get that far: {pick_state(n)}")


def picked(n, b, place, names, into, how="both", between=None, seconds=600):
    """Copies what is chosen on a stick, and waits until that has ended. between: is done while it runs. -> its numbers, the job as the page sees it"""
    j, _ = file_page(b, "pick", place, *names, into=into, how=how)
    check(j.get("ok"), f"not begun: {names} to {into}: {j}")
    if between:
        between()

    def over():
        job = b.ask("/api/live")[1].get("job") or {}
        return job if job.get("name") == "pick" and job.get("state") != "run" else None
    job = n.wait(over, seconds)
    check(job, f"it does not end: {b.ask('/api/live')[1].get('job')} {pick_state(n)}")
    check("empty" not in job["text"], f"nobody has proven that: {job}")
    check(not [x for x in usb_open(n) if "usbpick" in x] and n.pic.last("usb") == "usb-off", f"still open, or the light still blinks: {usb_open(n)}")
    n.untouched()
    return pick_state(n), job


def tree_of(n, at):
    """./path -> sum, for all files in a folder of the NAS"""
    return {x[66:]: x[:64] for x in n.sh(f"cd '{at}' && find . -type f -exec sha256sum {{}} +", seconds=600).splitlines()}


def tree_here(folder, *only):
    """The same for a folder of this computer, or for some things in it"""
    all_ = {os.path.relpath(os.path.join(d, f), folder): sha(os.path.join(d, f)) for d, _, fs in os.walk(folder) for f in fs}
    return {k: v for k, v in all_.items() if not only or k.split("/")[0] in only}


@test("A USB stick on the page: nothing by itself, then one looks around and copies a part of it to where one wants. FAT, exFAT, NTFS and ext4, and only the owner")
def usb_pick(s):
    n = usb_nas(s, s.mirror(), "button")
    b = owner(n)
    b.do("share", "add", "Photos", "robin=write")
    n.sh(f"echo {PW} | {PACK}feather-ctl user add anna Photos=write", seconds=60)
    d, flat = os.path.join(n.work, "whole"), os.path.join(n.work, "flat")
    os.makedirs(f"{d}/DCIM/100")
    os.makedirs(flat)
    for name, size in (("DCIM/100/bild ä.jpg", 3 << 20), ("DCIM/100/b.bin", 100000), ("notiz.txt", 1234), ("privat.txt", 99)):
        rnd_file(f"{d}/{name}", size, size)
    with open(f"{d}/DCIM/small.txt", "w") as f:
        f.write("hello")
    rnd_file(f"{flat}/notiz.txt", 1234, 8)
    rnd_file(f"{flat}/Größe und ein langer Name.bin", 2 << 20, 11)
    sticks = {k: stick_image(n, "pick" + k, flat if k == "ntfs" else d, k) for k in ("vfat", "exfat", "ntfs")}
    # Windows allows 255 characters, the NAS 255 bytes
    long = "写" * 100 + ".txt"
    subprocess.run(["ntfscp", sticks["ntfs"], f"{flat}/notiz.txt", long], check=True, capture_output=True)
    # On ext4 everything belongs to somebody, and nobody else may read it
    for top, dirs, files in os.walk(d):
        for x in dirs + files:
            os.chmod(os.path.join(top, x), 0o700 if x in dirs else 0o600)
    sticks["ext4"] = stick_image(n, "pickext4", d, "ext4")
    opened = lambda: n.sh("dmesg | grep -c 'usb: opening' || true")
    for kind, p in sticks.items():
        here, chosen, before, was = flat if kind == "ntfs" else d, ("notiz.txt",) if kind == "ntfs" else ("DCIM", "notiz.txt"), sha(p), opened()
        at = n.plug_stick(p, serial=kind)
        place = stick_place(n, b)
        n.rest(12)
        check(not usb_open(n) and opened() == was and usb_told(n) is None and "USB copies" not in n.sh("ls /srv/data"), f"{kind}: something was done by itself: {usb_open(n)}")
        # Looking around
        last, rows = file_page(b, "list", place)
        check(last.get("ok") and rows[0]["can"] == "read" and {x[1] for x in rows[1:]} == set(os.listdir(here)) | ({long} if kind == "ntfs" else set()), f"{kind}: {last} {rows}")
        mount = usb_open(n)
        check(len(mount) == 1 and mount[0].split()[3].startswith("ro,nosuid,nodev,noexec"), f"{kind}: {mount}")
        check(file_got(b, "get", place, "notiz.txt") == open(f"{here}/notiz.txt", "rb").read(), f"{kind}: a download is not the file")
        if kind != "ntfs":
            check(file_got(b, "see", place + "/DCIM", "small.txt") == b"hello", f"{kind}: a text")
            with zipfile.ZipFile(io.BytesIO(file_got(b, "get", place, "DCIM"))) as z:
                got = {x: hashlib.sha256(z.read(x)).hexdigest() for x in z.namelist() if not x.endswith("/")}
            check(got == tree_here(d, "DCIM"), f"{kind}: a folder as a zip: {sorted(got)}")
        else:
            check(file_got(b, "get", place, long) == open(f"{here}/notiz.txt", "rb").read(), "a long name: a download is not the file")
            with zipfile.ZipFile(io.BytesIO(file_got(b, "get", place))) as z:
                check({x.split("/")[-1] for x in z.namelist() if not x.endswith("/")} == {long, *os.listdir(flat)}, f"a long name: a zip of everything: {z.namelist()}")
            last, _ = file_page(b, "count", place)
            check((last.get("files"), last.get("folders")) == (3, 0), f"a long name: how much is on it: {last}")
        # It is only read
        for word, name, more in (("new", "x", {}), ("name", "notiz.txt", {"to": "x"}), ("del", "notiz.txt", {"how": "gone", "id": "ab" * 16}), ("del", "notiz.txt", {"how": "bin", "id": "ab" * 16})):
            last, _ = file_page(b, word, place, name, **more)
            check(last.get("ok") is False and "only reads USB sticks" in last["text"], f"{kind}: {word}: {last}")
        # Copying what was chosen, and nothing else
        check(file_page(b, "new", "Photos", kind)[0].get("ok"), "a new folder")
        j, job = picked(n, b, place, chosen, "Photos/" + kind)
        want = tree_here(here, *chosen)
        check(j["state"] == "done" and job["state"] == "done" and job["text"] == f"Copied from PICK{kind.upper()} to {kind}: {len(want)} file{'s' * (len(want) > 1)}.", f"{kind}: {j} {job}")
        check({k[2:]: v for k, v in tree_of(n, f"/srv/data/Photos/{kind}").items()} == want, f"{kind}: not the same files: {tree_of(n, f'/srv/data/Photos/{kind}')}")
        check(n.sh(f"stat -c '%U %a' /srv/data/Photos/{kind}/notiz.txt") == "feather-files 664", "owner and mode of a file")
        check(usb_told(n) is None and "USB copies" not in n.sh("ls /srv/data"), f"{kind}: it was copied a second time")
        if kind == "ntfs":
            last, _ = file_page(b, "check", "Photos/" + kind, long, "notiz.txt")
            check(last.get("taken") == ["notiz.txt"], f"a long name: what is taken: {last}")
            j, job = picked(n, b, place, [long, "Größe und ein langer Name.bin"], "Photos/" + kind)
            check((j["files"], j["failed"], j["state"], job["state"]) == (1, 1, "doubt", "failed") and "(the name is too long)" in job["text"], f"a long name: {j} {job}")
        if kind != "ext4":
            n.pull_stick(at)
            check(sha(p) == before, f"{kind}: something was written to the stick")
            check(n.wait(lambda: not usb_open(n), 60), f"{kind}: pulled out, and still open: {usb_open(n)}")
            last, _ = file_page(b, "list", place)
            check(last.get("ok") is False and "not plugged in any more" in last["text"], f"{kind}: pulled out: {last}")
    # Who reads there has no rights, and nobody else gets anywhere near it
    out = n.sh("for p in $(pidof feather-ctl); do if tr '\\0' ' ' < /proc/$p/cmdline | grep -q 'feather-ctl stick'; then grep -E '^(Uid|CapEff|Seccomp):' /proc/$p/status; fi; done")
    check(re.fullmatch(r"Uid:\s904\s904\s904\s904\nCapEff:\s0*4\nSeccomp:\s2", out), f"the process that reads the stick: {out}")
    check(n.sh("stat -c '%U:%G %a' /run/feather/sticks.sock /run/feather/stick/*.sock").splitlines() == ["root:feather 660"] * 2, "who can ask")
    for who in ("feather", "feather-files", "feather-torrents", "nobody"):
        for what in ("ls /run/feather/usblook/*", "ls /run/feather/usbpick/*", "cat /run/feather/pick.json"):
            out = n.ssh(f"chpst -u {who} sh -c '{what}' 2>&1")
            check("denied" in out, f"{who}: {what}: {out}")
    j, _ = file_page(b, "get", place, "notiz.txt")
    other = Browser(n)
    code, said = other.ask("/api/login", [("name", "anna"), ("password", PW)])
    check(code != 200, f"somebody else can sign in on the page: {said}")
    for word in ("list", "get", "see", "count"):
        last, rows = file_page(other, word, place, *(["notiz.txt"] if word in ("get", "see") else []))
        check(last.get("ok") is False and not rows, f"{word} without a login: {last} {rows}")
    code, said = other.ask("/get/" + j["id"])
    check(code in (401, 403, 404) and said != open(f"{d}/notiz.txt", "rb").read(), f"a download without a login: {code}")
    check(other.ask("/api/state")[0] == 401, "what is plugged in, without a login")
    for who in ("anna", "robin"):
        for share in (place, "usblook"):
            n.smb("ls", user=f"{who}%{PW}", share=share)
            check(n.code != 0, f"{who} gets to {share} over the network")
    # A folder with rules of its own: what is copied into it has them as well
    check(file_page(b, "new", "Photos", "Private")[0].get("ok"), "a new folder")
    b.do("folder", "access", "Photos", "Private", "robin=write", "anna=none")
    j, job = picked(n, b, place, ["DCIM", "notiz.txt"], "Photos/Private")
    check(j["files"] == 4 and job["state"] == "done", f"{j} {job}")
    for where, name in (("Private", "notiz.txt"), ("Private/DCIM", "small.txt")):
        n.smb(f"cd {where}; get {name} got.txt", user=f"robin%{PW}", share="Photos")
        check(n.code == 0, f"the owner cannot read {where}/{name}")
        n.smb(f"cd {where}; get {name} got.txt", user=f"anna%{PW}", share="Photos")
        check(n.code != 0, f"somebody can read {where}/{name} who may not")
    # One that the owner may only look at, and one in which there is such a folder
    for folder in ("Closed", "Around", "Around/DCIM"):
        up, _, name = ("Photos/" + folder).rpartition("/")
        check(file_page(b, "new", up, name)[0].get("ok"), f"a new folder {folder}")
    for folder in ("Closed", "Around/DCIM"):
        b.do("folder", "access", "Photos", folder, "robin=read", "anna=none")
    for into, names, why in (("Closed", ["notiz.txt"], "cannot change"), ("Around", ["DCIM"], "only open a part"), ("Around", [], "only open a part")):
        last, _ = file_page(b, "pick", place, *names, into="Photos/" + into, how="both")
        check(last.get("ok") is False and tree_of(n, "/srv/data/Photos/" + into) == {}, f"into {into}, {names}: {last}")
        note(f"Into a folder with too few rights ({why})", last["text"])
    # Names that are taken: nothing is ever replaced
    check(file_page(b, "new", "Photos", "Twice")[0].get("ok"), "a new folder")
    n.sh("cd /srv/data/Photos/Twice && echo mine > notiz.txt && mkdir DCIM && echo mine > DCIM/small.txt && chown -R feather-files:feather-files .")
    mine = hashlib.sha256(b"mine\n").hexdigest()
    last, _ = file_page(b, "check", "Photos/Twice", "DCIM", "notiz.txt", "privat.txt")
    check(sorted(last["taken"]) == ["DCIM", "notiz.txt"] and last["folders"] == ["DCIM"], f"what is taken: {last}")
    j, job = picked(n, b, place, ["DCIM", "notiz.txt"], "Photos/Twice", "skip")
    got = tree_of(n, "/srv/data/Photos/Twice")
    check((j["files"], j["there"], j["renamed"]) == (2, 2, 0) and len(got) == 4 and got["./notiz.txt"] == got["./DCIM/small.txt"] == mine and "2 were left out" in job["text"], f"left out: {j} {job} {got}")
    j, job = picked(n, b, place, ["notiz.txt"], "Photos/Twice", "both")
    got = tree_of(n, "/srv/data/Photos/Twice")
    check(j["renamed"] == 1 and got["./notiz.txt"] == mine and got["./notiz (2).txt"] == sha(f"{d}/notiz.txt") and "got a number" in job["text"], f"with a number: {j} {job} {got}")
    # It closes the stick after some quiet minutes, and opens it when somebody comes back
    check(usb_open(n) and n.wait(lambda: not usb_open(n), 420, 2), f"never closed: {usb_open(n)}")
    check(file_page(b, "list", place)[0].get("ok"), "not opened again")
    n.pull_stick(at)


@test("A USB stick on the page with names and places that want to get out of it")
def usb_pick_names(s):
    n = usb_nas(s, s.mirror(), "button")
    b = owner(n)
    b.do("share", "add", "Photos", "robin=write")
    d = os.path.join(n.work, "evil").encode()
    os.makedirs(d)
    names = [b"\xff\xfe name", b"line\nbreak.txt", b"CON", b"a:b?.txt", b"dot.", b" space ", b"-rf", b"quote\"'`$(reboot)", b"back\\slash", b"%2e%2e", b"<b>x<b>", b"\xe2\x80\xaegpj.exe", b"x" * 255, b"Upper.txt", b"upper.txt"]
    for name in names:
        with open(os.path.join(d, name), "wb") as f:
            f.write(name)
    os.makedirs(os.path.join(d, b"Recycle bin"))
    with open(os.path.join(d, b"Recycle bin", b"inside"), "wb") as f:
        f.write(b"inside")
    odd = {b"link": "/etc/shadow", b"root": "/", b"up": "..", b"disk": "/srv/data"}
    for name, to in odd.items():
        os.symlink(to, os.path.join(d, name))
    os.mkfifo(os.path.join(d, b"pipe"))
    left = len(odd) + 1
    if os.geteuid() == 0:
        os.mknod(os.path.join(d, b"device"), 0o060666, os.makedev(8, 0))  # the first disk
        left += 1
    at = n.plug_stick(stick_image(n, "evil", d.decode(), "ext4"))
    place = stick_place(n, b)
    last, rows = file_page(b, "list", place)
    check(last.get("ok") and {x[1] for x in rows[1:]} == {os.fsdecode(x) for x in names} | {"Recycle bin"}, f"the list: {last} {rows}")
    for name in names:
        check(file_got(b, "get", place, name) == name, f"{name}: a download is not the file")
    # Places that are none: out of the stick, another disk, another stick
    disks = {x: n.sh(f"cat /sys/block/{x}/diskseq") for x in ("sda", "sdb", "md0")}
    part, number = place[5:].split("-")
    shadow = n.sh("cat /etc/shadow | head -n 1")
    for where in (*(f"{place}/{x}" for x in ("..", ".", "../..", "link", "root", "root/etc", "up", "disk", "pipe", "%2e%2e/..", "CON")), *(f":usb-{x}{y}-{q}" for x, q in disks.items() for y in ("", "1", "3")),
                  f":usb-{part}-{int(number) + 1}", f":usb-{part}", ":usb-", ":usb-../sda-1", f":usb-{part}-{number}/../../..", f":usb-{part}/x-{number}"):
        for word in ("list", "count"):
            last, rows = file_page(b, word, where)
            check(last.get("ok") is not True and not [x for x in rows if isinstance(x, list)], f"{word} {where}: {last} {rows[:3]}")
    for name in (*odd, b"pipe", b"..", b"../../etc/shadow", b"root/etc/shadow"):
        for word in ("get", "see"):
            last, _ = file_page(b, word, place, name)
            if last.get("ok"):  # it is only looked up when it is sent
                code, got = b.ask("/get/" + last["id"])
                check(code != 200 or shadow not in (got if isinstance(got, bytes) else b"").decode(errors="replace"), f"{word} {name}: {code} {got[:200]}")
    # The same for where it goes
    for into in ("Photos/..", "Photos/../..", "Photos/../../etc", "Nowhere", "Recycle bin", "Photos/Recycle bin", place, "", "/etc", "Photos/not there"):
        last, _ = file_page(b, "pick", place, "CON", into=into, how="both")
        if last.get("ok"):
            job = n.wait(lambda: (lambda j: j if j.get("name") == "pick" and j.get("state") != "run" else None)(b.ask("/api/live")[1].get("job") or {}), 60)
            check(job["state"] == "failed", f"into {into}: {job}")
    check(n.sh("find / -xdev -name CON 2>/dev/null; find /srv/data -name CON; true") == "", "something was copied to a place that is none")
    last, _ = file_page(b, "pick", "Photos", "CON", into="Photos", how="both")
    check(last.get("ok") is not True, f"from a folder that is no stick: {last}")
    last, _ = file_page(b, "pick", place, "CON", into="Photos", how="replace")
    check(last.get("ok") is not True, f"another word: {last}")
    # Everything on it. A name that differs only in its capitals gets a number, links and devices are left out
    check(file_page(b, "new", "Photos", "Evil")[0].get("ok"), "a new folder")
    j, job = picked(n, b, place, [], "Photos/Evil")
    last, rows = file_page(b, "list", "Photos/Evil")
    got = {os.fsencode(x[1]) for x in rows[1:]}
    check(got - {b"Upper.txt", b"upper.txt", b"Upper (2).txt", b"upper (2).txt"} == {b"Recycle bin", *names} - {b"Upper.txt", b"upper.txt"} and len(got) == len(names) + 1, f"what has come: {got}")
    check((j["files"], j["renamed"], j["skipped"], j["failed"], j["state"]) == (len(names) + 1, 1, left, 0, "done"), f"{j} {job}")
    for name in names[:-2]:
        check(file_got(b, "get", "Photos/Evil", name) == name, f"{name}: the copy is not the file")
    for name in odd:
        j, job = picked(n, b, place, [name], "Photos/Evil")
        check((j["files"], j["skipped"]) == (0, 1) and shadow not in n.sh("cat /srv/data/Photos/Evil/* 2>/dev/null; true"), f"{name}: {j} {job}")
    # The real recycle bin of a shared folder is emptied some day, and the page hides it
    check("Recycle bin" in n.sh("ls /srv/data/Photos"), "this shared folder has no recycle bin")
    for how in ("skip", "both"):
        j, job = picked(n, b, place, ["Recycle bin"], "Photos", how)
        check((j["files"], j["renamed"], j["state"]) == (1, 1, "done"), f"a folder called Recycle bin, {how}: {j} {job}")
    got = n.sh("cd /srv/data/Photos && find . -name inside | sort").splitlines()
    check(got == ["./Evil/Recycle bin/inside", "./Recycle bin (2)/inside", "./Recycle bin (3)/inside"], f"a folder called Recycle bin: {got}")
    n.pull_stick(at)


@test("A USB stick on the page: pulled out in the middle, the button, Cancel, no room, a restart, a power cut and more while a part of it is copied")
def usb_pick_ends(s):
    n = usb_nas(s, s.mirror(), "button")
    owner(n).do("share", "add", "Photos", "robin=write")
    d = os.path.join(n.work, "stick")
    os.makedirs(f"{d}/deep")
    for i in range(12):
        rnd_file(f"{d}/deep/{i}.bin", 12 << 20, i)
    for i in range(100):
        rnd_file(f"{d}/deep/small {i}", 100 + i, 1000 + i)
    p = stick_image(n, "long", d, mb=200)
    before, want = sha(p), {"./" + k: v for k, v in tree_here(d).items()}

    def fresh(name):
        """The page, the stick, and an empty folder"""
        b = owner(n)
        check(file_page(b, "new", "Photos", name)[0].get("ok"), "a new folder")
        n.sh("rm -f /run/feather/usb-last.json")
        at = n.plug_stick(p)
        return b, at, stick_place(n, b), "Photos/" + name

    def whole(into, what):
        """No half file, whatever has happened. -> how many there are"""
        got = tree_of(n, "/srv/data/" + into)
        wrong = [k for k, v in got.items() if want.get(k) != v]
        check(not wrong, f"{what}: not whole, or not from the stick: {wrong[:5]}")
        return len(got)

    # The one process that copies what was chosen. The NAS has no pgrep
    copier = "$(for q in $(pidof feather-tool); do tr '\\0' ' ' < /proc/$q/cmdline | grep -q 'feather-tool pick ' && echo $q; done)"

    def slow():
        """From now on it copies like from a very slow stick, so that it is not at the end before something else has happened. Ends with the copy"""
        n.sh(f"p={copier}; kill -STOP $p || exit 1; (while sleep 1 && kill -CONT $p && sleep 0.1 && kill -STOP $p; do :; done > /dev/null 2>&1 < /dev/null &)")
    if s.case("pulled out"):
        b, at, place, into = fresh("Pulled")
        check(file_page(b, "list", place)[0].get("ok"), "the page has it open as well")

        def pull():
            hold_pick(n, 0.4)
            n.pull_stick(at)
        j, job = picked(n, b, place, ["deep"], into, between=pull)
        check(job["state"] == "failed" and "LONG was pulled out too early. What was copied so far is complete." in job["text"], f"{j} {job}")
        check(0 < whole(into, "pulled out") < len(want), "nothing was copied, or everything")
        check(n.wait(lambda: not usb_open(n), 60), f"still open: {usb_open(n)}")
        check(sha(p) == before, "something was written to the stick")
        # The shared folders have their own helper
        check(file_page(b, "list", "Photos")[0].get("ok"), "the shared folders do not answer")
        # The rest, when it is plugged in again
        at = n.plug_stick(p)
        j, job = picked(n, b, stick_place(n, b), ["deep"], into, "skip")
        check(job["state"] == "done" and whole(into, "the rest") == len(want), f"the rest: {j} {job}")
        n.pull_stick(at)
    if s.case("the button"):
        b, at, place, into = fresh("Button")
        check(file_page(b, "list", place)[0].get("ok"), "the page has it open as well")
        began = time.time()
        check(file_page(b, "pick", place, "deep", into=into, how="both")[0].get("ok"), "not begun")
        hold_pick(n, 0.1)
        n.sh(PACK + "button-copy")
        check(usb_told(n) is None, "the whole stick was copied at the same time")
        told = n.wait(lambda: usb_told(n), 900)
        check(told and told["ok"] and usb_honest(n, "LONG", d, told, "the button") == 0, f"the press is lost: {told} {pick_state(n)}")
        check(pick_state(n)["state"] == "done" and whole(into, "what was chosen") == len(want), f"what was chosen: {pick_state(n)}")
        check(n.wait(lambda: n.pic.last("usb") == "usb-off", 20) and [x for x in n.pic.since(began) if x.startswith("beep")] == ["beep-short"], f"the beep belongs to the whole stick: {n.pic.since(began)}")
        # While the whole stick is copied, nobody can begin another copy, but one can look at it
        n.sh(f"rm -rf '{COPIES}/LONG' /run/feather/usb-last.json; ({PACK}button-copy > /dev/null 2>&1 &)")
        hold_at(n, 0.1)
        last, _ = file_page(b, "pick", place, "deep", into=into, how="both")
        check(last.get("ok") is False, f"two copies at the same time: {last}")
        note("Copying while the whole stick is copied", last["text"])
        check(file_page(b, "list", place)[0].get("ok"), "it cannot be opened while it is copied")
        told = n.wait(lambda: usb_told(n), 900)
        check(told and told["ok"] and usb_honest(n, "LONG", d, told, "while somebody looks") == 0, f"while somebody looks at it: {told}")
        n.pull_stick(at)
    if s.case("Cancel"):
        b, at, place, into = fresh("Cancel")

        def cancel():
            hold_pick(n, 0.2)
            b.do("usb", "stop")
        j, job = picked(n, b, place, ["deep"], into, between=cancel)
        check(j["state"] == "stopped" and job["text"].startswith("Stopped. Copied from LONG to Cancel: ") and 0 < whole(into, "Cancel") < len(want), f"{j} {job}")
        n.pull_stick(at)
    if s.case("no room"):
        b, at, place, into = fresh("Full")
        free = int(n.sh("df -m /srv/data | tail -n 1 | awk '{print $4}'"))
        n.sh(f"dd if=/dev/zero of=/srv/data/fill bs=1M count={free - 120}; sync", seconds=600)
        j, job = picked(n, b, place, ["deep"], into)
        check(job["state"] == "failed" and "not enough space" in job["text"] and "Nothing was copied" in job["text"] and n.sh(f"ls '/srv/data/{into}'") == "", f"{j} {job}")
        n.sh("rm /srv/data/fill")
        n.pull_stick(at)
    for how in ("a restart", "a power cut"):
        if not s.case(how):
            continue
        b, at, place, into = fresh(how)
        check(file_page(b, "pick", place, "deep", into=into, how="both")[0].get("ok"), "not begun")
        hold_pick(n, 0.3)
        if how == "a restart":
            slow()
            check(n.reboot(120) == "reset", "the copy holds up the restart")
        else:
            n.kill()
        n.usb = [p]
        s.again([s.a, s.b])
        log = n.sh("dmesg")
        check(how != "a restart" or ("not clean" not in log and "recovering journal" not in log), "the disks were not closed cleanly")
        n.rest(20)
        some = whole(into, how)
        check(0 < some < len(want) and not usb_open(n) and usb_told(n) is None and not pick_state(n), f"after {how}, something went on by itself: {some} {usb_open(n)} {pick_state(n)}")
        b = owner(n)
        j, job = picked(n, b, stick_place(n, b), ["deep"], into, "skip")
        check(job["state"] == "done" and whole(into, "the rest") == len(want) and j["there"] == some, f"the rest after {how}: {j} {job}")
        n.usb = []
        n.pull_stick("first0")
        check(sha(p) == before, "something was written to the stick")
    if s.case("the service ends"):
        b, at, place, into = fresh("Service")
        check(file_page(b, "pick", place, "deep", into=into, how="both")[0].get("ok"), "not begun")
        hold_pick(n, 0.2)
        slow()
        n.sh("kill -9 $(cat /etc/sv/ctl/supervise/pid)")
        # Nobody could see or cancel it any more, so it ends as well
        left = lambda: usb_open(n) or n.ssh(f"echo {copier}; ls /run/feather/pick.list 2>/dev/null").strip()
        check(n.wait(lambda: not left(), 90), f"it goes on without the service: {left()}")
        some = whole(into, "the service has ended")
        check(0 < some < len(want) and n.wait(lambda: n.pic.last("usb") == "usb-off", 20), f"after the end of the service: {some} files, {n.pic.last('usb')}")
        job = n.wait(lambda: (lambda j: j if j.get("state") != "run" else None)(b.ask("/api/live")[1].get("job") or {"state": "run"}), 30)
        check(job and job["state"] == "failed" and "interrupted" in job["text"], f"what the page says: {job}")
        j, job = picked(n, b, place, ["deep"], into, "skip")
        check(job["state"] == "done" and whole(into, "the rest") == len(want) and j["there"] == some, f"the rest: {j} {job}")
        n.pull_stick(at)
    if s.case("messages of the kernel are lost"):
        b, at, place, into = fresh("Lost")

        def flood():
            """More than its log can hold, while the one who reads it cannot"""
            hold_pick(n, 0.1)
            n.sh(f"p={copier}; kill -STOP $p || exit 1; x=$(head -c 900 /dev/zero | tr '\\0' x); i=0; "
                 "while [ $i -lt 700 ]; do echo \"somebody else: $x\" > /dev/kmsg; i=$((i + 1)); done; kill -CONT $p", seconds=300)
        j, job = picked(n, b, place, ["deep"], into, between=flood)
        check((j["state"], job["state"]) == ("doubt", "failed") and "messages of the system were lost" in job["text"], f"nobody knows whether the stick is damaged, and it says {j} {job}")
        check(whole(into, "lost messages") == len(want), "not everything was copied")
        n.pull_stick(at)


@test("A USB stick with 100,000 small files, and a copy over the network at the same time")
def usb_many(s):
    n = s.fresh("usbmany")
    n.seed_flash(s.seed())
    n.usb_ports = True
    # The NAS makes one inode for each 256 KB. The images stay small, empty space is not stored
    n.start(image=s.image, settings="flash", disks=[s.disk(d, size=40 << 30) for d in ("a.img", "b.img")])
    check(n.reachable(), "SSH")
    browser_setup(s, n, ["sda", "sdb"], by_button=True)
    n.sh("echo frozen > /sys/block/md0/md/sync_action")  # 40 GB of nothing need not be copied to the other disk
    n.sh(PACK + "feather-ctl usb when plugged")
    who = dict(user=f"robin%{PW}", share="Our photos")
    d = os.path.join(n.work, "stick")
    count = 100000
    for i in range(count):
        if i % 500 == 0:
            os.makedirs(f"{d}/{i // 10000}/{i // 500}")
        with open(f"{d}/{i // 10000}/{i // 500}/{i}.txt", "w") as f:
            f.write(f"{i}\n" * (i % 9))
        # Not today: on the first two days of a year all of them look like files from a camera whose clock was never set, which are read again each time
        os.utime(f.name, (1_700_000_000, 1_700_000_000))
    p = stick_image(n, "many", d, mb=700, inodes=110000)
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 40 << 20, 3)
    n.sh("rm -f /run/feather/usb-last.json")
    began = time.time()
    # Others write into the kernel's log as well, which holds 512 KB. This fills it in half a minute, also while the stick is only counted, and has
    # lines that are longer than usual. The shell does it by itself: programs that it starts would take the time that the copy needs
    n.sh("(x=$(head -c 900 /dev/zero | tr '\\0' x); y=$(head -c 900 /dev/zero | tr '\\0' '\\377'); while [ ! -e /run/quiet ]; do for i in 1 2 3 4 5 6 7 8 9 "
         "10 11 12 13 14 15 16 17 18 19 20; do echo \"somebody else: $x\"; done > /dev/kmsg; echo \"$y\" > /dev/kmsg; sleep 1; done > /dev/null 2>&1 &)")
    at = n.plug_stick(p)
    hold_at(n, 0.05, 600)  # first it counts them, and that alone can take three minutes
    copied = 0
    for i in range(3):
        t = time.time()
        out = n.smb(f"put src.bin {i}.bin; get {i}.bin back.bin", seconds=600, **who)
        check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"the copy over the network: {out}")
        copied += usb_told(n) is None
        note(f"40 MB to the NAS and back while a USB stick is copied, {i + 1}", f"{time.time() - t:.0f} s, emulator")
    check(copied, "the stick was done too early for this test")
    states = set()
    # Nothing but computing, and in each of its seconds the twin gets an eighth of what its processor can do
    check(n.wait(lambda: states.add(usb_state(n).get("state")) or usb_told(n), 4000 if emu.TWIN else 2000, 5), f"it does not end: {usb_state(n)}")
    check("checking" in states, f"nobody sees that it looks at everything once more: {states}")
    j, told = usb_state(n), usb_told(n)
    note("USB stick with 100,000 files", f"{time.time() - began:.0f} s, emulator")
    why = n.sh("dmesg | grep 'usb:' || true")
    # Each file with its content, whatever the page says
    missing = usb_honest(n, "MANY", d, told, "all of them")
    check(j["files"] == count and told["ok"] and not missing, f"{missing} files are missing. {j} {told} {why}")
    check(j["bytes"] == j["total"], f"the progress ended somewhere else: {j}")
    n.pull_stick(at)
    began = time.time()
    _, j, told = usb_after(n, lambda: n.plug_stick(p), 1500)
    note("... again, with nothing new", f"{time.time() - began:.0f} s, emulator")
    check(j["same"] == count and told["text"] == "Nothing new on MANY.", f"{j} {told}")
    n.sh("touch /run/quiet")


@test("The same first start with the real 15 minutes")
def fifteen_minutes(s):
    n = s.fresh("fifteen")
    n.start(image=s.image, extra="ignore_loglevel")
    with n.hurried(10):
        n.ended(1300)
    check(not n.alive() and "nobody confirmed this start" in n.console(), "no restart: " + n.console()[-500:])
    note("No disk, nobody confirms: restart after", f"{n.age() / 60:.0f} min")


@test("A new version that does not work goes back by itself: page, network or file server dead, or never confirmed")
def way_back(s):
    """Every case with this image as it is, with the real times, each on its own copy of the disks and at the same time."""
    n = s.mirror()
    s.synced()
    v = make_update(s, s.image, "2099.03.01")
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; cat > /tmp/u.img", data=v)
    was = n.slot_started
    n.sh("/usr/lib/feather/update install /tmp/u.img", seconds=200)
    n.reboot()
    # what to break, seconds until the restart, what the log says then
    ten = "the new version does not work, going back to the old one"
    cases = {"network dead": (None, 600, ten),
             "page dead": (ruin("/usr/bin/featherd", "web"), 600, ten),
             "file server dead": (ruin("/usr/sbin/ksmbd.mountd", "ksmbd"), 600, ten),
             "nothing dead, but the check itself never confirms": (NOT_HEALTHY, 1500, "start-guard: this start was never confirmed")}
    cases = {name: case for name, case in cases.items() if s.case(name)}
    machines = {}
    for name, (harm, after, words) in cases.items():
        m = machines[name] = Nas(os.path.join(s.work, f"back-{len(machines)}"), s.key)  # short: the path of a socket has 107 characters at most
        m.mine = []
        m.hurry(10)  # they do nothing but wait
        for d in (s.a, s.b):
            m.mine.append(copy_of(d, m.work))
        net = {} if harm else {"dhcp": False, "neighbour": False, "nic": False}
        check(m.start(disks=m.mine, extra="ignore_loglevel", **net) != was, f"{name}: the trial was not started")
        if harm:
            check(m.reachable(), f"{name}: not reachable")
            m.sh(harm)
            check("healthy" not in m.sh("ls /run/feather || true").split(), f"{name}: the test was too slow, it was confirmed already")
    # And one where nothing is dead, but opening the disks takes longer than those ten minutes, as when files are repaired
    slow = machines["slow disks"] = Nas(os.path.join(s.work, "back-slow"), s.key)
    slow.mine = [copy_of(d, slow.work) for d in (s.a, s.b)]
    check(slow.start(disks=slow.mine, extra="ignore_loglevel") != was, "slow disks: the trial was not started")
    check(slow.reachable(), "slow disks: not reachable")
    slow.sh("""(f=/run/feather/disks-opening; while [ $(cut -d. -f1 /proc/uptime) -lt 640 ]; do : > $f; sleep 1; done; rm -f $f) > /dev/null 2>&1 &""")
    check("healthy" not in slow.sh("ls /run/feather || true").split(), "slow disks: the test was too slow, it was confirmed already")
    try:
        for name, (harm, after, words) in cases.items():
            m = machines[name]
            got = m.ended(max(1, after + 240 - m.age()))
            took = m.age()
            log = m.console()
            check(got == "reset", f"{name}: no restart after {took:.0f} s. The log ends with: {log[-1500:]}")
            check(words in log and "ready after" not in log, f"{name}: restarted for another reason: {log[-1500:]}")
            check(took > after - 60, f"{name}: too early, after {took:.0f} s")
            note(f"New version, {name}", f"restart after {took / 60:.1f} min")
        check(slow.wait(lambda: "healthy" in slow.ssh("ls /run/feather").split(), 600, 5), f"slow disks: it was not confirmed: {slow.console()[-1500:]}")
        check("going back" not in slow.console(), "slow disks: it went back")
        note("New version, slow disks", f"confirmed after {float(slow.sh('cat /proc/uptime').split()[0]) / 60:.1f} min")
        machines.pop("slow disks").kill()
        for name, m in machines.items():
            check(m.start(disks=m.mine) == was, f"{name}: the old version was not started")
            check(m.healthy(), f"{name}: the old version does not come up")
            st = json.loads(m.sh("/usr/lib/feather/update status"))
            check(st["state"] == "rolled-back" and st["slot"] == was, f"{name}: {st}")
            m.kill()
    finally:
        for m in [slow, *machines.values()]:
            m.kill()
    s.again([s.a, s.b])
    n.is_mirror = True


def copy_of(disk, folder):
    path = os.path.join(folder, os.path.basename(disk.path))
    subprocess.run(["cp", "--sparse=always", disk.path, path], check=True)
    return Disk(path)


IDLE_MINUTES = int(os.environ.get("IDLE_MINUTES", "30"))


def quiet(n, disks, what):
    minutes = IDLE_MINUTES
    n.one_connection = False  # nobody is signed in while the NAS is idle
    at_noon(n)
    n.sh("sed -i 's/^spindown.*/spindown_minutes=1/' /etc/feather/board.conf; sv restart board")
    check(n.wait(lambda: n.sh("cat /run/feather/board.json").count('"asleep"') == disks, 300, 5), "not asleep: " + n.sh("cat /run/feather/board.json"))
    time.sleep(5)
    before = n.disk_access()
    check(len(before) == disks and all(r > 0 for r, w in before), f"counting does not work: {before}")
    n.rest(minutes * 60, 20)
    after = n.disk_access()
    check(before == after, f"{what}, {minutes} idle minutes: (reads, writes) {before} -> {after}; {n.ssh('dmesg | tail -20')}")
    # Now somebody looks at the page: that shall not wake them either
    for c in ("", "/usr/lib/feather/disks list", "/usr/lib/feather/disks status", "/usr/lib/feather/update status", "/usr/lib/feather/settings save",
              "/usr/lib/feather/looking || true", "/usr/lib/feather/feather-ctl disks scan"):
        if c:
            n.sh(c)
        elif port_open(n.ports[80]):
            Browser(n).ask("/api/hello")
        now = n.disk_access()
        check(before == now, f"{what}: {c or 'opening the page'!r} read from a sleeping disk: {before} -> {now}")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check(len(d["disks"]) == disks and all(x["model"] for x in d["disks"]), f"answers while asleep: {d}")
    check(alerts(n) == "" and "answering" not in notes(n), f"{what}: {alerts(n)} {notes(n)}")
    note(f"Idle, {what}", f"{minutes} minutes and a look at the page: no read, no write on any disk")


@test("Idle before the setup: no access to the disks at all")
def idle_new(s):
    n = s.fresh("idle")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", disks=[s.disk("a.img"), s.disk("b.img")])
    s.up()
    quiet(n, 2, "before the setup")


@test("Idle with a mirror: no access to the disks at all")
def idle(s):
    n = s.mirror()
    s.synced()
    quiet(n, 2, "with a mirror")
    n.is_mirror = False


# --- Report ---

# No test runs for ever, whatever it waits for. The longest one, "way_back", needs 34 minutes. The two "idle" get their waiting on top
LIMIT = 45


class TooLong(Exception):
    """Not a Failed: some tests go on after one of those"""


def limit(seconds):
    """After this time the test fails, at the line where it is"""
    def ends(*_):
        raise TooLong(f"not finished after {seconds // 60} minutes, in: " + " < ".join(f"{x.name} line {x.lineno}" for x in reversed(traceback.extract_stack()[:-1]) if x.filename.endswith("tests.py"))[:300])
    signal.signal(signal.SIGALRM, ends)
    signal.alarm(seconds)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--work", default="/tmp/feather-tests")
    ap.add_argument("--report")
    ap.add_argument("--results", help="the same for other programs, as JSON")
    ap.add_argument("--only", default="")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--prepare", metavar="FOLDER", help="makes a NAS with a mirror and an account there, instead of testing")
    ap.add_argument("--prepared", metavar="FOLDER", help="the tests that only need such a NAS begin with this one")
    ap.add_argument("--part", default="1/1", metavar="2/3", help="of a test with cases, see Suite.case()")
    a = ap.parse_args()
    part = tuple(int(x) for x in a.part.split("/"))
    s = Suite(open(a.image, "rb").read(), a.work, a.prepared, part)
    for d in os.listdir(a.work):  # of an earlier run
        if os.path.isdir(os.path.join(a.work, d)):
            shutil.rmtree(os.path.join(a.work, d), ignore_errors=True)
    if a.prepare:
        s.prepare(a.prepare)
        return
    results, names, cases = [], [], []
    for title, f in TESTS:
        if a.only and not re.search(a.only, f.__name__):
            continue
        print(f"----  {title}", flush=True)
        t, first = time.time(), len(NOTES)
        s.asked, s.did = [], []
        try:
            limit(int((LIMIT + (IDLE_MINUTES if f in (idle, idle_new) else 0)) * 60 * emu.SLOW))
            f(s)
            check(s.did or part[1] == 1, f"there is no case for part {a.part}: this test has {len(s.asked)}")
            r, why = "ok", ""
        except Failed as e:
            r, why = "FAILED", str(e)
        except Exception as e:  # noqa: a broken test is a failed test
            r, why = "FAILED", f"{type(e).__name__}: {e}"
            traceback.print_exc()
        limit(600)  # for cleaning up. If that hangs, everything ends here
        # Keep the disks of a failed test for a look, delete all others at once
        if s.nas and r != "ok":
            s.nas.kill()
            s.nas.is_mirror = False  # the next test starts fresh
            os.rename(s.nas.work, os.path.join(a.work, f"failed-{f.__name__}"))
        for d in os.listdir(a.work):
            p = os.path.join(a.work, d)
            alive = s.nas and s.nas.work == p and (getattr(s.nas, "is_mirror", False) or s.nas.alive())
            if os.path.isdir(p) and not d.startswith("failed-") and not alive:
                shutil.rmtree(p, ignore_errors=True)
        results.append((title, r, why, time.time() - t, NOTES[first:]))
        names.append(f.__name__)
        cases.append((s.asked, s.did))
        print(f"{r:6}{title} ({time.time() - t:.0f} s) {why}", flush=True)
    if s.nas:
        s.nas.kill()
        shutil.rmtree(s.nas.work, ignore_errors=True)
    for d in os.listdir(a.work):
        if d.startswith("update-"):
            os.unlink(os.path.join(a.work, d))
    bad = sum(r != "ok" for _, r, *_ in results)
    if a.results:
        with open(a.results, "w", encoding="utf-8") as f:
            json.dump([{"name": n, "title": t, "ok": r == "ok", "why": w, "seconds": round(d), "notes": notes, "part": a.part, "cases": asked, "tried": did}
                       for n, (t, r, w, d, notes), (asked, did) in zip(names, results, cases)], f)
    if a.report:
        write_report(a.report, a.image, results, bad)
    sys.exit(bool(bad))


def write_report(path, image, results, bad):
    def cell(x):
        return str(x).replace("|", "\\|").replace("\n", " / ")
    out = ["# Emulator test report", "",
           f"Image: `{os.path.basename(image)}`, {os.path.getsize(image):,} bytes, SHA-256 `{sha(image)[:16]}…`  ",
           f"Date: {time.strftime('%Y-%m-%d %H:%M')} UTC  ",
           f"Result: **{len(results) - bad} of {len(results)} passed**", "",
           "QEMU `versatilepb` (ARM926, 256 MB). **Times and memory are emulator numbers.** They say nothing about the",
           "speed of the NAS. Board chips (Marvell SATA, network, crypto, clock, real fan) are not emulated.", "",
           "| Test | Result | Time |", "|---|---|---|"]
    out += [f"| {cell(t)} | {'ok' if r == 'ok' else '**FAILED** ' + cell(w)[:600]} | {d:.0f} s |" for t, r, w, d, _ in results]
    out += ["", "## Measured along the way", "", "| What | Value |", "|---|---|"]
    out += [f"| {cell(k)} | {cell(v)} |" for *_, notes in results for k, v in notes]
    sizes = os.path.join(os.path.dirname(image), "sizes.txt")
    if os.path.exists(sizes):
        out += ["", "## Sizes in bytes", "", "```", open(sizes).read().rstrip(), "```"]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")


if __name__ == "__main__":
    os.chdir(HERE)
    main()
