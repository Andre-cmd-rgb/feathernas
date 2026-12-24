#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests of the featherNAS image in the emulator. Usually started by tests/run.sh.

  tests.py IMAGE [--work DIR] [--report FILE] [--only WORD] [--keep]

Every number in the report is from an emulated 2002 ARM board and says nothing about the speed of the NAS.
"""
import argparse
import hashlib
import json
import os
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import traceback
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
    def __init__(self, image, work):
        self.image, self.work = image, work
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

    # A NAS with a mirror and one account. Later tests go on with it
    def mirror(self):
        n = self.nas
        if n and getattr(n, "is_mirror", False) and n.alive():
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
    n.start(image=s.image, settings="flash")  # an empty flash: nothing seeded
    check(n.reachable(), "the key given as FEATHER_SSH_KEY does not work")
    check(n.sh("cat /run/feather/settings; ls /root/.ssh") == "new", "this start was seeded with something")
    other = os.path.join(n.work, "other")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", other], check=True)
    n.key = other
    n.ssh("true")
    check(n.code == 255, "another key was accepted")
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


@test("Restarting twice in a row stays with us; power cut, rescue and a broken start lead to QTS")
def restart_twice(s):
    n = s.fresh("twice")
    a, b = s.disk("a.img"), s.disk("b.img")
    for d in (a, b):
        d.make_area(s.image, "a", s.seed())
    n.start(disks=[a, b])
    s.up()
    n.sh("/usr/lib/feather/boot-ctl good first")

    def early(action, want, why):
        """A confirmed version starts, something happens before "healthy": what starts next?"""
        n.reboot() if n.alive() else None
        got = n.start(disks=[a, b])
        if got == "QTS":
            got = n.start(disks=[a, b])
        check(got == "a" and n.reachable(), f"{why}: start {got}")
        check("healthy" not in n.sh("ls /run/feather").split(), f"{why}: the test was too slow, it was confirmed already")
        action()
        if n.alive():
            n.kill()
        got = n.start(disks=[a, b])
        check(got == want, f"{why}: {got} came next, expected {want}")
        if got == "QTS":
            check(n.start(disks=[a, b]) == "a", f"{why}: the start after QTS must be ours")
        s.up()
    early(lambda: check(n.reboot() == "reset", "no restart"), "a", "restart on request")
    early(lambda: (n.ssh("poweroff"), n.ended()), "a", "power-off on request")
    early(n.kill, "QTS", "power cut")
    early(lambda: (n.sh("/usr/lib/feather/rescue-once"), n.reboot()), "QTS", "rescue")

    def broken():
        n.sh("sv stop web")
        check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 125, 200, 5), "time")
        check("healthy" not in n.sh("ls /run/feather").split(), "healthy without a web page")
        n.reboot()
    early(broken, "QTS", "a start whose page stays dead for two minutes")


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


def browser_setup(s, n, disks, by_button):
    """The whole first setup, only over HTTP."""
    b = Browser(n)
    check(n.wait(lambda: port_open(n.ports[80]) and b.ask("/api/hello")[1].get("phase") == "claim", 240), "the setup page did not come up")
    note("Start of the emulator to the setup page", f"{time.time() - n.began:.0f} s, emulator")
    code, page = b.ask("/")
    check(code == 200 and (b"<!doctype html" in page[:200].lower() or page[:2] == b"\x1f\x8b"), f"page: {code} {page[:80]}")
    login = [("name", "robin"), ("password", PW)]
    code, j = b.ask("/api/claim", login)
    check(code == 403, f"a login without proof: {code} {j}")
    if by_button:
        my = b.ask("/api/button", [("id", "")])[1]["id"]
        n.sh("/usr/lib/feather/button-copy")  # what feather-board starts when the button is pressed
        check(n.wait(lambda: b.ask("/api/button", [("id", my)])[1]["button"] == "yours", 20), "the button was not noticed")
        code, j = b.ask("/api/claim", login + [("id", my)])
    else:
        m = re.search(r"[Ss]etup code[^\n]*: (\S+)", n.sh("dmesg"))
        check(m, "no setup code in the log")
        code, j = b.ask("/api/claim", login + [("code", m.group(1))])
    check(code == 200 and j["phase"] == "setup", f"first login: {code} {j}")
    b.do("name", "wohnzimmer")
    j = b.do("disks", "plan", "safe", *disks)
    plan = json.loads(j["msg"]) if j.get("msg", "").startswith("{") else j
    text = json.dumps(plan)
    token = re.search(r'token\W+([0-9a-f]{8,})', text)
    check(token, f"plan: {j}")
    code, j = b.ask("/api/do", [("a", "disks"), ("a", "create"), ("a", token.group(1)), ("a", "erase"), ("s", "")])
    check(not j.get("ok"), "the wrong word was accepted")
    b.do("disks", "create", token.group(1), "ERASE", secret="")
    check(n.wait(lambda: n.ssh("mountpoint -q /srv/data && echo yes") == "yes", 300, 3), f"no data area: {b.ask('/api/live')} {n.ssh('dmesg | tail -20')}")
    check(n.wait(lambda: '"run"' not in json.dumps(b.ask("/api/live")[1].get("job", "")), 120, 2), f"{b.ask('/api/live')}")
    b.do("share", "add", "Our photos", "robin=write")
    b.do("setup", "finish")
    check(n.wait(lambda: b.ask("/api/hello")[1]["phase"] == "ready", 60, 2), f"{b.ask('/api/hello')}")
    return b, text


def port_open(port):
    with socket.socket() as c:
        c.settimeout(3)
        try:
            c.connect(("127.0.0.1", port))
            c.sendall(b"GET /api/hello HTTP/1.1\r\nHost: feathernas\r\n\r\n")
            return c.recv(100).startswith(b"HTTP/1")
        except OSError:
            return False


def after_setup(s, n, b):
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 5 << 20, 2)
    out = n.smb("put src.bin bild.bin; get bild.bin back.bin", user=f"robin%{PW}", share="Our photos")
    check(n.code == 0 and sha(os.path.join(n.work, "back.bin")) == want, f"file sharing after the setup: {out}")
    check(n.sh("hostname") == "wohnzimmer", "name")
    j = b.ask("/api/state")[1]
    check("Our photos" in json.dumps(j), f"state: {j}")
    j = b.ask("/api/live")[1]
    check(j, "live")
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
    who = n.sh("for p in $(pidof feather-ctl); do tr '\\0' ' ' < /proc/$p/cmdline | grep -q 'feather-ctl files' && cat /proc/$p/status; done")
    of = lambda k: re.search(rf"^{k}:\s*(.*)$", who, re.M).group(1).split()
    check(of("Uid") == ["1000"] * 4 and of("CapEff") == ["0" * 16] and of("NoNewPrivs") == ["1"], f"rights of the file helper: {who}")
    check(of("Seccomp") == ["2"], f"the file helper can start programs: {who}")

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
    check(n.code != 0, "the USB disk was accepted")
    n.sh("/usr/lib/feather/disks setup mirror sda sdb", seconds=400)
    check(json.loads(n.sh("/usr/lib/feather/disks status"))["state"] == "ok", "mirror")
    n.ssh("poweroff")
    check(n.ended() == "off", "did not switch off")
    check(before == (c.digest(), u.digest()), "an extra disk was changed")
    n.usb = []
    # The same data area without any settings: only offered, not used, until somebody adopts it
    n = s.fresh("adopt")
    n.seed_flash(s.seed())
    before = a.digest(), b.digest()
    n.start(image=s.image, settings="flash", disks=[a, b])
    s.up()
    d = json.loads(n.sh("/usr/lib/feather/disks list"))
    check([x["state"] for x in d["disks"]] == ["feather", "feather"] and d["data"] == "none", f"{d}")
    uuid = d["disks"][0]["detail"]
    n.ssh("poweroff")
    n.ended()
    check(before == (a.digest(), b.digest()), "a featherNAS disk was changed without being asked")
    n.start(image=s.image, settings="flash", disks=[a, b])
    s.up()
    n.sh(f"/usr/lib/feather/disks adopt {uuid}")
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
    check(n.ssh("/usr/lib/feather/disks setup single sdb") == "" and n.code != 0, "a second setup must be refused")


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
        check(n.code != 0 and n.ssh("ls /srv/data/Files/secret.bin") == "", f"encryption was not refused: {out}")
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
    if not n.ssh("ls /sys/module/ksmbd/parameters/folder_rules"):
        check("no rules for single folders" in n.ssh(ctl + "folder access Family Private anna=write 2>&1; true"), "offered without a kernel for it")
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
        check("NT_STATUS" in out, f"{p} {what}: {out}")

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
    check(n.ssh("ls '/srv/data/Family/Recycle bin/Private/n.bin'"), "not in the bin: " + n.ssh("find /srv/data/Family"))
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
    check(n.ssh("ls /srv/data/Family/b.bin") == "", "a hard link was made")
    # Somebody else with the same name
    number = n.sh("grep '^marc ' /etc/feather/people")
    n.sh(ctl + "folder access Family Private marc=write")
    works("marc", "cd Private; ls", "before")
    n.sh(ctl + "user remove marc", seconds=120)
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
    # An older version has no numbers. This is what it sees
    n.sh("cp /etc/group /etc/passwd /tmp; sed -i '/^p-/d' /etc/group; sed -i '/featherNAS person/d' /etc/passwd; sv restart ksmbd; sleep 3")
    for p in who:
        fails(p, "ls Private/*", "without numbers")
        works(p, "ls", "without numbers, the rest")
    n.sh("cp /tmp/group /tmp/passwd /etc; sv restart ksmbd; sleep 3")
    # Damaged, then made again on the page
    n.sh("chmod 0 /srv/data/Family/Private")
    fails("anna", "ls Private/*", "damaged")
    n.sh(ctl + "folder access Family Private anna=write")
    works("anna", "cd Private; ls", "repaired")
    n.sh(ctl + "folder same Family Private")
    works("marc", "cd Private; get a.bin back.bin", "without rules again")
    n.sh(ctl + "share remove Family; rm -rf /srv/data/Family /tmp/stick; " + ctl + "user remove marc; " + ctl + "user remove anna", seconds=200)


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
    near.keep_open = False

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


@test("Restart keeps settings, account and data")
def restart(s):
    n = s.mirror()
    n.sh("echo 'spindown_minutes=20' > /etc/feather/board.conf; echo hello > /srv/data/Files/hello; /usr/lib/feather/settings save")
    check(n.reboot() == "reset", "did not restart")
    check(re.search(r"stopped\s*$|reboot: Restarting", n.console()[-600:]), "no clean end: " + n.console()[-600:])
    t = s.again([s.a, s.b])
    n.is_mirror = True
    note("Start to \"ready\" with a mirror (30 s of it is the health check itself)", f"{t} s, emulator")
    out = n.smb("get hello back.txt")
    check(n.code == 0 and open(os.path.join(n.work, "back.txt")).read() == "hello\n", f"file or account lost: {out}")
    log = n.sh("dmesg")
    check("not clean" not in log and "recovering journal" not in log, "the disks were not left clean")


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
    check(n.wait(lambda: "different data" in n.ssh("cat /run/feather/alerts/mirror"), 60), "no message for the owner")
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
        check(n.ssh("ls /run/feather/alerts") == "", "alerts: " + n.ssh("cat /run/feather/alerts/*"))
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

def make_update(s, image, version, broken=False):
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
    subprocess.run(["bash", f"{HERE}/../rootfs/sign.sh", path, path + ".fth", f"Test {version}"], env=env, check=True, capture_output=True)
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

    out = install(good)
    check(n.code == 0, f"install: {out}")
    check(json.loads(n.sh("/usr/lib/feather/update status"))["next"] == "b", "not armed")
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "b", "the new version was not started")
    s.up()
    st = json.loads(n.sh("/usr/lib/feather/update status"))
    check(st["slot"] == "b" and st["state"] == "good", f"{st}")
    check(n.smb("ls") and n.code == 0, "file sharing does not work after the update")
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
        return f"{got[0][8:]} ({got[1]})"
    trail = [works(s.image, "a")]
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; cat > /tmp/u.img", data=open(raw + ".fth", "rb").read())
    out = n.ssh("FORCE=1 /usr/lib/feather/update install /tmp/u.img", seconds=200) + n.err
    check(n.code == 0, f"install: {out}")
    n.reboot()
    check(n.start(disks=[s.a, s.b]) == "b", "the other version was not started")
    trail.append(works(other, "b"))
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
    import threading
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
    n.sh("/usr/lib/feather/update check; [ ! -e /run/feather/alerts/update ]")
    server("page")
    out = n.ssh("/usr/lib/feather/update check")
    check(n.code == 1 and not_ours in n.err and n.sh("ls /run/feather/alerts") == "", f"web page instead of an update: {n.code} {n.err}")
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


# --- Disks and settings of another NAS, and of older versions ---

KEEP = "/usr/lib/feather/settings save"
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
        check(n.ssh("ls /run/evil") == "", f"{what}: something from the foreign disk was run")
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
    ours = s.disk("ours.img")
    ours.make_area(s.image, "a", settings_block(pack(s, "ours"), 5, mark()))
    n.start(image=s.image, late=ours)
    check(n.reachable(), "SSH")
    check(n.wait(lambda: float(n.sh("cut -d' ' -f1 /proc/uptime")) > 60, 200, 3), "time")
    check(n.sh("cat /run/feather/settings") == "nowhere", "settings without a disk")
    before = area(ours)
    n.plug()
    check(n.wait(lambda: "Restart the NAS" in n.ssh("cat /run/feather/alerts/settings-late"), 60, 2), f"no message: {n.ssh('dmesg | tail -20')}")
    n.ssh("echo x > /etc/feather/x; " + KEEP)
    check(n.code == 1 and before == area(ours), f"empty settings were stored over the real ones: {n.code}")
    n.reboot()
    n.start(disks=[ours])
    s.up()
    n.ssh("/usr/lib/feather/boot-ctl good first")
    check(n.sh(NAME) == "ours\nloaded", n.sh(NAME))


@test("From version 2026.12.24.4 to this one and back, before and after the setup")
def from_four(s):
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

    for finished in (False, True):
        n = s.fresh("four")
        disks = [s.disk("a.img"), s.disk("b.img")]
        for d in disks:
            d.make_area(old, "a", s.seed())
        check(n.start(disks=disks) == "a", "boot loader")
        check(n.reachable(), "SSH")
        if finished:
            b, _ = browser_setup(s, n, ["sda", "sdb"], by_button=True)
            after_setup(s, n, b)
            name = "wohnzimmer"
        else:
            name = "feathernas"
        s.up()
        n.sh("/usr/lib/feather/boot-ctl good first; " + KEEP)
        key = n.sh(host)
        code = n.ssh("cat /etc/feather/setup-code")
        first = now(old, "a", disks, name, False)
        trail[-1] = f"{'after' if finished else 'before'} the setup: " + trail[-1]
        n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; cat > /tmp/u.img", data=open(raw + ".fth", "rb").read())
        out = n.ssh("FORCE=1 /usr/lib/feather/update install /tmp/u.img", seconds=200) + n.err
        check(n.code == 0, f"install: {out}")
        n.reboot()

        def fine(image):
            """The page and the files, as the owner sees them"""
            if not finished:
                check(Browser(n).ask("/api/hello")[1]["phase"] == "claim" and n.ssh("cat /etc/feather/setup-code") == code, "the setup page")
                return
            b = Browser(n)
            c, j = b.ask("/api/login", [("name", "robin"), ("password", PW)])
            check(c == 200 and j.get("ok"), f"{version(image)}: login: {c} {j}")
            after_setup(s, n, b)
            check(s.status()["state"] == "ok", f"{s.status()}")
        check(n.start(disks=disks) == "b", "the new version was not started")
        second = now(s.image, "b", disks, name, True)
        check(first < second <= first + 2, f"marked more than once: {first} -> {second}")
        fine(s.image)
        # The way back. The old version reads the settings with the mark, and stores some without
        n.sh("/usr/lib/feather/update rollback", seconds=300)
        n.reboot()
        check(n.start(disks=disks) == "a", "going back")
        now(old, "a", disks, name, None)
        fine(old)
        for i in range(2 if finished else 1):  # one or both places without a mark
            n.sh(f"echo {i} > /etc/feather/some-setting; {KEEP}")
        third = now(old, "a", disks, name, False)
        n.sh("/usr/lib/feather/update rollback", seconds=300)
        n.reboot()
        check(n.start(disks=disks) == "b", "forward again")
        now(s.image, "b", disks, name, True)
        check(n.sh("cat /etc/feather/some-setting") == ("1" if finished else "0"), "what the old version stored is lost")
        fine(s.image)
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
            check(worst < 8, f"{what}: the page stood still for {worst:.0f} s")
            seen.append(worst)
            check(n.wait(lambda: s.status()["state"] == "ok" and s.status()["action"] == "idle", 300, 3), f"{what}: the mirror did not recover: {s.status()}")
    check(n.wait(lambda: n.pic.last("status") == "status-green", 60), f"light: {n.pic.last('status')}")
    note("A disk that does not answer for 25 s, 8 times", f"no reset, the page answered within {max(seen):.1f} s")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True


@test("Kernel crash: restart after 10 s")
def crash(s):
    n = s.mirror()
    n.sh("sync; (sleep 2; echo c > /proc/sysrq-trigger) > /dev/null 2>&1 &")
    check(n.ended(90) == "reset", "no restart after a kernel crash")
    check("Rebooting in 10 seconds" in n.console(), "it was something else: " + n.console()[-300:])
    s.again([s.a, s.b])
    n.is_mirror = True


@test("Programs that die are started again")
def supervise(s):
    n = s.mirror()
    for p, port in (("dropbear", 22), ("ksmbd.mountd", 445), ("wsdd2", 0), ("mdnsd", 0), ("udhcpc", 0), ("featherd", 80)):
        if p == "featherd" and not n.sh("pidof featherd || true"):
            continue
        n.ssh(f"for p in /proc/[0-9]*; do case \"$(tr '\\0' ' ' < $p/cmdline 2>/dev/null)\" in *{p}*) [ $$ = ${{p#/proc/}} ] || kill -9 ${{p#/proc/}} ;; esac; done" if p != "dropbear" else "kill -9 $(cat /etc/sv/ssh/supervise/pid)")
        check(n.wait(lambda: n.ssh(f"ps | grep -v grep | grep -c {p}") not in ("", "0"), 40, 2), f"{p} did not come back")
    check(n.wait(lambda: n.smb("ls") and n.code == 0, 60, 3), "file sharing did not recover")


@test("Disks fall asleep and nothing wakes them")
def sleep(s):
    n = s.mirror()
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
             "page dead": ("sv stop web", 600, ten),
             "file server dead": ("sv stop ksmbd", 600, ten),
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
            check("healthy" not in m.sh("ls /run/feather").split(), f"{name}: the test was too slow, it was confirmed already")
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


@test("Idle: no access to the disks at all, before and after the setup")
def idle(s):
    minutes = int(os.environ.get("IDLE_MINUTES", "30"))

    def quiet(n, disks, what):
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
        note(f"Idle, {what}", f"{minutes} minutes and a look at the page: no read, no write on any disk")
    n = s.fresh("idle")
    n.seed_flash(s.seed())
    n.start(image=s.image, settings="flash", disks=[s.disk("a.img"), s.disk("b.img")])
    s.up()
    quiet(n, 2, "before the setup")
    n = s.mirror()
    s.synced()
    quiet(n, 2, "with a mirror")
    n.is_mirror = False


# --- Report ---

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--work", default="/tmp/feather-tests")
    ap.add_argument("--report")
    ap.add_argument("--only", default="")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    s = Suite(open(a.image, "rb").read(), a.work)
    for d in os.listdir(a.work):  # of an earlier run
        if os.path.isdir(os.path.join(a.work, d)):
            shutil.rmtree(os.path.join(a.work, d), ignore_errors=True)
    results = []
    for title, f in TESTS:
        if a.only and not re.search(a.only, f.__name__):
            continue
        print(f"----  {title}", flush=True)
        t, first = time.time(), len(NOTES)
        try:
            f(s)
            r, why = "ok", ""
        except Failed as e:
            r, why = "FAILED", str(e)
        except Exception as e:  # noqa: a broken test is a failed test
            r, why = "FAILED", f"{type(e).__name__}: {e}"
            traceback.print_exc()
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
        print(f"{r:6}{title} ({time.time() - t:.0f} s) {why}", flush=True)
    if s.nas:
        s.nas.kill()
        shutil.rmtree(s.nas.work, ignore_errors=True)
    for d in os.listdir(a.work):
        if d.startswith("update-"):
            os.unlink(os.path.join(a.work, d))
    bad = sum(r != "ok" for _, r, *_ in results)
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
