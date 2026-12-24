#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests feather-tool on the PC, compiled with the PC's own compiler: partition tables, update
signatures and the USB copy. Usage: test_tool.py MONOCYPHER_TAR [WORK]"""
import base64
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "rootfs", "package", "feather-tools", "src")
work = tempfile.mkdtemp(prefix="feather-tool-")
tool = os.path.join(work, "tool")
os.environ["PATH"] += ":/usr/sbin:/sbin"


def run(*a, **k):
    return subprocess.run(a, capture_output=True, text=True, **k)


def build(tar):
    subprocess.run(["tar", "-C", work, "--strip-components=1", "-xf", tar], check=True)
    m = os.path.join(work, "src")
    uid = f"-DFILES_UID={os.getuid()}"
    subprocess.run(["gcc", "-g", "-fsanitize=address,undefined", "-Wall", "-Wextra", "-Wno-format-truncation", "-Werror", "-std=gnu11", uid, f"-I{m}", f"-I{m}/optional", "-o", tool,
                    f"{SRC}/tool.c", f"{m}/monocypher.c", f"{m}/optional/monocypher-ed25519.c"], check=True)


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


def copy():
    a, b, st = f"{work}/stick", f"{work}/nas", f"{work}/status"
    os.makedirs(f"{a}/deep/er")
    os.makedirs(b)
    open(f"{a}/deep/er/file", "wb").write(os.urandom(700000))
    open(f"{a}/empty", "wb").close()
    os.symlink("/etc/passwd", f"{a}/link")
    os.symlink("/etc", f"{a}/dirlink")
    os.mkfifo(f"{a}/pipe")
    x = run(tool, "copy", a, f"{b}/new/one", st)
    j = json.load(open(st))
    assert x.returncode == 0 and j["state"] == "done" and (j["files"], j["skipped"]) == (2, 3), (x, j)
    assert run("diff", "-r", f"{a}/deep", f"{b}/new/one/deep").returncode == 0
    assert sorted(os.listdir(f"{b}/new/one")) == ["deep", "empty"]
    assert os.stat(st).st_mode & 0o777 == 0o644, "status file can be written by others"
    assert os.stat(f"{b}/new/one/deep/er/file").st_mode & 0o777 == 0o660
    for d in ("new", "new/one", "new/one/deep"):  # not for other accounts of the NAS
        assert os.stat(f"{b}/{d}").st_mode & 0o7777 == 0o2770, d
    x = run(tool, "copy", a, f"{b}/new/one", st)  # an existing folder is never touched
    assert x.returncode == 1 and json.load(open(st))["state"] == "failed", x
    os.symlink("/etc", f"{b}/trap")
    x = run(tool, "copy", a, f"{b}/trap", st)
    assert x.returncode == 1, "followed a link"
    # Sparse files stay sparse, unreadable files are named and do not end the copy
    with open(f"{a}/huge", "wb") as f:
        f.truncate(50 << 30)
        f.seek(20 << 30)
        f.write(b"in the middle")
    bad = 'a"b\\c\n\xe4' if os.getuid() else None
    if bad:
        for i in range(7):
            p = os.path.join(a, f"locked {i} ä {bad if i == 0 else ''}")
            open(p, "wb").close()
            os.chmod(p, 0)
    x = run(tool, "copy", a, f"{b}/two", st)
    j = json.load(open(st, encoding="utf-8"))
    assert j["state"] == "done" and j["files"] == 3, (x, j)
    if bad:
        assert j["failed"] == 7 and "locked" in j["message"] and "ä" in j["message"] and j["message"].endswith("and 2 more.") and x.returncode == 1, j
    got = os.stat(f"{b}/two/huge")
    assert got.st_size == 50 << 30 and got.st_blocks * 512 < 1 << 20, "a sparse file was blown up"
    with open(f"{b}/two/huge", "rb") as f:
        f.seek(20 << 30)
        assert f.read(13) == b"in the middle"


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
        for f in (partitions, signatures, copy, seals):
            f()
            print("ok   ", f.__name__)
    finally:
        shutil.rmtree(work)
