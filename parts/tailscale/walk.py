#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Plays the supervisor against the real program of the part "tailscale", on a PC without the emulator: signing in, traffic, restarts, the end
of a key, a server that is gone, signing out. As root, in network namespaces of its own, so nothing on this computer changes.

    walk.py PART WORLD [NAME...]     PART: tailscale.tar.xz, built for this PC. WORLD: tailscale-world. See README.md
    Env: V=1 prints what the program says. QEMU: qemu-arm-static, for the part as it is for the NAS. GOGC, GOMEMLIMIT: for the program
"""
import base64, ctypes, errno, fcntl, json, os, re, resource, select, shutil, signal, socket, struct, subprocess, sys, tempfile, threading, time, urllib.request

HERE, NAS = "10.77.0.1", "10.77.0.2"
UID = 905
ARM, X86_64 = 40, 62
FILES, THREADS, MEMORY = 256, 64, 128 << 20  # as `World` in web/feather-ctl/src/tailscale/mod.rs


# ---- The program's place, as `World` in web/common/src/kernel.rs makes it. Runs in a process of its own and becomes the program
def become(root, flags):
    tun = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    fcntl.ioctl(tun, 0x400454CA, struct.pack("16sH22x", b"tailscale0", int(flags, 0)))
    subprocess.run(["ip", "link", "set", "tailscale0", "mtu", "1280", "up"], check=True)
    sock = int(os.environ["SOCK"])
    low = [fcntl.fcntl(fd, fcntl.F_DUPFD, 20) for fd in (tun, sock)]
    for to, fd in zip((3, 4), low):
        os.dup2(fd, to)
    os.closerange(5, 64)
    machine = struct.unpack("<H", open(root + "/bin/tailscale", "rb").read(20)[18:])[0]
    limit = lambda what, n: resource.setrlimit(what, (n, n))
    limit(resource.RLIMIT_CORE, 0)
    limit(resource.RLIMIT_NOFILE, FILES)
    os.setpriority(os.PRIO_PROCESS, 0, 10)
    os.chroot(root)
    os.chdir("/")
    os.setgroups([UID])
    os.setgid(UID)
    os.setuid(UID)
    libc = ctypes.CDLL(None, use_errno=True)
    if machine != ARM:  # QEMU itself takes more
        limit(resource.RLIMIT_DATA, MEMORY)
    limit(resource.RLIMIT_NPROC, THREADS)
    assert libc.prctl(38, 1, 0, 0, 0) == 0  # PR_SET_NO_NEW_PRIVS
    if machine == X86_64:
        # REFUSED_WORLD of kernel.rs, with the numbers of x86-64
        refused = [101, 310, 311, 434, 438, 165, 166, 430, 429, 428, 161, 272, 308, 321, 298, 323, 425, 250, 248, 249, 175, 313, 246, 135]
        op = lambda code, jt, jf, k: struct.pack("HBBI", code, jt, jf, k)
        p = [op(0x20, 0, 0, 0)] + [op(0x15, len(refused) - i + 6, 0, n) for i, n in enumerate(refused)]
        p += [op(0x15, 0, 5, 41), op(0x20, 0, 0, 16)] + [op(0x15, 3 - i, 0, f) for i, f in enumerate((socket.AF_INET, socket.AF_UNIX, socket.AF_INET6))]
        p += [op(6, 0, 0, 0x00050000 | errno.EAFNOSUPPORT), op(6, 0, 0, 0x7FFF0000), op(6, 0, 0, 0x00050000 | errno.EPERM)]
        text = ctypes.create_string_buffer(b"".join(p))
        prog = struct.pack("HxxxxxxQ", len(p), ctypes.addressof(text))
        assert libc.prctl(22, 2, prog, 0, 0) == 0, os.strerror(ctypes.get_errno())
    env = {"SSL_CERT_FILE": "/etc/ssl/cert.pem", "GOGC": os.environ.get("GOGC", "100"), "GOMEMLIMIT": os.environ.get("GOMEMLIMIT", "64MiB")}
    if machine == ARM:
        os.execve("/bin/qemu-arm", ["qemu-arm", "-cpu", "arm926", "/bin/tailscale"], env)
    os.execve("/bin/tailscale", ["tailscale"], env)


# ---- The supervisor
class Fault(Exception):
    pass


def until(what, f, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if r := f():
            return r
        time.sleep(0.05)
    raise Fault(f"not within {seconds} s: {what}")


class Program:
    """One run of the program. `store`: what to answer when it wants to store its state"""

    def __init__(self, t, state, server=None, name="nas", flags="0x5001"):
        self.ended = False
        self.t, self.state, self.store, self.stores, self.says, self.beats, self.outs = t, dict(state), "ok", 0, [], [], []
        mine, its = socket.socketpair()
        self.sock, self.lock = mine, threading.Lock()
        env = {**os.environ, "SOCK": str(its.fileno())}
        self.p = subprocess.Popen([*t.inside, sys.executable, __file__, "--become", t.root, flags], pass_fds=[its.fileno()], stderr=t.stderr, env=env)
        its.close()
        self.up = None
        threading.Thread(target=self.listen, daemon=True).start()
        self.say({"start": {"name": name, "server": t.server if server is None else server, "port": 41641, "state": self.state}})

    def say(self, o):
        self.raw(json.dumps(o).encode() + b"\n")

    def raw(self, b):
        with self.lock:
            self.sock.sendall(b)

    def listen(self):
        f = self.sock.makefile("rb")
        try:
            for line in f:
                assert len(line) <= 65536 and line.endswith(b"\n"), line
                o = json.loads(line)
                assert len(o) == (2 if "store" in o or o.get("problem") else 1), o
                if "store" in o:
                    self.stores += 1
                    assert o["store"] == self.stores and len(json.dumps(o["state"])) <= 32768, o
                    for v in o["state"].values():
                        base64.b64decode(v, validate=True)
                    self.t.changes(self.state, o["state"])
                    self.answer(o)
                elif "status" in o:
                    s = o["status"]
                    assert set(s) == {"state", "url", "address", "name", "account", "expires", "online", "problem"}, s
                    self.beats.append(time.monotonic())
                    if not self.says or s != self.says[-1]:
                        self.says.append(s)
                        self.t.note(s)
                    if s["state"] == "connected" and self.up != s["address"]:
                        self.t.inside_run("ip", "addr", "replace", s["address"] + "/32", "dev", "tailscale0")
                        self.t.inside_run("ip", "route", "replace", "100.64.0.0/10", "dev", "tailscale0")
                        self.up = s["address"]
                else:
                    self.outs.append(o)
        except (ConnectionError, ValueError):
            pass
        except subprocess.CalledProcessError:  # the interface goes with the program
            if not self.ended:
                raise

    def answer(self, o):
        kind = self.store
        if kind == "ok":
            self.state = o["state"]
            self.say({"stored": o["store"]})
        elif kind == "full":
            self.say({"stored": o["store"], "error": "no space"})
        elif kind != "silent":  # seconds
            def later():
                self.state = o["state"]
                self.say({"stored": o["store"]})
            threading.Timer(kind, later).start()

    @property
    def last(self):
        return self.says[-1] if self.says else {"state": None, "url": ""}

    def wait(self, state, seconds=30, f=lambda s: True):
        def there():
            if self.p.poll() is not None:
                raise Fault(f"the program has ended with {self.p.returncode}")
            return self.last if self.last["state"] == state and f(self.last) else None
        try:
            return until(state, there, seconds)
        except Fault as e:
            raise Fault(f"{e}. Last: {self.last}") from None

    def sign_in(self, state="login", old=""):
        url = self.wait(state, f=lambda s: s["url"] and s["url"] != old)["url"]
        assert url.startswith(self.t.server + "/auth/"), url
        assert self.t.ask("open", url=url)["ok"]
        return self.wait("connected", f=lambda s: s["online"] and not s["url"])

    def end(self):
        """As the supervisor does it: closes the line. The program has to go by itself"""
        self.ended = True
        if self.p.poll() is None:
            self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
            code = self.p.wait(5)
            assert code == 0, f"ended with {code}"
        return self.state


class Test:
    def __init__(self, part, world, folder):
        self.root, self.verbose = folder + "/world", "V" in os.environ
        subprocess.run(["tar", "-C", folder, "-xf", part], check=True)
        if "QEMU" in os.environ:
            shutil.copy(os.environ["QEMU"], self.root + "/bin/qemu-arm")
        self.stderr = open(folder + "/stderr", "w+b")
        run = lambda c: subprocess.run(c, shell=True, check=True)
        run(f"ip link set lo up; ip link add v0 type veth peer name v1; ip addr add {HERE}/24 dev v0; ip link set v0 up")
        self.room = subprocess.Popen(["unshare", "-n", "sleep", "infinity"])
        until("a room for the NAS", lambda: os.readlink(f"/proc/{self.room.pid}/ns/net") != os.readlink("/proc/self/ns/net"))
        self.inside = ["nsenter", "-t", str(self.room.pid), "-n"]
        run(f"ip link set v1 netns {self.room.pid}")
        self.inside_run("sh", "-c", f"ip link set lo up; ip addr add {NAS}/24 dev v1; ip link set v1 up; ip route add default via {HERE}")
        # What the NAS offers: an echo on port 445, over TCP and UDP
        self.echo = subprocess.Popen([*self.inside, sys.executable, __file__, "--echo"])
        self.world = subprocess.Popen([world, "-listen", HERE, "-nas", HERE, *os.environ.get("WORLD", "").split()], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "TMPDIR": folder})
        line = json.loads(self.world.stdout.readline())
        self.server, self.api = line["server"], line["api"]
        self.now = None

    def inside_run(self, *c):
        subprocess.run([*self.inside, *c], check=True)

    def note(self, s):
        if self.verbose:
            print("   ", time.strftime("%H:%M:%S"), json.dumps({k: v for k, v in s.items() if v}), flush=True)

    def changes(self, a, b):
        if self.verbose:
            for k in sorted({*a, *b}):
                if a.get(k) != b.get(k):
                    x, y = (base64.b64decode(v.get(k, "")).decode("utf-8", "replace").splitlines() for v in (a, b))
                    print("    stores", k, [l.strip()[:200] for l in x if l not in y], "->", [l.strip()[:200] for l in y if l not in x], flush=True)

    def ask(self, what, **o):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{self.api}/{what}", json.dumps(o).encode(), {"Content-Type": "application/json"}), timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise Fault(f"{what}: {e.read().decode().strip()}") from None

    def start(self, state={}, **o):
        self.now = Program(self, state, **o)
        return self.now

    def traffic(self, seconds=30, size=300000):
        """Bytes through the tailnet to the NAS and back"""
        port = self.ask("forward", name="nas", port=445)["port"]
        data = os.urandom(size)

        def once():
            with socket.create_connection(("127.0.0.1", port), 10) as c:
                c.settimeout(max(10, size >> 18))  # sendall() takes it for all of it
                threading.Thread(target=lambda: (c.sendall(data), c.shutdown(socket.SHUT_WR)), daemon=True).start()
                got = []
                try:
                    while b := c.recv(65536):
                        got.append(b)
                except OSError:
                    return False
                return b"".join(got) == data
        until("traffic through the tailnet", once, seconds)


def echo():
    t, u = socket.create_server(("0.0.0.0", 445)), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.bind(("0.0.0.0", 445))

    def one(c):
        while b := c.recv(65536):
            c.sendall(b)
        c.close()
    while True:
        for s in select.select([t, u], [], [])[0]:
            if s is u:
                u.sendto(*u.recvfrom(2000))
            else:
                threading.Thread(target=one, args=(t.accept()[0],), daemon=True).start()


# ---- What it has to do. Each begins without the program, and the ones behind it may use what it leaves in `kept`
kept = {}


def sign_in(t):
    """the first start, a link, signed in, traffic"""
    p = t.start()
    s = p.sign_in()
    assert re.fullmatch(r"100\.64\.0\.\d+", s["address"]) and s["name"] == "nas.tail1234.ts.net" and "@" in s["account"], s
    assert abs(s["expires"] - time.time() - 180 * 86400) < 100 and not s["problem"], s
    t.traffic()
    got = {x: t.ask("try", name="nas", proto=x, port=p)["result"] for x, p in (("tcp", 445), ("udp", 445), ("icmp", 0))}
    assert set(got.values()) == {"open"}, got
    got = {x: t.ask("try", name="nas", proto=x, port=81)["result"] for x in ("tcp", "udp")}
    assert got == {"tcp": "refused", "udp": "silent"}, got  # the other device is not told that nobody listens to UDP
    print("   path:", t.ask("path", name="nas"), " stores:", p.stores, " state:", len(json.dumps(p.state)), "bytes")
    kept.update(state=p.state, address=s["address"])


def restart(t):
    """a restart with the kept state asks for nothing, stores nothing and has the same address"""
    p = t.start(kept["state"])
    s = p.wait("connected", f=lambda s: s["online"])
    assert s["address"] == kept["address"] and {x["state"] for x in p.says} <= {"starting", "connected"}, p.says
    t.traffic()
    time.sleep(3)
    assert p.stores == 0, p.stores


def no_offload(t):
    """the same with a simpler interface, without large packets"""
    t.start(kept["state"], flags="0x1001").wait("connected", f=lambda s: s["online"])
    t.traffic()


def heartbeat(t):
    """a sign of life every 10 seconds"""
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    time.sleep(35)
    gaps = [b - a for a, b in zip(p.beats, p.beats[1:])]
    assert max(gaps) < 11, gaps


def renew(t):
    """a new link while connected. Until it is used nothing changes"""
    p = t.start(kept["state"])
    before = p.wait("connected", f=lambda s: s["online"])
    t.ask("expire", name="nas", seconds=86400)
    p.wait("connected", f=lambda s: abs(s["expires"] - time.time() - 86400) < 100)
    p.say({"do": "login"})
    url = p.wait("connected", f=lambda s: s["url"])["url"]
    t.traffic()
    assert t.ask("open", url=url)["ok"]
    s = p.wait("connected", f=lambda s: not s["url"] and s["expires"] - time.time() > 100 * 86400)
    assert s["address"] == before["address"], s
    t.traffic()
    kept["state"] = p.state


def unfinished(t):
    """a renewal that nobody finishes: after a restart, the old key still works"""
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    p.say({"do": "login"})
    p.wait("connected", f=lambda s: s["url"])
    state = p.end()
    p = t.start(state)
    assert not p.wait("connected", f=lambda s: s["online"])["url"]
    t.traffic()
    kept["state"] = p.state


def new_link(t):
    """a second link replaces the first one, also over a restart in between"""
    p = t.start(name="other")
    first = p.wait("login", f=lambda s: s["url"])["url"]
    p.say({"do": "login"})
    second = p.wait("login", f=lambda s: s["url"] not in ("", first))["url"]
    p = (p.end(), t.start(p.state, name="other"))[1]
    third = p.wait("login", f=lambda s: s["url"])["url"]
    assert len({first, second, third}) == 3, (first, second, third)
    p.sign_in()


def expiry(t):
    """the key ends while the NAS runs, and also when it is started after that"""
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    t.ask("expire", name="nas", seconds=0)
    s = p.wait("expired", f=lambda s: s["url"])
    assert "ended" in s["problem"] and s["address"], s
    state = p.end()
    p = t.start(state)
    s = p.sign_in("expired")
    t.traffic()
    kept["state"] = p.state


def removed(t):
    """somebody removes the NAS from the tailnet"""
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    t.ask("delete", name="nas")
    s = p.wait("expired", 60, lambda s: s["url"])
    assert "removed" in s["problem"], s
    s = p.sign_in("expired")
    assert not s["problem"], s
    t.traffic()
    kept["state"] = p.state


def approval(t):
    """an admin has to allow the device"""
    t.ask("approval", on=True)
    try:
        p = t.start(name="new")
        url = p.wait("login", f=lambda s: s["url"])["url"]
        t.ask("open", url=url)
        p.wait("approval")
        state = p.end()
        p = t.start(state, name="new")
        p.wait("approval")
        t.ask("approve", name="new")
        p.wait("connected", f=lambda s: s["online"])
    finally:
        t.ask("approval", on=False)


def server_gone(t):
    """the server is gone for a while. What is connected stays so"""
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    t.traffic()
    t.ask("server", on=False)
    try:
        p.wait("connected", f=lambda s: not s["online"])
        t.traffic()
        p.wait("connected", 90, lambda s: "cannot be reached" in s["problem"])
        t.traffic()
    finally:
        t.ask("server", on=True)
    p.wait("connected", 90, lambda s: s["online"] and not s["problem"])


def server_gone_at_start(t):
    """no server at the start, with a known NAS and with a new one"""
    t.ask("server", on=False)
    try:
        p = t.start(kept["state"])
        p.wait("starting", 90, lambda s: "cannot be reached" in s["problem"])
    finally:
        t.ask("server", on=True)
    p.wait("connected", 90, lambda s: s["online"])
    p.end()
    t.ask("server", on=False)
    try:
        p = t.start(name="late")
        p.wait("login", 90, lambda s: "cannot be reached" in s["problem"] and not s["url"])
    finally:
        t.ask("server", on=True)
    p.wait("login", 90, lambda s: s["url"] and not s["problem"])


def network_gone(t):
    """the cable is pulled, and comes back with another address"""
    global NAS
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    t.inside_run("ip", "link", "set", "v1", "down")
    time.sleep(25)
    NAS = NAS[:-1] + str(int(NAS[-1]) + 1)
    t.inside_run("sh", "-c", f"ip addr flush dev v1; ip addr add {NAS}/24 dev v1; ip link set v1 up; ip route add default via {HERE}")
    p.wait("connected", 120, lambda s: s["online"])
    t.traffic()


def slow_store(t):
    """a supervisor that is slow, refuses, or says nothing"""
    p = t.start(name="slow")
    # Several times in a row. Tailscale's code would end the program if it had to wait for all of them
    p.store = 20
    s = p.sign_in()
    time.sleep(60)
    assert not s["problem"] and not p.last["problem"] and p.p.poll() is None, (s, p.last)
    state = p.end()
    p = t.start(state, name="slow")
    p.wait("connected", f=lambda s: s["online"])
    p.store = "full"
    p.say({"do": "login"})
    t.ask("open", url=p.wait("connected", f=lambda s: s["url"])["url"])
    p.wait("connected", f=lambda s: "could not store" in s["problem"])
    p.end()
    p = t.start(state, name="slow")
    p.wait("connected", f=lambda s: s["online"])
    p.store = "silent"
    p.say({"do": "login"})
    t.ask("open", url=p.wait("connected", 100, lambda s: s["url"])["url"])
    p.wait("connected", 150, lambda s: s["online"] and not s["url"] and "could not store" in s["problem"])
    gaps = [b - a for a, b in zip(p.beats, p.beats[1:])]
    assert max(gaps) < 11, gaps
    # A new NAS needs a place for its very first key
    p = (p.end(), t.start(name="full"))[1]
    p.store = "full"
    assert p.p.wait(10) == 1, p.p.returncode


def sign_out(t):
    """signing out tells the server"""
    p = t.start(kept["state"])
    p.wait("connected", f=lambda s: s["online"])
    p.say({"do": "logout"})
    until("out", lambda: p.outs, 20)
    assert p.outs == [{"out": True}], p.outs
    p.wait("stopped")
    time.sleep(3)
    assert p.p.poll() is None and p.last["state"] == "stopped" and not p.last["url"], p.last
    assert [n["state"] for n in t.ask("nodes")["nodes"] if n["address"] == kept["address"]][-1] == "out", t.ask("nodes")
    # What is left must not be good for anything
    p = (p.end(), t.start(p.state))[1]
    p.sign_in()
    # Without the server
    t.ask("server", on=False)
    try:
        began = time.monotonic()
        p.say({"do": "logout"})
        until("out", lambda: p.outs, 20)
        assert not p.outs[0]["out"] and p.outs[0]["problem"], p.outs
        print("   without the server: %.0f s" % (time.monotonic() - began))
        p.wait("stopped")
    finally:
        t.ask("server", on=True)


def nonsense(t):
    """whatever is not as agreed is the end, and no reason to talk"""
    for b in (b"hello\n", b'{"do":"login"}\n{"do":"dance"}\n', b'{"stored":99}\n', b"x" * 70000, b'{"start":{"name":"nas","server":"","port":1,"state":{}}}\n'):
        p = t.start(kept["state"])
        p.wait("starting")
        try:
            p.raw(b)
        except OSError:
            pass
        assert p.p.wait(10) == 1, p.p.returncode
    p = t.start()
    p.wait("login")
    at = t.stderr.seek(0, os.SEEK_END)
    p.p.send_signal(signal.SIGQUIT)  # Go prints everything it knows then
    assert p.p.wait(10) == 2, p.p.returncode
    # Of that the supervisor shows only what comes before the first of these lines. See Notes in web/feather-ctl/src/tailscale/talk.rs
    t.stderr.seek(at)
    why = re.split(r"(?m)^(?:goroutine |runtime stack:)", t.stderr.read().decode())
    t.stderr.truncate(at)
    assert len(why) > 1 and why[0].startswith("SIGQUIT: quit\n") and len(why[0].splitlines()) < 5, why[0]


def memory(t):
    """not a test: what it needs, first when little happens, then with much traffic, both kinds of interface"""
    for flags in ("0x5001", "0x1001"):
        p = t.start(kept["state"], flags=flags)
        p.wait("connected", f=lambda s: s["online"])
        for size in (300000, 20 << 20):
            t.traffic(300, size)
            s = dict(l.split(":\t", 1) for l in open(f"/proc/{p.p.pid}/status").read().splitlines() if ":\t" in l)
            print("   ", flags, size, {k: s[k].strip() for k in ("VmPeak", "VmData", "VmHWM", "VmRSS", "RssAnon", "RssFile", "Threads")}, "files:", len(os.listdir(f"/proc/{p.p.pid}/fd")), flush=True)
        assert s["Uid"].split() == [str(UID)] * 4 and int(s["CapPrm"], 16) == 0 and s["Seccomp"].strip() in ("0", "2"), s
        p.end()


ALL = [sign_in, restart, no_offload, heartbeat, renew, unfinished, expiry, removed, server_gone, server_gone_at_start, network_gone, memory, sign_out, new_link, approval, slow_store, nonsense]


def main(part, world, names):
    folder = tempfile.mkdtemp(prefix="walk-")
    t, bad = None, 0
    try:
        t = Test(os.path.abspath(part), os.path.abspath(world), folder)
        for f in ALL:
            if names and f.__name__ not in names and f is not sign_in:
                continue
            began = time.monotonic()
            try:
                f(t)
                if t.now.p.poll() is None:
                    t.now.end()
                print(f"ok    {f.__name__}: {f.__doc__} ({time.monotonic() - began:.0f} s)", flush=True)
            except (Fault, AssertionError, subprocess.SubprocessError) as e:
                bad += 1
                print(f"FAILED {f.__name__}: {f.__doc__}: {type(e).__name__} {e} (line {e.__traceback__.tb_next.tb_lineno})", flush=True)
                if t.now and t.now.p.poll() is None:
                    t.now.p.kill()
                    t.now.p.wait()
                t.ask("server", on=True)
                if f is sign_in:
                    break  # the others need what it leaves
        # The log of the kernel must not learn anything about the owner, whatever happens
        t.stderr.seek(0)
        said = set(t.stderr.read().decode().splitlines())
        print("stderr:", said)
        if any(not re.fullmatch(r"tailscale: [A-Za-z ]+(: [a-z ]+)?", l) for l in said):
            bad += 1
            print("FAILED: that is not for the log of the kernel")
    finally:
        for p in (t and (t.now and t.now.p, t.world, t.echo, t.room)) or ():
            if p and p.poll() is None:
                p.kill()
                p.wait()
        shutil.rmtree(folder)
    sys.exit(bool(bad))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--become"]:
        become(*sys.argv[2:])
    elif sys.argv[1:] == ["--echo"]:
        echo()
    elif len(sys.argv) < 3:
        sys.exit(__doc__)
    elif "WALKS" not in os.environ:
        os.execvpe("unshare", ["unshare", "-n", "-m", "-p", "--fork", "--mount-proc", "--kill-child", sys.executable, __file__, *sys.argv[1:]], {**os.environ, "WALKS": "yes"})
    else:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))  # the first process of a room would not listen to it
        main(sys.argv[1], sys.argv[2], sys.argv[3:])
