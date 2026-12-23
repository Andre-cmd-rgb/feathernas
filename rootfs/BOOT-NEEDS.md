# Contract between rootfs/ and boot/ (version 3, 24 Dec)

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
| `feather.slot=a` or `b` | which copy was started. Needed for updates |
| `feather.settings=disk` | stage 1: settings blocks in the boot area of every disk that has the header |
| `feather.settings=mtd:<name>` | stage 2: settings in this flash partition: 64 KB at offset 0 and 64 KB at its middle |
| `feather.pic=/dev/ttyS1` | only needed in the emulator |

## Settings block (64 KB)
512 bytes `FEATHER1 <number> <bytes> <sha256>\n` padded with zeros, then a gzip tar of at most 65024 bytes.
Odd numbers go to `SETTINGS_1`, even ones to `SETTINGS_0`; the highest valid number wins. To seed a new
box with an SSH key, write such a block with number 1 that holds `root/.ssh/authorized_keys`:
`tests/make-settings.sh` does it.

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

Until yours exists the tests use `tests/boot-ctl`, a small version of the same with your flag words.

## Order of events in a start
1. The kernel unpacks the image. `/init`: fan high, the PIC's own watchdog off (`0x67`, as Debian's qcontrol
   does on the TS-219P II), chip watchdog on (20 s; the chip's limit is 21 s).
2. Settings loaded, services started. SSH and web page come up **with or without disks**.
3. If the settings name a data area, it is started (with one disk if the other is missing).
4. When SSH (if there is a key), the web page and the network work, and the file server if there is a data
   area, for 30 s in a row: `boot-ctl good`, then `/run/feather/healthy`.
5. Not healthy after 10 minutes on a **trial** start: restart, which gets the old version.
   Kernel crash: restart after 10 s. Hang: the watchdog resets.

## Kernel options
Needed: `RD_XZ` (only for a separate initrd), `BLK_DEV_INITRD`, `KERNEL_XZ`, `TMPFS`, `TMPFS_XATTR`, `DEVTMPFS`,
`INPUT_EVDEV`, `MAGIC_SYSRQ`, `RTC_HCTOSYS`, `RTC_SYSTOHC`, `WATCHDOG_HANDLE_BOOT_ENABLED`, `IP_MULTICAST`,
`PSTORE_CONSOLE`, `NF_TABLES`, `NF_TABLES_INET`, `MD_RAID0`, `MD_RAID1`, `MTD_BLOCK` (settings in stage 2).
For USB sticks: `USB_STORAGE`, `VFAT_FS`, `EXFAT_FS`, `NTFS3_FS`, `NLS_UTF8`, `NLS_CODEPAGE_437`, `NLS_ISO8859_1`.
Please build in (`=y`): `SMB_SERVER`, `ZRAM`, `NF_TABLES`, the USB file systems and the crypto they need. Modules
also work (`KERNEL_OUT` for `build.sh`) but cost more space.
No longer needed by the userland: `CGROUPS`, `MEMCG`, `AUTOFS_FS`, `NAMESPACES`, `FHANDLE`, `IPV6` (the NAS uses
IPv4 only), `NF_CONNTRACK`, `NFT_CT`, `NFSD`, `XFS_FS`, `IKCONFIG`, `HWMON` drivers other than the thermal sensor.
