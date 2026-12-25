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
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
import zlib

import emu
from emu import Disk, Nas, mark, settings_block

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = []
NOTES = []
PW = "geheim-12345"


class Failed(Exception):
    pass


def check(ok, what):
    if not ok:
        raise Failed(what)


def note(name, value):
    NOTES.append((name, value))
    print(f"      {name}: {value}", flush=True)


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
    def __init__(self, image, work, prepared=None):
        self.image, self.work, self.prepared = image, work, prepared
        os.makedirs(work, exist_ok=True)
        self.key = os.path.join(work, "id")
        if not os.path.exists(self.key):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key], check=True)
        self.pub = open(self.key + ".pub", "rb").read()
        self.nas = None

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
        check(self.nas.wait(lambda: {"healthy", "first-start"} & set(self.nas.ssh("ls /run/feather").split()), 90), "ready, but never confirmed")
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
        n = self.fresh("mirror")
        self.a, self.b = self.disk("a.img"), self.disk("b.img")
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


@test("A first start that nobody confirms goes back to QTS; without a disk it restarts")
def unconfirmed(s):
    n = s.fresh("unconfirmed")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b], extra=SHORT)
    check(n.ended(400) == "reset", "two disks: no restart")
    check("nobody confirmed this start" in n.console(), "restarted for another reason: " + n.console()[-500:])
    check(n.start(disks=[a, b]) == "QTS", "QTS does not come next")
    n.start(image=s.image, extra=SHORT)
    check(n.ended(400) == "reset", "no disk: no restart")
    check("nobody confirmed this start" in n.console(), "no disk, another reason: " + n.console()[-500:])
    # start-guard alone, when "healthy" is broken
    n.start(image=s.image, extra=SHORT)
    check(n.reachable(), "SSH")
    n.ssh("kill -9 $(ps | grep -v grep | grep feather/healthy | awk '{print $1}')")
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
    early(lambda: check(n.reboot() == "reset", "no restart"), "a", "restart on request")
    early(lambda: (n.ssh("poweroff"), n.ended()), "a", "power-off on request")
    early(n.kill, "a", "power cut")
    early(lambda: (n.sh("/usr/lib/feather/rescue-once"), n.reboot()), "QTS", "rescue")

    def broken():
        n.sh(ruin("/usr/bin/featherd", "web"))
        check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 125, 200, 5), "time")
        check("healthy" not in n.sh("ls /run/feather || true").split(), "healthy without a web page")
        n.reboot()
    early(broken, "a", "a start whose page stays dead for two minutes")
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

    def get(path, *what, **more):
        return raw("/get/" + ask("get", path, *what)[-1]["id"], **more)

    share = {"user": f"robin%{PW}", "share": "Our photos"}
    who = n.sh("for p in $(pidof feather-ctl); do tr '\\0' ' ' < /proc/$p/cmdline | grep -q 'feather-ctl files' && cat /proc/$p/status; done; true")
    of = lambda k: re.search(rf"^{k}:\s*(.*)$", who, re.M).group(1).split()
    check(of("Uid") == ["1000"] * 4 and of("CapEff") == ["0" * 16] and of("NoNewPrivs") == ["1"], f"rights of the file helper: {who}")
    check(of("Seccomp") == ["2"], f"the file helper can start programs: {who}")

    if "Recycle bin" not in names():
        # Made by a version that knew no recycle bin. The page must know that, and one can switch it on there
        check(ask("list")[0]["bin"] is False, "the page offers a recycle bin that is not there")
        text = raw("/api/files", f"do=del&path={q('Our photos')}&name=bild.bin&how=bin".encode())[1].decode()
        check("no recycle bin" in text and "bild.bin" in names(), f"deleted although there is no recycle bin: {text}")
        b.do("share", "bin", "Our photos", "on")
        check(ask("list")[0]["bin"] is True and "Recycle bin" in names(), "the recycle bin was not switched on")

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
    check(code == 200 and "three.bin" in names("Recycle bin/Trip"), f"replace: {code} {text}")
    ask("del", "", "Trip", how="bin")
    check("Trip" not in names() and {"one.bin", "two.bin", "four.bin"} <= set(names("Recycle bin/Trip")), f"a whole folder: {names('Recycle bin/Trip')}")
    out = n.smb("cd \"Recycle bin\\Trip\"; get one.bin back.bin", **share)
    check(n.code == 0 and open(os.path.join(n.work, "back.bin"), "rb").read() == want, f"deleted files over SMB: {out}")
    ask("back", "Recycle bin", "Trip")
    check(set(names()) == {"Recycle bin", "bild.bin", "Second", "Trip"} and "two.bin" in names("Trip"), f"put back: {names()}")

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
    old = names("Recycle bin")
    if old:
        ask("del", "Recycle bin", *old, how="gone")
    check(set(names()) == {"Recycle bin", "bild.bin"} and not names("Recycle bin"), f"left over: {names()} {old}")
    mem = n.sh("for p in $(pidof feather-ctl featherd); do echo $(tr '\\0' ' ' < /proc/$p/cmdline) $(grep VmRSS /proc/$p/status); done")
    note("Memory of the page's programs", mem.replace("\n", ", "))
    bad = [x for x in n.sh("sv status /etc/sv/*").splitlines() if not x.startswith("run:")]
    check(not bad, f"services not running: {bad}")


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
    here = lambda: int(n.sh(f"ls '{base}/Many' 2> /dev/null | wc -l"))
    pid, _, _, soft, hard = helper()
    check(soft == hard == 64 << 20, f"limit of the file helper: {soft} {hard}")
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
    n.start(image=s.image, settings="flash", disks=disks)
    s.up()
    n.sh("echo frozen > /sys/block/md0/md/sync_action")
    b = Browser(n)
    check(b.ask("/api/login", [("name", "robin"), ("password", PW)])[0] == 200, "login")

    # Not one of these may wait for the next time that the journal is written by itself
    for x in ("name", "bin", "back"):
        put(f"{top}/{x}", x.encode())
    steps = [("a new folder", lambda: do("new", top, "folder"), {"folder"}, set()),
             ("another name", lambda: do("name", top, "name", to="other name"), {"other name"}, {"name"}),
             ("deleted", lambda: do("del", top, "bin", how="bin"), set(), {"bin"}),
             ("put back", lambda: (do("del", top, "back", how="bin"), do("back", top + "/Recycle bin", "back")), {"back"}, set())]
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
    page("back", "Our photos/Recycle bin", "Trip")
    check(tidied(40) == set(), "not everything was taken out")
    # Dragged into the bin as a whole. Its files have not been touched for 40 days, but that is not when they were deleted
    smb('rename Trip "Recycle bin/Trip"')
    for days in (0, 1, 27):
        there = tidied(days)
        check(there == all_, f"deleted less than 30 days ago, and only this is left: {there}")
    check(tidied(5, even=False) == all_, "a clock that has just jumped ahead has emptied the bin")
    check(tidied(0) == set(), "after more than 30 days they are still there")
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
    # 40 days go by
    n.sh(f"date -u -s @{int(time.time()) + 40 * 86400}")
    n.ssh("dd if=/dev/zero of=/srv/data/fill bs=1M; dd if=/dev/zero of=/srv/data/fill2 bs=4k; dd if=/dev/zero of=/srv/data/fill3 bs=1; sync", seconds=900)
    check(n.ssh("df -k /srv/data | awk 'NR == 2{print $4}'") == "0", "the disk is not full")
    for what, r in (("delete", delete("open/closed", "deleted")), ("replace", put("open/closed/replaced", b"", "replace"))):
        check(r.get("ok") is False and "space" in json.dumps(r), f"{what} in the closed folder: {r}")
    check(read("open/closed/deleted") == read("open/closed/replaced") == "open/closed", "not everything has stayed where it was")
    marc = {"user": f"marc%{PW}", "share": top}
    out = n.smb('cd "Recycle bin"; ls', **marc)
    check("deleted" not in out and "replaced" not in out, f"in the bin: {out}")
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
    out = n.smb('get "Recycle bin/open/closed/deleted" back', **marc)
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
    check(names_[:2] == ["sda", "sdb"] and "sdd" not in names_, f"{d}")
    n.ssh("/usr/lib/feather/disks setup single sdd")
    check(refused(n), f"the USB disk was accepted: {n.code} {n.err}")
    n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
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
    bad = [x for x in n.sh("sv status /etc/sv/*").splitlines() if not x.startswith("run:")]
    check(not bad, f"services not running: {bad}")
    restarts = n.sh("for s in /etc/sv/*; do cat $s/supervise/stat; done | sort | uniq -c")
    note("Services", restarts)
    check(n.reachable(), "unreachable")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check([x["state"] for x in d["disks"]] == ["member", "member"] and d["modes"] == [], f"{d}")
    check(s.a.has_area() and s.b.has_area(), "the boot area did not survive the setup")
    # The test put settings without a mark on the disks, like version .4. Now they have the mark of this NAS
    check([d.settings()[-1][1] for d in (s.a, s.b)] == [mark()] * 2, f"marks: {[(b[0], b[1]) for d in (s.a, s.b) for b in d.settings()]}")
    check(re.search(r"^rootfs / \S+ \S*nosuid", n.sh("cat /proc/mounts"), re.M), "programs can still become root: " + n.sh("grep ' / ' /proc/mounts"))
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
    # Deleted files, also when the page changes the rules later
    check(exists(n, "/srv/data/Family/Recycle bin/Private/n.bin"), "not in the bin: " + n.ssh("find /srv/data/Family"))
    fails("marc", 'cd "Recycle bin"; cd Private; get n.bin back.bin', "reads a deleted file")
    # Only open
    n.sh(ctl + "folder access Family Private anna=write marc=read")
    works("marc", "cd Private; get a.bin back.bin; cd in; get b.bin back.bin", "may open again")
    for c in ("put src.bin Private/n.bin", "put src.bin Private/in/b.bin", "del Private/in/b.bin", "mkdir Private/x", "rename Private/a.bin a.bin"):
        fails("marc", c, c)
    fails("marc", 'cd "Recycle bin"; cd Private; get n.bin back.bin', "gets back what was closed")
    check(n.sh("sha256sum /srv/data/Family/Private/in/b.bin").startswith(want), "changed by somebody who may only open it")
    # The security tab and smbclient's chmod do nothing
    n.smb("cd Private; setmode a.bin +r; chmod 777 a.bin", **who["marc"])
    check(n.sh("stat -c '%u %a' /srv/data/Family/Private /srv/data/Family/Private/a.bin").split("\n")[0] == "0 770", "rights changed over SMB")
    # Copies to a closed folder, as the button on the front makes them
    n.sh("mkdir -p /tmp/stick/deep; echo hi > /tmp/stick/deep/x.txt; /usr/lib/feather/feather-tool copy /tmp/stick /srv/data/Family/Private/stick /run/feather/usb.json")
    n.sh(ctl + "folder access Family Private anna=write")
    works("anna", "cd Private; cd stick; cd deep; get x.txt back.txt; del x.txt", "uses the copy")
    fails("marc", "cd Private; cd stick; ls", "sees the copy")
    # Whoever is shut out moves the folder around it into the bin. Nothing empties it without a question
    n.sh(ctl + "folder same Family Private")
    works("anna", "mkdir Around; rename Private Around/Private", "puts it into another folder")
    n.sh(ctl + "folder access Family Around/Private anna=write")
    works("marc", 'rename Around "Recycle bin/Around"', "moves both into the bin")
    n.sh(ctl + "share empty-bin Family", seconds=120)
    kept = "/srv/data/Family/Recycle bin/Around/Private/in/b.bin"
    check(n.sh(f"sha256sum '{kept}'").startswith(want), "emptying the bin has deleted a closed folder")
    works("anna", 'rename "Recycle bin/Around" Around; rename Around/Private Private; rmdir Around', "takes it back")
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
    n.sh(ctl + "share remove Family; rm -rf /srv/data/Family /tmp/stick; " + ctl + "user remove marc; " + ctl + "user remove anna", seconds=200)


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
    # "Both" changes between two lists, tv is in neither. "Turn" has rules or none. In each round, one more folder is closed
    # to marc and tv. It has deleted files in 12 places in the bin. Every second cut aims at the moment when some of them are closed
    # and the folder is not. That needs luck: if it was too late, it aims again up to 4 times, also at an earlier place
    steps = ["Both anna=write marc=read", "$c-$r anna=write", "Both anna=read", "Turn anna=write", "Turn"]
    lines = " ".join(f"{ctl} folder {'access' if '=' in x else 'same'} Rules {x} || exit; echo {i};" for i, x in enumerate(steps))
    levels = {"Both": [{"anna": "rw", "marc": "r", "tv": ""}, {"anna": "r", "marc": "", "tv": ""}],
              "Turn": [{"anna": "rw", "marc": "", "tv": ""}, dict.fromkeys(people, "rw")]}
    with open(os.path.join(n.work, "w.txt"), "w") as f:
        f.write("w")

    def can(p, commands):
        out = n.smb(commands, user=f"{p}%{PW}-{p}", share="Rules")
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
            out = can(q, "; ".join(f"get {c}-{i}/f.txt a; " + "; ".join(f'get "Recycle bin/{c}-{i}{x}/f.txt" b' for x in places) for i in rows))
            for i in rows:
                own, deleted = opened(out, f"{c}-{i}\\f.txt"), sum(opened(out, f"Recycle bin\\{c}-{i}{x}\\f.txt") for x in places)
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
    n.sh(f"{ctl} share remove Rules; rm -rf {top}; " + "; ".join(f"{ctl} user remove {p}" for p in people), seconds=200)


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
    time.sleep(60)
    note("Lines after a minute with a file server that cannot start", f"{ours()} of the file server, {lines()} in all")
    check("this line is wrong" in n.sh("dmesg"), "the log does not say why the file server does not start")
    check(still() and ours() < 60, f"a file server that cannot start fills the log: {n.sh('dmesg | tail -20')}")
    n.sh("cp /tmp/good /etc/ksmbd/ksmbd.conf")
    check(n.wait(lambda: n.ssh("/usr/lib/feather/sharing; echo $?") == "0", 60, 2), "the file is right again, but the file server does not come back")
    time.sleep(10)
    n.sh("ksmbd.control --reload; /usr/lib/feather/sharing")
    check("Reloaded config" in n.sh("dmesg"), "after such a loop the file server says nothing any more")
    # A crash first, and only then the wrong line: the log must not stop at the crash
    time.sleep(20)  # one that has worked for less is still part of the loop above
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
    time.sleep(45)
    log, more = n.sh("dmesg"), tried() - before
    check(more > 0, f"{more} tries in 45 s: this proves nothing")
    check("wrong for" not in log, f"the same line of the same file is told again: {log[-1500:]}")
    n.sh("read -r count last said quiet < /run/feather/ksmbd.again; echo \"$count $last -600 $quiet\" > /run/feather/ksmbd.again")
    check(n.wait(lambda: "wrong for the third time" in n.sh("dmesg"), 90, 3), f"the log does not have the reason again after ten minutes: {n.sh('dmesg | grep ksmbd | tail -20; cat /run/feather/ksmbd.again')}")
    n.sh("cp /tmp/good /etc/ksmbd/ksmbd.conf")
    check(n.wait(lambda: n.sh("/usr/lib/feather/sharing; echo $?") == "0", 90, 2), "it does not come back after the second loop")
    # Its worker crashes again and again, and it waits longer. It must end all the same when it is told to
    for i in range(6):
        check(n.wait(lambda: n.sh(worker), 15, 0.5), f"no worker after {i} crashes")
        n.sh(f"kill -ABRT $({worker})")
    time.sleep(3)
    check(n.sh("pidof ksmbd.mountd | wc -w") == "1" and n.sh(worker) == "", "it does not wait: this proves nothing")
    n.ssh("sv -w 10 stop ksmbd", seconds=60)
    check(n.code == 0 and n.sh("pidof ksmbd.mountd || true") == "", f"it does not end while it waits: {n.code} {n.err}")
    n.sh("sv start ksmbd")
    check(n.wait(lambda: n.sh("/usr/lib/feather/sharing; echo $?") == "0", 60, 2), "it does not start again")
    # A program that begins to answer and then hangs, or ends badly, is not a healthy one
    head = "printf '%28s    %s\\n' Name Comment"
    for what, script, want in (("hangs after the headline", f"{head}; exec sleep 60", False), ("fails after the headline", f"{head}; exit 1", False), ("has no headline", "echo Listed mountd shares", False), ("answers", head, True)):
        n.sh("mkdir -p /tmp/fake; cat > /tmp/fake/ksmbd.control; chmod 755 /tmp/fake/ksmbd.control", data=f"#!/bin/sh\n{script}\n".encode())
        n.ssh("PATH=/tmp/fake:$PATH /usr/lib/feather/sharing", seconds=60)
        check(n.code == 0 if want else refused(n), f"ksmbd.control {what}, and \"sharing\" ends with {n.code} {n.err}")
    n.sh(f"rm -rf /tmp/fake /tmp/good; {ctl} share remove Private; {ctl} user remove eva; rm -rf /srv/data/Private", seconds=120)


class Copy:
    """A copy with smbclient that we feed through a pipe, 1 MB per second, until finish(). So it is certainly under way when something
    happens, and it never stands still: smbclient gives up after 20 s without progress, and the file server after 5 s, whatever else happens"""
    PIECE = 512 << 10

    def __init__(self, n, user, password, share, data, put=None, get=None):
        self.put, self.data, self.done, self.broken, self.fast = put, data, 0, False, threading.Event()
        self.name = f"{user}'s copy {'to' if put else 'from'} the NAS"
        self.log = os.path.join(n.work, f"{user}-{'put' if put else 'get'}-{time.monotonic_ns()}.txt")
        self.p = subprocess.Popen(["smbclient", f"//127.0.0.1/{share}", "-p", str(n.ports[445]), "-U", f"{user}%{password}", "-m", "SMB3", "-c",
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
            self.fast.wait(0.5)

    def said(self):
        with open(self.log, encoding="utf-8", errors="replace") as f:
            return f"after {self.done >> 20} MB: {f.read().strip()[-300:]}"

    def moves(self, seconds=60):
        """Does it still get on? From now on, not some time before"""
        start, end = self.done, time.monotonic() + seconds
        while time.monotonic() < end and not self.broken and self.done < min(start + (4 << 20), len(self.data)):
            time.sleep(0.1)
        return self.done > start and not self.broken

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
        check(n.wait(lambda: connected() == 4, 20, 0.3), f"{what}: {connected()} connections instead of one for each of the four copies")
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
    for day in ("2000-01-01", "2039-06-01"):
        n.sh(f"date -u -s '{day} 12:00:00'")
        said = [b.ask("/api/" + x)[0] for x in ("state", "live")] + [Browser(n).ask("/api/login", [("name", "robin"), ("password", PW)])[0]]
        b.do("user", "passwd", "anna", secret=PW)
        out = n.smb("ls", user=f"robin%{PW}", share=next(f for f in folders if asked[f][""]["robin"] != "none"))
        check(said == [200] * 3 and n.code == 0, f"on {day}: page {said}, {out}")
    n.sh(f"date -u -s @{int(time.time())}")
    note("Random rules, compared on the page and with smbclient", f"{states} states, {compared} times person and place, no difference (seed {seed})")
    for f in folders:
        b.do("share", "remove", f)
    for p in who[1:]:
        b.do("user", "remove", p)
    n.sh("rm -f /etc/feather/admin /etc/feather/setup-done; sv restart web; ksmbd.adduser --delete robin; " + ctl + "people apply; cd /srv/data && rm -rf " + " ".join(f"'{f}'" for f in folders), seconds=200)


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

    def raw(what):
        r = subprocess.run([sys.executable, os.path.join(HERE, "smb_raw.py"), str(n.ports[445]), f"nas%{PW}", "Files", what],
                           capture_output=True, text=True, timeout=120 * emu.SLOW)
        check(r.returncode == 0, f"smb_raw.py {what}: {r.stderr[-600:]}")
        return json.loads(r.stdout)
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
        check(n.wait(lambda: s.status()["missing"] == 0, 120, 2), f"disk {gone} was not taken back: {s.status()} {n.ssh('dmesg | tail -20')}")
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
    check(n.wait(lambda: "was used alone for a while and has files that" in n.ssh("cat /run/feather/alerts/mirror"), 60), "no message for the owner")
    lost = "sda" if files == ["b1.txt"] else "sdb"
    n.sh(f"/usr/lib/feather/disks replace {lost}", seconds=200)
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
    check(n.wait(lambda: s.status()["missing"] == 0, 120, 2), "not complete again")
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
    check(json.loads(n.sh("cat /run/feather/board.json"))["fan"], "board service died")
    out = n.smb("del fill; del big*.bin; put src.bin fits.bin; del fits.bin")
    check(n.code == 0 and "FULL" not in out, f"after making space: {out}")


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
    n = s.mirror()
    data = make_update(s, s.image, "2099.02.01")

    sent = []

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
    n.reboot()
    s.again([s.a, s.b], neighbour=False, host=True)
    n.sh("sv stop time")  # this NAS may reach a time server, and then it would not stay noon
    at_noon(n)
    server = lambda path: n.sh(f"echo 'url = http://10.0.2.2:{srv.server_port}/{path}' > /etc/feather/update.conf")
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
    out = n.sh("cat /tmp/end.log; df -k /run | awk 'NR == 2{print $3}'; ls /run/feather | grep -c update.d || true")
    check("code 1" in out and "incomplete" in out and int(out.split()[-2]) < 2000 and out.split()[-1] == "0", f"after an endless answer: {out}")
    check(len(sent) < 400, f"{len(sent) / 16:.0f} MB were sent")
    note("Update server with a wrong signature, a web page, an endless answer", f"refused with a message; the endless one ended after {len(sent) / 16:.0f} MB")
    server("f.img")
    got = json.loads(n.sh("/usr/lib/feather/update check"))
    check(got["online"] and got["version"] == "2099.02.01" and got["notes"] == "Test 2099.02.01" and got["bytes"] == len(data) - 512, f"{got}")
    out = n.sh("/usr/lib/feather/update install", seconds=300)
    check("2099.02.01 is ready" in out, out)
    n.sh("/usr/lib/feather/boot-ctl good; echo 'url = http://10.0.2.2:9/x' > /etc/feather/update.conf")
    got = json.loads(n.sh("/usr/lib/feather/update check"))
    check(got["online"] is False and got["version"] == "", f"offline: {got}")
    n.sh("rm /etc/feather/update.conf")
    srv.shutdown()
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True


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
    n.sh("mkdir /tmp/f && tar -C /tmp/f -xf - && [ ! -e /dev/mtdblock4 ] && printf 'crc fn_boot=x\\0' > /dev/mtdblock4", data=buf.getvalue())
    check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 185, 300, 3), "the scripts want three minutes")
    dry = n.sh("cd /tmp/f; sh write-boot-area.sh image mtd4.bin", seconds=200)
    check("DRY RUN finished" in dry and "writing " not in dry, dry)
    if not write:
        n.sh("rm -r /tmp/f /dev/mtdblock4")
        return dry
    check(dry.count("image b is gone") == 2, dry)
    out = n.sh("cd /tmp/f; sh write-boot-area.sh image mtd4.bin --write", seconds=200)
    check("BOOT AREA VERIFIED on: sda sdb" in out, out)
    out = n.sh("cd /tmp/f; sh arm.sh on --write; sync; rm -r /tmp/f /dev/mtdblock4", seconds=100)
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
    for left, owner in ((False, mark(emu.OTHER_MAC)), (True, mark(emu.OTHER_MAC)), (None, mark(emu.OTHER_MAC)), (False, None)):
        what = f"{'marked' if owner else 'without a mark'}, {'left' if left else 'plugged in later' if left is None else 'right'}"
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
    # Now somebody decides to use it. (This last one has no mark, and its number is far above ours)
    n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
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
    check(n.wait(lambda: '"run"' not in json.dumps(b.ask("/api/live")[1].get("job", "")), 60, 2), f"{b.ask('/api/live')}")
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
    check(n.code != 0 and "used longer" in n.err and "Nothing was changed" in n.err, f"retry: {n.code} {n.err}")
    n.sh("rm -f /run/feather/alerts/settings-late")  # that alone would refuse it already
    n.ssh(f"/usr/lib/feather/disks replace {dev}", seconds=300)
    check(n.code != 0 and ("used longer" in n.err or "newer settings" in n.err), f"the disk with the newest files was erased: {n.code} {n.err}")
    n.reboot()
    s.boot([s.a, None])
    s.up()
    check(has() == [True, True], f"disk 1 has lost files: {n.sh('ls -la /srv/data/Files')}")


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

    for how, state, first in ("forget", "new", 0), ("lost", "lost", 1):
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
    without_settings("forget")
    s.boot([a, None])
    s.up()
    n.sh("/usr/lib/feather/disks adopt " + json.loads(n.sh(LIST))["disks"][0]["detail"], seconds=400)
    check("This is one of two separate disks. The other one is not there" in notes(n), f"nobody says that there is a second one: {notes(n)!r}")
    n.reboot()
    s.boot([a, b])
    s.up()
    d = {x["name"]: x for x in json.loads(n.sh(LIST))["disks"]}
    check(d["sdb"]["files"] is True and n.ssh("mountpoint -q /srv/data2 && echo yes") == "", f"{d}")
    code, said = by_page(n, "disks", "plan", "repair", "sdb")
    check(code != 0 and "ERASE MY FILES" in said, f"offered as a second copy: {code} {said}")
    n.ssh("/usr/lib/feather/disks replace sdb", seconds=300)
    check(n.code != 0 and "ERASE MY FILES" in n.err, f"the script has erased: {n.code} {n.err}")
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
    for what, sector, once, wiped in (("the table, once", 0, True, ()), ("the table", 0, False, ()), ("the table is wiped", None, False, ((0, 2048), (head, 8))),
                                      ("the papers are wiped", None, False, ((papers, 8),)), ("the papers of md", papers, False, ())):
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
    # A disk that can be read again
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
    for how in "setup", "forget":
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


@test("Buttons: reset does nothing, copy button is seen")
def buttons(s):
    n = s.mirror()
    names = n.sh("cat /proc/bus/input/devices | grep -i name || true")
    if "started on /dev/ttyAMA1, 0 button" in n.sh("dmesg"):
        note("Buttons", f"no emulated input device has these keys ({names}); only the script was tested, with USB sticks")
        return
    n.sh("dmesg -c > /dev/null")
    n.command("send-key", keys=[{"type": "qcode", "data": "copy"}])
    check(n.wait(lambda: "copy button pressed" in n.ssh("dmesg"), 20), "the copy button was not seen")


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
    for delay in (1, 3, 10):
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
    time.sleep(25)
    n.fault(0, fail=True)
    out = n.smb("put src.bin x.bin")
    n.sh("sync", seconds=300)
    check(n.wait(lambda: s.status()["missing"] == 1, 120, 3), f"{s.status()}")
    time.sleep(45)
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
    time.sleep(60)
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
    time.sleep(10)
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
    time.sleep(25)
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
    time.sleep(45)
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
    time.sleep(40)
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
    for what, a, b in ("no notes, as after an update", "", ""), ("only one note", None, ""), ("an old note", "aaaaaaaa:bbbbbbbb:cccccccc:dddddddd", None):
        if a is not None:
            s.a.partner(a)
        if b is not None:
            s.b.partner(b)
        s.again([s.a, s.b])
        check(n.wait(whole, 60, 3) and belong(s.a, s.b), f"{what}: {s.status()} {alerts(n)} {s.a.partner()} {s.b.partner()}")
        n.reboot()
    # A disk that was only pulled out and put back: by itself, as always
    s.again([s.a, None])
    n.sh("echo x > /srv/data/Files/alone; sync")
    n.reboot()
    s.again([s.a, s.b])
    check(n.wait(whole, 120, 3), f"pulled out and put back: {s.status()} {alerts(n)}")
    n.reboot()
    # The same with equal numbers of md, as in a moment when one disk is lost a little before the other one (test "vanished"). Started together, md
    # would take both for complete, and what is missing on one of them would stay missing without a word
    for alone, back in ((s.a, s.b), (s.b, s.a)):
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
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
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
    check(n.wait(lambda: s.status()["action"] == "recover" and "mirror:" not in alerts(n), 60, 2), f"it cannot be replaced: {s.status()} {alerts(n)}")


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
    time.sleep(30)  # "watch" has seen the last disk alone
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
    time.sleep(45)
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

    # A block of inodes, and the file system wants to be checked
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
    off()
    place = fs_block(s.a, at, "blocks /Files/many/f40")
    start(place)
    got = sums()
    check(sorted(set(want) - set(got)) == ["f40"] and all(got[x] == want[x] for x in got), f"a file: {sorted(set(want) - set(got))}")
    out = n.smb("mkdir saved")
    check(n.code == 0 and "NT_STATUS" not in out and "readonly:" not in alerts(n) and "data:" not in alerts(n), f"a file: saving must go on: {out} {why()}")

    # A folder is damaged, and one that is checked after it cannot be read. "-p" ends at the first one, and "-fn" gives up there. So the repair
    # meets the place that cannot be read: it must end there and not write over it (rootfs/patches/e2fsprogs)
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
        time.sleep(25)  # "watch" has seen the disk alone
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
        time.sleep(30)  # everything that "watch" starts then is done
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
    after("an error in the file system", "echo test > /sys/fs/ext4/md0/trigger_fs_error")
    after("one place", small, [[AREA_END + 300_000, 6_000_000]])
    after("everything", small, everything)
    # The same while a new disk is being filled: if ext4 stops by itself, no disk has refused anything, and the filling goes on after the restart
    n.reboot()
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    n.sh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 2) and belong(s.a, new), why())
    n.sh("echo test > /sys/fs/ext4/md0/trigger_fs_error")
    check(n.wait(lambda: "readonly: Nothing is saved any more" in alerts(n), 90, 2), why())
    time.sleep(30)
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
    for what in "a normal restart", "one goes on refusing, and is thrown out", "only the second one is there at the next start", "a power cut before anybody has looked":
        s.boot([s.a, s.b], odd=True)
        s.up()
        s.synced()
        place = find(s.a, b"OLDCONTENT")
        time.sleep(30)  # the bitmap has nothing any more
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
        if what == "a normal restart":  # a restart in the middle of such a comparison: it begins again
            s.boot([s.a, s.b])
            s.up()
            s.synced()
            n.sh("echo 3000 > /proc/sys/dev/raid/speed_limit_max; echo 1000 > /proc/sys/dev/raid/speed_limit_min; : > /etc/feather/compare")
            check(n.wait(lambda: s.status()["action"] == "check", 120, 1) and wish(), f"{what}: not compared: {s.status()}")
            time.sleep(25)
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
        # For the next round, the text to look for
        s.boot([s.a, s.b])
        s.up()
        n.sh(middle(s, n, "OLDCONTENT") + "; rm -f /etc/feather/notes/*; /usr/lib/feather/settings save; sync")
        s.synced()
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
        time.sleep(25)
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
    time.sleep(30)  # the bitmap has nothing any more
    cut_between(s, 1, s.a, place, "NEWCONTENT", busy=True)
    # Only then md took the marks for old ones: something was written completely since the mirror is in use, see bitmap_load
    cleared = struct.unpack("<4x4x16xQQ", s.a.read(AREA_END + 16, 1)[:40])
    check(cleared[1] == s.a.md_events(), f"the marks would be kept anyway, this test proves nothing: {cleared} {s.a.md_events()}")
    s.boot([s.a, None])
    s.up()
    n.reboot()
    s.boot([s.a, s.b])
    s.up()
    check(n.wait(lambda: s.status()["missing"] == 0, 120, 3), f"not taken back: {s.status()} {alerts(n)}")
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
    n.sh("cp $(which mdadm) /run/real-mdadm; printf '#!/bin/sh\\n[ \"$1\" != --grow ] || exec sleep 600\\nexec /run/real-mdadm \"$@\"\\n' > /run/held-mdadm; chmod 755 /run/held-mdadm; "
         "mount --bind /run/held-mdadm $(readlink -f $(which mdadm)); /usr/lib/feather/disks replace sdb > /dev/null 2>&1 &")
    check(n.wait(lambda: "sleep 600" in n.sh("ps"), 120, 1) and not belong(*disks), f"{s.status()} {n.sh('ps | grep mdadm; cat /proc/mdstat')}")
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
    stored = lambda: n.sh("for i in 0 4; do dd if=/dev/mtdblock0 bs=64k skip=$i count=1 2> /dev/null | tail -c +513 | gunzip 2> /dev/null | tar -xOf - ./etc/feather/data.conf 2> /dev/null; done; true")
    check("mode=single" in stored() and "mode=mirror" not in stored(), f"the settings were stored, or cannot be read, this test proves nothing: {stored()}")
    n.kill()
    # The number of one of them was not stored any more. The complete one, here disks[0], decides. Never "ok" with only one disk in use, and "Replace" is a way out
    for d in disks:
        subprocess.run(["cp", "--sparse=always", d.path, d.path + ".before"], check=True)
    for old_says_one in True, False:
        for order in 1, -1:
            for d in disks:
                subprocess.run(["cp", "--sparse=always", d.path + ".before", d.path], check=True)
            disks[0 if old_says_one else 1].md_halves(1)
            n.start(image=s.image, settings="flash", disks=disks[::order])
            s.up()
            what = f"the {'complete' if old_says_one else 'new'} one says 1, {'first' if order == 1 else 'second'} bay is the complete one"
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
    check(n.wait(lambda: "was used alone for a while and has files that" in alerts(n) or "was used longer than" in alerts(n), 60, 3) and s.status()["missing"] == 1, f"{s.status()} {alerts(n)}")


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
        out = n.ssh(f"/usr/lib/feather/disks replace {other()}", seconds=300) + n.err
        check("still has files that the disk in use could not store" in out and s.status()["missing"] == 1 and said(), f"{what}: {out} {s.status()} {alerts(n)}")

    for what in ways:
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
            time.sleep(30)
            n.sh("echo 1 > /sys/block/sdb/device/delete; " + block.replace("count=1", "count=1 " + near) + RESCAN)
            held_back(what)
            n.reboot()
        else:
            if "after some rest" in what:
                time.sleep(40)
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
    place, good = kept_by_partner(s, ("a normal restart with one disk, something is written next to it", "a normal restart with one disk, three files are saved", "loose for some seconds, no restart"))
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
    out = n.ssh(f"/usr/lib/feather/disks replace {other}", seconds=300) + n.err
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
    for what in ways:
        for d in (s.a, s.b):
            subprocess.run(["cp", "--sparse=always", d.path + ".before", d.path], check=True)
        s.boot([s.a, s.b], odd=True)
        s.up()
        if "loose" in what or "in between" in what:
            time.sleep(30)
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
        out = n.ssh(f"/usr/lib/feather/disks replace {other()}", seconds=300) + n.err
        check("still has files" in out, f"{what}: replace: {out}")
        out = n.ssh("/usr/lib/feather/feather-ctl disks retry", seconds=200) + n.err
        check("Do not erase Disk" in out and "eplace it" not in out, f"{what}: the answer to \"Try again\": {out}")
        check(said() and s.status()["missing"] == 1, f"{what}: taken back by \"Try again\": {s.status()} {alerts(n)}")
        if "loose" in what:  # it was a bad moment, and the disk can read the place again
            n.fault(0)
            n.ssh("/usr/lib/feather/disks retry", seconds=200)
            check(n.wait(lambda: s.status()["missing"] == 0, 120, 3) and "mirror:" not in alerts(n), f"{what}: not taken back when all can be read: {s.status()} {alerts(n)}")
            s.synced()
            # Both have everything now. If the disk goes away once more, nobody may say that it has files of its own
            n.sh(f"echo 1 > /sys/block/{other()}/device/delete; " + block)
            check(n.wait(lambda: s.status()["missing"] == 1, 60, 2), f"{what}: {s.status()}")
            time.sleep(25)
            check("kept:" not in alerts(n) and "nowhere else" not in notes(n), f"{what}: whole again, and still a disk to keep: {alerts(n)} {notes(n)}")
            n.sh(RESCAN)
            check(n.wait(lambda: s.status()["missing"] == 0, 120, 3), f"{what}: not taken back: {s.status()} {alerts(n)}")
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
    time.sleep(30)
    n.ssh("(while :; do dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync; sleep 0.2; done) > /dev/null 2>&1 &")
    other = lambda: n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
    n.sh(f"echo 1 > /sys/block/{other()}/device/delete")
    time.sleep(8)
    n.sh(RESCAN)
    check(n.wait(lambda: s.status()["missing"] == 0, 300, 3), f"the first time: {s.status()} {alerts(n)}")
    s.synced()
    time.sleep(30)
    n.sh(f"echo 1 > /sys/block/{other()}/device/delete")
    n.fault(0, bad_read=[[place, 8]])
    time.sleep(8)
    n.sh(RESCAN)
    check(n.wait(lambda: re.search(r"mirror: Disk \d .* still has files that cannot be read any more on Disk \d", alerts(n)), 120, 3), f"the second time: {s.status()} {alerts(n)} {n.sh('cat /run/feather/source-read; dmesg | grep md | tail')}")
    check("catching up ends here" not in n.sh("dmesg") and s.status()["missing"] == 1, f"md had to end it: {n.sh('dmesg | grep md | tail')}")
    out = n.ssh(f"/usr/lib/feather/disks replace {other()}", seconds=300) + n.err
    check("still has files" in out, f"replace: {out}")
    n.reboot()
    # A new disk takes its place. When it comes back it is still not one to erase
    new, weak = s.disk("third.img", serial="THIRD3"), {"bad_read": [[place, 8]]}
    s.boot([s.a, new], odd={0: weak, 1: {}})
    s.up()
    out = n.ssh("/usr/lib/feather/disks replace sdb", seconds=300) + n.err
    check(n.wait(lambda: s.status()["missing"] == 0, 900, 5), f"the third disk is not filled: {out} {s.status()} {alerts(n)}")
    check(n.wait(lambda: "kept:" not in alerts(n) and "ending in HER1 still has files" in notes(n), 90, 3), f"complete with the third disk: {alerts(n)} {notes(n)}")
    n.reboot()
    s.boot([s.a, s.b], odd={0: weak, 1: {}})
    s.up()
    check(n.wait(lambda: re.search(r"mirror: Disk \d .* still has files that are nowhere else, as they were on .* So it is not used and not erased\.", alerts(n)), 120, 3), f"it is back: {alerts(n)}")
    out = n.ssh(f"/usr/lib/feather/disks replace {other()}", seconds=300) + n.err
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


def both_orders(s, new, look, spots=(), last=False, start=None, came_back=False):
    """The power fails when md has written its next superblock on one of the two disks only, and md's rule is that one event less is fine. In each of the two orders both must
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
    time.sleep(10)
    record_writes(n, s.a, new)
    out = n.ssh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300) + n.err
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 1), f"not being filled: {out} {s.status()}")
    time.sleep(5)
    n.kill()
    both_orders(s, new, look, [place] if spot else [])


@test("Replace, and the power fails while md gives the new disk its place, on one disk but not on the other: it is filled from the front")
def replace_cut(s):
    """kernel/patches/fixes/0032. The empty disk looked complete then, and the start repaired that mixture on both"""
    replaced_and_cut(s, False)


@test("The same with a spot on the old disk that it could not store")
def replace_cut_spot(s):
    replaced_and_cut(s, True)


@test("A disk comes back, or is being filled, and the power fails while md writes its papers on one of the two: both are the same afterwards")
def back_cut(s):
    n = s.mirror()
    s.synced()
    marked_file(s)
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    time.sleep(30)
    n.sh("echo 1 > /sys/block/sdb/device/delete; dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync 2> /dev/null")
    look = right(s)
    time.sleep(10)
    record_writes(n, s.a, s.b)
    n.sh(RESCAN)
    check(n.wait(lambda: s.status()["missing"] == 0, 120, 1), f"not back: {s.status()} {alerts(n)}")
    n.kill()
    both_orders(s, s.b, look, came_back=True)
    # A filling that goes on after a restart
    new = s.disk("new.img")
    s.boot([s.a, new], odd=True)
    s.up()
    look = right(s)
    n.ssh(SLOW_FILLING + "; /usr/lib/feather/disks replace sdb", seconds=300)
    check(n.wait(lambda: s.status()["action"] == "recover", 60, 1), f"not being filled: {s.status()}")
    time.sleep(20)
    n.reboot()
    record_writes(n, s.a, new)
    s.boot([s.a, new], odd=True)
    check(n.wait(lambda: '"action":"recover"' in n.ssh("/usr/lib/feather/disks status"), 300, 1), "it does not go on")
    time.sleep(5)
    n.kill()
    both_orders(s, new, look)


@test("Set up, and the power fails while md writes its papers on one of the two disks: both are the same afterwards")
def setup_cut(s):
    n = s.fresh("setupcut")
    n.seed_flash(s.seed())
    s.a, s.b = s.disk("a.img"), s.disk("b.img")
    n.start(image=s.image, settings="flash", disks=[s.a, s.b], odd=True)
    s.up()
    record_writes(n, s.a, s.b)
    n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
    n.sh("mkdir -p /srv/data/Files; head -c 8388608 /dev/urandom > /srv/data/Files/marked.bin; sync; /usr/lib/feather/settings save", seconds=200)
    look = right(s)
    time.sleep(10)
    n.kill()
    # Not the first ones: until the end of Set up nobody knows of these disks. The last ones, when there are files
    both_orders(s, s.b, look, last=True, start=lambda disks: n.start(image=s.image, settings="flash", disks=disks, odd=True))


@test("A disk comes back and cannot be read in the first seconds: it is taken back all the same. If that stays, somebody says it")
def not_read_at_once(s):
    """The NAS was told once that a disk had come. If its partitions were not known at that moment, it stayed out without a word"""
    n = s.mirror()
    s.synced()
    n.reboot()
    n.is_mirror = False
    s.boot([s.a, s.b], odd=True)
    s.up()
    time.sleep(30)
    nothing = {"bad_read": [[0, os.path.getsize(s.b.path) // 512]]}
    for what in ("some seconds", "for good"):
        other = n.sh("ls /sys/block | grep '^sd' | grep -vx sda")
        n.sh(f"echo 1 > /sys/block/{other}/device/delete; echo x > /srv/data/Files/more; sync")
        check(n.wait(lambda: s.status()["missing"] == 1, 60, 1), f"{what}: {s.status()}")
        time.sleep(8)
        n.fault(1, **nothing)
        n.sh(RESCAN)
        check(n.wait(lambda: len(n.sh("ls /sys/block | grep '^sd'").split()) == 2, 60, 1), "the disk is not there")
        time.sleep(15)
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
    n.sh("(flock /run/feather/disks.lock sleep 12; :) > /dev/null 2>&1 < /dev/null &")
    n.sh(f"(/usr/lib/feather/disks replace sdb:{was}; echo $?) > /tmp/said 2>&1 < /dev/null &")
    time.sleep(1)
    n.sh("echo 1 > /sys/block/sdb/device/delete; sleep 2; " + RESCAN)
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


def ended_by_md(s, record=False, newer=False):
    """The spot goes bad when the NAS has read everything already. md ends the copying to disk 2 there, and the power fails.
    newer: something new was saved at that place while disk 2 was away. Returns the place, what disk 2 had there, the fault"""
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
    time.sleep(30)
    n.sh("echo none > /run/feather/source-read; echo 1 > /sys/block/sdb/device/delete; dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=501 conv=notrunc,fsync 2> /dev/null")
    if newer:
        n.sh("dd if=/dev/urandom of=/srv/data/Files/marked.bin bs=4k count=1 seek=500 conv=notrunc,fsync 2> /dev/null; sync; echo 3 > /proc/sys/vm/drop_caches")
    n.fault(0, **weak)
    n.wait(lambda: n.sh("test -e /run/feather/source-read || echo gone") == "gone", 30, 1)
    n.sh("flock /run/feather/disks.lock sh -c 'seq 0 99 > /run/feather/source-read'")
    if record:
        record_writes(n, s.a, s.b)
    n.sh(RESCAN)
    # The settings are stored before the disk is taken back, and the NAS may just be copying its own system
    check(n.wait(lambda: "catching up ends here" in n.sh("dmesg"), 180, 0.5), f"md had nothing to end, this test proves nothing: {alerts(n)} {n.sh('ps w | grep -v Child | tail -40; ls /sys/block; cat /proc/mdstat; dmesg | tail -40')}")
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
    out = n.ssh(f"/usr/lib/feather/disks replace {other}", seconds=300) + n.err
    check("may have the only copy" in out or "is in use" in out, f"Replace right after the start: {out}")
    s.up()
    held(s, "after the power cut")
    n.reboot()
    check(s.b.read(place, 8) == good, "the only good content was overwritten")


@test("The power fails between the two notes that md writes when it ends the copying: the next start does not go on behind the bad place")
def weak_source_notes(s):
    """kernel/patches/fixes/0031. Every write to both disks is recorded. The first of the two notes says how far md has got, and disk 2 still has its place in the mirror"""
    place, good, weak = ended_by_md(s, record=True, newer=True)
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
    out = n.ssh("/usr/lib/feather/disks replace sdb", seconds=300) + n.err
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
    time.sleep(30)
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
    out = n.ssh("/usr/lib/feather/disks replace sdb", seconds=300) + n.err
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

    # 1. Written behind the back of the mirror
    with open(s.b.path, "r+b") as f:
        f.seek(find(s.b, b"MARK00000900") * 512)
        f.write(b"\xaa" * 65536)
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    stage = lambda: n.sh("cut -d' ' -f1 /etc/feather/mirror-check 2> /dev/null || true")
    n.sh("/usr/lib/feather/disks check")
    seen = []
    check(n.wait(lambda: (seen.append((stage(), "mismatch" in alerts(n))), stage() == "done")[1], 1800, 3), f"it was not evened out: {stage()} {s.status()}")
    check(not any(x[1] for x in seen), f"a red light for something that was put right: {seen}")
    check(s.status()["evened"] > 0 and s.status()["evened_time"] > 0, f"{s.status()}")
    check(n.sh("sha256sum /srv/data/Files/marked.bin").startswith(want), "the wrong half was taken")
    note("The two halves differ in some places", f"evened out and compared again without an alarm: {s.status()['evened']} places")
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

    # 2. A new disk, and one place on the old one cannot be read
    n.reboot()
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
    t = time.time()
    n.sh("kill -STOP $(pidof ksmbd.mountd)")
    out = n.smb("ls")
    check(n.code != 0, "the program is not needed for a login? Then this test proves nothing")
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
    time.sleep(90)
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
    n.sh(f"({fill}; {fill}) > /dev/null 2>&1 & sleep 1; echo 1 > /sys/block/sdb/device/delete")
    check(n.wait(lambda: s.status()["missing"] == 1, 60, 2), f"{s.status()}")
    time.sleep(60)
    check(n.sh(marks) == "" and "failed-" not in alerts(n), f"a pulled disk was marked: {n.sh(marks)} {alerts(n)}")
    n.sh("for h in /sys/class/scsi_host/host*/scan; do echo '- - -' > $h; done")
    check(n.wait(lambda: s.status()["missing"] == 0, 120, 2), f"the pulled disk did not come back: {s.status()} {alerts(n)} {n.sh('dmesg | tail -20')}")
    s.synced()
    check(n.sh(marks) == "" and "failed-" not in alerts(n), f"marked: {n.sh(marks)} {alerts(n)}")
    note("A disk pulled out while writing and put in again", "is back in the mirror without a click")
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()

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
        check("Nothing was done" in out and word in out, f"{what}: {out}")
        check(n.alive() and n.sh("test -s /etc/feather/data.conf && test -s /etc/hostname && echo there") == "there", f"{what}: something was erased")
        note(what, out)
    # It still reads, but refuses every write. The mirror throws it out at once, "watch" notes it only at its second look. Without
    # "watch", so that it stays like that
    n.sh("kill -STOP $(cat /etc/sv/watch/supervise/pid)")
    n.fault(1, bad_write=[[0, 1 << 40]])
    n.sh("dd if=/dev/zero of=/srv/data/Files/w bs=64k count=16 conv=fsync 2> /dev/null", seconds=200)
    unnoted = "grep -q faulty /sys/block/md0/md/dev-sdb*/state && [ ! -e /etc/feather/failed-disks ] && echo as planned"
    refused("A new beginning with a faulty disk, not noted", unnoted, "just stopped working")
    # And with "watch", which notes it and takes it out of the mirror while the commands wait
    refused("The same, noted meanwhile", unnoted + "; kill -CONT $(cat /etc/sv/watch/supervise/pid)", "stopped working")
    check(n.wait(lambda: "failed-sdb" in alerts(n), 90, 3), f"it was never noted: {alerts(n)}")

    # Silent from the start: the list leaves that disk out
    n.reboot()
    s.again([s.a, s.b], odd={1: {"silent": True}})
    refused("A new beginning with a disk that was silent from the start",
            "[ $(/usr/lib/feather/disks list | grep -o '\"name\"' | wc -l) = 1 ] && echo as planned", "does not answer")
    check(n.sh("test -s /etc/feather/failed-disks && echo there") == "there", "the note about the bad disk is gone")
    # It answers again, but the NAS still runs without it
    n.fault(1)
    time.sleep(35)
    refused("The same disk, answering again", "[ $(/usr/lib/feather/disks list | grep -o '\"name\"' | wc -l) = 1 ] && echo as planned", "did not answer when the NAS started")


@test("A disk has failed: try again and replace work at once. Then the good one is pulled out by mistake: nothing is lost")
def good_disk_pulled(s):
    n = s.mirror()
    s.synced()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 8 << 20, 1)
    n.reboot()
    s.again([s.a, s.b], odd=True)
    n.is_mirror = False
    fail_second(s)
    stamp = "stat -c '%i %Y %Z' /run/feather/alerts/failed-sdb"
    first = n.sh(stamp)
    time.sleep(40)
    check(n.sh(stamp) == first, "the same message is made again and again, and each time it beeps")
    d = json.loads(n.sh("/usr/lib/feather/disks list"))["disks"]
    check([x["failed"] > 0 for x in d] == [False, True] and d[1]["state"] == "feather", f"the page cannot offer anything: {d}")
    n.sh("/usr/lib/feather/disks retry", seconds=120)
    check(n.wait(lambda: s.status()["missing"] == 0, 60, 2) and "failed-" not in alerts(n), f"try again: {s.status()} {alerts(n)}")
    s.synced()
    fail_second(s)
    n.smb("put src.bin newest.bin")
    use(n, 60)
    pull_first = "echo 1 > /sys/block/$(/usr/lib/feather/bays | sed -n 's/^0 //p')/device/delete"

    # The wrong one
    n.sh(pull_first)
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
    n.sh(pull_first)
    check(n.wait(lambda: s.status()["state"] == "failed" and "data: Only Disk" in alerts(n), 150, 3), f"{s.status()} {alerts(n)}")
    n.sh("/usr/lib/feather/disks start", seconds=200)  # as at the next start
    check(s.status()["state"] == "degraded", f"{s.status()} {alerts(n)}")
    check(re.search(r"failed-sdb: Disk \d \([^)]*HER1\) had stopped working on \d+ \w+, and it is the only disk in use now\. Newer files may be on the other disk: put that one in and restart the NAS\.", alerts(n)), alerts(n))
    check("Replace" not in alerts(n) and "mirror:" not in alerts(n), f"this disk must not be replaced or erased, it is the only one: {alerts(n)}")
    n.sh("echo side > /srv/data/Files/side; sync")
    n.sh(RESCAN)
    check(n.wait(lambda: "mirror: " in alerts(n), 150, 3), alerts(n))
    first, second = disk_names(n)
    check("HER0" in first and "HER1" in second, f"{first}, {second}")
    check(f"mirror: {first} was used longer than {second} and has files that {short(second)} does not have. Restart the NAS, then it uses {short(first)}. Do not erase it." in alerts(n), alerts(n))
    good = n.sh("for d in /sys/block/sd*; do d=${d##*/}; [ -e /sys/block/md0/slaves/${d}2 ] || echo $d; done")
    n.ssh(f"/usr/lib/feather/disks replace {good}", seconds=120)
    check(n.code == 1 and f"{first} was used longer than the disk in use and has files that are nowhere else. Restart the NAS first, then it uses {short(first)}." in n.err, f"the disk with the newest files would be erased: {n.code} {n.err}")
    n.reboot()
    s.boot([s.a, s.b], odd=True)
    s.up()
    check(n.sh("sha256sum /srv/data/Files/newest.bin").startswith(want), "after a restart the NAS uses the wrong disk")
    check(n.wait(lambda: f"mirror: {second} was used alone for a while and has files that {first}, the disk in use, does not have. To see them, shut the NAS down, take {short(first)} out" in alerts(n), 60, 3), alerts(n))
    note("Both disks were used alone", alerts(n))
    # Somebody has read that and needs nothing from it
    n.sh("/usr/lib/feather/disks replace sdb", seconds=300)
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
    check(f"mirror: {first} was used alone for a while and has files that {second}, the disk in use, does not have" in alerts(n), alerts(n))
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
    check(n.wait(lambda: "data2: The second disk cannot be started" in alerts(n), 150, 3), alerts(n))
    check(before != "" and n.sh(mount) == before, "the first disk was stopped as well")
    n.sh("echo x > /srv/data/x; sync; " + RESCAN)
    check(n.wait(lambda: n.ssh("mountpoint -q /srv/data2 && echo yes") == "yes" and "data2" not in alerts(n), 150, 3), f"the second disk is back: {alerts(n)}")
    check(n.sh(mount) == before, "the first disk was stopped when the second came back")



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

    for bad, alert in (1, "readonly2"), (0, "readonly"):
        what, good = f"disk {bad + 1} refuses everything", 1 - bad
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
            # Files are shared only while the first disk is there
            check(("Copy the files from the other disk as well" in text) == (bad == 0) and ("goes on alone" in text) == (bad == 1), f"{what}, {reason}: {text}")
        # Nothing is offered that would be refused, or make the NAS forget the healthy one
        check(json.loads(n.sh("/usr/lib/feather/disks list"))["modes"] == [], "a new setup is offered")
        out = n.ssh("/usr/lib/feather/disks setup single " + ("sdb" if bad else "sda")) + n.err
        check("already set up" in out and n.sh(f"cat {folder[good]}/old") == ("second" if good else "first"), f"setup: {out}")
        # One minute without use, then the disk would go to sleep
        time.sleep(130)
        check("put to sleep" not in n.sh("dmesg") and "asleep" not in n.sh("cat /run/feather/board.json"), f"{what}: put to sleep: {why()}")
        mark = n.sh("cat /etc/feather/disks-refused")
        check("could not store everything" not in notes(n), f"{what}: it still refuses, and the note says that it is over: {notes(n)}")
    note("One of two separate disks refuses everything", said("readonly"))
    # Both work again. The time in the note is the one of the refusal, and it comes once
    restart(True)
    check(n.wait(lambda: not ro(0) and not ro(1) and "readonly" not in alerts(n), 60, 3), f"both work again: {why()}")
    check("The disks could not store everything on" in notes(n) and n.ssh("ls /etc/feather/disks-refused 2> /dev/null") == "" and mark.isdigit(), f"both work again: {notes(n)!r}")
    # Now they may sleep. That also shows that the look above would have found it
    check(n.wait(lambda: "put to sleep" in n.sh("dmesg"), 300, 10), f"not put to sleep: {why()}")

    # While it runs: only the disk that refuses is named, and the other one goes on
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
    time.sleep(10)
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
    time.sleep(300)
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
    # Two days later: "update" stores nothing twice within 20 hours, and that must not be the reason. For the NAS its clock jumps here. It
    # stores that once, within half a minute, and once more after ten minutes. So first wait for the one, and be done before the other
    jumped = lambda: n.sh("cat /etc/feather/clock-steady").split()[0]
    first = jumped()
    n.sh("date -s \"@$(($(date +%s) / 86400 * 86400 + 2 * 86400 + 12 * 3600))\"")
    began = time.time()
    check(n.wait(lambda: jumped() != first, 60, 2), "the NAS does not store that its clock has jumped")
    time.sleep(10)
    n.sh("sync")
    check(n.wait(asleep, 300, 5), "not asleep after the jump: " + n.sh("cat /run/feather/board.json"))
    # From noon to that night is less than a day, so it is no jump
    n.sh("date -s \"@$(($(date +%s) / 86400 * 86400 + 4 * 3600 + 8 * 60 + 30))\"")
    time.sleep(5)
    was, since = n.disk_access(), int(n.sh("date +%s"))
    check(len(was) == 2 and all(r > 0 for r, w in was), f"counting does not work: {was}")
    looked = lambda: json.loads(n.sh("cat /run/feather/update.json"))["checked"] >= since
    check(n.wait(looked, 240, 5), f"nobody has looked for updates at 04:10: {n.sh('date; cat /run/feather/update.json')}")
    time.sleep(30)  # the jobs after it, and what is still on its way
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
    check(not near.who_has(*pc), "169.254.100.100 is still there although a router has given an address")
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
    check(n.wait(lambda: "has a copy of this version now" in n.ssh("dmesg"), 200, 5), "the start has not copied itself to the second place")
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
    replug(n, [emu.Router("0.0.0.0", "192.168.77.1")])
    quiet("a router that gives 0.0.0.0", 60, 60)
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
    time.sleep(200)
    asked = lambda: sum(u[3] == 53 for u in near.udp)
    before = asked()
    check(n.wait(lambda: asked() > before, 300), "the NAS does not ask for the time servers any more")
    time.sleep(15)
    near.clock = 86400 * 3
    t = time.time()
    check(n.wait(lambda: int(n.sh("date +%s")) - time.time() > 86400 * 2, 600, 2), "the clock was not set")
    took = time.time() - t
    note("From the internet to the right time, after some minutes without", f"{took:.0f} s")
    check(took < 100, f"the clock was set only {took:.0f} s after the internet was there")


@test("A fixed address is never given up, and the page says when another device has it too")
def fixed_taken(s):
    n = s.mirror()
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

@test("USB copy button: FAT, exFAT, NTFS, ext4, links ignored, nothing overwritten")
def usb(s):
    n = s.mirror()
    n.reboot()
    sticks = {}
    d = os.path.join(n.work, "stick")
    os.makedirs(f"{d}/Fotos/2026", exist_ok=True)
    want = {"Fotos/2026/bild ä.jpg": rnd_file(f"{d}/Fotos/2026/bild ä.jpg", 3 << 20, 7), "notiz.txt": rnd_file(f"{d}/notiz.txt", 1234, 8)}
    if not os.path.lexists(f"{d}/link"):
        os.symlink("/etc/shadow", f"{d}/link")

    def image(name, mb=48):
        p = os.path.join(n.work, name + ".usb")
        with open(p, "wb") as f:
            f.truncate(mb << 20)
        sticks[name] = p
        return p
    have = lambda t: subprocess.run(["sh", "-c", f"command -v {t}"], capture_output=True).returncode == 0
    subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", "-d", d, image("ext4")], check=True)
    if have("mkfs.vfat") and have("mcopy"):
        subprocess.run(["mkfs.vfat", image("vfat")], check=True, capture_output=True)
        subprocess.run(["mcopy", "-s", "-i", sticks["vfat"], f"{d}/Fotos", f"{d}/notiz.txt", "::"], check=True, env=dict(os.environ, LC_ALL="C.UTF-8"))
    if have("mkfs.exfat"):
        subprocess.run(["mkfs.exfat", image("exfat")], check=True, capture_output=True)
    if have("mkntfs"):
        subprocess.run(["mkntfs", "-q", "-F", image("ntfs")], check=True, capture_output=True)
        if have("ntfscp"):
            subprocess.run(["ntfscp", sticks["ntfs"], f"{d}/notiz.txt", "notiz.txt"], check=True, capture_output=True)
    note("USB sticks tested", ", ".join(sticks))
    for name, path in sticks.items():
        n.usb = [path]
        s.again([s.a, s.b])
        n.sh("/usr/lib/feather/usb-copy", seconds=200)
        j = json.loads(n.sh("cat /run/feather/usb.json"))
        check(j["state"] == "done", f"{name}: {j}")
        folder = n.sh("ls -d '/srv/data/USB copies/'* | tail -n 1")
        if name in ("ext4", "vfat"):
            for f, h in want.items():
                check(n.sh(f"sha256sum '{folder}/{f}'").startswith(h), f"{name}: {f} differs")
            check(j["files"] == 2, f"{name}: {j}")
        if name == "ntfs" and j["files"]:
            check(n.sh(f"sha256sum '{folder}/notiz.txt'").startswith(want["notiz.txt"]), "ntfs: content differs")
        if name == "ext4":
            check(j["skipped"] == 1 and "link" not in n.sh(f"ls '{folder}'"), "the link was copied")
        check(n.pic.last("usb") == "usb-off" and "usb-8hz" in n.pic.since(n.began), "USB light")
        check("usbstick" not in n.sh("cat /proc/mounts"), "the stick is still mounted")
        check(n.sh(f"stat -c '%U %a' '{folder}' '/srv/data/USB copies'") == "feather-files 2770\nfeather-files 2770", "owner and rights")
        n.sh("/usr/lib/feather/usb-copy", seconds=200)
        check(int(n.sh("ls '/srv/data/USB copies' | wc -l")) >= 2, "the second copy did not get its own folder")
        n.sh("rm -rf '/srv/data/USB copies'")
        n.reboot()
    n.usb = []
    s.again([s.a, s.b])
    n.ssh("/usr/lib/feather/usb-copy")
    check("no USB stick" in n.sh("cat /run/feather/usb.json"), "no message without a stick")
    n.is_mirror = True


@test("The same first start with the real 15 minutes")
def fifteen_minutes(s):
    n = s.fresh("fifteen")
    n.start(image=s.image, extra="ignore_loglevel")
    check(n.ended(1300) == "reset" and "nobody confirmed this start" in n.console(), "no restart: " + n.console()[-500:])
    note("No disk, nobody confirms: restart after", f"{(time.time() - n.began) / 60:.0f} min")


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
             "nothing dead, but the check itself never confirms": ("kill -9 $(ps | grep -v grep | grep feather/healthy | awk '{print $1}')", 1500, "start-guard: this start was never confirmed")}
    machines = {}
    for name, (harm, after, words) in cases.items():
        m = machines[name] = Nas(os.path.join(s.work, "back-" + re.sub(r"\W+", "-", name)), s.key)
        m.mine = []
        for d in (s.a, s.b):
            m.mine.append(copy_of(d, m.work))
        net = {} if harm else {"dhcp": False, "neighbour": False, "nic": False}
        check(m.start(disks=m.mine, extra="ignore_loglevel", **net) != was, f"{name}: the trial was not started")
        if harm:
            check(m.reachable(), f"{name}: not reachable")
            m.sh(harm)
            check("healthy" not in m.sh("ls /run/feather || true").split(), f"{name}: the test was too slow, it was confirmed already")
    try:
        for name, (harm, after, words) in cases.items():
            m = machines[name]
            got = m.ended(max(1, after + 240 - (time.time() - m.began)))
            took = time.time() - m.began
            log = m.console()
            check(got == "reset", f"{name}: no restart after {took:.0f} s. The log ends with: {log[-1500:]}")
            check(words in log and "ready after" not in log, f"{name}: restarted for another reason: {log[-1500:]}")
            check(took > after - 60, f"{name}: too early, after {took:.0f} s")
            note(f"New version, {name}", f"restart after {took / 60:.1f} min")
        for name, m in machines.items():
            check(m.start(disks=m.mine) == was, f"{name}: the old version was not started")
            check(m.healthy(), f"{name}: the old version does not come up")
            st = json.loads(m.sh("/usr/lib/feather/update status"))
            check(st["state"] == "rolled-back" and st["slot"] == was, f"{name}: {st}")
            m.kill()
    finally:
        for m in machines.values():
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
    at_noon(n)
    n.sh("sed -i 's/^spindown.*/spindown_minutes=1/' /etc/feather/board.conf; sv restart board")
    check(n.wait(lambda: n.sh("cat /run/feather/board.json").count('"asleep"') == disks, 300, 5), "not asleep: " + n.sh("cat /run/feather/board.json"))
    time.sleep(5)
    before = n.disk_access()
    check(len(before) == disks and all(r > 0 for r, w in before), f"counting does not work: {before}")
    time.sleep(minutes * 60)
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
    a = ap.parse_args()
    s = Suite(open(a.image, "rb").read(), a.work, a.prepared)
    for d in os.listdir(a.work):  # of an earlier run
        if os.path.isdir(os.path.join(a.work, d)):
            shutil.rmtree(os.path.join(a.work, d), ignore_errors=True)
    if a.prepare:
        s.prepare(a.prepare)
        return
    results, names = [], []
    for title, f in TESTS:
        if a.only and not re.search(a.only, f.__name__):
            continue
        print(f"----  {title}", flush=True)
        t, first = time.time(), len(NOTES)
        try:
            limit(int((LIMIT + (IDLE_MINUTES if f in (idle, idle_new) else 0)) * 60 * emu.SLOW))
            f(s)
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
            json.dump([{"name": n, "title": t, "ok": r == "ok", "why": w, "seconds": round(d), "notes": notes} for n, (t, r, w, d, notes) in zip(names, results)], f)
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
