#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""tests/tests.py in groups, each on a computer of its own, and one report of all.

  emulator-tests.py run GROUP IMAGE WORK REPORT     runs the tests of one group
  emulator-tests.py merge FOLDER REPORT             FOLDER/*/report.md -> one report; fails if a test failed
                                                    or if any test of tests.py is in none of them

Side by side on one small computer the emulated NAS gets too slow for the times that some tests expect.
"""
import glob
import json
import os
import re
import signal
import subprocess
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
TESTS = os.path.join(REPO, "tests", "tests.py")
# Function names, up to about 15 minutes each and each on a runner of its own, so that results come early. Three cannot be
# shorter, they wait in real time: way_back 34 minutes, idle 7 and twice IDLE_MINUTES, fifteen_minutes 17.
# The longest first: GitHub runs 20 jobs at a time, the others begin when the first ones have finished.
# Tests of one group follow each other on the same emulated NAS where they can, which saves its setup
GROUPS = {
    "way-back": {"way_back"},
    "idle": {"idle"},
    "cuts": {"rules_cut"},
    "disks": {"replace", "late_disk", "extra_disk"},
    "refusing": {"refusing_disk", "refusing_journal"},
    "reading": {"only_reading"},
    "spots": {"unreadable_spot", "refusing_stripe", "refusing_stretch"},
    "differences": {"bad_spots"},
    "pulled": {"good_disk_pulled", "failed_alone"},
    "failed": {"failed_disk", "separate_pulled"},
    "fifteen": {"fifteen_minutes"},
    "quiet": {"silent_disk", "sleep"},
    "mute": {"mute_from_start"},
    "first": {"first_button", "second_copy", "accounts"},
    "usb": {"usb", "folder_rules"},
    "helpers": {"hung_server", "dead_services", "vanished", "watch_logic", "same_on_both"},
    "start": {"no_disks", "built_in_key", "no_secrets", "no_example", "no_dhcp", "foreign_disks", "boot_tools"},
    "web": {"web_blank", "web_qnap", "late_settings"},
    "mirror": {"degraded", "split"},
    "many": {"many_files"},
    "from-older": {"from_four", "update_between"},
    "faults": {"watchdog", "crash", "supervise", "no_programs", "smart", "board", "buttons"},
    "foreign": {"foreign_settings"},
    "moved": {"moved_disks", "no_address"},
    "sharing": {"setup", "smb", "small_files", "ports", "names", "restart", "power_cut", "full", "hostile"},
    "update": {"update", "update_server"},
    "first-start": {"unconfirmed"},
    "restarts": {"restart_twice", "crash_report"},
    "network": {"flicker", "fixed"},
}
# Where a test goes that is not named above, for example a new one
REST = "network"
# This one waits for the older versions, so it is a job of its own in image.yml
APART = "from-older"
# A group that takes longer hangs. It is stopped, so that its log comes soon
LIMIT = 50  # minutes, and for idle also its waiting


def all_tests():
    """Function name -> (title, what it needs that is not there or None)."""
    text = open(TESTS, encoding="utf-8").read()
    found = re.findall(r"^@test\(\"(.*)\"\)\n(?:@.*\n)*def (\w+)\(.*\n((?:(?:[ \t].*)?\n)*)", text, re.M)
    tests = {}
    for title, name, body in found:
        need = [x for x in re.findall(r"environ\.get\(\"(\w+_IMAGE)\"\)", body) if not os.environ.get(x)]
        tests[name] = (title, need[0] if need else None)
    if not found or len(tests) != len(found) or len(found) != len(re.findall(r"^@test\(", text, re.M)):
        sys.exit("tests.py looks different than expected, not every test was found")
    return tests


def run(group, image, work, report):
    named = set().union(*GROUPS.values())
    tests = {k: v for k, v in all_tests().items() if k in GROUPS[group] or (group == REST and k not in named)}
    names = [k for k, (_, need) in tests.items() if not need]
    with open(os.path.join(os.path.dirname(report), "not-tested.txt"), "w", encoding="utf-8") as f:
        f.writelines(f"| {title} | **not tested**, needs a second image ({need}) | |\n" for title, need in tests.values() if need)
    p = subprocess.Popen([sys.executable, "-u", "-X", "faulthandler", TESTS, image, "--work", work, "--report", report, "--only", f"^({'|'.join(names)})$"])
    minutes = LIMIT + ("idle" in tests and 2 * int(os.environ.get("IDLE_MINUTES", 0)))
    try:
        sys.exit(p.wait(minutes * 60))
    except subprocess.TimeoutExpired:
        print(f"FAILED {group}: stopped after {minutes} minutes. This is where it was:", flush=True)
        p.send_signal(signal.SIGABRT)  # faulthandler prints the lines of the program
        p.wait()
        sys.exit(1)


def section(text, title):
    """The table rows below a heading, without the head of the table."""
    part = re.split(r"^## ", text, flags=re.M)
    part = part[0] if title is None else next((x for x in part if x.startswith(title)), "")
    return [x for x in part.splitlines() if x.startswith("| ")][1:]


def merge(folder, report):
    texts = [open(r, encoding="utf-8").read() for r in sorted(glob.glob(os.path.join(folder, "*", "report.md")))]
    if not texts:
        sys.exit("no group has a report")
    tests = all_tests()
    skipped = [row for p in sorted(glob.glob(os.path.join(folder, "*", "not-tested.txt"))) for row in open(p, encoding="utf-8").read().splitlines()]
    want = len(tests) - len(skipped)
    results = [row for x in texts for row in section(x, None)]
    failed = [row for row in results if "| ok |" not in row]
    # A test that skips something says so in its notes. That is no pass either
    quiet = [row for x in texts for row in section(x, "Measured") if "SKIPPED" in row]
    summary = f"**{len(results) - len(failed)} of {len(tests)} passed**"
    if len(results) != want:
        summary += f", {want - len(results)} did not finish"
    if skipped or quiet:
        summary += f", {len(skipped) + len(quiet)} not tested"
    head = re.sub(r"\*\*\d+ of \d+ passed\*\*", summary, texts[0].split("\n| Test |")[0])
    out = [head, "| Test | Result | Time |", "|---|---|---|", *failed, *skipped, *(r for r in results if r not in failed), "",
           "## Measured along the way", "", "| What | Value |", "|---|---|", *(row for x in texts for row in section(x, "Measured"))]
    sizes = re.search(r"^## Sizes in bytes.*", texts[0], re.M | re.S)
    if sizes:
        out += ["", sizes[0].rstrip()]
    with open(report, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    print(summary)
    sys.exit(bool(failed or len(results) != want))


if __name__ == "__main__":
    if sys.argv[1:] == ["groups"]:
        print(json.dumps([g for g in GROUPS if g != APART]))
        sys.exit()
    if len(sys.argv) == 6 and sys.argv[1] == "run" and sys.argv[2] in GROUPS:
        run(*sys.argv[2:])
    if len(sys.argv) == 4 and sys.argv[1] == "merge":
        merge(*sys.argv[2:])
    sys.exit(__doc__)
