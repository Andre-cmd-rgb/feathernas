# Roadmap

What comes next, in this order. There are no dates.

## Now: prove what is there
1. Try on the real NAS what only the emulator has seen so far: the recycle bin, the copy button, the fan, a disk that is
   replaced.
2. Measure what is still open in the [measurements](measurements.md#not-measured-yet), above all each kernel series alone.
3. Weeks of normal use without a surprise.

## Later, if it stays small
- Warnings by e-mail or on the phone
- Copies to a backup disk, at fixed times
- A light file browser on the web page

## Stage 2: running from the flash memory
Today the system lies on the disks and QNAP's system in the flash memory. Stage 2 would put featherNAS into the flash.

**What it would bring:** the NAS starts without any disk. Nothing else. It would not be faster, and the disks can sleep
already today.

**What it would cost:** QNAP's system is gone, and with it the way back that works today.

**The risks:**
- If the new system in the flash does not start, only a copy on a disk or the reset button can help.
- The button makes U-Boot fetch a file over the network and write it to the flash. It does not check that file, and
  the power must not fail during the few minutes that it takes. **Nobody has tried it on a TS-219P+ yet.**
- It is not proven either that our kernel can write this flash memory.
- A system that hangs right after the start would not be restarted by the watchdog. You would have to unplug the NAS.

**So these come first:**
1. weeks with the present system without a problem
2. a test of the button that writes nothing
3. a test of the button that writes back what is there already
4. a test that our kernel can write one block, again with the same content

If step 2 or 3 fails, stage 2 will not be done. Until then it is a plan only: nothing in this repository can write
those parts of the flash. The details are in [stage2-flash.md](../boot/docs/stage2-flash.md).

## Not planned
- Other models
- A photo gallery
