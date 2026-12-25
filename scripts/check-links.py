#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Do the documents name only what exists?  check-links.py [--web]

Looks at every *.md file that git knows, in a second:
- links to files and to headings, also those that go through github.com to the branch main
- names of files, `boot/layout.conf` or only `preflight.sh`, and the scripts in blocks of commands
- commands of feather-ctl and feather-tool, compared with what their sources accept
With --web also at addresses on the internet, which can fail for reasons of their own."""
import os
import re
import subprocess
import sys
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
os.chdir(ROOT)
FILES = set(subprocess.run(["git", "-c", "safe.directory=*", "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")) - {""}
FOLDERS = {os.path.dirname(f) for f in FILES} | {f.split("/")[0] for f in FILES if "/" in f}
TOP = {f.split("/")[0] for f in FILES if "/" in f}
# Made by a build, so git does not know them
MADE = re.compile(r"^web/(dist/(featherd|feather-ctl)|target)")
OURS = re.compile(r"https://github\.com/andre-cmd-rgb/feathernas/(?:blob|tree)/main/", re.I)
NAMES = {os.path.basename(f) for f in FILES}
SOURCE = r"[\w.-]+\.(?:sh|py|rs|c|md|yml|ps1)"
# Scripts of QTS, a source file that one of our kernel patches makes, and the report of a test run
ELSEWHERE = {"check_bootcmd.sh", "init_hardware.sh", "shutdown_check.sh", "rules.c", "report.md"}
problems, web = [], {}


def anchors(path):
    """The names that GitHub gives to the headings of a file."""
    seen, out, code = {}, set(), False
    for line in open(path, encoding="utf-8"):
        code ^= line.startswith("```")
        m = None if code else re.match(r"#+ +(.*)", line)
        if not m:
            continue
        text = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", m[1]).strip().lower()
        name = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
        n = seen[name] = seen.get(name, -1) + 1
        out.add(f"{name}-{n}" if n else name)
    return out


def known(path):
    path = path.rstrip("/")
    return path in FILES or path in FOLDERS or bool(MADE.match(path))


def commands():
    """What the two programs accept, as their sources say it: {"feather-ctl": {("share", "add"), ...}, "feather-tool": ...}"""
    ctl = set()
    for path in ("web/common/src/cmd.rs", "web/feather-ctl/src/main.rs"):
        # ["share", "add", name, rest @ ..] => ...   Only the fixed words at the beginning
        for words in re.findall(r"^\s*\[(\"[^]]*)\][^\n]*=>", open(path, encoding="utf-8").read(), flags=re.M):
            fixed = re.match(r'(?:"[\w=-]+"(?:, |$))+', words)
            if fixed:
                ctl.add(tuple(re.findall(r'"([\w=-]+)"', fixed[0])))
    tool = {(c,) for c in re.findall(r'!strcmp\(c, "(\w+)"\)', open("rootfs/package/feather-tools/src/tool.c", encoding="utf-8").read())}
    return {"feather-ctl": ctl, "feather-tool": tool}


COMMANDS = commands()
for program, accepts in COMMANDS.items():
    if len(accepts) < 5:
        problems.append(f"check-links.py finds only {len(accepts)} commands in the source of {program}. Was it written in another way?")

for md in sorted(f for f in FILES if f.endswith(".md")):
    text = open(md, encoding="utf-8").read()
    prose = re.sub(r"^```.*?^```", "", text, flags=re.M | re.S)
    here = os.path.dirname(md)
    for target in re.findall(r"\]\(([^)\s]+)\)|(?:src|srcset|href)=\"([^\"]+)\"", prose):
        target = target[0] or target[1]
        ours = OURS.match(target)
        if not ours and re.match(r"https?://", target):
            web.setdefault(target.split("#")[0], md)
            continue
        path, _, anchor = target.partition("#")
        path = path[ours.end():] if ours else os.path.normpath(os.path.join(here, path)) if path else md
        path = path.replace(os.sep, "/")
        if not known(path):
            problems.append(f"{md}: {target} does not exist")
        elif anchor and anchor not in anchors(path):
            problems.append(f"{md}: {target}: no such heading")
    # `folder/file.ext` in the text, seen from the top folder or from the folder of the document
    for name in re.findall(r"`([\w.-]+(?:/[\w.-]+)+/?)`", prose):
        beside = os.path.normpath(os.path.join(here, name)).replace(os.sep, "/")
        if name.split("/")[0] in TOP and not known(name) and not known(beside):
            problems.append(f"{md}: `{name}` does not exist")
    # Only `preflight.sh`: somewhere there must be one
    for name in re.findall(rf"`({SOURCE})`", prose):
        if name not in NAMES | ELSEWHERE:
            problems.append(f"{md}: there is no file `{name}`")
    blocks = re.findall(r"^\s*```.*?^\s*```", text, flags=re.M | re.S)
    for name in re.findall(rf"(?<![\w./$~-])((?:{'|'.join(map(re.escape, TOP))})/[\w./-]*{SOURCE})(?![\w*-])", "\n".join(blocks)):
        if not known(name):
            problems.append(f"{md}: {name} in a block of commands does not exist")
    for code in blocks + re.findall(r"`([^`\n]+)`", prose):
        for program, said in re.findall(r"\b(feather-ctl|feather-tool)((?: [a-z][\w=-]*)+)", code):
            said = tuple(said.split())
            if not any(said[:len(c)] == c for c in COMMANDS[program]):
                problems.append(f"{md}: {program} has no command \"{' '.join(said)}\"")

if "--web" in sys.argv[1:]:
    for url, md in sorted(web.items()):
        try:
            urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (link check)"}), timeout=30).close()
        except Exception as e:
            problems.append(f"{md}: {url}: {e}")

print("\n".join(problems) or f"{len(web)} links to the internet{'' if '--web' in sys.argv[1:] else ' (not tried)'}, all others work")
sys.exit(bool(problems))
