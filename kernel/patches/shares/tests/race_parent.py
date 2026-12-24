#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""marc deletes a file and then its folder, while anna is just opening the file.

The delete moves the file out of the folder, so the folder can be gone while anna's request still looks at it.
Without patches 8 and 9 the kernel reads freed memory then. The moment is far too short to hit, so this needs a
kernel with race_parent.diff on top, which makes it long (never for the NAS)."""

import sys
import threading
import time

from smbtest import *


def main():
    srv("dmesg -C")
    m, a = Client("marc", timeout=10), Client("anna", dialect=0x300, timeout=10)
    m.tree("Files")
    a.tree("Files")
    for _ in range(4):
        srv(f"rm -rf '/srv/ext4/Files/{BIN}/r' /srv/ext4/Files/r")
        m.mkdir("Files", "r")
        m.write("Files", "r/race", b"x")

        def delete():
            m.delete("Files", "r/race")
            m.delete("Files", "r", False, DIRECTORY)

        t = threading.Thread(target=delete, daemon=True)
        start = time.time()
        t.start()
        time.sleep(0.3)
        try:
            a.close_folder(a.lease_folder("Files", "r/race", 3, NOT_DIRECTORY))
        except SmbError as e:
            print("   opening:", e.name)
        except Exception as e:  # the server has crashed
            print("   no answer:", type(e).__name__)
            break
        t.join()
        if time.time() - start < 0.7:
            print("This kernel does not have race_parent.diff")
            return 1
    problems = kernel_problems()
    print("\n".join(["Race test FAILED"] + problems[:10]) if problems else "Race test passed")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
