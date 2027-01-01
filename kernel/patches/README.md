# Kernel patches

All series apply to Linux 6.18.71 with `git am -C2`, in this order. Only `fixes` is required. How to change a patch or add one:
[kernel/README.md](../README.md#change-something).

| Folder | What it does | Status |
|---|---|---|
| `fixes/` | Makes ksmbd work with Windows 11: correct signatures on every reply, unsigned requests refused when signing is required, no freeze when two PCs use the same file. 14 to 27: corrections of ksmbd that Linux has and 6.18.71 does not have yet, see below. Also for disks: one that does not answer does not stop the start (0010), a dying one does not hold up the others for minutes (0012), what the disks still have stays readable after all of them have refused a write (0013), and what was being written in a power cut is copied to a disk that comes back later (0028). While a disk catches up, nothing is written or noted on it where the other one cannot be read (0029), and after that the next start does not go on behind that place (0031). A disk that was just being added when the power failed is filled, and not taken for a complete one (0032). 36 to 40: more corrections of ksmbd | in every kernel, 0012, 0013, 0028 to 0032, 0036 to 0040 not on the NAS yet |
| `crypto/` | Signs large SMB3 messages with the chip's crypto engine instead of the CPU. More in [bench/crypto](../../bench/crypto/README.md) | reviewed, runs on the NAS |
| [`dataplane/`](dataplane/README.md) | Fewer memory copies when reading and writing files, network driver and cache fixes. Encrypted SMB needs it on this CPU | reviewed, runs on the NAS |
| [`shares/`](shares/README.md) | Recycle bin for deleted files, [rules for single folders](shares/rules.md), and fixes for deleting and renaming | runs on the NAS up to patch 17, with the recycle bin and the rules. 18 to 27 only in the emulator |
| `vpn/` | The encryption of the torrents' tunnel can get a low priority, so that file copies go first | only in the emulator |
| [`writes/`](writes/README.md) | Signed copies to the NAS with one memory copy less. Each patch has a switch | 0001 runs on the NAS, 0002 is off |
| [`fast/`](fast/README.md) | Less processor time for large copies: signed reading, receiving, long copies, large frames from single PCs. Each patch has a switch | [some run on the NAS](fast/README.md), the others are off |

## Corrections of ksmbd from newer Linux
6.18.71 is the newest 6.18, but its file server lacks some corrections that Linux itself (mainline) has. These are in `fixes/`, each with
the number of its original. When a newer 6.18 has one, `kernel-tree.sh` stops at that patch: then delete it here.

| Patch | Better | Mainline |
|---|---|---|
| 14 | a lock request that ends without the lock wakes whoever waits behind it | e023192d5b |
| 15 | an encrypted request needs a session with keys | 0d72130b48 |
| 16 | 64 logins on one connection at most | the limit of dc6aa1ba8b |
| 17 | a waiting request can be cancelled by its MessageId | the part about it of d12168084c |
| 18 | a login only replaces an earlier one of the same account | 5bb02246fb |
| 19, 20 | keys of accounts are compared with their length, and a short one is refused | e9c86c5885, 7b1a5b0913 |
| 21 | no connection if both sides remember another negotiation | 3d93907677 |
| 22 | which parts of a file are used is only told to who may read it | 3c707d4b3f |
| 23 | search patterns look at the name only, not at what is behind it in memory | f2b2f3791c |
| 24 | in a compound, each request has its own signature | 5d59dbe0a9 |
| 25 | a connection without a login ends after 20 s, and makes room if all places are taken, or all of its address | ours |
| 26 | a request that ends without an answer gives its credits back | 4a0b782661 |
| 27 | the answer to a cancelled lock grants credits like any other | ours |
| 36 | a copy inside one file is right, also where the old and the new place overlap | fd309860ef |
| 37 | both places of such a copy have to be where a file can have data | 0480cee8cc |
| 38 | "please wait" is encrypted, if the request was. Some PCs end the connection otherwise | the part about it of 2a0e037648 |
| 39 | a copy that the NAS makes by itself says so if it does not fit on the disk | ours |
| 40 | a write behind the largest size of a file gets an answer, as an error | df35438ba9 |

Also in `fixes/`, for the disks: a new disk is accepted next to one that has a spot it could not store (0030, ours),
but not a disk of the mirror that has lost its list of such spots.
It has only run in the emulator.

## USB sticks are only read
Both are ours. Without them, "read-only" was a wish: a stick with a spot in a folder that cannot be read lost this folder for good when the
NAS looked at it.

| Patch | Better |
|---|---|
| 33 | FAT does not take a folder that cannot be read for a deleted one, and frees nothing on a file system that is only read |
| 34 | a write to a device that `blockdev --setro` has set read-only is refused. Linux only gives a warning |

`crypto`, `dataplane` and `vpn` are independent of each other and can be left out one by one. So can `shares`, but its last two patches need
`dataplane` before them. `writes` needs `crypto` and `dataplane`, and `fast` needs `writes`.

**Short names for new folders:** they all stand in the version of the kernel (`uname -r`), and that has room for 64 characters.

Speeds named in the patches are estimates until they have been measured on the real NAS. The measured
numbers are in [docs/measurements.md](../../docs/measurements.md).
