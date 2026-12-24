#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""A red test can be seen at once and not only in the report, which comes when the last test is through: as the status
"red/TEST" on the commit, with the reason.

  status.py before BRANCH     the tests that were red the last time on this branch, also in runs that were ended early

Env: GH_TOKEN (with "statuses: write", which runs for pull requests of others do not have), GITHUB_REPOSITORY, GITHUB_SHA,
GITHUB_RUN_ID, GITHUB_API_URL. Whatever goes wrong here is only printed. It never makes a test red, and never green"""
import json
import os
import sys
import urllib.parse
import urllib.request

# Not for the programs that are started from here
TOKEN = os.environ.pop("GH_TOKEN", "")
REPO, SHA, RUN = (os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_SHA", "GITHUB_RUN_ID"))
API = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{REPO}"
PAGE = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}/actions/runs/{RUN}"
known = {}  # commit -> the red ones, as they were when this program asked first


def ask(path, data=None):
    if not (TOKEN and REPO):
        return None
    q = urllib.request.Request(API + path, data and json.dumps(data).encode(), {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}"})
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            return json.load(r)
    except (OSError, ValueError) as e:
        print(f"      GitHub, {path.split('?')[0]}: {e}", file=sys.stderr, flush=True)
        return None


def reds(commit):
    if commit not in known:
        rows = (ask(f"/commits/{commit}/status?per_page=100") or {}).get("statuses", [])
        known[commit] = {r["context"][4:] for r in rows if r["context"].startswith("red/") and r["state"] == "failure"}
    return known[commit]


def say(name, state, text):
    text = " ".join(str(text).split())
    if SHA:
        ask(f"/statuses/{SHA}", {"state": state, "context": "red/" + name, "description": text[:137] + "..." if len(text) > 140 else text, "target_url": PAGE})


def red(name, why):
    say(name, "failure", why or "no reason given")


def passed(name):
    """If it was red in an earlier run of the same commit: that stays to be seen, but it is no failure any more"""
    if SHA and name in reds(SHA):
        say(name, "success", "was red in an earlier run of this commit, passed in this one")


def before(branch):
    rows = (ask(f"/actions/workflows/image.yml/runs?per_page=8&branch={urllib.parse.quote(branch, safe='')}") or {}).get("workflow_runs", [])
    names = set()
    for r in rows:
        if str(r["id"]) == RUN:
            continue
        names |= reds(r["head_sha"])
        if r["conclusion"] in ("success", "failure"):  # this one came to its end, so older ones say nothing new
            break
    return names


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "before":
        sys.exit(__doc__)
    print(" ".join(sorted(before(sys.argv[2]))))
