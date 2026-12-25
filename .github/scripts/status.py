#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What everybody can see on a commit while its tests still run. Two kinds of statuses:
  red/TEST     a test is red, with the reason. As soon as it ends, not only in the report after the last test
  long/TEST    a test with a run of its own (long.yml): still running, passed or red. The commit is only green with all of them

  status.py before BRANCH     the tests that were red the last time on this branch, also in runs that were ended early
  status.py running           long tests that run now: NAME:KEY:LINK
  status.py start PLAN        starts long.yml for the long tests of this plan, and says so on the commit. Prints url=
  status.py finish FOLDER     in long.yml, at the end: what is still open gets its result from the files there. None = did not finish

Env: GH_TOKEN (with "statuses: write", which runs for pull requests of others do not have; "start" needs "actions: write"),
GITHUB_REPOSITORY, COMMIT or GITHUB_SHA, GITHUB_RUN_ID, GITHUB_API_URL; in long.yml LONG = the run that has started it
Whatever goes wrong here is only printed, but for "start". It never makes a test red, and never green"""
import glob
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

# Not for the programs that are started from here
TOKEN = os.environ.pop("GH_TOKEN", "")
REPO, RUN = (os.environ.get(k, "") for k in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
SHA = os.environ.get("COMMIT") or os.environ.get("GITHUB_SHA", "")
LONG = int(os.environ.get("LONG") or 0)
API = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{REPO}"
PAGE = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}/actions/runs/"
known = {}  # commit -> the red ones, as they were when this program asked first


def ask(path, data=None):
    if not (TOKEN and REPO):
        return None
    q = urllib.request.Request(API + path, data and json.dumps(data).encode(), {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}"})
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            return json.loads(r.read() or b"{}")
    except (OSError, ValueError) as e:
        print(f"      GitHub, {path.split('?')[0]}: {e}", file=sys.stderr, flush=True)
        return None


def statuses(commit):
    return (ask(f"/commits/{commit}/status?per_page=100") or {}).get("statuses", [])


def reds(commit):
    if commit not in known:
        known[commit] = {r["context"][4:] for r in statuses(commit) if r["context"].startswith("red/") and r["state"] == "failure"}
    return known[commit]


def say(commit, context, state, text, url=PAGE + RUN):
    text = " ".join(str(text).split())
    if commit:
        ask(f"/statuses/{commit}", {"state": state, "context": context, "description": text[:137] + "..." if len(text) > 140 else text, "target_url": url})


def runs(workflow, count, more=""):
    return (ask(f"/actions/workflows/{workflow}/runs?per_page={count}{more}") or {}).get("workflow_runs", [])


def waiting():
    """For long.yml: commit -> tests that it expects from this run. Not only from its own commit: a later one with the same input does not start them again"""
    out = {}
    for commit in {SHA, *(r["head_sha"] for r in runs("image.yml", 25) if r["id"] > LONG)}:
        names = {s["context"][5:] for s in statuses(commit) if s["context"].startswith("long/") and s["state"] == "pending" and s["target_url"] == PAGE + RUN}
        if names:
            out[commit] = names
    return out


def red(name, why):
    why = why or "no reason given"
    say(SHA, "red/" + name, "failure", why)
    for commit, names in waiting().items() if LONG else ():
        if name in names:
            say(commit, "long/" + name, "failure", why)
            if commit != SHA:
                say(commit, "red/" + name, "failure", why)


def passed(name):
    """If it was red in an earlier run of the same commit: that stays to be seen, but it is no failure any more"""
    if SHA and name in reds(SHA):
        say(SHA, "red/" + name, "success", "was red in an earlier run of this commit, passed in this one")
    for commit, names in waiting().items() if LONG else ():
        if name in names:
            say(commit, "long/" + name, "success", "passed")


def before(branch):
    names = set()
    for r in runs("image.yml", 8, "&branch=" + urllib.parse.quote(branch, safe="")):
        if str(r["id"]) == RUN:
            continue
        names |= reds(r["head_sha"])
        if r["conclusion"] in ("success", "failure"):  # this one came to its end, so older ones say nothing new
            break
    return names


def title(tests):
    return "Long tests: " + ", ".join(f"{n} {k[:8]}" for n, k in tests.items())


def running():
    """From the titles of the runs, see title()"""
    return [f"{n}:{k}:{r['html_url']}" for r in runs("long.yml", 40, "&event=workflow_dispatch") if r["status"] != "completed" for n, k in re.findall(r"(\w+) ([0-9a-f]{8})\b", r["display_title"])]


def start(plan):
    with open(plan, encoding="utf-8") as f:
        p = json.load(f)
    still = {x.split(":", 2)[2] for x in running()}  # building took a while: perhaps the other run is over
    new, url = [n for n, u in p["long"].items() if u not in still], ""
    if new:
        name = title({n: p["keys"][n] for n in new})
        answer = ask("/actions/workflows/long.yml/dispatches", {"ref": os.environ["GITHUB_REF_NAME"], "return_run_details": True, "inputs": {"run": RUN, "commit": SHA, "title": name}})
        if answer is None:
            sys.exit("the long tests could not be started")
        url = answer.get("html_url", "")
        for _ in range(12):  # if GitHub does not say which run it is
            if url:
                break
            time.sleep(5)
            url = next((r["html_url"] for r in runs("long.yml", 10, "&event=workflow_dispatch") if r["display_title"] == name and r["head_branch"] == os.environ["GITHUB_REF_NAME"]), "")
        if not url:
            sys.exit("the long tests were started, but their run is not to be found")
    for n, u in p["long"].items():
        say(SHA, "long/" + n, "pending", "still running" + ("" if n in new else ", since an earlier commit with the same input"), url if n in new else u)
    print("url=" + (url or next(iter(p["long"].values()), "")))


def finish(folder):
    done = {}
    for path in glob.glob(os.path.join(folder, "**", "*.json"), recursive=True):
        with open(path, encoding="utf-8") as f:
            done.update({r["name"]: r for r in json.load(f)})
    for commit, names in waiting().items():
        for n in sorted(names):
            r = done.get(n)
            say(commit, "long/" + n, *(("error", "did not finish") if not r else ("success", "passed") if r["ok"] else ("failure", r["why"])))


if __name__ == "__main__":
    what, args = (sys.argv + [""])[1], sys.argv[2:]
    if what == "before" and len(args) == 1:
        print(" ".join(sorted(before(args[0]))))
    elif what == "running":
        print(" ".join(running()))
    elif what == "start" and len(args) == 1:
        start(args[0])
    elif what == "finish" and len(args) == 1:
        finish(args[0])
    else:
        sys.exit(__doc__)
