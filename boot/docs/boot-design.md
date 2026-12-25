# How the NAS starts

featherNAS comes onto a NAS in two stages:
- **Stage 1**, this page: our image lies in a small area of both disks. Of the flash memory only the U-Boot settings (mtd4) are changed, once. Every
  NAS with featherNAS runs like this today. QTS is still in the flash memory, for the installation and for emergencies.
- **[Stage 2](stage2-flash.md)**, the last step of the installation: our image takes the place of QTS in the flash memory, twice, and the disks are the third
  way to start. The software is finished, but no real NAS has done it yet.

There is no serial console, so every state has to lead somewhere useful by itself or after a power cycle. Where this page says QTS or "QNAP's page", it
is about stage 1. What is different after stage 2 is [here](stage2-flash.md#with-the-system-in-the-flash-memory-what-is-different).

## A start
1. U-Boot (untouched) looks at two marker sectors on each disk. It takes the first **armed** one: image a
   or b as first choice, then a or b as second choice, each on disk 0, then disk 1.
2. It loads that image into RAM and checks its checksums.
3. It changes the marker to **tried**, on both disks, and reads the change back. If that fails, this disk
   is not used: an image can never start twice from the same marker.
4. It arms the chip's watchdog (21 s) and starts the kernel, which takes the watchdog over.
5. When everything works, our system calls `boot-ctl good`, which arms the marker again.
6. If no marker is armed or nothing loads, U-Boot turns "tried" back into "armed". What comes then depends on a third
   marker, `keep`:

| `keep` | Set by | After all tries are used up |
|---|---|---|
| not there | the installation | **QTS.** Nobody has seen our system work on this NAS yet |
| `FNK+` | `boot-ctl good`, from the first confirmation on | our versions again: first choice, second choice, and so on. QTS only if nothing of ours can be loaded |
| `FNK-` | `boot-ctl rescue`, `arm.sh pause` | QTS once. U-Boot makes `FNK+` of it before it goes there |

If the disks differ, `FNK-` wins. The other one may belong to another NAS, where nobody writes, or take no writes any more.
The price: if the disk with `FNK-` itself takes no writes any more, U-Boot cannot make `FNK+` of it, and QTS comes again and again between
starts that are not confirmed, for example after crashes. A confirmation does not end it. **Take that disk out.**

So on a new installation unconfirmed starts go: first choice, second choice, QTS, first choice, ... From the first confirmation
on they go: first, second, first, second, ... **Neither crashes nor power cuts bring QTS then.** As a
rescue system it asks for no password before it erases a disk, so it should only come when somebody wants it.

**The way in for the owner, if both versions are broken** (not with [our system in the flash memory](stage2-flash.md#with-the-system-in-the-flash-memory-what-is-different),
which has taken the place of QTS): pull out both disks and switch the NAS on. Without disks U-Boot has
nothing else, and starts QTS from the flash memory. That needs only hands at the NAS. With QTS running, put the disks back and give them a good image, see
[the installation](../../docs/install.md#if-an-installed-nas-no-longer-starts).

`keep` is only read by settings from `mkenv.py` of this version on. Older settings in the flash memory ignore it and go to QTS as
before, see [Newer settings for an installed NAS](../../docs/install.md#newer-settings-for-an-installed-nas).

U-Boot 1.1.4 has no `if`. The script relies on one property of this exact build, checked in its machine
code: `run a b c` stops at the first part that fails, a list with `;` goes on. See `pc/mkenv.py`.

## The second copy
With only one version on the disks, one damaged image would already be the end of our system. (With older settings in the flash
memory also a single power cut during a start.) So `boot-ctl good` looks at the second slot, a minute after the start was confirmed and with the lowest priority. If the slot is **empty**, it
gets a copy of the running version, as the second choice.

- The copy is written without its first sector and read back from every disk. Then comes the first sector, another
  comparison, and the marker last. So a power cut leaves an empty slot or a complete copy, and U-Boot starts nothing before
  the marker is there. The next start of the NAS finishes the work.
- An installation over an older one (`write-boot-area.sh`) empties slot b in the end, so that the copy fits in. It does so only if the
  markers and notes on every disk say that slot a was the last one that worked. In doubt b stays, also when the script runs again after a
  power cut, and there is no copy until the next update.
- It never goes over another image, also not over a damaged one. For a damaged one there is a note on the page, until
  the next update replaces it.
- An update goes over the copy, and the version before stays as the way back, as without a copy. After an update that did
  not work, its image stays in the slot. So there is no copy then, until the next update.
- `boot-ctl state` does not call the copy another version, so the page does not offer to go back to it.
- A disk that is brought to the state of the other one gets its images in the same order: the first sector last. By that sector alone the next
  start knows whether an image is there, so a half one must not have it.
- While a version is on trial, the other slot is the way back, and `boot-ctl write` refuses.
- Before each of these steps the disk has stored the step before, also past its own cache. `boot-ctl` asks only the disks that
  it uses for this. A plain `sync` would wait for every disk of the NAS, also for one that is there but answers nothing.
- If a disk is taken out while `boot-ctl` works, and another one is put in, that one gets nothing: `boot-ctl` keeps its disks open, so the kernel
  gives their names to no other disk, and before each write it compares the number that the kernel gives to every disk that comes (`diskseq`).
- Only one `boot-ctl` writes at a time. One that has to wait for a copy stops it first, and starts it again a minute after it has ended.
  A copy that finds another one writing tries again every minute, for half an hour. After `boot-ctl disk` there is always a new look,
  because a copy that began while the disks got their partitions has not found them. None of this happens in a trial: it needs
  a start that is confirmed. Usually a person confirms the first start and sets the disks up right after that, so this is no rare case.

## A disk that was away during an update
It comes back with the version before as its first choice, and U-Boot takes the first choice that it finds first. So the NAS may run the older
version again. If that one were confirmed as usual, the older version would go over the newer one, and an update would be undone without a word.

So every disk has a number that says how often the versions on it were changed (`CHANGES` in `layout.conf`). `boot-ctl write` and `boot-ctl try`
raise it before anything else, on every disk that is there. At the confirmation `boot-ctl good` compares the numbers:

- **The disk that has started the NAS has the highest number, or all are equal:** as always, the other disks get what this one has, and its number.
- **Another disk has a higher number, and its first choice has worked before:** nothing goes over it. It becomes the first choice again, and the running
  version the second one. The page says that the next restart brings the newer version back. After that restart both disks have it.
- If the newer version was started like this three times and never confirmed, the older one stays.

Disks from before this number count as 0.

## The boot area
64 MB that end exactly at 1 GB (sector 1966080, 131072 sectors), numbers in `layout.conf`. In QNAP's layout
that is the unused end of the swap partition (QTS fills swap from the front, and used none of it). In our
own layout it is partition 1. The same place in both means: one flash write, and wiping the data disks
later does not touch the boot area. Each of the two slots takes an image of up to 14 MB.

Rules, all tested:
- U-Boot writes a sector only if it holds one of our marker words. A foreign disk is never written.
- **Exception: a disk from another featherNAS.** U-Boot cannot tell it from ours: nothing that it can read says for certain which
  NAS a disk belongs to. So it sets its "tried" marker there too and may start the system on it, once in each round of tries. Its
  `keep` counts as well: next to such a disk, a new installation that nobody has confirmed does not fall back to QTS.
  If the foreign system works, it leaves its own disk alone and arms only ours, so the next start is ours again. If it does not work
  and the disk is in the bay that U-Boot looks at first, it is tried again and again, and ours may never start. **Take that disk
  out.**
- An image whose load address is not `0x02000000` is refused everywhere. With the usual `0x8000`, an image
  above 5.9 MB overwrites the running U-Boot while it is being copied.
- Disks are found by controller port, never by name. U-Boot's `ide 0` is the port at `f1082000`, `ide 1`
  the one at `f1084000`. On the NAS that this was made on, QTS calls them `sdb` and `sda`. Another kernel may differ.

## What recovers without hands, honestly
| Problem | By itself? | How we know |
|---|---|---|
| Kernel hangs right after U-Boot, or while unpacking | **yes**, after 21 s | the registers and the takeover are read from the kernel source. That a watchdog reset restarts this board was tested on a real one, under QTS. A hang at this very point was not tried there |
| Kernel hangs later, or a program that matters | yes, after 20 s to 2 minutes | same |
| Kernel crashes | yes, `panic=10` | standard kernel function |
| System runs but is not healthy, sees no disk, or nobody confirms the first start | yes, 10 to 15 minutes, at the latest 25 (`start-guard`) | tested with the real U-Boot code |
| U-Boot hangs while reading a disk | **no** | its disk read has no time limit. The board controller (PIC) had no working watchdog on the NAS that was tested: no reset within 7 minutes |
| A confirmed system that later loses its network | no, on purpose | restarting would not help, and the disks may be in use |
| A confirmed system that crashes some minutes after every start | it restarts, again and again | every start is confirmed before the crash. There is time to log in and call `rescue-once` |

## Failure table
"Unplug, plug in" = pull the power plug, wait 10 s, put it back.

| What happens | What you see | What to do |
|---|---|---|
| **Power cut** while running | NAS starts again as before | nothing |
| Power cut during a start | the second choice starts once, then the first again. The second choice is the version before, or a copy of the same one. If there is none, the first one starts again | nothing |
| Power cut during an update | old or new version, never half of one | nothing. If a half one is left in the second slot, the page says so. Then update again |
| Power cut while the U-Boot settings are written | U-Boot finds a bad checksum, uses its built-in settings and starts QTS, maybe under another address (it makes up a network address of its own; look at 169.254.100.100 too) | `uninstall.sh` (puts the backup back), then the script again |
| Power cut in any other install step | QTS | run the script again |
| **One disk dead** (does not answer at all, or refuses to be written) | our system starts from the other one, light red | replace the disk |
| A dying disk on port 0 that is there but fails its reset | QNAP's page: U-Boot then cannot use port 1 either | pull the dead disk out |
| Disk on port 0 missing **and** U-Boot does not see port 1 | QNAP's page | put the good disk into the other bay |
| Either disk missing, disks swapped | our system | nothing |
| Disk that was out during an update comes back | our system, maybe the older version, and a note about it | restart once: then both disks have the newer one |
| New or foreign disk in one bay | our system, disk is not touched | set it up on the web page |
| **Disk with a QNAP system in one bay**, ours in the other | our system. But if QTS ever starts now, it **erases our disk by itself**, see [qts.md](qts.md) | take it out and [wipe it on another computer](../../docs/install.md#wipe-a-qnap-disk-on-another-computer) |
| Disk from another featherNAS in one bay | our settings, a message, the disk is left alone apart from one start marker | set it up on the web page, or take it out. Take it out if our system does not start |
| Both disks missing or foreign | QNAP's page | put a disk back |
| Disk that blocks U-Boot (never answers) | nothing on the network, also after unplug, plug in | pull that disk out, or both: QTS then starts |
| **Kernel hangs or crashes** | restarts by itself into the other version, then again the first | nothing |
| New version does not become healthy | after 10 minutes the old version is back | nothing |
| Both versions broken | it restarts again and again, in turn | pull out both disks: QTS starts. Then [a good image](../../docs/install.md#if-an-installed-nas-no-longer-starts) |
| The same before the first confirmation | QNAP's page, then the next try, in turn | from QTS: `write-boot-area.sh` with a good image |
| **Network down** (cable, router) on a confirmed version | not reachable, works again with the network | plug in the cable |
| Image on one disk damaged | starts from the other disk | nothing, the next update repairs it |
| Boot area overwritten by something | QNAP's page | from QTS: `write-boot-area.sh` |

The table is about settings that know `keep`. With older ones, "again the first" is QNAP's page once, and then the first.

With wiped disks "QNAP's page" is QTS without its volumes, see [qts.md](qts.md). Two things in QTS erase our disks: **its setup
wizard**, which asks for no password, so never use it and leave QTS again soon; and **a disk with a QNAP system in the other
bay**, which makes QTS do it without asking.

## Prior art
The idea of loading from the disk and of a marker that is used up before the jump comes from
[Oignontom8283/qnap-ts219-debian-omv](https://github.com/Oignontom8283/qnap-ts219-debian-omv) (MIT); the
code here is new. Its claims, checked against the U-Boot of a TS-219P+:

| Claim | Result |
|---|---|
| Settings block: 4 KB, CRC-32 over 4092 bytes, bad CRC starts QTS | right |
| `ide read`, `ide write` work; a failed `bootm` returns and the list goes on | right |
| A damaged initramfs (`bootm A B`) falls through too | **wrong**: that path resets the board. If the marker could not be written, it would restart for ever |
| U-Boot copies the initramfs to its load address | wrong, it stays where it was loaded |
| Only one SATA disk is visible | not in the code: both ports are set up. `arm.sh result` shows it during the [installation](../../docs/install.md#9-restart-into-qts) |
| It zeroes its sector on the disk in any case | true for that project. Here a foreign disk is never written |
| `uart1 0x68` | arms a 5-minute timer in the PIC, says QNAP's own script. No effect on the NAS that was tested, see [watchdogs.md](watchdogs.md) |

Board facts also from [DrMeosch/ts219p-kernel](https://github.com/DrMeosch/ts219p-kernel).

## What remains risky
- Most cases above were run with the real U-Boot code in an emulator, where the disk controller, the watchdog registers and
  the memory chips are not real. On a real NAS, one so far, these worked: the start from the disks, restarts, and the way
  back to QTS after a start that nobody confirmed.
- U-Boot has no time limit when it reads a disk. A disk that dies in a bad way needs a hand.
- What QTS 4.1.3 does with our disks was tested with the owner's own QTS in an emulator, but not on QNAP's kernel, see
  [qts.md](qts.md).
