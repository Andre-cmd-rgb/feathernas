# rootfs: the system of featherNAS

One read-only image for the QNAP TS-219P+: Linux 6.18 with everything the NAS needs linked into it. It is
unpacked into RAM at every start, so it does not matter whether it came from a disk or from flash, and
the disks hold nothing but data.

| File | What |
|---|---|
| `build.sh` | builds the root file system (Buildroot, without root rights) |
| `image.sh` | links it into a kernel and makes the one file that U-Boot starts |
| `sign.sh` | makes the signed update file. The key comes from `FEATHER_SIGNING_KEY` |
| `kernel-tree.sh` | unpacks the kernel and applies our patches |
| `versions.sh` | pinned versions and checksums |
| `configs/`, `busybox.config`, `dropbear-options.h`, `package/` | what is in it |
| `overlay/` | our scripts and settings |
| `package/feather-tools/src/` | our two C programs: `board.c` (fan, light, buttons, USB sticks that come, disk sleep, watchdog), and `tool.c` (SMART, partition table, signature check) with `usb.c` (copy of USB sticks) |
| [INTERFACES.md](INTERFACES.md) | names, files and commands that `web/`, `boot/` and the kernel rely on |

## Build
```sh
make image                                  # everything, see the README of the project

W=~/.cache/feathernas                       # the same by hand
web/build.sh                                # the two programs of the web page
rootfs/build.sh                             # root file system
rootfs/kernel-tree.sh $W/linux crypto dataplane shares vpn writes fast  # kernel source with patches. "fixes" is always in
scripts/build-kernel.sh $W/linux            # kernel for the NAS
rootfs/image.sh $W/linux $W/kernel marvell/kirkwood-ts219-6282.dtb      # the image
FEATHER_SIGNING_KEY="$(cat key.pem)" rootfs/sign.sh IMAGE UPDATE "What is new"      # only for updates
```
The head of `build.sh` lists the variables. The important ones: `VERSION`, `UPDATE_URL`, `UPDATE_KEY` (public
keys of the updates) and `FEATHER_SSH_KEY` (a public key that may log in as root; never for published images).
Without it, SSH does not even listen until somebody stores a key.

## Decisions
**Buildroot, not Debian and not a build of our own.** An image of at most 14 MB rules out Debian. Buildroot's long-term
branch 2025.02 is maintained until 2028 and had 21 maintenance releases in 22 months. It pins and checks the hash of
every source and can list known CVEs of exactly our packages (`make pkg-stats`). To take over security fixes: change two
lines in `versions.sh`, build, test.
Its packages that were too old or missing are in `package/`: ksmbd-tools 3.5.7, wsdd2, our own tools. Our changes to ksmbd-tools
are in `patches-ksmbd-tools/`. `patches-ksmbd-tools/test/run.sh` tries them on the PC with the address and the thread sanitizer.

**musl, not glibc.** The whole C library is 0.69 MB, and nothing in the image needs glibc.

**BusyBox init and runit, not systemd.** Debian's `systemd` package alone unpacks to 12.7 MB, our whole root file
system to 6.6 MB. What we need is small: start programs, restart them when they die, stop them in order.
`runsv` does that and is part of BusyBox, which is there anyway.

**Everything in RAM, no overlay, no squashfs.** An unpacked system costs RAM once, but no program ever has to
be read from a disk or decompressed again, so sleeping disks stay asleep. Unused parts can move to the
compressed swap.

**Settings are one small block, stored twice in turn** (`settings`). A power cut while saving costs at most the
last change. Only listed files are kept, so the system cannot drift.

**No sleep timer inside the disks.** `feather-board` sends them to sleep after 20 minutes without any access. The
disks' own timers are ignored by some models and restarted by every SMART query. SMART values are only read
while a disk is awake.

**Mirror halves are never merged after they were used separately.** Each half records whether it ran alone. If
both did, the one used last is started, the other stays untouched and a person decides.

**No connection tracking in the firewall.** It would cost CPU time on every packet. The rules let in new
connections only on the ports in use and only from private addresses.

**IPv4 only.** Saves space in the kernel and half of the attack surface. A home network always has it.

**ksmbd limits.** 1 MB per request and 32 MB in flight per client, because the defaults (4 MB and 512 MB) do not fit
a box with 512 MB. The reasons are next to each value in `overlay/usr/share/feather/ksmbd-global.conf`.

**Own SMART reader** (150 lines) instead of smartmontools, which needs the C++ library.

## Start
`/init` (fan to high, time limit) → `/etc/init.d/start` (settings, firewall, swap) → services in `/etc/sv` → data
disks in the background → `healthy`. SSH and the web page do not wait for the disks.

| If this happens | Then |
|---|---|
| start hangs before the services | restart after 180 s |
| nobody confirms the very first start (page open and front button pressed, see `INTERFACES.md`), or no disk is found | restart after 15 minutes (`boot-ctl`) |
| the start is not confirmed after 25 minutes, for any reason | restart (`start-guard`) |
| system hangs later | the chip's watchdog resets after 20 s |
| a disk of the mirror does not answer | everything else goes on, the page too. The kernel gives up on the disk after some time and the mirror goes on with the other one. The program that feeds the watchdog never waits for a disk (the rule is at the top of `board.c`) |
| no program can be started for 5 minutes | no more feeding, watchdog |
| kernel crash | restart after 10 s. The page says when and why, the last messages are in `/run/feather/last-crash` |
| new version is not healthy after 10 minutes | restart, boot loader takes the old one |
| fan program dies, or no temperature is known | fan goes to high |
| a disk is slow | settings and mirror wait for it, until 40 s after the start of the kernel, longer while the kernel is still working on the connection (at most a minute) |
| a disk is missing | the mirror then starts with the other one |
| a disk comes from another featherNAS | it is left alone, with a message, until somebody chooses it on the page. Only U-Boot, which cannot tell the disks apart, sets its start marker on it, and may start the system on it once |
| the kernel throws a disk out of the mirror, and it is still there | it stays out, also after a restart or a power cut, until somebody replaces it or presses "Try again". A disk that was only pulled out rejoins by itself |
| no disk takes what has to be written | the file system is stopped within seconds: copies fail with "write protected" instead of looking successful, reading goes on. A restart repairs it, and a note says that files may be missing |
| an old file cannot be read any more | a warning, everything else goes on |
| all disks are gone for a moment | the data area is started again, and a note says that files may be missing |
| the file server or the web page hangs | started again after about 40 s, red light until then |
| data disks do not start | everything else runs, red light, message on the page, file server stays off |

## Sizes
The image for the NAS had **5,805,056 bytes** on 25 December 2026 (commit c3768da), less than half of the 14 MB that are there for it. Root file system by
component, in bytes:

| Component | Unpacked | Compressed alone |
|---|---|---|
| C library (musl) | 685,736 | 315,624 |
| BusyBox: init, supervision, shell, DHCP, time | 805,396 | 329,624 |
| ksmbd-tools with the parts of glib and libnl it uses | 446,000 | 106,452 |
| mdadm | 467,752 | 179,180 |
| mke2fs and e2fsck with libraries | 1,020,500 | 352,584 |
| nftables | 811,496 | 227,064 |
| dropbear (SSH) | 256,396 | 99,548 |
| Name discovery (wsdd2, mdnsd) | 60,944 | 21,104 |
| Board daemon and `feather-tool` | 51,976 | 21,328 |
| Web page (`featherd`) | 862,108 | 411,772 |
| Web helper (`feather-ctl`) | 906,804 | 341,612 |
| **Root file system, everything** | **6,583,317** | **2,241,120** |

`build.sh` writes this table for every build to `$OUT/sizes.txt`.

## Tests
`make test` starts the image in an emulator and tests it from outside. How that works, and how to run a single test, is in
[tests/README.md](../tests/README.md).

What the emulator cannot show: the board controller's real answers (temperatures, buttons), the Marvell chips
(SATA, network, crypto, clock, watchdog), disk sleep of real disks, and any speed.
