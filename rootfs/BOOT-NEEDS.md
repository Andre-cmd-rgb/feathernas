# Contract between rootfs/ and boot/ (version 5, 24 Dec, as built and tested)

I follow `boot/layout.conf`: the raw 64 MB area at its fixed place on the disk, header, flags, two
slots, two settings blocks. The file is packed into the image as `/usr/lib/feather/layout.conf`.

## The image
`rootfs/image.sh` links the root file system **into** the kernel, adds the DTB and wraps it as one legacy
uImage with load and entry address `IMAGE_LOAD` from `layout.conf` and the name `feathernas-<version>`:
one file, one checksum, one `bootm`, no `root=`, no initrd address. It does not care where it came from.
**Size goal: under 6.9 MB**, so that two copies fit into the 14 MB flash (mtd1 to mtd3) in stage 2 and
"the old one stays until the new one works" stays true there.
`rootfs/sign.sh` puts the 512 byte signed header in front for distribution; slots hold only the uImage.

## Kernel command line words
| Word | Meaning |
|---|---|
| `feather.slot=a` or `b`, `feather.disk=0` or `1` | which copy was started, and from which bay |
| `feather.settings=disk` | stage 1: settings blocks in the boot area of every disk that has the header |
| `feather.settings=mtd:<name>` | stage 2: settings in this flash partition: 64 KB at offset 0 and 64 KB at its middle |
| `feather.pic=/dev/ttyS1` | only needed in the emulator |

## Settings block (64 KB)
512 bytes `FEATHER1 <number> <bytes> <sha256> <mark>\n` padded with zeros, then a gzip tar of at most 65024 bytes.
Odd numbers go to `SETTINGS_1`, even ones to `SETTINGS_0`; the highest valid number with our mark wins. `mark`: the first 32 hex
digits of the SHA-256 of `featherNAS settings <address of the network port>\n`. Versions up to 2026.12.24.4 write none. A way in for a new box is built into the
image with `FEATHER_SSH_KEY`; no settings block has to be prepared.

## Disks of another featherNAS
My script `settings` judges every disk and writes `/run/feather/foreign` (see INTERFACES.md). `boot-ctl` reads it:
`good`, `write` and `try` leave out a disk that is `foreign` or not judged yet, after waiting for the judgement for at most 60 s in all;
`state`, `rescue` and `disk` leave out only what is known to be `foreign`. `write` also leaves out `borrowed` ones.
What nobody can prevent: U-Boot does not know this file, so it marks an image on such a disk as tried, and may start it once.

## Data disks
`disks setup` writes an MBR with partition 1 = the boot area (type `da`, at `AREA_LBA`) and partition 2 = data
(from `AREA_LBA + AREA_SECTORS`). It never writes inside the area. A disk without the header is given to
`boot-ctl disk sdX` afterwards.

## What I call: `boot/boot-ctl`, installed as `/usr/lib/feather/boot-ctl`
| Call | Does |
|---|---|
| `boot-ctl write a FILE` | puts a checked uImage into slot a on all disks and reads it back. Refuses the running slot |
| `boot-ctl try b` | next start: b as first choice, the running one as second |
| `boot-ctl good` | this start is confirmed: the running slot is armed again and is the first choice |
| `boot-ctl state` | one line: `default=a next=a trial=0 failed=0 other=2026.11.30`. `trial=1`: started, not confirmed. `failed=1`: the last update did not come up and this is the old version. `other`: version in the other slot |
| `boot-ctl disk sdb` | copies the whole boot area to a disk that has none |

`boot-ctl`, `image/start-guard`, `image/rescue-once` and `layout.conf` are copied into `/usr/lib/feather/` by the build. The
tests check that the files in the image are exactly those in `boot/`. `boot-ctl bays` is the only source for which disks
`disks` and `settings` may use.

## Order of events in a start
1. The kernel unpacks the image. `/init`: fan high, the PIC's own watchdog off (`0x67`, as Debian's qcontrol
   does on the TS-219P II). The kernel keeps feeding the chip's watchdog that U-Boot has armed. A time limit
   of 180 s restarts the box if the start gets stuck. `feather-board` then opens the watchdog (20 s) and
   nothing ever switches it off again: at a shutdown the next program takes it over, and the restart itself
   has the last 20 s.
2. Settings loaded, services started. SSH and web page come up **with or without disks**.
3. If the settings name a data area, it is started (with one disk if the other is missing).
4. When SSH (if there is a key), the web page and the network work, and the file server if there is a data
   area, for 30 s in a row: `boot-ctl good`, then `/run/feather/healthy`. On the very first start `good`
   refuses: no alert, the light keeps blinking green, and `healthy` appears after `boot-ctl good first`.
5. Not healthy after 10 minutes on a **trial** start: restart, which gets the old version.
   Kernel crash: restart after 10 s. Hang: the watchdog resets.

## Kernel options
Needed: `RD_XZ` (only for a separate initrd), `BLK_DEV_INITRD`, `KERNEL_XZ`, `TMPFS`, `TMPFS_XATTR`, `DEVTMPFS`,
`INPUT_EVDEV`, `MAGIC_SYSRQ`, `RTC_HCTOSYS`, `RTC_SYSTOHC`, `WATCHDOG_HANDLE_BOOT_ENABLED`, `IP_MULTICAST`,
`PSTORE_CONSOLE`, `NF_TABLES`, `NF_TABLES_IPV4` (the rules are in `table ip`), `MD_RAID0`, `MD_RAID1`, `MTD_BLOCK` (settings in stage 2).
For USB sticks: `USB_STORAGE`, `VFAT_FS`, `EXFAT_FS`, `NTFS3_FS`, `NLS_UTF8`, `NLS_CODEPAGE_437`, `NLS_ISO8859_1`.
Please build in (`=y`): `SMB_SERVER`, `ZRAM`, `NF_TABLES`, the USB file systems and the crypto they need. Modules
also work (`KERNEL_OUT` for `build.sh`) but cost more space.
No longer needed by the userland: `CGROUPS`, `MEMCG`, `AUTOFS_FS`, `NAMESPACES`, `FHANDLE`, `IPV6` (the NAS uses
IPv4 only), `NF_CONNTRACK`, `NFT_CT`, `NFSD`, `XFS_FS`, `IKCONFIG`, `HWMON` drivers other than the thermal sensor.
