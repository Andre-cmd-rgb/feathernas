#!/usr/bin/env python3
"""Files on the page, end to end: raw HTTP to the real featherd, which asks the real file helper. Called by e2e.sh.
e2e_files.py PORT COOKIE TOKEN FOLDER PID_OF_THE_HELPER PID_OF_FEATHERD      FOLDER is the shared folder "Our photos" on the disk"""
import contextlib, hashlib, io, json, os, re, shutil, socket, struct, sys, time, zipfile

port, (cookie, token, folder, helper, web) = int(sys.argv[1]), sys.argv[2:7]
SHARE = "Our photos"
HOST = f"127.0.0.1:{port}"
bad = 0


def ok(yes, what, more=None):
    global bad
    print(f"{'ok  ' if yes else 'FAILED:'} {what}" + ("" if yes or more is None else f": {str(more)[:600]}"), flush=True)
    bad += not yes


def code(b):
    return "".join(chr(c) if chr(c).isalnum() and c < 128 or c in b"-._" else f"%{c:02x}" for c in (b if isinstance(b, bytes) else b.encode()))


def path(*names):
    return "/".join(code(n) for n in (SHARE, *names))


class Answer:
    def __init__(self, s, head=False):
        self.s, self.whole = s, False
        b = b""
        while b"\r\n\r\n" not in b:
            x = s.recv(65536)
            if not x:
                self.status, self.headers, self.body = 0, {}, b
                return
            b += x
        top, b = b.split(b"\r\n\r\n", 1)
        lines = top.decode("latin-1").split("\r\n")
        self.status = int(lines[0].split()[1])
        self.headers = {k.lower(): v.strip() for k, v in (l.split(":", 1) for l in lines[1:])}
        self.rest, self.body = bytearray(b), b""
        if head:
            self.whole = True
        elif self.headers.get("transfer-encoding") == "chunked":
            parts = []
            self.whole = self.chunks(parts)
            self.body = b"".join(parts)
        else:
            n = int(self.headers.get("content-length", 0))
            while len(self.rest) < n and self.more():
                pass
            self.body = bytes(self.rest[:n])
            self.whole = len(self.body) == n

    def chunks(self, parts):
        while True:
            while b"\r\n" not in self.rest and self.more():
                pass
            if b"\r\n" not in self.rest:
                return False
            end = self.rest.index(b"\r\n")
            n = int(self.rest[:end], 16)
            del self.rest[:end + 2]
            while len(self.rest) < n + 2 and self.more():
                pass
            if len(self.rest) < n + 2:
                return False
            parts.append(bytes(self.rest[:n]))
            del self.rest[:n + 2]
            if n == 0:
                return True

    def more(self):
        x = self.s.recv(1 << 18)
        self.rest += x
        return bool(x)

    def lines(self):
        return [json.loads(l) for l in self.body.decode("utf-8", "surrogatepass").split("\n") if l]


def connect(small=False, source=None):
    s = socket.socket()
    if source:
        s.bind((source, 0))
    if small:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.settimeout(60)
    s.connect(("127.0.0.1", port))
    return s


def head(method, target, length=None, who=cookie, **more):
    h = {"Host": HOST, "Cookie": who}
    if method == "POST":
        h |= {"Origin": f"http://{HOST}", "X-Feather-Token": token, "Content-Length": None if length is None else str(length)}
    h |= {k.replace("_", "-"): v for k, v in more.items()}
    return (f"{method} {target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items() if v is not None) + "\r\n").encode()


def send(method, target, body=b"", **more):
    s = connect()
    s.sendall(head(method, target, len(body), **more) + body)
    return Answer(s, method == "HEAD")


def ask(word, *where, names=(), **more):
    body = f"do={word}" + (f"&path={path(*where)}" if word != "undo" else "") + "".join(f"&name={code(n)}" for n in names)
    return send("POST", "/api/files", (body + "".join(f"&{k}={code(v)}" for k, v in more.items())).encode())


def binned(word, *things, **more):
    """`back` and `gone`: things in the recycle bin, by the place where they were"""
    if word == "gone" and things and "seen" not in more:
        more["seen"] = list_time()
    body = f"do={word}" + "".join(f"&thing={path(*t)}" for t in things) + "".join(f"&{k}={code(v)}" for k, v in more.items())
    return send("POST", "/api/files", body.encode())


def last(a):
    return a.lines()[-1]


def list_time():
    """Of a list of the recycle bin that is read now. What came 20 ms before it may as well have come after it, and stays"""
    time.sleep(0.05)
    return send("POST", "/api/files", b"do=bin").lines()[-2]["now"]


def ls(*where):
    a = ask("list", *where)
    return {l[1]: l for l in a.lines() if isinstance(l, list)}


def ticket(*where, names=()):
    return "/get/" + last(ask("get", *where, names=names))["id"]


def upload(data, *where, how="new", when=1700000000, length=None):
    return send("POST", "/api/put", data, X_Feather_File=f"path={path(*where)}&how={how}&time={when}")


def midway(between, *where, how="new"):
    """An upload of 2 MB, and something that happens in the middle of it"""
    s = connect()
    s.sendall(head("POST", "/api/put", 2_000_000, X_Feather_File=f"path={path(*where)}&how={how}&time=1700000000") + big[:1_000_000])
    time.sleep(0.5)
    between()
    s.sendall(big[1_000_000:2_000_000])
    return Answer(s)


def on_disk(*p):
    return os.path.join(os.fsencode(folder), *(x if isinstance(x, bytes) else x.encode() for x in p))


def put(data, *p):
    os.makedirs(os.path.dirname(on_disk(*p)), exist_ok=True)
    with open(on_disk(*p), "wb") as f:
        f.write(data)


def ours():
    for d, _, files in os.walk(os.fsencode(folder)):
        for x in [d] + [os.path.join(d, f) for f in files]:
            os.chown(x, 1000, 1000, follow_symlinks=False)


def tree():
    return sorted(os.path.relpath(os.path.join(d, x), os.fsencode(folder)) for d, a, b in os.walk(os.fsencode(folder)) for x in a + b)


def priorities():
    """Of the threads of the web server. 0 is normal, 19 lets everybody else go first"""
    all_ = []
    for t in os.listdir(f"/proc/{web}/task"):
        try:
            all_.append(int(open(f"/proc/{web}/task/{t}/stat").read().rsplit(")", 1)[1].split()[16]))
        except OSError:
            pass  # has just ended
    return sorted(all_)


def files_open():
    return [l for l in (os.readlink(f"/proc/{helper}/fd/{f}") for f in os.listdir(f"/proc/{helper}/fd")) if folder in l]


big = b"".join(struct.pack("<I", i) for i in range(1_500_000))
odd = [b"Content-Length: 5", b"caf\xe9", b"two\nlines", b"<b>bold<b>", "x‮gpj.exe".encode(), b"..\\up", b'a"; b=c', "ä \U0001f600 %41&=+".encode()]
os.makedirs(on_disk("Recycle bin"), exist_ok=True)
put(big, "big.bin")
put(b"one", "2026", "a.txt")
put(b"two", "2026", "deep", "b.txt")
for n in odd:
    put(n, "odd", n)
os.symlink("/etc/passwd", on_disk("2026", "link"))
ours()

# --- Who the helper is ---
st = dict(l.split(":\t", 1) for l in open(f"/proc/{helper}/status").read().splitlines() if ":\t" in l)
ok(st["Uid"].split() == ["1000"] * 4 and st["Gid"].split() == ["1000"] * 4, "the helper runs as feather-files", st["Uid"])
ok(int(st["CapEff"], 16) == int(st["CapPrm"], 16) == 0 and st["NoNewPrivs"].strip() == "1", "without any rights, and cannot get them again", st)
ok(set(st["Groups"].split()) == {"1000", "1001"}, "in no other group than the one for private folders", st["Groups"])

# --- Lists ---
a = ask("list")
first, *rows, end = a.lines()
ok(a.whole and a.headers["content-type"] == "application/json" and end == {"ok": True}, "a list ends with ok", a.body)
ok(first["can"] == "write" and first["bin"] is True and first["free"] > 0 and first["rights"]["access"]["robin"] == "write", "the first line says what one can do", first)
ok({r[1]: r[0] for r in rows} == {"2026": "d", "odd": "d", "big.bin": "f"} and [r for r in rows if r[1] == "big.bin"][0][3] == 6_000_000, "folders and files", rows)
got = {n.encode("utf-8", "surrogateescape") for n in ls("odd")}
ok(got == set(odd), "strange names come back byte by byte", got ^ set(odd))
for n in odd:
    r = send("GET", ticket("odd", names=[n]))
    if r.body != n or r.headers["content-disposition"].count("filename") != 2:
        ok(False, f"download of {n!r}", (r.status, r.headers, r.body))
ok(True, "each of them can be downloaded")
ok(list(ls("2026")) and "link" not in ls("2026"), "links are not there")
for p in (["2026", "link"], ["2026", ".."], ["nothing"], ["lost+found"]):
    r = ask("list", *p)
    ok(last(r)["ok"] is False, f"no list of {p}", r.body)

# --- Other pages, and nobody ---
t = ticket(names=["big.bin"])
ok(send("GET", t, who=None).status == 404 and send("GET", t, who="feather=" + "0" * 32).status == 404, "no download without a login")
ok(send("GET", t, Sec_Fetch_Site="cross-site").status == 403, "no download for another page")
ok(send("GET", "/get/" + "0" * 32).status == 404, "no download with a made-up number")
for what, more in {"token": {"X_Feather_Token": "0" * 32}, "origin": {"Origin": "http://evil.example"}, "cookie": {"who": None}}.items():
    r = send("POST", "/api/files", b"do=list&path=" + path().encode(), **more), send("POST", "/api/put", b"x", X_Feather_File=f"path={path('evil')}", **more)
    ok(r[0].status in (401, 403) and r[1].status in (401, 403), f"nothing without the right {what}", [x.status for x in r])
ok("evil" not in ls(), "and nothing was stored")

# --- Downloads ---
r = send("GET", t)
ok(r.status == 200 and r.whole and hashlib.sha256(r.body).digest() == hashlib.sha256(big).digest(), "a file arrives as it is", (r.status, len(r.body)))
h = r.headers
ok(h["content-disposition"].startswith("attachment") and h["x-content-type-options"] == "nosniff" and h["content-type"] == "application/octet-stream"
   and "sandbox" in h["content-security-policy"] and h["cache-control"] == "no-store", "never shown, only stored", h)
r = send("HEAD", t)
ok(r.status == 200 and r.headers["content-length"] == "6000000" and r.headers["etag"] == h["etag"], "HEAD", r.headers)
for want, a_, b_ in (("0-", 0, 6000000), ("100-199", 100, 200), ("-7", 5999993, 6000000), ("5999999-", 5999999, 6000000), ("5000000-99999999", 5000000, 6000000)):
    r = send("GET", t, Range="bytes=" + want)
    ok(r.status == 206 and r.body == big[a_:b_] and r.headers["content-range"] == f"bytes {a_}-{b_ - 1}/6000000", f"Range {want}", (r.status, r.headers))
for want in ("6000000-", "-0"):
    r = send("GET", t, Range="bytes=" + want)
    ok(r.status == 416 and r.headers["content-range"] == "bytes */6000000", f"Range {want} is refused", r.headers)
for want in ("1-2,5-6", "9" * 30 + "-", "5-4", "x", "0-" + "1" * 5000, ",".join("0-1" for _ in range(1500))):
    r = send("GET", t, Range="bytes=" + want)
    ok(r.status in (200, 431) and (r.status == 431 or len(r.body) == 6000000), f"odd Range {want[:12]}", r.status)
ok(send("GET", t, Range="bytes=5-", If_Range=h["etag"]).status == 206, "goes on if the file is the same")
put(big[::-1], "big.bin")
r = send("GET", t, Range="bytes=5-", If_Range=h["etag"])
ok(r.status == 200 and r.body == big[::-1], "and starts again if it has changed", r.status)
with open(on_disk("huge"), "wb") as f:
    f.truncate(5_000_000_000)
    f.seek(4_999_999_990)
    f.write(b"0123456789")
ours()
r = send("GET", ticket(names=["huge"]), Range="bytes=4999999990-")
ok(r.status == 206 and r.body == b"0123456789" and ls()["huge"][3] == 5_000_000_000, "the end of a file with 5 GB", (r.status, r.body[:50]))
s = connect(small=True)
s.sendall(head("GET", ticket(names=["huge"])))
time.sleep(0.3)
os.truncate(on_disk("huge"), 10_000_000)
r = Answer(s)
ok(not r.whole and len(r.body) < 5_000_000_000, "a file that gets shorter is not a complete download", len(r.body))
os.remove(on_disk("huge"))

# --- Looking at files: pictures, videos and texts that the page shows itself ---
shown = {"Garden.JPG": "image/jpeg", "clip.mp4": "video/mp4", "read me.md": "text/plain; charset=utf-8"}
for n in [*shown, "x.svg", "x.html", "plain"]:
    put(b"<script>1</script>" + big[:50_000], "look", n)
os.makedirs(on_disk("look", "folder.png"))
with open(on_disk("look", "film.mkv"), "wb") as f:
    f.truncate(300_000_000)
ours()


def see(name):
    return "/get/" + last(ask("see", "look", names=[name]))["id"]


for n, kind in shown.items():
    t = see(n)
    r = send("GET", t)
    h = r.headers
    ok(r.status == 200 and r.whole and r.body == open(on_disk("look", n), "rb").read() and h["content-type"] == kind and h["content-disposition"].startswith("inline;"), f"{n} is shown", (r.status, h))
    ok(h["content-security-policy"] == "sandbox; default-src 'none'" and h["x-content-type-options"] == "nosniff" and h["cache-control"] == "no-store", "and can run nothing, also alone in a tab", h)
r = send("HEAD", t)
ok(r.status == 200 and r.headers["content-length"] == "50018" and r.headers["content-type"] == kind and r.headers["etag"] == h["etag"], "HEAD for it", r.headers)
r = send("GET", t, Range="bytes=18-27", If_Range=h["etag"])
ok(r.status == 206 and r.body == big[:10] and r.headers["content-range"] == "bytes 18-27/50018" and r.headers["content-type"] == kind, "a part of it", (r.status, r.headers))
ok(send("GET", t, Range="bytes=50018-").status == 416, "nothing behind its end")
put(b"another text", "look", "read me.md")
r = send("GET", t, Range="bytes=5-", If_Range=h["etag"])
ok(r.status == 200 and r.body == b"another text", "the whole file if it has changed", (r.status, r.body[:50]))
ok(send("GET", t, who=None).status == 404 and send("GET", t, Sec_Fetch_Site="cross-site").status == 403, "nothing without a login, and nothing for another page")
for names in (["x.svg"], ["x.html"], ["plain"], ["folder.png"], ["not there.png"], ["clip.mp4", "Garden.JPG"], []):
    r = ask("see", "look", names=names)
    ok(r.status == 400 and last(r)["ok"] is False and "id" not in last(r), f"{names} is not shown", r.body)
r = send("GET", ticket("look", names=["x.html"]))
ok(r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"].startswith("attachment;"), "but can be downloaded", r.headers)
film, load = see("film.mkv"), ticket("look", names=["clip.mp4"])
for _ in range(40):
    see("Garden.JPG")
ok([send("HEAD", x).status for x in (film, load)] == [200, 200], "forty pictures later the film and the download go on")
# A player that jumps through a film hangs up in the middle each time
got = []
for i in range(30):
    s = connect(small=True)
    s.sendall(head("GET", film, Range=f"bytes={i * 5_000_000}-"))
    got.append(s.recv(12))
    s.close()
ok(got == [b"HTTP/1.1 206"] * 30, "jumping through a film never ends in busy", got)
# One device takes all its places. The next one waits a moment and is told, others and downloads do not notice
crowd = [connect(small=True) for _ in range(4)]
for s in crowd:
    s.sendall(head("GET", film, Range="bytes=0-"))
got = [s.recv(12) for s in crowd]
ok(got == [b"HTTP/1.1 206"] * 4, "four at once", got)
s, start = connect(source="127.0.0.9"), time.time()
s.sendall(head("GET", film, Range="bytes=0-9"))
other = Answer(s)
r = send("GET", load)
ok(other.status == 206 and r.status == 200 and r.whole and time.time() - start < 2, "another device and a download do not wait", (other.status, r.status, time.time() - start))
r = send("GET", film, Range="bytes=0-9")
ok(r.status == 503 and "retry-after" in r.headers, "a fifth is told to come later", (r.status, r.headers))
for s in crowd:
    s.close()
ok(send("GET", film, Range="bytes=0-9").status == 206, "and there is room again")
shutil.rmtree(on_disk("look"))
ok(send("GET", film).status == 404, "a file that is gone")

# --- Zip ---
r = send("GET", ticket())
z = zipfile.ZipFile(io.BytesIO(r.body))
ok(r.whole and z.testzip() is None and 'filename="Our photos.zip"' in r.headers["content-disposition"], "a whole folder as a zip", r.headers)
n = {i.filename: i for i in z.infolist()}
ok({"Our photos/", "Our photos/2026/deep/b.txt", "Our photos/big.bin"} <= set(n) and z.read("Our photos/2026/deep/b.txt") == b"two" and z.read("Our photos/big.bin") == big[::-1], "everything is in it", list(n))
ok(not any("Recycle bin" in x or "link" in x or ".." in x.split("/") or "\\" in x for x in n), "without deleted files, links and names that lead elsewhere", list(n))
z = zipfile.ZipFile(io.BytesIO(send("GET", ticket(names=["2026", "big.bin"])).body))
ok(sorted(i.filename for i in z.infolist()) == ["2026/", "2026/a.txt", "2026/deep/", "2026/deep/b.txt", "big.bin"] and z.testzip() is None, "only what was selected", z.namelist())
r = send("GET", ticket("2026", names=["a.txt", "gone"]))
ok(not r.whole, "something that is missing breaks the zip", r.status)
os.makedirs(on_disk("Content-Length: 5"))
put(b"x" * 100, "Content-Length: 5", "x")
ours()
r = send("GET", ticket(names=["Content-Length: 5"]))
ok(r.whole and r.headers.get("transfer-encoding") == "chunked" and "content-length" not in r.headers and zipfile.ZipFile(io.BytesIO(r.body)).testzip() is None,
   "a folder whose name looks like a header", r.headers)
r = send("GET", ticket(names=["Content-Length: 5", "gone"]))
ok(r.status == 200 and not r.whole, "and one that was cut off does not look complete", (r.whole, len(r.body)))
ask("del", names=["Content-Length: 5"], how="gone")

# --- Uploads ---
r = upload(big, "2026", "new.bin")
ok(r.status == 200 and json.loads(r.body) == {"ok": True, "name": "new.bin"} and open(on_disk("2026", "new.bin"), "rb").read() == big, "a file arrives on the disk", r.body)
s = os.stat(on_disk("2026", "new.bin"))
ok((s.st_uid, s.st_gid, s.st_mode & 0o7777, int(s.st_mtime)) == (1000, 1000, 0o664, 1700000000), "with owner, mode and time as from Windows", s)
r = upload(b"other", "2026", "new.bin")
ok(r.status == 409 and os.path.getsize(on_disk("2026", "new.bin")) == len(big), "never over another one without a question", (r.status, r.body))
ok(json.loads(upload(b"other", "2026", "NEW.bin", how="both").body)["name"] == "NEW (2).bin", "keep both")
ok(upload(b"other", "2026", "new.bin", how="replace").status == 200 and open(on_disk("2026", "new.bin"), "rb").read() == b"other"
   and open(on_disk("Recycle bin", "2026", "new.bin"), "rb").read() == big, "replace, the old one is in the recycle bin", tree())
os.rename(on_disk("Recycle bin"), on_disk("..", "bin of a moment ago"))
r = upload(b"third", "2026", "new.bin", how="replace")
ok(r.status == 400 and "no recycle bin any more" in r.body.decode() and open(on_disk("2026", "new.bin"), "rb").read() == b"other", "replace keeps its promise when the bin was switched off meanwhile", r.body)


def only_this():
    """What the page sends after its question: the version of now may go"""
    mark = last(ask("check", "2026", names=["new.bin"])).get("marks", [""])[0]
    return "gone" + (f"&mark={mark}" if mark else "")


def is_there():
    with open(on_disk("2026", "new.bin"), "rb") as f:
        return f.read()


before = only_this()
put(b"newer", "2026", "new.bin")
r = upload(b"third", "2026", "new.bin", how=before)
ok(r.status == 400 and "Somebody has changed this file" in r.body.decode() and is_there() == b"newer", "without a bin, a version that came after the question stays", (r.status, r.body, is_there()[:9]))
before, old_time = only_this(), os.stat(on_disk("2026", "new.bin")).st_mtime_ns
time.sleep(0.05)
put(b"NEWER", "2026", "new.bin"), os.utime(on_disk("2026", "new.bin"), ns=(old_time, old_time))
r = upload(b"third", "2026", "new.bin", how=before)
ok(r.status == 400 and "Somebody has changed this file" in r.body.decode() and is_there() == b"NEWER", "also one that is as long and as old as the one before", (r.status, r.body, is_there()[:9]))
r = midway(lambda: put(b"newest", "2026", "new.bin"), "2026", "new.bin", how=only_this())
ok(r.status == 400 and "Somebody has changed this file" in r.body.decode() and is_there() == b"newest", "also one that comes while the other one is on its way", (r.status, r.body, is_there()[:9]))
r = upload(b"third", "2026", "new.bin", how="gone")
ok(r.status == 400 and "Load the page again" in r.body.decode() and is_there() == b"newest", "a page from before an update cannot say which one it has asked about, so nothing is replaced", (r.status, r.body, is_there()[:9]))
ok(upload(b"third", "2026", "new.bin", how=only_this()).status == 200 and is_there() == b"third", "gone does it without a bin")
os.rename(on_disk("..", "bin of a moment ago"), on_disk("Recycle bin"))
ok(upload(b"x", "2026", "new.bin", how="somehow").status == 400, "nothing without a clear word")
ok(upload(b"", "2026", "empty").status == 200 and os.path.getsize(on_disk("2026", "empty")) == 0, "an empty file")
for n in odd:
    r = upload(n, "2026", n)
    if not (r.status == 200 and open(on_disk("2026", n), "rb").read() == n):
        ok(False, f"upload of {n!r}", r.body)
before = tree()
s = connect()
s.sendall(head("POST", "/api/put", 6_000_000, X_Feather_File=f"path={path('2026', 'half')}&how=new") + big[:3_000_000])
time.sleep(0.5)
ok(tree() == before, "a file that is on its way cannot be seen")
s.close()
time.sleep(0.5)
ok(tree() == before and not files_open(), "a connection that is cut leaves nothing behind", files_open())
# Strangers open one connection after the other, from three devices
s, crowd = connect(), []
s.sendall(head("POST", "/api/put", 6_000_000, X_Feather_File=f"path={path('2026', 'steady')}&how=new") + big[:3_000_000])
time.sleep(0.3)
for i in range(36):
    crowd.append(connect(source=f"127.0.0.{2 + i % 3}"))
time.sleep(0.3)
try:
    s.sendall(big[3_000_000:])
    r = Answer(s)
except OSError as e:
    r = Answer.__new__(Answer)
    r.status, r.body = 0, str(e)
ok(r.status == 200 and os.path.getsize(on_disk("2026", "steady")) == 6_000_000, "a crowd without a login does not push out an upload", (r.status, r.body))
for c in crowd:
    c.close()
s = connect()
s.sendall(head("POST", "/api/files", 100_000, who=None) + b"x" * 1000)
start, r = time.time(), Answer(s)
ok(r.status == 401 and time.time() - start < 3, "a stranger cannot send long lists", (r.status, time.time() - start))
s = connect()
s.sendall(head("POST", "/api/put", 6_000_000, X_Feather_File=f"path={path('2026', 'steady')}&how=new") + big[:1_000_000])
time.sleep(0.5)
s.sendall(big[1_000_000:])
r = Answer(s)
ok(r.status == 409 and json.loads(r.body)["text"], "who sends too much still gets the reason", (r.status, r.body))
os.remove(on_disk("2026", "steady"))
for where, more in ((["2026", "x", "y"], "not there"), (["Recycle bin"], ""), (["2026", "link", "x"], "")):
    r = upload(b"x", *where)
    ok(r.status in (400, 409) and json.loads(r.body)["ok"] is False, f"no upload to {where}", r.body)
s = connect()
s.sendall(head("POST", "/api/put", 900_000_000_000_000, X_Feather_File=f"path={path('2026', 'too much')}&how=new"))
r = Answer(s)
ok(r.status == 400 and "not enough space" in r.body.decode() and s.recv(1) == b"", "more than there is room for is refused before it is sent", r.body)

# --- Changes ---
ok(last(ask("new", names=["Trip"]))["ok"] and oct(os.stat(on_disk("Trip")).st_mode)[-4:] == "0775" and last(ask("new", names=["trip"])).get("folder") == "Trip" and "folder" not in last(ask("new", names=["big.bin"])), "a new folder, or the name of the one that is there")
ok(last(ask("name", names=["Trip"], to="Voyage"))["ok"] and last(ask("name", names=["Voyage"], to="2026"))["ok"] is False and os.path.isdir(on_disk("Voyage")), "another name, but never one that is taken")
r = last(ask("check", "2026", names=["a.txt", "nothing", "A.TXT", "Deep"]))
ok(sorted(r["taken"]) == ["A.TXT", "Deep", "a.txt"] and r["folders"] == ["Deep"] and r["free"] > 0, "which names are taken, and by a folder", r)
r = last(ask("del", "2026", names=["a.txt", "deep"], how="bin"))
ok(r["ok"] and not os.path.exists(on_disk("2026", "deep")) and open(on_disk("Recycle bin", "2026", "deep", "b.txt"), "rb").read() == b"two", "into the recycle bin", r)
r = last(ask("undo", id=r["undo"]))
ok(r["ok"] and open(on_disk("2026", "deep", "b.txt"), "rb").read() == b"two" and not os.path.exists(on_disk("Recycle bin", "2026", "deep")), "and back", (r, tree()))
ok(last(ask("undo", id="0" * 32))["ok"] is False and ask("undo", id="x").status == 400, "nothing to undo")
ok(ask("del", names=["2026"], how="no").status == 400 and ask("del", names=["2026"]).status == 400 and os.path.isdir(on_disk("2026")), "nothing is deleted without a clear word")
mine = "ab" * 16
for i in range(3):
    put(b"x", "three", str(i))
ours()
for i in range(3):
    r = last(ask("del", "three", names=[str(i), f"gone {i}"], how="bin", id=mine))
    ok(r["ok"] is False and r["undo"] == mine and r["left"] == [f"gone {i}"] and f"gone {i}" in r["text"], f"part {i + 1} of one deletion, and what did not work", r)
r = last(ask("undo", id=mine))
ok(r["ok"] and sorted(os.listdir(on_disk("three"))) == [b"0", b"1", b"2"], "one Undo for all of them", r)
# Cancel: the page hangs up, and then wants everything back
os.makedirs(on_disk("Recycle bin", "lots"))
for i in range(30000):
    os.makedirs(on_disk("lots"), exist_ok=True) if i == 0 else None
    open(on_disk("lots", str(i)), "w").close()
ours()
s, mine = connect(), "cd" * 16
body = f"do=del&path={path()}&name=lots&how=bin&id={mine}".encode()
s.sendall(head("POST", "/api/files", len(body)) + body)
time.sleep(0.7)
s.close()
r = last(ask("undo", id=mine))
n = len(os.listdir(on_disk("lots")))
ok(r["ok"] and n == 30000 and not os.path.exists(on_disk("Recycle bin", "lots")), "Undo after Cancel brings everything back", (r, n))
# The connection is lost in the middle of an Undo, and the page asks again
mine = last(ask("del", "lots", names=[str(i) for i in range(4000)], how="bin"))["undo"]
s, body = connect(), f"do=undo&id={mine}".encode()
s.sendall(head("POST", "/api/files", len(body)) + body)
end = time.time() + 30
while (n := len(os.listdir(on_disk("lots")))) == 26000 and time.time() < end:
    time.sleep(0.01)
s.close()
r = last(ask("undo", id=mine))
ok(26000 < n and r["ok"] and len(os.listdir(on_disk("lots"))) == 30000, "a second Undo waits for the first one", (n, r, len(os.listdir(on_disk("lots")))))
r = last(ask("undo", id=mine))
ok(r["ok"] and len(os.listdir(on_disk("lots"))) == 30000, "and if the first one is finished by then, it is not too late", r)
ask("del", names=["lots", "three"], how="gone")
ask("del", "2026", names=["a.txt"], how="bin")
ok(last(binned("back", ["2026", "a.txt"]))["ok"] and os.path.exists(on_disk("2026", "a.txt")), "back from the bin by hand", tree())
# The list of the recycle bin: a whole folder is one thing, and no path leads into the bin
os.makedirs(on_disk("Old", "in")), put(b"12345", "Old", "in", "x"), put(b"123", "Old", "y"), put(b"1", "2026", "kept.txt")
ours()
ask("del", names=["Old"], how="bin")
ask("del", "2026", names=["kept.txt"], how="bin")
def status(p):
    try:
        with open(f"/proc/{p}/status") as f:
            return f.read()
    except OSError:
        return ""


def deleted():
    lines = ask("bin").lines()
    ok(lines[-1] == {"ok": True}, "the list of the recycle bin", lines[-3:])
    rows = [l for l in lines if isinstance(l, list)]
    ok(lines[-2]["all"] == len(rows) and rows == sorted(rows, key=lambda r: -r[2]), "how many there are, the newest first", lines)
    return {r[1]: r for r in rows}
there = deleted()
ok(there[SHARE + "/Old"][0] == "d" and there[SHARE + "/Old"][3] == 8 and there[SHARE + "/2026/kept.txt"][3] == 1 and abs(there[SHARE + "/Old"][2] - time.time()) < 60, "from where, how large and when", there)
# Who it was. The process that writes it has one right of root and nothing to use it for. Without seccomp, as in the emulator, it does not run
marks = [p for p in os.listdir("/proc") if p.isdigit() and re.search(rf"^PPid:\s+{helper}$", status(p), re.M)]
if marks:
    s = status(marks[0])
    ok(re.search(r"^Uid:\s+1000\s+1000\s+1000\s+1000$", s, re.M) and re.search(r"^CapEff:\s+0*200000$", s, re.M) and re.search(r"^CapPrm:\s+0*200000$", s, re.M) and re.search(r"^Seccomp:\s+2$", s, re.M) and re.search(r"^NoNewPrivs:\s+1$", s, re.M), "the process that notes names can do nothing else", s)
    ok(there[SHARE + "/Old"][4:] == ["robin"] and there[SHARE + "/2026/kept.txt"][4:] == ["robin"], "who has deleted it", there)
    ok([l[1] for l in ask("bin", who="dad").lines() if isinstance(l, list)] == [] and len([l for l in ask("bin", who="robin").lines() if isinstance(l, list)]) >= 2, "what one person has deleted")
else:
    print("NOT TESTED: who has deleted something, there is no seccomp here")
    ok(len(there[SHARE + "/Old"]) == 4, "without the note nobody is named", there)
for r in (ask("list", "Recycle bin"), ask("get", "Recycle bin", names=["Old"]), ask("see", "Recycle bin", names=["y.txt"]), ask("del", "Recycle bin", names=["Old"], how="gone"), ask("count", "Recycle bin", "Old"), binned("gone"), binned("back", []), binned("gone", ["..", "Old"])):
    ok(r.status == 400 and os.path.exists(on_disk("Recycle bin", "Old", "in", "x")), "no other way into the bin", r.body)
# The name is taken again, and the folder is there again or not
put(b"new", "2026", "kept.txt")
ours()
r = last(binned("back", ["2026", "kept.txt"], ["Old"]))
ok(r["ok"] and open(on_disk("2026", "kept.txt"), "rb").read() == b"new" and open(on_disk("2026", "kept (2).txt"), "rb").read() == b"1" and open(on_disk("Old", "in", "x"), "rb").read() == b"12345", "back beside what is there, and with its folder", (r, tree()))
ask("del", "Old", "in", names=["x"], how="bin")
ask("del", names=["Old"], how="gone")
r = last(binned("back", ["Old", "in", "x"]))
ok(r["ok"] and open(on_disk("Old", "in", "x"), "rb").read() == b"12345", "back into a folder that is gone", (r, tree()))
os.remove(on_disk("2026", "kept.txt")), os.rename(on_disk("2026", "kept (2).txt"), on_disk("2026", "kept.txt"))
ask("del", names=["Old"], how="bin")
ask("del", "2026", names=["kept.txt"], how="bin")
r = last(binned("gone", ["2026", "kept.txt"], ["Old"], ["2026", "nothing"]))
ok(r["ok"] is False and r["left"] == ["nothing"] and not os.path.exists(on_disk("Recycle bin", "Old")) and not {SHARE + "/Old", SHARE + "/2026/kept.txt"} & set(deleted()), "gone for good, and what was not there is named", r)
# From a list that is not new any more
put(b"1", "2026", "listed", "a"), put(b"1", "2026", "listed", "b")
ours()
ask("del", "2026", "listed", names=["a"], how="bin")
time.sleep(0.1)
seen = list_time()
time.sleep(0.1)
ask("del", "2026", "listed", names=["b"], how="bin")
r = last(binned("gone", ["2026", "listed", "a"], ["2026", "listed", "b"], seen=seen))
ok(r["ok"] is False and r["left"] == ["b"] and "since this list was read" in r["text"], "only what was in the list is deleted for good", r)
ask("del", "2026", names=["listed"], how="gone")
for none in ("", "0", "0-0", seen.split("-")[0], f"{int(seen.split('-')[0])}-1"):
    r = last(binned("gone", ["2026", "listed"], seen=none))
    ok(r["ok"] is False and "Look at the new list" in r["text"] and SHARE + "/2026/listed" in deleted(), "nothing goes for good without the time of a list", (none, r))
time.sleep(0.1)
r = last(binned("gone", ["2026", "listed"]))
ok(r["ok"], "and with the new list all of it", r)
# A folder that the helper may not open. The page does not delete it, so somebody has moved it there by hand
put(b"1", "Mixed", "a"), put(b"1", "Mixed", "closed", "x")
ours()
os.chmod(on_disk("Mixed", "closed"), 0o700), os.chown(on_disk("Mixed", "closed"), 0, 0)
os.rename(on_disk("Mixed"), on_disk("Recycle bin", "Mixed"))
r = send("POST", "/api/files", b"do=bin")
ok(last(r)["ok"] and SHARE + "/Mixed" in deleted(), "it does not hide the others in the list", r.lines())
r = last(binned("back", ["Mixed"]))
ok(r["ok"] and os.path.exists(on_disk("Mixed", "a")), "it is back, and the page says so", r)
shutil.rmtree(on_disk("Mixed"))
ask("del", "2026", names=["deep"], how="gone")
ok(not any(b"deep" in p for p in tree()), "for good")
ok(last(ask("del", names=["Recycle bin"], how="gone"))["ok"] is False and os.path.isdir(on_disk("Recycle bin")), "the bin itself stays")
r = last(ask("count"))
ok(r["ok"] and r["bytes"] > 6_000_000 and r["folders"] == 3, "how much is in a folder", r)

s = connect()
s.sendall(head("POST", "/api/put", None, X_Feather_File=f"path={path('2026', 'NEW (2).bin')}&how=replace"))
r = Answer(s)
ok(r.status == 411 and os.path.getsize(on_disk("2026", "NEW (2).bin")) == 5, "an upload without a length is not an empty file", r.status)
put(b"secret of root", "2026", "root only")
os.chown(on_disk("2026", "root only"), 0, 0), os.chmod(on_disk("2026", "root only"), 0o600)
z = zipfile.ZipFile(io.BytesIO(send("GET", ticket(names=["2026"])).body))
ok("2026/root only" not in z.namelist() and "2026/root only: " in z.read("NOT IN THIS ZIP.txt").decode() and "2026/a.txt" in z.namelist(), "a zip says what is not in it", z.namelist())
os.remove(on_disk("2026", "root only"))
# Nor do a folder that the helper may not open, a log that grows all the time, or more names than the list at the end has room for
put(b"", "odd zip", "closed", "x"), put(b"A" * 30_000_000, "odd zip", "log"), put(b"z", "odd zip", "z", "z")
ours()
os.chown(on_disk("odd zip", "closed"), 0, 0), os.chmod(on_disk("odd zip", "closed"), 0o700)
s = connect(small=True)
s.sendall(head("GET", ticket(names=["odd zip"])))
time.sleep(0.5)
with open(on_disk("odd zip", "log"), "ab") as f:
    f.write(b"one more line")
r = Answer(s)
z = zipfile.ZipFile(io.BytesIO(r.body)) if r.whole else None
ok(z and z.testzip() is None and z.read("odd zip/z/z") == b"z" and "odd zip/closed: " in z.read("NOT IN THIS ZIP.txt").decode(), "a closed folder does not break the zip, and a note names it", (r.whole, len(r.body)))
ok(z and "odd zip/log\r\n" in z.read("CHANGED MEANWHILE.txt").decode(), "nor does a file that grows meanwhile", z and z.namelist())
deep = ["odd zip", *["x" * 250] * 14]
os.makedirs(on_disk(*deep))
for i in range(7100):
    open(on_disk(*deep, str(i)), "w").close()
ours()
r = send("GET", ticket(names=["odd zip"]))
z = zipfile.ZipFile(io.BytesIO(r.body)) if r.whole else None
n = z and re.search(r"(\d+) more, because one zip has no room", z.read("NOT IN THIS ZIP.txt").decode())
ok(n and 7000 < len(z.namelist()) < 7100 and len(z.namelist()) - 1 + int(n[1]) == 7100 + 14 + 6, "too many names: the zip is whole, and says how many are not in it", (r.whole, len(r.body), z and len(z.namelist())))
ask("del", names=["odd zip"], how="gone")
shutil.rmtree(on_disk("odd zip"), ignore_errors=True)
put(b"A" * 60_000_000, "changing")
ours()
s = connect(small=True)
s.sendall(head("GET", ticket(names=["changing"])))
time.sleep(0.5)
with open(on_disk("changing"), "r+b") as f:
    f.write(b"B" * 60_000_000)
r = Answer(s)
ok(r.status == 200 and not r.whole, "a file that somebody writes to meanwhile is not a complete download", (r.whole, len(r.body), r.body.count(b"B")))
ask("del", names=["changing"], how="gone")

# --- A folder with rules of its own: the helper may do everything in it, but only root can make one like it ---
def do(*words):
    return json.loads(send("POST", "/api/do", "&".join(f"a={code(w)}" for w in words).encode()).body)


os.makedirs(on_disk("Private", "sub"))
for n in "abc":
    put(n.encode(), "Private", n)
put(b"deep", "Private", "sub", "deep")
ours()
r = do("folder", "access", SHARE, "Private", "robin=write", "dad=none")
ok(r["ok"] and os.stat(on_disk("Private")).st_uid == 0, "a folder gets rules of its own", r)
r = ls()["Private"]
ok(len(r) == 5 and r[4]["own"] is True and r[4]["access"] == {"dad": "none", "robin": "write"} and len(ls()["2026"]) == 4, "the list says so", r)
r = ask("list", "Private", "sub").lines()[0]["rights"]
ok(r["own"] is False and r["from"] == "Private" and r["access"]["dad"] == "none", "also below it", r)
acl = lambda *p: (os.stat(on_disk(*p)).st_uid, os.getxattr(on_disk(*p), "system.posix_acl_access"))
r = upload(b"new", "Private", "a", how="replace")
ok(r.status == 200 and open(on_disk("Recycle bin", "Private", "a"), "rb").read() == b"a" and acl("Recycle bin", "Private") == acl("Private"), "replace works at once, the old one is as private as before", (r.body, tree()))
r = last(ask("del", "Private", names=["b"], how="bin"))
ok(r["ok"] and open(on_disk("Recycle bin", "Private", "b"), "rb").read() == b"b" and not os.path.exists(on_disk("Recycle bin", "Private (2)")), "so is a deleted one", (r, tree()))
ok(last(ask("undo", id=r["undo"]))["ok"] and os.path.exists(on_disk("Private", "b")), "Undo in a private folder")
ask("del", "Private", names=["b", "sub"], how="bin")
ok(do("folder", "same", SHARE, "Private")["ok"] and os.stat(on_disk("Private")).st_uid == 1000, "without rules again")
r = last(binned("back", ["Private", "b"], ["Private", "sub"]))
if os.stat(on_disk("Recycle bin", "Private")).st_uid == 0:
    ok(r["ok"] is False and r["ask"].endswith("?") and r["left"] == ["b", "sub"] and not os.path.exists(on_disk("Private", "b")), "back to a place that is open to others: a question", r)
    r = last(binned("back", ["Private", "b"], ["Private", "sub"], sure="1"))
ok(r["ok"] and open(on_disk("Private", "sub", "deep"), "rb").read() == b"deep", "and after a yes it is done", r)
# "Can open" counts for the owner as well, wherever it is in a folder
do("folder", "access", SHARE, "Private/sub", "robin=read")
for how in ("bin", "gone"):
    r = last(ask("del", names=["Private", "big.bin"], how=how))
    ok(r["ok"] is False and "You can only open Private/sub" in r["text"] and "ask" not in r and os.path.exists(on_disk("big.bin")), f"nothing is deleted ({how}) if I can only open a part of it", r)
r = last(ask("del", "Private", "sub", names=["deep"], how="bin"))
ok(r["ok"] is False and "You can only open this folder" in r["text"], "nor in that part", r)
do("folder", "access", SHARE, "Private/sub", "robin=write")
undo = last(ask("del", "Private", "sub", names=["deep"], how="bin"))["undo"]
do("folder", "access", SHARE, "Private/sub", "robin=read")
r = last(ask("undo", id=undo))
ok(r["ok"] is False and "You can only open this folder" in r["text"] and r["left"] == ["deep"] and r["undo"] == undo and not os.path.exists(on_disk("Private", "sub", "deep")), "nothing goes back into it", r)
r = last(binned("back", ["Private"]))
ok(r["ok"] is False and not os.path.exists(on_disk("Private", "sub", "deep")), "also not as a part of a folder", r)
do("folder", "access", SHARE, "Private/sub", "robin=none")
ok(ask("list", "Private", "sub").lines()[0]["can"] == "read", "the owner sees everything")
do("folder", "access", SHARE, "Private/sub", "robin=write")
r = last(ask("undo", id=undo))
ok(r["ok"] is False and r["ask"] and r["undo"] == undo, "what was closed in the bin stays closed there, so there is a question", r)
r = last(ask("undo", id=undo, sure="1"))
ok(r["ok"] and os.path.exists(on_disk("Private", "sub", "deep")), "with the right to change and a yes, the same Undo works", r)
r = last(ask("del", names=["Private"], how="gone"))
ok(r["ok"] is False and "sub" in r["ask"] and os.path.exists(on_disk("Private", "sub", "deep")), "rules in a folder that would be gone for good: a question", r)
ok(last(ask("del", names=["Private"], how="gone", sure="1"))["ok"] and not os.path.exists(on_disk("Private")), "and after a yes it is gone")

# While a file is on its way, its folder gets another name, and somebody makes one with the old name that others can open. Or it may not be changed any more
ask("new", names=["Way"])
r = midway(lambda: (ask("name", names=["Way"], to="Away"), ask("new", names=["Way"]), do("folder", "access", SHARE, "Way", "robin=write", "dad=write")), "Way", "late")
ok(r.status == 400 and json.loads(r.body)["ok"] is False and not ls("Way") and not ls("Away"), "a file goes only into the folder that it was meant for", (r.status, r.body, list(ls("Way")), list(ls("Away"))))
r = midway(lambda: do("folder", "access", SHARE, "Way", "robin=read"), "Way", "later")
ok(r.status == 400 and "You can only open this folder" in r.body.decode() and "later" not in ls("Way"), "and only if that is still allowed when it is complete", (r.status, r.body, list(ls("Way"))))
do("folder", "access", SHARE, "Way", "robin=write")
ok(last(ask("del", names=["Way", "Away"], how="gone", sure="1"))["ok"], "both are gone again", tree())

# The same before a file begins: it has waited behind others, or for an answer
ask("new", names=["Way"])
into = last(ask("check", "Way", names=["free"])).get("into", "")
ask("name", names=["Way"], to="Away"), ask("new", names=["Way"]), put(b"other", "Way", "late"), ours()
now = last(ask("check", "Way", names=["late"]))
ok(len(into) == 16 and len(now.get("into", "")) == 16 and into != now["into"] and now["marks"][0].startswith(now["into"]), "check says which folder it is", (into, now))
for how, file in (("new", "free"), ("both", "late"), ("replace", "late"), (f"gone&mark={now['marks'][0]}", "late")):
    r = upload(b"mine", "Way", file, how=f"{how}&into={into}")
    ok(r.status == 400 and "not there any more" in r.body.decode() and list(ls("Way")) == ["late"] and open(on_disk("Way", "late"), "rb").read() == b"other" and not ls("Away"), f"not into another folder with that name: {how[:7]}", (r.status, r.body, list(ls("Way"))))
ok(upload(b"mine", "Way", "free", how=f"new&into={now.get('into', '')}").status == 200 and upload(b"mine", "Way", "free too").status == 200, "into the right one, and as before for a page that does not say it")
ok(last(ask("del", names=["Way", "Away"], how="gone", sure="1"))["ok"], "both are gone again", tree())

# The rules change while something is in the bin: the next one goes to another place there, and still comes back to where it was
put(b"1", "Own", "1"), put(b"2", "Own", "2"), put(b"3", "Own", "3")
ours()
do("folder", "access", SHARE, "Own", "robin=write", "dad=none")
ask("del", "Own", names=["1"], how="bin")
do("folder", "same", SHARE, "Own")
ask("del", "Own", names=["2", "3"], how="bin")
if os.path.exists(on_disk("Recycle bin", "Own (2)")):
    if marks:
        row = deleted()[SHARE + "/Own (2)/2"]
        ok(row[5] == SHARE + "/Own/2", "the list says where it really was", row)
        r = last(binned("back", ["Own (2)", "2"]))
        ok(r == {"ok": True, "place": SHARE + "/Own"} and open(on_disk("Own", "2"), "rb").read() == b"2" and not os.path.exists(on_disk("Own (2)")), "back to where it was, whatever its place in the bin is called", (r, tree()))
        os.removexattr(on_disk("Recycle bin", "Own (2)"), "trusted.feather-number")
    r = last(binned("back", ["Own (2)", "3"]))
    ok(r["ok"] is False and "It would go to " + SHARE + "/Own (2)," in r["ask"] and r["left"] == ["3"] and not os.path.exists(on_disk("Own (2)")), "if nobody knows it, there is a question that names the place", r)
    r = last(binned("back", ["Own (2)", "3"], sure="1"))
    ok(r == {"ok": True, "place": SHARE + "/Own (2)"} and open(on_disk("Own (2)", "3"), "rb").read() == b"3", "and after a yes it goes there", r)
else:
    ok(os.stat(on_disk("Recycle bin", "Own")).st_uid != 0, "the rules in this place are not the same as those of the folder", tree())

# --- Slow and greedy ---
os.makedirs(on_disk("many"))
for i in range(300):
    os.makedirs(on_disk("many", str(i)))
    for k in range(60):
        open(on_disk("many", str(i), str(k)), "w").close()
put(b"\0" * 60_000_000, "film")
ours()
s = connect()
body = f"do=count&path={path('many')}".encode()
s.sendall(head("POST", "/api/files", len(body)) + body)
time.sleep(0.05)
s.close()
time.sleep(1)
ok(len(os.listdir(f"/proc/{helper}/task")) <= 2 and not files_open(), "counting ends when nobody waits", os.listdir(f"/proc/{helper}/task"))
t, slow = ticket(names=["film"]), []
for _ in range(4):
    s = connect(small=True)
    s.sendall(head("GET", t))
    slow.append(s)
time.sleep(0.5)
r = send("GET", t)
ok(r.status == 503 and "retry-after" in r.headers and upload(b"x", "2026", "wait").status == 503, "no more than four files at once for one browser", r.status)
r = ask("get", "2026", names=["a.txt"])
ok(r.status == 400 and "still busy" in last(r)["text"] and "id" not in last(r), "and the page hears it before the browser asks for the fifth", r.body)
start = time.time()
ok(send("GET", "/api/live").status == 200 and last(ask("list", "2026"))["ok"] and time.time() - start < 5, "the page works meanwhile", time.time() - start)
ok(not files_open(), "the helper holds nothing open for them", files_open())
ok(priorities().count(19) == 4, "sending lets everybody else go first", priorities())
for s in slow:
    s.close()
time.sleep(0.5)
ok(send("HEAD", t).status == 200 and upload(b"x", "2026", "wait").status == 200, "and afterwards there is room again")
s = connect()
s.sendall(head("GET", t) + head("GET", "/api/live"))
r = Answer(s)
ok(r.whole and len(r.body) == 60_000_000 and r.rest[60_000_000:].startswith(b"HTTP/1.1 200") or Answer(s).status == 200, "the connection can be used again after a file")
ok(19 not in priorities() and len(priorities()) > 1, "with normal priority again", priorities())

# --- Many devices ask for the page at once ---
def login():
    s, body = connect(source="127.0.0.77"), b"name=robin&password=wrong"
    s.sendall(head("POST", "/api/login", len(body), who=None) + body)
    return s


def devices():
    """Ten, and a browser opens up to six connections"""
    all_ = []
    for i in range(60):
        all_.append(connect(source=f"127.0.1.{i % 10 + 1}"))
        with contextlib.suppress(ConnectionError):
            all_[-1].sendall(head("GET", "/", who=None))
    return all_


start = time.time()
ok(Answer(login()).status == 403, "a wrong password")
took = time.time() - start
mine = login()
time.sleep(took / 3)
crowd = devices()
ok(send("GET", "/api/live").status == 200, "who is signed in can use the page while many others ask for it")
r = Answer(mine)
ok(r.status == 403, "and signing in works meanwhile", (r.status, r.body, took))
for s in crowd:
    s.close()
crowd = devices()
mine.settimeout(10)
try:
    r = mine.recv(1)
except ConnectionError:
    r = b""
except TimeoutError:
    r = "still connected"
ok(r == b"", "after a wrong password the place is free for others", r)
for s in crowd:
    s.close()
time.sleep(0.5)
start = time.time()
ok(last(ask("del", names=["many", "film"], how="gone"))["ok"] and not any(p.startswith(b"many") for p in tree()), "18,000 files deleted for good")
print(f"     in {time.time() - start:.1f} s, in the emulator")
sys.exit(bad > 0)
