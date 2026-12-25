# SPDX-License-Identifier: GPL-2.0-or-later
"""The emulated NAS: disks, boot loader, board controller, network neighbour and QEMU itself.

Runs without root. Nothing leaves the emulator: QEMU's user network only passes our own connections in
(restrict=on), and the other computers on the cable are raw Ethernet frames made in this file. In
particular the address 169.254.100.100 of the emulated NAS is never contacted through the real network.
"""
import atexit
import hashlib
import io
import itertools
import json
import lzma
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
SLOW = float(os.environ.get("SLOW", "1"))  # all time limits times this, for a computer that is busy with other things
# Words on the command line of the kernel of every NAS that starts. The kernel hands words that it does not know to the first program as
# environment, and so to all scripts: GOOD_STEP and LOOK_WAIT, see "healthy" and "looking". tests.py says which test may have them, and the
# kernel of these comes unpacked. U-Boot on the NAS has none of them, and everybody else who uses this file gets a start as on the NAS
WAITS = ""
# An archive with files that the kernel puts over those of the image, see .github/scripts/overlay.py.
# A result with it says nothing about an image
OVERLAY = os.environ.get("OVERLAY")
SOCKETS = tempfile.mkdtemp(prefix="nas-")  # of the SSH connections. A short path: a socket may have 108 letters
atexit.register(shutil.rmtree, SOCKETS, True)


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


def unpacked(z, known={}):
    """The kernel out of a zImage, as an uImage that QEMU puts at its place in the memory. It is the same kernel, but the emulated processor
    needs 4 s to unpack it. None: it cannot be unpacked, then the emulated one shall say so"""
    name = hashlib.sha256(z).digest()
    if name not in known:
        known[name], at = None, z.find(b"\xfd7zXZ\0")
        while at >= 0 and not known[name]:  # the program that unpacks has the same sign in itself, so the first one may be the wrong one
            try:
                x = lzma.LZMADecompressor()
                kernel = x.decompress(z[at:])
                if x.eof:
                    head = lambda crc: struct.pack(">7I4B32s", 0x27051956, crc, 0, len(kernel), 0x8000, 0x8000, zlib.crc32(kernel), 5, 2, 2, 0, b"unpacked")
                    known[name] = head(zlib.crc32(head(0))) + kernel
            except lzma.LZMAError:
                pass
            at = z.find(b"\xfd7zXZ\0", at + 1)
    return known[name]


MAC = "52:54:00:12:34:56"        # the NAS under test
OTHER_MAC = "52:54:00:99:99:99"  # another featherNAS


def mark(mac=MAC):
    """What a NAS with this network port writes on its settings."""
    return hashlib.sha256(f"featherNAS settings {mac}\n".encode()).hexdigest()[:32]


def settings_block(files, number=1, owner=None):
    """files: {path: (content, mode)}. owner: the mark, None as in version 2026.12.24.4"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT) as t:
        for path, (content, mode) in files.items():
            i = tarfile.TarInfo(path)
            i.size, i.mode = len(content), mode
            t.addfile(i, io.BytesIO(content))
    body = buf.getvalue()
    head = f"FEATHER1 {number} {len(body)} {hashlib.sha256(body).hexdigest()}{' ' + owner if owner else ''}\n".encode()
    return head.ljust(SECTOR, b"\0") + body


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
        """The complete settings blocks, the newest last: [(number, mark or None, {path: content}), ...]"""
        out = []
        for s in "01":
            raw = self.read(L["AREA_LBA"] + L["SETTINGS_" + s], L["SETTINGS_SECTORS"])
            m = re.match(rb"FEATHER1 (\d+) (\d+) ([0-9a-f]{64})(?: ([0-9a-f]+))?\n", raw)
            body = raw[SECTOR:SECTOR + int(m.group(2))] if m else b""
            if not m or hashlib.sha256(body).hexdigest().encode() != m.group(3):
                continue
            with tarfile.open(fileobj=io.BytesIO(body)) as t:
                files = {i.name.removeprefix("./"): t.extractfile(i).read() for i in t if i.isfile()}
            out.append((int(m.group(1)), m.group(4).decode() if m.group(4) else None, files))
        return sorted(out, key=lambda b: b[0])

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
    Returns slot, number of the disk, image. Nothing armed: arm again for next time, start QTS."""
    ours = [d for d in disks if d and d.has_area()]
    for armed, tried in (("FN1+", "FN1-"), ("FN2+", "FN2-")):
        for s in "ab":
            for d in ours:
                image = d.slot(s) if d.flag(s) == armed else None
                if image and zlib.crc32(image[64:]) == struct.unpack(">I", image[24:28])[0]:
                    for x in ours:
                        if x.flag(s) == armed:
                            x.flag(s, tried)
                    return s, ours.index(d), image
    for d in ours:
        for s in "ab":
            if d.flag(s) in ("FN1-", "FN2-"):
                d.flag(s, d.flag(s)[:3] + "+")
    return None, 0, None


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
        self.lease = None             # address to give out, None = no DHCP server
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
                    self.dhcp(f[6:12], p[8:])
                elif self.clock is not None and dst in self.mine and dport in (53, 123):
                    self.serve(f[6:12], src, sport, dst, dport, p[8:])
                else:
                    self.udp.append((src, sport, dst, dport, p[8:]))

    def dhcp(self, mac, m):
        kind = m[m.index(b"\x63\x82\x53\x63") + 4:]
        kind = kind[kind.index(b"\x35\x01") + 2]
        self.discovers += kind == 1
        if not self.lease:
            return
        ip, server = self.lease
        self.mine.add(server)
        reply = (b"\x02\x01\x06\x00" + m[4:8] + bytes(8) + ip4(ip) + ip4(server) + bytes(4) + m[28:44] + bytes(192) + b"\x63\x82\x53\x63"
                 + bytes([53, 1, 2 if kind == 1 else 5]) + b"\x36\x04" + ip4(server) + b"\x33\x04\x00\x00\x0e\x10\x01\x04\xff\xff\xff\x00\x03\x04"
                 + ip4(server) + b"\x06\x04" + ip4(server) + b"\xff")
        self.send_ip(b"\xff" * 6, server, "255.255.255.255", 17, struct.pack(">HHHH", 67, 68, 8 + len(reply), 0) + reply)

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

    def connect_silently(self, target, src, port, count):
        """Opens connections and says nothing on them, like a broken device."""
        self.mine.add(src)
        self.keep_open = True
        for i in range(count):
            self.tcp(self.arp[target], src, 30000 + i, target, port, 5000 + i, 0, 2)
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
        """Sends a datagram, returns the first answer that contains match."""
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
                    if a[1] == dport and match in a[4]:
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


def says(port, word, seconds=1.5):
    """Does this port of the NAS say this first, without being asked? QEMU itself always takes the connection, also when nobody is there"""
    with socket.socket() as c:
        c.settimeout(seconds * SLOW)
        try:
            c.connect(("127.0.0.1", port))
            return c.recv(64).startswith(word)
        except OSError:
            return False


class Nas:
    """One emulated NAS. Disks and flash stay between starts, like on the real one."""

    def __init__(self, work, key, memory=256):
        self.work, self.key, self.memory = work, key, memory
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        self.flash = os.path.join(work, "flash.img")
        with open(self.flash, "wb") as f:
            f.truncate(64 << 20)
        self.proc = None
        self.starts = 0
        self.line = None
        self.usb = []
        self.odd = []
        self.console_path = None

    def seed_flash(self, block):
        # Partition "settings", 512 KB: one block at its start, one at its middle
        with open(self.flash, "r+b") as f:
            f.write(b"\xff" * (512 << 10))
            f.seek(256 << 10)
            f.write(block)  # number 1 lives in the second half

    def start(self, image=None, slot="a", disks=(), settings="disk", dhcp=True, neighbour=True, nic=True, host=False, extra="", late=None, mac=MAC, odd=False, stay=False, frozen=None):
        """image: bytes of a uImage. None = let the boot loader choose from the disks.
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
        if image is None:
            slot, number, image = boot_loader(self.disks)
            if image is None:
                return "QTS"
        self.slot_started = slot
        run = os.path.join(self.work, f"run{self.starts}")
        os.makedirs(run)
        for old in ("kernel", "board.dtb"):  # of the start before
            try:
                os.unlink(os.path.join(self.work, f"run{self.starts - 1}", old))
            except OSError:
                pass
        z, dtb = split_uimage(image)
        if WAITS and not frozen:
            z = unpacked(z) or z
        for name, data in (("kernel", z), ("board.dtb", dtb)):
            with open(os.path.join(run, name), "wb") as f:
                f.write(data)
        self.console_path = os.path.join(run, "console.log")
        self.pic = Pic(os.path.join(run, "pic.sock"))
        self.near = Neighbour(os.path.join(run, "net.sock")) if neighbour else None
        self.ports = {p: free_port() for p in (22, 80, 445)}
        where = "disk" if settings == "disk" else "mtd:settings"
        # Stage 2 (flash) has no slot on a disk
        started = f"feather.slot={slot} feather.disk={number} " if settings == "disk" else ""
        cmdline = (f"console=ttyAMA0 panic=10 {started}feather.settings={where} feather.pic=/dev/ttyAMA1 "
                   "mtdparts=34000000.flash:512k(settings),-(rest) " + f"{WAITS} {extra}")  # the last one of two equal words counts
        if stay:
            top = (self.memory - 1) << 20
            cmdline += f" mem={self.memory - 1}M ramoops.mem_address={top} ramoops.mem_size={1 << 20} ramoops.record_size={128 << 10} ramoops.console_size={256 << 10}"
        q = ["qemu-system-arm", "-M", "versatilepb", "-cpu", "arm926", "-m", str(self.memory), "-display", "none", *([] if stay else ["-no-reboot"]),
             "-kernel", f"{run}/kernel", "-dtb", f"{run}/board.dtb", "-append", cmdline,
             "-chardev", f"file,id=console,path={self.console_path},append=on", "-serial", "chardev:console", "-serial", f"unix:{run}/pic.sock",
             "-qmp", f"unix:{run}/qmp.sock,server=on,wait=off",
             "-drive", f"if=pflash,format=raw,file={self.flash}",
             "-nic", "none",  # else QEMU adds a card of its own, with a way to the real network
             "-device", "i6300esb", "-action", "watchdog=reset", "-device", "ich9-ahci,id=ahci",
             "-device", "virtio-rng-pci"]  # else SSH waits up to 10 s longer, until the kernel has collected enough for its random numbers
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
        if OVERLAY:
            q += ["-initrd", os.path.abspath(OVERLAY)]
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
        """Runs a command on the NAS. The connection stays for 15 s after the last command, and the next ones go through it: each new
        one costs the emulated processor a quarter of a second. Not longer, so that nobody is connected while a test only waits"""
        line = os.path.join(SOCKETS, f"{self.ports[22]}-{zlib.crc32(f'{self.work} {self.starts} {self.key}'.encode()):08x}")
        r = subprocess.run(["ssh", "-i", self.key, "-p", str(self.ports[22]), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                            "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=15", "-o", "BatchMode=yes",
                            "-o", "ControlMaster=auto", "-o", f"ControlPath={line}", "-o", "ControlPersist=15", "root@127.0.0.1", command],
                           input=data, capture_output=True, timeout=seconds * SLOW)
        self.line = line
        out = r.stdout.decode("utf-8", "replace").strip()
        if check and r.returncode:
            raise RuntimeError(f"{command!r} ended with {r.returncode}: {out} {r.stderr.decode('utf-8', 'replace').strip()}")
        self.code, self.err = r.returncode, r.stderr.decode("utf-8", "replace").strip()
        return out

    def sh(self, command, **k):
        return self.ssh(command, check=True, **k)

    def hang_up(self):
        """The next command makes a new connection. For a NAS that has got another address, or was started again in the same QEMU"""
        if self.line and os.path.exists(self.line):
            subprocess.run(["ssh", "-o", f"ControlPath={self.line}", "-O", "exit", "root@127.0.0.1"], capture_output=True, timeout=30)
        self.line = None

    def reachable(self, seconds=240):
        """Can somebody who comes now log in? Always with a new connection. Its first word is cheap, the login is not"""
        def ok():
            self.hang_up()
            if not says(self.ports[22], b"SSH-"):
                return False
            try:
                self.ssh("true", seconds=20)
                return self.code == 0
            except subprocess.TimeoutExpired:
                return False
        return self.wait(ok, seconds, 0.5)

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
        return self.wait(ready, seconds)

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
