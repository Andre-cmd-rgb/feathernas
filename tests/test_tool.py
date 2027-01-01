#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests feather-tool on the PC, compiled with the PC's own compiler: partition tables, update
signatures and the copy of USB sticks. Usage: test_tool.py MONOCYPHER_TAR [TEST]..."""
import base64
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "rootfs", "package", "feather-tools", "src")
work = tempfile.mkdtemp(prefix="feather-tool-")
tool = os.path.join(work, "tool")
os.environ["PATH"] += ":/usr/sbin:/sbin"


MARK = "user.feather-usb"
# Reading goes wrong as the variables say. FLIP=N: the Nth time that something is read back from the NAS, one bit is different.
# SLOW=1: files called "bad..." answer after a second, with an error. HIDE=2,3: the second and third time that a folder is listed, the
# file "shy" is not in the list, and nobody says so: this is how FAT shows a block that it cannot read
BAD_DISK = r"""
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
struct dirent *__real_readdir(DIR *dir);
struct dirent *__wrap_readdir(DIR *dir)
{
	static int met;
	char want[12];
	struct dirent *e = __real_readdir(dir);
	if (!e || !getenv("HIDE") || strcmp(e->d_name, "shy")) return e;
	snprintf(want, sizeof want, ",%d,", ++met);
	return strstr(getenv("HIDE"), want) ? __real_readdir(dir) : e;
}
int __real_fstatat(int fd, const char *name, struct stat *st, int flags);
int __wrap_fstatat(int fd, const char *name, struct stat *st, int flags)
{
	char link[40], path[4096] = "";
	snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
	// BROKEN=1: the file system of the NAS is damaged at the file "torn"
	if (getenv("BROKEN") && !strcmp(name, "torn") && readlink(link, path, sizeof path - 1) > 0 && strstr(path, "/Files")) return errno = EUCLEAN, -1;
	if (!strncmp(name, "lazy", 4)) sleep(2);
	return __real_fstatat(fd, name, st, flags);
}
ssize_t __real_pread(int fd, void *p, size_t n, off_t at);
ssize_t __wrap_pread(int fd, void *p, size_t n, off_t at)
{
	static int count;
	char link[40], path[4096] = "";
	snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
	if (readlink(link, path, sizeof path - 1) > 0 && getenv("SLOW") && strstr(path, "/bad")) return sleep(1), errno = EIO, -1;
	ssize_t r = __real_pread(fd, p, n, at);
	if (r > 0 && getenv("FLIP") && (fcntl(fd, F_GETFL) & O_ACCMODE) == O_RDWR && ++count == atoi(getenv("FLIP"))) ((char *)p)[r / 2] ^= 4;
	return r;
}
"""


PACKAGES = {"mkfs.vfat": "dosfstools", "mkfs.exfat": "exfatprogs", "mkntfs": "ntfs-3g", "mke2fs": "e2fsprogs", "sfdisk": "fdisk"}


def run(*a, **k):
    try:
        return subprocess.run(a, capture_output=True, text=True, **k)
    except FileNotFoundError:
        if a[0] not in PACKAGES:
            raise
        raise SystemExit(f"FAILED: {a[0]} is not on this computer. On Debian and Ubuntu it is in the package {PACKAGES[a[0]]}") from None


def build(tar):
    subprocess.run(["tar", "-C", work, "--strip-components=1", "-xf", tar], check=True)
    m = os.path.join(work, "src")
    uid = f"-DFILES_UID={os.getuid()}"
    # Only root may use the attribute of the NAS, and nobody waits half an hour for a bad stick here
    more = [f"-DIDENTITY=\"{MARK}\"", "-DPATIENCE=2", "-DFOLDERS=true"]
    bad = os.path.join(work, "bad.c")
    with open(bad, "w") as f:
        f.write(BAD_DISK)
    for out, wrap in ((tool, []), (tool + "-bad", [bad, "-Wl,--wrap=pread,--wrap=readdir,--wrap=fstatat"])):
        subprocess.run(["gcc", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra", "-Wno-format-truncation", "-Werror", "-std=gnu11", uid, *more, f"-I{m}", f"-I{m}/optional", "-o", out,
                        f"{SRC}/tool.c", f"{SRC}/usb.c", *wrap, f"{m}/monocypher.c", f"{m}/optional/monocypher-ed25519.c"], check=True)


def narrow():
    """The tool with numbers as large as on the NAS, 32 bit. None if the compiler cannot do that. Without its sanitizers: they need more packages"""
    out, m = tool + "-32", os.path.join(work, "src")
    if run("gcc", "-m32", "-xc", "-o", out, "-", input="#include <stdio.h>\nint main(void) { return puts(\"\") < 0; }").returncode or run(out).returncode:
        return None
    run("gcc", "-m32", "-O2", "-w", "-std=gnu11", "-D_FILE_OFFSET_BITS=64", "-D_TIME_BITS=64", f"-I{m}", f"-I{m}/optional", "-o", out,
        f"{SRC}/tool.c", f"{SRC}/usb.c", f"{m}/monocypher.c", f"{m}/optional/monocypher-ed25519.c", check=True)
    return out


def partitions():
    for size_gb, label in ((1000, "dos"), (2000, "dos"), (3000, "gpt"), (4000, "gpt"), (8000, "gpt")):
        p = os.path.join(work, "disk")
        sectors = size_gb * 10**9 // 512 // 8 * 8
        with open(p, "wb") as f:
            f.truncate(sectors * 512)
        # An older table of the other kind must be gone afterwards
        run("sfdisk", "-q", p, input=f"label: {'gpt' if label == 'dos' else 'dos'}\n,1G\n", check=True)
        s2, n2 = 2097152, (sectors - 409600 - 2097152) // 2048 * 2048
        x = run(tool, "partition", p, "1966080", "131072", str(s2), str(n2))
        assert x.returncode == 0, x.stderr
        j = json.loads(run("sfdisk", "-J", p, check=True).stdout)["partitiontable"]
        got = [(q["start"], q["size"]) for q in j["partitions"]]
        assert j["label"] == label and got == [(1966080, 131072), (s2, n2)], (size_gb, j)
        v = run("sfdisk", "--verify", p)
        assert v.returncode == 0 and "No errors detected" in v.stdout, v.stdout + v.stderr
        if label == "gpt":  # both copies must be good: destroy the first, the second must do
            with open(p, "r+b") as f:
                f.seek(512)
                f.write(bytes(512))
            j = json.loads(run("sfdisk", "-J", p).stdout)["partitiontable"]
            assert len(j["partitions"]) == 2, "backup table is not valid"
        else:
            with open(p, "rb") as f:
                f.seek(512)
                assert b"EFI PART" not in f.read(512)
    for bad in (("0", "10", "2048", "2048"), ("2048", "0", "4096", "10"), ("2048", "4096", "4096", "10"), ("2048", "10", "4096", str(1 << 40)), ("x", "y", "z", "w")):
        before = open(p, "rb").read(4096)
        assert run(tool, "partition", p, *bad).returncode != 0, bad
        assert before == open(p, "rb").read(4096), f"{bad} changed the disk"
    os.unlink(p)


def signatures():
    r = random.Random(5)
    image = os.path.join(work, "image")
    with open(image, "wb") as f:
        f.write(bytes(32) + b"feathernas-2027.01.03".ljust(32, b"\0") + r.randbytes(300001))
    sign = os.path.join(HERE, "..", "rootfs", "sign.sh")
    pub = run("bash", sign, "--new-key", f"{work}/key", check=True).stdout.strip()
    assert re.fullmatch("[0-9a-f]{64}", pub), pub
    open(f"{work}/pub", "w").write(pub + "\n")
    env = dict(os.environ, FEATHER_SIGNING_KEY=open(f"{work}/key").read())
    up = f"{work}/up"
    run("bash", sign, image, up, 'Fixes "quotes" \\ and\nlines ü ' + "x" * 300, env=env, check=True)
    x = run(tool, "verify", f"{work}/pub", up)
    assert x.returncode == 0 and x.stdout == "2027.01.03\n", x
    good = open(up, "rb").read()
    open(f"{work}/head", "wb").write(good[:512])
    x = run(tool, "header", f"{work}/pub", f"{work}/head")
    v, size, notes, release = x.stdout.splitlines()
    assert (v, int(size), release) == ("2027.01.03", os.path.getsize(image), "") and notes.startswith("Fixes quotes  and lines"), x
    json.loads(f'{{"n":"{notes}"}}')
    x = run(tool, "unpack", f"{work}/pub", up, f"{work}/pl")
    assert x.returncode == 0 and x.stdout == "2027.01.03\n", x
    assert open(f"{work}/pl", "rb").read() == open(image, "rb").read()
    assert run(tool, "unpack", f"{work}/pub", up, f"{work}/pl").returncode == 1, "overwrote an existing file"
    os.symlink("/dev/null", f"{work}/trap")
    assert run(tool, "unpack", f"{work}/pub", up, f"{work}/trap").returncode == 1, "followed a link"
    b = bytearray(good)
    b[-5] ^= 1
    open(f"{work}/bad", "wb").write(b)
    assert run(tool, "unpack", f"{work}/pub", f"{work}/bad", f"{work}/pl2").returncode == 1
    assert not os.path.exists(f"{work}/pl2"), "a bad image was left behind"
    text_end = good.index(b"\0")
    for _ in range(400):  # any changed bit before the zeros or in the image must be noticed
        b = bytearray(good)
        i = r.randrange(text_end) if r.random() < .7 else r.randrange(512, len(good))
        b[i] ^= 1 << r.randrange(8)
        open(up, "wb").write(b)
        x = run(tool, "verify", f"{work}/pub", up)
        assert x.returncode == 1, (i, x)
    for b in (b"", good[:100], good[:512], good[:-1], good + b"x", bytes(1024)):
        open(up, "wb").write(b)
        assert run(tool, "verify", f"{work}/pub", up).returncode == 1
    assert "SIGNING_KEY" in run("bash", sign, image, up).stderr
    # The name of a release, for people
    for name in ("v0.7", "v1.0.0", "v1.12.3", "v1.0.0-beta.1", "v100.100.100-beta.99"):
        run("bash", sign, image, f"{work}/r", "Something new", name, env=env, check=True)
        open(f"{work}/head", "wb").write(open(f"{work}/r", "rb").read(512))
        x = run(tool, "header", f"{work}/pub", f"{work}/head")
        assert x.returncode == 0 and x.stdout == f"2027.01.03\n{os.path.getsize(image)}\nSomething new\n{name}\n", x
        assert run(tool, "verify", f"{work}/pub", f"{work}/r").stdout == "2027.01.03\n"
        assert b"release=" + name.encode() in open(f"{work}/r", "rb").read(512)
    for name in ("0.7", "v0", "v0.7\nsignature=", 'v"7', "v1234.5", "v0.7-beta", "v0.7-beta.1", "v1.0.0-beta", "v1.0.0-beta.", "v1.0.0-beta.1.2", "v1.0.0-rc.1", "v1.0.0-beta.100", " v0.7"):
        x = run("bash", sign, image, f"{work}/r2", "x", name, env=env)
        assert x.returncode and not os.path.exists(f"{work}/r2"), (name, x)
    run("bash", sign, image, up, env=env, check=True)
    open(f"{work}/head", "wb").write(open(up, "rb").read(512))
    assert run(tool, "header", f"{work}/pub", f"{work}/head").stdout.split("\n")[3:] == ["", ""], "no name"
    # Several keys, one per line: the main one, a spare one, and neither of them
    spare = run("bash", sign, "--new-key", f"{work}/key2", check=True).stdout.strip()
    other = run("bash", sign, "--new-key", f"{work}/key3", check=True).stdout.strip()
    for k in ("key", "key2", "key3"):
        run("bash", sign, image, f"{work}/{k}.up", env=dict(env, FEATHER_SIGNING_KEY=open(f"{work}/{k}").read()), check=True)
    for text, good_ones in ((f"{pub}\n{spare}\n", ("key", "key2")), (f"{pub}\r\n{spare}", ("key", "key2")), (f"# spare\n\n{spare}\n", ("key2",)),
                            (f"{pub}{spare}\n", ()), (f"{pub[:63]}\n{other}x\n", ()), ("", ()), ("\n", ())):
        open(f"{work}/keys", "w", newline="").write(text)
        for k in ("key", "key2", "key3"):
            x = run(tool, "verify", f"{work}/keys", f"{work}/{k}.up")
            assert (x.returncode == 0) == (k in good_ones), (text, k, x)
            assert x.returncode == 0 or ("signature is wrong" if good_ones else "has no key") in x.stderr, (text, k, x)
    assert "has no key" in run(tool, "verify", f"{work}/no-such-file", f"{work}/key.up").stderr


class Sticks:
    """A folder of the NAS, and folders that are USB sticks"""

    def __init__(self, name):
        self.nas, self.status = f"{work}/{name}/nas/USB copies", f"{work}/{name}/status"
        self.dir = f"{work}/{name}"
        os.makedirs(f"{self.dir}/nas")

    def stick(self, name):
        os.makedirs(f"{self.dir}/{name}", exist_ok=True)
        return f"{self.dir}/{name}"

    def copy(self, *sticks, program=None, how="new", **env):
        """sticks: (folder, identity, name). -> what the page gets"""
        args = [x for folder, identity, name in sticks for x in (folder, identity, how, name)]
        x = run(program or tool, "copy", self.status, self.nas, *args, env=dict(os.environ, TZ="UTC0", **env))
        assert "Sanitizer" not in x.stderr and "runtime error" not in x.stderr, x.stderr
        j = json.load(open(self.status, encoding="utf-8"))
        assert (x.returncode == 0) == (j["state"] == "done") and (j["state"] != "done" or not (j["failed"] or j["message"])), (x, j)
        assert (j["state"] == "done") == (not j["message"]) and (j["state"] == "done" or j["message"].endswith(" Do not empty the stick yet.")), j
        return j

    def older(self, stick):
        """path -> content of everything in Older versions, without the date"""
        top = f"{self.nas}/{stick}/Older versions"
        return sorted((os.path.relpath(os.path.join(d, f), top).split("/", 1)[1], open(os.path.join(d, f), "rb").read()) for d, _, fs in os.walk(top) for f in fs)


def put(path, content, time=1_700_000_000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    os.utime(path, (time, time))


def counts(j):
    return tuple(j[k] for k in ("files", "changed", "same", "skipped", "failed"))


def copy():
    s = Sticks("copy")
    a, big = s.stick("a"), os.urandom((21 << 20) + 5)
    one = (a, "vfat 1234", "KINGSTON")
    put(f"{a}/deep/er/file", os.urandom(700000))
    put(f"{a}/deep/big", big)
    put(f"{a}/deep/chunk", os.urandom(1 << 20))
    put(f"{a}/empty", b"")
    put(f"{a}/zeros", bytes(3 << 20))
    os.makedirs(f"{a}/nothing in it")
    put(f"{a}/deep/System Volume Information/mine", b"only at the top it is not mine")
    put(f"{a}/System Volume Information/x", b"x")
    put(f"{a}/.Spotlight-V100/x", b"x")
    os.symlink("/etc/passwd", f"{a}/link")
    os.symlink("/etc", f"{a}/dirlink")
    os.mkfifo(f"{a}/pipe")
    j = s.copy(one)
    assert j["state"] == "done" and counts(j) == (6, 0, 0, 3, 0) and j["stick"] == "KINGSTON" and not j["message"], j
    assert j["bytes"] <= j["total"] + (1 << 20), j
    home = f"{s.nas}/KINGSTON"
    assert os.listdir(home) == ["Files"], os.listdir(home)
    assert run("diff", "-r", f"{a}/deep", f"{home}/Files/deep").returncode == 0
    assert sorted(os.listdir(f"{home}/Files")) == ["deep", "empty", "nothing in it", "zeros"]
    assert os.stat(f"{home}/Files/zeros").st_blocks == 0 and open(f"{home}/Files/zeros", "rb").read() == bytes(3 << 20)
    assert os.stat(s.status).st_mode & 0o777 == 0o644, "status file can be written by others"
    f = os.stat(f"{home}/Files/deep/er/file")
    assert f.st_mode & 0o777 == 0o660 and f.st_mtime == 1_700_000_000
    for d in ("", "KINGSTON", "KINGSTON/Files", "KINGSTON/Files/deep"):  # not for other accounts of the NAS
        assert os.stat(f"{s.nas}/{d}").st_mode & 0o7777 == 0o2770, d

    # Again: nothing is copied. Then one is new, one other, one gone, one a folder now and one a file
    before = {p: os.stat(p).st_ino for p in (f"{home}/Files/deep/big", f"{home}/Files/empty")}
    j = s.copy(one)
    assert counts(j) == (0, 0, 6, 3, 0) and j["total"] == 0 and before == {p: os.stat(p).st_ino for p in before}, j
    assert os.listdir(home) == ["Files"]
    old = open(f"{a}/deep/er/file", "rb").read()
    put(f"{a}/deep/er/file", b"changed", 1_700_000_100)
    put(f"{a}/deep/new", b"new")
    os.unlink(f"{a}/deep/chunk")
    os.unlink(f"{a}/empty")
    put(f"{a}/empty/in it", b"now a folder")
    os.rmdir(f"{a}/nothing in it")
    put(f"{a}/nothing in it", b"now a file")
    j = s.copy(one)
    assert counts(j)[:3] == (2, 2, 3) and j["state"] == "done", j  # new: "new" and "in it"
    assert s.older("KINGSTON") == [("deep/er/file", old), ("empty", b"")], s.older("KINGSTON")[0][0]
    assert open(f"{home}/Files/deep/er/file", "rb").read() == b"changed" and os.path.getsize(f"{home}/Files/deep/chunk") == 1 << 20
    assert open(f"{home}/Files/empty/in it").read() == "now a folder" and open(f"{home}/Files/nothing in it").read() == "now a file"

    # Same size: the time says that it may be different, the content says whether it is
    was = len(s.older("KINGSTON"))
    os.utime(f"{a}/deep/big", (1_700_000_500, 1_700_000_500))
    put(f"{a}/deep/new", b"NEW", 1_700_000_500)
    j = s.copy(one)
    assert counts(j)[:2] == (0, 1) and os.stat(f"{home}/Files/deep/big").st_mtime == 1_700_000_500, j
    assert before[f"{home}/Files/deep/big"] == os.stat(f"{home}/Files/deep/big").st_ino, "copied again without a reason"
    assert len(s.older("KINGSTON")) == was + 1 and ("deep/new", b"new") in s.older("KINGSTON")
    # A large one with a change at its end. And somebody has worked with the copy on the NAS: that is kept as well
    other = big[:-1] + bytes([big[-1] ^ 1])  # certainly not the same
    put(f"{a}/deep/big", other, 1_700_000_900)
    put(f"{home}/Files/deep/new", b"written on the NAS", 1_700_000_901)
    j = s.copy(one)
    assert counts(j)[:2] == (0, 2) and {("deep/big", big), ("deep/new", b"written on the NAS")} <= set(s.older("KINGSTON")), j
    assert open(f"{home}/Files/deep/big", "rb").read() == other
    # Deleted on the NAS: it comes again
    os.unlink(f"{home}/Files/deep/new")
    assert counts(s.copy(one))[:2] == (1, 0)


def whose_stick():
    s = Sticks("whose")
    a, b = s.stick("a"), s.stick("b")
    put(f"{a}/x", b"of a")
    put(f"{b}/x", b"of b")
    s.copy((a, "id a", "STICK"))
    s.copy((b, "id b", "STICK"))
    assert sorted(os.listdir(s.nas)) == ["STICK", "STICK 2"]
    # The folder may get another name, and the stick as well
    os.rename(f"{s.nas}/STICK", f"{s.nas}/From Anna")
    assert counts(s.copy((a, "id a", "OTHER")))[:3] == (0, 0, 1) and counts(s.copy((b, "id b", "stick")))[:3] == (0, 0, 1)
    assert sorted(os.listdir(s.nas)) == ["From Anna", "STICK 2"]
    # An identity that only begins the same
    s.copy((a, "id", "STICK"))
    assert sorted(os.listdir(s.nas)) == ["From Anna", "STICK", "STICK 2"]
    # Two that look the same, together
    j = s.copy((a, "twin", "TWIN"), (b, "twin", "TWIN"))
    assert j["files"] == 2 and j["stick"] == "TWIN, TWIN" and open(f"{s.nas}/TWIN/Files/x").read() == "of a" and open(f"{s.nas}/TWIN 2/Files/x").read() == "of b", j
    assert counts(s.copy((a, "twin", "TWIN"), (b, "twin", "TWIN")))[1:3] in ((0, 2), (2, 0)), "a file got lost"
    # Names that a folder for Windows cannot have
    for i, (name, want) in enumerate((("", "USB stick"), ("a/b:c*", "a_b_c_"), ("../..", "USB stick 2"), ("x. .", "x"), ('q"\\', "q__"), ("ä" * 60, "ä" * 24), (" ", "USB stick 3"), ("Recycle bin", "Recycle bin 2"))):
        os.makedirs(f"{s.nas}/Recycle bin", exist_ok=True)
        s.copy((a, f"name {i}", name))
        assert open(f"{s.nas}/{want}/Files/x").read() == "of a", (name, sorted(os.listdir(s.nas)))
    # Nothing on it: no folder. A part that cannot be read is named
    os.makedirs(f"{s.stick('c')}/System Volume Information")
    before = os.listdir(s.nas)
    assert counts(s.copy((s.stick("c"), "c", "EMPTY"))) == (0,) * 5 and before == os.listdir(s.nas)
    j = s.copy((a, "id a", "A"), ("-", "", "partition 2"))
    assert j["state"] == "doubt" and j["message"] == "partition 2 cannot be read, so nothing was copied from it. Do not empty the stick yet.", j
    # More than it can look after at once: the rest is named
    many = [(s.stick(f"m{i}"), f"many {i}", f"M{i}") for i in range(34)]
    for folder, _, name in many:
        put(f"{folder}/x", name.encode())
    j = s.copy(*many)
    assert j["state"] == "doubt" and j["files"] == 32 and all(f"M{i} was not copied, because this is too much at once." in j["message"] for i in (32, 33)), j


def hostile():
    s = Sticks("hostile")
    a = s.stick("a")
    one = (a, "h", "H")
    # Links on the NAS are never followed
    os.makedirs(f"{s.dir}/outside")
    put(f"{a}/d/x", b"x")
    put(f"{a}/f", b"f")
    s.copy(one)
    shutil.rmtree(f"{s.nas}/H/Files/d")
    os.symlink(f"{s.dir}/outside", f"{s.nas}/H/Files/d")
    os.unlink(f"{s.nas}/H/Files/f")
    os.symlink(f"{s.dir}/outside/f", f"{s.nas}/H/Files/f")
    j = s.copy(one)
    assert os.listdir(f"{s.dir}/outside") == [] and open(f"{s.nas}/H/Files/d/x").read() == "x" and open(f"{s.nas}/H/Files/f").read() == "f", j
    os.rename(s.nas, s.nas + " real")
    os.symlink(f"{s.dir}/outside", s.nas)
    assert s.copy(one)["state"] == "failed" and os.listdir(f"{s.dir}/outside") == []
    os.unlink(s.nas)
    os.rename(s.nas + " real", s.nas)
    # Deeper than anybody needs: named, not left out without a word
    deep = f"{a}/" + "/".join(["n"] * 70)
    put(f"{deep}/x", b"x")
    j = s.copy(one)
    assert j["failed"] == 1 and j["state"] == "doubt" and "Could not be copied from H: n." in j["message"], j
    shutil.rmtree(f"{a}/n")
    # Sparse files stay sparse, and their holes are neither read nor counted
    with open(f"{a}/huge", "wb") as f:
        f.truncate(3 << 40)
        f.seek((2 << 40) + 5)
        f.write(b"in the middle")
    j = s.copy(one)
    got = os.stat(f"{s.nas}/H/Files/huge")
    assert j["state"] == "done" and got.st_size == 3 << 40 and got.st_blocks * 512 < 2 << 20 and j["total"] < 1 << 20, (j, got)
    with open(f"{s.nas}/H/Files/huge", "rb") as f:
        f.seek((2 << 40) + 5)
        assert f.read(13) == b"in the middle"
    os.unlink(f"{a}/huge")
    # Names: strange ones, long ones, and those that would upset the page
    names = ["trailing. ", "CON", "a:b", "ü" * 127, "x" * 255, "new\nline", 'quo"te\\', "\U0001f600", "-rf"]
    for n in names:
        put(f"{a}/names/{n}", n.encode())
    os.close(os.open(f"{a}/names/".encode() + b"\xff\xfe", os.O_CREAT | os.O_WRONLY))
    j = s.copy(one)
    assert j["files"] == len(names) + 1 and not j["failed"], j
    assert run("diff", "-r", f"{a}/names", f"{s.nas}/H/Files/names").returncode == 0
    # Unreadable files are named and do not end the copy. What is on the NAS already stays
    if os.getuid():
        for i in range(7):
            p = os.path.join(a, f"locked {i} ä " + ('a"b\\c\n\udce4' if i == 0 else ""))
            put(p, b"x")
            os.chmod(p, 0)
        os.chmod(f"{a}/f", 0)
        os.utime(f"{a}/f", (5, 5))
        put(f"{a}/zz", b"after them")
        j = s.copy(one)
        assert j["state"] == "doubt" and j["failed"] == 8 and "ä" in j["message"] and " and 3 more. " in j["message"], j
        assert open(f"{s.nas}/H/Files/f").read() == "f" and open(f"{s.nas}/H/Files/zz").read() == "after them"


def not_new_but_different():
    s = Sticks("clock")
    a = s.stick("a")
    one = (a, "c", "CAMERA")
    never, future = 315_532_800, int(time.time()) + 90000  # 1980-01-01, and a clock that is ahead
    for name, t in (("REC001.WAV", never), ("ahead", future), ("container", 1_700_000_000)):
        put(f"{a}/{name}", b"first " + bytes(3 << 20), t)
    assert counts(s.copy(one)) == (3, 0, 0, 0, 0)
    ino = os.stat(f"{s.nas}/CAMERA/Files/REC001.WAV").st_ino
    j = s.copy(one)
    assert counts(j) == (0, 0, 3, 0, 0) and j["state"] == "done" and ino == os.stat(f"{s.nas}/CAMERA/Files/REC001.WAV").st_ino, j
    # Clocks that begin in another year, in any time zone. A day later it is a time like any other
    s2 = Sticks("newyear")
    b, two = s2.stick("b"), (s2.stick("b"), "n", "N")
    times = {"midnight": 1_420_070_400, "2 January": 1_420_070_400 + 47 * 3600, "in New York": 1_420_070_400 - 13 * 3600, "in Tokyo": 1_420_070_400 + 59 * 3600, "4 January": 1_420_070_400 + 73 * 3600, "December": 1_420_070_400 - 36 * 3600}
    for text in (b"first", b"other"):
        for name, t in times.items():
            put(f"{b}/{name}", text, t)
        j = s2.copy(two)
    assert counts(j) == (0, 4, 2, 0, 0) and sorted(n for n, _ in s2.older("N")) == sorted(["midnight", "2 January", "in New York", "in Tokyo"]), j
    # The next recording has the same name, size and time
    for name, t in (("REC001.WAV", never), ("ahead", future), ("container", 1_700_000_000)):
        put(f"{a}/{name}", b"other " + bytes(3 << 20), t)
    j = s.copy(one)
    assert counts(j) == (0, 2, 1, 0, 0) and j["state"] == "done", j
    assert sorted(n for n, _ in s.older("CAMERA")) == ["REC001.WAV", "ahead"] and all(c.startswith(b"first") for _, c in s.older("CAMERA"))
    # A container that keeps its time is only found when everything is compared: with the button
    j = s.copy(one, how="all")
    assert counts(j) == (0, 1, 2, 0, 0) and open(f"{s.nas}/CAMERA/Files/container", "rb").read(6) == b"other ", j
    assert counts(s.copy(one, how="all")) == (0, 0, 3, 0, 0)
    # Rescued files after a repair are files. An empty lost+found is nothing
    os.makedirs(f"{a}/lost+found")
    s.copy(one)
    assert "lost+found" not in os.listdir(f"{s.nas}/CAMERA/Files")
    put(f"{a}/lost+found/#123", b"rescued")
    assert s.copy(one)["files"] == 1 and open(f"{s.nas}/CAMERA/Files/lost+found/#123").read() == "rescued"


def every_one_is_compared():
    """With "all", or a clock that was never set: a file that the round of copying has missed was not compared, whatever its size and time say"""
    for how, t in (("all", 1_700_000_000), ("new", 315_532_800)):
        for hide, done in ((",2,", True), (",2,4,6,", False), ("", True)):
            s = Sticks(f"met{how}{len(hide)}")
            a = s.stick("a")
            for name in ("a", "b", "shy"):
                put(f"{a}/{name}", b"first", t)
            assert s.copy((a, "m", "MET"))["state"] == "done"
            put(f"{a}/shy", b"other", t)
            j = s.copy((a, "m", "MET"), program=tool + "-bad", how=how, HIDE=hide)
            new = open(f"{s.nas}/MET/Files/shy", "rb").read() == b"other"
            assert (j["state"] == "done", new) == (done, done), (how, hide, new, j)
    # Times that the NAS cannot store: an empty field on NTFS is 1601. That is no reason for doubt
    s = Sticks("1601")
    a = tempfile.mkdtemp(dir="/dev/shm")  # ext4 cannot store them on the stick either
    os.utime(a, (-11_644_473_600, -11_644_473_600))
    assert os.stat(a).st_mtime == -11_644_473_600, "this computer cannot show it"
    put(f"{a}/timeless", b"x")
    put(f"{a}/other", b"y")
    os.utime(f"{a}/timeless", (-11_644_473_600, -11_644_473_600))
    for new in (2, 0):
        j = s.copy((a, "t", "T"))
        assert j["state"] == "done" and j["files"] == new, j
    shutil.rmtree(a)


def not_complete():
    """A folder that looks shorter than it is, now and then or from some time on, without any error. If it is shorter each time, only the
    disk and the kernel know: see usb_fat in tests.py"""
    for hide, state, there in ((",1,", "done", True), (",2,", "done", True), (",2,3,", "done", True),
                               (",2,4,", "done", True), ("," + ",".join(map(str, range(2, 40))) + ",", "doubt", False)):
        s = Sticks("shy" + hide.replace(",", "-")[:9] + str(len(hide)))
        a = s.stick("a")
        for i in range(5):
            put(f"{a}/d/{i}", b"%d" % i)
        put(f"{a}/d/shy", b"shy")
        j = s.copy((a, "s", "SHY"), program=tool + "-bad", HIDE=hide)
        has = os.path.exists(f"{s.nas}/SHY/Files/d/shy")
        assert has or j["state"] == "doubt", f"hidden at {hide}: a file is missing and it says {j}"
        assert (j["state"], has) == (state, there), (hide, j)
        assert j["state"] != "doubt" or "files may be missing on the NAS" in j["message"], (hide, j)


def unclean():
    def image(name, *command, mb=64):
        p = f"{work}/{name}.img"
        with open(p, "wb") as f:
            f.truncate(mb << 20)
        run(*command, p, check=True)
        return p

    def says(p):
        x = run(tool, "unclean", p)
        assert not x.stderr, x.stderr
        return x.returncode

    def patch(p, at, value):
        with open(p, "r+b") as f:
            f.seek(at)
            old = f.read(len(value))
            f.seek(at)
            f.write(value)
        return old

    def flag(p, at, value, want):
        assert says(p) == 0, p
        old = patch(p, at, value)
        assert says(p) == want, (p, at, says(p))
        patch(p, at, old)
        assert says(p) == 0, p
    word = lambda p, at, n=2: int.from_bytes(open(p, "rb").read()[at:at + n], "little")
    p = image("fat32", "mkfs.vfat", "-F", "32")
    table = word(p, 14) * word(p, 11)
    flag(p, 65, b"\1", 1)
    flag(p, table + 4, (word(p, table + 4, 4) & ~(1 << 27)).to_bytes(4, "little"), 1)
    p = image("fat16", "mkfs.vfat", "-F", "16")
    flag(p, 37, b"\1", 1)
    flag(p, word(p, 14) * word(p, 11) + 2, b"\xff\x7f", 1)
    assert says(image("fat12", "mkfs.vfat", "-F", "12", mb=2)) == 0
    flag(image("exfat", "mkfs.exfat"), 106, b"\2", 1)
    p = image("ext4", "mke2fs", "-q", "-F", "-t", "ext4")
    flag(p, 1024 + 96, (word(p, 1024 + 96, 4) | 4).to_bytes(4, "little"), 2)
    flag(p, 1024 + 58, b"\3\0", 1)
    p = image("ntfs", "mkntfs", "-q", "-F")
    raw = open(p, "rb").read()
    cluster = word(p, 11) * raw[13]
    mft = word(p, 48, 8) * cluster
    attribute = lambda n, kind: next(i for i in range(mft + n * 1024 + word(p, mft + n * 1024 + 20), mft + n * 1024 + 1000, 8) if raw[i:i + 4] == kind.to_bytes(4, "little"))
    v = attribute(3, 0x70)
    flag(p, v + word(p, v + 20) + 10, b"\1\0", 1)
    a = attribute(2, 0x80)
    run_at = a + word(p, a + 32)
    few, much = raw[run_at] & 15, raw[run_at] >> 4
    log = int.from_bytes(raw[run_at + 1 + few:run_at + 1 + few + much], "little") * cluster
    page = lambda lsn, used, flags: b"RSTR" + bytes(20) + (48).to_bytes(2, "little") + bytes(22) + lsn.to_bytes(8, "little") + bytes(4) + used.to_bytes(2, "little") + flags.to_bytes(2, "little")
    for first, second, want in (((5, 0, 0), None, 1), ((5, 0, 2), None, 0), ((5, 0xffff, 0), None, 0), ((5, 0, 0), (9, 0xffff, 0), 0), ((9, 0, 0), (5, 0, 2), 1), ((5, 0, 2), (9, 0, 0), 1)):
        old = patch(p, log, page(*first)), patch(p, log + 4096, page(*second) if second else b"\xff" * 64)
        assert says(p) == want, (first, second, says(p))
        patch(p, log, old[0]), patch(p, log + 4096, old[1])
    # Damaged in any place: no crash, and never "refused"
    r = random.Random(4)
    for _ in range(150):
        at = mft + 2048 + r.randrange(2048) if r.random() < .8 else r.randrange(90)
        old = patch(p, at, bytes([r.randrange(256)]))
        x = run(tool, "unclean", p)
        assert x.returncode in (0, 1) and not x.stderr, (at, x)
        patch(p, at, old)
    # Wrong lengths: each comes to an end and says "perhaps"
    first = mft + 3 * 1024 + word(p, mft + 3 * 1024 + 20)
    second = first + word(p, first + 4, 4)
    small = narrow()
    if not small:
        print("SKIPPED: gcc-multilib is missing, so wrong lengths were only tested with 64 bit")
    for at, n in ((first, 0), (first, 23), (first, 1 << 31), (second, (1 << 32) - 1), (second, (1 << 32) - 24), (second, (1 << 32) + first - second)):
        old = patch(p, at + 4, n.to_bytes(4, "little"))
        for t in filter(None, (tool, small)):
            x = run(t, "unclean", p, timeout=30)
            assert x.returncode == 1 and not x.stderr, (t, at - first, n, x)
        patch(p, at + 4, old)
    assert not small or run(small, "unclean", p).returncode == 0


def idle():
    """Partitions that cannot be read: is anything of a person in there?"""
    p = f"{work}/parts"
    guid = {"Microsoft reserved": "E3C9E316-0B5C-4DB8-817D-F92DF00215AE", "recovery": "DE94BBA4-06D1-4D40-A16A-BFD50179D6AC", "dynamic disks": "5808C8AA-7E8F-42E0-85D2-E1E90434CFB3",
            "BIOS boot": "21686148-6449-6E6F-744E-656564454649", "EFI": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B", "Apple boot": "426F6F74-0000-11AA-AA11-00306543ECAC",
            "PowerPC boot": "9E1A2D38-C612-4316-AA26-8B49521E5A8B", "swap": "0657FD6D-A4AB-43C4-84E5-0933C84B4F4F"}
    data = ["EBD0A0A2-B9E5-4433-87C0-68B6B72699C7", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "CA7D7CCB-63ED-4C53-861C-1742536059CC"]  # Windows, Linux, LUKS
    for label, kinds, others in (("gpt", list(guid.values()), data), ("dos", ["5", "82", "ef"], ["83"]), ("dos", ["ab", "41"], ["7", "c"])):
        with open(p, "wb") as f:
            f.truncate(64 << 20)
        run("sfdisk", "-q", p, input=f"label: {label}\n" + "".join(f"size=2048, type={k}\n" for k in kinds + others), check=True)
        for i in range(1, len(kinds + others) + 2):
            x = run(tool, "idle", p, str(i))
            assert x.returncode == (0 if i <= len(kinds) else 1) and not x.stderr, (label, i, x)
        # What is in it counts only if its kind says nothing
        for i in (1, len(kinds) + 1):
            for content, want in ((bytes(3 << 20), 0), (bytes((3 << 20) - 1) + b"x", 0 if i == 1 else 1)):
                with open(f"{p}{i}", "wb") as f:
                    f.write(content)
                assert run(tool, "idle", p, str(i)).returncode == want, (label, i, len(content))
            os.unlink(f"{p}{i}")
    r = random.Random(6)
    good = open(p, "rb").read(1 << 20)
    for _ in range(100):
        with open(p, "r+b") as f:
            f.write(good[:446] + r.randbytes(64) + good[510:512] + r.randbytes(1024))
        x = run(tool, "idle", p, str(r.randrange(200)))
        assert x.returncode in (0, 1) and not x.stderr, x


def table():
    """Is every partition of the table there? The kernel leaves some out without a word"""
    p, sys_ = f"{work}/table", f"{work}/sys/sdx"

    def make(text):
        with open(p, "wb") as f:
            f.truncate(200 << 20)
        run("sfdisk", "-q", p, input=text, check=True)
        parts = json.loads(run("sfdisk", "-J", p, check=True).stdout)["partitiontable"]["partitions"]
        shutil.rmtree(sys_, ignore_errors=True)
        for x in parts:
            n = x["node"][len(p):]
            os.makedirs(f"{sys_}/sdx{n}")
            put(f"{sys_}/sdx{n}/start", b"%d\n" % x["start"])
            put(f"{sys_}/sdx{n}/size", b"%d\n" % (2 if x["type"] in ("5", "f", "85") else x["size"]))
        return parts

    def shorter(sectors):
        """The disk ends earlier than the table says. The kernel cuts what goes over the end, and leaves out what begins behind it"""
        with open(p, "r+b") as f:
            f.truncate(sectors * 512)
        for d in os.listdir(sys_):
            start, size = (int(open(f"{sys_}/{d}/{f}").read()) for f in ("start", "size"))
            if start >= sectors:
                shutil.rmtree(f"{sys_}/{d}")
            elif start + size > sectors:
                put(f"{sys_}/{d}/size", b"%d\n" % (sectors - start))

    def good():
        x = run(tool, "parts", p, sys_)
        assert x.returncode in (0, 1) and not x.stderr, x
        return x.returncode == 0

    def change(at, data):
        """-> what brings it back"""
        with open(p, "r+b") as f:
            f.seek(at)
            old = f.read(len(data))
            f.seek(at)
            f.write(data)
        return at, old

    def inside(kind, logical):
        return f"label: dos\n1 : size=20480, type=c\n2 : size=300000, type={kind}\n" + "".join(f"{5 + i} : size=8192, type=c\n" for i in range(logical))
    os.makedirs(sys_)
    put(p, bytes(1 << 20))
    assert good(), "no table at all"
    for kind in ("5", "f", "85"):
        for logical in range(1, 7):
            parts = make(inside(kind, logical))
            assert len(parts) == 2 + logical and good(), (kind, logical)
            # One of them is not there, or is another one
            for x in parts:
                n = x["node"][len(p):]
                os.rename(f"{sys_}/sdx{n}", f"{sys_}/away")
                assert not good(), (kind, logical, n)
                os.rename(f"{sys_}/away", f"{sys_}/sdx{n}")
                put(f"{sys_}/sdx{n}/start", b"%d\n" % (x["start"] + 1))
                assert not good(), (kind, logical, n, "start")
                put(f"{sys_}/sdx{n}/start", b"%d\n" % x["start"])
            # Any link of the chain, also when the kernel shows all that is before it. A link lies before its partition
            for i in range(logical):
                first = parts[1]["start"]
                at = first if i == 0 else next(s for s in range(parts[1 + i]["start"] + parts[1 + i]["size"], parts[2 + i]["start"]) if sector(p, s)[510:] == b"\x55\xaa")
                back = change(at * 512, bytes(512))
                gone = [f"{sys_}/sdx{5 + k}" for k in range(i, logical)]
                for g in gone:
                    os.rename(g, g + ".away")
                assert not good(), (kind, logical, i)
                for g in gone:
                    os.rename(g + ".away", g)
                change(*back)
            if logical > 1:  # a ring
                second = sector(p, parts[1]["start"])
                back = change(parts[1]["start"] * 512, second[:462 + 8] + bytes(4) + second[462 + 12:])
                assert not good(), "a ring"
                change(*back)
            assert good()
    # A table that says more than there is
    for text, last in (("label: dos\n1 : start=2048, size=300000, type=c\n", 1), (inside("5", 3), 7)):
        x = make(text)[-1]
        shorter(x["start"] + x["size"] - 2048)
        assert good(), f"cut at the end: {x}"
        put(f"{sys_}/sdx{last}/size", b"%d\n" % (x["size"] - 2049))
        assert not good(), "cut, but not there"
        x = make(text)[-1]
        shorter(x["start"] - 1)
        assert not good(), f"begins behind the end: {x}"
    # The size of a partition was a power of two, and one bit is wrong
    parts = make("label: dos\n1 : start=2048, size=16384, type=c\n2 : start=24576, size=350000, type=5\n5 : start=26624, size=16384, type=c\n6 : start=126624, size=32768, type=c\n")
    link = next(s for s in range(26624 + 16384, 126624) if sector(p, s)[510:] == b"\x55\xaa")
    for at, gone in ((446, ["1"]), (24576 * 512 + 446, ["5", "6"]), (link * 512 + 446, ["6"]), (24576 * 512 + 462, ["6"])):
        back = change(at + 12, bytes(4))
        for g in gone:
            os.rename(f"{sys_}/sdx{g}", f"{sys_}/away{g}")
        assert not good(), (at, gone)
        for g in gone:
            os.rename(f"{sys_}/away{g}", f"{sys_}/sdx{g}")
        change(*back)
    assert good()
    # One bit in the start of a partition, and it is where another one is. The kernel shows both
    def begins(n, start):
        put(f"{sys_}/sdx{n}/start", b"%d\n" % start)
    parts = make("label: dos\n1 : start=2048, size=131072, type=c\n2 : start=133120, size=131072, type=c\n3 : start=270336, size=20000, type=c\n")
    assert good(), "one right behind the other"
    for start in (2048, 2048 + 131071, 270336 - 131071, 270336 + 19999):
        back = change(446 + 16 + 8, start.to_bytes(4, "little"))
        put(f"{sys_}/sdx2/size", b"%d\n" % min(131072, os.path.getsize(p) // 512 - start))
        begins(2, start)
        assert not good(), f"it begins at {start}"
        change(*back)
    put(f"{sys_}/sdx2/size", b"131072\n")
    begins(2, 133120)
    assert good()
    parts = make("label: dos\n1 : start=2048, size=16384, type=c\n2 : start=24576, size=350000, type=5\n5 : start=26624, size=16384, type=c\n6 : start=59392, size=16384, type=c\n")
    assert good(), "what is inside an extended one is no second one at its place"
    link = next(s for s in range(26624 + 16384, 59392) if sector(p, s)[510:] == b"\x55\xaa")
    # In the first link: into the next one. In the second: before it, where the first one is, needs a distance that goes around, so the first is moved
    for at, n, start in ((24576, 5, 59392), (24576, 5, 59392 - 16383), (link, 6, link + 1)):
        first = parts[1 + n - 4]["start"]
        back = change(at * 512 + 446 + 8, (start - at).to_bytes(4, "little"))
        begins(n, start)
        if n == 6:  # and the one before it reaches into this one
            more = change(24576 * 512 + 446 + 12, (link + 2 - 26624).to_bytes(4, "little"))
            put(f"{sys_}/sdx5/size", b"%d\n" % (link + 2 - 26624))
        assert not good(), (at, n, start)
        change(*back)
        begins(n, first)
        if n == 6:
            change(*more)
            put(f"{sys_}/sdx5/size", b"16384\n")
    assert good()
    # One inside is where an ordinary one is
    back = change(446 + 12, (26624 - 2048 + 1).to_bytes(4, "little"))
    put(f"{sys_}/sdx1/size", b"%d\n" % (26624 - 2048 + 1))
    assert not good(), "the first one goes into the extended one"
    change(*back)
    # The way to a link leads to a partition itself. The kernel takes its first sector for the end of the chain
    for kind in ("mkfs.vfat", "mkfs.exfat", "mkntfs"):
        parts = make("label: dos\n1 : start=2048, size=20480, type=c\n2 : start=24576, size=350000, type=5\n" + "".join(f"{5 + i} : start={26624 + 100000 * i}, size=90000, type=c\n" for i in range(3)))
        with open(f"{p}.fs", "wb") as f:
            f.truncate(90000 * 512)
        run(kind, *(["-F", "-q"] if kind == "mkntfs" else []), f"{p}.fs", check=True)
        begin = open(f"{p}.fs", "rb").read(512)
        # One wrong bit in the main table: this is no partition with others inside
        first = parts[1]["start"] * 512
        back = change(first, begin)
        gone = [f"{sys_}/sdx{k}" for k in (5, 6, 7)]
        for g in gone:
            os.rename(g, f"{g}.away")
        assert not good(), f"{kind} as the first link"
        change(*back)
        # One that is really empty, and one that only looks so
        back = change(first, bytes(510) + b"\x55\xaa")
        assert good(), "nothing inside"
        change(first + 90, b"NTLDR is missing")
        assert not good(), "there was something else"
        change(first, bytes(512))
        change(*back)
        for g in gone:
            os.rename(f"{g}.away", g)
        for x in parts[2:]:
            change(x["start"] * 512, begin)
        assert good(), kind
        # In the second link: where the third one is
        link = next(s for s in range(26624 + 90000, 26624 + 100000) if sector(p, s)[510:] == b"\x55\xaa")
        third = int.from_bytes(sector(p, link)[470:474], "little")
        for at, start, gone in ((link * 512 + 470, 26624 + 200000 - 24576, ["7"]), (24576 * 512 + 470, 26624 + 100000 - 24576, ["6", "7"])):
            assert third
            back = change(at, start.to_bytes(4, "little"))
            for g in gone:
                os.rename(f"{sys_}/sdx{g}", f"{sys_}/away{g}")
            assert not good(), (kind, gone)
            for g in gone:
                os.rename(f"{sys_}/away{g}", f"{sys_}/sdx{g}")
            change(*back)
        # A link that is empty and the last one
        back = change(link * 512 + 446, bytes(64))
        os.rename(f"{sys_}/sdx6", f"{sys_}/away6")
        os.rename(f"{sys_}/sdx7", f"{sys_}/away7")
        assert not good(), "an empty link"
        change(*back)
    # GPT, and a table of four
    parts = make("label: gpt\n" + "size=8192\n" * 5)
    assert good()
    os.rename(f"{sys_}/sdx3", f"{sys_}/away")
    assert not good()
    os.rename(f"{sys_}/away", f"{sys_}/sdx3")
    end = os.path.getsize(p)
    for at, want in ((512 + 60, False), (1024 + 128 * 2 + 33, False), (1024 + 128 * 90, False), (512, False), (end - 512 + 60, True), (end - 33 * 512 + 5, True)):
        back = change(at, bytes([sector(p, at // 512)[at % 512] ^ 1]))
        assert good() is want, at
        change(*back)
    make("label: dos\n" + "size=8192, type=7\n" * 4)
    assert good()
    os.rename(f"{sys_}/sdx4", f"{sys_}/away")
    assert not good()
    os.rename(f"{sys_}/away", f"{sys_}/sdx4")
    # The boot sector of a stick without a table
    for name in ("mkfs.vfat", "mkfs.exfat", "mkntfs"):
        with open(p, "wb") as f:
            f.truncate(64 << 20)
        run(name, *(["-F", "-q"] if name == "mkntfs" else []), p, check=True)
        assert good(), name
    # Nonsense
    r = random.Random(8)
    for text in (inside("5", 3), "label: gpt\n" + "size=8192\n" * 5):
        parts = make(text)
        places = [446, 512, 1024] + [x["start"] * 512 + 446 for x in parts]
        for _ in range(150):
            back = change(r.choice(places) + r.randrange(60), r.randbytes(r.choice((1, 4, 30))))
            good()
            change(*back)
        assert good()


def sector(path, n):
    with open(path, "rb") as f:
        f.seek(n * 512)
        return f.read(512)


def moved():
    """The folder of the stick is deleted on the page while it is copied: that means moved to the recycle bin"""
    s = Sticks("moved")
    a = s.stick("a")
    for i in range(3000):
        put(f"{a}/{i % 10}/{i}", b"%d" % i * 500)
    one = (a, "vfat 1", "W")
    os.makedirs(f"{s.dir}/bin")
    for to, want in ((f"{s.dir}/bin/W", "doubt"), (f"{s.nas}/Another name", "done")):
        p = subprocess.Popen([tool, "copy", s.status, s.nas, a, "vfat 1", "new", "W"], stderr=subprocess.DEVNULL)
        while not os.path.isdir(f"{s.nas}/W/Files/3"):
            assert p.poll() is None, "it was done too early"
        os.rename(f"{s.nas}/W", to)
        assert p.poll() is None, "it was done before, so this shows nothing"
        p.wait()
        j = json.load(open(s.status))
        assert j["state"] == want and ("recycle bin" in j["message"]) is (want == "doubt"), j
    # With everything there it is the same
    j = s.copy(one)
    assert j["state"] == "done" and counts(j)[0] == 0, j


def many():
    s = Sticks("many")
    a = s.stick("a")
    for i in range(3000):
        put(f"{a}/{i % 7}/{i % 50}/{i}.txt", b"%d" % i * (i % 400))
    one = (a, "m", "MANY")
    assert counts(s.copy(one)) == (3000, 0, 0, 0, 0)
    assert run("diff", "-r", a, f"{s.nas}/MANY/Files").returncode == 0
    for i in range(0, 3000, 10):
        put(f"{a}/{i % 7}/{i % 50}/{i}.txt", b"other %d" % i, 1_700_001_000)
    assert counts(s.copy(one)) == (0, 300, 2700, 0, 0) and len(s.older("MANY")) == 300
    assert run("diff", "-r", a, f"{s.nas}/MANY/Files").returncode == 0


def goes_wrong():
    s = Sticks("wrong")
    a = s.stick("a")
    one = (a, "w", "W")
    # What is read back is different: such a file never gets its name, and nothing after it is copied
    put(f"{a}/large", os.urandom(12 << 20))
    for n in (1, 5, 12):
        j = s.copy(one, program=tool + "-bad", FLIP=str(n))
        assert j["state"] == "failed" and "not the same" in j["message"] and os.listdir(f"{s.nas}/W/Files") == [], (n, j)
    for i in range(9):
        put(f"{a}/small{i}", b"small %d" % i)
    os.unlink(f"{a}/large")
    j = s.copy(one, program=tool + "-bad", FLIP="4")
    assert j["state"] == "failed" and os.listdir(f"{s.nas}/W/Files") == [], j
    assert counts(s.copy(one)) == (9, 0, 0, 0, 0)
    # A stick that is dying does not keep the NAS busy for ever. What was good before is complete
    for i in range(9):
        put(f"{a}/bad{i}", b"x")
    j = s.copy(one, program=tool + "-bad", SLOW="1")
    assert j["state"] == "doubt" and "W can hardly be read" in j["message"] and 3 <= j["failed"] <= 5, j
    # One stick has nothing to do with the other one, in any order
    for order in (1, -1):
        two = Sticks(f"two{order}")
        for i in range(5):
            put(f"{two.stick('ill')}/bad{i}", b"x")
            put(f"{two.stick('well')}/{i}", b"%d" % i)
        j = two.copy(*[(two.stick("ill"), "i", "ILL"), (two.stick("well"), "w", "WELL")][::order], program=tool + "-bad", SLOW="1")
        assert run("diff", "-r", two.stick("well"), f"{two.nas}/WELL/Files").returncode == 0 and j["files"] == 5, j
        assert j["state"] == "doubt" and "ILL can hardly be read" in j["message"] and "WELL" not in j["message"], j
        j = two.copy(*[("-", "", "Partition 1 of X"), (two.stick("well"), "w", "WELL")][::order])
        assert j["state"] == "doubt" and "WELL" not in j["message"], j
        assert two.copy((two.stick("well"), "w", "WELL"))["state"] == "done"
    # The NAS cannot look at its own copy. That is no "nothing new"
    torn = Sticks("torn")
    third = (torn.stick("a"), "t", "TORN")
    put(f"{torn.stick('a')}/torn", b"first")
    assert torn.copy(third)["state"] == "done"
    for content, t in ((b"first", 1_700_000_000), (b"other", 1_700_000_100)):
        put(f"{torn.stick('a')}/torn", content, t)
        j = torn.copy(third, program=tool + "-bad", BROKEN="1")
        assert j["state"] == "failed" and "The NAS has a problem with its files" in j["message"], j
    # Or one that needs ever so long for each name
    lazy = Sticks("lazy")
    for i in range(20):
        put(f"{lazy.stick('a')}/lazy{i}", b"x")
    began = time.time()
    j = lazy.copy((lazy.stick("a"), "l", "LAZY"), program=tool + "-bad")
    assert j["state"] == "doubt" and "LAZY can hardly be read" in j["message"] and time.time() - began < 15, j
    # Killed at any moment: every file on the NAS is whole, and the next copy brings the rest
    put(f"{a}/large", os.urandom(40 << 20))
    for i in range(400):
        put(f"{a}/k/{i}", b"%d" % i * 1000)
    r = random.Random(3)
    for n in range(12):
        s.nas = f"{s.dir}/nas/killed{n}"
        p = subprocess.Popen([tool, "copy", s.status, s.nas, *one], stderr=subprocess.DEVNULL)
        time.sleep(r.random() * 0.6)
        p.kill()
        p.wait()
        for d, _, files in os.walk(f"{s.nas}/W/Files"):
            for f in files:
                p = os.path.join(d, f)
                assert open(p, "rb").read() == open(os.path.join(a, os.path.relpath(p, f"{s.nas}/W/Files")), "rb").read(), f"{p} is not whole"
        j = s.copy(one)
        assert j["state"] == "done" and os.listdir(s.nas) == ["W"] and run("diff", "-r", a, f"{s.nas}/W/Files").returncode == 0, (j, os.listdir(s.nas))
        shutil.rmtree(s.nas)


def pick():
    """What somebody has chosen on the page"""
    top = f"{work}/pick"
    stick, data, status, stop, listed = (f"{top}/{x}" for x in ("stick", "data", "status", "stop", "list"))
    os.makedirs(stick)

    def args(into, source, names, how, share="Photos"):
        with open(listed, "wb") as f:
            f.write(b"".join(os.fsencode(x) + b"\0" for x in (share, into, source, *names)))
        return ["pick", status, stop, listed, data, stick, "STICK", how]

    def go(into, source, *names, how="skip", program=None, share="Photos", **env):
        x = run(program or tool, *args(into, source, names, how, share), env=dict(os.environ, TZ="UTC0", **env))
        assert "Sanitizer" not in x.stderr and "runtime error" not in x.stderr, x.stderr
        j = json.load(open(status, encoding="utf-8"))
        assert (x.returncode == 0) == (j["state"] == "done") and (j["state"] == "done" or j["state"] == "stopped" or j["message"]), (x, j)
        assert "empty the stick" not in j["message"], j
        return j

    def tree(p):
        """path -> content, None for a folder"""
        found = {}
        for d, ds, fs in os.walk(p):
            found.update({os.path.relpath(os.path.join(d, x), p): None for x in ds})
            found.update({os.path.relpath(os.path.join(d, x), p): open(os.path.join(d, x), "rb").read() for x in fs})
        return found

    def fresh():
        shutil.rmtree(data, ignore_errors=True)
        os.makedirs(f"{data}/Photos/2026")

    # One folder and one file, into a folder. The rest of the stick stays where it is
    big = os.urandom((21 << 20) + 5)
    put(f"{stick}/DCIM/100/a.jpg", b"a")
    put(f"{stick}/DCIM/100/big", big)
    put(f"{stick}/DCIM/empty", b"")
    os.makedirs(f"{stick}/DCIM/nothing")
    os.symlink("/etc/passwd", f"{stick}/DCIM/link")
    os.mkfifo(f"{stick}/DCIM/pipe")
    put(f"{stick}/note.txt", b"note")
    put(f"{stick}/private.txt", b"private")
    put(f"{stick}/System Volume Information/x", b"x")
    fresh()
    want = {"DCIM": None, "DCIM/100": None, "DCIM/nothing": None, "DCIM/100/a.jpg": b"a", "DCIM/100/big": big, "DCIM/empty": b"", "note.txt": b"note"}
    j = go("2026", "", "DCIM", "note.txt")
    assert j["state"] == "done" and [j[k] for k in ("files", "folders", "there", "renamed", "skipped", "failed")] == [4, 3, 0, 0, 2, 0] and j["stick"] == "STICK", j
    assert tree(f"{data}/Photos/2026") == want and j["bytes"] <= j["total"] + (1 << 20), j
    f, d = os.stat(f"{data}/Photos/2026/DCIM/100/a.jpg"), os.stat(f"{data}/Photos/2026/DCIM")
    assert f.st_mode & 0o777 == 0o664 and f.st_mtime == 1_700_000_000 and d.st_mode & 0o777 == 0o775, (f, d)
    assert os.stat(status).st_mode & 0o777 == 0o600, "others can read what is on the stick"
    # From a folder on it, and everything, without what computers keep for themselves
    fresh()
    assert go("", "DCIM/100", "a.jpg")["files"] == 1 and tree(f"{data}/Photos") == {"2026": None, "a.jpg": b"a"}
    fresh()
    j = go("2026", "")
    assert j["state"] == "done" and tree(f"{data}/Photos/2026") == dict(want, **{"private.txt": b"private"}), j

    # Nothing is written over. Folders with the same name are one, files are left out or get a number. "a" and "A" are the same for Windows
    for how, extra, numbers in (("skip", {}, (1, 2, 0)), ("both", {"DCIM/100/a (2).jpg": b"a", "note (2).txt": b"note"}, (3, 0, 2))):
        fresh()
        put(f"{data}/Photos/2026/DCIM/100/A.JPG", b"mine")
        put(f"{data}/Photos/2026/note.txt", b"mine too")
        os.makedirs(f"{data}/Photos/2026/DCIM/nothing")
        os.unlink(f"{stick}/DCIM/100/big")
        j = go("2026", "", "DCIM", "note.txt", how=how)
        assert j["state"] == "done" and (j["files"], j["there"], j["renamed"]) == numbers, (how, j)
        assert tree(f"{data}/Photos/2026") == {"DCIM": None, "DCIM/100": None, "DCIM/nothing": None, "DCIM/100/A.JPG": b"mine", "DCIM/empty": b"",
                                               "note.txt": b"mine too", **extra}, how
        put(f"{stick}/DCIM/100/big", big)
    # A folder where a file is, and the other way round. In other letters, a folder may have rules that nobody has looked at
    put(f"{stick}/mixed/x", b"x")
    put(f"{stick}/mixed/dir", b"a file")
    put(f"{stick}/mixed/file/in", b"in")
    put(f"{stick}/mixed/Case/in", b"in")
    for how in ("skip", "both"):
        fresh()
        put(f"{data}/Photos/mixed/dir/x", b"mine")
        put(f"{data}/Photos/mixed/file", b"mine")
        put(f"{data}/Photos/mixed/case/x", b"mine")
        j, now = go("", "", "mixed", how=how), tree(f"{data}/Photos/mixed")
        old = {"dir": None, "dir/x": b"mine", "file": b"mine", "case": None, "case/x": b"mine", "x": b"x", "Case (2)": None, "Case (2)/in": b"in"}
        if how == "skip":
            assert j["state"] == "doubt" and j["failed"] == 2 and "dir (there is a folder with that name)" in j["message"] and "file (there is a file with that name)" in j["message"], j
            assert now == old, now
        else:
            assert j["state"] == "done" and now == {**old, "dir (2)": b"a file", "file (2)": None, "file (2)/in": b"in"}, (j, now)

    # On the stick they differ only in the case: none of them is left out
    for n in ("x.txt", "X.txt", "X.TXT", "ä", "Ä"):
        put(f"{stick}/case/{n}", n.encode())
        put(f"{stick}/case/sub{n}/{n}", n.encode())
    for how in ("skip", "both"):
        fresh()
        j, now = go("", "", "case", how=how), tree(f"{data}/Photos/case")
        assert j["state"] == "done" and (j["files"], j["renamed"], j["there"]) == (10, 6, 0), j
        assert sorted(v.decode() for v in now.values() if v) == sorted(["x.txt", "X.txt", "X.TXT", "ä", "Ä"] * 2)
        assert len({p.lower() for p in now}) == len(now), now

    # These would vanish from the page, or be emptied some day. One level deeper they are nothing special
    for n in ("Recycle bin", "RECYCLE BIN", "lost+found"):
        put(f"{stick}/special/{n}/x", n.encode())
    fresh()
    assert go("", "special")["state"] == "done"
    assert not {"recycle bin", "lost+found"} & {x.lower() for x in os.listdir(f"{data}/Photos")} and len(os.listdir(f"{data}/Photos")) == 4, os.listdir(f"{data}/Photos")
    assert go("2026", "special", "lost+found")["renamed"] == 0 and os.path.exists(f"{data}/Photos/2026/lost+found/x")
    # The bin is there already. However somebody writes it, nothing gets into it, and nothing gets a name that Windows takes for the same
    odd = ("Recycle bin", "RECYCLE BIN", "Re\u00adcycle bin", "Recycle bin\u200f", "\u2060recycle\ufe0f bin", "lost+found", "LO\u017fT+found", "lo\ufb06+found")
    for n in odd:
        put(f"{stick}/bins/{n}/x", n.encode())
        put(f"{stick}/files/{n}", n.encode())
    for how in ("skip", "both"):
        fresh()
        put(f"{data}/Photos/Recycle bin/old", b"deleted")
        put(f"{data}/Photos/lost+found/old", b"found")
        for source in ("bins", "files"):
            j = go("", source, how=how)
            assert j["state"] == "done" and (j["files"], j["renamed"], j["there"]) == (len(odd), len(odd), 0), (source, how, j)
        now = tree(f"{data}/Photos")
        assert {k: v for k, v in now.items() if k.startswith(("Recycle bin/", "lost+found/"))} == {"Recycle bin/old": b"deleted", "lost+found/old": b"found"}, now
        tops = {k for k in now if "/" not in k} - {"2026", "Recycle bin", "lost+found"}
        assert len(tops) == 2 * len(odd) and all(re.search(r" \(\d+\)$", k) for k in tops), tops
    # Others that only look a bit like it keep their names
    for n in ("Recycle bins", "Recycle  bin", "lost+foun", "\u00ad", "st"):
        put(f"{stick}/near/{n}/x", b"x")
    fresh()
    j = go("", "near")
    assert j["renamed"] == 0 and set(os.listdir(f"{data}/Photos")) == {"2026", "Recycle bins", "Recycle  bin", "lost+foun", "\u00ad", "st"}, (j, os.listdir(f"{data}/Photos"))

    # No way out, on neither side
    put(f"{top}/secret", b"secret")
    os.symlink("..", f"{stick}/up")
    os.symlink(top, f"{data}/Photos/out")
    os.symlink("2026", f"{data}/Photos/other")
    for into, source, names in (("2026", "..", ["secret"]), ("2026", "up", ["secret"]), ("2026", "DCIM/../..", ["secret"]), ("2026", "", [".."]), ("2026", "", ["../secret"]), ("2026", "", ["."]),
                                ("2026", "", ["DCIM/100"]), ("out", "", ["note.txt"]), ("other", "", ["note.txt"]), ("..", "", ["note.txt"]), ("/", "", ["note.txt"]), ("no", "", ["note.txt"]),
                                ("2026", "no", ["note.txt"]), ("2026", "", ["gone"])):
        shutil.rmtree(f"{data}/Photos/2026")
        os.makedirs(f"{data}/Photos/2026")
        before = tree(f"{data}/Photos/2026")
        j = go(into, source, *names)
        assert j["state"] in ("failed", "doubt") and j["files"] == 0 and tree(f"{data}/Photos/2026") == before, (into, source, names, j)
    assert not os.path.exists(f"{top}/note.txt") and not os.path.exists(f"{data}/note.txt")
    j = go("2026", "", "up")
    assert (j["files"], j["skipped"]) == (0, 1), j
    assert go("", "", "note.txt", share="../data/Photos")["state"] == "failed"

    # Names: strange ones, long ones, too many folders inside each other
    names = ["trailing. ", "CON", "a:b", "ü" * 127, "x" * 251 + ".jpg", "new\nline", 'quo"te\\', "\U0001f600", "-rf"]
    for n in names:
        put(f"{stick}/names/{n}", n.encode())
    os.close(os.open(f"{stick}/names/".encode() + b"\xff\xfe", os.O_CREAT | os.O_WRONLY))
    fresh()
    j = go("", "", "names")
    assert j["files"] == len(names) + 1 and j["state"] == "done" and run("diff", "-r", f"{stick}/names", f"{data}/Photos/names").returncode == 0, j
    j = go("", "", "names", how="both")
    now = set(os.listdir(f"{data}/Photos/names"))
    assert j["renamed"] == len(names) + 1 and len(now) == 2 * len(names) + 2 and {"ü" * 125 + " (2)", "x" * 247 + " (2).jpg", "a:b (2)"} <= now, (j, now)
    put(f"{stick}/deep/" + "/".join(["n"] * 70) + "/x", b"x")
    put(f"{stick}/long/" + "/".join(["n" * 250] * 14) + "/x", b"x")
    put(f"{stick}/zz", b"after them")
    os.makedirs(f"{data}/Photos/" + "/".join(["m" * 240] * 3))
    j = go("/".join(["m" * 240] * 3), "", "deep", "long", "zz")
    assert j["state"] == "doubt" and j["failed"] == 2 and "too many folders" in j["message"] and j["files"] == 1, j
    # One that cannot be read is named and does not end the copy
    if os.getuid():
        put(f"{stick}/mixed/locked", b"x")
        os.chmod(f"{stick}/mixed/locked", 0)
        fresh()
        j = go("", "", "mixed")
        assert j["state"] == "doubt" and "Could not be copied: locked." in j["message"] and j["files"] == 4, j
        os.unlink(f"{stick}/mixed/locked")

    # "Cancel", and a NAS that stops at any moment: every file is whole
    fresh()
    put(stop, b"")
    j = go("", "", "DCIM")
    assert j["state"] == "stopped" and j["files"] == 0 and not j["message"] and tree(f"{data}/Photos") == {"2026": None}, j
    os.unlink(stop)
    for i in range(12):
        put(f"{stick}/many/{i}", os.urandom(20 << 20))
    for i in range(300):
        put(f"{stick}/many/small/{i}", b"%d" % i * 1000)
    r = random.Random(4)
    for n in range(10):
        fresh()
        p = subprocess.Popen([tool, *args("", "", ["many"], "skip")], stderr=subprocess.DEVNULL)
        time.sleep(r.random() * 1.5)
        if n % 2:
            p.kill()
        else:
            put(stop, b"")
        p.wait()
        if not n % 2:
            assert json.load(open(status, encoding="utf-8"))["state"] in ("stopped", "done")
            os.unlink(stop)
        for d, _, files in os.walk(f"{data}/Photos/many"):
            for f in files:
                p = os.path.join(d, f)
                assert open(p, "rb").read() == open(os.path.join(stick, os.path.relpath(p, f"{data}/Photos")), "rb").read(), f"{p} is not whole"
    j = go("", "", "many")
    assert j["state"] == "done" and run("diff", "-r", f"{stick}/many", f"{data}/Photos/many").returncode == 0, j

    # What is read back is different: such a file never gets its name
    fresh()
    j = go("", "", "many", program=tool + "-bad", FLIP="5")
    assert j["state"] == "failed" and "not the same" in j["message"] and j["files"] == 0 and not [v for v in tree(f"{data}/Photos").values() if v is not None], j
    # The folder is not where it was any more at the end
    put(f"{stick}/slow/bad", b"x")
    put(f"{stick}/slow/good", b"good")
    fresh()
    p = subprocess.Popen([tool + "-bad", *args("2026", "", ["slow"], "skip")], stderr=subprocess.DEVNULL, env=dict(os.environ, SLOW="1"))
    time.sleep(0.5)
    os.rename(f"{data}/Photos/2026", f"{data}/Photos/moved")
    p.wait()
    j = json.load(open(status, encoding="utf-8"))
    assert j["state"] == "doubt" and "Could not be copied: bad." in j["message"] and "was moved or deleted meanwhile" in j["message"] and os.path.exists(f"{data}/Photos/moved/slow/good"), j
    # The same with a folder that this copy has made, or that was there and gets more
    os.unlink(f"{stick}/slow/bad")
    put(f"{stick}/slow/in/bad", b"x")
    for there in (False, True):
        for moved in ("slow", "slow/in"):
            fresh()
            if there:
                os.makedirs(f"{data}/Photos/2026/slow/in")
            p = subprocess.Popen([tool + "-bad", *args("2026", "", ["slow"], "skip")], stderr=subprocess.DEVNULL, env=dict(os.environ, SLOW="1"))
            time.sleep(0.5)
            os.rename(f"{data}/Photos/2026/{moved}", f"{data}/Photos/moved")
            p.wait()
            j = json.load(open(status, encoding="utf-8"))
            assert j["state"] == "doubt" and "was moved or deleted while it was filled" in j["message"], (there, moved, j)


def seals():
    """What the web page seals (web/featherd/ui/seal.js), and only that, can be opened. Needs node"""
    js = open(os.path.join(HERE, "..", "web", "featherd", "ui", "seal.js"), encoding="utf-8").read()

    def key():
        return run(tool, "seal-key", check=True).stdout.split()

    def seal(public, text):
        code = js + "\nprocess.stdout.write(seal(process.argv[1], process.argv[2]));"
        s = run("node", "-e", code, public, text, check=True).stdout
        assert re.fullmatch("s:[A-Za-z0-9_-]+", s), s
        assert len(text) < 9 or text.encode() not in base64.urlsafe_b64decode(s[2:] + "==="), s
        return s[2:]

    def unseal(private, sealed):
        return run(tool, "unseal", input=f"{private} {sealed}\n")
    if not shutil.which("node"):
        print("SKIPPED: no node, so the seal of the page was not tested")
        return
    r = random.Random(3)
    for text in ("1234 5678 1234 5678", "x", "ä€😀 " * 9, "y" * 63, "y" * 64, "y" * 65, "[Interface]\nPrivateKey = " + "z" * 4400):
        for _ in range(4):
            private, public = key()
            s = seal(public, text)
            x = unseal(private, s)
            assert x.returncode == 0 and x.stdout == text, (text, x)
            assert seal(public, text) != s, "twice the same seal"
            i = r.randrange(len(s))
            bad = s[:i] + ("A" if s[i] != "A" else "B") + s[i + 1:]
            # The highest bit of a public key means nothing. That is part of X25519, but our seal covers it all the same
            for wrong in (bad, s[:-4], s + "AAAA", "", "A" * 64, "A" * 80, s[:64], s + "="):
                x = unseal(private, wrong)
                assert x.returncode == 1 and not x.stdout, (text, wrong[:80], x)
            x = unseal(key()[0], s)
            assert x.returncode == 1 and not x.stdout, "opened with another key"
    # RFC 7748, section 6.1: the same arithmetic as everybody else
    k = "77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a"
    assert unseal(k, seal("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a", "abc")).stdout == "abc"


if __name__ == "__main__":
    try:
        build(sys.argv[1])
        for f in (partitions, signatures, seals, copy, whose_stick, hostile, not_new_but_different, every_one_is_compared, not_complete, unclean, idle, table, moved, many, goes_wrong, pick):
            if sys.argv[2:] and f.__name__ not in sys.argv[2:]:
                continue
            f()
            print("ok   ", f.__name__)
    finally:
        shutil.rmtree(work)
