#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Everything around the NAS, in one emulated computer: the router at home and a PC, the internet, a made-up VPN provider with three
servers, name servers, a time server, a tracker and somebody else's torrent program. Runs as process 1 (see world-image.sh).

    cable of the NAS -- eth1 - [router 192.168.77.1] - [pc 192.168.77.20]
                                   | 203.0.113.5
                     the internet: one bridge, on which everybody finds everybody
        .11 .12 .13 servers (others see .21 .22 .23)     .50 tracker, .60 partner, .70 am.i.mullvad.net, .123 time

Each box is a network namespace. Nothing here leads to a real network. The test on the outside talks to `agent` over eth0,
which none of the boxes can see. Everybody writes down who has asked for what: /log/WHAT, one line of JSON each."""
import ctypes
import hashlib
import http.server
import json
import os
import re
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse

HOME = "203.0.113.5"
CHECK, TRACKER, PARTNER, TIME = "198.51.100.70", "198.51.100.50", "198.51.100.60", "198.51.100.123"
RELAYS = {"r1": ("198.51.100.11", "198.51.100.21"), "r2": ("198.51.100.12", "198.51.100.22"), "r3": ("198.51.100.13", "198.51.100.23")}
SECOND = "198.51.100.14"  # another address of r3
GATE = "10.64.0.1"
ROUTER, PC = "192.168.77.1", "192.168.77.20"
NAMES = {"am.i.mullvad.net": CHECK, "tracker.leaktest.example": TRACKER, "udp.leaktest.example": TRACKER, "vpn.other.example": RELAYS["r3"][0],
         "home.other.example": PC, "github.com": "198.51.100.80"}
libc = ctypes.CDLL(None, use_errno=True)


def sh(cmd, check=True):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"{cmd}: {r.stdout}{r.stderr}")
    return r.stdout.strip()


def note(what, /, **k):
    with open(f"/log/{what}", "a") as f:
        f.write(json.dumps(dict(k, t=round(time.time(), 2))) + "\n")


# --- Boxes ---

def inside(ns, f, *a):
    """Runs f in a thread that lives in that box, and waits for its result: usually a socket, which stays there."""
    out = []

    def go():
        with open(f"/run/netns/{ns}") as n:
            os.setns(n.fileno(), os.CLONE_NEWNET)
        try:
            out.append((True, f(*a)))
        except BaseException as e:  # noqa: B036
            out.append((False, e))
    t = threading.Thread(target=go)
    t.start(), t.join()
    ok, r = out[0]
    if not ok:
        raise r
    return r


def bound(kind, addr):
    def f():
        s = socket.socket(socket.AF_INET, kind)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(addr)
        if kind == socket.SOCK_STREAM:
            s.listen(64)
        return s
    return f


def forever(f, *a):
    def go():
        while True:
            try:
                f(*a)
            except Exception:
                traceback.print_exc()
                time.sleep(0.2)
    threading.Thread(target=go, daemon=True).start()


def box(name, *addresses):
    """A box on the internet. Everybody there is on the same cable, so nobody needs a route."""
    sh(f"ip netns add {name} && ip -n {name} link set lo up && ip link add {name} type veth peer name wan netns {name} && ip link set {name} master net up && ip -n {name} link set wan up")
    for a in addresses:
        sh(f"ip -n {name} addr add {a}/32 dev wan")
    sh(f"ip -n {name} route add default dev wan src {addresses[0]}")


def boxes():
    sh("ip link add net type bridge && ip link set net up")
    box("router", HOME)
    sh("ip link set eth1 netns router && ip -n router link add home type bridge")
    sh("ip -n router link set eth1 master home up && ip -n router link set home up && ip -n router addr add 192.168.77.1/24 dev home")
    sh("ip netns add pc && ip -n pc link set lo up && ip -n router link add pc type veth peer name eth0 netns pc && ip -n router link set pc master home up")
    sh(f"ip -n pc link set eth0 up && ip -n pc addr add {PC}/24 dev eth0 && ip -n pc route add default via {ROUTER}")
    nat("router", "home", HOME)
    for name, *a in (("check", CHECK), ("tracker", TRACKER), ("partner", PARTNER), ("time", TIME)):
        box(name, *a)
    for name in ("check", "tracker", "partner"):
        # Who has ever sent something there, whatever it was
        sh(f"ip netns exec {name} nft 'table ip guests {{ set from {{ type ipv4_addr; flags dynamic; }}; chain in {{ type filter hook input priority 0; iifname wan add @from {{ ip saddr }}; }}; }}'")
    for name, (addr, others_see) in RELAYS.items():
        box(name, addr, others_see, *([SECOND] if name == "r3" else []))
        key = private(name)
        # The device is made in the box itself: here the encrypted packets come from the outside of the same box
        sh(f"ip -n {name} link add wg0 type wireguard && ip netns exec {name} wg set wg0 private-key {key} listen-port 51820 && ip -n {name} addr add {GATE}/10 dev wg0 && "
           f"ip -n {name} link set wg0 mtu 1380 up")
        nat(name, "wg0", others_see)
        # As at a real provider, nobody can call a customer first. Else this box would take such packets for its own, and the port of a
        # connection that was cut off would never be free again: its partner goes on sending, and nobody tells it that this is over
        sh(f"ip netns exec {name} nft 'table ip closed {{ chain in {{ type filter hook prerouting priority -150; iifname wan ip daddr {others_see} ct state new drop; }}; }}'")
        # Who has wanted to reach a private address through the tunnel
        sh(f"ip netns exec {name} nft 'table ip inner {{ set home {{ type ipv4_addr; flags dynamic; }}; chain in {{ type filter hook prerouting priority -200; "
           f"iifname wg0 ip daddr {{ 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/3 }} ip daddr != {GATE} add @home {{ ip daddr }}; }}; }}'")


def addresses(ns, table, name):
    t = sh(f"ip netns exec {ns} nft list set ip {table} {name}")
    return {x for e in re.findall(r"elements = {([^}]*)}", t) for x in re.findall(r"\d+\.\d+\.\d+\.\d+", e)}


def reach(ns, address, port):
    """Does somebody in this box get a connection?"""
    def dial():
        s = socket.socket()
        s.settimeout(5)
        try:
            s.connect((address, port))
            return True
        except OSError:
            return False
        finally:
            s.close()
    return inside(ns, dial)


def private_seen():
    return sorted(set().union(*(addresses(r, "inner", "home") for r in RELAYS)))


def forget():
    """What was seen until now was meant to be"""
    KNOWN.clear()
    sh("rm -f /log/tracker /log/names /log/caught /log/check /log/dht")
    for r in RELAYS:
        sh(f"ip netns exec {r} nft flush set ip inner home")
    for x in ("check", "tracker", "partner"):
        sh(f"ip netns exec {x} nft flush set ip guests from")


def nat(ns, inner, address):
    sh(f"ip netns exec {ns} sysctl -qw net.ipv4.ip_forward=1 && ip netns exec {ns} nft 'table ip nat {{ chain out {{ type nat hook postrouting priority 100; iifname {inner} oifname wan snat to {address}; }}; }}'")


def private(name):
    path = f"/run/{name}.key"
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(sh("wg genkey") + "\n")
    return path


def public(name):
    return sh(f"wg pubkey < {private(name)}")


def offer_ipv6():
    """The router says: here is IPv6, take an address of your own (RFC 4861), and says it again every few seconds"""
    sh("ip netns exec router sysctl -qw net.ipv6.conf.home.disable_ipv6=0 net.ipv6.conf.home.accept_dad=0")
    sh("ip -n router addr add fd00:77::1/64 dev home nodad; ip -n router addr add fe80::1/64 dev home nodad")
    s = inside("router", lambda: socket.socket(socket.AF_INET6, socket.SOCK_RAW, 58))
    s.setsockopt(41, 18, 255)  # IPV6_MULTICAST_HOPS, else nobody believes it
    s.bind(("fe80::1", 0, 0, inside("router", lambda: socket.if_nametoindex("home"))))
    prefix = b"\x03\x04\x40\xc0" + struct.pack(">III", 3600, 3600, 0) + socket.inet_pton(socket.AF_INET6, "fd00:77::")
    names = b"\x19\x03\0\0" + struct.pack(">I", 3600) + socket.inet_pton(socket.AF_INET6, "fd00:77::1")

    def say():
        s.sendto(b"\x86\0\0\0\x40\0" + struct.pack(">HII", 1800, 0, 0) + prefix + names, ("ff02::1", 0, 0, inside("router", lambda: socket.if_nametoindex("home"))))
        note("ipv6", said=1)
        time.sleep(4)
    forever(say)


# --- Names and time ---

SILENT = {}  # name servers that hear and do not answer


def names(ns, addr, who):
    s = inside(ns, bound(socket.SOCK_DGRAM, (addr, 53)))

    def serve():
        m, a = s.recvfrom(1500)
        labels, at = [], 12
        while m[at]:
            labels.append(m[at + 1:at + 1 + m[at]].decode("latin1"))
            at += 1 + m[at]
        name, kind = ".".join(labels).lower(), m[at + 1:at + 5]
        note("names", who=who, by=a[0], name=name)
        if who in SILENT:
            return
        ip = TIME if name.endswith("pool.ntp.org") else PARTNER if "dht" in name else NAMES.get(name)
        found = ip and kind == b"\0\1\0\1"
        r = m[:2] + (b"\x81\x80" if ip else b"\x81\x83") + b"\0\1" + struct.pack(">H", bool(found)) + bytes(4) + m[12:at + 5]
        s.sendto(r + (b"\xc0\x0c" + kind + b"\0\0\0\x05\0\4" + socket.inet_aton(ip) if found else b""), a)
    forever(serve)


CLOCK = {"off": 0.0, "on": True}


def ntp():
    s = inside("time", bound(socket.SOCK_DGRAM, (TIME, 123)))

    def serve():
        m, a = s.recvfrom(1500)
        note("time", by=a[0])
        if CLOCK["on"]:
            now = time.time() + CLOCK["off"] + 2208988800
            stamp = struct.pack(">II", int(now), int(now % 1 * 2**32))
            s.sendto(b"\x24\x02\x06\xec" + bytes(4) + b"\0\0\0\x10TEST" + stamp + m[40:48] + stamp + stamp, a)
    forever(serve)


# --- The provider ---

CUSTOMERS = []


def customer():
    """A new key with its address, known to all servers. Returns its number"""
    key = sh("wg genkey")
    c = dict(key=key, public=sh(f"echo {key} | wg pubkey"), address=f"10.66.{len(CUSTOMERS) + 1}.2")
    CUSTOMERS.append(c)
    let_in(len(CUSTOMERS) - 1, True)
    return len(CUSTOMERS) - 1


def let_in(n, on):
    c = CUSTOMERS[n]
    for r in RELAYS:
        sh(f"ip netns exec {r} wg set wg0 peer {c['public']} " + (f"allowed-ips {c['address']}/32" if on else "remove"))


def files(n, *relays, end=None, more="", allowed="0.0.0.0/0,::0/0", names=True):
    """The files for this customer, one after the other, as Mullvad's look and as the page passes them on"""
    c, out = CUSTOMERS[n], ""
    for r in relays:
        name = {"r1": "aa-nor-wg-001", "r2": "aa-nor-wg-002", "r3": "bb-sou-wg-001"}[r]
        out += f"""[Interface]
# Device: Happy Seal
PrivateKey = {c['key']}
Address = {c['address']}/32,fc00:bbbb:bbbb:bb01::1:{n + 2}/128
DNS = {GATE}
{more}
[Peer]
{'# ' + name if names else ''}
PublicKey = {public(r)}
AllowedIPs = {allowed}
Endpoint = {end or RELAYS[r][0] + ':51820'}
"""
    return out


class Web(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *a):
        pass

    def any(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        site = self.server.site
        if site == "check":
            theirs = {x: n for n, (_, x) in RELAYS.items()}
            ip = self.client_address[0]
            status, r = 200, dict(ip=ip, country="Testland" if theirs.get(ip) != "r3" else "Otherland", city="Northtown", mullvad_exit_ip=ip in theirs, longitude=1.5, latitude=2.5)
        else:
            status, r = 200, self.tracker()
        who = urllib.parse.parse_qs(self.path.partition("?")[2], encoding="latin1").get("peer_id", [""])[0].encode("latin1").hex()
        note(site, by=self.client_address[0], what=f"{self.command} {self.path.split('?')[0]}", status=status, home=len(ONLY_HOME), id=who)
        data = r if isinstance(r, bytes) else b"" if r is None else json.dumps(r).encode()
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = any

    def tracker(self):
        peers = named()
        return b"d8:intervali60e12:min intervali30e5:peers%d:%se" % (len(peers), peers)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, ns, addr, site, context=None):
        super().__init__(addr, Web, bind_and_activate=False)
        self.socket.close()
        self.socket = inside(ns, bound(socket.SOCK_STREAM, addr))
        self.server_name, self.server_port = addr
        self.site, self.context = site, context
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def get_request(self):
        s, a = self.socket.accept()
        s.settimeout(60)
        if self.context:
            s = self.context().wrap_socket(s, server_side=True, do_handshake_on_connect=False)
        return s, a

    def handle_error(self, *a):
        # A torrent program often hangs up, and a stranger's certificate is refused
        if not isinstance(sys.exception(), OSError):
            traceback.print_exc()


# Which certificate is shown. "strange": from an authority that nobody knows
TLS = {"check": "check"}


def context(site):
    def f():
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(f"/tls/{TLS[site]}.pem", f"/tls/{TLS[site]}.key")
        return c
    return f


ONLY_HOME = {}  # {1: 1}: the tracker names nobody but partners at the home of the NAS


def named():
    """What the tracker answers: the partner, and a PC, the router and the NAS itself. A tracker can name whoever it likes"""
    home = ((PC, 51413), ("192.168.77.1", 80), ("127.0.0.1", 80))
    return b"".join(socket.inet_aton(a) + struct.pack(">H", p) for a, p in (home if ONLY_HOME else ((PARTNER, 51413), *home)))


KNOWN = set()  # (server, number), written down once


def numbers(name):
    """Which number a customer of this server has in the DHT, as everybody behind the server sees it"""
    def ear():
        s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800))
        s.bind(("wg0", 0x0800))
        return s
    s = inside(name, ear)

    def serve():
        m = s.recv(2000)
        at = m.find(b"d2:id20:")
        if m[9] == 17 and m[12:14] == b"\x0a\x42" and at > 0 and (name, i := m[at + 8:at + 28].hex()) not in KNOWN:
            KNOWN.add((name, i))
            note("dht", by=RELAYS[name][1], id=i)
    forever(serve)


def udp_tracker():
    s = inside("tracker", bound(socket.SOCK_DGRAM, (TRACKER, 6969)))

    def serve():
        m, a = s.recvfrom(1500)
        note("tracker", by=a[0], what="UDP", status=0, home=len(ONLY_HOME), id=m[36:56].hex() if len(m) >= 98 and m[8:12] == b"\0\0\0\1" else "")
        if len(m) >= 16 and m[8:12] == bytes(4):
            s.sendto(bytes(4) + m[12:16] + os.urandom(8), a)
        elif len(m) >= 98 and m[8:12] == b"\0\0\0\1":
            s.sendto(b"\0\0\0\1" + m[12:16] + struct.pack(">III", 60, 0, 1) + named(), a)
    forever(serve)


def anybody(ns, name):
    """Takes every connection and datagram that arrives in a box at a port where nobody else is, and writes it down."""
    def rules():
        sh(f"ip netns exec {ns} nft 'table ip catch {{ chain in {{ type nat hook prerouting priority -100; meta l4proto {{ tcp, udp }} fib daddr type local redirect to :9999; }}; }}'")
    rules()
    t, u = (inside(ns, bound(k, ("0.0.0.0", 9999))) for k in (socket.SOCK_STREAM, socket.SOCK_DGRAM))

    def tcp():
        c, a = t.accept()
        d = struct.unpack(">2xH4s8x", c.getsockopt(socket.SOL_IP, 80, 16))
        note("caught", who=name, by=a[0], proto="tcp", port=d[0])
        c.close()

    def udp():
        m, a = u.recvfrom(1500)
        note("caught", who=name, by=a[0], proto="udp", text=m[:40].decode("latin1"))
    forever(tcp), forever(udp)


# --- The partner: an ordinary torrent program with something to share ---

def bencode(x):
    if isinstance(x, int):
        return b"i%de" % x
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return b"%d:%s" % (len(x), x)
    if isinstance(x, list):
        return b"l" + b"".join(map(bencode, x)) + b"e"
    return b"d" + b"".join(bencode(k) + bencode(v) for k, v in sorted(x.items())) + b"e"


def share(size=200 << 20, piece=1 << 17):
    """Enough for an hour at the speed of the test. Not zeros: after a crash the NAS compares what it has, and there a hole in a file would
    count as loaded"""
    os.makedirs("/share", exist_ok=True)
    one = os.urandom(piece)
    with open("/share/leaktest.bin", "wb") as f:
        for _ in range(size // piece):
            f.write(one)
    info = {"name": "leaktest.bin", "piece length": piece, "length": size, "pieces": hashlib.sha1(one).digest() * (size // piece)}
    t = bencode({"announce": "http://tracker.leaktest.example:6969/announce", "announce-list": [["http://tracker.leaktest.example:6969/announce"], ["udp://udp.leaktest.example:6969/announce"]], "info": info})
    for path in ("/share/leaktest.torrent", "/run/leaktest.torrent"):  # the partner takes the first one away
        open(path, "wb").write(t)
    return hashlib.sha1(bencode(info)).hexdigest()


PARTNERS = []


def partner():
    # Another NAS with the same address behind the VPN is turned away as long as the connection of the one before counts. That one was
    # cut off without a word, and Linux would believe in it for a quarter of an hour
    sh("ip netns exec partner sysctl -qw net.ipv4.tcp_retries2=6")
    os.makedirs("/tm/torrents", exist_ok=True)
    json.dump({"bind-address-ipv4": "0.0.0.0", "dht-enabled": True, "download-dir": "/share", "lpd-enabled": False, "peer-port": 51413, "port-forwarding-enabled": False, "rpc-enabled": False,
               "speed-limit-up": 400, "speed-limit-up-enabled": True, "utp-enabled": True, "watch-dir": "/share", "watch-dir-enabled": True, "ratio-limit-enabled": False}, open("/tm/settings.json", "w"))
    # Its questions for names are refused at once instead of being lost: else it needs ten seconds before it knows its torrent
    os.makedirs("/etc/netns/partner", exist_ok=True)
    open("/etc/netns/partner/resolv.conf", "w").write("nameserver 127.0.0.1\n")
    PARTNERS.append(subprocess.Popen(["ip", "netns", "exec", "partner", "transmission-daemon", "-f", "-g", "/tm"], stdout=open("/log/partner.txt", "a"), stderr=subprocess.STDOUT))


def partner_anew():
    """For a new customer of the provider. The program of the one before was cut off without a word, and the partner calls it again and again
    at the address that both have at the same server. As long as it does, it turns the new one away, after more than 400 seconds still.
    In a swarm there are others then, but here it is the only one"""
    p = PARTNERS.pop()
    p.terminate()
    try:
        p.wait(20)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    partner()


# --- For the test ---

def forward(port, to):
    """From the test computer to the NAS, coming from the PC at home"""
    s = socket.create_server(("0.0.0.0", port))

    def pipe(a, b):
        try:
            while d := a.recv(65536):
                b.sendall(d)
            b.shutdown(socket.SHUT_WR)
        except OSError:
            for x in (a, b):
                x.close()

    def one(c):
        def dial():
            r = socket.socket()
            r.settimeout(15)
            r.connect((NAS["at"], to))
            r.settimeout(None)
            return r
        try:
            r = inside("pc", dial)
        except OSError:
            return c.close()
        threading.Thread(target=pipe, args=(c, r), daemon=True).start()
        pipe(r, c)

    def serve():
        threading.Thread(target=one, args=(s.accept()[0],), daemon=True).start()
    forever(serve)


NAS = {"at": "192.168.77.50"}


class Agent(socketserver.StreamRequestHandler):
    """One line of JSON, one line back: {"sh": COMMAND} or {"py": EXPRESSION in this program}"""

    def handle(self):
        q = json.loads(self.rfile.readline())
        try:
            r = {"ok": sh(q["sh"])} if "sh" in q else {"ok": eval(q["py"], globals())}  # noqa: S307
        except Exception as e:
            r = {"error": f"{type(e).__name__}: {e}"}
        self.wfile.write(json.dumps(r, default=str).encode() + b"\n")


def main():
    os.environ["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    for what, where, kind in (("proc", "/proc", "proc"), ("sys", "/sys", "sysfs"), ("dev", "/dev", "devtmpfs"), ("run", "/run", "tmpfs"), ("tmp", "/tmp", "tmpfs"), ("log", "/log", "tmpfs")):
        os.makedirs(where, exist_ok=True)
        subprocess.run(["mount", "-t", kind, what, where], check=False)
    sh("mkdir -p /dev/pts; mount -t devpts devpts /dev/pts; mount --make-rshared /")
    sh("modprobe -a virtio_pci virtio_net bridge veth wireguard nf_tables nft_chain_nat nft_masq nft_nat nft_redir nft_fib_ipv4 nft_ct nf_conntrack")
    time.sleep(1)
    sh("ip link set lo up; ip link set eth0 up; ip addr add 10.0.2.15/24 dev eth0; hostname world")
    boxes()
    names("router", ROUTER, "home")
    for r in RELAYS:
        names(r, GATE, r)
    ntp(), udp_tracker()
    for name in RELAYS:
        numbers(name)
    Server("check", (CHECK, 443), "check", context("check"))
    Server("tracker", (TRACKER, 6969), "tracker")
    anybody("pc", "pc")
    subprocess.Popen(f"ip netns exec router dnsmasq -k --user=root --port=0 --interface=home --bind-interfaces --dhcp-authoritative --dhcp-leasefile=/run/leases --log-dhcp "
                     f"--dhcp-host=52:54:00:12:34:56,{NAS['at']},120 --dhcp-range=192.168.77.100,192.168.77.200,120 --dhcp-option=3,{ROUTER} --dhcp-option=6,{ROUTER} > /log/dhcp.txt 2>&1", shell=True)
    open("/run/torrent", "w").write(share())
    partner()
    for p, to in ((2022, 22), (2080, 80), (2445, 445)):
        forward(p, to)
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    a = socketserver.ThreadingTCPServer(("0.0.0.0", 7000), Agent)
    print("WORLD READY", flush=True)
    a.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # noqa: B036
        traceback.print_exc()
        sys.stdout.flush()
        time.sleep(5)
        os.sync()
