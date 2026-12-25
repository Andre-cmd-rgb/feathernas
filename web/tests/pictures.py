#!/usr/bin/env python3
"""Makes the pictures of the README again: docs/images/{home,files,downloads,setup}-{light,dark}.png. "make pictures" builds the page and calls this.
pictures.py FEATHERD FOLDER [BROWSER]      BROWSER: Chrome or Chromium, found by itself if it is in a usual place

Everything in them is the made-up data of "featherd --demo". No NAS is asked, and nothing leaves this computer. Look at them
before you commit them: the graphs and the dates are never the same twice. For Linux, also in WSL."""
import base64, json, os, shutil, socket, subprocess, sys, tempfile, time

# Name, kind of demo, size of the window, what to do after the start, and what must be there before the picture is made
LOGIN = """(() => { const f = document.querySelectorAll('input'), set = (e, v) => { e.value = v; e.dispatchEvent(new Event('input', { bubbles: true })); };
  if (f.length < 2) return false; set(f[0], 'robin'); set(f[1], 'feather-demo'); f[1].form.requestSubmit(); return true; })()"""
SEEN = "document.querySelector('main')?.innerText.includes(%s)"
CLICK = "(() => { const b = [...document.querySelectorAll('button, .row, [role=row], [role=option]')].find(b => b.innerText.trim().startsWith(%s)); if (!b) return false; b.click(); return true; })()"
PICTURES = [
    ("home", "", (1320, 640), [LOGIN, SEEN % "'Photos'"]),
    ("files", "", (1320, 560), [LOGIN, SEEN % "'Photos'", "(location.hash = 'folders/Photos/2026/Christmas', true)", SEEN % "'IMG_0905.jpg'", "PRESS IMG_0905.jpg", "!!document.querySelector('.glance.here')"]),
    ("downloads", "", (1320, 640), [LOGIN, SEEN % "'Photos'", "(location.hash = 'downloads', true)", SEEN % "'Big Buck Bunny 4K'"]),
    ("setup", "setup", (990, 640), [LOGIN, CLICK % "'Next'", SEEN % "'Network cable'", CLICK % "'Next'", SEEN % "'How should your 2 disks work?'"]),
]


def browser_of(wanted):
    for b in [wanted] if wanted else ["chromium", "chromium-browser", "google-chrome", "/opt/pw-browsers/chromium"]:
        if shutil.which(b):
            return b
    sys.exit("There is no browser. Install chromium, or name one as the last word.")


class Page:
    """Speaks the DevTools protocol over two pipes, as ui_real.py does"""

    def __init__(self, browser, home):
        read_there, self.write = os.pipe()
        self.read, write_there = os.pipe()

        def ends():
            os.dup2(read_there, 13), os.dup2(write_there, 14)
            os.dup2(13, 3), os.dup2(14, 4)
        self.p = subprocess.Popen([browser, "--headless", "--no-sandbox", "--disable-gpu", "--no-first-run", "--disable-dev-shm-usage", "--remote-debugging-pipe",
                                   "--hide-scrollbars", f"--user-data-dir={home}/profile"], preexec_fn=ends, close_fds=False,
                                  env=dict(os.environ, HOME=home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(read_there), os.close(write_there)
        self.rest, self.n, self.session = b"", 0, None
        t = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.call("Target.attachToTarget", targetId=t, flatten=True)["sessionId"]

    def call(self, method, **params):
        self.n += 1
        m = {"id": self.n, "method": method, "params": params} | ({"sessionId": self.session} if self.session else {})
        os.write(self.write, json.dumps(m).encode() + b"\0")
        while True:
            while b"\0" not in self.rest:
                b = os.read(self.read, 1 << 20)
                if not b:
                    sys.exit("The browser is gone.")
                self.rest += b
            one, self.rest = self.rest.split(b"\0", 1)
            r = json.loads(one)
            if r.get("id") == self.n:
                if "error" in r:
                    sys.exit(f"{method}: {r['error']}")
                return r["result"]

    def ask(self, js):
        return self.call("Runtime.evaluate", expression=js, returnByValue=True)["result"].get("value")

    def until(self, js, what):
        end = time.time() + 20
        while not self.ask(js):
            if time.time() > end:
                sys.exit(f"{what}: this never came: {js[:200]}\nThe page says: {self.ask('document.body.innerText')}")
            time.sleep(0.3)

    def press(self, text, what):
        """A real click, because the list listens to the mouse"""
        at = f"(() => {{ const w = document.createTreeWalker(document.querySelector('main'), 4); let n; while ((n = w.nextNode())) if (n.data.trim() === {json.dumps(text)}) {{ const r = n.parentElement.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }} }})()"
        self.until(at, what)
        x, y = self.ask(at)
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)


def main():
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    featherd, folder, browser = sys.argv[1], sys.argv[2], browser_of(sys.argv[3] if len(sys.argv) == 4 else None)
    # As root the program wants to become the user "feather", whom only the NAS has. Then it starts as nobody
    other = {"user": 65534, "group": 65534, "extra_groups": []} if os.getuid() == 0 else {}
    with tempfile.TemporaryDirectory(prefix="feather-pictures.", ignore_cleanup_errors=True) as home:
        page = Page(browser, home)
        try:
            # Most people come from Windows, and the page shows them other addresses than a Linux PC
            page.call("Emulation.setUserAgentOverride", userAgent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome", platform="Win32", acceptLanguage="en")
            for name, kind, (width, height), steps in PICTURES:
                for dark in ("light", "dark"):
                    with socket.socket() as s:
                        s.bind(("127.0.0.1", 0))
                        port = s.getsockname()[1]
                    # A new demo each time, so that no picture depends on the one before
                    nas = subprocess.Popen([featherd, "--listen", f"127.0.0.1:{port}", "--demo" + (f"={kind}" if kind else "")], stdout=subprocess.DEVNULL, **other)
                    try:
                        what = f"{name}-{dark}"
                        while socket.socket().connect_ex(("127.0.0.1", port)):
                            if nas.poll() is not None:
                                sys.exit("The demo does not start.")
                            time.sleep(0.1)
                        page.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
                        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": dark}, {"name": "prefers-reduced-motion", "value": "reduce"}])
                        page.call("Page.navigate", url=f"http://127.0.0.1:{port}/")
                        for step in steps:
                            if step.startswith("PRESS "):
                                page.press(step[6:], what)
                            else:
                                page.until(step, what)
                        page.call("Input.dispatchMouseEvent", type="mouseMoved", x=1, y=1)
                        page.ask("document.activeElement?.blur()")
                        time.sleep(3)  # for what fades in, and the numbers of the next two seconds
                        png = base64.b64decode(page.call("Page.captureScreenshot", format="png")["data"])
                        with open(os.path.join(folder, what + ".png"), "wb") as f:
                            f.write(png)
                        print(f"{what}.png, {width} x {height}, {len(png) // 1000} KB")
                    finally:
                        nas.terminate()
                        nas.wait()
        finally:
            page.p.kill()
            page.p.wait()


main()
