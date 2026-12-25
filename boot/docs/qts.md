# QTS, while it is still there

QTS is QNAP's system. The installation of featherNAS begins in it, and until the [last step](../../docs/install.md#14-into-the-flash-memory) removes it from the
flash memory it is the emergency way in. After that step this page is only about a NAS whose backup was restored.

## Can a start of QTS damage your files?
**Not by itself, as long as only featherNAS disks or empty disks are in the NAS.** In two cases it can:

| Case | What happens | So |
|---|---|---|
| **A disk with a QNAP system is in the NAS too**: from another QNAP, or your own old QTS disk | QTS starts from that disk and takes the other one for a new, empty one. It gives it new partitions **without asking**, about 80 to 95 s after the start in the test, whichever bay it is in | never put such a disk next to a featherNAS disk. [Wipe it on another computer first](../../docs/install.md#wipe-a-qnap-disk-on-another-computer) |
| **Somebody uses QTS's setup** on its web page | it erases the disks. **It asks for no password**: anybody in the same network can do it while QTS runs | use QTS only with a cable straight from the PC, or in a network where you trust everybody. Set nothing up there. If it appears without your asking, pull the plug |

Looking at the web page and at all pages of the setup wrote nothing.

## How this was tested
On 24 December 2026, with the QTS 4.1.3 of the owner's NAS: the complete system from its flash memory, with its own
programs and start scripts, ran in an emulator. Every program start was logged. Every write to a disk would have gone to a
separate file, and the kernel's own counters were read as well.

The disks were made by our `disks setup` inside our own image, with files on them: a mirror (3 GB), and a mirror whose
first comparison was not finished, `stripe` and `separate` (1 TB each).

17 runs, each a full start up to the login prompt, **0 bytes written in all of them**:
- both disks, only the first, only the second, one with an empty replacement disk
- the second disk or an empty disk plugged in while QTS ran, pulled, and plugged in again
- the reset button for 5 and 13 seconds, the power button with the whole shutdown
- by hand: `config_util` 0, 1, 2, 4, `storage_boot_init` 1 to 9, `init_disk.sh start` and `stop`,
  `shutdown_check.sh`, and what QTS does after a power failure with a UPS

In none of them did QTS start a program that makes partitions, file systems, mirrors or swap, or one that erases a mirror
header. As a counter-check, the test did notice the writes in the two cases above.

## What QTS does with our disks
| Step at start | On our disks |
|---|---|
| `config_util 1`, `4`, `0` | tries `mount -t ext3 -o ro` on partition 1 of both disks. Fails, writes nothing |
| no QNAP system (`md9`) found | takes the rescue path: network, web page, SSH from flash. No swap, no mirrors |
| `mountall` | looks for a QNAP mark in partition 4, which our disks do not have |
| `run_burntest` | tries `mount -t ext3 /dev/sda1`, this time writable, to look for a QNAP test disk. Fails, writes nothing |
| `storage_boot_init 3`, `4` | read QTS's settings in flash, no disk |
| `picd`, `hotswap` | notice a plugged disk, and leave it alone because QTS has no volume |

`storage_boot_init 1` is the dangerous one. It gives new partitions to every disk without a QNAP mark, but only when QTS has
found its own system on a disk. That is the first case above.

## How our layout stays safe
| Rule | Why |
|---|---|
| Partition 1 (sector 1966080, 64 MB) is our boot area, raw, type `da` | `mount -t ext3` fails: at the place of a file system header there are zeros |
| Partition 2 from 1 GB on, type `da`, metadata 1.2 | QTS never looked at it. By its source, QNAP's kernel joins only partitions of type `fd` with old (0.90) metadata |
| The file system uses `metadata_csum_seed` | the ext4 driver of this QTS refuses it, even read-only (read from its machine code) |
| No partitions 3 and 4 | those are the ones where QTS looks for its volumes |
| Old QNAP mirror headers are erased when the disks are set up | otherwise QTS could still find `md9` or `md0` |

## Not tested
- **QNAP's own kernel.** Its programs ran on Linux 6.18 in the emulator. What its kernel 3.4.6 does with our disks was only
  read in its source and machine code.
- **One of our disks plugged in while QTS runs normally from a QNAP disk.** Nothing was written within 96 s, but QTS did not
  react to the plug at all, so this proves nothing. By its code it can erase the disk. Do not do it.
- A QNAP disk at the eSATA or USB port together with our disks. Do not do it either.
- QNAP's program Qfinder. By its code it can erase the disks too, with the administrator's password, which is QNAP's default
  one in the rescue system.
- A firmware update of QTS, and QTS running for days. The longest run took 16 minutes.
- A boot area with images in it. The test disks had an empty one. QTS only looks at its first sectors, which are the same.

## During the install
While QNAP's own partitions still exist, our area lies inside QTS's swap mirror `md2`.
Seen on a real NAS:
- QTS makes `md2` anew at every start, with one disk, then copies that half over the other one (90 to 105 s
  after the start). Both halves hold the same image. The markers may differ, and then one disk's win. That
  cannot break the "once only" rule: the copy happens only while QTS runs, and U-Boot has armed the markers
  again on the way to QTS anyway. Every combination that can result was tested (`boot/tests/test_uboot.py`).
- `mdadm` writes its header at sector 1060264 of the partition, our area ends at 1036856. `mkswap` writes the
  first 4 KB.
- QTS fills swap from the front, our area begins after 442 MB, and none was in use. If QTS ever swapped that
  far, a marker sector would no longer be one of our four words, so U-Boot would neither use nor write it, or
  the image checksum would be wrong. Both end in QTS.

All of this is over once both disks have our own partitions: then there is no `md2`. **Set up both disks in one go.** With
only one of them set up, the other still holds a QNAP system, and that is the first case at the top.

## Can QTS undo our settings?
`check_bootcmd.sh` runs at every start and rewrites `bootcmd` if its first word is `cp.b` or `cp.l`. Ours is
`run`. Checked on a real NAS; the preflight checks it again. QNAP's own tool `ubootcfg` reads our block
completely and writes it back unchanged. A firmware **update** of QTS was not looked at: do not update it.

## QTS without its disks, in practice
- Address from DHCP, otherwise 169.254.100.100. Web page on port 8080 or 80, SSH on port 22 with
  QNAP's default login, because its settings were on the disks. Keep it off untrusted networks.
- `scp` is missing. Copy with `ssh admin@NAS 'cat > /tmp/x' < x`.
- Everything in it is in RAM. The next restart starts featherNAS again.
