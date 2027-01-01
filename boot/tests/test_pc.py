#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""mkenv.py and mkimage.py with made-up data. Needs nothing but Python."""
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "pc")]
import mkenv
import mkflash
import mkimage

STOCK = [("baudrate", "115200"), ("bootargs", mkenv.STOCK_ARGS), ("bootcmd", mkenv.STOCK_CMD),
         ("ethaddr", "00:50:43:00:00:00"), ("bootdelay", "1"), ("enaMonExt", "no")]


def block(pairs):
    return mkenv.build(pairs)[0]


class Settings(unittest.TestCase):
    def refused(self, data, word):
        with self.assertRaises(SystemExit) as e:
            mkenv.make(data)
        self.assertIn(word, str(e.exception))

    def test_round_trip(self):
        self.assertEqual(mkenv.parse(block(STOCK))[0], STOCK)

    def test_only_bootcmd_changes(self):
        new = dict(mkenv.parse(mkenv.make(block(STOCK))[0])[0])
        for n, v in STOCK:
            self.assertEqual(new[n], "run fn_boot" if n == "bootcmd" else v)
        self.assertEqual(sorted(set(new) - set(dict(STOCK))), sorted(n for n, _ in mkenv.script()))
        self.assertTrue(new["fn_stock"].endswith(";" + mkenv.STOCK_CMD))

    def test_output_is_a_valid_block(self):
        new = mkenv.make(block(STOCK))[0]
        self.assertEqual(len(new), 262144)
        self.assertEqual(struct.unpack("<I", new[:4])[0], zlib.crc32(new[4:4096]))
        self.assertEqual(new[4096:], b"\xff" * (262144 - 4096))

    def test_same_input_same_output(self):
        self.assertEqual(mkenv.make(block(STOCK)), mkenv.make(block(STOCK)))

    def test_every_single_bit_error_is_noticed(self):
        good = block(STOCK)
        for i in list(range(0, 300)) + [4095]:
            bad = bytearray(good)
            bad[i] ^= 1 << (i % 8)
            self.refused(bytes(bad), "checksum")

    def test_refusals(self):
        good = block(STOCK)
        self.refused(good[:-1], "bytes, expected")
        self.refused(b"\xff" * 262144, "checksum")
        self.refused(b"\0" * 262144, "checksum" if zlib.crc32(b"\0" * 4092) else "")
        self.refused(block([(n, "run other" if n == "bootcmd" else v) for n, v in STOCK]), "not the stock")
        self.refused(block([(n, v + " quiet" if n == "bootargs" else v) for n, v in STOCK]), "not the stock")
        self.refused(block([p for p in STOCK if p[0] != "bootcmd"]), "not the stock")
        self.refused(block(STOCK + [("baudrate", "9600")]), "twice")
        self.refused(mkenv.make(good)[0], "not the stock")
        self.refused(good[:5000] + b"x" + good[5001:], "unknown data")
        self.refused(block(STOCK + [("big%d" % i, "x" * 1000) for i in range(3)]), "only 4092 fit")

    def test_limits_of_this_uboot(self):
        for name, value in mkenv.script():
            self.assertLess(len(value), 1024, name)
            for command in value.split(";"):
                self.assertLessEqual(len(command.split()), 32, name)

    def test_uart1_is_never_part_of_a_condition(self):
        """`uart1` always reports failure, so a variable with it can only be the last one of a `run`."""
        script = dict(mkenv.script())
        with_uart = {n for n, v in script.items() if "uart1" in v}
        for name, value in script.items():
            for command in value.split(";"):
                w = command.split()
                if w[0] == "run":
                    self.assertFalse(with_uart & set(w[1:-1]), name)

    def test_nothing_writes_flash(self):
        for name, value in mkenv.script():
            for word in ("saveenv", "erase", "protect", "sflash", "bubt", "resetenv"):
                self.assertNotIn(word, value, name)
            for command in value.split(";"):
                if command.startswith("cp"):
                    self.assertTrue(command.split()[2].startswith(("0x8", "0xa")), command)

    def test_variables_for_the_nas(self):
        with open(os.path.join(HERE, "..", "uboot-flash.txt"), encoding="ascii") as f:
            self.assertEqual(f.read(), mkflash.names(), "run boot/pc/join.sh")

    def test_the_saved_flash_is_behind_the_images(self):
        n = {k: int(v) for k, v in mkenv.L.items() if v.isdigit()}
        self.assertLessEqual(n["SLOT_b"] + n["SLOT_SECTORS"], n["SAVED_HEAD"])
        self.assertLess(n["SAVED_HEAD"], n["SAVED"])
        self.assertEqual(n["SAVED_SECTORS"] * 512, mkflash.SIZE)
        self.assertLessEqual(n["SAVED"] + n["SAVED_SECTORS"], n["AREA_SECTORS"])

    def test_area_numbers(self):
        n = {k: int(v) for k, v in mkenv.L.items() if v.isdigit()}
        places = [(n["HEAD"], 1), (n["FLAG_a"], 1), (n["INFO_a"], 1), (n["FLAG_b"], 1), (n["INFO_b"], 1), (n["FLAG_keep"], 1),
                  (n["CHANGES"], 1), (n["PROBE"], 8), (n["PARTNER"], 8),
                  (n["SETTINGS_0"], n["SETTINGS_SECTORS"]), (n["SETTINGS_1"], n["SETTINGS_SECTORS"]),
                  (n["SLOT_a"], n["SLOT_SECTORS"]), (n["SLOT_b"], n["SLOT_SECTORS"])]
        end = 0
        for start, count in places:
            self.assertGreaterEqual(start, end)
            self.assertEqual(start % 8, 0)
            end = start + count
        self.assertLessEqual(end, n["AREA_SECTORS"])
        # inside QNAP's swap partition (1060296, 1060284 sectors), before its mirror header at the end
        self.assertGreater(n["AREA_LBA"], 1060296)
        self.assertLess(n["AREA_LBA"] + n["AREA_SECTORS"], 1060296 + 1060256)
        self.assertEqual(n["AREA_LBA"] + n["AREA_SECTORS"], 2097152)


class Image(unittest.TestCase):
    kernel = b"\0" * 0x24 + b"\x18\x28\x6f\x01" + bytes(range(256)) * 40

    def make(self, data=None):
        data = self.kernel if data is None else data
        b = mkimage.header(data, "t", 1) + data
        return b + b"\0" * (-len(b) % 512)

    def test_good(self):
        self.assertIsNone(mkimage.problem(self.make()))

    def test_problems(self):
        good = self.make()
        low = struct.pack(mkimage.HEAD, 0x27051956, 0, 0, len(self.kernel), 0x8000, 0x8000, zlib.crc32(self.kernel), 5, 2, 2, 0, b"")
        low = low[:4] + struct.pack(">I", zlib.crc32(low)) + low[8:] + self.kernel
        for bad, word in ((good + b"\0", "sectors"), (good + b"\0" * 512, "header says"), (good[:70] + b"!" + good[71:], "data checksum"),
                          (good[:33] + b"!" + good[34:], "header checksum"), (b"\0" * 512, "not a uImage"), (good[:-1] + b"!", "behind"),
                          (low + b"\0" * (-len(low) % 512), "load address"), (self.make(b"x" * 999), "not a zImage")):
            self.assertIn(word, mkimage.problem(bad) or "accepted")
        self.assertIn("larger", mkimage.problem(good, 512) or "accepted")


class Bundle(unittest.TestCase):
    def test_bundle(self):
        with tempfile.TemporaryDirectory() as t:
            for n, d in (("img", Image().make()), ("old", block(STOCK))):
                with open(t + "/" + n, "wb") as f:
                    f.write(d)
            sh = os.path.join(HERE, "..", "pc", "bundle.sh")
            p = subprocess.run(["sh", sh, t + "/img", t + "/old", t + "/out"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(open(t + "/out/new.bin", "rb").read(), mkenv.make(block(STOCK))[0])
            self.assertEqual(subprocess.run(["md5sum", "-c", "MD5SUMS"], cwd=t + "/out", capture_output=True).returncode, 0)
            self.assertNotEqual(subprocess.run(["sh", sh, t + "/old", t + "/old", t + "/out2"], capture_output=True).returncode, 0)
            self.assertNotEqual(subprocess.run(["sh", sh, t + "/img", t + "/old", HERE + "/inside"], capture_output=True).returncode, 0)
            self.assertFalse(os.path.exists(HERE + "/inside"))


class Version(unittest.TestCase):
    """rootfs/build.sh refuses a name that the flash memory would not give back. Every form that this repository makes has to pass"""
    top = os.path.join(HERE, "..", "..")

    def read(self, name):
        with open(os.path.join(self.top, name), encoding="utf-8") as f:
            return f.read()

    def accepted(self, version):
        test = re.search(r"^\[\[ \$VERSION =~ .*", self.read("rootfs/build.sh"), re.M)
        self.assertTrue(test, "rootfs/build.sh does not look at the name")
        return subprocess.run(["bash", "-c", test[0]], env=dict(os.environ, VERSION=version), capture_output=True).returncode == 0

    def said(self, script, **env):
        return subprocess.run(["bash", "-c", "echo " + script], env=dict(os.environ, **env), capture_output=True, text=True, check=True).stdout.strip()

    def test_all_that_we_make(self):
        forms = ["2026.12.26.1380", "2026.12.26.0", "2099.01.03"]                # a wish for the workflow Image, and the made-up one of the tests
        now = r"\$\(date -u \+%Y\.%m\.%d\)\.\$\(\(10#\$\(date -u \+%H%M\)\)\)"
        for name in ("image", "twin"):
            found = re.search(now, self.read(f".github/workflows/{name}.yml"))
            self.assertTrue(found, name)
            forms.append(self.said(found[0]))
        found = re.search(r'^echo "version=(.*)"$', self.read("scripts/release-version.sh"), re.M)
        self.assertTrue(found)
        forms += [self.said(found[1].replace('"', ""), when="1798329599", clock=c) for c in ("100", "2359")]
        forms.append(self.said(re.search(r"^export VERSION=\$\{VERSION:-(.*)\}$", self.read("rootfs/build.sh"), re.M)[1]))
        older = re.findall(r" version=([0-9][^ ]*) ", self.read(".github/scripts/older.sh"))
        part = re.search(r"VERSION=\$\{\d:-([^}]+)\}", self.read(".github/scripts/parts.sh"))
        self.assertTrue(len(older) >= 2 and part)
        forms += older + [part[1]]
        for v in forms:
            self.assertRegex(v, r"^20\d\d\.\d\d\.\d\d(\.\d+)?$")
            self.assertTrue(self.accepted(v), v)
            self.assertEqual(mkimage.header(b"", "feathernas-" + v, 1)[32:64].rstrip(b"\0").decode(), "feathernas-" + v)

    def test_others(self):
        for v in ("2026.12.24-mine", "2026.12.26.1380-mine"):
            self.assertTrue(self.accepted(v), v)
        for v in ("2026.12.26.1380-mine2", "2026.12.24_mine", "2026.12.24 mine", "2026.12.24+1", ""):
            self.assertFalse(self.accepted(v), v)


if __name__ == "__main__":
    unittest.main()
