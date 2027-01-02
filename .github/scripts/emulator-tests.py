#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""tests/tests.py on many computers, several emulated NASes on each, and one report of all.

  emulator-tests.py plan OUT [KNOWN...]          which tests run, and where. KNOWN: results.json of earlier runs
                                                 Env: EVERYTHING=why  every test runs, for this reason
  emulator-tests.py run PLAN JOB IMAGE WORK OUT  the tests of one computer -> OUT/JOB/*.json and the logs of failed ones
                                                 Env: PREPARED=FOLDER  the prepared NAS, see "prepare". Without one this computer makes its own
  emulator-tests.py prepare IMAGE WORK FOLDER    makes the NAS that many tests begin with, for all computers of a run
  emulator-tests.py some IMAGE WORK OUT NAME...  the same without a plan, for single tests anywhere. "all" is every test
  emulator-tests.py report PLAN FOLDER REPORT RESULTS   FOLDER/*/*.json -> report.md and results.json.
                                                 Fails if a test failed, did not finish, or has no result at all
  emulator-tests.py before PLAN                  for a release: the earlier runs whose results it wants to count
  emulator-tests.py proven PLAN PROOF            and whether "proof" in image.sh has found that all of them had this image, but for its version
  emulator-tests.py check                        does the table below name every test, and only those that there are?

A test may be left out only if an earlier run has passed it with exactly the same input: its own code, and all files
that it depends on (KINDS and TESTS below). The report then says "not tested, unchanged since run NUMBER".
A few tests run every time.

A long test has parts, which run side by side: "way_back.2" is the second one of way_back. Each has a share of its cases (Suite.case() in
tests.py). It has passed only if every part has passed and every case was tried. One that is missing makes it red.
"""
import ast
import concurrent.futures
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time

import status

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
CODE = os.path.join(REPO, "tests", "tests.py")

# --- Which file belongs to what. The first line that fits counts. What fits nowhere is "base", and every test needs that ---
KINDS = [
    ("none", r"tests/twin/"),  # another machine, with a workflow of its own (twin.yml)
    # Not in the image either, but install_again runs these scripts, and the commands that the guide has for a new beginning
    ("installer", r"boot/qts/|docs/install\.md$"),
    ("boot", r"boot/tests/(flash_model|uboot_emu)\.py$"),  # what the emulated U-Boot does
    # Not in the image, and no test of the emulator reads them
    ("none", r"(docs|bench|LICENSES)/|.*\.md$|\.(git(ignore|attributes)|editorconfig|shellcheckrc)$|rootfs/patches-ksmbd-tools/test/|tests/vpn/|Makefile$|LICENSE|(boot|kernel/patches/shares)/tests/|boot/(docs|u-boot)/|tests/(run\.sh|test_(tool|halves|settings|tailscale)\.py|serve_for_windows\.py|endurance\.py)$"
             r"|web/tests/|web/dist/\.gitignore$|web/featherd/src/demo|web/feather-ctl/src/(files_)?tests|scripts/(release-|check)|rootfs/sizes\.sh$"),
    # Decides which tests run, where and how. After a change here, CORE shows that this still works
    ("runner", r"\.github/(workflows/image\.yml|scripts/((emulator-tests|artifacts|status|system-of)\.py|(plan|shared|kernels|older|parts)\.sh))$"),
    ("none", r"\.github/(workflows|ISSUE|dependabot|browsers|keys)|\.github/scripts/(?!(deps|image|buildroot|kernel|kernel-source|rust|web)\.sh)"),
    ("tests.py", r"tests/tests\.py$"),  # each test by itself, see code_of()
    ("emu.py", r"tests/emu\.py$"),  # what each test uses of it, see tools_of()
    ("odd_disk", r"tests/odd_disk\.py$"),  # both only for tests that name them, see ONLY_IF
    ("smb_raw", r"tests/smb_raw\.py$"),
    # Downloads and Tailscale, each: its signed part, its scripts and service, and their side of the web programs. Then what both of them use
    ("torrents", r"parts/torrents/|tests/swarm\.py$|rootfs/overlay/(usr/lib/feather/torrents$|etc/sv/torrents/)|web/(common|feather-ctl)/src/torrents\.rs$"
                 r"|web/featherd/src/(nas_)?downloads\.rs$"),
    ("tailscale", r"parts/tailscale/|rootfs/overlay/(usr/lib/feather/tailscale$|etc/sv/tailscale/)|web/(common|feather-ctl)/src/tailscale(\.rs$|/)"
                  r"|web/featherd/src/(nas_)?tailscale\.rs$"),
    ("parts", r"parts/|rootfs/overlay/usr/lib/feather/part$"),
    ("page", r"web/featherd/(ui/|build\.rs$)"),
    ("usb", r"web/feather-ctl/src/sticks?\.rs$"),
    ("files", r"web/(common|feather-ctl|featherd)/src/(files|kernel|rules|folders|nas_files|undo|zip)\.rs$|rootfs/overlay/etc/sv/files/"),
    ("web", r"web/|rootfs/overlay/etc/sv/(web|ctl)/"),
    ("boot", r"boot/"),
    ("shares", r"kernel/patches/shares/|rootfs/package/ksmbd-tools|rootfs/patches-ksmbd-tools/|rootfs/overlay/(etc/sv/ksmbd/|usr/share/feather/ksmbd)"),
    ("watch", r"rootfs/overlay/(usr/lib/feather/(watch|sharing)$|etc/sv/watch/)"),
    ("disks", r"rootfs/overlay/usr/lib/feather/(disks|bays|looking|disk-name)$"),
    ("settings", r"rootfs/overlay/usr/lib/feather/settings$"),
    ("network", r"rootfs/overlay/(usr/lib/feather/(network|dhcp|name|event)$|etc/(sv/(net|mdns|discover|time)|mdns\.d)/)|rootfs/package/(wsdd2|mdnsd)/"
                r"|rootfs/patches/(mdnsd/|busybox/\d+-udhcpc-)"),
    ("update", r"rootfs/overlay/usr/lib/feather/(update$|daily\.d/)|rootfs/(update\.pub|sign\.sh)$|rootfs/package/feather-tools/src/tool\.c$"),
    ("start", r"rootfs/overlay/(usr/lib/feather/(healthy|rearm|last-end)$|sbin/)"),
    ("usb", r"rootfs/overlay/usr/lib/feather/(usb-(copy|sticks|plugged|mount|open|pick)|button-copy)$|rootfs/package/feather-tools/src/usb\.c$"),
    ("board", r"rootfs/package/feather-tools/src/board\.c$|rootfs/overlay/etc/sv/board/"),
]
# A patch for the kernel belongs to what it changes, if that is one thing alone. "chips": what only the NAS has. The kernel of the emulator is made
# without it, so no test here can say anything about it
PATCHES = [
    ("shares", r"fs/smb/server/"),
    ("usb", r"fs/fat/"),
    ("network", r"drivers/net/wireguard/"),
    ("chips", r"arch/arm/boot/dts/marvell/|drivers/(crypto|net/ethernet)/marvell/"),
]
# These belong only to the tests with such a word in their code
ONLY_IF = {"odd_disk": r"\bodd\b", "smb_raw": r"\bsmb_raw\b"}

# --- The tests: how long they take in seconds (24 Dec 2026), what they depend on besides "base", and in how many parts they run if it is more
# than one. Then the seconds are those of the longest part ---
# CORE runs every time. APART needs the images of older versions
CORE = {"setup", "smb", "web_blank", "restart"}
APART = {"from_four_new", "from_four_used", "update_between"}
# The twin (x86 with KVM, much faster) answers a pull request, see twin.yml. So only CORE and the tests that need the ARM emulator run here for it, and all
# of them once on main. This is the one place that says so: the names of those tests. None: there is no twin, and everything runs here
ARM_ONLY = {"from_four_new", "from_four_used", "update_between", "no_disks", "update", "flash_cuts", "usb", "crash_report", "board"}
# These go through all steps from two foreign disks to a mirror themselves, and never begin with the prepared NAS
FROM_SCRATCH = {"setup", "smb", "degraded"}
# A release differs from what was tested before by its version alone (etc/feather-release: VERSION, BUILT, RELEASE), and that is proven, see "proof"
# in image.sh. Then only these run again: CORE, APART, what belongs to updates and to the signed part, each test whose code uses the version or
# a program that reads it, and the single ones here: they have to do with the date of the build, or with a system that replaces another one
OF_VERSION = {"update", "parts"}
OF_DATE = {"clock_of_2000", "clock_at_start", "clock_ahead", "install_again", "way_out_after_update", "out_during_update"}
READS_VERSION = r"feather-release|VERSION|BUILT|RELEASE|\bversion\(|flash-ctl"
TESTS = {
    "no_disks": (223, "boot settings network web start"),
    "built_in_key": (51, "settings"),
    "no_secrets": (97, "settings"),
    "foreign_disks": (249, "boot disks settings web"),
    "boot_tools": (151, "boot"),
    "unconfirmed": (200, "boot settings web start board"),
    "first_button": (533, "boot settings web start board network"),
    "restart_twice": (688, "boot settings watch start", 3),
    "second_copy": (590, "boot disks settings start update"),
    "exchanged_disk": (193, "boot disks settings"),
    "copy_and_setup": (352, "boot disks settings"),
    "crash_report": (201, "boot web start"),
    "fifteen_minutes": (197, "boot start board"),
    "way_back": (818, "boot watch settings start update network", 4),
    "install_one": (628, "boot disks settings shares web start update board"),
    "install_unequal": (916, "boot disks settings shares web start update board"),
    "install_again": (989, "boot disks settings shares web start board installer"),
    "web_blank": (536, "disks settings shares web files"),
    "full_page": (500, "shares disks settings web files"),
    "bin_days": (587, "disks settings shares web files"),
    "page_cut": (716, "disks settings shares web files", 3),
    "web_qnap": (524, "disks settings shares web files"),
    "many_files": (2325, "shares files", 2),
    "folder_rules": (252, "shares settings web files usb"),
    "rules_cut": (643, "shares settings web files"),
    "accounts": (187, "shares settings web files"),
    "reload_logins": (100, "shares watch"),
    "quiet_log": (150, "shares watch"),
    "others_keep_copying": (647, "shares settings web files watch"),
    "hanging_request": (157, "shares settings web files watch"),
    "standing_still": (400, "shares settings"),
    "whose_file": (180, "shares settings"),
    "people": (447, "shares settings web files"),
    "setup": (265, "disks settings shares web"),
    "smb": (231, "shares"),
    "small_files": (15, "shares"),
    "server_limits": (44, "shares"),
    "speed_switches": (90, "shares"),
    "signing_choice": (60, "shares web"),
    "ports": (76, "network shares web"),
    "names": (5, "network web"),
    "hostile": (81, "network shares web"),
    "restart": (144, "boot disks settings shares start"),
    "power_cut": (498, "disks settings shares"),
    "full": (91, "shares disks"),
    "no_example": (182, "shares settings web"),
    "degraded": (738, "disks watch settings web"),
    "split": (579, "disks watch settings web"),
    "replace": (486, "disks watch web board"),
    "replace_beside_spot": (534, "boot disks watch"),
    "loose_and_quiet": (311, "disks watch"),
    "replace_cut": (665, "boot disks watch", 2),
    "replace_cut_spot": (793, "boot disks watch", 2),
    "back_cut": (783, "boot disks watch", 4),
    "setup_cut": (825, "boot disks watch", 2),
    "lost_list": (506, "boot disks watch"),
    "late_disk": (481, "disks settings web"),
    "extra_disk": (481, "disks web"),
    "foreign_settings": (660, "boot disks settings network web", 4),
    "old_mark": (912, "boot disks settings web"),
    "copy_broken_off": (296, "boot disks settings"),
    "late_area": (300, "boot disks settings"),
    "unclear_disk": (506, "disks settings web", 3),
    "two_pairs": (646, "disks settings"),
    "separate_again": (614, "boot disks settings web", 3),
    "tried_disk": (857, "boot disks settings web", 2),
    "settings_everywhere": (500, "boot disks settings network web", 2),
    "moved_disks": (154, "boot disks settings network web shares"),
    "no_address": (367, "boot settings network web"),
    "late_settings": (330, "boot disks settings web"),
    "update": (329, "boot disks settings update start"),
    "update_server": (357, "update web settings"),
    "downloads": (810, "parts torrents files web network shares"),
    "downloads_cut": (841, "parts torrents files web network shares disks", 2),
    "downloads_lost": (707, "parts torrents files web network shares disks watch"),
    "downloads_twice": (696, "parts torrents files web network shares disks", 2),
    "downloads_full": (593, "parts torrents files web network shares disks"),
    "downloads_disk": (640, "parts torrents files web network shares disks watch"),
    "downloads_many": (630, "parts torrents files web network shares"),
    "tailscale": (600, "parts tailscale web network shares settings disks"),
    "update_between": (180, "boot settings update shares"),
    "flash_copies": (862, "boot settings update start web", 3),
    "flash_cuts": (649, "boot settings update start"),
    "flash_setup": (800, "boot disks settings start web", 2),
    "flash_broken": (900, "boot disks settings start web"),
    "flash_setup_cuts": (800, "boot disks settings start", 2),
    "flash_later_cuts": (800, "boot disks settings start", 3),
    "from_four_new": (306, "boot disks settings update shares web files network start"),
    "from_four_used": (441, "boot disks settings update shares web files network start"),
    "board": (188, "board web"),
    "buttons": (99, "board usb web"),
    "watchdog": (67, "board boot"),
    "no_programs": (329, "board boot"),
    "crash": (202, "boot"),
    "supervise": (30, "web"),
    "smart": (1, "board web"),
    "silent_disk": (599, "disks watch board web"),
    "sleep": (255, "disks watch board web"),
    "nightly": (292, "disks watch board web settings update"),
    "mute_from_start": (784, "boot disks watch board start settings", 2),
    "refusing_disk": (555, "disks watch board web shares"),
    "refusing_journal": (116, "disks watch shares"),
    "refusing_stretch": (534, "disks watch board web shares settings"),
    "unreadable_spot": (296, "disks watch shares"),
    "refusing_stripe": (267, "disks watch shares"),
    "bad_spots": (400, "disks watch shares", 3),
    "hung_server": (80, "watch shares board web"),
    "dead_services": (269, "watch shares board web files"),
    "only_reading": (693, "boot disks watch board web files shares settings"),
    "older_half_back": (693, "boot disks watch settings shares"),
    "filling_stopped": (700, "boot disks watch settings shares"),
    "third_disk": (836, "boot disks watch settings shares"),
    "parted_disk": (539, "boot disks watch settings shares"),
    "partner_notes": (742, "boot disks watch settings", 7),
    "dying_disk": (700, "boot disks watch settings shares"),
    "unreadable_alone": (500, "boot disks watch settings shares", 3),
    "refused_once": (500, "boot disks watch settings shares"),
    "only_on_partner": (600, "boot disks watch settings shares", 3),
    "only_on_partner_cut": (644, "boot disks watch settings shares", 3),
    "weak_source_loose": (657, "boot disks watch settings shares", 2),
    "weak_source_twice": (435, "boot disks watch settings shares"),
    "weak_source_ended": (599, "boot disks watch settings shares"),
    "weak_source_notes": (507, "boot disks watch settings shares"),
    "weak_source_notes_slow": (261, "boot disks watch settings shares"),
    "weak_source_restart": (552, "boot disks watch settings shares"),
    "weak_source_third": (680, "boot disks watch settings shares"),
    "swapped": (290, "disks web"),
    "not_read_at_once": (392, "boot disks watch", 2),
    "much_missed": (426, "disks watch web settings"),
    "weak_source_cut": (636, "boot disks watch settings shares", 3),
    "both_keep": (367, "boot disks watch settings shares"),
    "both_refuse": (667, "boot disks watch settings shares", 4),
    "torn_on_both": (606, "boot disks watch settings shares", 5),
    "cut_one_missing": (619, "boot disks settings shares"),
    "cut_filling": (484, "boot disks settings shares"),
    "single_to_mirror": (973, "disks watch settings", 5),
    "vanished": (209, "disks watch shares"),
    "vanished_apart": (188, "disks watch settings shares"),
    "failed_disk": (480, "disks settings watch web installer", 3),
    "begin_bad_disk": (369, "disks settings watch installer"),
    "bay_names": (352, "disks watch web settings"),
    "good_disk_pulled": (604, "disks watch web shares"),
    "older_used_more": (943, "boot disks watch settings start"),
    "newer_comes_late": (413, "boot disks watch settings start"),
    "clock_of_2000": (640, "boot disks watch settings start"),
    "twenty_starts": (1016, "boot disks watch settings start"),
    "stays_protected": (909, "boot disks watch settings start"),
    "newest_silent": (784, "boot disks watch settings start"),
    "way_out_after_update": (600, "boot disks watch settings start"),
    "out_during_update": (550, "boot disks watch settings start"),
    "clock_at_start": (336, "boot disks watch settings start network"),
    "clock_ahead": (550, "boot disks watch settings start"),
    "failed_alone": (350, "disks watch web shares"),
    "separate_hot": (400, "disks watch"),
    "separate_server": (300, "disks watch shares"),
    "separate_pulled": (211, "disks watch shares"),
    "separate_dying": (624, "disks watch board settings", 3),
    "separate_alone": (600, "disks watch shares web settings", 2),
    "separate_back": (1100, "disks watch shares web settings", 2),
    "big_dead": (480, "disks watch shares web settings"),
    "same_on_both": (72, "disks watch shares"),
    "watch_logic": (49, "watch disks"),
    "no_dhcp": (89, "network"),
    "flicker": (171, "network"),
    "fixed": (407, "network settings web"),
    "copy_flicker": (120, "network shares"),
    "moving": (260, "network shares web"),
    "early_question": (300, "network shares web"),
    "straight": (106, "network shares web"),
    "two_routers": (136, "network shares web"),
    "slow_routers": (211, "network shares web"),
    "odd_routers": (169, "network shares web"),
    "quiet_network": (850, "network"),
    "late_internet": (121, "network"),
    "fixed_taken": (76, "network watch web"),
    "usb": (393, "usb disks board web shares settings"),
    "usb_when": (483, "usb disks board web start settings"),
    "usb_trouble": (512, "usb disks board web watch", 3),
    "usb_silent": (700, "usb disks board web"),
    "usb_doubt": (254, "usb disks board web"),
    "usb_cards": (300, "usb disks board web"),
    "usb_damaged": (227, "usb disks board web", 3),
    "usb_two": (423, "usb disks board web"),
    "usb_around": (337, "usb disks board web"),
    "usb_parts": (426, "usb disks board web"),
    "usb_cloud": (250, "usb disks board web"),
    "usb_refused": (232, "usb disks board web"),
    "usb_press": (506, "usb disks board web"),
    "usb_moved": (313, "usb disks board web"),
    "usb_beyond": (301, "usb disks board web"),
    "usb_cuts": (900, "usb disks board web"),
    "usb_pick": (700, "usb disks board web files settings shares"),
    "usb_pick_names": (300, "usb disks board web files settings"),
    "usb_pick_ends": (900, "usb disks board web files settings", 3),
    "usb_many": (2113, "usb disks board web shares"),
    "idle": (314, "disks watch board settings start network"),
    "idle_new": (502, "disks watch board settings start network"),
}


# What a NAS loads by itself when somebody switches it on. A test that needs TORRENTS_IMAGE gets the part "torrents"
PARTS = sorted(os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(REPO, "parts", "*", "kind")))


def units(name):
    """What runs by itself: the test, or its parts"""
    many = TESTS[name][2] if len(TESTS.get(name, ())) > 2 else 1
    return [name] if many == 1 else [f"{name}.{i + 1}" for i in range(many)]


def test_of(unit):
    return unit.split(".")[0]


# So many emulators run on one computer with 4 processors. Measured on 24 Dec 2026, a start and the way to a finished mirror:
# one emulator 60 and 115 s, four 59 and 132 s. GitHub also has older computers, where three need 62 and 190 s.
# Its ARM computers are all alike. On 26 Dec 2026 the same 12 tests took 1210 s there with four emulators, 930 s with six and 810 s with eight, but
# with eight the slowest tests hit their time limits. On the others it was 1050 to 1410 s with four, and with six they hit them too (run 51867617479)
LANES = 6
LANES_X86 = 4
LANES_OLD = 3
LONG = 600  # seconds: the longest test of a computer comes first when the processor has too much to do, if it takes at least so long


def lanes():
    if os.environ.get("LANES"):
        return int(os.environ["LANES"])
    if platform.machine() != "aarch64":
        return LANES_OLD if "EPYC 7763" in processor() else LANES_X86
    return LANES


def processor():
    try:
        with open("/proc/cpuinfo", encoding="ascii", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


AIM = 360  # seconds that each lane should take. Fewer computers are taken if that is enough
MOST = 34  # computers at most. The account may have 40 at the same time, and CI and the browsers need some of them
WAIT = 100  # seconds until the prepared NAS is there and a computer that begins with it can begin
LIMIT = 50  # minutes for one test, and for idle also its waiting. A test that takes longer hangs, and says where


def git(*args):
    return subprocess.run(["git", "-c", f"safe.directory={REPO}", "-C", REPO, *args], check=True, capture_output=True, text=True).stdout


# --- What a test depends on ---

def functions(text=None):
    """tests.py (or an older text of it) taken apart: name of a function, class, constant or import -> its text and the names that it uses. And the tests: name -> (title, image that it needs)"""
    text = text or open(CODE, encoding="utf-8").read()
    parts, tests, rest = {}, {}, []
    for node in ast.parse(text).body:
        uses = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        source = ast.get_source_segment(text, node) or ""
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):  # a new import is no reason to repeat the tests that do not use it
            names = [(a.asname or a.name).split(".")[0] for a in node.names]
        else:
            names = [n.id for t in getattr(node, "targets", []) for n in ast.walk(t) if isinstance(n, ast.Name)]
        for d in getattr(node, "decorator_list", []):
            if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "test":
                tests[node.name] = ast.literal_eval(d.args[0])
                source = ast.get_source_segment(text, d) + "\n" + source
        for name in names:
            parts[name] = (parts.get(name, ("", set()))[0] + source + "\n", parts.get(name, ("", set()))[1] | uses)
        if not names:
            rest.append(source)
    if len(tests) != len(re.findall(r"^@test\(", text, re.M)):
        sys.exit("tests.py looks different than expected, not every test was found")
    for name, title in tests.items():
        need = re.findall(r"environ\.get\(\"(\w+_IMAGE)\"\)", code_of(name, parts))
        tests[name] = (title, need[0] if need else None)
    return parts, tests, "\n".join(rest)


def code_of(name, parts):
    """The text of a function and of all that it uses in this file, also over others"""
    seen, todo = {}, [name]
    while todo:
        n = todo.pop()
        if n in parts and n not in seen:
            seen[n] = parts[n][0]
            todo += parts[n][1]
    return "\n".join(seen[n] for n in sorted(seen))


def from_mirror(name, parts):
    """Does it go on with a NAS that has a mirror and an account? Then it can begin with the prepared one"""
    return name not in FROM_SCRATCH and "mirror" in {n.attr for n in ast.walk(ast.parse(code_of(name, parts))) if isinstance(n, ast.Attribute)}


def left_to_twin(name):
    return ARM_ONLY is not None and os.environ.get("GITHUB_EVENT_NAME") == "pull_request" and not os.environ.get("EVERYTHING") and name not in CORE | set(ARM_ONLY)


def by_version(name, parts):
    """Can the version of the image change the result of this test?"""
    return (name in CORE | APART | OF_DATE or name not in TESTS or bool(OF_VERSION & set(TESTS[name][1].split())) or bool(re.search(READS_VERSION, code_of(name, parts))))


def names(source):
    """All names in this code, also behind a dot and as a text"""
    nodes = list(ast.walk(ast.parse(textwrap.dedent(source))))
    return ({n.id for n in nodes if isinstance(n, ast.Name)} | {n.attr for n in nodes if isinstance(n, ast.Attribute)}
            | {n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier()})


def tools():
    """emu.py taken apart: name of a function or method -> its text and the names in it. And the rest, which every test has: constants, the head of each class,
    __init__() and its like, and the whole of a class that comes from another one, because who knows what that one calls"""
    text = open(os.path.join(os.path.dirname(CODE), "emu.py"), encoding="utf-8").read()
    parts, rest = {}, []

    def take(node):
        source = "\n".join([*("@" + (ast.get_source_segment(text, d) or "") for d in node.decorator_list), textwrap.dedent(ast.get_source_segment(text, node, padded=True))])
        old = parts.get(node.name, ("", set()))
        parts[node.name] = old[0] + source + "\n", old[1] | names(source) - {node.name}

    for node in ast.parse(text).body:
        if isinstance(node, ast.FunctionDef):
            take(node)
        elif isinstance(node, ast.ClassDef) and not node.bases and not node.decorator_list:
            rest.append(f"class {node.name}:")
            for n in node.body:
                if isinstance(n, ast.FunctionDef) and not n.name.startswith("__"):
                    take(n)
                else:
                    rest.append(ast.get_source_segment(text, n, padded=True))
        else:
            rest.append(ast.get_source_segment(text, node))
    return parts, rest, set().union(*(names(x) for x in rest if not x.startswith("class ") or "\n" in x))


def tools_of(used, parts, rest, always):
    """What code with these names can use of emu.py. A name counts for everything that is called so: too much rather than too little"""
    seen, todo = set(), [*used, *always]
    while todo:
        n = todo.pop()
        if n in parts and n not in seen:
            seen.add(n)
            todo += parts[n][1]
    return "\n".join([*rest, *(parts[n][0] for n in sorted(seen))])


def patched(path):
    """The files that a patch changes"""
    with open(os.path.join(REPO, path), encoding="utf-8", errors="replace") as f:
        return {x.split("\t")[0].strip()[6:] for x in f if re.match(r"(---|\+\+\+) [ab]/", x)}


def kind(path):
    """What this file belongs to. One that is gone belongs to what its name says"""
    if re.match(r"kernel/patches/(?!shares/).*\.patch$", path) and os.path.exists(os.path.join(REPO, path)):
        files = patched(path)
        return next((k for k, pattern in PATCHES if files and all(re.match(pattern, f) for f in files)), "base")
    return next((k for k, pattern in KINDS if re.match(pattern, path)), "base")


def keys():
    """test -> hash of everything that its result can depend on. And the tests"""
    parts, tests, rest = functions()
    files = {}
    for line in git("ls-tree", "-r", "HEAD").splitlines():
        about, path = line.split("\t", 1)
        files.setdefault(kind(path), []).append(f"{about} {path}")
    # The container has the emulator and the tools of the tests
    boxes = sorted(set(re.findall(r"debian:\S+@sha256:\w+", open(os.path.join(REPO, ".github/workflows/image.yml"), encoding="utf-8").read())))
    # What starts and judges the tests, in tests.py: main() and all that it uses. The names of tests in there are only names
    runner = code_of("main", {n: part for n, part in parts.items() if n not in tests})
    if "def main(" not in runner:
        sys.exit("tests.py looks different than expected, there is no main()")
    about_tools, out = tools(), {}
    common = names(rest) | names(runner)
    for name in tests:
        code = code_of(name, parts)
        # A test that is not in the table depends on everything
        kinds = {"base", *TESTS[name][1].split()} if name in TESTS else set(files) - {"none", "tests.py", "emu.py", "chips"}
        kinds |= {k for k, word in ONLY_IF.items() if re.search(word, code)}
        if name in CORE:
            kinds.add("runner")
        unknown = kinds - {k for k, _ in KINDS + PATCHES} - {"base"}
        if unknown:
            sys.exit(f"{name}: there is nothing called {unknown}")
        h = hashlib.sha256((rest + runner + code + tools_of(common | names(code), *about_tools)).encode())
        for k in sorted(kinds):
            h.update("\n".join(files.get(k, [])).encode())
        h.update(" ".join(boxes).encode())
        out[name] = h.hexdigest()[:20]
    return out, tests


def same_image(commit, strict=False, answers={}):
    """Does this commit make exactly the image that we make now, tested the same way? Only documents, single tests and what chooses them may be
    different. strict, for a release: not even what chooses and judges them"""
    if commit not in answers:
        try:
            if subprocess.run(["git", "-c", f"safe.directory={REPO}", "-C", REPO, "cat-file", "-e", commit + "^{commit}"], capture_output=True).returncode:
                git("fetch", "-q", "--depth=1", "origin", commit)  # its branch is gone, GitHub still has it for a while
            changed = git("diff", "--name-only", "--no-renames", commit, "HEAD").splitlines()
            answers[commit] = all(kind(path) in ("none", "installer", "tests.py", "emu.py", "odd_disk", "smb_raw", *(() if strict else ("runner",))) for path in changed)
        except subprocess.CalledProcessError:
            answers[commit] = False
    return answers[commit]


# --- Which tests run, and where ---

def seconds(unit, known):
    """The longest of the last three times, if it was divided like now. Else what the table says"""
    name = test_of(unit)
    t = [r["parts"].get(unit) if r.get("parts") else r.get("seconds") if unit == name else None for r in known.get(name, [])]
    return max([x for x in t if x][:3], default=0) or TESTS.get(name, (400, ""))[0]


def ranks(todo):
    """Which come first, so that what is red shows early: 0 what was red the last time on this branch, 1 what has other code than on main, 2 the rest"""
    red = set(os.environ.get("RED_BEFORE", "").split())
    now, old = functions()[0], None
    try:
        old = functions(git("show", "origin/main:tests/tests.py"))[0]
    except (subprocess.CalledProcessError, SyntaxError, SystemExit) as e:
        print(f"      what main has cannot be read: {e}", file=sys.stderr)
    other = {n for n in map(test_of, todo) if old and code_of(n, now) != code_of(n, old)}
    return {u: 0 if {u, test_of(u)} & red else 1 if test_of(u) in other else 2 for u in todo}


def share(todo, count, p):
    """What may be red first, then the longest, each to the computer that has least to do -> [[seconds, units], ...]"""
    load = [[0, []] for _ in range(count)]
    for u in sorted(todo, key=lambda u: (p["rank"][u], -p["seconds"][u])):
        least = min(load, key=lambda x: x[0])
        least[0] += p["seconds"][u]
        least[1].append(u)
    return load


def takes(load, p):
    """Seconds until the last one of these computers has ended, if every test could be divided"""
    return max((total / LANES for total, _ in load), default=0)


def spread(now, later, p):
    """Two kinds of computers: some begin as soon as the image is there, the others with the prepared NAS, WAIT seconds later. As few as are enough -> their loads"""
    many = range(MOST + 1)
    one, two = ([takes(share(todo, n, p), p) if n else 1e9 * bool(todo) for n in many] for todo in (now, later))
    best = {n: min((max(one[k], WAIT + two[n - k] if later else 0), k) for k in range(n + 1)) for n in many}
    enough = max(AIM, 1.03 * best[MOST][0])
    n = next(n for n in many if best[n][0] <= enough)
    k = best[n][1]
    return share(now, k, p), share(later, n - k, p), best[n][0]


def wanted_parts(chosen, needs, everything):
    """The parts that this run has to have: those that its tests need, and for a release all. The twin has another processor, so a pull request that
    changes a part also builds it for the NAS"""
    try:
        changed = {path.split("/")[1] for path in git("diff", "--name-only", "--no-renames", "origin/main", "HEAD", "--", "parts").splitlines()}
    except subprocess.CalledProcessError:
        changed = set(PARTS)
    return [p for p in PARTS if everything == "release" or p in changed or any(needs.get(n) == f"{p.upper()}_IMAGE" for n in chosen)]


def when(r):
    return int(r["run"]), int(r.get("attempt", 1))


def plan(out, sources):
    want, tests = keys()
    known, failed = {}, {}  # test -> [{"key", "run", "attempt", "commit", "seconds"}], the newest first
    for path in sources:
        with open(path, encoding="utf-8") as f:
            r = json.load(f)
        for to, rows_of in (known, r["passed"]), (failed, r.get("failed", {})):
            for name, rows in rows_of.items():
                to.setdefault(name, []).extend(x for x in rows if x not in to.get(name, []))
    for rows in [*known.values(), *failed.values()]:
        rows.sort(key=when, reverse=True)
    # A fault that shows only sometimes must not be hidden: what was red later with the same input has not passed
    known = {n: [r for r in rows if not any(f["key"] == r["key"] and when(f) >= when(r) for f in failed.get(n, []))] for n, rows in known.items()}
    everything = os.environ.get("EVERYTHING", "")
    p = {"commit": git("rev-parse", "HEAD").strip(), "head": status.SHA, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "run": os.environ.get("GITHUB_RUN_ID", "0"), "everything": everything, "keys": want,
         "titles": {n: t for n, (t, _) in tests.items()}, "needs": {n: i for n, (_, i) in tests.items() if i}, "same": {}, "unchanged": {}, "twin": [], "known": {n: r[:4] for n, r in known.items()}, "failed": {n: r[:4] for n, r in failed.items()}}
    chosen, functions_ = [], functions()[0]
    for name in tests:
        rows = known.get(name, [])
        before = next((r for r in rows if r["key"] == want[name]), None)
        same = next((r for r in rows if r["key"] == want[name] and same_image(r["commit"], everything == "release")), None)
        if same and not (everything == "release" and by_version(name, functions_)):
            p["same"][name] = same  # this image has passed exactly this test: that counts
        elif not everything and before and name not in CORE:
            p["unchanged"][name] = before
        elif left_to_twin(name):
            p["twin"].append(name)
        else:
            chosen.append(name)
    # For a release that needs a proof. If there is none, these run as well
    again = [n for n in p["same"] if everything == "release"]
    p["units"] = {n: units(n) for n in chosen + again}
    todo = [u for n in chosen for u in p["units"][n]]
    p["seconds"] = {u: seconds(u, known) for n in p["units"] for u in p["units"][n]}
    p["rank"] = ranks(list(p["seconds"]))
    # Two kinds need something that is made at the same time as the image, older versions or parts, and that takes long when it has changed. All
    # others do not wait for that
    p["apart"] = [u for u in todo if test_of(u) in APART]
    parts_ = [u for u in todo if p["needs"].get(test_of(u)) in {f"{x.upper()}_IMAGE" for x in PARTS}]
    rest = [u for u in todo if u not in p["apart"] and u not in parts_]
    later = [u for u in rest if from_mirror(test_of(u), functions_)]
    first, second, took = spread([u for u in rest if u not in later], later, p)
    third = share(parts_, next(n for n in range(1, 5) if n == 4 or takes(share(parts_, n, p), p) <= max(AIM, took)), p) if parts_ else []
    fourth = spread([], [u for n in again for u in p["units"][n]], p)[1]
    p["jobs"] = {f"{i + 1}": x[1] for i, x in enumerate(first + second + third + fourth)}
    of = lambda begin, load: json.dumps([f"{begin + i + 1}" for i in range(len(load))])
    with open(out, "w", encoding="utf-8") as f:
        json.dump(p, f, indent=1)
    print(f"{len(tests)} tests: {len(chosen)} run, in {len(todo)} parts on {len(first + second + third)} computers{' and one for the older versions' if p['apart'] else ''}, "
          f"{len(p['same'])} passed with the same image, {len(p['unchanged'])} unchanged{', ' + str(len(p['twin'])) + ' left to the twin' if p['twin'] else ''}. They need about {max(took, *p['seconds'].values(), 0) / 60:.0f} minutes")
    for u in todo:
        print(f"  run        {u}, {p['seconds'][u]} s" + (", first: " + ("red the last time", "other code than on main")[p["rank"][u]] if p["rank"][u] < 2 else ""))
    for name in again:
        print(f"  passed     {name}, in run {p['same'][name]['run']}, if the proof says that only the version is different")
    for name, r in p["unchanged"].items():
        print(f"  unchanged  {name}, since run {r['run']}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"parts={json.dumps(wanted_parts(chosen, p['needs'], everything))}\nsources={json.dumps(['image', *PARTS])}\n")
            f.write(f"jobs={of(0, first)}\nmirror={of(len(first), second)}\nwith_parts={of(len(first) + len(second), third)}\nagain={of(len(first) + len(second) + len(third), fourth)}\napart={'true' if p['apart'] else 'false'}\n"
                    f"prepared={'true' if second or third or fourth else 'false'}\nany={'true' if chosen else 'false'}\n")


def before(plan_file):
    """The runs whose results a release wants to count, those with the most tests first"""
    p = load(plan_file)
    runs = [str(r["run"]) for r in p["same"].values()]
    print("\n".join(sorted(set(runs), key=lambda r: -runs.count(r))))


def proven(plan_file, folder):
    """Does the proof hold for all of them? Else the tests run again"""
    p, runs = load(plan_file), proof(folder)[0]
    good = {str(r["run"]) for r in p["same"].values()} <= runs
    print("only the version is different from what has passed" if good else "no proof, every test runs again")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"proven={'true' if good else 'false'}\n")


def proof(folder):
    """What "proof" in image.sh has found: the runs that had this image but for its version, and the checksum of the image that it made with ours"""
    try:
        return tuple(set(open(os.path.join(folder, name), encoding="ascii").read().split()) for name in ("runs", "image"))
    except OSError:
        return set(), set()


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --- One computer: several tests at the same time, each with a program and a folder of its own ---

def some(image, work, out, wanted):
    tests = functions()[1]
    todo = [u for n in (tests if wanted == ["all"] else wanted) for u in ([n] if "." in n else units(n))]
    wrong = {u for u in todo if test_of(u) not in tests or u not in (test_of(u), *units(test_of(u)))}
    if wrong:
        sys.exit(f"no such test: {', '.join(sorted(wrong))}. There are: {' '.join(tests)}")
    run({"jobs": {"tests": todo}, "titles": {n: t for n, (t, _) in tests.items()}, "needs": {n: i for n, (_, i) in tests.items() if i},
         "seconds": {u: seconds(u, {}) for u in todo}}, "tests", image, work, out)


def run(p, job, image, work, out):
    if isinstance(p, str):
        with open(p, encoding="utf-8") as f:
            p = json.load(f)
    image, work, out = os.path.abspath(image), os.path.abspath(work), os.path.abspath(out)
    names = p["apart"] if job == "apart" else p["jobs"][job]
    out, width = os.path.join(out, job), lanes()
    print(f"{len(names)} tests, {width} at a time", flush=True)
    os.makedirs(out, exist_ok=True)
    keyfolder = work
    if not os.path.exists(os.path.join(work, "id")):  # without the one of the image, every test brings its own in with the settings
        os.makedirs(work, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", os.path.join(work, "id")], check=True)
    # Another computer of this run may have made it already
    given = os.environ.get("PREPARED", "")
    prepared = given if os.path.isfile(os.path.join(given, "know.json")) else os.path.join(work, "prepared")
    uses = functions()[0]
    with_mirror = [n for n in names if from_mirror(test_of(n), uses)]
    first = max((n for n in names if p["seconds"].get(n, 0) >= LONG), key=p["seconds"].get, default=None)
    ready = threading.Event()
    lock = threading.Lock()
    faster_clock(work)

    def say(text):
        with lock:
            print(text, flush=True)

    def folder(name):
        d = os.path.join(work, "lane-" + name)
        os.makedirs(d, exist_ok=True)
        for k in ("id", "id.pub"):
            shutil.copy(os.path.join(keyfolder, k), d)
        return d

    def behind(name):
        """The whole run waits for the longest one of all, so the others leave it the processor. Only one on each computer: with two or three, too little is
        left for the others, and those with short time limits do not keep them"""
        return ["nice", "-n", "5"] if name != first and shutil.which("nice") else []

    def program(name, *more, minutes=LIMIT):
        """-> exit code, output. A program that hangs gets a signal and says in which line it is"""
        d, log = folder(name), os.path.join(out, name + ".txt")
        with open(log, "wb") as f:
            q = subprocess.Popen([*behind(name), sys.executable, "-u", "-X", "faulthandler", CODE, image, "--work", d, *more], stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = q.wait(minutes * 60)
            except subprocess.TimeoutExpired:
                q.send_signal(signal.SIGABRT)
                q.wait()
                code = 124
            try:
                os.killpg(q.pid, signal.SIGKILL)  # emulators that are left
            except ProcessLookupError:
                pass
        return code, open(log, encoding="utf-8", errors="replace").read()

    def prepare():
        if not with_mirror or prepared == given:
            return
        t = time.time()
        shutil.rmtree(prepared, ignore_errors=True)
        code, text = program("prepare", "--prepare", prepared, minutes=15)
        if code:
            say(f"::warning title=Prepared NAS::it could not be made, every test makes its own. {text[-1500:]}")
            shutil.rmtree(prepared, ignore_errors=True)
        else:
            say(f"      the prepared NAS took {time.time() - t:.0f} s")

    def one(name):
        more = []
        if name in with_mirror:
            ready.wait()
            more = ["--prepared", prepared] if os.path.isdir(prepared) else []
        test, _, part = name.partition(".")
        if part:
            more += ["--part", f"{part}/{len(units(test))}"]
        result = os.path.join(out, name + ".json")
        t = time.time()
        code, text = program(name, "--only", f"^{test}$", "--results", result, *more, minutes=LIMIT + (int(os.environ.get("IDLE_MINUTES", "30")) if name.startswith("idle") else 0))
        if not os.path.exists(result) or not json.load(open(result, encoding="utf-8")):
            with open(result, "w", encoding="utf-8") as f:
                json.dump([{"name": test, "title": p["titles"][test], "ok": False, "why": f"stopped after {(time.time() - t) / 60:.0f} minutes: {text[-500:]}", "seconds": round(time.time() - t), "notes": [], "part": f"{part or 1}/{len(units(test)) if part else 1}", "cases": [], "tried": []}], f)
        d = os.path.join(work, "lane-" + name)
        # Without following links: one test makes some to "/" and "..", and glob would go round in them for ever
        logs = [os.path.join(at, f) for at, _, files in os.walk(d) for f in files if f.endswith(".log")]
        for path in logs:
            if os.path.isfile(path) and not os.path.islink(path) and os.path.getsize(path) < 4 << 20:
                to = os.path.join(out, name, os.path.relpath(path, d))
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copy(path, to)
        shutil.rmtree(d, ignore_errors=True)
        r = json.load(open(result, encoding="utf-8"))[0]
        say((f"part {part}: " if part else "") + text.rstrip())
        status.result({**r, "name": name})
        return r["ok"]

    missing = [n for n in names if p["needs"].get(test_of(n)) and not os.environ.get(p["needs"][test_of(n)])]
    names = [n for n in names if n not in missing]
    names.sort(key=lambda n: (p.get("rank", {}).get(n, 2), -p["seconds"][n]))
    # The prepared NAS and what needs none begin at once. Then what may be red, the long ones, the short ones last
    first = [n for n in names if n not in with_mirror] if prepared != given else []
    with concurrent.futures.ThreadPoolExecutor(width) as pool:
        making = pool.submit(prepare)
        making.add_done_callback(lambda _: ready.set())  # also if it ended with an error: nobody waits for it for ever
        early = [pool.submit(one, n) for n in first[:width - 1]]
        late = [pool.submit(one, n) for n in names if n not in first[:width - 1]]
        making.result()
        good = [f.result() for f in early + late]
    print(f"Result: **{sum(good)} of {len(good)} passed**" + (f", {len(missing)} not tested" if missing else ""))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"- {'✅' if all(good) else '❌'} {sum(good)} of {len(good)} tests passed: {', '.join(names)}\n")
    sys.exit(not all(good))


def faster_clock(work):
    """See tests/clock.c. Made here, because it has to fit the processor of this computer. Without a compiler the tests only take longer"""
    if shutil.which("gcc"):
        clock = os.path.join(work, "clock.so")
        subprocess.run(["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-o", clock, os.path.join(os.path.dirname(CODE), "clock.c")], check=True)
        os.environ["FEATHER_CLOCK"] = clock


def prepare(image, work, to):
    """For all computers of a run"""
    work = os.path.abspath(work)
    faster_clock(work)
    sys.exit(subprocess.run([sys.executable, "-u", CODE, os.path.abspath(image), "--work", work, "--prepare", os.path.abspath(to)]).returncode)


# --- One report ---

def whole(p, name, rows):
    """One result of all parts of a test, or None if there is none. rows: unit -> its result. No part may be missing, and no case"""
    want = p["units"][name]
    if want == [name] or not rows:
        return rows.get(name)
    have = [rows[u] for u in want if u in rows]
    missing = [u for u in want if u not in rows]
    wrong = [f"part {r['part']}: {r['why']}" for r in have if not r["ok"]]
    if not wrong and not missing:
        cases, tried = have[0]["cases"], [c for r in have for c in r["tried"]]
        if any(r["cases"] != cases for r in have):
            wrong = [f"its parts do not know the same cases: {[r['cases'] for r in have]}"]
        elif sorted(tried) != sorted(cases) or not cases:
            wrong = [f"not every case was tried exactly once: {tried} of {cases}"]
    notes = [x for r in have for x in r["notes"]] + [[f"{p['titles'][name]}: cases, in {len(want)} parts", ", ".join(have[0]["cases"])]]
    return {"name": name, "title": p["titles"][name], "ok": not wrong and not missing, "why": "; ".join(wrong) or f"no result of {', '.join(missing)}", "red": bool(wrong),
            "seconds": sum(r["seconds"] for r in have), "notes": notes, "parts": {u: rows[u]["seconds"] for u in want if u in rows}}


def results(p, folder, results_file):
    """All results that came, and for the next runs a file with what has passed and what was red. A test that skips something has not passed"""
    came, passed, failed = {}, dict(p["known"]), dict(p["failed"])
    for path in glob.glob(os.path.join(folder, "*", "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                for r in json.load(f):
                    part, many = r["part"].split("/")
                    came.setdefault(r["name"], {})[r["name"] if many == "1" else f"{r['name']}.{part}"] = r
        except ValueError as e:  # half a file, from a run that was ended
            print(f"{path}: {e}", file=sys.stderr)
    done = {n: r for n, r in ((n, whole(p, n, rows)) for n, rows in came.items()) if r}
    for name, r in done.items():
        row = {"key": p["keys"][name], "run": os.environ.get("GITHUB_RUN_ID", p["run"]), "attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", 1)), "commit": p["commit"], "seconds": r["seconds"],
               **({"parts": r["parts"]} if "parts" in r else {})}
        if not r["ok"]:
            if r.get("red", True):  # else a part is missing, because the run was ended: that says nothing about the test
                failed[name] = [row, *failed.get(name, [])][:4]
        elif not any("SKIPPED" in str(v) for _, v in r["notes"]):
            passed[name] = [row, *passed.get(name, [])][:4]
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump({"commit": p["commit"], "run": p["run"], "passed": passed, "failed": failed}, f, indent=1)
    return done


def keep(plan_file, folder, results_file):
    """For a run that was ended early: only the results, there is no report"""
    p = load(plan_file)
    done = results(p, folder, results_file)
    print(f"{len(done)} tests came to an end, {sum(r['ok'] for r in done.values())} of them passed")


def report(plan_file, folder, report_file, results_file):
    p = load(plan_file)
    done = results(p, folder, results_file)
    release = p["everything"] == "release"
    runs, made = proof(os.environ.get("PROOF", ""))
    if release and runs:  # only if the image that is offered is the one of the proof
        with open(os.path.join(os.path.dirname(report_file), os.environ["IMAGE_NAME"]), "rb") as f:
            if made != {hashlib.sha256(f.read()).hexdigest()}:
                print("::error title=Proof::the image that is offered is not the one of the proof, so no earlier run counts")
                runs = set()

    def cell(x):
        return str(x).replace("|", "\\|").replace("\n", " / ")

    link = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', 'Andre-cmd-rgb/feathernas')}/actions/runs/"
    failed, untested, unchanged, twin, ok, notes = [], [], [], [], [], []
    for name, title in p["titles"].items():
        t = cell(title)
        r = done.get(name)
        if r:
            skipped = [k for k, v in r["notes"] if "SKIPPED" in str(v)]
            notes += r["notes"]
            for k, v in r["notes"]:
                if "NOT HIT" in str(v):  # needs luck, and that is no fault of the image
                    print(f"::warning title=Not hit: {title}::{k}: {v}")
            if not r["ok"]:
                failed.append(f"| {t} | **FAILED** {cell(r['why'])[:600]} | {r['seconds']} s |")  # its status came from the computer that ran it
                for u in p["units"][name] if "parts" in r else ():
                    if u not in r["parts"]:
                        status.red(u, "did not finish, no result came")
                if "parts" in r and len(r["parts"]) == len(p["units"][name]) and "cases" in r["why"]:
                    status.red(name, r["why"])
            elif skipped:  # a test that skips something says so in its notes. That is no pass either
                untested.append(f"| {t} | **not tested**, {cell(skipped[0])} | |")
            else:
                ok.append(f"| {t} | ok{', all cases, in ' + str(len(r['parts'])) + ' parts' if 'parts' in r else ''} | {r['seconds']} s |")
        elif name in p["same"] and (not release or str(p["same"][name]["run"]) in runs):
            s = p["same"][name]
            for u in {name, *units(name)}:
                status.passed(u)
            ok.append(f"| {t} | ok, in [run {s['run']}]({link}{s['run']}) with the same image{' but for its version' if release else ''} | {s['seconds']} s |")
        elif name in p["unchanged"]:
            s = p["unchanged"][name]
            unchanged.append(f"| {t} | not tested, unchanged since [run {s['run']}]({link}{s['run']}) | |")
        elif name in p["twin"]:
            twin.append(f"| {t} | not tested here, the twin has it | |")
        elif name in p["needs"]:
            untested.append(f"| {t} | **not tested**, needs a second image ({p['needs'][name]}) | |")
        else:
            failed.append(f"| {t} | **FAILED** did not finish, no result came | |")
            status.red(name, "did not finish, no result came")
    result = f"**{len(ok)} of {len(p['titles'])} passed**"
    result += f", {len(failed)} failed" if failed else ""
    result += f", {len(untested)} not tested" if untested else ""
    result += f", {len(unchanged)} not tested because nothing changed for them" if unchanged else ""
    result += f", {len(twin)} left to the twin" if twin else ""
    image = os.environ.get("IMAGE_NAME", "")
    of = p["commit"][:7] if p.get("head") in ("", None, p["commit"]) else f"{p['head'][:7]} merged into main"
    out = ["# Emulator test report", "", f"Image: `{image}`, commit {of}  ", f"Date: {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC  ", f"Result: {result}", "",
           "QEMU `versatilepb` (ARM926, 256 MB). **Times and memory are emulator numbers.** They say nothing about the",
           "speed of the NAS. Board chips (Marvell SATA, network, crypto, clock, real fan) are not emulated.", "",
           *([f"{sum('but for its version' in x for x in ok)} tests passed in an earlier run and were not repeated. This commit was built again with the version of that run ({', '.join(sorted(runs))}), and that gave the image",
              "that had passed there, byte for byte. In the image of this release only the file `etc/feather-release` (version, date, name of the release) is different.",
              "All tests that this file can matter for ran again with the image of the release.", ""] if release and runs else []),
           "| Test | Result | Time |", "|---|---|---|", *failed, *untested, *ok, *unchanged, *twin, "",
           "## Measured along the way", "", "| What | Value |", "|---|---|", *(f"| {cell(k)} | {cell(v)} |" for k, v in notes)]
    sizes = next(iter(glob.glob(os.path.join(os.path.dirname(report_file), "sizes.txt"))), None)
    if sizes:
        out += ["", "## Sizes in bytes", "", "```", open(sizes, encoding="utf-8").read().rstrip(), "```"]
    with open(report_file, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    print(result)
    sys.exit(bool(failed))


def check():
    tests = set(functions()[1])
    wrong = [f"{n} is not in the table" for n in sorted(tests - set(TESTS))] + [f"{n} is in the table, but not in tests.py" for n in sorted((set(TESTS) | CORE | APART | FROM_SCRATCH | set(ARM_ONLY or ())) - tests)]
    print("\n".join(wrong) or f"{len(tests)} tests, all in the table")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    what, args = (sys.argv + [""])[1], sys.argv[2:]
    if what == "plan" and args:
        plan(args[0], args[1:])
    elif what == "run" and len(args) == 5:
        run(*args)
    elif what == "some" and len(args) > 3:
        some(*args[:3], args[3:])
    elif what == "prepare" and len(args) == 3:
        prepare(*args)
    elif what == "report" and len(args) == 4:
        report(*args)
    elif what == "keep" and len(args) == 3:
        keep(*args)
    elif what == "check":
        check()
    elif what == "before" and len(args) == 1:
        before(*args)
    elif what == "proven" and len(args) == 2:
        proven(*args)
    else:
        sys.exit(__doc__)
