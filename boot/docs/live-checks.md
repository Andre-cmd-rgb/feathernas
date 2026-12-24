# Checks on the live NAS before the install

**Results, 24 Dec 2026** (QTS 4.1.3, kernel 3.4.6)
- Part A: everything as required. Disk names are the reverse of the controller ports (`sdb` is port 0), and
  the eSATA controller comes first. Nothing here goes by disk names any more.
- B1: the chip's watchdog reset the box about 20 s after its program was frozen, and QTS came back by itself.
- B2: **no PIC watchdog**: still running more than 7 minutes after `pic_raw 104`.
- kexec: not available in the QTS kernel, so the first start has to go through U-Boot.

For the lead, over SSH as `admin` while QTS runs. Do not paste MAC addresses or serial numbers into the repo.

## Part A: only reads
One block, please send me the whole output.

```sh
echo "== 1 who";     id -u; uname -r; cat /etc/default_config/BOOT.conf; getcfg System Model; getcfg System Version; ls -l /bin/sh /bin/busybox
echo "== 2 cpu";     grep -i 'processor\|hardware' /proc/cpuinfo; cat /proc/cmdline
echo "== 3 flash";   cat /proc/mtd; for f in flags size erasesize type name; do echo "$f: $(cat /sys/class/mtd/mtd4/$f 2>&1)"; done; dmesg | grep -i 'm25p\|spi0\|mtd' | head
echo "== 4 bootcmd"; cat /etc/init.d/check_bootcmd.sh; grep -l 'ubootcfg\|mtdblock4\|bootcmd' /etc/init.d/* /etc/rcS.d/* /sbin/*.sh 2>/dev/null
echo "== 5 pic";     grep -n 'pic_raw 103\|pic_raw 104\|qwatchdogd' /etc/init.d/*; ls -l /sbin/pic_raw /sbin/qwatchdogd /dev/watchdog /dev/pic; ps | grep -i 'picd\|qwatch' | grep -v grep
echo "== 6 disks";   for d in sda sdb; do ls -l /sys/block/$d; echo "$d $(cat /sys/block/$d/size) $(cat /sys/block/$d/queue/logical_block_size)"; for p in 1 2 3 4; do echo "$d$p $(cat /sys/block/$d/$d$p/start) $(cat /sys/block/$d/$d$p/size)"; done; done
echo "== 7 ata";     dmesg | grep -i 'ata[0-9]*[:.]\|sata_mv' | head -20
echo "== 8 mem";     cat /proc/swaps /proc/mdstat; grep 'Mem\|Cached' /proc/meminfo; for m in /sys/block/md*; do echo "$m $(cat $m/md/array_state) $(cat $m/md/metadata_version)"; done
echo "== 9 tools";   busybox 2>&1 | tail -30; echo -n 123456789 | busybox gzip -c | busybox tail -c 8 | busybox hexdump -v -e '1/1 "%02x "'; echo
echo "== 10 end"
```

What I need from it:

| Block | Must be | Otherwise |
|---|---|---|
| 4 | `check_bootcmd.sh` compares only with `xcp.b` and `xcp.l` | **stop**: QTS could overwrite our settings at every start |
| 3 | `mtd4` erase size 262144, flags with the 0x400 bit (writable) | stop |
| 5 | a line `pic_raw 103` | the PIC watchdog question stays open |
| 6 | `sdX2` starts at 1060296 and has 1060284 sectors on both disks | stop, the boot area would be in the wrong place |
| 6, 7 | `sda` is `ata1`, `sdb` is `ata2` | tell me, `boot-ctl` maps disks that way |
| 9 | `26 39 f4 cb 09 00 00 00` | stop, the checksum trick does not work there |

Then copy the bundle to `/tmp/f` and run the preflight. It only reads and uses a temporary folder in `/tmp`:

```sh
cd /tmp/f && sh preflight.sh mtd4.bin
```

## Part B: two tests that prove self-recovery. Not read-only, your decision
Nobody can press a button tonight, so it is worth knowing for certain which watchdog works **on this
box**. Both tests end in a hard reset of a healthy QTS with **stock** flash settings, so QTS simply starts
again. They change nothing. The disks are due to be wiped anyway. Risk: if a reset turned out to be a
power-off, the box would stay off until morning, undamaged, with QTS as before.

Do them before the flash write. First `sync`, and check that nobody uses the NAS.

**B1, the chip's own watchdog** (our kernel depends on it). Freeze the QTS program that feeds it:
```sh
sync; date; kill -STOP $(pidof qwatchdogd)
```
Expected: the connection dies within about a minute, QTS answers again after 3 to 4 minutes. That proves
that a watchdog reset restarts this board by itself. If nothing happens within 3 minutes:
`kill -CONT $(pidof qwatchdogd)`, and tell me.

**B2, the PIC watchdog** (covers a hang inside U-Boot too). U-Boot sends the same byte at every start:
```sh
sync; date; pic_raw 104
```
Expected if this PIC has it: a reset after 5 minutes, QTS is back about 9 minutes after the command. If the
NAS still runs after 7 minutes, this model has no PIC watchdog: send `pic_raw 103` and tell me.
