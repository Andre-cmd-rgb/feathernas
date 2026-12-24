# What to try next on the NAS

For `dataplane/` 0020 to 0025 in `kernel/patches/`. Steps 3 and 5 need patches that are still being tested. Apart from the 1024 receive buffers everything new is
**off** after a start, and each switch works at once, without a restart.

**Never change flow control, the number of buffers or the MTU while something is copied, with a kernel that does not have
"do not send into rings that are being freed" (dataplane 0021). It crashes the NAS, plain Linux too.** `smbwatch` refuses then.

One at a time, a short integrity test after each, then set it back.

`P=/sys/module/ksmbd/parameters`. `smbwatch` (`nas/build.sh`) prints one line every half second.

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
check "Flow Control" in the properties of the adapter.

Copy 600 MB from the NAS, once with an idle PC and once with a busy one. `resent` should fall to about 0 and `xoff` should rise.
The gain is with the busy PC, an idle one is at the limit of the engine already. If `xoff` stays 0, the PC never asks for a pause,
and this does nothing. Back: `./smbwatch pause off`. For every start: `mv643xx_eth.rx_flow_control=1` on the kernel command line.

One test of the safety net: start a copy and put the PC to sleep. The NAS has to stay alive. The kernel log may say
"no flow control until the link has been away", and the link then goes down for a moment.

## 3. If 2 does not cure it: smaller bursts, copies from the NAS (not released yet)

With `pause off`. Each works for the running connection.

| Command | Try | Off |
|---|---|---|
| `echo 64 > $P/send_window` | 48, 64, 96, 128 (KB on the way at once) | 0 |
| `echo 70 > $P/send_rate` | 60, 70, 80 for signed, 95, 105 for unsigned copies (MB/s, evenly spaced) | 0 |

Good is what makes `resent` almost 0 without a lower speed.

## 4. recv_batch, copies to the NAS (dataplane 0020)

`echo 65536 > $P/recv_batch`, copy 600 MB and more to the NAS several times, also with several files at once.
It must never stand still. Look at `sys` and at MB/s. Off: `echo 0`. If it gains nothing, leave it off for good.

## 5. Signed copies to the NAS with one copy less (not released yet)

1. `echo Y > $P/direct_write_signed`, `echo 100000 > $P/sign_check`.
2. `Test-Integrity.ps1`, then several GB with hashes compared. `dmesg` must not say "bad smb2 signature" or "wrong signature".
3. `echo 0 > $P/sign_check`, then measure. `sys` should be lower and MB/s higher. kcompactd should be gone from `top`.
4. The same again with `echo Y > $P/verify_early` as well. This is for the program with one request at a time and for many
   middle-sized files. A copy of one large file should not change.

## 6. Unsigned copies

For people who switch signing off in Windows. From a Linux PC no setting has to be changed:
`integrity.sh -m off ...`, then `smbclient --client-protection=off` with one large file each way, and `smbwatch` on the NAS.

| | Path | Expected limit |
|---|---|---|
| From the NAS | `splice_read`, no copy | the disk. `sendfile` alone reached 118 MB/s with 81 % idle |
| To the NAS | `direct_write`, one copy | the processor. Compare with `echo N > $P/direct_write` |

Look at the same things: `resent` and `drop`. At the higher speed flow control matters more than with signing.
