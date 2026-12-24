# Install plan, stage 1

The order puts everything that can be checked first and the one flash write last. **No disk is wiped in
this plan.** QTS and all its data stay as they are until our own system runs, is confirmed, and somebody
sets up the disks in it.

Every script shows what it would write and does nothing until it gets `--write`.

## Before the NAS is touched
- [ ] The image contains the current `boot/boot-ctl`, `boot/image/rescue-once` and `boot/image/start-guard`, and starts
      `start-guard` in the background at the beginning.
- [ ] **A way in:** the image was built with an SSH key (`FEATHER_SSH_KEY`), and a login with that key worked in the
      emulator. Without it nobody can confirm the first start, and the box goes back to QTS.
- [ ] `unxz-time IMAGE` on the NAS with **the final image**. Its result + 0.5 s per MB of image + 4 s must stay
      under 15 s (the watchdog leaves 21 s). Example: 3 s + 3.5 s + 4 s for a 7 MB image is fine.
- [ ] Bundle, on the PC:
```sh
sh boot/pc/bundle.sh IMAGE mtd4.bin OUTDIR        # OUTDIR outside the repo, it holds private settings
tar -C OUTDIR -cf - . | ssh admin@NAS 'mkdir -p /tmp/f && tar -C /tmp/f -xf -'
```
`IMAGE` must come from `boot/pc/mkimage.py`. `/tmp` on the NAS is RAM: copy again after each start of QTS.

## On the NAS, in `/tmp/f`

| # | Command | Must end with | What it changes |
|---|---|---|---|
| 1 | `sh preflight.sh mtd4.bin` | `PREFLIGHT PASSED` | nothing |
| 2 | `sh write-boot-area.sh image mtd4.bin`, then again with `--write` | `BOOT AREA VERIFIED on: ...` | the unused end of QTS's swap partition on both disks; swap is off until the next start |
| 3 | `sh arm.sh probe --write`, then `sh arm.sh show` | port 1 `image a FN1-`, port 0 `image a FN2-` | one marker sector per disk |
| 4 | `sh write-uboot-env.sh new.bin mtd4.bin`, then again with `--write` | `FLASH VERIFIED` | **the one flash write**, mtd4 |
| 5 | `reboot` | QTS is back after 3 to 4 minutes | U-Boot runs the new script for the first time. `probe` makes it end in QTS |
| 6 | 3 minutes after the start: copy the bundle again, `sh arm.sh result` | see below | nothing |
| 7 | `sh arm.sh on --write`, then `reboot` | **our system** answers within about 2 minutes | first start of our kernel |
| 8 | log in, look around, `/usr/lib/feather/boot-ctl good first` within 15 minutes | `boot-ctl state` says `trial=0` | the image may start again |

**Step 5** is the real test of the flash write: same U-Boot, same new settings, but QTS at the end.
- After `reboot`, check `uptime`. The prior art reports that QTS ignored the first `reboot` twice.
- **Not back after 15 minutes: it needs a hand, nothing more can be done from afar.** Unplug, plug in. If that does
  not help: pull both disks, plug in, QTS starts from flash.

**Step 6.** At every start QTS makes its swap mirror anew and copies one disk's half over the other, our area
included (seen on this NAS: port 1 over port 0, 96 to 106 s after the start). So there is an answer for one
port only, and `result` says which. The scripts refuse to write before that copy is over.

| `result` says | Do |
|---|---|
| "U-Boot reads and writes this disk" | go on |
| "did not use this disk" | go on. The other disk may still work, and step 5 has shown that U-Boot ends in QTS when it finds nothing to start. In the worst case step 7 just gives QTS again |
| "marker damaged" or "not the result of a probe" | **stop.** U-Boot writes something else to the disk than it should. `sh uninstall.sh mtd4.bin new.bin --write`, and tell the author |

After step 7, `feather.disk=` in `/proc/cmdline` is the controller port that was really used, and `boot-ctl bays`
says which disk that is.

## If step 7 does not bring our system up
Do nothing for 30 minutes. Then QTS is back, in one of these ways. The times are estimates.

| What happened | Back in QTS after about |
|---|---|
| U-Boot does not accept the image | 4 minutes |
| kernel hangs or crashes at any point | 5 minutes: the chip's watchdog or `panic=10` resets the box, U-Boot finds the marker used up |
| it runs, but is not healthy | 14 minutes |
| it runs, but the kernel sees no disk, or nobody can reach or confirm it | 20 minutes |
| the programs that should do all that do not work | 30 minutes (`start-guard`) |

**Then the first command, 3 minutes after QTS's start: `sh arm.sh off --write`.** U-Boot has armed the marker again on
its way to QTS, so without this any restart tries the same broken image once more. The disks still hold the
untouched QTS volumes, so this is the normal QTS.

What to look at then: whether the box asked for an address on the network in between (that tells how far the
kernel came), and the netconsole messages if the image had that switched on (`watchdogs.md`).

To keep a broken start of ours running for a closer look: `touch /run/feather/confirmed`.

## After step 8, before anything is wiped
1. `reboot`: our system must come back by itself and confirm itself. Twice.
2. `/usr/lib/feather/rescue-once; reboot`: QTS must come. `reboot` there: ours again.
3. Run the test from `qts.md` with the live NAS's own programs.
4. Only now `disks setup` may erase the data disks. From then on QTS starts without its volumes, as a
   rescue system with the address from DHCP or 169.254.100.100 and QNAP's default login.

## Back to a plain QNAP
From QTS: `sh uninstall.sh mtd4.bin new.bin`, then again with `--write`. Works without disks, and with a disk
that refuses to be written. In the rescue system `scp` is missing: `ssh admin@NAS 'cat > /tmp/x' < x` always
works. QTS's own volumes come back only if they were not wiped; otherwise QTS offers to set up the disks.
