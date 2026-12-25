#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What other runs of this repository have put aside. GitHub's cache does not do this: there, a branch sees only its own things
and those of main.

  artifacts.py get NAME FOLDER [COUNT [BRANCH...]]     the newest (or the newest COUNT) with this name, and the newest 4 of each
                                           BRANCH -> FOLDER/1, FOLDER/2 ...
                                           Says how many there were. None is no error
Only from runs of our own branches, never from those of a fork. Env: GH_TOKEN, GITHUB_REPOSITORY, GITHUB_API_URL"""
import io
import json
import os
import sys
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


def get(name, folder, count, branches):
    ours = find(name, branches)
    wanted = {a["id"]: a for a in ours[:count]}
    for b in branches:
        wanted.update({a["id"]: a for a in [a for a in ours if a["workflow_run"]["head_branch"] == b][:4]})
    done = 0
    for a in wanted.values():
        try:
            ask(a["archive_download_url"])
            continue
        except urllib.error.HTTPError as e:
            if e.code != 302:
                print(f"{name} of run {a['workflow_run']['id']}: GitHub answers {e.code}", file=sys.stderr)
                continue
            where = e.headers["Location"]
        # The place where it lies has its own signature in the address, our token must not go there
        with urllib.request.urlopen(where, timeout=300) as r, zipfile.ZipFile(io.BytesIO(r.read())) as z:
            z.extractall(os.path.join(folder, str(done + 1)))
        done += 1
        print(f"{name}: from run {a['workflow_run']['id']}, {a['workflow_run']['head_branch']}", file=sys.stderr)
    print(done)


if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[1] != "get":
        sys.exit(__doc__)
    try:
        get(sys.argv[2], sys.argv[3], int((sys.argv + ["1"])[4]), [b for b in sys.argv[5:] if b])
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:  # then it is built again, that only takes longer
        print(f"{sys.argv[2]}: {e}", file=sys.stderr)
        print(0)
