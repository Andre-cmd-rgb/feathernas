# featherNAS in the flash memory: what you do and what you see

This is the last step of the [installation](install.md#14-into-the-flash-memory), for the owner of a TS-219P+ on which featherNAS already runs from the
disks. It puts featherNAS into the flash memory, twice, in the place of QNAP's system. How it works inside is in
[stage2-flash.md](../boot/docs/stage2-flash.md).

> **No real NAS has done this yet.** Do not do it alone, and not before the [roadmap](roadmap.md#the-last-step-into-the-flash-memory) says that it has worked.
> Nothing here happens by itself or with an update. Each step needs your own yes, and between them everything can stay as it is for as long as you like.

## What you get
The NAS starts without any disk, a disk that hangs cannot stop it from starting, and no page of QNAP can appear any more. It does not get faster.

**Read this before you say yes to step 4:**
- **QNAP's system is gone then.** It only comes back from your backup.
- featherNAS is stored four times then: twice in the flash memory and once on each disk. **Any one of them is enough to start.**
- **If both copies in the flash memory are damaged and no disk with featherNAS is in the NAS, nothing starts any more.** The files on your disks are
  not touched by that.
- Then only the small reset button at the back helps, with a PC, a cable and the backup from that PC. Nobody has tried it on a TS-219P+ yet.
- So the disks stay in the NAS, and the backup stays on your PC and in one more place.

## Before you begin
| | Why |
|---|---|
| The [backup of the flash memory](install.md#2-save-the-flash-memory) on your PC, and a copy of it somewhere else | the last way back |
| The tests of the [roadmap](roadmap.md#the-last-step-into-the-flash-memory) have worked on your NAS, above all the reset button | without them there is no last way back. The tool cannot check this |
| Both disks in the NAS, and the page says that everything is fine | the disks start the NAS if something goes wrong on the way |
| featherNAS has run for three days without a restart by itself | the tool checks this |
| SSH works | all steps are commands. A published version has no SSH, only [your own build](install.md#your-own-build) |
| An hour in which nobody needs the NAS, for each step | the NAS restarts, and you may want to look twice |

**While a step writes, do not switch the NAS off.** If the power fails all the same, it starts from a disk or from the other copy, and you give the
same command again. It goes on where it was. This was tried in the emulator at every single write.

**One exception: step 3, and the very end of `flash-ctl back`.** They write the settings of the start program. If the power fails in that second, **QNAP's system starts, and
at every start from then on.** Set nothing up on its page: that erases the disks. Nothing is lost. After step 3: go on as [Newer settings](install.md#newer-settings-for-an-installed-nas)
says for a power cut during the write, at its end. When featherNAS runs again, do step 3 once more.

## The steps
Each time first **look**, then **do**. Looking never writes anything:

```sh
/usr/lib/feather/flash-ctl install              # says what is checked, and what the next step is
/usr/lib/feather/flash-ctl install --write      # does this one step
```

If a line begins with `NO`, nothing is written. The line says what is missing.

| | What it does | What you see | Then |
|---|---|---|---|
| **1** `save` | puts the whole old flash memory on both disks, for the way back | `next: ... (test)` | nothing |
| **2** `test` | writes one block that nobody uses with the same content as before | `written and read back in ... s` | nothing. **Note this time**, see below |
| **3** `env` | tells the start program to look for featherNAS in the flash memory first. There is none yet | `Restart now. It has to start as before.` | restart. Everything is as before. **Leave it like this for some days** |
| | ***Up to here QNAP's system is still there. Pull out both disks and it starts*** | | |
| **4** `copy2` | **takes QNAP's system away** and writes the first copy of featherNAS | first the warning from above. `--write` alone is refused, it needs `--write --qnap-ends`. Then `Restart now. It has to start from the flash memory, copy 2.` | restart. Name, people, folders and files are as before. Some days again |
| **5** `wrong` | writes the other copy **with a mistake on purpose** | `Restart now. Copy 1 has a wrong byte, so copy 2 has to start by itself.` | restart. The NAS comes back as always. That is the proof that the second copy really helps |
| **6** `right` | corrects the mistake | `Restart now. It has to start from copy 1.` | restart. Then `Complete.` |

**At the end:** switch the NAS off, take both disks out, switch it on. The page has to come, with your login. **The light is red then, and that is right:**
"The data disks cannot be started. Check that they are plugged in." Switch it off, put each disk back into its bay, switch it on. The red light is gone. In the Settings it says now: *Stored 4 times: twice in the flash memory and on both
disks.* That line comes about ten minutes after the start.

**If a disk was in another NAS before,** the old flash memory of that NAS may still be on it. Step 1 replaces it, and says so before. It may be the only one
that is left of it: if you still need the other NAS, take it to your PC first, with the command that stands there.

**If you see something else than this page says: stop.** Give no other command, leave the disks in, and ask. The NAS goes on running.

### How long it takes
Nobody has measured it on a real NAS, so there are no minutes here. Step 2 measures it on yours: a copy of the system is about 23 such blocks,
so steps 4 and 5 write for about **23 times the time of step 2**, and step 6 about as long as step 2. The checks before and after it come on top. A restart
takes as long as always.

What takes long is the waiting on purpose: some days after step 3 and after step 4.

## From when on is there no simple way back?
| You are | The way back |
|---|---|
| after step 1 or 2 | none is needed, nothing has changed |
| after step 3 | `flash-ctl back --write` puts the old settings of the start program back |
| **after step 4, 5 or 6** | **only your backup, the old flash memory.** As long as featherNAS runs and a disk can start it: `flash-ctl back --write` takes it from the disks. Otherwise the reset button and the backup on your PC |

`flash-ctl back` without `--write` only says what it would do. It writes the old flash memory back and needs no PC. Afterwards the NAS starts from the disks, as
before. If you want QNAP's system on it again, go on with [Restore from your backup](install.md#restore-from-your-backup).

## Later
| What happens | What the NAS does | What you do |
|---|---|---|
| A disk is replaced | the new one gets featherNAS and the old flash memory from the other disk | nothing |
| An update does not work | takes the version before | nothing |
| One copy in the flash memory gets damaged | starts from the other one, and writes the damaged one again by itself | nothing |
| **Both copies are damaged, a disk is in the NAS** | starts from the disk, with a red light and a message | **leave the disks in and do not switch it off.** `flash-ctl install`, and if it says `(repair)`, `flash-ctl install --write`. Restart. The rest happens by itself. One good disk is enough |
| Both copies are damaged, no disk is in the NAS | nothing starts | put a disk back in that was in this NAS, switch it on. If there is none: the reset button |
| "Do not switch the NAS off": the start program itself is damaged | goes on running | copy your files, ask for help on the project page. No tool here writes to the start program |
