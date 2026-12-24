# featherNAS design (working name)

Modern Linux for the QNAP TS-219P+ (Marvell 88F6282, ARMv5TE 1.6 GHz, 512 MB RAM, 2x SATA, 1 GbE).

## Rules
1. Never write mtd0 to mtd3 (U-Boot and the QNAP system). They are the rescue path.
2. No serial adapter is available. Every boot of our kernel is a one-shot: a flag is cleared before
   the jump and set again only after the system is confirmed healthy. Power cycle = back to QTS.
3. Only one flash area is changed (mtd4, U-Boot settings), once, after a verified backup.
4. Nothing is written to the NAS until the image has passed the emulator tests.
5. No numbers in the README that were not measured on the real NAS.

## Measured on the stock system, 23 Dec 2026
| What | Result |
|---|---|
| Disk read, sda / sdb | 104 / 121 MB/s |
| Raw TCP, NAS to PC | 112 MB/s, 55 % CPU idle |
| Raw TCP, PC to NAS | 102 MB/s, 3 % CPU idle |
| AES-128-CBC and SHA-256, stock OpenSSL | about 8 MB/s |


## Measured on featherNAS, 24 Dec 2026, on the real NAS
First image (Linux 6.18.71 plus the two patches in `kernel/patches/fixes/`), PC connected by cable:

| What | QTS 4.1.3 | featherNAS |
|---|---|---|
| Restart until it answers | more than 3 minutes | 28 s |
| Memory in use, before setup | 137 MB (503 total, 366 free) | 16 MB |
| Raw TCP, NAS to PC, 600 MB (QTS: 300 MB) | 113 MB/s, 47 % idle | 118.5 MB/s, 44 % idle |
| Raw TCP, PC to NAS | 107 MB/s, 5 % idle | 111.7 MB/s, 1 % idle |
| Sending without copying (sendfile) | 106.5 MB/s, 62 % idle | 118.0 MB/s, 81 % idle |
| Setup page, first byte to last | - | 17 ms, 21.8 KB |

File copies have not been measured yet.

## Parts
- Kernel: mainline 6.18 LTS, config in `kernel/`, patches in `kernel/patches/`.
- Userland: Debian 13 armel, minimal.
- File server: ksmbd (in-kernel SMB3), compared with Samba on the real NAS.
- Web page: one static Rust binary.

## Later, once it has been stable from disk
- Look at running from the built-in flash as well, so the NAS starts without disks. This replaces the
  QNAP rescue system, the stock kernel area is only 2 MB, and it brings no speed gain. Needs its own go-ahead.

## Owner's goal, 24 Dec 2026: the system lives in flash, the disks are only for data
- mtd1 + mtd2 + mtd3 are contiguous: 0x200000 to 0x1000000, 14 MB. The untrimmed kernel is 3.9 MB with xz.
- So the system is **one compact read-only image** (kernel + root filesystem, 13 MB at most, smaller is
  better) that runs from RAM, plus a small settings area. A full Debian does not fit. Updates replace
  the whole image, so security fixes are ours to build and publish: the build must be reproducible and
  track upstream versions, and the web page must say plainly how old the image is.
- Both disks are then completely free for data and can sleep.
- **Stage 1:** the very same image is loaded from a small disk area, with QTS untouched in flash as
  rescue. Rule 1 holds in full. This is where it is tested and measured on the real NAS.
- **Stage 2:** the image moves into flash. This removes the QTS rescue, so it needs a long clean run in
  stage 1, a rescue path of our own that has been proven, and a separate yes from the owner. Until then
  stage 2 is design and tests only.
- Going from stage 1 to stage 2 must keep the data array and settings.
- Default disk mode is a mirror (RAID 1), which is what the owner plans to use.

## Updates, agreed direction 24 Dec 2026
- GitHub Actions builds the image, runs the emulator tests and publishes signed releases. A scheduled job
  looks for new kernel and package versions and opens a test build.
- The NAS checks for a release, shows it on the web page and installs only after a click. It verifies the
  signature before writing anything and can go back to the previous image.
- The signing key never lives in the repo. Nothing is pushed until the owner has chosen a name and said yes.
