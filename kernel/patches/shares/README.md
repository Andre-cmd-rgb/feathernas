# Recycle bin and rules for folders

What patches 15 to 17 do is in [rules.md](rules.md), 18 is [below](#end-the-sessions-of-one-person), and so are
21 to 23 ([a PC that stands still](#a-pc-that-stands-still)). The rest of this page is about the recycle bin.

23 commits for Linux 6.18.71. Apply with `git am kernel/patches/shares/*.patch` after `fixes/`. The first 21 also apply together with
`dataplane` and `crypto`, every order gives the same source. Patches 22 and 23 need `dataplane` before them. ksmbd-tools stays as it is.
Reviewed and tested in the emulator on 24 December 2026, also with a real Windows 11 as the client. The recycle bin and the rules have been used on the
real NAS since. Patches 18 to 23 are newer: they have seen neither the NAS nor a real Windows yet.

ksmbd has no recycle bin: a deleted file is gone. There is nothing to take over from upstream: neither the ksmbd
source of 24 December 2026 nor a web search shows any work on it.

## How it works

| | |
|---|---|
| On | the share has a real folder `Recycle bin` at its root. No setting, works at once |
| Off for all | `echo N > /sys/module/ksmbd/parameters/recycle_bin` |
| Where files go | `Recycle bin/<same path>`, then `name (2).ext`, `name (3).ext`, also if the name differs only in case |
| Delete in the bin | final |
| Time of deletion | ctime of the file |

The folder must have the same owner and mode as the share, `share bin NAME on` in the web helper does that.
Nobody can delete or rename the folder itself over the network, so the bin cannot be lost by accident.
In Explorer, "delete" on the folder empties it, the folder itself stays (tried with Windows 11).

## Every way to delete

| What the client does | What happens |
|---|---|
| Delete, by either of the two SMB methods | moved when the last handle is closed, as with a normal delete |
| Rename over a file | the old file is in the bin. The name exists at any time, also in a power cut |
| Hard link over a file | the old file is in the bin |
| Delete a folder in Explorer | the files are moved one by one, the empty folders are deleted |
| Overwrite, replace by copying, cut to zero | **not a delete.** The old content is gone, as with a local disk in Windows |
| Delete a named stream | only the stream is gone |
| Client loses the connection | files that were marked are moved |
| Somebody drags a folder into the bin | it is moved as a whole. The files in it keep their old ctime, so whoever empties the bin by age has to look at the folder as well |

## When it does not simply work

- **It cannot be moved** (rights, immutable, other file system inside the share): the delete is refused with
  "access denied" and the file stays. The check is made when the client asks. If it goes wrong later, at the last
  close, the client cannot be told any more: the file stays and there is a line in the kernel log.
- **Disk full**: a move needs no space for the data. If there is no room for the folders, files go into the bin
  itself. Deleting never destroys a file to make room. **To get space back, delete in the bin**, that always
  works. If the folders cannot be made and the bin is open to more people than the old folder, the client gets "disk full".
- **Two people delete the same file at once**: the second delete does nothing. What counts is whether the file was
  *opened* in the bin, not where it is a moment later.
- **Private folders**: a folder in the bin gets owner, mode, POSIX and Windows ACLs of the original. A folder with
  the same name but other rights is not used, `name (2)` is made instead. So nobody sees more than before, even
  if they put a folder there on purpose.
- **Symlinks** are never followed. If `Recycle bin` is one, the share has no bin.
- **Names** are cut to 255 bytes, never inside a character. A path that would get too long with the name of the bin
  goes into the bin itself.
- **Hard links**: only the deleted name moves.
- **`Report.txt` and `report.txt`** are the same file for Windows. With both in the bin it would show one content for
  both and could delete the wrong one, so the second becomes `report (2).txt`. Folders `Docs` and `docs` share one.
  This is not checked in folders with more than about 4000 deleted files, it would make deleting slow. Letters
  other than a to z need `CONFIG_UNICODE`, which the board's kernel has.
- **Another PC has just looked at the file**: Windows keeps it open for some seconds. It is asked to close it
  (patch 8), so the delete or the replacing rename works at once. If a program really uses the file, the client
  gets an error as before.
- **Races**: if a folder in the bin is renamed or removed meanwhile, the move starts again, up to 100 times.
- **File systems without hard links** (FAT): a replacing rename takes two steps there.

## Good to know

- Programs leave traces. Word is known to save by rename and delete, so each save should put an old version
  (`~WRL0001.tmp`) in the bin. Not tried with a real Word.
  Programs that save with `ReplaceFile` leave the old version as `f~RF1a2b3c.TMP`.
- Files that a program makes to be deleted again, like the lock files of Office (`~$letter.docx`), do not go into the
  bin (patch 13). Windows does not even send their last data.
- In a very busy moment (somebody deletes a file that somebody else is just replacing, while a third person moves
  the folder out of the bin) a file can end up there with two names. Both are complete.
- Explorer cannot open paths of more than 260 characters. `Recycle bin\` adds 12.
- The web helper does not go deeper than 100 folders. The kernel has no such limit.

## The patches

| # | What | From |
|---|---|---|
| 1 | a file entry could leak, and its share modes with it | mainline 2f15dcd0d4b5, Aleksandr Golovnya |
| 2, 3, 4 | **deleting a named stream could delete the whole file** | mainline 495ade881b5c, 445b2244b699 (Gael Blivet), 8dd5ca858d26 (Namjae Jeon) |
| 5 | the root of a share could be deleted | ksmbd-for-next fb02673f34b2, Ukhyeon Lee |
| 6 | a file that somebody has open cannot be replaced, as in Windows | mainline 6a8292d379d6, ChenXiaoSong |
| 7 | **a rename and a close at the same time could hang the server for good** | mainline 0b5e77f6ee36, Ian Bridges |
| 8 | a file that another PC only keeps open could not be deleted or replaced for some seconds | new |
| 9 | without access and with encryption, the client got garbage instead of "access denied" | new |
| 10 | a file that is linked to its own name was destroyed | new |
| 11 | preparation, no change | new |
| 12 | the recycle bin | new |
| 13 | files made to be deleted again (lock files of Office) do not go into the bin | new |
| 14 | a file system that is read-only after a disk error is "write protected" for the client, not "unexpected I/O error" | new |
| 15 | a folder in a share can have [rules of its own](rules.md) | new |
| 16 | new rules also count for what is under way: open files, files that are marked to be deleted | new |
| 17 | the Security tab of Windows does nothing in shares with `force user`, instead of closing files to everybody | new |
| 18 | the connections of one person can be ended, and nobody else notices | new |

1 to 10 fix bugs that ksmbd in 6.18.71 has with or without a bin. 9 and 10 are still open upstream, 8 partly. Three more
that were found on the way are in `fixes/` now (0003 to 0005). The new
commits have no Signed-off-by: a person has to review and sign them before they could go upstream.

## End the sessions of one person

`echo NAME > /sys/class/ksmbd-control/end_sessions`, as root. ksmbd asks for an account and its rights only when somebody connects. So
after a change, `feather-ctl` tells ksmbd.mountd, waits until it has read everything, and writes the name here.

- **When the write returns without an error, it is over**: no request of this person is being worked on, their files are closed, and
  what was still waiting to be sent is thrown away. Data that has left the NAS cannot be called back.
- **Also a sign-in at the same moment.** One that was checked against the old account is ended, however late. One that begins after
  that is checked against the new one.
- **All their connections**, also several from one PC. "Multi channel" is off on the NAS. The patch takes care of it, but that is not tested.
- **Several people over one connection**: ends for all of them. Windows can do that if two people use one PC at the same time.
- **Also if a request hangs**, for example if the person was just opening a file that another PC has to give back first, and that PC does not
  answer. The connections of the person in this write end at once all the same. After six seconds the writer gets an error, and `feather-ctl`
  restarts the file server for everybody, as before this patch.
- **Several people**: one write for each name, all at the same time. One after the other, the second one would go on for as long as the first
  write waits.

Tested by `others_keep_copying` and `hanging_request` in [tests/tests.py](../../../tests/tests.py), in the emulator only.

## A PC that stands still

Wireless that is gone for some seconds, or a PC whose disk is busy, must not cost a copy. Before, the NAS gave up a connection after
5 s in which the PC took nothing, and after 21 s in the middle of something that the PC sends. Now both are 30 s from the last byte that
has moved. How long the PC waits is up to the PC: 60 s is what Microsoft documents for Windows, smbclient waits 20 s unless told otherwise.

Others must not pay for that. The limit is 5 s, in both directions, and the time that has passed counts, as soon as

- somebody opens or changes a file that the PC keeps open and has to give back first (an oplock or a lease),
- somebody waits for a range of a file that the PC has locked,
- the PC comes back with a new connection, which takes the place of the old one,
- more than 256 answers or 64 MB wait to be sent, on all connections together. Each one keeps a worker of the file server.

If all places for connections are taken, a new one gets the place of the one that has stood still for the longest time, if that is more
than 5 s. A change of rights, a restart of the file server and an update end a connection at once.

**Two people and one file (patch 23).** Whoever has a file for themselves is asked to give it back when somebody else opens it. Between two
messages, a PC that is away looks like one that just has nothing to say, so the NAS waits 35 s for the answer. If nothing has moved
on the connection either, it ends, the files of that PC are closed, and only then the other one is let in. The PC gets an error if it goes on. Before, it could go on writing, and
the file had parts of both. Durable handles are switched off on the NAS. If somebody switches them on: none is kept for such a PC.

A PC that is at work is never cut off for that, for example if it has much to write before it can answer. After five minutes the other one
hears that the file is in use. If several wait for the same file, they get it one after the other.

| Emulator, seconds | before | with 21 to 23 |
|---|---|---|
| nothing gets through the network for 8 s | the copy from the NAS is over | goes on |
| the PC stands still for 25 s | a copy is over | goes on |
| somebody else wants to write a file that this PC has open, and is just writing | waits 22 | waits 5 |
| the same, and the PC is between two requests | waits 35, and the PC may write again later | waits 35, and the PC may not |
| the PC never comes back | given up after 5 | after 30 |

Tested by `standing_still` and `whose_file`, in the emulator only.

## Tests

See [tests/README.md](tests/README.md).
