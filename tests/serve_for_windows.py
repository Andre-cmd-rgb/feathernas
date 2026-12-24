#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Starts the emulated NAS with a mirror and a share, for a real Windows 11 as the client.

  in WSL:      tests/serve_for_windows.py IMAGE [WORK]        prints the port and waits
  in Windows:  powershell -ExecutionPolicy Bypass -File bench/crypto/model/Test-Windows.ps1 -Port PORT -Stop

Ends when the client writes a file "stop" into the share, or after 15 minutes. The port is open on this
computer only. Windows keeps no connection and no setting.
"""
import sys
import time

import tests

s = tests.Suite(open(sys.argv[1], "rb").read(), sys.argv[2] if len(sys.argv) > 2 else "/tmp/feather-windows")
n = s.mirror()
n.sh("mkdir /srv/data/share; chown feather-files:feather-files /srv/data/share; chmod 2775 /srv/data/share; "
     "printf '\\n[share]\\n\\tpath = /srv/data/share\\n\\tread only = no\\n\\tvalid users = tester\\n' >> /etc/ksmbd/ksmbd.conf; "
     "ksmbd.adduser --add --password=secret tester; ksmbd.control --reload")
print(f"ready, port {n.ports[445]}", flush=True)
end = time.time() + 900
while time.time() < end and n.ssh("ls /srv/data/share/stop") == "":
    time.sleep(3)
print(n.ssh("dmesg | grep -i 'ksmbd\\|signature' | tail -20"))
n.ssh("poweroff")
n.ended()
print("ended")
