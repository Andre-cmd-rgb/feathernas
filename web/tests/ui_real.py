#!/usr/bin/env python3
"""The page in a real browser, against the real programs. Called by e2e.sh, needs nothing but a Chromium without a window.
ui_real.py BROWSER URL NAME PASSWORD FOLDER      FOLDER is the shared folder "Pictures" on the disk

What is tested here is that page and NAS mean the same thing. The details of each side have tests of their own."""
import io, json, os, shutil, struct, subprocess, sys, tempfile, time, zipfile

browser, url, name, password, folder = sys.argv[1:6]
bad = 0


def ok(yes, what, more=None):
    global bad
    print(f"{'ok  ' if yes else 'FAILED:'} {what}" + ("" if yes or more is None else f": {str(more)[:900]}"), flush=True)
    bad += not yes


class Page:
    """Speaks the DevTools protocol over two pipes"""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="feather-ui.")
        self.down = os.path.join(self.dir, "down")
        os.mkdir(self.down)
        read_there, self.write = os.pipe()
        self.read, write_there = os.pipe()

        def ends():
            os.dup2(read_there, 13), os.dup2(write_there, 14)
            os.dup2(13, 3), os.dup2(14, 4)
        self.p = subprocess.Popen([browser, "--headless", "--no-sandbox", "--disable-gpu", "--no-first-run", "--disable-dev-shm-usage", "--remote-debugging-pipe",
                                   f"--user-data-dir={self.dir}/profile", "--window-size=1280,800"], preexec_fn=ends, close_fds=False,
                                  # Root would leave folders in the home of whoever has called sudo, and then no browser starts there any more
                                  env=dict(os.environ, HOME=self.dir), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(read_there), os.close(write_there)
        self.rest, self.n, self.session, self.wrong = b"", 0, None, []
        t = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.call("Target.attachToTarget", targetId=t, flatten=True)["sessionId"]
        for d in ("Runtime", "Log", "Page"):
            self.call(d + ".enable")
        self.call("Page.setDownloadBehavior", behavior="allow", downloadPath=self.down)

    def call(self, method, **params):
        self.n += 1
        m = {"id": self.n, "method": method, "params": params} | ({"sessionId": self.session} if self.session else {})
        os.write(self.write, json.dumps(m).encode() + b"\0")
        while True:
            while b"\0" not in self.rest:
                b = os.read(self.read, 1 << 20)
                if not b:
                    raise SystemExit("FAILED: the browser is gone")
                self.rest += b
            one, self.rest = self.rest.split(b"\0", 1)
            r = json.loads(one)
            if r.get("method") == "Runtime.exceptionThrown":
                self.wrong.append(r["params"]["exceptionDetails"].get("exception", {}).get("description", "?"))
            if r.get("method") == "Log.entryAdded" and r["params"]["entry"]["level"] == "error":
                self.wrong.append(r["params"]["entry"]["text"] + " " + r["params"]["entry"].get("url", ""))
            if r.get("id") == self.n:
                if "error" in r:
                    raise SystemExit(f"FAILED: {method}: {r['error']}")
                return r["result"]

    def js(self, code):
        """The value of an expression, or of what a function body returns"""
        r = self.call("Runtime.evaluate", expression=f"(async () => {{ {code if 'return' in code else 'return ' + code} }})()", awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise AssertionError(f"{code[:200]}: {r['exceptionDetails'].get('exception', {}).get('description')}")
        return r["result"].get("value")

    def until(self, code, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            if self.js(code):
                return True
            time.sleep(0.1)
        return False

    def open(self, where):
        self.call("Page.navigate", url=url + where)
        self.until("document.readyState === 'complete' && !!document.querySelector('main, h1, form')")

    def end(self):
        self.p.terminate()
        self.p.wait()
        shutil.rmtree(self.dir, ignore_errors=True)


HELP = """window.T = {
  rows: () => F.rows.map(r => r[1]),
  at: n => [...document.querySelectorAll('.file[role=option]')].find(r => r.querySelector('b').textContent === safe(n)),
  by: t => [...(([...document.querySelectorAll('dialog')].pop()) || document).querySelectorAll('button')].find(b => (b.getAttribute('aria-label') || b.textContent).trim() === t),
  // The bytes of a name, as the page would send them
  hex: n => code(n).replace(/%([0-9a-f]{2})|(.)/gis, (_, h, c) => h ? h.toLowerCase() : c.charCodeAt(0).toString(16).padStart(2, '0')),
  clear: () => document.querySelectorAll("#toasts .toast").forEach(t => t.remove()),
  undo: () => { const b = T.by("Undo"); T.clear(); b.click(); },
  toast: () => document.querySelector('#toasts').innerText,
  pick: (n, more = {}) => {
    const el = T.at(n), r = el.getBoundingClientRect(), o = { clientX: r.left + 80, clientY: r.top + r.height / 2, bubbles: true, cancelable: true, detail: 1, ...more };
    el.dispatchEvent(new PointerEvent('pointerdown', { ...o, pointerType: 'mouse' })); el.dispatchEvent(new PointerEvent('pointerup', o)); el.dispatchEvent(new MouseEvent('click', o));
  },
  key: (k, more = {}) => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true, ...more })),
  type: t => { const i = [...document.querySelectorAll('dialog input')].pop(); i.focus(); i.value = t; i.dispatchEvent(new Event('input', { bubbles: true })); },
  file: (n, bytes, dir = F.path) => ({ dir, name: n, file: new File([bytes], n, { lastModified: 1700000000000 }) }),
}; return true"""


def disk(*p):
    return os.path.join(folder, *p)


def ls(*p):
    return sorted(os.listdir(disk(*p)))


def put(data, *p):
    os.makedirs(os.path.dirname(disk(*p)), exist_ok=True)
    with open(disk(*p), "wb") as f:
        f.write(data)


def ours():
    for d, _, files in os.walk(folder):
        for x in [d] + [os.path.join(d, f) for f in files]:
            os.chown(x, 1000, 1000, follow_symlinks=False)


def downloaded(want, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        done = [f for f in os.listdir(p.down) if not f.endswith(".crdownload") and not f.startswith(".")]
        if done and want(done[0]):
            with open(os.path.join(p.down, done[0]), "rb") as f:
                data = f.read()
            os.remove(os.path.join(p.down, done[0]))
            return done[0], data
        time.sleep(0.1)
    return None, os.listdir(p.down)


big = os.urandom(3_000_000)
odd = ["<b>bold<b>", "two\nlines.txt", "Größe 😀 %41&=+.txt", "x‮gpj.exe", "caf\udce9"]
os.makedirs(disk("Recycle bin"), exist_ok=True)
put(big, "2026", "film.mp4")
put(b"hello", "2026", "notes.txt")
put(b"deep", "2026", "a", "b", "c.txt")
for n in odd:
    put(os.fsencode(n), "Strange", n)
for i in range(2500):
    put(b"", "Many", f"IMG_{i:04}.jpg")
ours()

p = Page()
try:
    p.open("/")
    ok(p.until("!!document.querySelector('input[type=password]')"), "the page asks for the login", p.js("document.body.innerText"))
    p.js(f"""const r = await fetch('/api/login', {{ method: 'POST', body: new URLSearchParams({{ name: {json.dumps(name)}, password: {json.dumps(password)} }}) }}); return r.status""")
    p.open("/#folders")
    p.call("Page.reload")
    time.sleep(0.5)
    ok(p.until("typeof F === 'object' && F.rows.some(r => r[1] === 'Pictures')"), "the shared folders", p.js("document.body.innerText"))
    p.js(HELP)

    def go(where, count=None):
        p.js(f"location.hash = '#folders/' + {json.dumps(where)}.split('/').map(code).join('/')")
        time.sleep(0.1)
        return p.until(f"!F.wait && F.path.join('/') === {json.dumps(where)}" + (f" && F.rows.length === {count}" if count is not None else ""), 60)

    ok(go("Pictures", 3) and sorted(p.js("T.rows()")) == ["2026", "Many", "Strange"], "what is on the disk", p.js("[F.wrong, T.rows()]"))
    ok(go("Pictures/2026", 3) and p.js("F.head.can") == "write" and p.js("F.head.bin") is True, "a folder", p.js("[F.wrong, F.head, T.rows()]"))

    # Strange names, there and back
    ok(go("Pictures/Strange", len(odd)), "a folder with strange names", p.js("T.rows()"))
    ok(p.js("[...document.querySelectorAll('.list b b')].length") == 0, "they are only text")
    for n in odd:
        there = p.js(f"const r = F.rows.find(r => T.hex(r[1]) === '{os.fsencode(n).hex()}'); if (r) download([r]); return !!r")
        got, data = downloaded(lambda f: True) if there else (None, "not in the list")
        if data != os.fsencode(n):
            ok(False, f"download of {n!r}", (got, data))
    ok(True, "and each of them can be downloaded")

    # What the page shows itself: pictures and texts. Here the real policy of the page counts, and the real answers of the NAS
    for n, colour in (("1.bmp", b"\x30\x60\xc0"), ("2.bmp", b"\xc0\x60\x30")):
        # Eight by eight points in one colour
        put(b"BM" + struct.pack("<IHHIIiiHHIIiiII", 54 + 192, 0, 0, 54, 40, 8, 8, 1, 24, 0, 192, 2835, 2835, 0, 0) + colour * 64, "Look", n)
    put("# A title\n\nWith **bold** text, <b>no HTML</b> and ä.\n".encode(), "Look", "3.md")
    put("Größe\r\n".encode("cp1252"), "Look", "4.txt")
    put(b"no picture", "Look", "5.png")
    put(big, "Look", "6.bin")
    ours()
    go("Pictures/Look", 6)
    seen = "document.querySelector('.stage img.here')?.naturalWidth === 8 && document.querySelector('dialog.viewer h2').textContent"
    p.js("T.pick('1.bmp'); document.querySelector('#files').focus(); T.key('Enter'); return 1")
    ok(p.until(f"({seen}) === '1.bmp'"), "Enter shows a picture in the page", p.js("[T.toast(), document.querySelector('dialog')?.innerText]"))
    p.js("T.key('ArrowRight'); return 1")
    ok(p.until(f"({seen}) === '2.bmp'"), "and the next one", p.js("document.querySelector('dialog')?.innerText"))
    p.js("T.key('ArrowRight'); return 1")
    ok(p.until("document.querySelector('.read h1')?.textContent === 'A title'") and p.js("document.querySelector('.read p').textContent") == "With bold text, <b>no HTML</b> and ä.", "a Markdown file", p.js("document.querySelector('dialog')?.innerText"))
    p.js("T.key('ArrowRight'); return 1")
    ok(p.until("document.querySelector('.read > pre')?.textContent === 'Größe\\n'"), "a text from an old Windows", p.js("document.querySelector('dialog')?.innerText"))
    p.js("T.key('ArrowRight'); return 1")
    ok(p.until("/cannot show this picture/.test(document.querySelector('dialog.viewer .empty')?.innerText)"), "something that only has the name of a picture", p.js("document.querySelector('dialog')?.innerText"))
    p.js("T.key('Escape'); return 1")
    ok(p.until("!document.querySelector('dialog') && [...F.pick].join() === '5.png' && document.activeElement.id === 'files'"), "Esc goes back to the list", p.js("[[...F.pick], document.activeElement.id]"))
    p.js("T.pick('2.bmp'); return 1")
    ok(p.until("document.querySelector('.side .glance.here img')?.naturalWidth === 8"), "a small preview beside the list", p.js("document.querySelector('.side')?.innerText"))

    # A double click on anything else, and everything as a zip
    p.js("T.pick('6.bin'); T.pick('6.bin', { detail: 2 }); return 1")
    got, data = downloaded(lambda f: f == "6.bin")
    ok(got == "6.bin" and data == big, "a double click downloads a file", got)
    shutil.rmtree(disk("Look"))
    go("Pictures")
    p.js("T.pick('2026'); return 1")
    ok(p.until("/3 files/.test(document.querySelector('.side')?.innerText || '')"), "how much is in a folder", p.js("document.querySelector('.side')?.innerText"))
    p.js("download(F.rows.filter(r => r[1] === '2026')); return 1")
    got, data = downloaded(lambda f: f.endswith(".zip"))
    ok(got == "2026.zip" and zipfile.ZipFile(io.BytesIO(data)).read("2026/a/b/c.txt") == b"deep", "a folder as a zip", got)

    # New folder, another name
    go("Pictures/2026")
    p.js("newFolder(); return 1")
    p.js("T.type('Größe & <b>'.replace(/[<>]/g, '')); T.by('Make it').click(); return 1")
    ok(p.until("!document.querySelector('dialog') && T.rows().includes('Größe & b')") and "Größe & b" in ls("2026"), "a new folder", (p.js("document.querySelector('dialog')?.innerText"), ls("2026")))
    p.js("T.pick('notes.txt'); document.querySelector('#files').focus(); T.key('F2'); return 1")
    p.js("T.type('NOTES.txt'); T.by('Rename').click(); return 1")
    ok(p.until("!document.querySelector('dialog') && T.rows().includes('NOTES.txt')") and "NOTES.txt" in ls("2026") and "notes.txt" not in ls("2026"), "another name, only in large letters", ls("2026"))

    # Uploads through the real request of the browser
    p.js("window.U = new Uint8Array(5_000_000).map((_, i) => i * 7 + (i >> 9)); upload([T.file('new & é.bin', U), T.file('empty', new Uint8Array())]); return 1")
    ok(p.until("/2 files are on the NAS/.test(T.toast())"), "two files are uploaded", p.js("T.toast()"))
    want = bytes((i * 7 + (i >> 9)) & 255 for i in range(5_000_000))
    ok(open(disk("2026", "new & é.bin"), "rb").read() == want and os.path.getsize(disk("2026", "empty")) == 0, "and are the same on the disk")
    ok(int(os.stat(disk("2026", "empty")).st_mtime) == 1700000000, "with their own time")
    for answer, there in (("Keep both", ["NOTES (2).txt", "NOTES.txt"]), ("Replace", ["NOTES (2).txt", "NOTES.txt"])):
        p.js("upload([T.file('NOTES.txt', new Uint8Array(77))]); return 1")
        ok(p.until("!!T.by('Replace')"), "a name that is taken is asked about")
        p.js(f"T.by({json.dumps(answer)}).click(); return 1")
        p.until("/is on the NAS/.test(T.toast()) && !up.xhr")
        ok([f for f in ls("2026") if f.startswith("NOTES")] == there, answer, ls("2026"))
        p.js("[...document.querySelectorAll('#toasts button')].forEach(b => b.click()); return 1")
    ok(os.path.getsize(disk("2026", "NOTES.txt")) == 77 and open(disk("Recycle bin", "2026", "NOTES.txt"), "rb").read() == b"hello", "the old one is in the recycle bin")
    p.js("upload([T.file('a', new Uint8Array(5))]); return 1")
    ok(p.until("!!T.by('Keep both')") and p.js("!T.by('Replace')"), "a file does not replace a folder")
    p.js("T.key('Escape'); document.querySelector('dialog')?.dispatchEvent(new Event('cancel', { cancelable: true })); return 1")
    p.until("!document.querySelector('dialog')")

    # Deleting and Undo
    go("Pictures/2026")
    before = ls("2026")
    p.js("T.pick('film.mp4'); T.pick('a', { ctrlKey: true }); document.querySelector('#files').focus(); T.clear(); T.key('Delete'); return 1")
    ok(p.until("/moved to the recycle bin/.test(T.toast())") and not os.path.exists(disk("2026", "a")) and open(disk("Recycle bin", "2026", "a", "b", "c.txt"), "rb").read() == b"deep", "Del moves to the recycle bin", (p.js("T.toast()"), ls("2026")))
    p.js("T.undo(); return 1")
    ok(p.until("/Everything is back/.test(T.toast())") and ls("2026") == before, "and Undo", (p.js("T.toast()"), ls("2026")))

    # More files than fit into one request, and one Undo for all of them
    ok(go("Pictures/Many", 2500), "2500 files", p.js("F.rows.length"))
    p.js("document.querySelector('#files').focus(); T.key('a', { ctrlKey: true }); T.clear(); T.key('Delete'); return 1")
    ok(p.until("/2,?500 things moved/.test(T.toast())", 60) and ls("Many") == [], "2500 selected files deleted", (p.js("T.toast()"), len(ls("Many"))))
    p.js("T.undo(); return 1")
    ok(p.until("/Everything is back/.test(T.toast())", 60) and len(ls("Many")) == 2500, "and all of them back", (p.js("T.toast()"), len(ls("Many"))))

    # Cancel in the middle of a long one
    os.makedirs(disk("Recycle bin", "Long"), exist_ok=True)
    for i in range(40000):
        if i == 0:
            os.makedirs(disk("Long"))
        open(disk("Long", str(i)), "w").close()
    ours()
    go("Pictures"), p.js("loadFiles()"), p.until("T.rows().includes('Long')")
    p.js("T.pick('Long'); document.querySelector('#files').focus(); T.clear(); T.key('Delete'); return 1")
    stopped = p.until("!!T.by('Cancel')", 5)
    p.js("T.by('Cancel')?.click(); return 1")
    p.until("!!T.by('Undo')", 20)
    here = len(ls("Long")) if os.path.exists(disk("Long")) else 0
    # A quick computer may be done before anybody can press Cancel. Undo has to bring everything back all the same
    print(f"     Cancel left {here} of 40,000 where they were" if stopped else "     all were moved before Cancel could be pressed")
    p.js("T.undo(); return 1")
    ok(p.until("/Everything is back/.test(T.toast())", 60) and len(ls("Long")) == 40000, "Cancel, and Undo for what was moved until then", (stopped, p.js("T.toast()"), len(ls("Long"))))

    # Back from the bin, and gone for good
    go("Pictures/2026")
    p.js("T.pick('film.mp4'); document.querySelector('#files').focus(); T.clear(); T.key('Delete'); return 1")
    p.until("/moved to the recycle bin/.test(T.toast())")
    ok(go(":bin") and p.js("T.rows()")[0] == "Pictures/2026/film.mp4" and "film.mp4" in p.js("document.querySelector('#files').innerText"), "the recycle bin, what was deleted last comes first", p.js("[F.wrong, T.rows().slice(0, 5)]"))
    p.js("T.clear(); T.pick('film.mp4'); T.by('Put back').click(); return 1")
    ok(p.until("/is back in /.test(T.toast())") and open(disk("2026", "film.mp4"), "rb").read() == big, "Put back", p.js("T.toast()"))
    p.until("!F.wait && !T.rows().includes('Pictures/2026/film.mp4')")
    p.js("F.pick = new Set(T.rows().filter(n => n.startsWith('Pictures/2026/'))); document.querySelector('#files').focus(); T.clear(); T.key('Delete'); return 1")
    ok(p.until("!!T.by('Delete')") and os.path.exists(disk("Recycle bin", "2026")), "for good only after a question")
    p.js("T.clear(); T.by('Delete').click(); return 1")
    ok(p.until("/Deleted/.test(T.toast())") and not os.path.exists(disk("Recycle bin", "2026")), "gone for good", (p.js("T.toast()"), ls("Recycle bin")))
    ok(go("Pictures/Nothing") and p.js("/not there any more/.test(document.querySelector('main').innerText)"), "a folder that is gone says so")

    # Without a recycle bin, only the version goes for good that the question was about. Here somebody saves another one while the first of
    # two files is still on its way
    os.rename(disk("Recycle bin"), folder + ".bin")
    put(b"old", "2026", "later.txt")
    ours()
    go("Pictures/2026"), p.js("loadFiles()")
    ok(p.until("F.head.bin === false && T.rows().includes('later.txt')"), "a folder without a recycle bin", p.js("[F.head, T.rows()]"))
    p.js("T.clear(); upload([T.file('first.bin', new Uint8Array(80_000_000)), T.file('later.txt', new Uint8Array(77))]); return 1")
    ok(p.until("!!T.by('Replace')") and p.js("/gone for good/.test(document.querySelector('dialog').innerText)"), "the question says that the old one will be gone", p.js("T.toast()"))
    p.js("T.by('Replace').click(); return 1")
    p.until("!!up.xhr")
    put(b"newer", "2026", "later.txt")
    waits = p.js("up.list.length")
    # First the page says that first.bin is there, and only then it asks. Without a question, its words are also about the other file
    p.until("!!T.by('Replace') || !up.xhr && /later\\.txt|2 files are/.test(T.toast())", 60)
    with open(disk("2026", "later.txt"), "rb") as f:
        there = f.read(9)
    ok(waits == 1 and there == b"newer" and p.js("!!T.by('Replace')"), "a version that came after the question stays, and there is another question", (waits, there, p.js("T.toast()")))
    p.js("T.clear(); T.by('Replace')?.click(); return 1")
    ok(p.until("!up.xhr && /later.txt is on the NAS/.test(T.toast())") and os.path.getsize(disk("2026", "later.txt")) == 77, "after a second yes it is replaced", p.js("T.toast()"))
    ok(os.path.getsize(disk("2026", "first.bin")) == 80_000_000, "and the other file has arrived")
    os.remove(disk("2026", "first.bin")), os.remove(disk("2026", "later.txt"))

    def another_way(*names):
        """The folder gets another name, and there is a new one with the old name"""
        os.rename(disk("Way"), disk("Away"))
        for n in names:
            put(b"other", "Way", n)
        os.makedirs(disk("Way"), exist_ok=True)
        for x in [disk("Way")] + [disk("Way", n) for n in names]:
            os.chown(x, 1000, 1000)

    # Two files for two folders. The second one still waits when that happens to its folder
    os.mkdir(disk("Way")), os.chown(disk("Way"), 1000, 1000)
    p.js("T.clear(); upload([T.file('first.bin', new Uint8Array(80_000_000)), T.file('late.txt', new Uint8Array(77), ['Pictures', 'Way'])]); return 1")
    p.until("!!up.xhr")
    another_way()
    waits = p.js("up.list.length")
    p.until("!up.xhr && !!T.toast()", 60)
    ok(waits == 1 and not ls("Way") and not ls("Away") and "late.txt was not uploaded" in p.js("T.toast()"), "a file that waits only goes into the folder that it was meant for", (waits, ls("Way"), ls("Away"), p.js("T.toast()")))
    os.remove(disk("2026", "first.bin")), shutil.rmtree(disk("Way")), shutil.rmtree(disk("Away"))

    # The same between the two questions: the second one is about the file in the other folder. The page looks again when the test lets it
    put(b"old", "Way", "late.txt")
    ours()
    p.js("""T.clear(); window.realTalk = talk; window.seenChecks = 0; window.letGo = false;
        talk = async (...a) => { if (a[0] === 'check' && ++seenChecks === 2) while (!letGo) await new Promise(r => setTimeout(r, 50)); return realTalk(...a); };
        upload([T.file('late.txt', new Uint8Array(77), ['Pictures', 'Way'])]); return 1""")
    p.until("!!T.by('Replace')")
    put(b"newer", "Way", "late.txt")
    p.js("T.by('Replace').click(); return 1")
    looks = p.until("seenChecks === 2")
    another_way("late.txt")
    p.js("letGo = true; return 1")
    asked = p.until("!!T.by('Replace')")
    p.js("T.clear(); T.by('Replace')?.click(); return 1")
    p.until("!up.xhr && !!T.toast()")
    with open(disk("Way", "late.txt"), "rb") as f:
        there = f.read(9)
    ok(looks and asked and there == b"other" and "late.txt was not uploaded" in p.js("T.toast()"), "also after a second question", (looks, asked, there, p.js("T.toast()")))
    p.js("talk = realTalk; return 1")
    shutil.rmtree(disk("Way")), shutil.rmtree(disk("Away"))

    # A second yes means the same as the first one, also if this was the only file
    put(b"old", "Way", "late.txt")
    ours()
    p.js("T.clear(); upload([T.file('late.txt', new Uint8Array(77), ['Pictures', 'Way'])]); return 1")
    p.until("!!T.by('Replace')")
    put(b"newer", "Way", "late.txt")
    p.js("T.by('Replace').click(); return 1")
    asked = p.until("/Somebody has just changed/.test(document.querySelector('dialog')?.innerText)")
    p.js("T.clear(); T.by('Replace')?.click(); return 1")
    p.until("!up.xhr && !!T.toast()")
    ok(asked and ls("Way") == ["late.txt"] and os.path.getsize(disk("Way", "late.txt")) == 77, "a second yes replaces the file and stores no other one beside it", (asked, ls("Way"), p.js("T.toast()")))
    shutil.rmtree(disk("Way")), os.rename(folder + ".bin", disk("Recycle bin"))

    # Signed out and in again in another tab: the cookie is a new one, the token of this page is old
    p.js("quiet = true; await fetch('/api/logout', { method: 'POST', headers: { 'X-Feather-Token': me.token } }); return 1")
    p.js(f"""const r = await fetch('/api/login', {{ method: 'POST', body: new URLSearchParams({{ name: {json.dumps(name)}, password: {json.dumps(password)} }}) }}); return r.status""")
    p.js("window.old = me.token; quiet = false; T.clear(); return 1")
    p.js("await upload([T.file('tab.bin', new Uint8Array(300000), ['Pictures', '2026'])]); return 1")
    ok(p.js("me.token !== old && /is on the NAS/.test(T.toast())") and os.path.getsize(disk("2026", "tab.bin")) == 300000, "another tab has signed in again: this one goes on", p.js("[me.token === old, T.toast()]"))
    wrong = [w for w in p.wrong if "favicon" not in w and "status of 400" not in w and "status of 401" not in w and "status of 403" not in w]
    ok(not wrong, "no error in the browser", wrong)
finally:
    p.end()
sys.exit(bad > 0)
