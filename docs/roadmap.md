# Roadmap

What is there, and what comes next, in this order. There are no dates.

## In 1.0
A simple file server for one home:
- shared folders for Windows, with a list of people for each, and rules for single folders
- a mirror of two disks, or one large area, or two separate ones
- one page for everything: files, people, disks, settings, and one recycle bin for 30 days
- a USB stick is copied, only what is new on it
- torrents, through your own VPN or without, off until you switch them on
- signed updates after a click, and a way back to the version before

**New in 1.1:** much faster copies, signatures as a setting, and choosing on the page what to copy from a USB stick.

**Next:** reaching the NAS [from anywhere with Tailscale](guide.md#from-anywhere-with-tailscale), off until you switch it on.

What of it has run on the real NAS and what only in the emulator is in the [README](../README.md#what-works), how to use it in the [guide](guide.md).

**In 1.0, but not for use yet:** the [last step](#the-last-step-into-the-flash-memory) of the installation. No real NAS has done it.

## Next: prove what is there
1. Try on the real NAS what only the emulator has seen so far: the copy button with USB sticks, the fan, disks that sleep, a disk that is
   replaced, and an installation with a published version by the guide.
2. Try other devices: a Mac, phones, and several computers at once. And Tailscale on the real NAS: from another network, for some weeks, and how fast it is.
3. Measure what is still open in the [measurements](measurements.md#not-measured-yet), above all each kernel series alone.
4. Weeks of normal use without a surprise.

## The last step: into the flash memory
featherNAS is a full replacement for QNAP's system. Today it starts from the disks, and QNAP's system is still in the flash memory: the installation begins
there, and it is the emergency way back. The last step of the [installation](install.md#14-into-the-flash-memory) puts featherNAS into its place, twice.

**What it brings:** the NAS starts without any disk, a disk that hangs cannot stop the start, and QNAP's system, which lets anybody in the network erase
the disks, is gone. It does not get faster.

**Where it stands:** the software is finished since December 2026 and tested in an emulator with the real U-Boot, also with power cuts at every step.
**No real NAS has done it yet.** It writes nothing by itself and only one step at a time. U-Boot, the start program, is not changed, only its settings.

**These tests on a real NAS come first:**
1. some time with featherNAS on the disks without a problem. The tool asks for three days without a restart by itself, weeks are better
2. three tests that write nothing: read the flash memory, press the reset button while the PC refuses the file, and see whether the
   memory survives a restart by the watchdog
3. one new setting, with which the reset button starts our system **from the PC, without writing the flash**. So the emergency way is tried before it is
   needed
4. one block that nobody uses, written by our kernel with the same content

**If the reset button does not work, the last step is not done.**

**The risks:**
- It goes one way. Afterwards QNAP's system only comes back from the owner's own backup.
- If both copies are damaged and no disk has one, only the reset button helps. It makes U-Boot fetch a file from a PC and write it to
  the flash. U-Boot erases first and does not check the file, not even whether there is anything in it. The power must not fail during
  the few minutes that it takes, or you have to do it again.
- While it is done, and on the way back, a disk with a copy that works has to be in the NAS. Without one, a power cut can leave nothing that starts.
- A wrong value in U-Boot's settings can make the NAS dead for everybody without a serial cable.

[What you would do and see](flash-memory.md), and [how it works inside](../boot/docs/stage2-flash.md).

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
- **Rare cases in the recycle bin.** A file whose name got a number there, such as `a (2).txt`, comes back with that name. If somebody sets the clock
  back and right again between a question and the yes, something that was deleted in between can go with the rest. A folder that was moved into the bin
  by hand, without a note, is not told apart from what was deleted in it before. `share empty-bin NAME sure` over SSH asks nothing.
- **A power cut while a finished download is handed over** can leave a second folder "Left from a download" beside it. Nothing is lost, and it can be
  deleted.
- **The card in the reader exchanged during a copy:** the warning about the first card is gone after two seconds. The page should keep it.
- **More tests:** the five presses while something is being loaded, both disks gone while the VPN is on, and a new part for downloads while the
  old one is working.

- **Tailscale:** a server of your own can only be chosen over SSH. Nobody has tried Headscale yet.

## Later, if it stays small
- Warnings by e-mail or on the phone
- Copies to a backup disk, at fixed times

## Not planned
- Other models
- A photo gallery
