#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Starts only the second computer of the leak test and looks whether everybody in it is there: try_world.py WORLD WORK"""
import os
import sys
import time

import leaks

os.makedirs(sys.argv[2], exist_ok=True)
t = time.time()
w = leaks.World(sys.argv[1], sys.argv[2])
print(f"ready after {time.time() - t:.0f} s")
try:
    for what in ("ip netns list | sort | tr '\n' ' '", "for r in r1 r2 r3; do ip netns exec $r wg show wg0; done", "ip -n router -br addr", "ps ax -o args | grep -E '[d]nsmasq|[t]ransmission'",
                 # A PC at home: names at the router, the internet through its address
                 "ip netns exec pc python3 -c \"import socket, struct; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(5); "
                 r"s.sendto(b'\0\1\1\0\0\1' + bytes(6) + b'\7tracker\x08leaktest\7example\0\0\1\0\1', ('192.168.77.1', 53)); "
                 "print(s.recv(500)[-4:])\"",
                 "ip netns exec pc python3 -c \"import urllib.request; print(urllib.request.urlopen('http://198.51.100.50:6969/announce?x=1', timeout=9).read())\"",
                 "ip netns exec pc python3 -c \"import ssl, urllib.request; c = ssl.create_default_context(cafile='/tls/ca.pem'); c.check_hostname = False; "
                 "print(urllib.request.urlopen('https://198.51.100.70/json', timeout=9, context=c).read())\"",
                 "cat /log/names /log/tracker /log/check /log/partner.txt | tail -12", "free -m | head -2"):
        try:
            print("$", what[:70], "\n" + str(w.sh(what)))
        except Exception as e:
            print("$", what[:70], "\nFAILED", str(e)[-600:])
    for what in ("customer()", "files(0, 'r1', 'r2')", "CUSTOMERS", "NAS"):
        print(">", what, "\n" + str(w.py(what)))
    # A client of the VPN inside of this computer: does the provider work at all?
    print(w.sh("ip netns add c; ip -n c link set lo up; ip -n c link add wg9 type wireguard; ip link add c0 type veth peer name wan netns c; ip link set c0 master net up; ip -n c link set wan up; "
               "ip -n c addr add 198.51.100.99/32 dev wan; ip -n c route add 198.51.100.11 dev wan src 198.51.100.99; echo '%s' > /tmp/k; ip netns exec c wg set wg9 private-key /tmp/k peer %s allowed-ips 0.0.0.0/0 endpoint 198.51.100.11:51820; "
               "ip -n c addr add %s/32 dev wg9; ip -n c link set wg9 mtu 1380 up; ip -n c route add default dev wg9; "
               "ip netns exec c python3 -c \"import urllib.request; print(urllib.request.urlopen('http://198.51.100.50:6969/announce?x=2', timeout=15).read()[:40])\"; tail -n 1 /log/tracker"
               % (w.py("CUSTOMERS[0]['key']"), w.py("public('r1')"), w.py("CUSTOMERS[0]['address']"))))
finally:
    print(w.console()[-1500:])
    w.proc.kill()
