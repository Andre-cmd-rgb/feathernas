#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""sizes.py NM_OUTPUT     what a Rust program is made of, from `nm -SC`: bytes per module, and the largest functions"""
import collections
import re
import sys

rows = []
for line in open(sys.argv[1], errors="replace"):
    m = re.match(r"[0-9a-f]+ ([0-9a-f]+) \w (.*)", line)
    if m:
        rows.append((int(m.group(1), 16), m.group(2)))
by = collections.Counter()
for n, name in rows:
    m = re.search(r"(feather_ctl::\w+(?:::\w+)?|feather_common::\w+|std::\w+|core::\w+|alloc::\w+|gimli|addr2line|rustc_demangle|scrypt|sha2)", name)
    by[m.group(1) if m else "other"] += n
print(sum(n for n, _ in rows), "bytes with a name")
for k, n in by.most_common(45):
    print(f"{n:8} {k}")
print()
for n, name in sorted(rows, reverse=True)[:30]:
    print(f"{n:8} {name[:130]}")
