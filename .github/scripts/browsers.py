#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The page's own tests (web/tests/ui) in the engines of Chrome, Firefox and Safari.
browsers.py chromium|firefox|webkit ...

web/tests/ui_parts.sh writes each test as one file that tests itself and ends its log with END. On a PC it lets Chrome's
artificial clock run. That one stops too early on GitHub's computers and only Chrome has it, so here the clock is the
real one. Most of the time the tests wait, so four run side by side, and the windows of one test as well. Eight were too many:
they measure after fixed times, and 2 of 9 rounds had a red test then. With four, 9 of 9 were green.
Each window in a browser of its own: only one window of a browser has the keyboard."""
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

from playwright.sync_api import Error, sync_playwright

import status

web = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../web")
summary = os.environ.get("GITHUB_STEP_SUMMARY", os.devnull)
AT_ONCE = 4
LONG = ["parts", "careful", "pages", "restart"]  # these begin first, so that none of them is left over at the end
lock = threading.Lock()  # what a test says stays together


def say(line, plain):
    print(plain, flush=True)
    with open(summary, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def write(script, test, folder):
    """The file of a test, with its log out of sight: it would make the page longer"""
    path = os.path.join(folder, test + ".html")
    subprocess.run(["bash", script], env=os.environ | {"PAGE": path, "TEST": test}, check=True)
    with open(path, encoding="utf-8") as f:
        text, n = re.subn(r'(<pre id="log") style="[^"]*"', r"\1 hidden", f.read())
    if n != 1:
        raise SystemExit(f"{path} has no log as expected")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return "file://" + path


def result(page):
    """-> what it says, how many are ok, the lines that failed"""
    fails = []
    try:
        page.wait_for_function("/^END/m.test(document.getElementById('log').textContent)", timeout=240_000)
    except Error as e:
        fails.append("the test did not come to its end: " + str(e).splitlines()[0])
    lines = page.evaluate("document.getElementById('log').textContent").splitlines()
    good = sum(x.startswith("ok") for x in lines)
    fails += [x[6:].strip() for x in lines if x.startswith("FAILED")]
    if not good:
        fails.append("nothing was tested")
    return [x for x in lines if re.match(r"ok|FAILED|    at ", x)], good, fails


def one(name, test, url, sizes):
    """One test in one engine, in all windows. In a thread of its own, so with a playwright of its own
    -> the browser's version, how many are ok, how many failed"""
    start = time.time()
    said, red, count, version = [], [], 0, ""
    try:
        with sync_playwright() as p:
            browsers = [getattr(p, name).launch() for _ in sizes]
            version = browsers[0].version
            # The tests compare dates, so the time zone is fixed (one hour ahead of UTC). Without movement, because they
            # measure after a fixed time, and a slow computer may still be moving things then
            pages = [b.new_context(viewport={"width": w, "height": h}, timezone_id="Etc/GMT-1", reduced_motion="reduce").new_page() for b, (w, h) in zip(browsers, sizes)]
            for page in pages:
                page.goto(url)
            for page, (w, h) in zip(pages, sizes):
                lines, good, fails = result(page)
                said += [f"--- {name} {version}, {test}, window of {w} x {h}", *lines]
                count += good
                red += [f"window of {w} x {h}: {x}" for x in fails]
            for b in browsers:
                b.close()
    except Error as e:
        red.append("the browser gave up: " + str(e).splitlines()[0])
    with lock:
        print("\n".join(said))
        for x in red:
            print(f"::error title=Page in {name}::{test}, {x[:300]}")
        print(f"=== {name}, {test}: {count} ok, {len(red)} failed, {time.time() - start:.0f} s", flush=True)
        if red:
            status.red(f"page-{name}-{test}", red[0] + (f" (and {len(red) - 1} more)" if red[1:] else ""))
        else:
            status.passed(f"page-{name}-{test}")
    return version, count, len(red)


def main():
    script = os.path.join(web, "tests/ui_parts.sh")
    if not os.path.exists(script):
        why = "web/tests/ui_parts.sh does not exist yet"
        print("::warning title=Not tested: Page in the browsers::" + why)
        say(f"- ⚠️ **Page in the browsers: not tested.** {why}", "NOT TESTED")
        return 0
    with open(script, encoding="utf-8") as f:
        text = f.read()
    # The same tests and windows as on a PC
    tests = re.search(r"for test in \$\{TEST:-([a-z ]+)\}", text)[1].split()
    tests.sort(key=lambda t: LONG.index(t) if t in LONG else len(LONG))
    sizes = [tuple(map(int, s.split(","))) for s in re.search(r"for size in ([\d, ]+);", text)[1].split()]
    bad = 0
    with tempfile.TemporaryDirectory() as t:
        urls = {test: write(script, test, t) for test in tests}
        for name in sys.argv[1:]:
            start = time.time()
            with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
                done = [f.result() for f in [pool.submit(one, name, test, url, sizes) for test, url in urls.items()]]
            count, wrong = sum(d[1] for d in done), sum(d[2] for d in done)
            what = f"Page in {name} {max(d[0] for d in done)}"
            took = f"{count} checks passed, {wrong} failed, {len(tests)} tests in {len(sizes)} window sizes, {time.time() - start:.0f} s"
            say(f"- {'❌' if wrong else '✅'} **{what}**: {took}", f"{'FAILED' if wrong else 'PASSED'}: {what} ({took})")
            bad += wrong
    return bad > 0


if __name__ == "__main__":
    sys.exit(main())
