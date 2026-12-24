# QTS as the rescue system

## What QTS does with disks it does not know
Looked at in two ways: QNAP's start scripts, and its own programs (`config_util`, `storage_boot_init`)
run in a closed test environment with fake disks, where every tool that could write only left a note.
The programs and scripts are from the public firmware 4.3.3 for the same model, because 4.1.3 is no longer
offered. On the live NAS (4.1.3) only `check_bootcmd.sh` and the watchdog lines were compared, and match.
**Before the data disks are wiped** the same test should run once with the programs of the live NAS.

| Step at start | On a disk it does not know |
|---|---|
| `config_util 1`, `4`, `0` | tries `mount -t ext3 -o ro /dev/sdX1` on both disks and reads `sdX4`. **Writes nothing** |
| no volume `md9` found | takes the rescue path: network, web page, SSH from flash. No swap, no mirrors |
| `run_burntest` | tries `mount -t ext3 /dev/sda1`, this time writable, to look for a QNAP test disk |
| `storage_boot_init 3`, `4` | reads QTS's settings in flash, no disk |
| kernel | joins mirrors by itself only from partitions of type `fd` with old (0.90) metadata |
| setup wizard, "initialize" | **erases the disks.** Only if somebody clicks it |

## How our layout stays safe
| Rule | Why |
|---|---|
| Partition 1 (sector 1966080, 64 MB) is our boot area, raw, type `da` | `mount -t ext3` fails: at the place of a file system header there are zeros |
| Partition 2 from 1 GB on, type `da`, mirror with metadata 1.2 | the QTS kernel does not join it, QTS does not look at it |
| No partitions 3 and 4, no type `fd` | those are the ones QTS uses |
| Old QNAP mirror headers are erased when the disks are set up | otherwise QTS could still find `md9` or `md0` |

While QNAP's own partitions still exist (during the install), our area lies inside QTS's swap mirror `md2`.
Seen on the live NAS:
- QTS makes `md2` anew at every start, with one disk, then copies that half over the other one (90 to 105 s
  after the start). Both halves hold the same image. The markers may differ, and then one disk's win. That
  cannot break the "once only" rule: the copy happens only while QTS runs, and U-Boot has armed the markers
  again on the way to QTS anyway. Every combination that can result was tested (`tests/test_uboot.py`).
- `mdadm` writes its header at sector 1060264 of the partition, our area ends at 1036856. `mkswap` writes the
  first 4 KB.
- QTS fills swap from the front, our area begins after 442 MB, and none was in use. If QTS ever swapped that
  far, a marker sector would no longer be one of our four words, so U-Boot would neither use nor write it, or
  the image checksum would be wrong. Both end in QTS.

All of this is over once the disks have our own partitions: then there is no `md2`.

## Can QTS undo our settings?
`check_bootcmd.sh` runs at every start and rewrites `bootcmd` if its first word is `cp.b` or `cp.l`. Ours is
`run`. Checked on the live NAS; the preflight checks it again. QNAP's own tool `ubootcfg` reads our block
completely and writes it back unchanged. A firmware **update** of QTS was not looked at: do not update it.

## The rescue system in practice
- Address from DHCP, otherwise 169.254.100.100. Web page on port 8080 or 80, SSH on port 22, both with
  QNAP's default login, because its settings were on the disks. Keep it off untrusted networks.
- `scp` is missing. Copy with `ssh admin@NAS 'cat > /tmp/x' < x`.
- Everything in it is in RAM. The next restart starts featherNAS again.
