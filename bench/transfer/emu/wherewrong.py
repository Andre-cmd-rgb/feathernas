#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""wherewrong.py GOT WANT [OTHER ...]    what is wrong with a copy, and where does the wrong content come from?

OTHER are files the content could have been mixed up with: an older version of the same file, files of other clients.
"""
import os
import sys

got, want = (open(f, "rb").read() for f in sys.argv[1:3])
others = {os.path.basename(f): open(f, "rb").read() for f in sys.argv[3:]}
MIB = 1 << 20

print(f"    size {len(got)}, wanted {len(want)}", end="")
n = min(len(got), len(want))
if got == want:
    print(", equal")
    sys.exit(0)
if got[:n] == want[:n]:
    print(f". Everything that is there is right, it ends {len(want) - len(got)} bytes too early"
          f" (at {n // MIB} MiB + {n % MIB})")
    sys.exit(1)

runs = []   # start and end of what is wrong, right pieces below 16 bytes in between do not count
for p in range(0, n, 4096):
    a, b = got[p:p + 4096], want[p:p + 4096]
    if a[:n - p] == b[:n - p]:
        continue
    for i in range(min(len(a), len(b))):
        if a[i] != b[i]:
            if runs and p + i - runs[-1][1] < 16:
                runs[-1][1] = p + i + 1
            else:
                runs.append([p + i, p + i + 1])
bytes_wrong = sum(got[i] != want[i] for s, e in runs for i in range(s, e))
print(f", {bytes_wrong} bytes wrong in {len(runs)} pieces, the first at {runs[0][0]}, the last at {runs[-1][1] - 1}")


def whose(s, e):
    """where the content of got[s:e] comes from"""
    part = got[s:e]
    if not any(part):
        return "zeros"
    if len(set(part)) == 1:
        return f"only {part[0]:#04x}"
    for name, data in [("the file itself", want), *others.items()]:
        if data is not want and data[s:e] == part:
            return f"{name}, same place"
        if len(part) >= 16:
            for probe in (s, (s + e) // 2 - 8):
                at = data.find(got[probe:probe + 16])
                if at >= 0:
                    same = data[at - (probe - s):at - (probe - s) + len(part)] == part
                    return f"{name}, from {at - (probe - s)} (shifted by {at - probe}){'' if same else ', in part'}"
    return "unknown: " + part[:32].hex()


for s, e in runs[:12]:
    print(f"      {s} to {e - 1}: {e - s} bytes, starts at page + {s % 4096}, MiB {s // MIB} + {s % MIB}: {whose(s, e)}")
if len(runs) > 12:
    print(f"      and {len(runs) - 12} more")
sys.exit(1)
