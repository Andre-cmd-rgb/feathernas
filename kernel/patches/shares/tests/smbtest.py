# SPDX-License-Identifier: GPL-2.0-only
"""Small helpers for the tests: a raw SMB3 client, smbclient, and a root shell on the test machine."""

import os
import socket
import struct
import subprocess
import threading
import time

from impacket import smb3
from impacket.smb3 import SessionError

HOST = os.environ.get("SMB_HOST", "127.0.0.1")
PORT = int(os.environ.get("SMB_PORT", "14450"))
SHELL = int(os.environ.get("SHELL_PORT", PORT + 1))
BIN = "Recycle bin"
PEOPLE = ("anna", "marc")

# Desired access, share access, options, dispositions, information classes
READ, WRITE, DELETE, ATTRS = 0x120089, 0x120116, 0x10000, 0x80
SHARE_ALL = 7
DIRECTORY, NOT_DIRECTORY, DELETE_ON_CLOSE = 0x1, 0x40, 0x1000
SUPERSEDE, OPEN, CREATE, OPEN_IF, OVERWRITE, OVERWRITE_IF = range(6)
I_RENAME, I_LINK, I_DISPOSITION = 10, 11, 13

ERRORS = {
    0xC0000022: "ACCESS_DENIED", 0xC0000034: "NOT_FOUND", 0xC0000033: "NAME_INVALID",
    0xC000003A: "PATH_NOT_FOUND", 0xC0000035: "COLLISION", 0xC0000043: "SHARING_VIOLATION",
    0xC0000056: "DELETE_PENDING", 0xC000007F: "DISK_FULL", 0xC0000101: "NOT_EMPTY",
    0xC00000CC: "BAD_SHARE", 0xC000000D: "INVALID_PARAMETER", 0xC00000BA: "IS_DIRECTORY",
    0xC0000121: "CANNOT_DELETE", 0xC0000128: "FILE_CLOSED", 0xC0000008: "INVALID_HANDLE",
    0xC000006D: "LOGON_FAILURE", 0xC0000103: "NOT_A_DIRECTORY", 0xC00000D4: "OTHER_DEVICE",
}


class SmbError(Exception):
    def __init__(self, code):
        self.name = ERRORS.get(code & 0xFFFFFFFF, hex(code & 0xFFFFFFFF))
        super().__init__(self.name)


def smb(fn):
    """Turn the library's errors into SmbError with a readable name."""
    def call(*a, **k):
        try:
            return fn(*a, **k)
        except SessionError as e:
            raise SmbError(e.get_error_code()) from None
    return call


class Client:
    def __init__(self, user, password=None, timeout=120, dialect=None):
        self.user = user
        self.c = smb3.SMB3(HOST, HOST, sess_port=PORT, timeout=timeout, preferredDialect=dialect)
        smb(self.c.login)(user, password if password is not None else "secret-" + user)
        # The library trips over its own lease table. lease_folder() asks for one by itself
        self.c._Connection["SupportsDirectoryLeasing"] = False
        self.trees = {}

    def tree(self, share):
        if share not in self.trees:
            self.trees[share] = smb(self.c.connectTree)(share)
        return self.trees[share]

    @smb
    def open(self, share, name, access=READ | WRITE | DELETE, disposition=OPEN, options=0,
             sharing=SHARE_ALL):
        tree = self.tree(share)
        fid = self.c.create(tree, name.replace("/", "\\"), access, sharing, options, disposition, 0)
        return tree, fid

    @smb
    def close(self, h):
        self.c.close(*h)

    @smb
    def info(self, h, cls, blob):
        self.c.setInfo(*h, inputBlob=blob, fileInfoClass=cls)

    def mark(self, h, on=True):
        self.info(h, I_DISPOSITION, struct.pack("B", on))

    def _name(self, h, cls, new, replace):
        n = new.replace("/", "\\").encode("utf-16le")
        self.info(h, cls, struct.pack("<B7xQI", replace, 0, len(n)) + n)

    def rename_handle(self, h, new, replace=False):
        self._name(h, I_RENAME, new, replace)

    def link_handle(self, h, new, replace=False):
        self._name(h, I_LINK, new, replace)

    @smb
    def pread(self, h, n=65536):
        try:
            return self.c.read(*h, 0, n)
        except SessionError as e:
            if e.get_error_code() & 0xFFFFFFFF == 0xC0000011:  # end of file
                return b""
            raise

    @smb
    def pwrite(self, h, data):
        self.c.write(*h, data, 0, len(data))

    def lease_folder(self, share, name, state=3, options=DIRECTORY, sharing=SHARE_ALL):
        """Open a folder with a directory lease. Returns tree, file id and the granted state"""
        data = os.urandom(16) + struct.pack("<IIQ", state, 0, 0) + bytes(16) + struct.pack("<HH", 1, 0)
        head = struct.pack("<IHHHHI", 0, 16, 4, 0, 24, len(data)) + b"RqLs" + bytes(4) + data
        tree = self.tree(share)
        req = smb3.SMB2Create()
        path = name.replace("/", "\\").encode("utf-16le")
        pad = -len(path) % 8
        req["RequestedOplockLevel"] = 0xFF
        req["DesiredAccess"], req["ShareAccess"], req["CreateOptions"] = READ, sharing, options
        req["CreateDisposition"], req["ImpersonationLevel"], req["FileAttributes"] = OPEN, 2, 0
        req["NameLength"], req["NameOffset"] = len(path), 120
        req["CreateContextsOffset"], req["CreateContextsLength"] = 120 + len(path) + pad, len(head)
        req["Buffer"] = path + bytes(pad) + head
        p = self.c.SMB_PACKET()
        p["Command"], p["TreeID"], p["Data"] = smb3.SMB2_CREATE, tree, req
        ans = self.c.recvSMB(self.c.sendSMB(p))
        if ans["Status"]:
            raise SmbError(ans["Status"])
        rsp = smb3.SMB2Create_Response(ans["Data"])
        at = ans["Data"].find(b"RqLs")
        state = struct.unpack_from("<I", ans["Data"], at + 8 + 16)[0] if at >= 0 else 0
        return tree, rsp["FileID"].getData(), state

    def close_folder(self, h):
        """Close what lease_folder() has opened"""
        p = self.c.SMB_PACKET()
        p["Command"], p["TreeID"], p["Data"] = smb3.SMB2_CLOSE, h[0], struct.pack("<HHI", 24, 0, 0) + h[1]
        ans = self.c.recvSMB(self.c.sendSMB(p))
        if ans["Status"]:
            raise SmbError(ans["Status"])

    def answer_lease_breaks(self, seconds=10):
        """Wait for one lease break in the background and accept it"""
        got = []

        def wait():
            sock = self.c.get_socket()
            sock.settimeout(seconds)
            try:
                size = struct.unpack(">I", sock.recv(4, socket.MSG_WAITALL))[0]
                msg = sock.recv(size, socket.MSG_WAITALL)
            except OSError:
                return
            body = msg[64:]
            if struct.unpack_from("<H", msg, 12)[0] != 0x12 or struct.unpack_from("<H", body)[0] != 44:
                got.append(False)
                return
            flags, key, now, new = struct.unpack_from("<I16sII", body, 4)
            got.append(True)
            if flags & 1:
                p = self.c.SMB_PACKET()
                p["Command"], p["TreeID"] = 0x12, next(iter(self.trees.values()))
                p["Data"] = struct.pack("<HHI16sIQ", 36, 0, 0, key, new, 0)
                self.c.recvSMB(self.c.sendSMB(p))

        t = threading.Thread(target=wait)
        t.start()
        return lambda: (t.join(), got == [True])[1]

    def cached_file(self, share, name, state=7, sharing=SHARE_ALL, slow=0, in_use=False):
        """What Windows does after a program has closed a file: keep it open, close it when asked.

        Returns a function that waits for the end and gives the lease breaks, like ["7>3", "3>1"].
        in_use: a program still has it open, so only answer"""
        h = self.lease_folder(share, name, state, NOT_DIRECTORY, sharing)
        assert h[2] == state, f"lease state {h[2]}"
        got = []

        def wait():
            sock = self.c.get_socket()
            sock.settimeout(4)
            while True:
                try:
                    size = struct.unpack(">I", sock.recv(4, socket.MSG_WAITALL))[0]
                    msg = sock.recv(size, socket.MSG_WAITALL)
                except (OSError, struct.error):
                    return
                if struct.unpack_from("<H", msg, 12)[0] != 0x12 or struct.unpack_from("<H", msg, 64)[0] != 44:
                    continue
                flags, key, now, new = struct.unpack_from("<I16sII", msg, 68)
                got.append(f"{now}>{new}")
                time.sleep(slow)
                if not new & 2 and not in_use:
                    self.close_folder(h)
                    return
                if flags & 1:
                    p = self.c.SMB_PACKET()
                    p["Command"], p["TreeID"] = 0x12, h[0]
                    p["Data"] = struct.pack("<HHI16sIQ", 36, 0, 0, key, new, 0)
                    self.c.sendSMB(p)  # the next break can come before the answer, so read on here

        t = threading.Thread(target=wait)
        t.start()
        return lambda: (t.join(), got)[1]

    def record(self):
        """From now on, note the header of each answer: status, flags, message id, async id"""
        seen, session, recv_smb = [], self.c._NetBIOSSession, self.c.recvSMB
        recv = session.recv_packet

        def interim(*a, **k):  # not encrypted, and the library keeps it to itself
            p = recv(*a, **k)
            msg = p.get_trailer()
            if msg[0] == 0xFE and struct.unpack_from("<I", msg, 8)[0] == 0x103:
                seen.append(struct.unpack_from("<I4xI4xQQ", msg, 8))
            return p

        def final(*a, **k):
            p = recv_smb(*a, **k)
            seen.append((p["Status"], p["Flags"], p["MessageID"], p["Reserved"] | p["TreeID"] << 32))
            return p

        session.recv_packet, self.c.recvSMB = interim, final
        return seen

    # Whole operations
    def write(self, share, name, data, disposition=OVERWRITE_IF):
        h = self.open(share, name, READ | WRITE, disposition, NOT_DIRECTORY)
        try:
            self.pwrite(h, data)
        finally:
            self.close(h)

    def read(self, share, name):
        h = self.open(share, name, READ)
        try:
            return self.pread(h)
        finally:
            self.close(h)

    def mkdir(self, share, name):
        self.close(self.open(share, name, READ, CREATE, DIRECTORY))

    def delete(self, share, name, on_close=False, options=0):
        if on_close:
            self.close(self.open(share, name, DELETE | ATTRS, OPEN, options | DELETE_ON_CLOSE))
            return
        h = self.open(share, name, DELETE | ATTRS, OPEN, options)
        try:
            self.mark(h)
        finally:
            self.close(h)

    def rename(self, share, old, new, replace=False):
        h = self.open(share, old, DELETE | ATTRS)
        try:
            self.rename_handle(h, new, replace)
        finally:
            self.close(h)


def smbclient(user, share, *commands):
    """Run smbclient and return (exit code, output)."""
    p = subprocess.run(["smbclient", f"//{HOST}/{share}", "-p", str(PORT), "-U", f"{user}%secret-{user}",
                        "-m", "SMB3", "-c", "; ".join(commands)], capture_output=True, text=True, timeout=600)
    return p.returncode, p.stdout + p.stderr


def srv(command, check=True, timeout=600):
    """Run a command as root on the test machine and return its output."""
    s = socket.create_connection((HOST, SHELL), timeout=timeout)
    s.sendall(b"{\n" + command.encode() + b"\n} 2>&1; echo \"exit=$?\"; exit\n")
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    s.close()
    text, _, code = out.decode(errors="surrogateescape").rpartition("exit=")
    if check and code.strip() != "0":
        raise RuntimeError(f"{command!r} failed on the test machine: {text}")
    return text


def q(s):
    return "'" + s.replace("'", "'\''") + "'"


def kernel_problems():
    """Lines of the kernel log that must never appear."""
    bad = ("BUG:", "WARNING:", "KASAN", "possible circular", "possible recursive", "inconsistent lock",
           "suspicious RCU", "blocked for more than", "Oops", "Unable to handle", "Call Trace", "still has locks",
           "list_add corruption", "list_del corruption", "refcount_t", "Object already free", "Poison overwritten",
           "Kernel panic", "sleeping function called", "UBSAN")
    return [l for l in srv("dmesg").splitlines() if any(b in l for b in bad)]
