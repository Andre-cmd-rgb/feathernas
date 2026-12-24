# How the NAS starts, stage 1

QTS stays untouched in flash. Our image lies in a small area of both disks. Only the U-Boot settings (mtd4)
are changed, once. There is no serial console, so every state has to lead somewhere useful by itself or
after a power cycle.

## A start
1. U-Boot (untouched) looks at two marker sectors on each disk. It takes the first **armed** one: image a
   or b as first choice, then a or b as second choice, each on disk 0, then disk 1.
2. It loads that image into RAM and checks its checksums.
3. It changes the marker to **tried**, on both disks, and reads the change back. If that fails, this disk
   is not used: an image can never start twice from the same marker.
4. It arms the chip's watchdog (21 s) and starts the kernel, which takes the watchdog over.
5. When everything works, our system calls `boot-ctl good`, which arms the marker again.
6. If no marker is armed or nothing loads: U-Boot turns "tried" back into "armed" for next time, and
   starts QTS from flash.

So unconfirmed starts go: first choice, second choice, QTS, first choice, ... **A power cycle always moves
one step on, and nobody gets stuck in a system that does not work.**

U-Boot 1.1.4 has no `if`. The script relies on one property of this exact build, checked in its machine
code: `run a b c` stops at the first part that fails, a list with `;` goes on. See `pc/mkenv.py`.

## The boot area
64 MB that end exactly at 1 GB (sector 1966080, 131072 sectors), numbers in `layout.conf`. In QNAP's layout
that is the unused end of the swap partition (QTS fills swap from the front, and used none of it). In our
own layout it is partition 1. The same place in both means: one flash write, and wiping the data disks
later does not touch the boot area. Each of the two slots takes an image of up to 14 MB.

Rules, all tested:
- U-Boot writes a sector only if it holds one of our four marker words. A foreign disk is never written.
- **Exception: a disk from another featherNAS.** U-Boot cannot tell it from ours, so it sets its "tried" marker there too and may start
  the system on it once. Our own system then leaves that disk alone and arms only ours, so the next start is ours again.
- An image whose load address is not `0x02000000` is refused everywhere. With the usual `0x8000`, an image
  above 5.9 MB overwrites the running U-Boot while it is being copied.
- Disks are found by controller port, never by name. U-Boot's `ide 0` is the port at `f1082000`, `ide 1`
  the one at `f1084000`. On the owner's NAS QTS calls them `sdb` and `sda`, and our kernel may differ again.

## What recovers without hands, honestly
| Problem | By itself? | How we know |
|---|---|---|
| Kernel hangs right after U-Boot, or while unpacking | **yes**, after 21 s | the registers and the takeover are read from the kernel source; that a watchdog reset restarts this board was tested on it on 24 Dec. The U-Boot part itself runs for the first time in the install |
| Kernel hangs later, or a program that matters | yes, after 20 s to 2 minutes | same |
| Kernel crashes | yes, `panic=10` | standard kernel function |
| System runs but is not healthy, sees no disk, or the first start is not confirmed by hand | yes, 10 to 15 minutes, at the latest 25 (`start-guard`) | tested with the real U-Boot code |
| U-Boot hangs while reading a disk | **no** | its disk read has no time limit. The board controller (PIC) has no working watchdog on this unit: tested on 24 Dec, no reset within 7 minutes |
| A confirmed system that later loses its network | no, on purpose | restarting would not help, and the disks may be in use |
| A confirmed system that crashes some minutes after every start | it restarts, again and again | every start is confirmed before the crash. There is time to log in and call `rescue-once` |

## Failure table
"Unplug, plug in" = pull the power plug, wait 10 s, put it back.

| What happens | What the owner sees | What to do |
|---|---|---|
| **Power cut** while running | NAS starts again as before | nothing |
| Power cut during a start | the previous version starts once, then the current one again. With only one version: QNAP's page once | nothing, or unplug, plug in |
| Power cut during an update | old or new version, never half of one | nothing |
| Power cut while the U-Boot settings are written | U-Boot finds a bad checksum, uses its built-in settings and starts QTS, maybe under another address (it makes up a network address of its own; look at 169.254.100.100 too) | `uninstall.sh` (puts the backup back), then the script again |
| Power cut in any other install step | QTS | run the script again |
| **One disk dead** (does not answer at all, or refuses to be written) | our system starts from the other one, light red | replace the disk |
| A dying disk on port 0 that is there but fails its reset | QNAP's page: U-Boot then cannot use port 1 either | pull the dead disk out |
| Disk on port 0 missing **and** U-Boot does not see port 1 | QNAP's page | put the good disk into the other bay |
| Either disk missing, disks swapped | our system | nothing |
| New or foreign disk in one bay | our system, disk is not touched | set it up on the web page |
| **Disk with a QNAP system in one bay**, ours in the other | our system. But if QTS ever starts now, it **erases our disk by itself**, see `qts.md` | take it out and [wipe it on another computer](install-plan.md#wipe-a-qnap-disk-on-another-computer) |
| Disk from another featherNAS in one bay | our settings, a message, the disk is left alone apart from one start marker | set it up on the web page, or take it out |
| Both disks missing or foreign | QNAP's page | put a disk back |
| Disk that blocks U-Boot (never answers) | nothing on the network, also after unplug, plug in | pull that disk out, or both: QTS then starts |
| **Kernel hangs or crashes** | restarts by itself into the other version, or QTS | nothing |
| New version does not become healthy | after 10 minutes the old version is back | nothing |
| Both versions broken | QNAP's page, then the next try, in turn | from QTS: `write-boot-area.sh` with a good image |
| **Network down** (cable, router) on a confirmed version | not reachable, works again with the network | plug in the cable |
| Image on one disk damaged | starts from the other disk | nothing, the next update repairs it |
| Boot area overwritten by something | QNAP's page | from QTS: `write-boot-area.sh` |

With wiped disks "QNAP's page" is QTS without its volumes, see `qts.md`. Two things in QTS erase our disks: **its setup
wizard**, which asks for no password, so never use it and leave QTS again soon; and **a disk with a QNAP system in the other
bay**, which makes QTS do it without asking.

## Prior art
The idea of loading from the disk and of a marker that is used up before the jump comes from
[Oignontom8283/qnap-ts219-debian-omv](https://github.com/Oignontom8283/qnap-ts219-debian-omv) (MIT); the
code here is new. Its claims, checked against the owner's U-Boot binary:

| Claim | Result |
|---|---|
| Settings block: 4 KB, CRC-32 over 4092 bytes, bad CRC starts QTS | right |
| `ide read`, `ide write` work; a failed `bootm` returns and the list goes on | right |
| A damaged initramfs (`bootm A B`) falls through too | **wrong**: that path resets the board. If the marker could not be written, it would restart for ever |
| U-Boot copies the initramfs to its load address | wrong, it stays where it was loaded |
| Only one SATA disk is visible | not in the code: both ports are set up. The install measures it (step 6) |
| It zeroes its sector on the disk in any case | true for that project. Here a foreign disk is never written |
| `uart1 0x68` | arms a 5-minute timer in the PIC, says QNAP's own script. No effect on this unit, see `watchdogs.md` |

Board facts also from [DrMeosch/ts219p-kernel](https://github.com/DrMeosch/ts219p-kernel).

## What remains risky
- The real U-Boot code was run in an emulator, but the disk controller, the watchdog registers and the
  memory chips in it were not real. Step 5 and 7 of the install are the first real runs.
- U-Boot has no time limit when it reads a disk. A disk that dies in a bad way needs a hand.
- What QTS 4.1.3 does with our disks was tested with the owner's own QTS in an emulator, but not on QNAP's kernel, see
  `qts.md`.
