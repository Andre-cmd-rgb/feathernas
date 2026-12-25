#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""tests/tests.py on many computers, several emulated NASes on each, and one report of all.

  emulator-tests.py plan OUT [KNOWN...]          which tests run, and where. KNOWN: results.json of earlier runs
                                                 Env: EVERYTHING=why  every test runs, for this reason. LONG_APART=true  the long ones in a run of their own
  emulator-tests.py run PLAN JOB IMAGE WORK OUT  the tests of one computer -> OUT/JOB/*.json and the logs of failed ones
  emulator-tests.py some IMAGE WORK OUT NAME...  the same without a plan, for single tests anywhere. "all" is every test
  emulator-tests.py report PLAN FOLDER REPORT RESULTS   FOLDER/*/*.json -> report.md and results.json.
                                                 Fails if a test failed, did not finish, or has no result at all
  emulator-tests.py check                        does the table below name every test, and only those that there are?

A test may be left out only if an earlier run has passed it with exactly the same input: its own code, and all files
that it depends on (KINDS and TESTS below). The report then says "not tested, unchanged since run NUMBER".
A few tests run every time.
"""
import ast
import concurrent.futures
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

import status

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
CODE = os.path.join(REPO, "tests", "tests.py")

# --- Which file belongs to what. The first line that fits counts. What fits nowhere is "base", and every test needs that ---
KINDS = [
    # Not in the image either, but install_again runs these scripts, and the commands that the guide has for a new beginning
    ("installer", r"boot/qts/|docs/install\.md$"),
    ("boot", r"boot/tests/(flash_model|uboot_emu)\.py$"),  # what the emulated U-Boot does
    # Not in the image, and no test of the emulator reads them
    ("none", r"(docs|bench|LICENSES)/|.*\.md$|\.git(ignore|attributes)$|Makefile$|LICENSE|(boot|kernel/patches/shares)/tests/|boot/(docs|u-boot)/|tests/(run\.sh|test_(tool|halves|settings)\.py|serve_for_windows\.py|endurance\.py)$"
             r"|web/tests/|web/dist/\.gitignore$|web/featherd/src/demo|web/feather-ctl/src/(files_)?tests|scripts/(release-|check)|rootfs/sizes\.sh$"),
    # Decides which tests run, where and how. After a change here, CORE shows that this still works
    ("runner", r"\.github/(workflows/(image|long)\.yml|scripts/((emulator-tests|artifacts|status|system-of)\.py|(plan|shared|kernels|older|parts)\.sh))$"),
    ("none", r"\.github/(workflows|ISSUE|dependabot|browsers|keys)|\.github/scripts/(?!(deps|image|buildroot|kernel|kernel-source|rust|web)\.sh)"),
    ("tests.py", r"tests/tests\.py$"),  # each test by itself, see code_of()
    # Downloads: the signed part, its scripts and service, and their side of the web programs
    ("parts", r"parts/|tests/swarm\.py$|rootfs/overlay/(usr/lib/feather/(part|torrents)$|etc/sv/torrents/)|web/(common|feather-ctl)/src/(torrents|world)\.rs$"
              r"|web/featherd/src/(nas_)?downloads\.rs$"),
    ("page", r"web/featherd/(ui/|build\.rs$)"),
    ("files", r"web/(common|feather-ctl|featherd)/src/(files|kernel|rules|folders|nas_files|undo|zip)\.rs$|rootfs/overlay/etc/sv/files/"),
    ("web", r"web/|rootfs/overlay/etc/sv/(web|ctl)/"),
    ("boot", r"boot/"),
    ("shares", r"kernel/patches/shares/|rootfs/package/ksmbd-tools|rootfs/overlay/(etc/sv/ksmbd/|usr/share/feather/ksmbd)"),
    ("watch", r"rootfs/overlay/(usr/lib/feather/(watch|sharing)$|etc/sv/watch/)"),
    ("disks", r"rootfs/overlay/usr/lib/feather/(disks|bays|looking|disk-name)$"),
    ("settings", r"rootfs/overlay/usr/lib/feather/settings$"),
    ("network", r"rootfs/overlay/(usr/lib/feather/(network|dhcp|name|event)$|etc/sv/(net|mdns|discover|time)/)|rootfs/package/(wsdd2|mdnsd)/"),
    ("update", r"rootfs/overlay/usr/lib/feather/(update$|daily\.d/)|rootfs/(update\.pub|sign\.sh)$|rootfs/package/feather-tools/src/tool\.c$"),
    ("start", r"rootfs/overlay/(usr/lib/feather/(healthy|rearm|last-end)$|sbin/)"),
    ("usb", r"rootfs/overlay/usr/lib/feather/(usb-(copy|sticks|plugged)|button-copy)$|rootfs/package/feather-tools/src/usb\.c$"),
    ("board", r"rootfs/package/feather-tools/src/board\.c$|rootfs/overlay/etc/sv/board/"),
]

# --- The tests: how long they take in seconds (24 Dec 2026), and what they depend on besides "base" ---
# CORE runs every time. APART needs the images of older versions
CORE = {"setup", "smb", "web_blank", "restart"}
APART = {"from_four_new", "from_four_used", "update_between"}
# These go through all steps from two foreign disks to a mirror themselves, and never begin with the prepared NAS
FROM_SCRATCH = {"setup", "smb", "degraded"}
# These wait in real time or do one thing very often. On try/ and in a pull request they get a run of their own (long.yml), which a new
# push does not end. On main, in a release and for a fork they are in the same run as all others
LONG = {"flash_setup", "flash_setup_cuts", "flash_later_cuts", "way_back", "fifteen_minutes", "idle", "idle_new", "many_files", "sleep"}
TESTS = {
    "no_disks": (125, "boot settings network web start"),
    "built_in_key": (43, "settings"),
    "no_secrets": (73, "settings"),
    "foreign_disks": (136, "boot disks settings web"),
    "boot_tools": (180, "boot"),
    "unconfirmed": (618, "boot settings web start board"),
    "first_button": (315, "boot settings web start board network"),
    "restart_twice": (657, "boot settings watch start"),
    "second_copy": (249, "boot disks settings start update"),
    "exchanged_disk": (240, "boot disks settings"),
    "copy_and_setup": (290, "boot disks settings"),
    "crash_report": (277, "boot web start"),
    "fifteen_minutes": (998, "boot start board"),
    "way_back": (2061, "boot watch settings start update network"),
    "install_one": (600, "boot disks settings shares web start update board"),
    "install_unequal": (600, "boot disks settings shares web start update board"),
    "install_again": (900, "boot disks settings shares web start board installer"),
    "web_blank": (276, "disks settings shares web files"),
    "full_page": (180, "shares disks settings web files"),
    "bin_days": (150, "disks settings shares web files"),
    "page_cut": (760, "disks settings shares web files"),
    "web_qnap": (210, "disks settings shares web files"),
    "many_files": (1253, "shares files"),
    "folder_rules": (252, "shares settings web files usb"),
    "rules_cut": (446, "shares settings web files"),
    "accounts": (156, "shares settings web files"),
    "reload_logins": (100, "shares watch"),
    "quiet_log": (420, "shares watch"),
    "others_keep_copying": (300, "shares settings web files watch"),
    "hanging_request": (120, "shares settings web files watch"),
    "standing_still": (400, "shares settings"),
    "whose_file": (180, "shares settings"),
    "people": (200, "shares settings web files"),
    "setup": (142, "disks settings shares web"),
    "smb": (40, "shares"),
    "small_files": (9, "shares"),
    "server_limits": (90, "shares"),
    "ports": (76, "network shares web"),
    "names": (10, "network web"),
    "hostile": (19, "network shares web"),
    "restart": (71, "boot disks settings shares start"),
    "power_cut": (317, "disks settings shares"),
    "full": (49, "shares disks"),
    "no_example": (120, "shares settings web"),
    "degraded": (563, "disks watch settings web"),
    "split": (327, "disks watch settings web"),
    "replace": (400, "disks watch web board"),
    "replace_beside_spot": (450, "boot disks watch"),
    "loose_and_quiet": (300, "disks watch"),
    "replace_cut": (900, "boot disks watch"),
    "replace_cut_spot": (1000, "boot disks watch"),
    "back_cut": (1500, "boot disks watch"),
    "setup_cut": (700, "boot disks watch"),
    "lost_list": (350, "boot disks watch"),
    "late_disk": (289, "disks settings web"),
    "extra_disk": (264, "disks web"),
    "foreign_settings": (637, "boot disks settings network web"),
    "old_mark": (700, "boot disks settings web"),
    "copy_broken_off": (500, "boot disks settings"),
    "late_area": (300, "boot disks settings"),
    "unclear_disk": (560, "disks settings web"),
    "two_pairs": (330, "disks settings"),
    "separate_again": (700, "boot disks settings web"),
    "tried_disk": (900, "boot disks settings web"),
    "settings_everywhere": (1000, "boot disks settings network web"),
    "moved_disks": (274, "boot disks settings network web shares"),
    "no_address": (296, "boot settings network web"),
    "late_settings": (148, "boot disks settings web"),
    "update": (583, "boot disks settings update start"),
    "update_server": (330, "update web settings"),
    "downloads": (810, "parts files web network shares"),
    "downloads_cut": (600, "parts files web network shares disks"),
    "downloads_lost": (500, "parts files web network shares disks watch"),
    "downloads_twice": (800, "parts files web network shares disks"),
    "downloads_full": (450, "parts files web network shares disks"),
    "downloads_disk": (640, "parts files web network shares disks watch"),
    "downloads_many": (630, "parts files web network shares"),
    "update_between": (340, "boot settings update shares"),
    "flash_copies": (560, "boot settings update start web"),
    "flash_cuts": (420, "boot settings update start"),
    "flash_setup": (1500, "boot disks settings start web"),
    "flash_broken": (900, "boot disks settings start web"),
    "flash_setup_cuts": (1200, "boot disks settings start"),
    "flash_later_cuts": (1300, "boot disks settings start"),
    "from_four_new": (400, "boot disks settings update shares web files network start"),
    "from_four_used": (660, "boot disks settings update shares web files network start"),
    "board": (258, "board web"),
    "buttons": (150, "board usb web"),
    "watchdog": (78, "board boot"),
    "no_programs": (329, "board boot"),
    "crash": (73, "boot"),
    "supervise": (11, "web"),
    "smart": (5, "board web"),
    "silent_disk": (515, "disks watch board web"),
    "sleep": (436, "disks watch board web"),
    "nightly": (269, "disks watch board web settings update"),
    "mute_from_start": (900, "boot disks watch board start settings"),
    "refusing_disk": (656, "disks watch board web shares"),
    "refusing_journal": (116, "disks watch shares"),
    "refusing_stretch": (520, "disks watch board web shares settings"),
    "unreadable_spot": (304, "disks watch shares"),
    "refusing_stripe": (151, "disks watch shares"),
    "bad_spots": (700, "disks watch shares"),
    "hung_server": (185, "watch shares board web"),
    "dead_services": (456, "watch shares board web files"),
    "only_reading": (594, "boot disks watch board web files shares settings"),
    "older_half_back": (582, "boot disks watch settings shares"),
    "filling_stopped": (700, "boot disks watch settings shares"),
    "third_disk": (836, "boot disks watch settings shares"),
    "parted_disk": (539, "boot disks watch settings shares"),
    "partner_notes": (1400, "boot disks watch settings"),
    "dying_disk": (700, "boot disks watch settings shares"),
    "unreadable_alone": (1050, "boot disks watch settings shares"),
    "refused_once": (500, "boot disks watch settings shares"),
    "only_on_partner": (1500, "boot disks watch settings shares"),
    "only_on_partner_cut": (1250, "boot disks watch settings shares"),
    "weak_source_loose": (1100, "boot disks watch settings shares"),
    "weak_source_twice": (900, "boot disks watch settings shares"),
    "weak_source_ended": (450, "boot disks watch settings shares"),
    "weak_source_notes": (500, "boot disks watch settings shares"),
    "weak_source_notes_slow": (550, "boot disks watch settings shares"),
    "weak_source_restart": (500, "boot disks watch settings shares"),
    "weak_source_third": (900, "boot disks watch settings shares"),
    "swapped": (400, "disks web"),
    "not_read_at_once": (900, "boot disks watch"),
    "much_missed": (350, "disks watch web settings"),
    "weak_source_cut": (1300, "boot disks watch settings shares"),
    "both_keep": (600, "boot disks watch settings shares"),
    "both_refuse": (1250, "boot disks watch settings shares"),
    "torn_on_both": (1900, "boot disks watch settings shares"),
    "cut_one_missing": (400, "boot disks settings shares"),
    "cut_filling": (600, "boot disks settings shares"),
    "single_to_mirror": (500, "disks watch settings"),
    "vanished": (98, "disks watch shares"),
    "vanished_apart": (150, "disks watch settings shares"),
    "failed_disk": (664, "disks settings watch web installer"),
    "begin_bad_disk": (369, "disks settings watch installer"),
    "bay_names": (420, "disks watch web settings"),
    "good_disk_pulled": (486, "disks watch web shares"),
    "older_used_more": (800, "boot disks watch settings start"),
    "newer_comes_late": (700, "boot disks watch settings start"),
    "clock_of_2000": (800, "boot disks watch settings start"),
    "twenty_starts": (1500, "boot disks watch settings start"),
    "stays_protected": (700, "boot disks watch settings start"),
    "newest_silent": (650, "boot disks watch settings start"),
    "way_out_after_update": (600, "boot disks watch settings start"),
    "out_during_update": (550, "boot disks watch settings start"),
    "clock_at_start": (600, "boot disks watch settings start network"),
    "clock_ahead": (550, "boot disks watch settings start"),
    "failed_alone": (463, "disks watch web shares"),
    "separate_pulled": (127, "disks watch shares"),
    "separate_dying": (900, "disks watch board settings"),
    "same_on_both": (160, "disks watch shares"),
    "watch_logic": (8, "watch disks"),
    "no_dhcp": (64, "network"),
    "flicker": (136, "network"),
    "fixed": (257, "network settings web"),
    "copy_flicker": (120, "network shares"),
    "moving": (260, "network shares web"),
    "early_question": (300, "network shares web"),
    "straight": (240, "network shares web"),
    "two_routers": (200, "network shares web"),
    "slow_routers": (300, "network shares web"),
    "odd_routers": (400, "network shares web"),
    "quiet_network": (850, "network"),
    "late_internet": (330, "network"),
    "fixed_taken": (250, "network watch web"),
    "usb": (400, "usb disks board web shares settings"),
    "usb_when": (500, "usb disks board web start settings"),
    "usb_trouble": (900, "usb disks board web watch"),
    "usb_silent": (700, "usb disks board web"),
    "usb_doubt": (500, "usb disks board web"),
    "usb_cards": (300, "usb disks board web"),
    "usb_damaged": (900, "usb disks board web"),
    "usb_two": (500, "usb disks board web"),
    "usb_around": (700, "usb disks board web"),
    "usb_parts": (400, "usb disks board web"),
    "usb_cloud": (250, "usb disks board web"),
    "usb_refused": (200, "usb disks board web"),
    "usb_press": (350, "usb disks board web"),
    "usb_moved": (250, "usb disks board web"),
    "usb_beyond": (250, "usb disks board web"),
    "usb_cuts": (900, "usb disks board web"),
    "usb_many": (1500, "usb disks board web shares"),
    "idle": (800, "disks watch board settings start network"),
    "idle_new": (800, "disks watch board settings start network"),
}
# So many emulators run on one computer with 4 processors. Measured on 24 Dec 2026, a start and the way to a finished mirror:
# one emulator 60 and 115 s, four 59 and 132 s. GitHub also has older computers, where three need 62 and 190 s
LANES = 4
LANES_OLD = 3


def lanes():
    if os.environ.get("LANES"):
        return int(os.environ["LANES"])
    try:
        with open("/proc/cpuinfo", encoding="ascii", errors="replace") as f:
            return LANES_OLD if "EPYC 7763" in f.read() else LANES
    except OSError:
        return LANES


AIM = 420  # so long each lane should take. Less makes no run faster as long as single tests take longer
MOST = 20  # computers. The account may have 40 at the same time, for all runs together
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
                source = ast.get_source_segment(text, d) + source
        for name in names:
            parts[name] = (parts.get(name, ("", set()))[0] + source, parts.get(name, ("", set()))[1] | uses)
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


def kind(path):
    return next((k for k, pattern in KINDS if re.match(pattern, path)), "base")


def keys():
    """test -> hash of everything that its result can depend on. And the tests"""
    parts, tests, rest = functions()
    files = {}
    for line in git("ls-tree", "-r", "HEAD").splitlines():
        about, path = line.split("\t", 1)
        files.setdefault(kind(path), []).append(f"{about} {path}")
    # The container has the emulator and the tools of the tests
    boxes = sorted({box for name in ("image", "long") for box in re.findall(r"debian:\S+@sha256:\w+", open(os.path.join(REPO, f".github/workflows/{name}.yml"), encoding="utf-8").read())})
    # What starts and judges the tests, in tests.py: main() and all that it uses. The names of tests in there are only names
    runner = code_of("main", {n: part for n, part in parts.items() if n not in tests})
    if "def main(" not in runner:
        sys.exit("tests.py looks different than expected, there is no main()")
    out = {}
    for name in tests:
        # A test that is not in the table depends on everything
        kinds = {"base", *TESTS[name][1].split()} if name in TESTS else set(files) - {"none", "tests.py"}
        if name in CORE:
            kinds.add("runner")
        unknown = kinds - {k for k, _ in KINDS} - {"base"}
        if unknown:
            sys.exit(f"{name}: there is nothing called {unknown}")
        h = hashlib.sha256((rest + runner + code_of(name, parts)).encode())
        for k in sorted(kinds):
            h.update("\n".join(files.get(k, [])).encode())
        h.update(" ".join(boxes).encode())
        out[name] = h.hexdigest()[:20]
    return out, tests


def same_image(commit, answers={}):
    """Does this commit make exactly the image that we make now, tested the same way? Only documents, single tests and what chooses them may be different"""
    if commit not in answers:
        try:
            if subprocess.run(["git", "-c", f"safe.directory={REPO}", "-C", REPO, "cat-file", "-e", commit + "^{commit}"], capture_output=True).returncode:
                git("fetch", "-q", "--depth=1", "origin", commit)  # its branch is gone, GitHub still has it for a while
            changed = git("diff", "--name-only", "--no-renames", commit, "HEAD").splitlines()
            answers[commit] = all(kind(path) in ("none", "installer", "runner", "tests.py") for path in changed)
        except subprocess.CalledProcessError:
            answers[commit] = False
    return answers[commit]


# --- Which tests run, and where ---

def seconds(name, known):
    t = [r["seconds"] for r in known.get(name, []) if r.get("seconds")]
    return t[0] if t else TESTS.get(name, (400, ""))[0]


def ranks(names):
    """Which come first, so that what is red shows early: 0 what was red the last time on this branch, 1 what has other code than on main, 2 the rest"""
    red = set(os.environ.get("RED_BEFORE", "").split())
    now, old = functions()[0], None
    try:
        old = functions(git("show", "origin/main:tests/tests.py"))[0]
    except (subprocess.CalledProcessError, SyntaxError, SystemExit) as e:
        print(f"      what main has cannot be read: {e}", file=sys.stderr)
    return {n: 0 if n in red else 1 if old and code_of(n, now) != code_of(n, old) else 2 for n in names}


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
         "titles": {n: t for n, (t, _) in tests.items()}, "needs": {n: i for n, (_, i) in tests.items() if i}, "same": {}, "unchanged": {}, "known": {n: r[:4] for n, r in known.items()}, "failed": {n: r[:4] for n, r in failed.items()}}
    chosen = []
    for name in tests:
        rows = known.get(name, [])
        before = next((r for r in rows if r["key"] == want[name]), None)
        same = next((r for r in rows if r["key"] == want[name] and same_image(r["commit"])), None)
        if everything != "release" and same:
            p["same"][name] = same  # this image has passed exactly this test: that counts
        elif not everything and before and name not in CORE:
            p["unchanged"][name] = before
        else:
            chosen.append(name)
    # name -> the run that does it now, or nothing if it has to be started
    p["long"] = {}
    if not everything and os.environ.get("LONG_APART") == "true":
        now = {tuple(x.split(":", 2)[:2]): x.split(":", 2)[2] for x in os.environ.get("LONG_RUNNING", "").split()}
        p["long"] = {n: now.get((n, want[n][:8]), "") for n in chosen if n in LONG}
        chosen = [n for n in chosen if n not in LONG]
    p["apart"] = [n for n in chosen if n in APART]
    # These wait for the part "torrents", which takes long when it has changed. All others do not
    p["torrents"] = [n for n in chosen if p["needs"].get(n) == "TORRENTS_IMAGE"]
    p["seconds"] = {n: seconds(n, known) for n in [*chosen, *p["long"]]}
    p["rank"] = ranks([*chosen, *p["long"]])
    mine = sorted((n for n in chosen if n not in APART and n not in p["torrents"]), key=lambda n: (p["rank"][n], -p["seconds"][n]))
    # What may be red first (see ranks), then the longest, each to the computer that has least to do. Making the prepared NAS takes one lane 150 s
    total = sum(p["seconds"][n] for n in mine)
    count = max(1, min(MOST, -(-total // (AIM * LANES)))) if mine else 0
    load = [[150.0, []] for _ in range(count)]
    for n in mine:
        least = min(load, key=lambda x: x[0])
        least[0] += p["seconds"][n]
        least[1].append(n)
    p["jobs"] = {f"{i + 1}": x[1] for i, x in enumerate(load)}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(p, f, indent=1)
    print(f"{len(tests)} tests: {len(chosen)} run on {count} computers{', one for the older versions' if p['apart'] else ''}{', one for the downloads' if p['torrents'] else ''}, {len(p['same'])} passed with the same image, {len(p['unchanged'])} unchanged" + (f", {len(p['long'])} long ones in a run of their own" if p["long"] else ""))
    for name, url in p["long"].items():
        print(f"  long       {name}" + (f", runs already: {url}" if url else ""))
    for name in chosen:
        print(f"  run        {name}" + (", first: " + ("red the last time", "other code than on main")[p["rank"][name]] if p["rank"][name] < 2 else ""))
    for name, r in p["unchanged"].items():
        print(f"  unchanged  {name}, since run {r['run']}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"jobs={json.dumps(list(p['jobs']))}\napart={'true' if p['apart'] else 'false'}\ntorrents={'true' if p['torrents'] else 'false'}\nany={'true' if chosen else 'false'}\nlong={'true' if p['long'] else 'false'}\nwaits={'true' if any(p['long'].values()) else 'false'}\n")


# --- One computer: several tests at the same time, each with a program and a folder of its own ---

def some(image, work, out, wanted):
    tests = functions()[1]
    names = list(tests) if wanted == ["all"] else wanted
    wrong = set(names) - set(tests)
    if wrong:
        sys.exit(f"no such test: {', '.join(sorted(wrong))}. There are: {' '.join(tests)}")
    run({"jobs": {"tests": names}, "titles": {n: t for n, (t, _) in tests.items()}, "needs": {n: i for n, (_, i) in tests.items() if i},
         "seconds": {n: seconds(n, {}) for n in names}}, "tests", image, work, out)


def run(p, job, image, work, out):
    if isinstance(p, str):
        with open(p, encoding="utf-8") as f:
            p = json.load(f)
    image, work, out = os.path.abspath(image), os.path.abspath(work), os.path.abspath(out)
    names = p[job] if job in ("apart", "torrents") else os.environ["TESTS"].split() if job == "long" else p["jobs"][job]
    out, width = os.path.join(out, job), lanes()
    print(f"{len(names)} tests, {width} at a time", flush=True)
    os.makedirs(out, exist_ok=True)
    keyfolder = work
    if not os.path.exists(os.path.join(work, "id")):  # without the one of the image, every test brings its own in with the settings
        os.makedirs(work, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", os.path.join(work, "id")], check=True)
    prepared = os.path.join(work, "prepared")
    uses = functions()[0]
    from_mirror = [n for n in names if n not in FROM_SCRATCH and n not in APART and "mirror" in ast_attributes(uses[n][0])]
    ready = threading.Event()
    lock = threading.Lock()
    if p.get("everything") == "release":
        os.environ["REAL_WAITS"] = "1"  # a release wants no shorter waiting. Nothing in tests/ reads it yet

    def say(text):
        with lock:
            print(text, flush=True)

    def folder(name):
        d = os.path.join(work, "lane-" + name)
        os.makedirs(d, exist_ok=True)
        for k in ("id", "id.pub"):
            shutil.copy(os.path.join(keyfolder, k), d)
        return d

    def program(name, *more, minutes=LIMIT):
        """-> exit code, output. A program that hangs gets a signal and says in which line it is"""
        d, log = folder(name), os.path.join(out, name + ".txt")
        with open(log, "wb") as f:
            q = subprocess.Popen([sys.executable, "-u", "-X", "faulthandler", CODE, image, "--work", d, *more], stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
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
        if not from_mirror:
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
        if name in from_mirror:
            ready.wait()
            more = ["--prepared", prepared] if os.path.isdir(prepared) else []
        result = os.path.join(out, name + ".json")
        t = time.time()
        code, text = program(name, "--only", f"^{name}$", "--results", result, *more, minutes=LIMIT + (int(os.environ.get("IDLE_MINUTES", "30")) if name.startswith("idle") else 0))
        if not os.path.exists(result) or not json.load(open(result, encoding="utf-8")):
            with open(result, "w", encoding="utf-8") as f:
                json.dump([{"name": name, "title": p["titles"][name], "ok": False, "why": f"stopped after {(time.time() - t) / 60:.0f} minutes: {text[-500:]}", "seconds": round(time.time() - t), "notes": []}], f)
        d = os.path.join(work, "lane-" + name)
        for path in glob.glob(d + "/**/*.log", recursive=True):
            if os.path.getsize(path) < 4 << 20:
                to = os.path.join(out, name, os.path.relpath(path, d))
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copy(path, to)
        shutil.rmtree(d, ignore_errors=True)
        r = json.load(open(result, encoding="utf-8"))[0]
        say(text.rstrip())
        status.result(r)
        return r["ok"]

    missing = [n for n in names if p["needs"].get(n) and not os.environ.get(p["needs"][n])]
    names = [n for n in names if n not in missing]
    names.sort(key=lambda n: (p.get("rank", {}).get(n, 2), -p["seconds"][n]))
    first = [n for n in names if n not in from_mirror]
    # The prepared NAS and what needs none begin at once. Then what may be red, the long ones, the short ones last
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


def ast_attributes(source):
    return {n.attr for n in ast.walk(ast.parse(source[source.index("def "):])) if isinstance(n, ast.Attribute)}


# --- One report ---

def results(p, folder, results_file):
    """All results that came, and for the next runs a file with what has passed and what was red. A test that skips something has not passed"""
    done, passed, failed = {}, dict(p["known"]), dict(p["failed"])
    for path in glob.glob(os.path.join(folder, "*", "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                done.update({r["name"]: r for r in json.load(f)})
        except ValueError as e:  # half a file, from a run that was ended
            print(f"{path}: {e}", file=sys.stderr)
    for name, r in done.items():
        row = {"key": p["keys"][name], "run": os.environ.get("GITHUB_RUN_ID", p["run"]), "attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", 1)), "commit": p["commit"], "seconds": r["seconds"]}
        if not r["ok"]:
            failed[name] = [row, *failed.get(name, [])][:4]
        elif not any("SKIPPED" in str(v) for _, v in r["notes"]):
            passed[name] = [row, *passed.get(name, [])][:4]
    with open(results_file, "w", encoding="utf-8") as f:
        json.dump({"commit": p["commit"], "run": p["run"], "passed": passed, "failed": failed}, f, indent=1)
    return done


def keep(plan_file, folder, results_file):
    """For a run of long tests and for one that was ended early: only the results, there is no report"""
    with open(plan_file, encoding="utf-8") as f:
        p = json.load(f)
    done = results(p, folder, results_file)
    print(f"{len(done)} tests came to an end, {sum(r['ok'] for r in done.values())} of them passed")


def report(plan_file, folder, report_file, results_file):
    with open(plan_file, encoding="utf-8") as f:
        p = json.load(f)
    done = results(p, folder, results_file)

    def cell(x):
        return str(x).replace("|", "\\|").replace("\n", " / ")

    link = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', 'Andre-cmd-rgb/feathernas')}/actions/runs/"
    failed, untested, unchanged, ok, still, notes = [], [], [], [], [], []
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
            elif skipped:  # a test that skips something says so in its notes. That is no pass either
                untested.append(f"| {t} | **not tested**, {cell(skipped[0])} | |")
            else:
                ok.append(f"| {t} | ok | {r['seconds']} s |")
        elif name in p["same"]:
            s = p["same"][name]
            status.passed(name)
            ok.append(f"| {t} | ok, in [run {s['run']}]({link}{s['run']}) with the same image | {s['seconds']} s |")
        elif name in p["unchanged"]:
            s = p["unchanged"][name]
            unchanged.append(f"| {t} | not tested, unchanged since [run {s['run']}]({link}{s['run']}) | |")
        elif name in p["long"] and (p["long"][name] or os.environ.get("LONG_URL")):
            still.append(f"| {t} | **still running** in [a run of its own]({p['long'][name] or os.environ['LONG_URL']}) | |")
        elif name in p["needs"]:
            untested.append(f"| {t} | **not tested**, needs a second image ({p['needs'][name]}) | |")
        else:
            failed.append(f"| {t} | **FAILED** did not finish, no result came | |")
            status.red(name, "did not finish, no result came")
    result = f"**{len(ok)} of {len(p['titles'])} passed**"
    result += f", {len(failed)} failed" if failed else ""
    result += f", {len(untested)} not tested" if untested else ""
    result += f", {len(unchanged)} not tested because nothing changed for them" if unchanged else ""
    result += f", **{len(still)} long ones still running**: {os.environ.get('LONG_URL') or next(iter(p['long'].values()))}" if still else ""
    image = os.environ.get("IMAGE_NAME", "")
    of = p["commit"][:7] if p.get("head") in ("", None, p["commit"]) else f"{p['head'][:7]} merged into main"
    out = ["# Emulator test report", "", f"Image: `{image}`, commit {of}  ", f"Date: {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC  ", f"Result: {result}", "",
           "QEMU `versatilepb` (ARM926, 256 MB). **Times and memory are emulator numbers.** They say nothing about the",
           "speed of the NAS. Board chips (Marvell SATA, network, crypto, clock, real fan) are not emulated.", "",
           "| Test | Result | Time |", "|---|---|---|", *failed, *untested, *still, *ok, *unchanged, "",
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
    wrong = [f"{n} is not in the table" for n in sorted(tests - set(TESTS))] + [f"{n} is in the table, but not in tests.py" for n in sorted((set(TESTS) | CORE | APART | FROM_SCRATCH | LONG) - tests)]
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
    elif what == "report" and len(args) == 4:
        report(*args)
    elif what == "keep" and len(args) == 3:
        keep(*args)
    elif what == "check":
        check()
    else:
        sys.exit(__doc__)
