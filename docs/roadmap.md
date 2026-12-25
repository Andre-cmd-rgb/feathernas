# Roadmap

What is there, and what comes next, in this order. There are no dates.

## In 1.0
A simple file server for one home:
- shared folders for Windows, with a list of people for each, and rules for single folders
- a mirror of two disks, or one large area, or two separate ones
- one page for everything: files, people, disks, settings, and one recycle bin for 30 days
- a USB stick is copied when it is plugged in, only what is new on it
- torrents, through your own VPN or without, off until you switch them on
- signed updates after a click, and a way back to the version before

What of it has run on the real NAS and what only in the emulator is in the [README](../README.md#what-works), how to use it in the [guide](guide.md).

**In 1.0, but not for use yet:** the system in the flash memory, so that the NAS starts without a disk. No real NAS has done it. An installation by the guide never does it, and nothing
on the page offers it.

## Next: prove what is there
1. Try on the real NAS what only the emulator has seen so far: the copy button with USB sticks, the fan, disks that sleep, a disk that is
   replaced, and an installation with a published version by the guide.
2. Try other devices: a Mac, phones, and several computers at once.
3. Measure what is still open in the [measurements](measurements.md#not-measured-yet), above all each kernel series alone.
4. Weeks of normal use without a surprise.

## After 1.0
Small things that are known and were left for later. The [guide](guide.md) says how it is today.
- **The time zone.** Times in the messages of the NAS and in the names of USB copies are world time (UTC). Nothing on the page sets another one.
- **The log as a download**, without names. Today only somebody with SSH gets it, and a published version has no SSH.
- **A link to the guide** on the page of the NAS.
- **Two sets of files:** if the disks in the NAS come from two different systems, the page should ask which one to go on with. Today it takes the first
  one, and the guide says to take the other disk out before.
- **Settings and files of the same day:** after both disks were used alone, the files are those of the disk that was used last, and the settings those
  that were changed last. Usually that is the same disk. If it is not, the page should say so.
- **Put back for others:** each person puts back their own deleted files, and only the owner those of somebody else. Perhaps whoever may change
  a folder should be able to do that as well.
- **Finished downloads** can be removed together with their files in every folder, also in one without a recycle bin.
- **A NAS that hangs for more than two seconds** just when somebody signs in to a folder says "wrong password", although the password is right.
  A second try works. It should say that it is busy. Seen in the emulator only.
- **More tests:** the five presses while something is being loaded, both disks gone while the VPN is on, and a new part for downloads while the
  old one is working.

## Later, if it stays small
- Warnings by e-mail or on the phone
- Copies to a backup disk, at fixed times

## Stage 2: running from the flash memory
Today the system lies on the disks and QNAP's system in the flash memory. Stage 2 would put featherNAS into the flash.

**What it would bring:** the NAS starts without any disk, and a disk that hangs cannot stop the start. Nothing else. It would not be
faster, and the disks can sleep already today.

**What it would cost:** QNAP's system is gone, and with it the way back that works today.

**How:** two copies of the system in the flash. If one is damaged or hangs, the NAS starts the other one, then the copy on the disks.
U-Boot itself is not changed, only its settings. This works in an emulator with the real U-Boot, also with power cuts at every step.

**The risks:**
- **Nothing of it has been tried on a real NAS**: not the button, and not whether our kernel can write this flash memory.
- If both copies are damaged and no disk has one, only the reset button helps. It makes U-Boot fetch a file from a PC and write it to
  the flash. U-Boot erases first and does not check the file, not even whether there is anything in it. The power must not fail during
  the few minutes that it takes, or you have to do it again.
- The installation and the way back need a disk with a copy that works. Without one, a power cut can leave nothing that starts.
- A wrong value in U-Boot's settings can make the NAS dead for everybody without a serial cable.

**So these come first:**
1. weeks with the present system without a problem
2. three tests that write nothing: read the flash memory, press the reset button while the PC refuses the file, and see whether the
   memory survives a restart by the watchdog
3. one new setting, with which the reset button starts our system **from the PC, without writing the flash**. Then the way back is
   tried before it is needed, and QNAP's system is still there
4. a test that our kernel can write one block that nobody uses, with the same content

If the button does not work, stage 2 will not be done. The software is there since December 2026, tested on files and in the
emulator only. It writes nothing by itself and only one step at a time. [What you would do and see](flash-memory.md), and
[how it works inside](../boot/docs/stage2-flash.md).

## Not planned
- Other models
- A photo gallery
