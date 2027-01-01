# Stage 2: the system in the flash memory

This is the last step of the installation. It puts featherNAS into the flash memory, twice, in the place of QTS.
**The software is finished, but no real NAS has done it yet.** Nothing happens by itself: only
[`flash-ctl install --write`](#the-installation-one-step-at-a-time) writes, one step for each call, and only on a NAS that passes all its
checks. Please leave it alone until the [roadmap](../../docs/roadmap.md#the-last-step-into-the-flash-memory) says that it has worked.

What is called "tested" here ran with the real U-Boot code of one TS-219P+ in an emulator, with files instead of a flash chip.

## What stage 2 brings
The image already runs from RAM in stage 1, so the disks can sleep and are free for data, except for 64 MB (and the unused first
960 MB before it, 0.1 % of a 1 TB disk). Stage 2 adds:
- the NAS also starts **without any disk**
- a disk that hangs can no longer stop the start, because U-Boot does not ask the disks any more
- QTS, which lets anybody in the network erase the disks, is gone. It only comes back from the owner's backup

It is not faster.

## The finding that makes it simple
QNAP's boot command copies 2 MB from flash `0x200000` to RAM `0x800000`, then 9 MB from `0x400000` to `0xa00000`. Both ends meet,
in flash and in RAM. So **one image of up to 11 MB at `0x200000` starts with the command that is already there.** Tested:

| U-Boot settings | Image at `0x200000` |
|---|---|
| stock | starts |
| ours from stage 1, no disks, or disk markers off | starts |
| **damaged** (erased, half written, one wrong bit): U-Boot falls back to its built-in ones | starts |
| flash only half written, armed copy on a disk | starts from the disk |

## Two copies
An earlier version of this page said that two copies need a U-Boot that writes the flash at every start. **That was wrong.** `bootm`
checks an image and returns if it is damaged, and then the next command runs. So it takes only new settings:

1. Load the first choice and check it. Damaged: take the other copy.
2. Arm the chip's watchdog, leave a mark in RAM, start.
3. A healthy system clears the mark. If the watchdog had to restart the NAS, the mark is still there, and the other copy starts.
4. If both have failed: the copy on a disk, as in stage 1.

U-Boot writes only RAM for this. It is not proven that RAM survives a restart by the watchdog. If it does not, a copy that hangs needs
another way: a header in the flash that U-Boot uses up at the first start of a new version.

| Flash | Size | Stage 1 | Stage 2 |
|---|---|---|---|
| 0x000000 | 512 KB | U-Boot | **never written** |
| 0x080000 | 256 KB | U-Boot settings (ours) | changed again |
| 0x0c0000 | 1.25 MB | QTS's settings | not touched, needed for the way back |
| 0x200000 | 6.5 MB | QTS | **copy 1**. Damaged settings start only this one |
| 0x880000 | 6.5 MB | QTS | **copy 2** |
| 0xf00000 | 512 KB | QTS | our settings, two erase blocks |
| 0xf80000 | 256 KB | QTS | the first choice: empty means copy 1 |
| 0xfc0000 | 256 KB | QTS | one line that says that our system is installed here. Without it nothing of ours writes to any of these places |

An image has 5.8 MB today. **Above 6.5 MB, two copies do not fit.**

Tested with a chip that loses its power at every step, or has a wrong bit or a bad block:

| What happens | What starts |
|---|---|
| power cut while an update is written, always into the copy that does not run | one of the two copies |
| one wrong bit in a copy | the other copy |
| one wrong bit in the first choice or in U-Boot's settings | copy 1 |
| a copy hangs | the other copy, then the disk |
| power cut **during the installation or on the way back to QTS** | the disk. **Without an armed disk, almost half of these cuts leave nothing that works**, only the reset button helps |
| both copies damaged, no disk | nothing. U-Boot waits and does not restart |

## U-Boot's settings: a right checksum is not enough
A damaged block is harmless, because U-Boot notices it. **A block with a right checksum and a wrong value can be as good as a dead
U-Boot.** With `MALLOC_len=600`, for example, it crashes before it looks at the reset button, and then only a serial cable helps. So
nothing in that block may change except `bootcmd`, `autostart` and our own names. `write-uboot-env.sh` has such a check in stage 1
already. Never use `saveenv` or `resetenv`, and never `bubt`, which replaces U-Boot itself.

## Can our kernel write this chip?
Yes, as far as the code can tell. The two reports from other owners look contradictory, but U-Boot explains both: at every start it
**clears** the write protection of the whole chip (`mvFlash_init`). Only `saveenv` and the end of QNAP's recovery switch it on, until
the next start. The project that could not write from Linux had used `saveenv` at every start; Debian's `flash-kernel` on these boxes
never did. Mainline knows the chip (`m25p128`, erase block 256 KB) and has no lock support for it, so it will not switch protection on.

To prove on a real NAS: rewrite the last 256 KB of **mtd1** with its own content and compare. Also measure the time. On the NAS that
was looked at, QTS's kernel ends long before, and nothing reads that block. **Do not take mtd3 for this**, as this page once said: its
last block is in use, and a power cut there would damage QTS.

## The reset button
It is in the hole at the back. Hold it from the moment the power comes on until two beeps, at least 5 s while U-Boot counts down. U-Boot
then asks for an address by DHCP and for a file by TFTP, both only from the network, never from USB. When the transfer is over, it erases
`0x200000` to the end, writes 14 MB from the file (its first 2 MB are skipped) and restarts. It is part of U-Boot, which nobody ever
writes, and needs no disk. **Not proven on a TS-219P+ yet.**

- **It checks nothing.** Not the size, not the content. Even an **empty** file makes it erase. Only a refused or broken transfer does not.
- **The name of the file in the DHCP answer has to begin with `F_TS-219P+`.** U-Boot ignores all other answers, so a home router cannot
  set anything off.
- It must not lose power while it writes, about 3.5 minutes according to Debian's notes. If it does, press the button again: U-Boot
  itself is not touched.
- So writing QNAP's own files back is not a harmless test: everything is erased first.

**It can also start a system from the PC without writing the flash.** With `autostart=yes` in the settings, U-Boot takes the file for a
program and starts it before it would erase anything. Tested: our system started from memory and the flash stayed the same, even with both
copies destroyed. So the way back can be tried before QTS is gone. Two things to know:
- U-Boot then refuses a file that is no program, or damaged. A file that is meant to be written needs a small program in front that
  only returns.
- If the settings were lost in the meantime, the button writes the file. So it has to be a complete system for that case too. One file
  can be both.

The PC needs a small program that answers DHCP and TFTP. It exists, but it is not in this repository, because it has met no real NAS yet.

## Options and risk
| | What | Risk of a dead box | Remarks |
|---|---|---|---|
| 0 | Stay in stage 1 | **very low** | disks sleep, but QTS stays, and nothing starts without a disk |
| A | One image in flash, trial and safety copy on the disks | low once the button is proven | no second change of the settings. Without a disk there is no second copy, and a hang right after U-Boot needs a hand |
| **B** | **Two copies in flash**, the disks as a third | **low once the button is proven** | the settings change again |
| C | Small permanent starter in flash that starts the real system (kexec) | medium | kexec is untested on this chip, starts take longer, and a mistake in the starter needs the button |

**Decided on 25 December 2026: B**, see [decisions](../../docs/decisions.md#installing-and-starting). It comes after stage 1 has run cleanly, one step at a time,
each one read back and compared:

| | Step | Writes |
|---|---|---|
| 1 | read the chip with our own kernel, compare with the backup | nothing |
| 2 | the button: answer DHCP, but refuse the file | nothing |
| 3 | does RAM survive a restart by the watchdog? | nothing |
| 4 | `autostart=yes` in the settings, without disks in the NAS | the settings. After a power cut QTS starts |
| 5 | the button again: our system starts from memory | nothing |
| 6 | one block with our own kernel, same content, see above | the last block of mtd1 |
| 7 | settings for two copies. Nothing changes yet: disks, then QTS | the settings |
| 8 | copy 2. **From here on QTS cannot start.** Both disks need an armed copy until step 10 is done | from `0x880000` |
| 9 | copy 1 with a wrong byte on purpose: copy 2 has to start by itself | from `0x200000` |
| 10 | copy 1. Then a start without disks | from `0x200000` |

If step 2 or 5 fails, stage 2 should not be done. After step 5 the emergency way is proven, and QTS is still there.

## The installation, one step at a time
What the owner does and sees at each step is in [flash-memory.md](../../docs/flash-memory.md). Here is what happens inside.

`flash-ctl` in `/usr/lib/feather/`, as root over SSH. `check` writes nothing and says what is missing and what comes next. `install`
says the same, `install --write` does this one step. After a power cut: call it again.

| Step | Writes | If the power fails | Then |
|---|---|---|---|
| `save` | the 16 MB of the flash onto both disks | nothing happens | |
| `test` | one block that nobody uses, with its own content | nothing happens | it says how long it took |
| `env` | U-Boot's settings for two copies | QTS starts, or the disk | restart: everything as before. Some days |
| `copy2` | the end of the flash, then copy 2. **From here on QTS cannot start.** It says before what that means, and needs `--write --qnap-ends` | a disk starts | restart: it runs from copy 2 |
| `wrong` | copy 1 with one wrong byte, on purpose | copy 2 starts | restart: it has to run from copy 2, by itself |
| `right` | the wrong block again | copy 2 starts | restart: copy 1 is tried once, and stays if it is well |

It refuses if one of these is missing: the flash chip and its places as expected, U-Boot's own checksum, U-Boot's settings as our installation
has made them, the running version complete and small enough, **both disks able to start this very version**, three days without a
restart by itself, no warning on the page.

**If both copies are damaged one day** and a disk has to start the NAS, `install` offers one step more, `repair`: copy 2 is written again from the
disk, and the start after that writes copy 1 by itself. For that one disk is enough, and nobody has to wait three days.

`flash-ctl back --write` writes the saved flash memory again, from its end to its start, U-Boot's settings last. It needs a disk that
starts, and writes only blocks that differ. U-Boot itself is only compared, never written.

**Whose flash memory is saved on a disk** is said by the address of the network port in U-Boot's settings, or by QNAP's settings if there is none. The one
of another NAS is never written back, and only `save` or a new copy from the other disk may replace it. If nobody can tell, `install` and `back` say so.

The first five steps of the table [above](#options-and-risk) are not in the tool: they need somebody at the NAS and a PC.

## What runs then
- `boot-ctl` hands over to `flash-ctl` when the system was started from the flash memory. The words mean the same, the copies are called `1`
  and `2`. `boot-ctl running` says which one runs, without a look at the disks.
- **An update** goes into the copy that does not run, and is tried once. A restart by the watchdog, a crash or a version that does not get
  well within 10 minutes brings the old one back.
- **A copy that was well before and crashes** gets a second chance. After the second time the other copy is the first choice.
- **After crashes our own versions are tried again:** the other copy, then the disks, then from the beginning.
- **Ten minutes after each start**, and once a week without the disks: a damaged copy is written again from the running one, once for
  each version. The disks get the version that has proved itself. U-Boot and its settings are checked. The page
  only says that U-Boot is damaged if it was seen whole on this NAS before; one that is made in another way is unknown, not damaged.
- `/run/feather/copies` has one line for each copy, `1 good`, `2 damaged`, `sda good`, for the page.
- If neither copy starts and a disk does, there is a red light, and no update is taken: the next start asks the flash memory first. Then
  `flash-ctl install` says what to do.

## With the system in the flash memory: what is different
| | Stage 1 | From step `copy2` on |
|---|---|---|
| **Pull out both disks** | QTS starts | **our system starts from the flash memory.** QTS is not there any more |
| Both versions on the disks are broken | pull out the disks: QTS | it does not matter, the flash memory comes first |
| Both copies in the flash memory are damaged | | a disk starts. Without a disk nothing does, then only the [reset button](#the-reset-button) helps |
| "QNAP system" on the page, `rescue-once` | QTS once | not offered, and refused |
| The marker `keep` on the disks, `FNK+` | after all tries on the disks: from the beginning, not QTS | the same, but the copies in the flash memory come in between |
| `FNK-`, somebody has asked for QTS | QTS once | our system from the flash memory |

Step `env` alone changes none of this: as long as nothing of ours is in the flash memory, the order is the one of
[boot-design.md](boot-design.md). It writes all our variables in one block, those for the disks and those for the flash, whatever version of ours was there
before. So the order with `keep` needs no write of its own then. Under QTS, `uninstall.sh` puts the backup back also from there, and `write-uboot-env.sh` refuses
and changes nothing.

## The mark in the memory
16 bytes at `0x3f00000`. The device tree keeps the whole megabyte around them away from Linux, without a mapping, so that nothing is left in
a cache. With only 4 KB the kernel hangs before its first message; seen in the emulator. `/dev/mem` reaches the place although
`STRICT_DEVMEM` is on, because it is no memory of Linux.

**Assumed, and only the real NAS can show it:**

| Assumption | How to see it |
|---|---|
| the memory keeps the mark when the watchdog restarts the board | after step `copy2`: `devmem 0x3f00000 32 0x31744e46`, the same at `...04`, `...08`, `...0c`, let the watchdog bite, and look at which copy has started. If it does not, a version that hangs still gets only its one try after an update, because U-Boot uses up the wish before it starts. But a copy that hangs later is started again and again |
| U-Boot itself never writes at that place | the same |
| U-Boot takes the variables as `flash_model.py` does | `boot/tests/test_flash.py` with the U-Boot of a real NAS |
| the checksum that `flash-ctl check` calculates over U-Boot is the one of the boot ROM | `flash-ctl check` on the NAS, it only reads |
| our kernel can write the chip | step `test` |

## Restoring the old flash memory
- With a running system: `flash-ctl back --write`. Then it is as in stage 1, and [Restore from your backup](../../docs/install.md#restore-from-your-backup) goes on from there.
- Without: the button, and our system from memory does the same. Or the button writes the backup.
