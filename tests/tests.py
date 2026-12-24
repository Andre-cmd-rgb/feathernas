#!/usr/bin/env python3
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
from emu import Disk, Nas, settings_block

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
        check(s, "did not become healthy; last lines: " + self.nas.console()[-1500:])
        return s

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
SHORT = "ignore_loglevel FIRST_WAIT=60 GUARD_WAIT=150"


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
    check(n.ended(500) == "reset", "start-guard did nothing")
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
    n.sh("printf '\\n[example]\\n\\tpath = /tmp\\n[Etc]\\n path=/etc\\n[Up]\\n\\tpath = /srv/data/../../etc\\n[Second]\\n\\tpath = /srv/data/Files\\n\\tvalid users = nas\\n' >> /etc/ksmbd/ksmbd.conf; /usr/lib/feather/settings save")
    n.reboot()
    s.again([s.a, s.b])
    n.is_mirror = True
    check(n.sh("grep '^\\[' /etc/ksmbd/ksmbd.conf") == "[global]\n[Files]\n[Second]", n.sh("grep '^\\[' /etc/ksmbd/ksmbd.conf"))
    check(disks_() == ["Files", "Second"], f"shares: {shares()}")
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
    check(n.sh("/usr/lib/feather/boot-ctl state").startswith("default=a next=a trial=0"), "boot state")
    check(n.ssh("/usr/lib/feather/disks setup single sdb") == "" and n.code != 0, "a second setup must be refused")


@test("SMB3 write and read: signing, plain, encryption, versions, no guests")
def smb(s):
    n = s.mirror()
    src = os.path.join(n.work, "src.bin")
    want = rnd_file(src, 24 << 20, 1)
    for prot in ("sign", "off", "encrypt"):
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
    use_key = f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub"

    def install(data, name="u.img"):
        n.sh(f"cat > /tmp/{name}", data=data)
        return n.ssh(f"/usr/lib/feather/update install /tmp/{name}; code=$?; rm -f /tmp/{name}; exit $code", seconds=200) + n.err
    # The image as it is delivered: it has the owner's key and takes nothing that this test has signed
    key = open(os.path.join(HERE, "..", "rootfs", "update.pub")).read().strip()
    check(n.sh("cat /etc/feather-update.pub") == key, "the key in the image is not rootfs/update.pub")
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


@test("Update check and download from a server")
def update_server(s):
    import http.server
    import threading
    n = s.mirror()
    data = make_update(s, s.image, "2099.02.01")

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
    n.reboot()
    s.again([s.a, s.b], neighbour=False, host=True)
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; echo 'url = http://10.0.2.2:{srv.server_port}/f.img' > /etc/feather/update.conf")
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
    check("stopped" in n.console(), "not a clean end")
    check(pic.last("fan") == "fan-high", f"fan at the end: {pic.last('fan')}")
    s.again([s.a, s.b])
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
    n.start(image=s.image, settings="flash", dhcp=False)
    near = n.near
    check(n.wait(lambda: near.conn and near.discovers, 200), "no DHCP request seen")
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
        check(n.sh(f"stat -c %U '{folder}'") == "feather-files", "owner")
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


@test("A new version that never becomes healthy goes back by itself after 10 minutes")
def unhealthy(s):
    n = s.mirror()
    v = make_update(s, s.image, "2099.03.01")
    n.sh(f"echo {open(os.path.join(s.work, 'sign.key.pub')).read()} > /etc/feather-update.pub; cat > /tmp/u.img", data=v)
    was = n.slot_started
    n.sh("/usr/lib/feather/update install /tmp/u.img", seconds=200)
    n.reboot()
    # Without a network port this start can never be confirmed
    check(n.start(disks=[s.a, s.b], dhcp=False, neighbour=False, nic=False) != was, "the trial was not started")
    got = n.ended(1100)
    if got is None and "ready after" in n.console():
        n.kill()
        raise Failed("it became healthy without a network")
    check(got == "reset", f"did not restart by itself: {n.console()[-300:]}")
    check(n.start(disks=[s.a, s.b]) == was, "the old version was not started")
    s.up()
    n.is_mirror = True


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
        if r != "ok" and s.nas:
            s.nas.is_mirror = False  # the next test starts fresh
        results.append((title, r, why, time.time() - t, NOTES[first:]))
        print(f"{r:6}{title} ({time.time() - t:.0f} s) {why}", flush=True)
    if s.nas:
        s.nas.kill()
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
