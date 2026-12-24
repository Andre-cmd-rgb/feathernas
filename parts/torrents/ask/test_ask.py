#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests `ask` against good and bad servers, with a test authority of its own. Nothing leaves this computer.

    test_ask.py PROGRAM      PROGRAM: ask, built for this computer

As feather-ctl does it: the question comes on a pair of sockets, and the connection is there already."""
import datetime
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading

NAME = "api.example.test"
T = tempfile.mkdtemp(prefix="feather-ask-")


def openssl(*a, **k):
    subprocess.run(["openssl", *a], check=True, capture_output=True, **k)


def authority(name):
    openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:secp384r1", "-nodes", "-keyout", f"{T}/{name}.key", "-out", f"{T}/{name}.pem",
            "-days", "3650", "-subj", f"/CN={name}", "-addext", "basicConstraints=critical,CA:TRUE")


def certificate(name, ca, host, begin=None, end=None, rsa=False):
    """begin, end: days from now"""
    kind = ["rsa:2048"] if rsa else ["ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"]
    openssl("req", "-newkey", *kind, "-nodes", "-keyout", f"{T}/{name}.key", "-out", f"{T}/{name}.csr", "-subj", f"/CN={host}")
    open(f"{T}/{name}.ext", "w").write(f"subjectAltName=DNS:{host}\nbasicConstraints=CA:FALSE\n")
    when = [(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=d)).strftime("%Y%m%d%H%M%SZ") for d in (begin or -1, end or 30)]
    # Only "openssl ca" and newer versions of "x509" can set both dates
    open(f"{T}/index.txt", "w").close()
    open(f"{T}/ca.conf", "w").write(f"[ca]\ndefault_ca=d\n[d]\ndatabase={T}/index.txt\nnew_certs_dir={T}\nrand_serial=yes\ndefault_md=sha256\npolicy=p\nunique_subject=no\n[p]\ncommonName=supplied\n")
    openssl("ca", "-batch", "-config", f"{T}/ca.conf", "-cert", f"{T}/{ca}.pem", "-keyfile", f"{T}/{ca}.key", "-in", f"{T}/{name}.csr", "-out", f"{T}/{name}.pem",
            "-startdate", when[0], "-enddate", when[1], "-extfile", f"{T}/{name}.ext", "-notext")


def tls(cert, most=None):
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    c.load_cert_chain(f"{T}/{cert}.pem", f"{T}/{cert}.key")
    if most:
        c.maximum_version = most
    return c


def ask(program, serve, question=b"GET / HTTP/1.1\r\n\r\n", name=NAME, roots="ca"):
    """serve(connection) runs on the other side. -> (exit code, answer, what it says)"""
    s = socket.create_server(("127.0.0.1", 0))
    line = socket.create_connection(s.getsockname())
    other, _ = s.accept()
    t = threading.Thread(target=lambda: quiet(serve, other), daemon=True)
    t.start()
    ours, theirs = socket.socketpair()
    p = subprocess.Popen([program, name, f"{T}/{roots}.pem"], stdin=theirs, stdout=line, stderr=subprocess.PIPE)
    theirs.close(), line.close()
    ours.settimeout(20)
    out = b""
    try:
        ours.sendall(question)
        ours.shutdown(socket.SHUT_WR)
        while d := ours.recv(65536):
            out += d
    except OSError:
        pass
    err = p.stderr.read().decode()
    return p.wait(20), out, err


def quiet(f, c):
    try:
        f(c)
    except (OSError, ssl.SSLError):
        pass
    finally:
        c.close()


def speak(context, answer, heard=None, cut=False):
    def serve(c):
        with context.wrap_socket(c, server_side=True) as s:
            got = b""
            while b"\r\n\r\n" not in got:
                d = s.recv(65536)
                if not d:
                    return
                got += d
            if heard is not None:
                heard.append(got)
            s.sendall(answer)
            if cut:  # no goodbye
                socket.socket.shutdown(s, socket.SHUT_RDWR)
            else:
                s.unwrap()
    return serve


def main(program):
    authority("ca"), authority("other")
    certificate("good", "ca", NAME)
    certificate("rsa", "ca", NAME, rsa=True)
    certificate("name", "ca", "evil.example.test")
    certificate("old", "ca", NAME, -30, -1)
    certificate("early", "ca", NAME, 10, 30)
    certificate("foreign", "other", NAME)
    big = os.urandom(1_000_000)
    n = 0

    def expect(what, code, r, answer=None):
        nonlocal n
        assert r[0] == code and (answer is None or r[1] == answer), f"{what}: {r[0]}, {len(r[1])} bytes, {r[2]}"
        assert code == 0 or not r[1], f"{what}: something came through"
        n += 1
        print("ok   ", what)

    heard = []
    expect("a good server", 0, ask(program, speak(tls("good"), big, heard)), big)
    assert heard == [b"GET / HTTP/1.1\r\n\r\n"], heard
    expect("a good server with RSA", 0, ask(program, speak(tls("rsa"), b"x")), b"x")
    expect("two authorities, as in roots.crt", 0, ask(program, speak(tls("good"), b"x"), roots="both"), b"x") if both() else None
    for cert, what in (("name", "another name"), ("old", "over since yesterday"), ("early", "not valid yet, or a clock that is wrong"), ("foreign", "a foreign authority")):
        heard = []
        expect(what, 3, ask(program, speak(tls(cert), b"secret", heard)))
        assert not heard, f"{what}: the question was sent all the same"
    expect("only TLS 1.2", 3, ask(program, speak(tls("good", ssl.TLSVersion.TLSv1_2), b"x")))
    expect("the page of a hotel", 3, ask(program, lambda c: (c.recv(9), c.sendall(b"HTTP/1.1 302 Found\r\n\r\n" * 9), c.recv(9))))
    expect("random bytes", 3, ask(program, lambda c: (c.recv(9), c.sendall(b"\x16\x03\x03\x02\x00" + os.urandom(600)), c.recv(9))))
    expect("nobody says anything", 4, ask(program, lambda c: c.recv(9)))
    code, out, err = ask(program, speak(tls("good"), b"half", cut=True))
    assert out in (b"half", b"") and code in (0, 4), (code, out, err)
    expect("nothing to ask", 2, ask(program, lambda c: c.recv(9), question=b""))
    expect("too much to ask", 2, ask(program, lambda c: c.recv(9), question=b"x" * 20000))
    open(f"{T}/bad.pem", "w").write(open(f"{T}/ca.pem").read().replace("M", "N", 9))
    expect("damaged authorities", 2, ask(program, speak(tls("good"), b"x"), roots="bad"))
    expect("no authorities", 2, ask(program, speak(tls("good"), b"x"), roots="missing"))
    print(n, "cases")


def both():
    open(f"{T}/both.pem", "w").write("# one\n" + open(f"{T}/other.pem").read() + "# two\n" + open(f"{T}/ca.pem").read())
    return True


if __name__ == "__main__":
    assert re.search("ask", sys.argv[1])
    main(os.path.abspath(sys.argv[1]))
