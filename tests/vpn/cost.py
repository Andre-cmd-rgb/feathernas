#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""What the tunnel costs, and whether file copies suffer from it. Same machines as leaks.py.

    cost.py IMAGE PLAIN WORLD PART WORK      PLAIN: the same without kernel/patches/vpn

The clock of the emulated NAS is tied to its instructions (one per nanosecond), so all times here are numbers of instructions. While it
waits, its clock goes on like that of this computer (sleep=on). Without that it jumps ahead, and a copy seems to be faster the more the NAS has to do.
That says something about relations, and nothing about the speed of the real NAS: there, an instruction can take one cycle or, when it
waits for the memory, a hundred."""
import os
import sys
import threading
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

    def received(self):
        return int(self.n.sh("inroom cat /sys/class/net/wg0/statistics/rx_bytes 2> /dev/null || inroom cat /proc/net/dev | sed -n 's/.*wg0: *\\([0-9]*\\).*/\\1/p'"))

    def copy(self, path, mb):
        r = self.n.smb(f"put {path}", seconds=1500)
        T.check(self.n.code == 0, r)
        return mb


def one(name, image, world, part, work, size=24):
    """-> how many times as long a copy takes with a download next to it"""
    c = Cost(image, world, part, work)
    try:
        c.first()
        c.set_up("r1")
        c.until("up", 300)
        c.n.sh("sync")
        c.n.kill()
        c.begin(more=["-icount", "shift=0,sleep=on"])
        c.up()
        c.until("up", 900)
        c.world.talk(py=f"open('/run/send.py', 'w').write({SEND!r})")
        c.world.talk(py="subprocess.Popen('ip netns exec partner python3 /run/send.py 0.0.0.0', shell=True).pid")
        time.sleep(3)
        for what, tunnel in (("without the tunnel", False), ("through the tunnel", True)):
            t, busy, _ = c.spent(lambda: c.stream(20, tunnel))
            T.note(f"{name}: 20 MB received {what}", f"{busy / 20 * 1000:.0f} million instructions per MB, {t:.1f} s of its clock")
        T.rnd_file(os.path.join(c.n.work, "big"), size * MB, 3)
        alone, busy = [], []
        for _ in range(3):
            t, b, _ = c.spent(lambda: c.copy("big", size))
            alone.append(t)
            busy.append(b)
        T.note(f"{name}: {size} MB copied to the NAS, nothing else", ", ".join(f"{t:.1f} s of its clock, {b / t * 100:.0f} % of it at work" for t, b in zip(alone, busy)))
        c.stream(4000, True, wait=False)
        time.sleep(20)
        T.note(f"{name}: priority of the encryption", c.n.ssh("cat /sys/devices/virtual/workqueue/wg-crypt-wg0/nice 2> /dev/null || echo cannot be chosen"))
        both = []
        for _ in range(3):
            a = c.received()
            t = c.spent(lambda: c.copy("big", size))[0]
            both.append((t, (c.received() - a) / MB / size))
        T.note(f"{name}: the same next to a download through the tunnel", ", ".join(f"{t:.1f} s and {got:.2f} MB of the download for each MB copied" for t, got in both))
        return sorted(t for t, _ in both)[1] / sorted(alone)[1]
    finally:
        c.stop()


def main(image, plain, world, part, work):
    leaks.emu.SLOW = 6
    r = {}

    def go(name, i):
        r[name] = one(name, i, world, part, os.path.join(work, name.replace(" ", "-")))
    all_of_them = [threading.Thread(target=go, args=x) for x in (("with the patch", image), ("without the patch", plain))]
    for t in all_of_them:
        t.start()
        time.sleep(2)
    for t in all_of_them:
        t.join()
    print("\n".join(f"{name}: a copy next to a download takes {x:.2f} times as long" for name, x in sorted(r.items())))
    return len(r) != 2


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
