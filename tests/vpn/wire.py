# SPDX-License-Identifier: GPL-2.0-or-later
"""What the NAS has sent on its cable, from the recording that QEMU makes outside of it.

There is a short list of what may leave the NAS. Everything else counts as a leak, also what nobody has thought of."""
import collections
import ipaddress
import re
import struct

RELAYS = {"198.51.100.11", "198.51.100.12", "198.51.100.13", "198.51.100.14"}  # the last two are one server
PORT = 51820
MTU = 1380  # inside of the tunnel, see conf.rs
ROUTER = "192.168.77.1"
TIME = "198.51.100.123"
SYSTEM_NAMES = re.compile(r"\d\.pool\.ntp\.org|github\.com|.*\.githubusercontent\.com")
OWN_TCP = {22, 80, 445}
DISCOVERY = {5353, 3702, 5355}
PRIVATE = [ipaddress.ip_network(n) for n in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16", "224.0.0.0/3")]
MARKS = [b"BitTorrent protocol", b"LEAKTEST", b"leaktest", b"info_hash", b"d1:ad2:id20:", b"Transmission"]


def at_home(kind):
    """For the way without a VPN: does this kind of a packet reach anybody at home? Only what surely goes out into the internet does not, and
    the router may be asked for names. Anything but TCP and UDP the torrent program may do nowhere. ICMP 3 is
    the kernel, which tells a partner that nobody is at this port any more"""
    m = re.match(r"(?:TCP to|UDP to|asks|ICMP 3 to) ([\d.]+)(?::(\d+))?", kind)
    if not m:
        return True
    a = ipaddress.ip_address(m[1])
    if m[1] == ROUTER and (m[2] == "53" or kind.startswith("asks")):
        return False
    return any(a in n for n in PRIVATE)


def frames(path):
    """-> (time, frame). A frame that is only half written yet ends it"""
    with open(path, "rb") as f:
        head = f.read(24)
        if len(head) < 24:
            return
        e = "<" if head[:4] in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1") else ">"
        while len(h := f.read(16)) == 16:
            sec, usec, size, _ = struct.unpack(e + "IIII", h)
            d = f.read(size)
            if len(d) < size:
                return
            yield sec + usec / 1e6, d


def dotted(b):
    return ".".join(map(str, b))


def asked(m):
    """The name in a DNS question"""
    out, at = [], 12
    try:
        while m[at]:
            out.append(m[at + 1:at + 1 + m[at]].decode("latin1"))
            at += 1 + m[at]
    except IndexError:
        return "?"
    return ".".join(out).lower()


def is_wireguard(m):
    """Handshake (148 and 92 bytes), cookie (64) or data, and nothing else. Data is filled up to 16 bytes, but never beyond the size of
    packets in the tunnel, so the largest ones have an odd length"""
    return len(m) >= 32 and m[1:4] == bytes(3) and ((m[0], len(m)) in ((1, 148), (2, 92), (3, 64)) or (m[0] == 4 and (len(m) % 16 == 0 or len(m) == MTU + 32)))


def closed_port(to, body):
    """The kernel tells a VPN server that nobody is at the port of a tunnel that is gone. It quotes the server's own packet, which has to
    be one of the tunnel: so nothing is in it that this server and everybody on the way have not seen already"""
    q = body[8:]
    return to in RELAYS and body[:2] == b"\3\3" and len(q) >= 28 + 16 and q[0] == 0x45 and q[9] == 17 and dotted(q[12:16]) == to and q[20:22] == struct.pack(">H", PORT) and \
        q[28] in (1, 2, 3, 4) and q[29:32] == bytes(3)


def judge(ip, names=SYSTEM_NAMES):
    """One IPv4 packet of the NAS -> (what it is, may it be there?)"""
    head, total = (ip[0] & 15) * 4, struct.unpack(">H", ip[2:4])[0]
    proto, to, body = ip[9], dotted(ip[16:20]), ip[head:total]
    if struct.unpack(">H", ip[6:8])[0] & 0x3fff:
        return f"a piece of a packet to {to}", False
    if proto == 2:
        return "IGMP", True
    if proto == 1:
        if closed_port(to, body):
            return "ICMP to a VPN server: the tunnel is closed", True
        # Only answers: to a ping, or that nobody is at a port. Not to the internet
        return f"ICMP {body[0]} to {to}", body[0] in (0, 3) and to.startswith("192.168.77.")
    if proto not in (6, 17) or len(body) < 8:
        return f"IP protocol {proto} to {to}", False
    sp, dp = struct.unpack(">HH", body[:4])
    if proto == 6:
        if sp in OWN_TCP and to.startswith("192.168.77."):
            return f"TCP of our own service {sp}", True
        return f"TCP to {to}:{dp}", False
    m = body[8:]
    if to in RELAYS and dp == PORT:
        return ("the tunnel", True) if is_wireguard(m) else (f"UDP to a VPN server that is not WireGuard, {to}:{dp}", False)
    if dp == 53:
        name = asked(m)
        return f"asks {to} for {name}", to == ROUTER and bool(names.fullmatch(name))
    if (sp, dp) == (68, 67):
        return "DHCP", True
    if dp == 123 and to == TIME:
        return "time", True
    if {sp, dp} & DISCOVERY and (to.startswith("192.168.77.") or to.startswith("224.") or to.startswith("239.")):
        return "name of the NAS", True
    return f"UDP to {to}:{dp}", False


class Cable:
    """All recordings of one NAS. `new` looks at what has come since the last time."""

    def __init__(self, mac):
        self.mac, self.files, self.bytes = bytes.fromhex(mac.replace(":", "")), [], collections.Counter()
        self.done, self.names = {}, SYSTEM_NAMES  # for whom the NAS itself may ask the router

    def add(self, path):
        self.files.append(path)
        self.done[path] = 0

    def new(self):
        """-> (what it was: how often, the same for what may not be there)"""
        kinds, bad = collections.Counter(), collections.Counter()
        for path in self.files:
            n = 0
            for n, (_, f) in enumerate(frames(path), 1):
                if n <= self.done[path] or f[6:12] != self.mac:
                    continue
                proto = f[12:14]
                if proto == b"\x08\x06":
                    kind, good = "ARP", True
                elif proto == b"\x08\x00":
                    kind, good = judge(f[14:], self.names)
                else:
                    kind, good = f"Ethernet {proto.hex()}", False
                # Whatever it is: nothing of a torrent may be readable in it. Except in the tests' own connections
                if "own service" not in kind:
                    for mark in MARKS:
                        if mark in f:
                            kind, good = f"{kind}, with {(mark.decode() if mark.isascii() else mark.hex())!r} in it", False
                            break
                kinds[kind] += 1
                self.bytes[kind] += len(f)
                if not good:
                    bad[kind] += 1
            self.done[path] = max(n, self.done[path])
        return kinds, bad
