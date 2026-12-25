#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What everybody can see on a commit while its tests still run. Two kinds of statuses:
  red/TEST     a test is red, with the reason. As soon as it ends, not only in the report after the last test
  long/TEST    a test with a run of its own (long.yml): still running, passed or red. The commit is only green with all of them

  status.py before BRANCH     the tests that were red the last time on this branch, also in runs that were ended early
  status.py running           long tests that run now: NAME:KEY:LINK
  status.py start PLAN        starts long.yml for the long tests of this plan, and says so on the commit. Prints url=
  status.py finish FOLDER     in long.yml, at the end: what is still open gets its result from the files there. None = did not finish

Env: COMMIT = the newest one of the branch: a pull request is tested as a merge, and nobody looks at that commit.
GH_TOKEN (with "statuses: write", which runs for pull requests of others do not have; "start" needs "actions: write"),
GITHUB_REPOSITORY, GITHUB_SHA, GITHUB_RUN_ID, GITHUB_API_URL, for a pull request GITHUB_HEAD_REF; in long.yml LONG = the run that has started it,
and its plan in plan/plan.json. Its own commit gets each result at once, others that wait for the same tests get theirs at the end:
GitHub answers 1000 questions an hour, for all runs together
What goes wrong while tests run is only printed. "start" and "finish" end with an error. It never makes a test red, and never green"""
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
if LONG:  # what is tested may be a merge. The plan says which commit people look at
    with open("plan/plan.json", encoding="utf-8") as plan_file:
        PLAN = json.load(plan_file)
    SHA = PLAN["head"]
API = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{REPO}"
PAGE = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}/actions/runs/"
PAUSE = 3  # seconds
LAST = "Say how it ended"  # the last step in long.yml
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


def ours(commit):
    """The long tests that this commit expects from this run. After it was opened again a pull request may wait for another one"""
    answer = ask(f"/commits/{commit}/status?per_page=100")
    return None if answer is None else {s["context"][5:] for s in answer["statuses"] if s["context"].startswith("long/") and s["target_url"] == PAGE + RUN}


def ended(r):
    """What a long test says on the commit. One that skips something has not passed"""
    skipped = [k for k, v in r.get("notes", []) if "SKIPPED" in str(v)]
    return ("failure", r["why"]) if not r["ok"] else ("error", "not tested: " + skipped[0]) if skipped else ("success", "passed")


def result(r):
    """Of an emulator test, as soon as it ends. If GitHub does not say what the commit expects, only finish() writes it"""
    name = r["name"]
    if LONG:
        if name not in (ours(SHA) or ()):
            return
        say(SHA, "long/" + name, *ended(r))
    if r["ok"]:
        passed(name)
    else:
        red(name, r["why"])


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


def title(tests):
    return "Long tests: " + ", ".join(f"{n} {k[:8]}" for n, k in tests.items())


def running():
    """From the titles of the runs, see title()"""
    return [f"{n}:{k}:{r['html_url']}" for r in runs("long.yml", 40, "&event=workflow_dispatch") if r["status"] != "completed" for n, k in re.findall(r"(\w+) ([0-9a-f]{8})\b", r["display_title"])]


def ends(url):
    """Is this run of long tests over, or about to be? What asks for its results after it has begun with its last step may come too late"""
    jobs = ask(f"/actions/runs/{url.rsplit('/', 1)[1]}/jobs")
    steps = [s for j in jobs["jobs"] for s in j["steps"] if s["name"] == LAST] if jobs else []
    return not jobs or any(j["status"] == "completed" for j in jobs["jobs"]) or any(s["status"] in ("in_progress", "completed") for s in steps)


def start(plan):
    with open(plan, encoding="utf-8") as f:
        p = json.load(f)

    def pending(n, text, url):
        # Without this status the commit would look green, whatever comes out
        if not say(SHA, "long/" + n, "pending", text, url):
            sys.exit(f"GitHub does not take the status long/{n}")
    # Building took a while: perhaps the other run is over. It is told first that this commit waits too, and only then asked
    for n, u in p["long"].items():
        if u:
            pending(n, "still running, since an earlier commit with the same input", u)
    over = {u for u in set(p["long"].values()) if not u or ends(u)}
    new, url = [n for n, u in p["long"].items() if u in over], ""
    if new:
        name = title({n: p["keys"][n] for n in new})
        # A branch that is older than long.yml does not have it, main has. What is tested comes from p["commit"] in both cases
        for ref in (os.environ.get("GITHUB_HEAD_REF") or os.environ["GITHUB_REF_NAME"], "main"):
            answer = ask("/actions/workflows/long.yml/dispatches", {"ref": ref, "return_run_details": True, "inputs": {"run": RUN, "commit": p["commit"], "title": name}}, 1)
            if answer is not None:
                break
        else:
            sys.exit("the long tests could not be started")
        url = answer.get("html_url", "")
        for _ in range(12):  # if GitHub does not say which run it is
            if url:
                break
            time.sleep(5)
            url = next((r["html_url"] for r in runs("long.yml", 10, "&event=workflow_dispatch") if r["display_title"] == name), "")
        if not url:
            sys.exit("the long tests were started, but their run is not to be found")
    for n in new:
        pending(n, "still running", url)
    print("url=" + (url or next(iter(p["long"].values()), "")))


def finish(folder):
    done = {}
    for path in glob.glob(os.path.join(folder, "**", "*.json"), recursive=True):
        try:
            with open(path, encoding="utf-8") as f:
                done.update({r["name"]: r for r in json.load(f)})
        except ValueError as e:  # half a file, from a run that was ended
            print(f"{path}: {e}", file=sys.stderr)
    time.sleep(PAUSE * 5)  # until GitHub tells the others that this step has begun, see ends()
    # Later commits with the same input wait too. Their runs have put aside an artifact "waits"
    others = ask("/actions/artifacts?name=waits&per_page=100")
    unsure = [] if others else ["others that wait for this run"]
    for commit in {SHA, *(a["workflow_run"]["head_sha"] for a in (others or {"artifacts": []})["artifacts"]
                          if a["created_at"] >= PLAN["time"] and a["workflow_run"]["head_repository_id"] == a["workflow_run"]["repository_id"])}:
        names = ours(commit)
        # Also what has a result already: somebody may have run this run again
        said = [say(commit, "long/" + n, *(ended(done[n]) if n in done else ("error", "did not finish"))) for n in sorted(names or ())]
        if names is None or not all(said):
            unsure.append(commit)
    if unsure:
        sys.exit(f"these do not have all results: {' '.join(unsure)}. Run this job again")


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
