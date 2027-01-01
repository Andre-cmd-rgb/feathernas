#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests the service `tailscale` of feather-ctl with a made-up program in its place: real device, real firewall, real packets, real sandbox.
Usage: test_tailscale.py FEATHER_CTL [TEST]...        slow: the test `hangs` takes two minutes and runs only if it is named
Needs root on Linux, gcc, nft and ip. Everything happens in namespaces of its own, so nothing of this computer changes.

    TAILSCALE_IMAGE=FILE TAILSCALE_WORLD=FILE: also the test `real`, with the part itself, built for this PC, and a tailnet on this PC. See
                                               parts/tailscale/README.md

The program is a puppet: it gives its two descriptors to this test, which then plays the program, and tries what it is told to."""
import base64
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY = os.path.join(HERE, "..", "rootfs", "overlay")
PUPPET = r"""
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
static int reach(int type, int from, const char *ip, int port)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(port) }, me = { .sin_family = AF_INET, .sin_port = htons(from) };
	struct pollfd p = { .fd = socket(AF_INET, type | SOCK_NONBLOCK, 0), .events = POLLOUT };
	int e = 0;
	socklen_t n = sizeof e;
	inet_pton(AF_INET, ip, &a.sin_addr);
	if (from && bind(p.fd, (void *)&me, sizeof me)) return errno;
	if (type == SOCK_DGRAM) {
		e = sendto(p.fd, "hello", 5, 0, (void *)&a, sizeof a) == 5 ? 0 : errno;
	} else if (connect(p.fd, (void *)&a, sizeof a) && errno != EINPROGRESS) {
		e = errno;
	} else if (poll(&p, 1, 1500) != 1) {
		e = ETIMEDOUT;
	} else getsockopt(p.fd, SOL_SOCKET, SO_ERROR, &e, &n);
	close(p.fd);
	return e;
}
int main(int argc, char **argv)
{
	struct sockaddr_un a = { .sun_family = AF_UNIX, .sun_path = "/driver" };
	int s = socket(AF_UNIX, SOCK_STREAM, 0), x, y, z, high = 0;
	char line[300], ip[40];
	if (connect(s, (void *)&a, sizeof a)) { fprintf(stderr, "no driver\n"); return 7; }
	for (int i = 5; i < 200; i++) if (i != s && fcntl(i, F_GETFD) >= 0) high++;
	struct { struct cmsghdr h; int fd[2]; } c = { { CMSG_LEN(8), SOL_SOCKET, SCM_RIGHTS }, { 3, 4 } };
	struct iovec v = { line, snprintf(line, sizeof line, "%s %d %d\n", argv[0], argc, high) };
	struct msghdr m = { .msg_iov = &v, .msg_iovlen = 1, .msg_control = &c, .msg_controllen = CMSG_SPACE(8) };
	if (sendmsg(s, &m, 0) < 0) return 8;
	close(4);
	FILE *in = fdopen(s, "r");
	while (fgets(line, sizeof line, in)) {
		int r = -1;
		if (sscanf(line, "t %39s %d", ip, &x) == 2) r = reach(SOCK_STREAM, 0, ip, x);
		if (sscanf(line, "u %d %39s %d", &y, ip, &x) == 3) r = reach(SOCK_DGRAM, y, ip, x);
		if (sscanf(line, "s %d %d %d", &x, &y, &z) == 3) r = (r = socket(x, y, z)) < 0 ? errno : (close(r), 0);
		if (sscanf(line, "m %d", &x) == 1) { char *b = malloc(x << 20); if (b) memset(b, 1, x << 20); r = b ? 0 : errno; free(b); }
		if (sscanf(line, "M %d", &x) == 1) { // the same, but memory that two could share
			char *b = mmap(0, x << 20, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
			r = b == MAP_FAILED ? errno : (memset(b, 1, x << 20), munmap(b, x << 20));
		}
		if (line[0] == 'F') r = (r = memfd_create("x", 0)) < 0 ? errno : (close(r), 0);
		if (line[0] == 'r') r = setuid(0) ? errno : 0;
		if (line[0] == 'p') r = ptrace(PTRACE_TRACEME, 0, 0, 0) ? errno : 0;
		if (line[0] == 'w') r = (r = open(line[1] == 'e' ? "/etc/new" : "/new", O_CREAT | O_WRONLY, 0600)) < 0 ? errno : 0;
		if (line[0] == 'l') { fputs(line + 2, stderr); r = 0; }
		if (line[0] == 'x') return 3;
		dprintf(s, "%d\n", r);
	}
	pause();
}
"""
HOME, NAS, OUTSIDE = "192.168.77.1", "192.168.77.2", "203.0.113.9"
US, PHONE = "100.101.102.103", "100.70.1.2"
PORT = 41641
OPEN = {22, 80, 445}
TRIED = (22, 80, 445, 139, 3702, 8080, 51413)
EPERM, EACCES, EAFNOSUPPORT, ETIMEDOUT = 1, 13, 97, 110


def sh(c, **k):
    return subprocess.run(c, shell=True, check=True, text=True, capture_output=True, **k).stdout


def check(ok, text):
    if not ok:
        raise AssertionError(text)


def until(f, text, limit=10):
    end = time.time() + limit
    while True:
        v = f()
        if v:
            return v
        check(time.time() < end, f"{text() if callable(text) else text}\n--- log\n{S.log()[-3000:]}")
        time.sleep(0.03)


def csum(b):
    b += b"\0" * (len(b) % 2)
    n = sum(struct.unpack(f"!{len(b) // 2}H", b))
    while n >> 16:
        n = (n & 0xffff) + (n >> 16)
    return ~n & 0xffff


def packet(src, dst, proto, body):
    s, d = socket.inet_aton(src), socket.inet_aton(dst)
    at = {6: 16, 17: 6, 1: 2}[proto]
    pseudo = b"" if proto == 1 else s + d + struct.pack("!BBH", 0, proto, len(body))
    body = body[:at] + struct.pack("!H", csum(pseudo + body)) + body[at + 2:]
    head = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(body), 7, 0, 64, proto, 0, s, d)
    return head[:10] + struct.pack("!H", csum(head)) + head[12:] + body


def tcp(sport, dport, flags, seq=1000):
    return struct.pack("!HHIIBBHHH", sport, dport, seq, 0, 0x50, flags, 64240, 0, 0)


class Program:
    """What the service believes to be Tailscale's program"""
    all = []

    def __init__(self, s):
        self.tun = None
        self.all.append(self)
        self.ctl, _ = s.door.accept()
        self.ctl.settimeout(15)
        hello, fds, _, _ = socket.recv_fds(self.ctl, 300, 2)
        self.hello = hello.decode().split()
        self.tun = fds[0]
        self.line = socket.socket(fileno=fds[1])
        self.line.settimeout(15)
        self.input = self.line.makefile("r")
        self.pid = struct.unpack("3i", self.ctl.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
        self.start = self.hear()["start"]

    def hear(self):
        t = self.input.readline()
        return json.loads(t) if t else None

    def say(self, **j):
        self.raw(json.dumps(j).encode() + b"\n")

    def raw(self, b):
        self.line.sendall(b)

    def status(self, state, **k):
        self.say(status={"state": state, "url": "", "address": "", "name": "", "account": "", "expires": 0, "online": True, "problem": "", **k})

    def connected(self, address=US, **k):
        self.status("connected", address=address, name="nas.tail1234.ts.net", account="anna@example.org", expires=1900000000, **k)
        until(lambda: S.page().get("state") == "connected", lambda: f"not connected: {S.page()}")

    def tell(self, line):
        self.ctl.sendall(line.encode() + b"\n")
        return int(self.ctl.recv(100))

    def let_go(self):
        """This test holds the device and the line as well, and has to close them, or they outlive the program"""
        if self.tun is not None:
            os.close(self.tun)
            self.input.close()
            self.line.close()
            self.tun = None

    def alive(self):
        try:
            return open(f"/proc/{self.pid}/status").read().split("State:\t")[1][0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False

    def send(self, p):
        os.write(self.tun, b"\0" * 10 + p)

    def packets(self, limit=0.25):
        """All that the NAS has sent into the tailnet: (destination, protocol, source port or ICMP type, flags)"""
        end, got = time.time() + limit, []
        while time.time() < end:
            try:
                p = os.read(self.tun, 70000)[10:]
            except BlockingIOError:
                time.sleep(0.01)
                continue
            body = p[(p[0] & 15) * 4:]
            port = body[0] if p[9] == 1 else struct.unpack("!H", body[:2])[0]
            got.append((socket.inet_ntoa(p[16:20]), p[9], port, body[13] if p[9] == 6 else 0))
        return got

    def knock(self, port, src=PHONE, dst=US, flags=2):
        """One packet to this port. Does anything come back?"""
        self.packets(0.02)
        self.send(packet(src, dst, 6, tcp(40000 + port % 1000, port, flags)))
        got = [p for p in self.packets() if p[1:3] == (6, port)]
        # "Never mind", or the NAS would repeat its answer for a minute
        self.send(packet(src, dst, 6, tcp(40000 + port % 1000, port, 4, 1001)))
        return got


class System:
    def __init__(self, ctl):
        self.root = tempfile.mkdtemp(prefix="feather-tailscale-")
        os.chmod(self.root, 0o755)
        r = self.root
        for d in ("etc/feather", "run/feather", "usr/lib/feather/parts", "usr/sbin", "usr/bin", "proc", "etc/ksmbd", "tmp"):
            os.makedirs(f"{r}/{d}")
        shutil.copy(ctl, f"{r}/usr/lib/feather/feather-ctl")
        sh(f"gcc -static -O1 -w -x c -o {r}/puppet -", input=PUPPET)
        sh(f"mount --bind /proc {r}/proc")
        users = "".join(f"{n}:x:{i}:{{}}\n" for n, i in (("root", 0), ("feather", 900), ("feather-tailscale", 905)))
        self.put("etc/passwd", "".join(f"{n}:x:{i}:{i}::/:/bin/false\n" for n, i in (("root", 0), ("feather", 900), ("feather-tailscale", 905))))
        self.put("etc/group", users.replace("{}", ""))
        self.put("etc/hostname", "nas\n")
        self.put("etc/feather-release", "VERSION=2027.01.01.1\nBUILT=1700000000\n")
        self.put("usr/lib/feather/parts/tailscale", "tailscale-1\n")
        self.put("run/feather/settings.mark", "0123456789abcdef" * 2 + "\n")
        self.put("run/feather/resolv.conf", f"nameserver {HOME}\n")
        self.tool("usr/sbin/nft", f"exec {shutil.which('nft')} \"$@\"")
        self.tool("usr/lib/feather/settings", "echo \"$1\" >> $R/saves; [ ! -e $R/no-settings ]")
        self.tool("usr/bin/sv", "echo \"$*\" >> $R/sv; p=$(cat $R/pid) && kill -9 $p 2> /dev/null; while [ \"$p\" = \"$(cat $R/pid)\" ]; do sleep 0.02; done; :")
        world = "$R/run/feather/part/tailscale/world"
        self.tool("usr/lib/feather/part", f"""echo "$1" >> $R/parts
case $1:$(cat $R/part 2> /dev/null) in
open:) mkdir -p {world}/bin {world}/etc {world}/proc/self && cp $R/puppet {world}/bin/tailscale && ln -sfn /bin/tailscale {world}/proc/self/exe; ln -f $R/driver {world}/driver ;;
open:*) echo "The part for this is missing or damaged." >&2; exit 1 ;;
get:later) rm $R/part ;;
get:slow) sleep 30 ;;
get:older) echo "The part that is offered is older than this system. It was not used." >&2; exit 3 ;;
get:*) echo "It could not be loaded. Is the NAS connected to the internet?" >&2; exit 1 ;;
close:*) rm -rf $R/run/feather/part/tailscale ;;
esac""")
        self.door = socket.socket(socket.AF_UNIX)
        self.door.bind(f"{r}/driver")
        os.chmod(f"{r}/driver", 0o666)
        self.door.listen()
        self.door.settimeout(20)
        self.ends = False
        self.out = open(f"{r}/log", "ab")
        threading.Thread(target=self.runsv, daemon=True).start()

    def put(self, p, text):
        with open(f"{self.root}/{p}.new", "w") as f:
            f.write(text)
        os.rename(f"{self.root}/{p}.new", f"{self.root}/{p}")

    def tool(self, p, text):
        self.put(p, f"#!/bin/sh\nR='{self.root}'\n{text}\n")
        os.chmod(f"{self.root}/{p}", 0o755)

    def read(self, p):
        try:
            return open(f"{self.root}/{p}").read()
        except FileNotFoundError:
            return ""

    def lines(self, p):
        return self.read(p).splitlines()

    def log(self):
        return self.read("log")

    def page(self):
        return json.loads(self.read("run/feather/tailscale.json") or "{}")

    def runsv(self):
        while not self.ends:
            p = subprocess.Popen([f"{self.root}/usr/lib/feather/feather-ctl", "--root", self.root, "tailscale", "run"], stdin=subprocess.DEVNULL, stdout=self.out, stderr=self.out)
            self.put("pid", str(p.pid))
            p.wait()
            time.sleep(0.1)

    def ctl(self, *a, ok=True, wait=True):
        p = subprocess.Popen([f"{self.root}/usr/lib/feather/feather-ctl", "--root", self.root, "tailscale", *a], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if not wait:
            return p
        out, err = p.communicate(timeout=60)
        check((p.returncode == 0) == ok, f"{a}: {p.returncode} {out} {err}")
        return (out + err).strip()

    def on(self):
        self.ctl("on")
        return Program(self)

    def nothing_left(self):
        check(self.page() == {"on": False}, self.page())
        check("tailscale" not in sh("ip link"), sh("ip link"))
        check("ip tailscale" not in sh("nft list tables"), sh("nft list tables"))
        check(not sh("ps -o pid= -u 905 || true").strip(), "somebody is left")

    def reset(self):
        for f in ("part", "no-settings", "saves", "sv", "parts"):
            if os.path.exists(f"{self.root}/{f}"):
                os.remove(f"{self.root}/{f}")
        self.put("etc/hostname", "nas\n")
        self.put("run/feather/settings.mark", "0123456789abcdef" * 2 + "\n")
        self.put("run/feather/resolv.conf", f"nameserver {HOME}\n")
        sh("mountpoint -q /srv/data || { mkdir -p /srv/data && mount -t tmpfs data /srv/data; }")
        self.ctl("out")
        self.ctl("server", "-")
        self.nothing_left()
        check(not self.read("etc/feather/tailscale.state"), "an identity is left")


def from_home(port, kind="t", sport=0, src=HOME, dst=NAS):
    """From another computer at home"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM if kind == "t" else socket.SOCK_DGRAM)
    try:
        s.settimeout(0.5)
        s.bind((src, sport))
        s.connect((dst, port))
        if kind == "u":
            s.send(b"hello")
            return s.recv(10) == b"hello"
        return True
    except (TimeoutError, OSError):
        return False
    finally:
        s.close()


def there(f):
    """Does it in the network at home, by a thread that stays in it"""
    got = []

    def work():
        os.setns(HOME_NET, os.CLONE_NEWNET)
        got.append(f())
    t = threading.Thread(target=work)
    t.start()
    t.join()
    return got[0]


def home_sees(ports=TRIED):
    """Which ports answer, asked from home"""
    def ask():
        got = {}
        for p in ports:
            got["t", p] = from_home(p)
        got["u", PORT] = from_home(PORT, "u")
        got["far", 445] = from_home(445, src=OUTSIDE)
        # Somebody at home who says that he is from the tailnet
        got["lie", 445], got["lie", 80] = from_home(445, src=PHONE), from_home(80, src=PHONE)
        return got
    return there(ask)


def only_ipv4():
    """As in the kernel of the NAS. With IPv6, a new interface gets an address and talks by itself"""
    for f in ("all", "default"):
        if os.path.exists(f"/proc/sys/net/ipv6/conf/{f}"):
            sh(f"echo 1 > /proc/sys/net/ipv6/conf/{f}/disable_ipv6")


def network():
    """Two computers: this one is the NAS. The other is everybody at home, and the internet behind it"""
    global HOME_NET
    only_ipv4()
    sh("ip link set lo up; ip link add eth0 type veth peer name home")
    ready, go = os.pipe(), os.pipe()
    if not os.fork():
        os.unshare(os.CLONE_NEWNET)
        only_ipv4()
        os.write(ready[1], b"x")
        os.read(go[0], 1)
        sh(f"ip link set lo up; ip addr add {HOME}/24 dev home; ip addr add {OUTSIDE}/32 dev lo; ip addr add {PHONE}/32 dev lo; ip link set home up")
        servers((53, 80, 8080), (53, 137, 5000))
        os.write(ready[1], b"x")
        signal.pause()
    child = int(sh(f"ps -o pid= --ppid {os.getpid()} | head -n 1"))
    os.read(ready[0], 1)
    sh(f"ip link set home netns {child}; ip addr add {NAS}/24 dev eth0; ip link set eth0 up; ip route add default via {HOME}")
    os.write(go[1], b"x")
    os.read(ready[0], 1)
    HOME_NET = os.open(f"/proc/{child}/ns/net", os.O_RDONLY)
    sh(f"nft -f {OVERLAY}/etc/nftables.conf")
    servers(TRIED, (5000,))


def servers(tcp_ports, udp_ports):
    all = []
    for p in tcp_ports:
        s = socket.create_server(("0.0.0.0", p), reuse_port=False)

        def take(s=s):
            while True:
                s.accept()[0].close()
        threading.Thread(target=take, daemon=True).start()
    for p in udp_ports:
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        u.bind(("0.0.0.0", p))
        all.append(u)

        def echo(u=u):
            u.settimeout(0.2)  # a socket is only gone when nobody waits at it any more
            while u.fileno() >= 0:
                try:
                    b, a = u.recvfrom(100)
                    u.sendto(b, a)
                except OSError:
                    pass
        threading.Thread(target=echo, daemon=True).start()
    return all


# --- The tests ---

def signing_in():
    S.nothing_left()
    check("Switch" in S.ctl("login", ok=False), "a link while it is off")
    p = S.on()
    check(p.start == {"name": "nas", "server": "", "port": PORT, "state": {}}, p.start)
    check(S.read("run/feather/part/tailscale/world/etc/resolv.conf") == f"nameserver {HOME}\n", "no name server")
    link = "https://login.tailscale.com/a/0123456789ab"
    p.status("login", url=link)
    until(lambda: S.page().get("url") == link, lambda: f"no link: {S.page()}")
    check({"on", "state", "text", "url", "address", "name", "account", "expires", "online", "server"} == set(S.page()), S.page())
    st = os.stat(f"{S.root}/run/feather/tailscale.json")
    check((st.st_mode & 0o777, st.st_uid, st.st_gid) == (0o640, 0, 900), "others can read the link")
    S.ctl("login")
    check(p.hear() == {"do": "login"}, "nobody asks for a new link")
    state = {"_machinekey": base64.b64encode(b"k" * 72).decode(), "profile-1": "AAAA"}
    p.say(store=1, state=state)
    check(p.hear() == {"stored": 1}, "not stored")
    st = os.stat(f"{S.root}/etc/feather/tailscale.state")
    check((st.st_mode & 0o777, st.st_uid) == (0o600, 0), "others can read who the NAS is")
    n = len(S.lines("saves"))
    p.say(store=2, state=state)
    check(p.hear() == {"stored": 2} and len(S.lines("saves")) == n, "stored twice without a change")
    p.connected()
    j = S.page()
    check((j["address"], j["name"], j["account"], j["expires"], j["online"], j["url"]) == (US, "nas.tail1234.ts.net", "anna@example.org", 1900000000, True, ""), j)
    check(f"inet {US}/32" in sh("ip addr show tailscale0") and "mtu 1280" in sh("ip link show tailscale0"), sh("ip addr"))
    check("100.64.0.0/10 dev tailscale0" in sh("ip route"), sh("ip route"))
    S.ctl("on")
    time.sleep(0.5)
    check(p.alive(), "pressed twice, and the connection is gone")
    # Off keeps who it is
    p.let_go()
    S.ctl("off")
    S.nothing_left()
    check("close" in S.lines("parts"), "the program stays in the memory")
    p = S.on()
    check(p.start["state"] == state, p.start)
    p.let_go()
    check(link not in S.log() and US not in S.log() and "anna" not in S.log(), "private things in the log")


def only_these_ports():
    [arrives] = servers((), (PORT,))
    before, rules = home_sees(), sh("nft list table ip feather")
    check(before == {**{("t", p): p in (22, 80, 445, 3702) for p in TRIED}, ("u", PORT): False, ("far", 445): False, ("lie", 445): False, ("lie", 80): False}, before)
    p = S.on()
    p.status("login")
    until(lambda: S.page()["state"] == "login", "no login")
    check(not any(p.knock(x) for x in TRIED), "somebody gets in before the NAS has an address")
    p.connected()
    for x in TRIED:
        got = p.knock(x)
        check(got == ([(PHONE, 6, x, 0x12)] if x in OPEN else []), (x, got))
        # Only what begins a connection was asked so far. The rest must not show either whether somebody listens there
        for flags in (0x10, 0x04, 0x11, 0x00, 0x29):
            check(x in OPEN or not p.knock(x, flags=flags), (x, flags))
    check(not p.knock(80, src="192.168.77.9") and not p.knock(80, src="8.8.8.8") and not p.knock(80, src=NAS), "an address that is not from there")
    check(not p.knock(80, dst=NAS) and not p.knock(80, dst="127.0.0.1") and not p.knock(80, dst=HOME) and not p.knock(80, dst="100.64.9.9"), "another address of the NAS")
    for x in (PORT, 5000, 5353):
        p.send(packet(PHONE, US, 17, struct.pack("!HHHH", 5000, x, 13, 0) + b"hello"))
    p.send(packet(PHONE, US, 1, struct.pack("!BBHHH", 13, 0, 0, 1, 1) + b"\0" * 12))  # what time is it?
    check(p.packets() == [], "UDP, or another question than a ping")
    p.send(packet(PHONE, US, 1, struct.pack("!BBHHH", 8, 0, 0, 1, 1) + b"hello"))
    got = p.packets() or p.packets(5)  # a busy computer may need longer
    if got != [(PHONE, 1, 0, 0)]:
        raise AssertionError(f"after a ping: {got}\n{sh('grep Icmp /proc/net/snmp; grep . /proc/sys/net/ipv4/icmp_*; nft list ruleset')}")
    # Nothing in the NAS opens a connection into the tailnet
    for kind, x in ((socket.SOCK_STREAM, 80), (socket.SOCK_STREAM, 445), (socket.SOCK_DGRAM, 53)):
        for port in (0, 80 if kind == socket.SOCK_DGRAM else 0):
            s = socket.socket(socket.AF_INET, kind)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            s.bind((US, port))
            s.setblocking(False)
            try:
                s.connect((PHONE, x))
                s.send(b"hello")
            except OSError:
                pass
            check(p.packets() == [], "the NAS talks into the tailnet")
            s.close()
    # At home nothing has changed, but for the one port of Tailscale itself
    now = home_sees()
    check(now.pop(("u", PORT)) is True and before.pop(("u", PORT)) is False and now == before, (before, now))
    check(re.sub(r"(set tailscale \{\s*type inet_service)\s*elements = \{ 41641 \}", r"\1", sh("nft list table ip feather")) == rules, "other rules have changed")
    p.let_go()
    S.ctl("off")
    S.nothing_left()
    check(sh("nft list table ip feather") == rules, "the rules are not as before")
    check(not home_sees(())["u", PORT], "the port is still open")
    arrives.close()
    time.sleep(0.5)


def sandbox():
    S.ctl("server", "http://192.168.77.1:8080")
    p = S.on()
    check(p.start["server"] == "http://192.168.77.1:8080" and p.hello == ["tailscale", "1", "0"], (p.start, p.hello))
    st = dict(x.split(":\t", 1) for x in open(f"/proc/{p.pid}/status").read().splitlines() if ":\t" in x)
    check(st["Uid"].split() == st["Gid"].split() == ["905"] * 4 and st["Groups"].split() == ["905"], st)
    check(all(int(st[c], 16) == 0 for c in ("CapPrm", "CapEff", "CapAmb", "CapInh")) and (st["NoNewPrivs"], st["Seccomp"]) == ("1", "2"), st)
    check(os.readlink(f"/proc/{p.pid}/root").endswith("/world"), "no world of its own")
    check(sorted(os.listdir(f"/proc/{p.pid}/fd"), key=int)[:4] == ["0", "1", "2", "3"] and os.readlink(f"/proc/{p.pid}/fd/1") == "/dev/null", "descriptors")
    check(open(f"/proc/{p.pid}/oom_score_adj").read().strip() == "700" and os.getpriority(os.PRIO_PROCESS, p.pid) == 10, "order of importance")
    env = open(f"/proc/{p.pid}/environ").read().strip("\0").split("\0")
    check(sorted(x.split("=")[0] for x in env) == ["GOMEMLIMIT", "SSL_CERT_FILE"], env)
    check((p.tell("r"), p.tell("p"), p.tell("w"), p.tell("we")) == (EPERM, EPERM, EACCES, EACCES), "it may do something that it must not")
    check(p.tell("m 60") == 0 and p.tell("m 200") == 12, "memory without an end")
    check((p.tell("M 200"), p.tell("F")) == (EPERM, EPERM), "memory that nobody counts")
    for s in (f"{socket.AF_NETLINK} 3 0", f"{socket.AF_PACKET} 3 0", "40 1 0", "38 5 0"):
        check(p.tell("s " + s) == EAFNOSUPPORT, s)
    check(p.tell(f"s {socket.AF_INET} 3 1") == EPERM, "raw packets")
    p.connected()
    for where, good in (
            (f"t {HOME} 53", True), (f"t {HOME} 80", False), (f"t {HOME} 8080", True), (f"t {OUTSIDE} 80", True), (f"t {NAS} 80", False), ("t 127.0.0.1 80", False),
            (f"t {US} 80", False), (f"t {PHONE} 80", False), (f"u 0 {HOME} 53", True), (f"u 0 {HOME} 137", False), (f"u {PORT} {HOME} 5000", True),
            (f"u {PORT} {HOME} 137", False), (f"u {PORT} {HOME} 1900", False), (f"u {PORT} {HOME} 5351", False),
            (f"u 0 {OUTSIDE} 5000", True), (f"u {PORT} 127.0.0.1 5000", False), (f"u {PORT} {NAS} 5000", False), (f"u {PORT} {PHONE} 5000", False),
            (f"u {PORT} 224.0.0.251 5353", False), ("u 0 255.255.255.255 67", False)):
        check((p.tell(where) == 0) == good, where)
    check(p.packets() == [], "the program reaches the tailnet past itself")
    p.let_go()


def lies():
    p = S.on()
    for a in ("192.168.77.1", "127.0.0.1", "100.100.100.100", "8.8.8.8", ""):
        p.status("connected", address=a)
        until(lambda: "cannot be used" in S.page()["text"], lambda: str(S.page()))
        check(S.page()["state"] == "starting" and "inet" not in sh("ip addr show tailscale0"), a)
        p.status("login")
        until(lambda: S.page()["state"] == "login", "no login")
    p.status("login", url="https://login.tailscale.com.example.org/a", name="<b>", account="x" * 999, problem="y" * 999)
    j = until(lambda: S.page()["account"] and S.page(), "nothing new")
    check(j["url"] == j["name"] == "" and len(j["account"]) == 128 and "somewhere else" in j["text"], j)
    p.connected()
    # Another address: the one before is gone
    p.connected("100.64.0.9")
    until(lambda: sh("ip addr show tailscale0").count("inet ") == 1 and "100.64.0.9" in sh("ip addr show tailscale0"), "two addresses")
    check(not p.knock(80) and p.knock(80, dst="100.64.0.9"), "the old address still works")
    p.let_go()


def ends_in_many_ways():
    big = json.dumps({"store": 1, "state": {"a": "A" * 40000}}).encode() + b"\n"
    S.ctl("on")
    for n, what in enumerate((b"hello\n", b"x" * 70000, b'{"status":{"state":"fine"}}\n', big, b'{"out":true}\n' * 300, b"\0\n", None)):
        p = Program(S)
        if what:
            try:
                p.raw(what)
            except (BrokenPipeError, ConnectionResetError):
                pass
            until(lambda: not p.alive(), f"it goes on after {what[:30]}")
        else:
            # It ends, and somebody still has its device and its line
            p.ctl.sendall(b"x\n")
            until(lambda: "tailscale0" not in sh("ip link"), "the device stays", 25)
        p.let_go()
        # It has to begin anew, later each time. Somebody who presses "try again" does not have to wait
        if n >= 2:
            j = until(lambda: S.page()["state"] == "failed" and S.page(), lambda: str(S.page()), 15)
            check(j["text"].endswith("It starts again by itself.") and j["on"], j)
        until(lambda: "tailscale0" not in sh("ip link") and "ip tailscale" not in sh("nft list tables"), "something is left", 15)
        S.ctl("on")
    p = Program(S)
    p.connected()
    check(S.page()["text"] == "", S.page())
    p.let_go()


def hangs():
    p = S.on()
    p.connected()
    at = time.time()
    until(lambda: not p.alive(), "it may hang for ever", 150)
    check(110 < time.time() - at < 140, time.time() - at)
    p.let_go()
    p = Program(S)
    for _ in range(3):
        p.status("stopped")
        time.sleep(10)
    check(p.alive(), "no patience")
    p.let_go()


def notes_in_the_log():
    p = S.on()
    p.tell(f"l seen {OUTSIDE}:443 and https://login.tailscale.com/a/b and anna@example.org")
    until(lambda: "tailscale: seen ... and ... and ..." in S.log(), "no message")
    at = len(S.log())
    for i in range(300):
        p.tell(f"l line {i} " + "z" * 150)
    time.sleep(0.5)
    check(S.log()[at:].count("tailscale: line") < 60, "the log is full of it")
    p.let_go()
    # It crashes. Why is in the log, where is not
    S.reset()
    p, at = S.on(), len(S.log())
    for line in ("panic: too late", "", "goroutine 76 [running]:", "main.main()"):
        p.tell(f"l {line}")
    p.ctl.sendall(b"x\n")
    p.let_go()
    until(lambda: "feather-ctl: The program" in S.log()[at:], "nobody notices the end")
    check("tailscale: panic: too late\n" in S.log()[at:] and "main" not in S.log()[at:] and "goroutine" not in S.log()[at:], S.log()[at:])


def the_service_dies():
    p = S.on()
    p.connected()
    p.let_go()
    old = S.read("pid")
    os.kill(int(old), signal.SIGKILL)
    until(lambda: not p.alive(), "the program outlives its service", 2)
    p = Program(S)
    check(S.read("pid") != old, "not a new one")
    p.connected()
    # Somebody starts it by hand
    r = subprocess.run([f"{S.root}/usr/lib/feather/feather-ctl", "--root", S.root, "tailscale", "run"], capture_output=True, text=True, timeout=20)
    check(r.returncode == 1 and "already" in r.stderr and p.alive(), r)
    p.let_go()


def something_changes():
    p = S.on()
    p.connected()
    S.put("run/feather/resolv.conf", "nameserver 192.168.77.3\nnameserver 9.9.9.9\n")
    until(lambda: "192.168.77.3" in sh("nft list table ip tailscale"), "the firewall does not know the new name server", 15)
    check(S.read("run/feather/part/tailscale/world/etc/resolv.conf") == "nameserver 192.168.77.3\nnameserver 9.9.9.9\n" and p.alive(), "nor does the program")
    sh("nft delete table ip tailscale")
    check(p.knock(8080, flags=0x10) and not p.knock(8080), "this test does not see what these rules are for")
    until(lambda: "ip tailscale" in sh("nft list tables") and US in sh("nft list table ip tailscale"), "nobody sees that the rules are gone", 75)
    check(p.alive() and p.knock(80) and not p.knock(8080), "the rules are not as before")
    p.let_go()
    S.put("etc/hostname", "Attic\n")
    p = Program(S)
    check(p.start["name"] == "attic", p.start)
    p.connected()
    p.let_go()
    sh("ip addr add 100.90.0.1/16 dev eth0")
    try:
        until(lambda: S.page()["state"] == "failed" and "100.64.0.0" in S.page()["text"], lambda: str(S.page()), 15)
        check("tailscale0" not in sh("ip link") and "ip tailscale" not in sh("nft list tables"), "it still blocks the network at home")
    finally:
        sh("ip addr del 100.90.0.1/16 dev eth0")
    S.ctl("on")
    p = Program(S)
    S.put("run/feather/resolv.conf", "nameserver 100.64.0.1\n")
    until(lambda: S.page()["state"] == "failed" and "name server" in S.page()["text"], lambda: str(S.page()), 15)
    p.let_go()


def signing_out():
    p = S.on()
    p.say(store=1, state={"a": "AAAA"})
    p.hear()
    p.connected()
    c = S.ctl("out", wait=False)
    check(p.hear() == {"do": "logout"}, "the server does not hear of it")
    # It stores something while the command waits, and the command must not have the lock then
    p.say(store=2, state={"a": "BBBB"})
    check(p.hear() == {"stored": 2}, "not stored")
    p.say(out=True)
    p.let_go()
    out, err = c.communicate(timeout=30)
    check(c.returncode == 0 and not out.strip(), (out, err))
    S.nothing_left()
    check(not S.read("etc/feather/tailscale.state"), "it still knows who it was")
    for answer in ({"out": False, "problem": "No answer."}, None):
        p = S.on()
        check(p.start["state"] == {}, p.start)
        p.say(store=1, state={"a": "AAAA"})
        p.hear()
        at = time.time()
        c = S.ctl("out", wait=False)
        p.hear()
        if answer:
            p.say(**answer)
        p.let_go() if answer else None
        out, err = c.communicate(timeout=60)
        p.let_go()
        check(c.returncode == 0 and "remove the NAS from the list" in out, (out, err))
        check(time.time() - at < 30, "it takes too long")
        S.nothing_left()
        check(not S.read("etc/feather/tailscale.state"), "it still knows who it was")


def whose_login():
    p = S.on()
    p.say(store=1, state={"a": "AAAA"})
    p.hear()
    p.let_go()
    S.ctl("off")
    stored = S.read("etc/feather/tailscale.state")
    # Nobody can tell which NAS this is: the port is broken. That must not lock the owner out
    S.put("run/feather/settings.mark", "unknown\n")
    p = S.on()
    check(p.start["state"] == {"a": "AAAA"}, p.start)
    p.let_go()
    # Another NAS with the same settings
    S.put("run/feather/settings.mark", "f" * 32 + "\n")
    os.kill(int(S.read("pid")), signal.SIGKILL)
    until(lambda: "another NAS" in S.page().get("text", ""), lambda: str(S.page()))
    check(S.read("etc/feather/tailscale.state") == stored and "tailscale0" not in sh("ip link"), "it is used, or gone")
    S.ctl("login")
    p = Program(S)
    check(p.start["state"] == {}, "two with the same login")
    p.let_go()
    # A login belongs to one server
    S.ctl("off")
    S.put("etc/feather/tailscale.state", stored.replace("f" * 32, "0123456789abcdef" * 2))
    S.put("run/feather/settings.mark", "0123456789abcdef" * 2 + "\n")
    check("off first" not in S.ctl("server", "https://head.example.org"), "")
    check(not S.read("etc/feather/tailscale.state"), "another server gets the login")
    S.put("etc/feather/tailscale.state", stored)
    p = S.on()
    check(p.start["state"] == {} and p.start["server"] == "https://head.example.org", p.start)
    p.status("login", url="https://head.example.org/register/abc")
    until(lambda: S.page()["url"] == "https://head.example.org/register/abc" and S.page()["server"] == "https://head.example.org", lambda: str(S.page()))
    check("off first" in S.ctl("server", "-", ok=False), "another server while it is on")
    p.let_go()


def not_stored():
    p = S.on()
    S.put("no-settings", "")
    p.status("login")
    p.say(store=1, state={"a": "AAAA"})
    a = p.hear()
    check(a["stored"] == 1 and a["error"], a)
    until(lambda: "could not store" in S.page()["text"], lambda: str(S.page()))
    os.remove(f"{S.root}/no-settings")
    p.say(store=2, state={"a": "BBBB"})
    check(p.hear() == {"stored": 2}, "not stored")
    until(lambda: S.page()["text"] == "", lambda: str(S.page()))
    # One that has gone mad must not wear out the flash memory
    n = len(S.lines("saves"))
    for i in range(40):
        p.say(store=i, state={"a": base64.b64encode(b"%03d" % i).decode()})
        p.hear()
    check(4 < len(S.lines("saves")) - n < 9, S.lines("saves"))
    p.let_go()


def without_the_program():
    # It would be the same one in half a minute, and in many places people pay for what they load
    S.put("part", "older")
    S.ctl("on")
    until(lambda: "older than this system" in S.page()["text"], lambda: str(S.page()))
    loaded = S.lines("parts")
    time.sleep(33)
    check(S.lines("parts") == loaded, "a part that does not fit is loaded again at once")
    S.put("part", "never")
    S.ctl("on")
    j = until(lambda: "older" not in S.page()["text"] and S.page()["state"] == "failed" and S.page(), lambda: str(S.page()))
    check("connected to the internet" in j["text"] and j["on"], j)
    S.put("part", "slow")
    S.ctl("on")
    until(lambda: S.page()["state"] == "loading", lambda: str(S.page()))
    at = time.time()
    S.ctl("off")
    check(time.time() - at < 5, "off has to wait for the download")
    S.nothing_left()
    S.put("part", "later")
    p = S.on()
    check(S.lines("parts")[-3:] == ["open", "get", "open"], S.lines("parts"))
    # The disks are gone. Nothing of it needs them, not even a new start
    sh("umount /srv/data")
    p.let_go()  # nobody has the line any more but the service, so for that one the program has ended
    p = Program(S)
    p.connected()
    p.let_go()
    S.ctl("off")
    S.ctl("on")
    until(lambda: "disks" in S.page()["text"], lambda: str(S.page()))
    sh("mount -t tmpfs data /srv/data")
    Program(S).let_go()


def off_while_it_is_unpacked():
    """With the script of the NAS itself. What it is just doing goes on after the service has ended, and must not stay in the memory"""
    r, puppet = S.root, S.read("usr/lib/feather/part")
    place = f"{r}/run/feather/part/tailscale"
    try:
        with open(f"{OVERLAY}/usr/lib/feather/part") as f:
            S.put("usr/lib/feather/part", re.sub(r"(?<![\w}])/(run|usr/lib|etc)/feather", rf"{r}/\1/feather", f.read()))
        os.chmod(f"{r}/usr/lib/feather/part", 0o755)
        # Each look at the signature takes its time, as on the NAS
        S.tool("usr/lib/feather/feather-tool", "echo look >> $R/looks; sleep 1; [ -z \"${5:-}\" ] || cp \"$4\" \"$5\"; echo 2027.01.01.1")
        sh(f"mkdir -p /srv/data/.feather/parts {r}/tmp/p/world/bin && cp {r}/puppet {r}/tmp/p/world/bin/tailscale && "
           f"tar -C {r}/tmp/p -cJf /srv/data/.feather/parts/tailscale-2027.01.01.1.part world")
        for looks in (1, 2):  # before the place for it is there, and just before it is unpacked
            sh(f"rm -f {r}/looks")
            S.ctl("on")
            until(lambda: len(S.lines("looks")) == looks, "nobody unpacks it")
            S.ctl("off")
            until(lambda: not sh("pgrep -f '[p]art (open|close) tailscale' || true") and not os.path.ismount(place), "it is off, and the program is in the memory", 30)
            S.nothing_left()
        # Somebody wants it again at once. Who was waiting to take it out of the memory must not do that now
        for w in ("on", "off", "on"):
            S.ctl(w)
        until(lambda: os.path.ismount(place) and not sh("pgrep -f '[p]art (open|close) tailscale' || true"), "it does not come back", 30)
        time.sleep(1)
        check(os.path.ismount(place), "the program is gone although it is on")
        S.ctl("off")
    finally:
        sh(f"! mountpoint -q {place} || umount {place}; rm -rf /srv/data/.feather {place}")
        S.put("usr/lib/feather/part", puppet)
        os.chmod(f"{r}/usr/lib/feather/part", 0o755)


def two_at_once():
    for _ in range(3):
        all = [S.ctl(w, wait=False) for w in ("on", "off", "on", "off", "on")]
        for c in all:
            c.communicate(timeout=100)
        S.ctl("off")
        S.nothing_left()
        # Those that were started in between have knocked, and are gone
        S.door.setblocking(False)
        try:
            while True:
                S.door.accept()[0].close()
        except BlockingIOError:
            pass
        S.door.settimeout(20)


def real():
    """The program itself, with the whole way from another device in the tailnet"""
    part, puppet = os.environ["TAILSCALE_IMAGE"], S.read("usr/lib/feather/part")
    world = subprocess.Popen(["nsenter", f"--net=/proc/self/fd/{HOME_NET}", os.environ["TAILSCALE_WORLD"], "-listen", HOME, "-nas", HOME], pass_fds=[HOME_NET],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "TMPDIR": S.root})
    try:
        w = json.loads(world.stdout.readline())

        def ask(what, **o):
            q = urllib.request.Request(f"{w['api']}/{what}", json.dumps(o).encode(), {"Content-Type": "application/json"})
            return there(lambda: json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=60)))

        def state(want, f=lambda j: True, limit=60):
            return until(lambda: S.page().get("state") == want and f(S.page()) and S.page(), lambda: f"not {want}: {S.page()}", limit)
        S.tool("usr/lib/feather/part", f"""D=$R/run/feather/part/tailscale
case $1 in open) [ -d $D ] || {{ mkdir -p $D && tar -C $D -xJf {part}; }};; close) rm -rf $D;; esac""")
        S.ctl("server", w["server"])
        S.ctl("on")
        j = state("login", lambda j: j["url"])
        check(j["url"].startswith(w["server"] + "/"), j)
        # The relay is at home here, on another port than the server. On the internet nothing is in its way
        relay = f"nft insert rule ip tailscale program ip daddr {HOME} accept"
        sh(relay)
        check(ask("open", url=j["url"])["ok"], "nobody can sign in")
        j = state("connected", lambda j: j["online"])
        check(j["name"] == "nas.tail1234.ts.net" and j["address"].startswith("100.") and j["expires"] > time.time(), j)
        pid = int(sh("ps -o pid= -u 905").split()[0])
        seen = {(proto, port): ask("try", name="nas", proto=proto, port=port)["result"] for proto, port in [*(("tcp", x) for x in TRIED), ("udp", 5000), ("icmp", 0)]}
        check(seen == {**{("tcp", x): "open" if x in OPEN else "silent" for x in TRIED}, ("udp", 5000): "silent", ("icmp", 0): "open"}, seen)
        st = open(f"/proc/{pid}/status").read()
        print("      ", *re.findall(r"(?:VmRSS|VmData|Threads):\s+\d+(?: kB)?", st), flush=True)
        # The service begins anew, and nobody has to sign in
        os.kill(int(S.read("pid")), signal.SIGKILL)
        until(lambda: not os.path.exists(f"/proc/{pid}"), "the program outlives its service")
        state("starting")
        until(lambda: "goto program" in sh("nft list ruleset"), "no firewall")
        sh(relay)
        k = state("connected", lambda j: j["online"])
        check(k["address"] == j["address"], (j, k))
        until(lambda: ask("try", name="nas", proto="tcp", port=445)["result"] == "open", "nobody gets in", 40)
        S.ctl("login")
        state("connected", lambda j: j["url"])
        check(S.ctl("out") == "", "the server has not heard of it")
        S.nothing_left()
        check([n["state"] for n in ask("nodes")["nodes"] if n["name"].startswith("nas")] == ["out"], ask("nodes"))
        check("192.168" not in S.log() and "100." not in S.log(), "addresses in the log")
    finally:
        world.stdin.close()
        world.wait(20)
        S.put("usr/lib/feather/part", puppet)
        os.chmod(f"{S.root}/usr/lib/feather/part", 0o755)


ALL = (signing_in, only_these_ports, sandbox, lies, ends_in_many_ways, notes_in_the_log, the_service_dies, something_changes, signing_out, whose_login, not_stored,
       without_the_program, off_while_it_is_unpacked, two_at_once)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if os.geteuid() or any(not shutil.which(t) for t in ("gcc", "nft", "ip", "unshare")):
        print("SKIPPED: needs root, gcc, nft and ip")
        sys.exit(0)
    if os.environ.get("FEATHER_ALONE") != "1":
        os.environ["FEATHER_ALONE"] = "1"
        os.execvp("unshare", ["unshare", "-n", "-m", "-p", "--fork", "--mount-proc", "--kill-child", sys.executable, os.path.abspath(__file__), os.path.abspath(sys.argv[1]), *sys.argv[2:]])
    # The first process in here has to look after all that lose their parent. When it ends, everything ends
    tests = os.fork()
    while tests:
        pid, status = os.wait()
        if pid == tests:
            sys.exit(os.waitstatus_to_exitcode(status))
    sh("mount -t tmpfs srv /srv && mkdir /srv/data && mount -t tmpfs data /srv/data")
    network()
    S, failed = System(sys.argv[1]), []
    try:
        until(lambda: S.page(), "the service does not start")
        tests = (*ALL, *([real] if os.environ.get("TAILSCALE_IMAGE") and os.environ.get("TAILSCALE_WORLD") else []))
        for f in (f for f in (*tests, hangs) if (f.__name__ in sys.argv[2:] if sys.argv[2:] else f is not hangs)):
            try:
                f()
                print("ok   ", f.__name__, flush=True)
            except Exception:  # the others may say more about it
                traceback.print_exc(file=sys.stdout)
                failed.append(f.__name__)
                for p in Program.all:
                    p.let_go()
            S.reset()
    finally:
        S.ends = True
        sh(f"umount {S.root}/proc")
        shutil.rmtree(S.root)
    if failed:
        sys.exit(f"FAILED: {' '.join(failed)}")
