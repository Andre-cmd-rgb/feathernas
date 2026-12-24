# boot/: how the NAS starts, installer, way back

| Read | About |
|---|---|
| [docs/boot-design.md](docs/boot-design.md) | how a start works, **failure table**, what recovers by itself, prior art |
| [docs/install-plan.md](docs/install-plan.md) | the install step by step, and back to a plain QNAP |
| [docs/live-checks.md](docs/live-checks.md) | commands to run on the NAS before the install |
| [docs/watchdogs.md](docs/watchdogs.md) | PIC, chip watchdog, crash restart, kernel messages without a serial console |
| [docs/qts.md](docs/qts.md) | QTS as rescue system, what it does to disks it does not know |
| [docs/stage2-flash.md](docs/stage2-flash.md) | the system in flash: design and risks, no code |

| File | Runs on | Does |
|---|---|---|
| `layout.conf` | everywhere | the one place for all numbers |
| `pc/mkimage.py` | PC | makes and checks the image that U-Boot starts |
| `pc/mkenv.py` | PC | makes the new U-Boot settings from your backup |
| `pc/bundle.sh` | PC | collects everything for the NAS in one directory |
| `qts/preflight.sh` | NAS, QTS | checks that this is the expected NAS. Only reads |
| `qts/write-boot-area.sh` | NAS, QTS | puts the image on the disks |
| `qts/arm.sh` | NAS, QTS | decides what the next start does |
| `qts/write-uboot-env.sh` | NAS, QTS | **the one flash write** (mtd4), with rollback |
| `qts/uninstall.sh` | NAS, QTS | restores the original settings |
| `boot-ctl` | our image | confirms a start, updates, rescue. Made by `pc/join.sh` from `image/boot-ctl.in` and `common/area.sh` |
| `image/rescue-once` | our image | next start is QNAP's system, once |
| `image/start-guard` | our image | last safety net: restarts a start that is not confirmed after 25 minutes, whatever else has failed |

Safety in code: only `flash_put` in `qts/lib.sh` writes flash, with mtd4 fixed in the command itself, and only
a complete block with a good checksum. Only `disk_put` in `common/area.sh` writes disks, only in the two bays
and only inside the boot area. A test fails if a second place appears. The QTS scripts write nothing
without `--write`; `boot-ctl -n ...` is the dry run there.

## What an image has to do
- uImage from `pc/mkimage.py`: load address and entry `0x02000000`, whole sectors, 14 MB at most (11 MB for stage 2).
- `ORION_WATCHDOG=y`, `WATCHDOG_HANDLE_BOOT_ENABLED=y`. The driver must run within 21 s, see `docs/watchdogs.md` for
  the time budget, and a program must open `/dev/watchdog0` within 2 minutes.
- Files: `boot/boot-ctl`, `boot/image/rescue-once` and `boot/image/start-guard` to `/usr/lib/feather/`, `boot/layout.conf`
  next to them. The first start script runs `/usr/lib/feather/start-guard &`, as early as possible.
- Call `boot-ctl good` at **every** good start, only after network, SSH and web page have worked for a while.
  Restart a trial start (`boot-ctl state`: `trial=1`) that is not good after 10 minutes.
- **The very first start** cannot confirm itself: `boot-ctl good` fails on purpose and restarts the box after 15
  minutes unless somebody says `boot-ctl good first` by hand. It also fails and restarts if the disk that the
  system came from cannot be found. Such a failure is neither an alert nor "healthy".
- A script that asks `boot-ctl state` must treat **only** `trial=0` as confirmed. No answer means trial.
- Disks: `boot-ctl bays` prints `PORT DISK` for the two bays. Disk names and "ATA" as vendor also fit eSATA
  disks, so nothing may use those to decide what to erase.
- Partitioning a disk must leave sectors 1966080 to 2097151 alone. Then `boot-ctl disk sdX`.
- BusyBox needs: awk, cat, cut, dd, gzip, hexdump, ls, md5sum, mkdir, rm,
  sed, setsid, sh, sleep, sort, sync, tail,
  timeout, touch, tr.

Command line from U-Boot: `console=ttyS0,115200 feather.slot=a feather.disk=0 feather.settings=disk panic=10
watchdog.open_timeout=120`. `feather.disk` is the controller port, 0 or 1.

## Tests
As root in the `nas-build` WSL distro (`python3-unicorn`, `gcc`, `qemu-user-static`, a static BusyBox):

| Test | What is real in it |
|---|---|
| `tests/test_uboot.py` | the NAS's own U-Boot machine code runs our script. Needs the owner's `mtd0.bin` |
| `tests/test_qts.py` | the scripts under QTS's own shell and BusyBox 1.01 (public firmware), real block devices, U-Boot code for every start, a power cut at every write. `native`: with the PC's BusyBox, for the long run |
| `tests/test_image.py` | `boot-ctl` and U-Boot code together: scenarios, a power cut at every write, random "lives" |

```sh
export FEATHER_UBOOT=.../mtd0.bin FEATHER_QTS_ROOT=.../unpacked-initrd FEATHER_BUSYBOX=.../busybox-static
python3 test_uboot.py [quick]; python3 test_qts.py [quick] [native]; python3 test_image.py [SEED STEPS]
```
Not covered by any test: the disk controller, the memory chips and the watchdog registers of the real
board, and the kernel itself.
