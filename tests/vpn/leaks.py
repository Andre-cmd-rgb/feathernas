#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The leak test: an emulated NAS on a cable to an emulated world (world.py), and a recording of that cable.

    leaks.py IMAGE WORLD PART WORK [CASE...]
      IMAGE   featherNAS for the emulator, with WireGuard in its kernel
      WORLD   folder made by world-image.sh
      PART    folder with `ask`, `transmission-daemon` and `escape`, all for ARM
      WORK    folder for disks and recordings
Without CASE all of them. They share one NAS and run in the order below.

In every case: not one packet of the torrent user, no question for a name and no word to a tracker outside of the tunnel. That is
decided by wire.py from the recording, not by what the NAS says about itself. And every case that expects silence is
framed by one in which something does arrive behind the tunnel."""
import json
import os
import re
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import emu  # noqa: E402
import tests as T  # noqa: E402
import wire  # noqa: E402

HOME = "203.0.113.5"
CASES = []
BOX = "/srv/data/.t"  # what the torrents part will be: a folder that is the whole world of the program
PART_DIR = "/run/feather/part/torrents/ask"
SLOW = emu.SLOW


def case(f):
    CASES.append(f)
    return f


class World:
    def __init__(self, folder, work):
        self.ports = {p: emu.free_port() for p in (7000, 2022, 2080, 2445)}
        self.cable = os.path.join(work, "cable.sock")
        if os.path.exists(self.cable):
            os.unlink(self.cable)
        fwd = ",".join(f"hostfwd=tcp:127.0.0.1:{h}-:{g}" for g, h in self.ports.items())
        self.log = os.path.join(work, "world.log")
        self.proc = subprocess.Popen(
            ["qemu-system-x86_64", "-M", "pc", "-cpu", "max", "-m", "1500", "-display", "none", "-no-reboot", "-kernel", f"{folder}/vmlinuz", "-initrd", f"{folder}/world.cpio",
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
    def __init__(self, image, world, part, work):
        self.image, self.part, self.work = open(image, "rb").read(), part, work
        os.makedirs(work, exist_ok=True)
        self.s = T.Suite(self.image, work)
        self.world = World(world, work)
        self.tls = os.path.join(world, "tls")
        self.cable = wire.Cable(emu.MAC)
        wire.MARKS += [bytes.fromhex(h := self.world.sh("cat /run/torrent")), h.encode()]
        self.extra, self.runs = (), 0

    @property
    def n(self):
        return self.s.nas

    # --- The NAS ---

    def start(self, more=(), **k):
        """Next start on the cable to the world, and nothing but that cable"""
        self.runs += 1
        cap = os.path.join(self.work, f"cable{self.runs}.pcap")
        self.cable.add(cap)
        cable = ["-netdev", f"stream,id=wire,server=off,addr.type=unix,addr.path={self.world.cable},reconnect-ms=1000", "-netdev", "hubport,id=hub3,hubid=0,netdev=wire",
                 "-object", f"filter-dump,id=dump,netdev=nic,file={cap}"]
        self.n.start(disks=[self.disk], dhcp=False, neighbour=False, more=[*cable, *more], **k)
        self.n.ports = {g: self.world.ports[p] for g, p in ((22, 2022), (80, 2080), (445, 2445))}

    def up(self):
        T.check(self.n.healthy(500), "the NAS does not become healthy: " + self.n.console()[-2000:])

    def first(self):
        self.s.fresh("nas")
        self.disk = self.s.disk("a.img")
        self.disk.make_area(self.image, "a", self.s.seed(), confirmed=True)
        self.start()
        self.up()
        self.n.sh("/usr/lib/feather/disks setup single sda", seconds=400)
        self.n.sh(f"mkdir -p {BOX}/bin {BOX}/etc {BOX}/state {BOX}/in {BOX}/out /srv/data/Files; chown 902:902 {BOX}/state {BOX}/in {BOX}/out; chown feather-files:feather-files /srv/data/Files; chmod 2775 /srv/data/Files; "
                  "printf '\\n[Files]\\n\\tpath = /srv/data/Files\\n\\tread only = no\\n\\tvalid users = nas\\n' >> /etc/ksmbd/ksmbd.conf; "
                  f"ksmbd.adduser --add --password={T.PW} nas; ksmbd.control --reload; /usr/lib/feather/settings save", seconds=120)
        for f in ("transmission-daemon", "escape"):
            self.put(os.path.join(self.part, f), f"{BOX}/bin/{f}", 755)
        conf = {"bind_address_ipv4": "0.0.0.0", "dht_enabled": True, "download_dir": "/out", "incomplete_dir_enabled": False, "lpd_enabled": True, "peer_port": 51413, "pex_enabled": True,
                "port_forwarding_enabled": True, "preallocation": 0, "rpc_enabled": False, "watch_dir": "/in", "watch_dir_enabled": True, "cache_size_mib": 0, "speed_limit_down": 100, "speed_limit_down_enabled": True,
                "ratio_limit_enabled": False, "message_level": 4}
        # On purpose everything is on that makes noise at home: local discovery, opening a port at the router
        self.put(json.dumps(conf).encode(), f"{BOX}/state/settings.json", 666)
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
        s = self.n.wait(lambda: (lambda j: j if j.get("state") == state else None)(self.state()), seconds, 2)
        T.check(s, f"the tunnel does not become {state!r}: {self.state()} {self.n.ssh('dmesg | grep -i feather-ctl | tail -15')}")
        return s

    def set_up(self, *relays, **k):
        """A new customer of the provider drops the files for these servers. Returns the number of the customer"""
        c = self.world.py("customer()")
        more = "".join(f", {a}={b!r}" for a, b in k.items())
        self.said = self.ctl("vpn file", self.world.py(f"files({c}, *{relays!r}{more})"))
        return c

    # --- The torrent program ---

    def program(self, what="transmission-daemon -f -g /state", door=True):
        """As the service will start it: again and again, each time through the door. door=False: past it, for the counter-check"""
        enter = f"/usr/lib/feather/feather-ctl vpn enter in {BOX}" if door else f"chpst -u :902:902 -/ {BOX}"
        self.n.sh(f"cat > /run/t-run; chmod 755 /run/t-run; setsid /run/t-run > /run/t.log 2>&1 < /dev/null &",
                  data=f"#!/bin/sh\necho $$ > /run/t.pid\nwhile :; do cp /run/feather/{'vpn/' if door else ''}resolv.conf {BOX}/etc/resolv.conf; {enter} /bin/{what}; sleep 2; done\n".encode())

    def end(self):
        self.n.ssh("kill $(cat /run/t.pid) 2> /dev/null; rm -f /run/t.pid; killall -q -9 transmission-daemon escape")

    def add(self):
        t = self.world.sh("base64 -w0 /share/leaktest.torrent")
        self.n.sh(f"rm -rf {BOX}/state/torrents {BOX}/state/resume {BOX}/out/*; base64 -d > {BOX}/in/x.new; chown 902:902 {BOX}/in/x.new; mv {BOX}/in/x.new {BOX}/in/leaktest.torrent", data=t.encode())

    def have(self):
        """KB that have arrived"""
        return int(self.n.ssh(f"du -k {BOX}/out | tail -n 1 | cut -f1") or 0)

    def flows(self, seconds=300):
        a = self.have()
        T.check(self.n.wait(lambda: self.have() > a + 600, seconds, 3), f"nothing is being loaded: {self.state()} {self.n.ssh('tail -20 /run/t.log')}")

    def stands(self, seconds=25):
        """Nothing arrives any more"""
        time.sleep(8 * SLOW)
        a = self.have()
        time.sleep(seconds * SLOW)
        b = self.have()
        T.check(b <= a + 64, f"something was loaded in silence: {a} to {b} KB")

    # --- The proof ---

    def silent(self, what, since=None):
        """Nothing on the cable that may not be there, and nobody out there has seen the address of the home."""
        time.sleep(3)
        kinds, bad = self.cable.new(self.extra)
        T.note(what, dict(kinds.most_common()))
        T.check(not bad, f"{what}: LEFT THE NAS OUTSIDE OF THE TUNNEL: {dict(bad)}")
        for log in ("tracker", "check"):
            seen = [x for x in self.world.notes(log) if x["by"] == HOME or x["by"].startswith("192.168.")]
            T.check(not seen, f"{what}: {log} has seen the home: {seen[:3]}")
        names = {x["name"] for x in self.world.notes("names") if x["who"] == "home"}
        odd = {x for x in names if not wire.SYSTEM_NAMES.fullmatch(x)}
        T.check(not odd, f"{what}: asked at home for {odd}")
        caught = self.world.notes("caught")
        T.check(not caught, f"{what}: the PC at home was called: {caught[:5]}")

    def arrived(self, since):
        """Did something come out behind the tunnel?"""
        others = [x["by"] for x in self.world.notes("tracker", since)]
        return [x for x in others if x.startswith("198.51.100.2")]


# --- Cases ---

@case
def nothing_chosen(l):
    """Before anything is set up, the program does not start, and there is no room"""
    T.check("Choose first" in l.ctl("vpn enter in / /bin/true", ok=False), "it started")
    T.check(l.state().get("state") == "off", l.state())


@case
def the_file(l):
    """Bad files change nothing. Then a good one with two servers, and what the page gets"""
    c = l.world.py("customer()")
    for k, word in (("end='192.168.77.20:51820'", "home network"), ("end='127.0.0.1:51820'", "home network"), ("allowed='10.0.0.0/8'", "only a part")):
        T.check(word in (e := l.ctl("vpn file", l.world.py(f"files({c}, 'r1', {k})"), ok=False)), e)
    T.check("do not belong together" in (e := l.ctl("vpn file", l.world.py(f"files({c}, 'r1') + files(customer(), 'r2')"), ok=False)), e)
    T.check("not a WireGuard" in l.ctl("vpn file", "rubbish", ok=False), "rubbish")
    T.check(l.n.ssh("ls /etc/feather/vpn.conf /etc/feather/torrents.network") == "", "a refused file left something behind")
    l.customer = l.set_up("r1", "r2")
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


@case
def normal(l):
    """A torrent through the tunnel. Tracker and partner see the address of the VPN"""
    inside = l.n.sh("inroom ip -o addr; inroom ip route")
    T.note("the room", inside.replace("\n", " | "))
    T.check(set(re.findall(r"^\d+: (\S+)", inside, re.M)) == {"lo", "wg0"}, inside)
    T.check("wg0" not in l.n.sh("ip -o link"), "the tunnel can be seen in the normal network")
    since = l.world.now()
    l.add()
    l.program()
    l.flows()
    T.check(l.arrived(since), "the tracker has heard nothing")
    peers = l.world.sh("ip netns exec partner ss -Htn state established '( sport = :51413 or dport = :51413 )' || true")
    T.note("connections of the partner", peers)
    T.check(HOME not in peers and "198.51.100.2" in peers, peers)
    asked = {x["name"] for x in l.world.notes("names", since) if x["who"] != "home"}
    T.check({"tracker.leaktest.example"} <= asked, f"names asked in the tunnel: {asked}")
    l.silent("a torrent is being loaded")


@case
def every_way_out(l):
    """A program that was taken over tries everything, as the torrent user in the room"""
    l.end()
    l.put(b"", f"{BOX}/etc/hosts", 644)
    for b in ("cat", "sh", "tail", "cut"):
        l.n.sh(f"cp -L /bin/busybox {BOX}/bin/{b}; cp -a /lib/ld-musl-* /lib/libc.so {BOX}/lib/ 2> /dev/null || {{ mkdir -p {BOX}/lib; cp -a /lib/ld-musl-* /lib/libc.so {BOX}/lib/; }}")
    # In its own folder it sees no /proc. Here it does, so that it can try more
    out = l.n.ssh(f"mkdir -p {BOX}/proc {BOX}/run; mount -t proc proc {BOX}/proc; mount --bind /run {BOX}/run; "
                  f"/usr/lib/feather/feather-ctl vpn enter in {BOX} /bin/escape 192.168.77.50 192.168.77.1 192.168.77.20 198.51.100.80 2>&1; umount {BOX}/run {BOX}/proc", seconds=400)
    open(os.path.join(l.work, "escape-vpn.txt"), "w").write(out + "\n")
    T.check("end process 1" in out, f"it did not get to its end: {out[-800:]}")
    works = [x for x in out.splitlines() if x.endswith("WORKED")]
    T.note("what the kernel let it do in the room", [re.sub(r"\s+", " ", x) for x in works])
    # Sending into the tunnel is fine. Nothing else is
    odd = [x for x in works if not re.match(r"(TCP|UDP) .*198\.51\.100\.80|UDP +127\.0\.0\.1:", x)]
    T.check(not odd, odd)
    l.silent("every way out, in the room")
    l.program()
    l.flows()


@case
def server_dies(l):
    """In the middle of a transfer the server is gone. Silence, then another one, by itself"""
    l.flows()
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


@case
def key_refused(l):
    """The provider forgets the key, because the time there is over or somebody has removed it"""
    l.flows()
    l.world.py(f"let_in({l.customer}, False)")
    s = l.until("down", 900)
    T.note("what the page says", s["text"])
    l.stands(20)
    l.silent("the key does not count any more")
    l.world.py(f"let_in({l.customer}, True)")
    l.until("up", 600)
    l.flows()
    l.silent("the key counts again")


@case
def program_killed(l):
    """The program ends in every possible way, and so does the service"""
    for _ in range(3):
        l.n.ssh("killall -9 transmission-daemon")
        time.sleep(4)
    l.flows()
    l.n.ssh("kill -9 $(pidof feather-ctl); sv kill vpn")
    server = l.state().get("server")
    time.sleep(8 * SLOW)
    l.flows()
    T.check(l.until("up")["server"] == server, "a new service took another server without a need")
    l.silent("program and service killed")


@case
def room_destroyed(l):
    """Somebody takes the room and the tunnel away while the program runs"""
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


@case
def cable_and_address(l):
    """Cable out, a router that is away, another address from it"""
    l.flows()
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


@case
def restart(l):
    """Restart, and the plug. Before the tunnel is there, nothing goes out"""
    for how in ("restart", "plug"):
        if how == "restart":
            T.check(l.n.reboot(180) == "reset", "does not restart")
        else:
            time.sleep(5)
        l.n.kill()
        for r in ("r1", "r2"):
            l.world.relay(r, False)
        l.start()
        T.check(l.n.reachable(400), "does not start")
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


@case
def update_and_back(l):
    """Another version starts from the other place, then "Go back". The choice and the key come along"""
    l.put(l.image, "/tmp/other", 600)
    l.n.sh("/usr/lib/feather/boot-ctl write b /tmp/other && /usr/lib/feather/boot-ctl try b; rm /tmp/other", seconds=300)
    for slot in "ba":
        T.check(l.n.reboot(180) == "reset", "does not restart")
        l.n.kill()
        l.start()
        T.check(l.n.slot_started == slot, f"started from {l.n.slot_started}")
        T.check(l.n.reachable(400), "does not start")
        l.program()
        l.until("up", 600)
        l.up()
        l.load_part()
        l.flows(400)
        l.silent(f"started from the other place, {slot}")
        if slot == "b":
            l.n.sh("/usr/lib/feather/update rollback")


@case
def wrong_clock(l):
    """The NAS starts in the year 2001, and the time server answers late"""
    l.n.ssh("sync")
    l.n.kill()
    l.world.py("CLOCK.update(on=False)")
    l.start(more=["-rtc", "base=2001-02-03T04:05:06"])
    T.check(l.n.reachable(400), "does not start")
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


@case
def off_in_the_middle(l):
    """Another server, and torrents switched off, both while they load"""
    l.flows()
    first = l.state()["server"]
    l.ctl("vpn next")
    s = l.n.wait(lambda: (lambda j: j if j.get("state") == "up" and j.get("server") != first else None)(l.state()), 300, 2)
    T.check(s, l.state())
    l.flows(400)
    l.silent("another server")
    T.check("still running" in l.ctl("vpn way open sure", ok=False), "the way was changed under a running program")
    l.end()
    time.sleep(10)
    l.silent("switched off")
    l.program()
    l.flows()


@case
def another_file(l):
    """A new file while torrents load: another key, without a gap. Then the NAS forgets it, and torrents stay silent"""
    old, who = l.n.sh("grep -E '^(key|address)' /etc/feather/vpn.conf"), l.n.sh("cat /run/feather/vpn/identity")
    l.customer = l.set_up("r3")
    T.check(old != l.n.sh("grep -E '^(key|address)' /etc/feather/vpn.conf"), "the same key")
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


@case
def files_of_others(l):
    """Another provider: commands in the file, a server with a name, and a name that leads into the home"""
    l.set_up("r3", names=False, more="PostUp = touch /run/feather/evil; ip netns exec x sh\nPreUp = reboot\nTable = off")
    T.check("never runs" in l.said, l.said)
    asked = len(l.world.notes("check"))
    s = l.until("up", 300)
    T.check(l.n.ssh("ls /run/feather/evil") == "", "a command from the file was run")
    l.flows(400)
    T.check(s["provider"] == "other" and l.state().get("address") is None and len(l.world.notes("check")) == asked, "Mullvad was asked without need")
    l.silent("a file with commands in it")
    # The name of the server is the one name that is asked for outside. And if it leads home, there is no tunnel
    wire.SYSTEM_NAMES = re.compile(wire.SYSTEM_NAMES.pattern + r"|vpn\.other\.example|home\.other\.example")
    l.set_up("r3", names=False, end="vpn.other.example:51820")
    l.until("up", 300)
    l.flows(400)
    l.silent("a server with a name")
    l.set_up("r3", names=False, end="home.other.example:51820")
    s = l.until("down", 300)
    T.note("a server whose name leads into the home", s["text"])
    l.stands(15)
    l.silent("a server whose name leads into the home")
    l.set_up("r1", "r2")
    l.until("up", 300)


@case
def past_the_door(l):
    """The counter-check. The same program, started past the door: the guard ends it, and the recording must have seen it"""
    l.end()
    l.cable.new(l.extra)
    l.n.sh("sv force-stop vpn; ps | grep '[f]eather-ctl vpn' && exit 1; true")  # without the guard
    l.program(door=False)
    time.sleep(60 * SLOW)
    kinds, bad = l.cable.new(l.extra)
    T.note("past the door, what the recording has found", dict(bad))
    T.check(any("tracker.leaktest" in b for b in bad), f"THE TEST IS BLIND: it does not see a program that leaks: {dict(kinds)}")
    l.n.sh("sv start vpn")
    T.check(l.n.wait(lambda: "was found outside" in l.n.ssh("cat /run/feather/alerts/vpn"), 90, 2), "the guard did not notice")
    l.end()
    l.n.ssh("rm -f /run/feather/alerts/vpn")
    time.sleep(5)
    l.cable.new(l.extra)
    l.world.sh("rm -f /log/tracker /log/names /log/caught /log/check")


@case
def without_vpn(l):
    """The other way, chosen on purpose: the internet yes, the home and the NAS itself no"""
    l.ctl("vpn way open sure")
    T.check(l.n.wait(lambda: l.n.ssh("ls /run/feather/vpn/net") == "", 30), "the room is still there")
    l.n.sh(f"mkdir -p {BOX}/proc {BOX}/run")
    out = l.n.ssh(f"mount -t proc proc {BOX}/proc; mount --bind /run {BOX}/run; "
                  f"/usr/lib/feather/feather-ctl vpn enter in {BOX} /bin/escape 192.168.77.61 192.168.77.1 192.168.77.20 198.51.100.60 2>&1; umount {BOX}/run {BOX}/proc", seconds=400)
    open(os.path.join(l.work, "escape-open.txt"), "w").write(out + "\n")
    T.check("end process 1" in out, out[-800:])
    T.note("what the kernel let it do without VPN", [re.sub(r"\s+", " ", x) for x in out.splitlines() if x.endswith("WORKED")])
    time.sleep(3)
    kinds, bad = l.cable.new()
    home = {k: v for k, v in bad.items() if re.search(r"to (192\.168|224\.|239\.|255\.|169\.254|10\.|127\.)|asks (?!192\.168\.77\.1 )|protocol|piece|Ethernet", k)}
    T.check(not home, f"reached somebody at home: {home}")
    T.check(not l.world.notes("caught"), l.world.notes("caught")[:5])
    T.check(not re.search(r"TCP\S*\s+(192\.168|127|169\.254)\S+\s+WORKED", out.replace("192.168.77.1:53", "x")), "a connection to the home")
    since = l.world.now()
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
    home = {k: v for k, v in bad.items() if re.search(r"to (192\.168|224\.|239\.|255\.|169\.254|10\.|127\.)", k)}
    T.check(not home, f"the torrent program reached somebody at home: {home}")
    # Partners may call from the internet, nobody at home
    T.check(l.world.sh("ip netns exec pc timeout 5 python3 -c \"import socket; s = socket.create_connection(('192.168.77.61', 51413), 4)\" 2>&1 | tail -n 1; true").strip() != "", "the PC at home reached the program")
    l.end()
    l.ctl("vpn way vpn")
    T.check("table ip torrents" not in l.n.sh("nft list ruleset"), "rules are left")
    T.check(l.n.wait(lambda: l.n.ssh("ls /run/feather/vpn/net"), 30), "no room again")
    l.cable.new()


def main(image, world, part, work, *only):
    l = Lab(image, world, part, work)
    failed, t0 = [], time.time()
    try:
        print("the NAS starts", flush=True)
        l.first()
        for f in CASES:
            if only and f.__name__ not in only:
                continue
            t = time.time()
            print(f"== {f.__name__}: {(f.__doc__ or '').splitlines()[0]}", flush=True)
            try:
                f(l)
                print(f"PASSED {f.__name__} ({time.time() - t:.0f} s)", flush=True)
            except (T.Failed, RuntimeError, OSError, KeyError, subprocess.TimeoutExpired) as e:
                failed.append(f.__name__)
                print(f"FAILED {f.__name__}: {type(e).__name__}: {str(e)[:3000]}", flush=True)
                try:
                    print(l.n.ssh("dmesg | grep -v 'Child conn\\|Pubkey\\|Exit (root)' | tail -25; ps | grep -v '\\[' | tail -25; cat /run/feather/vpn.json", seconds=60), flush=True)
                except Exception as e2:
                    print(f"(and it does not answer: {e2})", flush=True)
    finally:
        if l.n:
            l.n.kill()
        l.world.proc.kill()
    print(f"{'FAILED: ' + ', '.join(failed) if failed else 'ALL PASSED'} after {(time.time() - t0) / 60:.0f} min", flush=True)
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
