# What to try next on the NAS

For `dataplane/` 0020 to 0027, `writes/` and `fast/` in `kernel/patches/`. What the NAS has shown to be right and faster is **on** after a
start: 1024 receive buffers, and what `/etc/sv/ksmbd/run` switches on (`direct_write_signed`, `read_pages`, `rx_build_skb`).
For a comparison switch it off first. Everything else is off. Each switch works at once, without a restart.

**Never change flow control, the number of buffers or the MTU while something is copied, with a kernel that does not have
"do not send into rings that are being freed" (dataplane 0021). It crashes the NAS, plain Linux too.** `smbwatch` refuses then.

One at a time, a short integrity test after each, then set it back.

`P=/sys/module/ksmbd/parameters`. `smbwatch` (`nas/build.sh`) prints one line every half second.
`smbwatch stats` says which packets were lost since the start, and which ones were only of no interest.

## Known so far (24 December 2026, signed copies of 600 MB)

| | |
|---|---|
| From the NAS | the crypto engine is the limit: 77 MB/s in `bench.sh engine`, 75 in real copies. How a message lies in memory makes no difference |
| To the NAS | the processor is the limit: 54 to 60 MB/s with 5 to 15 % idle |
| Room for received packets | with 128 buffers 1092 packets were lost in the first half second, with 1024 at most 11 |
| Lost packets from the NAS | 1 to 3 %, more when the PC is busy. Then the speed falls to 10 to 30 MB/s with 80 % idle |

## 1. The new kernel, nothing switched on

`bench.sh verify`, `Test-Integrity.ps1`, one copy each way. `./smbwatch ring` has to say 1024.

## 2. Flow control, copies from the NAS (dataplane 0024)

`./smbwatch pause` shows the state. **`./smbwatch pause on` takes the link down for about three seconds**, SSH survives that.
It must then say "the other side can pause us" and "obeying pause frames: on". If it says "cannot", the PC does not offer it:
check "Flow Control" in the properties of the adapter. The USB adapter used so far cannot, so there step 3 is the way.

Copy 600 MB from the NAS, once with an idle PC and once with a busy one. `resent` should fall to about 0 and `xoff` should rise.
The gain is with the busy PC, an idle one is at the limit of the engine already. If `xoff` stays 0, the PC never asks for a pause,
and this does nothing. Back: `./smbwatch pause off`. For every start: `mv643xx_eth.rx_flow_control=1` on the kernel command line.

One test of the safety net: start a copy and put the PC to sleep. The NAS has to stay alive. The kernel log may say
"no flow control until the link has been away", and the link then goes down for a moment.

## 3. If 2 does not cure it: smaller bursts, copies from the NAS (dataplane 0026)

With `pause off`. Each works for the running connection.

| Command | Try | Off |
|---|---|---|
| `echo 64 > $P/send_window` | 48, 64, 96, 128 (KB on the way at once) | 0 |
| `echo 70 > $P/send_rate` | 60, 70, 80 for signed, 95, 105 for unsigned copies (MB/s, evenly spaced) | 0 |

Good is what makes `resent` almost 0 without a lower speed.

## 4. recv_batch, copies to the NAS (dataplane 0020)

`echo 65536 > $P/recv_batch`, copy 600 MB and more to the NAS several times, also with several files at once.
It must never stand still. Look at `sys` and at MB/s. Off: `echo 0`. If it gains nothing, leave it off for good.

## 5. Signed copies to the NAS with one copy less (`kernel/patches/writes`)

**First right, then fast.** On the NAS:

```
P=/sys/module/ksmbd/parameters
echo Y > $P/direct_write_signed
echo 100000 > $P/sign_check        # the next 100000 signatures are computed by the processor as well
```

On the PC `.\Test-Integrity.ps1 -Share \\ADDRESS\NAME`, then several GB, hashes compared on the NAS after
`echo 3 > /proc/sys/vm/drop_caches`. Then on the NAS, where nothing may be printed:

```
dmesg | grep -iE "bad smb2 signature|wrong signature"
```

While `sign_check` counts down, the processor checks the very memory that it copies to the file. After that only the engine
checks, which reads the memory past the caches. **So a mistake with the caches would then be found by a hash, and by nothing else.**

**On and off, the same file of 3 GB each time.** `smbwatch` shows `in`, `sys` and `idl` meanwhile:

| | On the NAS before the copy |
|---|---|
| off | `echo 0 > $P/sign_check; echo N > $P/direct_write_signed` |
| on | `echo 0 > $P/sign_check; echo Y > $P/direct_write_signed` |
| on, with an early start of the engine | `echo Y > $P/verify_early` on top of it |

Off, on, off, on: a difference counts only if it is there twice. Each switch works from the next request on, also in the middle
of a copy. `sys` should be lower, MB/s higher, and kcompactd gone from `top`.

`verify_early` is for programs with one request at a time and for many middle-sized files. A copy of one large file should
not change with it.

Afterwards `echo N > $P/verify_early; echo Y > $P/direct_write_signed`, as after a start.

## 6. Unsigned copies

For people who switch signing off in Windows. From a Linux PC no setting has to be changed:
`integrity.sh -m off ...`, then `smbclient --client-protection=off` with one large file each way, and `smbwatch` on the NAS.

| | Path | Expected limit |
|---|---|---|
| From the NAS | `splice_read`, no copy | the disk. `sendfile` alone reached 118 MB/s with 81 % idle |
| To the NAS | `direct_write`, one copy | the processor. Compare with `echo N > $P/direct_write` |

Look at the same things: `resent` and `drop`. At the higher speed flow control matters more than with signing.

## 7. Less processor time for large copies (`kernel/patches/fast`)

**First right, then fast**, as in 5, and one switch at a time: on, `Test-Integrity.ps1`, some GB with hashes compared on the NAS after
`echo 3 > /proc/sys/vm/drop_caches`, then the speed. Off, on, off, on with the same file of 3 GB, and a difference counts only if it is
there twice. Look at `sys`, `si`, `idl` and `drop` of `smbwatch`, not only at MB/s. **A hash that is wrong once: switch it off, keep both
files, and do not go on.**

`N=/sys/module/mv643xx_eth/parameters`

| | Copy | On | Off | Better is |
|---|---|---|---|---|
| a | from the NAS, signed | `echo Y > $P/read_pages` | `echo N > $P/read_pages` | less `sys`. The engine is the limit at 77 MB/s, so MB/s may stay the same |
| b | to the NAS, signed | `echo Y > $N/rx_build_skb` | `echo N > $N/rx_build_skb` | less `si`, more MB/s |
| c | to the NAS, 3 GB | `echo Y > $P/write_dontcache` | `echo N > $P/write_dontcache` | the same speed after 400 MB as before, `dirty` stays small |
| d | to the NAS, large frames | see below | see below | less `si`, more MB/s |

- a: also watch `echo 100000 > $P/sign_check` and `dmesg | grep -iE "bad smb2 signature|wrong signature"`, where nothing may be printed.
- b: the 1024 buffers that are in the ring are used up first, that takes less than a second of a copy.
- c: it may also be slower, because the disks are asked earlier and more often. Then it stays off.
- d: a PC with ordinary frames gets only half the window with it, so do not leave it on for one. Only if the adapter of the PC can do large frames ("Jumbo Packet" in its properties) and any switch in between passes them. The
  second and third command restart the port, the link is away for some seconds and SSH survives it. `ADDRESS` is the PC:

```
echo 3700 > $N/rx_frame_size
ip link set eth0 mtu 1499
ip link set eth0 mtu 1500
ip route add ADDRESS/32 dev eth0 mtu 1500 advmss 3660
```

  Then connect anew from the PC, a connection that exists keeps its size. Back: `ip route del ADDRESS/32`, `echo 0 > $N/rx_frame_size`,
  and the two commands with `mtu` again.

After a restart of the NAS everything is as it was before.
