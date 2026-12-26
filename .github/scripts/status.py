#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What everybody can see on a commit while its tests still run: a status red/TEST, or red/TEST.2 for a part of one, with the reason. It is there as
soon as that test ends, not only in the report after the last one

  status.py before BRANCH     what was red the last time on this branch, also in runs that were ended early

Env: COMMIT = the newest one of the branch: a pull request is tested as a merge, and nobody looks at that commit.
GH_TOKEN (with "statuses: write", which runs for pull requests of others do not have), GITHUB_REPOSITORY, GITHUB_SHA, GITHUB_RUN_ID, GITHUB_API_URL
What goes wrong here is only printed. It never makes a test red, and never green"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

# Not for the programs that are started from here
TOKEN = os.environ.pop("GH_TOKEN", "")
REPO, RUN = (os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
SHA = os.environ.get("COMMIT") or os.environ.get("GITHUB_SHA", "")
API = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{REPO}"
PAGE = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}/actions/runs/"
PAUSE = 3  # seconds
known = {}  # commit -> the red ones, as they were when this program asked first


def ask(path, data=None, tries=3):
    if not (TOKEN and REPO):
        return None
    q = urllib.request.Request(API + path, data and json.dumps(data).encode(), {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}"})
    for left in reversed(range(tries)):
        try:
            with urllib.request.urlopen(q, timeout=20) as r:
                return json.loads(r.read() or b"{}")
        except (OSError, ValueError) as e:
            print(f"      GitHub, {path.split('?')[0]}: {e}", file=sys.stderr, flush=True)
            if not left or 400 <= getattr(e, "code", 500) < 500:  # that would be refused again
                return None
        time.sleep(PAUSE)
    return None


def statuses(commit):
    return (ask(f"/commits/{commit}/status?per_page=100") or {}).get("statuses", [])


def reds(commit):
    if commit not in known:
        known[commit] = {r["context"][4:] for r in statuses(commit) if r["context"].startswith("red/") and r["state"] == "failure"}
    return known[commit]


def say(commit, context, state, text, url=PAGE + RUN):
    """-> did GitHub take it?"""
    text = " ".join(str(text).split())
    return bool(commit) and ask(f"/statuses/{commit}", {"state": state, "context": context, "description": text[:137] + "..." if len(text) > 140 else text, "target_url": url}) is not None


def runs(workflow, count, more=""):
    return (ask(f"/actions/workflows/{workflow}/runs?per_page={count}{more}") or {}).get("workflow_runs", [])


def result(r):
    """Of an emulator test or a part of one, as soon as it ends"""
    if r["ok"]:
        passed(r["name"])
    else:
        red(r["name"], r["why"])


def red(name, why):
    why = why or "no reason given"
    say(SHA, "red/" + name, "failure", why)


def passed(name):
    """If it was red in an earlier run of the same commit: that stays to be seen, but it is no failure any more"""
    if SHA and name in reds(SHA):
        say(SHA, "red/" + name, "success", "was red in an earlier run of this commit, passed in this one")


def before(branch):
    names = set()
    for r in runs("image.yml", 8, "&branch=" + urllib.parse.quote(branch, safe="")):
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
