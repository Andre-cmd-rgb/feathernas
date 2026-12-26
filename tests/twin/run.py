#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The tests on the twin: which, on which computer, and one report of all. What starts and judges them is .github/scripts/emulator-tests.py.

  run.py jobs                    jobs=["1", "2", ...] for the workflow, one computer each
  run.py run JOB IMAGE WORK OUT  the tests of one computer -> OUT/tests/. What is red gets a status red/twin/NAME on the commit at once.
                                 JOB can also be a list of tests, "setup smb"
  run.py report FOLDER           FOLDER/**/*.json -> a report in Markdown. Fails if a test was red or has no result
"""
import glob
import importlib.util
import json
import os
import sys
import time

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, os.path.join(REPO, ".github", "scripts"))
_spec = importlib.util.spec_from_file_location("emulator_tests", os.path.join(REPO, ".github", "scripts", "emulator-tests.py"))
emulator_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(emulator_tests)
status = emulator_tests.status
# Two helps for the slow ARM board: parts of long tests on several computers, and a faster clock of its own
emulator_tests.units = lambda name: [name]
emulator_tests.faster_clock = lambda work: None

# Four emulators at a time, each with a clock that goes eight times faster: that is what four processors can do. With six at a time some tests hit
# their time limits
COMPUTERS = 10
PART = "TORRENTS_IMAGE"  # the tests that need the program for downloads have a computer of their own, "downloads"


def tests():
    """name -> what else it needs, of all that the twin can run. No older version was ever built for a PC, so the tests that need one are not here"""
    return {n: need for n, (_, need) in emulator_tests.functions()[1].items() if need in (None, PART)}


def share():
    """The longest first, each to the computer that has least to do. The seconds are those of the ARM board, here they are only a measure"""
    load = [[0, []] for _ in range(COMPUTERS)]
    for n in sorted((n for n, need in tests().items() if not need), key=lambda n: -emulator_tests.seconds(n, {})):
        least = min(load, key=lambda x: x[0])
        least[0] += emulator_tests.seconds(n, {})
        least[1].append(n)
    return {str(i + 1): names for i, (_, names) in enumerate(load)}


def run(job, image, work, out):
    names = [n for n, need in tests().items() if need == PART] if job == "downloads" else share().get(job) or job.split()
    os.environ.update({"FEATHER_TWIN": "1", "FEATHER_WARP": os.environ.get("FEATHER_WARP", "8"), "FEATHER_WARP_SINCE": str(int(time.time())), "LANES": os.environ.get("LANES", "4")})
    # A name of its own: the ARM board may run the same test for the same commit
    status.result = lambda r: (status.passed if r["ok"] else lambda name: status.red(name, r["why"]))("twin/" + r["name"])
    emulator_tests.some(image, work, out, names)


def times():
    """How long this run has taken, from GitHub"""
    run, jobs = (status.ask(f"/actions/runs/{status.RUN}{x}") for x in ("", "/jobs?per_page=100"))
    if not run or not jobs:
        return []
    at = lambda t: time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ"))
    done = [(j["name"], at(j["started_at"]), at(j["completed_at"])) for j in jobs["jobs"] if j["completed_at"] and j["conclusion"] != "skipped"]
    first = at(run["run_started_at"])
    return [f"**{(max(end for _, _, end in done) - first) / 60:.1f} minutes** from the push to the last result, with the waiting for free computers.", "",
            "| Job | Began after | Took |", "|---|---|---|", *(f"| {name} | {begin - first:.0f} s | {end - begin:.0f} s |" for name, begin, end in done), ""]


def report(folder):
    done = {}
    for path in glob.glob(os.path.join(folder, "**", "*.json"), recursive=True):
        with open(path, encoding="utf-8") as f:
            done.update({r["name"]: r for r in json.load(f)})
    cell = lambda x: str(x).replace("|", "\\|").replace("\n", " / ")[:600]
    red, good = [], []
    for n in tests():
        r = done.get(n, {"ok": False, "why": "did not finish, no result came", "seconds": "", "notes": []})
        skipped = [k for k, v in r["notes"] if "SKIPPED" in str(v)]
        if r["ok"] and not skipped:
            good.append(f"| {n} | ok | {r['seconds']} |")
        else:
            red.append(f"| {n} | **red**: {cell(r['why'] or 'not tested, ' + skipped[0])} | {r['seconds']} |")
        if n not in done:
            status.red("twin/" + n, r["why"])
    print("\n".join(["# Tests on the twin", "", f"**{len(good)} of {len(good) + len(red)} passed**, commit {status.SHA[:7]}. The twin is a PC, see tests/twin/README.md. "
                     "Whether an image can be released is decided on the ARM board.", "", *times(),
                     "| Test | Result | Seconds on the clock of the twin |", "|---|---|---|", *red, *good]))
    return bool(red)


if __name__ == "__main__":
    what, args = (sys.argv + [""])[1], sys.argv[2:]
    if what == "jobs":
        print("jobs=" + json.dumps(list(share())))
    elif what == "run" and len(args) == 4:
        run(*args)
    elif what == "report" and args:
        sys.exit(report(args[0]))
    else:
        sys.exit(__doc__)
