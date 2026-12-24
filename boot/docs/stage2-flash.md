# Stage 2: the system in flash (design only)

Nothing in this repository can write mtd1 to mtd3. That stays so until the steps at the [end](#options-and-risk) have been
done one by one, by somebody who accepts the risk for their own NAS. A summary is in the [roadmap](../../docs/roadmap.md).

## What stage 2 would really bring
The image already runs from RAM in stage 1, so the disks can sleep and are free for data, except for 64 MB
(and the unused first 960 MB before it, 0.1 % of a 1 TB disk). Stage 2 adds exactly one thing: **the NAS also starts
without any disk.** It is not faster. The price is that QTS as a rescue system is gone.

## The finding that makes it simple
QNAP's boot command copies 2 MB from flash `0x200000` to RAM `0x800000`, then 9 MB from `0x400000` to
`0xa00000`. Both ends meet, in flash and in RAM. So **one image of up to 11 MB at `0x200000` starts with the
command that is already there.** Tested with the real U-Boot code of a TS-219P+ in the emulator:

| U-Boot settings | 11 MB image in flash |
|---|---|
| stock | starts |
| ours from stage 1, no disks, or disk markers off | starts |
| **destroyed** (U-Boot falls back to its built-in ones) | starts |
| flash only half written, armed copy on a disk | starts from the disk |

So stage 2 needs **no further change to the U-Boot settings**, and a damaged settings block does no harm.

## Layout
| Flash | Size | Stage 1 | Stage 2 |
|---|---|---|---|
| 0x000000 | 512 KB | U-Boot | **never written** |
| 0x080000 | 256 KB | U-Boot settings (ours) | not changed |
| 0x0c0000 | 1.25 MB | QTS's settings | not touched, needed for the way back |
| 0x200000 | 11 MB | QTS kernel, root 1 | **one image**, 11 MB at most. It has 5.6 MB today |
| 0xd00000 | 512 KB | QTS root 2 | settings: two blocks of 64 KB, each in an erase block of its own (256 KB) |
| 0xd80000 | 2.5 MB | QTS root 2 | free |

The device tree marks everything except the image and the settings read-only.

Two copies in flash do not work this way: the existing command only starts what is at `0x200000`. See option B.

## A start in stage 2
The disk stays the safety net, with the same markers and without new U-Boot code:
1. After a good start from flash, our system leaves the marker on the disks as **tried**.
2. At the next start U-Boot finds nothing armed, turns "tried" into "armed", and starts from flash.
3. If that start is not confirmed, the next power-on finds the armed marker and starts the copy on the disk.

Tested in the emulator: unconfirmed starts go flash, disk, flash, disk. Not covered: a hang right after
U-Boot is not reset by the watchdog here, because QNAP's command does not arm it. It takes a power cycle.
Without any disk there is no second copy.

Our kernel then gets QNAP's command line: `console=ttyS0,115200 root=/dev/ram initrd=0xa00000,0x900000
ramdisk=34816`. No `feather.` words means "started from flash", so the image's own command line has to name
the settings partition. The `initrd=` area lies inside memory that the kernel overwrites; it should notice and
ignore it. To be tested with the real kernel before stage 2.

## Updates
1. New image into the free slot **on the disk**, started once from there, with the watchdog: all of stage 1.
2. Only when it is confirmed, the same image is copied to flash. The disk marker is **armed** during that
   time. A power cut in the middle: the start comes from the disk, and the copy is made again.
3. Read back, compare, then the marker goes to "tried".

So flash only ever gets an image that has already run well on this very NAS. Without a disk: no updates.

## Can our kernel write this chip?
Yes, as far as the code can tell. The two reports from other owners look contradictory, but U-Boot explains
both: at every start it **clears** the write protection of the whole chip (`mvFlash_init`). Only `saveenv` and
the end of QNAP's recovery switch it on, until the next start. The project that could not write from Linux
had used `saveenv` at every start; Debian's `flash-kernel` on these boxes never did. Mainline knows the chip
(`m25p128`, erase block 256 KB) and has no lock support for it, so it will not switch protection on.

To prove on a real NAS: rewrite the last 256 KB of mtd3 **with its own content** and
compare. Also measure the time for one block.

## Rescue without a serial adapter
| Way | What the U-Boot code does | Verdict |
|---|---|---|
| **Copy on a disk** | same as stage 1 | proven as soon as stage 1 runs. Needs one working disk |
| **Reset button** | Hold it for 5 s while U-Boot counts down (from the moment the power comes on, about 10 s). It asks for an address by DHCP and for a file by TFTP. When the file is complete, it erases `0x200000` to the end and writes 14 MB from the file. Then it restarts. No disk needed, and it is part of U-Boot, which nobody ever writes | **the way back in every case**, with a PC on the cable. Not proven on a TS-219P+ yet |
| USB stick | `usb`, `fatload`, `ext2load` are there, but only as commands. QNAP's button does not use them. It would need a second change of the settings, and USB code from 2010 is picky about sticks | not needed |
| Small second image in flash | nothing in the existing command would start it | only with option B or C |

Two warnings about the button: it checks **nothing** about the file, and it must not lose power while
writing (about 3.5 minutes according to Debian's notes). If that happens, repeat it: U-Boot itself is not
touched.

File for the button: 16 MB, the first 2 MB are skipped. Name begins with `F_TS-219P+`.
- back to QTS: `cat mtd0.bin mtd4.bin mtd5.bin mtd1.bin mtd2.bin mtd3.bin` from the backup of this NAS
- our own: the same, with the last 14 MB replaced by our image, filled up with `0xff`

The PC needs a small program that answers DHCP and TFTP. It does not exist yet, and has to be tested first.

## Options and risk
| | What | Risk of a dead box | Remarks |
|---|---|---|---|
| **0** | Stay in stage 1 | **very low** | disks sleep, QTS as rescue. Lacks only "starts without disks" |
| **A** | One image in flash, trial and safety copy on the disks | **low once the button is proven, high before** | no new U-Boot code, no second change of the settings |
| B | Two images in flash, U-Boot picks one by markers in flash | medium to high | new settings, and U-Boot would have to write flash at every start |
| C | Small permanent starter in flash that starts the real system (kexec) | medium | works without disks and could bring its own rescue page. But kexec is untested on this chip, starts take longer, and a mistake in the starter needs the button |

**Recommendation:** stay with 0 until stage 1 has run cleanly for weeks. Then A, in this order:
1. Prove the button, harmless part: answer DHCP but refuse the file. Flash is not touched. Shows that button,
   network and file name work.
2. Prove it completely: serve the QTS backup, which writes back what is there already.
3. Prove that our kernel can write the chip (one block, same content).
4. Write the image, with armed copies on both disks. First start with the marker on "tried".
5. Pull both disks, start, put them back.

If step 1 or 2 fails, stage 2 should not be done.

## The way back to QTS
- With a running system: arm a disk copy, write `mtd1`, `mtd2`, `mtd3` of the backup to `0x200000`, read back,
  markers off, restart. Our U-Boot settings still end in QNAP's command, so QTS starts.
- Without: the button and the first file above.
- `boot/qts/uninstall.sh` then restores the original U-Boot settings, as in stage 1.
