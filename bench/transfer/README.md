# Transfer benchmarks and tests

Measure the NAS one layer at a time, and check that every byte arrives. MB/s means 1000000 bytes per second.

| Where | What |
|---|---|
| `nas/` | `layers.sh` and `nasbench`: memory, disks, mirror, TCP, with CPU use. Run on the NAS. `percopy.sh` says what a copy costs, and needs nothing but the image |
| `kmod/` | `feather_cachetest`: does the cache maintenance work on this CPU? `feather_membench`: copies, cache maintenance, uncached memory, buffers, XOR engine |
| `windows/` | `Test-Speed.ps1` (starts slowly), `Test-Integrity.ps1`. Run on the PC |
| `integrity.sh` | The same integrity test with smbclient, from Linux, unsigned, signed and encrypted |
| `emu/` | Emulated NAS: stress tests, large frames, a model of the Marvell network chip for QEMU |

## Measuring on the real NAS

Build with `nas/build.sh OUT ~/.cache/feathernas/kernel` after `make image`, on Debian 13, and copy `OUT` to the NAS. The
kernel modules only load if they were built against the kernel that runs there. Then go from the bottom up. A layer cannot
be faster than the one below it.

1. `layers.sh info` and keep the output. Then `layers.sh cache`: every line must say "ok", before any file is copied.
2. `layers.sh mem`. Compare with the assumptions in `kernel/patches/dataplane/README.md`:
   - `memcpy 4096`: 400 to 700 MB/s assumed. The slower it is, the more the patches gain.
   - `TSO header in cached memory` below `in coherent memory`: switch `tso_cached_headers` on.
   - `napi_alloc_skb` below `netdev_alloc_skb`: switch `rx_napi_skb` on.
   - `read one word` times 100 000 per second is what `tx_reclaim_skb` can save.
   - XOR engine: only interesting if starting it costs far less than `memcpy 1448`.
3. `layers.sh disk`, then `layers.sh file /srv/data`.
4. `layers.sh tcp` on the NAS and `Test-Speed.ps1 -Mode Tcp -Server ADDRESS` on the PC.
5. `Test-Integrity.ps1 -Share \\ADDRESS\data` before any speed test with SMB.
6. `Test-Speed.ps1 -Mode Copy -Share \\ADDRESS\data`, with `layers.sh watch 10` on the NAS in the last step.
7. One switch at a time: `layers.sh set direct_write N`, repeat step 6, set it back.

Look at the CPU, not only at MB/s. If the cable or the disk is the limit, a better switch only shows as more idle time.

`Test-Speed.ps1` starts at 5 MB/s and goes up. It refuses the Realtek driver 10.7.x that is suspected of the blue
screen, stops on network errors or errors in the Windows log, and writes each step to a log on disk before it starts.
Use `-MaxMBps 40` for a first careful run. If Windows refuses to run scripts, start them with
`powershell -ExecutionPolicy Bypass -File .\Test-Speed.ps1 ...`. That applies to this one run only.

## In the emulator

Everything is in `~/.cache/feathernas/transfer`, or in `WORK` if you set it. The kernel needs some options that the emulator
tests of the image do not:

```
W=~/.cache/feathernas/transfer
../../rootfs/kernel-tree.sh $W/linux crypto dataplane shares writes fast
OUT=$W/kernel EXTRA=$PWD/emu/qemu.config ../../scripts/build-kernel-qemu.sh $W/linux
emu/mkrootfs.sh                                    # once, Debian armel with ksmbd-tools. Needs mmdebstrap
emu/run-emu.sh start
./integrity.sh -s //127.0.0.1/data -p 10445 -U test%test -r "bash emu/run-emu.sh do" -R /srv/data
emu/stress.sh                                      # truncation, overwriting, disconnects, disk errors ...
emu/stress.sh reread                               # one file, 1000 downloads, while the page cache is dropped all the time
emu/pause.sh                                       # flow control and changes of the network driver during copies
emu/hostile.py                                     # wrong lengths, forged signatures, requests in pieces, locks ... -S: signed
emu/hostile.py keep; kill -9 $(cat $W/qemu.pid); emu/run-emu.sh start; emu/hostile.py kept    # power cut
emu/run-emu.sh stop
```

`emu/nic/build-qemu.sh` builds a QEMU with a model of the network chip, so that the real driver and the real
Feroceon CPU code run. `emu/jumbo.sh` uses it for large frames. With `CRYPTO=1` it has the crypto engine as well.

Signed copies go through the crypto engine only with a QEMU that has one: `CRYPTO=1`, `NICARGS` with `model=mv643xx-eth`, and
`DTB` with the result of `emu/nic/mkdtb.sh`. Without an engine `verify_early` does nothing. `emu/probes.sh` shows which way the data went.

For a kernel that checks memory, locks and DMA, add `emu/checks.config` to `EXTRA`. The network driver of plain Linux uses up the
one message about DMA right after the start. So before a test, in the machine:
`cd /sys/kernel/debug/dma-api; echo marvell-cesa > driver_filter; echo 1 > all_errors`.
With such a kernel, start the tests with `SLOW=8`. Otherwise smbclient gives up requests that are
only slow, and that looks like a fault of the server. smbclient says nothing at all if a download ends too early, so
`stress.sh` compares the content of every copy. `emu/wherewrong.py` says what is wrong with one: where, and whose data it is.

QEMU has no caches, so a forgotten flush goes unnoticed. `emu/cachealias.c` is a plugin for it that follows every
access to memory with two addresses and reports stale data. Compile it with the command below, use the CPU "feroceon",
and stop the emulator to get the report:

```
gcc -shared -fPIC -O2 -I QEMU_SOURCE/include/qemu $(pkg-config --cflags --libs glib-2.0) -o cachealias.so emu/cachealias.c
CPU=feroceon NICARGS="-nic user,model=mv643xx-eth,hostfwd=tcp:127.0.0.1:10445-:445 -plugin ./cachealias.so,out=report.txt" emu/run-emu.sh start
emu/cachealias-report.py report.txt KERNEL_BUILD/System.map
```

Three lines from `check_writebuffer_bugs` are normal, that is a test the kernel does at boot with uncached memory.
`emu/flush-test.sh KERNEL_SOURCE` checks the assembly function of patch 7 on its own.

**Build the test kernel with `CONFIG_VMAP_STACK=y`, like the one of the NAS.** `CONFIG_COMPILE_TEST=y` switches it
off without a word, and with it goes a whole class of mistakes.

**What the emulator cannot tell:** speed, what the L2 cache does, and how the real chip behaves where it differs from
what the Linux driver expects.
