#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Looks for new versions of everything the image is made of and writes them into the working tree.

  upstream.py OUTDIR      OUTDIR/upstream.patch (empty = nothing new), OUTDIR/body.md, OUTDIR/title

Only official sources. Signatures are checked with the keys in .github/keys, and only the keys listed
here count. The newest version is always downloaded and checked, also when we have it already: then our
own pinned checksum must match, otherwise this stops with an error.

Nothing found on the internet is ever run, and nothing but version numbers and checksums of a strict
form gets into a file. Needs gpg, xz and, for Debian's signature, debian-archive-keyring.
"""
import hashlib
import json
import lzma
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
KEYS = os.path.join(REPO, ".github", "keys")
GREG = "647F28654894E3BD457199BE38DBBDC86092693E"
SASHA = "E27E5D8A3403A2EF66873BBCDEA66FF797772CDC"
AUTOSIGNER = "B8868C80BA62A1FFFAF5FDA9632D3A06589DA6B1"  # signs kernel.org's list of checksums
ARNOUT = "18C7DF2819C1733D822D599EA500D6EE9CB0E540"
VERSION = re.compile(r"\d+(\.\d+){1,3}")
SHA256 = re.compile(r"[0-9a-f]{64}")
rows, remarks, links = [], [], []


def stop(text):
    print(f"::error title=Upstream check::{text}")
    sys.exit(1)


def get(url, limit=400 << 20):
    assert url.startswith("https://"), url
    request = urllib.request.Request(url, headers={"User-Agent": "feathernas-upstream-check"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=60) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                stop(f"{url} is larger than expected")
            return data
        except OSError as e:
            error = e
            print(f"  {url}: {e}, attempt {attempt + 1}", flush=True)
    stop(f"{url} cannot be read: {error}")


def order(version):
    return [int(x) for x in version.split(".")]


def newest(versions):
    versions = [v for v in versions if VERSION.fullmatch(v)]
    return max(versions, key=order) if versions else None


def gpg(keyring, signers, args, data=None):
    """Runs gpg with only our keys. Returns its output if one of the signers made a valid signature."""
    with tempfile.TemporaryDirectory() as home:
        os.chmod(home, 0o700)
        base = ["gpg", "--homedir", home, "--batch", "--quiet", "--no-auto-key-retrieve"]
        r = subprocess.run(base + ["--import", keyring], capture_output=True)
        if r.returncode:
            stop(f"gpg cannot read {keyring}: {r.stderr.decode(errors='replace')[-300:]}")
        status = os.path.join(home, "status")
        r = subprocess.run(base + ["--status-file", status] + args, input=data, capture_output=True)
        # The last word of VALIDSIG is the fingerprint of the main key
        good = re.findall(r"^\[GNUPG:\] VALIDSIG .* ([0-9A-F]{40})$", open(status).read(), re.M)
        if r.returncode or not good or not set(good) <= set(signers):
            stop(f"signature not valid or from somebody else: {' '.join(args)}: {r.stderr.decode(errors='replace')[-300:]}")
        return r.stdout


def clearsigned(url, keyring, signers):
    return gpg(os.path.join(KEYS, keyring), signers, ["--decrypt"], get(url)).decode()


def read(path):
    with open(os.path.join(REPO, path), encoding="utf-8") as f:
        return f.read()


def replace(path, pattern, new):
    """Exactly one place, else the file no longer looks the way this script knows."""
    text, n = re.subn(pattern, lambda m: m[1] + new, read(path), flags=re.M)
    if n != 1:
        stop(f"{path}: {n} places look like {pattern!r}, expected one")
    with open(os.path.join(REPO, path), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def one(path, pattern):
    found = re.findall(pattern, read(path), re.M)
    if len(found) != 1:
        stop(f"{path}: {len(found)} places look like {pattern!r}, expected one")
    return found[0]


def result(name, have, new, pinned, checked, how, link):
    """True if the files must change."""
    if not SHA256.fullmatch(checked) or not re.fullmatch(r"[0-9a-z.+-]{1,40}", new):
        stop(f"{name}: strange version or checksum")
    print(f"{name}: have {have}, newest {new}. {how}", flush=True)
    if new == have:
        if pinned != checked:
            stop(f"{name} {have}: OUR PINNED CHECKSUM IS NOT THE OFFICIAL ONE. Ours {pinned}, official {checked}")
        rows.append((name, have, "newest", how))
        return False
    rows.append((name, have, f"**{new}**", how))
    links.append(f"- {name}: {link}")
    return True


def linux():
    have = one("rootfs/versions.sh", r"^KERNEL=([0-9.]+)")
    series = ".".join(have.split(".")[:2])
    base = f"https://cdn.kernel.org/pub/linux/kernel/v{have.split('.')[0]}.x"
    for r in json.loads(get("https://www.kernel.org/releases.json"))["releases"]:
        if r["version"].startswith(series + "."):
            new = newest([r["version"]])
            if r["iseol"]:
                remarks.append(f"**Linux {series} has reached its end of life.** A new series must be chosen by hand.")
            break
    else:
        stop(f"kernel.org no longer lists Linux {series}. It has probably reached its end of life: choose a new series by hand")
    name = f"linux-{new}.tar.xz"
    sums = clearsigned(f"{base}/sha256sums.asc", "kernel.asc", [AUTOSIGNER])
    want = re.search(rf"^([0-9a-f]{{64}})  {re.escape(name)}$", sums, re.M)
    if not want:
        stop(f"kernel.org's signed list has no {name}")
    data = get(f"{base}/{name}")
    if hashlib.sha256(data).hexdigest() != want[1]:
        stop(f"{name} does not have the checksum of the signed list")
    # The maintainer signs the unpacked archive
    with tempfile.TemporaryDirectory() as d:
        open(f"{d}/sign", "wb").write(get(f"{base}/linux-{new}.tar.sign"))
        with open(f"{d}/tar", "wb") as f:
            f.write(lzma.decompress(data))
        gpg(os.path.join(KEYS, "kernel.asc"), [GREG, SASHA], ["--verify", f"{d}/sign", f"{d}/tar"])
    pinned = one("rootfs/versions.sh", r"^KERNEL_SHA256=([0-9a-f]{64})$")
    if result("Linux", have, new, pinned, want[1], "Signed by the maintainer of the stable series and by kernel.org", f"{base}/ChangeLog-{new}"):
        replace("rootfs/versions.sh", r"^(KERNEL=)[0-9.]+", new)
        replace("rootfs/versions.sh", r"^(KERNEL_SHA256=)[0-9a-f]{64}$", want[1])


def buildroot():
    have = one("rootfs/versions.sh", r"^BUILDROOT=([0-9.]+)")
    series = ".".join(have.split(".")[:2])
    page = get("https://buildroot.org/downloads/").decode(errors="replace")
    listed = set(re.findall(r"buildroot-(20\d\d\.\d\d(?:\.\d+)?)\.tar\.xz\.sign", page))
    new = newest(v for v in listed if v == series or v.startswith(series + "."))
    if not new:
        stop(f"buildroot.org has no {series} any more")
    name = f"buildroot-{new}.tar.xz"
    signed = clearsigned(f"https://buildroot.org/downloads/{name}.sign", "buildroot.asc", [ARNOUT])
    want = re.search(rf"^SHA256: ([0-9a-f]{{64}})  {re.escape(name)}$", signed, re.M)
    if not want:
        stop(f"the signed text for {name} has no SHA-256")
    if hashlib.sha256(get(f"https://buildroot.org/downloads/{name}")).hexdigest() != want[1]:
        stop(f"{name} does not have the signed checksum")
    lts = newest(v for v in listed if re.fullmatch(r"20\d\d\.02(\.\d+)?", v))
    if order(lts)[:2] > order(series):
        remarks.append(f"A newer long-term Buildroot exists: {lts}. Changing the series is a decision for a person.")
    pinned = one("rootfs/versions.sh", r"^BUILDROOT_SHA256=([0-9a-f]{64})")
    if result("Buildroot", have, new, pinned, want[1], "Signed by the Buildroot maintainer", f"https://gitlab.com/buildroot.org/buildroot/-/blob/{new}/CHANGES"):
        replace("rootfs/versions.sh", r"^(BUILDROOT=)[0-9.]+", new)
        replace("rootfs/versions.sh", r"^(BUILDROOT_SHA256=)[0-9a-f]{64}", want[1])


def package(name, folder, variable, new, url, file, how, link):
    mk, hashes = f"rootfs/package/{folder}/{folder}.mk", f"rootfs/package/{folder}/{folder}.hash"
    have = one(mk, rf"^{variable} = ([0-9.]+(?:[+]dfsg)?)$")
    old = file.replace(new, have)
    pinned = one(hashes, rf"^sha256  ([0-9a-f]{{64}})  {re.escape(old)}$")
    data = get(url)
    checked = how[0](data)
    if result(name, have, new, pinned, checked, how[1], link):
        replace(mk, rf"^({variable} = )[0-9.]+(?:[+]dfsg)?$", new)
        replace(hashes, rf"^(sha256  )[0-9a-f]{{64}}  {re.escape(old)}$", f"{checked}  {file}")


def equal(kind, want, name):
    def check(data):
        if hashlib.new(kind, data).hexdigest() != want:
            stop(f"{name} does not have the published checksum")
        return hashlib.sha256(data).hexdigest()
    return check


def ksmbd_tools():
    r = json.loads(get("https://api.github.com/repos/cifsd-team/ksmbd-tools/releases/latest"))
    new = newest([r["tag_name"]])
    if not new:
        stop(f"ksmbd-tools: the newest release is called {r['tag_name']!r}")
    file = f"ksmbd-tools-{new}.tar.gz"
    digest = next((a["digest"] or "" for a in r["assets"] if a["name"] == file), "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        stop(f"ksmbd-tools {new}: GitHub shows no checksum for {file}")
    package("ksmbd-tools", "ksmbd-tools-feather", "KSMBD_TOOLS_FEATHER_VERSION", new,
            f"https://github.com/cifsd-team/ksmbd-tools/releases/download/{new}/{file}", file,
            (equal("sha256", digest[7:], file), "Checksum from the project's GitHub release. The project does not sign"),
            f"https://github.com/cifsd-team/ksmbd-tools/releases/tag/{new}")


def monocypher():
    have = one("rootfs/package/feather-tools/feather-tools.mk", r"^FEATHER_TOOLS_VERSION = ([0-9.]+)$")
    page = get("https://monocypher.org/download/").decode(errors="replace")
    listed = set(re.findall(r'href="monocypher-(\d+\.\d+\.\d+)\.tar\.gz"', page))
    major = have.split(".")[0] + "."
    new = newest(v for v in listed if v.startswith(major))
    if not new:
        stop(f"monocypher.org lists no version {major}x")
    if newest(listed) != new:
        remarks.append(f"Monocypher {newest(listed)} exists. A new main version may need changes in tool.c, so it is not taken automatically.")
    file = f"monocypher-{new}.tar.gz"
    sha512 = get(f"https://monocypher.org/download/{file}.sha512", 1000).decode().split()[0]
    package("Monocypher", "feather-tools", "FEATHER_TOOLS_VERSION", new, f"https://monocypher.org/download/{file}", file,
            (equal("sha512", sha512, file), "Checksum from the project's own site. The project does not sign"),
            "https://monocypher.org/changelog")


def wsdd2():
    # From Debian: InRelease is signed and has the checksum of the list, the list has that of the source
    base = "https://deb.debian.org/debian"
    keyring = "/usr/share/keyrings/debian-archive-keyring.gpg"
    with tempfile.TemporaryDirectory() as d:
        open(f"{d}/InRelease", "wb").write(get(f"{base}/dists/sid/InRelease"))
        r = subprocess.run(["gpgv", "--keyring", keyring, "--output", f"{d}/text", f"{d}/InRelease"], capture_output=True)
        if r.returncode:
            stop(f"Debian's signature is not valid: {r.stderr.decode(errors='replace')[-300:]}")
        text = open(f"{d}/text", encoding="utf-8").read()
    want = re.search(r"^ ([0-9a-f]{64}) +\d+ main/source/Sources\.xz$", text, re.M)
    data = get(f"{base}/dists/sid/main/source/Sources.xz")
    if not want or hashlib.sha256(data).hexdigest() != want[1]:
        stop("Debian's list of sources does not have the signed checksum")
    entries = [e for e in lzma.decompress(data).decode().split("\n\n") if re.search(r"^Package: wsdd2$", e, re.M)]
    found = [m for e in entries for m in re.findall(r"^ ([0-9a-f]{64}) \d+ wsdd2_([0-9.]+(?:\+dfsg)?)\.orig\.tar\.xz$", e, re.M)]
    if not found:
        stop("Debian no longer has wsdd2")
    sha, new = max(found, key=lambda m: order(m[1].removesuffix("+dfsg")))
    file = f"wsdd2_{new}.orig.tar.xz"
    package("wsdd2", "wsdd2", "WSDD2_VERSION", new, f"{base}/pool/main/w/wsdd2/{file}", file,
            (equal("sha256", sha, file), "In Debian's signed list of sources"), "https://tracker.debian.org/pkg/wsdd2")


def rust():
    have = one(".github/tools.env", r"^RUST=([0-9.]+)$")
    page = get("https://static.rust-lang.org/dist/channel-rust-stable.toml").decode()
    new = newest(re.findall(r'^\[pkg\.rust\]\nversion = "([0-9.]+) ', page, re.M))
    if not new:
        stop("the version of Rust cannot be read")
    print(f"Rust: have {have}, newest {new}")
    if order(new) > order(have):
        rows.append(("Rust (compiler)", have, f"**{new}**", "rustup checks what it downloads"))
        links.append(f"- Rust: https://github.com/rust-lang/rust/releases/tag/{new}")
        replace(".github/tools.env", r"^(RUST=)[0-9.]+$", new)
    else:
        rows.append(("Rust (compiler)", have, "newest", "rustup checks what it downloads"))


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    for check in (linux, buildroot, ksmbd_tools, monocypher, wsdd2, rust):
        check()
    diff = subprocess.run(["git", "-c", f"safe.directory={REPO}", "-C", REPO, "diff", "--no-ext-diff", "--", "rootfs", ".github/tools.env"],
                          check=True, capture_output=True).stdout
    changed = [f"{n} {new.strip('*')}" for n, _, new, _ in rows if new.startswith("**")]
    body = ["New versions of parts of featherNAS, found by the weekly check. Nothing is released by merging this.", "",
            "| Part | Now | Newest | How it was checked |", "|---|---|---|---|"]
    body += [f"| {n} | {have} | {new} | {how} |" for n, have, new, how in rows]
    if links:
        body += ["", "What changed:"] + links
    if remarks:
        body += ["", "Needs a person:"] + [f"- {r}" for r in remarks]
    body += ["", "Before merging: the runs **CI** and **Image** of this branch must be green (also listed below under the checks).",
             "To publish afterwards, push a version tag, see docs/releases.md."]
    title = "Update " + ", ".join(changed) if changed else "Nothing new"
    for name, text in (("upstream.patch", diff.decode()), ("body.md", "\n".join(body) + "\n"), ("title", title[:200] + "\n")):
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    print(title)
    for r in remarks:
        print(f"::warning title=Upstream check::{r}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(body) + "\n")


if __name__ == "__main__":
    main()
