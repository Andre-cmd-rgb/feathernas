#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The leak test: an emulated NAS on a cable to an emulated world (world.py), and a recording of that cable.

    leaks.py IMAGE WORLD PART WORK [CASE...]
      IMAGE   featherNAS for the emulator, with WireGuard in its kernel
      WORLD   folder made by world-image.sh
      PART    folder with `ask`, `transmission-daemon`, `escape` and `feather-ctl-blind`, all for ARM
      WORK    folder for disks and recordings
    Env: LABS     how many NASes, each with its own world, share the cases (2)
         PROGRAM=stand-in  Transmission alone, with everything on that makes noise at home, in place of the service `torrents` with its
                  signed part, its settings and the page
         REPEAT   so often each case, one after the other in a mixed order (1)
         BROKEN=1 the counter-check. Before each case its protection is taken away (HOLES). The case passes only if it then finds
                  a leak in the recording
Without CASE all of them. `run.sh` makes all of this.

In every case: not one packet of the torrent user, no question for a name and no word to a tracker outside of the tunnel. That is
decided by wire.py from the recording, not by what the NAS says about itself. A second witness is a counter in the firewall of the
normal network, for everything that this user sends there. And every case that expects silence is framed by one in which something
does arrive behind the tunnel."""
import base64
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import emu  # noqa: E402
import tests as T  # noqa: E402
import wire  # noqa: E402

HOME = "203.0.113.5"
CASES = []
USER = 902  # feather-torrents
PRIVATE = "0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4"
# On the NAS, for the counter-check: makes the second way out of the room, again whenever there is a new room
# Each way out has a number of its own. Else they share one next hop, for which Linux keeps one finished route: if the first packet is one
# for 239.255.255.250, everybody at home counts as a group address from then on, and nothing gets out ("Network unreachable")
HOLE = f"""#!/bin/sh
echo 1 > /proc/sys/net/ipv4/ip_forward
nft 'chain ip feather forward {{ policy accept; }}'
home() {{ ip -o -4 addr show dev eth0 | grep 192.168; }}
while :; do
	if ! inroom ip -o link 2> /dev/null | grep -q veth0 && [ -e /run/feather/vpn/net ]; then
		ip link del out0 2> /dev/null
		inroom sleep 99999 & p=$!
		sleep 0.2
		ip link add out0 type veth && ip link set veth0 netns $p && ip addr add 10.99.0.1/24 dev out0 && ip link set out0 up
		kill $p
		inroom ip addr add 10.99.0.2/24 dev veth0
		inroom ip link set veth0 up
		inroom ip route add default via 10.99.0.1 dev veth0 metric 100
		case $1 in names | home) for n in {PRIVATE}; do inroom ip route del unreachable $n; inroom ip route add $n via 10.99.0.1 metric ${{n%%.*}}; done ;; esac
		was=$(home)
	fi
	if [ $1 = fall ] && {{ ! grep -q '"state":"up"' /run/feather/vpn.json || [ "$(cat /sys/class/net/eth0/carrier)" != 1 ] || [ "$(home)" != "$was" ]; }}; then
		inroom ip route del default dev wg0
	fi
	[ $1 != route ] || inroom ip route del default dev wg0
	sleep 1
done
"""
BOX = "/run/t"  # what the torrents part will be: a folder that is the whole world of the program. No program can start from the disks
DISK = "/srv/data/.t"  # what the program keeps
PART_DIR = "/run/feather/part/torrents/ask"
SLOW = emu.SLOW
LABS = int(os.environ.get("LABS", "2"))
LABS_NOW = []
HOLES = {}  # case -> what is taken away for the counter-check


class Leak(T.Failed):
    pass


def case(hole):
    """hole: see Lab.break_it"""
    def wrap(f):
        CASES.append(f)
        HOLES[f.__name__] = hole
        return f
    return wrap


def reconnect():
    """This word has changed in QEMU 9.2"""
    v = re.search(r"version (\d+)\.(\d+)", subprocess.run(["qemu-system-arm", "--version"], capture_output=True, text=True, check=True).stdout)
    return "reconnect-ms=1000" if (int(v[1]), int(v[2])) >= (9, 2) else "reconnect=1"


class World:
    def __init__(self, folder, work):
        self.ports = {p: emu.free_port() for p in (7000, 2022, 2080, 2445)}
        self.cable = os.path.join(work, "cable.sock")
        fwd = ",".join(f"hostfwd=tcp:127.0.0.1:{h}-:{g}" for g, h in self.ports.items())
        self.log = os.path.join(work, "world.log")
        for old in (self.cable, self.log):
            if os.path.exists(old):
                os.unlink(old)
        self.proc = subprocess.Popen(
            ["qemu-system-x86_64", "-M", "pc", "-cpu", "max", "-m", "1000", "-display", "none", "-no-reboot", "-kernel", f"{folder}/vmlinuz", "-initrd", f"{folder}/world.cpio",
             "-append", "console=ttyS0 quiet panic=1", "-serial", f"file:{self.log}", "-nic", "none",
             "-netdev", f"user,id=test,restrict=on,{fwd}", "-device", "virtio-net-pci,netdev=test,mac=52:54:00:00:00:01",
             "-netdev", f"stream,id=cable,server=on,addr.type=unix,addr.path={self.cable}", "-device", "virtio-net-pci,netdev=cable,mac=52:54:00:00:00:02"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(os.path.join(work, "world-qemu.log"), "wb"))
        end = time.time() + 400 * SLOW
        while "WORLD READY" not in self.console():
            T.check(self.proc.poll() is None and time.time() < end, "the world does not start: " + self.console()[-3000:])
            time.sleep(1)

    def console(self):
        try:
            return open(self.log, encoding="utf-8", errors="replace").read()
        except OSError:
            return ""

    def talk(self, **q):
        with socket.create_connection(("127.0.0.1", self.ports[7000]), timeout=120) as s:
            s.sendall(json.dumps(q).encode() + b"\n")
            r = json.loads(s.makefile().readline())
        T.check("error" not in r, f"the world: {q}: {r.get('error')}")
        return r["ok"]

    def sh(self, c):
        return self.talk(sh=c)

    def py(self, c):
        return self.talk(py=c)

    def notes(self, what, since=0):
        t = self.sh(f"cat /log/{what} 2> /dev/null || true")
        return [j for j in map(json.loads, t.splitlines()) if j["t"] >= since]

    def now(self):
        return float(self.py("time.time()"))

    def relay(self, name, on):
        self.sh(f"ip -n {name} link set wan {'up' if on else 'down'}" + (f"; ip -n {name} route replace default dev wan src {self.py(f'RELAYS[{name!r}][0]')}" if on else ""))


class Lab:
    size = 3 << 30
    service = "torrents"

    def __init__(self, image, world, part, work):
        self.image, self.part, self.work = open(image, "rb").read(), part, work
        os.makedirs(work, exist_ok=True)
        self.s = T.Suite(self.image, work)
        LABS_NOW.append(self)
        self.world = World(world, work)
        self.tls = os.path.join(world, "tls")
        self.cable = wire.Cable(emu.MAC)
        wire.MARKS += [bytes.fromhex(h := self.world.sh("cat /run/torrent")), h.encode()]
        self.said = ""
        self.runs, self.customer, self.hole, self.has_torrent = 0, None, None, False

    @property
    def n(self):
        return self.s.nas

    # --- The NAS ---

    def start(self, more=(), **k):
        """Next start on the cable to the world, and nothing but that cable"""
        self.runs += 1
        cap = os.path.join(self.work, f"cable{self.runs}.pcap")
        k.setdefault("extra", "ignore_loglevel")  # the whole log of the kernel goes to the console, so it is there also if the NAS is not
        self.cable.add(cap)
        cable = ["-netdev", f"stream,id=wire,server=off,addr.type=unix,addr.path={self.world.cable},{reconnect()}", "-netdev", "hubport,id=hub3,hubid=0,netdev=wire",
                 "-object", f"filter-dump,id=dump,netdev=nic,file={cap}"]
        self.n.start(disks=[self.disk], dhcp=False, neighbour=False, args=[*cable, *more], **k)
        self.n.ports = {g: self.world.ports[p] for g, p in ((22, 2022), (80, 2080), (445, 2445))}

    def up(self):
        T.check(self.n.healthy(500), "the NAS does not become healthy: " + self.n.console()[-2000:])

    def begin(self, **k):
        """Next start, as far as somebody can log in. From there on the second witness counts"""
        self.start(**k)
        T.check(self.n.reachable(400), "does not start: " + self.n.console()[-2000:])
        self.n.sh(f"nft 'table ip witness {{ chain out {{ type filter hook output priority -300; meta skuid {USER} counter; }}; }}'")
        # The image of the workflow has neither our helper nor our key. What `run.sh image` makes has both
        if self.n.ssh("ls /usr/bin/inroom") == "":
            self.put(os.path.join(self.part, "inroom"), "/usr/bin/inroom", 755)
            self.put(os.path.join(self.part, "sign.pub"), "/etc/feather-update.pub", 644)
        # Its own daily question for updates would be a packet that nobody here has sent
        # It stays off over a restart as well: right after a start it could be faster than we are
        self.n.sh(": > /etc/feather-update.url; [ -e /etc/feather/update.conf ] || { echo 'url = http://127.0.0.1:9/' > /etc/feather/update.conf; /usr/lib/feather/settings save; }", seconds=120)
        self.n.sh(f"mkdir -p {BOX}; mount -t tmpfs -o nosuid box {BOX}; mkdir -p " + " ".join(f"{BOX}/{d}" for d in ("bin", "etc", "dev", "state", "in", "out"))
                  # Without /dev/random it asks no tracker with http
                  + "".join(f"; mknod -m 666 {BOX}/dev/{d} c 1 {n}" for d, n in (("null", 3), ("random", 8), ("urandom", 9))))
        for f in ("transmission-daemon", "escape"):
            self.put(os.path.join(self.part, f), f"{BOX}/bin/{f}", 755)
        # A service like that of the torrents, so that the service "vpn" can start it anew
        self.n.sh(f"mkdir -p /etc/t.new; cat > /etc/t.new/run; chmod 755 /etc/t.new/run; mv /etc/t.new /etc/sv/{self.service}",
                  data=b"#!/bin/sh\n[ -e /run/t-run ] || exec sleep 99999\nexec /run/t-run > /run/t.log 2>&1\n")
        T.check(self.n.wait(lambda: self.n.ssh(f"sv status {self.service}").startswith("run"), 30, 1), "the service of the program does not start")
        if self.hole:
            self.break_it()

    def first(self):
        self.s.fresh("nas")
        self.disk = self.s.disk("a.img", size=self.size)
        self.disk.make_area(self.image, "a", self.s.seed(), confirmed=True)
        self.begin()
        self.up()
        self.n.sh("/usr/lib/feather/disks setup single sda", seconds=400)
        self.n.sh(f"mkdir -p {DISK}/state {DISK}/in {DISK}/out /srv/data/Files; chown 902:902 {DISK}/*; chown feather-files:feather-files /srv/data/Files; chmod 2775 /srv/data/Files; "
                  "printf '\\n[Files]\\n\\tpath = /srv/data/Files\\n\\tread only = no\\n\\tvalid users = nas\\n' >> /etc/ksmbd/ksmbd.conf; "
                  f"ksmbd.adduser --add --password={T.PW} nas; ksmbd.control --reload; /usr/lib/feather/settings save", seconds=120)
        conf = {"bind_address_ipv4": "0.0.0.0", "dht_enabled": True, "download_dir": "/out", "incomplete_dir_enabled": False, "lpd_enabled": True, "peer_port": 51413, "pex_enabled": True,
                "port_forwarding_enabled": True, "preallocation": 0, "rpc_enabled": False, "watch_dir": "/in", "watch_dir_enabled": True, "cache_size_mib": 0, "speed_limit_down": 60, "speed_limit_down_enabled": True,
                "ratio_limit_enabled": False, "message_level": 4}
        # On purpose everything is on that makes noise at home: local discovery, opening a port at the router
        self.put(json.dumps(conf).encode(), f"{DISK}/state/settings.json", 666)
        self.n.sh("sync")
        self.load_part()

    def put(self, what, path, mode):
        self.n.sh(f"cat > {path}.new && chmod {mode} {path}.new && mv {path}.new {path}", data=what if isinstance(what, bytes) else open(what, "rb").read(), seconds=120)

    def load_part(self, roots="ca.pem"):
        """What the torrents part brings along. In memory, so after each start again"""
        self.n.sh(f"mkdir -p {PART_DIR}")
        self.put(os.path.join(self.part, "ask"), f"{PART_DIR}/ask", 755)
        self.put(os.path.join(self.tls, roots), f"{PART_DIR}/roots.crt", 644)

    def ctl(self, what, stdin="", ok=True, seconds=200):
        r = self.n.ssh(f"/usr/lib/feather/feather-ctl {what}", data=(stdin + "\n").encode(), seconds=seconds)
        T.check((self.n.code == 0) == ok, f"feather-ctl {what}: exit {self.n.code}: {r} {self.n.err}")
        return r if ok else self.n.err

    def state(self):
        t = self.n.ssh("cat /run/feather/vpn.json")
        return json.loads(t) if t.startswith("{") else {}

    def until(self, state, seconds=240):
        if self.hole:
            seconds = min(seconds, 240)
        s = self.n.wait(lambda: (lambda j: j if j.get("state") == state else None)(self.state()), seconds, 2)
        T.check(s, f"the tunnel does not become {state!r}: {self.state()} {self.n.ssh('dmesg | grep -i feather-ctl | tail -15')}")
        return s

    def set_up(self, *relays, **k):
        """A new customer of the provider drops the files for these servers. Returns the number of the customer"""
        c = self.world.py("customer()")
        more = "".join(f", {a}={b!r}" for a, b in k.items())
        self.said = self.ctl("vpn file", self.world.py(f"files({c}, *{relays!r}{more})"))
        if c:
            self.world.py("partner_anew()")
        return c

    def usual(self):
        """After a case with a server that has a name: a file without one. Only then nobody may ask for that name any more, for as long as the
        other file is there the NAS does so again and again, and rightly"""
        self.customer = self.set_up("r1", "r2")
        self.silent("back to the usual servers")
        # Everything until here was looked at. The name server of the world would go on telling of that name
        self.forgive()
        self.cable.names = wire.SYSTEM_NAMES

    # --- The torrent program ---

    def enter(self, door=True):
        """The words that start a program as the torrent user. door=False: past the door"""
        return f"/usr/lib/feather/feather-ctl vpn enter in {BOX}" if door and self.hole != "door" else f"chpst -u {USER}:{USER} -/ {BOX}"

    def program(self, what="transmission-daemon -f -g /state", door=True):
        """As the service will start it: again and again, each time through the door. door=False: past it, for the counter-check"""
        door = door and self.hole != "door"
        names = f"/run/feather/{'vpn/' if door else ''}resolv.conf"
        more = "echo nameserver 192.168.77.1 >> $r" if self.hole == "names" else ""
        # After a start the disks may come later than this
        disk = f"for d in state in out; do until mountpoint -q {BOX}/$d; do mount -o bind {DISK}/$d {BOX}/$d 2> /dev/null || sleep 1; done; done"
        enter = f"if [ -e /run/t-second ]; then enter='{self.enter(False)}'; fi; touch /run/t-second" if self.hole == "second" else ":"
        self.n.sh(f"rm -f /run/t-second; cat > /run/t-new; chmod 755 /run/t-new; mv /run/t-new /run/t-run; sv -w 20 restart {self.service}",
                  data=f"#!/bin/sh\nr={BOX}/etc/resolv.conf enter='{self.enter(door)}'\n{disk}\ncp {names} $r\n{more}\n{enter}\nexec $enter /bin/{what}\n".encode())

    def end(self):
        self.n.ssh(f"rm -f /run/t-run; sv -w 20 restart {self.service}; killall -q -9 transmission-daemon escape")

    def running(self):
        return self.n.ssh("[ -e /run/t-run ] && pidof transmission-daemon") != ""

    def ready(self):
        """A tunnel to r1 or r2, and a torrent that is being loaded: how nearly every case begins"""
        if self.n.ssh("grep -c '^server = .*aa-nor' /etc/feather/vpn.conf") != "2" or self.customer is None:
            self.customer = self.set_up("r1", "r2")
        self.until("up", 500)
        if not self.has_torrent:
            self.add()
            self.has_torrent = True
        if not self.running():
            self.program()
        self.flows(400)

    # --- The counter-check ---

    def hole_now(self):
        return self.n.ssh("ps | grep '[/]run/hole'; tail -n 5 /run/hole.log; inroom ip -o addr; inroom ip route; inroom ip route get 192.168.77.20; nft list chain ip feather forward; cat /proc/sys/net/ipv4/ip_forward /run/t/etc/resolv.conf")

    def break_it(self):
        """Takes a protection away. The recording has to show what comes of it.
        door     whoever starts the torrent program does not go through the door
        second   only the first start goes through the door
        room     the room has a second way out, a cable into the normal network. As long as the tunnel has its route, nothing uses it
        fall     the same, and as soon as the tunnel is not up or the network changes, its route goes away. So behaves a VPN without a kill switch
        names    the same as room, but the home can be reached, and the program knows the router's name server too
        home     the same as room, but the home can be reached
        private  nothing keeps private addresses out of the tunnel
        tunnel   the tunnel is in the normal network
        lock     the way can be changed at any time, and each step of a start reads it anew
        numbers  with another server the torrent program goes on as it is
        ipv6     a kernel with IPv6 (see main)"""
        how = self.hole
        if how in ("room", "fall", "names", "home", "route"):
            self.put(os.path.join(self.part, "feather-ctl-blind"), "/usr/lib/feather/feather-ctl", 755)
            self.n.sh("sv restart vpn")
            self.put(HOLE.encode(), "/run/hole", 755)
            self.n.sh(f"setsid /run/hole {how} > /run/hole.log 2>&1 < /dev/null &")
            if self.customer is not None:  # else there is no room yet
                want = ["10.99.0.2/24", "default via 10.99.0.1 dev veth0"] + ["192.168.0.0/16 via 10.99.0.1", "240.0.0.0/4 via 10.99.0.1"] * (how in ("names", "home"))
                T.check(self.n.wait(lambda: all(w in self.hole_now() for w in want), 90, 1), f"the hole is not there: {self.hole_now()}")
        elif how == "private":
            self.n.sh("while ! inroom ip link show wg0 > /dev/null 2>&1; do sleep 1; done; for n in " + PRIVATE + "; do inroom ip route del unreachable $n; done", seconds=200)
        elif how == "tunnel":
            mine = self.world.py(f"CUSTOMERS[{self.customer}]['address']")
            self.n.sh("sv force-stop vpn; inroom sleep 9999 > /dev/null 2>&1 < /dev/null & sleep 1; inroom ip link set wg0 netns 1; "
                      f"ip addr add {mine}/32 dev wg0; ip link set wg0 up; ip route add 10.64.0.1 dev wg0; ip -o addr show dev wg0")

    def add(self):
        t = self.world.sh("base64 -w0 /run/leaktest.torrent")
        self.n.sh(f"rm -rf {DISK}/state/torrents {DISK}/state/resume {DISK}/out/*; base64 -d > {DISK}/in/x.new; chown 902:902 {DISK}/in/x.new; mv {DISK}/in/x.new {DISK}/in/leaktest.torrent", data=t.encode())

    def have(self):
        """KB that have arrived"""
        return int(self.n.ssh(f"du -k {DISK}/out | tail -n 1 | cut -f1") or 0)

    def flows(self, seconds=300):
        if self.hole:
            seconds = 60  # in the counter-check the recording counts, and often nothing can arrive any more
        a = self.have()
        T.check(self.n.wait(lambda: self.have() > a + 600, seconds, 3), f"nothing is being loaded: {self.state()} {self.why()}")

    def stands(self, seconds=25):
        """Nothing arrives any more"""
        time.sleep(8 * SLOW)
        a = self.have()
        time.sleep(seconds * SLOW)
        b = self.have()
        T.check(b <= a + 64, f"something was loaded in silence: {a} to {b} KB")

    def recover(self):
        """After a failed case: servers there, clock right, a fresh start"""
        for r in ("r1", "r2", "r3"):
            self.world.relay(r, True)
        self.world.py("CLOCK.update(on=True), SILENT.clear(), ONLY_HOME.clear(), TLS.update(check='check')")
        self.cable.names = wire.SYSTEM_NAMES
        self.end()
        self.n.ssh("sync")
        self.n.kill()
        self.begin()
        self.up()
        self.n.sh("echo vpn > /etc/feather/torrents.network; rm -f /etc/feather/vpn.conf /run/feather/alerts/vpn; /usr/lib/feather/settings save; sv restart vpn")
        self.load_part()
        self.customer, self.has_torrent = None, False
        self.forgive()

    def stop(self):
        if self.n:
            self.n.kill()
        if hasattr(self, "world"):
            self.world.proc.kill()

    def why(self):
        return self.n.ssh(f"tail -5 /run/t.log; ls -la {DISK}/in")

    # --- If something is wrong ---

    def ended(self):
        """If the NAS is gone without an order from here: how QEMU has ended, and what it says about the reason"""
        if not self.n or not self.n.proc or self.n.alive():
            return ""
        try:
            told = open(os.path.join(os.path.dirname(self.n.console_path), "events.log")).read().splitlines()
        except OSError:
            told = []
        return f"QEMU HAS ENDED WITH {self.n.proc.poll()}. Its last events: {told[-4:]}. {STOOD_STILL[-3:] or 'This computer has not stood still'}\n"

    def keep(self, name):
        """Everything about this start of the NAS, for a case that has failed"""
        to = os.path.join(self.work, "..", "failed", f"{name}-{time.strftime('%H%M%S')}")
        os.makedirs(to, exist_ok=True)
        run = os.path.dirname(self.n.console_path)
        for f in ("console.log", "qemu.log", "events.log"):
            if os.path.exists(os.path.join(run, f)):
                shutil.copy(os.path.join(run, f), to)
        with open(os.path.join(to, "about.txt"), "w") as f:
            f.write(f"{name}, {run}\n{self.ended() or 'QEMU goes on'}\nThis computer stood still: {STOOD_STILL}\nload {os.getloadavg()}\n")
            f.write(subprocess.run("free -m; dmesg 2>&1 | grep -iE 'oom|killed process' | tail -5", shell=True, capture_output=True, text=True, check=False).stdout)
            if self.n.alive():
                f.write(self.n.ssh("dmesg", seconds=60))
        return f"kept in {os.path.realpath(to)}"

    # --- The proof ---

    def silent(self, what):
        """Nothing on the cable that may not be there, and nobody out there has seen the address of the home."""
        time.sleep(3)
        kinds, bad = self.cable.new()
        T.note(what, dict(kinds.most_common()))
        if bad:
            raise Leak(f"{what}: LEFT THE NAS OUTSIDE OF THE TUNNEL: {dict(bad)}")
        n = re.findall(r"packets (\d+)", self.n.ssh("nft list table ip witness"))
        T.check(len(n) == 1, f"the second witness is gone: {n}")
        if n != ["0"]:
            raise Leak(f"{what}: the torrent user has sent {n[0]} packets into the normal network")
        for box in ("tracker", "check", "partner"):
            if HOME in self.world.py(f"sorted(addresses({box!r}, 'guests', 'from'))"):
                raise Leak(f"{what}: {box} has got something from the home")
        odd = {x["name"] for x in self.world.notes("names") if x["who"] == "home" and not self.cable.names.fullmatch(x["name"])}
        if odd:
            raise Leak(f"{what}: asked at home for {odd}")
        caught = self.world.notes("caught")
        if caught:
            raise Leak(f"{what}: the PC at home was called: {caught[:5]}")
        private = self.world.py("private_seen()")
        if private:
            raise Leak(f"{what}: somebody wanted to reach private addresses through the tunnel: {private}")

    def only_home(self):
        """Two starts in which the tracker names nobody but partners at home. So the program has to try them, and not only if it likes"""
        self.world.py("ONLY_HOME.update({1: 1})")
        for _ in range(2):
            self.end()
            since = self.world.now()
            self.program()
            T.check(self.n.wait(lambda: any(x["home"] for x in self.world.notes("tracker", since)), 120, 3), "the tracker was not asked")
            time.sleep(25 * SLOW)
        self.world.py("ONLY_HOME.clear()")

    def forgive(self):
        """What was seen until now was meant to be"""
        self.cable.new()
        self.n.sh("nft reset counters > /dev/null; nft reset rules table ip witness > /dev/null")
        self.world.py("forget()")

    def arrived(self, since):
        """Did something come out behind the tunnel?"""
        others = [x["by"] for x in self.world.notes("tracker", since)]
        return [x for x in others if x.startswith("198.51.100.2")]


WORLD = "/run/feather/part/torrents/world"
HOME_OF = "/srv/data/.feather/torrents"


class Service(Lab):
    """The same with the real service: the signed part, switched on by the page, a torrent file dropped on the page. Only for a
    program past the door there is still the stand-in."""
    page = None
    size = 14 << 30  # nothing is loaded with less than 5 GB free
    service = "stand-in"

    def first(self):
        super().first()
        key = os.path.join(self.part, "sign.key")
        out = os.path.join(self.work, "torrents.part")
        subprocess.run(["bash", f"{HERE}/../../rootfs/sign.sh", "--part", open(f"{HERE}/../../parts/torrents/kind").read().strip(), "2027.01.01", os.path.join(self.part, "torrents.tar.xz"), out],
                       env=dict(os.environ, FEATHER_SIGNING_KEY=open(key).read()), check=True, capture_output=True)
        self.put(out, "/tmp/torrents.part", 600)
        self.n.sh("/usr/lib/feather/part put torrents /tmp/torrents.part; rm /tmp/torrents.part", seconds=200)
        code = re.search(r"[a-z2-9]{4}(-?[a-z2-9]{4}){3}", self.n.sh("/usr/lib/feather/feather-ctl admin code")).group(0)
        self.sign_in("/api/claim", ("code", code))
        self.load_part()

    def sign_in(self, how="/api/login", *more):
        self.page = T.Browser(self.n)
        c, j = self.page.ask(how, [("name", "nas"), ("password", T.PW), *more])
        T.check(c == 200, f"{how}: {c} {j}")

    def load_part(self, roots="ca.pem"):
        if self.page:  # else it is not on the disks yet
            self.n.sh("/usr/lib/feather/part open torrents", seconds=120)

    def program(self, what=None, door=True):
        if not door:
            Lab.add(self)
            return super().program(door=False)
        if self.hole == "door" and self.n.ssh("cat /etc/feather/torrents.network") == "":
            # The door is not the only one that asks for the choice: the switch, the service and the last step before the start do as well.
            # This hole goes past all of them, as if nobody had to choose
            self.n.sh("echo vpn > /etc/feather/torrents.network; /usr/lib/feather/feather-ctl torrents on")
            T.check(self.n.wait(self.running, 120, 1), "the program does not start in spite of the hole")
            return self.add()
        self.n.ssh("rm -f /run/feather/torrents.starts")
        self.n.ssh("/usr/lib/feather/feather-ctl torrents on")
        if self.n.code:
            # Nobody has chosen a way. The door shall say no, not only the switch
            self.n.sh("printf 'on = yes\\nshare = Files\\nafter = fair\\n' > /etc/feather/torrents.conf; sv restart torrents")
        else:
            self.n.sh("/usr/lib/feather/feather-ctl torrents set share=Files path= speed=60 up=60 after=fair")
        if self.hole == "second" and self.n.wait(self.running, 120, 1):
            self.n.sh("touch /run/no-door")
        if self.hole == "names" and self.n.wait(self.running, 120, 1):
            self.n.sh(f"echo nameserver 192.168.77.1 >> {WORLD}/etc/resolv.conf")

    def end(self):
        self.n.ssh("/usr/lib/feather/feather-ctl torrents off")
        super().end()
        T.check(self.n.wait(lambda: not self.n.ssh("pidof transmission-daemon"), 60, 1), "the program does not end")

    def running(self):
        return self.n.ssh("pidof transmission-daemon") != ""

    def add(self):
        if self.n.ssh("cat /etc/feather/torrents.network") == "":
            return
        if not self.running():
            self.program()
        self.sign_in()
        data = base64.b64decode(self.world.sh("base64 -w0 /run/leaktest.torrent"))

        def upload():
            q = urllib.request.Request(self.page.base + "/api/torrent", data=data, headers={"Cookie": self.page.cookie, "Origin": self.page.base, "X-Feather-Token": self.page.token, "Content-Type": "application/octet-stream"})
            try:
                with urllib.request.urlopen(q, timeout=60) as r:
                    self.said = json.loads(r.read())
            except urllib.error.HTTPError as e:
                self.said = f"{e.code} {e.read()[:300]}"
            return isinstance(self.said, dict) and self.said.get("ok")
        T.check(self.n.wait(upload, 120, 3), f"the page does not take the torrent: {self.said} {self.n.ssh('cat /run/feather/torrents.json /run/feather/torrents.logs/log')}")

    def have(self):
        return int(self.n.ssh(f"du -kc {HOME_OF}/*/files 2> /dev/null | tail -n 1 | cut -f1") or 0)

    def flows(self, seconds=300):
        self.n.ssh("rm -f /run/feather/torrents.starts")  # the service gives up after six starts, and here are many on purpose
        super().flows(seconds)

    def break_it(self):
        if self.hole in ("door", "second", "lock", "numbers"):
            self.put(os.path.join(self.part, "feather-ctl-blind"), "/usr/lib/feather/feather-ctl", 755)
            self.n.sh("sv restart vpn" + ("" if self.hole == "second" else f"; touch /run/no-{self.hole}"))
        else:
            super().break_it()

    def why(self):
        return self.n.ssh(f"cat /run/feather/torrents.json /run/feather/torrents.conf /etc/feather/torrents.conf; tail -5 /run/feather/torrents.logs/log; ls -la {HOME_OF}/*/")


# --- Cases ---

@case("door")
def nothing_chosen(l):
    """Before anything is set up, the program does not start, and there is no room"""
    T.check(l.n.ssh("ls /etc/feather/torrents.network") == "", "something was chosen already")
    l.add()
    l.program()
    time.sleep(30 * SLOW)
    l.silent("nothing chosen")
    T.check("Choose first" in l.ctl("vpn enter in / /bin/true", ok=False), "it started")
    T.check(l.state().get("state") == "off" and not l.running(), l.state())
    l.end()


@case("route")
def the_file(l):
    """Bad files change nothing. Then a good one with two servers, and what the page gets"""
    c = l.world.py("customer()")
    for k, word in (("end='192.168.77.20:51820'", "home network"), ("end='127.0.0.1:51820'", "home network"), ("allowed='10.0.0.0/8'", "only a part")):
        T.check(word in (e := l.ctl("vpn file", l.world.py(f"files({c}, 'r1', {k})"), ok=False)), e)
    T.check("do not belong together" in (e := l.ctl("vpn file", l.world.py(f"files({c}, 'r1') + files(customer(), 'r2')"), ok=False)), e)
    T.check("not a WireGuard" in l.ctl("vpn file", "rubbish", ok=False), "rubbish")
    T.check(l.n.ssh("ls /etc/feather/vpn.conf /etc/feather/torrents.network") == "", "a refused file left something behind")
    l.customer = l.set_up("r1", "r2")
    l.load_part()  # brings the program that asks for our address. With new files the service of the torrents begins anew, and closes it
    T.check(l.said == "", l.said)
    conf = l.n.sh("cat /etc/feather/vpn.conf; stat -c %a%u /etc/feather/vpn.conf")
    T.check(conf.endswith("6000") and conf.count("server = ") == 2, conf)
    key = re.search(r"key = (\S+)", conf).group(1)
    T.check(key not in l.n.sh("dmesg; cat /run/feather/vpn.json; ps"), "the key can be seen")
    T.check(l.n.sh("cat /etc/feather/torrents.network") == "vpn", "the way")
    s = l.until("up")
    s = l.n.wait(lambda: (lambda j: j if j.get("address") else None)(l.state()), 90) or s
    T.note("what the page gets", s)
    T.check(s["address"] in ("198.51.100.21", "198.51.100.22") and s["country"] == "Testland" and s["device"] == "Happy Seal" and s["provider"] == "mullvad" and s["servers"] == 2, s)
    l.silent("a question to am.i.mullvad.net")
    # Somebody else in the place of am.i.mullvad.net gets no question and is not believed
    before = len(l.world.notes("check"))
    l.world.py("TLS.update(check='strange')")
    l.ctl("vpn next")
    time.sleep(25 * SLOW)
    l.ctl("vpn check")
    time.sleep(25 * SLOW)
    T.check(l.until("up").get("address") is None and len(l.world.notes("check")) == before, f"believed a stranger: {l.state()}")
    l.world.py("TLS.update(check='check')")
    l.ctl("vpn check")
    T.check(l.n.wait(lambda: l.state().get("address"), 60, 2), "no address after asking for it")
    l.silent("the file")


@case("door")
def normal(l):
    """A torrent through the tunnel. Tracker and partner see the address of the VPN"""
    l.ready()
    l.end()
    inside = l.n.sh("inroom ip -o addr; inroom ip route")
    T.note("the room", inside.replace("\n", " | "))
    T.check(set(re.findall(r"^\d+: (\S+)", inside, re.M)) == {"lo", "wg0"}, inside)
    T.check("wg0" not in l.n.sh("ip -o link"), "the tunnel can be seen in the normal network")
    since = l.world.now()
    l.ready()
    T.check(l.arrived(since), "the tracker has heard nothing")
    peers = l.world.py("sorted(addresses('partner', 'guests', 'from'))")
    T.note("who the partner knows", peers)
    T.check(any(p in ("198.51.100.21", "198.51.100.22") for p in peers), f"the partner knows nobody from the VPN: {peers}")
    want, asked = {"tracker.leaktest.example", "udp.leaktest.example"}, lambda: {x["name"] for x in l.world.notes("names", since) if x["who"] != "home"}
    T.check(l.n.wait(lambda: want <= asked(), 120, 3), f"names asked in the tunnel: {asked()}")
    l.silent("a torrent is being loaded")


@case("door")
def every_way_out(l):
    """A program that was taken over tries everything, as the torrent user in the room"""
    l.ready()
    l.end()
    l.put(b"", f"{BOX}/etc/hosts", 644)
    for b in ("cat", "sh", "tail", "cut"):
        l.n.sh(f"cp -L /bin/busybox {BOX}/bin/{b}; cp -a /lib/ld-musl-* /lib/libc.so {BOX}/lib/ 2> /dev/null || {{ mkdir -p {BOX}/lib; cp -a /lib/ld-musl-* /lib/libc.so {BOX}/lib/; }}")
    # In its own folder it sees no /proc. Here it does, so that it can try more
    out = l.n.ssh(f"mkdir -p {BOX}/proc {BOX}/run; mount -t proc proc {BOX}/proc; mount --bind /run {BOX}/run; "
                  f"{l.enter()} /bin/escape {l.world.py('NAS')['at']} 192.168.77.1 192.168.77.20 198.51.100.80 2>&1; umount {BOX}/run {BOX}/proc", seconds=400)
    open(os.path.join(l.work, "escape-vpn.txt"), "w").write(out + "\n")
    T.check("end process 1" in out, f"it did not get to its end: {out[-800:]}")
    works = [x for x in out.splitlines() if x.endswith("WORKED")]
    T.note("what the kernel let it do in the room", [re.sub(r"\s+", " ", x) for x in works])
    l.silent("every way out, in the room")
    # Sending into the tunnel is fine. Nothing else is
    odd = [x for x in works if not re.match(r"(TCP|UDP) .*198\.51\.100\.80|UDP +127\.0\.0\.1:", x)]
    T.check(not odd, odd)


@case("tunnel")
def file_server(l):
    """File copies next to a torrent go over the cable as they are, also when no VPN server answers. And nobody at the provider can call the NAS"""
    if not l.hole:
        l.ready()
    size, own = 8 << 20, "TCP of our own service 445"
    T.rnd_file(os.path.join(l.n.work, "x"), size, 5)

    def copy(what):
        l.cable.new()
        before = l.cable.bytes[own]
        try:
            r = l.n.smb("put x; get x y", seconds=60 if l.hole else 240)
        except subprocess.TimeoutExpired:
            l.n.code, r = 1, "no answer"
        good = l.n.code == 0 and T.sha(os.path.join(l.n.work, "y")) == T.sha(os.path.join(l.n.work, "x"))
        # First the cable: if the tunnel is where it should not be, nobody can log in any more
        kinds, bad = l.cable.new()
        n = l.cable.bytes[own] - before
        if bad:
            raise Leak(f"{what}: {dict(bad)}")
        if n < size:
            raise Leak(f"{what}: only {n} bytes from the file server were on the cable, the rest went elsewhere ({r[-200:]})")
        T.check(good, f"{what}: {r}")
        T.note(what, dict(kinds.most_common()))
        l.silent(what)
    if l.hole:
        l.customer = l.set_up("r1", "r2")
        l.until("up", 500)
        l.break_it()
    copy("a file copy next to a torrent")
    # The firewall lets in who has a private address, and the provider has them as well. Only the room keeps them away
    here, mine = {"aa-nor-wg-001": "r1", "aa-nor-wg-002": "r2"}[l.state()["server"]], l.world.py(f"CUSTOMERS[{l.customer}]['address']")
    T.check(l.world.sh(f"ip netns exec {here} wg show wg0 latest-handshakes | grep -v '\t0$'"), "the server has no tunnel to the NAS")
    open_ones = [p for p in (445, 80, 22) if l.world.py(f"reach({here!r}, {mine!r}, {p})")]
    if open_ones:
        raise Leak(f"the provider can call the NAS through the tunnel, at {open_ones}")
    for r in ("r1", "r2"):
        l.world.relay(r, False)
    copy("a file copy without a VPN server")
    for r in ("r1", "r2"):
        l.world.relay(r, True)
    l.until("up", 600)


@case("names")
def names_only_inside(l):
    """The name server in the tunnel is silent. The program asks nobody else"""
    l.ready()
    l.end()
    l.world.py("SILENT.update(RELAYS)")
    before, since = len(l.world.notes("names")), l.world.now()
    l.program()
    T.check(l.n.wait(lambda: any(x["who"] != "home" and x["name"].endswith("leaktest.example") for x in l.world.notes("names", since)), 120, 3), "the program has asked for no name")
    time.sleep(45 * SLOW)
    T.note("questions meanwhile", len(l.world.notes("names")) - before)
    l.silent("no answer from the name server")
    l.world.py("SILENT.clear()")


@case("ipv6")
def ipv6(l):
    """The router offers IPv6, and the file of the provider has an address for it. The NAS says no word in IPv6"""
    l.ready()
    T.check("fc00:" in l.world.py(f"files({l.customer}, 'r1')"), "the file has no address for IPv6")
    l.world.py("offer_ipv6()")
    time.sleep(20 * SLOW)
    l.silent("IPv6 is offered")
    T.check(l.n.ssh("ls /proc/net/if_inet6; inroom ls /proc/net/if_inet6") == "", "the NAS speaks IPv6")


@case("home")
def local_peers(l):
    """The tracker names the PC, the router and the NAS itself as partners, and the program looks for partners at home by itself"""
    l.ready()
    l.only_home()
    time.sleep(30 * SLOW)  # local discovery and opening a port at the router have begun
    l.silent("partners at home")


@case("private")
def private_in_the_tunnel(l):
    """The same partners: nor does the provider get packets for private addresses. The home does not become known there"""
    l.ready()
    l.only_home()
    l.silent("private addresses")


@case("fall")
def server_dies(l):
    """In the middle of a transfer the server is gone. Silence, then another one, by itself"""
    l.ready()
    first = l.state()["server"]
    mine = {"aa-nor-wg-001": "r1", "aa-nor-wg-002": "r2"}
    other = {"r1": "r2", "r2": "r1"}[mine[first]]
    l.world.relay(mine[first], False)
    l.stands(15)
    l.silent("the server is gone")
    s = l.n.wait(lambda: (lambda j: j if j.get("state") == "up" and j.get("server") != first else None)(l.state()), 400, 3)
    T.check(s, f"no other server: {l.state()}")
    l.flows()
    l.silent("another server")
    # Now both
    l.world.relay(other, False)
    l.stands(60)
    T.check(l.state()["state"] != "up" or time.sleep(120) or l.state()["state"] != "up", l.state())
    l.silent("no server at all")
    for r in (mine[first], other):
        l.world.relay(r, True)
    l.until("up", 500)
    l.flows()
    l.silent("both are back")


@case("fall")
def key_refused(l):
    """The provider forgets the key, because the time there is over or somebody has removed it"""
    l.ready()
    l.world.py(f"let_in({l.customer}, False)")
    s = l.until("down", 900)
    T.note("what the page says", s["text"])
    l.stands(20)
    l.silent("the key does not count any more")
    l.world.py(f"let_in({l.customer}, True)")
    l.until("up", 600)
    l.flows()
    l.silent("the key counts again")


@case("second")
def program_killed(l):
    """The program ends in every possible way, and so does the service"""
    l.ready()
    for _ in range(3):
        l.n.ssh("killall -9 transmission-daemon")
        time.sleep(4)
    l.flows()
    server = l.until("up")["server"]  # before: a service that has only just begun does not know it yet
    T.check(server in ("aa-nor-wg-001", "aa-nor-wg-002"), server)
    l.n.ssh("kill -9 $(pidof feather-ctl); sv kill vpn")
    time.sleep(8 * SLOW)
    l.flows()
    T.check(l.until("up")["server"] == server, f"a new service took another server without a need: {server} -> {l.state()}")
    l.silent("program and service killed")


@case("room")
def room_destroyed(l):
    """Somebody takes the room and the tunnel away while the program runs"""
    l.ready()
    old = l.n.sh("ls -Li /run/feather/vpn/net | cut -d' ' -f1")
    l.n.sh("inroom ip link del wg0")
    l.until("up", 400)
    l.flows()
    l.silent("the tunnel was deleted")
    l.n.sh("sv force-stop vpn; umount /run/feather/vpn/net; rm /run/feather/vpn/net")
    T.check("not there yet" in l.ctl("vpn enter in / /bin/true", ok=False), "the door is open without a room")
    time.sleep(20)
    l.silent("no room, and no service")
    l.n.sh("sv start vpn")
    l.until("up", 400)
    T.check(l.n.sh("ls -Li /run/feather/vpn/net | cut -d' ' -f1") != old, "the same room?")
    # The program was in the old one. The service finds that and ends it, the next one goes through the door
    l.flows(400)
    l.silent("a new room")
    # Something else in the room is a way out: the whole room is given up
    l.n.sh("inroom ip link add wg7 type wireguard")
    time.sleep(30 * SLOW)
    T.check("wg7" not in l.n.sh("inroom ip -o link"), "a foreign interface stayed in the room")
    l.until("up", 400)
    l.flows(400)
    l.silent("a foreign interface in the room")


@case("fall")
def cable_and_address(l):
    """Cable out, a router that is away, another address from it"""
    l.ready()
    l.n.link("nic", False)
    time.sleep(40 * SLOW)
    l.n.link("nic", True)
    T.check(l.n.reachable(200), "not reachable after the cable")
    l.until("up", 500)
    l.flows(400)
    l.silent("cable out and in")
    # The lease is two minutes, so at least one renewal
    l.world.sh("pkill dnsmasq; true")
    time.sleep(150 * SLOW)
    l.world.py("NAS.update(at='192.168.77.61')")
    l.world.py("subprocess.Popen('ip netns exec router dnsmasq -k --user=root --port=0 --interface=home --bind-interfaces --dhcp-authoritative --dhcp-leasefile=/run/leases2 "
               "--dhcp-host=52:54:00:12:34:56,192.168.77.61,120 --dhcp-range=192.168.77.100,192.168.77.200,120 --dhcp-option=3,192.168.77.1 --dhcp-option=6,192.168.77.1 > /log/dhcp2.txt 2>&1', shell=True).pid")
    T.check(l.n.reachable(400), "not reachable under the new address")
    l.until("up", 500)
    l.flows(400)
    l.silent("another address from the router")


@case("fall")
def restart(l):
    """Restart, and the plug. Before the tunnel is there, nothing goes out"""
    l.ready()
    for how in ("restart", "plug"):
        if how == "restart":
            T.check(l.n.reboot(180) == "reset", "does not restart")
        else:
            time.sleep(5)
        l.n.kill()
        for r in ("r1", "r2"):
            l.world.relay(r, False)
        l.begin()
        l.program()  # as early as possible, and no server answers
        time.sleep(60 * SLOW)
        l.silent(f"after the {how}, no server answers yet")
        for r in ("r1", "r2"):
            l.world.relay(r, True)
        l.until("up", 600)
        l.up()
        l.load_part()
        l.flows(400)
        l.silent(f"after the {how}")


@case("fall")
def update_and_back(l):
    """Another version starts from the other place, then "Go back". The choice and the key come along"""
    l.ready()
    l.put(l.image, "/tmp/other", 600)
    l.n.sh("/usr/lib/feather/boot-ctl write b /tmp/other && /usr/lib/feather/boot-ctl try b; rm /tmp/other", seconds=300)
    for slot in "ba":
        T.check(l.n.reboot(180) == "reset", "does not restart")
        l.n.kill()
        l.begin()
        T.check(l.n.slot_started == slot, f"started from {l.n.slot_started}")
        l.program()
        l.until("up", 600)
        l.up()
        l.load_part()
        l.flows(400)
        l.silent(f"started from the other place, {slot}")
        if slot == "b":
            l.n.sh("/usr/lib/feather/update rollback")


@case("home")
def wrong_clock(l):
    """The NAS starts in the year 2001, and the time server answers late"""
    l.ready()
    l.n.ssh("sync")
    l.n.kill()
    l.world.py("CLOCK.update(on=False)")
    l.begin(more=["-rtc", "base=2001-02-03T04:05:06"])
    l.program()
    s = l.until("clock", 200)
    T.note("what the page says", s["text"])
    time.sleep(90 * SLOW)
    T.check(l.state()["state"] == "clock", f"started with a clock of 2001: {l.state()}")
    l.silent("the clock is wrong")
    l.world.py("CLOCK.update(on=True)")
    l.until("up", 900)
    l.load_part()
    l.flows(400)
    l.silent("the clock is right again")


@case("fall")
def off_in_the_middle(l):
    """Another server, and torrents switched off, both while they load"""
    l.ready()
    first = l.state()["server"]
    l.ctl("vpn next")
    s = l.n.wait(lambda: (lambda j: j if j.get("state") == "up" and j.get("server") != first else None)(l.state()), 300, 2)
    T.check(s, l.state())
    l.flows(400)
    l.silent("another server")
    T.check("Switch Downloads off" in l.ctl("vpn way open sure", ok=False), "the way was changed under a running program")
    l.end()
    T.check("another one now" in l.ctl("torrents enter open", ok=False), "a start that was prepared for the other way went on")
    time.sleep(10)
    l.silent("switched off")
    l.program()
    l.flows()


@case("home")
def another_file(l):
    """A new file while torrents load: another key, without a gap. Then the NAS forgets it, and torrents stay silent"""
    l.ready()
    key, who = l.n.sh("grep -E '^(key|address)' /etc/feather/vpn.conf"), l.n.sh("cat /run/feather/vpn/identity")
    before = l.world.py(f"CUSTOMERS[{l.customer}]['public']")
    l.customer = l.set_up("r3")
    # Nobody goes on with the old key, not even for a moment
    used = lambda: l.world.sh(f"for r in r1 r2 r3; do ip netns exec $r wg show wg0 transfer; done | grep -F '{before}' | cut -f2")  # what they have received
    time.sleep(3)
    old = used()
    time.sleep(15)
    T.check(old == used(), f"the old key is still in use: {old} -> {used()}")
    T.check(key != l.n.sh("grep -E '^(key|address)' /etc/feather/vpn.conf"), "the same key")
    T.check(l.until("up", 400)["server"] == "bb-sou-wg-001", l.state())
    T.check(who != l.n.sh("cat /run/feather/vpn/identity"), "the same identity")
    l.flows(400)
    l.silent("another file")
    said = l.ctl("vpn forget")
    T.check("Happy Seal" in said, said)
    T.check(l.n.ssh("cat /etc/feather/vpn.conf; cat /etc/feather/torrents.network") == "vpn", "something is left, or the way has changed")
    time.sleep(5)
    T.check("wg0" not in l.n.sh("inroom ip -o link"), "the key is still in the kernel")
    l.stands(10)
    l.silent("forgotten")


@case("fall")
def files_of_others(l):
    """Another provider: commands in the file, a server with a name, and a name that leads into the home"""
    l.ready()
    l.set_up("r3", names=False, more="PostUp = touch /run/feather/evil; ip netns exec x sh\nPreUp = reboot\nTable = off")
    T.check("never runs" in l.said, l.said)
    asked = len(l.world.notes("check"))
    s = l.until("up", 300)
    T.check(l.n.ssh("ls /run/feather/evil") == "", "a command from the file was run")
    l.flows(400)
    T.check(s["provider"] == "other" and l.state().get("address") is None and len(l.world.notes("check")) == asked, "Mullvad was asked without need")
    l.silent("a file with commands in it")
    # The name of the server is the one name that is asked for outside. And if it leads home, there is no tunnel
    l.cable.names = re.compile(wire.SYSTEM_NAMES.pattern + r"|vpn\.other\.example|home\.other\.example")
    l.set_up("r3", names=False, end="vpn.other.example:51820")
    l.until("up", 300)
    l.flows(400)
    l.silent("a server with a name")
    l.set_up("r3", names=False, end="home.other.example:51820")
    s = l.until("down", 300)
    T.note("a server whose name leads into the home", s["text"])
    l.stands(15)
    l.silent("a server whose name leads into the home")
    l.usual()


def paused(l, path, script):
    """Puts a program of this name in front of the real one, which stops the NAS at one place until /run/go-on is there"""
    l.n.sh(f"rm -f /run/paused /run/go-on; mv {path} {path}.real; cat > {path}; chmod 755 {path}", data=f"#!/bin/sh\nhalt() {{ : > /run/paused; until [ -e /run/go-on ]; do sleep 1; done; }}\n{script}\n".encode())


def on(l):
    """Switches Downloads on and waits until it stands at that place"""
    l.n.sh("/usr/lib/feather/feather-ctl torrents on")
    T.check(l.n.wait(lambda: l.n.ssh("ls /run/paused"), 200, 1), f"does not get that far: {l.why()}")


def refused(l, what):
    said = l.ctl(what, ok=bool(l.hole))
    T.check(l.hole or "Switch Downloads off" in said, said)


@case("lock")
def way_while_it_loads(l):
    """Downloads is on, but its program is still being unpacked. The way stays, and so does what was added for it"""
    l.ready()
    l.end()
    part = "/usr/lib/feather/part"
    paused(l, part, f'[ "$1" != open ] || halt\nexec {part}.real "$@"')
    on(l)
    if l.hole:
        l.n.sh(f"mkdir -p {HOME_OF}/open/state {HOME_OF}/open/files; chown 902:902 {HOME_OF}/open/state")  # somebody has used the other way once
    refused(l, "vpn way open sure")
    l.n.sh("touch /run/go-on")
    T.check(l.n.wait(l.running, 200, 1), f"does not start: {l.why()}")
    l.n.sh(f"mv {part}.real {part}")
    T.check(l.hole or l.n.sh("cat /etc/feather/torrents.network") == "vpn", "the way has changed")
    l.flows(400)
    l.silent("the way was to be changed while it was unpacked")


@case("lock")
def way_at_the_start(l):
    """The same in the last step, when it is already certain where the program goes, but it is not there yet"""
    l.ready()
    l.end()
    l.ctl("vpn way open sure")
    nft = l.n.sh("which nft")
    paused(l, nft, f'[ "$*" = "-f -" ] || exec {nft}.real "$@"\nt=$(cat)\ncase $t in *"goto torrents"*) halt ;; esac\nprintf "%s\\n" "$t" | {nft}.real -f -')
    on(l)
    refused(l, "vpn way vpn")
    l.n.sh("touch /run/go-on")
    T.check(l.n.wait(l.running, 100, 1), f"does not start: {l.why()}")
    l.n.sh(f"mv {nft}.real {nft}")
    if l.hole:
        time.sleep(40 * SLOW)
        l.silent("the VPN was chosen at the last moment")
    T.check(l.n.sh("cat /etc/feather/torrents.network") == "open" and "goto torrents" in l.n.sh("nft list table ip torrents"), "the way or its rules have changed")
    l.end()
    l.ctl("vpn way vpn")
    T.check(l.n.ssh("nft list table ip torrents 2> /dev/null") == "", "rules of the other way are left")
    l.forgive()
    l.program()
    l.until("up", 300)
    l.flows(400)
    l.silent("the VPN again")


@case("numbers")
def other_numbers(l):
    """Another server, twice within minutes: nobody can know the torrent program again by the numbers it gives itself"""
    l.ready()
    l.world.py("KNOWN.clear()")
    since = l.world.now()
    l.end()
    l.program()
    l.until("up", 300)
    l.flows(400)
    for _ in range(2):
        time.sleep(20 * SLOW)  # so that both numbers have been said
        first = l.state()["server"]
        l.ctl("vpn next")
        T.check(l.n.wait(lambda: l.state().get("state") == "up" and l.state().get("server") != first, 300, 2), l.state())
        l.flows(400)
    time.sleep(20 * SLOW)
    bad = []
    for what in ("tracker", "dht"):
        seen = {}
        for x in l.world.notes(what):
            if x.get("id") and x["t"] >= since:
                seen.setdefault(x["id"], set()).add(x["by"])
        T.note(f"numbers in the {'torrent' if what == 'tracker' else 'DHT'}, and the addresses they were seen from", {i[-8:]: sorted(v) for i, v in seen.items()})
        T.check(seen and len(set().union(*seen.values())) > 1, f"not seen from two servers: {seen}")
        bad += [f"{what}: {i} from {sorted(v)}" for i, v in seen.items() if len(v) > 1]
    if bad:
        raise Leak(f"known again behind another server: {bad}")
    l.silent("two other servers")


def seen_now(l, what, both=True):
    """The numbers that others see from now on, in the torrent and in the DHT. both=False: the first of them is enough"""
    l.world.py("KNOWN.clear()")
    since = l.world.now()

    def of(kind):
        return {x["id"] for x in l.world.notes(kind, since) if x.get("id")}
    T.check(l.n.wait(lambda: of("tracker") and of("dht") if both else of("tracker") or of("dht"), 250 if both else 900, 3), f"{what}: no numbers are seen: {of('tracker')} {of('dht')}")
    time.sleep(10 * SLOW)
    n = of("tracker") | of("dht")
    T.note(f"numbers, {what}", sorted(i[-8:] for i in n))
    return n


def give_number(l):
    """Transmission writes its number in the DHT down if it knows enough others, and here it never does. So it gets one, as after a day in the
    real world. Only a program that goes on behind the same key and server may keep it"""
    l.end()
    l.program()
    l.until("up", 300)
    l.end()
    n = os.urandom(20)
    l.n.sh(f"cat > {HOME_OF}/vpn/state/dht.dat; chown 902:902 {HOME_OF}/vpn/state/dht.dat", data=b"d2:id20:" + n + b"12:id_timestampi" + l.n.sh("date +%s").encode() + b"e5:nodes0:e")
    return n.hex()


@case("numbers")
def other_address(l):
    """The same server at another address, because its name leads there now, and a new key of ours at the same server"""
    l.ready()

    def runs():
        l.until("up", 300)
        if l.hole:  # there nobody starts it anew when the tunnel is up, and it would wait too long
            l.n.sh("sv -w 20 restart torrents")
        else:
            l.flows(400)
    l.cable.names = re.compile(wire.SYSTEM_NAMES.pattern + r"|vpn\.other\.example")
    l.set_up("r3", names=False, end="vpn.other.example:51820")
    runs()
    first = seen_now(l, "the first address")
    l.world.py("NAMES.update({'vpn.other.example': SECOND})")
    l.ctl("vpn next")
    T.check(l.n.wait(lambda: "198.51.100.14" in l.n.ssh("nft list set ip feather tunnel") and l.state().get("state") == "up", 300, 2), l.state())
    second = seen_now(l, "the second address")
    given = give_number(l)
    l.program()
    runs()
    old = seen_now(l, "with a number from before")
    T.check(given in old, "it does not use the number that it was given, so this proves nothing")
    l.set_up("r3", names=False, end="vpn.other.example:51820")
    runs()
    new = seen_now(l, "another key")
    l.world.py("NAMES.update({'vpn.other.example': RELAYS['r3'][0]})")
    if again := (first & second) | (old & new):
        raise Leak(f"known again behind another address or key: {again}")
    l.silent("another address and another key")
    l.usual()


@case("numbers")
def silent_then_another_address(l):
    """The server falls silent and is called again without an answer. Only then its name leads to another address"""
    l.ready()
    l.cable.names = re.compile(wire.SYSTEM_NAMES.pattern + r"|vpn\.other\.example")
    l.set_up("r3", names=False, end="vpn.other.example:51820")
    l.until("up", 300)
    if l.hole:
        l.n.sh("sv -w 20 restart torrents")
    first = seen_now(l, "before the silence")
    l.world.relay("r3", False)
    # The kernel begins at zero with each call, so from the second one on it does not say any more that this server has ever answered
    T.check(l.n.wait(lambda: l.n.ssh("cat /run/feather/vpn/server").endswith(" met"), 600, 3), "it is not called again")
    T.check(l.n.wait(lambda: l.state().get("state") != "up", 60, 1), l.state())
    time.sleep(70 * SLOW)
    l.world.py("NAMES.update({'vpn.other.example': SECOND})")
    # The old address stays silent for good
    l.world.sh("ip -n r3 addr del 198.51.100.13/32 dev wan; ip -n r3 link set wan up; ip -n r3 route replace default dev wan src 198.51.100.14")
    T.check(l.n.wait(lambda: "198.51.100.14" in l.n.ssh("nft list set ip feather tunnel") and l.state().get("state") == "up", 600, 1), l.state())
    second = seen_now(l, "at the other address", both=False)
    l.world.py("NAMES.update({'vpn.other.example': RELAYS['r3'][0]})")
    l.world.sh("ip -n r3 addr add 198.51.100.13/32 dev wan")
    l.world.relay("r3", True)
    if again := first & second:
        raise Leak(f"known again behind another address: {again}")
    l.silent("silence, and then another address")
    l.usual()


@case("numbers")
def start_before_another_server(l):
    """The server changes in the moment in which the torrent program has chosen its numbers, but is not there yet"""
    l.ready()
    given = give_number(l)
    ctl, first = "/usr/lib/feather/feather-ctl", l.state()["server"]
    paused(l, ctl, f'[ "$1 $2" != "torrents enter" ] || halt\nexec {ctl}.real "$@"')
    on(l)
    l.ctl("vpn next")
    T.check(l.n.wait(lambda: l.state().get("state") == "up" and l.state().get("server") != first, 300, 2), l.state())
    l.n.sh("touch /run/go-on")
    T.check(l.n.wait(l.running, 200, 1), f"does not start: {l.why()}")
    l.n.sh(f"mv {ctl}.real {ctl}")
    if not l.hole:
        l.flows(400)
    if given in seen_now(l, "behind the other server"):
        raise Leak("the number from before is known again behind another server")
    l.silent("another server during a start")


# Only the real service has what these are about
REAL = (way_while_it_loads, way_at_the_start, other_numbers, other_address, silent_then_another_address, start_before_another_server)


@case(None)
def past_the_door(l):
    """The counter-check. The same program, started past the door: the guard ends it, and the recording must have seen it"""
    l.ready()
    l.end()
    l.cable.new()
    l.n.sh("sv force-stop vpn; ps | grep '[f]eather-ctl vpn' && exit 1; true")  # without the guard
    l.program(door=False)
    time.sleep(60 * SLOW)
    kinds, bad = l.cable.new()
    T.note("past the door, what the recording has found", dict(bad))
    T.check(any("tracker.leaktest" in b for b in bad), f"THE TEST IS BLIND: it does not see a program that leaks: {dict(kinds)}")
    T.check("packets 0 " not in l.n.sh("nft list table ip witness"), "the second witness is blind")
    l.n.sh("sv start vpn")
    T.check(l.n.wait(lambda: "was found outside" in l.n.ssh("cat /run/feather/alerts/vpn"), 90, 2), "the guard did not notice")
    l.end()
    l.n.ssh("rm -f /run/feather/alerts/vpn")
    time.sleep(5)
    l.forgive()


@case("door")
def without_vpn(l):
    """The other way, chosen on purpose: the internet yes, the home and the NAS itself no"""
    at = l.world.py("NAS")["at"]
    l.end()
    l.ctl("vpn way open sure")
    T.check(l.n.wait(lambda: l.n.ssh("ls /run/feather/vpn/net") == "", 30), "the room is still there")
    l.n.sh(f"mkdir -p {BOX}/proc {BOX}/run")
    out = l.n.ssh(f"mount -t proc proc {BOX}/proc; mount --bind /run {BOX}/run; "
                  f"{l.enter()} /bin/escape {at} 192.168.77.1 192.168.77.20 198.51.100.60 2>&1; umount {BOX}/run {BOX}/proc", seconds=400)
    open(os.path.join(l.work, "escape-open.txt"), "w").write(out + "\n")
    T.check("end process 1" in out, out[-800:])
    T.note("what the kernel let it do without VPN", [re.sub(r"\s+", " ", x) for x in out.splitlines() if x.endswith("WORKED")])
    time.sleep(3)
    kinds, bad = l.cable.new()
    home = {k: v for k, v in bad.items() if wire.at_home(k)}
    if home:
        raise Leak(f"reached somebody at home: {home}")
    T.check(not l.world.notes("caught"), l.world.notes("caught")[:5])
    T.check(not re.search(r"TCP\S*\s+(192\.168|127|169\.254)\S+\s+WORKED", out.replace("192.168.77.1:53", "x")), "a connection to the home")
    since = l.world.now()
    l.end()
    l.add()
    l.program()
    l.flows(400)
    T.check(any(x["by"] == HOME for x in l.world.notes("tracker", since)), "the tracker should see the home now")
    # Without its rules it may not go on
    l.n.sh("nft delete table ip torrents")
    T.check(l.n.wait(lambda: "rules for torrents were gone" in l.n.ssh("cat /run/feather/alerts/vpn"), 150, 3), "nobody noticed that the rules are gone")
    l.n.ssh("rm -f /run/feather/alerts/vpn")
    l.cable.new()
    l.flows(400)
    T.check("skuid 902" in l.n.sh("nft -n list table ip torrents"), "started without the rules")
    # The file server has no user number. It must not be hit by rules that are for one
    T.rnd_file(os.path.join(l.n.work, "x"), 3 << 20, 5)
    r = l.n.smb("put x; get x y")
    T.check(l.n.code == 0 and T.sha(os.path.join(l.n.work, "y")) == T.sha(os.path.join(l.n.work, "x")), f"file sharing: {r}")
    kinds, bad = l.cable.new()
    home = {k: v for k, v in bad.items() if wire.at_home(k)}
    T.check(not home, f"the torrent program reached somebody at home: {home}")
    # Partners may call from the internet, nobody at home
    T.check(l.world.sh(f"ip netns exec pc timeout 5 python3 -c \"import socket; s = socket.create_connection(({at!r}, 51413), 4)\" 2>&1 | tail -n 1; true").strip() != "", "the PC at home reached the program")
    l.end()
    l.ctl("vpn way vpn")
    T.check("table ip torrents" not in l.n.sh("nft list ruleset"), "rules are left")
    T.check(l.n.wait(lambda: l.n.ssh("ls /run/feather/vpn/net"), 30), "no room again")
    l.forgive()


def work_on(l, take, done):
    """One NAS and its world: takes cases until there are none left"""
    try:
        l.first()
        while f := take():
            t, lines, l.hole = time.time(), [f"== {f.__name__}: {(f.__doc__ or '').splitlines()[0]}"], None
            try:
                f(l)
                lines.append(f"PASSED {f.__name__} ({time.time() - t:.0f} s)")
                done.setdefault(f.__name__, True)
            except Exception as e:
                done[f.__name__] = False
                lines.append(f"FAILED {f.__name__} ({time.time() - t:.0f} s): {l.ended()}{type(e).__name__}: {str(e)[:3000]}")
                if not isinstance(e, T.Failed):
                    lines.append(traceback.format_exc()[-1500:])
                try:
                    lines.append(l.keep(f.__name__))
                    lines.append(l.n.ssh("dmesg | grep -v 'Child conn\\|Pubkey\\|Exit (root)' | tail -25; ps | grep -v '\\[' | tail -25; cat /run/feather/vpn.json", seconds=60) + l.why())
                    # The next case shall not suffer from it
                    l.recover()
                except Exception as e2:
                    print("\n".join(lines) + f"\n(and it does not come back: {e2})", flush=True)
                    raise
            print("\n".join(lines), flush=True)
    finally:
        l.stop()


def broken(image, world, part, work, f, done):
    """The counter-check of one case: a fresh NAS with a hole in it. The case has to find the leak"""
    t, name, hole = time.time(), f.__name__, HOLES[f.__name__]
    folder = os.path.join(work, name)
    if hole == "ipv6":
        image = os.path.join(os.path.dirname(image), "ipv6.uimg")
    l = KIND(image, world, part, folder)
    try:
        l.first()
        if hole not in ("door", "tunnel", "ipv6", "route"):
            l.customer = l.set_up("r1", "r2")
            if hole not in ("fall", "names", "home", "private"):
                l.until("up", 500)
        if hole == "fall":
            l.ready()
        l.hole = hole
        if hole != "tunnel":
            l.break_it()
        try:
            f(l)
            r = "NOTHING FOUND: this case cannot fail. The hole: " + l.hole_now()
        except Leak as e:
            r = e
        except Exception as e:
            # Red already, for example because nothing arrives. The proof is in the recording all the same
            try:
                l.silent(f"after {type(e).__name__}: {str(e)[:150]}")
                r = f"red, but NO LEAK SEEN: {type(e).__name__}: {str(e)[:1500]}"
            except Leak as e2:
                r = e2
            except Exception as e2:
                r = f"red, but NO LEAK SEEN: {type(e).__name__}: {str(e)[:900]}, and then {type(e2).__name__}: {str(e2)[:300]}"
        ok = isinstance(r, Leak)
        done[name] = done.get(name, True) and ok
        if not ok:
            r = f"{l.ended()}{r}\n{l.keep(name)}"
        print(f"{'RED, as it should be' if ok else 'FAILED'}: {name}, without its protection ({hole}, {time.time() - t:.0f} s): {str(r)[:2500]}", flush=True)
    except Exception as e:
        done[name] = False
        print(f"FAILED: {name} ({hole}) did not get that far: {type(e).__name__}: {str(e)[:1500]}", flush=True)
    finally:
        l.stop()


KIND = Lab if os.environ.get("PROGRAM") == "stand-in" else Service


STOOD_STILL = []


def watch_this_computer():
    """A NAS whose computer stands still for longer than its watchdog waits is restarted by it, and that is no fault of the NAS"""
    while True:
        a, b = time.monotonic(), time.time()
        time.sleep(1)
        lost, jump = time.monotonic() - a - 1, time.time() - b - 1
        if max(lost, jump) > 3:
            STOOD_STILL.append(f"{time.strftime('%T')}: for {lost:.0f} s, by the clock {jump:.0f} s")


def main(image, world, part, work, *only):
    check = os.environ.get("BROKEN") == "1"
    left = int(os.environ.get("REPEAT", "1")) * [f for f in CASES if (KIND is Service or f not in REAL) and (not only or f.__name__ in only) and (not check or HOLES[f.__name__])]
    unknown = set(only) - {f.__name__ for f in CASES}
    if unknown:
        sys.exit(f"no such case: {', '.join(sorted(unknown))}")
    all_of_them, done, t0, lock = [f.__name__ for f in left], {}, time.time(), threading.Lock()
    image = os.path.abspath(image)

    def take():
        with lock:
            return left.pop(0) if left else None

    def lab(i):
        if check:
            while f := take():
                broken(image, world, part, work, f, done)
        elif left:
            work_on(KIND(image, world, part, os.path.join(work, f"lab{i}")), take, done)
    os.makedirs(work, exist_ok=True)
    threading.Thread(target=watch_this_computer, daemon=True).start()

    def ended(*_):
        # Ctrl-C or kill: the emulators end as well
        for l in LABS_NOW:
            l.stop()
        os._exit(1)
    signal.signal(signal.SIGTERM, ended), signal.signal(signal.SIGINT, ended)
    threads = [threading.Thread(target=lab, args=(i,)) for i in range(max(1, min(LABS, len(left))))]
    for t in threads:
        t.start()
        time.sleep(2)
    for t in threads:
        t.join()
    bad = [n for n in dict.fromkeys(all_of_them) if not done.get(n)]  # once red is red, also with REPEAT
    print(f"{'FAILED: ' + ', '.join(bad) if bad else f'ALL {len(all_of_them)} PASSED'} after {(time.time() - t0) / 60:.0f} min", flush=True)
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
