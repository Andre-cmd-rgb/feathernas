#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Readable report of cachealias.so: cachealias-report.py REPORT System.map [function pattern]"""
import bisect
import re
import sys

syms = []
for line in open(sys.argv[2]):
    a, t, n = line.split()
    if t in "tT":
        syms.append((int(a, 16), n))
syms.sort()
keys = [a for a, _ in syms]


def name(s):
    a = int(s, 16)
    i = bisect.bisect_right(keys, a) - 1
    return f"{syms[i][1]}+{a - syms[i][0]:#x}" if a and 0 <= i and a - syms[i][0] < 1 << 16 else "-" if not a else s


pattern = re.compile(sys.argv[3] if len(sys.argv) > 3 else "")
seen = {}
for line in open(sys.argv[1]):
    if line[0] == "#":
        print(line.strip())
        continue
    kind, *f = line.split()
    f = dict(x.split("=") for x in f)
    text = f"{kind:14} {name(f['pc']):44} from {name(f['caller']):42} other side {name(f['other'])}"
    if pattern.search(text):
        key = re.sub(r"\+0x[0-9a-f]+", "", text)
        n, va = seen.get(key, (0, f["va"]))
        seen[key] = n + int(f["count"]), va
for key, (n, va) in sorted(seen.items(), key=lambda x: -x[1][0]):
    print(f"{n:8} x {key}   e.g. at {va}")
print(f"{len(seen)} kinds of finding")
