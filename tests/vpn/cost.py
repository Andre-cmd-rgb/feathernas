#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What the tunnel costs, and whether file copies suffer from it. Same machines as leaks.py.

    cost.py IMAGE WORLD PART WORK

The clock of the emulated NAS is tied to its instructions (one per nanosecond), so all times here are numbers of instructions.
That says something about relations, and nothing about the speed of the real NAS: there, an instruction can take one cycle or, when it
waits for the memory, a hundred."""
import os
import sys
import time

import leaks
import tests as T

MB = 1 << 20
SEND = ("import os, socket, sys; s = socket.create_server((sys.argv[1], 7007)); z = bytes(1 << 16)\n"
        "while True:\n    c, _ = s.accept()\n    n = int(c.recv(20)) << 20\n    try:\n        while n > 0: n -= c.send(z[:min(n, len(z))])\n    except OSError: pass\n    c.close()\n")


class Cost(leaks.Lab):
    def clock(self):
        """Seconds of the NAS, and how the processor has spent them: programs, their work in the kernel, low priority, interrupts"""
        up, stat = self.n.sh("cut -d' ' -f1 /proc/uptime; head -n 1 /proc/stat").splitlines()
        v = [int(x) / 100 for x in stat.split()[1:9]]
        return float(up), v[0] + v[2] + v[5] + v[6] + v[1], v[1]

    def spent(self, f):
        a = self.clock()
        r = f()
        b = self.clock()
        return b[0] - a[0], b[1] - a[1], r

    def stream(self, mb, tunnel, wait=True):
        room = "inroom " if tunnel else ""
        cmd = f"echo {mb} | {room}nc {self.world.py('PARTNER')} 7007 > /dev/null"
        return self.n.sh(cmd, seconds=1500) if wait else self.n.sh(f"({cmd}) > /dev/null 2>&1 &")

    def priority(self, nice):
        self.n.sh(f"echo {nice} > /sys/devices/virtual/workqueue/wg-crypt-wg0/nice; for p in /proc/[0-9]*; do case $(cat $p/comm 2> /dev/null) in napi/wg0-*) renice -n {nice} -p ${{p#/proc/}};; esac; done; true")

    def received(self):
        return int(self.n.sh("inroom cat /sys/class/net/wg0/statistics/rx_bytes 2> /dev/null || inroom cat /proc/net/dev | sed -n 's/.*wg0: *\\([0-9]*\\).*/\\1/p'"))

    def copy(self, path, mb):
        r = self.n.smb(f"put {path}", seconds=1500)
        T.check(self.n.code == 0, r)
        return mb


def main(image, world, part, work):
    leaks.emu.SLOW = 6
    c = Cost(image, world, part, work)
    try:
        c.first()
        c.set_up("r1")
        c.until("up", 300)
        c.n.sh("sync")
        c.n.kill()
        c.start(more=["-icount", "shift=0,sleep=off"])
        c.up()
        c.load_part()
        c.until("up", 900)
        c.world.talk(py=f"open('/run/send.py', 'w').write({SEND!r})")
        c.world.talk(py="subprocess.Popen('ip netns exec partner python3 /run/send.py 0.0.0.0', shell=True).pid")
        time.sleep(3)
        for what, tunnel in (("without the tunnel", False), ("through the tunnel", True)):
            t, busy, _ = c.spent(lambda: c.stream(40, tunnel))
            T.note(f"40 MB received {what}", f"{busy / 40 * 1000:.0f} million instructions per MB, {t:.0f} s of its clock")
        size = 48
        path = os.path.join(c.n.work, "big")
        T.rnd_file(path, size * MB, 3)
        t0, busy, _ = c.spent(lambda: c.copy("big", size))
        T.note(f"{size} MB copied to the NAS, nothing else", f"{t0:.1f} s of its clock, busy {busy:.1f} s")
        for nice in (0, 19):
            c.stream(4000, True, wait=False)
            time.sleep(20)
            c.priority(nice)
            a = c.received()
            t, busy, _ = c.spent(lambda: c.copy("big", size))
            got = (c.received() - a) / MB
            T.note(f"the same with a download through the tunnel, priority {nice}", f"{t:.1f} s, {t / t0:.2f} times as long; the download got {got:.0f} MB, {got / size:.2f} for each MB copied")
            c.n.ssh("killall nc")
            time.sleep(10)
    finally:
        if c.n:
            c.n.kill()
        c.world.proc.kill()


if __name__ == "__main__":
    main(*sys.argv[1:])
