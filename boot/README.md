# boot/: how the NAS starts, the installer, restoring the backup

**To install, read the [installation guide](../docs/install.md)** and run nothing from here by itself: the order of the scripts matters, and one
of them writes to the flash memory. This page is for people who change something here.

| Read | About |
|---|---|
| [Installation](../docs/install.md) | step by step, and restoring the backup |
| [boot-design.md](docs/boot-design.md) | how a start works, **failure table**, what recovers by itself, prior art |
| [watchdogs.md](docs/watchdogs.md) | what restarts a system that hangs, kernel messages without a serial console |
| [qts.md](docs/qts.md) | QTS, QNAP's system: how it behaves while it is still there, what it does to disks that it does not know |
| [stage2-flash.md](docs/stage2-flash.md) | **stage 2, the last step of the installation**: featherNAS in the flash memory, twice, in the place of QTS. No real NAS has done it yet |

| File | Runs on | Does |
|---|---|---|
| `layout.conf` | everywhere | the one place for all numbers |
| `pc/mkimage.py` | PC | makes and checks the image that U-Boot starts |
| `pc/mkenv.py` | PC | makes the new U-Boot settings from a backup of the old ones |
| `pc/mkflash.py` | PC | stage 2: U-Boot settings for two copies in the flash memory, and the files for the reset button. Only files |
| `pc/bundle.sh` | PC | collects everything for the NAS in one folder |
| `pc/join.sh` | PC | makes `boot-ctl` and `flash-ctl` from `image/*.in` and `common/`, and `uboot-flash.txt`. `make check` sees if it was forgotten |
| `common/area.sh` | QTS, featherNAS | everything that reads or writes the boot area on the disks |
| `common/flash.sh` | featherNAS | stage 2: everything that reads or writes the two copies in the flash memory |
| `common/setup.sh` | featherNAS | stage 2: the installation in the flash memory and the way back |
| `uboot-flash.txt` | featherNAS | stage 2: our variables in U-Boot's settings |
| `qts/preflight.sh` | QTS | checks that this is the expected NAS. Only reads |
| `qts/write-boot-area.sh` | QTS | puts the image on the disks |
| `qts/arm.sh` | QTS | decides what the next start does. `pause`: QTS once more on an installed NAS |
| `qts/write-uboot-env.sh` | QTS | **the one flash write** (mtd4), with rollback. Also exchanges our settings for a newer or older version of them |
| `qts/uninstall.sh` | QTS | puts the original settings back |
| `boot-ctl` | featherNAS | confirms a start, updates, rescue, a second copy of the only version. Never change it by hand, see `pc/join.sh` |
| `flash-ctl` | featherNAS | stage 2: the same as `boot-ctl` for the two copies in the flash memory, their installation and the way back |
| `image/rescue-once` | featherNAS | the next start is QTS, once. Refused after stage 2 |
| `image/start-guard` | featherNAS | last safety net: restarts a start that is not confirmed after 25 minutes, whatever else has failed |

Under QTS only `flash_put` in `qts/lib.sh` writes to the flash memory, with mtd4 fixed in the command itself, and only a complete
block with a good checksum. In our own system it is `flash_put` in `common/flash.sh`, never U-Boot itself, and U-Boot's settings only during the
installation. The script `settings` of the image writes its own two blocks, once our system is installed there. `tests/test_setup.py` looks for
other places. Only `disk_put` in `common/area.sh` writes to disks, only in the two bays and only inside the
boot area. A test fails if a second place appears. The QTS scripts write nothing without `--write`; `boot-ctl -n ...` is
the dry run there.

## What an image has to do
`rootfs/` does all of this. It matters if you change something there, or build another system for this start.

- Be a uImage from `pc/mkimage.py`: load address and entry point `0x02000000`, whole sectors, 14 MB at most. More than 6,815,744 bytes
  do not fit into the flash memory twice (stage 2), and our build refuses that.
- Have `ORION_WATCHDOG=y` and `WATCHDOG_HANDLE_BOOT_ENABLED=y` in its kernel. The driver must run within 21 s, see
  [watchdogs.md](docs/watchdogs.md#the-chips-own-watchdog), and a program must open `/dev/watchdog0` within 2 minutes.
- Have `boot-ctl`, `flash-ctl`, `uboot-flash.txt`, `image/rescue-once`, `image/start-guard` and `layout.conf` in `/usr/lib/feather/`. The first start script
  runs `/usr/lib/feather/start-guard &`, as early as possible.
- Call `boot-ctl good` at **every** good start, only after network, SSH and web page have worked for a while. Restart a
  trial start (`boot-ctl state`: `trial=1`) that is not good after 10 minutes.
- Expect that **the very first start** cannot confirm itself: `boot-ctl good` fails on purpose and restarts the box after 15
  minutes unless `boot-ctl good first` is called. The image does that when a person has opened the page and pressed the button
  on the front, or somebody does it by hand. It also fails and restarts if the disk that the system came
  from cannot be found. Such a failure is neither an alert nor "healthy".
- Expect that `boot-ctl good` goes on in the background: a minute later it may copy the version into an
  [empty second slot](docs/boot-design.md#the-second-copy). If a damaged one is there, it writes one sentence to
  `/run/feather/notes/spare`. If a disk in use has no copy of the system at all, it tries again, and says so in
  `/run/feather/notes/start` if that fails.
- Take **only** `trial=0` from `boot-ctl state` as confirmed. No answer means trial.
- Find the disks with `boot-ctl bays`: `PORT DISK` for the two bays. Names of disks and "ATA" as vendor also fit eSATA
  disks, so nothing may use those to decide what to erase.
- Write a line `DISK NUMBER` to `/run/feather/silent`, before the first call of `boot-ctl`, for every disk that is there but
  answers no read (NUMBER is `/sys/block/DISK/diskseq`). `boot-ctl` then neither reads nor writes it, as if it were
  absent. Only `bays` still lists it. No file means no such disk.
- Leave sectors 1966080 to 2097151 alone when it divides a disk, and then call `boot-ctl disk sdX`.
- Have these BusyBox programs: awk, cat, cut, dd, flock, grep, gzip, hexdump, ls, md5sum, mkdir, mv, renice, rm, sed, setsid,
  sh, sleep, sort, sync, tail, timeout, touch, tr. And blockdev, for `boot-ctl` only. `flash-ctl` also needs cmp, cp, devmem, head, printf, sha256sum, wc. `sync` must take the name of a disk.

The command line from U-Boot: `console=ttyS0,115200 feather.slot=a feather.disk=0 feather.settings=disk panic=10
watchdog.open_timeout=120`. `feather.disk` is the port of the disk controller, 0 or 1.

## Tests
`make check` runs `tests/test_pc.py`: the Python tools and the bundle with made-up data. And, with BusyBox and a file that behaves like the chip,
`tests/test_copies.py` (updates and random lives in the flash memory) and `tests/test_setup.py` (its installation and the way back). What
starts is said by `tests/flash_model.py`, which `tests/test_flash.py` compares with the real U-Boot. The other three need root and
files that cannot be in this repository. They come from the backup of your own TS-219P+
([how to make it](../docs/install.md#2-save-the-flash-memory)):

| Test | What is real in it | Needs |
|---|---|---|
| `tests/test_uboot.py` | the NAS's own U-Boot runs our settings, as machine code | `FEATHER_UBOOT` |
| `tests/test_qts.py` | the QTS scripts, with QTS's own shell and BusyBox 1.01, on real block devices. U-Boot code for every start, a power cut at every write. `native`: with the PC's BusyBox, ten times faster | `FEATHER_UBOOT`, `FEATHER_QTS_ROOT`, `FEATHER_BUSYBOX` for `native` |
| `tests/test_image.py` | `boot-ctl` and U-Boot code together: scenarios, a power cut at every write, random "lives" | `FEATHER_UBOOT`, `FEATHER_BUSYBOX` |

**Without these files** the most important part still runs, with an imitation of U-Boot in Python (`tests/uboot_model.py`). It
follows the text of our settings, command by command, by the rules that were read in the real code:

```sh
python3 boot/tests/test_uboot.py                  # every order of starts, disk faults, power cuts. No root needed
sudo python3 boot/tests/test_image.py model       # the real boot-ctl with it, and random lives
sudo python3 boot/tests/test_qts.py native        # the QTS scripts, with this PC's BusyBox and a made-up QTS
```

They cannot show whether the real U-Boot understands a line. So the tests with the real files come before a release that changes
`boot/`, and before anybody writes new settings to a NAS. On GitHub the workflow **Real start program** runs them, with the files from QNAP's
public recovery CD. On your PC, with your own backup:

```sh
sudo apt-get install python3-unicorn gcc e2fsprogs qemu-user-static busybox-static
gunzip -c ~/nas-backup/mtd2.bin 2> /dev/null > ~/qts.img       # QTS's first RAM disk, an ext2 file system
mkdir ~/qts && sudo debugfs -R "rdump / $HOME/qts" ~/qts.img

export FEATHER_UBOOT=~/nas-backup/mtd0.bin FEATHER_QTS_ROOT=~/qts FEATHER_BUSYBOX=/bin/busybox
cd boot/tests
sudo -E ./test_uboot.py quick
sudo -E ./test_qts.py quick
sudo -E ./test_image.py
```

They work in `~/.cache/feathernas/boot-*`, or in `FEATHER_WORK`. Without `quick` they take much longer. `test_image.py SEED STEPS` repeats or extends a random life. The tests know one exact
build of U-Boot by its checksum and stop if yours is another one. They have run with the RAM disk of QNAP's public firmware
4.3.3 for this model (`initrd.boot` in it). The one in `mtd2.bin` has the same form, but nobody has used it here yet.

No test covers the disk controller, the memory chips and the watchdog registers of the real board, nor the kernel itself.
