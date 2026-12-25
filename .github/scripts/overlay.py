#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""For a quick look at single tests without building an image: what differs from a commit whose image is finished already,
as an archive that the emulated kernel puts over that image (OVERLAY in tests/emu.py).

  overlay.py check COMMIT TEST...           can these tests be answered like this? If not, it says why and ends with 1.
                                            Prints "web" if the web programs have to be made first (web.sh arm $WEB_DIST)
  overlay.py make COMMIT OUT                the archive. Env: WEB_DIST

Never a result: the image that people get is built and tested as a whole afterwards, see docs/releases.md."""
import io
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
plan = __import__("emulator-tests")

# As rootfs/post-build.sh does it. What is in none of these lines, and may matter for a test, needs a new image
PLACES = [
    (r"rootfs/overlay/(.+)", r"\1"),
    (r"boot/(boot-ctl|layout\.conf)", r"usr/lib/feather/\1"),
    (r"boot/image/(rescue-once|start-guard)", r"usr/lib/feather/\1"),
    (r"rootfs/(update\.pub)", "etc/feather-update.pub"),
]
WEB = {"featherd": "usr/bin/featherd", "feather-ctl": "usr/lib/feather/feather-ctl"}
# The tests always come from this commit. And boot/boot-ctl is made from the other two, CI looks whether it fits them
HERE = r"tests/(?!qemu-extra\.config)|boot/common/|boot/image/boot-ctl\.in$"


def look(commit):
    """-> [(file here, file on the NAS)], are the web programs different, what cannot be done"""
    files, web, cannot = [], False, []
    for line in plan.git("diff", "--name-status", "--no-renames", commit, "HEAD").splitlines():
        how, path = line.split("\t", 1)
        place = next((re.sub(p, to, path) for p, to in PLACES if re.fullmatch(p, path)), None)
        if place and how == "D":
            cannot.append(f"{path} was deleted, and an archive can only add files")
        elif place:
            files.append((path, place))
        elif path.startswith("web/") and not re.match(r"web/(tests/|.*\.md$)", path):
            web = True
        elif plan.kind(path) not in ("none", "runner", "tests.py") and not re.match(HERE, path):
            cannot.append(f"{path} needs a new image")
    return files, web, cannot


def cpio(files):
    """[(name, content, mode)] -> archive in the format of the kernel. Everything belongs to root"""
    out = io.BytesIO()
    folders = sorted({"/".join(n.split("/")[:i]) for n, _, _ in files for i in range(1, n.count("/") + 1)})
    entries = [(f, b"", 0o40755) for f in folders] + [(n, c, 0o100000 | m) for n, c, m in files] + [("TRAILER!!!", b"", 0)]
    for number, (name, content, mode) in enumerate(entries, 1):
        name = name.encode() + b"\0"
        fields = (number, mode, 0, 0, 1, 0, len(content), 0, 0, 0, 0, len(name), 0)
        for part in (b"070701" + b"".join(b"%08X" % f for f in fields) + name, content):
            out.write(part)
            out.write(bytes(-out.tell() % 4))
    return out.getvalue()


def check(commit, tests):
    known = plan.functions()[1]
    files, web, cannot = look(commit)
    if not tests:
        cannot.append("name the tests, all of them would take as long as a full run")
    for t in tests:
        if t not in known:
            cannot.append(f"there is no test {t}")
        # With older images, or with a second one of this image in the other place: these have not the new files
        elif t in plan.APART or "update" in plan.TESTS.get(t, (0, "update"))[1].split():
            cannot.append(f"{t} is about the image itself")
    if cannot:
        sys.exit("No quick run: " + "; ".join(cannot))
    print("web" if web else "")


def make(commit, out):
    files, web, cannot = look(commit)
    if cannot:
        sys.exit("; ".join(cannot))
    entries = []
    for path, place in files:
        with open(os.path.join(plan.REPO, path), "rb") as f:
            content = f.read()
        entries.append((place, content, 0o755 if content.startswith(b"#!") else 0o644))
    if web:
        dist = os.environ["WEB_DIST"]
        for name, place in WEB.items():
            with open(os.path.join(dist, name), "rb") as f:
                entries.append((place, f.read(), 0o755))
        for folder, _, names in os.walk(os.path.join(dist, "usr")):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    entries.append((os.path.relpath(os.path.join(folder, name), dist).replace(os.sep, "/"), f.read(), 0o644))
    with open(out, "wb") as f:
        f.write(cpio(entries))
    print(f"{len(entries)} files over the image of {commit[:7]}: {' '.join(e[0] for e in entries)}")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "check":
        check(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) == 4 and sys.argv[1] == "make":
        make(*sys.argv[2:])
    else:
        sys.exit(__doc__)
