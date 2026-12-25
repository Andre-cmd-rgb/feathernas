#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Pulls the plug while files are deleted and replaced. run.sh kills the machine between the two calls.

before: keep deleting and replacing files that are safely on the disk, until the connection breaks
after:  every one of them must still be there, in its place or in the bin, with its content"""

import hashlib
import os
import sys

from smbtest import *

BASE = "/srv/ext4/Files"
NOTE = f"/tmp/power-cut-{PORT}"  # says that the files are on the disk
DIRS, FILES = 20, 150


def content(d, i):
    return f"T{d}-{i} " + "x" * 5000 + "\n"


def before():
    srv(f"cd {BASE} && find . -mindepth 1 -maxdepth 1 ! -name '{BIN}' -exec rm -rf {{}} + ; rm -rf '{BIN}'/*")
    c = Client("anna")
    for d in range(DIRS):
        c.mkdir("Files", f"d{d}")
    srv(f"""cd {BASE} && awk 'BEGIN {{ x = sprintf("%5000s", ""); gsub(" ", "x", x)
        for (d = 0; d < {DIRS}; d++) for (i = 0; i < {FILES}; i++) {{
            f = "d" d "/f" i; print "T" d "-" i " " x > f; close(f) }} }}'
        chown -R files:files d*; sync; echo 3 > /proc/sys/vm/drop_caches""")
    open(NOTE, "w").close()
    for i in range(FILES):
        for d in range(DIRS):
            if i % 3 == 2:
                c.write("Files", "new", f"N{d}-{i}\n".encode())
                c.rename("Files", "new", f"d{d}/f{i}", True)
            else:
                c.delete("Files", f"d{d}/f{i}", i % 3)
    print("everything was deleted before the power cut")


def after():
    os.remove(NOTE)
    want = {hashlib.md5(content(d, i).encode()).hexdigest(): (d, i) for d in range(DIRS) for i in range(FILES)}
    seen, in_bin = set(), 0
    for line in srv(f"cd {BASE} && find . -type f -exec md5sum {{}} +").splitlines():
        if line[:32] in want:
            seen.add(want[line[:32]])
            in_bin += BIN in line
    lost = sorted(set(want.values()) - seen)
    # A name that was replaced must exist at any time
    there = set(srv(f"cd {BASE} && ls -d d*/f*").split())
    gone = [n for d in range(DIRS) for i in range(2, FILES, 3) if (n := f"d{d}/f{i}") not in there]
    print(f"after the power cut: {len(seen)} of {len(want)} files found, {in_bin} of them in the bin, "
          f"{len(lost)} lost {lost[:10]}, {len(gone)} replaced names missing {gone[:10]}", flush=True)
    return bool(lost or gone)


if __name__ == "__main__":
    if sys.argv[1] == "after":
        sys.exit(after())
    try:
        before()
    except Exception as e:
        if not os.path.exists(NOTE):
            raise
        print("the connection broke:", type(e).__name__, e)
