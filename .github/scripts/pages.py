#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""In which browsers the tests of the page (browsers.py) run: only where no earlier run has passed them with exactly the same page,
tests and browser. The run then says "not tested, unchanged since run NUMBER", with a link. On main the result of a branch counts.

  pages.py plan      prints it, and as outputs: page=KEY and browsers=["firefox", ...]
                     Env: EVERYTHING=why  all of them run, for this reason. "this is main" is no such reason: the page is the same
                     there. A release is one. For the lookup GH_TOKEN and GITHUB_REPOSITORY, see artifacts.py
  pages.py inputs    everything that the key is made of

A job that has passed puts aside an artifact with the browser and the key in its name. That is all that is kept."""
import hashlib
import json
import os
import re
import subprocess
import sys

import artifacts

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
BROWSERS = {"chromium": "Chrome", "firefox": "Firefox", "webkit": "WebKit"}
# The page, its tests, the program that steers the browsers (browsers.txt), and what starts and judges the tests
FILES = r"web/(featherd/ui/|tests/ui)|\.github/(browsers\.txt|scripts/(browsers|status)\.py)$"


def inputs():
    """The files as git knows them, and the job itself: its container with the browsers, its steps and settings"""
    rows = subprocess.run(["git", "-c", f"safe.directory={REPO}", "-C", REPO, "ls-tree", "-r", "HEAD"], check=True, capture_output=True, text=True).stdout.splitlines()
    files = [r for r in rows if re.match(FILES, r.split("\t", 1)[1])]
    with open(os.path.join(REPO, ".github/workflows/image.yml"), encoding="utf-8") as f:
        job = re.search(r"^  browsers:\n(?:(?! {0,2}[^\s#]).*\n)+", f.read(), re.M)
    # From its container to its last step, which puts the result aside
    if not job or "container: mcr" not in job[0] or "name: page-${{ matrix.browser }}" not in job[0] or not any(r.endswith("/app.js") for r in files):
        sys.exit("pages.py: the page or the job \"browsers\" in image.yml is not where it was")
    return "\n".join(files) + "\n" + job[0]


def plan():
    key = hashlib.sha256(inputs().encode()).hexdigest()[:20]
    why, run = os.environ.get("EVERYTHING", ""), []
    server = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions/runs/"
    for name, title in BROWSERS.items():
        before = None
        if why in ("", "this is main"):
            try:
                before = next(iter(artifacts.find(f"page-{name}-{key}")), None)
            except (OSError, KeyError, TypeError, ValueError) as e:  # then it runs, that only takes longer
                print(f"page-{name}-{key}: {e}", file=sys.stderr)
        if before:
            number = before["workflow_run"]["id"]
            said = "passed with the same page and tests in" if why else "not tested, unchanged since"
            print(f"Page in {title}: {said} run {number}")
            with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as f:
                f.write(f"- {'✅' if why else 'ℹ️'} Page in {title}: {said} [run {number}]({server}{number})\n")
        else:
            print(f"Page in {title}: runs{', ' + why if why else ''}")
            run.append(name)
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"page={key}\nbrowsers={json.dumps(run)}\n")


if __name__ == "__main__":
    if sys.argv[1:] == ["plan"]:
        plan()
    elif sys.argv[1:] == ["inputs"]:
        print(inputs())
    else:
        sys.exit(__doc__)
