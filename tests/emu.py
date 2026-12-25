# SPDX-License-Identifier: GPL-2.0-or-later
"""The emulated NAS: disks, boot loader, board controller, network neighbour and QEMU itself.

Runs without root. Nothing leaves the emulator: QEMU's user network only passes our own connections in
(restrict=on), and the other computers on the cable are raw Ethernet frames made in this file. In
particular the address 169.254.100.100 of the emulated NAS is never contacted through the real network.
"""
import gzip
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(HERE, "..", "boot", "tests"))
import flash_model  # noqa: E402  what U-Boot starts if our system is in the flash memory
import mkflash  # noqa: E402
import uboot_emu  # noqa: E402  only for its made-up settings of U-Boot
SLOW = float(os.environ.get("SLOW", "1"))  # all time limits times this, for a computer that is busy with other things


def layout():
    out = {}
    for line in open(os.path.join(HERE, "..", "boot", "layout.conf"), encoding="ascii"):
        line = line.split("#")[0].strip()
        if line:
            k, v = line.split("=", 1)
            v = v.strip('"')
            out[k] = int(v) if v.isdigit() else v
    return out


L = layout()
SECTOR = 512


# --- Images and disks ---

def split_uimage(data):
    """uImage -> (zImage, dtb): QEMU wants them separately."""
    magic, _, _, size = struct.unpack(">IIII", data[:16])
    assert magic == 0x27051956, "not a uImage"
    body = data[64:64 + size]
    start, end = struct.unpack("<II", body[0x28:0x30])
    return body[:end - start], body[end - start:]


MAC = "52:54:00:12:34:56"        # the NAS under test
OTHER_MAC = "52:54:00:99:99:99"  # another featherNAS


def mark(mac=MAC):
    """What a NAS with this network port writes on its settings."""
    return hashlib.sha256(f"featherNAS settings {mac}\n".encode()).hexdigest()[:32]


def settings_block(files, number=1, owner=None):
    """files: {path: (content, mode)}. owner: the mark, None as in version 2026.12.24.4"""
    buf = io.BytesIO()
    # Without the time of now: the same files on both disks are the same block, as after an installation
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as z, tarfile.open(fileobj=z, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for path, (content, mode) in files.items():
            i = tarfile.TarInfo(path)
            i.size, i.mode = len(content), mode
            t.addfile(i, io.BytesIO(content))
    body = buf.getvalue()
    head = f"FEATHER1 {number} {len(body)} {hashlib.sha256(body).hexdigest()}{' ' + owner if owner else ''}\n".encode()
    return head.ljust(SECTOR, b"\0") + body


def read_blocks(*blocks):
    """The complete settings blocks, the newest last: [(number, mark or None, {path: content}), ...]"""
    out = []
    for raw in blocks:
        m = re.match(rb"FEATHER1 (\d+) (\d+) ([0-9a-f]{64})(?: ([0-9a-f]+))?\n", raw)
        body = raw[SECTOR:SECTOR + int(m.group(2))] if m else b""
        if not m or hashlib.sha256(body).hexdigest().encode() != m.group(3):
            continue
        with tarfile.open(fileobj=io.BytesIO(body)) as t:
            files = {i.name.removeprefix("./"): t.extractfile(i).read() for i in t if i.isfile()}
        out.append((int(m.group(1)), m.group(4).decode() if m.group(4) else None, files))
    return sorted(out, key=lambda b: b[0])


class Disk:
    def __init__(self, path, size=3 << 30):
        self.path = path
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.truncate(size)

    def read(self, lba, count):
        with open(self.path, "rb") as f:
            f.seek(lba * SECTOR)
            return f.read(count * SECTOR)

    def write(self, lba, data):
        with open(self.path, "r+b") as f:
            f.seek(lba * SECTOR)
            f.write(data)

    def digest(self):
        """Hash of the content. Holes and zeros count the same and are skipped quickly."""
        h = hashlib.sha256()
        step = 1 << 20
        with open(self.path, "rb") as f:
            end = f.seek(0, 2)
            pos = 0
            while pos < end:
                try:
                    pos = os.lseek(f.fileno(), pos, os.SEEK_DATA) // step * step
                except OSError:
                    break
                f.seek(pos)
                b = f.read(step)
                if b.count(0) != len(b):
                    h.update(struct.pack("<Q", pos) + b)
                pos += step
        return h.hexdigest()

    # Boot area, see boot/layout.conf
    def make_area(self, image=None, slot="a", settings=None, confirmed=False):
        """As boot/qts/write-boot-area.sh leaves it: inside QNAP's swap partition, on a disk that QTS uses."""
        a = L["AREA_LBA"]
        end = os.path.getsize(self.path) // SECTOR
        subprocess.run(["sfdisk", "-q", "--no-reread", self.path], check=True, text=True, env=dict(os.environ, PATH=os.environ["PATH"] + ":/usr/sbin:/sbin"),
                       input=f"label: dos\n40,1060256,fd\n1060296,1060284,fd\n2120580,{end - 2120580 - 1100000},fd\n{end - 1000000},900000,fd\n")
        self.write(a + L["HEAD"], (L["AREA_MAGIC"] + "\n").encode().ljust(SECTOR, b"\0"))
        if image:
            self.write(a + L["SLOT_" + slot], image)
            self.flag(slot, "FN1+")
        if confirmed:  # in use for a while
            self.write(a + L["INFO_" + slot], b"confirmed=1\nfails=0\n".ljust(SECTOR, b"\0"))
        if settings:
            self.write(a + L["SETTINGS_1"], settings)

    def settings(self):
        return read_blocks(*(self.read(L["AREA_LBA"] + L["SETTINGS_" + s], L["SETTINGS_SECTORS"]) for s in "01"))

    def has_area(self):
        return self.read(L["AREA_LBA"] + L["HEAD"], 1).startswith(L["AREA_MAGIC"].encode())

    def flag(self, slot, word=None):
        lba = L["AREA_LBA"] + L["FLAG_" + slot]
        if word:
            self.write(lba, word.encode() * 128)
        return self.read(lba, 1)[:4].decode("latin1")

    def slot(self, slot):
        lba = L["AREA_LBA"] + L["SLOT_" + slot]
        head = self.read(lba, 1)
        size = struct.unpack(">I", head[12:16])[0] + 64
        return self.read(lba, (size + SECTOR - 1) // SECTOR)[:size]


def copy_file(a, b):
    """With its holes, which take no room and no time"""
    subprocess.run(["cp", "--sparse=always", "--reflink=auto", a, b], check=True)


def boot_loader(disks):
    """The same decisions as the U-Boot settings made by boot/pc/mkenv.py (boot/tests runs the real ones).
    First choice, then second choice, from either disk; marked as tried on both before the start.
    Returns slot, number of the disk, image. Nothing armed: arm again, and once more if a version was confirmed on this NAS, else QTS."""
    ours = [d for d in disks if d and d.has_area()]

    def choose():
        for armed, tried in (("FN1+", "FN1-"), ("FN2+", "FN2-")):
            for s in "ab":
                for d in ours:
                    image = d.slot(s) if d.flag(s) == armed else None
                    if image and zlib.crc32(image[64:]) == struct.unpack(">I", image[24:28])[0]:
                        for x in ours:
                            if x.flag(s) == armed:
                                x.flag(s, tried)
                        return s, ours.index(d), image
        return None
    found = choose()
    if not found:
        keep = {d.flag("keep") for d in ours}
        keep = "FNK+" in keep and "FNK-" not in keep
        for d in ours:
            for s in ("a", "b", "keep"):
                if d.flag(s) in ("FN1-", "FN2-", "FNK-"):
                    d.flag(s, d.flag(s)[:3] + "+")
        found = choose() if keep else None
    return found or (None, 0, None)


# --- The board controller (PIC) on the second serial port ---

class Pic(threading.Thread):
    NAMES = {0x30: "fan-stop", 0x31: "fan-silence", 0x32: "fan-low", 0x33: "fan-medium", 0x34: "fan-high", 0x35: "fan-full",
             0x41: "switch-off", 0x4d: "power-on", 0x4e: "power-1hz", 0x50: "beep-short", 0x51: "beep-long", 0x54: "status-red-2hz",
             0x55: "status-green-2hz", 0x56: "status-green", 0x57: "status-red", 0x5b: "status-red-1hz", 0x5c: "status-both-1hz",
             0x58: "status-both-2hz", 0x59: "status-off", 0x5a: "status-green-1hz",
             0x60: "usb-on", 0x61: "usb-8hz", 0x62: "usb-off", 0x67: "watchdog-off"}

    def __init__(self, path):
        super().__init__(daemon=True)
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(path)
        self.server.listen(1)
        self.log = []          # (time, name)
        self.temp = 38         # None = silent
        self.conn = None
        self.start()
        threading.Thread(target=self.report, daemon=True).start()

    def run(self):
        while True:
            try:
                self.conn, _ = self.server.accept()
                while data := self.conn.recv(64):
                    self.log += [(time.time(), self.NAMES.get(b, hex(b))) for b in data]
            except OSError:
                return

    def report(self):
        while True:
            time.sleep(3)
            if self.temp is not None:
                self.send(0x80 + self.temp)

    def send(self, byte):
        try:
            self.conn and self.conn.sendall(bytes([byte]))
        except OSError:
            pass

    def last(self, kind):
        return next((n for _, n in reversed(self.log) if n.startswith(kind)), None)

    def since(self, t):
        return [n for at, n in self.log if at >= t]


# --- A neighbour on the same cable, made of raw frames ---

def checksum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack(f">{len(b) // 2}H", b))
    while s >> 16:
        s = (s & 0xffff) + (s >> 16)
    return ~s & 0xffff


def ip4(a):
    return socket.inet_aton(a)


class Router:
    """A DHCP server on the cable. gives: its address for the NAS. knows: others that it confirms if the NAS asks for them.
    after: so many seconds pass before each answer. gateway, mask, seconds: what it says, right or not.
    refuses: it makes an offer, says no when the NAS takes it, and is silent from then on"""

    def __init__(self, gives, server, knows=(), after=0, gateway=None, mask="255.255.255.0", seconds=3600, refuses=False):
        self.gives, self.server, self.knows, self.after = gives, server, set(knows), after
        self.gateway, self.mask, self.seconds = gateway or server, mask, seconds
        self.refuses, self.silent = refuses, False

    def answer(self, kind, m, options):
        """The answer to a packet of the NAS, or None"""
        if self.silent or options.get(54, ip4(self.server)) != ip4(self.server):
            return None  # it has chosen another server
        wants = socket.inet_ntoa(options.get(50) or m[12:16])
        ip = wants if wants in self.knows else self.gives
        if self.refuses and kind == 3 and 54 not in options:
            return None  # a renewal that goes to everybody, not an answer to its offer
        self.silent = self.refuses and kind == 3
        if self.silent or kind == 3 and wants != ip:
            say, ip = 6, "0.0.0.0"  # "that address is not yours"
        else:
            say = 2 if kind == 1 else 5
        head = b"\x02\x01\x06\x00" + m[4:8] + bytes(8) + ip4(ip) + ip4(self.server) + bytes(4) + m[28:44] + bytes(192) + b"\x63\x82\x53\x63"
        head += bytes([53, 1, say, 54, 4]) + ip4(self.server)
        if say != 6:
            head += b"\x33\x04" + struct.pack(">I", self.seconds) + b"\x01\x04" + ip4(self.mask) + b"\x03\x04" + ip4(self.gateway) + b"\x06\x04" + ip4(self.server)
        return head + b"\xff"


class Neighbour(threading.Thread):
    """Answers ARP for the addresses it uses, can be a DHCP server, scans ports from any source."""
    MAC = b"\x52\x54\x00\xaa\xbb\xcc"

    def __init__(self, path):
        super().__init__(daemon=True)
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(path)
        self.server.listen(1)
        self.conn = None
        self.arp = {}                 # ip -> mac of the NAS
        self.mine = set()             # addresses we answer for
        self.lease = None             # address to give out and our own, None = no DHCP server
        self.routers = []             # more DHCP servers, see Router
        self.syn_ack, self.reset, self.udp = set(), set(), []
        self.discovers = 0
        self.open = {}                # half or fully open TCP connections: (our address, our port) -> their port
        self.keep_open = False
        self.clock = None             # answer DNS and NTP; the time is off by this many seconds
        self.lock = threading.Lock()
        self.start()

    def run(self):
        while True:
            try:
                self.conn, _ = self.server.accept()
                f = self.conn.makefile("rb")
                while head := f.read(4):
                    self.frame(f.read(struct.unpack(">I", head)[0]))
            except (OSError, struct.error, IndexError, TypeError):
                if self.server.fileno() < 0:
                    return

    def out(self, dst, proto, body):
        f = (dst + self.MAC + struct.pack(">H", proto) + body).ljust(60, b"\0")
        with self.lock:
            self.conn.sendall(struct.pack(">I", len(f)) + f)

    def frame(self, f):
        proto = struct.unpack(">H", f[12:14])[0]
        if f[6:12] == self.MAC:
            return
        if proto == 0x0806:
            op, smac, sip, tip = struct.unpack(">H", f[20:22])[0], f[22:28], socket.inet_ntoa(f[28:32]), socket.inet_ntoa(f[38:42])
            if sip != "0.0.0.0":
                self.arp[sip] = smac
            if op == 1 and tip in self.mine:
                self.out(smac, 0x0806, struct.pack(">HHBBH", 1, 0x0800, 6, 4, 2) + self.MAC + ip4(tip) + smac + ip4(sip))
        elif proto == 0x0800:
            ihl = (f[14] & 15) * 4
            total = struct.unpack(">H", f[16:18])[0]
            src, dst = socket.inet_ntoa(f[26:30]), socket.inet_ntoa(f[30:34])
            p = f[14 + ihl:14 + total]
            if f[23] == 6 and dst in self.mine:
                sport, dport, flags = struct.unpack(">H", p[:2])[0], struct.unpack(">H", p[2:4])[0], p[13]
                if flags & 0x12 == 0x12:
                    self.syn_ack.add((dst, sport))
                    if self.keep_open and (dst, dport) not in self.open:
                        self.open[(dst, dport)] = sport
                        seq, ack = struct.unpack(">II", p[4:12])
                        self.tcp(f[6:12], dst, dport, src, sport, ack, seq + 1 & 0xffffffff, 0x10)
                elif flags & 4:
                    self.reset.add((dst, sport))
            elif f[23] == 17:
                sport, dport = struct.unpack(">HH", p[:4])
                if dport == 67:
                    self.dhcp(p[8:], dst)
                elif self.clock is not None and dst in self.mine and dport in (53, 123):
                    self.serve(f[6:12], src, sport, dst, dport, p[8:])
                else:
                    self.udp.append((src, sport, dst, dport, p[8:]))

    def dhcp(self, m, to):
        options, rest = {}, m[m.index(b"\x63\x82\x53\x63") + 4:]
        while rest and rest[0] != 255:
            options[rest[0]] = rest[2:2 + rest[1]]
            rest = rest[2 + rest[1]:] if rest[0] else rest[1:]
        kind = options[53][0]
        self.discovers += kind == 1
        for r in ([Router(*self.lease)] if self.lease else []) + self.routers:
            # A renewal goes to one server only. It does not reach the one of another network
            reply = r.answer(kind, m, options) if kind in (1, 3) and to in ("255.255.255.255", r.server) else None
            if reply:
                self.mine.add(r.server)
                threading.Timer(r.after, self.say_dhcp, (r, reply)).start()

    def say_dhcp(self, r, reply):
        try:
            self.send_ip(b"\xff" * 6, r.server, "255.255.255.255", 17, struct.pack(">HHHH", 67, 68, 8 + len(reply), 0) + reply)
        except OSError:  # the NAS is gone
            pass

    def serve(self, mac, src, sport, dst, dport, m):
        if dport == 53:  # every name is this computer
            name = m[12:m.index(b"\0", 12) + 1]
            kind = m[12 + len(name):16 + len(name)]
            answer = b"\xc0\x0c\0\x01\0\x01\0\0\0\x3c\0\x04" + ip4(dst) if kind[:2] == b"\0\x01" else b""
            r = m[:2] + b"\x81\x80\0\x01" + (b"\0\x01" if answer else b"\0\0") + bytes(4) + name + kind + answer
        else:
            now = time.time() + self.clock + 2208988800
            stamp = struct.pack(">II", int(now), int(now % 1 * 2**32))
            r = b"\x24\x02\x06\xec" + bytes(4) + b"\0\0\0\x10" + b"TEST" + stamp + m[40:48] + stamp + stamp
        self.send_ip(mac, dst, src, 17, struct.pack(">HHHH", dport, sport, 8 + len(r), 0) + r)

    def send_ip(self, mac, src, dst, proto, body):
        h = struct.pack(">BBHHHBBH", 0x45, 0, 20 + len(body), 1, 0, 64, proto, 0) + ip4(src) + ip4(dst)
        h = h[:10] + struct.pack(">H", checksum(h)) + h[12:]
        self.out(mac, 0x0800, h + body)

    def tcp(self, mac, src, sport, dst, dport, seq, ack, flags):
        t = struct.pack(">HHIIBBHHH", sport, dport, seq, ack, 0x50, flags, 1024, 0, 0)
        t = t[:16] + struct.pack(">H", checksum(ip4(src) + ip4(dst) + struct.pack(">BBH", 0, 6, len(t)) + t)) + t[18:]
        self.send_ip(mac, src, dst, 6, t)

    def connect_silently(self, target, src, port, count, first=30000):
        """Opens connections and says nothing on them, like a broken device."""
        self.mine.add(src)
        self.keep_open = True
        for i in range(count):
            self.tcp(self.arp[target], src, first + i, target, port, 5000 + i, 0, 2)
            time.sleep(0.05)
        time.sleep(3)
        return len(self.open)

    def who_has(self, ip, src, wait=3):
        self.mine.add(src)
        self.arp.pop(ip, None)
        for _ in range(wait * 2):
            self.out(b"\xff" * 6, 0x0806, struct.pack(">HHBBH", 1, 0x0800, 6, 4, 1) + self.MAC + ip4(src) + bytes(6) + ip4(ip))
            time.sleep(0.5)
            if ip in self.arp:
                return True
        return False

    def scan(self, target, src, ports, mac=None):
        """TCP ports that answer with SYN+ACK, sent from the address src (which may be a foreign one)."""
        self.mine.add(src)
        mac = mac or self.arp[target]
        self.syn_ack = set()
        for round_ in range(2):
            for i, port in enumerate(ports):
                if (src, port) in self.syn_ack:
                    continue
                t = struct.pack(">HHIIBBHHH", 40000 + round_, port, 1000 + i, 0, 0x50, 2, 1024, 0, 0)
                pseudo = ip4(src) + ip4(target) + struct.pack(">BBH", 0, 6, len(t))
                t = t[:16] + struct.pack(">H", checksum(pseudo + t)) + t[18:]
                self.send_ip(mac, src, target, 6, t)
                if i % 64 == 63:
                    time.sleep(0.02)
            time.sleep(2)
        return sorted(p for s, p in self.syn_ack if s == src)

    def ask_udp(self, src, sport, dst, dport, data, match, wait=4, mac=None):
        """Sends a datagram, returns the first answer that contains match, or all of them if it is a tuple."""
        match = match if isinstance(match, tuple) else (match,)
        self.mine.add(src)
        first = int(dst.split(".")[0])
        if 224 <= first < 240:
            b = ip4(dst)
            mac = bytes([1, 0, 0x5e, b[1] & 0x7f, b[2], b[3]])
        for _ in range(3):
            start = len(self.udp)
            self.send_ip(mac or self.arp[dst], src, dst, 17, struct.pack(">HHHH", sport, dport, 8 + len(data), 0) + data)
            end = time.time() + wait
            while time.time() < end:
                for a in self.udp[start:]:
                    if a[1] == dport and all(x in a[4] for x in match):
                        return a
                time.sleep(0.1)
        return None


# --- QEMU ---

_next_port = itertools.count(os.getpid() * 101)


def free_port():
    """Several test programs run at the same time, so each looks at another place, and never gives out the same one twice in a row.
    Below 32768: above that, the kernel takes them for connections that go out"""
    while True:
        port = 10000 + next(_next_port) % 22000
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                pass


class Nas:
    """One emulated NAS. Disks and flash stay between starts, like on the real one."""

    def __init__(self, work, key, memory=256):
        self.work, self.key, self.memory = work, key, memory
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        self.flash = os.path.join(work, "flash.img")
        with open(self.flash, "wb") as f:  # the first 16 MB are like the chip of the NAS, on which QNAP's files are
            f.truncate(64 << 20)
            f.write(flash_model.uboot())  # nothing runs it, but flash-ctl looks at its checksum
            f.seek(mkflash.ENV)
            f.write(uboot_emu.env_block(uboot_emu.STOCK_ENV))
        self.pulled = True
        self.mark = b""  # the 16 bytes of memory that U-Boot and our system tell each other something with. Gone without power
        self.proc = None
        self.starts = 0
        self.usb = []
        self.odd = []
        self.console_path = None

    def chip(self, at=0, size=mkflash.SIZE):
        with open(self.flash, "rb") as f:
            f.seek(at)
            return f.read(size)

    def burn(self, at, data):
        with open(self.flash, "r+b") as f:
            f.seek(at)
            f.write(data)

    def install_flash(self, one, two=None):
        """Our system is in the flash memory, twice. The settings of our system stay as they are"""
        chip = bytearray(mkflash.build(self.chip(0, mkflash.ENV) + uboot_emu.env_block(uboot_emu.STOCK_ENV) + self.chip(mkflash.ENV + mkflash.BLOCK, mkflash.SIZE - mkflash.ENV - mkflash.BLOCK), one, two))
        chip[mkflash.SETTINGS:mkflash.CHOICE] = self.chip(mkflash.SETTINGS, mkflash.CHOICE - mkflash.SETTINGS)
        self.burn(0, bytes(chip))

    def flash_settings(self):
        """[(number, mark, files)] in the flash memory, the newest last"""
        both = self.chip(mkflash.SETTINGS, 512 << 10)
        return read_blocks(both[:64 << 10], both[256 << 10:320 << 10])

    def seed_flash(self, block):
        # Partition "settings", 512 KB: one block at its start, one at its middle
        self.burn(mkflash.SETTINGS, (b"\xff" * (256 << 10) + block).ljust(512 << 10, b"\xff"))  # number 1 lives in the second half

    def flash_loader(self):
        """What U-Boot does with the settings that are in the flash memory: "copy 1", "copy 2", "disk", "qts" or "nothing" """
        chip = self.chip()
        ours = [d for d in self.disks if d and d.has_area()]
        any_of = lambda *words: any(d.flag(s) in words for d in ours for s in "ab")
        keep = {d.flag("keep") for d in ours}
        again = "FNK+" in keep and "FNK-" not in keep and any_of("FN1-", "FN2-")
        what, self.mark = flash_model.starts(chip, self.mark, "armed" if any_of("FN1+", "FN2+") else "again" if again else "", flash_model.kind(chip))
        return what

    def start(self, image=None, slot="a", disks=(), settings="disk", dhcp=True, neighbour=True, nic=True, host=False, extra="", late=None, mac=MAC, odd=False, stay=False, frozen=None):
        """image: bytes of a uImage. None = let the boot loader choose from the disks.
        settings: "disk" = as in stage 1. "flash" = U-Boot looks into the flash memory first. If our system is not installed there yet, image
        goes there, twice; after that the flash memory decides what starts. Returns "copy 1", "copy 2", "QTS", "nothing" or the slot of a disk then.
        host: the NAS may reach servers on this computer at 10.0.2.2. Never together with a port scan: QEMU
        would take the frames of the neighbour for connections to the real network."""
        assert not (host and neighbour)
        # stay: a restart happens inside QEMU, so the RAM keeps its content. The place for the last messages of the
        # kernel is given on the command line here and by the device tree on the NAS (kernel/patches/fixes/0009)
        # frozen: goes on with the memory in this folder, see thaw(). The kernel and its command line are in there already
        # late: a disk that appears only when plug() is called. odd: the disks can misbehave, see fault(). {1: {...}}: from the start on
        self.starts += 1
        self.disks = list(disks)
        number = 0
        what = ""
        self.mark = b""
        if not self.pulled:
            try:
                with open(os.path.join(self.work, f"run{self.starts - 1}", "mark.after"), "rb") as f:
                    self.mark = f.read(16)
            except OSError:
                pass
        self.pulled = False
        if settings == "flash":
            assert not stay
            if image and not self.chip(mkflash.HEAD, 64).startswith(L["FLASH_MAGIC"].encode()):
                self.install_flash(image)
            what = self.flash_loader()
            if what in ("qts", "nothing"):
                return {"qts": "QTS"}.get(what, what)
            slot, image = what, None
            if what != "disk":
                at = mkflash.COPY[int(what[-1])]
                image = self.chip(at, struct.unpack(">I", self.chip(at + 12, 4))[0] + 64)
        if image is None:
            slot, number, image = boot_loader(self.disks)
            if image is None:
                return "QTS"
        self.slot_started = slot
        run = os.path.join(self.work, f"run{self.starts}")
        os.makedirs(run)
        for old in ("zImage", "board.dtb"):  # of the start before
            try:
                os.unlink(os.path.join(self.work, f"run{self.starts - 1}", old))
            except OSError:
                pass
        z, dtb = split_uimage(image)
        for name, data in (("zImage", z), ("board.dtb", dtb)):
            with open(os.path.join(run, name), "wb") as f:
                f.write(data)
        self.console_path = os.path.join(run, "console.log")
        self.pic = Pic(os.path.join(run, "pic.sock"))
        self.near = Neighbour(os.path.join(run, "net.sock")) if neighbour else None
        self.ports = {p: free_port() for p in (22, 80, 445)}
        started = f"feather.flash={what[-1]} " if what.startswith("copy") else f"feather.slot={slot} feather.disk={number} feather.settings=disk " if settings in ("disk", "flash") else ""
        # The names and places of the device tree of the NAS, see kernel/patches/fixes/0012
        cmdline = (f"console=ttyAMA0 panic=10 {started}feather.pic=/dev/ttyAMA1 "
                   '"mtdparts=34000000.flash:512k(U-Boot)ro,256k(U-Boot Config),1280k(NAS Config)ro,6656k(copy1),6656k(copy2),512k(settings),256k(choice),256k(head),-(rest)" ' + extra)
        if stay:
            top = (self.memory - 1) << 20
            cmdline += f" mem={self.memory - 1}M ramoops.mem_address={top} ramoops.mem_size={1 << 20} ramoops.record_size={128 << 10} ramoops.console_size={256 << 10}"
        else:  # Linux leaves the place of the mark alone. On the NAS the device tree says so
            cmdline += f" mem=63M@0 mem={self.memory - 64}M@64M"
        q = ["qemu-system-arm", "-M", "versatilepb", "-cpu", "arm926", "-m", str(self.memory), "-display", "none", *([] if stay else ["-action", "reboot=shutdown,shutdown=pause"]),  # see watch_qmp()
             "-kernel", f"{run}/zImage", "-dtb", f"{run}/board.dtb", "-append", cmdline,
             "-chardev", f"file,id=console,path={self.console_path},append=on", "-serial", "chardev:console", "-serial", f"unix:{run}/pic.sock",
             "-qmp", f"unix:{run}/qmp.sock,server=on,wait=off",
             "-drive", f"if=pflash,format=raw,file={self.flash}",
             "-nic", "none",  # else QEMU adds a card of its own, with a way to the real network
             "-device", "i6300esb", "-action", "watchdog=reset", "-device", "ich9-ahci,id=ahci"]
        for i, d in enumerate(self.disks):
            if d:
                drive, more = f"if=none,id=d{i},file={d.path},format=raw,cache=writeback,discard=unmap,detect-zeroes=unmap", ""
                if odd:
                    self.fault(i)
                    self.odd.append(subprocess.Popen([sys.executable, f"{HERE}/odd_disk.py", d.path, f"{run}/disk{i}.sock", f"{self.work}/fault{i}"]))
                    while not os.path.exists(f"{run}/disk{i}.sock"):
                        time.sleep(0.05)
                    drive = f"if=none,id=d{i},driver=raw,file.driver=nbd,file.server.type=unix,file.server.path={run}/disk{i}.sock,cache.writeback=on"
                    more = ",rerror=report,werror=report"
                q += ["-drive", drive, "-device", f"ide-hd,drive=d{i},bus=ahci.{i},serial=FEATHER{i},model=EMULATED-DISK,rotation_rate=7200{more}"]
        if not stay and not frozen:
            with open(f"{run}/mark", "wb") as f:
                f.write((self.mark or os.urandom(16)).ljust(16, b"\0"))
            q += ["-device", f"loader,file={run}/mark,addr={L['MARK_RAM']},force-raw=on"]
        if late:
            q += ["-device", "virtio-scsi-pci,id=late", "-drive", f"if=none,id=late0,file={late.path},format=raw,cache=writeback,discard=unmap,detect-zeroes=unmap"]
        if self.usb:
            q += ["-device", "pci-ohci,id=ohci"]
        for i, path in enumerate(self.usb):
            q += ["-drive", f"if=none,id=u{i},file={path},format=raw,readonly=on", "-device", f"usb-storage,drive=u{i},removable=on"]
        if nic:
            q += ["-device", f"virtio-net-pci,netdev=nic,mac={mac}", "-netdev", "hubport,id=nic,hubid=0"]
        if dhcp:
            fwd = ",".join(f"hostfwd=tcp:127.0.0.1:{h}-:{g}" for g, h in self.ports.items())
            q += ["-netdev", f"user,id=user,restrict={'off' if host else 'on'},{fwd}", "-netdev", "hubport,id=hub1,hubid=0,netdev=user"]
        if neighbour:
            q += ["-netdev", f"stream,id=near,server=off,addr.type=unix,addr.path={run}/net.sock", "-netdev", "hubport,id=hub2,hubid=0,netdev=near"]
        if frozen:
            shutil.copy(os.path.join(frozen, "console.log"), self.console_path)
            q += ["-incoming", f"file:{frozen}/memory"]
        self.began = time.time()
        self.events, self.answers = [], []
        self.proc = subprocess.Popen(q, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(f"{run}/qemu.log", "wb"))
        self.qmp = None
        threading.Thread(target=self.watch_qmp, args=(f"{run}/qmp.sock", self.proc), daemon=True).start()
        if isinstance(odd, dict):
            # With the kernel's first word, long before it looks for disks. Not earlier: QEMU itself reads the first sector
            # of each disk before it starts, and would wait for it
            self.wait(self.console, 60, 0.02)
            for i, what in odd.items():
                self.fault(i, **what)
        return slot

    def watch_qmp(self, path, proc):
        s = socket.socket(socket.AF_UNIX)
        for _ in range(100):
            try:
                s.connect(path)
                break
            except OSError:
                time.sleep(0.1)
        try:
            s.sendall(b'{"execute":"qmp_capabilities"}\n')
            if proc is self.proc:
                self.qmp = s
            for line in s.makefile():
                e = json.loads(line)
                if "return" in e and proc is self.proc:
                    self.answers.append(e["return"])
                if "event" in e and proc is self.proc:
                    self.events.append(e["event"])
                if e.get("event") == "SHUTDOWN":
                    # A restart keeps the memory. So the mark is there at the next start, unless kill() pulls the plug
                    to = os.path.join(os.path.dirname(path), "mark.after")
                    for c in ({"execute": "pmemsave", "arguments": {"val": L["MARK_RAM"], "size": 16, "filename": to}}, {"execute": "quit"}):
                        s.sendall((json.dumps(c) + "\n").encode())
        except (OSError, ValueError):
            pass

    def link(self, what, up):
        self.qmp.sendall((json.dumps({"execute": "set_link", "arguments": {"name": what, "up": up}}) + "\n").encode())

    def command(self, name, **args):
        self.qmp.sendall((json.dumps({"execute": name, "arguments": args}) + "\n").encode())

    def answer(self, name, key, seconds=20):
        """What QEMU says to a question whose answer has this key"""
        self.answers.clear()
        self.command(name)
        return self.wait(lambda: next((a for a in self.answers if isinstance(a, dict) and key in a), None), seconds, 0.02)

    def disk_access(self):
        """Reads and writes that reached each disk, counted by QEMU: [(reads, writes), ...]"""
        self.answers.clear()
        self.command("query-blockstats")
        r = self.wait(lambda: next((a for a in self.answers if isinstance(a, list)), None), 10, 0.1)
        s = {x.get("device", ""): x["stats"] for x in r or []}
        return [(s[k]["rd_operations"], s[k]["wr_operations"]) for k in sorted(s) if re.fullmatch(r"d\d", k)]

    def fault(self, i, **what):
        """What disk i does from now on, see odd_disk.py. Nothing = it works again."""
        p = f"{self.work}/fault{i}"
        with open(p + ".new", "w") as f:
            json.dump(what, f)
        os.rename(p + ".new", p)

    def plug(self):
        self.command("device_add", driver="scsi-hd", bus="late.0", drive="late0", id="latedisk", vendor="ATA", product="LATE-DISK", serial="LATE", rotation_rate=7200)

    def console(self):
        try:
            with open(self.console_path, "rb") as f:
                return f.read().decode("utf-8", "replace")
        except FileNotFoundError:  # QEMU has only just started
            return ""

    def alive(self):
        # QEMU cannot end while a disk is silent, but the reset has happened
        return self.proc and self.proc.poll() is None and not (self.odd and {"WATCHDOG", "RESET", "SHUTDOWN"} & set(self.events))

    def wait(self, what, seconds, step=1.0):
        """what: function. Returns its first true result, None after the time is over or QEMU has ended."""
        end = time.time() + seconds * SLOW
        while time.time() < end:
            r = what()
            if r:
                return r
            if not self.alive():
                return what() or None
            time.sleep(step)
        return None

    def ssh(self, command, seconds=60, data=None, check=False):
        r = subprocess.run(["ssh", "-i", self.key, "-p", str(self.ports[22]), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                            "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes", "root@127.0.0.1", command],
                           input=data, capture_output=True, timeout=seconds * SLOW)
        out = r.stdout.decode("utf-8", "replace").strip()
        if check and r.returncode:
            raise RuntimeError(f"{command!r} ended with {r.returncode}: {out} {r.stderr.decode('utf-8', 'replace').strip()}")
        self.code, self.err = r.returncode, r.stderr.decode("utf-8", "replace").strip()
        return out

    def sh(self, command, **k):
        return self.ssh(command, check=True, **k)

    def reachable(self, seconds=240):
        def ok():
            try:
                self.ssh("true", seconds=20)
                return self.code == 0
            except subprocess.TimeoutExpired:
                return False
        return self.wait(ok, seconds, 2)

    def healthy(self, seconds=300):
        """Seconds of the NAS's own clock from the start of the kernel to "ready"."""
        if not self.reachable(seconds):
            return None

        def ready():
            out = self.ssh("dmesg | grep 'ready after'; ls /run/feather")
            m = re.search(r"ready after (\d+) s", out)
            if m:
                return int(m.group(1))
            # Later, other messages push that line out of the log
            return {"healthy", "first-start"} & set(out.split()) and int(float(self.ssh("cut -d' ' -f1 /proc/uptime")))
        return self.wait(ready, seconds, 3)

    def ended(self, seconds=90):
        """Waits for a restart or power off. Returns "reset", "off" or None."""
        end = time.time() + seconds * SLOW
        while time.time() < end:
            if not self.alive():
                return "reset"
            if re.search(r"reboot: (Power down|System halted|Power off not available)", self.console()[-3000:]):
                self.kill()
                return "off"
            time.sleep(0.5)
        return None

    def reboot(self, seconds=90):
        self.ssh("reboot")
        return self.ended(seconds)

    # --- A running NAS, put aside and taken out again ---

    def freeze(self, to):
        """Puts the running NAS into the folder `to`: memory, flash, disks, and what the board controller and the neighbour know.
        It ends here. Every thaw() goes on from this moment, with copies of all of it. Not with odd disks or USB sticks."""
        assert not self.odd and not self.usb and self.near and self.disks
        os.makedirs(to)
        self.command("migrate-set-parameters", **{"max-bandwidth": 16 << 30})
        self.command("migrate", uri=f"file:{to}/memory")

        def state():
            r = self.answer("query-migrate", "status")
            return r and r["status"] in ("completed", "failed") and r
        r = self.wait(state, 120, 0.2)
        assert r and r["status"] == "completed", f"the memory could not be stored: {r}"
        now, near = time.time(), self.near
        know = {"starts": self.starts, "slot": self.slot_started, "disks": [os.path.basename(d.path) for d in self.disks],
                "lights": [(t - now, name) for t, name in self.pic.log], "temp": self.pic.temp,
                "near": {"arp": {k: v.hex() for k, v in near.arp.items()}, "mine": sorted(near.mine), "lease": near.lease, "clock": near.clock, "discovers": near.discovers}}
        self.kill()
        for name in ["flash.img", *know["disks"]]:
            copy_file(os.path.join(self.work, name), os.path.join(to, name))
        shutil.copy(self.console_path, os.path.join(to, "console.log"))
        with open(os.path.join(to, "know.json"), "w") as f:
            json.dump(know, f)

    @classmethod
    def thaw(cls, work, key, frozen, image):
        """A NAS that goes on where freeze() has stopped it"""
        with open(os.path.join(frozen, "know.json")) as f:
            know = json.load(f)
        n = cls(work, key)
        for name in ["flash.img", *know["disks"]]:
            copy_file(os.path.join(frozen, name), os.path.join(work, name))
        n.starts = know["starts"] - 1
        n.start(image=image, slot=know["slot"], disks=[Disk(os.path.join(work, d)) for d in know["disks"]], frozen=frozen)
        now = time.time()
        n.pic.log[:0] = [(now + t, name) for t, name in know["lights"]]
        n.pic.temp = know["temp"]
        near = know["near"]
        n.near.arp.update({k: bytes.fromhex(v) for k, v in near["arp"].items()})
        n.near.mine.update(near["mine"])
        n.near.lease, n.near.clock, n.near.discovers = near["lease"] and tuple(near["lease"]), near["clock"], near["discovers"]
        running = lambda: n.qmp and (n.answer("query-status", "status") or {}).get("status") == "running"
        assert n.wait(running, 60, 0.05), "it does not go on: " + open(os.path.join(work, f"run{n.starts}", "qemu.log"), errors="replace").read()[-600:]
        n.sh(f"date -u -s @{int(time.time())}")  # its clock stood still
        return n

    def kill(self):
        """Pulls the plug."""
        self.pulled = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        for p in self.odd:
            p.kill()
            p.wait()
        self.odd = []
        for x in (getattr(self, "pic", None), getattr(self, "near", None)):
            if x:
                x.server.close()

    def smb(self, commands, user="nas%geheim-12345", protection="sign", share="Files", seconds=300, version="SMB3_11"):
        r = subprocess.run(["smbclient", f"//127.0.0.1/{share}", "-p", str(self.ports[445]), "-U", user, f"--client-protection={protection}",
                            f"--option=client min protocol={version}", f"--option=client max protocol={version}", "-c", commands],
                           capture_output=True, timeout=seconds * SLOW, text=True, cwd=self.work)
        self.code = r.returncode
        return (r.stdout + r.stderr).strip()
