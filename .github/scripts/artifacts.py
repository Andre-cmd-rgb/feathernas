#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What other runs of this repository have put aside. GitHub's cache does not do this: there, a branch sees only its own things
and those of main.

  artifacts.py get NAME FOLDER [COUNT [BRANCH...]]     the newest (or the newest COUNT) with this name, and the newest 4 of each
                                           BRANCH -> FOLDER/1, FOLDER/2 ...
                                           Says how many there were. None is no error
  artifacts.py from RUN NAME FOLDER        that of one certain run
  artifacts.py wait NAME FOLDER JOB        one of this very run, as soon as it is there, although the job that makes it is still at work
Only from runs of our own branches, never from those of a fork. Env: GH_TOKEN, GITHUB_REPOSITORY, GITHUB_API_URL, for "wait" GITHUB_RUN_ID"""
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

API = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{os.environ.get('GITHUB_REPOSITORY', '')}"


class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def ask(url):
    q = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {os.environ['GH_TOKEN']}"})
    return urllib.request.build_opener(Stay).open(q, timeout=60)


def find(name, branches=()):
    """All with this name, the newest first. Looks further back until there is one of each branch, but not for ever"""
    rows = []
    for page in range(1, 6 if branches else 2):
        more = json.load(ask(f"{API}/actions/artifacts?per_page=100&page={page}&name={urllib.parse.quote(name)}"))["artifacts"]
        rows += [a for a in more if a["workflow_run"]]
        if len(more) < 100 or set(branches) <= {a["workflow_run"]["head_branch"] for a in rows}:
            break
    ours = [a for a in rows if not a["expired"] and a["name"] == name and a["workflow_run"]["head_repository_id"] == a["workflow_run"]["repository_id"]]
    return sorted(ours, key=lambda a: a["created_at"], reverse=True)


def fetch(a, folder):
    """Unpacks this artifact there. -> did it work?"""
    try:
        ask(a["archive_download_url"])
        return False
    except urllib.error.HTTPError as e:
        if e.code != 302:
            print(f"{a['name']} of run {a['workflow_run']['id']}: GitHub answers {e.code}", file=sys.stderr)
            return False
        where = e.headers["Location"]
    # The place where it lies has its own signature in the address, our token must not go there
    with urllib.request.urlopen(where, timeout=300) as r, zipfile.ZipFile(io.BytesIO(r.read())) as z:
        z.extractall(folder)
    return True


def wait(name, folder, job):
    """GitHub answers 1000 questions an hour, for all runs together: one computer may ask like this, not all of them"""
    run, asked = f"{API}/actions/runs/{os.environ['GITHUB_RUN_ID']}", 0
    while True:
        try:
            there = [a for a in json.load(ask(f"{run}/artifacts?name={urllib.parse.quote(name)}"))["artifacts"] if a["name"] == name]
            if there and fetch(max(there, key=lambda a: a["created_at"]), folder):
                return
            if asked % 5 == 4:
                j = next((j for j in json.load(ask(f"{run}/jobs?per_page=100"))["jobs"] if j["name"].split(" / ")[-1] == job), None)
                if j and j["conclusion"] not in (None, "success"):
                    sys.exit(f"{job} has ended without {name}")
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
            print(f"{name}: {e}", file=sys.stderr)
        asked += 1
        time.sleep(3 if asked < 100 else 30)


def of_run(run, name, folder):
    a = next((a for a in json.load(ask(f"{API}/actions/runs/{int(run)}/artifacts?name={urllib.parse.quote(name)}"))["artifacts"] if a["name"] == name and not a["expired"]), None)
    w = a and a["workflow_run"]
    return bool(a) and w["head_repository_id"] == w["repository_id"] and fetch(a, folder)


def get(name, folder, count, branches):
    ours = find(name, branches)
    wanted = {a["id"]: a for a in ours[:count]}
    for b in branches:
        wanted.update({a["id"]: a for a in [a for a in ours if a["workflow_run"]["head_branch"] == b][:4]})
    done = 0
    for a in wanted.values():
        if not fetch(a, os.path.join(folder, str(done + 1))):
            continue
        done += 1
        print(f"{name}: from run {a['workflow_run']['id']}, {a['workflow_run']['head_branch']}", file=sys.stderr)
    print(done)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "wait":
        wait(*sys.argv[2:])
        sys.exit()
    if len(sys.argv) == 5 and sys.argv[1] == "from":
        try:
            sys.exit(not of_run(*sys.argv[2:]))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
            sys.exit(f"{sys.argv[3]} of run {sys.argv[2]}: {e}")
    if len(sys.argv) < 4 or sys.argv[1] != "get":
        sys.exit(__doc__)
    try:
        get(sys.argv[2], sys.argv[3], int((sys.argv + ["1"])[4]), [b for b in sys.argv[5:] if b])
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:  # then it is built again, that only takes longer
        print(f"{sys.argv[2]}: {e}", file=sys.stderr)
        print(0)
