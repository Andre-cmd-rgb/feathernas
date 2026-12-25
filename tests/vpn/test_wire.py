#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Is the judge of the leak test (wire.py) strict enough? Good packets, and close to each of them one that has to count as a leak."""
import socket
import struct
import unittest

import wire

NAS, ROUTER, PC, RELAY, WORLD = "192.168.77.50", "192.168.77.1", "192.168.77.20", "198.51.100.11", "198.51.100.60"


def ip(proto, to, body, frag=0, src=NAS):
    return struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(body), 1, frag, 64, proto, 0, socket.inet_aton(src), socket.inet_aton(to)) + body


def udp(to, sp, dp, m, **k):
    return ip(17, to, struct.pack(">HHHH", sp, dp, 8 + len(m), 0) + m, **k)


def tcp(to, sp, dp):
    return ip(6, to, struct.pack(">HHIIBBHHH", sp, dp, 0, 0, 80, 2, 0, 0, 0))


def dns(name):
    return b"\1\2\1\0\0\1" + bytes(6) + b"".join(bytes([len(x)]) + x.encode() for x in name.split(".")) + b"\0\0\1\0\1"


def data(n, kind=4):
    return bytes([kind, 0, 0, 0]) + bytes(n - 4)


def closed(to, quoted, code=3):
    return ip(1, to, bytes([3, code]) + bytes(6) + quoted)


GOOD = [
    udp(RELAY, 5555, 51820, data(148, 1)), udp(RELAY, 5555, 51820, data(92, 2)), udp(RELAY, 5555, 51820, data(32)), udp(RELAY, 5555, 51820, data(1412)),
    udp(ROUTER, 40000, 53, dns("0.pool.ntp.org")), udp(wire.TIME, 123, 123, bytes(48)), udp("255.255.255.255", 68, 67, bytes(300)),
    tcp(PC, 445, 50000), tcp(PC, 22, 50000), ip(1, PC, bytes(8)), ip(2, "224.0.0.22", bytes(8)), udp("224.0.0.251", 5353, 5353, bytes(20)),
    closed(RELAY, udp(NAS, 51820, 5555, data(100), src=RELAY)),
]
LEAKS = [
    # To a VPN server, but not the tunnel
    udp(RELAY, 5555, 51820, b"hello, this is no tunnel at all."), udp(RELAY, 5555, 51820, data(150, 1)), udp(RELAY, 5555, 51820, data(1396 + 4)), udp(RELAY, 5555, 51821, data(148, 1)), tcp(RELAY, 5555, 51820),
    # The tunnel, but to somebody who is no VPN server
    udp(WORLD, 5555, 51820, data(148, 1)), udp(PC, 5555, 51820, data(148, 1)),
    # Names
    udp(ROUTER, 40000, 53, dns("tracker.leaktest.example")), udp(ROUTER, 40000, 53, dns("am.i.mullvad.net")), udp("9.9.9.9", 40000, 53, dns("0.pool.ntp.org")), udp(ROUTER, 40000, 53, dns("0.pool.ntp.org.evil.example")), udp(ROUTER, 40000, 53, b""),
    # Torrents
    tcp(WORLD, 51413, 51413), tcp(WORLD, 40000, 80), tcp(WORLD, 40000, 443), tcp(PC, 40000, 51413), tcp(ROUTER, 40000, 80), udp(WORLD, 51413, 51413, bytes(30)), udp("239.192.152.143", 6771, 6771, bytes(30)),
    udp("239.255.255.250", 40000, 1900, bytes(30)), udp(ROUTER, 40000, 5351, bytes(12)), tcp(WORLD, 445, 40000),
    # Everything else
    ip(1, WORLD, b"\x08\0" + bytes(6)), ip(1, WORLD, b"\3\3" + bytes(40)), ip(253, WORLD, bytes(8)), ip(17, RELAY, data(64), frag=0x2000), ip(41, WORLD, bytes(40)), udp(WORLD, 123, 123, bytes(48)), udp(WORLD, 40000, 5353, bytes(20)),
    # "Nobody is at this port" to a VPN server: only about its own packets of the tunnel, and only that sentence
    closed(WORLD, udp(NAS, 51820, 5555, data(100), src=WORLD)), closed(RELAY, udp(NAS, 51820, 5555, data(100), src=RELAY), code=1), closed(RELAY, udp(NAS, 80, 5555, data(100), src=RELAY)),
    closed(RELAY, udp(NAS, 51820, 5555, data(100), src=WORLD)), closed(RELAY, udp(NAS, 51820, 5555, b"readable text, more than sixteen", src=RELAY)), closed(RELAY, b""),
]


class Judge(unittest.TestCase):
    def test_good(self):
        for p in GOOD:
            self.assertTrue(wire.judge(p)[1], wire.judge(p))

    def test_leaks(self):
        for p in LEAKS:
            self.assertFalse(wire.judge(p)[1], wire.judge(p))

    def test_at_home(self):
        for p in (tcp(PC, 5, 80), tcp(ROUTER, 5, 80), udp(PC, 5, 53, dns("x.example")), udp("239.255.255.250", 5, 1900, b"x"), udp("255.255.255.255", 5, 67, b"x"), tcp("127.0.0.1", 5, 80), tcp("10.1.2.3", 5, 80), ip(253, WORLD, b""), ip(1, WORLD, b"\x08\0" + bytes(6)), ip(1, PC, b"\5\0" + bytes(40))):
            self.assertTrue(wire.at_home(wire.judge(p)[0]), wire.judge(p))
        for p in (tcp(WORLD, 5, 80), udp(WORLD, 5, 53, b"x"), udp(ROUTER, 5, 53, dns("x.example")), tcp(ROUTER, 5, 53), udp("9.9.9.9", 5, 51413, b"x"), ip(1, WORLD, b"\3\3" + bytes(40))):
            self.assertFalse(wire.at_home(wire.judge(p)[0]), wire.judge(p))
        self.assertTrue(wire.at_home("name of the NAS, with 'LEAKTEST' in it"))

    def test_files(self):
        """Whole recordings: IPv6, foreign frames, marks inside of something good, and what is there twice counts once"""
        import os
        import tempfile
        mac, other = bytes.fromhex("525400123456"), bytes(6)
        frames = [other + mac + b"\x08\0" + GOOD[0], other + mac + b"\x86\xdd" + bytes(40), mac + other + b"\x08\0" + LEAKS[0], other + mac + b"\x08\0" + udp(RELAY, 5, 51820, data(16) + b"BitTorrent protocol" + bytes(13))]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.pcap")
            with open(p, "wb") as f:
                f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 65536, 1))
                for x in frames:
                    f.write(struct.pack("<IIII", 1, 0, len(x), len(x)) + x)
                f.write(b"\1\0")  # half a frame, QEMU is writing it just now
            c = wire.Cable("52:54:00:12:34:56")
            c.add(p)
            kinds, bad = c.new()
            self.assertEqual((sum(kinds.values()), sum(bad.values())), (3, 2), (kinds, bad))
            self.assertEqual(sum(c.new()[0].values()), 0)
            wire.MARKS.append(b"\xe1\x28\xa1\xff")  # the number of a torrent is no text
            try:
                c.add(p + "2")
                with open(p, "rb") as a, open(p + "2", "wb") as b:
                    f = other + mac + b"\x08\0" + udp(RELAY, 5, 51820, data(16) + wire.MARKS[-1] + bytes(12))
                    b.write(a.read(24) + struct.pack("<IIII", 1, 0, len(f), len(f)) + f)
                self.assertEqual(list(c.new()[1]), ["the tunnel, with 'e128a1ff' in it"])
            finally:
                wire.MARKS.pop()


if __name__ == "__main__":
    unittest.main()
