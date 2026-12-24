#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Makes zip files as a provider would send them and runs test_page.js on them. Needs node."""
import base64
import os
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCo="


def conf(i):
    public = base64.b64encode(bytes([i % 251 + 1, i // 251 + 1] * 16)).decode()
    return (f"[Interface]\n# Device: Happy Seal\nPrivateKey = {KEY}\nAddress = 10.66.1.2/32,fc00:bbbb:bbbb:bb01::1:101/128\nDNS = 10.64.0.1\n\n"
            f"[Peer]\nPublicKey = {public}\nAllowedIPs = 0.0.0.0/0,::0/0\nEndpoint = 193.{i // 250 + 1}.127.{i % 250 + 1}:51820\n")


def make(path, names, how=zipfile.ZIP_DEFLATED, folder=""):
    with zipfile.ZipFile(path, "w", how) as z:
        for i, n in enumerate(names):
            z.writestr(f"{folder}{n}.conf", conf(i))


with tempfile.TemporaryDirectory() as t:
    swiss = [f"ch-{'zrh' if i < 9 else 'gva'}-wg-{i if i < 9 else i - 8:03}" for i in range(14)]
    make(f"{t}/packed.zip", swiss)
    make(f"{t}/plain.zip", swiss, zipfile.ZIP_STORED, "mullvad/")
    make(f"{t}/all.zip", swiss + [f"us-nyc-wg-{i:03}" for i in range(300)] + [f"se-got-wg-{i:03}" for i in range(200)] + [f"gb-lon-wg-{i:03}" for i in range(49)])
    with zipfile.ZipFile(f"{t}/empty.zip", "w") as z:
        z.writestr("readme.txt", "nothing")
    data = open(f"{t}/packed.zip", "rb").read()
    open(f"{t}/cut.zip", "wb").write(data[: len(data) // 2])
    sys.exit(subprocess.run(["node", f"{HERE}/test_page.js", t]).returncode)
